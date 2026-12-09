"""Headless pilot test for the TUI: seed one item, open the app, check the
list row, open the detail screen, save a rule, and verify the DB."""
import asyncio
import os as _os
_os.environ.setdefault("YAHOO_TOOL_NO_SESSION", "1")  # these tests do not bid via the resident browser
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import yahoo
from app import WatchApp, DetailScreen
from store import Store
from textual.widgets import DataTable, Input, Switch

AID = "j1255454436"


async def main():
    store = Store()
    if not store.get(AID):
        item = yahoo.fetch_item(AID)
        store.add_item(item, description=item.get("description", ""))

    app = WatchApp()
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.pause(2.5)
        table = app.query_one("#items", DataTable)
        assert table.row_count == 1, f"row_count={table.row_count}"
        cell = table.get_cell_at((0, 1))
        assert "Surface Go" in str(cell), cell
        price = table.get_cell_at((0, 2))
        print("list row:", cell, "| price:", price)
        assert "円" in str(price)

        # open detail
        await pilot.press("enter")
        await pilot.pause(1.0)
        assert isinstance(app.screen, DetailScreen), type(app.screen)
        desc = app.screen.query_one("#detail-desc")
        text = str(desc.render())
        assert "現状品" in text, text[:100]
        print("detail description OK:", text[:40].replace("\n", " "))

        # set a rule: cap 5000, 90 seconds, enabled -> save
        app.screen.query_one("#cap-input", Input).value = "5000"
        app.screen.query_one("#snipe-input", Input).value = "90"
        app.screen.query_one("#rule-switch", Switch).value = True
        await pilot.click("#save-rule")
        await pilot.pause(0.5)
        row = store.get(AID)
        assert row["cap_amount"] == 5000 and row["snipe_seconds"] == 90 \
            and row["rule_enabled"] == 1, row
        print("rule saved:", row["cap_amount"], row["snipe_seconds"], row["rule_enabled"])

        # back to list; the seeded item already has a placed bid, so its
        # state label (最高額入札中) takes precedence over the rule label
        await pilot.press("escape")
        await pilot.pause(0.5)
        state = table.get_cell_at((0, 7))
        print("state cell:", state)
        assert "最高額入札中" in str(state), state

        # poll-interval math: idle -> 1800s; bid_placed with 300s left -> 30s
        from app import WatchApp as _W  # noqa
        app2 = WatchApp.__new__(WatchApp)
        from datetime import datetime, timedelta, timezone
        end = (datetime.now(timezone.utc) + timedelta(seconds=300)).isoformat()
        iv = WatchApp._poll_interval(app2, {"our_state": "bid_placed", "end_time": end})
        assert abs(iv - 30.0) < 1.0, iv
        iv2 = WatchApp._poll_interval(app2, {"our_state": "idle", "end_time": end})
        assert iv2 == 1800.0, iv2
        print("poll intervals OK:", iv, iv2)
    print("ALL TUI TESTS PASSED")


asyncio.run(main())
