"""Mock subsystems, used only with --mock. They are the only place our code holds data state.

Every mock reports kind "mock", so /health, the logs and every /ws message label it.
"""

from __future__ import annotations

import threading
import time

from .. import isa
from ..errors import CuError


class MockMemory:
    """32 bytes of RAM and the loaded program (ROM), keyed by bus strings."""

    kind = "mock"

    def __init__(self, latency_s: float = 0.0) -> None:
        self._lock = threading.Lock()
        self._ram = {a: isa.ZERO for a in isa.RAM_ADDRS}
        self._rom: dict[str, tuple[str, str]] = {}
        self.latency_s = latency_s

    def health(self) -> str:
        return "mock"

    def _wait(self) -> None:
        if self.latency_s:
            time.sleep(self.latency_s)  # gives ASYNC cycles a window to really race

    def fetch(self, pc: str) -> tuple[str, str]:
        self._wait()
        with self._lock:
            word = self._rom.get(pc)
        if word is None:
            raise CuError("BAD_ADDRESS", f"no instruction at PC {pc}")
        return word

    def read(self, addr: str, sync_mode: str = "SYNC") -> str:
        self._wait()
        with self._lock:
            if addr not in self._ram:
                raise CuError("BAD_ADDRESS", f"RAM has no address {addr}")
            return self._ram[addr]

    def write(self, addr: str, data: str, sync_mode: str = "SYNC") -> None:
        self._wait()
        with self._lock:
            if addr not in self._ram or isa.canonical(data) is None:
                raise CuError("BAD_ADDRESS", f"cannot write {data!r} to RAM {addr}")
            self._ram[addr] = isa.canonical(data)

    def read_ram(self, sync_mode: str = "SYNC") -> list[str]:
        with self._lock:
            return [self._ram[a] for a in isa.RAM_ADDRS]

    def reset(self) -> None:
        with self._lock:
            self._ram = {a: isa.ZERO for a in isa.RAM_ADDRS}

    def load_rom(self, words: list[list[str]]) -> None:
        if len(words) > len(isa.BYTES):
            raise CuError("BAD_ADDRESS", "program longer than 256 instructions")
        rom = {}
        for pc, word in zip(isa.BYTES, words, strict=False):
            b0, b1 = (isa.canonical(w) for w in word)
            if b0 is None or b1 is None:
                raise CuError("BAD_ADDRESS", f"bad word {word!r} at {pc}")
            rom[pc] = (b0, b1)
        with self._lock:
            self._rom = rom


class MockDisk:
    """Sector register + one byte per sector."""

    kind = "mock"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sector = isa.ZERO
        self._data: dict[str, str] = {}

    def health(self) -> str:
        return "mock"

    def read_sector(self) -> str:
        with self._lock:
            return self._sector

    def write_sector(self, value: str) -> None:
        with self._lock:
            self._sector = value

    def read_data(self, sync_mode: str = "SYNC") -> str:
        with self._lock:
            return self._data.get(self._sector, isa.ZERO)

    def write_data(self, value: str, sync_mode: str = "SYNC") -> None:
        with self._lock:
            self._data[self._sector] = value


class MockInput:
    """A latch: push() stores a byte and raises IRQ; read() returns it and clears IRQ."""

    kind = "mock"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latch = isa.ZERO
        self._ready = False

    def health(self) -> str:
        return "mock"

    def push(self, value: str) -> None:
        b = isa.canonical(value)
        if b is None:
            raise CuError("BAD_ADDRESS", f"input must be a byte, got {value!r}")
        with self._lock:
            self._latch, self._ready = b, True

    def ready(self) -> bool:
        with self._lock:
            return self._ready

    def read(self, sync_mode: str = "SYNC") -> str:
        with self._lock:
            self._ready = False
            return self._latch


class MockVram:
    """The GPU's 208-byte tile map (0x30..0xFF, 16 x 13), all 0x00 (empty) at start."""

    kind = "mock"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tiles = {a: isa.ZERO for a in isa.VRAM_ADDRS}

    def health(self) -> str:
        return "mock"

    def read(self, addr: str, sync_mode: str = "SYNC", cycle_id: int = 0) -> str:
        with self._lock:
            if addr not in self._tiles:
                raise CuError("BAD_ADDRESS", f"VRAM has no address {addr}")
            return self._tiles[addr]

    def write(self, addr: str, value: str, sync_mode: str = "SYNC", cycle_id: int = 0) -> str:
        with self._lock:
            if addr not in self._tiles or isa.canonical(value) is None:
                raise CuError("BAD_ADDRESS", f"cannot write {value!r} to VRAM {addr}")
            self._tiles[addr] = isa.canonical(value)
        return f"mock tile {addr} {value}"

    def tiles(self) -> dict[str, str]:
        with self._lock:
            return dict(self._tiles)


class MockOutput:
    kind = "mock"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sent: list[str] = []

    def health(self) -> str:
        return "mock"

    def write(self, value: str, sync_mode: str, cycle_id: int) -> str:
        with self._lock:
            self._sent.append(value)
        return f"mock output {value}"

    def sent(self) -> list[str]:
        with self._lock:
            return list(self._sent)

    def clear(self) -> None:
        with self._lock:
            self._sent.clear()
