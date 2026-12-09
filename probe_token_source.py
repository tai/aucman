"""Trace where the x-csrf-token used by the bid POST originates.

Runs the UI flow up to the confirmation modal while recording API
responses (headers + body) that mention csrf/token. Then arms the
aborting interceptor, clicks the final button, and compares the
token in the aborted POST against the recorded candidates.
No bid can be placed: the final POST is always aborted.
"""
import asyncio
import os
import sys

from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from blocklist import install_blocking
from relay import ensure_relay
import bidder

AID = "j1255454436"
URL = f"https://auctions.yahoo.co.jp/jp/auction/{AID}"
ARMED = {"on": False}
FINAL = {}
CANDIDATES = []  # (where, value)


async def main():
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

        async def handler(route):
            req = route.request
            if ARMED["on"]:
                if "/bid" in req.url and req.method == "POST":
                    FINAL["headers"] = req.headers
                    FINAL["url"] = req.url
                await route.abort()
            else:
                await route.continue_()
        await ctx.route("**/*", handler)

        page = ctx.pages[0] if ctx.pages else await ctx.new_page()

        async def on_response(resp):
            u = resp.url
            if "auctions.yahoo.co.jp/api/" not in u:
                return
            try:
                hdrs = resp.headers
            except Exception:
                hdrs = {}
            for k, v in hdrs.items():
                if "csrf" in k.lower() or "token" in k.lower():
                    CANDIDATES.append((f"header {k} of {u[:80]}", v))
            try:
                body = await resp.text()
            except Exception:
                return
            low = body.lower()
            if "csrf" in low or "token" in low:
                i = low.find("csrf")
                if i < 0:
                    i = low.find("token")
                CANDIDATES.append((f"body of {u[:80]}",
                                   body[max(0, i - 40):i + 140]))
        page.on("response", lambda r: asyncio.create_task(on_response(r)))

        await page.goto(URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(2500)
        await bidder._click_exact(page, ["入札する"], timeout=8000)
        amount_loc = None
        for _ in range(15):
            await page.wait_for_timeout(1000)
            amount_loc = await bidder._find_amount_input(page)
            if amount_loc is not None:
                break
        await amount_loc.fill("11")
        await page.wait_for_timeout(800)
        await bidder._click_exact(page, ["確認する"], timeout=8000)
        await page.wait_for_timeout(3000)

        handle = await page.evaluate_handle(
            """() => {
              const vis = (el) => !!(el.offsetWidth || el.offsetHeight);
              const btns = Array.from(document.querySelectorAll('button')).filter(vis);
              return btns.find(b => (b.innerText || '').includes('同意して')
                                    && (b.innerText || '').includes('入札する')) || null;
            }""")
        el = handle.as_element() if handle else None
        print("final button:", el is not None)
        ARMED["on"] = True
        try:
            await el.click(timeout=5000)
        except Exception as e:
            print("click raised:", e)
        await page.wait_for_timeout(2500)
        ARMED["on"] = False
        await ctx.close()

    token = (FINAL.get("headers") or {}).get("x-csrf-token")
    print("final POST token:", (token or "")[:16], "...")
    print("\ncandidates mentioning csrf/token:")
    for where, val in CANDIDATES:
        mark = "  <== MATCHES final token" if token and token in str(val) else ""
        print("-", where, ":", str(val)[:180], mark)


asyncio.run(main())
