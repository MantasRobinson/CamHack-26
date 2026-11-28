# The Out-of-Sync Computer

CamHack 2026 · Theme: "Out of Sync"

## The idea

We're building a working computer whose parts are everyday apps. Its hard drive is chess, its program is a Spotify playlist, its clock is Wikipedia and its output is as runs on Strava. It runs real programs, like Fibonacci, one slow instruction at a time.

The rule: our code only moves data between apps. It never computes anything itself. Every bit of real work happens inside a misused app.

## How it relates to "Out of Sync"

None of these apps were designed to agree with each other on time or state. Each one has its own speed, delays, caching and rate limits, so the computer is permanently out of sync with itself. Making it compute correctly anyway is the core engineering challenge.

It fits the theme on three levels:

- The parts are out of sync with each other. Every part runs on a different app with a different speed and delay, much like separate clock domains in a real chip.
- Some parts only work because they're out of sync. The clock speeds up and slows down with global Wikipedia activity. Memory has to work around Spotify's CDN serving old playlists, and the hard drive works around Lichess serving old games.
- We solve the same desync problems real CPU designers face, including stale reads, race conditions, cache coherence and clock skew, using absurd materials.

| Part | App |
|------|-----|
| Hard Drive | Lichess |
| Memory | Spotify |
| ALU | Google Maps |
| Output | Strava |
| Input | Twitch livestream chat (YouTube chat or barcode as alternatives) |
| Control Unit | Google Calendar |
| Clock | Wikipedia |

# System Architecture Specification (OoS-8)

## 1. Machine Overview & Word Geometry

- **Architecture:** OoS-8 ISA v1, an 8-bit register machine. The full reference is [isa.md](isa.md), which is the single source of truth.
- **Data word:** 8 bits, unsigned 0–255, hex strings `"0x00"`..`"0xFF"` on the bus. Arithmetic wraps mod 256 (inside the Maps ALU).
- **Registers:** R0..R3, PC, SP and FLAGS live in RAM (0x00..0x06), so glue code keeps no machine state.
- **Instruction format:** fixed 16-bit instructions. Byte 0 = `[opcode:4][r:4]`, byte 1 = immediate, address, second register or mode. PC counts instructions and advances by 1 after every non-jump instruction, through the Calendar PC incrementer (§4.2).
- **Harvard memory:** instructions are fetched by PC from the Spotify ROM playlist (instruction k at tracks 4k..4k+3); data lives in the 32-byte Spotify RAM.
- **Core architectural rule:** glue code (the Calendar control unit plus thin protocol adapters) only does format transcoding and API routing, through fixed lookup tables. It does no arithmetic on data values, stores no machine state and generates no internal clock. Arithmetic is allowed only on timing telemetry.

### Memory Map (8-Bit Address Space)

| Address | Name | Backing | Access |
|---------|------|---------|--------|
| 0x00 – 0x03 | R0..R3 | Spotify RAM | R/W |
| 0x04 | PC (instruction index) | Spotify RAM | R/W |
| 0x05 | SP (reserved) | Spotify RAM | R/W |
| 0x06 | FLAGS: bit0 Z, bit1 N, bit2 C, bit3 IRQ | Spotify RAM | R/W |
| 0x07 | scratch | Spotify RAM | R/W |
| 0x08 – 0x1F | general RAM | Spotify RAM | R/W |
| 0x20 | input latch | input device (MMIO) | R |
| 0x21 | output port | Strava (MMIO) | W |
| 0x22 | disk sector | Lichess (MMIO) | R/W |
| 0x23 | disk data | Lichess (MMIO) | R/W |
| 0x30 – 0xFF | VRAM: the tile map, 16 × 13 tiles (row = high nibble − 3, column = low nibble) | GPU: Google Sheets + FPGA (MMIO) | R/W |

### Instruction Set

16 opcodes (`NOP LDI LD ST LDP STP ADD SUB CMP JMP JZ JN IN OUT DSK HLT`); see [isa.md](isa.md).
ADD, SUB and CMP go to the Maps ALU, which reports Z, N and C directly: **N is the borrow /
less-than flag and C is the ADD carry only**, so the control unit copies the ALU's flags unchanged.

## 2. General-Purpose RAM Design (Spotify Web API)

### Encoding Scheme: 16-Track Nibble-Pair LUT

Define a fixed, immutable Lookup Table (LUT) of 16 distinct Spotify Track URIs representing 4-bit hex nibbles 0x0 through 0xF.

Every 8-bit byte at memory address `addr` occupies two adjacent playlist slots:

- High Nibble (bits 7–4): Playlist index `2 * addr`
- Low Nibble (bits 3–0): Playlist index `2 * addr + 1`

A 48-byte memory bank (0x00–0x2F) is a 96-track Spotify playlist (`BANK_SIZE=48`, which matches one Lichess disk sector). Spotify returns and accepts up to 100 tracks in one API request, so a whole bank (up to 50 bytes) fits in 1 HTTP GET and 1 HTTP PUT, with no pagination.

Why not 256 songs (1 track per byte)? A 16-track LUT is fast to curate, human-readable on screen, and lets judges audibly recognize hex nibbles when the RAM playlist is played over speakers.

### Memory Layout (ROM + RAM)

- **ROM playlist:** 4 tracks per 2-byte instruction, `[byte0 hi, byte0 lo, byte1 hi, byte1 lo]`; instruction k (the PC value) is at tracks 4k..4k+3. It holds up to 256 instructions (1024 tracks, `ROM_SIZE`), written in pages of 100 tracks (one `PUT`, then appends) and read in pages of 100.
- **RAM playlist:** 32 bytes (0x00..0x1F) for registers, PC, FLAGS and data (§1 memory map).

### Memory Access Operations & Spotify API Safeguards

**Init / Reset (MEM_INIT):** `PUT /v1/playlists/{ram_playlist_id}/tracks` with 96 copies of `LUT[0x0]` (zero-fills all 48 bytes in one request).

**Random-Access Read (`READ(addr)`):**

1. Call `GET /v1/playlists/{ram_playlist_id}/tracks?fields=snapshot_id,items(track(uri))&offset={2*addr}&limit=2`.
2. Look up the two returned URIs in the inverse LUT to reconstruct `(hi << 4) | lo`.
3. Capture `snapshot_id` for coherence tracking.

**Random-Access Write (`WRITE(addr, byte)`):**

Critical Spotify API Trap: Do NOT use `DELETE /v1/playlists/{id}/tracks` by URI to overwrite a single slot, because Spotify removes all occurrences of that URI in the playlist (destroying every other byte sharing that nibble).

Safe Atomic Bank-Replace Protocol:

1. `GET /v1/playlists/{ram_playlist_id}/tracks?fields=snapshot_id,items(track(uri))` to fetch the 96-URI array.
2. Splice `LUT[byte >> 4]` into index `2 * addr` and `LUT[byte & 0x0F]` into index `2 * addr + 1`.
3. `PUT /v1/playlists/{ram_playlist_id}/tracks` with the updated 96-URI JSON array.

### Authentic Out-of-Sync Failure Modes

- **Stale Read (Eventual Consistency):** Spotify's CDN caches playlist reads briefly after a PUT. In Sync Mode, the memory adapter polls until the returned `snapshot_id` advances. In Out-of-Sync Mode, it reads immediately, returning stale pre-write bytes.
- **Lost Update (Read-Modify-Write Race):** When two writes overlap in Out-of-Sync Mode, Write B's GET reads the old bank before Write A's PUT completes, silently clobbering Write A.
- **Rate-Limit & Auth Notes:** Requires a Spotify Premium account (Dev Mode allows up to 5 allowlisted accounts; rolling 30-second rate limit). Include a 1-switch local mock fallback mirroring the exact JSON schema in case of HTTP 429.

## 3. Inter-Subsystem Bus & Communication Protocols

### System Bus Topology

All subsystems communicate through the Google Calendar control unit (`GCAL_CU`, port 8000), which is also the bus arbiter. Every subsystem sits behind a thin, stateless HTTP adapter exposing a uniform REST interface, and every step of every instruction is streamed over the CU's WebSocket (`ws://localhost:8000/ws`) to the live Motherboard Visualizer.

### Canonical Bus Frame Format (JSON over HTTP/REST & WebSocket)

Every data transfer across the PC uses this uniform envelope:

| Field | Type | Meaning |
|-------|------|---------|
| `cycle_id` | uint32 | Monotonic Wikipedia clock tick number |
| `bus_type` | string | "CLK" \| "ADDR" \| "DATA" \| "CTRL" \| "IRQ" |
| `src` | string | Source subsystem ("WIKI_CLK", "GCAL_CU", "SPOTIFY_ROM", "SPOTIFY_RAM", "MAPS_ALU", "LICHESS_HDD", "TWITCH_IN", "BARCODE_IN", "STRAVA_GPU") |
| `dst` | string | Destination subsystem |
| `op` | string | Bus command ("READ", "WRITE", "ADD", "SUB", "CMP", "TICK", "RENDER") |
| `addr` | string | 8-bit hex address ("0x00" – "0xFF") |
| `data` | string | 8-bit hex payload ("0x00" – "0xFF") |
| `flags` | object | `{ "Z": bool, "N": bool, "C": bool, "IRQ": bool }` |
| `sync_mode` | string | "SYNC" (blocking wait-states + snapshot verification) or "ASYNC" (out-of-sync fire-and-forget) |
| `timestamps_ms` | object | `{ "dispatched": int, "completed": int, "skew_ms": int }` |

## 4. Detailed Subsystem Specifications

### 4.1 System Clock — Wikipedia Live EventStream

- **Protocol:** HTTPS Server-Sent Events (SSE) from `https://stream.wikimedia.org/v2/stream/recentchange` (no OAuth; requires custom User-Agent header).
- **Clock Divider Filter:** Emit a rising clock edge (`CLK_EDGE`) only when `wiki == "enwiki"`, `type == "edit"`, and `abs(length.new - length.old) >= DIVIDER_BYTES` (default 500 bytes, yielding ~0.2–0.5 Hz variable clock rate).
- **Output Signal:** HTTP POST webhook to the control unit's `POST /tick` (wikiclock: `--webhook http://localhost:8000/tick --trigger rising`), carrying `{ cycle, title, delta, dt_s, edge }`, mapped to `{ cycle_id, article_title, delta_bytes, period_ms }` (see [interfaces/control_unit.md](interfaces/control_unit.md)).
- **Sync Control:** In SYNC mode, the control unit checks a busy lock and drops incoming Wikipedia ticks until the current instruction finishes (clock gating). In ASYNC mode, the lock is bypassed so overlapping Wikipedia bursts spawn simultaneous out-of-sync pipeline cycles.

### 4.2 Control Unit — Google Calendar (GCAL_CU)

- **Protocol:** Google Calendar API v3 (OAuth desktop flow, scope `calendar`) plus a local FastAPI service on port 8000: `POST /tick` (clock edge), `POST /control`, `GET /health`, `GET /state`, `GET /decoder`, `WS /ws`. Full contract: [interfaces/control_unit.md](interfaces/control_unit.md). Implementation: [components/control_calendar](../components/control_calendar/).
- **How it decodes:** three calendars in a dedicated account.
  - **Decoder ROM:** a microcode grid in the week of Mon 2001-01-01 (UTC). Row = opcode (08:00 + 30 min × opcode, from a 16-entry table); column = flags (Mon Z0 N0, Tue Z1 N0, Wed Z0 N1, Thu Z1 N1, from a 4-entry table). Each of the 64 cells is one event whose description is a micro-op program, one per line. Only the JZ and JN rows differ between columns, so a conditional jump is just reading a different day.
  - **IR:** one event patched onto the cell being decoded, so the Week view shows the selected cell.
  - **PC incrementer:** calendar "OoS-8 PC" holds one recurring event (`FREQ=DAILY;COUNT=256` from 2001-02-01 09:00 UTC); occurrence k is PC value k through a committed 256-entry table. `PC_INC` asks `events.instances` for the first occurrence after PC's, so Google's recurrence engine does the +1. Why Calendar and not the ALU: real CPUs advance the program counter with a dedicated incrementer inside the control unit rather than the ALU. In OoS-8 that incrementer is Google Calendar's recurrence engine. It also removes about 5 s of Maps latency from every instruction.
  - **Trace:** one event per executed instruction, from dispatch to retirement, scaled 1 real second = 1 calendar minute on a per-run trace day. Overlapping blocks in ASYNC are real hazards.

Fetch-Decode-Execute Pipeline (per accepted clock edge):

1. Read PC (0x04) and FLAGS (0x06) from Spotify RAM.
2. **Fetch:** instruction PC from the Spotify ROM; split the two bytes into fields with fixed tables (no shifts or masks).
3. **Decode:** opcode → row time, (Z, N) → column day; patch the IR event; read that one cell fresh from Calendar (`events.list` on its 30-minute window) and parse its micro-ops. A missing or unparseable cell is `DECODE_FAILED`. The CU never reads `microcode.yaml` at run time.
4. Insert the trace event.
5. **Execute:** an interpreter with one handler per micro-op (`MEM_READ`, `MEM_WRITE`, `LOAD_IMM`, `ALU`, `FLAGS_WRITE`, `DEV_READ`, `DEV_WRITE`, `PC_INC`, `PC_LOAD`, `HALT`) runs the cell's lines in order. `PC_INC` is the Calendar recurrence engine; the Maps ALU handles data arithmetic only (ADD, SUB, CMP).
6. **Retire:** patch the trace event's end and broadcast the new state.

- **SYNC (default):** a busy lock; ticks that arrive while busy are dropped and counted (clock gating).
- **ASYNC:** every tick starts a cycle at once; cycles really race on PC and RAM. Overlapping cycles and two cycles fetching the same PC are reported as hazards, never hidden.
- **Budget:** per instruction 2 reads (decode, `PC_INC`) and 3 writes (IR patch, trace insert, trace patch); exponential backoff on 403/429.
- **Loading programs:** `tools/assemble.py` assembles offline; `POST /control {"action": "load"}` writes the words to ROM through the memory subsystem and resets PC to 0x00.

### 4.3 Arithmetic Logic Unit (ALU) — Google Maps (MAPS_ALU)

- **Protocol:** `POST http://localhost:8002/alu` with the canonical bus frame plus `data_b` (second operand). Full contract: [interfaces/alu.md](interfaces/alu.md). Implementation: [components/alu_maps](../components/alu_maps/).
- **How it computes:** the ALU drives two headed Google Maps browser windows. Google's own driving distance is the arithmetic; glue code only picks coordinates and indexes fixed decode tables.

Number line on the Eyre Highway (1 unit = 1 km, zero P0 at the WA/SA border beside Border Village, about 65 m inside WA):

- `W[0..255]`: points k km west of P0 (UTC+8:45). `E[0..258]`: points k km east (SA time). `S[k] = E[k+3]` are the SUB/CMP points.
- The points are placed by Google's own distances: OSRM supplies only the road shape, and Google checkpoints every 25 km agree to within 1 m.
- **ADD(A, B):** driving route `W[A] → E[B]`. Distance = (A + B) km. The result wraps at 256, and C is set when the sum is above 255.
- **SUB(A, B) / CMP(A, B):** route `S[A] → S[B]`. Distance = |A − B| km. The sign comes from Google's first maneuver: "Head west" means A > B, and "Head east" means A < B, which sets N; the result is the 8-bit two's complement. Zero (Z) is Google's "could not calculate directions" when origin = destination. CMP returns SUB's flags.
  - SUB avoids P0 because westbound routes cannot stop there: Google loops 12 km through Eucla, west of the WA quarantine checkpoint.
  - Where Google gives no compass heading ("Head toward Koonalda Rd"), SUB takes the sign from the reverse route.
- **Reading Google honestly:**
  - Exact metres come from Google's directions payload and must match the displayed km text, the request's coordinates and a 1 s stable reading.
  - Routes on other roads, or with any turn (a detour), are rejected.
  - A reading more than 0.3 unit from a whole number is AMBIGUOUS: retry once, then error. Errors never produce values.
- **Sync behaviour:**
  - SYNC: both windows load the route after `about:blank` and must agree, otherwise DESYNC and reload, up to 2 times. About 4–5 s per op.
  - ASYNC: one window, no wait, about 0.6 s. Stale reads are flagged as `stale_suspected`.
- **Measured accuracy (live):**
  - 30/30 calibration routes are correct, worst error 5 m.
  - 7/7 smoke cases are correct.
  - SUB/CMP with both operands in the two "Head toward" stretches returns AMBIGUOUS, about 0.1% of pairs.
- **Backups:** `--replay` serves recorded tapes when the Wi-Fi fails. `--osrm` is labelled "OSRM (not Google)". `--fake` is for dashboard work.
- **Flag mapping (resolved):** ISA v1 uses the ALU's flags unchanged: `N` is SUB/CMP's borrow (A < B) and `C` is ADD's carry.

### 4.4 Hard Drive (Persistent Block Storage) — Lichess Studies API (LICHESS_HDD)

- **Protocol:** Lichess Studies API over HTTPS. It needs one account and one personal token with `study:read` and `study:write`.
- **Geometry:**
  - **Drive:** one private study.
  - **Sectors:** one chapter (game) per sector. A study has up to 64 chapters, so the drive has at most 63 sectors.
  - **Calls:**
    - Write a sector in place: `POST /api/study/{id}/{chapter}/moves`.
    - Read the whole drive in one request: `GET /api/study/{id}.pgn`.
- **Encoding:**
  - At each position, list the legal moves that don't end the game (no checkmate, stalemate, threefold repetition, 50-move rule or insufficient material), sorted by UCI.
  - With `n` safe moves, a move carries `floor(log2 n)` bits. The measured average is 3.3–3.8 bits per half-move.
- **Sector record:** `seq(2) | length(1) | next(1) | checksum(1) | payload(≤48)`. One sector holds one Spotify memory bank, and `next` chains sectors into files.
- **Limits (measured):**
  - Lichess silently cuts a chapter off at 600 half-moves, and the checksum catches the damage.
  - Capacity is about 3 KB per study (63 × 48 bytes).
  - At most 1 request per second, with a 60 s back-off on HTTP 429.
- **Sync behaviour:**
  - **SYNC:** a write increments the sector's `seq`, then re-reads until Lichess serves that `seq` (the read-after-write barrier). Stale reads are counted.
  - **ASYNC:** the write returns immediately into a store buffer, and a later barrier waits for it.
- **Role in ISA v1:** memory-mapped at 0x22 (sector) and 0x23 (data), and reachable with `DSK Rd, mode`. It can also boot and save programs.
- **Implementation:** `chessdisk/`, tested live. It still needs moving to `components/disk_lichess` behind an HTTP service on port 8004.

### 4.5 Input Controller — Twitch Live Chat (TWITCH_IN)

- **Protocol:**
  - Twitch IRC over TLS (`irc.chat.twitch.tv:6697`), with an anonymous read-only login (`justinfanNNNNN`) and the `twitch.tv/tags` capability.
  - No account, key or daily quota is needed. Viewers need a Twitch account to type.
- **What viewers type:**
  - **Maths** such as `1+1` or `what's 7 + 2 - 4?` is compiled into a program (currently v0.1 code, `LOADI 7, ADDI 2, SUBI 4, OUT, HALT`; to be ported to ISA v1). This is translation, not calculation: the CPU and the Maps ALU work out the answer. Numbers are 0–255, only `+` and `-` are supported, and a job has at most 8 terms, so it fits in one memory bank.
  - **`!in N`** queues the byte N for the `IN` instruction.
  - **`!run`, `!pause`, `!step`, `!reset`, `!skip`** are control commands, accepted only from the broadcaster and moderators.
- **Signalling:**
  - Jobs, input bytes and controls are kept in bounded queues.
  - `IN` in SYNC waits for a fresh byte. In ASYNC it returns the last latched value at once and flags it as stale if it was already read.
  - A waiting byte is the IRQ: the control unit mirrors the latch status into FLAGS bit 3.
- **Out-of-sync handling:**
  - Messages seen twice after a reconnect are dropped.
  - Chat from before start-up is skipped. There's a 5 s allowance for the gap between Twitch's clock and ours.
  - Each message's lateness is logged.
  - Each viewer has a cooldown.
  - Full queues refuse new items rather than growing.
- **Status:**
  - The `chatinput/` library is tested live. Messages reach the program in under 1 s, and jobs run from the Lichess drive.
  - The HTTP service on port 8005, `--record`/`--replay` and the move to `components/input_twitch` are still to do.
- **Alternatives:**
  - **YouTube live chat:** gRPC `streamList`, in `chatinput/youtube.py`. It costs 5 quota units per connection out of 10,000 a day.
  - **Webcam barcode scanner:** Code-128 or EAN codes, decoded with pyzbar or OpenCV, with the same queue and IRQ behaviour.

### 4.6 Output GPU & Verification — Strava API + Small ML Readout

- **Protocol:** OAuth 2.0 HTTPS `POST https://www.strava.com/api/v3/uploads` (`data_type="gpx"`), paired with immediate WebSocket broadcast of the raw GPX polyline to the local visualizer.

Rendering Pipeline:

1. Writing an 8-bit value to MMIO 0x21 selects vector stroke coordinates (digits 0–9 or Quick, Draw! glyphs) projected onto a fixed Cambridge map bounding box.
2. Each generated .gpx file receives a unique, monotonically incremented synthetic UTC start timestamp (+2 hours per write) so Strava never rejects uploads as duplicates.
3. **ML Optical Readout:** The resulting GPS polyline (including out-of-sync waypoint teleports in ASYNC mode) is rasterized to a 28x28 grayscale bitmap and classified locally by a lightweight 2-layer CNN (MNIST / Quick, Draw!). The dashboard displays both the live Strava route and the ML model's predicted output + confidence score.

### 4.7 Motherboard Visualizer (Real-Time Telemetry Dashboard)

- **Protocol:** WebSocket client on the control unit's `ws://localhost:8000/ws`, served at `http://localhost:8000/`.

Live Component Tiles:

- Wikipedia Clock oscilloscope (jitter waveform + latest triggering article)
- Google Calendar decoder grid (selected cell, micro-op stream, trace lane)
- Spotify ROM & RAM live track grid (highlights active reads/writes + optional live audio playback)
- Google Maps ALU live Leaflet/Maps route panel (animates `W[A] -> E[B]` legs per op)
- Lichess 2D chessboard animating disk sectors + Stockfish integrity readout
- Strava GPX route map + live 28x28 CNN classification readout
- Master SYNC vs. ASYNC (Out-of-Sync) toggle and live Clock Skew / Stale-Read error counters.
