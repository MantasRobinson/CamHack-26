**CamHack 26**

# chessdisk: a hard drive made of Lichess games

Part of the Out-of-Sync Computer. Data is stored as the moves of chess games
in a private Lichess study. Each chapter (game) is one disk sector.

## How it works

- **Encoding.** At each position, list the legal moves that don't end the game,
  sorted by UCI. With `n` options, a move carries `floor(log2 n)` bits: read
  that many bits as an index and play that move. Decoding replays the game.
  This gives about 4–5 bits per ply, so a full 53-byte sector is about 90 plies.
- **Sector record** (`chessdisk/sector.py`): `seq(2) | length(1) | next(1) | checksum(1) | payload(≤48)`.
- **Drive** = one private study with up to 63 sector chapters (Lichess caps a
  study at 64 chapters). Overwriting a sector uses the "replace chapter moves"
  endpoint, so sectors are rewritable in place. Reading the whole drive takes one request.
- **Files** are chains of sectors linked by `next`, like a tiny FAT.
- **Out of sync.** Every write bumps the sector's sequence number, then re-reads
  until Lichess serves that number back (read-after-write barrier). A torn
  write fails the checksum. Stale reads are logged and counted.

## Run it

```
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt     # (bin/ instead of Scripts/ on Mac/Linux)
.venv/Scripts/python -m pytest -q

python -m chessdisk encode "hi"      # show the game that stores "hi" (offline)
python -m chessdisk demo             # full offline demo against a fake, lagging Lichess
```

To use the real Lichess, create a personal token at
<https://lichess.org/account/oauth/token> with **study:read** and **study:write**:

```
export LICHESS_TOKEN=lip_...          # PowerShell: $env:LICHESS_TOKEN="lip_..."
python -m chessdisk format --sectors 16   # creates a private study, saves its id to .chessdisk.json
python -m chessdisk write 0 "hello"
python -m chessdisk read 0
python -m chessdisk put notes.txt --start 2
python -m chessdisk get --start 2
python -m chessdisk dump
```

The client sends one request at a time, at least 1 s apart, and waits 60 s on an
HTTP 429, as the Lichess API docs ask. Creating a study is limited to 30 a day.

# The Out-of-Sync Computer

A working 8-bit computer whose parts are everyday apps, built for CamHack 2026 (theme: "Out of Sync").
Our code only moves data between apps and never computes: the real work happens inside a misused app.

## Components

| Role | App | Folder | Branch | Port | Owner |
|------|-----|--------|--------|------|-------|
| Clock | Wikipedia | [clock_wikipedia](components/clock_wikipedia/) | `feat/CLOCK` | 8001 | TBD |
| Control unit | Google Calendar (`GCAL_CU`) | [control_calendar](components/control_calendar/) | `feat/control-unit` | 8000 | Gareth |
| ALU | Google Maps | [alu_maps](components/alu_maps/) | `feat/ALU` | 8002 | TBD |
| Memory | Spotify | [memory_spotify](components/memory_spotify/) | `feat/MEMORY` | 8003 | TBD |
| Hard drive | Lichess | [disk_lichess](components/disk_lichess/) | `feat/DISK` | 8004 | TBD |
| Input | YouTube livestream | [input_youtube](components/input_youtube/) | `feat/INPUT` | 8005 | TBD |
| Input | Barcode | [input_barcode](components/input_barcode/) | `feat/INPUT` | 8005 | TBD |
| Output | Strava | [output_strava](components/output_strava/) | `feat/OUTPUT` | 8006 | TBD |
| Dashboard + telemetry | served by the control unit | [control_calendar](components/control_calendar/) | `feat/control-unit` | 8000 (`ws://localhost:8000/ws`) | Gareth |

See [CONVENTIONS.md](CONVENTIONS.md) before contributing, and [docs/architecture.md](docs/architecture.md).

## Full live run of Snake (Basys 3, every app real)

**1. Check the board.** The 7-segment display should show `0000`. If the board has been unplugged or switched off, program it again (if `build\oos8_gpu.bit` is missing, first run `vivado -mode batch -source build.tcl` in the same folder):
```powershell
cd C:\git\CamHack-26\components\gpu_sheets\fpga
vivado -mode batch -source program.tcl
cd C:\git\CamHack-26
```
A VGA monitor, if connected, shows a black area filling almost the whole screen, with grey lines at the top and bottom.

**2. Open the apps**, logged in and side by side:
- **Instagram:** in Chrome or Edge, open https://www.instagram.com/reels/, then press **Win + →** to snap it to the right half of the screen.
- **Discord:** the app, open on the bot's channel.
- **Google Sheet:** https://docs.google.com/spreadsheets/d/1-GIfADLpE0IFZDLtk9ukUhjpkn-btAwWtA21AYgRZDM, on the **`vram`** tab.
- **Spotify:** your teammate's ROM and RAM playlists. Make sure no one else is running the memory service.
- **Lichess:** https://lichess.org/study/ynT8hXdv
- **Strava:** your activities page.

**3. Start the computer.** In terminal 1:
```powershell
cd C:\git\CamHack-26
git branch --show-current          # should say main
.\start_all.ps1 -GpuFpga COM3
```
- Two Maps windows open. Accept Google's consent in each if asked.
- The Wikipedia clock page opens.
- The bot posts **◀ LEFT / RIGHT ▶** buttons in Discord.
- The Sheet's `vram` tab resizes to 64 × 52 and `tiles` to 16 × 13 on its own.

**4. Check it's all live.** In terminal 2:
```powershell
cd C:\git\CamHack-26
foreach ($p in 8000,8002,8003,8004,8005,8006,8007) { try { Invoke-RestMethod "http://127.0.0.1:$p/health" -TimeoutSec 5 | Out-Null; "$p ok" } catch { "$p DOWN" } }
```
All seven should say `ok`. Then open http://127.0.0.1:8005/preview and check:
- **Discord:** shows `ready`.
- **The picture:** shows your Reels window. If the Maps windows cover it, stop with Ctrl+C in terminal 1 and restart with `.\start_all.ps1 -GpuFpga COM3 -ReelsBox 960,540,960,540` (the bottom-right quarter of the screen). Then move Reels there.

**5. Set up the board and load Snake.** In terminal 2:
```powershell
.\.venv\Scripts\python components\control_calendar\tools\snake_seed.py
Invoke-RestMethod -Method Post http://127.0.0.1:8000/control -ContentType application/json -Body '{"action":"load","program":"snake"}'
```
- The seed must end with `in   joystick reset: heading 0x01 (right), no queued turns`.
- The Sheet, the monitor and http://127.0.0.1:8007/ show the board: a wall around a 14 × 11 playfield, a 3-tile snake in the middle row, and a red food tile.
- The Spotify ROM playlist fills with the program.

**6. Play.**
- Open http://127.0.0.1:8000/ and press **Run**.
- **Up/down:** scroll over Reels. Wheel down (next reel) is up; wheel up is down.
- **Left/right:** click the Discord buttons.
- Expect about 15–30 s per move. Eating uploads the score to Strava, and the next food comes from Lichess.

**7. Play again:** in terminal 2, run the two commands from step 5 again, then press **Run**.

**8. Stop:** press Ctrl+C in terminal 1.

**If something goes wrong:**
- **Port 8003 DOWN, or the Spotify player shows errors:** restart with `.\start_all.ps1 -GpuFpga COM3 -SpotifyBackup`.
- **"Access denied" on COM3:** close anything else using the port, such as the Vivado hardware manager, then restart.
- **A TDUMP or "older bitstream" error from the GPU:** the board lost the new bitstream. Run `program.tcl` from step 1 again.
- **Discord not `ready`:** the joystick page says why.
- **Snake halts at once:** run step 5 again; seed before every load.

# chatinput: YouTube live chat as the input device

Viewers type `1+1` or `what's 7 + 2 - 4?`, and the chat layer **compiles** that into
an OOS-8 program (`LOADI 7 / ADDI 2 / SUBI 4 / OUT / HALT`). It doesn't work out the
answer: the CPU does. `!in 42` feeds the `IN` instruction, and `!run`, `!pause`,
`!step`, `!reset` and `!skip` are control commands (channel owner and moderators only).

```
python -m chatinput fake                          # type chat yourself, no quota used
python -m chatinput twitch <channel>              # Twitch chat: anonymous, no key, no quota
python -m chatinput twitch <channel> --memory lichess   # also load + run each job on the Lichess drive
$env:YOUTUBE_API_KEY="..."                        # Cloud project with YouTube Data API v3
python -m chatinput youtube https://youtube.com/live/VIDEO_ID
python -m chatinput youtube VIDEO_ID --poll       # REST polling fallback
```

For the control unit:
```python
chat = ChatInput(source); chat.start()
job = chat.next_job(timeout=None)   # mem.load(job.image); run from PC 0; tag OUT with job.id
chat.input_device.read()            # IN instruction; .available() is the ready flag
chat.next_control()                 # "run" / "pause" / ... or None
```

- **Quota:** 10,000 units a day per project, resetting at 08:00 UK. A `streamList` connection costs 5 units and stays open; polling costs 5 units per poll. `--budget` stops the program before it spends the whole quota.
- **Out-of-sync handling:**
  - Messages seen twice after a reconnect are dropped.
  - Chat posted before the computer started is skipped.
  - Late messages are logged with their delay.
  - Each viewer has a cooldown.
  - The queues have a size limit and refuse new items when full.
