"""Generate decode_tables.json once. This is the only place the ALU's truth tables are computed.

ADD:  units 0..510            -> result, Z, N=false, C (result wraps at 256, C set above 255)
SUB:  "<units>:<heading>"     -> result, Z, N, C=false; heading is west (A > B), east (A < B, N set,
      result is 8-bit two's complement) or zero (A == B, units 0)
CMP uses the SUB table. HEX maps bus strings to number-line indices and back.
Usage: python scripts/build_decode_tables.py
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def hx(v: int) -> str:
    return f"0x{v:02X}"


def main() -> None:
    add = [{"data": hx(u % 256), "Z": u % 256 == 0, "N": False, "C": u > 255} for u in range(511)]
    sub = {"0:zero": {"data": "0x00", "Z": True, "N": False, "C": False}}
    for u in range(1, 256):
        sub[f"{u}:west"] = {"data": hx(u), "Z": False, "N": False, "C": False}
        sub[f"{u}:east"] = {"data": hx(256 - u), "Z": False, "N": True, "C": False}
    doc = {
        "ADD": add,
        "SUB": sub,
        "HEX_TO_INDEX": {hx(i): i for i in range(256)},
        "FLIP": {"west": "east", "east": "west"},
        "COMPASS": {
            "west": "west",
            "northwest": "west",
            "southwest": "west",
            "east": "east",
            "northeast": "east",
            "southeast": "east",
        },
    }
    (ROOT / "decode_tables.json").write_text(json.dumps(doc, indent=0) + "\n", encoding="utf-8")
    print(f"ADD {len(add)} entries, SUB {len(sub)} entries")


if __name__ == "__main__":
    main()
