#!/usr/bin/env python3
"""Playwright PoC (read-only): control several Yahoo Auctions pages in parallel.

- Page A: item page -> read __NEXT_DATA__ (title / price / bids / endTime)
- Page B: bid history of the same item (Surface Go, 0 bids at test time)
- Page C: bid history (typ=log) of the ended E3631A auction (many bids)
- Page D: search results page for 'E3631A'
No bidding or any account action is performed.
"""
import asyncio
import json
import os
import re
import sys
from urllib.parse import urlparse, unquote

from playwright.async_api import async_playwright

from blocklist import install_blocking


def proxy_from_env():
    # This VM reaches the internet through a local egress proxy whose hostname
    # is IPv6-only; Chromium cannot tunnel through it directly, so we go via a
    # plain TCP relay on 127.0.0.1:18080 (see tcprelay.py) that forwards to it.
    # On a normal PC no proxy is needed at all.
    if os.environ.get("YAHOO_TOOL_NO_PROXY"):
        return None
    return {"server": "http://127.0.0.1:18080"}

ITEM_URL = "https://auctions.yahoo.co.jp/jp/auction/j1255454436"
HIST_URL = "https://auctions.yahoo.co.jp/jp/show/bid_hist?aID=j1255454436"
HIST_LOG_URL = "https://auctions.yahoo.co.jp/jp/show/bid_hist?aID=o1254472072&typ=log"
SEARCH_URL = "https://auctions.yahoo.co.jp/search/search?p=E3631A"
PROFILE_DIR = "/home/hatch/workspace/yahoo-auction-tool/profile"

LOG_ROW_RE = re.compile(
    r"\[(\d{1,2})月\s*(\d{1,2})日\s*(\d{1,2})時\s*(\d{1,2})分\]\s*(?:(.+?)\s+)?"
    r"(自動入札|入札|オークション開始)。\s*(?:数量：\s*(\d+)\s*で\s*)?([\d,]+)"
)


def find_item(node, depth=0):
    if not isinstance(node, dict) or depth > 12:
        return None
    if isinstance(node.get("auctionId"), str) and isinstance(node.get("price"), (int, float)) and node.get("endTime"):
        return node
    for v in node.values():
        if isinstance(v, (dict, list)):
            hit = find_item(v, depth + 1)
            if hit:
                return hit
    return None


def find_item_in_list(node, depth=0):
    if isinstance(node, list):
        for v in node:
            hit = find_item(v, depth + 1)
            if hit:
                return hit
    return None


async def read_item(page, url):
    await page.goto(url, wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_selector("#__NEXT_DATA__", state="attached", timeout=30000)
    raw = await page.eval_on_selector("#__NEXT_DATA__", "el => el.textContent")
    data = json.loads(raw)
    item = find_item(data) or find_item_in_list(data)
    if not item:
        return {"error": "item object not found in __NEXT_DATA__"}
    keys = ["auctionId", "title", "price", "initPrice", "bids", "biddersNum",
            "watchListNum", "startTime", "endTime", "status", "isAutomaticExtension"]
    return {k: item.get(k) for k in keys}


async def read_bid_hist(page, url):
    resp = await page.goto(url, wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(1500)
    final_url = page.url
    text = await page.evaluate("() => document.body ? document.body.innerText : ''")
    total = re.search(r"入札合計：\s*([\d,]+)\s*件", text)
    rows = []
    for m in LOG_ROW_RE.finditer(text):
        rows.append({
            "when": f"{m.group(1)}月{m.group(2)}日 {m.group(3)}時{m.group(4)}分",
            "bidder": (m.group(5) or "").strip(),
            "type": m.group(6),
            "price": int(m.group(8).replace(",", "")),
        })
    return {
        "status": resp.status if resp else None,
        "finalUrl": final_url,
        "loginRedirect": "login.yahoo.co.jp" in final_url,
        "empty": "入札はまだありません" in text,
        "totalBids": int(total.group(1).replace(",", "")) if total else None,
        "rowsParsed": len(rows),
        "firstRows": rows[:3],
    }


async def read_search(page, url):
    await page.goto(url, wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(1500)
    text = await page.evaluate("() => document.body ? document.body.innerText : ''")
    m = re.search(r"([\d,]+)\s*件", text)
    links = await page.evaluate(
        "() => Array.from(document.querySelectorAll('a[href*=\"/jp/auction/\"]')).slice(0, 5).map(a => a.href)"
    )
    return {"firstCountMatch": m.group(0) if m else None, "sampleItemLinks": links}


async def main():
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            PROFILE_DIR,
            proxy=proxy_from_env(),
            # The VM's egress proxy is a TLS-intercepting proxy whose CA is in
            # the OS store but not in Chromium headless-shell's built-in roots.
            ignore_https_errors=True,
            headless=True,
            locale="ja-JP",
            timezone_id="Asia/Tokyo",
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
        )
        await install_blocking(ctx)
        pages = [await ctx.new_page() for _ in range(4)]
        results = {}
        async def run(name, coro):
            try:
                results[name] = await coro
            except Exception as e:  # keep other pages' results
                results[name] = {"error": f"{type(e).__name__}: {e}"}
        await asyncio.gather(
            run("item_surface_go", read_item(pages[0], ITEM_URL)),
            run("hist_surface_go", read_bid_hist(pages[1], HIST_URL)),
            run("hist_log_e3631a", read_bid_hist(pages[2], HIST_LOG_URL)),
            run("search_e3631a", read_search(pages[3], SEARCH_URL)),
        )
        print(json.dumps(results, ensure_ascii=False, indent=2))
        await ctx.close()


if __name__ == "__main__":
    asyncio.run(main())
