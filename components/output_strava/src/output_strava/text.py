"""ASCII text mode: a line of characters becomes one Strava run.

Each character's geometry and timestamps for each line position come from the
precomputed text_lut.json (scripts/build_text_lut.py), so building a line is
only table lookups placed one after another.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import escape

_PATH = Path(__file__).resolve().with_name("data") / "text_lut.json"


@lru_cache(maxsize=1)
def load_text_lut() -> dict:
    return json.loads(_PATH.read_text(encoding="utf-8"))


def positions() -> int:
    return load_text_lut()["positions"]


def char_for(data_hex: str) -> str:
    """The glyph drawn for a byte ('0x48' -> 'H'; lower case -> upper; unknown -> '?')."""
    return load_text_lut()["chars"][data_hex]


def is_newline(data_hex: str) -> bool:
    return data_hex == load_text_lut()["newline"]


def line_points(chars: list[str]) -> list[list]:
    lut = load_text_lut()
    points: list[list] = []
    for pos, ch in enumerate(chars):
        points.extend(lut["glyphs"][ch][pos])
    return points


def build_line_gpx(chars: list[str], *, start_time_utc: datetime, name: str) -> tuple[str, dict]:
    lut = load_text_lut()
    points = line_points(chars)
    start = start_time_utc.astimezone(timezone.utc)
    start_str = start.strftime("%Y-%m-%dT%H:%M:%SZ")
    title = escape(name)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="OoS-8 output_strava" xmlns="http://www.topografix.com/GPX/1/1">',
        f"  <metadata><name>{title}</name><time>{start_str}</time></metadata>",
        f"  <trk><name>{title}</name><type>running</type><trkseg>",
    ]
    for lat, lon, t in points:
        ts = (start + timedelta(seconds=t)).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines.append(f'    <trkpt lat="{lat:.6f}" lon="{lon:.6f}"><ele>10.0</ele><time>{ts}</time></trkpt>')
    lines += ["  </trkseg></trk>", "</gpx>", ""]
    lats = [p[0] for p in points]
    lons = [p[1] for p in points]
    meta = {
        "text": "".join(chars),
        "distance_m": round(sum(lut["dist_m"][c] for c in chars), 1),
        "duration_s": points[-1][2] if points else 0,
        "point_count": len(points),
        "bbox": {"min_lat": min(lats), "max_lat": max(lats), "min_lon": min(lons), "max_lon": max(lons)},
        "start_time_utc": start_str,
    }
    return "\n".join(lines), meta


def preview(text: str) -> dict:
    """Preview payload for /api/preview?text=..., shaped like the byte preview."""
    lut = load_text_lut()
    chars = [lut["chars"].get(f"0x{ord(c):02X}", "?") if ord(c) < 256 else "?" for c in text][: positions()]
    if not chars:
        raise ValueError("text must not be empty")
    points = line_points(chars)
    lats = [p[0] for p in points]
    lons = [p[1] for p in points]
    return {
        "data": "".join(chars), "decimal": "".join(chars),
        "distance_m": round(sum(lut["dist_m"][c] for c in chars), 1),
        "duration_s": points[-1][2], "point_count": len(points),
        "bbox": {"min_lat": min(lats), "max_lat": max(lats), "min_lon": min(lons), "max_lon": max(lons)},
        "points": points, "last_render": None,
    }
