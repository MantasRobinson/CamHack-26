"""Output adapter (Strava, MMIO 0x21). Interface: write(value, sync_mode, cycle_id) -> detail str;
sent() -> bytes written since clear(); clear().

The sent log is display telemetry for /state.outputs, not machine state.
"""

from __future__ import annotations

import threading

from .http import HttpComponent, frame


class LiveOutput(HttpComponent):
    def __init__(self, base_url: str) -> None:
        super().__init__(base_url, "output", timeout_s=120.0)
        self._sent: list[str] = []
        self._lock = threading.Lock()

    def write(self, value: str, sync_mode: str, cycle_id: int) -> str:
        body = frame("STRAVA_GPU", "RENDER", addr="0x21", data=value, sync_mode=sync_mode,
                     cycle_id=cycle_id)  # fmt: skip
        body["bus_type"] = "DATA"
        out = self.request("POST", "/render", body)
        with self._lock:
            self._sent.append(value)
        render = out.get("render") or {}
        where = render.get("activity_url") or render.get("preview_url") or "rendered"
        return f"Strava {value}: {where}"

    def sent(self) -> list[str]:
        with self._lock:
            return list(self._sent)

    def clear(self) -> None:
        with self._lock:
            self._sent.clear()
