"""MapsALU: picks the two number-line points, asks a backend for the route, decodes via tables.

Backends return raw Readings (what the route service said). Only decode.py turns them into results,
and only through the committed lookup tables.
"""

import asyncio
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from . import COMPONENT_DIR
from .browser import MapsWindow, maps_url, same_point
from .decode import GOOGLE_ROADS, decode, has_heading, index_of
from .models import (
    BACKEND_LABEL,
    AluDetail,
    AluError,
    AluRequest,
    AluResponse,
    Endpoint,
    Flags,
    Reading,
    Timestamps,
)

log = logging.getLogger("alu_maps.engine")

Point = tuple[float, float]
EventSink = Callable[[str, dict], Awaitable[None]]
OSRM_ROADS = frozenset({"Eyre Highway"})


def load_json(name: str) -> dict | None:
    path = COMPONENT_DIR / name
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def now_ms() -> int:
    return time.time_ns() // 1_000_000


class NumberLine:
    def __init__(self, doc: dict) -> None:
        self.doc = doc
        self.unit_m = float(doc["unit_m"])
        self.points = {side: [tuple(p) for p in doc[side]] for side in "WES"}
        # Nominal signed position in units (east positive) of every point, for the fake backend.
        offset = {"W": (-1, 0), "E": (1, 0), "S": (1, int(doc["s_offset"]))}
        self.position = {
            p: offset[side][0] * k + offset[side][1]
            for side in "WES"
            for k, p in enumerate(self.points[side])
        }

    def point(self, side: str, k: int) -> Point:
        return self.points[side][k]

    def public(self) -> dict:
        """The /number_line payload."""
        keys = ("p0", "p0_name", "unit_m", "time_zones", "W", "E", "S")
        return {k: self.doc[k] for k in keys}


# ---------------------------------------------------------------- backends


class Backend:
    name = "google"
    replay = False
    windows = 2
    allowed_roads = GOOGLE_ROADS

    async def start(self) -> None: ...

    async def close(self) -> None: ...

    async def read(self, window: int, o: Point, d: Point, sync: bool) -> Reading:
        raise NotImplementedError

    def self_test_status(self) -> dict:
        return {}


class GoogleBackend(Backend):
    """Two headed Maps windows. SYNC uses both; ASYNC uses window A only."""

    def __init__(self, cfg: dict, number_line: NumberLine) -> None:
        b = cfg["browser"]
        self.timing = cfg["timing"]
        self.nl = number_line
        prof = COMPONENT_DIR / ".profiles"
        self.wins = [
            MapsWindow("A", prof / "window_a", b["window_a_pos"], b["window_size"], b["locale"]),
            MapsWindow("B", prof / "window_b", b["window_b_pos"], b["window_size"], b["locale"]),
        ]
        self.self_test: dict = {"A": None, "B": None}
        self._pw = None

    async def start(self) -> None:
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        for w in self.wins:
            await w.start(self._pw)

    async def close(self) -> None:
        for w in self.wins:
            await w.close()
        if self._pw:
            await self._pw.stop()

    async def read(self, window: int, o: Point, d: Point, sync: bool) -> Reading:
        w = self.wins[window]
        t = self.timing
        if sync:
            return await w.read_sync(o, d, t["load_timeout_s"], t["stable_s"])
        return await w.read_async(o, d, t["load_timeout_s"])

    async def run_self_test(self) -> dict:
        """Each window loads ADD W[3]->E[5]: exact metres must agree with the displayed km text."""
        o, d = self.nl.point("W", 3), self.nl.point("E", 5)

        async def one(i: int) -> dict:
            try:
                r = await self.read(i, o, d, sync=True)
            except AluError as e:
                return {"ok": False, "distance_m": None, "displayed_text": None, "message": str(e)}
            ok = r.displayed_text.endswith(" km")
            msg = None if ok else f"distance shown in {r.displayed_text!r}, expected km"
            return {"ok": ok, "distance_m": r.distance_m, "displayed_text": r.displayed_text,
                    "message": msg}  # fmt: skip

        a, b = await asyncio.gather(one(0), one(1))
        self.self_test = {"A": a, "B": b}
        for name, res in self.self_test.items():
            (log.info if res["ok"] else log.error)("self-test window %s: %s", name, res)
        return self.self_test

    def self_test_status(self) -> dict:
        return self.self_test


class FakeBackend(Backend):
    """Deterministic stand-in for Maps: exact along-road distance plus noise, random delay.

    It plays the part of the route service (it knows where the points are on the road), so it is
    the one place outside build scripts allowed to measure. `faults` lets tests inject misreads.
    """

    name = "fake"
    replay = True

    def __init__(self, nl: NumberLine, noise_units=0.2, delay_s=(1.0, 4.0), seed=None) -> None:
        self.nl = nl
        self.noise_units = noise_units
        self.delay_s = delay_s
        self.rng = random.Random(seed)
        self.faults: list[Callable[[int, Reading], Reading | None]] = []
        self.calls = 0

    def _true(self, o: Point, d: Point) -> Reading:
        po, pd = self.nl.position[o], self.nl.position[d]
        url = maps_url(o, d)
        if same_point(o, d):
            return Reading(url, 0.0, "", "", [], False, True, 0)
        along = pd - po  # signed units, east positive
        so, sd = ("W" if po < 0 else "E"), ("W" if pd < 0 else "E")
        u = self.nl.unit_m
        dist = abs(along) * u + self.rng.uniform(-self.noise_units, self.noise_units) * u
        dist = max(dist, 1.0)
        direction = "east" if along > 0 else "west"
        road = "National Highway A1" if so == "E" and sd == "E" else "National Highway 1"
        roads = [road] if so == sd else ["National Highway 1", "National Highway A1"]
        shown = f"{dist / 1000:.1f} km" if dist < 100_000 else f"{dist / 1000:.0f} km"
        first = f"Head {direction} on {roads[0] if direction == 'east' else roads[-1]}"
        steps = [first] + [f"Continue onto {r}" for r in roads[1:]]
        return Reading(
            url, float(round(dist)), shown, first, roads, so != sd, False, 0,
            raw={"maneuvers": steps},
        )  # fmt: skip

    async def read(self, window: int, o: Point, d: Point, sync: bool) -> Reading:
        self.calls += 1
        t0 = time.monotonic()
        if self.delay_s[1] > 0:
            await asyncio.sleep(self.rng.uniform(*self.delay_s))
        r = self._true(o, d)
        for fault in self.faults:
            r = fault(window, r) or r
        r.latency_ms = int((time.monotonic() - t0) * 1000)
        return r


class OsrmBackend(Backend):
    """Emergency mode: the public OSRM server instead of Google. Labelled 'OSRM (not Google)'."""

    name = "osrm"
    windows = 1
    allowed_roads = OSRM_ROADS
    COMPASS8 = (
        "north",
        "northeast",
        "east",
        "southeast",
        "south",
        "southwest",
        "west",
        "northwest",
    )

    async def read(self, window: int, o: Point, d: Point, sync: bool) -> Reading:
        import httpx
        import truststore

        truststore.inject_into_ssl()
        url = maps_url(o, d)
        t0 = time.monotonic()
        if same_point(o, d):
            return Reading(url, 0.0, "", "", [], False, True, 0)
        api = f"https://router.project-osrm.org/route/v1/driving/{o[1]},{o[0]};{d[1]},{d[0]}"
        async with httpx.AsyncClient(headers={"User-Agent": "oos8-alu/0.2"}) as c:
            resp = await c.get(api, params={"steps": "true", "overview": "false"}, timeout=30)
        body = resp.json()
        if resp.status_code != 200 or body.get("code") != "Ok":
            raise AluError("MAPS_TIMEOUT", f"OSRM (not Google) failed: {body.get('code')}")
        route = body["routes"][0]
        steps = route["legs"][0]["steps"]
        bearing = steps[0]["maneuver"]["bearing_after"]
        word = self.COMPASS8[round(bearing / 45) % 8]
        roads = list(dict.fromkeys(s["name"] for s in steps if s["distance"] > 0))
        dist = float(route["distance"])
        return Reading(
            url,
            dist,
            f"{dist / 1000:.1f} km",
            f"Head {word} on {steps[0]['name']}",
            roads,
            False,
            False,
            int((time.monotonic() - t0) * 1000),
        )


class TapeBackend(Backend):
    """--replay: serve readings recorded by --record, keyed by URL."""

    name = "tape"
    replay = True
    windows = 1

    def __init__(self, tape_dir: Path) -> None:
        self.entries: dict[str, dict] = {}
        for f in sorted(tape_dir.glob("*.jsonl")):
            for line in f.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    e = json.loads(line)
                    self.entries[e["url"]] = e

    async def read(self, window: int, o: Point, d: Point, sync: bool) -> Reading:
        url = maps_url(o, d)
        e = self.entries.get(url)
        if e is None:
            raise AluError("MAPS_TIMEOUT", f"route not on tape: {url}")
        return Reading(
            url,
            e["distance_m"],
            e.get("displayed_text", ""),
            e["heading_text"],
            e["roads"],
            e.get("tz_warning", False),
            e.get("zero", False),
            0,
        )


class RecordingBackend(Backend):
    """--record: live backend that also appends every accepted reading to a tape."""

    def __init__(self, inner: Backend, tape_path: Path) -> None:
        self.inner, self.tape_path = inner, tape_path
        self.name, self.windows, self.allowed_roads = inner.name, inner.windows, inner.allowed_roads

    async def start(self) -> None:
        await self.inner.start()

    async def close(self) -> None:
        await self.inner.close()

    def self_test_status(self) -> dict:
        return self.inner.self_test_status()

    async def read(self, window: int, o: Point, d: Point, sync: bool) -> Reading:
        r = await self.inner.read(window, o, d, sync)
        if window == 0 and not r.stale_suspected:
            self.tape_path.parent.mkdir(parents=True, exist_ok=True)
            entry = {"url": r.url, "distance_m": r.distance_m, "heading_text": r.heading_text,
                     "roads": r.roads, "timestamp": now_ms(), "displayed_text": r.displayed_text,
                     "tz_warning": r.tz_warning, "zero": r.zero}  # fmt: skip
            with self.tape_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        return r


# ---------------------------------------------------------------- engine


class MapsALU:
    AMBIGUOUS_RETRIES = 1
    DESYNC_RETRIES = 2

    def __init__(self, backend: Backend, nl: NumberLine, calibration: dict | None) -> None:
        self.backend = backend
        self.nl = nl
        self.calibration = calibration
        self.lock = asyncio.Lock()
        self.sinks: list[EventSink] = []

    @property
    def busy(self) -> bool:
        return self.lock.locked()

    async def emit(self, kind: str, data: dict) -> None:
        for sink in list(self.sinks):
            try:
                await sink(kind, data)
            except Exception:
                log.exception("event sink failed")

    def route(self, req: AluRequest) -> tuple[Endpoint, Endpoint]:
        a, b = index_of(req.data), index_of(req.data_b)
        if req.op == "ADD":
            return Endpoint(side="W", index=a), Endpoint(side="E", index=b)
        return Endpoint(side="S", index=a), Endpoint(side="S", index=b)

    def frame(self, req: AluRequest, **kw) -> AluResponse:
        return AluResponse(
            cycle_id=req.cycle_id,
            dst=req.src,
            op=req.op,
            addr=req.addr,
            sync_mode=req.sync_mode,
            replay=self.backend.replay,
            **kw,
        )

    def error_frame(self, req: AluRequest, err: AluError, dispatched: int) -> AluResponse:
        ts = Timestamps(dispatched=dispatched, completed=now_ms(), skew_ms=0)
        return self.frame(
            req,
            data=None,
            flags=Flags(),
            timestamps_ms=ts,
            error={"code": err.code, "message": err.message},
        )

    async def _reverse(self, op, window, r, o, d, sync) -> Reading | None:
        """SUB/CMP only: load the route backwards when the forward one has no compass heading."""
        if op == "ADD" or r is None or r.zero or has_heading(r):
            return None
        log.info("no compass heading in %r; loading the reverse route for the sign", r.heading_text)
        return await self.backend.read(window, d, o, sync)

    async def compute(self, req: AluRequest) -> AluResponse:
        """Run one op. Raises AluError (BUSY, NOT_CALIBRATED, ...) — never invents a value."""
        if self.calibration is None:
            raise AluError(
                "NOT_CALIBRATED", "no calibration.json; run python -m alu_maps.calibrate"
            )
        if self.lock.locked():
            raise AluError("BUSY", "an operation is already in flight")
        async with self.lock:
            return await self._compute(req)

    async def _compute(self, req: AluRequest) -> AluResponse:
        dispatched = now_ms()
        o_ep, d_ep = self.route(req)
        o, d = self.nl.point(o_ep.side, o_ep.index), self.nl.point(d_ep.side, d_ep.index)
        url = maps_url(o, d)
        await self.emit("alu_start", {**req.model_dump(), "url": url})
        sync = req.sync_mode == "SYNC" and self.backend.windows > 1
        ambiguous_left, desync_left = self.AMBIGUOUS_RETRIES, self.DESYNC_RETRIES
        stale = desync = 0
        while True:
            if sync:
                ra, rb = await asyncio.gather(
                    self.backend.read(0, o, d, True), self.backend.read(1, o, d, True)
                )
            else:
                ra, rb = await self.backend.read(0, o, d, req.sync_mode == "SYNC"), None
            stale += ra.stale_retries + (rb.stale_retries if rb else 0)
            mode = req.sync_mode == "SYNC"
            rev_a, rev_b = await asyncio.gather(
                self._reverse(req.op, 0, ra, o, d, mode), self._reverse(req.op, 1, rb, o, d, mode)
            )
            try:
                row, units, residual = decode(req.op, ra, self.nl.unit_m, self.backend, rev_a)
                if rb is not None:
                    row_b, units_b, _ = decode(req.op, rb, self.nl.unit_m, self.backend, rev_b)
            except AluError as e:
                if e.code == "AMBIGUOUS" and ambiguous_left:
                    ambiguous_left -= 1
                    log.warning("AMBIGUOUS, retrying once: %s", e.message)
                    continue
                raise
            if rb is not None and (row_b != row or units_b != units):
                desync += 1
                msg = f"window A {units} units / {ra.distance_m:.0f} m vs B {units_b} / {rb.distance_m:.0f} m"
                if not desync_left:
                    raise AluError("DESYNC", msg)
                desync_left -= 1
                log.warning("DESYNC %d, reloading both: %s", desync, msg)
                continue
            break
        completed = now_ms()
        detail = AluDetail(
            backend=self.backend.name,
            backend_label=BACKEND_LABEL[self.backend.name],
            url=url,
            origin=o_ep,
            destination=d_ep,
            distance_m_a=ra.distance_m,
            distance_m_b=rb.distance_m if rb else None,
            displayed_text=ra.displayed_text,
            units=units,
            residual_m=round(residual, 1),
            heading_text=ra.heading_text
            if rev_a is None
            else f"{ra.heading_text} | reverse: {rev_a.heading_text}",
            roads=ra.roads,
            tz_warning=ra.tz_warning,
            latency_ms_a=ra.latency_ms,
            latency_ms_b=rb.latency_ms if rb else None,
            stale_retries=stale,
            desync_retries=desync,
            stale_suspected=ra.stale_suspected,
        )
        skew = abs(ra.latency_ms - rb.latency_ms) if rb else 0
        resp = self.frame(
            req,
            data=row["data"],
            flags=Flags(Z=row["Z"], N=row["N"], C=row["C"]),
            timestamps_ms=Timestamps(dispatched=dispatched, completed=completed, skew_ms=skew),
            alu=detail,
        )
        log.info(
            "%s %s,%s -> %s Z=%d N=%d C=%d | %s %s %.0f m (%s) units=%d res=%+.0f %s%s",
            req.op, req.data, req.data_b, row["data"], row["Z"], row["N"], row["C"],
            detail.backend_label, req.sync_mode, ra.distance_m, ra.displayed_text, units,
            residual, ra.heading_text, " STALE?" if ra.stale_suspected else "",
        )  # fmt: skip
        await self.emit("alu_done", resp.model_dump())
        return resp
