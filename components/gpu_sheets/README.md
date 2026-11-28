# gpu_sheets

- **Role:** GPU (rendering on the FPGA; memory in Google Sheets)
- **App:** Google Sheets
- **Port:** 8007 (`GPU_PORT`)
- **Status:** working with the GPU emulator and an in-memory sheet; Google Sheets backend tested against a fake Sheets API; FPGA side waiting for the board.

The CPU's output becomes GPU commands, run on the GPU at once. About once a second the service
publishes to a Google Sheet in one write: the commands as log rows, the framebuffer (one cell per
pixel) and the tile map, so games run at CPU speed and the Sheet trails by about a second. Contract and the FPGA UART protocol: [docs/interfaces/gpu_sheets.md](../../docs/interfaces/gpu_sheets.md).

**Tile map (memory-mapped VRAM):** CPU addresses 0x30..0xFF are 16 × 13 square tiles of 4 × 4 px
(the screen is 64 × 52 px).
`TILE addr v` / `TFILL addr w h v` store tile bytes and paint them; a third tab, `tiles`, holds
the tile bytes as hex text, and `POST /vram/read` reads one back (SYNC from the GPU's tile memory;
ASYNC from that tab, so it can return a stale byte). To change a tile live, add a `commands` row
(`TILE`, `0x95,4`, `queued`) or type `TILE 0x95 4` in the viewer; a hand edit to `tiles` itself
only reaches ASYNC reads, until the next publish rewrites the tab.

## Run

```powershell
# offline: in-memory sheet + GPU emulator, viewer at http://127.0.0.1:8007
.venv\Scripts\python components/gpu_sheets/run.py

# real Google Sheet
.venv\Scripts\python components/gpu_sheets/run.py --sheet <SPREADSHEET_ID> --credentials path\to\service-account.json

# real FPGA (when ready)
.venv\Scripts\python components/gpu_sheets/run.py --sheet <ID> --credentials sa.json --fpga COM5
```

Needs `google-auth` for the Sheet (`pip install google-auth`) and `pyserial` for the FPGA.

## Google setup (once)

1. Google Cloud console: create (or reuse) a project, enable the **Google Sheets API**.
2. **IAM & Admin → Service accounts → Create**, then **Keys → Add key → JSON**. Keep the file
   out of git (put it next to `.env`).
3. Create a Google Sheet, copy its id from the URL (`/spreadsheets/d/<ID>/edit`), and **share it
   with the service account's email as an Editor**.
4. Start the service: it creates the `commands`, `vram` and `tiles` tabs and sizes the `vram` cells into pixels.

Env vars instead of flags: `GPU_SHEETS_ID`, `GPU_SHEETS_CREDENTIALS`, `GPU_FPGA_PORT`, `GPU_PORT`.

## Try it

In the viewer, type `CLEAR 1`, `PUTC 0x48`, `PUTC 0x49`, `FLIP`, or switch to single buffering and
watch every draw land immediately (tearing). From the computer: the control unit sends each
output byte as `POST /gpu` (e.g. `{"op": "PUTN", "data": "0x2A"}` then `{"op": "FLIP"}`; `PUTC` for text) and it is drawn too.

Tiles: `TFILL 0x30 16 13 4` (all wall), `TFILL 0x41 14 11 0` (empty playfield), `TILE 0xA5 2` (a head),
`FLIP`. Read one back:

```powershell
curl -X POST http://127.0.0.1:8007/vram/read -d '{\"addr\": \"0xA5\", \"sync_mode\": \"SYNC\"}'
```

## Tests

```
.venv\Scripts\python -m pytest -q components/gpu_sheets/tests
.venv\Scripts\python -m pytest -q components/gpu_sheets/fpga/sim     # Verilog vs emulator (pip install yowasp-yosys ziglang)
```
