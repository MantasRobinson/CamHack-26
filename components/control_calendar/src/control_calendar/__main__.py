"""python -m control_calendar {serve,setup-calendar,load,smoke}"""

from __future__ import annotations

import argparse
import json
import sys
import time

from .runtime import COMPONENT_DIR, Options, build_machine, load_options


def _apply(o: Options, args) -> Options:
    if getattr(args, "clock", None):
        o.clock = args.clock
    if getattr(args, "sync", None):
        o.sync_mode = args.sync
    if getattr(args, "mock", None) is not None:
        o.mock = {m.strip() for m in args.mock.split(",") if m.strip()}
    if getattr(args, "mock_latency", None) is not None:
        o.mock_latency_s = args.mock_latency
    if getattr(args, "alu_fast", False):
        o.alu_fast = True
    if getattr(args, "fake_calendar", False):
        o.fake_calendar = True
    if getattr(args, "port", None):
        o.port = args.port
    if not o.fake_calendar and not o.credentials.exists():
        print(f"[cu] {o.credentials} not found: using the in-memory FAKE calendar", file=sys.stderr)
        o.fake_calendar = True
    return o


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--mock", help="comma list of subsystems to mock: memory,disk,input,output,vram")
    p.add_argument("--mock-latency", type=float, help="seconds per mock memory access")
    p.add_argument("--fake-calendar", action="store_true", help="in-memory calendar (no Google)")
    p.add_argument("--sync", choices=["SYNC", "ASYNC"])
    p.add_argument("--alu-fast", action="store_true",
                   help="Maps ALU ops ASYNC (~0.6 s), redone in SYNC when flagged stale")


def cmd_serve(args) -> int:
    import uvicorn

    from .server import Hub, create_app

    o = _apply(load_options(), args)
    hub = Hub()
    machine = build_machine(o, emit=hub.publish)
    print(f"[cu] GCAL_CU on http://localhost:{o.port}  clock={o.clock} sync={o.sync_mode} "
          f"alu={'fast (ASYNC, verified)' if o.alu_fast else o.sync_mode} "
          f"calendar={machine.rom.kind} mocks={machine.subs.mocks() or 'none'}")  # fmt: skip
    uvicorn.run(create_app(machine, hub), host="127.0.0.1", port=o.port, log_level="warning")
    return 0


def cmd_setup(args) -> int:
    from .calendar_rom import FakeCalendar, GoogleCalendar
    from .setup import setup_calendars

    o = load_options()
    if args.fake:
        ids = setup_calendars(FakeCalendar())
        print(json.dumps(ids, indent=1))
        return 0
    if not o.credentials.exists():
        print(f"missing {o.credentials}: create an OAuth desktop client first (see README)")
        return 1
    ids = setup_calendars(GoogleCalendar(o.credentials, o.token))
    o.ids.parent.mkdir(parents=True, exist_ok=True)
    o.ids.write_text(json.dumps(ids, indent=1), encoding="utf-8")
    print(f"calendar ids saved to {o.ids.relative_to(COMPONENT_DIR)}")
    return 0


def cmd_smoke(args) -> int:
    """Run a program in-process to HLT with manual ticks and print what happened."""
    o = _apply(load_options(), args)
    events: list[tuple[str, dict]] = []

    def emit(kind, data):
        events.append((kind, data))
        if kind == "retire":
            st = data["state"]
            print(f"  retire #{data['cycle_id']:>3} pc_next={data['pc_next']} "
                  f"{data['duration_ms']:>7} ms  regs={st['regs']}")  # fmt: skip
        elif kind in ("error", "hazard", "halt"):
            print(f"  {kind}: {data}")

    machine = build_machine(o, emit=emit)
    machine.control("load", args.program)
    t0 = time.time()
    for _ in range(args.max_steps):
        if machine.state in ("halted", "paused"):
            break
        machine.control("step")
        machine.wait_idle(timeout_s=600)
    st = machine.get_state()
    print(f"state={machine.state} retired={st['retired']} outputs={st['outputs']} "
          f"in {round(time.time() - t0, 1)} s; calendar calls: "
          f"{len(getattr(machine.rom.backend, 'calls', []))}")  # fmt: skip
    return 0 if machine.state == "halted" else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="control_calendar")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve", help="run the CU service on port 8000")
    _common(s)
    s.add_argument("--clock", choices=["wikipedia", "manual"])
    s.add_argument("--port", type=int)
    s.set_defaults(fn=cmd_serve)
    c = sub.add_parser("setup-calendar", help="create/refresh the three calendars (idempotent)")
    c.add_argument("--fake", action="store_true", help="dry run against the fake calendar")
    c.set_defaults(fn=cmd_setup)
    m = sub.add_parser("smoke", help="run a program to HLT in-process")
    _common(m)
    m.add_argument("--program", default="fib_short")
    m.add_argument("--max-steps", type=int, default=400)
    m.set_defaults(fn=cmd_smoke)
    ld = sub.add_parser("load", help="load a program into a running CU (tools/load_program.py)")
    ld.add_argument("program")
    ld.add_argument("--url", default="http://localhost:8000")
    ld.set_defaults(fn=lambda a: _load(a))
    args = ap.parse_args(argv)
    return args.fn(args)


def _load(args) -> int:
    import httpx

    r = httpx.post(f"{args.url}/control", json={"action": "load", "program": args.program})
    print(r.status_code, r.text[:300])
    return 0 if r.status_code == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
