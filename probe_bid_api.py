"""Probe the bid API directly (no page rendering), with a price that
the server must reject (2 yen < minimum 11 yen), so no bid can result.
Also verifies the earlier aborted capture placed no bid.
"""
import asyncio
import os
import sys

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
        # 1) preview for a valid amount
        r = await req.get(
            f"{BASE}/api/bid/v1/items/{AID}/bid/preview",
            params={"price": 11, "quantity": 1, "isPartial": "false",
                    "isBuyNow": "false", "enableOutBidNotice": "true"})
        print("\npreview(11):", r.status)
        print((await r.text())[:800])
        # 2) preview for a below-minimum amount
        r = await req.get(
            f"{BASE}/api/bid/v1/items/{AID}/bid/preview",
            params={"price": 2, "quantity": 1, "isPartial": "false",
                    "isBuyNow": "false", "enableOutBidNotice": "true"})
        print("\npreview(2):", r.status)
        print((await r.text())[:800])
        # 3) direct POST with the below-minimum amount: must be rejected
        r = await req.post(
            f"{BASE}/api/bid/v1/items/{AID}/bid",
            data={"price": 2, "quantity": 1, "isRegisterSNL": True,
                  "isAcceptAuth": False, "isBuyNow": False,
                  "isPartial": False, "withOutBidNotice": False},
            headers={"content-type": "application/json",
                     "referer": f"{BASE}/jp/auction/{AID}",
                     "origin": BASE})
        print("\nPOST bid(2):", r.status)
        print((await r.text())[:800])
        await ctx.close()

    after = yahoo.fetch_item(AID)
    print("\nitem after: price", after["price"], "bids", after["bids"])
    assert after["bids"] == before["bids"], "a bid was placed!"
    print("verified: no bid was placed by the probes")


asyncio.run(main())
