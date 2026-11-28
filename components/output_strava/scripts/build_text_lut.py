"""Offline generator for output_strava's ASCII text lookup table (text_lut.json).

A line of text is one continuous run. Letters stand on a "rail" (an underline
the runner follows between letters): each glyph steps along the rail, up a short
leg into the letter, draws it in one stroke, comes back down and runs on to the
next letter's slot. Every glyph is precomputed for every position on the line
(geometry and timestamps), so at run time a line is just table entries placed
one after another: no arithmetic on bus data.

Output: src/output_strava/data/text_lut.json
  chars:  "0x41" -> "A"   (lower case maps to upper case; anything else -> "?")
  glyphs: "A" -> [points for position 0, position 1, ...]  each point [lat, lon, t_s]
  dist_m: "A" -> metres for one glyph slot
"""

from __future__ import annotations

import json
import math
from pathlib import Path

CENTER_LAT = 52.2046
CENTER_LON = 0.1218
POSITIONS = 12              # characters per line (one Strava activity)
GLYPH_HEIGHT_M = 420.0
GLYPH_WIDTH_M = 240.0
GAP_M = 140.0
LEG = 0.18                  # letters sit this far (fraction of height) above the rail
MAX_STEP_M = 20.0
SPEED_MPS = 3.0
METERS_PER_DEG_LAT = 111_320.0
METERS_PER_DEG_LON = 111_320.0 * math.cos(math.radians(CENTER_LAT))

# Blocky single-stroke glyphs on a unit box (x right, y up). Each starts and ends on the
# box bottom (y = 0) where possible, so the legs down to the rail don't add strokes.
G: dict[str, list[tuple[float, float]]] = {
    "A": [(0, 0), (0, 1), (1, 1), (1, 0), (1, .5), (0, .5), (1, .5), (1, 0)],
    "B": [(0, 0), (0, 1), (.75, 1), (.75, .5), (0, .5), (1, .5), (1, 0), (0, 0)],
    "C": [(1, 0), (0, 0), (0, 1), (1, 1), (0, 1), (0, 0), (1, 0)],
    "D": [(0, 0), (0, 1), (.6, 1), (1, .6), (1, .4), (.6, 0), (0, 0)],
    "E": [(1, 0), (0, 0), (0, .5), (.8, .5), (0, .5), (0, 1), (1, 1), (0, 1), (0, 0)],
    "F": [(0, 0), (0, .5), (.8, .5), (0, .5), (0, 1), (1, 1), (0, 1), (0, 0)],
    "G": [(1, 0), (1, .5), (.5, .5), (1, .5), (1, 0), (0, 0), (0, 1), (1, 1), (0, 1), (0, 0)],
    "H": [(0, 0), (0, 1), (0, .5), (1, .5), (1, 1), (1, 0)],
    "I": [(.5, 0), (.5, 1), (.2, 1), (.8, 1), (.5, 1), (.5, 0), (.2, 0), (.8, 0)],
    "J": [(0, .3), (0, 0), (1, 0), (1, 1), (.4, 1), (1, 1), (1, 0)],
    "K": [(0, 0), (0, 1), (0, .5), (1, 1), (0, .5), (1, 0)],
    "L": [(0, 1), (0, 0), (1, 0)],
    "M": [(0, 0), (0, 1), (.5, .5), (1, 1), (1, 0)],
    "N": [(0, 0), (0, 1), (1, 0), (1, 1), (1, 0)],
    "O": [(0, 0), (0, 1), (1, 1), (1, 0), (0, 0)],
    "P": [(0, 0), (0, 1), (1, 1), (1, .5), (0, .5), (0, 0)],
    "Q": [(1, 0), (0, 0), (0, 1), (1, 1), (1, 0), (.6, .35), (1, 0)],
    "R": [(0, 0), (0, 1), (1, 1), (1, .5), (0, .5), (1, 0)],
    "S": [(0, 0), (1, 0), (1, .45), (0, .55), (0, 1), (1, 1), (0, 1), (0, .55), (1, .45), (1, 0)],
    "T": [(.5, 0), (.5, 1), (0, 1), (1, 1), (.5, 1), (.5, 0)],
    "U": [(0, 1), (0, 0), (1, 0), (1, 1), (1, 0)],
    "V": [(.5, 0), (0, 1), (.5, 0), (1, 1), (.5, 0)],
    "W": [(.25, 0), (0, 1), (.25, 0), (.5, .6), (.75, 0), (1, 1), (.75, 0)],
    "X": [(0, 0), (1, 1), (.5, .5), (0, 1), (1, 0)],
    "Y": [(.5, 0), (.5, .5), (0, 1), (.5, .5), (1, 1), (.5, .5), (.5, 0)],
    "Z": [(0, 0), (1, 0), (0, 0), (1, 1), (0, 1), (1, 1), (0, 0), (1, 0)],
    "0": [(0, 0), (1, 1), (1, 0), (0, 0), (0, 1), (1, 1), (1, 0)],
    "1": [(.5, 0), (.5, 1), (.2, .8), (.5, 1), (.5, 0)],
    "2": [(0, 0), (1, 0), (0, 0), (0, .5), (1, .5), (1, 1), (0, 1), (1, 1), (1, .5), (0, .5), (0, 0)],
    "3": [(0, 0), (1, 0), (1, .5), (.3, .5), (1, .5), (1, 1), (0, 1), (1, 1), (1, 0)],
    "4": [(1, 0), (1, 1), (1, .5), (0, .5), (0, 1), (0, .5), (1, .5), (1, 0)],
    "5": [(0, 0), (1, 0), (1, .55), (0, .55), (0, 1), (1, 1), (0, 1), (0, .55), (1, .55), (1, 0)],
    "6": [(1, 0), (0, 0), (0, 1), (1, 1), (0, 1), (0, .5), (1, .5), (1, 0)],
    "7": [(.3, 0), (1, 1), (0, 1), (1, 1), (.3, 0)],
    "8": [(0, 0), (0, 1), (1, 1), (1, 0), (0, 0), (0, .5), (1, .5), (1, 0)],
    "9": [(1, 0), (1, 1), (0, 1), (0, .5), (1, .5), (1, 0)],
    " ": [],
    ".": [(.4, 0), (.6, 0), (.6, .12), (.4, .12), (.4, 0)],
    "!": [(.4, 0), (.6, 0), (.6, .12), (.4, .12), (.4, 0), (.5, 0), (.5, 1), (.5, 0)],
    "?": [(.5, 0), (.5, .4), (1, .6), (1, 1), (0, 1), (0, .8), (0, 1), (1, 1), (1, .6), (.5, .4), (.5, 0)],
    "-": [(.2, .5), (.8, .5), (.2, .5)],
}


def glyph_polyline(ch: str, pos: int) -> list[tuple[float, float]]:
    """Metres (x, y) for one glyph slot at line position `pos`, rail at y = 0."""
    total = POSITIONS * (GLYPH_WIDTH_M + GAP_M)
    x0 = -total / 2.0 + pos * (GLYPH_WIDTH_M + GAP_M)
    def body(nx, ny):
        return x0 + nx * GLYPH_WIDTH_M, (LEG + (1 - LEG) * ny) * GLYPH_HEIGHT_M
    pts = [(x0, 0.0)]
    stroke = G[ch]
    if stroke:
        sx, _ = stroke[0]
        pts.append((x0 + sx * GLYPH_WIDTH_M, 0.0))            # along the rail to the leg
        pts += [body(nx, ny) for nx, ny in stroke]            # up the leg and draw the letter
        ex, _ = stroke[-1]
        pts.append((x0 + ex * GLYPH_WIDTH_M, 0.0))            # back down to the rail
    pts.append((x0 + GLYPH_WIDTH_M + GAP_M, 0.0))             # run on to the next slot
    return pts


def to_points(vertices: list[tuple[float, float]], t0: float) -> tuple[list[list], float, float]:
    out, dist, t = [], 0.0, t0
    def ll(x, y):
        return [round(CENTER_LAT + y / METERS_PER_DEG_LAT, 6), round(CENTER_LON + x / METERS_PER_DEG_LON, 6)]
    out.append(ll(*vertices[0]) + [round(t)])
    for (x0, y0), (x1, y1) in zip(vertices, vertices[1:]):
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg < 1e-6:
            continue
        steps = max(1, math.ceil(seg / MAX_STEP_M))
        for k in range(1, steps + 1):
            f = k / steps
            dist += seg / steps
            t += seg / steps / SPEED_MPS
            out.append(ll(x0 + (x1 - x0) * f, y0 + (y1 - y0) * f) + [round(t)])
    return out, dist, t


def main() -> None:
    # Fixed time slot per position, long enough for the slowest glyph, so lines are
    # just concatenations with monotonic timestamps.
    durations = {ch: to_points(glyph_polyline(ch, 0), 0)[2] for ch in G}
    slot_s = math.ceil(max(durations.values())) + 2
    glyphs, dist = {}, {}
    for ch in G:
        per_pos = []
        for pos in range(POSITIONS):
            pts, d, _ = to_points(glyph_polyline(ch, pos), pos * slot_s)
            # make timestamps strictly increasing within the glyph
            for i in range(1, len(pts)):
                if pts[i][2] <= pts[i - 1][2]:
                    pts[i][2] = pts[i - 1][2] + 1
            per_pos.append(pts)
        glyphs[ch] = per_pos
        dist[ch] = round(d, 1)
    chars = {}
    for b in range(256):
        c = chr(b).upper() if 32 <= b < 127 else "?"
        chars[f"0x{b:02X}"] = c if c in G else "?"
    out = {"positions": POSITIONS, "slot_s": slot_s, "newline": "0x0A", "chars": chars,
           "glyphs": glyphs, "dist_m": dist}
    path = Path(__file__).resolve().parents[1] / "src" / "output_strava" / "data" / "text_lut.json"
    path.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {path} ({path.stat().st_size / 1024:.0f} KB): {len(G)} glyphs x {POSITIONS} positions, "
          f"slot {slot_s} s")


if __name__ == "__main__":
    main()
