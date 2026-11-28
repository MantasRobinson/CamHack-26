# The Out-of-Sync Computer

CamHack 2026 · Theme: "Out of Sync"

## The idea

We're building a working computer whose parts are everyday apps. Its hard drive is chess, its program is a Spotify playlist, its clock is Wikipedia and its output is as runs on Strava. It runs real programs, like Fibonacci, one slow instruction at a time.

The rule: our code only moves data between apps. It never computes anything itself. Every bit of real work happens inside a misused app.

## How it relates to "Out of Sync"

None of these apps were designed to agree with each other on time or state. Each one has its own speed, delays, caching and rate limits, so the computer is permanently out of sync with itself. Making it compute correctly anyway is the core engineering challenge.

It fits the theme on three levels:

- The parts are out of sync with each other. Every part runs on a different app with a different speed and delay, much like separate clock domains in a real chip.
- Some parts only work because they're out of sync. The RAM is delay-line memory: data exists only while Slack messages are waiting to be delivered. The clock speeds up and slows down with global Wikipedia activity.
- We solve the same desync problems real CPU designers face, including stale reads, race conditions, cache coherence and clock skew, using absurd materials.

| Part | App |
|------|-----|
| Hard Drive | Lichess |
| Memory | Spotify |
| ALU | Google Maps |
| Output | Strava |
| Input | YouTube livestream or barcode |
| Control Unit | n8n |
| Clock | Wikipedia |

# System Architecture Specification (OoS-8)

## 1. Machine Overview & Word Geometry

- **Architecture Name:** OoS-8 (8-Bit Out-of-Sync General-Purpose Computer)
- **Data Word Size:** 8 bits (0x00 to 0xFF, unsigned 0–255)
- **Address Bus Width:** 8 bits (0x00 to 0xFF, 256 addressable locations; default active RAM bank is 32 bytes for single-request Spotify API efficiency)
- **Instruction Format:** Fixed-width 16-bit instructions (2 bytes per instruction, stored in a dedicated Program ROM Spotify playlist)
  - Byte 0: `[4-bit OPCODE][4-bit DST_REG]`
  - Byte 1: `[8-bit SRC_ADDR / IMMEDIATE]`
- **Core Architectural Rule:** Glue code (n8n + thin protocol adapters) only performs format transcoding and API routing. It performs zero arithmetic, zero persistent state storage, and zero internal clock generation.

### Memory Map (8-Bit Address Space)

| Address Range | Size | Mapped Hardware / Platform | Access | Purpose |
|---------------|------|----------------------------|--------|---------|
| 0x00 – 0x03 | 4 bytes | Spotify RAM Playlist (Zero-Page) | R/W | General-Purpose Registers R0, R1, R2, R3 |
| 0x04 | 1 byte | Spotify RAM Playlist (Zero-Page) | R/W | Program Counter (PC) |
| 0x05 | 1 byte | Spotify RAM Playlist (Zero-Page) | R/W | Stack Pointer (SP, grows downward from 0x1F) |
| 0x06 | 1 byte | Spotify RAM Playlist (Zero-Page) | R/W | Status Flags Register (bit 0 = Z, bit 1 = N/Borrow, bit 2 = C/Overflow, bit 3 = IRQ) |
| 0x07 | 1 byte | Spotify RAM Playlist (Zero-Page) | R/W | Scratch / Accumulator (ACC) |
| 0x08 – 0x1F | 24 bytes | Spotify RAM Playlist (Main Bank) | R/W | General-Purpose Random-Access Memory (variables, arrays, call stack) |
| 0x20 | 1 byte | Barcode Scanner (MMIO) | R | Input Data Register (latched 8-bit value from scanned barcode) |
| 0x21 | 1 byte | Strava + ML GPU (MMIO) | W | Output Port (writing a byte dispatches a GPX render + ML classification) |
| 0x22 – 0x23 | 2 bytes | Lichess Hard Drive Controller (MMIO) | R/W | 0x22 = Disk Sector/Game ID, 0x23 = Disk Data Byte |

### General-Purpose Instruction Set (ISA)

Because ADD, SUB, CMP, conditional jumps, and indirect/direct RAM access are all supported, the machine is Turing-complete and can execute any general-purpose 8-bit program (not just Fibonacci).

| Opcode | Mnemonic | Operands | Operation |
|--------|----------|----------|-----------|
| 0x0 | NOP | — | No operation (consumes 1 Wikipedia clock cycle) |
| 0x1 | LDI | Rd, imm8 | Load 8-bit immediate value into register Rd |
| 0x2 | LD | Rd, addr8 | Load byte from RAM/MMIO address addr8 into Rd |
| 0x3 | ST | Rs, addr8 | Store byte from register Rs into RAM/MMIO address addr8 |
| 0x4 | LDP | Rd, Rs | Indirect Load: Rd = RAM[Rs] (enables arrays, pointers, and stack pop) |
| 0x5 | STP | Rd, Rs | Indirect Store: RAM[Rd] = Rs (enables arrays, pointers, and stack push) |
| 0x6 | ADD | Rd, Rs | Rd = MapsALU_ADD(Rd, Rs); updates Z and C flags |
| 0x7 | SUB | Rd, Rs | Rd = MapsALU_SUB(Rd, Rs); updates Z and N flags |
| 0x8 | CMP | Rd, Rs | Computes MapsALU_SUB(Rd, Rs) and sets Z and N flags without modifying Rd |
| 0x9 | JMP | addr8 | Unconditional jump: PC = addr8 |
| 0xA | JZ | addr8 | Branch if Zero flag (Z == 1): PC = addr8 |
| 0xB | JN | addr8 | Branch if Negative/Less-Than flag (N == 1): PC = addr8 |
| 0xC | IN | Rd | Read latched 8-bit value from Barcode MMIO (0x20) into Rd |
| 0xD | OUT | Rs | Write Rs to Strava GPU MMIO (0x21) |
| 0xE | DSK | mode, Rs | Read/write byte Rs to Lichess Hard Drive sector |
| 0xF | HLT | — | Halt execution until reset |

## 2. General-Purpose RAM Design (Spotify Web API)

### Encoding Scheme: 16-Track Nibble-Pair LUT

Define a fixed, immutable Lookup Table (LUT) of 16 distinct Spotify Track URIs representing 4-bit hex nibbles 0x0 through 0xF.

Every 8-bit byte at memory address `addr` occupies two adjacent playlist slots:

- High Nibble (bits 7–4): Playlist index `2 * addr`
- Low Nibble (bits 3–0): Playlist index `2 * addr + 1`

A 32-byte RAM bank (0x00–0x1F) is a 64-track Spotify playlist. Because Spotify returns and accepts up to 100 tracks per single API request, an entire 32-byte (or up to 50-byte) bank fits inside 1 HTTP GET and 1 HTTP PUT with zero pagination overhead.

Why not 256 songs (1 track per byte)? A 16-track LUT is fast to curate, human-readable on screen, and lets judges audibly recognize hex nibbles when the RAM playlist is played over speakers.

### Harvard Split (ROM vs. RAM)

- **Playlist A (Program ROM):** Stores the program's 16-bit instructions (4 tracks per instruction: `[opcode, dst, hi_imm, lo_imm]`). Read-only during execution.
- **Playlist B (Main RAM + Zero-Page Registers):** Stores live registers (0x00–0x07) and general-purpose memory (0x08–0x1F).

### Memory Access Operations & Spotify API Safeguards

**Init / Reset (MEM_INIT):** `PUT /v1/playlists/{ram_playlist_id}/tracks` with 64 copies of `LUT[0x0]` (zero-fills all 32 bytes in one request).

**Random-Access Read (`READ(addr)`):**

1. Call `GET /v1/playlists/{ram_playlist_id}/tracks?fields=snapshot_id,items(track(uri))&offset={2*addr}&limit=2`.
2. Look up the two returned URIs in the inverse LUT to reconstruct `(hi << 4) | lo`.
3. Capture `snapshot_id` for coherence tracking.

**Random-Access Write (`WRITE(addr, byte)`):**

Critical Spotify API Trap: Do NOT use `DELETE /v1/playlists/{id}/tracks` by URI to overwrite a single slot, because Spotify removes all occurrences of that URI in the playlist (destroying every other byte sharing that nibble).

Safe Atomic Bank-Replace Protocol:

1. `GET /v1/playlists/{ram_playlist_id}/tracks?fields=snapshot_id,items(track(uri))` to fetch the 64-URI array.
2. Splice `LUT[byte >> 4]` into index `2 * addr` and `LUT[byte & 0x0F]` into index `2 * addr + 1`.
3. `PUT /v1/playlists/{ram_playlist_id}/tracks` with the updated 64-URI JSON array.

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
| `src` | string | Source subsystem ("WIKI_CLK", "N8N_CU", "SPOTIFY_ROM", "SPOTIFY_RAM", "MAPS_ALU", "LICHESS_HDD", "BARCODE_IN", "STRAVA_GPU") |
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

1. **Fetch:** Read PC from Spotify RAM 0x04; fetch 4 tracks (16-bit instruction) from Spotify ROM at offset = `4 * PC`.
2. **PC Advance:** Send `(PC, 1)` to Maps ALU ADD and write result back to 0x04 (preserves strict zero-math rule in n8n), or advance Spotify's native playback queue for sequential execution.
3. **Decode:** Route via n8n Switch node based on the 4-bit opcode (0x0–0xF).
4. **Execute & Writeback:** Dispatch operands to Maps ALU, Spotify RAM, Lichess Disk, or Strava GPU according to the opcode table.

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
- **Open question for the ISA owner:** [isa.md](isa.md) signals the SUB borrow in `C`, while this ALU signals A < B in `N` (and C = 0), as the opcode table above says. One of the two documents needs to change.

### 4.4 Hard Drive (Persistent Block Storage) — Lichess Bot API

- **Protocol:** HTTPS REST + NDJSON streaming (`https://lichess.org/api/bot/game/...`) using OAuth Bearer tokens for two freshly created BOT accounts (`POST /api/bot/account/upgrade`).

Bit Encoding (4 Bits per Half-Move / 1 Byte per Full Move):

- Generate all legal moves in deterministic lexicographical UCI order.
- **Safety Filter:** Remove any move resulting in checkmate, stalemate, or threefold repetition so arbitrary data never accidentally kills the disk.
- Encode each 4-bit nibble (0x0–0xF) as the move at index `nibble` in the filtered legal-move list (if fewer than 16 safe moves exist, emit escape index 0 and allocate a new continuation game).

Storage Geometry:

- 1 Lichess Game = 1 Disk Sector (holds ~32–40 bytes across 32–40 full moves).
- Append-only write (`POST /api/bot/game/{gameId}/move/{uci}`); reading replays the game's move stream (`GET /api/bot/game/stream/{gameId}`) to recover stored bytes. Resignation = EOF.

### 4.5 Input Controller — Webcam Barcode Scanner

- **Protocol:** Local browser (html5-qrcode) or Python (pyzbar) sending decoded payloads via HTTP `POST /irq/input` to n8n.

Bit Mapping:

- Standard retail EAN-13/UPC-A barcodes (snacks/drinks at the table) map their trailing digits (`digits % 256` or direct 2-digit BCD) to an 8-bit data byte.
- Custom printed Code-128 barcodes encode raw hex bytes (0x00–0xFF) directly for deterministic program input.

**Signaling:** Latches the 8-bit value into MMIO register 0x20 and sets the IRQ bit (bit 3) in FLAGS (0x06) until cleared by an IN instruction.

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
