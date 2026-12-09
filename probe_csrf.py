"""Find where the x-csrf-token comes from, then retry the direct POST
with the token header and a below-minimum price (2 yen, must be
rejected without placing a bid)."""
import asyncio
import os
import re
import sys

from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from blocklist import install_blocking
from relay import ensure_relay
import bidder
import yahoo

AID = "j1255454436"
BASE = "https://auctions.yahoo.co.jp"
URL = f"{BASE}/jp/auction/{AID}"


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
        await install_blocking(ctx)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(2500)

        found = await page.evaluate(
            """() => {
              const out = {};
              const meta = document.querySelector('meta[name="csrf-token"], meta[name="_csrf"], meta[name="x-csrf-token"]');
              out.meta = meta ? meta.getAttribute('content') : null;
              const html = document.documentElement.innerHTML;
              const m = html.match(/csrf[^<]{0,120}/gi);
              out.htmlSnippets = m ? m.slice(0, 5) : [];
              const hex = html.match(/[a-f0-9]{64}/g);
              out.hex64count = hex ? hex.length : 0;
              return out;
            }""")
        print("meta token:", found["meta"])
        print("html snippets:", found["htmlSnippets"])
        print("64-hex strings in HTML:", found["hex64count"])

        cookies = await ctx.cookies(BASE)
        csrf_cookies = [c for c in cookies if "csrf" in c["name"].lower()
                        or "token" in c["name"].lower()]
        print("csrf-ish cookies:", [(c["name"], c["value"][:16] + "...")
                                    for c in csrf_cookies])

        token = found["meta"]
        if not token:
            # try locating any 64-hex that appears near 'csrf' in the HTML
            html = await page.content()
            m = re.search(r"csrf[\"'\s:=]+([a-f0-9]{64})", html, re.I)
            if m:
                token = m.group(1)
                print("token found near 'csrf' in HTML")
        if not token:
            print("TOKEN NOT FOUND in page; aborting POST probe")
            await ctx.close()
            return
        print("using token:", token[:12] + "...")

        r = await ctx.request.post(
            f"{BASE}/api/bid/v1/items/{AID}/bid",
            data={"price": 2, "quantity": 1, "isRegisterSNL": True,
                  "isAcceptAuth": False, "isBuyNow": False,
                  "isPartial": False, "withOutBidNotice": False},
            headers={"content-type": "application/json",
                     "accept": "application/json, text/plain, */*",
                     "referer": URL, "origin": BASE,
                     "x-csrf-token": token})
        print("\nPOST bid(2) with token:", r.status)
        print((await r.text())[:800])
        await ctx.close()

    after = yahoo.fetch_item(AID)
    print("\nitem after: price", after["price"], "bids", after["bids"])
    assert after["bids"] == before["bids"], "a bid was placed!"
    print("verified: no bid was placed")


asyncio.run(main())
