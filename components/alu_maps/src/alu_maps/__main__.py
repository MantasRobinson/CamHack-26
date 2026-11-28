"""python -m alu_maps serve|smoke|self-test"""

import argparse
import asyncio
import json
import logging
import os
import sys
import tomllib
from datetime import UTC, datetime

from . import COMPONENT_DIR
from .engine import (
    FakeBackend,
    GoogleBackend,
    MapsALU,
    NumberLine,
    OsrmBackend,
    RecordingBackend,
    TapeBackend,
    load_json,
)
from .models import BACKEND_LABEL, AluError, AluRequest

log = logging.getLogger("alu_maps")
MODES = ("record", "replay", "fake", "osrm")

# (op, A, B, expected data, expected flags that must be set). Hard-coded literals: this is a test.
SMOKE_CASES = [
    ("ADD", "0x03", "0x05", "0x08", {}),
    ("ADD", "0xFF", "0x01", "0x00", {"C": True, "Z": True}),
    ("ADD", "0x90", "0x59", "0xE9", {}),
    ("ADD", "0x2A", "0x01", "0x2B", {}),
    ("SUB", "0x05", "0x03", "0x02", {"N": False}),
    ("CMP", "0x03", "0x05", None, {"N": True}),
    ("CMP", "0x07", "0x07", None, {"Z": True}),
]


def add_mode_flags(p: argparse.ArgumentParser) -> None:
    g = p.add_mutually_exclusive_group()
    for m in MODES:
        g.add_argument(f"--{m}", dest="mode", action="store_const", const=m)
    p.set_defaults(mode="live")


def build(mode: str):
    with (COMPONENT_DIR / "config.toml").open("rb") as f:
        cfg = tomllib.load(f)
    nl_doc = load_json("number_line.json")
    if nl_doc is None:
        sys.exit("number_line.json missing; run scripts/build_number_line.py")
    nl = NumberLine(nl_doc)
    if mode in ("live", "record"):
        backend = GoogleBackend(cfg, nl)
        if mode == "record":
            tape = COMPONENT_DIR / "tapes" / f"{datetime.now(UTC):%Y-%m-%d}.jsonl"
            backend = RecordingBackend(backend, tape)
    elif mode == "replay":
        backend = TapeBackend(COMPONENT_DIR / "tapes")
    elif mode == "fake":
        backend = FakeBackend(nl)
    else:
        backend = OsrmBackend()
    alu = MapsALU(backend, nl, load_json("calibration.json"))
    if mode == "osrm":
        log.warning("*** OSRM (not Google): emergency mode, results are NOT from Google Maps ***")
    log.info("mode=%s backend=%s (%s)", mode, backend.name, BACKEND_LABEL[backend.name])
    return alu, backend


def serve(args) -> int:
    import uvicorn

    from .server import create_app

    alu, backend = build(args.mode)
    if alu.calibration is None:
        log.warning("no calibration.json: POST /alu will return NOT_CALIBRATED")
    uvicorn.run(create_app(alu, backend, args.mode), host=args.host, port=args.port)
    return 0


async def smoke_async(mode: str) -> int:
    alu, backend = build(mode)
    if alu.calibration is None:
        print("NOT_CALIBRATED: run python -m alu_maps.calibrate first")
        return 1
    await backend.start()
    failures = 0
    try:
        if hasattr(backend, "run_self_test"):
            print("self-test:", json.dumps(await backend.run_self_test(), indent=1))
        for i, (op, a, b, want, want_flags) in enumerate(SMOKE_CASES):
            if i and mode in ("live", "record"):
                await asyncio.sleep(3.5)
            print(f"\n=== {op} {a}, {b} (SYNC) ===")
            try:
                r = await alu.compute(
                    AluRequest(cycle_id=i, src="SMOKE", op=op, data=a, data_b=b, sync_mode="SYNC")
                )
            except AluError as e:
                failures += 1
                print(f"  ERROR {e.code}: {e.message}\n  FAIL")
                continue
            flags = r.flags.model_dump()
            ok = (want is None or r.data == want) and all(
                flags[k] == v for k, v in want_flags.items()
            )
            failures += not ok
            d = r.alu
            print(f"  result data={r.data} flags={flags}")
            print(f"  expected data={want} flags={want_flags}")
            print(f"  {'PASS' if ok else 'FAIL'}")
            print(f"  url={d.url}")
            print(f"  origin={d.origin.model_dump()} destination={d.destination.model_dump()}")
            print(f"  distance_m_a={d.distance_m_a} distance_m_b={d.distance_m_b}")
            print(
                f"  displayed_text={d.displayed_text!r} units={d.units} residual_m={d.residual_m}"
            )
            print(f"  heading_text={d.heading_text!r} roads={d.roads} tz_warning={d.tz_warning}")
            print(f"  latency_ms_a={d.latency_ms_a} latency_ms_b={d.latency_ms_b}")
            print(f"  stale_retries={d.stale_retries} desync_retries={d.desync_retries}")
            print(f"  backend_label={d.backend_label}")
    finally:
        await backend.close()
    print(f"\n{len(SMOKE_CASES) - failures}/{len(SMOKE_CASES)} passed")
    return 1 if failures else 0


async def self_test_async() -> int:
    _alu, backend = build("live")
    await backend.start()
    try:
        result = await backend.run_self_test()
    finally:
        await backend.close()
    print(json.dumps(result, indent=1))
    return 0 if all(w and w["ok"] for w in result.values()) else 1


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    p = argparse.ArgumentParser(prog="python -m alu_maps")
    sub = p.add_subparsers(dest="command")
    s = sub.add_parser("serve", help="run the HTTP/WS server")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=int(os.environ.get("ALU_PORT", "8002")))
    add_mode_flags(s)
    add_mode_flags(sub.add_parser("smoke", help="run 7 known cases through the engine"))
    sub.add_parser("self-test", help="run the Google window self-test")
    args = p.parse_args()
    if args.command in (None, "serve"):
        if args.command is None:
            args = p.parse_args(["serve"])
        code = serve(args)
    elif args.command == "smoke":
        code = asyncio.run(smoke_async(args.mode))
    else:
        code = asyncio.run(self_test_async())
    sys.exit(code)


if __name__ == "__main__":
    main()
