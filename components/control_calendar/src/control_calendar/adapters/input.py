"""Input adapter (chat / barcode latch). Interface: ready() -> bool (the IRQ line), read() -> byte.

read() consumes the latch (ready becomes False). No input service exists yet; the live endpoints
are the ones proposed in docs/interfaces/control_unit.md.
"""

from __future__ import annotations

from .. import isa
from ..errors import CuError
from .http import HttpComponent, frame


class LiveInput(HttpComponent):
    def __init__(self, base_url: str) -> None:
        super().__init__(base_url, "input", timeout_s=120.0)

    def ready(self) -> bool:
        ready = self.request("GET", "/latch").get("ready")
        if not isinstance(ready, bool):
            raise CuError("SUBSYSTEM_DOWN", "input /latch: no ready flag")
        return ready

    def read(self, sync_mode: str = "SYNC") -> str:
        b = isa.canonical(
            self.request(
                "POST",
                "/latch/read",
                frame("TWITCH_IN", "READ", addr="0x20", sync_mode=sync_mode),
            ).get("data")
        )
        if b is None:
            raise CuError("SUBSYSTEM_DOWN", "input /latch/read: non-byte reply")
        return b
