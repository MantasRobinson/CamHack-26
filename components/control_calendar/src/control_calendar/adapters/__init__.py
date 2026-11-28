"""One adapter per subsystem. Live and mock versions share an interface; --mock picks per name."""

from __future__ import annotations

from dataclasses import dataclass, field

from ..mocks import MockVram
from .alu import AluAdapter
from .disk import LiveDisk
from .input import LiveInput
from .memory import LiveMemory
from .output import LiveOutput
from .vram import LiveVram

MOCKABLE = ("memory", "disk", "input", "output", "vram")
VRAM_URL = "http://127.0.0.1:8007"


@dataclass
class Subsystems:
    alu: object
    memory: object
    disk: object
    input: object
    output: object
    vram: object = field(default_factory=MockVram)

    def mocks(self) -> list[str]:
        return [n for n in ("alu", *MOCKABLE) if getattr(self, n).kind == "mock"]

    def health(self) -> dict[str, str]:
        return {n: getattr(self, n).health() for n in ("alu", *MOCKABLE)}


def build(urls: dict[str, str], mock: set[str], mock_latency_s: float = 0.0,
          alu_fast: bool = False) -> Subsystems:
    from ..mocks import MockDisk, MockInput, MockMemory, MockOutput

    unknown = mock - set(MOCKABLE)
    if unknown:
        raise ValueError(f"cannot mock {sorted(unknown)}; choose from {MOCKABLE}")
    return Subsystems(
        alu=AluAdapter(urls["alu"], fast=alu_fast),
        memory=MockMemory(mock_latency_s) if "memory" in mock else LiveMemory(urls["memory"]),
        disk=MockDisk() if "disk" in mock else LiveDisk(urls["disk"]),
        input=MockInput() if "input" in mock else LiveInput(urls["input"]),
        output=MockOutput() if "output" in mock else LiveOutput(urls["output"]),
        vram=MockVram() if "vram" in mock else LiveVram(urls.get("vram", VRAM_URL)),
    )
