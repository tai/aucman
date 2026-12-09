// ==UserScript==
// @name         ヤフオク Probe (価格・入札履歴ビューア / 読み取り専用)
// @namespace    muse.yamada.yahoo-auction-tool
// @version      0.1.0
// @description  ヤフオク商品ページで現在価格・入札件数・終了時刻を表示し、入札履歴（順位／全ログ）を取得して表示します。入札などの操作は一切行いません。
// @author       Muse (for Yamada)
// @match        https://auctions.yahoo.co.jp/jp/auction/*
// @run-at       document-idle
// @grant        none
// @noframes
// ==/UserScript==

(function () {
  'use strict';

  /* ============================================================
   * READ-ONLY PROBE v0.1
   * - 商品ページの __NEXT_DATA__ から価格・入札件数・終了時刻を読む
   * - 入札履歴ページ (bid_hist) を fetch してテキスト解析する
   * - 入札・ウォッチ登録などの「操作」は一切しない
   * ========================================================== */

  const LOG_PREFIX = '[yauc-probe]';

  // ---------- 純粋関数: __NEXT_DATA__ から商品データを抜く ----------

  function extractNextDataJson(html) {
    const m = html.match(/<script id="__NEXT_DATA__" type="application\/json">([\s\S]*?)<\/script>/);
    return m ? m[1] : null;
  }

  // JSON内を再帰的に探し、商品オブジェクトらしいもの (auctionId + price + endTime) を返す
  function findItemObject(node, depth) {
    if (!node || typeof node !== 'object' || depth > 12) return null;
    if (
      typeof node.auctionId === 'string' &&
      typeof node.price === 'number' &&
      typeof node.endTime === 'string'
    ) {
      return node;
    }
    for (const v of Object.values(node)) {
      const hit = findItemObject(v, depth + 1);
      if (hit) return hit;
    }
    return null;
  }

  function parseItemFromNextData(jsonText) {
    if (!jsonText) return null;
    let data;
    try { data = JSON.parse(jsonText); } catch (e) { return null; }
    const item = findItemObject(data, 0);
    if (!item) return null;
    return {
      auctionId: item.auctionId,
      title: item.title || '',
      price: item.price,                       // 現在価格 (円)
      initPrice: item.initPrice,               // 開始価格
      bids: item.bids,                         // 入札件数
      biddersNum: item.biddersNum,             // 入札者数
      watchListNum: item.watchListNum,         // ウォッチ数
      quantity: item.quantity,
      startTime: item.startTime,               // ISO
      endTime: item.endTime,                   // ISO
      formattedEndTime: item.formattedEndTime, // 例: 12月13日（日）21時51分
      status: item.status,                     // 'open' など
      isAutomaticExtension: !!item.isAutomaticExtension,
      isEarlyClosing: !!item.isEarlyClosing,
      sellerName: item.seller ? (item.seller.displayName || '') : '',
      url: item.auctionItemUrl || location.href,
    };
  }

  // ---------- 純粋関数: 入札履歴ページのテキスト解析 ----------

  // HTML文字列 -> 行テキスト (ブロック要素の区切りを改行に寄せる)
  function htmlToText(html) {
    return html
      .replace(/<script[\s\S]*?<\/script>/gi, '')
      .replace(/<style[\s\S]*?<\/style>/gi, '')
      .replace(/<br\s*\/?>/gi, '\n')
      .replace(/<\/(tr|li|p|div|td|th|h\d)>/gi, '\n')
      .replace(/<[^>]+>/g, ' ')
      .replace(/&nbsp;/g, ' ')
      .replace(/&amp;/g, '&')
      .replace(/[ \t]+/g, ' ')
      .replace(/\n\s*\n+/g, '\n');
  }

  // 「すべての入札履歴」(typ=log) の1行パターン:
  //   [12月 8日 22時 00分] Y 自動入札。 17,569
  //   [12月 8日 22時 00分] Y 入札。数量： 1 で 17,069
  //   [12月 8日 21時 51分] オークション開始。数量： 1 で 1
  const LOG_ROW_RE =
    /\[(\d{1,2})月\s*(\d{1,2})日\s*(\d{1,2})時\s*(\d{1,2})分\]\s*(?:(.+?)\s+)?(自動入札|入札|オークション開始)。\s*(?:数量：\s*(\d+)\s*で\s*)?([\d,]+)/g;

  function parseBidLog(html) {
    const text = htmlToText(html);
    const totalMatch = text.match(/入札合計：\s*([\d,]+)\s*件/);
    const rows = [];
    let m;
    LOG_ROW_RE.lastIndex = 0;
    while ((m = LOG_ROW_RE.exec(text)) !== null) {
      const type = m[6];
      rows.push({
        month: +m[1], day: +m[2], hour: +m[3], minute: +m[4],
        bidder: type === 'オークション開始' ? '' : (m[5] || '').trim(),
        type, // '入札' | '自動入札' | 'オークション開始'
        quantity: m[7] ? +m[7] : null,
        price: +m[8].replace(/,/g, ''),
      });
    }
    return {
      total: totalMatch ? +totalMatch[1].replace(/,/g, '') : rows.length,
      empty: /入札はまだありません/.test(text),
      rows, // 新しい順 (ページの表示順)
    };
  }

  // 「入札者の順位」タブの行パターン (2行構成をテキスト化したもの):
  //   入札者名 / 評価：232
  //   17,569 円 / 1個 /12月 8日 22時 00分
  const RANK_ROW_RE =
    /([^\n/]+?)\s*\/\s*評価：\s*([\d,]+)[\s\S]{0,40}?([\d,]+)\s*円\s*\/\s*(\d+)\s*個\s*\/\s*(\d{1,2})月\s*(\d{1,2})日\s*(\d{1,2})時\s*(\d{1,2})分/g;

  function parseBidRanking(html) {
    const text = htmlToText(html);
    const rows = [];
    let m;
    RANK_ROW_RE.lastIndex = 0;
    while ((m = RANK_ROW_RE.exec(text)) !== null) {
      rows.push({
        bidder: m[1].trim(),
        rating: +m[2].replace(/,/g, ''),
        price: +m[3].replace(/,/g, ''),
        quantity: +m[4],
        month: +m[5], day: +m[6], hour: +m[7], minute: +m[8],
      });
    }
    return { empty: /入札はまだありません/.test(text), rows }; // 金額の降順
  }

  // テスト用に公開 (ブラウザのコンソールからも使える)
  const ProbeCore = { extractNextDataJson, parseItemFromNextData, parseBidLog, parseBidRanking, htmlToText };
  if (typeof module !== 'undefined' && module.exports) module.exports = ProbeCore;

  // ---------- ページ上での動作 (ブラウザ環境のみ) ----------

  if (typeof document === 'undefined' || !document.getElementById) return;

  function auctionIdFromUrl() {
    const m = location.pathname.match(/\/jp\/auction\/([a-zA-Z0-9]+)/);
    return m ? m[1] : null;
  }

  function readItemFromPage() {
    const el = document.getElementById('__NEXT_DATA__');
    return el ? parseItemFromNextData(el.textContent) : null;
  }

  async function refetchItem() {
    const res = await fetch(location.href, { credentials: 'same-origin' });
    const html = await res.text();
    return parseItemFromNextData(extractNextDataJson(html));
  }

  async function fetchHistory(aID) {
    const base = 'https://auctions.yahoo.co.jp/jp/show/bid_hist?aID=' + encodeURIComponent(aID);
    const out = { ranking: null, log: null, loginRequired: false, error: null };
    try {
      const [rRank, rLog] = await Promise.all([
        fetch(base, { credentials: 'same-origin' }),
        fetch(base + '&typ=log', { credentials: 'same-origin' }),
      ]);
      if (/login\.yahoo\.co\.jp/.test(rRank.url) || /login\.yahoo\.co\.jp/.test(rLog.url)) {
        out.loginRequired = true;
        return out;
      }
      const [hRank, hLog] = await Promise.all([rRank.text(), rLog.text()]);
      if (/ログイン/.test(hRank.slice(0, 2000)) && !/入札/.test(hRank)) out.loginRequired = true;
      out.ranking = parseBidRanking(hRank);
      out.log = parseBidLog(hLog);
    } catch (e) {
      out.error = String(e && e.message || e);
    }
    return out;
  }

  // ---------- パネル UI ----------

  const yen = (n) => (typeof n === 'number' ? n.toLocaleString('ja-JP') + ' 円' : '-');
  const pad = (n) => String(n).padStart(2, '0');

  function fmtLeft(ms) {
    if (ms <= 0) return '終了';
    const s = Math.floor(ms / 1000);
    const d = Math.floor(s / 86400), h = Math.floor((s % 86400) / 3600), mi = Math.floor((s % 3600) / 60), ss = s % 60;
    return (d > 0 ? d + '日 ' : '') + pad(h) + ':' + pad(mi) + ':' + pad(ss);
  }

  const panel = document.createElement('div');
  panel.id = 'yauc-probe-panel';
  panel.innerHTML = `
    <div class="yp-head">
      <span>ヤフオク Probe <small>v0.1 読み取り専用</small></span>
      <button class="yp-mini" data-act="toggle">－</button>
    </div>
    <div class="yp-body">
      <div class="yp-title"></div>
      <table class="yp-t">
        <tr><th>現在価格</th><td class="yp-price">-</td></tr>
        <tr><th>入札</th><td class="yp-bids">-</td></tr>
        <tr><th>終了</th><td class="yp-end">-</td></tr>
        <tr><th>残り</th><td class="yp-left">-</td></tr>
        <tr><th>状態</th><td class="yp-status">-</td></tr>
      </table>
      <div class="yp-btns">
        <button data-act="refresh">価格を更新</button>
        <button data-act="history">入札履歴を取得</button>
        <button data-act="copy">JSONコピー</button>
      </div>
      <div class="yp-msg"></div>
      <div class="yp-hist"></div>
    </div>`;
  const style = document.createElement('style');
  style.textContent = `
    #yauc-probe-panel{position:fixed;right:10px;bottom:10px;z-index:2147483647;width:320px;max-width:92vw;
      background:rgba(20,20,28,.96);color:#eee;border:1px solid #555;border-radius:10px;
      font:12px/1.5 -apple-system,'Segoe UI',Roboto,'Hiragino Sans',sans-serif;box-shadow:0 4px 18px rgba(0,0,0,.5)}
    #yauc-probe-panel .yp-head{display:flex;justify-content:space-between;align-items:center;
      padding:7px 10px;background:#2b2b3a;border-radius:10px 10px 0 0;font-weight:700}
    #yauc-probe-panel .yp-head small{color:#9ab;font-weight:400}
    #yauc-probe-panel .yp-body{padding:8px 10px}
    #yauc-probe-panel .yp-title{font-weight:700;margin-bottom:6px;word-break:break-all}
    #yauc-probe-panel table{border-collapse:collapse;width:100%}
    #yauc-probe-panel th{color:#9ab;text-align:left;font-weight:400;padding:1px 6px 1px 0;white-space:nowrap}
    #yauc-probe-panel .yp-price{font-size:16px;font-weight:700;color:#ffd75e}
    #yauc-probe-panel .yp-btns{display:flex;gap:6px;margin:8px 0;flex-wrap:wrap}
    #yauc-probe-panel button{background:#3d5a99;color:#fff;border:0;border-radius:6px;padding:5px 9px;cursor:pointer}
    #yauc-probe-panel button.yp-mini{background:#444;padding:2px 9px}
    #yauc-probe-panel .yp-msg{color:#9ab;min-height:1.2em}
    #yauc-probe-panel .yp-hist{max-height:220px;overflow:auto;margin-top:4px}
    #yauc-probe-panel .yp-hist h4{margin:6px 0 3px;color:#9ab;font-size:11px}
    #yauc-probe-panel .yp-hist li{list-style:none;padding:1px 0;border-bottom:1px dotted #444}
    #yauc-probe-panel .yp-hist ul{margin:0;padding:0}
    #yauc-probe-panel .yp-auto{color:#8fd18f}`;
  document.documentElement.appendChild(style);
  document.body.appendChild(panel);

  const $ = (sel) => panel.querySelector(sel);
  let currentItem = null;
  let lastHistory = null;
  let endAt = null;

  function render(item) {
    if (!item) { $('.yp-msg').textContent = '__NEXT_DATA__ から商品データを読めませんでした'; return; }
    currentItem = item;
    endAt = item.endTime ? new Date(item.endTime).getTime() : null;
    $('.yp-title').textContent = item.title;
    $('.yp-price').textContent = yen(item.price);
    $('.yp-bids').textContent =
      `入札 ${item.bids} 件 / 入札者 ${item.biddersNum} 人 / ウォッチ ${item.watchListNum}`;
    $('.yp-end').textContent = item.formattedEndTime || item.endTime || '-';
    $('.yp-status').textContent =
      `${item.status || '-'} / 自動延長 ${item.isAutomaticExtension ? 'あり' : 'なし'} / 出品者 ${item.sellerName}`;
    console.log(LOG_PREFIX, 'item', item);
  }

  function tick() {
    if (endAt) $('.yp-left').textContent = fmtLeft(endAt - Date.now());
  }
  setInterval(tick, 1000);

  function renderHistory(h) {
    lastHistory = h;
    const box = $('.yp-hist');
    if (h.loginRequired) { box.innerHTML = '<p>履歴ページがログイン画面に飛びました。先にヤフオクへログインしてください。</p>'; return; }
    if (h.error) { box.innerHTML = '<p>履歴の取得に失敗: ' + h.error + '</p>'; return; }
    let html = '';
    if (h.ranking) {
      html += '<h4>入札者の順位' + (h.ranking.empty ? '（入札なし）' : '') + '</h4><ul>';
      html += h.ranking.rows.map(r =>
        `<li>${r.bidder}（評価 ${r.rating.toLocaleString()}） <b>${yen(r.price)}</b> ${r.month}/${r.day} ${pad(r.hour)}:${pad(r.minute)}</li>`).join('');
      html += '</ul>';
    }
    if (h.log) {
      html += `<h4>すべての入札履歴（合計 ${h.log.total} 件・先頭 ${Math.min(h.log.rows.length, 20)} 件表示）</h4><ul>`;
      html += h.log.rows.slice(0, 20).map(r =>
        r.type === 'オークション開始'
          ? `<li>${r.month}/${r.day} ${pad(r.hour)}:${pad(r.minute)} オークション開始 ${yen(r.price)}</li>`
          : `<li>${r.month}/${r.day} ${pad(r.hour)}:${pad(r.minute)} ${r.bidder} <span class="${r.type === '自動入札' ? 'yp-auto' : ''}">${r.type}</span> <b>${yen(r.price)}</b></li>`).join('');
      html += '</ul>';
      if (h.log.total > h.log.rows.length) {
        html += '<p>※ 履歴ページは50件ごとにページ分割されています。v0.1は1ページ目のみ取得します。</p>';
      }
    }
    box.innerHTML = html;
    console.log(LOG_PREFIX, 'history', h);
  }

  panel.addEventListener('click', async (ev) => {
    const btn = ev.target.closest('button');
    if (!btn) return;
    const act = btn.dataset.act;
    if (act === 'toggle') {
      const b = $('.yp-body');
      b.style.display = b.style.display === 'none' ? '' : 'none';
      btn.textContent = b.style.display === 'none' ? '＋' : '－';
    } else if (act === 'refresh') {
      $('.yp-msg').textContent = '価格を再取得中…';
      try { render(await refetchItem()); $('.yp-msg').textContent = '更新しました ' + new Date().toLocaleTimeString('ja-JP'); }
      catch (e) { $('.yp-msg').textContent = '更新に失敗: ' + e.message; }
    } else if (act === 'history') {
      const aID = auctionIdFromUrl();
      $('.yp-msg').textContent = '入札履歴を取得中…';
      const h = await fetchHistory(aID);
      renderHistory(h);
      $('.yp-msg').textContent = h.loginRequired ? 'ログインが必要です' : '履歴を取得しました ' + new Date().toLocaleTimeString('ja-JP');
    } else if (act === 'copy') {
      const payload = JSON.stringify({ item: currentItem, history: lastHistory }, null, 2);
      try { await navigator.clipboard.writeText(payload); $('.yp-msg').textContent = 'JSONをコピーしました'; }
      catch (e) { console.log(LOG_PREFIX, payload); $('.yp-msg').textContent = 'コピー失敗。コンソールに出力しました'; }
    }
  });

  render(readItemFromPage());
  tick();

  // 後の拡張 (本格版アドオン) から再利用するためのAPI
  window.__yaucProbe = {
    version: '0.1.0',
    core: ProbeCore,
    getItem: () => currentItem,
    refetchItem,
    fetchHistory: () => fetchHistory(auctionIdFromUrl()),
  };
  console.log(LOG_PREFIX, 'ready (read-only). API: window.__yaucProbe');
})();
