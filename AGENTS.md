# AGENTS.md — 開発者向けメモ

ヤフオク監視・自動入札TUI（aucman）の開発方針と注意点。利用者向けは README.md。

## 構成

- `app.py` — Textual TUI + 監視/入札エンジン（1秒tick、商品ごとにポーリング間隔を管理）
- `yahoo.py` — 商品ページ取得と `__NEXT_DATA__` パース（ブラウザなし、HTTPのみ）
- `store.py` — SQLite（`watch.db`）。既定値の正はここの `DEFAULT_SNIPE_SECONDS=360` / `DEFAULT_SECOND_SNIPE_SECONDS=60`
- `session.py` — 常駐ヘッドレスChromium + API入札（高速経路）とログイン確認
- `bidder.py` — 画面操作による入札（低速フォールバック）。`place_bid_on_context` / `place_bid_sync`
- `bid1.py` — 初回ログイン＆手動入札の対話スクリプト（ログインはこれで profile/ に作る）
- `tcprelay.py` / `relay.py` — ローカル中継（127.0.0.1:18080）とその自動起動
- `blocklist.py` / `blocklist.txt` — 広告・トラッキング遮断（Playwrightのroute abort + 中継のCONNECT拒否の二重）
- `probe_*.py`, `poc_multipage.py`, `explore_*.py`, `check_*.py` — 調査用スクリプト（本番経路では使わない）
- `yahoo-auction-probe.user.js` — Tampermonkey版プローブ（読み取り専用、パーサの原型）

## 開発方針

- 入札タイミングは常に「終了予定時刻の何秒前」という相対指定。絶対時刻で扱わない
- 入札は上限額を一括で1回だけ。刻み上げ（incremental bidding）はしない（自動延長で吊り上がるため）
- 第1入札時刻：入札あり→即入札／未入札→第2へ待機（defer）。第2入札時刻：必ず実行し、第1の失敗もここで再試行。第2の失敗は最終
- 価格が上限超過なら入札しない。状態遷移と理由は必ず `watch.db` の state/note に残す
- 監視はTUI起動中のみ（デーモン化は未採用）。状態はSQLiteに永続化し、再起動で復元できること
- UI文字列は日本語。状態ラベルは `app.py` の `state_label` が正

## 入札APIの要点（実測）

- 確認画面 = `GET /api/bid/v1/items/{id}/bid/preview?price=...`。応答ヘッダの `x-csrf-token` が入札POST用トークン（応答ごとにローテーション）
- 入札 = `POST /api/bid/v1/items/{id}/bid`（JSON、`x-csrf-token` 必須）。**成功は 201**
- 金額不足は `400 S0253`。未ログインは preview が `401 G0001`（ログイン判定はこれを使う）
- 最低入札額の刻みは現在価格依存（1円→次は11円など）。UI側は「○円から入札できます」表示＋確認ボタン無効で検出
- 成功可否はPOST応答だけで判断せず、再取得した商品データと preview の `user.isHighestBidder` で検証する

## 環境固有の注意（このVM）

- 外向き通信は出口プロキシ必須。Chromiumは `tcprelay.py` 経由、TLS検証は `ignore_https_errors=True`（プロキシがTLSインターセプトのため。通常のPCでは不要）
- `yahoo.fetch_item` は urllib が中継で途中切断される事象（IncompleteRead）のため、失敗時は curl サブプロセスへフォールバックする実装になっている
- Chromiumのプロファイルは同時に1プロセスしか開けない。常駐セッション使用中はワンショットの `bidder.place_bid` を併用しない（フォールバックも常駐context上で行う）
- 中継が落ちていたら `relay.ensure_relay()` が自動起動する

## テスト

- 実行： `.venv/bin/python test/test_app.py` などファイル単位。全スイートを回すこと（`test/test_*.py` 一式 + `node test/test-parse.js`）
- 大半の pilot テストは `YAHOO_TOOL_NO_SESSION=1` で常駐ブラウザを無効化している
- **実入札はテストで絶対に行わない。** 実セッションを使うテスト（`test_session.py`, `test_login_check.py`）は「必ず拒否される金額（2円）」で検証する
- フェイクの `fetch_item` は対象ID以外では例外を投げること（過去に実商品の行をフェイクで上書きした事故あり）
- 既知の問題： `test_app.py` が実 `watch.db` の Surface Go 行にテスト用ルール（5000円/90秒/有効）を保存して戻さない。山田了承のうえ現状維持。新規テストでは実DBを汚さない書き方にすること
- テストで実DBの行を触る場合はダミーID（例 `s1111111111`）を使い、後片付けで削除する

## Git / GitHub

- origin は `git@github.com:tai/aucman.git`（main ブランチ）
- push/pull/fetch は必ず `GIT_SSH_COMMAND=/home/hatch/.ssh/git-ssh-aucman.sh` を付ける（このVMでは生SSHが通らず、中継経由CONNECTトンネル＋専用鍵を使うため）
- `profile/`（ログインセッション）、`watch.db`、`.venv/`、`shots/`、`research/` は `.gitignore` 済み。**セッションや認証情報を含むものをコミットしない**
- ソースに電話番号・認証コード・パスワードを書き込まない（ログイン情報は実行時入力のみ）
