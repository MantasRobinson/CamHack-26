"""OOS-8: instruction set, assembler and reference emulator for the Out-of-Sync Computer."""

from .asm import AsmError, assemble, disassemble
from .isa import IllegalInstruction, Instruction, Op, OpClass, alu, op_class
from .reference import State, run, step
