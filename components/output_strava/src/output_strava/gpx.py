"""GPX 1.1 serialization and non-overlapping UTC timestamp cursor."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from xml.sax.saxutils import escape

from .lut import lookup_glyph, normalize_hex_byte

DEFAULT_EPOCH_UTC = datetime(2025, 1, 1, 8, 0, 0, tzinfo=timezone.utc)
SLOT_STEP_S = 7200  # +2 hours per upload so Strava never rejects runs as duplicates.


class TimestampCursor:
    """Thread-safe monotonic past UTC start-time allocator."""

    def __init__(
        self,
        *,
        epoch_utc: datetime = DEFAULT_EPOCH_UTC,
        step_s: int = SLOT_STEP_S,
        path: Path | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._epoch = (
            epoch_utc.replace(tzinfo=timezone.utc)
            if epoch_utc.tzinfo is None
            else epoch_utc.astimezone(timezone.utc)
        )
        self._step_s = step_s
        self._path = path
        self._slot = self._load_slot()

    def _load_slot(self) -> int:
        if self._path is not None and self._path.exists():
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
                slot = data.get("slot")
                if isinstance(slot, int) and not isinstance(slot, bool) and slot >= 0:
                    return slot
            except (OSError, json.JSONDecodeError):
                pass
        return 0

    def _save_slot(self, slot: int) -> None:
        if self._path is None:
            return
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps({"slot": slot}), encoding="utf-8")

    def next_start_time(self) -> datetime:
        with self._lock:
            dt = self._epoch + timedelta(seconds=self._slot * self._step_s)
            self._slot += 1
            self._save_slot(self._slot)
            return dt


def build_gpx(
    data_hex: str,
    *,
    start_time_utc: datetime | None = None,
    name: str | None = None,
    ele_m: float = 10.0,
) -> tuple[str, dict]:
    """Build a GPX 1.1 XML string and metadata dict for an 8-bit hex value."""
    canonical = normalize_hex_byte(data_hex)
    entry = lookup_glyph(canonical)

    start = start_time_utc or DEFAULT_EPOCH_UTC
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    else:
        start = start.astimezone(timezone.utc)

    decimal = entry["decimal"]
    track_name = escape(name or f"OoS-8 Output: {decimal} ({canonical})")
    start_str = start.strftime("%Y-%m-%dT%H:%M:%SZ")
    ele_str = f"{ele_m:.1f}"

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="OoS-8 output_strava" '
        'xmlns="http://www.topografix.com/GPX/1/1">',
        "  <metadata>",
        f"    <name>{track_name}</name>",
        f"    <time>{start_str}</time>",
        "  </metadata>",
        "  <trk>",
        f"    <name>{track_name}</name>",
        "    <type>running</type>",
        "    <trkseg>",
    ]

    for lat, lon, offset_s in entry["points"]:
        pt_time = (start + timedelta(seconds=offset_s)).strftime("%Y-%m-%dT%H:%M:%SZ")
        lines.append(
            f'      <trkpt lat="{lat:.6f}" lon="{lon:.6f}">'
            f"<ele>{ele_str}</ele><time>{pt_time}</time></trkpt>"
        )

    lines.extend(["    </trkseg>", "  </trk>", "</gpx>", ""])
    meta = {
        "data": canonical,
        "decimal": decimal,
        "distance_m": entry["distance_m"],
        "duration_s": entry["duration_s"],
        "point_count": len(entry["points"]),
        "bbox": dict(entry["bbox"]),
        "start_time_utc": start_str,
    }
    return "\n".join(lines), meta
