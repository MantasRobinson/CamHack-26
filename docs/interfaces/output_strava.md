# `output_strava` (`STRAVA_GPU`) Interface Contract

- **Bus Name:** `STRAVA_GPU`
- **Role:** Output (MMIO port `0x21`)
- **App:** Strava (`POST /api/v3/uploads`, `data_type="gpx"`)
- **Default Port:** `8006` (`OUTPUT_PORT`)
- **Core Rule:** Zero runtime arithmetic on `data` values. All 256 byte values (`"0x00"`..`"0xFF"` -> `"0"`..`"255"`) map through a precomputed static lookup table (`glyph_lut.json`) of single-stroke GPS polylines projected over Central Cambridge (`52.2046° N, 0.1218° E`).

---

## Endpoints

### `GET /health`

Plain JSON health probe.

```json
{
  "status": "ok",
  "component": "output_strava",
  "mode": "live",
  "busy": false,
  "strava_configured": true
}
```

`mode` is one of `"live"`, `"dry-run"`, or `"replay"`.

---

### `POST /render`

Accepts a canonical OoS-8 bus frame and renders/uploads the byte as a Strava GPS run.

#### Request Body
```json
{
  "cycle_id": 42,
  "bus_type": "DATA",
  "src": "N8N_CU",
  "dst": "STRAVA_GPU",
  "op": "RENDER",
  "addr": "0x21",
  "data": "0x7B",
  "flags": {"Z": false, "N": false, "C": false, "IRQ": false},
  "sync_mode": "SYNC",
  "timestamps_ms": {"dispatched": 1764330000000, "completed": 0, "skew_ms": 0}
}
```

#### Response Body (`200 OK`)
```json
{
  "cycle_id": 42,
  "bus_type": "DATA",
  "src": "STRAVA_GPU",
  "dst": "N8N_CU",
  "op": "RENDER",
  "addr": "0x21",
  "data": "0x7B",
  "flags": {"Z": false, "N": false, "C": false, "IRQ": false},
  "sync_mode": "SYNC",
  "error": null,
  "replay": false,
  "timestamps_ms": {
    "dispatched": 1764330000000,
    "completed": 1764330004210,
    "skew_ms": 4210
  },
  "render": {
    "decimal": "123",
    "distance_m": 3124.5,
    "duration_s": 1042,
    "point_count": 295,
    "bbox": {
      "min_lat": 52.2027,
      "max_lat": 52.2065,
      "min_lon": 0.1072,
      "max_lon": 0.1364
    },
    "start_time_utc": "2025-01-01T08:00:00Z",
    "upload_id": 1234567890,
    "activity_id": 9876543210,
    "activity_url": "https://www.strava.com/activities/9876543210",
    "status": "Your activity is ready.",
    "preview_url": "http://127.0.0.1:8006/preview?data=0x7B"
  }
}
```

#### Error Responses
- `400 Bad Request` — `error: {"code": "INVALID_DATA", "message": "..."}` when `data` is missing or outside `"0x00"`..`"0xFF"`, or malformed JSON.
- `409 Conflict` — `error: {"code": "BUSY", "message": "..."}` when an upload is already in flight and `sync_mode == "SYNC"`.
- `502 Bad Gateway` — `error: {"code": "STRAVA_ERROR", "message": "..."}` on Strava API or upload processing error.

#### `SYNC` vs `ASYNC` Mode
- **`SYNC`:** Enforces single-upload lock (`409 BUSY` if another upload is running) and polls `GET /api/v3/uploads/{upload_id}` with backoff until `activity_id` is populated (or an error occurs).
- **`ASYNC`:** Bypasses the busy lock and returns immediately after `POST /api/v3/uploads` returns `201 Created` (`activity_id: null`), letting overlapping uploads race or collide on Strava's duplicate-activity window.

---

### Local Preview & GPX Export Endpoints

- `GET /preview` — Interactive self-contained HTML Cambridge map preview (animates any byte `"0x00"`..`"0xFF"`, defaulting to the latest rendered byte or `"0x7B"`).
- `GET /api/preview?data=0x7B` — Returns `{data, decimal, distance_m, duration_s, point_count, bbox, points, last_render}` JSON for the preview UI.
- `GET /api/gpx?data=0x7B` — Downloads the GPX 1.1 XML (`Content-Type: application/gpx+xml`).

---

## Configuration & Secrets (Root `.env`)

- `STRAVA_CLIENT_ID` — Strava API application client ID
- `STRAVA_CLIENT_SECRET` — Strava API application client secret
- `STRAVA_REFRESH_TOKEN` — OAuth2 refresh token with `activity:write,activity:read_all` scope
- `OUTPUT_PORT` — Optional port override (default `8006`)

---

## Record / Replay Tapes (`components/output_strava/tapes/*.jsonl`)

Each line in a tape file is one JSON object captured in `--record` mode:

```json
{"request": {"data": "0x7B", "sync_mode": "SYNC"}, "response": {"...": "canonical bus response with replay: false"}}
```

During `--replay`, matching requests (by `(data, sync_mode)` or sequential order) return the recorded response with `"replay": true`.
