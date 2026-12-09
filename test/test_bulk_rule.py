"""Pilot test: bulk bid-rule setting for selected items (key b)."""
import asyncio
import os as _os
_os.environ.setdefault("YAHOO_TOOL_NO_SESSION", "1")  # these tests do not bid via the resident browser
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import WatchApp, BulkRuleScreen
from store import Store
from textual.widgets import DataTable, Input, Switch

DUMMIES = ("w1111111111", "w2222222222", "w3333333333")


def seed(store, aid, days, title):
    end = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
    store.add_item({"auctionId": aid, "url": f"https://auctions.yahoo.co.jp/jp/auction/{aid}",
                    "title": title, "seller": "s", "price": 100, "bids": 0,
                    "biddersNum": 0, "endTime": end, "status": "open",
                    "isAutomaticExtension": True}, description="desc")


async def main():
    store = Store()
    for aid in DUMMIES:
        store.remove(aid)
    for i, aid in enumerate(DUMMIES):
        seed(store, aid, i + 1, f"rule target {i}")

    app = WatchApp()
    async with app.run_test(size=(110, 36)) as pilot:
        await pilot.pause(1.5)
        table = app.query_one("#items", DataTable)

        def row_of(aid):
            return [k.value for k in table.rows].index(aid)

        # select first two items
        table.move_cursor(row=row_of(DUMMIES[0]))
        await pilot.press("space")
        await pilot.pause(0.2)
        await pilot.press("space")  # cursor advanced to second row
        await pilot.pause(0.3)
        assert app._selected == {DUMMIES[0], DUMMIES[1]}, app._selected

        # b opens the bulk rule modal
        await pilot.press("b")
        await pilot.pause(0.5)
        assert isinstance(app.screen, BulkRuleScreen), type(app.screen)

        # invalid cap first: leave empty -> error, modal stays open
        await pilot.click("#rule-ok")
        await pilot.pause(0.3)
        assert isinstance(app.screen, BulkRuleScreen)
        print("empty-cap validation OK")

        cap_input = app.screen.query_one("#rule-cap", Input)
        cap_input.value = "3000"
        app.screen.query_one("#rule-seconds", Input).value = "45"
        # both items currently share rule_enabled=0, so the switch is
        # prefilled off; turn it on explicitly
        switch = app.screen.query_one("#rule-enabled", Switch)
        assert switch.value is False
        switch.value = True
        await pilot.click("#rule-ok")
        await pilot.pause(0.5)
        assert not isinstance(app.screen, BulkRuleScreen)

        for aid in DUMMIES[:2]:
            r = store.get(aid)
            assert r["cap_amount"] == 3000, r
            assert r["snipe_seconds"] == 45, r
            assert r["rule_enabled"] == 1, r
        r3 = store.get(DUMMIES[2])
        assert r3["cap_amount"] is None and r3["rule_enabled"] == 0, r3
        print("bulk rule applied to selected only OK")

        # single target (no selection): prefill shows existing values,
        # disabling via the switch works
        await pilot.press("x")  # clear selection
        await pilot.pause(0.2)
        table.move_cursor(row=row_of(DUMMIES[0]))
        await pilot.press("b")
        await pilot.pause(0.5)
        assert isinstance(app.screen, BulkRuleScreen)
        assert app.screen.query_one("#rule-cap", Input).value == "3000"
        assert app.screen.query_one("#rule-seconds", Input).value == "45"
        app.screen.query_one("#rule-enabled", Switch).value = False
        await pilot.click("#rule-ok")
        await pilot.pause(0.5)
        r1 = store.get(DUMMIES[0])
        assert r1["rule_enabled"] == 0 and r1["cap_amount"] == 3000, r1
        assert store.get(DUMMIES[1])["rule_enabled"] == 1
        print("single-target prefill + disable OK")

        # cancel leaves values untouched
        table.move_cursor(row=row_of(DUMMIES[1]))
        await pilot.press("b")
        await pilot.pause(0.5)
        app.screen.query_one("#rule-cap", Input).value = "9999"
        await pilot.click("#rule-cancel")
        await pilot.pause(0.3)
        assert store.get(DUMMIES[1])["cap_amount"] == 3000
        print("cancel OK")

    for aid in DUMMIES:
        store.remove(aid)
    print("BULK RULE TESTS PASSED")


asyncio.run(main())
