"""Offline generator for output_strava's 256-byte Cambridge GPX lookup table.

Computes all geometry, Cambridge aspect-ratio projection, segment subdivision,
and realistic running timestamps ahead of time so runtime glue code performs
zero arithmetic on bus data values.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

CENTER_LAT = 52.2046
CENTER_LON = 0.1218
DIGIT_HEIGHT_M = 420.0
DIGIT_WIDTH_M = 240.0
DIGIT_GAP_M = 140.0
MAX_STEP_M = 12.0
SPEED_MPS = 3.0  # ~5:33 min/km running pace

METERS_PER_DEG_LAT = 111_320.0
METERS_PER_DEG_LON = 111_320.0 * math.cos(math.radians(CENTER_LAT))

# Single-stroke digits on normalized [0..1] x [0..1]. Every digit starts and ends at y = 0
# so multi-digit numbers connect cleanly along the bottom baseline with zero diagonal slashes.
DIGITS: dict[str, list[tuple[float, float]]] = {
    "0": [
        (0.18, 0.0),
        (0.0, 0.15),
        (0.0, 0.85),
        (0.18, 1.0),
        (0.82, 1.0),
        (1.0, 0.85),
        (1.0, 0.15),
        (0.82, 0.0),
        (0.18, 0.0),
        (0.82, 0.0),
    ],
    "1": [
        (0.15, 0.0),
        (0.50, 0.0),
        (0.50, 1.0),
        (0.20, 0.82),
        (0.50, 1.0),
        (0.50, 0.0),
        (0.88, 0.0),
    ],
    "2": [
        (0.05, 0.0),
        (0.92, 0.58),
        (1.0, 0.78),
        (0.82, 1.0),
        (0.18, 1.0),
        (0.02, 0.82),
        (0.18, 1.0),
        (0.82, 1.0),
        (1.0, 0.78),
        (0.92, 0.58),
        (0.05, 0.0),
        (0.98, 0.0),
    ],
    "3": [
        (0.18, 0.0),
        (0.02, 0.16),
        (0.18, 0.0),
        (0.82, 0.0),
        (1.0, 0.18),
        (1.0, 0.36),
        (0.80, 0.50),
        (0.35, 0.50),
        (0.80, 0.50),
        (1.0, 0.64),
        (1.0, 0.84),
        (0.82, 1.0),
        (0.18, 1.0),
        (0.02, 0.84),
        (0.18, 1.0),
        (0.82, 1.0),
        (1.0, 0.84),
        (1.0, 0.64),
        (0.80, 0.50),
        (1.0, 0.36),
        (1.0, 0.18),
        (0.82, 0.0),
    ],
    "4": [
        (0.75, 0.0),
        (0.75, 1.0),
        (0.02, 0.34),
        (0.98, 0.34),
        (0.75, 0.34),
        (0.75, 0.0),
    ],
    "5": [
        (0.18, 0.0),
        (0.02, 0.15),
        (0.18, 0.0),
        (0.82, 0.0),
        (1.0, 0.18),
        (1.0, 0.44),
        (0.82, 0.58),
        (0.08, 0.58),
        (0.08, 1.0),
        (0.95, 1.0),
        (0.08, 1.0),
        (0.08, 0.58),
        (0.82, 0.58),
        (1.0, 0.44),
        (1.0, 0.18),
        (0.82, 0.0),
    ],
    "6": [
        (0.18, 0.0),
        (0.0, 0.16),
        (0.0, 0.82),
        (0.20, 1.0),
        (0.82, 1.0),
        (0.96, 0.86),
        (0.82, 1.0),
        (0.20, 1.0),
        (0.0, 0.82),
        (0.0, 0.52),
        (0.82, 0.52),
        (1.0, 0.36),
        (1.0, 0.16),
        (0.82, 0.0),
        (0.18, 0.0),
        (0.82, 0.0),
    ],
    "7": [
        (0.28, 0.0),
        (0.96, 1.0),
        (0.04, 1.0),
        (0.96, 1.0),
        (0.28, 0.0),
    ],
    "8": [
        (0.18, 0.0),
        (0.0, 0.16),
        (0.0, 0.36),
        (0.18, 0.50),
        (0.82, 0.50),
        (1.0, 0.64),
        (1.0, 0.84),
        (0.82, 1.0),
        (0.18, 1.0),
        (0.0, 0.84),
        (0.0, 0.64),
        (0.18, 0.50),
        (0.82, 0.50),
        (1.0, 0.36),
        (1.0, 0.16),
        (0.82, 0.0),
        (0.18, 0.0),
        (0.82, 0.0),
    ],
    "9": [
        (0.18, 0.0),
        (0.04, 0.12),
        (0.18, 0.0),
        (0.80, 0.0),
        (1.0, 0.18),
        (1.0, 0.84),
        (0.82, 1.0),
        (0.18, 1.0),
        (0.0, 0.84),
        (0.0, 0.62),
        (0.18, 0.48),
        (1.0, 0.48),
        (1.0, 0.18),
        (0.80, 0.0),
    ],
}


def build_number_polyline_meters(text: str) -> list[tuple[float, float]]:
    n_digits = len(text)
    total_width = n_digits * DIGIT_WIDTH_M + (n_digits - 1) * DIGIT_GAP_M
    start_x = -total_width / 2.0

    vertices: list[tuple[float, float]] = []
    for idx, ch in enumerate(text):
        origin_x = start_x + idx * (DIGIT_WIDTH_M + DIGIT_GAP_M)
        for nx, ny in DIGITS[ch]:
            x_m = origin_x + nx * DIGIT_WIDTH_M
            y_m = (ny - 0.5) * DIGIT_HEIGHT_M
            if vertices and math.hypot(x_m - vertices[-1][0], y_m - vertices[-1][1]) < 1e-6:
                continue
            vertices.append((x_m, y_m))
    return vertices


def to_cambridge_points(vertices_m: list[tuple[float, float]]) -> tuple[list[list[float | int]], float, int]:
    first_x, first_y = vertices_m[0]
    points: list[list[float | int]] = [
        [
            round(CENTER_LAT + first_y / METERS_PER_DEG_LAT, 6),
            round(CENTER_LON + first_x / METERS_PER_DEG_LON, 6),
            0,
        ]
    ]
    total_dist_m = 0.0
    cum_time_s = 0.0
    prev_offset_s = 0

    for (x0, y0), (x1, y1) in zip(vertices_m, vertices_m[1:]):
        seg_dist_m = math.hypot(x1 - x0, y1 - y0)
        if seg_dist_m < 1e-6:
            continue
        steps = max(1, math.ceil(seg_dist_m / MAX_STEP_M))
        step_dist_m = seg_dist_m / steps
        for step in range(1, steps + 1):
            t = step / steps
            xm = x0 + (x1 - x0) * t
            ym = y0 + (y1 - y0) * t
            total_dist_m += step_dist_m
            cum_time_s += step_dist_m / SPEED_MPS
            offset_s = max(prev_offset_s + 1, round(cum_time_s))
            prev_offset_s = offset_s
            points.append(
                [
                    round(CENTER_LAT + ym / METERS_PER_DEG_LAT, 6),
                    round(CENTER_LON + xm / METERS_PER_DEG_LON, 6),
                    offset_s,
                ]
            )

    return points, round(total_dist_m, 1), prev_offset_s


def generate_lut() -> dict[str, dict]:
    lut: dict[str, dict] = {}
    for byte_val in range(256):
        hex_key = f"0x{byte_val:02X}"
        dec_str = str(byte_val)
        vertices_m = build_number_polyline_meters(dec_str)
        points, distance_m, duration_s = to_cambridge_points(vertices_m)
        lats = [p[0] for p in points]
        lons = [p[1] for p in points]
        lut[hex_key] = {
            "decimal": dec_str,
            "distance_m": distance_m,
            "duration_s": duration_s,
            "bbox": {
                "min_lat": min(lats),
                "max_lat": max(lats),
                "min_lon": min(lons),
                "max_lon": max(lons),
            },
            "points": points,
        }
    return lut


def main() -> None:
    out_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "output_strava"
        / "data"
        / "glyph_lut.json"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lut = generate_lut()
    out_path.write_text(json.dumps(lut, separators=(",", ":")), encoding="utf-8")
    sample = lut["0x7B"]
    size_kb = out_path.stat().st_size / 1024.0
    print(
        f"Generated {len(lut)} entries -> {out_path} ({size_kb:.1f} KB) | "
        f"0x7B ({sample['decimal']}): {len(sample['points'])} pts, "
        f"{sample['distance_m']} m, {sample['duration_s']} s"
    )


if __name__ == "__main__":
    main()
