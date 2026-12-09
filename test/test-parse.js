// Node test harness for yahoo-auction-probe.user.js core parsers
// Run: node test/test-parse.js
const fs = require('fs');
const path = require('path');
const core = require('../yahoo-auction-probe.user.js');

let failures = 0;
function check(name, cond, extra) {
  console.log((cond ? 'PASS' : 'FAIL') + '  ' + name + (extra ? '  -> ' + extra : ''));
  if (!cond) failures++;
}

// ---- 1. Item page parsing (real captured HTML, PC & mobile) ----
for (const f of ['item_pc.html', 'item_mobile.html']) {
  const html = fs.readFileSync(path.join(__dirname, '..', 'research', f), 'utf8');
  const item = core.parseItemFromNextData(core.extractNextDataJson(html));
  check(f + ': item parsed', !!item);
  if (item) {
    check(f + ': auctionId', item.auctionId === 'j1255454436', item.auctionId);
    check(f + ': title', item.title.startsWith('Surface Go LTE'), item.title.slice(0, 30));
    check(f + ': price=1', item.price === 1, String(item.price));
    check(f + ': bids=0', item.bids === 0, String(item.bids));
    check(f + ': watchListNum=2', item.watchListNum === 2, String(item.watchListNum));
    check(f + ': endTime', item.endTime === '2026-12-13T21:51:29+09:00', item.endTime);
    check(f + ': autoExtension', item.isAutomaticExtension === true);
    check(f + ': seller', item.sellerName === '品川リユース', item.sellerName);
  }
}

// ---- 2. Bid log parsing (rows transcribed from the real bid_hist page of o1254472072) ----
const logHtml = `
<div>3ページ中1ページ目を表示（入札合計：102件）</div>
<table>
<tr><td>[12月 8日 22時 00分]</td><td>Y</td><td>自動入札。 17,569</td></tr>
<tr><td>[12月 8日 22時 00分]</td><td>Y</td><td>入札。数量： 1 で 17,069</td></tr>
<tr><td>[12月 8日 22時 00分]</td><td>Y</td><td>自動入札。 17,069</td></tr>
<tr><td>[12月 8日 22時 00分]</td><td>ZenMarket19</td><td>自動入札。 17,069</td></tr>
<tr><td>[12月 8日 22時 00分]</td><td>Y</td><td>入札。数量： 1 で 16,569</td></tr>
<tr><td>[12月 1日 15時 34分]</td><td>オークション開始。数量： 1 で 1,098</td></tr>
</table>`;
const log = core.parseBidLog(logHtml);
check('log: total=102', log.total === 102, String(log.total));
check('log: rows=6', log.rows.length === 6, String(log.rows.length));
check('log: row0 auto 17569', log.rows[0] && log.rows[0].type === '自動入札' && log.rows[0].price === 17569 && log.rows[0].bidder === 'Y', JSON.stringify(log.rows[0]));
check('log: row1 manual qty', log.rows[1] && log.rows[1].type === '入札' && log.rows[1].quantity === 1 && log.rows[1].price === 17069, JSON.stringify(log.rows[1]));
check('log: row3 bidder', log.rows[3] && log.rows[3].bidder === 'ZenMarket19', JSON.stringify(log.rows[3]));
check('log: start row', log.rows[5] && log.rows[5].type === 'オークション開始' && log.rows[5].price === 1098, JSON.stringify(log.rows[5]));

// ---- 3. Empty history (Surface Go item j1255454436 at check time) ----
const emptyLog = core.parseBidLog('<div>入札はまだありません</div>');
check('empty log: empty=true rows=0', emptyLog.empty === true && emptyLog.rows.length === 0);
const startOnly = core.parseBidLog('<div>（入札合計：1件）</div><div>[12月 8日 21時 51分] オークション開始。数量： 1 で 1</div>');
check('start-only log: 1 row, price 1', startOnly.rows.length === 1 && startOnly.rows[0].price === 1 && startOnly.total === 1, JSON.stringify(startOnly));

// ---- 4. Ranking parsing (rows transcribed from real bid_hist ranking tab) ----
const rankHtml = `
<div>最高額入札者</div>
<div>Y / 評価：232</div><div>17,569 円 / 1個 /12月 8日 22時 00分</div>
<div>ZenMarket19 / 評価：60459</div><div>17,069 円 / 1個 /12月 8日 21時 58分</div>
<div>ysu******** / 評価：226</div><div>2,309 円 / 1個 /12月 7日 21時 58分</div>`;
const rank = core.parseBidRanking(rankHtml);
check('rank: rows=3', rank.rows.length === 3, String(rank.rows.length));
check('rank: row0', rank.rows[0] && rank.rows[0].bidder === 'Y' && rank.rows[0].rating === 232 && rank.rows[0].price === 17569, JSON.stringify(rank.rows[0]));
check('rank: row2 masked', rank.rows[2] && rank.rows[2].bidder === 'ysu********' && rank.rows[2].price === 2309, JSON.stringify(rank.rows[2]));

console.log(failures === 0 ? '\nALL PASS' : '\n' + failures + ' FAILURES');
process.exit(failures === 0 ? 0 : 1);
