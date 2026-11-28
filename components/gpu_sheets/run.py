"""Launcher: python components/gpu_sheets/run.py --help"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from gpu_sheets.service import main  # noqa: E402

main()
