"""Memory adapter (Spotify ROM + RAM).

Interface: fetch(pc) -> (byte0, byte1); read(addr); write(addr, data); read_ram() -> 32 bytes;
reset(); load_rom(words). ``mocks.memory.MockMemory`` implements the same interface.
The live endpoints are the ones proposed in docs/interfaces/control_unit.md (Integration notes);
memory_spotify has no service yet.
"""

from __future__ import annotations

from .. import isa
from ..errors import CuError
from .http import HttpComponent, frame


def _byte(value, what: str) -> str:
    b = isa.canonical(value)
    if b is None:
        raise CuError("SUBSYSTEM_DOWN", f"memory returned a non-byte {what}: {value!r}")
    return b


class LiveMemory(HttpComponent):
    def __init__(self, base_url: str) -> None:
        super().__init__(base_url, "memory")

    def fetch(self, pc: str) -> tuple[str, str]:
        word = self.request("GET", f"/fetch/{pc}").get("word") or []
        if len(word) != 2:
            raise CuError("SUBSYSTEM_DOWN", f"memory fetch {pc}: bad word {word!r}")
        return _byte(word[0], "word"), _byte(word[1], "word")

    def read(self, addr: str, sync_mode: str = "SYNC") -> str:
        return _byte(
            self.request("POST", "/mem/read", frame("SPOTIFY_RAM", "READ", addr=addr, sync_mode=sync_mode)).get("data"),
            f"RAM[{addr}]",
        )

    def write(self, addr: str, data: str, sync_mode: str = "SYNC") -> None:
        self.request(
            "POST",
            "/mem/write",
            frame("SPOTIFY_RAM", "WRITE", addr=addr, data=data, sync_mode=sync_mode),
        )

    def read_ram(self, sync_mode: str = "SYNC") -> list[str]:
        ram = self.request("GET", f"/mem/ram?sync_mode={sync_mode}").get("ram")
        if not isinstance(ram, list) or len(ram) != len(isa.RAM_ADDRS):
            raise CuError("SUBSYSTEM_DOWN", f"memory /mem/ram: expected {len(isa.RAM_ADDRS)} bytes")
        return [_byte(b, f"RAM[{a}]") for a, b in zip(isa.RAM_ADDRS, ram, strict=True)]

    def reset(self) -> None:
        self.request("POST", "/mem/reset", frame("SPOTIFY_RAM", "WRITE"))

    def load_rom(self, words: list[list[str]]) -> None:
        self.request("POST", "/rom/load", {"words": words})
