"""VRAM adapter (gpu_sheets tile map, MMIO 0x80..0xFF). Interface: read(addr, sync_mode, cycle_id),
write(addr, value, sync_mode, cycle_id) -> detail str.

A write is the GPU's TILE command. When the GPU is double buffered (its SYNC mode) the tile only
shows after FLIP, so a FLIP follows; when it is single buffered the tile is visible at once and a
FLIP would present a stale back buffer, so none is sent. The GPU's mode is asked, not assumed.
A read is POST /vram/read: SYNC from the GPU's tile memory, ASYNC from the Sheet's "tiles" tab.
"""

from __future__ import annotations

from .. import isa
from ..errors import CuError
from .http import HttpComponent, frame


class LiveVram(HttpComponent):
    def __init__(self, base_url: str) -> None:
        super().__init__(base_url, "vram", timeout_s=180.0)

    def read(self, addr: str, sync_mode: str = "SYNC", cycle_id: int = 0) -> str:
        body = frame("GPU_SHEETS", "READ", addr=addr, sync_mode=sync_mode, cycle_id=cycle_id)
        b = isa.canonical(self.request("POST", "/vram/read", body).get("data"))
        if b is None:
            raise CuError("SUBSYSTEM_DOWN", f"vram /vram/read {addr}: non-byte reply")
        return b

    def write(self, addr: str, value: str, sync_mode: str = "SYNC", cycle_id: int = 0) -> str:
        self._gpu("TILE", [addr, value], sync_mode, cycle_id)
        if self._double_buffered():
            self._gpu("FLIP", [], sync_mode, cycle_id)
            return f"GPU TILE {addr} {value} + FLIP"
        return f"GPU TILE {addr} {value}"

    def _gpu(self, op: str, args: list[str], sync_mode: str, cycle_id: int) -> dict:
        body = frame("GPU_SHEETS", op, sync_mode=sync_mode, cycle_id=cycle_id, args=args)
        body["bus_type"] = "DATA"
        return self.request("POST", "/gpu", body)

    def _double_buffered(self) -> bool:
        mode = self.request("GET", "/health").get("sync_mode")
        if mode not in ("SYNC", "ASYNC"):
            raise CuError("SUBSYSTEM_DOWN", f"vram /health: no sync_mode ({mode!r})")
        return mode == "SYNC"
