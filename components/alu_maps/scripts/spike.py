"""Spike: load one walking route, dump the accessibility tree and main panel text.

Usage: python scripts/spike.py OUT_DIR [origin dest w1 w2 w3]
Coordinates default to a throwaway Cambridge route (placeholder, not the ALU config).
"""

import asyncio
import re
import sys
from pathlib import Path
from urllib.parse import quote

from playwright.async_api import async_playwright

DEFAULT = ["52.2053,0.1170", "52.2110,0.1260", "52.2070,0.1190", "52.2085,0.1215", "52.2098,0.1240"]
PROFILE = Path(__file__).resolve().parents[1] / ".profiles" / "spike"


async def main() -> None:
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    s, e, *ws = sys.argv[2:7] if len(sys.argv) >= 7 else DEFAULT
    url = (
        "https://www.google.com/maps/dir/?api=1"
        f"&origin={quote(s)}&destination={quote(e)}&travelmode=walking"
        f"&waypoints={quote('|'.join(ws))}"
    )
    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(
            str(PROFILE),
            headless=False,
            locale="en-GB",
            viewport={"width": 960, "height": 600},
            args=["--window-position=0,0", "--window-size=960,600"],
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto("about:blank")
        await page.goto(url)
        try:
            await page.get_by_role("button", name=re.compile(r"(Accept|Reject) all", re.I)).first.click(
                timeout=3000
            )
            print("consent: dismissed")
        except Exception:
            print("consent: none")
        await page.wait_for_timeout(8000)
        (out / "url.txt").write_text(f"requested: {url}\nfinal:     {page.url}\n", encoding="utf-8")
        (out / "aria.txt").write_text(await page.locator("body").aria_snapshot(), encoding="utf-8")
        main_text = ""
        for sel in ['[role="main"]', "body"]:
            loc = page.locator(sel)
            if await loc.count():
                main_text = await loc.first.inner_text()
                break
        (out / "main_text.txt").write_text(main_text, encoding="utf-8")
        await page.screenshot(path=str(out / "shot.png"))
        print("final url:", page.url)
        await ctx.close()


asyncio.run(main())
