# gpu_sheets

- **Role:** GPU (rendering on the FPGA; memory in Google Sheets)
- **App:** Google Sheets
- **Port:** 8007 (`GPU_PORT`)
- **Status:** working with the GPU emulator and an in-memory sheet; Google Sheets backend tested against a fake Sheets API; FPGA side waiting for the board.

The CPU's output becomes GPU commands written as rows in a Google Sheet (the command
buffer). The GPU reads them, renders, and paints the framebuffer into a second tab, one cell
per pixel. Contract and the FPGA UART protocol: [docs/interfaces/gpu_sheets.md](../../docs/interfaces/gpu_sheets.md).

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
4. Start the service: it creates the `commands` and `vram` tabs and sizes the cells into pixels.

Env vars instead of flags: `GPU_SHEETS_ID`, `GPU_SHEETS_CREDENTIALS`, `GPU_FPGA_PORT`, `GPU_PORT`.

## Try it

In the viewer, type `CLEAR 1`, `PUTC 0x48`, `PUTC 0x49`, `FLIP`, or switch to single buffering and
watch every draw land immediately (tearing). From the computer: the control unit sends each
output byte as `POST /gpu` (e.g. `{"op": "PUTN", "data": "0x2A"}` then `{"op": "FLIP"}`; `PUTC` for text) and it is drawn too.

## Tests

```
.venv\Scripts\python -m pytest -q components/gpu_sheets/tests
```
