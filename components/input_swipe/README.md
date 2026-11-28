# `input_swipe` — Dual-Pane Tinder + Instagram Reels Swipe Input Service

OOS-8 Input HTTP latch service (`SWIPE_INPUT`, default port `8005`) for **2D Snake**.

Place a split-screen browser side by side:
- **Left half (Tinder):** click-and-drag horizontally (`|dx| >= 80 px` and `|dx| > 1.5 * |dy|`)
  - Drag Right (`dx > 0`) → `RIGHT` (`0x01`)
  - Drag Left (`dx < 0`) → `LEFT` (`0xFF`)
- **Right half (Instagram Reels):** click-and-drag vertically (`|dy| >= 80 px` and `|dy| > 1.5 * |dx|`)
  - Drag Up (`dy < 0`, next reel) → `UP` (`0xF8`)
  - Drag Down (`dy > 0`, previous reel) → `DOWN` (`0x08`)

> **Out-of-Sync Purity:** `input_swipe` contains zero game or coordinate arithmetic. It only classifies mouse-drag geometry and maps directions via static tables to 8-bit delta bytes. All coordinate addition and 8×8 grid wrap-around run inside `snake_swipe.asm` on `alu_maps`.

## Direction encodings

| --encoding | Board | RIGHT | LEFT | DOWN | UP | Program |
|---|---|---|---|---|---|---|
| `grid8` (default) | 8x8 | 0x01 | 0xFF | 0x08 | 0xF8 | `snake_swipe` |
| `tile16` | 16x8 GPU tile map | 0x01 | 0xFF | 0x10 | 0xF0 | `snake` (team's Google Sheets snake) |

For the team's `snake` run: `python -m components.input_swipe --encoding tile16`.

## HTTP Endpoints

Drop-in compatible with `components/control_calendar/src/control_calendar/adapters/input.py` (`LiveInput`):

| Method & Path | Purpose |
|---|---|
| `GET /health` | Service status, queue length, last direction, capture state, diff score |
| `GET /latch` | Non-destructive peek (`ready`, `data`, `direction`, `queue_len`) |
| `POST /latch/read` | Pops next swipe in `SYNC` (waits up to timeout) or `ASYNC` (repeats last latched byte with `stale: true` when empty) |
| `POST /fake/swipe` | Inject `{"direction": "UP" \| "DOWN" \| "LEFT" \| "RIGHT"}` for testing/fallback |
| `GET /preview` | Live split-screen debug HUD (~500ms refresh) with divider overlay, drag vector arrow, diff score, FIFO queue, and manual D-pad |
| `GET /preview/frame.png` | Annotated PNG snapshot of the capture area |

## CLI Flags & Calibration

```powershell
# Default live split-screen capture on primary monitor (port 8005)
.\.venv\Scripts\python.exe -m components.input_swipe --port 8005

# Custom split divider (e.g. 920px) and strict visual-change verification
.\.venv\Scripts\python.exe -m components.input_swipe --split-x 920 --require-visual-change --visual-diff-threshold 5.0

# Custom capture bounding box (left,top,width,height)
.\.venv\Scripts\python.exe -m components.input_swipe --bbox 0,80,1920,960

# Headless mode (no global mouse/screen capture; use /fake/swipe or /preview D-pad)
.\.venv\Scripts\python.exe -m components.input_swipe --headless
```

## Launching the Snake Demo

Start the OOS-8 stack (using `SWIPE_INPUT` instead of `TWITCH_IN` on port `8005`):

```powershell
# Terminal 1: Swipe input service (live split-screen capture + /preview HUD)
.\.venv\Scripts\python.exe -m components.input_swipe --port 8005

# Terminal 2..6: Other OOS-8 subsystems (or mock flags as needed)
.\.venv\Scripts\python.exe -m alu_maps serve --port 8002
.\.venv\Scripts\python.exe -m uvicorn spotify_mem:app --host 127.0.0.1 --port 8003
.\.venv\Scripts\python.exe -m chessdisk serve --port 8004 --fake
.\.venv\Scripts\python.exe -m output_strava serve --port 8006 --dry-run
.\.venv\Scripts\python.exe -m control_calendar serve --clock wikipedia --port 8000
.\.venv\Scripts\python.exe -m wikiclock --ui --port 8765 --webhook http://127.0.0.1:8000/tick --trigger rising
```

Then open:
- **Control Unit Dashboard:** `http://127.0.0.1:8000/` → select `snake_swipe` → **Load** → **Run**
- **Swipe Debug HUD:** `http://127.0.0.1:8005/preview`
