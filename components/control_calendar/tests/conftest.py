"""Test fixtures: fake calendar, mock subsystems and a fake ALU.

The fake ALU computes in Python. It is a test oracle only (like alu_maps --fake), never used by
the control unit at run time.
"""

from __future__ import annotations

import threading
import time

import pytest
from control_calendar.adapters import Subsystems
from control_calendar.adapters.alu import AluResult
from control_calendar.calendar_rom import CalendarROM, FakeCalendar
from control_calendar.errors import CuError
from control_calendar.mocks import MockDisk, MockInput, MockMemory, MockOutput
from control_calendar.sequencer import Machine
from control_calendar.setup import setup_calendars


class FakeAlu:
    kind = "live"

    def __init__(self, latency_s: float = 0.0, exclusive: bool = False) -> None:
        self.latency_s = latency_s
        self.calls: list[tuple[str, str, str]] = []
        self._busy = threading.Lock()
        self.exclusive = exclusive

    def health(self) -> str:
        return "live"

    def op(self, op, a, b, sync_mode, cycle_id) -> AluResult:
        self.calls.append((op, a, b))
        if self.exclusive and not self._busy.acquire(blocking=False):
            raise CuError("ALU_ERROR", "BUSY")
        try:
            if self.latency_s:
                time.sleep(self.latency_s)
            x, y = int(a, 16), int(b, 16)
            if op == "ADD":
                total = x + y
                r = total % 256
                flags = {"Z": r == 0, "N": False, "C": total > 255}
            else:
                r = (x - y) % 256
                flags = {"Z": x == y, "N": x < y, "C": False}
            return AluResult(f"0x{r:02X}", flags, 0.0, "fake", True)
        finally:
            if self.exclusive:
                self._busy.release()


class Rig:
    def __init__(self, alu_latency_s=0.0, mem_latency_s=0.0, sync_mode="SYNC", clock="manual",
                 clock_edges="rising"):
        self.cal = FakeCalendar()
        self.ids = setup_calendars(self.cal, log=lambda *_: None)
        self.alu = FakeAlu(alu_latency_s)
        self.subs = Subsystems(
            alu=self.alu,
            memory=MockMemory(mem_latency_s),
            disk=MockDisk(),
            input=MockInput(),
            output=MockOutput(),
        )
        self.events: list[tuple[str, dict]] = []
        self.m = Machine(
            CalendarROM(self.cal, self.ids),
            self.subs,
            lambda k, d: self.events.append((k, d)),
            sync_mode=sync_mode,
            clock=clock,
            clock_edges=clock_edges,
            log=lambda *_: None,
        )

    def load(self, words) -> None:
        self.subs.memory.load_rom([list(w) for w in words])
        self.m.program = "test"
        self.m._reset()

    def step(self, n: int = 1) -> None:
        for _ in range(n):
            self.m.control("step")
            assert self.m.wait_idle(10)

    def reg(self, r: str) -> str:
        return self.m.get_state()["regs"][r]

    def ram(self, addr: str) -> str:
        return self.subs.memory.read(addr)

    def kinds(self, kind: str) -> list[dict]:
        return [d for k, d in self.events if k == kind]

    def run_to_halt(self, max_steps: int = 500) -> None:
        for _ in range(max_steps):
            if self.m.state in ("halted", "paused"):
                return
            self.step()


@pytest.fixture
def rig():
    return Rig()
