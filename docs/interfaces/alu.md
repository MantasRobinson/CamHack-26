# ALU interface (MAPS_ALU) — contract v2

Supersedes v1 (waypoint, bit-serial design).

The ALU is a number line on the Eyre Highway with zero at Border Village (P0, WA/SA border).
`W[k]` (k = 0..255) and `E[k]` (k = 0..258) are points k units west and east of P0, measured
along the road in Google Maps. `S[k] = E[k + 3]` are the SUB/CMP points: a westbound route cannot
stop at P0 (Google loops through Eucla, west of the WA border checkpoint), and from E[1..2] Google
gives no compass heading ("Head toward Old Eyre Hwy"), so SUB uses neither.
Two other stretches (S83–S88 "Head toward Koonalda Rd", S138–S140 "Head toward Cook Rd") also
lack a compass heading; there SUB loads the reverse route `S[B] → S[A]` and flips its heading
through the fixed `FLIP` table. If both ends lack a heading the result is `AMBIGUOUS`.
Individual points may be moved up to 150 m off a junction or "Head toward" stretch; the moves are
logged in `number_line.json` provenance.
Google Maps measures a driving route between two points; our code only picks the points,
reads the distance, and indexes one fixed decode table.

| op        | route          | distance ≈            | sign                                      |
|-----------|----------------|-----------------------|-------------------------------------------|
| ADD(A, B) | `W[A]` → `E[B]` | `(A + B) · unit_m`    | —                                         |
| SUB(A, B) | `S[A]` → `S[B]` | `\|A − B\| · unit_m`  | first maneuver "west" ⇒ A > B, "east" ⇒ A < B |
| CMP(A, B) | same as SUB    | same as SUB           | same as SUB                               |

- Base URL: `http://localhost:8002` (env `ALU_PORT`). CORS for any localhost origin.
- `GET /` serves `static/index.html` and `/static/*` serves other static files if present;
  otherwise `/` returns a plain-text placeholder.
- Data values are hex strings `"0x00"`..`"0xFF"` on the bus.

## `POST /alu`

Request: the canonical bus frame plus `data_b`. `flags` and `timestamps_ms` in requests are ignored.
Any `src` is accepted.

```json
{"cycle_id": 17, "bus_type": "CTRL", "src": "N8N_CU", "dst": "MAPS_ALU",
 "op": "ADD", "addr": "0x00", "data": "0x03", "data_b": "0x05",
 "sync_mode": "SYNC", "flags": {}, "timestamps_ms": {}}
```

- `op`: `"ADD"` | `"SUB"` | `"CMP"`. `data` is operand A, `data_b` is operand B.
- `sync_mode`: `"SYNC"` (default) | `"ASYNC"`.

200 response:

```json
{"cycle_id": 17, "bus_type": "DATA", "src": "MAPS_ALU", "dst": "N8N_CU", "op": "ADD",
 "addr": "0x00", "data": "0x08",
 "flags": {"Z": false, "N": false, "C": false, "IRQ": false},
 "sync_mode": "SYNC",
 "timestamps_ms": {"dispatched": 1764300000000, "completed": 1764300004200, "skew_ms": 130},
 "error": null, "replay": false, "alu": {"...": "AluDetail"}}
```

- `dst` is the request's `src`. `op`, `addr`, `sync_mode`, `cycle_id` are echoed.
- `dispatched` / `completed` are epoch ms. `skew_ms` is the gap between the two windows'
  completion times (SYNC only; 0 in ASYNC).
- CMP returns the same flags as SUB; the control unit ignores its `data`.
- `replay` is true when the data did not come from live Google Maps (`tape`, `fake`).

Errors return the same frame with `"data": null` and `"error": {"code", "message"}`:

| HTTP | code             | meaning                                                         |
|------|------------------|-----------------------------------------------------------------|
| 409  | `BUSY`           | an operation is already in flight                               |
| 422  | `BAD_INPUT`      | invalid frame (unknown op, bad hex, out of range)               |
| 503  | `NOT_CALIBRATED` | no `calibration.json`; run `python -m alu_maps.calibrate`       |
| 503  | `MAPS_BLOCKED`   | Google served a captcha / "unusual traffic" page                |
| 503  | `MAPS_PAYLOAD_UNREADABLE` | directions payload unreadable (e.g. binary); delete that profile and redo consent |
| 504  | `MAPS_TIMEOUT`   | no stable reading before the load timeout (never read as 0)     |
| 500  | `AMBIGUOUS`      | residual > 0.3 · unit_m, or no single east/west heading, after one retry |
| 500  | `ROUTE_REJECTED` | route uses a road other than National Highway 1 / A1 (e.g. Old Eyre Highway) |
| 500  | `DESYNC`         | the two SYNC windows disagreed after 2 retries                  |

Errors never produce values.

### `AluDetail`

| field                           | type          | notes                                                         |
|---------------------------------|---------------|---------------------------------------------------------------|
| `backend`                       | str           | `google` \| `osrm` \| `tape` \| `fake`                        |
| `backend_label`                 | str           | human label; `"OSRM (not Google)"` for `osrm`                 |
| `url`                           | str           | the Maps directions URL                                       |
| `origin`, `destination`         | object        | `{"side": "W" \| "E" \| "S", "index": 0..255}` (ADD W→E, SUB/CMP S→S) |
| `distance_m_a`                  | float         | exact metres, window A                                        |
| `distance_m_b`                  | float \| null | exact metres, window B (null in ASYNC)                        |
| `displayed_text`                | str           | distance as shown in the panel, e.g. `"197 km"`               |
| `units`                         | int           | `round(distance_m_a / unit_m)`                                |
| `residual_m`                    | float         | `distance_m_a − units · unit_m`                               |
| `heading_text`                  | str           | first maneuver text (`"… \| reverse: …"` when the reverse route gave the sign) |
| `roads`                         | str[]         | road names in the selected route's directions                 |
| `latency_ms_a`, `latency_ms_b`  | int \| null   | load-to-accepted-reading time per window (`_b` null in ASYNC) |
| `stale_retries`                 | int           | readings rejected as stale (URL mismatch or unstable)         |
| `desync_retries`                | int           | reloads caused by A/B disagreement                            |
| `tz_warning`                    | bool          | Maps showed "Your destination is in a different time zone"    |
| `stale_suspected`               | bool          | ASYNC only: the page URL did not match the request            |

The exact metres come from the `/maps/preview/directions` payload (e.g. `[196762,"197 km",0]`);
the reading is accepted only if that value, rounded the way Maps rounds it, equals `displayed_text`.
There is no fallback to the displayed text: an unreadable payload is `MAPS_PAYLOAD_UNREADABLE`.

## `GET /health`

```json
{"component": "MAPS_ALU", "mode": "live" | "record" | "replay" | "fake" | "osrm",
 "backend": "google", "backend_label": "Google Maps",
 "calibrated": true, "busy": false, "unit_m": 1000,
 "self_test": {"A": {"ok": true, "distance_m": 7985, "displayed_text": "8.0 km", "message": null},
               "B": {"ok": true, "distance_m": 7985, "displayed_text": "8.0 km", "message": null}}}
```

`self_test`: at startup each window loads ADD W[3]→E[5] and must read exact metres that agree with
the displayed text, in km. `null` per window until it has run; `{}` for backends without windows.

## `GET /number_line`

```json
{"p0": [-31.64, 129.00], "p0_name": "Border Village", "unit_m": 1000,
 "time_zones": {"W": "Australia/Eucla", "E": "Australia/Adelaide"},
 "W": [[lat, lng], "... x256"], "E": [[lat, lng], "... x259"], "S": [[lat, lng], "... x256"]}
```

## `WS /ws`

Server to client only, messages `{"type", "data"}`:

| type        | data                          |
|-------------|-------------------------------|
| `hello`     | `/health` data, on connect    |
| `alu_start` | request frame plus `"url"`    |
| `alu_done`  | response frame                |
| `error`     | `{"code", "message"}`         |

## Decode tables (`decode_tables.json`, generated once)

- ADD: `units` 0..510 → `(result, Z, N=false, C)`. Result wraps at 256; C set when units > 255.
- SUB/CMP: `(units, heading)` → `(result, Z, N, C=false)`. N set when heading is east (A < B).

## Decisions

- **Second operand** travels in `data_b` (decided with the control-unit owner).
- **SUB when A < B** returns the 8-bit two's complement, e.g. SUB 0x03 − 0x05 = 0xFE with N=1
  (decided; the ISA owner may revisit).
- **Roads**: only `National Highway 1` (WA) and `National Highway A1` (SA) are accepted, and only
  "Head …" then "Continue onto …" maneuvers (any turn is a detour: `ROUTE_REJECTED`). The Old Eyre
  Highway is rejected as a road travelled; "Head toward Old Eyre Hwy" only names a landmark.
- **Zero distance** (A == B, ADD 0+0) is units = 0 only when origin equals destination and Maps
  shows "Sorry, we could not calculate driving directions from 'X' to 'X'"; a timeout or blank
  panel is never 0.
- **Locale** is en-GB in every profile; Australian routes are shown in km under "Automatic" units.
