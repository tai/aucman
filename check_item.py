import asyncio, json
from poc_multipage import read_item, ITEM_URL
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            "/home/hatch/workspace/yahoo-auction-tool/profile",
            proxy={"server": "http://127.0.0.1:18080"}, ignore_https_errors=True,
            headless=True, locale="ja-JP", timezone_id="Asia/Tokyo")
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        print(json.dumps(await read_item(page, ITEM_URL), ensure_ascii=False))
        await ctx.close()
asyncio.run(main())
