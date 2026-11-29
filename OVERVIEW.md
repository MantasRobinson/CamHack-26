# The Out-of-Sync Computer (OoS-8)

A working 8-bit computer whose parts are everyday apps, built at CamHack 2026. Its control unit is Google Calendar, its memory is Spotify, its arithmetic is Google Maps, its hard drive is chess games on Lichess, its clock is Wikipedia, its output is runs on Strava, and its graphics card is a Basys 3 FPGA mirrored into Google Sheets. You steer the demo game, Snake, by scrolling Instagram Reels and clicking buttons in Discord.

This document explains the whole thing, from the idea down to the bits on the wire. To run it, see the "Full live run of Snake" section in [README.md](README.md).

---

## Contents

1. [Context: CamHack 2026 and "Out of Sync"](#1-context-camhack-2026-and-out-of-sync)
2. [The rule: our code never computes](#2-the-rule-our-code-never-computes)
3. [The machine at a glance](#3-the-machine-at-a-glance)
4. [The instruction set (OoS-8 ISA v1)](#4-the-instruction-set-oos-8-isa-v1)
5. [The life of one instruction](#5-the-life-of-one-instruction)
6. [The components, one by one](#6-the-components-one-by-one)
7. [Snake: the demo program](#7-snake-the-demo-program)
8. [SYNC and ASYNC: being out of sync on purpose](#8-sync-and-async-being-out-of-sync-on-purpose)
9. [Testing, mocks and backups](#9-testing-mocks-and-backups)
10. [Repository map](#10-repository-map)
11. [Limits and honest caveats](#11-limits-and-honest-caveats)

---

## 1. Context: CamHack 2026 and "Out of Sync"

CamHack is Cambridge's student hackathon. The 2026 theme was **"Out of Sync"**.

We took the theme literally, at the level computer architects worry about it. A real CPU is a set of parts that have to agree on time and state: the clock, the control unit, memory, the arithmetic unit, storage and I/O. Chip designers spend much of their effort keeping those parts in sync: clock domains, wait states, cache coherence, read-after-write hazards, race conditions and clock skew.

So we built a computer whose parts were never meant to agree with each other at all. Each part is a different consumer app with its own speed, caching, rate limits and idea of "now":

- **The parts are out of sync with each other.** Google Calendar answers in a few hundred milliseconds. Google Maps takes seconds to route. Spotify's CDN serves old playlists for a while after a write. Lichess serves old games. Strava processes uploads in the background. Google Sheets allows about one request a second. Every part behaves like its own clock domain.
- **Some parts only work because they're out of sync.** The clock ticks whenever someone somewhere edits Wikipedia, so it speeds up and slows down with global editing activity. Memory has to cope with Spotify serving stale playlists, and the disk has to cope with Lichess serving stale games.
- **We solve real CPU problems with absurd materials.** Stale reads, lost updates, clock gating, double buffering and tearing, hazards between overlapping instructions: each one shows up for real in this machine, and each one gets a real-hardware fix.

Every component has two modes. **SYNC** pays the price to be correct: it adds wait states, barriers and verification. **ASYNC** skips those and lets the desyncs through, where you can see and count them. Section 8 covers both.

---

## 2. The rule: our code never computes

The core design rule makes this a computer rather than a Python program with app-themed decorations:

> **Glue code only moves data between apps. It never computes on data.**

Our code does format conversion and API calls, and it routes through **fixed lookup tables**. It does no arithmetic on data values, keeps no machine state, and generates no clock of its own. Every piece of real work happens inside a misused app:

| Work | Who does it |
|---|---|
| Deciding what an instruction does | Micro-op programs stored in Google Calendar events |
| Choosing the branch of a conditional jump | Which calendar *day* gets read |
| Adding 1 to the program counter | Google Calendar's recurring-event engine |
| Adding, subtracting, comparing | Google Maps driving distances |
| Remembering bytes | Spotify playlists |
| Storing files | Chess moves in a Lichess study |
| Timing | Wikipedia edits |
| Drawing | Logic on the FPGA |
| Showing a number | Strava GPS runs |

Even instruction decoding avoids bit operations. The instruction byte `"0x61"` is split into opcode `6` and register `R1` by indexing a table on the hex string, never by shifting or masking. Registers, the program counter and the flags live in Spotify RAM, not in Python variables. The only arithmetic in our code is on timing telemetry (latencies, skew), which isn't machine data.

---

## 3. The machine at a glance

| Role | App | Component | Port |
|---|---|---|---|
| Clock | Wikipedia live edit stream | [wikiclock](wikiclock/) | 8765 (clock UI) |
| Control unit + bus | Google Calendar | [components/control_calendar](components/control_calendar/) | 8000 |
| ALU | Google Maps | [components/alu_maps](components/alu_maps/) | 8002 |
| ROM + RAM | Spotify | [components/memory_spotify](components/memory_spotify/) | 8003 |
| Hard drive | Lichess | [chessdisk](chessdisk/) | 8004 |
| Input (joystick) | Instagram Reels + Discord | [components/input_swipe](components/input_swipe/) | 8005 |
| Output | Strava | [components/output_strava](components/output_strava/) | 8006 |
| GPU | Basys 3 FPGA + Google Sheets | [components/gpu_sheets](components/gpu_sheets/) | 8007 |
| Dashboard | served by the control unit | `http://127.0.0.1:8000/` | 8000 (WebSocket `/ws`) |

```
                     Wikipedia edit stream
                              │  rising clock edge (POST /tick)
                              ▼
   ┌──────────────── Control unit: Google Calendar (port 8000) ─────────────────┐
   │  decoder ROM (64 events) · IR event · PC incrementer · trace (logic analyser)│
   └───┬──────────┬──────────┬───────────┬───────────┬───────────┬──────────┬────┘
       │          │          │           │           │           │          │
   Spotify     Spotify    Google      Lichess     Reels +     Strava    GPU: FPGA
     ROM         RAM       Maps        disk       Discord     output    + Sheets
  (program)  (registers,   (ALU)     (0x22/23)    (0x20)      (0x21)   (0x30..0xFF)
              PC, FLAGS)
```

The **control unit is also the bus**: every subsystem sits behind a thin HTTP adapter with a uniform JSON frame, and the control unit routes each memory access by address. Every bus transfer uses the same envelope:

```json
{"cycle_id": 42, "bus_type": "DATA", "src": "GCAL_CU", "dst": "MAPS_ALU", "op": "ADD",
 "addr": "0x00", "data": "0x05", "flags": {"Z": false, "N": false, "C": false, "IRQ": false},
 "sync_mode": "SYNC", "timestamps_ms": {"dispatched": 0, "completed": 0, "skew_ms": 0}}
```

Each step of each instruction is streamed over the control unit's WebSocket to the dashboard at `http://127.0.0.1:8000/`. It's a live motherboard view with the clock, the decoder cell being read, the memory and the ALU route.

---

## 4. The instruction set (OoS-8 ISA v1)

The full reference is [docs/isa.md](docs/isa.md). In short:

- **8-bit words**, unsigned 0–255, carried on the bus as hex strings `"0x00"`–`"0xFF"`. Arithmetic wraps mod 256, inside Google Maps.
- **Four registers, R0–R3**, plus PC, SP and FLAGS, all stored in RAM at 0x00–0x06. That keeps the glue code stateless.
- **16-bit instructions**: byte 0 is `[opcode:4][register:4]`; byte 1 is an immediate, an address, a second register or a mode.
- **Harvard memory**: the program lives in a Spotify ROM playlist, the data in a separate Spotify RAM playlist.
- **Flags**: Z (zero), N (borrow / less than), C (ADD carry), IRQ (an input byte is waiting).

### Memory map

| Address | What | Backed by |
|---|---|---|
| 0x00–0x03 | R0–R3 | Spotify RAM |
| 0x04 | PC (counts instructions) | Spotify RAM |
| 0x05 | SP (reserved) | Spotify RAM |
| 0x06 | FLAGS: bit0 Z, bit1 N, bit2 C, bit3 IRQ | Spotify RAM |
| 0x07–0x1F | scratch and general RAM | Spotify RAM |
| 0x20 | input latch | Reels + Discord joystick |
| 0x21 | output port | Strava |
| 0x22 / 0x23 | disk sector / disk data | Lichess |
| 0x30–0xFF | VRAM: a 16 × 13 tile map | GPU (FPGA + Google Sheets) |

### Instructions

| Op | Mnemonic | Effect |
|---|---|---|
| 0 | `NOP` | nothing |
| 1 | `LDI Rd, imm` | Rd ← imm |
| 2 | `LD Rd, addr` | Rd ← M[addr] |
| 3 | `ST Rs, addr` | M[addr] ← Rs |
| 4 | `LDP Rd, Rs` | Rd ← M[Rs] (register-indirect) |
| 5 | `STP Rd, Rs` | M[Rd] ← Rs |
| 6 | `ADD Rd, Rs` | Rd ← Rd + Rs, on Google Maps (Z, C) |
| 7 | `SUB Rd, Rs` | Rd ← Rd − Rs, on Google Maps (Z, N) |
| 8 | `CMP Rd, Rs` | as SUB, result discarded |
| 9 | `JMP addr` | PC ← addr |
| A | `JZ addr` | jump if Z |
| B | `JN addr` | jump if N |
| C | `IN Rd` | Rd ← input latch |
| D | `OUT Rs` | output port ← Rs |
| E | `DSK Rd, mode` | read (0x00) or write (0x01) the disk byte at the current sector |
| F | `HLT` | stop |

Programs are written in a small assembler syntax (`label: OP operands ; comment`). [components/control_calendar/tools/assemble.py](components/control_calendar/tools/assemble.py) assembles them offline into `programs/<name>.json`, and loading a program writes its words into the Spotify ROM playlist.

---

## 5. The life of one instruction

This is the full path of one instruction, say `ADD R2, R1`, from a Wikipedia edit to the result landing in Spotify.

1. **Clock edge.** Someone edits a Wikipedia page, in any language. The edit arrives on Wikimedia's public EventStream. The clock turns an edit that *adds* bytes into a rising edge and one that removes bytes into a falling edge. Each edge, rising or falling, becomes `POST /tick` to the control unit, carrying the article title and the byte delta. The dashboard shows which article clocked the CPU.
2. **Read PC and FLAGS** from the Spotify RAM playlist (addresses 0x04 and 0x06). Each is two tracks decoded through the 16-song lookup table.
3. **Fetch.** Instruction k lives at tracks 4k..4k+3 of the ROM playlist. Four songs make two bytes, for example `0x62 0x01`. Fixed tables split them into fields: opcode 6, Rd = R2, Rs = R1.
4. **Decode, in Google Calendar.** The opcode chooses a *row* (a time of day: 08:00 + 30 minutes × opcode). The flags choose a *column* (a day: Mon Z0 N0, Tue Z1 N0, Wed Z0 N1, Thu Z1 N1). The control unit moves the "IR" event onto that cell, so anyone looking at the Week view sees which instruction is being decoded. It then reads the cell fresh from Google. The event's description *is* the microcode:
   ```
   MEM_READ A RD
   MEM_READ B RS
   ALU ADD A B -> Y
   MEM_WRITE RD Y
   FLAGS_WRITE
   PC_INC
   ```
5. **Trace.** A new event is inserted on the trace calendar, one per instruction, like a logic analyser lane.
6. **Execute.** A small interpreter runs the micro-ops in order. `MEM_READ` goes to Spotify. `ALU ADD` goes to Google Maps, which drives a route and reports a distance. `MEM_WRITE` goes back to Spotify. `FLAGS_WRITE` stores Z, N, C and IRQ through a 16-entry table. `PC_INC` asks Google Calendar for the *next occurrence* of a recurring event; the occurrence number is the new PC.
7. **Retire.** The trace event's end time is patched, so its length shows the instruction's real latency (1 real second = 1 calendar minute). The new state goes out over the WebSocket.

Each instruction costs 2 Calendar reads (the decode and `PC_INC`) and 3 Calendar writes (the IR, the trace insert and the trace patch), plus whatever its micro-ops need from the other apps. An instruction with a Maps operation takes seconds. A Snake move, 16 instructions, takes roughly 15–30 s.

You can edit the machine while it runs: change a decoder cell's description in the Google Calendar UI, and the next instruction with that opcode behaves differently. Nothing in Python decides what an instruction does.

---

## 6. The components, one by one

### 6.1 Clock: Wikipedia ([wikiclock/](wikiclock/))

- **Source:** `https://stream.wikimedia.org/v2/stream/recentchange`, a public Server-Sent Events stream of every edit on every Wikimedia wiki. It needs no login, only a descriptive User-Agent.
- **Filter:** every Wikimedia wiki and namespace (`--wiki all --namespace -1`), no bots, a non-zero byte delta. The strict original (English Wikipedia articles only) gave about 0.25 CPU ticks a second; this gives about 1.8. A positive delta is a rising edge and a negative one is a falling edge, so the clock line really goes up and down. `--divider N` waits for N same-polarity edits per edge, like a clock divider.
- **Output:** `POST http://127.0.0.1:8000/tick` on every edge (`--trigger both`). The control unit counts falling edges as ticks too (`clock_edges = "both"` in its `config.toml`), like double-data-rate memory, which doubles the clock rate. The tick carries the cycle number, article title, byte delta and period.
- **UI:** `http://127.0.0.1:8765/` draws the clock as an oscilloscope trace, with the article behind each edge.
- **Out of sync:** the clock rate *is* human editing activity, so it jitters constantly. In SYNC the control unit gates the clock: it drops edges that arrive while an instruction is still running and counts them. In ASYNC every edge starts a new instruction at once, so overlapping instructions race.
- **Manual clock:** with `-Clock manual`, the dashboard's **Step** runs one instruction and **Run** starts the next instruction as soon as the last one retires.

### 6.2 Control unit: Google Calendar ([components/control_calendar](components/control_calendar/))

A dedicated Google account holds four calendars:

| Calendar | What it is |
|---|---|
| **OoS-8 Decoder ROM** | The microcode: a grid of 64 events (16 opcode rows × 4 flag columns) in the week of Monday 1 January 2001. Each event's description is a micro-op program. |
| **OoS-8 IR** | One event, moved onto the cell being decoded. It's the instruction register you can see. |
| **OoS-8 PC** | The program counter incrementer: one event with `FREQ=DAILY;COUNT=256` from 1 Feb 2001. Occurrence k is PC value k. |
| **OoS-8 Trace** | The logic analyser: one event per executed instruction, on a new day per run. |

How the low-level pieces work:

- **Conditional jumps without flag tests.** Only the JZ and JN rows differ between columns. On the "taken" day the cell says `PC_LOAD ADDR`; on the other days it says `PC_INC`. The flags only choose which day is read, so Python never tests a flag.
- **The PC incrementer.** A real CPU advances its program counter with a small dedicated incrementer inside the control unit, not the ALU. Ours is Google's recurrence engine. `PC_INC` looks up the current PC's date in a committed 256-entry table, asks `events.instances` for the first occurrence after it, and maps that date back to a PC value. Google does the +1. After 0xFF there's no next occurrence, which is `PC_OVERFLOW`. It also saves about 5 s of Maps time per instruction.
- **Micro-ops:** `MEM_READ`, `MEM_WRITE`, `LOAD_IMM`, `ALU`, `FLAGS_WRITE`, `DEV_READ`, `DEV_WRITE`, `PC_INC`, `PC_LOAD` and `HALT`, working on per-instruction latches `A`, `B`, `Y` and `F`.
- **The bus.** Memory accesses go through an address table (`MEMORY_MAP` in `isa.py`). Addresses 0x00–0x1F go to Spotify RAM, 0x20–0x23 to the devices, and 0x30–0xFF to the GPU. Anything else is `BAD_ADDRESS`.
- **Rate limits:** exponential back-off on HTTP 403/429.
- **Source of truth:** `microcode.yaml` is only the build source that `setup_calendar.py` writes into the calendar. At run time the control unit reads only Google Calendar.
- **Dashboard:** `http://127.0.0.1:8000/` has Step, Run, Pause, program loading and SYNC/ASYNC switching. It shows each micro-op live.

### 6.3 ALU: Google Maps ([components/alu_maps](components/alu_maps/))

The ALU adds and subtracts by asking Google Maps how far it is to drive between two points on the **Eyre Highway** across the Nullarbor Plain in Australia. Google's routing engine does the arithmetic.

- **The number line.** Zero (P0) is at the Western Australia / South Australia border beside Border Village. The Nullarbor has one road, so a driving distance is a distance along the highway. `number_line.json` holds fixed points: `W[k]` is k km west of P0 and `E[k]` is k km east. The points were placed using Google's *own* distances, checked every 25 km to within 1 m. OSRM supplied only the road's shape.
- **ADD(A, B)** = the route `W[A] → E[B]`. It crosses P0, so the distance is (A + B) km. A sum above 255 wraps through a table and sets C.
- **SUB(A, B) and CMP(A, B)** = the route `S[A] → S[B]`, with distance |A − B| km. The *sign* comes from Google's first instruction: "Head **west**" means A > B, "Head **east**" means A < B, which sets N. Z comes from Google failing to route when the origin is the destination. Where Google gives a road name instead of a compass heading ("Head toward Koonalda Rd"), the ALU drives the route backwards and flips the heading through a table.
- **Reading Google honestly.** The exact metres come from the directions payload. A reading is accepted only if:
  - the metres match the km text shown on screen;
  - the request's coordinates are in both the page URL and the payload;
  - the reading is stable for 1 s;
  - the route has no detours or turns.

  A reading more than 0.3 km from a whole number is AMBIGUOUS: the ALU retries once, then returns an error. **An error never produces a value.**
- **Two browser windows.** In SYNC, two headed Maps windows load the same route and must agree. If they don't, that's a DESYNC: reload and retry. This takes about 4–5 s per operation. ASYNC uses one window, takes about 0.6 s, and flags possibly stale readings.
- **Measured accuracy:** 30/30 calibration routes correct (worst error 5 m) and 7/7 smoke cases.
- **Snake's left and up:** moving left adds 0xFF and moving up adds 0xF0. Google drives (A + 255) km and the 8-bit wrap turns that into A − 1. Two's complement, done with road trips.

### 6.4 Memory: Spotify ([components/memory_spotify](components/memory_spotify/))

- **Encoding.** A fixed list of 16 distinct songs stands for the hex digits 0–F. A byte at address `a` is two adjacent playlist slots: the high nibble at `2a` and the low nibble at `2a + 1`. Playing the RAM playlist out loud lets you *hear* the memory.
- **RAM:** one playlist holds registers, PC, FLAGS and data (0x00–0x1F). A read fetches just the two tracks for that address.
- **ROM:** a second playlist holds the program, four tracks per 2-byte instruction, up to 256 instructions. It's written in pages of 100 tracks (Spotify's per-request limit) and cached after the first fetch.
- **The write trap.** Spotify's "remove track" deletes *every* copy of that song in the playlist, which would destroy every other byte that shares that nibble. So a write is a **read-modify-write of the whole bank**: GET the track list, splice in the two new songs, PUT the list back.
- **Out of sync:**
  - **Stale reads:** Spotify's CDN serves the old playlist for a while after a write. SYNC polls until the playlist's `snapshot_id` changes. ASYNC reads straight away and can get pre-write bytes, flagged `stale_read`.
  - **Lost updates:** two overlapping ASYNC writes both read the old bank, and the second PUT wipes out the first.
- **Backup:** `-SpotifyBackup` runs the memory in its offline mode with the same JSON. A live HTTP 429 also falls back to it.
- **Players:** live RAM visualiser and audio player at `http://127.0.0.1:8003/player`.

### 6.5 Hard drive: Lichess ([chessdisk](chessdisk/))

- **Data stored as chess moves.** At each position, the drive lists the legal moves that *don't* end the game (no mate, stalemate, repetition, 50-move rule or insufficient material), sorted by UCI notation. With n such moves, a move carries ⌊log₂ n⌋ bits: read that many bits as an index and play that move. Decoding replays the game and reads the indexes back. It averages about 3.3–3.8 bits per half-move.
- **Geometry.** The drive is one private Lichess study; each chapter (game) is one sector. A study holds at most 64 chapters, so the drive has at most 63 sectors. A sector is overwritten in place with the "replace chapter moves" endpoint. The whole drive is read with one PGN download.
- **Sector record:** `seq(2) | length(1) | next(1) | checksum(1) | payload(≤48)`. `next` chains sectors into files, like a tiny FAT, and the checksum catches a torn write. Lichess silently truncates a game at 600 half-moves, and the checksum catches that too.
- **Out of sync.** Every write increments the sector's `seq`. SYNC then re-reads until Lichess serves that `seq` back: a read-after-write barrier. Stale reads are counted. ASYNC returns at once into a store buffer.
- **To the CPU:** sector register 0x22, data register 0x23, and the `DSK` instruction. The client keeps to at least 1 s between requests and waits 60 s on HTTP 429, as Lichess asks.

### 6.6 Input: Instagram Reels and Discord ([components/input_swipe](components/input_swipe/))

The input latch (address 0x20) is a joystick for Snake. The direction bytes are chosen so that adding them to a tile address moves one tile: RIGHT `0x01`, LEFT `0xFF`, DOWN `0x10`, UP `0xF0`.

- **Up/down: Instagram Reels.** Reels runs in a browser on part of the screen. A system mouse hook watches only that rectangle. Scrolling to the next reel (wheel down, or a drag up) is UP; the previous reel is DOWN. One wheel flick is one turn (debounced, 600 ms). A drag counts only if it is mostly vertical. Nothing reads Instagram's data: the gesture you'd make anyway *is* the input.
- **Left/right: Discord.** A bot posts a message with **◀ LEFT** and **RIGHT ▶** buttons in a channel. Each click is one turn, from a laptop or a phone. Button presses need no privileged intents.
- **Joystick semantics** (`--encoding tile16`):
  - A read never blocks: it returns the next queued turn, otherwise the current heading again. The heading is sticky and starts RIGHT.
  - A turn that repeats the heading, or reverses into the snake's own neck, is dropped through a fixed `OPPOSITE` table.
  - At most 2 turns wait, so old gestures are never replayed seconds later.
  - The heading is never 0x00, because a zero heading would corrupt the snake (section 7).
- **HUD:** `http://127.0.0.1:8005/preview` shows exactly the screen region that steers, a D-pad, the Discord state, the queued turns and rejected gestures with the reason. It's visualisation only; the sensing is the mouse hook and the Discord bot.
- **Out of sync:** a human scrolling Reels and a CPU that reads its input every 15–30 s are about as unsynchronised as two clock domains get. The queue limit and the drop rules are the synchroniser between them.

### 6.7 Output: Strava ([components/output_strava](components/output_strava/))

- **A byte becomes a run.** Writing a byte to 0x21 draws its decimal digits as one continuous GPS route over central Cambridge (52.2046° N, 0.1218° E) and uploads it to Strava as a GPX activity. The routes come from a precomputed 256-entry lookup table (`glyph_lut.json`), so no geometry is computed at run time.
- **Out of sync:**
  - Each upload gets a synthetic start time 2 hours after the last, so Strava never rejects two runs as duplicates.
  - SYNC holds an upload lock and polls Strava until the upload becomes an activity.
  - ASYNC returns as soon as Strava accepts the file, so uploads can overlap and collide.
- **In Snake:** every food eaten sends the score to Strava, which draws it as a run.
- **Preview:** `http://127.0.0.1:8006/preview` animates any byte's route. A dry-run mode writes GPX files without uploading.

### 6.8 GPU: Basys 3 FPGA plus Google Sheets ([components/gpu_sheets](components/gpu_sheets/))

The GPU has two halves: real hardware that renders, and a Google Sheet that shows the GPU's memory to the world.

**The service (port 8007)** takes GPU commands over HTTP (`POST /gpu`). It runs each one on the GPU immediately, either the FPGA over USB-UART or a Python emulator. About once a second it publishes to the Sheet in one batched write. That keeps Google's rate limit (about one request a second) off the CPU's critical path. The Sheet has three tabs:

| Tab | Contents |
|---|---|
| `vram` | the framebuffer: 64 × 52 cells, each cell's background colour is one pixel (16-colour CGA palette) |
| `tiles` | the tile map: 16 × 13 cells, one tile byte per cell as hex text |
| `commands` | a log of every command the CPU sent, with status. A row typed in by hand with status `queued` is run, so you can drop a wall in front of the snake from the spreadsheet. |

**Commands:** `CLEAR`, `PIXEL`, `LINE` (Bresenham), `RECT`, `CHAR` (5×7 font), `PUTC` (terminal text with wrap and scroll), `PUTN` (a byte's decimal digits from a 256-entry ROM, no division), `COLOR`, `CURSOR`, `FLIP`, `TILE`, `TFILL`, plus `TDUMP`, `DUMP` and `SETMODE` for the hardware link.

**The tile map is memory-mapped VRAM.** CPU addresses 0x30–0xFF are 208 tile bytes: 16 columns × 13 rows of 4 × 4-pixel tiles, covering the 64 × 52 screen. Address = 0x30 + row × 16 + column, so one tile right is +0x01 and one tile down is +0x10.
- A CPU store to VRAM becomes `TILE addr value`, followed by a `FLIP` when double buffered. The GPU stores the byte and paints the tile in that byte's colour: black empty, green/cyan body (one shade per heading), yellow head, red food, grey wall, and magenta for anything unexpected.
- A CPU load from VRAM is `POST /vram/read`. SYNC reads the GPU's own tile memory, which is always current. ASYNC reads the Sheet's `tiles` tab, which lags by up to one publish, so it can return a genuinely stale byte. A hand edit to a cell shows up there too.

**The hardware (Basys 3, Artix-7 xc7a35t, 100 MHz)**, in [components/gpu_sheets/fpga](components/gpu_sheets/fpga/):

- **Link:** USB-UART at 115,200 baud, 8N1. A command is an 8-byte frame, `0xA5 opcode a b c d e checksum`, where checksum = the low byte of (opcode + a + … + e). The board answers with a 3-byte ack, `0x5A opcode status`. Status 0 is OK, 1 an unknown opcode, 2 a bad checksum and 3 a tile address outside 0x30–0xFF.
- **`uart.v`:** a two-flop synchroniser (the real clock-domain crossing in this project), mid-bit sampling, and a transmitter.
- **`gpu_core.v`:** the command engine.
  - Framebuffers: three 64 × 52 × 4-bit framebuffers in block RAM (3 RAMB18s), namely back, front and a VGA mirror. Pixel address = y × 64 + x, 12 bits.
  - Tiles: a 208-byte tile memory in LUT RAM, and a 256-entry tile-colour ROM.
  - Text and drawing: a 5×7 font ROM and a decimal ROM for `PUTN`. A Bresenham line engine. A rectangle engine that `TILE` and `TFILL` paint through. A text cursor with wrap (10 columns), scrolling (6 rows) and colour.
  - `FLIP` copies back to front; `DUMP` and `TDUMP` stream the framebuffer (1664 bytes) and the tile memory (208 bytes) back to the PC.
- **`video.v`:** VGA 640 × 480 at 60 Hz, using a 25 MHz pixel enable from the 100 MHz clock. Each framebuffer pixel is scaled ×10 across and ×9 down, so the 64 × 52 picture fills a 640 × 468 window, with thin grey lines above and below. The same file drives the 4-digit 7-segment display, which shows the number of frames presented.
- **`top_basys3.v`:** the frame parser and board wiring. The LEDs show the last opcode, the command count, an error, busy and the buffering mode. BTNC resets.
- **ROM contents** (`font.mem`, `decimal.mem`, `tiles.mem`) are generated by `gen_mems.py` from the *same* tables the Python emulator uses, so hardware and emulator can't drift apart.
- **Timing:** Vivado place-and-route for the current 16 × 13 design closes at 100 MHz with a worst setup slack of +0.591 ns and a worst hold slack of +0.099 ns.

**How the Sheet gets the picture from the FPGA:** at each publish the service sends `DUMP` and `TDUMP` over the UART, reads back the framebuffer and tile memory, and paints them into the `vram` and `tiles` tabs. The Sheet always mirrors the real hardware state, not a Python guess.

**Out of sync:** SYNC is double buffered, so nothing shows until `FLIP`. ASYNC is single buffered, so every draw shows the moment it lands and half-drawn frames (tearing) can appear on the monitor. Meanwhile the Sheet trails the hardware by up to a second.

---

## 7. Snake: the demo program

[components/control_calendar/programs/snake.asm](components/control_calendar/programs/snake.asm) is 44 instructions of OoS-8 assembly. The board is the GPU's tile map: walls round the edge of the 16 × 13 grid, a 14 × 11 playfield inside, a 3-tile snake starting in row 7 heading right, and a food tile.

### The trail trick

There's no list of body segments in RAM, and no length limit. Each body tile stores *the heading the snake left it by* (0x01, 0xFF, 0x10 or 0xF0). The head writes its heading into the tile it's leaving. The tail reads its own tile to find out which way the body went, erases itself, and moves that way. The GPU colours each heading differently, so you can see the trail.

### One move, 16 instructions

```
loop:   IN  R1              ; R1 = heading (Reels / Discord)
        LD  R2, HEAD        ; head address (Spotify RAM)
        STP R2, R1          ; old head becomes body, remembers the heading   (GPU)
        ADD R2, R1          ; the tile ahead                                 (Google Maps)
        ST  R2, HEAD
        LDP R3, R2          ; what's on that tile?                           (GPU tile memory)
        LDI R1, HEADT
        STP R2, R1          ; draw the new head                              (GPU)
        CMP R3, R0          ; empty?                                         (Google Maps)
        JZ  tail
        ...                 ; food? -> eat; anything else (wall, own body) -> HLT
tail:   LD  R2, TAIL
        LDP R1, R2          ; the heading the tail tile remembers
        STP R2, R0          ; erase the tail
        ADD R2, R1          ; tail follows the body                          (Google Maps)
        ST  R2, TAIL
        JMP loop
```

Three of the 16 instructions run on Google Maps, and every one runs through Google Calendar. R0 is never written, so it always holds 0x00, the "empty" tile.

### Eating, scoring and the next food

- **Eating:** when the head lands on food, the tail stays put, so the snake grows by one.
- **Scoring:** the score is incremented on Maps and sent to `OUT`, so a Strava run appears showing it.
- **The next food:** it comes from the **Lichess disk**. Sector k holds the k-th food tile, and the program steps the sector register with Maps. If that tile is under the snake, it takes the next one. A 0x00 means no food left: you've won.

### Why the heading can never be 0x00

The old head is overwritten *before* the look-ahead. A zero heading would make the "tile ahead" the head's own tile, which corrupts the snake instead of ending the game. That's why the joystick is never allowed to return 0x00.

### Setup

[tools/snake_seed.py](components/control_calendar/tools/snake_seed.py) prepares a game:
- It draws the board with two `TFILL`s, the snake and the first food.
- It writes the food list to the Lichess disk, fitted to however many sectors the study has.
- It resets the joystick to heading RIGHT with no queued turns.

The program is then loaded into the Spotify ROM, and the dashboard's **Run** starts it.

### Where to watch

| Where | What you see |
|---|---|
| VGA monitor | the FPGA's front buffer |
| Google Sheet `vram` tab | the picture, one cell per pixel |
| Google Sheet `tiles` tab | the board as hex bytes |
| Google Calendar | the IR moving across the decoder grid, and the trace filling up |
| Spotify | the RAM playlist changing |
| Maps windows | each addition driven across the Nullarbor |
| Strava | the score as runs |
| Lichess | the food list as chess games |

---

## 8. SYNC and ASYNC: being out of sync on purpose

Each component implements the same switch, and the dashboard flips them together.

| Component | SYNC (correct, slower) | ASYNC (fast, visibly out of sync) |
|---|---|---|
| Clock / control unit | busy lock: edges during an instruction are dropped and counted (clock gating) | every edge starts an instruction at once; overlapping instructions race on PC and RAM, and the trace shows the overlaps as hazards |
| Spotify memory | per-bank write lock; poll `snapshot_id` until the write is visible | read at once (stale reads); overlapping read-modify-writes lose updates |
| Google Maps ALU | two windows must agree (DESYNC → reload) | one window, possibly stale readings flagged |
| Lichess disk | read-after-write barrier on the sector's `seq` | store buffer; return at once |
| Input | (joystick mode never blocks) | (same) |
| Strava | one upload at a time, wait for the activity | fire and forget; uploads can collide |
| GPU | double buffered, shown on `FLIP`; VRAM reads from GPU memory | single buffered (tearing); VRAM reads from the lagging Sheet |

The point isn't that ASYNC is broken. It shows *why* real hardware has the machinery that SYNC adds: wait states, barriers, locks and double buffers. Hazards and stale reads are always reported, never silently repaired.

---

## 9. Testing, mocks and backups

- **Unit tests per component**, plus a whole-system integration test ([tests/test_e2e_integration.py](tests/test_e2e_integration.py)) that runs programs, including Snake, across the real services with the apps faked.
- **FPGA verification without a board:**
  - The Verilog is turned into C++ with Yosys CXXRTL, compiled with zig, and driven through its UART pins exactly as the PC drives it.
  - The output is compared pixel for pixel, and tile byte for tile byte, against the Python emulator. The checks cover every command, clipping, text scrolling, bad opcodes and addresses, the real 115,200 baud rate, and VGA timing.
  - Mutation tests (deliberately wrong line and font logic) make the tests fail, which shows they check something.
- **Mocks:** `start_all.ps1 -Mock` runs the whole computer offline. `--mock memory,disk,input,output,vram` on the control unit fakes individual parts. Mocks are labelled everywhere: in `/health`, the logs, the trace events and every dashboard message.
- **Backups for a live demo:**
  - `-SpotifyBackup` runs the offline memory.
  - The Maps ALU has `--replay` tapes recorded from real Google runs.
  - Strava has dry-run and replay modes.
  - Without a board, the GPU runs its emulator.
- **One command starts everything:** [start_all.ps1](start_all.ps1). Its switches:
  - `-GpuFpga COM3` uses the board.
  - `-Clock manual` replaces Wikipedia with the Run button.
  - `-ReelsBox` moves the Reels capture area.
  - `-Mock` and `-SpotifyBackup` choose the backups above.

---

## 10. Repository map

| Path | What |
|---|---|
| [start_all.ps1](start_all.ps1) | starts every service with the right ports and secrets |
| [docs/isa.md](docs/isa.md) | the instruction set (source of truth) |
| [docs/architecture.md](docs/architecture.md) | the original system specification |
| [docs/interfaces/](docs/interfaces/) | HTTP contracts for the control unit, ALU, GPU and output |
| [components/control_calendar/](components/control_calendar/) | control unit, microcode, assembler, programs, Snake seed, dashboard |
| [components/alu_maps/](components/alu_maps/) | Google Maps ALU and its number line |
| [components/memory_spotify/](components/memory_spotify/) | Spotify ROM and RAM |
| [chessdisk/](chessdisk/) | Lichess hard drive (codec, sectors, drive, HTTP service) |
| [wikiclock/](wikiclock/) | Wikipedia clock and its oscilloscope UI |
| [components/input_swipe/](components/input_swipe/) | Reels + Discord joystick |
| [components/output_strava/](components/output_strava/) | Strava output |
| [components/gpu_sheets/](components/gpu_sheets/) | GPU service, emulator, Sheets mirror, and `fpga/` (Verilog, constraints, Vivado scripts, simulation) |
| [chatinput/](chatinput/), [components/input_youtube/](components/input_youtube/), [components/input_barcode/](components/input_barcode/) | alternative inputs: Twitch/YouTube live chat (viewers type `7 + 2 - 4` and it's compiled into a program) and a barcode scanner |
| [cpu/](cpu/), [programs/](programs/) | the earlier v0.1 reference emulator and programs, from before ISA v1 |
| [tests/](tests/) | whole-system tests |

---

## 11. Limits and honest caveats

- **It's slow, by design.**
  - Every instruction makes several Calendar and Spotify round trips.
  - An instruction that uses Maps takes several seconds more.
  - A Snake move takes roughly 15–30 s.
  - The clock can't outrun Wikipedia, and the CPU can't outrun Google's rate limits.
- **"Never computes" applies to the running machine.** Setup tools (the assembler, the Calendar setup script, the number-line builder, the Snake seed's board layout) run offline beforehand. The Python GPU emulator computes, but it's the reference for testing the hardware, and in a live run the FPGA does the drawing.
- **The real apps have real limits:**
  - Spotify's development mode allows a few allowlisted accounts, and only one machine should run the memory at a time.
  - A Lichess study tops out at 63 sectors (the demo study uses only a few).
  - Google Sheets allows about one request a second.
  - Each Maps operation drives a real browser window.
- **Some docs predate ISA v1 or the current input.** [docs/architecture.md](docs/architecture.md) still describes Twitch chat as the main input and an ML readout of the Strava route. The demo uses the Reels + Discord joystick, and the Strava output is a lookup-table GPS route. The `cpu/` emulator and `chatinput` compiler still emit the older v0.1 instruction set.
