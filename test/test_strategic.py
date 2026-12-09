"""Strategic bidding tests (probe-then-decide), with a fake session.

- auto opponent (static cap, instant answers) -> probes classify it as
  auto-bid and the full cap is fired at once.
- reactive opponent (counters only after a delay, gives up at a
  willingness limit) -> incremental fight, won below the cap.
- no auto-extension -> strategic flag falls back to the ordinary
  one-shot bid.
Run: .venv/bin/python test/test_strategic.py
"""
import asyncio
import os as _os
_os.environ.setdefault("YAHOO_TOOL_NO_SESSION", "1")
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module
from app import WatchApp
from store import Store
from textual.widgets import DataTable, Switch

AID = "t1111111111"
failures = []


def check(name, cond):
    print(("PASS" if cond else "FAIL"), name)
    if not cond:
        failures.append(name)


def inc(price):
    return 10 if price < 1000 else 100


class FakeSession:
    def __init__(self, mode, opp_max=None, opp_will=None, start_price=100):
        self.ready = True
        self.failed = False
        self.mode = mode
        self.price = start_price
        self.opp_max = opp_max
        self.opp_will = opp_will
        self.our_max = None
        self.leader = "opp"
        self.bids = []
        self._pending = False

    async def close(self):
        pass

    async def check_login(self, auction_id):
        return True

    async def bid_state(self, auction_id):
        if self.mode == "reactive" and self._pending:
            self._pending = False
            nxt = self.our_max + inc(self.our_max)
            if self.opp_will is not None and nxt <= self.opp_will:
                self.price = nxt
                self.leader = "opp"
        return {"highest": self.leader == "us",
                "nextBid": self.price + inc(self.price)}

    async def place_bid_fast(self, auction_id, amount):
        self.bids.append(amount)
        self.our_max = amount
        if self.mode == "auto":
            if self.opp_max is not None and self.opp_max > amount:
                self.price = min(self.opp_max, amount + inc(amount))
                self.leader = "opp"
            else:
                if self.opp_max is not None:
                    self.price = min(amount, self.opp_max + inc(self.opp_max))
                else:
                    self.price = amount
                self.leader = "us"
            return {"ok": True, "highest": self.leader == "us",
                    "itemAfter": {"bids": 9}, "via": "api"}
        # reactive: we lead at once; the counter lands later (bid_state)
        self.price = amount
        self.leader = "us"
        self._pending = True
        return {"ok": True, "highest": True,
                "itemAfter": {"bids": 9}, "via": "api"}


def add_dummy(store, auto_ext=True):
    store.remove(AID)
    end = datetime.now(timezone.utc) + timedelta(days=2)
    store.add_item({"auctionId": AID,
                    "url": f"https://auctions.yahoo.co.jp/jp/auction/{AID}",
                    "title": "strategic item", "seller": "x", "price": 100,
                    "bids": 1, "biddersNum": 2, "endTime": end.isoformat(),
                    "status": "open", "isAutomaticExtension": auto_ext},
                   description="")
    store.set_rule(AID, 2000, 360, True, second_snipe_seconds=60,
                   strategic=True)
    return end


async def wait_until(pilot, pred, tries=80):
    for _ in range(tries):
        await pilot.pause(0.25)
        if pred():
            return True
    return False


async def run():
    app_module.STRAT_PROBE_INTERVAL = 0.1
    app_module.STRAT_CLASSIFY_WAIT = 0.3
    app_module.STRAT_ROUND_INTERVAL = 0.1
    app_module.STRAT_MAX_SECONDS = 30
    store = Store()
    orig_fetch = app_module.yahoo.fetch_item

    # ---------- scenario A: static auto-bid opponent
    end = add_dummy(store)
    fake = FakeSession("auto", opp_max=500, start_price=100)
    fetch_calls = {"n": 0}

    def fake_fetch(aid):
        if aid != AID:
            raise RuntimeError("not faked")
        fetch_calls["n"] += 1
        return {"auctionId": aid, "title": "strategic item", "seller": "x",
                "price": fake.price, "bids": 1, "biddersNum": 2,
                "endTime": end.isoformat(), "status": "open",
                "isAutomaticExtension": True, "description": ""}

    app_module.yahoo.fetch_item = fake_fetch
    try:
        app = WatchApp()
        async with app.run_test(size=(110, 34)) as pilot:
            await pilot.pause(1.0)
            app._session = fake
            await app._snipe_decide(AID)
            done = await wait_until(
                pilot,
                lambda: store.get(AID)["strategic_active"] == 0
                and store.get(AID)["our_state"] == "bid_placed")
            r = store.get(AID)
            check("auto: run finished as bid_placed", done)
            check("auto: probes then one-shot cap",
                  fake.bids == [110, 130, 150, 2000])
            check("auto: our_max is the cap", r["our_max"] == 2000)
            check("auto: note records the classification",
                  "自動入札と判定" in (r["note"] or ""))

            # ---------- scenario B: reactive opponent
            end = add_dummy(store)
            fake2 = FakeSession("reactive", opp_will=300, start_price=100)
            app._session = fake2

            def fake_fetch2(aid):
                if aid != AID:
                    raise RuntimeError("not faked")
                fetch_calls["n"] += 1
                closed = fetch_calls["n"] > 90
                return {"auctionId": aid, "title": "strategic item",
                        "seller": "x", "price": fake2.price, "bids": 1,
                        "biddersNum": 2, "endTime": end.isoformat(),
                        "status": "closed" if closed else "open",
                        "isAutomaticExtension": True, "description": ""}

            app_module.yahoo.fetch_item = fake_fetch2
            fetch_calls["n"] = 0
            await app._snipe_decide(AID)
            done = await wait_until(
                pilot,
                lambda: store.get(AID)["strategic_active"] == 0
                and store.get(AID)["our_max"] == 310, tries=120)
            r = store.get(AID)
            check("reactive: run finished", done)
            check("reactive: never fired the cap",
                  2000 not in fake2.bids)
            check("reactive: won the stepping fight at 310",
                  r["our_max"] == 310
                  and r["our_state"] in ("bid_placed", "won"))
            app_module.yahoo.fetch_item = fake_fetch

            # ---------- scenario C: no auto-extension -> one-shot
            end = add_dummy(store, auto_ext=False)
            fake3 = FakeSession("auto", opp_max=500, start_price=100)
            app._session = fake3

            def fake_fetch3(aid):
                if aid != AID:
                    raise RuntimeError("not faked")
                return {"auctionId": aid, "title": "strategic item",
                        "seller": "x", "price": fake3.price, "bids": 1,
                        "biddersNum": 2, "endTime": end.isoformat(),
                        "status": "open", "isAutomaticExtension": False,
                        "description": ""}

            app_module.yahoo.fetch_item = fake_fetch3
            await app._snipe_decide(AID)
            done = await wait_until(
                pilot,
                lambda: store.get(AID)["our_state"] == "bid_placed")
            check("no-ext: ordinary one-shot at cap",
                  done and fake3.bids == [2000])

            # ---------- rule flag round-trip + detail switch
            store.set_rule(AID, 2000, 360, True, strategic=True)
            check("flag set", store.get(AID)["strategic"] == 1)
            store.set_rule(AID, 2000, 360, True)  # strategic=None keeps it
            check("flag kept when not passed", store.get(AID)["strategic"] == 1)
            store.set_rule(AID, 2000, 360, True, strategic=False)
            check("flag cleared", store.get(AID)["strategic"] == 0)
            table = app.query_one("#items", DataTable)
            row_idx = [k.value for k in table.rows].index(AID)
            table.move_cursor(row=row_idx)
            await pilot.press("enter")
            await pilot.pause(0.8)
            sw = app.screen.query_one("#strat-switch", Switch)
            check("detail switch reflects flag", sw.value is False)
            sw.value = True
            await pilot.click("#save-rule")
            await pilot.pause(0.5)
            check("detail switch saves flag",
                  store.get(AID)["strategic"] == 1)
    finally:
        app_module.yahoo.fetch_item = orig_fetch
        store.remove(AID)


def main():
    asyncio.run(run())
    if failures:
        print("FAILURES:", failures)
        sys.exit(1)
    print("STRATEGIC TESTS PASSED")


if __name__ == "__main__":
    main()
