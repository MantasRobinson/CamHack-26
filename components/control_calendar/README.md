# control_calendar (GCAL_CU)

The OoS-8 control unit is Google Calendar. Each instruction's behaviour is a micro-op program
written in a calendar event, and the program counter is advanced by Google's recurrence engine.
Our code is a small interpreter: it reads the cell, runs the lines in order, and routes bytes
through fixed lookup tables. It never decides what an instruction does and never does arithmetic
on data.

- Port 8000 (`CU_PORT`). Contract: [docs/interfaces/control_unit.md](../../docs/interfaces/control_unit.md).
- ISA: [docs/isa.md](../../docs/isa.md) (OoS-8 ISA v1).
- Dashboard: `http://localhost:8000/` (served from `src/control_calendar/static/`).

## The four calendars

| Calendar | What it is | Where to look |
|----------|------------|---------------|
| **OoS-8 Decoder ROM** | the microcode grid: 16 opcode rows × 4 flag columns = 64 events | Week view of Mon 1 Jan 2001 |
| **OoS-8 IR** | one event, moved onto the cell being decoded | same week, overlaid on the grid |
| **OoS-8 PC** | the PC incrementer: one recurring event, 256 daily occurrences | Feb–Oct 2001 |
| **OoS-8 Trace** | the logic analyser: one event per executed instruction | 8 Jan 2001 onward, one day per run |

### Decoder ROM

- Row = opcode: `0x0` at 08:00, then 30 minutes per opcode, up to `0xF` (HLT) at 15:30.
- Column = flags: Mon = Z0 N0, Tue = Z1 N0, Wed = Z0 N1, Thu = Z1 N1.
- Only the JZ and JN rows differ between columns. Their "taken" days say `PC_LOAD ADDR` and the other
  days say `PC_INC`, so a conditional jump is just reading a different day. Python never tests a flag.
- The event title is short text (`ADD Rd,Rs · Maps ADD · Z C`); the colour shows the unit. The description
  is the program, one micro-op per line:

  ```
  MEM_READ A RD
  MEM_READ B RS
  ALU ADD A B -> Y
  MEM_WRITE RD Y
  FLAGS_WRITE
  PC_INC
  ```

- Every decode reads its cell fresh with `events.list` on that 30-minute window. If you edit a cell in
  the Calendar UI, the machine's behaviour changes on the next instruction. A missing, duplicated or
  unparseable cell is `DECODE_FAILED`. `microcode.yaml` is only the build source for `setup-calendar`.

### PC incrementer

Real CPUs advance the program counter with a dedicated incrementer inside the control unit rather
than the ALU. In OoS-8 that incrementer is Google Calendar's recurrence engine. It also removes about
5 s of Maps latency from every instruction.

- "PC" is one event with `FREQ=DAILY;COUNT=256` from 2001-02-01 09:00 UTC. Occurrence k is PC value k.
- `pc_table.json` maps PC ↔ occurrence date (0x00 = 2001-02-01, 0xFF = 2001-10-14). It is generated
  once by `scripts/build_pc_table.py` and committed.
- `PC_INC` looks up PC's date, then calls `events.instances` with `timeMin` just after that occurrence
  ends and `maxResults=1`. Google returns the next occurrence, and its date maps back to the new PC.
  At 0xFF there is no next occurrence: `PC_OVERFLOW`.

### Trace

- One event per instruction, from dispatch to retirement, scaled so 1 real second = 1 calendar minute
  (`trace_scale`). Calendar draws very short events at a minimum height, which is why the scale exists.
- Title `PC 05 · ADD R1,R0 -> 0x02`. The description has real ISO timestamps, the latency, each
  micro-op's timing and detail, the cycle id, the sync mode and which subsystems were mocks.
- In ASYNC, overlapping blocks are real hazards.

## Instruction cycle

1. Read PC (0x04) and FLAGS (0x06) from memory.
2. Fetch instruction PC from ROM and split it into fields by table (no shifts or masks).
3. Decode: patch the IR event onto the cell, then read the cell from Calendar.
4. Insert the trace event.
5. Execute the micro-ops in order, streaming each over `/ws`.
6. Retire: patch the trace event's end and broadcast the new state.

- **Budget:** per instruction, 2 Calendar reads (decode, `PC_INC`) and 3 writes (IR, trace insert, trace
  patch), with exponential backoff on 403/429.
- **SYNC** (default) keeps a busy lock: ticks that arrive while busy are dropped and counted (clock gating).
- **ASYNC** starts every tick at once. Cycles really race on PC and RAM; overlapping cycles and two cycles
  fetching the same PC are reported as `hazard` messages and never repaired.

## Setup

```powershell
cd components/control_calendar
python -m venv .venv
.venv/Scripts/pip install -e ".[dev]"
.venv/Scripts/python -m pytest -q
```

Google Calendar (use a dedicated account):

1. In Google Cloud, enable the Calendar API and create an **OAuth client ID** of type **Desktop app**.
2. Save it as `secrets/credentials.json`. `secrets/` is gitignored.
3. `.venv/Scripts/python scripts/setup_calendar.py`. A browser asks for consent once; the token is saved
   to `secrets/token.json` and the calendar ids to `secrets/calendars.json`. The script is idempotent:
   a rerun reports `0 inserted, 0 patched, 0 deleted`.

Without `secrets/credentials.json`, every command falls back to an in-memory fake calendar (built from
`microcode.yaml`) and says so.

## Run

```powershell
# subsystems: the Maps ALU on 8002 (live, --replay or --fake); mocks for the rest
.venv/Scripts/python -m control_calendar serve --mock memory,disk,input,output --clock manual
.venv/Scripts/python tools/load_program.py fib_short    # or POST /control {"action": "load"}
# then press Step (one instruction) or Run (free-runs: the next instruction starts as soon as
# one retires, until Pause, HLT or an error) on the dashboard, or POST /control {"action": ...}

# Wikipedia clock instead of the Step button (it pauses itself on HLT; `run` resumes it
# through [urls] clock in config.toml, so load + run works without the clock UI):
.venv/Scripts/python -m control_calendar serve --mock memory,disk,input --clock wikipedia
python -m wikiclock --webhook http://localhost:8000/tick --trigger rising     # from the repo root

# run a program in-process to HLT and print a summary
.venv/Scripts/python -m control_calendar smoke --program fib_short --mock memory,disk,input,output
```

- `--alu-fast` (`[cu] alu_fast`): Maps ALU ops go ASYNC (about 0.6 s instead of about 4 s); a
  reading the ALU flags `stale_suspected` is redone in SYNC. An unflagged wrong reading would get
  through, so it is opt-in (`start_all.ps1 -FastAlu`).
- `--mock` takes any of `memory,disk,input,output,vram`. Mocks are labelled in `/health`, the logs, trace
  descriptions and every `/ws` message. Mock memory holds 32 bytes of RAM plus the loaded program;
  that is the only data state in our code, and only in mock mode. `POST /mock/input {"data": "0x2A"}`
  feeds the mock input latch.
- `--sync ASYNC` turns off the busy lock. `--fake-calendar` forces the in-memory calendar.
- `config.toml` holds the defaults (URLs, trace scale and start day, mock latency).

## Programs

`tools/assemble.py --all` turns `programs/*.asm` into `programs/*.json` (offline, may use arithmetic).
The CU loads only the committed JSON.

- `fib.asm`: 14 Fibonacci terms, 0 to 233 (`... 0x90 0xE9`).
- `fib_short.asm`: the same program with the counter at 5 (`0x00 0x01 0x01 0x02 0x03`).
- `snake.asm`: Snake on the GPU's tile map (VRAM 0x30..0xFF). See below.

Constants: `NAME = value` lines, usable wherever a byte is.

## Snake

`snake.asm` is 44 instructions. The board is the GPU's tile map in Google Sheets, memory-mapped at
0x30..0xFF (16 × 13 tiles, one tile right = +0x01, one down = +0x10). Moving the head is one `ADD`
on the Maps ALU, looking ahead is one `LDP` from the GPU's tile memory (mirrored to the Sheet), drawing is one `STP`. Each body tile
stores the heading the snake left it by, and the tail reads its own tile to follow, so the body
needs no RAM. R0 is never written, so it stays 0x00 (the empty tile). Food comes from the Lichess
disk (sector k = the k-th food after the first, `0x00` ends the list: you've won) and each food
eaten sends the score to Strava. One step is 16 instructions, 3 of them on the Maps ALU.

- **Input:** `IN` reads a heading byte: `0x01` right, `0xFF` left, `0x10` down, `0xF0` up. The
  joystick (`components/input_swipe --encoding tile16`: Instagram Reels up/down, Discord buttons
  left/right) keeps it until the next turn, starts at `0x01`, never serves `0x00` and drops
  reversals: a zero heading doesn't crash the game, it corrupts it (the tail overtakes the head).
  `snake_seed.py` resets the heading to `0x01` (the mock input, or the joystick's `/reset`).
- **Twitch fallback:** with the Twitch latch, every `!in 1` (or 255, 16, 240) is one move, so the
  game is turn-based. Each move waits up to 90 s for chat (`--sync-timeout`); then the CU pauses.
- **Rules:** eating grows the snake by one. Hitting a wall or the snake draws the head on it and
  halts. Reversing into your neck is a crash.
- **RAM:** `0x08` head, `0x09` tail, `0x0A` food sector, `0x0B` score.

```powershell
# GPU on 8007 (components/gpu_sheets/run.py), disk on 8004 and input on 8005 running, then:
.venv/Scripts/python tools/snake_seed.py               # board on the GPU, food list to the disk
.venv/Scripts/python tools/load_program.py snake
# heading: the controller on 8005, or with --mock input: POST /mock/input {"data": "0x01"}
# then Run (free-runs with --clock manual; one instruction per edit with --clock wikipedia) or Step
```

Offline: `serve --mock memory,input,output --fake-calendar` with `gpu_sheets/run.py`,
`chessdisk serve --fake` and `alu_maps serve --fake` plays the whole game with no accounts. `start_all.ps1 -GpuFpga COM5`
starts everything with the Basys 3 as the GPU.

## Layout

| Path | What |
|------|------|
| `src/control_calendar/isa.py` | every lookup table (fields, registers, memory map, flags, grid, PC) |
| `src/control_calendar/microcode.py` | the micro-op grammar, and the yaml build for setup |
| `src/control_calendar/calendar_rom.py` | Google and fake calendar backends; ROM, IR, PC and trace operations |
| `src/control_calendar/sequencer.py` | the cycle and one handler per micro-op |
| `src/control_calendar/adapters/`, `mocks/` | ALU, memory, disk, input, output and VRAM: live and mock share an interface |
| `src/control_calendar/server.py` | FastAPI: `/health /state /decoder /programs /control /tick /ws` |
| `scripts/setup_calendar.py`, `scripts/build_pc_table.py` | Calendar setup; PC table generator |
