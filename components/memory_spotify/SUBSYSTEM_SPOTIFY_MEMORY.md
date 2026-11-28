# Spotify Pure-RAM Subsystem (`memory_spotify`)

Runtime, flat byte-addressable RAM service backed by a Spotify playlist for the external OOS-8 CPU and control unit.
Every 8-bit byte at address `addr` is stored as a pair of Spotify track URIs representing its high and low hex nibbles.

*(Note: `oos8_asm.py`, `countdown.asm`, and `programs/` are standalone test/demo utilities only; at runtime this subsystem acts purely as byte-addressable RAM for the external CPU and other components.)*

---

## 1. Revised Pure-RAM Specification (Spotify 2026 Web API)

### Encoding Scheme: 16-Track Nibble-Pair LUT (`lut.json`)

- `lut.json` holds a fixed, bijective 16-entry array of distinct Spotify Track URIs representing hex nibbles `0x0`–`0xF`.
- **Address Mapping:** Every 8-bit byte at memory address `addr` occupies two adjacent playlist slots:
  - High nibble (bits 7–4): playlist index `2 * addr`
  - Low nibble (bits 3–0): playlist index `2 * addr + 1`
- **Bank Geometry & Architecture:**
  - **Flat Pure RAM (`MEMORY_LAYOUT=unified`, default):** A single playlist acts as flat, byte-addressable RAM (`0x00`–`0x2F` = 48 bytes / 96 tracks by default, matching 48-byte disk sectors; configurable `2..50` via `BANK_SIZE`, e.g., `32` bytes / 64 tracks, plus optional Bank 1 via `SPOTIFY_RAM_BANK1_PLAYLIST_ID`).
  - **No Zero-Page Partition:** All addresses `0x00..bank_size-1` are uniform general-purpose RAM (registers live in the external CPU/control unit).
  - **Static Lookup Tables (Zero Runtime Math):** `spotify_mem.py` precomputes static tables (`BYTE_TO_TRACKS`, `TRACKS_TO_BYTE`, `BYTE_TO_HEX`, `ADDR_TO_SLOTS`, `ADDR_NEXT`) at startup from `lut.json` so runtime reads/writes perform zero bitwise/arithmetic operations.

### Memory Access Operations & Spotify 2026 API Safeguards

- **Endpoint Compliance (2026):** Always uses `/v1/playlists/{id}/items` (never the deprecated `/tracks` endpoint) and reads `entry["item"]` (falling back to `entry["track"]`).
- **Init / Reset (`POST /mem/init`):** `PUT /v1/playlists/{ram_playlist_id}/items` with `2 * bank_size` copies of `LUT[0x0]` (zero-fills the entire bank in one request).
- **Targeted Random-Access Read (`GET /mem/{addr}`):**
  1. Calls `GET /v1/playlists/{ram_playlist_id}/items?offset={2*addr}&limit=2` (fetches only the 2 tracks for `addr`).
  2. Looks up `(hi_uri, lo_uri)` in `TRACKS_TO_BYTE` to decode the byte.
  3. Captures `snapshot_id` (falling back to `GET /v1/playlists/{ram_playlist_id}?fields=snapshot_id` if omitted by `/items`) for `stale_read` coherence tracking.
- **Safe Atomic Bank-Replace Write (`PUT /mem/{addr}`):**
  - Never uses `DELETE` by track URI (which deletes every matching nibble song across the whole playlist).
  1. `GET /v1/playlists/{ram_playlist_id}/items?limit=100&offset=0` to fetch the bank URI array.
  2. Splice `BYTE_TO_TRACKS[value]` into indices `2 * addr` and `2 * addr + 1`.
  3. `PUT /v1/playlists/{ram_playlist_id}/items` with the full updated URI array.
- **Coherence Modes (`SYNC` vs. `ASYNC`) & Failover:**
  - `SYNC`: Holds a per-bank write lock around RMW and polls `snapshot_id` after `PUT` until it advances.
  - `ASYNC`: Skips the write lock and barrier, exposing authentic Spotify eventual-consistency `stale_read: true` reads and concurrent RMW lost updates.
  - **1-Switch Mock & 429 Failover:** `MOCK_MODE=true` uses an in-memory bank with simulated CDN lag; live HTTP `429 QUOTA_EXCEEDED` automatically fails over to mock mode with identical JSON schemas.

---

## 2. Optional Test / Demo ISA Reference (`oos8_asm.py`, Standalone Only)

Every instruction is fixed 2 bytes: `[opcode][operand]` (`PC` advances by 2 per instruction; 0-operand instructions encode `operand = 0x00`).

| Opcode | Mnemonic | Class | Operands | Meaning |
|---|---|---|---|---|
| `0x00` | `HALT` | `CONTROL` | — | Stop execution |
| `0x01` | `LOAD x` | `MEMORY` | `addr` | `A = M[x]` |
| `0x02` | `LOADI x` | `MEMORY` | `imm` | `A = x` |
| `0x03` | `STORE x` | `MEMORY` | `addr` | `M[x] = A` |
| `0x0F` | `NOP` | `CONTROL` | — | No operation |
| `0x10` | `ADD x` | `ALU` | `addr` | `A = A + M[x]` (`Z, C`) |
| `0x11` | `ADDI x` | `ALU` | `imm` | `A = A + x` (`Z, C`) |
| `0x12` | `SUB x` | `ALU` | `addr` | `A = A - M[x]` (`Z, C`) |
| `0x13` | `SUBI x` | `ALU` | `imm` | `A = A - x` (`Z, C`) |
| `0x20` | `JMP x` | `BRANCH` | `addr` | `PC = x` |
| `0x21` | `JZ x` | `BRANCH` | `addr` | If `Z`: `PC = x` |
| `0x22` | `JNZ x` | `BRANCH` | `addr` | If not `Z`: `PC = x` |
| `0x23` | `JC x` | `BRANCH` | `addr` | If `C`: `PC = x` |
| `0x30` | `IN` | `IO` | — | Read input byte into `A` |
| `0x31` | `OUT` | `IO` | — | Output `A` |

### `countdown.asm` Byte Layout (16 bytes)

```text
0x00: 01 0E   ; LOAD five   (five = 0x0E)
0x02: 31 00   ; loop: OUT
0x04: 12 0F   ; SUB one     (one  = 0x0F)
0x06: 21 0A   ; JZ done     (done = 0x0A)
0x08: 20 02   ; JMP loop    (loop = 0x02)
0x0A: 31 00   ; done: OUT
0x0C: 00 00   ; HALT
0x0E: 05      ; five: .byte 5
0x0F: 01      ; one:  .byte 1
```

Assembling & flashing:

```bash
python oos8_asm.py countdown.asm --out rom.json
python oos8_asm.py countdown.asm --flash   # auto-refreshes token from .env
```

---

## 3. Environment Variables (`.env`)

Place credentials in `components/memory_spotify/.env` (or repo root `.env`). Never commit `.env`.

| Variable | Default | Description |
|---|---|---|
| `SPOTIFY_CLIENT_ID` | — | Spotify application Client ID |
| `SPOTIFY_CLIENT_SECRET` | — | Spotify application Client Secret |
| `SPOTIFY_REFRESH_TOKEN` | — | OAuth refresh token (from `get_spotify_token.py`) |
| `SPOTIFY_RAM_PLAYLIST_ID` | — | 22-char playlist ID for RAM (and unified ROM+RAM) |
| `SPOTIFY_ROM_PLAYLIST_ID` | — | 22-char playlist ID for ROM when `MEMORY_LAYOUT=split` |
| `SPOTIFY_RAM_BANK1_PLAYLIST_ID` | — | Optional second RAM playlist mapping addresses `0x30`–`0x5F` |
| `MEMORY_LAYOUT` | `unified` | `unified` (single RAM playlist) or `split` (Harvard ROM + RAM) |
| `BANK_SIZE` | `48` | Active memory bank size in bytes (`2..50`, 96 tracks default) |
| `MOCK_MODE` | `false` | `true` uses in-memory 96-slot track array with simulated CDN lag |
| `SYNC_MODE` | `SYNC` | Initial coherence mode (`SYNC` or `ASYNC`) |
| `MIN_REQUEST_INTERVAL_MS` | `350` | Minimum spacing between live Spotify API calls |
| `SPOTIFY_DAILY_QUOTA_BUDGET` | `1000` | Estimated 24h rolling Spotify API call budget for `/player` meter |
| `MOCK_CDN_LAG_MS` | `150` | Simulated CDN lag (ms) for `MOCK_MODE` in `ASYNC` |
| `LISTEN_COOLDOWN_S` | `3.0` | Cooldown seconds protecting `/listen/{addr}` |
| `TELEMETRY_URL` | `http://localhost:8080/emit` | Best-effort Canonical Bus Frame webhook |
| `SPOTIFY_MEM_PORT` | `5001` | Uvicorn listening port |

Copy `.env.example` to `.env` to configure a new machine safely.

Start the service on Windows:

```powershell
.\start_mem.ps1          # Live Spotify mode (port 5001)
.\start_mem.ps1 -Mock    # In-memory MOCK_MODE=true
```

Or launch Uvicorn directly:

```bash
uvicorn spotify_mem:app --host 0.0.0.0 --port 5001
```

---

## 4. HTTP Endpoints & `curl` Examples

### `GET /health`
Returns service mode, layout, mock/failover status, bank size, monotonic `seq`, `stale_read_count`, and estimated 24h `quota` metrics (`calls_24h`, `budget_24h`, `remaining_est`, `pct_remaining`, `retry_after_s`).
```bash
curl http://localhost:5001/health
```

### `POST /mode`
Switch coherence mode between `SYNC` (locked RMW + `snapshot_id` barrier) and `ASYNC` (no lock, no barrier).
```bash
curl -X POST http://localhost:5001/mode \
  -H "Content-Type: application/json" \
  -d '{"sync_mode": "SYNC"}'
```

### `POST /mem/init`
Zero-fills all 48 bytes (96 tracks of `LUT[0x0]`).
```bash
curl -X POST http://localhost:5001/mem/init
```

### `POST /mem/flash`
Flashes `{"bytes": [...]}` (or an entire `rom.json` payload), zero-padded to 48 bytes, in one atomic `PUT`.
```bash
curl -X POST http://localhost:5001/mem/flash \
  -H "Content-Type: application/json" \
  -d '{"bytes": [1, 14, 49, 0, 18, 15, 33, 10, 32, 2, 49, 0, 0, 0, 5, 1]}'
```

### `GET /fetch/{pc}`
Reads the 2-byte instruction `[pc, pc+1]` (4 tracks) and decodes opcode metadata.
```bash
curl http://localhost:5001/fetch/0
```
Response:
```json
{
  "pc": 0,
  "opcode": 1,
  "operand": 14,
  "mnemonic": "LOAD",
  "op_class": "MEMORY",
  "raw_bytes": [1, 14],
  "tracks": ["spotify:track:...", "..."],
  "snapshot_id": "...",
  "seq": 2,
  "failover_mock": false
}
```

### `GET /mem/{addr}`
Reads 1 byte (2 tracks) at `addr`. Reports `stale_read: true` when Spotify's CDN returns an older `snapshot_id` than the last write.
```bash
curl http://localhost:5001/mem/14
```

### `PUT /mem/{addr}`
Writes 1 byte (`0..255`) via atomic full-bank `GET` → splice → `PUT` and increments monotonic `seq`.
```bash
curl -X PUT http://localhost:5001/mem/14 \
  -H "Content-Type: application/json" \
  -d '{"value": 4}'
```

### `GET /mem/dump`
Returns all 48 decoded bytes, hex strings, track URIs, `snapshot_id`, and `seq` in a single `GET`. Pass `?cached=true` to decode from the server's in-memory track cache with zero Spotify API calls.
```bash
curl http://localhost:5001/mem/dump
```

### `POST /listen/{addr}`
Starts Spotify playback at playlist offset `2 * addr` (protected by a 3-second cooldown; returns HTTP `429` if called too frequently). Accepts an optional `device_id` query parameter or JSON body `{"device_id": "..."}` to target the browser Web Playback SDK device.
```bash
curl -X POST "http://localhost:5001/listen/0?device_id=YOUR_SDK_DEVICE_ID"
```

### `GET /player`, `GET /lut/metadata`, & `GET /player/token`
- `GET /player`: Serves the zero-build dark-mode Live RAM Visualizer & Audio Player (`static/ram_player.html`) featuring a dual album-cover RAM mosaic, 8-bit LED indicators, Last-Write Spotlight, write-flash animations, Web Audio Chiptune Chimes (`0x0`–`0xF`), embedded Spotify Web Playback SDK support, an estimated 24h Spotify API quota meter, and zero-API idle polling (`GET /health` every 1.0s, fetching `/mem/dump?cached=true` only when `seq` advances).
- `GET /lut/metadata`: Returns track titles, artists, and album art for all 16 `lut.json` tracks (cached once via individual `GET /v1/tracks/{id}` calls in live mode; mock titles in `MOCK_MODE`).
- `GET /player/token`: Returns only the short-lived `access_token` needed by the browser Web Playback SDK (never exposes `SPOTIFY_CLIENT_SECRET` or `SPOTIFY_REFRESH_TOKEN`).

### 256-Byte Spec Compatibility & Clean Bounds Handling
While the OOS-8 ISA specifies a 256-byte address space (`0x00`–`0xFF`), the default single-request Spotify playlist bank holds 48 bytes (`0x00`–`0x2F`, 96 tracks) so every bank read/write completes in one HTTP request. Any access to `addr >= active_limit` returns a structured HTTP `400` JSON error (`ADDRESS_OUT_OF_RANGE` / `PC_OUT_OF_RANGE`) reporting `bank_size`, `active_limit`, and `spec_address_space: 256`. Configuring `SPOTIFY_RAM_BANK1_PLAYLIST_ID` transparently maps `0x30`–`0x5F` onto a second playlist.

---

## 5. Sample Programs (`programs\`), `lut_tool.py`, & Live Smoke Test

### Sample OOS-8 v0.1.1 Programs (`programs\`)
All sample programs fit comfortably within the 48-byte bank (`0x00`–`0x2F`):
- `programs\fibonacci.asm`: Outputs `1, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233` using RAM variables and halts via `JC done` before 8-bit overflow.
- `programs\add_inputs.asm`: Reads two bytes via `IN`, adds them with `ADD`, outputs via `OUT`, and `HALT`s.
- `programs\countdown_input.asm`: Reads starting value from `IN`, outputs countdown to `0`, and `HALT`s.

### Customizing Nibble Songs (`lut_tool.py`)
```powershell
.\.venv\Scripts\python.exe lut_tool.py --list
.\.venv\Scripts\python.exe lut_tool.py --set 0xF "https://open.spotify.com/track/2takcwOaAZWiXQijPHIx7B"
.\.venv\Scripts\python.exe lut_tool.py --from-playlist "https://open.spotify.com/playlist/YOUR_PLAYLIST_ID"
```
`lut_tool.py` validates Spotify track/playlist URLs and URIs, rejects duplicate songs across nibbles so inverse byte decoding never breaks, and supports populating all 16 nibbles from the first 16 unique tracks of any Spotify playlist via `/v1/playlists/{id}/items`.

### Live Visualizer Demo Driver (`demo_ram_writes.py`)
Drive live RAM writes to watch `/player` flash and play audio in real time:
```powershell
.\.venv\Scripts\python.exe demo_ram_writes.py --mode fib --loop
.\.venv\Scripts\python.exe demo_ram_writes.py --mode countdown
.\.venv\Scripts\python.exe demo_ram_writes.py --mode sweep
.\.venv\Scripts\python.exe demo_ram_writes.py --mode async-race
```

### Live End-to-End Smoke Test (`test_live_spotify.py`)
With the server running in live mode (`.\start_mem.ps1`):
```powershell
.\.venv\Scripts\python.exe test_live_spotify.py --base-url http://127.0.0.1:5001
```
Verifies `/health` (`mock_mode=false`), `/mem/init`, flashing `countdown.asm`, `/fetch/0`, `PUT /mem/16` + `GET /mem/16` (`seq` increment), and `/mem/dump` integrity (with actionable 401/403/404/429 diagnostics).

---

## 6. n8n Control Unit Integration Guide

1. **Fetch Instruction:** On each Wikipedia clock edge, n8n calls `GET http://localhost:5001/fetch/{{pc}}`.
   - Use `op_class` (`CONTROL`, `MEMORY`, `ALU`, `BRANCH`, `IO`) and `mnemonic` to route in the Switch node.
   - Use `operand` as the target address (`LOAD`, `STORE`, `ADD`, `SUB`, `JMP`, `JZ`, `JNZ`, `JC`) or immediate (`LOADI`, `ADDI`, `SUBI`).
2. **Data Memory Read / Write:**
   - `LOAD x` / `ADD x` / `SUB x`: call `GET http://localhost:5001/mem/{{operand}}` and read `value`.
   - `STORE x`: call `PUT http://localhost:5001/mem/{{operand}}` with `{"value": A}`.
3. **Using `seq` & Memory Barriers:**
   - Every write (`/mem/init`, `/mem/flash`, `PUT /mem/{addr}`) increments the monotonic `seq` integer and returns `{snapshot_id, seq}`.
   - In `SYNC` mode, `spotify_mem.py` holds a write lock around Read-Modify-Write and polls Spotify until `snapshot_id` advances before returning, ensuring subsequent `GET /mem/{addr}` or `GET /fetch/{pc}` sees the committed byte (`stale_read: false`).
   - n8n should record `expected_seq = response.seq` after a write and verify subsequent reads return `seq >= expected_seq` (and `stale_read == false` in `SYNC` mode).
   - Switching to `POST /mode` with `{"sync_mode": "ASYNC"}` disables the lock and `snapshot_id` barrier so the Motherboard Visualizer can observe live stale reads (`stale_read: true`) and lost updates.

### Copy-Paste JSON Payloads for n8n HTTP Request Nodes

- **Set SYNC Mode** — `POST http://localhost:5001/mode`
  ```json
  { "sync_mode": "SYNC" }
  ```
- **Set ASYNC Mode** — `POST http://localhost:5001/mode`
  ```json
  { "sync_mode": "ASYNC" }
  ```
- **Initialize / Zero RAM** — `POST http://localhost:5001/mem/init` (empty body)
- **Flash `countdown.asm`** — `POST http://localhost:5001/mem/flash`
  ```json
  { "bytes": [1, 14, 49, 0, 18, 15, 33, 10, 32, 2, 49, 0, 0, 0, 5, 1] }
  ```
- **Write Accumulator `A` (`STORE x`)** — `PUT http://localhost:5001/mem/{{ $json.operand }}`
  ```json
  { "value": {{ $json.A }} }
  ```
