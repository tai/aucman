"""Tests for the second bid time (defer when nobody has bid yet)."""
import asyncio
import os as _os
_os.environ.setdefault("YAHOO_TOOL_NO_SESSION", "1")  # these tests do not bid via the resident browser
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module
from app import WatchApp, decide_snipe_action
from store import Store
from textual.widgets import DataTable

AID = "s1111111111"


def test_decide():
    d = decide_snipe_action
    # someone already bid -> bid at the primary time
    assert d(100, 3, 1000, 315, 30, False) == "bid"
    # no bids yet -> defer to the second time
    assert d(100, 0, 1000, 315, 30, False) == "defer"
    assert d(100, None, 1000, 315, 30, False) == "defer"
    # already deferred and second time reached -> bid even with 0 bids
    assert d(100, 0, 1000, 315, 30, True) == "bid"
    # over cap wins over everything
    assert d(2000, 0, 1000, 315, 30, False) == "skip_over_cap"
    assert d(2000, 5, 1000, 315, 30, True) == "skip_over_cap"
    # second time not later than primary -> no deferral
    assert d(100, 0, 1000, 30, 30, False) == "bid"
    assert d(100, 0, 1000, 30, 60, False) == "bid"
    print("decide_snipe_action OK")


def test_store():
    s = Store()
    s.remove(AID)
    s.add_item({"auctionId": AID, "url": f"https://auctions.yahoo.co.jp/jp/auction/{AID}",
                "title": "t", "seller": "x", "price": 100, "bids": 0,
                "biddersNum": 0,
                "endTime": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
                "status": "open", "isAutomaticExtension": True}, description="")
    r = s.get(AID)
    assert r["second_snipe_seconds"] == 60 and r["deferred"] == 0, r
    s.set_rule(AID, 1000, 315, True, second_snipe_seconds=45)
    r = s.get(AID)
    assert r["second_snipe_seconds"] == 45, r
    s.set_deferred(AID, True)
    assert s.get(AID)["deferred"] == 1
    # saving a rule clears a pending deferral
    s.set_rule(AID, 1000, 315, True, second_snipe_seconds=45)
    assert s.get(AID)["deferred"] == 0
    s.remove(AID)
    print("store second/deferred OK")


async def test_engine():
    store = Store()
    store.remove(AID)
    end = datetime.now(timezone.utc) + timedelta(seconds=120)
    store.add_item({"auctionId": AID,
                    "url": f"https://auctions.yahoo.co.jp/jp/auction/{AID}",
                    "title": "defer engine item", "seller": "x", "price": 100,
                    "bids": 0, "biddersNum": 0, "endTime": end.isoformat(),
                    "status": "open", "isAutomaticExtension": True},
                   description="")
    store.set_rule(AID, 1000, 315, True, second_snipe_seconds=30)

    holder = {"end": end, "bids": 0}
    bid_calls = []

    def fake_fetch(aid):
        if aid != AID:
            # Never let the fake overwrite other items' observed data.
            raise RuntimeError("not faked")
        return {"auctionId": aid, "title": "defer engine item", "seller": "x",
                "price": 100, "bids": holder["bids"], "biddersNum": 0,
                "endTime": holder["end"].isoformat(), "status": "open",
                "isAutomaticExtension": True, "description": ""}

    def fake_bid(aid, cap):
        bid_calls.append((aid, cap))
        return {"ok": True, "highest": True, "itemAfter": {"bids": 1}}

    orig_fetch = app_module.yahoo.fetch_item
    orig_bid = app_module.bidder.place_bid_sync
    app_module.yahoo.fetch_item = fake_fetch
    app_module.bidder.place_bid_sync = fake_bid
    try:
        app = WatchApp()
        async with app.run_test(size=(110, 34)) as pilot:
            # primary time is already past (315s before a 120s-away end):
            # with 0 bids the engine must defer, not bid
            for _ in range(30):
                await pilot.pause(0.5)
                if store.get(AID)["deferred"]:
                    break
            assert store.get(AID)["deferred"] == 1, store.get(AID)
            assert bid_calls == [], bid_calls
            print("deferred at primary time, no bid OK")

            # move the end inside the second window -> bid fires
            holder["end"] = datetime.now(timezone.utc) + timedelta(seconds=10)
            for _ in range(30):
                await pilot.pause(0.5)
                if store.get(AID)["our_state"] == "bid_placed":
                    break
            assert bid_calls == [(AID, 1000)], bid_calls
            assert store.get(AID)["our_state"] == "bid_placed"
            print("bid at second time OK")
    finally:
        app_module.yahoo.fetch_item = orig_fetch
        app_module.bidder.place_bid_sync = orig_bid
        store.remove(AID)


async def test_ui():
    from app import BulkRuleScreen, DetailScreen
    from textual.widgets import Input, Switch
    store = Store()
    store.remove(AID)
    store.add_item({"auctionId": AID, "url": f"https://auctions.yahoo.co.jp/jp/auction/{AID}",
                    "title": "ui second item", "seller": "x", "price": 100,
                    "bids": 0, "biddersNum": 0,
                    "endTime": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
                    "status": "open", "isAutomaticExtension": True},
                   description="desc")
    app = WatchApp()
    async with app.run_test(size=(110, 36)) as pilot:
        await pilot.pause(1.2)
        table = app.query_one("#items", DataTable)
        row = [k.value for k in table.rows].index(AID)
        table.move_cursor(row=row)
        # bulk modal carries the second-time field
        await pilot.press("b")
        await pilot.pause(0.5)
        assert isinstance(app.screen, BulkRuleScreen)
        assert app.screen.query_one("#rule-second", Input).value == "60"
        app.screen.query_one("#rule-cap", Input).value = "2000"
        app.screen.query_one("#rule-second", Input).value = "45"
        app.screen.query_one("#rule-enabled", Switch).value = True
        await pilot.click("#rule-ok")
        await pilot.pause(0.5)
        r = store.get(AID)
        assert r["second_snipe_seconds"] == 45 and r["cap_amount"] == 2000, r
        print("bulk modal second field OK")
        # detail screen carries it too (re-find the row: live polls can
        # reorder the table between phases)
        row = [k.value for k in table.rows].index(AID)
        table.move_cursor(row=row)
        await pilot.press("enter")
        await pilot.pause(0.8)
        assert isinstance(app.screen, DetailScreen)
        assert app.screen.query_one("#second-input", Input).value == "45"
        app.screen.query_one("#second-input", Input).value = "25"
        await pilot.click("#save-rule")
        await pilot.pause(0.5)
        assert store.get(AID)["second_snipe_seconds"] == 25
        print("detail screen second field OK")
    store.remove(AID)


async def test_no_early_bid():
    """Deferred + someone else bids -> still NO bid until the second
    time. Bid timings are fixed (decided by Yamada 2026-12-09)."""
    store = Store()
    store.remove(AID)
    end = datetime.now(timezone.utc) + timedelta(seconds=600)
    store.add_item({"auctionId": AID,
                    "url": f"https://auctions.yahoo.co.jp/jp/auction/{AID}",
                    "title": "no early bid item", "seller": "x", "price": 100,
                    "bids": 0, "biddersNum": 0, "endTime": end.isoformat(),
                    "status": "open", "isAutomaticExtension": True},
                   description="")
    store.set_rule(AID, 1000, 900, True, second_snipe_seconds=30)
    holder = {"end": end, "bids": 0}
    bid_calls = []

    def fake_fetch(aid):
        if aid != AID:
            raise RuntimeError("not faked")
        return {"auctionId": aid, "title": "no early bid item", "seller": "x",
                "price": 100, "bids": holder["bids"], "biddersNum": 0,
                "endTime": holder["end"].isoformat(), "status": "open",
                "isAutomaticExtension": True, "description": ""}

    def fake_bid(aid, cap):
        bid_calls.append((aid, cap))
        return {"ok": True, "highest": True, "itemAfter": {"bids": 2}}

    orig_fetch = app_module.yahoo.fetch_item
    orig_bid = app_module.bidder.place_bid_sync
    app_module.yahoo.fetch_item = fake_fetch
    app_module.bidder.place_bid_sync = fake_bid
    try:
        app = WatchApp()
        async with app.run_test(size=(110, 34)) as pilot:
            for _ in range(30):
                await pilot.pause(0.5)
                if store.get(AID)["deferred"]:
                    break
            assert store.get(AID)["deferred"] == 1
            # a rival bids during the wait; polls notice (short cadence),
            # but no bid may fire before the second time
            holder["bids"] = 1
            app._next_poll[AID] = 0
            await pilot.pause(3.0)
            assert store.get(AID)["bids"] == 1  # poll observed it
            assert bid_calls == [], bid_calls
            assert store.get(AID)["our_state"] == "idle"
            print("no early bid while deferred OK")
            # and at the second time the bid fires as planned
            holder["end"] = datetime.now(timezone.utc) + timedelta(seconds=10)
            app._next_poll[AID] = 0  # force a poll so the new end is seen
            for _ in range(30):
                await pilot.pause(0.5)
                if store.get(AID)["our_state"] == "bid_placed":
                    break
            assert bid_calls == [(AID, 1000)], bid_calls
            print("bid at second time after rival bid OK")
    finally:
        app_module.yahoo.fetch_item = orig_fetch
        app_module.bidder.place_bid_sync = orig_bid
        store.remove(AID)


async def test_second_time_retry():
    """Second bid time always acts (Yamada 2026-12-09):
    - a FAILED first bid is retried at the second time;
    - a failed second shot is final (no third attempt);
    - an already-placed first bid is not duplicated at the second time.
    """
    store = Store()

    def setup(holder_end):
        store.remove(AID)
        store.add_item({"auctionId": AID,
                        "url": f"https://auctions.yahoo.co.jp/jp/auction/{AID}",
                        "title": "retry item", "seller": "x", "price": 100,
                        "bids": 1, "biddersNum": 1,
                        "endTime": holder_end.isoformat(),
                        "status": "open", "isAutomaticExtension": True},
                       description="")
        # primary 700s is already past for a 600s-away end -> acts at once
        store.set_rule(AID, 1000, 700, True, second_snipe_seconds=30)

    def make_fetch(holder):
        def fake_fetch(aid):
            if aid != AID:
                raise RuntimeError("not faked")
            return {"auctionId": aid, "title": "retry item", "seller": "x",
                    "price": 100, "bids": 1, "biddersNum": 1,
                    "endTime": holder["end"].isoformat(), "status": "open",
                    "isAutomaticExtension": True, "description": ""}
        return fake_fetch

    orig_fetch = app_module.yahoo.fetch_item
    orig_bid = app_module.bidder.place_bid_sync
    try:
        # --- A: first bid fails -> retried at second time -> succeeds
        holder = {"end": datetime.now(timezone.utc) + timedelta(seconds=600)}
        setup(holder["end"])
        calls_a = []

        def bid_a(aid, cap):
            calls_a.append((aid, cap))
            if len(calls_a) == 1:
                return {"ok": False, "error": "network"}
            return {"ok": True, "highest": True, "itemAfter": {"bids": 2}}

        app_module.yahoo.fetch_item = make_fetch(holder)
        app_module.bidder.place_bid_sync = bid_a
        app = WatchApp()
        async with app.run_test(size=(110, 34)) as pilot:
            for _ in range(30):
                await pilot.pause(0.5)
                r = store.get(AID)
                if r["our_state"] == "failed" and r["deferred"]:
                    break
            r = store.get(AID)
            assert r["our_state"] == "failed" and r["deferred"] == 1, r
            assert calls_a == [(AID, 1000)], calls_a
            print("first-bid failure arms the second-time retry OK")
            holder["end"] = datetime.now(timezone.utc) + timedelta(seconds=10)
            for _ in range(30):
                await pilot.pause(0.5)
                if store.get(AID)["our_state"] == "bid_placed":
                    break
            r = store.get(AID)
            assert calls_a == [(AID, 1000), (AID, 1000)], calls_a
            assert r["our_state"] == "bid_placed" and r["deferred"] == 0, r
            print("retry at second time succeeds OK")
        store.remove(AID)

        # --- B: second shot fails too -> final, no third attempt
        holder = {"end": datetime.now(timezone.utc) + timedelta(seconds=600)}
        setup(holder["end"])
        calls_b = []

        def bid_b(aid, cap):
            calls_b.append((aid, cap))
            return {"ok": False, "error": "network"}

        app_module.yahoo.fetch_item = make_fetch(holder)
        app_module.bidder.place_bid_sync = bid_b
        app = WatchApp()
        async with app.run_test(size=(110, 34)) as pilot:
            for _ in range(30):
                await pilot.pause(0.5)
                r = store.get(AID)
                if r["our_state"] == "failed" and r["deferred"]:
                    break
            assert calls_b == [(AID, 1000)], calls_b
            holder["end"] = datetime.now(timezone.utc) + timedelta(seconds=10)
            for _ in range(30):
                await pilot.pause(0.5)
                r = store.get(AID)
                if len(calls_b) == 2 and not r["deferred"]:
                    break
            r = store.get(AID)
            assert len(calls_b) == 2 and r["deferred"] == 0, (calls_b, r)
            for _ in range(6):
                await pilot.pause(0.5)
            assert len(calls_b) == 2, calls_b
            print("failed second shot is final OK")
        store.remove(AID)

        # --- C: first bid succeeds -> second time does not bid again
        holder = {"end": datetime.now(timezone.utc) + timedelta(seconds=600)}
        setup(holder["end"])
        calls_c = []

        def bid_c(aid, cap):
            calls_c.append((aid, cap))
            return {"ok": True, "highest": True, "itemAfter": {"bids": 2}}

        app_module.yahoo.fetch_item = make_fetch(holder)
        app_module.bidder.place_bid_sync = bid_c
        app = WatchApp()
        async with app.run_test(size=(110, 34)) as pilot:
            for _ in range(30):
                await pilot.pause(0.5)
                if store.get(AID)["our_state"] == "bid_placed":
                    break
            assert calls_c == [(AID, 1000)], calls_c
            holder["end"] = datetime.now(timezone.utc) + timedelta(seconds=10)
            for _ in range(8):
                await pilot.pause(0.5)
            assert calls_c == [(AID, 1000)], calls_c
            print("no duplicate bid at second time OK")
        store.remove(AID)
    finally:
        app_module.yahoo.fetch_item = orig_fetch
        app_module.bidder.place_bid_sync = orig_bid
        store.remove(AID)


async def main():
    test_decide()
    test_store()
    await test_engine()
    await test_no_early_bid()
    await test_second_time_retry()
    await test_ui()
    print("SECOND BID TESTS PASSED")


asyncio.run(main())
