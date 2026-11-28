"""Build number_line.json once: W[k] / E[k] = points kÂ·unit_m along the Eyre Highway from P0.

Road shape from the public OSRM server (Google's payload has no polyline); distances from Google:
P0->W[k] / P0->E[k] are measured in Google Maps every 25 units and the points re-spaced until every
checkpoint is within build.target_residual_units. Build-time only; never runs at run time.
Usage: python scripts/build_number_line.py
"""

import asyncio
import bisect
import datetime
import json
import math
import time
import tomllib
from pathlib import Path

import httpx
import truststore

truststore.inject_into_ssl()

ROOT = Path(__file__).resolve().parents[1]
OSRM = "https://router.project-osrm.org"
# Far anchors beyond 255 km each way; only the number-line span must be on the Eyre Highway.
WEST_ANCHOR = (-32.0389, 126.0956)  # Cocklebiddy
EAST_ANCHOR = (-31.4777, 131.8350)  # Yalata
ROAD = "Eyre Highway"  # OSRM name
ROADS_GOOGLE = {"National Highway 1", "National Highway A1"}  # Google names


def osrm(client: httpx.Client, path: str, **params: str) -> dict:
    r = client.get(f"{OSRM}{path}", params=params, timeout=60)
    r.raise_for_status()
    body = r.json()
    if body.get("code") != "Ok":
        raise RuntimeError(f"OSRM {path}: {body}")
    return body


def lnglat(p: tuple[float, float]) -> str:
    return f"{p[1]},{p[0]}"


def through_route(client: httpx.Client) -> tuple[list, list[float], list]:
    """One continuous OSRM route west anchor -> east anchor: coords [lng, lat], cumulative m, steps."""
    body = osrm(
        client,
        f"/route/v1/driving/{lnglat(WEST_ANCHOR)};{lnglat(EAST_ANCHOR)}",
        overview="full",
        geometries="geojson",
        annotations="distance",
        steps="true",
    )
    route = body["routes"][0]
    cum = [0.0]
    for d in route["legs"][0]["annotation"]["distance"]:
        cum.append(cum[-1] + d)
    return route["geometry"]["coordinates"], cum, route["legs"][0]["steps"]


def project(coords: list, cum: list[float], p: tuple[float, float]) -> float:
    """Distance along the route of the point nearest to p (local planar approximation)."""
    kx = math.cos(math.radians(p[0]))
    best = (math.inf, 0.0)
    for i in range(len(coords) - 1):
        (x0, y0), (x1, y1) = coords[i], coords[i + 1]
        dx, dy = (x1 - x0) * kx, y1 - y0
        px, py = (p[1] - x0) * kx, p[0] - y0
        t = max(0.0, min(1.0, (px * dx + py * dy) / (dx * dx + dy * dy))) if dx or dy else 0.0
        d2 = (px - t * dx) ** 2 + (py - t * dy) ** 2
        if d2 < best[0]:
            best = (d2, cum[i] + t * (cum[i + 1] - cum[i]))
    return best[1]


def point_at(coords: list, cum: list[float], s: float) -> list[float]:
    i = bisect.bisect_right(cum, s) - 1
    if not 0 <= i < len(coords) - 1:
        raise RuntimeError(f"{s:.0f} m is off the route (0..{cum[-1]:.0f})")
    t = (s - cum[i]) / (cum[i + 1] - cum[i]) if cum[i + 1] > cum[i] else 0.0
    (x0, y0), (x1, y1) = coords[i], coords[i + 1]
    return [round(y0 + t * (y1 - y0), 6), round(x0 + t * (x1 - x0), 6)]


def check_names(steps: list, lo: float, hi: float) -> None:
    names, start = set(), 0.0
    for st in steps:
        if st["distance"] > 0 and start < hi and start + st["distance"] > lo:
            names.add(st["name"])
        start += st["distance"]
    if names != {ROAD}:
        raise RuntimeError(f"number line span leaves the {ROAD}: {sorted(names)}")


def on_road(client: httpx.Client, p: list[float]) -> bool:
    wp = osrm(client, f"/nearest/v1/driving/{p[1]},{p[0]}")["waypoints"][0]
    return wp["name"] == ROAD and wp["distance"] < 30


def interp(x: float, xs: list[float], ys: list[float]) -> float:
    """Piecewise-linear y(x) through the knots, extrapolating the end segments."""
    j = min(max(bisect.bisect_right(xs, x) - 1, 0), len(xs) - 2)
    return ys[j] + (x - xs[j]) * (ys[j + 1] - ys[j]) / (xs[j + 1] - xs[j])


def junction_chains(coords: list, cum: list[float], steps: list, s0: float) -> list[float]:
    """Signed chainage from P0 (east positive) of every real junction (3+ roads) on the route."""
    out = []
    for st in steps:
        for ix in st.get("intersections", []):
            if len(ix["bearings"]) >= 3:
                lng, lat = ix["location"]
                out.append(project(coords, cum, (lat, lng)) - s0)
    return sorted(out)


def make_clear(junctions: list[float], clear_m: float):
    """clear(side, chain) -> nearest chainage at least clear_m from every junction (5 m search)."""

    def clear(side: str, chain: float) -> float:
        js = [-j for j in junctions] if side == "W" else junctions
        for step in range(int(3 * clear_m / 5) + 1):
            for c in (chain + 5 * step, chain - 5 * step):
                if all(abs(c - j) >= clear_m for j in js):
                    return c
        raise RuntimeError(f"{side} chainage {chain:.0f} m has no junction-free spot nearby")

    return clear


async def google_correct(
    p0, place, clear, unit_m: float, n: int, s_offset: int, cfg: dict, bcfg: dict
) -> dict:
    """Re-space W/E so Google's own distance from P0 is k·unit_m at every checkpoint.

    place(side, chain_m) -> [lat, lng]; clear(side, chain_m) moves a chainage off junctions.
    Returns {side: chainages, "checkpoints": [...], "worst_m": float}.
    """
    from playwright.async_api import async_playwright

    from alu_maps.browser import MapsWindow

    # E has s_offset extra points: SUB/CMP use S[k] = E[k + s_offset] (never P0, never E[1..2]).
    size = {"W": n, "E": n + s_offset}
    ks_of = {side: [*range(25, n, 25), *range(n - 1, size[side])] for side in "WE"}
    knots = {side: ([0.0, (n - 1) * unit_m], [0.0, (n - 1) * unit_m]) for side in "WE"}

    def raw_chain(side: str, k: int) -> float:
        gs, cs = knots[side]
        return interp(k * unit_m, gs, cs)

    def chain_of(side: str, k: int) -> float:
        return clear(side, raw_chain(side, k))

    log: list[dict] = []
    async with async_playwright() as pw:
        win = MapsWindow(
            "build",
            ROOT / ".profiles" / "window_a",
            bcfg["window_a_pos"],
            bcfg["window_size"],
            bcfg["locale"],
        )
        await win.start(pw)
        last = 0.0
        try:
            for it in range(cfg["max_iterations"]):
                worst = 0.0
                # Both sides measured eastbound (W[k]->P0, P0->E[k]), like ADD routes:
                # P0->W[k] starts with a U-turn at the WA border checkpoint.
                for side in "WE":
                    g, cs = [], []
                    ks = ks_of[side]
                    for k in ks:
                        await asyncio.sleep(max(0.0, last + cfg["interval_s"] - time.monotonic()))
                        last = time.monotonic()
                        c = chain_of(side, k)
                        pt = tuple(place(side, c))
                        o, d = (pt, p0) if side == "W" else (p0, pt)
                        r = await win.read_sync(o, d, 30.0, 1.0)
                        bad_roads = set(r.roads) - ROADS_GOOGLE
                        uturn = any("u-turn" in m.lower() for m in r.raw["maneuvers"])
                        if uturn or bad_roads or not r.roads:
                            raise RuntimeError(
                                f"{side}[{k}] route {r.raw['maneuvers']} via {r.roads}"
                            )
                        res = r.distance_m - k * unit_m
                        worst = max(worst, abs(res))
                        g.append(r.distance_m)
                        cs.append(c)
                        log.append(
                            {
                                "iteration": it,
                                "side": side,
                                "k": k,
                                "chain_m": round(c, 1),
                                "point": pt,
                                "google_m": r.distance_m,
                                "displayed_text": r.displayed_text,
                                "residual_m": round(res, 1),
                                "heading_text": r.heading_text,
                            }
                        )
                        print(
                            f"iter {it} {side}[{k:3}] google {r.distance_m:9.0f} m  "
                            f"residual {res:+7.1f} m  {r.heading_text}"
                        )
                    knots[side] = ([0.0, *g], [0.0, *cs])
                if worst <= cfg["target_residual_units"] * unit_m:
                    break
                print(f"iter {it}: worst {worst:.0f} m, re-spacing")
            else:
                raise RuntimeError(f"checkpoint residual {worst:.0f} m still above target")
        finally:
            await win.close()
    chains = {side: [chain_of(side, k) for k in range(size[side])] for side in "WE"}
    moved = [
        {"side": side, "k": k, "shift_m": round(c - raw_chain(side, k), 1)}
        for side in "WE"
        for k, c in enumerate(chains[side])
        if c != raw_chain(side, k)
    ]
    return {**chains, "checkpoints": log, "worst_m": worst, "moved": moved}


def main() -> None:
    full = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    cfg = full["number_line"]
    unit_m, n, s_off = float(cfg["unit_m"]), int(cfg["size"]), int(cfg["s_offset"])
    with httpx.Client(headers={"User-Agent": "oos8-alu-build/0.1"}) as client:
        snap = osrm(client, f"/nearest/v1/driving/{lnglat(tuple(cfg['p0_approx']))}")["waypoints"][
            0
        ]
        if snap["name"] != ROAD:
            raise RuntimeError(f"P0 snapped to {snap['name']!r}, not {ROAD}")
        p0 = (snap["location"][1], snap["location"][0])
        coords, cum, steps = through_route(client)
        s0 = project(coords, cum, p0)
        span = (n - 1) * unit_m
        check_names(steps, s0 - span, s0 + span)
        p0 = tuple(point_at(coords, cum, s0))

        # Route runs west -> east, so W[k] is behind s0 and E[k] ahead of it.
        def place(side: str, chain_m: float) -> list[float]:
            return point_at(coords, cum, s0 - chain_m if side == "W" else s0 + chain_m)

        junctions = junction_chains(coords, cum, steps, s0)
        clear = make_clear(junctions, full["build"]["junction_clear_m"])
        fix = asyncio.run(
            google_correct(p0, place, clear, unit_m, n, s_off, full["build"], full["browser"])
        )
        print(f"{len(junctions)} junctions; moved off junctions: {fix['moved']}")
        west = [place("W", c) for c in fix["W"]]
        east = [place("E", c) for c in fix["E"]]
        for label, p in (("W[255]", west[-1]), (f"E[{len(east) - 1}]", east[-1])):
            if not on_road(client, p):
                raise RuntimeError(f"{label} {p} is not on the {ROAD}")
    caiguna_lng = cfg["caiguna"][1]
    # The W side must stay inside UTC+8:45, whose western edge is shortly east of Caiguna.
    if not west[-1][1] > caiguna_lng:
        raise RuntimeError(f"W[255] {west[-1]} is at or past Caiguna")
    if not east[-1][1] > p0[1]:
        raise RuntimeError(f"E[256] {east[-1]} is not east of P0")
    doc = {
        "p0": [round(p0[0], 6), round(p0[1], 6)],
        "p0_name": "Border Village",
        "unit_m": unit_m,
        "time_zones": {"W": "Australia/Eucla", "E": "Australia/Adelaide"},
        "provenance": {
            "build_date": datetime.date.today().isoformat(),
            "geometry_source": "OSRM router.project-osrm.org, one west->east route "
            "(Google's directions payload carries no route polyline)",
            "distance_source": "Google Maps: W[k]->P0 and P0->E[k] (eastbound) checkpoints "
            "every 25 units, points re-spaced piecewise-linearly between checkpoints, "
            "then moved off road junctions",
            "junction_clear_m": full["build"]["junction_clear_m"],
            "worst_checkpoint_residual_m": round(fix["worst_m"], 1),
            "moved_off_junctions": fix["moved"],
            "checkpoints": fix["checkpoints"],
        },
        "W": west,
        "E": east,
        # S[k] = E[k + s_offset]: SUB/CMP points. Westbound routes cannot stop at P0 (the loop
        # west of the WA border checkpoint), and Google gives no compass heading from E[1..2]
        # ("Head toward Old Eyre Hwy"), so SUB uses neither.
        "s_offset": s_off,
        "S": east[s_off : s_off + n],
    }
    (ROOT / "number_line.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    print(f"P0 {doc['p0']}  W[{len(west) - 1}] {west[-1]}  E[{len(east) - 1}] {east[-1]}")


if __name__ == "__main__":
    main()
