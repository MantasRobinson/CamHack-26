"""Spike: load the v2 test routes, dump a11y tree, panel text, details and directions payloads.

Usage: python scripts/spike.py OUT_DIR [LOCALE]
"""

import asyncio
import contextlib
import json
import re
import sys
import tomllib
from pathlib import Path

from playwright.async_api import Error as PwError
from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
NL = json.loads((ROOT / "number_line.json").read_text(encoding="utf-8"))
CFG = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))["browser"]
ROUTES = {
    "add_w3_e5": (("W", 3), ("E", 5)),
    "sub_e5_e3": (("E", 5), ("E", 3)),
    "sub_e3_e5": (("E", 3), ("E", 5)),
    "zero_e4_e4": (("E", 4), ("E", 4)),
    "long_w200_e200": (("W", 200), ("E", 200)),
}
CONSENT = re.compile(r"(Accept|Reject) all", re.IGNORECASE)


def url_for(o, d) -> str:
    (olat, olng), (dlat, dlng) = NL[o[0]][o[1]], NL[d[0]][d[1]]
    return (
        "https://www.google.com/maps/dir/?api=1"
        f"&origin={olat},{olng}&destination={dlat},{dlng}&travelmode=driving"
    )


async def try_click(locator, timeout_ms: int = 3000) -> bool:
    try:
        await locator.first.click(timeout=timeout_ms)
    except PwError:
        return False
    return True


async def set_km(page) -> str:
    if not await try_click(page.get_by_role("button", name="Options")):
        return "no Options button"
    await page.wait_for_timeout(1000)
    dump = await page.locator("body").aria_snapshot()
    ok = await try_click(page.get_by_role("radio", name=re.compile(r"^km$", re.IGNORECASE)))
    await page.keyboard.press("Escape")
    return ("clicked km" if ok else "km radio not found") + "\n\n" + dump


async def main() -> None:
    out = Path(sys.argv[1])
    locale = sys.argv[2] if len(sys.argv) > 2 else CFG["locale"]
    w, h = CFG["window_size"]
    x, y = CFG["window_a_pos"]
    async with async_playwright() as p:
        ctx = await p.chromium.launch_persistent_context(
            str(ROOT / ".profiles" / f"spike-{locale}"),
            headless=False,
            locale=locale,
            no_viewport=True,
            args=[f"--window-position={x},{y}", f"--window-size={w},{h}"],
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        payloads: list[tuple[str, str]] = []

        async def on_response(resp) -> None:
            if "/maps/preview/directions" in resp.url:
                with contextlib.suppress(PwError):
                    payloads.append((resp.url, await resp.text()))

        page.on("response", on_response)
        for i, (name, (o, d)) in enumerate(ROUTES.items()):
            rd = out / locale / name
            rd.mkdir(parents=True, exist_ok=True)
            payloads.clear()
            url = url_for(o, d)
            await page.goto("about:blank")
            await page.goto(url)
            if i == 0:
                consent = await try_click(page.get_by_role("button", name=CONSENT))
                print("consent:", "dismissed" if consent else "none")
            await page.wait_for_timeout(8000)
            if i == 0:
                (out / locale / "units.txt").write_text(await set_km(page), encoding="utf-8")
                await page.wait_for_timeout(3000)
            main_ = page.get_by_role("main").first
            (rd / "url.txt").write_text(f"requested: {url}\nfinal:     {page.url}\n", "utf-8")
            (rd / "aria.txt").write_text(await page.locator("body").aria_snapshot(), "utf-8")
            text = await main_.inner_text() if await main_.count() else "<no main>"
            (rd / "main_text.txt").write_text(text, "utf-8")
            await page.screenshot(path=str(rd / "shot.png"))
            if await try_click(page.get_by_role("button", name="Details")):
                await page.wait_for_timeout(3000)
                (rd / "details_aria.txt").write_text(
                    await page.locator("body").aria_snapshot(), "utf-8"
                )
            for j, (u, body) in enumerate(payloads):
                (rd / f"payload_{j}.txt").write_text(f"{u}\n\n{body}", "utf-8")
            print(f"{name}: {len(payloads)} payload(s), final {page.url[:110]}")
            await page.wait_for_timeout(3000)
        await ctx.close()


asyncio.run(main())
