"""Offline OoS-8 ISA v1 assembler: programs/<name>.asm -> programs/<name>.json.

Offline tools may use arithmetic; the control unit never runs this at run time.

    python tools/assemble.py programs/fib.asm          # writes programs/fib.json
    python tools/assemble.py --all                     # every programs/*.asm

Syntax: `label: OP operands ; comment`, and `NAME = value` constants usable wherever a byte is.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

PROGRAMS = Path(__file__).resolve().parents[1] / "programs"

OPS = {
    "NOP": (0x0, ""), "LDI": (0x1, "r,b"), "LD": (0x2, "r,b"), "ST": (0x3, "r,b"),
    "LDP": (0x4, "r,r"), "STP": (0x5, "r,r"), "ADD": (0x6, "r,r"), "SUB": (0x7, "r,r"),
    "CMP": (0x8, "r,r"), "JMP": (0x9, "b"), "JZ": (0xA, "b"), "JN": (0xB, "b"),
    "IN": (0xC, "r"), "OUT": (0xD, "r"), "DSK": (0xE, "r,b"), "HLT": (0xF, ""),
}  # fmt: skip


class AsmError(ValueError):
    pass


def _reg(tok: str, line_no: int) -> int:
    m = re.fullmatch(r"[Rr]([0-3])", tok)
    if not m:
        raise AsmError(f"line {line_no}: expected R0..R3, got {tok!r}")
    return int(m.group(1))


def _byte(tok: str, labels: dict[str, int], line_no: int) -> int:
    if tok in labels:
        return labels[tok]
    try:
        value = int(tok, 0)
    except ValueError as exc:
        raise AsmError(f"line {line_no}: bad number or unknown label {tok!r}") from exc
    if not 0 <= value <= 0xFF:
        raise AsmError(f"line {line_no}: {tok} out of range 0..255")
    return value


def assemble(source: str) -> list[list[str]]:
    lines = []
    labels: dict[str, int] = {}
    for line_no, raw in enumerate(source.splitlines(), 1):
        text = raw.split(";", 1)[0].strip()
        if m := re.fullmatch(r"([A-Za-z_]\w*)\s*=\s*(\S+)", text):  # constant: NAME = value
            if m.group(1) in labels or m.group(1).upper() in OPS:
                raise AsmError(f"line {line_no}: cannot define {m.group(1)!r}")
            labels[m.group(1)] = _byte(m.group(2), labels, line_no)
            continue
        while (m := re.match(r"([A-Za-z_]\w*):\s*(.*)", text)) and m.group(1).upper() not in OPS:
            if m.group(1) in labels:
                raise AsmError(f"line {line_no}: duplicate label {m.group(1)!r}")
            labels[m.group(1)] = len(lines)
            text = m.group(2).strip()
        if text:
            lines.append((line_no, text))
    words = []
    for line_no, text in lines:
        mnemonic, _, rest = text.partition(" ")
        mnemonic = mnemonic.upper()
        if mnemonic not in OPS:
            raise AsmError(f"line {line_no}: unknown mnemonic {mnemonic!r}")
        opcode, shape = OPS[mnemonic]
        args = [a.strip() for a in rest.split(",") if a.strip()]
        kinds = shape.split(",") if shape else []
        if len(args) != len(kinds):
            raise AsmError(f"line {line_no}: {mnemonic} takes {len(kinds)} operand(s)")
        r, b1 = 0, 0
        if kinds[:1] == ["r"]:
            r = _reg(args.pop(0), line_no)
            kinds = kinds[1:]
        if kinds == ["r"]:
            b1 = _reg(args[0], line_no)
        elif kinds == ["b"]:
            b1 = _byte(args[0], labels, line_no)
        words.append([f"0x{(opcode << 4) | r:02X}", f"0x{b1:02X}"])
    if len(words) > 256:
        raise AsmError("program longer than 256 instructions")
    return words


def assemble_file(path: Path) -> Path:
    words = assemble(path.read_text(encoding="utf-8"))
    out = path.with_suffix(".json")
    doc = {"name": path.stem, "source": path.name, "words": words}
    out.write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8", newline="\n")  # LF on every OS
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="*", type=Path)
    ap.add_argument("--all", action="store_true", help="assemble every programs/*.asm")
    args = ap.parse_args(argv)
    files = sorted(PROGRAMS.glob("*.asm")) if args.all else args.files
    if not files:
        ap.error("give .asm files or --all")
    for f in files:
        try:
            out = assemble_file(f)
        except AsmError as exc:
            print(f"{f}: {exc}", file=sys.stderr)
            return 1
        print(f"{f.name} -> {out.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
