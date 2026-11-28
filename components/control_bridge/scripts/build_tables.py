"""Generate the control unit's fixed lookup tables (run once; output is committed).

The control unit may not do arithmetic on data at run time (CONVENTIONS.md), so
everything it would otherwise compute is a table lookup:
  next_pc[pc]   -> pc + 2 (mod 256): the program counter's successor
  hex[b]        -> "0x%02X" bus string for byte b
  flags_byte    -> FLAGS register value for (Z, C), and its inverse
"""

import json
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "src" / "control_bridge" / "tables.json"

tables = {
    "next_pc": [(pc + 2) % 256 for pc in range(256)],
    "hex": [f"0x{b:02X}" for b in range(256)],
    "flags_byte": {"00": 0, "10": 1, "01": 2, "11": 3},   # key = Z then C as 0/1
    "byte_flags": {"0": [False, False], "1": [True, False], "2": [False, True], "3": [True, True]},
}
OUT.write_text(json.dumps(tables, separators=(",", ":")) + "\n", encoding="utf-8")
print(f"wrote {OUT}")
