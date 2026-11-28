# output_strava (`STRAVA_GPU`)

- **Role:** Output (MMIO port `0x21`)
- **App:** Strava (`POST /api/v3/uploads`, `data_type="gpx"`)
- **Port:** `8006`
- **Branch:** `feat/OUTPUT`
- **Contract:** [docs/interfaces/output_strava.md](../../docs/interfaces/output_strava.md)

Renders any 8-bit bus value (`"0x00"`–`"0xFF"`, decimal `"0"`–`"255"`) as a continuous single-stroke GPS running route projected over Central Cambridge (`52.2046° N, 0.1218° E`) using a precomputed static coordinate LUT (`src/output_strava/data/glyph_lut.json` — zero runtime math on data).

## Quick start (from repo root)

```powershell
# Regenerate the static 256-byte Cambridge glyph lookup table (already committed)
.\.venv\Scripts\python.exe components\output_strava\scripts\build_glyph_lut.py

# Render byte 0x7B (123) to a local GPX file
$env:PYTHONPATH="components\output_strava\src"
.\.venv\Scripts\python.exe -m output_strava render 123 --out scratch_123.gpx

# Start the port 8006 HTTP service + local Cambridge preview UI (dry-run mode)
.\.venv\Scripts\python.exe -m output_strava serve --dry-run --open

# Run unit & integration tests
.\.venv\Scripts\python.exe -m pytest components\output_strava\tests -q
```

## Real Strava OAuth Setup

1. Create an app at https://www.strava.com/settings/api (Authorization Callback Domain: `localhost`).
2. Print the authorization URL and exchange the returned code:
   ```powershell
   .\.venv\Scripts\python.exe -m output_strava auth --client-id YOUR_ID
   .\.venv\Scripts\python.exe -m output_strava auth --client-id YOUR_ID --client-secret YOUR_SECRET --code CODE
   ```
3. Put `STRAVA_CLIENT_ID`, `STRAVA_CLIENT_SECRET`, and `STRAVA_REFRESH_TOKEN` into `.env` at the repo root.
4. Start `output_strava serve` (without `--dry-run`) or pass `--upload` to `render`.
