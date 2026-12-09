import asyncio, json
from playwright.async_api import async_playwright

URL = "https://auctions.yahoo.co.jp/jp/auction/j1255454436"

async def main():
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            "/home/hatch/workspace/yahoo-auction-tool/profile",
            proxy={"server": "http://127.0.0.1:18080"}, ignore_https_errors=True,
            headless=True, locale="ja-JP", timezone_id="Asia/Tokyo")
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(2500)
        info = await page.evaluate("""() => {
          const vis = (el) => !!(el.offsetWidth || el.offsetHeight);
          const btns = Array.from(document.querySelectorAll('button, a')).filter(vis)
            .map(el => (el.innerText || '').trim()).filter(t => t && t.length <= 20);
          const bidBtn = Array.from(document.querySelectorAll('button'))
            .find(el => (el.innerText || '').trim() === '入札する');
          return {hasAccount: btns.some(t => t.includes('********')),
                  hasLogin: btns.includes('ログイン'), hasLogout: btns.includes('ログアウト'),
                  bidDisabled: bidBtn ? bidBtn.disabled : null,
                  sample: btns.slice(0, 25)};
        }""")
        print(json.dumps(info, ensure_ascii=False, indent=1))
        await ctx.close()
asyncio.run(main())
