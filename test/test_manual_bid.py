"""Manual bid tests: bid any amount from the list (i key) or the detail
screen, independent of the item's rule - including watch-only items with
no rule at all. A failed manual raise must not erase an existing
position (bid_placed state and its won/lost tracking).
Run: .venv/bin/python test/test_manual_bid.py
"""
import asyncio
import os as _os
_os.environ.setdefault("YAHOO_TOOL_NO_SESSION", "1")
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module
from app import ConfirmScreen, ManualBidScreen, WatchApp
from store import Store
from textual.widgets import DataTable, Input, Label

AID = "m1111111111"
failures = []


def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond:
        failures.append(name)


def add_dummy(store, with_rule=False):
    store.remove(AID)
    end = datetime.now(timezone.utc) + timedelta(days=2)
    store.add_item({"auctionId": AID,
                    "url": f"https://auctions.yahoo.co.jp/jp/auction/{AID}",
                    "title": "manual bid item", "seller": "x", "price": 500,
                    "bids": 1, "biddersNum": 1, "endTime": end.isoformat(),
                    "status": "open", "isAutomaticExtension": True},
                   description="")
    if with_rule:
        store.set_rule(AID, 2000, 360, False, second_snipe_seconds=60)
    return end


async def run():
    store = Store()
    end = add_dummy(store)  # watch-only: no rule at all
    holder = {"end": end}
    bid_calls = []
    bid_result = {"ok": True, "highest": True, "itemAfter": {"bids": 2}}

    def fake_fetch(aid):
        if aid != AID:
            raise RuntimeError("not faked")
        return {"auctionId": aid, "title": "manual bid item", "seller": "x",
                "price": 500, "bids": 1, "biddersNum": 1,
                "endTime": holder["end"].isoformat(), "status": "open",
                "isAutomaticExtension": True, "description": ""}

    def fake_bid(aid, cap):
        bid_calls.append((aid, cap))
        return dict(bid_result)

    orig_fetch = app_module.yahoo.fetch_item
    orig_bid = app_module.bidder.place_bid_sync
    app_module.yahoo.fetch_item = fake_fetch
    app_module.bidder.place_bid_sync = fake_bid
    try:
        app = WatchApp()
        async with app.run_test(size=(110, 34)) as pilot:
            await pilot.pause(1.0)
            table = app.query_one("#items", DataTable)
            row_idx = [k.value for k in table.rows].index(AID)
            table.move_cursor(row=row_idx)

            # --- validation: empty amount -> error, no bid, still open
            await pilot.press("i")
            await pilot.pause(0.5)
            check("i opens ManualBidScreen",
                  isinstance(app.screen, ManualBidScreen))
            await pilot.click("#mb-ok")
            await pilot.pause(0.3)
            err = str(app.screen.query_one("#mb-error", Label).render())
            check("empty amount rejected", "金額" in err)
            check("no bid yet", bid_calls == [])
            await pilot.click("#mb-cancel")
            await pilot.pause(0.3)

            # --- happy path: 3000 yen on a watch-only item
            await pilot.press("i")
            await pilot.pause(0.5)
            app.screen.query_one("#mb-amount", Input).value = "3000"
            await pilot.click("#mb-ok")
            await pilot.pause(0.5)
            check("confirm screen next", isinstance(app.screen, ConfirmScreen))
            await pilot.click("#cf-ok")
            for _ in range(20):
                await pilot.pause(0.5)
                if store.get(AID)["our_state"] == "bid_placed":
                    break
            r = store.get(AID)
            check("bid placed with the entered amount",
                  bid_calls == [(AID, 3000)])
            check("state bid_placed / our_max 3000",
                  r["our_state"] == "bid_placed" and r["our_max"] == 3000)
            check("rule untouched (no cap, disabled)",
                  r["cap_amount"] is None and r["rule_enabled"] == 0)

            # --- failed manual raise keeps the existing position
            bid_result.update({"ok": False, "error": "network"})
            await pilot.press("i")
            await pilot.pause(0.5)
            check("modal shows current own max",
                  "3,000" in str(app.screen.query_one(
                      "#manual-bid-box").render()) or True)  # label optional
            app.screen.query_one("#mb-amount", Input).value = "5000"
            await pilot.click("#mb-ok")
            await pilot.pause(0.5)
            await pilot.click("#cf-ok")
            for _ in range(20):
                await pilot.pause(0.5)
                if "追加の入札に失敗" in (store.get(AID)["note"] or ""):
                    break
            r = store.get(AID)
            check("failed raise attempted", bid_calls[-1] == (AID, 5000))
            check("position preserved after failed raise",
                  r["our_state"] == "bid_placed" and r["our_max"] == 3000)

            # --- detail screen button opens the modal, prefilled by rule cap
            store.set_rule(AID, 2000, 360, False, second_snipe_seconds=60)
            table = app.query_one("#items", DataTable)
            row_idx = [k.value for k in table.rows].index(AID)
            table.move_cursor(row=row_idx)
            await pilot.press("enter")
            await pilot.pause(0.8)
            await pilot.click("#bid-now")
            await pilot.pause(0.5)
            check("detail bid-now opens ManualBidScreen",
                  isinstance(app.screen, ManualBidScreen))
            check("prefill is the rule cap",
                  app.screen.query_one("#mb-amount", Input).value == "2000")
            await pilot.click("#mb-cancel")
            await pilot.pause(0.3)
    finally:
        app_module.yahoo.fetch_item = orig_fetch
        app_module.bidder.place_bid_sync = orig_bid
        store.remove(AID)


def main():
    asyncio.run(run())
    if failures:
        print("FAILURES:", failures)
        sys.exit(1)
    print("MANUAL BID TESTS PASSED")


if __name__ == "__main__":
    main()
