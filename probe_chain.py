"""Verify the direct API chain: preview GET -> x-csrf-token response
header -> POST bid with that header. Uses price=2 (below the 11-yen
minimum), which the server must reject without placing a bid, so we
can learn the rejection format safely."""
import asyncio
import os
import sys
import time

from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from relay import ensure_relay
import bidder
import yahoo

AID = "j1255454436"
BASE = "https://auctions.yahoo.co.jp"


async def main():
    before = yahoo.fetch_item(AID)
    print("item before: price", before["price"], "bids", before["bids"])
    if not ensure_relay():
        print("relay unavailable")
        return
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            bidder.PROFILE_DIR,
            proxy={"server": "http://127.0.0.1:18080"},
            ignore_https_errors=True, headless=True, locale="ja-JP",
            timezone_id="Asia/Tokyo", user_agent=bidder.UA)
        req = ctx.request
        t0 = time.monotonic()
        r = await req.get(
            f"{BASE}/api/bid/v1/items/{AID}/bid/preview",
            params={"price": 2, "quantity": 1, "isPartial": "false",
                    "isBuyNow": "false", "enableOutBidNotice": "true"})
        token = r.headers.get("x-csrf-token")
        print(f"preview(2): {r.status} in {time.monotonic() - t0:.2f}s, "
              f"token: {(token or '')[:12]}...")
        print(" body:", (await r.text())[:300])

        t0 = time.monotonic()
        r = await req.post(
            f"{BASE}/api/bid/v1/items/{AID}/bid",
            data={"price": 2, "quantity": 1, "isRegisterSNL": True,
                  "isAcceptAuth": False, "isBuyNow": False,
                  "isPartial": False, "withOutBidNotice": False},
            headers={"content-type": "application/json",
                     "accept": "application/json, text/plain, */*",
                     "referer": f"{BASE}/jp/auction/{AID}", "origin": BASE,
                     "x-csrf-token": token or ""})
        print(f"POST bid(2) with token: {r.status} in "
              f"{time.monotonic() - t0:.2f}s")
        print(" body:", (await r.text())[:600])
        print(" new token in response:", (r.headers.get("x-csrf-token") or "")[:12])
        await ctx.close()

    after = yahoo.fetch_item(AID)
    print("item after: price", after["price"], "bids", after["bids"])
    assert after["bids"] == before["bids"], "a bid was placed!"
    print("verified: no bid was placed")


asyncio.run(main())
