"""Place a bid on Yahoo Auctions with the logged-in persistent profile.

Flow (verified live 2026-12-08 on item j1255454436):
item page -> 入札する button -> bid panel (renders slowly) -> #inputPrice
-> 確認する -> confirmation modal -> button containing 「同意して」+「入札する」
-> completion page says 「あなたが最高額入札者です」 when we end up highest.

The amount passed in is the bidder's maximum (Yahoo auto-bid semantics):
the visible price only rises as far as needed to stay highest.
"""
import asyncio
import json
import os
import re

from playwright.async_api import async_playwright

from blocklist import install_blocking
from relay import ensure_relay

HERE = os.path.dirname(os.path.abspath(__file__))
PROFILE_DIR = os.path.join(HERE, "profile")
ITEM_URL = "https://auctions.yahoo.co.jp/jp/auction/{id}"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) "
      "Gecko/20100101 Firefox/133.0")


async def _page_text(page):
    try:
        return await page.evaluate(
            "() => document.body ? document.body.innerText : ''")
    except Exception:
        return ""


async def _click_exact(page, texts, timeout=8000):
    for t in texts:
        for make in (
            lambda: page.get_by_role("button", name=t, exact=True),
            lambda: page.get_by_role("link", name=t, exact=True),
            lambda: page.locator("button, a").filter(
                has_text=re.compile("^\\s*" + re.escape(t) + "\\s*$")),
        ):
            try:
                loc = make().first
                if (await loc.is_visible(timeout=1500)
                        and await loc.is_enabled(timeout=1500)):
                    await loc.click(timeout=timeout)
                    return t
            except Exception:
                continue
    return None


async def _read_item(page):
    raw = await page.eval_on_selector("#__NEXT_DATA__", "el => el.textContent")
    data = json.loads(raw)

    def find(node, depth=0):
        if not isinstance(node, dict) or depth > 12:
            return None
        if (isinstance(node.get("auctionId"), str)
                and isinstance(node.get("price"), (int, float))
                and node.get("endTime")):
            return node
        for v in node.values():
            if isinstance(v, (dict, list)):
                hit = find(v, depth + 1)
                if hit:
                    return hit
        return None

    item = find(data)
    if not item:
        return None
    return {k: item.get(k) for k in
            ["auctionId", "title", "price", "bids", "biddersNum", "status", "endTime"]}


async def _is_logged_in(page):
    return await page.evaluate(
        """() => {
          const vis = (el) => !!(el.offsetWidth || el.offsetHeight);
          const texts = Array.from(document.querySelectorAll('a, button'))
            .filter(vis).map(el => (el.innerText || '').trim());
          return texts.some(t => t.includes('********')) ||
                 texts.includes('ログアウト');
        }""")


async def _find_amount_input(page):
    handle = await page.evaluate_handle(
        """() => {
          const vis = (el) => !!(el.offsetWidth || el.offsetHeight);
          const bad = (el) => /search|検索/i.test([el.name, el.id, el.placeholder].join(' '));
          const good = (el) => /bid|price|amount|金額|入札/i.test([el.name, el.id, el.placeholder].join(' '));
          const inputs = Array.from(document.querySelectorAll('input')).filter(vis).filter(el => !bad(el));
          return inputs.find(good) || inputs.find(el => el.type === 'number' || el.type === 'tel') || null;
        }""")
    try:
        return handle.as_element() if handle else None
    except Exception:
        return None


async def place_bid_on_context(ctx, auction_id: str, amount: int) -> dict:
    """UI bid flow on an already-open browser context (used both by the
    one-shot place_bid and by the resident-session fallback path)."""
    url = ITEM_URL.format(id=auction_id)
    if getattr(ctx, "_yauc_blocking_installed", False):
        stats = {"blocked": 0, "hosts": {}}
    else:
        stats = await install_blocking(ctx)
        ctx._yauc_blocking_installed = True
    page = await ctx.new_page()
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(2500)
        if not await _is_logged_in(page):
            return {"ok": False, "error": "not_logged_in"}
        before = await _read_item(page)
        if before and before.get("status") not in (None, "open"):
            return {"ok": False, "error": "auction_not_open", "item": before}

        amount_loc = await _find_amount_input(page)
        if amount_loc is None:
            clicked = await _click_exact(page, ["入札する"], timeout=8000)
            if not clicked:
                return {"ok": False, "error": "bid_button_not_found"}
            for _ in range(10):
                await page.wait_for_timeout(2000)
                amount_loc = await _find_amount_input(page)
                if amount_loc is not None:
                    break
        if amount_loc is None:
            return {"ok": False, "error": "amount_input_not_found"}

        await amount_loc.fill(str(amount))
        await page.wait_for_timeout(800)

        # Minimum-increment guard: modal shows "N円から入札できます" as a
        # standing hint; the binding signal is a disabled 確認する button.
        text = await _page_text(page)
        m = re.search(r"([\d,]+)円から入札できます", text)
        if m:
            disabled = await page.evaluate(
                """() => {
                  const b = Array.from(document.querySelectorAll('button'))
                    .find(x => (x.innerText || '').trim() === '確認する');
                  return b ? (b.disabled || String(b.className).includes('disabled'))
                           : null;
                }""")
            if disabled:
                return {"ok": False, "error": "below_minimum_increment",
                        "minBid": int(m.group(1).replace(",", "")),
                        "amount": amount, "item": before}

        clicked = await _click_exact(page, ["確認する", "入札を確認", "入札する"])
        if not clicked:
            return {"ok": False, "error": "confirm_button_not_found"}
        await page.wait_for_timeout(3000)

        text = await _page_text(page)
        if "入札内容の確認" in text or "同意して" in text:
            handle = await page.evaluate_handle(
                """() => {
                  const vis = (el) => !!(el.offsetWidth || el.offsetHeight);
                  const btns = Array.from(document.querySelectorAll('button')).filter(vis);
                  return btns.find(b => (b.innerText || '').includes('同意して')
                                        && (b.innerText || '').includes('入札する')) || null;
                }""")
            el = handle.as_element() if handle else None
            if el is None:
                return {"ok": False, "error": "final_button_not_found",
                        "item": before}
            await el.scroll_into_view_if_needed()
            await el.click()
            await page.wait_for_timeout(3500)

        text = await _page_text(page)
        highest = "最高額入札者" in text
        outbid = "最高額入札者ではありません" in text or "他の入札者" in text and not highest

        await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(2500)
        after = await _read_item(page)
        bids_grew = (after and before
                     and (after.get("bids") or 0) > (before.get("bids") or 0))
        ok = bool(highest or bids_grew)
        return {"ok": ok, "highest": highest,
                "error": None if ok else "bid_not_confirmed",
                "itemBefore": before, "itemAfter": after,
                "blockedRequests": stats["blocked"]}
    finally:
        await page.close()


async def place_bid(auction_id: str, amount: int) -> dict:
    """Place one bid with maximum `amount`, launching a one-shot browser.
    Returns a result dict."""
    if not ensure_relay():
        return {"ok": False, "error": "relay unavailable"}
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            PROFILE_DIR,
            proxy={"server": "http://127.0.0.1:18080"},
            ignore_https_errors=True,
            headless=True,
            locale="ja-JP",
            timezone_id="Asia/Tokyo",
            user_agent=UA,
        )
        try:
            return await place_bid_on_context(ctx, auction_id, amount)
        finally:
            await ctx.close()


def place_bid_sync(auction_id: str, amount: int) -> dict:
    return asyncio.run(place_bid(auction_id, amount))
