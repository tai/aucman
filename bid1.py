#!/usr/bin/env python3
"""Interactive 1-yen bid test on the Surface Go item (j1255454436).

- Uses the persistent Playwright profile (profile/).
- If not logged in, prompts on stdout: NEED_IDENTIFIER -> reads a line from
  stdin (phone number), then NEED_CODE -> reads the SMS code from stdin.
- Places ONE bid with max amount 1 yen, following the on-page bid flow.
- Prints STATUS:/RESULT: lines and saves screenshots to shots/.
Read the companion instructions before running unattended.
"""
import asyncio
import json
import os
import re
import sys

from playwright.async_api import async_playwright

from blocklist import install_blocking

ITEM_URL = "https://auctions.yahoo.co.jp/jp/auction/j1255454436"
PROFILE_DIR = "/home/hatch/workspace/yahoo-auction-tool/profile"
SHOTS = "/home/hatch/workspace/yahoo-auction-tool/shots"
BID_AMOUNT = sys.argv[1] if len(sys.argv) > 1 else "1"

os.makedirs(SHOTS, exist_ok=True)


def status(msg):
    print(f"STATUS: {msg}", flush=True)


def result(obj):
    print("RESULT: " + json.dumps(obj, ensure_ascii=False), flush=True)


async def read_stdin_line():
    loop = asyncio.get_running_loop()
    line = await loop.run_in_executor(None, sys.stdin.readline)
    return (line or "").strip()


async def shot(page, name):
    try:
        await page.screenshot(path=os.path.join(SHOTS, name), full_page=False)
    except Exception as e:
        status(f"screenshot {name} failed: {e}")


async def page_text(page):
    try:
        return await page.evaluate("() => document.body ? document.body.innerText : ''")
    except Exception:
        return ""


async def click_text(page, texts, timeout=8000):
    """Click a button/link whose visible text exactly equals one of `texts`
    (ancestor elements also match text= locators, so be strict here)."""
    for t in texts:
        for make in (
            lambda: page.get_by_role("button", name=t, exact=True),
            lambda: page.get_by_role("link", name=t, exact=True),
            lambda: page.locator("button, a").filter(has_text=re.compile("^\\s*" + re.escape(t) + "\\s*$")),
        ):
            try:
                loc = make().first
                if await loc.is_visible(timeout=1500) and await loc.is_enabled(timeout=1500):
                    await loc.click(timeout=timeout)
                    return t
            except Exception:
                continue
    return None


async def read_item(page):
    raw = await page.eval_on_selector("#__NEXT_DATA__", "el => el.textContent")
    data = json.loads(raw)

    def find(node, depth=0):
        if not isinstance(node, dict) or depth > 12:
            return None
        if isinstance(node.get("auctionId"), str) and isinstance(node.get("price"), (int, float)) and node.get("endTime"):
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
    return {k: item.get(k) for k in ["auctionId", "title", "price", "bids", "biddersNum", "status", "endTime"]}


async def is_logged_in(page):
    # Signals on the item page (verified 2026-12-08):
    # - logged in: masked account id (tya********) visible in the header,
    #   no ログイン button, 入札する button enabled. ログアウト is inside a
    #   hidden dropdown, and マイオク is always shown: neither is a signal.
    return await page.evaluate(
        """() => {
          const vis = (el) => !!(el.offsetWidth || el.offsetHeight);
          const texts = Array.from(document.querySelectorAll('a, button')).filter(vis)
            .map(el => (el.innerText || '').trim());
          if (texts.some(t => t.includes('********'))) return true;
          if (texts.includes('ログアウト')) return true;
          return false;
        }"""
    )


async def find_code_input(page):
    """Locate the confirmation-code input. On the additional-auth page it is
    a plain text input, so match by context: a visible input that is neither
    the login-identifier field nor the site search box, on a page that asks
    for a 確認コード."""
    handle = await page.evaluate_handle(
        """() => {
          const vis = (el) => !!(el.offsetWidth || el.offsetHeight);
          const bodyText = document.body ? document.body.innerText : '';
          if (!bodyText.includes('確認コード')) return null;
          const inputs = Array.from(document.querySelectorAll('input')).filter(vis);
          const bad = (el) => el.name === 'login' || el.name === 'handle' || /search|検索/i.test([el.name, el.id, el.placeholder].join(' '));
          const cand = inputs.filter(el => !bad(el) && ['text', 'tel', 'number', ''].includes(el.type));
          const hinted = cand.find(el => /code|確認|数字/i.test([el.name, el.id, el.placeholder, el.className].join(' ')));
          return hinted || cand[0] || null;
        }"""
    )
    try:
        el = handle.as_element() if handle else None
    except Exception:
        el = None
    return el


async def do_login(page):
    """State-machine login: identifier -> send SMS code -> SMS code ->
    (possible) additional email-code step -> item page.
    Prompts: NEED_IDENTIFIER / NEED_CODE (SMS) / NEED_EMAIL_CODE."""
    login_url = (
        "https://login.yahoo.co.jp/config/login?auth_lv=pw&.lg=jp&.intl=jp&.src=auc"
        "&.done=" + ITEM_URL
    )
    await page.goto(login_url, wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(4000)

    identifier = None
    for round_no in range(10):
        if "login.yahoo.co.jp" not in page.url:
            status(f"LOGGED_IN url={page.url}")
            return True
        text = await page_text(page)
        await shot(page, f"login_r{round_no}.png")
        try:
            inputs_dbg = await page.evaluate(
                """() => Array.from(document.querySelectorAll('input'))
                     .filter(el => !!(el.offsetWidth || el.offsetHeight))
                     .map(el => ({type: el.type, name: el.name, id: el.id, ph: el.placeholder}))"""
            )
            status(f"[r{round_no}] visible inputs: " + json.dumps(inputs_dbg, ensure_ascii=False))
        except Exception as e:
            status(f"[r{round_no}] input dump failed: {e}")

        # 0) image CAPTCHA gate (appears after repeated attempts)
        try:
            cap = page.locator('input[name="captcha_answer"]').first
            if await cap.is_visible(timeout=800):
                await shot(page, "captcha.png")
                status("NEED_CAPTCHA")
                answer = await read_stdin_line()
                if not answer:
                    result({"ok": False, "stage": "login", "error": "no captcha answer given"})
                    return False
                await cap.fill(answer)
                clicked = await click_text(page, ["次へ", "ログイン", "確認"])
                status(f"[r{round_no}] captcha submitted, clicked={clicked}")
                await page.wait_for_timeout(3000)
                continue
        except Exception:
            pass

        # 1) "send code" offer comes before any code field
        if "確認コードを送信" in text and await find_code_input(page) is None:
            c = await click_text(page, ["確認コードを送信"])
            status(f"[r{round_no}] send-code clicked={c}")
            await page.wait_for_timeout(2500)
            continue

        # 2) code input present?
        code_loc = await find_code_input(page)
        if code_loc is not None:
            by_email = "メールアドレス" in text and "届いた確認コード" in text
            status("NEED_EMAIL_CODE" if by_email else "NEED_CODE")
            code = await read_stdin_line()
            if not code:
                result({"ok": False, "stage": "login", "error": "no code given"})
                return False
            await code_loc.fill(code)
            clicked = await click_text(page, ["認証する", "ログイン", "確認", "次へ", "認証"])
            status(f"[r{round_no}] code submitted ({'email' if by_email else 'sms'}), clicked={clicked}")
            await page.wait_for_timeout(4000)
            continue

        # 3) identifier field? (the real login field is name="handle";
        #    never a code box — code boxes are handled in branch 2)
        id_filled = False
        for sel in ['input[name="handle"]', 'input[placeholder*="携帯電話番号"]', 'input[name="login"]']:
            try:
                loc = page.locator(sel).first
                if await loc.is_visible(timeout=800):
                    if identifier is None:
                        status("NEED_IDENTIFIER")
                        identifier = await read_stdin_line()
                        if not identifier:
                            result({"ok": False, "stage": "login", "error": "no identifier given"})
                            return False
                    await loc.fill(identifier)
                    id_filled = True
                    break
            except Exception:
                continue
        if id_filled:
            clicked = await click_text(page, ["次へ", "次に進む", "ログイン"])
            status(f"[r{round_no}] identifier submitted, clicked={clicked}")
            await page.wait_for_timeout(3000)
            continue

        # 4) passkey screen detour
        if "他の方法でログイン" in text:
            c = await click_text(page, ["他の方法でログイン"])
            status(f"[r{round_no}] alt-login clicked={c}")
            await page.wait_for_timeout(2000)
            continue

        await page.wait_for_timeout(2000)

    result({"ok": False, "stage": "login", "error": "login state machine did not finish",
            "url": page.url, "pageTextHead": (await page_text(page))[:300]})
    return False


async def dump_bid_ui(page):
    info = await page.evaluate(
        """() => {
          const out = {inputs: [], buttons: []};
          document.querySelectorAll('input').forEach(el => {
            out.inputs.push({type: el.type, name: el.name, placeholder: el.placeholder,
                             id: el.id, visible: !!(el.offsetWidth || el.offsetHeight)});
          });
          document.querySelectorAll('button, a').forEach(el => {
            const t = (el.innerText || '').trim();
            if (t && t.length <= 30) out.buttons.push(t);
          });
          return out;
        }"""
    )
    status("BID_UI " + json.dumps(info, ensure_ascii=False)[:1500])


async def do_bid(page):
    await page.goto(ITEM_URL, wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(2500)
    await shot(page, "bid_1_item.png")
    item_before = await read_item(page)
    status(f"item before bid: {json.dumps(item_before, ensure_ascii=False)}")
    await dump_bid_ui(page)

    # Bid amount input: only accept inputs that plausibly belong to the bid
    # form (never the site search box or other generic text fields).
    async def find_amount_input():
        handle = await page.evaluate_handle(
            """() => {
              const vis = (el) => !!(el.offsetWidth || el.offsetHeight);
              const bad = (el) => /search|検索/i.test([el.name, el.id, el.placeholder].join(' '));
              const good = (el) => /bid|price|amount|金額|入札/i.test([el.name, el.id, el.placeholder].join(' '));
              const inputs = Array.from(document.querySelectorAll('input')).filter(vis).filter(el => !bad(el));
              return inputs.find(good) || inputs.find(el => el.type === 'number' || el.type === 'tel') || null;
            }"""
        )
        el = handle.as_element() if handle else None
        return el

    amount_loc = await find_amount_input()
    if amount_loc is None:
        # The bid panel opens from the 入札する button (enabled when logged
        # in). It renders slowly: poll for its amount input (#inputPrice,
        # type=tel) for up to ~20s.
        c = await click_text(page, ["入札する"], timeout=8000)
        status(f"bid-open clicked={c}")
        for _ in range(10):
            await page.wait_for_timeout(2000)
            amount_loc = await find_amount_input()
            if amount_loc is not None:
                break
        await shot(page, "bid_2_opened.png")
        await dump_bid_ui(page)
    if amount_loc is None:
        result({"ok": False, "stage": "bid", "error": "amount input not found even after opening bid form",
                "url": page.url, "pageTextHead": (await page_text(page))[:400]})
        return False

    await amount_loc.fill(BID_AMOUNT)
    status(f"amount filled: {BID_AMOUNT}")
    await page.wait_for_timeout(800)
    await shot(page, "bid_3_filled.png")
    # Yahoo enforces a minimum increment. The modal always shows an
    # "N円から入札できます" hint, so the real signal is the confirm button
    # being disabled while that hint is present.
    panel_text = await page_text(page)
    m = re.search(r"([\d,]+)円から入札できます", panel_text)
    if m:
        confirm_disabled = await page.evaluate(
            """() => {
              const btns = Array.from(document.querySelectorAll('button'));
              const b = btns.find(x => (x.innerText || '').trim() === '確認する');
              return b ? (b.disabled || String(b.className).includes('disabled') ||
                          b.getAttribute('aria-disabled') === 'true') : null;
            }"""
        )
        status(f"min-bid hint={m.group(1)}, confirm disabled={confirm_disabled}")
        if confirm_disabled:
            result({"ok": False, "stage": "bid", "error": "below minimum increment",
                    "minBid": int(m.group(1).replace(",", "")), "amount": BID_AMOUNT})
            return False

    c = await click_text(page, ["確認する", "入札を確認", "入札する"], timeout=8000)
    status(f"bid-submit clicked={c}")
    await page.wait_for_timeout(3000)
    await shot(page, "bid_4_confirm.png")
    text = await page_text(page)
    status("confirm page text head: " + re.sub(r"\s+", " ", text)[:400])

    # Confirmation modal: the final button's label is two lines,
    # "上記のガイドライン等、情報提供に同意して / 入札する", so match by
    # substring inside the dialog rather than exact text.
    if "入札内容の確認" in text or "同意して" in text:
        handle = await page.evaluate_handle(
            """() => {
              const vis = (el) => !!(el.offsetWidth || el.offsetHeight);
              const btns = Array.from(document.querySelectorAll('button')).filter(vis);
              return btns.find(b => (b.innerText || '').includes('同意して') && (b.innerText || '').includes('入札する'))
                     || btns.find(b => (b.innerText || '').includes('入札内容の確認')) || null;
            }"""
        )
        el = handle.as_element() if handle else None
        if el is not None:
            await el.scroll_into_view_if_needed()
            await el.click()
            status("bid-confirm clicked=同意して入札する")
        else:
            status("bid-confirm button not found")
        await page.wait_for_timeout(3500)
        await shot(page, "bid_5_done.png")

    text = await page_text(page)
    head = re.sub(r"\s+", " ", text)[:600]
    status("after-bid text head: " + head)

    await page.goto(ITEM_URL, wait_until="domcontentloaded", timeout=60000)
    await page.wait_for_timeout(2500)
    item_after = await read_item(page)
    await shot(page, "bid_6_after.png")
    ok_signals = [s for s in ["最高入札者", "入札しました", "あなたが最高入札者"] if s in text or s in (await page_text(page))]
    result({"ok": bool(ok_signals) or (item_after and item_before and item_after.get("bids", 0) > item_before.get("bids", 0)),
            "stage": "bid", "signals": ok_signals,
            "itemBefore": item_before, "itemAfter": item_after})
    return True


async def main():
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            PROFILE_DIR,
            proxy={"server": "http://127.0.0.1:18080"},
            ignore_https_errors=True,
            headless=True,
            locale="ja-JP",
            timezone_id="Asia/Tokyo",
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) Gecko/20100101 Firefox/133.0",
        )
        block_stats = await install_blocking(ctx)
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(ITEM_URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(2000)
        if await is_logged_in(page):
            status("already logged in")
        else:
            status("not logged in -> starting login flow")
            if not await do_login(page):
                await ctx.close()
                return
        await do_bid(page)
        status(f"blocked {block_stats['blocked']} ad/tracking requests "
               f"({', '.join(sorted(block_stats['hosts'])) or 'none'})")
        await ctx.close()
        status("DONE")


if __name__ == "__main__":
    asyncio.run(main())
