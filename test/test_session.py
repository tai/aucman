"""Integration test for the resident browser + fast API bid path.

Uses the real Surface Go item with amount=2, which the server must
reject (below the current bidding level), so no bid can be placed.
Verifies: session starts, fast bid returns the mapped rejection,
timing is a few seconds, and the item is untouched.
"""
import asyncio
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.pop("YAHOO_TOOL_NO_SESSION", None)

import yahoo
from session import BrowserSession

AID = "j1255454436"


async def main():
    before = yahoo.fetch_item(AID)
    session = BrowserSession()
    t0 = time.monotonic()
    await session.start()
    print(f"session start: {time.monotonic() - t0:.1f}s ready={session.ready}")
    assert session.ready, "resident browser failed to start"
    try:
        t0 = time.monotonic()
        result = await session.place_bid_fast(AID, 2)
        elapsed = time.monotonic() - t0
        print(f"fast bid(2): {elapsed:.1f}s ->", result)
        assert result["ok"] is False
        assert result["error"] == "below_minimum_increment", result
        assert result.get("via") == "api"
        assert elapsed < 15, elapsed
    finally:
        await session.close()
    after = yahoo.fetch_item(AID)
    assert after["bids"] == before["bids"] and after["price"] == before["price"]
    print("item unchanged; SESSION TESTS PASSED")


asyncio.run(main())
