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
          const out = [];
          const all = Array.from(document.querySelectorAll('*'));
          for (const el of all) {
            const t = (el.innerText || '').trim();
            if (t === '入札する' || t === '入札') {
              out.push({tag: el.tagName, cls: el.className && el.className.baseVal !== undefined ? '' : String(el.className).slice(0,120),
                        role: el.getAttribute('role'), href: el.getAttribute('href'),
                        html: el.outerHTML.slice(0, 400)});
            }
          }
          return out.slice(0, 8);
        }""")
        print(json.dumps(info, ensure_ascii=False, indent=1))
        await ctx.close()
asyncio.run(main())
