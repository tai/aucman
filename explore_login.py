import asyncio, json
from playwright.async_api import async_playwright

URL = ("https://login.yahoo.co.jp/config/login?auth_lv=pw&.lg=jp&.intl=jp&.src=auc"
       "&.done=https://auctions.yahoo.co.jp/jp/auction/j1255454436")

async def main():
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            "/home/hatch/workspace/yahoo-auction-tool/profile",
            proxy={"server": "http://127.0.0.1:18080"}, ignore_https_errors=True,
            headless=True, locale="ja-JP", timezone_id="Asia/Tokyo")
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(3000)
        info = await page.evaluate("""() => Array.from(document.querySelectorAll('input')).map(el => ({
          type: el.type, name: el.name, id: el.id, placeholder: el.placeholder,
          autocomplete: el.autocomplete, visible: !!(el.offsetWidth || el.offsetHeight)}))""")
        print(json.dumps(info, ensure_ascii=False, indent=1))
        await ctx.close()
asyncio.run(main())
