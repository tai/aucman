"""Pilot test: multi-select with Space, bulk delete with confirmation."""
import asyncio
import os as _os
_os.environ.setdefault("YAHOO_TOOL_NO_SESSION", "1")  # these tests do not bid via the resident browser
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import WatchApp, ConfirmScreen
from store import Store
from textual.widgets import DataTable

DUMMIES = ("y1111111111", "y2222222222", "y3333333333")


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
    seed(store, DUMMIES[0], 1, "bulk A")
    seed(store, DUMMIES[1], 2, "bulk B")
    seed(store, DUMMIES[2], 3, "bulk C")

    app = WatchApp()
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.pause(1.5)
        table = app.query_one("#items", DataTable)

        def row_of(aid):
            return [k.value for k in table.rows].index(aid)

        # select A and B with space (cursor advances after each toggle)
        table.move_cursor(row=row_of(DUMMIES[0]))
        await pilot.press("space")
        await pilot.pause(0.3)
        assert table.get_cell_at((row_of(DUMMIES[0]), 0)) == "✓"
        # cursor should now be on B
        await pilot.press("space")
        await pilot.pause(0.3)
        assert table.get_cell_at((row_of(DUMMIES[1]), 0)) == "✓"
        assert table.get_cell_at((row_of(DUMMIES[2]), 0)) == ""
        assert len(app._selected) == 2, app._selected
        print("multi-select OK, subtitle:", app.sub_title)
        assert "2件選択中" in app.sub_title

        # toggle A off again, then back on
        table.move_cursor(row=row_of(DUMMIES[0]))
        await pilot.press("space")
        await pilot.pause(0.3)
        assert len(app._selected) == 1
        table.move_cursor(row=row_of(DUMMIES[0]))
        await pilot.press("space")
        await pilot.pause(0.3)
        assert len(app._selected) == 2
        print("toggle off/on OK")

        # bulk delete: d -> confirm -> cancel keeps both
        await pilot.press("d")
        await pilot.pause(0.5)
        assert isinstance(app.screen, ConfirmScreen), type(app.screen)
        await pilot.click("#cf-cancel")
        await pilot.pause(0.5)
        assert store.get(DUMMIES[0]) and store.get(DUMMIES[1])
        print("bulk cancel OK")

        # d -> confirm -> OK removes A and B, keeps C and the real item
        await pilot.press("d")
        await pilot.pause(0.5)
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.click("#cf-ok")
        await pilot.pause(0.5)
        assert store.get(DUMMIES[0]) is None and store.get(DUMMIES[1]) is None
        assert store.get(DUMMIES[2]) is not None
        assert len(app._selected) == 0
        print("bulk delete OK")

        # x clears selection
        table.move_cursor(row=row_of(DUMMIES[2]))
        await pilot.press("space")
        await pilot.pause(0.3)
        assert len(app._selected) == 1
        await pilot.press("x")
        await pilot.pause(0.3)
        assert len(app._selected) == 0
        print("clear selection OK")

    store.remove(DUMMIES[2])
    print("BULK TESTS PASSED")


asyncio.run(main())
