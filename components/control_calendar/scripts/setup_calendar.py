"""Create or refresh the three OoS-8 calendars from microcode.yaml (idempotent, safe to rerun).

.venv/Scripts/python scripts/setup_calendar.py          # real Google Calendar (OAuth)
.venv/Scripts/python scripts/setup_calendar.py --fake   # dry run in memory
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from control_calendar.__main__ import main

if __name__ == "__main__":
    sys.exit(main(["setup-calendar", *sys.argv[1:]]))
