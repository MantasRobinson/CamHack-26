"""Build number_line.json once: W[k] / E[k] = points k·unit_m along the Eyre Highway from P0.

Uses the public OSRM server (router.project-osrm.org). Build-time only; never runs at run time.
Usage: python scripts/build_number_line.py
"""

import json
import tomllib
from pathlib import Path

import httpx
import truststore

truststore.inject_into_ssl()

ROOT = Path(__file__).resolve().parents[1]
OSRM = "https://router.project-osrm.org"
# Far anchors beyond 255 km each way; only the first 255 units must be on the Eyre Highway.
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


def walk(client: httpx.Client, p0: tuple[float, float], anchor, unit_m: float, n: int) -> list:
    """Return n points at k·unit_m along the OSRM route from p0 towards anchor (k = 0..n-1)."""
    body = osrm(
        client,
        f"/route/v1/driving/{lnglat(p0)};{lnglat(anchor)}",
        overview="full",
        geometries="geojson",
        annotations="distance",
        steps="true",
    )
    route = body["routes"][0]
    names, start = set(), 0.0
    for s in route["legs"][0]["steps"]:
        if start <= (n - 1) * unit_m and s["distance"] > 0:
            names.add(s["name"])
        start += s["distance"]
    if names != {ROAD}:
        raise RuntimeError(f"route towards {anchor} leaves the {ROAD}: {sorted(names)}")
    coords = route["geometry"]["coordinates"]  # [lng, lat]
    seg = route["legs"][0]["annotation"]["distance"]
    if route["distance"] < (n - 1) * unit_m:
        raise RuntimeError(f"route towards {anchor} is only {route['distance']:.0f} m")
    out, done = [], 0.0
    i = 0
    for k in range(n):
        target = k * unit_m
        while done + seg[i] < target:
            done += seg[i]
            i += 1
        t = (target - done) / seg[i] if seg[i] else 0.0
        (x0, y0), (x1, y1) = coords[i], coords[i + 1]
        out.append([round(y0 + t * (y1 - y0), 6), round(x0 + t * (x1 - x0), 6)])
    return out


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
        west = walk(client, p0, WEST_ANCHOR, unit_m, n)
        east = walk(client, p0, EAST_ANCHOR, unit_m, n)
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
        "source": "OSRM router.project-osrm.org driving route, linear interpolation",
        "W": west,
        "E": east,
    }
    (ROOT / "number_line.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    print(f"P0 {doc['p0']}  W[255] {west[-1]}  E[255] {east[-1]}")


if __name__ == "__main__":
    main()
