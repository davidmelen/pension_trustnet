import asyncio
from playwright.async_api import async_playwright

URL = "https://www.trustnet.com/factsheets/O/GQIZ/bny-mellon-multi-asset-balanced-inst-w-acc"

async def main():
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        ctx = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36",
            viewport={"width": 1440, "height": 900},
        )
        page = await ctx.new_page()

        api_hits = []
        async def on_response(resp):
            if "trustnet" in resp.url and resp.status == 200:
                ct = resp.headers.get("content-type", "")
                if "json" in ct:
                    try:
                        body = await resp.json()
                        api_hits.append({"url": resp.url, "body": body})
                    except:
                        pass
        page.on("response", on_response)

        await page.goto(URL, wait_until="networkidle", timeout=60_000)
        await page.wait_for_timeout(5_000)  # extra settle time

        # Save full HTML
        html = await page.content()
        with open("debug_page.html", "w") as f:
            f.write(html)
        print(f"HTML saved ({len(html)} bytes)")

        # Print all API calls made
        print(f"\n--- {len(api_hits)} JSON API responses captured ---")
        for hit in api_hits:
            import json
            body_preview = json.dumps(hit['body'])[:300]
            print(f"\nURL: {hit['url']}")
            print(f"Body preview: {body_preview}")

        # Print table summary
        tables = await page.evaluate("""() => {
            const out = [];
            document.querySelectorAll('table').forEach((t, i) => {
                const rows = [];
                t.querySelectorAll('tr').forEach(tr => {
                    rows.push(Array.from(tr.querySelectorAll('th,td')).map(c => c.innerText.trim()));
                });
                out.push({index: i, class: t.className, id: t.id, rows: rows.slice(0,5)});
            });
            return out;
        }""")
        print(f"\n--- {len(tables)} tables in DOM ---")
        for t in tables:
            print(f"\nTable #{t['index']} class='{t['class']}' id='{t['id']}'")
            for row in t['rows']:
                print(f"  {row}")

        # Look for performance-related text blocks
        perf_text = await page.evaluate("""() => {
            const sel = [
                '[class*="perf"]', '[class*="cumul"]', '[class*="return"]',
                '[id*="perf"]', '[id*="cumul"]',
                '[data-testid*="perf"]', '[data-react-class*="perf"]'
            ].join(',');
            const els = document.querySelectorAll(sel);
            return Array.from(els).slice(0,10).map(e => ({
                tag: e.tagName,
                cls: e.className,
                id: e.id,
                text: e.innerText.slice(0, 300)
            }));
        }""")
        print(f"\n--- {len(perf_text)} performance-related elements ---")
        for el in perf_text:
            print(f"\n<{el['tag']} class='{el['cls']}' id='{el['id']}'>")
            print(f"  {el['text'][:200]}")

        await browser.close()

asyncio.run(main())
