"""Disk adapter (Lichess). Interface: read_sector(), write_sector(v), read_data(), write_data(v).

The sector register lives in the device, not here. disk_lichess has no service yet; the live
endpoints are the ones proposed in docs/interfaces/control_unit.md.
"""

from __future__ import annotations

from .. import isa
from ..errors import CuError
from .http import HttpComponent, frame


class LiveDisk(HttpComponent):
    def __init__(self, base_url: str) -> None:
        super().__init__(base_url, "disk")

    def _get(self, path: str) -> str:
        b = isa.canonical(self.request("GET", path).get("data"))
        if b is None:
            raise CuError("SUBSYSTEM_DOWN", f"disk {path}: non-byte reply")
        return b

    def read_sector(self) -> str:
        return self._get("/disk/sector")

    def write_sector(self, value: str) -> None:
        self.request("POST", "/disk/sector", frame("LICHESS_HDD", "WRITE", addr="0x22", data=value))

    def read_data(self) -> str:
        return self._get("/disk/data")

    def write_data(self, value: str) -> None:
        self.request("POST", "/disk/data", frame("LICHESS_HDD", "WRITE", addr="0x23", data=value))
