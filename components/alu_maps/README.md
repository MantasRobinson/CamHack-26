# alu_maps (MAPS_ALU)

The OoS-8's ALU. It adds and subtracts 8-bit numbers by asking Google Maps how far it is to drive
between two points on the Eyre Highway. Google does the arithmetic. Our code only picks the two
points, reads the distance Google reports, and looks the answer up in a fixed table.

- Port 8002 (`ALU_PORT`). Contract: [docs/interfaces/alu.md](../../docs/interfaces/alu.md).
- Ops: `ADD`, `SUB`, `CMP`, with Z, N and C flags.
- Errors never produce values: if Google's answer can't be trusted, the ALU returns an error.

## Pitch

Zero sits at the WA/SA border beside Border Village. The west side keeps the unofficial UTC+8:45 used from Border Village to shortly east of Caiguna, and just east of Border Village the clock jumps to South Australian time (UTC+10:30 during SA daylight saving). Google Maps itself warns that the destination is in a different time zone.

P0 is on the WA side, about 65 m west of the border. The Nullarbor has one road, so the driving
distance between two points on it is the distance along the highway.

## How it works

### 1. A number line on the highway

`number_line.json` holds fixed coordinates, built once and committed:

| List | Points | Meaning | Used by |
|------|--------|---------|---------|
| `W[k]` | 256 | k km west of P0 (WA, UTC+8:45) | ADD operand A |
| `E[k]` | 259 | k km east of P0 (SA time) | ADD operand B |
| `S[k]` | 256 | `E[k + 3]` | SUB/CMP operands |

The points are placed by Google's own distances:

1. OSRM supplies only the road's shape. Google's directions payload carries no polyline.
2. Google measured W[k]→P0 and P0→E[k] every 25 km. Both are eastbound, because P0→west starts
   with a U-turn at the WA quarantine checkpoint.
3. The points were re-spaced until every checkpoint was within 1 m of k × 1000 m.

OSRM's road is about 0.17% longer than Google's. Without this correction, a 255 km point would be
446 m out.

### 2. One operation = one route

| Op | Route | Google's distance | Sign |
|----|-------|-------------------|------|
| ADD(A, B) | `W[A]` → `E[B]` | (A + B) km; the route passes P0 | — |
| SUB(A, B), CMP(A, B) | `S[A]` → `S[B]` | \|A − B\| km | first maneuver: "Head **west**" means A > B, "Head **east**" means A < B |

Why SUB uses S and not E:
- A westbound route cannot stop at P0. Google loops 12 km to Eucla and back.
- From E[1..2] Google gives no compass heading ("Head toward Old Eyre Hwy").

On two other stretches, S83–S88 ("Head toward Koonalda Rd") and S138–S140 ("Head toward Cook Rd"),
there is also no compass heading. There SUB loads the route backwards, S[B]→S[A], and flips its
heading through a fixed table.

### 3. Reading Google honestly

- **Distance:** the exact metres come from Google's `/maps/preview/directions` payload, e.g.
  `[196762,"197 km",0]`. A reading is accepted only if:
  - those metres, rounded as Maps rounds, match the text on screen;
  - the page URL and the payload both carry this request's coordinates;
  - the value has been stable for 1 s.
- **Rejected routes:** any road other than National Highway 1 or A1, any turn (the Nullarbor has
  none, so a turn means a detour), and the Old Eyre Highway as a road travelled.
- **Zero:** counts as 0 only when origin equals destination and Maps says it "could not calculate
  driving directions". A timeout or blank panel is an error, never 0.

### 4. Decoding without arithmetic

- `units = round(distance_m / 1000)`. If the reading is more than 300 m from a whole unit, it is
  `AMBIGUOUS`: retry once, then error.
- `units` indexes `decode_tables.json`, generated once by `scripts/build_decode_tables.py`.
  - `ADD[units]` gives the result, wrapping at 256, plus Z and C.
  - `SUB["units:west|east|zero"]` gives the result (two's complement when A < B), plus Z and N.
  - CMP returns SUB's flags.
- Hex on the bus maps to an index through the same fixed tables.

### 5. Out-of-sync engineering

- **SYNC (default):**
  - Two headed Chrome windows load the same route in parallel, each after `about:blank` so the
    single-page app cannot show the previous route.
  - Both must decode the same answer. If they disagree, that is a DESYNC: both reload, up to 2
    times, then error.
  - `skew_ms` is the gap between the two windows finishing.
- **ASYNC:** one window, no blanking, no wait. It returns in about 0.6 s and is often flagged
  `stale_suspected`, because Maps has not updated its URL yet. Stale reads are reported, never
  hidden.

## Accuracy (measured live, 2026-11-28)

| Check | Result |
|-------|--------|
| Number-line checkpoints (45 routes) | all within ±1 m of k × 1000 m |
| Calibration (10 edge cases + 20 random) | 30/30 correct, worst residual 5 m (limit 300 m) |
| Smoke test (7 cases) | 7/7 correct, both windows agree, 0 retries |
| Scan of every SUB step, both directions (510 routes) | distances all correct; 14 lacked a compass heading (fixed above) |
| Latency | about 4 s per op in SYNC (about 5 s server round trip), about 0.6 s in ASYNC |

Known limits:
- SUB/CMP with both operands inside the two "Head toward" stretches returns `AMBIGUOUS`, about 0.1%
  of pairs.
- ADD points were checked by calibration and the smoke test, not a full scan.

## Setup

```
py -3.13 -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"
.venv/Scripts/python -m playwright install chromium
```

- **Profiles:** two windows (A, B) use locale `en-GB` and live in `.profiles/window_a|b`.
  - Accept Google consent once per profile.
  - Leave distance units on Automatic. Australian routes show km, and the startup self-test
    asserts km.
  - If a window's self-test fails, or `MAPS_PAYLOAD_UNREADABLE` appears, delete that folder under
    `.profiles/` and redo consent.
- **Screen:** run `scripts/detect_display.py` and copy the window bounds into `config.toml`. The
  demo screen is 1440x900 logical: two 720x540 windows across the top, with the dashboard below.

## Rebuilding the data (one-off, needs Google)

1. `scripts/build_number_line.py`: OSRM shape, Google checkpoints. Writes `number_line.json`.
2. `scripts/scan_number_line.py [--only S]`: routes every point in every role and logs problems.
3. `scripts/build_decode_tables.py`: writes `decode_tables.json`.
4. `python -m alu_maps.calibrate`: writes `calibration.json`. The ALU refuses requests
   (`NOT_CALIBRATED`) without it.

## Run

```
python -m alu_maps serve            # live Google (default)
python -m alu_maps serve --record   # live, also appends to tapes/<date>.jsonl
python -m alu_maps serve --replay   # from tapes/ (Wi-Fi down); replay: true
python -m alu_maps serve --fake     # no browser, 1-4 s fake delay; replay: true
python -m alu_maps serve --osrm     # emergency, labelled "OSRM (not Google)"
python -m alu_maps self-test        # per-window startup check
python -m alu_maps smoke            # 7 known cases; same mode flags
.venv/Scripts/python -m pytest -q   # 34 fake-backend tests, incl. every ADD/SUB pair
```

Endpoints: `GET /health`, `GET /number_line`, `GET /calibration`, `POST /alu`, `WS /ws`, and
`GET /` for the dashboard.

## Demo

1. Run `python -m alu_maps serve` and open `http://127.0.0.1:8002/`.
2. Check that `/health` shows `calibrated: true` and both self-tests `ok`.
3. Run ADD 0x03 + 0x05: both windows drive 8 km across the border, giving `0x08` and Google's
   time-zone warning.
4. Run ADD 0xFF + 0x01: 256 km, giving `0x00` with C and Z.
5. Run SUB 0x05 − 0x03 ("Head west", `0x02`), then CMP 0x03, 0x05 ("Head east", N = 1).
6. Flip to ASYNC to show stale reads being flagged.
7. If the Wi-Fi fails, use `--replay`.
