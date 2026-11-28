"""Compile a chat Expression into an OOS-8 program.

This is translation, not calculation: "7+2-4" becomes the instructions
LOADI 7 / ADDI 2 / SUBI 4 / OUT / HALT, and the CPU (via the Sheets ALU)
works out the 5.

Two styles:
  "immediate" (default)  numbers live inside the instructions   -> 10 bytes for 7+2-4
  "memory"               numbers stored as data after the code, -> 13 bytes; every term
                         read with LOAD/ADD/SUB                     is a Lichess read
"""

from __future__ import annotations

from dataclasses import dataclass

from cpu import assemble

from .parser import Expression


@dataclass(frozen=True)
class Job:
    id: int
    author: str
    text: str            # what the viewer typed
    expression: Expression
    asm: str
    image: bytes         # load at address 0, then run from PC = 0

    def expected(self) -> list[int]:
        """What a correct CPU outputs. Uses the reference emulator: for checking only."""
        from chessdisk import FakeMemory
        from cpu import run
        mem = FakeMemory(256)
        for addr, b in enumerate(self.image):
            mem.write(addr, b)
        return run(mem).outputs


def to_asm(expr: Expression, style: str = "immediate", title: str = "") -> str:
    lines = [f"; {title}"] if title else []
    (_, first), *rest = expr.terms
    op = {"+": "ADD", "-": "SUB"}
    if style == "immediate":
        lines.append(f"        LOADI {first}")
        lines += [f"        {op[s]}I {n}" for s, n in rest]
        lines += ["        OUT", "        HALT"]
    elif style == "memory":
        lines.append("        LOAD t0")
        lines += [f"        {op[s]} t{k}" for k, (s, _) in enumerate(rest, 1)]
        lines += ["        OUT", "        HALT"]
        lines += [f"t{k}:     .byte {n}" for k, (_, n) in enumerate(expr.terms)]
    else:
        raise ValueError(f"unknown style {style!r}")
    return "\n".join(lines) + "\n"


def compile_job(expr: Expression, job_id: int, author: str, text: str,
                style: str = "immediate") -> Job:
    asm = to_asm(expr, style, title=f"job #{job_id} from {author}: {expr}")
    return Job(job_id, author, text, expr, asm, assemble(asm))
