# OOS-8 instruction set (v0.1)

The Out-of-Sync Computer is an 8-bit accumulator machine.

- **Registers:** `A` (accumulator), `PC` (program counter), and the flags `Z` (zero) and `C` (carry/borrow).
- **Memory:** program and data share one address space (von Neumann), stored in Spotify playlists by `memory_spotify`: 0x00–0x2F (bank 0, 48 bytes), plus optional bank 1 at 0x30–0x5F. The registers `A`, `PC` and `FLAGS` are proposed at 0x2D–0x2F (see [architecture.md](architecture.md) §1).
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
| `0x10` | `ADD x` | A = A + M[x] | Z, C | Maps ALU |
| `0x11` | `ADDI x` | A = A + x | Z, C | Maps ALU |
| `0x12` | `SUB x` | A = A − M[x] | Z, C = borrow | Maps ALU |
| `0x13` | `SUBI x` | A = A − x | Z, C = borrow | Maps ALU |
| `0x20` | `JMP x` | PC = x | – | control unit |
| `0x21` | `JZ x` | if Z: PC = x | – | control unit |
| `0x22` | `JNZ x` | if not Z: PC = x | – | control unit |
| `0x23` | `JC x` | if C: PC = x | – | control unit |
| `0x30` | `IN` | A = next input byte (waits) | – | Twitch chat (`TWITCH_IN`) |
| `0x31` | `OUT` | send A to output | – | Strava |

- **Flags:** only ALU instructions change `Z` and `C`. `LOAD` and `IN` leave them unchanged, so to test a loaded value, use `SUBI 0` first.
- **Routing:** the opcode's high nibble is its class: `0x0_` memory, `0x1_` ALU, `0x2_` jump, `0x3_` I/O. The control unit can send an instruction to the right app by looking only at that nibble.
- **Bad opcodes:** an unknown opcode is an **illegal instruction** fault.
- **ALU semantics:** these are defined by `cpu.isa.alu()`, and the Maps ALU must match them:
  - `ADD`: `C = 1` if the true sum is > 255.
  - `SUB`: `C = 1` if the true difference is < 0.
  - `Z = 1` if the 8-bit result is 0.

## Microcode outline
Every instruction starts with fetch, `IR = M[PC], M[PC+1]`, and then:

- **`ALU x`:**
  1. Send `A` and the operand (`M[x]`, or `x` for immediates) to the Maps ALU (`POST /alu`).
  2. In SYNC, the ALU confirms the result with two browser windows before replying.
  3. Copy back `A` and `Z`. For `ADD`, copy `C` as well. For `SUB`, store the ALU's `N` (A < B) as `C`, the borrow.
  4. `PC += 2`.
- **`LOAD` / `STORE`:**
  1. Copy between `A` and Spotify memory.
  2. In SYNC, wait until the playlist's `snapshot_id` advances (the memory barrier).
  3. `PC += 2`.
- **Jumps:** the control unit picks `x` or `PC + 2` based on a flag. This is a choice between two values, not arithmetic.
- **`IN`:** `READ` from `TWITCH_IN`. In SYNC this waits for a fresh byte from `!in N`, then copies it into `A`.
- **`OUT`:** copy `A` to `STRAVA_GPU`.

The PC increment `PC += 2` is arithmetic, so it goes through the Maps ALU (`ADD PC, 2`), or through a committed `NEXT_PC` lookup table as the faster fallback.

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
