"""Capture the HTTP request the final bid button sends, WITHOUT bidding.

Safety: a route handler is armed right before the final click; while
armed it ABORTS every request (recording method/URL/headers/body), so
the submission can never reach Yahoo. The amount used is 11 yen, which
equals our current max on this item, as a second line of defence.
"""
import asyncio
import json
import os
import re
import sys

from playwright.async_api import async_playwright

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from blocklist import install_blocking
from relay import ensure_relay
import bidder

AID = "j1255454436"
AMOUNT = 11
URL = f"https://auctions.yahoo.co.jp/jp/auction/{AID}"

LOG = {"passive": [], "armed_hits": []}
ARMED = {"on": False}


def summarize(req, body_limit=2000):
    try:
        post = req.post_data
    except Exception:
        post = None
    return {
        "method": req.method,
        "url": req.url,
        "resource": req.resource_type,
        "post_data": (post[:body_limit] if post else None),
        "headers": {k: ("<redacted>" if k.lower() in ("cookie", "authorization")
                         else v)
                    for k, v in req.headers.items()},
    }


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
                LOG["armed_hits"].append(summarize(req))
                await route.abort()
            else:
                if req.method in ("POST", "PUT", "DELETE") or \
                        any(k in req.url for k in ("bid", "api", "config")):
                    LOG["passive"].append(summarize(req))
                await route.continue_()

        await ctx.route("**/*", handler)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(2500)
        print("logged in:", await bidder._is_logged_in(page))

        # Open the bid panel
        clicked = await bidder._click_exact(page, ["入札する"], timeout=8000)
        print("panel open click:", clicked)
        amount_loc = None
        for _ in range(15):
            await page.wait_for_timeout(2000)
            amount_loc = await bidder._find_amount_input(page)
            if amount_loc is not None:
                break
        print("amount input found:", amount_loc is not None)
        if amount_loc is None:
            await page.screenshot(path="shots/probe_panel.png")
            text = await bidder._page_text(page)
            i = text.find("入札")
            print("page text around 入札:", text[max(0, i - 100):i + 300] if i >= 0 else text[:300])
            await ctx.close()
            return

        # Inspect form structure around the panel
        form_info = await page.evaluate(
            """() => {
              const forms = Array.from(document.querySelectorAll('form')).map(f => ({
                action: f.action, method: f.method,
                inputs: Array.from(f.querySelectorAll('input')).map(i => ({
                  name: i.name, type: i.type,
                  value: i.type === 'hidden' ? (i.value || '').slice(0, 40) : undefined,
                })),
              }));
              return forms;
            }""")
        print("FORMS:", json.dumps(form_info, ensure_ascii=False, indent=1)[:3000])

        await amount_loc.fill(str(AMOUNT))
        await page.wait_for_timeout(800)
        clicked = await bidder._click_exact(page, ["確認する"], timeout=8000)
        print("confirm click:", clicked)
        await page.wait_for_timeout(3000)
        text = await bidder._page_text(page)
        print("modal present:", "同意して" in text)

        # Find the final button, arm the aborting interceptor, then click.
        handle = await page.evaluate_handle(
            """() => {
              const vis = (el) => !!(el.offsetWidth || el.offsetHeight);
              const btns = Array.from(document.querySelectorAll('button')).filter(vis);
              return btns.find(b => (b.innerText || '').includes('同意して')
                                    && (b.innerText || '').includes('入札する')) || null;
            }""")
        el = handle.as_element() if handle else None
        print("final button found:", el is not None)
        if el is not None:
            ARMED["on"] = True
            try:
                await el.click(timeout=5000)
            except Exception as e:
                print("final click raised:", e)
            await page.wait_for_timeout(3000)
            ARMED["on"] = False

        await ctx.close()

    print("\n=== PASSIVE (panel/confirm phase) ===")
    for r in LOG["passive"]:
        print(r["method"], r["url"][:160])
        if r["post_data"]:
            print("  body:", r["post_data"][:400])
    print("\n=== ARMED (final click, all aborted) ===")
    for r in LOG["armed_hits"]:
        print(r["method"], r["resource"], r["url"][:200])
        if r["post_data"]:
            print("  body:", r["post_data"][:1200])
        print("  headers:", json.dumps(r["headers"], ensure_ascii=False)[:600])
        if "/bid" in r["url"] and r["method"] == "POST":
            print("  FULL HEADERS for bid POST:", json.dumps(r["headers"], ensure_ascii=False))


asyncio.run(main())
