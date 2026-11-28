# Control Calendar dashboard

The CU serves `index.html` at `http://localhost:8000/`. The page is self-contained:
vanilla HTML/CSS/JS, inline display lookup tables, no build step or external assets.
The optional ALU tile is loaded from localhost:8002 only in the full live view.

- `/?mock=1` automatically runs the assembled `fib_short` instruction sequence
  through an offline micro-op simulator. No HTTP requests or WebSockets are opened
  by the page. Reset or Load returns to idle; Run resumes clock ticks, Step issues
  one tick, and Pause lets in-flight instructions finish.
- `/?compact=1` fits a 1440 × 360 viewport. Combine with `&mock=1` for an offline
  motherboard tile. Full view works at 1280 px and wider.
- ASYNC allows genuine shared mock-state races, so it demonstrates overlapping
  instruction traces and hazards rather than guaranteeing correct Fibonacci output.
- Select a cycle in the sequencer to inspect it during overlapping execution.
  Click a ROM cell to inspect its microcode; the instruction-register outline keeps
  tracking the selected execution cycle. The next micro-op message restores the
  selected cycle's live sequencer view.
- Trace bars use 32 px per second and retain 160 cycles. Clock and raw event logs
  retain 200 and 600 messages respectively, following new entries until scrolled up.
- All live data conversions use fixed display tables. Arithmetic on machine values
  is restricted to the offline simulator.
- The full view's **PC INCREMENTER · GOOGLE CALENDAR** panel shows the latest
  recurrence occurrence, latency, and eight completed steps (newest first). The
  result PC comes from the matching cycle's retire event; until that event arrives,
  it shows a dash and "awaiting retire". Reset and Load clear this history.
  `/health.pc_incrementer` marks the source LIVE (`calendar`) or MOCK (`fake`).
  Mock Calendar PC_INC steps take 200–600 ms. The optional ALU tile animates only
  ADD, SUB and CMP operations.

## Browser verification

`dashboard-check.cjs` uses `playwright-core` and installed Chrome; these are test
tools only, with no effect on the delivered page. Put `playwright-core` on Node's
module path (or `NODE_PATH`), then run:

```powershell
node components/control_calendar/src/control_calendar/static/dashboard-check.cjs
```

Set `CHROME_PATH` if Chrome is installed elsewhere. Set `CU_SCREENSHOTS=1` to save
`.qa-full.png` and `.qa-compact.png` beside the page. The test intercepts all HTTP
and WebSocket traffic; it needs no running services or internet connection.

Checks cover complete Fibonacci execution, all five JZ column selections, duration
scaling, SYNC drops, ASYNC hazard lanes, reset, compact bounds, live fixtures,
initial hello/snapshot ordering, POST payloads, guarded micro-ops, text escaping,
log scroll behavior, error presentation, reconnect snapshots, Calendar increment
timings, out-of-order recurrence/result pairing, history limits, and ALU message
filtering. It asserts no
script or unexpected console errors. The deliberately unavailable optional ALU
produces one expected browser HTTP 503 diagnostic and its panel remains hidden.

No backend changes are required. The dashboard follows `docs/interfaces/control_unit.md`.
