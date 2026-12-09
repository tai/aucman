import asyncio, json
from playwright.async_api import async_playwright

URL = "https://auctions.yahoo.co.jp/jp/auction/j1255454436"

async def main():
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            "/home/hatch/workspace/yahoo-auction-tool/profile",
            proxy={"server": "http://127.0.0.1:18080"}, ignore_https_errors=True,
            headless=True, locale="ja-JP", timezone_id="Asia/Tokyo",
            viewport={"width": 1400, "height": 1000})
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto(URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(2500)
        btn = page.get_by_role("button", name="入札する", exact=True).first
        await btn.scroll_into_view_if_needed()
        await btn.click()
        await page.wait_for_timeout(5000)
        print("frames:", [f.url for f in page.frames])
        for fr in page.frames:
            try:
                inputs = await fr.evaluate("""() => Array.from(document.querySelectorAll('input')).map(el => ({
                  type: el.type, name: el.name, id: el.id, ph: el.placeholder,
                  visible: !!(el.offsetWidth || el.offsetHeight)}))""")
                vis = [i for i in inputs if i["visible"]]
                if vis:
                    print("frame", fr.url[:80], "visible inputs:", json.dumps(vis, ensure_ascii=False))
                btns = await fr.evaluate("""() => Array.from(document.querySelectorAll('button, a'))
                  .filter(el => !!(el.offsetWidth || el.offsetHeight))
                  .map(el => (el.innerText || '').trim()).filter(t => t && t.length <= 20)""")
                interesting = [b for b in btns if '入札' in b or '確認' in b or '円' in b]
                if interesting:
                    print("frame", fr.url[:80], "buttons:", interesting)
            except Exception as e:
                print("frame err", fr.url[:60], e)
        await page.screenshot(path="shots/modal.png")
        await ctx.close()
asyncio.run(main())
