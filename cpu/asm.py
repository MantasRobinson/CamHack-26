"""Assembler and disassembler for OOS-8.

Syntax (one statement per line, ';' starts a comment):
    loop:              a label (the address of the next instruction or byte)
    SUB one            an instruction; operands are numbers (5, 0x1F) or labels
    .org 0x40          continue assembling at this address
    .byte 5, 1, 0xFF   raw data bytes
"""

from __future__ import annotations

import re

from .isa import MEMORY_SIZE, NO_OPERAND_OPS, Instruction, Op

_LABEL = re.compile(r"^([A-Za-z_]\w*):\s*(.*)$")


class AsmError(Exception):
    pass


def _number(tok: str, labels: dict[str, int] | None, line: int) -> int:
    try:
        return int(tok, 0)
    except ValueError:
        pass
    if labels is None:
        return 0  # first pass: labels not known yet
    if tok not in labels:
        raise AsmError(f"line {line}: unknown label {tok!r}")
    return labels[tok]


def _passes(source: str, labels: dict[str, int] | None, found: dict[str, int]):
    """Yield (line, address, bytes) for every statement; record labels in `found`."""
    addr = 0
    for line_no, raw in enumerate(source.splitlines(), 1):
        text = raw.split(";", 1)[0].strip()
        while (m := _LABEL.match(text)):
            name, text = m.group(1), m.group(2).strip()
            if name in found:
                raise AsmError(f"line {line_no}: label {name!r} defined twice")
            found[name] = addr
        if not text:
            continue
        head, _, rest = text.partition(" ")
        args = [a.strip() for a in rest.split(",") if a.strip()]
        if head.lower() == ".org":
            addr = _number(args[0], {}, line_no)
            continue
        if head.lower() == ".byte":
            data = bytes(_number(a, labels, line_no) & 0xFF for a in args)
            yield line_no, addr, data
            addr += len(data)
            continue
        try:
            op = Op[head.upper()]
        except KeyError:
            raise AsmError(f"line {line_no}: unknown instruction {head!r}") from None
        if op in NO_OPERAND_OPS:
            if args:
                raise AsmError(f"line {line_no}: {op.name} takes no operand")
            operand = 0
        else:
            if len(args) != 1:
                raise AsmError(f"line {line_no}: {op.name} needs one operand")
            operand = _number(args[0], labels, line_no)
            if not 0 <= operand <= 255:
                raise AsmError(f"line {line_no}: operand {operand} is not a byte")
        yield line_no, addr, Instruction(op, operand).encode()
        addr += 2


def assemble(source: str) -> bytes:
    """Assemble to a memory image (from address 0 up to the last byte used)."""
    labels: dict[str, int] = {}
    list(_passes(source, None, labels))  # pass 1: find label addresses
    image = bytearray(MEMORY_SIZE)
    used = [False] * MEMORY_SIZE
    top = 0
    for line_no, addr, data in _passes(source, labels, {}):
        for k, b in enumerate(data):
            a = addr + k
            if a >= MEMORY_SIZE:
                raise AsmError(f"line {line_no}: address {a} is past the end of memory")
            if used[a]:
                raise AsmError(f"line {line_no}: address {a} is used twice")
            used[a] = True
            image[a] = b
        top = max(top, addr + len(data))
    return bytes(image[:top])


def disassemble(image: bytes, start: int = 0, end: int | None = None) -> list[str]:
    end = len(image) if end is None else end
    out = []
    for addr in range(start, end - 1, 2):
        try:
            text = str(Instruction.decode(image[addr], image[addr + 1]))
        except Exception:
            text = f".byte {image[addr]}, {image[addr + 1]}"
        out.append(f"{addr:3d}: {text}")
    return out
