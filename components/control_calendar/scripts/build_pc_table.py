"""Generate pc_table.json once: PC value k <-> date of occurrence k of the "PC" recurring event.

The event is FREQ=DAILY;COUNT=256 from 2001-02-01 09:00 UTC, so occurrence k is 2001-02-01 + k days.
Offline tools may use date arithmetic; the control unit only looks dates up in the committed table.

    python scripts/build_pc_table.py
"""

import json
from datetime import date, timedelta
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "pc_table.json"
FIRST = date(2001, 2, 1)


def build() -> dict:
    occ = {f"0x{k:02X}": (FIRST + timedelta(days=k)).isoformat() for k in range(256)}
    return {
        "event": {
            "summary": "PC",
            "start": "2001-02-01T09:00:00Z",
            "end": "2001-02-01T10:00:00Z",
            "rrule": "RRULE:FREQ=DAILY;COUNT=256",
            "ends_at": "10:00",
        },
        "occurrence_date": occ,
    }


if __name__ == "__main__":
    OUT.write_text(json.dumps(build(), indent=1) + "\n", encoding="utf-8")
    print(f"wrote {OUT.name}: 256 entries")
