"""Readings -> bus results, using only the committed lookup tables. No arithmetic on operands."""

import json
import re
from functools import cache

from . import COMPONENT_DIR
from .models import AluError, Reading

GOOGLE_ROADS = frozenset({"National Highway 1", "National Highway A1"})
AMBIGUOUS_FRACTION = 0.3


@cache
def tables() -> dict:
    return json.loads((COMPONENT_DIR / "decode_tables.json").read_text(encoding="utf-8"))


def index_of(hex_value: str) -> int:
    """Bus hex string -> number-line index, via the fixed HEX_TO_INDEX table."""
    key = "0x" + hex_value[2:].upper()
    if key not in tables()["HEX_TO_INDEX"]:
        raise AluError("BAD_INPUT", f"not an 8-bit hex value: {hex_value!r}")
    return tables()["HEX_TO_INDEX"][key]


def heading_of(heading_text: str) -> str:
    """'Head west on ...' -> 'west' / 'east' via the fixed COMPASS table."""
    words = re.findall(r"[a-z]+", heading_text.lower())
    found = [tables()["COMPASS"][w] for w in words if w in tables()["COMPASS"]]
    if len(found) != 1:
        raise AluError(
            "AMBIGUOUS", f"first maneuver has no single east/west heading: {heading_text!r}"
        )
    return found[0]


def has_heading(r: Reading) -> bool:
    """True if the first maneuver names a compass direction ("Head toward X" does not)."""
    return any(w in tables()["COMPASS"] for w in re.findall(r"[a-z]+", r.heading_text.lower()))


def check_route(r: Reading, allowed: frozenset[str] = GOOGLE_ROADS) -> None:
    """Reject anything that is not the Eyre Highway (e.g. the unsealed Old Eyre Highway)."""
    if r.zero:
        return
    bad = [road for road in r.roads if road not in allowed]
    # "Head toward Old Eyre Hwy" only names a landmark ahead; a road travelled is in r.roads.
    if any("old eyre" in road.lower() for road in r.roads) or bad:
        raise AluError("ROUTE_REJECTED", f"route leaves the Eyre Highway: roads {r.roads}")
    if not r.roads:
        raise AluError("ROUTE_REJECTED", "route has no road names")
    # The Nullarbor has no turns: anything beyond "Head ..." then "Continue onto ..." is a
    # detour (e.g. the loop west of the WA border checkpoint) and must not decode.
    steps = r.raw.get("maneuvers")
    if steps is not None and (
        not steps
        or not steps[0].startswith("Head ")
        or any(not m.startswith("Continue onto ") for m in steps[1:])
    ):
        raise AluError("ROUTE_REJECTED", f"route turns off the highway: {steps}")


def units_of(r: Reading, unit_m: float) -> tuple[int, float]:
    """units = round(d / unit_m); AMBIGUOUS if the residual exceeds 0.3 unit."""
    units = round(r.distance_m / unit_m)
    residual = r.distance_m - units * unit_m
    if abs(residual) > AMBIGUOUS_FRACTION * unit_m:
        raise AluError(
            "AMBIGUOUS", f"{r.distance_m:.0f} m is {residual:+.0f} m from {units} units ({r.url})"
        )
    return units, residual


def decode(
    op: str, r: Reading, unit_m: float, backend=None, reverse: Reading | None = None
) -> tuple[dict, int, float]:
    """(table row, units, residual_m) for one reading.

    reverse: the same route driven backwards, used for the SUB sign when Google gives no compass
    heading from the origin ("Head toward Koonalda Rd"); its heading is flipped by the FLIP table.
    """
    check_route(r, backend.allowed_roads if backend else GOOGLE_ROADS)
    if r.zero:
        units, residual = 0, 0.0
    else:
        units, residual = units_of(r, unit_m)
    if op == "ADD":
        rows = tables()["ADD"]
        if not 0 <= units < len(rows):
            raise AluError("AMBIGUOUS", f"ADD read {units} units, outside the table")
        return rows[units], units, residual
    if r.zero:
        key = f"{units}:zero"
    elif has_heading(r) or reverse is None:
        key = f"{units}:{heading_of(r.heading_text)}"
    else:
        check_route(reverse, backend.allowed_roads if backend else GOOGLE_ROADS)
        if units_of(reverse, unit_m)[0] != units:
            raise AluError("AMBIGUOUS", f"reverse route disagrees: {reverse.distance_m:.0f} m")
        key = f"{units}:{tables()['FLIP'][heading_of(reverse.heading_text)]}"
    row = tables()["SUB"].get(key)
    if row is None:
        raise AluError("AMBIGUOUS", f"{op} reading {key!r} is not in the SUB table")
    return row, units, residual
