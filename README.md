**CamHack 26**

# Shelly, the Out-of-Sync Computer (OoS-8): 2nd place at CamHack 2026

A working 8-bit computer whose parts are everyday apps, built at CamHack 2026 for the theme **"Out of Sync"**, where it came **2nd**. You steer the demo game, Snake, by scrolling Instagram Reels and clicking buttons in Discord.

**Why "Shelly":** it's PowerShell (one script, `start_all.ps1`, brings the whole machine to life) plus Mary Shelley's Frankenstein: a creature stitched together from parts that were never meant to work together.

| Part | App |
|---|---|
| Clock | Wikipedia (live edit stream) |
| Control unit + bus | Google Calendar |
| ALU | Google Maps |
| ROM + RAM | Spotify |
| Hard drive | Lichess |
| Input | Instagram Reels (up/down) + Discord (left/right) |
| Output | Strava |
| GPU | Basys 3 FPGA, mirrored into Google Sheets |

The full write-up, from the idea down to the bits on the wire, is in [OVERVIEW.md](OVERVIEW.md).

## Why "Out of Sync"

A real CPU is a set of parts that must agree on time and state. Chip designers fight clock domains, stale reads, races and hazards to keep them in sync. We built a computer from parts that were never meant to agree. Each app has its own speed, caching, rate limits and idea of "now":
- The clock ticks whenever someone edits Wikipedia (any language, any wiki), so it speeds up and slows down with the world's editing.
- Spotify's CDN serves stale playlists after a write, and Lichess serves stale games.
- Maps takes seconds to answer; Sheets allows about one request a second.

Every component has two modes:
- **SYNC** adds the machinery real hardware uses to stay correct: clock gating, read-after-write barriers, locks, double buffering, two windows that must agree.
- **ASYNC** drops that machinery, so stale reads, lost updates, tearing and overlapping instructions happen for real and get counted.

## The rule: our code never computes

Glue code only moves data between apps, through fixed lookup tables. It does no arithmetic on data, keeps no machine state and has no clock. Even `"0x61"` is split into opcode 6 and register R1 by table, not by bit operations. Registers, PC and FLAGS live in Spotify.

| Work | Done by |
|---|---|
| What an instruction does | micro-op programs written in Google Calendar events |
| Conditional jumps | which calendar *day* is read (the flags pick the column) |
| PC + 1 | Google Calendar's recurring-event engine |
| Add, subtract, compare | Google Maps driving distances |
| Memory | Spotify playlists |
| Storage | chess moves in a Lichess study |
| Drawing | logic on the FPGA |

## How it fits together

```
                 Wikipedia edit ──► rising clock edge (POST /tick)
                                   │
        ┌──────────── Control unit: Google Calendar (port 8000) ────────────┐
        │  decoder ROM · IR event · PC incrementer · trace (logic analyser)  │
        └──┬─────────┬─────────┬─────────┬──────────┬──────────┬──────────┬──┘
        Spotify   Spotify   Google    Lichess   Reels +    Strava    FPGA GPU
          ROM       RAM      Maps      disk     Discord    output   + Sheets
```

The control unit is also the bus: every app sits behind a small HTTP adapter with one shared JSON frame, and the control unit routes each access by address. The dashboard at `http://127.0.0.1:8000/` shows every step live.

**One instruction:**
1. **Clock:** a Wikipedia edit becomes a clock edge.
2. **Fetch:** the control unit reads PC and FLAGS from Spotify RAM, then fetches the instruction from the Spotify ROM (4 songs = 2 bytes).
3. **Decode:** the opcode picks a time slot and the flags pick a day in Google Calendar. The IR event moves onto that cell, and the control unit reads the cell's description: the micro-op program.
4. **Execute:** a small interpreter runs the micro-ops. Reads and writes go to Spotify, arithmetic goes to Google Maps, `PC_INC` asks Calendar for the next occurrence of a recurring event, and each instruction leaves a trace event.

## The instruction set (OoS-8 ISA v1)

- **Words:** 8-bit.
- **Registers:** four, R0–R3.
- **Instructions:** 16-bit, with 16 opcodes: `NOP LDI LD ST LDP STP ADD SUB CMP JMP JZ JN IN OUT DSK HLT`.
- **Memory:** Harvard, with the program in a Spotify ROM playlist and data in a Spotify RAM playlist.

| Address | What |
|---|---|
| 0x00–0x07 | R0–R3, PC, SP, FLAGS, scratch (Spotify RAM) |
| 0x08–0x1F | general RAM (Spotify) |
| 0x20 | input latch (Reels + Discord) |
| 0x21 | output port (Strava) |
| 0x22 / 0x23 | disk sector / data (Lichess) |
| 0x30–0xFF | VRAM: 16 × 13 tile map (GPU) |

The full reference is in [docs/isa.md](docs/isa.md).

## The components

| Component | How it works | Folder | Port |
|---|---|---|---|
| **Clock** | Wikimedia's public edit stream: an edit that adds bytes is a rising edge, one that removes bytes a falling edge, and both edges tick the CPU (like DDR memory). SYNC drops edges while an instruction runs (clock gating). | [wikiclock](wikiclock/) | 8765 (UI) |
| **Control unit** | Four calendars: a 64-cell microcode grid (16 opcodes × 4 flag combinations), an IR event, a 256-occurrence recurring "PC" event whose next occurrence is PC + 1, and a trace with one event per instruction. Editing a cell in Calendar changes the machine. | [control_calendar](components/control_calendar/) | 8000 |
| **ALU** | A number line on the Eyre Highway, which crosses the Nullarbor in Australia, with zero at the WA/SA border. ADD(A, B) is the drive from A km west to B km east. SUB is the drive between two points, with the sign from "Head west / east" and Z when Google can't route to the same spot. Two browser windows must agree. Readings Google can't back up are errors, never values. | [alu_maps](components/alu_maps/) | 8002 |
| **Memory** | 16 songs stand for the hex digits; a byte is two tracks. A write rereads, splices and writes back the whole bank, because Spotify's delete removes every copy of a song. SYNC waits for the playlist's `snapshot_id` to change. | [memory_spotify](components/memory_spotify/) | 8003 |
| **Disk** | Data stored as chess moves: at each position, the index of the move among the legal moves that don't end the game carries ⌊log₂ n⌋ bits. One study is a drive, one chapter a sector, with a sequence number, a checksum and a read-after-write barrier. | [chessdisk](chessdisk/) | 8004 |
| **Input** | A mouse hook over the Reels window: the next reel is UP, the previous one DOWN. A Discord bot's ◀ / ▶ buttons are LEFT and RIGHT. The joystick keeps the current heading, drops reversals and keeps at most 2 queued turns. | [input_swipe](components/input_swipe/) | 8005 |
| **Output** | A byte becomes a GPS run that writes its digits over central Cambridge, from a precomputed lookup table, uploaded to Strava. | [output_strava](components/output_strava/) | 8006 |
| **GPU** | A Basys 3 FPGA renders: UART at 115,200 baud, three 64 × 52 framebuffers in block RAM, line, rectangle, text and tile engines, and VGA at 640 × 480. About once a second, the service reads the picture back and paints it into a Google Sheet, one cell per pixel. SYNC is double buffered; ASYNC tears. | [gpu_sheets](components/gpu_sheets/) | 8007 |

## Snake

[snake.asm](components/control_calendar/programs/snake.asm) is 44 instructions. One move is 16 instructions, 3 of them on Google Maps, and takes about 15–30 s.
- **The board:** the GPU's 16 × 13 tile map; one tile down is +0x10.
- **Moving left and up:** that's adding 0xFF or 0xF0, and Maps' 8-bit wrap turns the sum into a subtraction.
- **The trail trick:** each body tile stores the heading the snake left it by, and the tail follows those tiles, so there's no body list in RAM.
- **Food** comes from the Lichess disk.
- **The score** goes to Strava as a run.

## Repository

| Path | What |
|---|---|
| [start_all.ps1](start_all.ps1) | starts every service |
| [OVERVIEW.md](OVERVIEW.md) | the full write-up |
| [docs/](docs/) | ISA, architecture, HTTP contracts |
| [components/](components/) | the control unit, ALU, memory, input, output and GPU (including `gpu_sheets/fpga`: Verilog, Vivado scripts, simulation) |
| [chessdisk/](chessdisk/), [wikiclock/](wikiclock/) | disk and clock |
| [chatinput/](chatinput/) | alternative input: live chat compiled into programs |
| [tests/](tests/) | whole-system tests |

See [CONVENTIONS.md](CONVENTIONS.md) before contributing.

## Full live run of Snake (Basys 3, every app real)

**1. Check the board.** The 7-segment display should show `0000`. If the board has been unplugged or switched off, program it again. If `build\oos8_gpu.bit` is missing, first run `vivado -mode batch -source build.tcl` in the same folder.
```powershell
cd C:\git\CamHack-26\components\gpu_sheets\fpga
vivado -mode batch -source program.tcl
cd C:\git\CamHack-26
```
A VGA monitor, if connected, shows a black area filling almost the whole screen, with grey lines at the top and bottom.

**2. Open the apps**, logged in and side by side:
- **Instagram:** in Chrome or Edge, open https://www.instagram.com/reels/, then press **Win + →** to snap it to the right half of the screen.
- **Discord:** the app, open on the bot's channel.
- **Google Sheet:** `<your GPU Sheet link>`, on the **`vram`** tab.
- **Spotify:** your ROM and RAM playlists, `<links>`. Make sure no one else is running the memory service.
- **Lichess:** your disk study, `<link>`.
- **Strava:** your activities page.

**3. Start the computer.** In terminal 1:
```powershell
cd C:\git\CamHack-26
.\start_all.ps1 -GpuFpga COM3          # your board's COM port (Device Manager → Ports)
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

**8. Stop:** press Ctrl+C in terminal 1. To run again, repeat steps 3, 5 and 6. The board stays programmed while it's powered.

**If something goes wrong:**
- **Port 8003 DOWN, or the Spotify player shows errors:** restart with `.\start_all.ps1 -GpuFpga COM3 -SpotifyBackup`.
- **"Access denied" on the COM port:** close anything else using the port, such as the Vivado hardware manager, then restart.
- **A TDUMP or "older bitstream" error from the GPU:** the board lost the new bitstream. Run `program.tcl` from step 1 again.
- **Discord not `ready`:** the joystick page says why.
- **Snake halts at once:** run step 5 again; seed before every load.
