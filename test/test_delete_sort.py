"""Pilot test: delete requires confirmation; list order follows end_time."""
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


def seed(store, aid, end_offset_days, title):
    end = (datetime.now(timezone.utc) + timedelta(days=end_offset_days)).isoformat()
    store.add_item({"auctionId": aid, "url": f"https://auctions.yahoo.co.jp/jp/auction/{aid}",
                    "title": title, "seller": "s", "price": 100, "bids": 0,
                    "biddersNum": 0, "endTime": end, "status": "open",
                    "isAutomaticExtension": True}, description="desc")
    return end


async def main():
    store = Store()
    # clean slate for dummy items
    for aid in ("x1111111111", "x2222222222"):
        store.remove(aid)
    seed(store, "x2222222222", 5, "LATER item")
    seed(store, "x1111111111", 1, "SOONER item")

    app = WatchApp()
    async with app.run_test(size=(110, 32)) as pilot:
        await pilot.pause(1.5)
        table = app.query_one("#items", DataTable)
        keys = [k.value for k in table.rows]
        print("row order:", keys)
        assert keys.index("x1111111111") < keys.index("x2222222222"), keys

        # move x111's end beyond x222 (simulating auto-extension) -> order flips
        new_end = (datetime.now(timezone.utc) + timedelta(days=9)).isoformat()
        item = {"title": "SOONER item", "seller": "s", "price": 100, "bids": 0,
                "biddersNum": 0, "endTime": new_end, "status": "open",
                "isAutomaticExtension": True}
        store.update_observed("x1111111111", item)
        app.refresh_table()
        await pilot.pause(0.3)
        keys = [k.value for k in table.rows]
        print("row order after extension:", keys)
        assert keys.index("x2222222222") < keys.index("x1111111111"), keys

        # delete flow: select x222 row, press d -> confirm screen appears
        table.move_cursor(row=keys.index("x2222222222"))
        await pilot.press("d")
        await pilot.pause(0.5)
        assert isinstance(app.screen, ConfirmScreen), type(app.screen)
        print("confirm screen shown")
        # cancel -> item stays
        await pilot.click("#cf-cancel")
        await pilot.pause(0.5)
        assert store.get("x2222222222") is not None
        print("cancel keeps item OK")
        # again, confirm -> removed
        await pilot.press("d")
        await pilot.pause(0.5)
        assert isinstance(app.screen, ConfirmScreen), type(app.screen)
        await pilot.click("#cf-ok")
        await pilot.pause(0.5)
        assert store.get("x2222222222") is None
        print("confirm removes item OK")

    store.remove("x1111111111")
    print("DELETE/SORT TESTS PASSED")


asyncio.run(main())
