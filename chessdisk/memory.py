"""Byte-addressable memory: the interface the CPU uses.

Every storage part of the Out-of-Sync Computer (Lichess, Sheets, Slack, ...)
should implement the same small Memory protocol, so the control unit can
swap them freely:

    mem.size                  number of addresses
    mem.read(addr) -> int     one byte, 0..255
    mem.write(addr, value)    one byte, 0..255
    mem.await_consistent()    block until every earlier write is visible (barrier)

ChessMemory maps byte addresses onto Lichess sectors (48 bytes each).
Writes can be synchronous (default: each write waits until Lichess serves it
back) or asynchronous (sync=False: writes return at once and sit in a store
buffer, and await_consistent() is the barrier). Reads always see your own
writes, because they check the store buffer first.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Protocol, runtime_checkable

from .drive import Drive, LichessStudyStore, MemoryStore
from .sector import MAX_PAYLOAD, CorruptSector


@runtime_checkable
class Memory(Protocol):
    size: int

    def read(self, addr: int) -> int: ...
    def write(self, addr: int, value: int) -> None: ...
    def await_consistent(self) -> None: ...


def _check(mem: Memory, addr: int, value: int | None = None) -> None:
    if not 0 <= addr < mem.size:
        raise IndexError(f"address {addr} out of range 0..{mem.size - 1}")
    if value is not None and not 0 <= value <= 255:
        raise ValueError(f"value {value} is not a byte (0..255)")


class FakeMemory:
    """Plain in-process memory, for the emulator and unit tests."""

    def __init__(self, size: int = 256):
        self.size = size
        self.cells = bytearray(size)

    def read(self, addr: int) -> int:
        _check(self, addr)
        return self.cells[addr]

    def write(self, addr: int, value: int) -> None:
        _check(self, addr, value)
        self.cells[addr] = value

    def await_consistent(self) -> None:
        pass


class ChessMemory:
    """Byte memory stored in chess games. Address a -> sector a // 48, offset a % 48."""

    def __init__(self, drive: Drive, sync: bool = True):
        self.drive = drive
        self.sync = sync
        self.size = drive.num_sectors * MAX_PAYLOAD
        self._buffer: dict[int, bytearray] = {}   # sector -> written but not yet confirmed

    def _sector_bytes(self, sector: int) -> bytearray:
        if sector in self._buffer:
            return self._buffer[sector]
        try:
            data = bytearray(self.drive.read(sector).payload)
        except CorruptSector:
            data = bytearray()
        return data.ljust(MAX_PAYLOAD, b"\0")

    def read(self, addr: int) -> int:
        _check(self, addr)
        return self._sector_bytes(addr // MAX_PAYLOAD)[addr % MAX_PAYLOAD]

    def write(self, addr: int, value: int) -> None:
        _check(self, addr, value)
        sector, offset = divmod(addr, MAX_PAYLOAD)
        data = self._sector_bytes(sector)
        data[offset] = value
        self.drive.write(sector, bytes(data), wait=self.sync)
        if self.sync:
            self._buffer.pop(sector, None)
        else:
            self._buffer[sector] = data

    def await_consistent(self) -> None:
        for sector in list(self._buffer):
            self.drive.await_consistent(sector, self.drive.seq[sector])
            del self._buffer[sector]

    def load(self, data: bytes, base: int = 0) -> None:
        """Bulk-load bytes (one write per touched sector, not per byte)."""
        if not data:
            return
        end = base + len(data)  # exclusive
        _check(self, base)
        _check(self, end - 1)
        for sector in range(base // MAX_PAYLOAD, (end - 1) // MAX_PAYLOAD + 1):
            buf = self._sector_bytes(sector)
            lo = max(base, sector * MAX_PAYLOAD)
            hi = min(end, (sector + 1) * MAX_PAYLOAD)
            buf[lo % MAX_PAYLOAD:lo % MAX_PAYLOAD + (hi - lo)] = data[lo - base:hi - base]
            self.drive.write(sector, bytes(buf), wait=self.sync)
            if self.sync:
                self._buffer.pop(sector, None)
            else:
                self._buffer[sector] = buf

    @property
    def stale_reads(self) -> int:
        return self.drive.stale_reads


def open_memory(backend: str = "lichess", sectors: int = 4, sync: bool = True,
                state_file: str | Path = ".chessdisk.json", log=print) -> Memory:
    """Get a Memory for the CPU.

    backend="fake"         FakeMemory (instant, no chess)
    backend="chess-local"  ChessMemory over in-process sectors (real encoding, no network)
    backend="lichess-fake" ChessMemory over a fake, lagging Lichess
    backend="lichess"      ChessMemory over the real study in .chessdisk.json (needs LICHESS_TOKEN)
    """
    from .lichess import FakeLichessClient, LichessClient

    if backend == "fake":
        return FakeMemory(sectors * MAX_PAYLOAD)
    if backend == "chess-local":
        return ChessMemory(Drive(MemoryStore(sectors), log=log), sync=sync)
    if backend == "lichess-fake":
        store = LichessStudyStore.format(FakeLichessClient(stale_reads=1), num_sectors=sectors)
        return ChessMemory(Drive(store, backoff=0.01, log=log), sync=sync)
    if backend == "lichess":
        token = os.environ.get("LICHESS_TOKEN")
        if not token:
            raise RuntimeError("LICHESS_TOKEN is not set")
        study_id = json.loads(Path(state_file).read_text())["study_id"]
        return ChessMemory(Drive(LichessStudyStore(LichessClient(token), study_id), log=log), sync=sync)
    raise ValueError(f"unknown backend {backend!r}")
