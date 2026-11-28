"""Micro-op grammar (run time) and the Decoder ROM build from microcode.yaml (build time only)."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from pathlib import Path

from . import isa

COMPONENT_DIR = Path(__file__).resolve().parents[2]
MICROCODE_YAML = COMPONENT_DIR / "microcode.yaml"
COLUMN_KEYS = ("Z0N0", "Z1N0", "Z0N1", "Z1N1")  # index = column number

_MEM_SRC = ("RD", "RS", "ADDR", "@A")
_MEM_DST = ("RD", "ADDR", "@A")


class MicrocodeError(ValueError):
    """A cell's text is not a valid micro-op program (DECODE_FAILED)."""


@dataclass(frozen=True)
class MicroOp:
    op: str
    args: tuple[str, ...]
    guard: str | None  # "?MODE=0x00" -> "0x00"
    text: str


def _check(op: str, args: tuple[str, ...]) -> bool:
    match op, args:
        case "MEM_READ", (latch, src):
            return latch in isa.LATCHES and src in _MEM_SRC
        case "MEM_WRITE", (dst, latch):
            return dst in _MEM_DST and latch in isa.LATCHES
        case "LOAD_IMM", (latch,):
            return latch in isa.LATCHES
        case "ALU", (alu_op, a, b, "->", y):
            return alu_op in isa.ALU_OPS and {a, b, y} <= set(isa.LATCHES)
        case "FLAGS_WRITE" | "PC_INC" | "HALT", ():
            return True
        case "DEV_READ", (dev, "->", latch):
            return dev in ("input", "disk") and latch in isa.LATCHES
        case "DEV_WRITE", (dev, latch):
            return dev in ("output", "disk") and latch in isa.LATCHES
        case "PC_LOAD", ("ADDR",):
            return True
    return False


def parse_line(line: str) -> MicroOp:
    tokens = line.split()
    guard = None
    if tokens and tokens[0].startswith("?MODE="):
        guard = isa.canonical(tokens[0][len("?MODE=") :])
        if guard is None:
            raise MicrocodeError(f"bad guard in {line!r}")
        tokens = tokens[1:]
    if not tokens:
        raise MicrocodeError(f"empty micro-op {line!r}")
    op, args = tokens[0], tuple(tokens[1:])
    if not _check(op, args):
        raise MicrocodeError(f"unknown micro-op {line!r}")
    return MicroOp(op, args, guard, " ".join(tokens) if guard is None else line.strip())


def description_lines(description: str | None) -> list[str]:
    """Event description -> micro-op lines. Tolerates the HTML the Calendar web UI writes."""
    text = html.unescape(
        re.sub(r"<br\s*/?>|</p>|</div>", "\n", description or "", flags=re.IGNORECASE)
    )
    text = re.sub(r"<[^>]+>", "", text)
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]


def parse_program(description: str | None) -> list[MicroOp]:
    lines = description_lines(description)
    if not lines:
        raise MicrocodeError("cell has no micro-ops")
    return [parse_line(ln) for ln in lines]


# ---- build time ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CellSpec:
    opcode: str
    col: int
    mnemonic: str
    title: str
    micro: tuple[str, ...]
    color: str


def build_cells(path: Path = MICROCODE_YAML) -> list[CellSpec]:
    """The 64 cells described by microcode.yaml (setup only; the CU never calls this)."""
    import yaml

    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    colors = doc["colors"]
    rows = {r["opcode"]: r for r in doc["rows"]}
    if tuple(rows) != isa.OPCODES:
        raise MicrocodeError("microcode.yaml must list opcodes 0x0..0xF in order")
    cells = []
    for opcode, row in rows.items():
        for col, key in enumerate(COLUMN_KEYS):
            over = (row.get("columns") or {}).get(key, {})
            micro = tuple(over.get("micro", row["micro"]))
            for line in micro:
                parse_line(line)
            cells.append(
                CellSpec(
                    opcode=opcode,
                    col=col,
                    mnemonic=row["mnemonic"],
                    title=over.get("title", row["title"]),
                    micro=micro,
                    color=colors[row["unit"]],
                )
            )
    return cells
