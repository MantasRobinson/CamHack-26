"""Reference emulator: the executable spec of OOS-8.

Runs a program in plain Python (the ALU is computed locally), so it is only
for tests and for checking what the real, app-based computer should output.
It works with any Memory (chessdisk.FakeMemory, ChessMemory, ...).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from .isa import (ADDRESS_OPS, INSTRUCTION_SIZE, Instruction, Op, OpClass, alu,
                  op_class)


class NeedInput(Exception):
    """IN executed with no input available."""


@dataclass
class State:
    a: int = 0
    pc: int = 0
    z: bool = False
    c: bool = False
    halted: bool = False
    steps: int = 0
    outputs: list[int] = field(default_factory=list)


def step(state: State, mem, inputs: list[int]) -> Instruction:
    """Execute one instruction (fetch, decode, execute)."""
    ins = Instruction.decode(mem.read(state.pc), mem.read((state.pc + 1) & 0xFF))
    next_pc = (state.pc + INSTRUCTION_SIZE) & 0xFF
    op, x = ins.op, ins.operand
    cls = op_class(op)

    if op == Op.HALT:
        state.halted = True
        next_pc = state.pc
    elif op == Op.LOAD:
        state.a = mem.read(x)
    elif op == Op.LOADI:
        state.a = x
    elif op == Op.STORE:
        mem.write(x, state.a)
    elif cls == OpClass.ALU:
        b = mem.read(x) if op in ADDRESS_OPS else x
        state.a, state.z, state.c = alu(op, state.a, b)
    elif op == Op.JMP or (op == Op.JZ and state.z) or (op == Op.JNZ and not state.z) \
            or (op == Op.JC and state.c):
        next_pc = x
    elif op == Op.IN:
        if not inputs:
            raise NeedInput()
        state.a = inputs.pop(0)
    elif op == Op.OUT:
        state.outputs.append(state.a)
    # NOP and untaken jumps fall through.

    state.pc = next_pc
    state.steps += 1
    return ins


def run(mem, inputs: Iterable[int] = (), max_steps: int = 10_000,
        state: State | None = None) -> State:
    state = state or State()
    queue = list(inputs)
    while not state.halted:
        if state.steps >= max_steps:
            raise RuntimeError(f"no HALT after {max_steps} steps")
        step(state, mem, queue)
    return state
