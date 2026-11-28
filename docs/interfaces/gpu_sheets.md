# `gpu_sheets` (`GPU_SHEETS`) interface contract

- **Bus name:** `GPU_SHEETS`
- **Role:** GPU. Google Sheets holds the GPU's memory (command buffer and VRAM), and the FPGA does the rendering.
- **Port:** `8007` (`GPU_PORT`)
- **Implementation:** [components/gpu_sheets](../../components/gpu_sheets/)

```
CPU (control unit) ──POST /gpu──► Sheet "commands" tab ──poll──► GPU (FPGA over UART, or emulator)
                                  (command ring buffer)                │ renders
                                  Sheet "vram" tab ◄───────────────────┘ framebuffer, one cell per pixel
```

The Sheet is the clock-domain crossing between the app CPU (about 0.1 instructions a second) and the FPGA (100 MHz).

## Sheet layout

| Tab | Contents |
|---|---|
| `commands` | `seq \| op \| args \| status \| issued_ms \| done_ms \| note`. The CPU side appends rows with status `queued`, and the GPU side sets `done` or `error: …` and `done_ms`. |
| `vram` | 64 × 24 cells, 16 px square, with no gridlines. Each cell's background colour is a pixel, from the 16-colour CGA palette. |

Google allows about 60 reads and 60 writes a minute per user, so the service makes at most about one request a second. Each poll writes all its status updates plus the VRAM repaint (only if the picture changed) in a single `batchUpdate`.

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
| `SETMODE` | 0x0E | 1 = double, 0 = single | set by `sync_mode` (UART only) |
| `DUMP` | 0x0F | – | read back the framebuffer (UART only) |

Out-of-sync behaviour:
- **`SYNC`:** double buffered. Drawing goes to the back buffer and nothing shows until `FLIP`. A `POST /gpu` waits until the GPU has run the command.
- **`ASYNC`:** single buffered. Every draw is visible as soon as it lands, so half-drawn frames (tearing) appear in the Sheet. The POST returns as soon as the row is queued.

## HTTP

### `POST /gpu`
```json
{"cycle_id": 7, "src": "N8N_CU", "dst": "GPU_SHEETS", "op": "PUTC", "data": "0x48", "sync_mode": "SYNC"}
```
- **`op`:** one of the command names above.
- **Arguments:** `args` is a list of bytes (hex strings or ints). If `args` is missing, `data` is the single argument.
- **200 reply:** the canonical frame with `src: "GPU_SHEETS"`, `error: null`, `replay` (true unless an FPGA is attached), and `gpu: {seq, row, status, frames, sheet_url}`.
- **Errors:**
  - `400 INVALID_COMMAND`: an unknown op or a value that isn't a byte.
  - `502 SHEETS_ERROR`: the Sheets API failed.
  - `502 GPU_ERROR`: the GPU rejected the command.

### Other endpoints
- `POST /mode`: `{"sync_mode": "ASYNC"}`
- `GET /api/state`: framebuffer, palette, recent commands, stats.
- `GET /health`
- `GET /`: local viewer showing the same picture as the Sheet.

## FPGA UART protocol (for the hardware side)

- **Link:** 115200 baud, 8N1, through the board's USB-UART.

**Command, host to FPGA, 8 bytes:**
```
0xA5  opcode  a  b  c  d  e  checksum      checksum = (opcode + a + b + c + d + e) & 0xFF
```
Unused arguments are 0. Arguments are in the order shown in the table above.

**Ack, FPGA to host, 3 bytes:** `0x5A opcode status`. A status of `0` means OK; anything else is an error code. The host waits up to 2 s.

**`DUMP` (0x0F):** after the command frame, the FPGA sends `64 × 24 / 2 = 768` bytes, row by row with two pixels per byte (high nibble first, each a palette index 0–15). There is no ack for `DUMP`.

**Hardware to build:**
- a UART receiver, frame checker and command decoder
- the 5×7 font ROM: `components/gpu_sheets/src/gpu_sheets/font.py` holds the exact table
- a decimal ROM for `PUTN` (bytes 0–255 to ASCII digits)
- two 64×24×4-bit framebuffers (front and back) in block RAM
- a line unit using Bresenham's algorithm
- a text cursor with scrolling
- optional: a VGA/HDMI scan-out of the front buffer

`GpuEmulator` in `gpu.py` is the reference behaviour: the FPGA should produce the same framebuffer for the same commands.
