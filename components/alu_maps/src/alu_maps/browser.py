"""Google Maps windows (Playwright) and the pure parsers for what Maps shows and sends.

A reading is accepted only when the page URL and the directions payload both carry this request's
coordinates, the payload's exact metres agree with the displayed text, and both are stable.
"""

import asyncio
import contextlib
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from playwright.async_api import Error as PwError
from playwright.async_api import Page, Playwright

from .models import AluError, Reading

log = logging.getLogger("alu_maps.browser")

COORD_TOL = 1e-6
CONSENT = re.compile(r"(Accept|Reject) all", re.IGNORECASE)
DIST_TEXT = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s(km|m|miles|mile|mi|ft)\b")
UNIT_M = {"km": 1000.0, "m": 1.0, "mi": 1609.344, "mile": 1609.344, "miles": 1609.344, "ft": 0.3048}
PAYLOAD_DIST = re.compile(r'\[(\d+),"(\d[\d,]*(?:\.\d+)? (?:km|m|miles|mile|mi|ft))",\d\]')
FRAG = r'\[\d+,\["((?:[^"\\]|\\.)*)"(,1)?\]\]'
FRAG_LIST = re.compile(r"\[(" + FRAG + r"(?:," + FRAG + r")*)\]")
FRAG_ONE = re.compile(FRAG)
VERBS = ("Head", "Continue", "Turn", "Keep", "Slight", "Make", "Take", "Merge", "Exit", "At ")
VIA = re.compile(r" via (.+?)(?: Fastest| Warning| This route|$)")
COMPASS = {"north", "south", "east", "west", "northeast", "northwest", "southeast", "southwest"}
NOT_ROADS = COMPASS | {"left", "right", "slight left", "slight right", "sharp left", "sharp right"}
TZ_WARNING = "Your destination is in a different time zone"
ZERO_TEXT = "could not calculate driving directions"
BLOCKED = re.compile(r"unusual traffic|not a robot|recaptcha", re.IGNORECASE)


def maps_url(origin: tuple[float, float], dest: tuple[float, float]) -> str:
    return (
        "https://www.google.com/maps/dir/?api=1"
        f"&origin={origin[0]},{origin[1]}&destination={dest[0]},{dest[1]}&travelmode=driving"
    )


def same_point(a: tuple[float, float], b: tuple[float, float]) -> bool:
    return abs(a[0] - b[0]) <= COORD_TOL and abs(a[1] - b[1]) <= COORD_TOL


def page_coords(url: str) -> list[tuple[float, float]]:
    """Coordinates in a rewritten Maps URL: /maps/dir/lat,lng/lat,lng/@..."""
    m = re.search(r"/maps/dir/([^@?]*)", unquote(url))
    if not m:
        return []
    out = []
    for part in m.group(1).split("/"):
        nums = part.split(",")
        if len(nums) == 2:
            with contextlib.suppress(ValueError):
                out.append((float(nums[0]), float(nums[1])))
    return out


def payload_coords(url: str) -> list[tuple[float, float]]:
    """Waypoint coordinates in a /maps/preview/directions request URL (!3d lat !4d lng)."""
    pairs = re.findall(r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)", unquote(url))
    return [(float(a), float(b)) for a, b in pairs]


def matches(coords: list[tuple[float, float]], origin, dest) -> bool:
    return len(coords) >= 2 and same_point(coords[0], origin) and same_point(coords[1], dest)


def parse_distance_text(text: str) -> tuple[str, float, float] | None:
    """'8.0 km' -> ('8.0 km', 8000.0, tolerance_m). Tolerance is half the displayed resolution."""
    m = DIST_TEXT.search(text)
    if not m:
        return None
    num, unit = m.group(1).replace(",", ""), m.group(2)
    decimals = len(num.split(".")[1]) if "." in num else 0
    factor = UNIT_M[unit]
    tol = 50.0 if unit == "m" else 0.5 * factor / 10**decimals
    return m.group(0), float(num) * factor, tol


def via_roads(link: str) -> list[str]:
    """Roads named in a route link's summary: '... via National Highway 1 and National Highway A1'."""
    m = VIA.search(link)
    return [r.strip() for r in re.split(r",| and ", m.group(1)) if r.strip()] if m else []


def agrees(exact_m: float, displayed: str) -> bool:
    parsed = parse_distance_text(displayed)
    return parsed is not None and abs(exact_m - parsed[1]) <= parsed[2] + 1.0


def parse_payload(body: str) -> dict:
    """Selected route's exact distance, first maneuver, road names and tz warning from the payload."""
    dist = PAYLOAD_DIST.search(body)
    if not dist:
        raise AluError("MAPS_PAYLOAD_UNREADABLE", "directions payload has no distance tuple")
    lists = [FRAG_ONE.findall(m.group(1)) for m in FRAG_LIST.finditer(body)]
    maneuvers = [f for f in lists if f and (f[0][0].startswith(VERBS) or any(b for _, b in f))]
    if not maneuvers:
        raise AluError("MAPS_PAYLOAD_UNREADABLE", "directions payload has no maneuvers")
    heading = "".join(text for text, _ in maneuvers[0])
    roads: list[str] = []
    for frags in maneuvers:
        prev = ""
        for text, bold in frags:
            # "Head toward X": X is a landmark the heading points at, not a road travelled.
            if (
                bold
                and text.lower() not in NOT_ROADS
                and not prev.endswith("toward ")
                and (text not in roads)
            ):
                roads.append(text)
            prev = text
    return {
        "distance_m": float(dist.group(1)),
        "distance_text": dist.group(2),
        "heading_text": heading,
        "roads": roads,
        "maneuvers": ["".join(text for text, _ in f) for f in maneuvers],
        "tz_warning": TZ_WARNING in body,
        "old_eyre": "old eyre" in body.lower(),
    }


@dataclass
class _Payload:
    url: str
    body: bytes
    t: float


class MapsWindow:
    """One headed Chromium window with its own persistent profile."""

    def __init__(self, name: str, profile_dir: Path, pos, size, locale: str = "en-GB") -> None:
        self.name = name
        self.profile_dir = profile_dir
        self.pos, self.size, self.locale = pos, size, locale
        self.page: Page | None = None
        self._ctx = None
        self._payloads: list[_Payload] = []
        self._consent_done = False

    async def start(self, pw: Playwright) -> None:
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._ctx = await pw.chromium.launch_persistent_context(
            str(self.profile_dir),
            headless=False,
            locale=self.locale,
            no_viewport=True,
            args=[
                f"--window-position={self.pos[0]},{self.pos[1]}",
                f"--window-size={self.size[0]},{self.size[1]}",
            ],
        )
        self.page = self._ctx.pages[0] if self._ctx.pages else await self._ctx.new_page()
        self.page.on("response", self._on_response)

    async def close(self) -> None:
        if self._ctx:
            await self._ctx.close()

    async def _on_response(self, resp) -> None:
        if "/maps/preview/directions" in resp.url:
            with contextlib.suppress(PwError):
                self._payloads.append(_Payload(resp.url, await resp.body(), time.monotonic()))

    async def _consent(self) -> None:
        if self._consent_done:
            return
        with contextlib.suppress(PwError):
            await self.page.get_by_role("button", name=CONSENT).first.click(timeout=3000)
            log.info("%s: consent dismissed", self.name)
        self._consent_done = True

    async def _check_blocked(self) -> None:
        if "/sorry/" in self.page.url:
            raise AluError("MAPS_BLOCKED", f"{self.name}: Google 'sorry' page at {self.page.url}")
        with contextlib.suppress(PwError):
            text = await self.page.locator("body").inner_text(timeout=1000)
            if BLOCKED.search(text) and "/maps/" not in self.page.url:
                raise AluError("MAPS_BLOCKED", f"{self.name}: unusual traffic / captcha page")

    async def _route_link_text(self) -> str | None:
        """aria name of the first route link in main 'Directions' that shows a distance."""
        main = self.page.get_by_role("main", name="Directions")
        links = main.get_by_role("link")
        with contextlib.suppress(PwError):
            for i in range(min(await links.count(), 5)):
                name = await links.nth(i).get_attribute("aria-label", timeout=500)
                name = name or await links.nth(i).inner_text(timeout=500)
                name = " ".join((name or "").split())
                if name and DIST_TEXT.search(name):
                    return name
        return None

    async def _zero_state(self) -> bool:
        with contextlib.suppress(PwError):
            text = await self.page.get_by_role("main").first.inner_text(timeout=500)
            return ZERO_TEXT in text
        return False

    def _payload_for(self, origin, dest) -> _Payload | None:
        for p in reversed(self._payloads):
            if matches(payload_coords(p.url), origin, dest):
                return p
        return None

    def _decode_payload(self, p: _Payload) -> dict:
        try:
            body = p.body.decode("utf-8")
        except UnicodeDecodeError as e:
            raise AluError(
                "MAPS_PAYLOAD_UNREADABLE",
                f"{self.name}: directions payload is binary; delete {self.profile_dir} and redo consent",
            ) from e
        return parse_payload(body)

    async def read_sync(self, origin, dest, timeout_s: float, stable_s: float) -> Reading:
        """about:blank, load, then wait for a matching, agreeing reading stable for stable_s."""
        url = maps_url(origin, dest)
        self._payloads.clear()
        await self.page.goto("about:blank")
        t0 = time.monotonic()
        await self.page.goto(url)
        await self._consent()
        stale, last, since = 0, None, 0.0
        zero_route = same_point(origin, dest)
        while time.monotonic() - t0 < timeout_s:
            await self._check_blocked()
            now = time.monotonic()
            if not matches(page_coords(self.page.url), origin, dest):
                stale += 1 if last is not None else 0
                last = None
                await asyncio.sleep(0.2)
                continue
            if zero_route and await self._zero_state():
                key = ("ZERO",)
                reading = Reading(url, 0.0, "", "", [], False, True, 0)
            else:
                link = await self._route_link_text()
                p = self._payload_for(origin, dest)
                if link is None or p is None:
                    await asyncio.sleep(0.2)
                    continue
                info = self._decode_payload(p)
                shown = parse_distance_text(link)
                if not agrees(info["distance_m"], shown[0]) or shown[0] != info["distance_text"]:
                    stale += 1
                    last = None
                    await asyncio.sleep(0.2)
                    continue
                key = (info["distance_m"], shown[0])
                reading = Reading(
                    url,
                    info["distance_m"],
                    shown[0],
                    info["heading_text"],
                    list(dict.fromkeys([*info["roads"], *via_roads(link)])),
                    info["tz_warning"] or "different time zone" in link,
                    False,
                    0,
                    raw={
                        "old_eyre": info["old_eyre"],
                        "link": link,
                        "maneuvers": info["maneuvers"],
                    },
                )
            if key != last:
                if last is not None:
                    stale += 1
                last, since = key, now
            elif now - since >= stable_s:
                reading.latency_ms = int((since - t0) * 1000)
                reading.stale_retries = stale
                return reading
            await asyncio.sleep(0.1)
        raise AluError(
            "MAPS_TIMEOUT", f"{self.name}: no stable reading in {timeout_s:.0f} s ({url})"
        )

    async def read_async(self, origin, dest, timeout_s: float) -> Reading:
        """No about:blank, no stability wait: take the first distance shown. May be stale."""
        url = maps_url(origin, dest)
        t0 = time.monotonic()
        await self.page.goto(url, wait_until="commit")
        await self._consent()
        zero_route = same_point(origin, dest)
        while time.monotonic() - t0 < timeout_s:
            await self._check_blocked()
            if zero_route and await self._zero_state():
                return Reading(
                    url, 0.0, "", "", [], False, True, int((time.monotonic() - t0) * 1000)
                )
            link = await self._route_link_text()
            if link and self._payloads:
                p = self._payloads[-1]
                info = self._decode_payload(p)
                fresh = matches(page_coords(self.page.url), origin, dest) and matches(
                    payload_coords(p.url), origin, dest
                )
                return Reading(
                    url,
                    info["distance_m"],
                    parse_distance_text(link)[0],
                    info["heading_text"],
                    list(dict.fromkeys([*info["roads"], *via_roads(link)])),
                    info["tz_warning"],
                    False,
                    int((time.monotonic() - t0) * 1000),
                    stale_suspected=not fresh,
                    raw={
                        "old_eyre": info["old_eyre"],
                        "link": link,
                        "maneuvers": info["maneuvers"],
                    },
                )
            await asyncio.sleep(0.05)
        raise AluError("MAPS_TIMEOUT", f"{self.name}: no reading in {timeout_s:.0f} s ({url})")
