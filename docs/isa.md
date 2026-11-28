# OOS-8 instruction set (v0.1)

The Out-of-Sync Computer is an 8-bit accumulator machine.

- **Registers:** `A` (accumulator), `PC` (program counter), and the flags `Z` (zero) and `C` (carry/borrow).
- **Memory:** 256 bytes, holding both the program and the data. Address `a` lives on the Lichess drive (sector `a // 48`, offset `a % 48`).
- **Instructions:** always **2 bytes**, `[opcode][operand]`. After a non-jump instruction, `PC` always moves by 2. Instructions with no operand store 0 in the operand byte.
- **Arithmetic:** all values are bytes and wrap mod 256.

## Instructions

| Opcode | Mnemonic | Effect | Flags | Who does the work |
|---|---|---|---|---|
| `0x00` | `HALT` | stop | – | control unit |
| `0x01` | `LOAD x` | A = M[x] | – | Lichess read |
| `0x02` | `LOADI x` | A = x | – | control unit (copy) |
| `0x03` | `STORE x` | M[x] = A | – | Lichess write |
| `0x0F` | `NOP` | nothing | – | – |
| `0x10` | `ADD x` | A = A + M[x] | Z, C | Sheets ALU |
| `0x11` | `ADDI x` | A = A + x | Z, C | Sheets ALU |
| `0x12` | `SUB x` | A = A − M[x] | Z, C = borrow | Sheets ALU |
| `0x13` | `SUBI x` | A = A − x | Z, C = borrow | Sheets ALU |
| `0x20` | `JMP x` | PC = x | – | control unit |
| `0x21` | `JZ x` | if Z: PC = x | – | control unit |
| `0x22` | `JNZ x` | if not Z: PC = x | – | control unit |
| `0x23` | `JC x` | if C: PC = x | – | control unit |
| `0x30` | `IN` | A = next input byte (waits) | – | YouTube chat queue |
| `0x31` | `OUT` | send A to output | – | Strava |

- **Flags:** only ALU instructions change `Z` and `C`. `LOAD` and `IN` leave them unchanged, so to test a loaded value, use `SUBI 0` first.
- **Routing:** the opcode's high nibble is its class: `0x0_` memory, `0x1_` ALU, `0x2_` jump, `0x3_` I/O. The control unit can send an instruction to the right app by looking only at that nibble.
- **Bad opcodes:** an unknown opcode is an **illegal instruction** fault.
- **ALU semantics:** these are defined by `cpu.isa.alu()`, and the Sheets ALU must match them:
  - `ADD`: `C = 1` if the true sum is > 255.
  - `SUB`: `C = 1` if the true difference is < 0.
  - `Z = 1` if the 8-bit result is 0.

## Microcode outline
Every instruction starts with fetch, `IR = M[PC], M[PC+1]`, and then:

- **`ALU x`:**
  1. Send `A` and the operand (`M[x]`, or `x` for immediates) to Sheets, along with the operation and a nonce.
  2. Wait until Sheets echoes the nonce.
  3. Copy back `A`, `Z` and `C`.
  4. `PC += 2`.
- **`LOAD` / `STORE`:**
  1. Copy between `A` and the Lichess drive.
  2. Wait for the read-back sequence number (the memory barrier).
  3. `PC += 2`.
- **Jumps:** the control unit picks `x` or `PC + 2` based on a flag. This is a choice between two values, not arithmetic.
- **`IN`:** wait until the input queue's ready flag is set, then copy a byte into `A`.
- **`OUT`:** copy `A` to the output device.

The PC increment `PC += 2` is arithmetic, so in the full design it also goes through the ALU, or through the YouTube playlist position.

## Assembler syntax
```
label:  OP operand     ; comment; the operand is 5, 0x1F, or a label
        .org 0x40      ; continue at this address
data:   .byte 5, 1     ; raw bytes
```

## Tools
```python
from cpu import assemble, disassemble, run
image = assemble(open("programs/countdown.asm").read())
mem.load(image)                       # any chessdisk Memory, including the real Lichess drive
run(mem).outputs                      # reference emulator → [5, 4, 3, 2, 1, 0]
```

`cpu/reference.py` calculates results in Python. It is the **specification and test oracle**, not the real computer.

## Example programs
- `programs/countdown.asm`: 16 bytes, which fit in one Lichess sector.
- `programs/add_inputs.asm`: reads two numbers from the input and outputs their sum.
