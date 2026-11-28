"""control_bridge: a Python stand-in for the n8n control unit.

Wires Twitch chat -> (Lichess boot disk) -> Spotify memory -> Google Maps ALU -> Strava,
one instruction per clock tick, and streams every bus frame to a debug dashboard.
"""

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:  # chatinput, cpu, chessdisk and wikiclock live at the repo root
    sys.path.insert(0, str(REPO_ROOT))
