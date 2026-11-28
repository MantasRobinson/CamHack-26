"""OOS-8: the Out-of-Sync Computer's instruction set (v0.1).

8-bit accumulator machine, 256-byte address space.
Every instruction is exactly 2 bytes: [opcode][operand]. The operand is
ignored (write 0) for instructions that don't use one, so PC always moves by 2.

Registers: A (accumulator), PC (program counter), flags Z (zero) and C (carry).
Z and C are set only by ALU instructions; LOAD and IN leave them alone.

The opcode's high nibble is its class, so the control unit can route an
instruction without decoding all of it:
    0x0_ memory    0x1_ ALU (goes to Sheets)    0x2_ jumps    0x3_ I/O
See docs/isa.md for the full table.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum


class Op(IntEnum):
    HALT = 0x00   # stop
    LOAD = 0x01   # A = M[x]
    LOADI = 0x02  # A = x
    STORE = 0x03  # M[x] = A
    NOP = 0x0F    # do nothing

    ADD = 0x10    # A = A + M[x]   (Z, C)
    ADDI = 0x11   # A = A + x      (Z, C)
    SUB = 0x12    # A = A - M[x]   (Z, C = borrow)
    SUBI = 0x13   # A = A - x      (Z, C = borrow)

    JMP = 0x20    # PC = x
    JZ = 0x21     # if Z: PC = x
    JNZ = 0x22    # if not Z: PC = x
    JC = 0x23     # if C: PC = x

    IN = 0x30     # A = next input byte (waits until one is available)
    OUT = 0x31    # send A to the output device


class OpClass(IntEnum):
    MEMORY = 0x0
    ALU = 0x1
    JUMP = 0x2
    IO = 0x3


# Which instructions take an operand, and what kind it is.
ADDRESS_OPS = {Op.LOAD, Op.STORE, Op.ADD, Op.SUB}
IMMEDIATE_OPS = {Op.LOADI, Op.ADDI, Op.SUBI}
JUMP_OPS = {Op.JMP, Op.JZ, Op.JNZ, Op.JC}
NO_OPERAND_OPS = {Op.HALT, Op.NOP, Op.IN, Op.OUT}

INSTRUCTION_SIZE = 2
MEMORY_SIZE = 256


def op_class(op: Op) -> OpClass:
    return OpClass(op >> 4)


@dataclass(frozen=True)
class Instruction:
    op: Op
    operand: int = 0

    def __post_init__(self):
        if not 0 <= self.operand <= 255:
            raise ValueError(f"operand {self.operand} is not a byte")

    def encode(self) -> bytes:
        return bytes([self.op, self.operand])

    @classmethod
    def decode(cls, opcode: int, operand: int) -> "Instruction":
        try:
            op = Op(opcode)
        except ValueError:
            raise IllegalInstruction(opcode) from None
        return cls(op, operand)

    def __str__(self) -> str:
        return self.op.name if self.op in NO_OPERAND_OPS else f"{self.op.name} {self.operand}"


class IllegalInstruction(Exception):
    def __init__(self, opcode: int):
        super().__init__(f"illegal opcode 0x{opcode:02X}")
        self.opcode = opcode


def alu(op: Op, a: int, b: int) -> tuple[int, bool, bool]:
    """Reference ALU semantics: returns (result, Z, C).

    This is the specification the Sheets ALU must match. The real computer must
    never call this; it exists for tests and the reference emulator.
    """
    if op in (Op.ADD, Op.ADDI):
        raw = a + b
        carry = raw > 255
    elif op in (Op.SUB, Op.SUBI):
        raw = a - b
        carry = raw < 0  # borrow
    else:
        raise ValueError(f"{op.name} is not an ALU op")
    result = raw & 0xFF
    return result, result == 0, carry
