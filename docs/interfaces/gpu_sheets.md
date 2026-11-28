# `gpu_sheets` (`GPU_SHEETS`) interface contract

- **Bus name:** `GPU_SHEETS`
- **Role:** GPU. The FPGA renders, and Google Sheets shows the GPU's memory (command log, framebuffer, tile map) as a live mirror.
- **Port:** `8007` (`GPU_PORT`)
- **Implementation:** [components/gpu_sheets](../../components/gpu_sheets/)

```
CPU (control unit) ──POST /gpu──► GPU (FPGA over UART, or emulator): runs it at once
CPU ◄──POST /vram/read (SYNC)──── GPU tile memory
                                      │ publish, about once a second, one batched write
                                      ▼
                  Sheet "commands" tab (log) · "vram" tab (framebuffer) · "tiles" tab (tile map)
CPU ◄──POST /vram/read (ASYNC)─── Sheet "tiles" tab (stale by up to a publish)
```

The Sheet trails the GPU by about a second. That keeps the CPU's path free of Google's rate limit (about one request a second), so a game runs at CPU speed.

## Sheet layout

| Tab | Contents |
|---|---|
| `commands` | `seq \| op \| args \| status \| issued_ms \| done_ms \| note`. A log: every command the CPU sent is appended with its status (`done` or `error: …`) at the next publish. A row typed in by hand with status `queued` is run within about 5 s and marked. |
| `vram` | 64 × 52 cells, 16 px square, with no gridlines. Each cell's background colour is a pixel, from the 16-colour CGA palette. |
| `tiles` | 16 × 13 cells: the tile map, one tile byte per cell as hex text (`0x04`). Written at start-up and at every publish after a tile command, always from the GPU's tile memory. The CPU's `ASYNC` VRAM reads come from this tab. |

Google allows about 60 reads and 60 writes a minute per user, so the service makes at most about one request a second. A publish runs as soon as the picture changes (else every `--poll-s`, default 1 s, if anything changed) and writes the new log rows plus only the pixels and tile cells that changed since the last publish, in a single `batchUpdate` (the first one after start-up writes everything). Every 5 s one read picks up hand-typed rows. Each `ASYNC` `POST /vram/read` is one more read.

## Tile map (memory-mapped VRAM for the CPU)

- **CPU addresses 0x30..0xFF** are 208 tile bytes: 16 columns × 13 rows of square 4 × 4-pixel tiles, covering the whole 64 × 52 screen.
- **Address → tile:** high nibble `8..F` = row 0..7, low nibble = column 0..F. So moving one tile is ±`0x01` (left/right) or ±`0x10` (up/down).
- **`TILE addr v`** stores the byte in tile memory and paints the tile in that byte's colour. **`TFILL addr w h v`** does the same for a `w × h` block of tiles from `addr`, clipped at the map's right and bottom edges (no wrap).
- Painting follows the buffering mode like every other draw (`SYNC`: visible after `FLIP`). Tile memory itself changes at once. `CLEAR` and text scrolling don't change tile memory.
- **Tile byte → colour** (`TILE_COLOURS` in `gpu.py`, `tiles.mem` on the FPGA):

  | Byte | Meaning (Snake) | Colour |
  |---|---|---|
  | `0x00` | empty | 0 black |
  | `0x01` | body, heading right | 2 green |
  | `0xFF` | body, heading left | 10 light green |
  | `0x10` | body, heading down | 3 cyan |
  | `0xF0` | body, heading up | 11 light cyan |
  | `0x02` | head | 14 yellow |
  | `0x03` | food | 12 light red |
  | `0x04` | wall | 7 light grey |
  | anything else | – | 5 magenta |
- **Hand edits:** typing into a `tiles` cell changes what the CPU's next `ASYNC` read returns, but not the GPU's tile memory, the picture or `SYNC` reads, and the next publish after a tile command rewrites the tab. To change a tile live (say, drop a wall in the snake's path), add a row to the `commands` tab instead: op `TILE`, args `0x95,4`, status `queued` (seq may be blank), or type `TILE 0x95 4` in the viewer.

## Commands

| Op | Opcode | Args | Effect |
|---|---|---|---|
| `NOP` | 0x00 | – | nothing |
| `CLEAR` | 0x01 | colour | fill the screen and home the cursor |
| `PIXEL` | 0x02 | x, y, colour | one pixel |
| `LINE` | 0x03 | x0, y0, x1, y1, colour | Bresenham line |
| `RECT` | 0x04 | x, y, w, h, colour | filled rectangle |
| `CHAR` | 0x05 | x, y, code, colour | 5×7 glyph at a pixel position |
| `PUTC` | 0x06 | code | terminal-style: draw at the cursor and advance. Wraps after 10 characters; `0x0A` is a newline; scrolls after 3 rows. |
| `PUTN` | 0x07 | value | the byte's decimal digits at the cursor. Uses a 256-entry ROM, so there is no division. |
| `COLOR` | 0x08 | colour | foreground colour for `PUTC`/`PUTN` (default 14, yellow) |
| `CURSOR` | 0x09 | x, y | move the text cursor (in pixels) |
| `FLIP` | 0x0A | – | present the back buffer (double buffering) |
| `TILE` | 0x0B | addr, value | store a tile byte (addr 0x30..0xFF) and paint the tile |
| `TFILL` | 0x0C | addr, w, h, value | fill a `w × h` block of tiles from `addr`, clipped at the edges |
| `TDUMP` | 0x0D | – | read back the 208 tile bytes (UART only) |
| `SETMODE` | 0x0E | 1 = double, 0 = single | set by `sync_mode` (UART only) |
| `DUMP` | 0x0F | – | read back the framebuffer (UART only) |

Out-of-sync behaviour:
- **`SYNC`:** double buffered. Drawing goes to the back buffer and nothing shows until `FLIP`. A `POST /gpu` returns once the GPU has run the command.
- **`ASYNC`:** single buffered. Every draw is visible as soon as it lands, so half-drawn frames (tearing) can appear. The POST also returns once the GPU has run the command.

## HTTP

### `POST /gpu`
```json
{"cycle_id": 7, "src": "N8N_CU", "dst": "GPU_SHEETS", "op": "PUTC", "data": "0x48", "sync_mode": "SYNC"}
```
- **`op`:** one of the command names above.
- **Arguments:** `args` is a list of bytes (hex strings or ints). If `args` is missing, `data` is the single argument.
- **200 reply:** the canonical frame with `src: "GPU_SHEETS"`, `error: null`, `replay` (true unless an FPGA is attached), and `gpu: {seq, row, status, frames, sheet_url}` (`row` is null: the log row is written at the next publish).
- **Errors:**
  - `400 INVALID_COMMAND`: an unknown op or a value that isn't a byte.
  - `400 BAD_ADDRESS`: a `TILE`/`TFILL` address outside 0x30..0xFF.
  - `502 GPU_ERROR`: the GPU rejected the command.

The CPU writes a tile with `{"op": "TILE", "args": ["0x95", "0x04"]}`.

### `POST /vram/read`
```json
{"cycle_id": 7, "src": "GCAL_CU", "dst": "GPU_SHEETS", "addr": "0x95", "sync_mode": "SYNC"}
```
- **200 reply:** the canonical frame with `op: "READ"`, `data` = the tile byte, `error: null`, and `replay` (true for the in-memory sheet).
- **`SYNC`:** reads the GPU's tile memory, so it always sees every earlier write. No Sheets request.
- **`ASYNC`:** reads the Sheet's `tiles` cell. A write that hasn't been published yet isn't there, so the read can return the old byte (a real stale read), and a hand edit shows up.
- **Errors:**
  - `400 BAD_ADDRESS`: `addr` outside 0x30..0xFF.
  - `502 BAD_TILE`: the cell doesn't hold a byte (someone typed something else into it).
  - `502 SHEETS_ERROR`: the Sheets API failed (`ASYNC` only).

### Other endpoints
- `POST /mode`: `{"sync_mode": "ASYNC"}`
- `GET /api/state`: framebuffer, tile map, palette, recent commands, stats.
- `GET /health`
- `GET /`: local viewer showing the same picture as the Sheet.

## FPGA UART protocol (for the hardware side)

- **Link:** 115200 baud, 8N1, through the board's USB-UART.

**Command, host to FPGA, 8 bytes:**
```
0xA5  opcode  a  b  c  d  e  checksum      checksum = (opcode + a + b + c + d + e) & 0xFF
```
Unused arguments are 0. Arguments are in the order shown in the table above.

**Ack, FPGA to host, 3 bytes:** `0x5A opcode status`. Status `0` = OK, `1` = unknown opcode, `2` = bad checksum, `3` = tile address not in 0x30..0xFF. The host waits up to 2 s.

**`DUMP` (0x0F):** after the command frame, the FPGA sends `64 × 52 / 2 = 1664` bytes, row by row with two pixels per byte (high nibble first, each a palette index 0–15). There is no ack for `DUMP`.

**`TDUMP` (0x0D):** after the command frame, the FPGA sends the 208 tile bytes in address order (0x30 first). There is no ack for `TDUMP`.

**Hardware to build:**
- a UART receiver, frame checker and command decoder
- the 5×7 font ROM: `components/gpu_sheets/src/gpu_sheets/font.py` holds the exact table
- a decimal ROM for `PUTN` (bytes 0–255 to ASCII digits)
- two 64×24×4-bit framebuffers (front and back) in block RAM
- a line unit using Bresenham's algorithm
- a text cursor with scrolling
- a 208-byte tile memory and a 256-entry tile colour ROM; `TILE`/`TFILL` paint through the rectangle unit
- optional: a VGA/HDMI scan-out of the front buffer

`GpuEmulator` in `gpu.py` is the reference behaviour: the FPGA should produce the same framebuffer for the same commands.
