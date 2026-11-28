# `input_swipe`: the Snake joystick (Instagram Reels up/down, Discord left/right)

OOS-8 input latch (`SWIPE_INPUT`, port `8005`), a drop-in for `control_calendar`'s `LiveInput`.

- **Up/down: Instagram Reels.** Put Reels (instagram.com/reels) in a browser window on the right
  half of the screen (or pass `--bbox`). Scrolling to the next reel (wheel down, or a drag up) is
  `UP`; the previous reel is `DOWN`. One wheel flick is one turn (`--scroll-debounce-ms`, 600).
  A drag must be mostly vertical (`|dy| >= 80 px` and `|dy| > 1.5 * |dx|`). Anything outside the
  Reels window is ignored.
- **Left/right: Discord.** A bot posts a message with **◀ LEFT** / **RIGHT ▶** buttons in one
  channel; each click is one turn, from the Discord app on a laptop or a phone. Buttons need no
  privileged intents. Without a token the service still runs (Reels and the HUD pad steer).
- **Joystick LED:** a queued turn lights the board's top-left corner tile (always wall, never
  reachable) in that heading's colour at once, through the GPU (`--gpu`, default
  `http://127.0.0.1:8007`; `--no-led` to turn it off). It goes back to wall when the CPU takes the
  turn, so the audience sees the input land before the snake turns. tile16 only.
- **HUD:** `http://127.0.0.1:8005/preview`: the Reels window, a D-pad, **Reset**, the Discord
  state, the queued turns and recent gestures (rejected ones say why).

> **Out-of-Sync purity:** no game or coordinate arithmetic here. Gestures map to direction bytes
> through static tables (`ENCODINGS`, `OPPOSITE`); every addition runs on the Maps ALU.

## Modes

| `--encoding` | Board | RIGHT | LEFT | DOWN | UP | Program | Mode |
|---|---|---|---|---|---|---|---|
| `tile16` | 16x13 GPU tile map | 0x01 | 0xFF | 0x10 | 0xF0 | `snake` | joystick |
| `grid8` (CLI default) | 8x8 | 0x01 | 0xFF | 0x08 | 0xF8 | `snake_swipe` | FIFO |

- **Joystick** (real-time Snake): a read never blocks. It returns the next queued turn, else the
  current heading again (sticky; starts `RIGHT`, never `0x00`). A turn that repeats the heading or
  reverses it (into the neck) is dropped, and at most 2 turns wait (`--max-queue`), so old swipes
  are never replayed. `POST /reset` (or `tools/snake_seed.py`) starts a new game: heading `RIGHT`,
  no queued turns.
- **FIFO** (`snake_swipe`, turn-based): every swipe is one move; a SYNC read waits for the next
  one (`--sync-timeout`, 90 s, then 504); ASYNC repeats the last byte with `stale: true`.

## Discord setup (once, about 5 minutes)

1. https://discord.com/developers/applications → **New Application** → **Bot** → **Reset Token**,
   copy it. No privileged intents are needed.
2. **OAuth2 → URL Generator:** scope `bot`, permissions **View Channels** and **Send Messages**.
   Open the URL and add the bot to your server.
3. Discord **Settings → Advanced → Developer Mode** on; right-click the channel → **Copy Channel ID**.
4. In the repo-root `.env` (never committed):
   ```
   DISCORD_BOT_TOKEN=...
   DISCORD_CHANNEL_ID=...
   ```
On start the bot posts the buttons in that channel; the HUD's Discord line says `ready` (or why not).

## Run

```powershell
.\.venv\Scripts\pip install -r components\input_swipe\requirements.txt
.\.venv\Scripts\python -m components.input_swipe --encoding tile16                         # GPU snake, Reels = right half
.\.venv\Scripts\python -m components.input_swipe --encoding tile16 --bbox 960,0,960,1080   # Reels window: left,top,width,height
.\.venv\Scripts\python -m components.input_swipe --encoding tile16 --headless --no-discord # no mouse hook, no bot: HUD pad only
.\.venv\Scripts\python -m components.input_swipe                                           # the 8x8 snake_swipe (FIFO)
```

`start_all.ps1` starts it on 8005 with `--encoding tile16` (`-ReelsBox` passes `--bbox`; headless,
no Discord, with `-Mock`). The HUD image is exactly the region that steers.

## HTTP

| Method & Path | Purpose |
|---|---|
| `GET /health` | status, mode, encoding, queue length, last heading, Reels capture and Discord state |
| `GET /latch` | non-destructive peek (`ready`, `data`, `direction`, `queue_len`) |
| `POST /latch/read` | the CPU's `IN` (see Modes) |
| `POST /fake/swipe` | `{"direction": "UP" \| "DOWN" \| "LEFT" \| "RIGHT"}`, as if gestured |
| `POST /reset` | new game: heading `RIGHT`, queue cleared |
| `GET /preview`, `GET /preview/frame.png`, `GET /telemetry` | the HUD |

## Options

`--require-visual-change` counts a drag only if the Reels window visibly changed
(`--visual-diff-threshold`, `--after-delay-ms`); the wheel is not checked. `--monitor` picks the
screen for the default Reels window.
