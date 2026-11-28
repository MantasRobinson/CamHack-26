"""Live calibration: edge cases plus random pairs against Google Maps; writes calibration.json.

python -m alu_maps.calibrate [--seed N] [--random N]
Fails (no calibration.json written) if any residual exceeds 0.3 unit, any route leaves the
Eyre Highway, or any decoded result is wrong. At most one Google request every interval_s.
"""

import argparse
import asyncio
import datetime
import json
import random
import sys
import time
import tomllib

from . import COMPONENT_DIR
from .decode import AMBIGUOUS_FRACTION, decode, has_heading
from .engine import GoogleBackend, NumberLine
from .models import AluError

EDGE_CASES = [
    ("ADD", 0, 0),
    ("ADD", 255, 255),
    ("ADD", 255, 1),
    ("ADD", 1, 0),
    ("ADD", 128, 128),
    ("SUB", 0, 255),
    ("SUB", 255, 0),
    ("SUB", 7, 7),
    ("SUB", 100, 100),
    ("SUB", 200, 200),
]


def expected(op: str, a: int, b: int) -> tuple[str, bool, bool, bool]:
    """Ground truth for checking only (calibration is a test, not glue code)."""
    if op == "ADD":
        return f"0x{(a + b) % 256:02X}", (a + b) % 256 == 0, False, a + b > 255
    return f"0x{(a - b) % 256:02X}", a == b, a < b, False


async def run(seed: int, n_random: int) -> int:
    cfg = tomllib.loads((COMPONENT_DIR / "config.toml").read_text(encoding="utf-8"))
    nl = NumberLine(json.loads((COMPONENT_DIR / "number_line.json").read_text(encoding="utf-8")))
    rng = random.Random(seed)
    cases = EDGE_CASES + [
        (rng.choice(["ADD", "SUB"]), rng.randrange(256), rng.randrange(256))
        for _ in range(n_random)
    ]
    backend = GoogleBackend(cfg, nl)
    await backend.start()
    interval = cfg["build"]["interval_s"]
    limit = AMBIGUOUS_FRACTION * nl.unit_m
    rows, failures, last = [], [], 0.0
    try:
        for op, a, b in cases:
            await asyncio.sleep(max(0.0, last + interval - time.monotonic()))
            last = time.monotonic()
            o_side, d_side = ("W", "E") if op == "ADD" else ("S", "S")
            o, d = nl.point(o_side, a), nl.point(d_side, b)
            row = {"op": op, "a": a, "b": b, "origin": [o_side, a], "destination": [d_side, b]}
            try:
                r = await backend.read(0, o, d, sync=True)
                row.update(
                    url=r.url,
                    distance_m=r.distance_m,
                    displayed_text=r.displayed_text,
                    heading_text=r.heading_text,
                    roads=r.roads,
                    maneuvers=r.raw.get("maneuvers", []),
                    tz_warning=r.tz_warning,
                    zero=r.zero,
                    latency_ms=r.latency_ms,
                )
                rev = None
                if op != "ADD" and not r.zero and not has_heading(r):
                    await asyncio.sleep(interval)
                    rev = await backend.read(0, d, o, sync=True)
                    row["reverse_heading_text"] = rev.heading_text
                table_row, units, residual = decode(op, r, nl.unit_m, backend, rev)
                want = expected(op, a, b)
                got = (table_row["data"], table_row["Z"], table_row["N"], table_row["C"])
                row.update(units=units, residual_m=round(residual, 1), result=got[0],
                           flags={"Z": got[1], "N": got[2], "C": got[3]}, ok=got == want)  # fmt: skip
                if got != want:
                    row["error"] = f"decoded {got}, expected {want}"
            except AluError as e:
                row.update(ok=False, error=f"{e.code}: {e.message}")
            if not row["ok"]:
                failures.append(row)
            rows.append(row)
            print(
                f"{op} {a:3},{b:3}  {row.get('distance_m', float('nan')):9.0f} m  "
                f"{row.get('displayed_text', ''):>8}  res {row.get('residual_m', float('nan')):+7.1f}"
                f"  {row.get('heading_text', '')!r:42} {row.get('roads', [])}"
                f"{'' if row['ok'] else '  FAIL ' + row['error']}",
                flush=True,
            )
    finally:
        await backend.close()

    residuals = [abs(r["residual_m"]) for r in rows if "residual_m" in r]
    report = {
        "date": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
        "backend": "google",
        "locale": cfg["browser"]["locale"],
        "unit_m": nl.unit_m,
        "ambiguous_limit_m": limit,
        "seed": seed,
        "max_abs_residual_m": max(residuals) if residuals else None,
        "routes": rows,
        "passed": not failures,
    }
    if failures:
        out = COMPONENT_DIR / "calibration_failed.json"
        out.write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        print(f"\nFAILED: {len(failures)} of {len(rows)} routes; report in {out}")
        return 1
    (COMPONENT_DIR / "calibration.json").write_text(json.dumps(report, indent=1) + "\n", "utf-8")
    print(f"\nPASSED: {len(rows)} routes, max |residual| {report['max_abs_residual_m']} m")
    return 0


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--seed", type=int, default=2026)
    p.add_argument("--random", type=int, default=20)
    args = p.parse_args()
    sys.exit(asyncio.run(run(args.seed, args.random)))


if __name__ == "__main__":
    main()
