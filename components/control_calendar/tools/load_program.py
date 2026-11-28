"""Write an assembled program to ROM through the memory adapter and reset PC to 0x00.

    python tools/load_program.py fib_short            # via the running CU (live or mock memory)
    python tools/load_program.py fib --direct         # straight to the live memory component

Mock memory lives inside the CU process, so with --mock memory always go through the CU.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import httpx
from control_calendar import isa
from control_calendar.adapters.memory import LiveMemory
from control_calendar.programs import load_words
from control_calendar.runtime import load_options


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("program")
    ap.add_argument("--direct", action="store_true", help="write to the live memory component")
    ap.add_argument("--cu", default="http://localhost:8000")
    args = ap.parse_args(argv)
    if args.direct:
        mem = LiveMemory(load_options().urls["memory"])
        mem.load_rom(load_words(args.program))
        mem.reset()
        mem.write(isa.PC_ADDR, isa.ZERO)
        print(f"{args.program}: written to ROM at {mem.base_url}, PC = 0x00")
        return 0
    r = httpx.post(f"{args.cu}/control", json={"action": "load", "program": args.program})
    print(r.status_code, r.json().get("error") or "loaded, PC = 0x00")
    return 0 if r.status_code == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
