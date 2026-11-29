"""Configuration and wiring: config.toml + CLI options -> calendar, subsystems, machine."""

from __future__ import annotations

import json
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import adapters
from .adapters.clock import ClockLink
from .calendar_rom import CalendarError, CalendarROM, FakeCalendar, GoogleCalendar
from .sequencer import Machine
from .setup import setup_calendars

COMPONENT_DIR = Path(__file__).resolve().parents[2]


@dataclass
class Options:
    port: int = 8000
    sync_mode: str = "SYNC"
    clock: str = "manual"
    clock_edges: str = "rising"
    trace_scale: float = 60.0
    trace_start: str = "2001-01-08"
    mock: set[str] = field(default_factory=set)
    mock_latency_s: float = 0.0
    fake_calendar: bool = False
    urls: dict[str, str] = field(default_factory=dict)
    credentials: Path = COMPONENT_DIR / "secrets/credentials.json"
    token: Path = COMPONENT_DIR / "secrets/token.json"
    ids: Path = COMPONENT_DIR / "secrets/calendars.json"


def load_options(path: Path = COMPONENT_DIR / "config.toml") -> Options:
    cfg = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    cu, cal = cfg.get("cu", {}), cfg.get("calendar", {})
    o = Options(
        port=int(os.environ.get("CU_PORT", cu.get("port", 8000))),
        sync_mode=cu.get("sync_mode", "SYNC"),
        clock=cu.get("clock", "manual"),
        clock_edges=cu.get("clock_edges", "rising"),
        trace_scale=float(cu.get("trace_scale", 60.0)),
        trace_start=cu.get("trace_start", "2001-01-08"),
        mock=set(cu.get("mock", [])),
        mock_latency_s=float(cu.get("mock_latency_s", 0.0)),
        urls=cfg.get("urls", {}),
    )
    for key in ("credentials", "token", "ids"):
        if key in cal:
            setattr(o, key, COMPONENT_DIR / cal[key])
    return o


def open_calendar(o: Options, log=print):
    """(backend, ids). The fake calendar is built from microcode.yaml on every start."""
    if o.fake_calendar:
        backend = FakeCalendar()
        return backend, setup_calendars(backend, log=log)
    backend = GoogleCalendar(o.credentials, o.token)
    if not o.ids.exists():
        raise CalendarError(f"{o.ids} missing: run `python -m control_calendar setup-calendar`")
    return backend, json.loads(o.ids.read_text(encoding="utf-8"))


def build_machine(o: Options, emit=None, log=print) -> Machine:
    backend, ids = open_calendar(o, log)
    subs = adapters.build(o.urls, o.mock, o.mock_latency_s)
    for name in subs.mocks():
        log(f"[cu] {name}: MOCK")
    return Machine(
        CalendarROM(backend, ids),
        subs,
        emit,
        sync_mode=o.sync_mode,
        clock=o.clock,
        clock_edges=o.clock_edges,
        trace_scale=o.trace_scale,
        trace_start=o.trace_start,
        log=log,
        clock_link=ClockLink(o.urls["clock"])
        if o.clock == "wikipedia" and o.urls.get("clock")
        else None,
    )
