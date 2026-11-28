"""Scan every number-line point in every role it plays, in Google Maps; nudge points that fail.

Roles (all must pass: allowed roads, no turns, expected units, SUB headings east/west):
  ADD origin       W[k] -> P0      k units, eastbound           (k = 1..255)
  ADD destination  P0   -> E[k]    k units, eastbound arrival   (k = 1..255)
  SUB eastbound    S[k] -> S[k+1]  1 unit, heading east         (k = 0..254)
  SUB westbound    S[k+1] -> S[k]  1 unit, heading west         (k = 0..254)
A failing point is moved along the road (OSRM shape) by up to max_shift_m until every route that
touches it passes; moves are logged in number_line.json provenance.scan.
Two windows, at most one Google request every interval_s. Build-time only.
Usage: python scripts/scan_number_line.py [--only W|E|S]
"""

import argparse
import asyncio
import datetime
import json
import sys
import time
import tomllib
from pathlib import Path

import httpx
from playwright.async_api import async_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_number_line as bnl

from alu_maps.browser import MapsWindow
from alu_maps.decode import check_route, heading_of
from alu_maps.models import AluError

ROOT = bnl.ROOT
SHIFTS_M = (50, -50, 100, -100, 150, -150)
TOLERANCE_UNITS = 0.15


def routes_for(side: str, k: int, n: int) -> list[tuple]:
    """Every scan route that touches point (side, k): (o, d, expected_units, heading or None)."""
    if side == "W":
        return [(("W", k), ("P0",), k, None)]
    if side == "E":
        return [(("P0",), ("E", k), k, None)]
    out = []
    if k + 1 < n:
        out += [(("S", k), ("S", k + 1), 1, "east"), (("S", k + 1), ("S", k), 1, "west")]
    if k > 0:
        out += [(("S", k - 1), ("S", k), 1, "east"), (("S", k), ("S", k - 1), 1, "west")]
    return out


def all_routes(n: int, only: str | None) -> list[tuple]:
    rs = []
    if only in (None, "W"):
        rs += [(("W", k), ("P0",), k, None) for k in range(1, n)]
    if only in (None, "E"):
        rs += [(("P0",), ("E", k), k, None) for k in range(1, n)]
    if only in (None, "S"):
        rs += [(("S", k), ("S", k + 1), 1, "east") for k in range(n - 1)]
        rs += [(("S", k + 1), ("S", k), 1, "west") for k in range(n - 1)]
    return rs


class Scanner:
    def __init__(self, doc: dict, cfg: dict) -> None:
        self.doc, self.cfg = doc, cfg
        self.unit_m = float(doc["unit_m"])
        self.interval = cfg["build"]["interval_s"]
        self.last = 0.0
        self.gate = asyncio.Lock()
        self.log: list[dict] = []

    def pt(self, ref: tuple) -> tuple[float, float]:
        return tuple(self.doc["p0"]) if ref[0] == "P0" else tuple(self.doc[ref[0]][ref[1]])

    async def measure(self, win: MapsWindow, route: tuple) -> dict:
        o_ref, d_ref, units, heading = route
        async with self.gate:
            await asyncio.sleep(max(0.0, self.last + self.interval - time.monotonic()))
            self.last = time.monotonic()
        row = {"o": list(o_ref), "d": list(d_ref), "expected_units": units, "heading": heading}
        for attempt in range(2):
            try:
                r = await win.read_sync(self.pt(o_ref), self.pt(d_ref), 30.0, 1.0)
                break
            except AluError as e:
                if attempt or e.code == "MAPS_BLOCKED":
                    row.update(ok=False, reason=f"{e.code}: {e.message}")
                    return row
        row.update(distance_m=r.distance_m, heading_text=r.heading_text, roads=r.roads,
                   maneuvers=r.raw.get("maneuvers"))  # fmt: skip
        try:
            check_route(r)
            residual = r.distance_m - units * self.unit_m
            row["residual_m"] = round(residual, 1)
            if abs(residual) > TOLERANCE_UNITS * self.unit_m:
                raise AluError("AMBIGUOUS", f"residual {residual:+.0f} m")
            if heading and heading_of(r.heading_text) != heading:
                raise AluError("AMBIGUOUS", f"heading {r.heading_text!r}, expected {heading}")
            row["ok"] = True
        except AluError as e:
            row.update(ok=False, reason=f"{e.code}: {e.message}")
        return row

    async def run_all(self, wins: list[MapsWindow], routes: list[tuple]) -> list[dict]:
        queue: asyncio.Queue = asyncio.Queue()
        for r in routes:
            queue.put_nowait(r)
        results: list[dict] = []
        total = len(routes)

        async def worker(win: MapsWindow) -> None:
            while not queue.empty():
                route = queue.get_nowait()
                row = await self.measure(win, route)
                results.append(row)
                flag = "ok " if row["ok"] else "FAIL"
                print(f"[{len(results):4}/{total}] {flag} {row['o']}->{row['d']} "
                      f"{row.get('distance_m', '')} {row.get('residual_m', '')} "
                      f"{row.get('heading_text', '')!r} {row.get('reason', '')}", flush=True)  # fmt: skip
                if not row["ok"] and "MAPS_BLOCKED" in row.get("reason", ""):
                    raise RuntimeError(row["reason"])

        await asyncio.gather(*(worker(w) for w in wins))
        return results


def suspects(row: dict) -> list[tuple]:
    """Points to try moving for a failed route: SUB origin first (heading), else both ends."""
    ends = [tuple(x) for x in (row["o"], row["d"]) if x[0] != "P0"]
    if row["heading"] and ("heading" in row.get("reason", "")):
        return [tuple(row["o"])]
    return ends


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["W", "E", "S"])
    args = ap.parse_args()
    cfg = tomllib.loads((ROOT / "config.toml").read_text(encoding="utf-8"))
    doc = json.loads((ROOT / "number_line.json").read_text(encoding="utf-8"))
    n = int(cfg["number_line"]["size"])
    with httpx.Client(headers={"User-Agent": "oos8-alu-build/0.1"}) as client:
        coords, cum, _ = bnl.through_route(client)
    sc = Scanner(doc, cfg)
    b = cfg["browser"]
    prof = ROOT / ".profiles"
    wins = [
        MapsWindow("A", prof / "window_a", b["window_a_pos"], b["window_size"], b["locale"]),
        MapsWindow("B", prof / "window_b", b["window_b_pos"], b["window_size"], b["locale"]),
    ]
    moves: list[dict] = []
    unresolved: list[dict] = []
    async with async_playwright() as pw:
        for w in wins:
            await w.start(pw)
        try:
            results = await sc.run_all(wins, all_routes(n, args.only))
            failed = [r for r in results if not r["ok"]]
            print(f"\nfirst pass: {len(results) - len(failed)} ok, {len(failed)} failed")
            fixed: set[tuple] = set()
            for row in failed:
                for ref in suspects(row):
                    if ref in fixed:
                        break
                    original = list(doc[ref[0]][ref[1]])
                    s_now = bnl.project(coords, cum, tuple(original))
                    for shift in SHIFTS_M:
                        doc[ref[0]][ref[1]] = bnl.point_at(coords, cum, s_now + shift)
                        checks = [await sc.measure(wins[0], r) for r in routes_for(*ref, n)]
                        if all(c["ok"] for c in checks):
                            moves.append({"side": ref[0], "k": ref[1], "shift_m": shift,
                                          "from": original, "to": doc[ref[0]][ref[1]],
                                          "reason": row.get("reason")})  # fmt: skip
                            print(f"moved {ref} by {shift:+} m: {row.get('reason')}")
                            fixed.add(ref)
                            break
                    else:
                        doc[ref[0]][ref[1]] = original
                        continue
                    break
                else:
                    unresolved.append(row)
        finally:
            for w in wins:
                await w.close()
    prov = doc.setdefault("provenance", {})
    prov.setdefault("scan", []).append({
        "date": datetime.date.today().isoformat(),
        "only": args.only,
        "routes": len(results),
        "first_pass_failures": len(failed),
        "max_abs_residual_m": max(abs(r["residual_m"]) for r in results if "residual_m" in r),
        "moves": moves,
        "unresolved": unresolved,
    })  # fmt: skip
    (ROOT / "number_line.json").write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    report = ROOT / "scan_report.json"
    report.write_text(json.dumps(results, indent=1) + "\n", encoding="utf-8")
    print(f"moves: {len(moves)}, unresolved: {len(unresolved)}; full results in {report}")
    if unresolved:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
