# AGENTS.md — developer notes

Development policy and pitfalls for the aucman Yahoo Auctions watcher/auto-bidder. For user documentation, see README.md.

## Layout

- `app.py` — Textual TUI + watch/bid engine (1s tick, per-item poll scheduling)
- `yahoo.py` — item page fetch and `__NEXT_DATA__` parsing (plain HTTP, no browser)
- `store.py` — SQLite (`watch.db`); the canonical defaults live here: `DEFAULT_SNIPE_SECONDS=360` / `DEFAULT_SECOND_SNIPE_SECONDS=60`
- `session.py` — resident headless Chromium + API bidding (fast path) and login checks
- `bidder.py` — UI-flow bidding (slow fallback): `place_bid_on_context` / `place_bid_sync`
- `bid1.py` — interactive first-login and manual-bid script (creates the login in `profile/`)
- `tcprelay.py` / `relay.py` — local relay (127.0.0.1:18080) and its auto-start
- `blocklist.py` / `blocklist.txt` — ad/tracking blocking, enforced twice: Playwright route aborts and relay CONNECT refusals
- `probe_*.py`, `poc_multipage.py`, `explore_*.py`, `check_*.py` — research scripts; not part of the production path
- `yahoo-auction-probe.user.js` — Tampermonkey probe (read-only; the original parser prototype)

## Policy

- Bid timings are always relative: "seconds before the scheduled end time". Never absolute wall-clock times
- One bid at the full cap. No incremental bidding (it drives the price up via automatic extension)
- Primary bid time: bids exist → bid now; no bids → defer to the second time. Second bid time: always acts, and retries a failed primary bid. A failed second bid is final
- Never bid when the current price is over the cap. Always record state transitions and reasons in `watch.db` (state/note)
- Manual bids (`ManualBidScreen`, list key `i` / detail "Bid now") accept any amount and never modify the saved rule. A failed bid must not clobber an existing `bid_placed`/`outbid` position in `_do_bid`
- Strategic bidding is a per-item on/off flag only (`items.strategic`); all parameters are fixed `STRAT_*` constants in app.py - do not add user-facing knobs. It runs only on auto-extension items (otherwise the ordinary one-shot fires), classifies the opponent from probe responses (instant = Yahoo auto-bid -> fire the cap; delayed = live reactor -> keep stepping), persists `strategic_active` so a restart resumes the run, and shares `_do_bid`'s failure contract via `_strat_finish_error`
- Monitoring runs only while the TUI is open (no daemon). State persists in SQLite and must survive restarts
- App UI strings are Japanese; `state_label` in `app.py` is the canonical label source
- Published documents (README, this file, anything user-visible outside the chat) are written in English

## Bid API facts (measured, 2026-12)

- Preview step: `GET /api/bid/v1/items/{id}/bid/preview?price=...`; the response header `x-csrf-token` carries the token for the bid POST (rotates per response)
- Bid: `POST /api/bid/v1/items/{id}/bid` (JSON, `x-csrf-token` header required). **Success is HTTP 201**
- Below the acceptable amount: `400 S0253`. Logged out: preview returns `401 G0001` (this is the login check)
- The minimum next bid depends on the current price (e.g. from 1 yen the minimum is 11 yen). The UI flow detects it via the "bids start from X yen" hint plus a disabled confirm button
- Do not trust the POST response alone: verify the outcome from a fresh item fetch and the preview's `user.isHighestBidder`

## Environment quirks (this VM)

- All egress goes through a proxy. Chromium traffic uses `tcprelay.py`; TLS verification runs with `ignore_https_errors=True` because the proxy TLS-intercepts (not needed on a normal PC)
- `yahoo.fetch_item` falls back to a curl subprocess when urllib fails: urllib transfers of the ~120KB item page get truncated mid-body through the relay (IncompleteRead), while curl completes
- A Chromium profile directory can be opened by only one process at a time. While the resident session is alive, never run one-shot `bidder.place_bid` in parallel; the UI fallback runs on the resident context
- If the relay is down, `relay.ensure_relay()` starts it on demand

## Testing

- Run tests per file: `.venv/bin/python test/test_app.py`, etc. Run the whole suite (`test/test_*.py` plus `node test/test-parse.js`) before pushing
- Most pilot tests set `YAHOO_TOOL_NO_SESSION=1` to disable the resident browser
- **Never place a real bid from a test.** Tests that use the real session (`test_session.py`, `test_login_check.py`) verify with an amount that is guaranteed to be rejected (2 yen)
- Fake `fetch_item` implementations must raise for any auction ID they do not own (a fake once overwrote a real item's row)
- Known issue: `test_app.py` saves a test rule (5000 yen / 90s / enabled) into the real `watch.db` Surface Go row and does not restore it. Accepted by the owner for now; do not copy this pattern — new tests must not pollute the real DB
- Tests that touch real-DB rows use a dummy ID (e.g. `s1111111111`) and delete it afterwards

## Git / GitHub

- Origin: `git@github.com:tai/aucman.git` (branch `main`)
- Always run network operations with `GIT_SSH_COMMAND=/home/hatch/.ssh/git-ssh-aucman.sh` (raw SSH is blocked on this VM; git goes through the relay CONNECT tunnel to ssh.github.com:443 with a dedicated deploy key)
- `profile/` (login session), `watch.db`, `.venv/`, `shots/`, `research/` are gitignored. **Never commit anything containing session or credential material**
- Never hardcode phone numbers, auth codes, or passwords in source; login secrets are runtime input only
