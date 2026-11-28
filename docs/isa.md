# OoS-8 ISA v1 (canonical)

This is the single source of truth for the instruction set. The control unit
([interfaces/control_unit.md](interfaces/control_unit.md)) decodes it through a microcode grid in
Google Calendar; the arithmetic is done by the Google Maps ALU ([interfaces/alu.md](interfaces/alu.md)).

## Words and instructions

- Words are 8-bit unsigned. On the bus they are hex strings `"0x00"`..`"0xFF"`.
- Instructions are 16 bits (2 bytes):
  - Byte 0 = `[opcode:4][r:4]`. `r` is a register 0..3; 4..F is invalid (`BAD_REGISTER`).
  - Byte 1 = `imm8`, `addr8`, a second register (`0x00`..`0x03`) or a mode, depending on the opcode.
- Fields are split by fixed tables on the hex string (`"0x61"` → opcode `6`, register `R1`), never by
  shifts or masks.

## Registers and memory map

| Address | Name | Notes |
|---------|------|-------|
| 0x00..0x03 | R0..R3 | general registers, stored in RAM |
| 0x04 | PC | counts **instructions**; ROM holds instruction k at tracks 4k..4k+3 (the memory component resolves that) |
| 0x05 | SP | reserved; no stack ops in v1 |
| 0x06 | FLAGS | bit0 Z, bit1 N, bit2 C, bit3 IRQ |
| 0x07 | scratch | |
| 0x08..0x1F | RAM | general data |
| 0x20 | input latch | MMIO, read |
| 0x21 | output port | MMIO, write |
| 0x22 | disk sector | MMIO, read/write |
| 0x23 | disk data | MMIO, read/write (the byte at the current sector) |
| 0x30..0xFF | VRAM | MMIO, read/write: the GPU's tile map (mirrored to Google Sheets), 16 × 13 tiles; high nibble 3..F = row 0..12, low nibble = column ([interfaces/gpu_sheets.md](interfaces/gpu_sheets.md)) |

Program (ROM) and data (RAM) are separate (Harvard): instructions are fetched by PC from the ROM
playlist, data lives in the RAM playlist. Any other address (0x24..0x7F) is `BAD_ADDRESS`.

## Instructions

| op | mnemonic | byte0 low | byte1 | effect | flags |
|----|----------|-----------|-------|--------|-------|
| 0 | `NOP` | - | - | nothing | - |
| 1 | `LDI Rd, imm` | Rd | imm | Rd ← imm | - |
| 2 | `LD Rd, addr` | Rd | addr | Rd ← M[addr] (device if 0x20..0x23 or 0x30..0xFF) | - |
| 3 | `ST Rs, addr` | Rs | addr | M[addr] ← Rs (device if 0x20..0x23 or 0x30..0xFF) | - |
| 4 | `LDP Rd, Rs` | Rd | Rs | Rd ← M[Rs] | - |
| 5 | `STP Rd, Rs` | Rd | Rs | M[Rd] ← Rs | - |
| 6 | `ADD Rd, Rs` | Rd | Rs | Rd ← Rd + Rs (Maps ALU) | Z, C; N=0 |
| 7 | `SUB Rd, Rs` | Rd | Rs | Rd ← Rd − Rs, two's complement | Z, N (N=1 when Rd < Rs: the borrow); C=0 |
| 8 | `CMP Rd, Rs` | Rd | Rs | as SUB but Rd unchanged | Z, N; C=0 |
| 9 | `JMP addr` | - | addr | PC ← addr | - |
| A | `JZ addr` | - | addr | if Z then PC ← addr else PC ← PC+1 | - |
| B | `JN addr` | - | addr | if N then PC ← addr else PC ← PC+1 | - |
| C | `IN Rd` | Rd | - | Rd ← input latch; clears IRQ | IRQ=0 |
| D | `OUT Rs` | Rs | - | output port ← Rs | - |
| E | `DSK Rd, mode` | Rd | mode | 0x00: Rd ← disk data at current sector; 0x01: disk data ← Rd | - |
| F | `HLT` | - | - | stop | - |

- Unused fields are 0. A jump target `addr` is an instruction index (PC value).
- Every non-jump instruction ends with PC ← PC+1, performed by the **Calendar PC incrementer**
  (below) and written to 0x04. The Maps ALU handles data arithmetic only (ADD, SUB, CMP).
- Flags not listed are unchanged.
- **N is the borrow / less-than flag; C is the ADD carry only.**
- **IRQ** mirrors the input device's latch status ("a byte is waiting") whenever the CU writes FLAGS
  (after ADD, SUB, CMP and IN). IN reads the latch, which clears it, so IRQ=0 afterwards.

## Microcode

Each instruction is a short micro-op program stored in one Calendar cell (opcode row × (Z, N)
column). The control unit executes the lines in order; it holds per-instruction latches `A`, `B`,
`Y` (values) and `F` (flags), all cleared at the start of every instruction. Operand fields:
`RD` (register in byte 0), `RS` (register in byte 1), `IMM`, `ADDR`, `MODE` (byte 1).

| micro-op | meaning |
|----------|---------|
| `MEM_READ <latch> <RD\|RS\|ADDR\|@A>` | latch ← M[src]; registers map to RAM 0x00..0x03; `@A` = address in latch A |
| `MEM_WRITE <RD\|ADDR\|@A> <latch>` | M[dst] ← latch |
| `LOAD_IMM <latch>` | latch ← byte 1 |
| `ALU <ADD\|SUB\|CMP> <latch> <latch> -> <latch>` | Maps ALU; sets F from the ALU's Z, N, C |
| `FLAGS_WRITE` | FLAGS ← F laid over the FLAGS byte read at fetch, IRQ from the input device; 16-entry table |
| `DEV_READ <input\|disk> -> <latch>` | read a device |
| `DEV_WRITE <output\|disk> <latch>` | write a device |
| `PC_INC` | Calendar PC incrementer: next occurrence of the recurring "PC" event → 0x04; `PC_OVERFLOW` after 0xFF |
| `PC_LOAD ADDR` | 0x04 ← byte 1 |
| `HALT` | stop |

- A line may start with a guard `?MODE=0x00`: it runs only when byte 1 is exactly that string
  (used by DSK; any other mode is `BAD_MODE`).
- `MEM_READ`/`MEM_WRITE` on 0x20..0x23 and 0x30..0xFF are routed to the devices by the memory-map
  table. A VRAM write is the GPU's `TILE` command (plus `FLIP` when the GPU is double buffered); a
  VRAM read comes back from the GPU's tile memory (SYNC) or the Sheet's `tiles` tab (ASYNC). `LDP`/`STP` reach it like any other address.
- JZ and JN have no flag test in code: the Z1 (or N1) column's cell says `PC_LOAD ADDR`, the other
  columns say `PC_INC`. The flags only choose which calendar day is read.
## PC incrementer (Google Calendar)

- Calendar "OoS-8 PC" holds one recurring event, title "PC": `FREQ=DAILY;COUNT=256` from
  2001-02-01 09:00 UTC, 1 hour long. Occurrence k represents PC value k.
- `components/control_calendar/pc_table.json` (generated once, committed) maps PC hex ↔ occurrence
  date: 0x00 = 2001-02-01, 0x06 = 2001-02-07, 0xFF = 2001-10-14.
- `PC_INC` looks up PC's date, calls `events.instances` with `timeMin` just after that occurrence
  ends and `maxResults=1`, and maps the returned occurrence's date back to a PC value. Google's
  recurrence engine does the +1; there is no date arithmetic at run time. No occurrence after
  0xFF is `PC_OVERFLOW`.
- Why Calendar and not the ALU: real CPUs advance the program counter with a dedicated incrementer inside the control unit rather than the ALU. In OoS-8 that incrementer is Google Calendar's recurrence engine. It also removes about 5 s of Maps latency from every instruction.

## Build source

- The build source is `components/control_calendar/microcode.yaml`; at run time the CU reads only
  the Calendar.

## Assembler syntax

```
label:  OP operands     ; comment. Registers R0..R3; numbers 5 or 0x1F; jump targets may be labels
        LDI R0, 0x00
        ADD R1, R0
        JZ  done
done:   HLT
```

`components/control_calendar/tools/assemble.py` assembles offline to `programs/<name>.json`.

## Changes from the previous draft (v0.1)

- **Machine model**: accumulator `A` → four registers R0..R3 in RAM 0x00..0x03.
- **Encoding**: byte 0 was an 8-bit opcode with a class high nibble; now `[opcode:4][r:4]`, with
  16 opcodes `0x0`..`0xF`. All opcode numbers changed (e.g. HALT `0x00` → `HLT` `0xF`).
- **PC**: was a byte address advancing by 2, at 0x2E; now an instruction index advancing by 1, at
  0x04. Register/flag addresses moved from 0x2D..0x2F to 0x04..0x06.
- **Memory**: unified von Neumann (program and data in one playlist) → separate ROM and 32-byte RAM;
  `.byte` data after code is gone.
- **Flags**: SUB's borrow was stored in `C`; it is now the ALU's own `N` (C is ADD carry only). `IRQ`
  added as bit 3. FLAGS layout was bit0 Z, bit1 C; now bit0 Z, bit1 N, bit2 C, bit3 IRQ.
- **Instructions removed**: `LOAD`/`STORE`/`LOADI` (→ `LD`/`ST`/`LDI` with a register), `ADDI`,
  `SUBI` (load an immediate into a register first), `JNZ`, `JC`.
- **Instructions added**: `LDP`, `STP` (register-indirect), `CMP`, `JN`, `DSK`.
- **I/O**: IN/OUT took no register and went to n8n routes; now `IN Rd`/`OUT Rs` plus memory-mapped
  I/O at 0x20..0x23. The disk is reachable from programs (0x22/0x23, `DSK`).
- **PC increment**: was `PC += 2` through the ALU (or a `NEXT_PC` table); now the Calendar
  recurrence engine (`PC_INC`). The Maps ALU only does data arithmetic.
- **Control unit**: n8n → Google Calendar microcode (`GCAL_CU`, port 8000). The ALU was a "Sheets ALU"
  in an older draft; it is the Google Maps ALU.
- **Not yet ported**: `cpu/` (reference emulator, assembler) and `chatinput/compiler.py` still emit
  v0.1; `programs/countdown.asm` and `programs/add_inputs.asm` are v0.1 programs.
