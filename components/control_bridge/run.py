"""Launcher: python components/control_bridge/run.py --help"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from control_bridge.app import main  # noqa: E402

main()
