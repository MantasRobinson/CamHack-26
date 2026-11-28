"""Build number_line.json once: W[k] / E[k] = points k·unit_m along the Eyre Highway from P0.

Uses the public OSRM server (router.project-osrm.org). Build-time only; never runs at run time.
Usage: python scripts/build_number_line.py
"""

import bisect
import json
import math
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
ROAD = "Eyre Highway"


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


def main() -> None:
    cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))["number_line"]
    unit_m, n = float(cfg["unit_m"]), int(cfg["size"])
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
        west = [point_at(coords, cum, s0 - k * unit_m) for k in range(n)]
        east = [point_at(coords, cum, s0 + k * unit_m) for k in range(n)]
        for label, p in (("W[255]", west[-1]), ("E[255]", east[-1])):
            if not on_road(client, p):
                raise RuntimeError(f"{label} {p} is not on the {ROAD}")
    caiguna_lng = cfg["caiguna"][1]
    # The W side must stay inside UTC+8:45, whose western edge is shortly east of Caiguna.
    if not west[-1][1] > caiguna_lng:
        raise RuntimeError(f"W[255] {west[-1]} is at or past Caiguna")
    if not east[-1][1] > p0[1]:
        raise RuntimeError(f"E[255] {east[-1]} is not east of P0")
    doc = {
        "p0": [round(p0[0], 6), round(p0[1], 6)],
        "p0_name": "Border Village",
        "unit_m": unit_m,
        "time_zones": {"W": "Australia/Eucla", "E": "Australia/Adelaide"},
        "source": "OSRM router.project-osrm.org, one west->east route, linear interpolation",
        "W": west,
        "E": east,
    }
    (ROOT / "number_line.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    print(f"P0 {doc['p0']}  W[255] {west[-1]}  E[255] {east[-1]}")


if __name__ == "__main__":
    main()
