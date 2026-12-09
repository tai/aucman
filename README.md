# ヤフオク監視・入札ツール

## Playwright 版 (本命・実証済み 2026-12-08)
- `poc_multipage.py` — 4ページ同時並行の読み取り実証 (入札なし)
  - 商品ページ: `__NEXT_DATA__` から価格・入札件数・終了時刻・自動延長の有無を取得 ✅
  - 検索ページ: 件数と商品リンク一覧を取得 ✅
  - 入札履歴ページ: 未ログインの新規プロファイルではログイン画面へリダイレクトされることを検知 ✅
    (履歴の実データ取得には、持続プロファイルへの初回ログインが1回必要)
- 実行環境メモ (このVM固有):
  - venv: `.venv/` (playwright + chromium headless shell 導入済み)
  - 出口プロキシが IPv6 のみのホスト名で Chromium が直接トンネルできないため、
    `tcprelay.py` (127.0.0.1:18080 → hatch-egress-proxy:3128 のTCPリレー) 経由で接続する
  - 出口プロキシは TLS インターセプト型で CA が Chromium 内蔵ルートにないため `ignore_https_errors=True`
    (通常のPCで動かす場合はプロキシもこの設定も不要)
  - プロファイル: `profile/` (ログイン状態はここに持続する)

---

# ヤフオク Probe (Tampermonkey ユーザースクリプト)

読み取り専用の試作 v0.1。入札などの操作は一切しません。

## できること
- 商品ページ右下にパネルを表示し、現在価格・入札件数・入札者数・ウォッチ数・終了時刻・残り時間カウントダウン・自動延長の有無・出品者名を表示
- 「価格を更新」: ページを再取得して最新価格に更新
- 「入札履歴を取得」: 入札履歴ページ (bid_hist) の「入札者の順位」と「すべての入札履歴 (typ=log)」を取得して表示
- 「JSONコピー」: 取得データを JSON でコピー
- コンソール API: `window.__yaucProbe` (`getItem()` / `refetchItem()` / `fetchHistory()` / `core`)

## 仕組み
- 価格などはページ埋め込みの `__NEXT_DATA__` JSON から取得 (PC/モバイル両対応を確認済み)
- 入札履歴は `https://auctions.yahoo.co.jp/jp/show/bid_hist?aID=<ID>` と `&typ=log` を同一オリジン fetch し、行テキストを正規表現で解析
- 履歴ページは未ログインだとログイン画面へリダイレクトされるため、その場合はパネルに「ログインが必要です」と表示

## インストール (Firefox Android / PC 共通)
1. Tampermonkey を入れる
2. Tampermonkey の管理画面で「新規スクリプトを追加」→ `yahoo-auction-probe.user.js` の中身を貼り付けて保存
   (PCではファイルを開いて Tampermonkey に取り込む方法でも可)
3. ヤフオクの商品ページを開くと右下にパネルが出る

## テスト
`node test/test-parse.js` — 実ページから採取した HTML と入札履歴の実例テキストでパーサを検証 (全29件パス)

## 既知の制限 (v0.1)
- 入札履歴の全ログは50件ごとのページ分割。v0.1 は1ページ目 (最新50件) のみ。ページ送りパラメータは未確認
- 履歴の日時には年が表示されないため、月日のみ保持 (年またぎの終了時刻とは別管理)
- 税込価格は商品データの price をそのまま表示 (表示価格との突き合わせは未実装)

## ファイル
- `yahoo-auction-probe.user.js` — 本体
- `test/test-parse.js` — パーサのテスト
- `research/` — 調査用に採取したページ HTML

## 2026-12-08: login + first real bid (bid1.py)
- Playwright profile login completed (identifier -> SMS code -> additional
  email-code auth, triggered by the VM's unusual egress IP). Login persists
  in profile/ across restarts; login-state check: masked account id visible
  in header (ログアウト is in a hidden dropdown, マイオク is always shown).
- bid1.py placed a real 1-yen bid on j1255454436: bids 0 -> 1, highest
  bidder at 1 yen. Flow: 入札する button -> panel (wait ~5s) -> #inputPrice
  (type=tel) -> 確認する -> confirmation modal -> button containing
  「同意して」+「入札する」 -> "あなたが最高額入札者です".
- Ad/tracking blocklist (blocklist.txt + blocklist.py) enforced in
  Playwright (route abort) and in tcprelay.py (CONNECT 403). Verified:
  googletagmanager aborted in-browser; google-analytics / doubleclick /
  tps.dv.tech refused at the relay.

## TUI app (2026-12-09)
Linux TUI (Python + Textual) that watches auctions and snipes at the cap.

Run:  .venv/bin/python app.py
Keys: a=add by URL, Enter=detail, d=remove, r=refresh, q=quit.
Detail screen: full description, rule form (cap amount / seconds before
end / enable switch), save, and an immediate-bid button.

Files:
- app.py     Textual UI + engine (1s tick, per-item scheduling)
- yahoo.py   item fetch/parse via plain HTTP through the relay (fast)
- store.py   SQLite watch.db: items, rules, our bid state
- bidder.py  place_bid() using the logged-in persistent profile
- relay.py   ensure_relay(): starts tcprelay.py if 127.0.0.1:18080 is down
- blocklist.txt / blocklist.py  ad/tracking domains blocked in-browser
  (route abort) and at the relay (CONNECT 403)

Engine semantics (user spec 2026-12-09):
- Poll every 30 min until we bid. At end-minus-snipe_seconds, place ONE
  bid at the full cap (no incremental bidding). If the current price is
  already above the cap at that moment, skip and record it.
- After bidding, poll at 10% of remaining time (min 10s) to track
  auto-extensions; at close, record won/lost in the list.
- The app must be running for snipes to fire. State survives restarts
  (SQLite); the Surface Go item is seeded with our manual bids
  (state=bid_placed, our_max=11, bids_at_bid=2).

Tests: test/test_app.py (headless Textual pilot) — list row, detail
description, rule save, state label, poll-interval math.
