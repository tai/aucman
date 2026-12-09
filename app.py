#!/usr/bin/env python3
"""Yahoo Auctions watch & snipe TUI.

Run:  .venv/bin/python app.py

Keys (list):  a = add by URL, Enter = detail, d = remove, r = refresh, q = quit
Detail:       Esc = back, form edits the bid rule, [今すぐ入札] bids at once.

Engine semantics (per user spec, 2026-12-09):
- While the TUI runs, each item is polled every 30 minutes until we bid.
- A rule = (cap amount, seconds before end, enabled). At end-minus-seconds
  the app places ONE bid at the full cap (no incremental bidding).
- After our bid, polling tightens to 10% of the remaining time (min 10s)
  so auto-extensions and the final result are tracked to the end.
- All state lives in watch.db (SQLite); status/results show only here.
"""
import asyncio
import os
import re
import time
from datetime import datetime, timezone

from textual.app import App, ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen, Screen
from textual.widgets import (Button, DataTable, Footer, Header, Input,
                             Label, Static, Switch)

import bidder
import yahoo
from relay import ensure_relay
from session import BrowserSession
from store import (DEFAULT_SECOND_SNIPE_SECONDS, DEFAULT_SNIPE_SECONDS,
                   Store)

POLL_IDLE_SECONDS = 1800  # 30 min before bidding
TICK_SECONDS = 1.0
LOGIN_CHECK_INTERVAL = 600        # login health check cadence (seconds)
LOGIN_CHECK_INTERVAL_NEAR = 60    # cadence when a snipe is approaching
# Bid timing is always "seconds before the scheduled end time", never a
# wall-clock time. The defaults (360s / 60s) live in store.py.

STATE_LABELS = {
    "idle": "監視中",
    "bid_placed": "最高額入札中",
    "outbid": "上回られた",
    "won": "落札",
    "lost": "落札できず",
    "skipped_over_cap": "上限超過で見送り",
    "failed": "入札失敗",
}


def parse_dt(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def fmt_price(v):
    return f"{v:,}円" if isinstance(v, int) else "-"


def fmt_end(s):
    dt = parse_dt(s)
    if not dt:
        return "-"
    local = dt.astimezone()
    return local.strftime("%m/%d %H:%M")


def fmt_remaining(end_s, now=None):
    dt = parse_dt(end_s)
    if not dt:
        return "-"
    now = now or datetime.now(timezone.utc)
    sec = int((dt - now).total_seconds())
    if sec <= 0:
        return "終了"
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}日{h}時間"
    if h:
        return f"{h}時間{m}分"
    if m:
        return f"{m}分{s}秒"
    return f"{s}秒"


# Strategic bidding (戦略的入札): fixed internal parameters - the user
# only turns the flag on or off. Probe with a few minimum bids: if the
# opponent answers instantly every time it is Yahoo's auto-bid holding
# a static cap, so fire the full cap at once; if the answers lag or
# vary, someone is reacting live, so keep stepping by the minimum and
# make them spend their attention until they stop or the cap is hit.
STRAT_PROBE_ROUNDS = 3
STRAT_PROBE_INTERVAL = 15     # seconds between probe bids
STRAT_CLASSIFY_WAIT = 10      # seconds to watch for a delayed counter
STRAT_ROUND_INTERVAL = 20     # seconds between incremental rounds
STRAT_MAX_SECONDS = 7200      # give up the fight after 2 hours
STRAT_MAX_ROUNDS = 300
STRAT_MAX_CONSEC_ERRORS = 3


def state_label(row):
    base = STATE_LABELS.get(row["our_state"], row["our_state"])
    if row["our_state"] == "idle" and row["rule_enabled"] and row["cap_amount"]:
        if row.get("deferred"):
            base = f"第2入札待機（{row['second_snipe_seconds']}秒前・未入札のため）"
        else:
            strat = "・戦略的入札" if row.get("strategic") else ""
            base = f"入札予約（{row['snipe_seconds']}秒前{strat}）"
    if row.get("strategic_active"):
        base = "戦略的入札中"
    if row["our_state"] == "failed" and row.get("deferred") \
            and row["rule_enabled"] and row["cap_amount"]:
        base = f"第2入札でリトライ待機（{row['second_snipe_seconds']}秒前）"
    if row["item_status"] and row["item_status"] != "open" and row["our_state"] in ("won", "lost"):
        base += "・終了"
    return base


def decide_snipe_action(price, bids, cap, snipe_seconds,
                        second_snipe_seconds, deferred):
    """What to do when a bid moment arrives.

    'bid' now, 'defer' to the second bid time (nobody has bid yet, so
    stay under the radar), or 'skip_over_cap'.
    """
    if price is not None and cap is not None and price > cap:
        return "skip_over_cap"
    if deferred:
        return "bid"
    if bids and bids >= 1:
        return "bid"
    if second_snipe_seconds >= snipe_seconds:
        return "bid"  # second time is not actually later; no deferral
    return "defer"


# ---------------------------------------------------------------- screens

def parse_filter(text):
    """'foo bar -baz' -> positives [foo, bar], negatives [baz]."""
    positives, negatives = [], []
    for tok in (text or "").split():
        if tok.startswith("-") and len(tok) > 1:
            negatives.append(tok[1:].lower())
        elif tok != "-":
            positives.append(tok.lower())
    return positives, negatives


def title_matches(title, positives, negatives):
    t = (title or "").lower()
    return all(p in t for p in positives) and not any(n in t for n in negatives)


class AddScreen(ModalScreen):
    """Paste an auction URL (or ID) to start watching it."""

    def compose(self) -> ComposeResult:
        with Vertical(id="add-box"):
            yield Label("監視する商品のURLを入力してください")
            yield Input(placeholder="https://auctions.yahoo.co.jp/jp/auction/...",
                        id="url-input")
            with Horizontal():
                yield Button("追加", id="add-ok", variant="primary")
                yield Button("キャンセル", id="add-cancel")
            yield Label("", id="add-error")

    def on_mount(self):
        self.query_one("#url-input", Input).focus()

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id == "add-cancel":
            self.dismiss(None)
        elif event.button.id == "add-ok":
            self._submit()

    def on_input_submitted(self, event: Input.Submitted):
        self._submit()

    def _submit(self):
        url = self.query_one("#url-input", Input).value
        auction_id = yahoo.auction_id_from_url(url)
        if not auction_id:
            self.query_one("#add-error", Label).update("URLからオークションIDを読み取れませんでした")
            return
        self.dismiss(auction_id)


class ConfirmScreen(ModalScreen):
    def __init__(self, message: str):
        super().__init__()
        self._message = message

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Label(self._message)
            with Horizontal():
                yield Button("実行", id="cf-ok", variant="error")
                yield Button("キャンセル", id="cf-cancel")

    def on_button_pressed(self, event: Button.Pressed):
        self.dismiss(event.button.id == "cf-ok")


class BulkRuleScreen(ModalScreen):
    """Set one bid rule (cap, seconds before end, enabled) for many items."""

    def __init__(self, count: int, cap=None, seconds=DEFAULT_SNIPE_SECONDS,
                 enabled=True, second=DEFAULT_SECOND_SNIPE_SECONDS,
                 strategic=False):
        super().__init__()
        self._count = count
        self._cap = cap
        self._seconds = seconds
        self._enabled = enabled
        self._second = second
        self._strategic = strategic

    def compose(self) -> ComposeResult:
        with Vertical(id="rule-box"):
            yield Label(f"{self._count} 件の商品に入札条件を設定します")
            yield Label("上限金額（円）: 終了直前にこの金額で1回だけ入札")
            yield Input(value="" if self._cap is None else str(self._cap),
                        id="rule-cap", type="integer")
            yield Label("終了の何秒前に入札するか")
            yield Input(value=str(self._seconds), id="rule-seconds",
                        type="integer")
            yield Label("第2入札: その時点で未入札なら、終了の何秒前に回すか")
            yield Input(value=str(self._second), id="rule-second",
                        type="integer")
            with Horizontal():
                yield Label("この条件を有効にする")
                yield Switch(value=self._enabled, id="rule-enabled")
            with Horizontal():
                yield Label("戦略的入札にする")
                yield Switch(value=self._strategic, id="rule-strategic")
            with Horizontal():
                yield Button("設定", id="rule-ok", variant="primary")
                yield Button("キャンセル", id="rule-cancel")
            yield Label("", id="rule-error")

    def on_mount(self):
        self.query_one("#rule-cap", Input).focus()

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id == "rule-cancel":
            self.dismiss(None)
        elif event.button.id == "rule-ok":
            self._submit()

    def on_input_submitted(self, event: Input.Submitted):
        self._submit()

    def _submit(self):
        cap_raw = self.query_one("#rule-cap", Input).value.strip()
        sec_raw = self.query_one("#rule-seconds", Input).value.strip()
        enabled = self.query_one("#rule-enabled", Switch).value
        error = self.query_one("#rule-error", Label)
        try:
            cap = int(cap_raw)
            if cap <= 0:
                raise ValueError
        except ValueError:
            error.update("上限金額は1以上の整数で入力してください")
            return
        try:
            seconds = int(sec_raw)
            if seconds <= 0:
                raise ValueError
        except ValueError:
            error.update("秒数は1以上の整数で入力してください")
            return
        second_raw = self.query_one("#rule-second", Input).value.strip()
        try:
            second = int(second_raw)
            if second <= 0:
                raise ValueError
        except ValueError:
            error.update("第2入札の秒数は1以上の整数で入力してください")
            return
        strategic = self.query_one("#rule-strategic", Switch).value
        self.dismiss((cap, seconds, second, enabled, strategic))


class ManualBidScreen(ModalScreen):
    """Enter an arbitrary amount and bid on one item right away.

    Independent of the item's bid rule: it works on items that are only
    registered for watching (no rule set), and the amount entered here
    does not change the saved rule. Dismisses with the amount (int) or
    None when cancelled; the caller shows the final confirmation.
    """

    def __init__(self, row, prefill=None):
        super().__init__()
        self._row = row
        self._prefill = prefill

    def compose(self) -> ComposeResult:
        row = self._row
        with Vertical(id="manual-bid-box"):
            yield Label(f"手動入札: {(row['title'] or row['auction_id'])[:40]}")
            yield Label(
                f"現在価格: {fmt_price(row['price'])} / 入札数: "
                f"{row['bids'] if row['bids'] is not None else '-'} / "
                f"終了: {fmt_end(row['end_time'])}")
            if row["our_max"]:
                yield Label(f"自分の現在の上限: {fmt_price(row['our_max'])}")
            with Horizontal(classes="form-row"):
                yield Label("入札金額（円）")
                yield Input(id="mb-amount", restrict=r"[0-9]*",
                            placeholder="自分の上限として入れる金額")
            with Horizontal():
                yield Button("入札確認へ", id="mb-ok", variant="primary")
                yield Button("キャンセル", id="mb-cancel")
            yield Label("", id="mb-error")

    def on_mount(self):
        inp = self.query_one("#mb-amount", Input)
        if self._prefill:
            inp.value = str(self._prefill)
        inp.focus()

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id == "mb-cancel":
            self.dismiss(None)
        elif event.button.id == "mb-ok":
            self._submit()

    def on_input_submitted(self, event: Input.Submitted):
        self._submit()

    def _submit(self):
        raw = self.query_one("#mb-amount", Input).value.strip()
        if not raw.isdigit() or int(raw) <= 0:
            self.query_one("#mb-error", Label).update(
                "金額（正の整数）を入力してください")
            return
        self.dismiss(int(raw))


class DetailScreen(Screen):
    BINDINGS = [("escape", "back", "戻る")]

    def __init__(self, auction_id: str):
        super().__init__()
        self.auction_id = auction_id

    def compose(self) -> ComposeResult:
        yield Header()
        with VerticalScroll(id="detail-scroll"):
            yield Static("", id="detail-title")
            yield Static("", id="detail-facts")
            yield Label("■ 入札条件")
            with Horizontal(classes="form-row"):
                yield Label("上限金額（円）")
                yield Input(id="cap-input", restrict=r"[0-9]*")
            with Horizontal(classes="form-row"):
                yield Label("終了の何秒前に入札")
                yield Input(id="snipe-input", restrict=r"[0-9]*")
            with Horizontal(classes="form-row"):
                yield Label("第2入札（未入札時）秒前")
                yield Input(id="second-input", restrict=r"[0-9]*")
            with Horizontal(classes="form-row"):
                yield Label("入札予約を有効化")
                yield Switch(id="rule-switch")
            with Horizontal(classes="form-row"):
                yield Label("戦略的入札")
                yield Switch(id="strat-switch")
            with Horizontal(classes="form-row"):
                yield Button("条件を保存", id="save-rule", variant="primary")
                yield Button("今すぐ入札", id="bid-now", variant="error")
            yield Static("", id="detail-state")
            yield Label("■ 商品説明")
            yield Static("", id="detail-desc")
        yield Footer()

    def on_mount(self):
        # Form fields are loaded once here; the per-second refresh must not
        # overwrite what the user is editing (incl. the Switch).
        row = self.app.store.get(self.auction_id)
        if row:
            self.query_one("#cap-input", Input).value = \
                str(row["cap_amount"]) if row["cap_amount"] else ""
            self.query_one("#snipe-input", Input).value = str(row["snipe_seconds"])
            self.query_one("#second-input", Input).value = \
                str(row["second_snipe_seconds"])
            self.query_one("#rule-switch", Switch).value = bool(row["rule_enabled"])
            self.query_one("#strat-switch", Switch).value = bool(row["strategic"])
        self.refresh_from_store()

    def refresh_from_store(self):
        row = self.app.store.get(self.auction_id)
        if not row:
            return
        self.query_one("#detail-title", Static).update(f"[b]{row['title'] or ''}[/b]")
        facts = (
            f"現在価格: {fmt_price(row['price'])} / 入札数: {row['bids'] if row['bids'] is not None else '-'}"
            f" / 終了: {fmt_end(row['end_time'])}（残り {fmt_remaining(row['end_time'])}）"
            f" / 出品者: {row['seller'] or '-'} / 自動延長: {'あり' if row['auto_ext'] else 'なし'}"
            f"\nURL: {row['url']}")
        self.query_one("#detail-facts", Static).update(facts)
        state = f"状態: {state_label(row)}"
        if row["our_max"]:
            state += f" / 自分の上限: {fmt_price(row['our_max'])}"
        if row["note"]:
            state += f"\nメモ: {row['note']}"
        self.query_one("#detail-state", Static).update(state)
        self.query_one("#detail-desc", Static).update(row["description"] or "（説明未取得）")

    def action_back(self):
        self.app.pop_screen()

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id == "save-rule":
            self._save_rule()
        elif event.button.id == "bid-now":
            self._bid_now()

    def _save_rule(self):
        cap_raw = self.query_one("#cap-input", Input).value.strip()
        snipe_raw = self.query_one("#snipe-input", Input).value.strip()
        second_raw = self.query_one("#second-input", Input).value.strip()
        cap = int(cap_raw) if cap_raw.isdigit() else None
        snipe = int(snipe_raw) if snipe_raw.isdigit() else DEFAULT_SNIPE_SECONDS
        second = int(second_raw) if second_raw.isdigit() \
            else DEFAULT_SECOND_SNIPE_SECONDS
        enabled = self.query_one("#rule-switch", Switch).value
        strategic = self.query_one("#strat-switch", Switch).value
        if enabled and not cap:
            self.app.notify("有効化には上限金額が必要です", severity="error")
            return
        self.app.store.set_rule(self.auction_id, cap, max(0, snipe), enabled,
                                second_snipe_seconds=max(1, second),
                                strategic=strategic)
        self.app.notify("入札条件を保存しました")
        self.refresh_from_store()

    def _bid_now(self):
        # Manual bid with an arbitrary amount (the rule form's cap is
        # only a prefill; bidding here does not change the saved rule).
        cap_raw = self.query_one("#cap-input", Input).value.strip()
        row = self.app.store.get(self.auction_id)
        prefill = int(cap_raw) if cap_raw.isdigit() else (
            row["cap_amount"] if row else None)
        self.app.prompt_manual_bid(self.auction_id, prefill=prefill)


# ---------------------------------------------------------------- app

class WatchApp(App):
    CSS = """
    #add-box, #confirm-box, #rule-box, #manual-bid-box { width: 70; padding: 1 2; border: solid $accent; background: $surface; }
    .form-row { height: 3; margin: 0 0 1 0; }
    .form-row Label { width: 22; padding-top: 1; }
    .form-row Input { width: 24; }
    #detail-desc { padding: 1; border: solid $panel; }
    DataTable { height: 1fr; }
    """
    BINDINGS = [
        ("a", "add", "追加"),
        ("/", "focus_filter", "絞り込み"),
        ("space", "toggle_select", "選択切替"),
        ("A", "select_all_visible", "表示中を全選択"),
        ("x", "clear_select", "選択解除"),
        ("d", "remove", "削除"),
        ("b", "bulk_rule", "入札条件"),
        ("i", "manual_bid", "手動入札"),
        ("r", "refresh_now", "更新"),
        ("q", "quit", "終了"),
    ]

    def __init__(self):
        super().__init__()
        self.store = Store()
        self._next_poll = {}     # auction_id -> monotonic time
        self._busy = set()       # auction_id with an in-flight fetch/bid
        self._strat_running = set()  # auction_id in a strategic-bid run
        self._table_keys = set()
        self._selected = set()   # auction_ids checked for bulk operations
        self._filter_text = ""
        self._visible_ids = []
        self._started = False
        self._session = None       # resident headless browser (fast bids)
        self._relay_ok = False
        self._login_state = None   # True/False once checked, None = unknown
        self._last_login_check = 0.0

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Input(id="filter",
                    placeholder="絞り込み: 単語をスペース区切り（AND）/ -単語 で除外  例: foo bar -baz")
        yield DataTable(id="items")
        yield Static("", id="status-line")
        yield Footer()

    def on_mount(self):
        table = self.query_one("#items", DataTable)
        table.add_columns("選", "商品名", "現在価格", "終了予定", "残り", "入札数", "上限", "状態")
        table.cursor_type = "row"
        self._table = table
        table.focus()
        self._status_line = self.query_one("#status-line", Static)
        self.run_worker(self._startup(), exclusive=False)
        self.set_interval(TICK_SECONDS, self._tick)
        self.refresh_table()

    async def _startup(self):
        ok = await asyncio.to_thread(ensure_relay)
        self._relay_ok = ok
        self._started = True
        self._update_status_line()
        for row in self.store.all_items():
            self._next_poll[row["auction_id"]] = 0  # fetch immediately
        if ok and not os.environ.get("YAHOO_TOOL_NO_SESSION"):
            self._session = BrowserSession()
            await self._session.start()
            self._update_status_line()
            await self._check_login(force=True)

    def _update_status_line(self):
        parts = ["中継: 稼働中" if self._relay_ok else "中継: 起動失敗（取得・入札不可）"]
        if self._session is not None:
            if self._session.ready:
                parts.append("ブラウザ常駐: 稼働中（高速入札）")
            elif self._session.failed:
                parts.append("ブラウザ常駐: 失敗（低速入札のみ）")
            else:
                parts.append("ブラウザ常駐: 起動中")
            if self._session.ready:
                if self._login_state is True:
                    parts.append("ログイン: OK")
                elif self._login_state is False:
                    parts.append("ログイン: 切れています（要再ログイン）")
                else:
                    parts.append("ログイン: 未確認")
        try:
            self._status_line.update(" / ".join(parts))
        except Exception:
            pass

    async def _check_login(self, force=False):
        """Refresh the cached login state via the resident session.

        A bid cannot be re-authenticated automatically (SMS/email codes
        need Yamada), so the defence is early detection: warn as soon as
        the session is found dead, long before any snipe moment.
        """
        session = self._session
        if session is None or not session.ready:
            return
        now = time.monotonic()
        if not force and now - self._last_login_check < LOGIN_CHECK_INTERVAL:
            return
        self._last_login_check = now
        rows = self.store.all_items()
        if not rows:
            return
        result = await session.check_login(rows[0]["auction_id"])
        if result is None:
            return
        was = self._login_state
        self._login_state = result
        if result is False and was is not False:
            self.notify(
                "Yahoo!ログインが切れています。このままでは入札できません。"
                "入札時刻までに再ログインが必要です",
                severity="error", timeout=20)
        self._update_status_line()

    def _login_check_due(self):
        if self._session is None or not self._session.ready:
            return False
        interval = LOGIN_CHECK_INTERVAL
        now = datetime.now(timezone.utc)
        for row in self.store.all_items():
            if (not row["rule_enabled"]
                    or row["our_state"] not in ("idle", "deferred")):
                continue
            end = parse_dt(row["end_time"])
            if end and 0 <= (end - now).total_seconds() <= \
                    (row["snipe_seconds"] or 0) + 900:
                interval = LOGIN_CHECK_INTERVAL_NEAR
                break
        return time.monotonic() - self._last_login_check >= interval

    async def on_unmount(self):
        if self._session is not None:
            await self._session.close()

    # ------------------------------------------------------------ table

    def _row_cells(self, row):
        return (
            "✓" if row["auction_id"] in self._selected else "",
            (row["title"] or row["auction_id"])[:44],
            fmt_price(row["price"]),
            fmt_end(row["end_time"]),
            fmt_remaining(row["end_time"]),
            str(row["bids"]) if row["bids"] is not None else "-",
            fmt_price(row["cap_amount"]),
            state_label(row),
        )

    def refresh_table(self):
        # Use the widget reference captured at mount: query_one would search
        # the *active* screen and fail while a modal/detail screen is open.
        table = getattr(self, "_table", None)
        if table is None:
            return
        all_rows = self.store.all_items()
        positives, negatives = parse_filter(self._filter_text)
        rows = [r for r in all_rows
                if title_matches(r["title"], positives, negatives)]
        self._visible_ids = [r["auction_id"] for r in rows]
        self._filter_counts = (len(rows), len(all_rows))
        seen = set()
        col_keys = [c.key for c in table.columns.values()]
        for row in rows:
            key = row["auction_id"]
            seen.add(key)
            cells = self._row_cells(row)
            if key in self._table_keys:
                for ck, val in zip(col_keys, cells):
                    table.update_cell(key, ck, val)
            else:
                table.add_row(*cells, key=key)
                self._table_keys.add(key)
        for key in list(self._table_keys - seen):
            try:
                table.remove_row(key)
            except Exception:
                pass
            self._table_keys.discard(key)
        # Prune selections of items deleted from the store, but keep
        # selections of items merely hidden by the filter.
        self._selected &= {r["auction_id"] for r in all_rows}
        self._update_selection_display()
        # Keep rows sorted by end time (store returns them in that order);
        # if auto-extension changed the order, rebuild the table rows.
        desired = [r["auction_id"] for r in rows]
        current = [k.value for k in table.rows]
        if current != desired:
            cursor_key = None
            if table.cursor_row is not None and current:
                try:
                    cursor_key = current[table.cursor_row]
                except Exception:
                    cursor_key = None
            by_id = {r["auction_id"]: r for r in rows}
            table.clear()
            self._table_keys = set()
            for aid in desired:
                table.add_row(*self._row_cells(by_id[aid]), key=aid)
                self._table_keys.add(aid)
            if cursor_key in desired:
                table.move_cursor(row=desired.index(cursor_key))

    # ------------------------------------------------------------ actions

    def action_add(self):
        if not self._on_list_screen():
            return

        def after(auction_id):
            if auction_id:
                self.run_worker(self._add_item(auction_id), exclusive=False)
        self.push_screen(AddScreen(), after)

    async def _add_item(self, auction_id):
        if self.store.get(auction_id):
            self.notify("すでに追加されています")
            return
        try:
            item = await asyncio.to_thread(yahoo.fetch_item, auction_id)
        except Exception as e:
            self.notify(f"商品情報を取得できませんでした: {e}", severity="error")
            return
        self.store.add_item(item, description=item.get("description", ""))
        self._next_poll[auction_id] = 0
        self.notify(f"追加しました: {item.get('title', auction_id)[:30]}")
        self.refresh_table()

    def _selected_id(self):
        table = getattr(self, "_table", None)
        if table is None:
            return None
        if table.cursor_row is None or table.row_count == 0:
            return None
        try:
            key = table.coordinate_to_cell_key((table.cursor_row, 0)).row_key
            return key.value if hasattr(key, "value") else str(key)
        except Exception:
            return None

    def _on_list_screen(self):
        return not isinstance(self._safe_screen(), (DetailScreen, ModalScreen))

    def _update_selection_display(self):
        parts = []
        if self._filter_text.strip():
            shown, total = getattr(self, "_filter_counts", (0, 0))
            parts.append(f"絞り込み「{self._filter_text.strip()}」: {shown}/{total}件表示")
        n = len(self._selected)
        if n:
            parts.append(f"{n}件選択中（d: まとめて削除 / x: 解除）")
        self.sub_title = " / ".join(parts)

    # ------------------------------------------------------------ filter

    def action_focus_filter(self):
        if not self._on_list_screen():
            return
        self.query_one("#filter", Input).focus()

    def action_select_all_visible(self):
        if not self._on_list_screen():
            return
        self._selected |= set(self._visible_ids)
        self.refresh_table()

    def on_input_changed(self, event: Input.Changed):
        if event.input.id == "filter":
            self._filter_text = event.value
            self.refresh_table()

    def on_input_submitted(self, event: Input.Submitted):
        if event.input.id == "filter":
            self._table.focus()

    def on_key(self, event):
        # Esc while typing in the filter: clear it and return to the table.
        if event.key == "escape" and self._on_list_screen():
            focused = self.focused
            if focused is not None and focused.id == "filter":
                widget = self.query_one("#filter", Input)
                if widget.value:
                    widget.value = ""
                self._table.focus()
                event.stop()

    def action_toggle_select(self):
        if not self._on_list_screen():
            return
        auction_id = self._selected_id()
        if not auction_id:
            return
        if auction_id in self._selected:
            self._selected.discard(auction_id)
        else:
            self._selected.add(auction_id)
        table = self._table
        if table and table.cursor_row is not None \
                and table.cursor_row < table.row_count - 1:
            table.move_cursor(row=table.cursor_row + 1)
        self.refresh_table()

    def action_clear_select(self):
        if not self._on_list_screen():
            return
        self._selected.clear()
        self.refresh_table()

    def _targets(self):
        """Checked items if any, else the cursor row (bulk/single shared)."""
        targets = [r["auction_id"] for r in self.store.all_items()
                   if r["auction_id"] in self._selected]
        if not targets:
            auction_id = self._selected_id()
            if auction_id:
                targets = [auction_id]
        return targets

    def action_bulk_rule(self):
        if not self._on_list_screen():
            return
        targets = self._targets()
        if not targets:
            return
        rows = [self.store.get(aid) for aid in targets]
        caps = {r["cap_amount"] for r in rows}
        secs = {r["snipe_seconds"] for r in rows}
        sec2 = {r["second_snipe_seconds"] for r in rows}
        enab = {bool(r["rule_enabled"]) for r in rows}
        strs = {bool(r["strategic"]) for r in rows}
        cap = caps.pop() if len(caps) == 1 else None
        seconds = secs.pop() if len(secs) == 1 else DEFAULT_SNIPE_SECONDS
        second = sec2.pop() if len(sec2) == 1 else DEFAULT_SECOND_SNIPE_SECONDS
        enabled = enab.pop() if len(enab) == 1 else True
        strategic = strs.pop() if len(strs) == 1 else False

        def after(result):
            if result is None:
                return
            new_cap, new_seconds, new_second, new_enabled, new_strat = result
            for aid in targets:
                self.store.set_rule(aid, new_cap, new_seconds, new_enabled,
                                    second_snipe_seconds=new_second,
                                    strategic=new_strat)
            self.notify(
                f"{len(targets)} 件に入札条件を設定しました: "
                f"上限 {new_cap:,}円 / 終了 {new_seconds} 秒前"
                f"（未入札時は {new_second} 秒前）/ "
                f"{'有効' if new_enabled else '無効'}"
                f"{' / 戦略的入札' if new_strat else ''}")
            self.refresh_table()
        self.push_screen(
            BulkRuleScreen(len(targets), cap,
                           seconds or DEFAULT_SNIPE_SECONDS, enabled,
                           second or DEFAULT_SECOND_SNIPE_SECONDS,
                           strategic), after)

    def action_manual_bid(self):
        if not self._on_list_screen():
            return
        auction_id = self._selected_id()
        if auction_id:
            self.prompt_manual_bid(auction_id)

    def prompt_manual_bid(self, auction_id, prefill=None):
        """Manual bid flow: amount dialog -> confirmation -> bid.

        Works regardless of the item's rule (including watch-only items
        with no rule at all) and never modifies the saved rule.
        """
        row = self.store.get(auction_id)
        if not row:
            return
        if row["item_status"] and row["item_status"] != "open":
            self.notify("終了した商品には入札できません", severity="error")
            return
        if prefill is None:
            prefill = row["cap_amount"]

        def after_amount(amount):
            if amount is None:
                return

            def after_confirm(ok):
                if ok:
                    self.engine_bid_now(auction_id, amount)
            self.push_screen(
                ConfirmScreen(
                    f"{amount:,}円 で入札します（この金額が自分の上限になります）\n"
                    f"現在価格: {fmt_price(row['price'])} / "
                    f"商品: {(row['title'] or auction_id)[:32]}"),
                after_confirm)
        self.push_screen(ManualBidScreen(row, prefill=prefill), after_amount)

    def action_remove(self):
        if not self._on_list_screen():
            return
        targets = self._targets()
        if not targets:
            return
        if len(targets) == 1:
            row = self.store.get(targets[0])
            title = (row["title"] or targets[0])[:40] if row else targets[0]
            message = f"この商品の監視をやめますか？\n{title}"
        else:
            names = []
            for aid in targets[:5]:
                row = self.store.get(aid)
                names.append("・" + ((row["title"] or aid)[:30] if row else aid))
            if len(targets) > 5:
                names.append(f"・ほか {len(targets) - 5} 件")
            message = f"選択した {len(targets)} 件の監視をやめますか？\n" + "\n".join(names)

        def after(ok):
            if ok:
                for aid in targets:
                    self.store.remove(aid)
                    self._next_poll.pop(aid, None)
                    self._selected.discard(aid)
                self.notify(f"{len(targets)} 件を削除しました")
                self.refresh_table()
        self.push_screen(ConfirmScreen(message), after)

    def action_refresh_now(self):
        if not self._on_list_screen():
            return
        for row in self.store.all_items():
            self._next_poll[row["auction_id"]] = 0
        self.notify("全商品を更新します")

    def on_data_table_row_selected(self, event: DataTable.RowSelected):
        key = event.row_key
        auction_id = key.value if hasattr(key, "value") else str(key)
        if auction_id:
            self.push_screen(DetailScreen(auction_id))

    # ------------------------------------------------------------ engine

    def engine_bid_now(self, auction_id, cap):
        if auction_id in self._busy or auction_id in self._strat_running:
            self.notify("処理中です")
            return
        self._busy.add(auction_id)
        self.run_worker(self._do_bid(auction_id, cap), exclusive=False)

    async def _place_bid_any(self, auction_id, cap):
        """Fast API bid via the resident browser when available; the UI
        flow is the fallback (on the resident context if there is one,
        because the profile dir cannot be opened by two browsers)."""
        session = self._session
        if session is not None and not session.failed:
            # wait briefly if the resident browser is still starting
            for _ in range(20):
                if session.ready or session.failed:
                    break
                await asyncio.sleep(0.5)
        if session is not None and session.ready:
            result = await session.place_bid_fast(auction_id, cap)
            if not result.pop("fallback", False):
                return result
            return await session.place_bid_ui(auction_id, cap)
        return await asyncio.to_thread(bidder.place_bid_sync, auction_id, cap)

    async def _do_bid(self, auction_id, cap):
        prev = self.store.get(auction_id)
        prev_state = prev["our_state"] if prev else None
        try:
            result = await self._place_bid_any(auction_id, cap)
            if result.get("ok"):
                after = result.get("itemAfter") or {}
                bids_at = after.get("bids")
                if result.get("highest"):
                    self.store.set_our_state(
                        auction_id, "bid_placed", our_max=cap,
                        note=f"bids_at_bid={bids_at}")
                    self.notify(f"入札しました（上限 {cap:,}円、最高額）")
                else:
                    self.store.set_our_state(
                        auction_id, "outbid", our_max=cap,
                        note=f"bids_at_bid={bids_at}")
                    self.notify(f"入札しましたが上限 {cap:,}円 を上回られました",
                                severity="warning")
                # observed fields refresh via the next poll (bidder's item
                # snapshot lacks seller etc. and must not overwrite them)
                if (self.store.get(auction_id) or {}).get("deferred"):
                    self.store.set_deferred(auction_id, False)
            else:
                err = result.get("error") or "unknown"
                extra = f"（最低 {result['minBid']:,}円）" if err == "below_minimum_increment" and result.get("minBid") else ""
                row = self.store.get(auction_id)
                # A failed FIRST bid (primary time, or a manual bid at
                # the rule cap) is retried at the second bid time: arm
                # the deferred flag as "second shot pending". A failed
                # second shot is final - no third attempt.
                retry = False
                if row and not row.get("deferred") and row["rule_enabled"] \
                        and row["cap_amount"] == cap:
                    end = parse_dt(row["end_time"])
                    if end:
                        secs_left = (end - datetime.now(
                            timezone.utc)).total_seconds()
                        retry = secs_left > (row["second_snipe_seconds"] or 0)
                if prev_state in ("bid_placed", "outbid"):
                    # A failed additional (manual) bid must not erase an
                    # existing position: keep the state - and with it the
                    # won/lost tracking - and only record the failure.
                    self.store.set_our_state(
                        auction_id, prev_state,
                        note=f"追加の入札に失敗: {err}{extra}（従来の入札は有効）")
                    self.notify(
                        f"入札失敗: {err}{extra}（従来の入札は有効です）",
                        severity="error")
                elif retry:
                    self.store.set_deferred(auction_id, True)
                    self.store.set_our_state(
                        auction_id, "failed",
                        note=f"bid error: {err}{extra}（第2入札時刻に再試行）")
                    self.notify(
                        f"入札失敗: {err}{extra}（第2入札時刻に再試行します）",
                        severity="error")
                else:
                    if row and row.get("deferred"):
                        self.store.set_deferred(auction_id, False)
                    self.store.set_our_state(auction_id, "failed",
                                             note=f"bid error: {err}{extra}")
                    self.notify(f"入札失敗: {err}{extra}", severity="error")
            self._next_poll[auction_id] = 0
        finally:
            self._busy.discard(auction_id)
            self.refresh_table()
            self._refresh_detail_if_open(auction_id)

    async def _snipe_decide(self, auction_id):
        """At the primary bid time, look at fresh data and either bid now
        (someone has already bid) or defer to the second bid time (no
        bids yet: keep the item under the radar a while longer)."""
        if auction_id in self._busy:
            return
        self._busy.add(auction_id)
        try:
            try:
                item = await asyncio.to_thread(yahoo.fetch_item, auction_id)
                self.store.update_observed(auction_id, item)
            except Exception:
                pass  # fall back to the last observed data
            self._finalize_if_closed(auction_id)
            row = self.store.get(auction_id)
            armed = row and (row["our_state"] == "idle" or (
                row["our_state"] == "failed" and row.get("deferred")))
            if not armed or row["item_status"] != "open":
                return
            action = decide_snipe_action(
                row["price"], row["bids"], row["cap_amount"],
                row["snipe_seconds"], row["second_snipe_seconds"],
                bool(row["deferred"]))
            if action == "skip_over_cap":
                if row.get("deferred"):
                    self.store.set_deferred(auction_id, False)
                self.store.set_our_state(
                    auction_id, "skipped_over_cap",
                    note=f"現在価格 {fmt_price(row['price'])} が上限超過")
                self.notify(f"上限超過のため見送り: {(row['title'] or auction_id)[:24]}",
                            severity="warning")
            elif action == "defer":
                self.store.set_deferred(auction_id, True)
                self._next_poll[auction_id] = 0
                self.notify(
                    f"まだ入札がないため第2入札時刻（終了 "
                    f"{row['second_snipe_seconds']} 秒前）まで待機: "
                    f"{(row['title'] or auction_id)[:24]}")
            else:
                self._busy.discard(auction_id)  # engine_bid_now re-checks
                if row.get("strategic") and row["auto_ext"]:
                    self._start_strategic(auction_id, row["cap_amount"])
                else:
                    if row.get("strategic"):
                        self.notify(
                            "自動延長がないため通常入札します"
                            "（戦略的入札は自動延長つき商品専用）",
                            severity="warning")
                    self.engine_bid_now(auction_id, row["cap_amount"])
        finally:
            self._busy.discard(auction_id)
            self.refresh_table()
            self._refresh_detail_if_open(auction_id)

    # ------------------------------------------------ strategic bidding

    def _start_strategic(self, auction_id, cap):
        if auction_id in self._strat_running:
            return
        self._strat_running.add(auction_id)
        self.store.set_strategic_active(auction_id, True)
        self.notify(f"戦略的入札を開始: {(self.store.get(auction_id) or {}).get('title') or auction_id}"[:60])
        self.run_worker(self._run_strategic(auction_id, cap), exclusive=False)

    async def _strat_bid_state(self, auction_id):
        session = self._session
        if session is not None and session.ready and not session.failed:
            return await session.bid_state(auction_id)
        return None

    def _strat_finish_error(self, auction_id, cap, err):
        """Technical failure of a strategic run: same contract as a
        failed ordinary bid (retry at the second bid time when this was
        the primary attempt; an existing position is never erased)."""
        row = self.store.get(auction_id)
        prev_state = row["our_state"] if row else None
        retry = False
        if row and not row.get("deferred") and row["rule_enabled"] \
                and row["cap_amount"] == cap:
            end = parse_dt(row["end_time"])
            if end:
                secs_left = (end - datetime.now(
                    timezone.utc)).total_seconds()
                retry = secs_left > (row["second_snipe_seconds"] or 0)
        if prev_state in ("bid_placed", "outbid"):
            self.store.set_our_state(
                auction_id, prev_state,
                note=f"戦略的入札エラー: {err}（従来の入札は有効）")
            self.notify(f"戦略的入札エラー: {err}（従来の入札は有効です）",
                        severity="error")
        elif retry:
            self.store.set_deferred(auction_id, True)
            self.store.set_our_state(
                auction_id, "failed",
                note=f"戦略的入札エラー: {err}（第2入札時刻に再試行）")
            self.notify(
                f"戦略的入札エラー: {err}（第2入札時刻に再試行します）",
                severity="error")
        else:
            if row and row.get("deferred"):
                self.store.set_deferred(auction_id, False)
            self.store.set_our_state(auction_id, "failed",
                                     note=f"戦略的入札エラー: {err}")
            self.notify(f"戦略的入札エラー: {err}", severity="error")

    def _strat_aborted(self, auction_id):
        row = self.store.get(auction_id)
        return (not row or not row["rule_enabled"]
                or not row.get("strategic") or not row["cap_amount"])

    async def _run_strategic(self, auction_id, cap):
        """Probe-then-decide bidding for one item (see the STRAT_*
        constants). Runs until the fight resolves, the cap is reached,
        the auction closes, or the safety limits hit."""
        started = time.monotonic()
        rounds = 0
        consec_errors = 0
        our_last = (self.store.get(auction_id) or {}).get("our_max") or 0
        try:
            # ---- phase 1: probe the opponent's response pattern
            auto_votes = 0
            reactive_votes = 0
            we_lead = False
            decided = False
            for _ in range(STRAT_PROBE_ROUNDS):
                if self._strat_aborted(auction_id):
                    return
                state = await self._strat_bid_state(auction_id)
                if state is None:
                    self._strat_finish_error(auction_id, cap,
                                             "状態取得に失敗")
                    return
                if state["highest"]:
                    we_lead = True
                    break
                amount = state["nextBid"]
                if amount is None:
                    break
                if amount > cap:
                    self.store.set_our_state(
                        auction_id, "outbid",
                        note=f"戦略的入札: 次の最低額 {amount:,}円 が上限超過")
                    self.notify("戦略的入札: 上限超過のため終了",
                                severity="warning")
                    return
                result = await self._place_bid_any(auction_id, amount)
                rounds += 1
                if not result.get("ok"):
                    err = result.get("error") or "unknown"
                    if err == "auction_not_open":
                        return
                    if err == "below_minimum_increment":
                        continue
                    consec_errors += 1
                    if consec_errors >= STRAT_MAX_CONSEC_ERRORS:
                        self._strat_finish_error(auction_id, cap, err)
                        return
                    await asyncio.sleep(STRAT_PROBE_INTERVAL)
                    continue
                consec_errors = 0
                our_last = amount
                highest = bool(result.get("highest"))
                self.store.set_our_state(
                    auction_id, "bid_placed" if highest else "outbid",
                    our_max=amount,
                    note=f"戦略的入札: プローブ {rounds} 回目 {amount:,}円")
                if amount >= cap:
                    return  # that probe WAS the cap bid; fight is over
                if highest:
                    # Watch briefly: a counter arriving only after a
                    # delay means someone is reacting live.
                    await asyncio.sleep(STRAT_CLASSIFY_WAIT)
                    st2 = await self._strat_bid_state(auction_id)
                    if st2 is not None and not st2["highest"]:
                        reactive_votes += 1
                        decided = True
                        break
                    we_lead = True
                    break
                # Outbid already inside the bid call itself: the answer
                # came from Yahoo's auto-bid, not from a human.
                auto_votes += 1
                await asyncio.sleep(STRAT_PROBE_INTERVAL)
            if not decided and not we_lead and auto_votes \
                    and not reactive_votes:
                # Static auto-bid opponent: dragging the fight out only
                # wastes time and extensions. Fire the cap at once.
                result = await self._place_bid_any(auction_id, cap)
                rounds += 1
                if result.get("ok"):
                    highest = bool(result.get("highest"))
                    self.store.set_our_state(
                        auction_id, "bid_placed" if highest else "outbid",
                        our_max=cap,
                        note="戦略的入札: 自動入札と判定し上限を入札")
                    self.notify(
                        f"戦略的入札: 相手を自動入札と判定、上限 {cap:,}円 を入札"
                        f"（{'最高額' if highest else '上回られました'}）",
                        severity="warning" if not highest else "information")
                elif (result.get("error") or "") == "auction_not_open":
                    return
                else:
                    self._strat_finish_error(
                        auction_id, cap, result.get("error") or "unknown")
                return
            # ---- phase 2: incremental fight / hold the lead
            self.notify("戦略的入札: 小刻みに応戦します")
            while time.monotonic() - started < STRAT_MAX_SECONDS \
                    and rounds < STRAT_MAX_ROUNDS:
                if self._strat_aborted(auction_id):
                    self.store.set_our_state(
                        auction_id,
                        (self.store.get(auction_id) or {})["our_state"],
                        note="戦略的入札: 設定変更のため停止")
                    return
                try:
                    item = await asyncio.to_thread(
                        yahoo.fetch_item, auction_id)
                    self.store.update_observed(auction_id, item)
                    if item.get("status") not in (None, "open"):
                        self._next_poll[auction_id] = 0
                        return
                except Exception:
                    pass  # keep fighting on the preview API alone
                state = await self._strat_bid_state(auction_id)
                if state is None:
                    consec_errors += 1
                    if consec_errors >= STRAT_MAX_CONSEC_ERRORS:
                        self._strat_finish_error(auction_id, cap,
                                                 "状態取得に失敗")
                        return
                    await asyncio.sleep(STRAT_ROUND_INTERVAL)
                    continue
                consec_errors = 0
                if state["highest"]:
                    await asyncio.sleep(STRAT_ROUND_INTERVAL)
                    continue
                amount = state["nextBid"]
                if amount is None or amount <= our_last:
                    await asyncio.sleep(STRAT_ROUND_INTERVAL)
                    continue
                if amount > cap:
                    self.store.set_our_state(
                        auction_id, "outbid",
                        note=f"戦略的入札: 次の最低額 {amount:,}円 が上限超過")
                    self.notify("戦略的入札: 上限に到達、応戦を終了",
                                severity="warning")
                    return
                result = await self._place_bid_any(auction_id, amount)
                rounds += 1
                if not result.get("ok"):
                    err = result.get("error") or "unknown"
                    if err == "auction_not_open":
                        self._next_poll[auction_id] = 0
                        return
                    if err != "below_minimum_increment":
                        consec_errors += 1
                        if consec_errors >= STRAT_MAX_CONSEC_ERRORS:
                            self._strat_finish_error(auction_id, cap, err)
                            return
                    await asyncio.sleep(STRAT_ROUND_INTERVAL)
                    continue
                consec_errors = 0
                our_last = amount
                highest = bool(result.get("highest"))
                self.store.set_our_state(
                    auction_id, "bid_placed" if highest else "outbid",
                    our_max=amount,
                    note=f"戦略的入札: {rounds} 回目 {amount:,}円")
                if amount >= cap:
                    return
                await asyncio.sleep(STRAT_ROUND_INTERVAL)
            self.store.set_our_state(
                auction_id,
                (self.store.get(auction_id) or {}).get("our_state")
                or "bid_placed",
                note="戦略的入札: 安全上限（時間/回数）に達したため監視終了")
            self.notify("戦略的入札: 安全上限に達したため終了",
                        severity="warning")
        finally:
            self.store.set_strategic_active(auction_id, False)
            self._strat_running.discard(auction_id)
            self._busy.discard(auction_id)
            self._next_poll[auction_id] = 0
            self.refresh_table()
            self._refresh_detail_if_open(auction_id)

    def _safe_screen(self):
        try:
            return self.screen
        except Exception:
            return None  # during shutdown the stack may already be gone

    def _refresh_detail_if_open(self, auction_id):
        screen = self._safe_screen()
        if isinstance(screen, DetailScreen) and screen.auction_id == auction_id:
            screen.refresh_from_store()

    async def _poll_item(self, auction_id):
        if auction_id in self._busy or auction_id in self._strat_running:
            return
        self._busy.add(auction_id)
        try:
            item = await asyncio.to_thread(yahoo.fetch_item, auction_id)
            self.store.update_observed(auction_id, item)
            if item.get("description"):
                row = self.store.get(auction_id)
                if row and not row["description"]:
                    self.store.set_description(auction_id, item["description"])
            self._finalize_if_closed(auction_id)
            # Note: bids are placed ONLY at the primary or second bid
            # time. Even if someone bids while we are deferred, we do
            # not react early: fixed timings leave rivals less time to
            # think. Polls in the deferred window are only for watching.
        except Exception:
            pass  # transient fetch failure: retried at next due time
        finally:
            self._busy.discard(auction_id)
            row = self.store.get(auction_id)
            if row:
                self._next_poll[auction_id] = time.monotonic() + self._poll_interval(row)
            self.refresh_table()
            self._refresh_detail_if_open(auction_id)

    def _poll_interval(self, row) -> float:
        # Once the primary bid time has passed (deferred waiting) and
        # after we have bid, poll on the short cadence: 10% of the
        # remaining time, at least every 10 seconds.
        if (row.get("deferred") and row["our_state"] in ("idle", "failed")) \
                or row["our_state"] in ("bid_placed", "outbid"):
            end = parse_dt(row["end_time"])
            if end:
                remaining = (end - datetime.now(timezone.utc)).total_seconds()
                if remaining > 0:
                    return max(10.0, remaining * 0.1)
            return 10.0
        return float(POLL_IDLE_SECONDS)

    def _finalize_if_closed(self, auction_id):
        row = self.store.get(auction_id)
        if not row:
            return
        end = parse_dt(row["end_time"])
        now = datetime.now(timezone.utc)
        closed = bool(row["item_status"] and row["item_status"] != "open") or (
            end is not None and (now - end).total_seconds() > 120)
        if not closed:
            return
        if row["our_state"] == "bid_placed":
            m = re.search(r"bids_at_bid=(\d+)", row["note"] or "")
            if m and row["bids"] is not None and int(m.group(1)) == row["bids"]:
                self.store.set_our_state(auction_id, "won",
                                         note=f"落札（最終価格 {fmt_price(row['price'])}）")
            else:
                self.store.set_our_state(auction_id, "lost",
                                         note="終了時に上回られていました")
        elif row["our_state"] == "outbid":
            self.store.set_our_state(auction_id, "lost",
                                     note="上限を上回られ落札できず")
        elif row.get("deferred") and row["our_state"] == "idle":
            self.store.set_deferred(auction_id, False)
            self.store.set_our_state(
                auction_id, "lost",
                note="未入札のまま終了（第2入札は実行されず）")
        elif row.get("deferred") and row["our_state"] == "failed":
            self.store.set_deferred(auction_id, False)
            self.store.set_our_state(
                auction_id, "failed",
                note="終了（第2入札での再試行は実行されず）")
        self._next_poll[auction_id] = time.monotonic() + 3600

    async def _tick(self):
        if not self._started:
            return
        if self._login_check_due():
            self.run_worker(self._check_login(force=True), exclusive=False)
        now_mono = time.monotonic()
        now = datetime.now(timezone.utc)
        for row in self.store.all_items():
            aid = row["auction_id"]
            end = parse_dt(row["end_time"])
            # resume a strategic run interrupted by an app restart
            if (row["rule_enabled"] and row["cap_amount"]
                    and row.get("strategic") and row.get("strategic_active")
                    and row["item_status"] == "open"
                    and aid not in self._strat_running
                    and aid not in self._busy):
                self._start_strategic(aid, row["cap_amount"])
                continue
            # snipe trigger: idle items, plus failed items whose second
            # bid time is armed as a retry
            snipe_armed = row["our_state"] == "idle" or (
                row["our_state"] == "failed" and row.get("deferred"))
            if (row["rule_enabled"] and row["cap_amount"]
                    and snipe_armed
                    and row["item_status"] == "open" and end
                    and aid not in self._busy):
                eff_seconds = row["second_snipe_seconds"] if row["deferred"] \
                    else row["snipe_seconds"]
                due_in = (end - now).total_seconds() - eff_seconds
                if due_in <= 0:
                    # Both bid times decide on fresh data. At the second
                    # time the decision always bids (unless the price is
                    # already over the cap) - including retrying a first
                    # bid that failed, so a transient failure at the
                    # primary time no longer loses the auction.
                    self.run_worker(self._snipe_decide(aid), exclusive=False)
                    continue
            # regular / post-bid polling
            if self._next_poll.get(aid, 0) <= now_mono and aid not in self._busy:
                if row["our_state"] not in ("won", "lost"):
                    self.run_worker(self._poll_item(aid), exclusive=False)
        self.refresh_table()
        screen = self._safe_screen()
        if isinstance(screen, DetailScreen):
            screen.refresh_from_store()


if __name__ == "__main__":
    WatchApp().run()
