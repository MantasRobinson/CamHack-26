# ALU interface (alu_maps) — contract v1

The ALU adds and combines 8-bit words by asking Google Maps for walking routes.
One bit = one route. Maps does the addition; our code only encodes bits into
coordinates, decodes the route distance into a count `k`, and maps `k` through a fixed table.

- Base URL: `http://localhost:8002` (override with env `ALU_PORT`).
- CORS: any `http://localhost:*` / `http://127.0.0.1:*` origin.
- `GET /` serves the dashboard (`static/index.html`) if present, else a plain-text placeholder.

## Envelope

Every JSON response (success or error) uses the shared envelope from CONVENTIONS.md:

```json
{"ok": true, "data": {...}, "error": null, "replay": false}
{"ok": false, "data": null, "error": {"code": "BUSY", "message": "..."}, "replay": false}
```

`replay` is `true` whenever the data did not come from live Google Maps (`--replay` and `--fake`).

## Endpoints

### `GET /health`

```json
{"component": "alu_maps", "mode": "live" | "record" | "replay" | "fake",
 "calibrated": true, "busy": false, "word_bits": 8}
```

### `GET /calibration`

```json
{"base_m": 1234.0, "unit_m": 1000.0,
 "combos": [{"a": 0, "b": 0, "cin": 0, "k": 0, "distance_m": 1234.0, "residual_m": 3.1}, ...]}
```

`combos` has 8 entries, one per `(a, b, cin)`. 404 `NOT_CALIBRATED` if no calibration exists.

### `POST /alu`

Body:

```json
{"op": "ADD" | "XOR" | "AND" | "OR" | "NAND", "a": 0, "b": 0}
```

`a` and `b` are integers 0..255. Returns 200 with `data` = `WordResult`.
The request blocks until the whole word completes (8 routes; can take 1 to 2 minutes).

| HTTP | code             | meaning                                                   |
|------|------------------|-----------------------------------------------------------|
| 409  | `BUSY`           | a word is already being computed                          |
| 422  | `BAD_INPUT`      | invalid body (unknown op, out-of-range operand)           |
| 503  | `NOT_CALIBRATED` | no `calibration.json`; run `python -m alu_maps.calibrate` |
| 503  | `MAPS_BLOCKED`   | Google served a captcha / "unusual traffic" page          |
| 500  | `AMBIGUOUS`      | a distance did not decode to a clean `k` after one retry  |
| 500  | `DESYNC`         | the two lockstep windows disagreed on `k` after 2 retries |

Errors never produce values: on any error no `WordResult` is returned.

## WebSocket `WS /ws`

Server-to-client only. Each message is `{"type": <type>, "data": <object>}`.

| type         | data                                                              |
|--------------|-------------------------------------------------------------------|
| `hello`      | the `/health` data, sent on connect                               |
| `word_start` | `{"op", "a", "b", "started_at"}` (`started_at` is ISO 8601)       |
| `bit_start`  | `{"bit_index", "bit_a", "bit_b", "carry_in", "url"}`              |
| `bit_done`   | `BitResult`                                                       |
| `word_done`  | `WordResult`                                                      |
| `error`      | `{"code", "message", "bit_index"}` (`bit_index` is int or `null`) |

## Types

### `BitResult`

| field            | type    | notes                                                       |
|------------------|---------|-------------------------------------------------------------|
| `bit_index`      | int     | 0 = LSB                                                     |
| `bit_a`, `bit_b` | int     | operand bits, 0 or 1                                        |
| `carry_in`       | int     | always 0 for bitwise ops                                    |
| `op`             | str     | `ADD`, `XOR`, `AND`, `OR`, `NAND`                           |
| `url`            | str     | the Google Maps walking-route URL that was loaded           |
| `distance_m_a`   | float   | distance read by window A (left)                            |
| `distance_m_b`   | float   | distance read by window B (right)                           |
| `k`              | int     | decoded count of FAR slots, `round((d - base_m) / unit_m)`  |
| `residual_m`     | float   | `d - (base_m + k * unit_m)` for window A                    |
| `out_bit`        | int     | result bit from the lookup table                            |
| `carry_out`      | int     | always 0 for bitwise ops                                    |
| `latency_ms_a`   | float   | navigation-to-stable-reading time, window A                 |
| `latency_ms_b`   | float   | same for window B                                           |
| `stale_retries`  | int     | readings rejected as stale (wrong URL or unstable distance) |
| `desync_retries` | int     | reloads caused by A/B disagreement                          |
| `status`         | str     | `OK`, `AMBIGUOUS` or `DESYNC`                               |
| `replay`         | bool    | true if not from live Maps                                  |

### `WordResult`

| field       | type        | notes                                    |
|-------------|-------------|------------------------------------------|
| `op`        | str         |                                          |
| `a`, `b`    | int         | 0..255                                   |
| `result`    | int         | 0..255                                   |
| `carry_out` | int         | final carry (ADD only; 0 for bitwise)    |
| `steps`     | BitResult[] | 8 entries, LSB first                     |
| `total_ms`  | float       | wall time for the whole word             |
| `status`    | str         | `OK` or `ERROR`                          |
| `replay`    | bool        |                                          |

## Decode tables (the only logic in our code)

`k` = number of FAR slots on the route = `bit_a + bit_b + carry_in`, as measured by Maps.

| k | ADD (sum, carry) | XOR | AND | OR | NAND |
|---|------------------|-----|-----|----|------|
| 0 | (0, 0)           | 0   | 0   | 0  | 1    |
| 1 | (1, 0)           | 1   | 0   | 1  | 1    |
| 2 | (0, 1)           | 0   | 1   | 1  | 0    |
| 3 | (1, 1)           | —   | —   | —  | —    |

Bitwise ops force slot 3 NEAR, so `k` is at most 2. ADD ripples LSB first: bit `i`'s carry
selects the slot-3 coordinate of bit `i + 1`.
