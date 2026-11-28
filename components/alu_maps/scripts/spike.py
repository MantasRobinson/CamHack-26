"""Spike: load one driving route, dump the a11y tree, panel text and network payloads.

Usage: python scripts/spike.py OUT_DIR ORIGIN DEST   (ORIGIN/DEST as "lat,lng")
Writes aria.txt, main_text.txt, url.txt, shot.png and responses/*.txt, then prints integer
candidates in the payloads that round to the displayed distance.
"""

import asyncio
import re
import sys
from pathlib import Path
from urllib.parse import quote

from playwright.async_api import async_playwright

PROFILE = Path(__file__).resolve().parents[1] / ".profiles" / "spike"
DIST_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(km|m|miles?|mi|ft|yd)\b")
UNIT_M = {"km": 1000, "m": 1, "mi": 1609.344, "mile": 1609.344, "miles": 1609.344, "ft": 0.3048}
UNIT_M["yd"] = 0.9144


async def main() -> None:
    out = Path(sys.argv[1])
    origin, dest = sys.argv[2], sys.argv[3]
    (out / "responses").mkdir(parents=True, exist_ok=True)
    url = (
        "https://www.google.com/maps/dir/?api=1"
        f"&origin={quote(origin)}&destination={quote(dest)}&travelmode=driving"
    )
    bodies: list[tuple[str, str]] = []

    async def on_response(resp) -> None:
        if "google.com/maps" not in resp.url:
            return
        try:
            bodies.append((resp.url, await resp.text()))
        except Exception:
            pass

    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(
            str(PROFILE), headless=False, locale="en-GB", viewport={"width": 960, "height": 600}
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        await page.goto("about:blank")
        page.on("response", on_response)
        await page.goto(url)
        try:
            await page.get_by_role("button", name=re.compile(r"(Accept|Reject) all", re.I)).first.click(
                timeout=3000
            )
            print("consent: dismissed")
        except Exception:
            print("consent: none")
        await page.wait_for_timeout(8000)
        main = page.get_by_role("main", name="Directions")
        link = main.get_by_role("link").first
        name = await link.get_attribute("aria-label") or await link.inner_text()
        (out / "url.txt").write_text(f"requested: {url}\nfinal:     {page.url}\n", encoding="utf-8")
        (out / "aria.txt").write_text(await page.locator("body").aria_snapshot(), encoding="utf-8")
        (out / "main_text.txt").write_text(await main.inner_text(), encoding="utf-8")
        await page.screenshot(path=str(out / "shot.png"))
        await ctx.close()

    for i, (u, body) in enumerate(bodies):
        (out / "responses" / f"{i:03d}.txt").write_text(f"{u}\n\n{body}", encoding="utf-8")
    m = DIST_RE.search(name)
    print("first route link:", name)
    if not m:
        print("no distance found")
        return
    value, unit = float(m.group(1).replace(",", "")), m.group(2)
    shown_m = value * UNIT_M[unit]
    decimals = len(m.group(1).split(".")[1]) if "." in m.group(1) else 0
    print(f"displayed: {m.group(0)} -> {shown_m:.0f} m ({decimals} dp)")
    for i, (u, body) in enumerate(bodies):
        for cand in set(re.findall(r"(?<![\d.])(\d{3,7})(?![\d.])", body)):
            c = int(cand)
            if round(c / UNIT_M[unit], decimals) == value and c != round(shown_m):
                print(f"  candidate {c} m in response {i:03d} ({u[:90]})")


asyncio.run(main())
