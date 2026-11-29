# Control unit interface (GCAL_CU) — contract v1

The OoS-8 control unit is Google Calendar. The decoder is a microcode grid of 64 events in a fixed
"ROM week"; the CU is a small interpreter that reads one cell per instruction and executes the
micro-ops written in it. Our code never decides what an instruction does: the Calendar cell does.

- Bus name `GCAL_CU`, folder `components/control_calendar`, port **8000** (env `CU_PORT`).
- CORS for any localhost origin. All data values (PC, registers, addresses, words) are hex strings
  `"0x00"`..`"0xFF"`. Times are ISO 8601 UTC; latencies are `*_ms` floats.
- ISA: [docs/isa.md](../isa.md) (OoS-8 ISA v1, canonical).
- `GET /` serves `static/index.html` and `/static/*` serves files from `static/` if present;
  otherwise `/` returns a plain-text placeholder. The dashboard is built separately.

## `GET /health`

```json
{"component": "GCAL_CU", "state": "idle", "sync_mode": "SYNC", "clock": "manual",
 "calendar": "fake", "pc_incrementer": "fake",
 "subsystems": {"alu": "live", "memory": "mock", "disk": "mock", "input": "mock", "output": "live"}}
```

- `state`: `"idle"` (loaded or reset, never run) | `"running"` (accepting clock ticks) |
  `"paused"` | `"halted"` (HLT executed; `reset` or `load` leaves it).
- `clock`: `"wikipedia"` (ticks arrive on `POST /tick`) | `"manual"` (only the Step button).
  The CU never generates ticks itself.
- `calendar`: `"ok"` (real Google Calendar) | `"fake"` (in-memory fake) | `"down"`.
- `pc_incrementer`: `"calendar"` (Google's recurrence engine) | `"fake"` (the fake calendar's
  recurrence expansion).
- Each subsystem: `"live"` | `"mock"` | `"down"`.

## `GET /state`

```json
{"pc": "0x05", "regs": {"R0": "0x01", "R1": "0x02", "R2": "0x0B", "R3": "0x01"},
 "sp": "0x00", "acc": "0x02",
 "flags": {"Z": false, "N": false, "C": false, "IRQ": false},
 "ram": ["0x00", "... 32 entries, addresses 0x00..0x1F"],
 "program": "fib_short", "retired": 17, "dropped_ticks": 3, "hazards": 0,
 "outputs": ["0x00", "0x01"], "halted": false}
```

- `pc`, `regs`, `sp`, `flags` and `ram` are read from memory (RAM 0x00..0x1F); nothing is cached.
  `flags` is RAM 0x06 decoded through the 16-entry flags table.
- `acc` is the ALU result latch `Y` of the most recently retired instruction (`null` if that
  instruction used no ALU result). OoS-8 v1 has no accumulator register; the key is kept for the
  dashboard.
- `outputs`: bytes written to the output port (0x21) since the last `reset`/`load`, oldest first.
- `program`: name of the loaded program, or `null`.

## `GET /decoder`

Read from Calendar (one `events.list` over the ROM week), never from `microcode.yaml`.

```json
{"rom_week_start": "2001-01-01",
 "rows": [{"opcode": "0x6", "mnemonic": "ADD", "slot": "11:00"}],
 "columns": [{"day": "2001-01-01", "Z": false, "N": false}],
 "cells": [{"opcode": "0x6", "col": 0, "title": "ADD Rd,Rs · Maps ADD · Z C",
            "microcode": ["MEM_READ A RD", "MEM_READ B RS", "ALU ADD A B -> Y",
                          "MEM_WRITE RD Y", "FLAGS_WRITE", "PC_INC"],
            "color": "9"}]}
```

- 16 rows (opcode `0x0`..`0xF`, slot `08:00` + 30 min × opcode), 4 columns
  (Mon `2001-01-01` = Z0 N0, Tue = Z1 N0, Wed = Z0 N1, Thu = Z1 N1), 64 cells.
- `color` is the Google Calendar event `colorId` (`"1"`..`"11"`). A missing cell has
  `"title": null, "microcode": []`.

## `GET /programs`

`["fib", "fib_short"]`: programs that can be loaded (assembled words in `programs/<name>.json`).

## `POST /control`

```json
{"action": "run" | "pause" | "step" | "reset" | "load", "program": "fib_short", "sync_mode": "ASYNC"}
```

- `run`: state `running`; clock ticks are accepted. With `clock: "wikipedia"` it also calls the
  clock's `POST {urls.clock}/api/resume` (default `http://127.0.0.1:8765`), because the clock
  pauses itself when the CU reports HLT. Best effort: if the clock is unreachable, `run` still
  succeeds and the CU logs `Wikipedia clock not resumed: ...`.
- `pause`: state `paused`; ticks are refused (`reason: "not_running"`), in-flight cycles finish.
- `step`: issues one manual tick (any state except `halted`), same path as `POST /tick`.
- `reset`: PC ← 0x00 and RAM cleared, through the memory subsystem; counters and outputs cleared;
  starts a new trace day; state `idle`.
- `load`: writes `program` to ROM through the memory subsystem, then `reset`.
- `sync_mode` (optional, any action) switches `SYNC`/`ASYNC` before the action runs.
- Response: `{"ok": true, "health": <GET /health>, "state": <GET /state>}`; errors are
  `{"ok": false, "error": {"code", "message"}}` with HTTP 4xx/5xx.

## `POST /tick` (the clock edge)

Accepts either the contract shape or the Wikipedia clock's native webhook payload:

| contract field  | wikiclock field | notes                                     |
|-----------------|-----------------|-------------------------------------------|
| `cycle_id`      | `cycle`         | the clock's own counter, telemetry only   |
| `article_title` | `title`         |                                           |
| `delta_bytes`   | `delta`         |                                           |
| `period_ms`     | `dt_s` × 1000   | timing telemetry; `null` on the first tick |
| —               | `edge`          | `"RISING"` (or absent) is a clock edge; `"FALLING"` too when `clock_edges = "both"` |

Response, returned **immediately** (the cycle runs in the background):

```json
{"accepted": true, "reason": null, "cu_cycle_id": 42, "halted": false}
```

- `reason`: `null` | `"busy"` (SYNC, a cycle is running: the tick is dropped and counted) |
  `"not_running"` | `"halted"` | `"falling_edge"` (only with `clock_edges = "rising"`) | `"manual_clock"` (CU started with
  `--clock manual`).
- `cu_cycle_id` is the CU's own cycle number (used in every `/ws` message); `null` if not accepted.
- `halted: true` once HLT has executed (the Wikipedia clock pauses itself on it).

## `WS /ws`

Server to client only. Every message is `{"type", "data", "mocks"}`; `mocks` lists the subsystems
running as mocks (e.g. `["memory", "disk", "input"]`), so mock data is never mistaken for live.

| type     | data |
|----------|------|
| `hello`  | `GET /health` body, on connect |
| `tick`   | `{cycle_id, article_title, delta_bytes, accepted, reason}` |
| `fetch`  | `{cycle_id, pc, word: ["0x61", "0x00"], disasm: "ADD R1,R0"}` |
| `decode` | `{cycle_id, opcode, mnemonic, column: {day, Z, N}, cell: {date, time, title}, microcode: [str]}` |
| `micro`  | `{cycle_id, index, op, status: "start"\|"done"\|"error"\|"skipped", detail, latency_ms}` |
| `retire` | `{cycle_id, pc_next, duration_ms, trace_event_id, state: <GET /state body>}` |
| `hazard` | `{cycle_ids: [int], kind: "overlap"\|"pc_race", pc}` |
| `halt`   | `{cycle_id, reason}` |
| `error`  | `{code, message, cycle_id}` |
| `control`| `{action, health}` after every successful `POST /control` |

- `cycle_id` in `tick` is the clock's counter; in all other messages it is the CU's `cu_cycle_id`.
- `PC_INC` `micro` messages (status `done`) also carry `occurrence_date` (`"2001-02-07"`) and
  `calendar_latency_ms` (the `events.instances` call alone); `detail` reads
  `"Calendar next occurrence: 2001-02-07 -> PC 0x06"`.
- `micro.status` `"skipped"` is a guarded line (e.g. the DSK mode not selected).
- `micro.detail` is a short human string, e.g. `"R1 <- RAM[0x01] = 0x01"` or
  `"Maps ADD 0x01 + 0x00 = 0x01 (Z0 N0 C0, 4210 ms, google)"`.
- `hazard` is sent in ASYNC only: `overlap` when a cycle starts while another is in flight,
  `pc_race` when two in-flight cycles fetched the same PC. Hazards are never hidden or repaired.

Error codes (in `error` messages and `POST /control` errors):

| code             | meaning |
|------------------|---------|
| `DECODE_FAILED`  | the Calendar cell is missing, duplicated or unparseable |
| `BAD_REGISTER`   | register field 4..F, or byte 1 not 0x00..0x03 where a register is expected |
| `BAD_MODE`       | DSK mode not 0x00/0x01 |
| `BAD_ADDRESS`    | address not mapped (RAM is 0x00..0x1F, MMIO 0x20..0x23 and VRAM 0x30..0xFF) or wrong direction (read 0x21) |
| `ALU_ERROR`      | the ALU returned an error (its code is in the message); no value is used |
| `SUBSYSTEM_DOWN` | an adapter could not reach its component |
| `CALENDAR_ERROR` | Calendar API failure after backoff |
| `PC_OVERFLOW`    | `PC_INC` at PC 0xFF: the PC event has no later occurrence |
| `NO_PROGRAM`     | unknown program name (HTTP 404) |
| `HALTED`         | `run` while halted: `reset` or `load` first (HTTP 409) |
| `BAD_REQUEST`    | unknown action or sync mode (HTTP 422) |
| `INTERNAL`       | a bug in the CU; the message has the exception |

An error aborts the cycle (nothing after the failing micro-op runs) and pauses the machine.

## `POST /mock/input` (mock input only)

`{"data": "0x2A"}` stores a byte in the mock input latch and raises IRQ, standing in for chat or
the barcode scanner. 422 when input is live.

## Calendar layout

Three calendars in the dedicated account, created by `scripts/setup_calendar.py` (idempotent):

- **OoS-8 Decoder ROM** — 64 cell events in the week of 2001-01-01 (calendar time zone UTC).
  Title: short text; description: one micro-op per line; `colorId` by unit.
- **OoS-8 IR** — one event, patched onto the cell being decoded.
- **OoS-8 PC** — the PC incrementer: one recurring event "PC", `FREQ=DAILY;COUNT=256` from
  2001-02-01 09:00 UTC; occurrence k is PC k (`pc_table.json`). `PC_INC` = `events.instances`
  after PC's occurrence, `maxResults=1`.
- **OoS-8 Trace** — one event per executed instruction, 1 real second = 1 calendar minute
  (`trace_scale`), on a per-run trace day (2001-01-08 onward). A run that spills past midnight
  continues into the next day; the next run starts on the day after the last trace event.

Per instruction: 2 reads (decode `events.list`, `PC_INC` `events.instances`; jumps use
`PC_LOAD` and skip the second) and 3 writes (IR patch, trace insert, trace patch).

## Integration notes

- **Clock (`wikiclock/`)**: run it with `--webhook http://localhost:8000/tick --trigger rising`.
  Its dispatcher is single-slot and waits for the HTTP response, so `/tick` replies at once and
  the CU does its own gating. The CU replies `halted: true` after HLT, which pauses the clock;
  the next `POST /control {"action": "run"}` resumes it (`/api/resume`), so `load` + `run` works
  without touching the clock UI.
  Its UI port is 8765, not 8001 as in CONVENTIONS.md.
- **Memory (`memory_spotify`)**: no service exists yet; the CU uses a mock. The CU needs:
  `GET /fetch/{pc}` → `{"word": ["0x61", "0x00"]}` (PC counts instructions; ROM tracks
  4k..4k+3), `POST /mem/read {addr}` → `{data}`, `POST /mem/write {addr, data}`,
  `POST /mem/reset` (RAM 0x00..0x1F to 0x00), `POST /rom/load {"words": [[b0, b1], ...]}`,
  all in canonical bus frames.
- **Disk (`disk_lichess`)**: no service exists yet (`chessdisk/` is a library); mocked. Needed
  (the sector register lives in the device): `GET /disk/sector` and `GET /disk/data` → `{data}`,
  `POST /disk/sector {data}` and `POST /disk/data {data}` (canonical frames, `addr` 0x22 / 0x23).
- **Input**: no service exists yet (`chatinput/` is a library); mocked. Needed:
  `GET /latch` → `{"data", "ready": bool}` (ready = IRQ) and `POST /latch/read` (consumes it).
- **Output (`output_strava`)**: live, `POST /render` on 8006; works with `serve --dry-run`.
- **VRAM (`gpu_sheets`, 0x30..0xFF)**: live on 8007 (`urls.vram`), mockable as `vram`. A write is
  `POST /gpu {"op": "TILE", "args": [addr, data]}`, then `FLIP` if `GET /health` says the GPU is
  double buffered (`sync_mode: SYNC`); a read is `POST /vram/read {addr, sync_mode}` → `{data}`.
  Contract: [gpu_sheets.md](gpu_sheets.md).
- **Still naming `N8N_CU`**: `docs/interfaces/alu.md` and `docs/interfaces/output_strava.md`
  examples (both accept any `src`, so nothing breaks).
- **Old ISA still emitted**: `cpu/` (reference emulator and assembler) and `chatinput/compiler.py`
  produce the v0.1 accumulator ISA. They need porting to ISA v1 before chat jobs can run on the CU.
