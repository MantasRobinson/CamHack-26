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
| Control Unit | n8n |
| Clock | Wikipedia |

# System Architecture Specification (OoS-8)

## 1. Machine Overview & Word Geometry

- **Architecture:** OoS-8 v0.1, an 8-bit accumulator machine. The full instruction reference is [isa.md](isa.md), which is the single source of truth. The assembler is `components/memory_spotify/oos8_asm.py` (`cpu/asm.py` is equivalent).
- **Data word:** 8 bits, unsigned 0–255. Arithmetic wraps mod 256.
- **Registers:**
  - `A` (accumulator)
  - `PC` (program counter)
  - Flags `Z` (zero) and `C` (carry/borrow)
- **Instruction format:** fixed 16-bit instructions, 2 bytes each:
  - Byte 0: `[8-bit OPCODE]`. The high nibble is the class: `0x0_` memory, `0x1_` ALU, `0x2_` jump, `0x3_` I/O.
  - Byte 1: `[8-bit OPERAND]`, which is an address, an immediate value or a jump target. It is `0x00` when unused.
  - `PC` advances by 2 after every non-jump instruction.
- **Von Neumann memory:**
  - Program and data share one address space. This is the `memory_spotify` default, `MEMORY_LAYOUT=unified`.
  - The assembler places `.byte` data straight after the code.
  - A program is loaded by flashing its bytes with `POST /mem/flash`.
- **Core architectural rule:** glue code (n8n plus thin protocol adapters) only does format transcoding and API routing. It does no arithmetic, stores no persistent state and generates no internal clock.

### Memory Map (8-Bit Address Space)

| Address Range | Size | Mapped Hardware / Platform | Access | Purpose |
|---------------|------|----------------------------|--------|---------|
| 0x00 – 0x2C | 45 bytes | Spotify memory, bank 0 | R/W | Program and data (loaded with `POST /mem/flash`) |
| 0x2D | 1 byte | Spotify memory, bank 0 | R/W | `A`, the accumulator (proposed; n8n owner to confirm) |
| 0x2E | 1 byte | Spotify memory, bank 0 | R/W | `PC`, the program counter (proposed) |
| 0x2F | 1 byte | Spotify memory, bank 0 | R/W | `FLAGS`: bit 0 = Z, bit 1 = C (proposed) |
| 0x30 – 0x5F | 48 bytes | Spotify memory, bank 1 (optional) | R/W | More program and data (`SPOTIFY_RAM_BANK1_PLAYLIST_ID`) |

Notes on the memory map:
- **Registers:** they live in Spotify memory, so glue code keeps no state. Flashing a program zero-pads the bank, which also resets `A`, `PC` and `FLAGS` to 0.
- **No memory-mapped I/O:** input and output are the `IN` and `OUT` instructions, which the control unit routes to `TWITCH_IN` (port 8005) and `STRAVA_GPU` (port 8006).
- **The Lichess hard drive** has no instructions in v0.1. The control unit uses it to boot and save programs, which means copying a sector into Spotify memory, or memory into a sector (§4.4).

### General-Purpose Instruction Set (ISA)

| Opcode | Mnemonic | Effect | Flags | Routed to |
|--------|----------|--------|-------|-----------|
| 0x00 | HALT | Stop execution | – | control unit |
| 0x01 | LOAD x | A = M[x] | – | SPOTIFY_RAM read |
| 0x02 | LOADI x | A = x | – | control unit (copy) |
| 0x03 | STORE x | M[x] = A | – | SPOTIFY_RAM write |
| 0x0F | NOP | No operation (consumes 1 Wikipedia clock cycle) | – | – |
| 0x10 | ADD x | A = MapsALU_ADD(A, M[x]) | Z, C | MAPS_ALU |
| 0x11 | ADDI x | A = MapsALU_ADD(A, x) | Z, C | MAPS_ALU |
| 0x12 | SUB x | A = MapsALU_SUB(A, M[x]) | Z, C = borrow | MAPS_ALU |
| 0x13 | SUBI x | A = MapsALU_SUB(A, x) | Z, C = borrow | MAPS_ALU |
| 0x20 | JMP x | PC = x | – | control unit |
| 0x21 | JZ x | If Z: PC = x | – | control unit |
| 0x22 | JNZ x | If not Z: PC = x | – | control unit |
| 0x23 | JC x | If C: PC = x | – | control unit |
| 0x30 | IN | A = next input byte (waits in SYNC) | – | TWITCH_IN |
| 0x31 | OUT | Send A to the output | – | STRAVA_GPU |

- **Flags:** only ALU instructions change `Z` and `C`. `LOAD` and `IN` leave them unchanged, so to test a loaded value, use `SUBI 0` first.
- **Flag mapping from the Maps ALU:**
  - `ADD`/`ADDI`: copy the ALU's `Z` and `C` as they are.
  - `SUB`/`SUBI`: the ALU reports A < B in `N`. The control unit stores that bit as the ISA's `C` (borrow). This is a flag copy, not arithmetic.
- **Illegal opcodes:** any other opcode is an illegal instruction and halts the machine with an error. The ALU's `CMP` is not used by v0.1.

## 2. General-Purpose RAM Design (Spotify Web API)

### Encoding Scheme: 16-Track Nibble-Pair LUT

Define a fixed, immutable Lookup Table (LUT) of 16 distinct Spotify Track URIs representing 4-bit hex nibbles 0x0 through 0xF.

Every 8-bit byte at memory address `addr` occupies two adjacent playlist slots:

- High Nibble (bits 7–4): Playlist index `2 * addr`
- Low Nibble (bits 3–0): Playlist index `2 * addr + 1`

A 48-byte memory bank (0x00–0x2F) is a 96-track Spotify playlist (`BANK_SIZE=48`, which matches one Lichess disk sector). Spotify returns and accepts up to 100 tracks in one API request, so a whole bank (up to 50 bytes) fits in 1 HTTP GET and 1 HTTP PUT, with no pagination.

Why not 256 songs (1 track per byte)? A 16-track LUT is fast to curate, human-readable on screen, and lets judges audibly recognize hex nibbles when the RAM playlist is played over speakers.

### Memory Layout (Unified by Default)

- **`MEMORY_LAYOUT=unified` (default):** one playlist holds program, data and registers (§1 memory map). OoS-8 v0.1 is a von Neumann machine, so `LOAD five` reads a `.byte` placed after the code.
- **`MEMORY_LAYOUT=split`:** instructions go in a separate Program ROM playlist (4 tracks per 2-byte instruction: `[opcode hi, opcode lo, operand hi, operand lo]`), and data and registers stay in the RAM playlist.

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

All subsystems communicate through n8n (Self-Hosted Local) acting as the Control Unit and Bus Arbiter. Every subsystem sits behind a thin, stateless HTTP adapter (Node.js/Python) exposing a uniform REST interface, while every bus transaction is mirrored over a WebSocket telemetry bus (`ws://localhost:8080/telemetry`) to the live Motherboard Visualizer.

### Canonical Bus Frame Format (JSON over HTTP/REST & WebSocket)

Every data transfer across the PC uses this uniform envelope:

| Field | Type | Meaning |
|-------|------|---------|
| `cycle_id` | uint32 | Monotonic Wikipedia clock tick number |
| `bus_type` | string | "CLK" \| "ADDR" \| "DATA" \| "CTRL" \| "IRQ" |
| `src` | string | Source subsystem ("WIKI_CLK", "N8N_CU", "SPOTIFY_ROM", "SPOTIFY_RAM", "MAPS_ALU", "LICHESS_HDD", "TWITCH_IN", "BARCODE_IN", "STRAVA_GPU") |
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
- **Output Signal:** HTTP POST webhook into n8n carrying `{ cycle_id, article_title, delta_bytes, period_ms }`.
- **Sync Control:** In SYNC mode, n8n checks a `CPU_BUSY` lock and drops incoming Wikipedia ticks until the current instruction finishes (clock gating). In ASYNC mode, the lock is bypassed so overlapping Wikipedia bursts spawn simultaneous out-of-sync pipeline cycles.

### 4.2 Control Unit — n8n (Self-Hosted Local)

- **Protocol:** Local HTTP Webhooks (inbound from Clock & Input IRQ) + HTTP Request nodes (outbound to Subsystem Adapters) + WebSocket emitter (to Visualizer).

Fetch-Decode-Execute Pipeline (Per Clock Edge):

1. **Fetch:** read `PC` from Spotify memory (0x2E). `GET /fetch/{pc}` on `memory_spotify` returns the 2-byte instruction `[opcode, operand]`.
2. **PC Advance:** send `(PC, 2)` to Maps ALU ADD and write the result back to 0x2E. This keeps n8n free of arithmetic. A committed `NEXT_PC` lookup table is the faster fallback.
3. **Decode:** an n8n Switch node routes on the opcode's high nibble (memory, ALU, jump or I/O), then on the exact opcode.
4. **Execute & Writeback:**
   - **ALU:** send `A` and `M[x]` (or `x` for immediates) to `MAPS_ALU`. Write the result to `A` (0x2D) and the flags to `FLAGS` (0x2F), with SUB's `N` stored as `C`, as in §1.
   - **Jumps:** choose either `x` or the already-advanced `PC`, depending on the flag.
   - **`IN`:** `READ` from `TWITCH_IN`.
   - **`OUT`:** `RENDER` on `STRAVA_GPU`.
   - **`HALT`:** stop accepting clock edges until reset.
5. **Loading programs:** when the input sends a compiled chat program (§4.5), n8n flashes it with `POST /mem/flash`, which also resets the registers, and starts from `PC = 0`.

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
- **Flag mapping (resolved):** the ISA keeps SUB's borrow in `C`. The control unit copies this ALU's `N` (A < B) into `C` for SUB/SUBI, as described in §1.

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
- **Role in v0.1:** the boot and save device.
  - **Boot:** read a sector and flash it into Spotify memory.
  - **Save:** write the memory bank to a sector.
  - No instructions access the disk yet. v0.2 may add `DLOAD`/`DSTORE`.
- **Implementation:** `chessdisk/`, tested live. It still needs moving to `components/disk_lichess` behind an HTTP service on port 8004.

### 4.5 Input Controller — Twitch Live Chat (TWITCH_IN)

- **Protocol:**
  - Twitch IRC over TLS (`irc.chat.twitch.tv:6697`), with an anonymous read-only login (`justinfanNNNNN`) and the `twitch.tv/tags` capability.
  - No account, key or daily quota is needed. Viewers need a Twitch account to type.
- **What viewers type:**
  - **Maths** such as `1+1` or `what's 7 + 2 - 4?` is compiled into a program: `LOADI 7, ADDI 2, SUBI 4, OUT, HALT`. This is translation, not calculation: the CPU and the Maps ALU work out the answer. Numbers are 0–255, only `+` and `-` are supported, and a job has at most 8 terms, so it fits in one memory bank.
  - **`!in N`** queues the byte N for the `IN` instruction.
  - **`!run`, `!pause`, `!step`, `!reset`, `!skip`** are control commands, accepted only from the broadcaster and moderators.
- **Signalling:**
  - Jobs, input bytes and controls are kept in bounded queues.
  - `IN` in SYNC waits for a fresh byte. In ASYNC it returns the last latched value at once and flags it as stale if it was already read.
  - Every arrival is pushed to n8n as an IRQ (`POST /irq/input`).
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

- **Protocol:** WebSocket client listening on `ws://localhost:8080/telemetry` for every Canonical Bus Frame emitted by n8n.

Live Component Tiles:

- Wikipedia Clock oscilloscope (jitter waveform + latest triggering article)
- Spotify ROM & RAM live 64-slot track grid (highlights active reads/writes + optional live audio playback)
- Google Maps ALU live Leaflet/Maps route panel (animates `W[A] -> E[B]` legs per op)
- Lichess 2D chessboard animating disk sectors + Stockfish integrity readout
- Strava GPX route map + live 28x28 CNN classification readout
- Master SYNC vs. ASYNC (Out-of-Sync) toggle and live Clock Skew / Stale-Read error counters.
