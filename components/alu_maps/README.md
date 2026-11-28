# alu_maps (MAPS_ALU)

An 8-bit ALU whose arithmetic is done by Google Maps. Operands are points on a number line along the
Eyre Highway (National Highway 1 / A1); the driving distance between two points is the answer. The
server only routes and transcodes: every value comes from decoding a Maps route through committed
lookup tables. Errors never produce values. Contract: `docs/interfaces/alu.md`. Port 8002.

## Pitch

Zero sits at the WA/SA border beside Border Village. The west side keeps the unofficial UTC+8:45 used from Border Village to shortly east of Caiguna, and just east of Border Village the clock jumps to South Australian time (UTC+10:30 during SA daylight saving). Google Maps itself warns that the destination is in a different time zone.

P0 is on the WA side, about 65 m west of the border.

## How it works

- ADD A+B: route W[A] to E[B]. SUB / CMP: route S[A] to S[B], where S[k] = E[k+1], because westbound
  routes cannot stop at P0 (they loop west of the WA border checkpoint).
- Exact metres come from the `/maps/preview/directions` payload and must agree with the displayed
  text; there is no fallback to the text.
- The route is decoded through `decode_tables.json` into result, Z, N, C.
- Rejected: roads other than National Highway 1 / A1, any turn maneuver, Old Eyre as a road travelled.

## Setup

```
py -3.13 -m venv .venv
.venv/Scripts/python -m pip install -e ".[dev]"
.venv/Scripts/python -m playwright install chromium
```

## Browser profiles

Two headed windows (A and B), locale `en-GB`, profiles in `.profiles/window_a|b`.

- Accept Google consent once per profile.
- Leave distance units on Automatic: Australian routes show km, and the self-test asserts km.
- If a window's self-test fails or `MAPS_PAYLOAD_UNREADABLE` appears, delete that folder under
  `.profiles/` and redo consent.
- Window bounds and screen size: run `scripts/detect_display.py`, then edit `config.toml`.

## Building the data

1. `scripts/build_number_line.py`: OSRM shape only; Google supplies the checkpoints. Writes `number_line.json`.
2. `scripts/scan_number_line.py`: scans the line for problem points.
3. `scripts/build_decode_tables.py`: writes `decode_tables.json`.
4. `python -m alu_maps.calibrate`: routes known pairs through Google and writes `calibration.json`.
   The ALU refuses requests (`NOT_CALIBRATED`) until it passes.

## Run

```
python -m alu_maps serve            # live Google (default), 127.0.0.1:$ALU_PORT or 8002
python -m alu_maps serve --record   # live, also writes tapes/<UTC date>.jsonl
python -m alu_maps serve --replay   # serve from tapes/
python -m alu_maps serve --fake     # fake backend, 1-4 s delay
python -m alu_maps serve --osrm     # emergency; labelled "OSRM (not Google)"
python -m alu_maps self-test        # per-window check, prints JSON
python -m alu_maps smoke            # 7 known cases (accepts the same mode flags)
```

Endpoints: `GET /health`, `GET /number_line`, `GET /calibration`, `POST /alu`, `WS /ws`, `GET /`
(dashboard tile).

## SYNC vs ASYNC

`sync_mode` SYNC loads the route in both windows and requires them to agree (retries, then
`DESYNC`). ASYNC uses window A only and is faster; a page URL that does not match the request sets
`stale_suspected`.

## Demo

1. `python -m alu_maps serve`; open `http://127.0.0.1:8002/`.
2. Confirm `/health` shows `calibrated: true` and both self-tests `ok`.
3. POST `ADD 0x03 + 0x05` and watch the route load in both windows: `0x08`.
4. Show the carry: `0xFF + 0x01` gives `0x00` with C and Z.
5. Show `SUB` and `CMP`, then the time-zone warning on the border route.
6. No network or Google trouble: switch to `--replay` or `--fake`.
