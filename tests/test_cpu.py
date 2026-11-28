from pathlib import Path

import pytest

from chessdisk import FakeMemory, open_memory
from cpu import AsmError, Instruction, Op, OpClass, alu, assemble, disassemble, op_class, run
from cpu.isa import IllegalInstruction

PROGRAMS = Path(__file__).parent.parent / "programs"


def load(image: bytes, mem=None):
    mem = mem or FakeMemory(256)
    for addr, b in enumerate(image):
        mem.write(addr, b)
    return mem


def test_encoding_round_trip_and_classes():
    for op in Op:
        ins = Instruction(op, 7)
        assert Instruction.decode(*ins.encode()) == ins
    assert op_class(Op.SUBI) == OpClass.ALU and op_class(Op.JZ) == OpClass.JUMP
    assert op_class(Op.OUT) == OpClass.IO and op_class(Op.STORE) == OpClass.MEMORY
    with pytest.raises(IllegalInstruction):
        Instruction.decode(0xEE, 0)


def test_alu_flags():
    assert alu(Op.ADD, 1, 1) == (2, False, False)
    assert alu(Op.ADD, 200, 100) == (44, False, True)   # wraps, carry
    assert alu(Op.SUB, 5, 5) == (0, True, False)
    assert alu(Op.SUB, 2, 5) == (253, False, True)      # borrow


def test_countdown():
    image = assemble((PROGRAMS / "countdown.asm").read_text())
    assert disassemble(image, 0, 14)[0] == "  0: LOAD 14"
    assert run(load(image)).outputs == [5, 4, 3, 2, 1, 0]


def test_input_program():
    image = assemble((PROGRAMS / "add_inputs.asm").read_text())
    assert run(load(image), inputs=[7, 35]).outputs == [42]


def test_immediates_and_branches():
    src = """
        LOADI 3
    l:  SUBI 1
        JNZ l
        ADDI 250
        ADDI 10      ; 260 -> 4, carry
        JC yes
        HALT
    yes: OUT
        HALT
    """
    assert run(load(assemble(src))).outputs == [4]


def test_runs_on_chess_memory():
    image = assemble((PROGRAMS / "countdown.asm").read_text())
    mem = open_memory("chess-local", sectors=1, log=lambda *_: None)
    mem.load(image)
    assert run(mem).outputs == [5, 4, 3, 2, 1, 0]


@pytest.mark.parametrize("src, msg", [
    ("FOO 1", "unknown instruction"),
    ("LOAD", "needs one operand"),
    ("OUT 3", "takes no operand"),
    ("JMP nowhere", "unknown label"),
    ("LOADI 300", "not a byte"),
    ("a: NOP\na: NOP", "defined twice"),
    (".org 10\nNOP\n.org 10\nNOP", "used twice"),
])
def test_assembler_errors(src, msg):
    with pytest.raises(AsmError, match=msg):
        assemble(src)
