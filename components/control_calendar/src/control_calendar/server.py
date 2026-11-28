"""FastAPI service for GCAL_CU (docs/interfaces/control_unit.md)."""

from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel

from . import isa
from .calendar_rom import CalendarError
from .errors import CuError
from .programs import list_programs
from .sequencer import Machine

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATUS = {"NO_PROGRAM": 404, "HALTED": 409, "BAD_REQUEST": 422, "SUBSYSTEM_DOWN": 502}


class ControlBody(BaseModel):
    action: str
    program: str | None = None
    sync_mode: str | None = None


class MockInputBody(BaseModel):
    data: str


class Hub:
    """Fan-out of machine events to WebSocket clients; safe to call from any thread."""

    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.queues: set[asyncio.Queue] = set()
        self.mocks: list[str] = []
        self._lock = threading.Lock()

    def publish(self, kind: str, data: dict) -> None:
        msg = {"type": kind, "data": data, "mocks": self.mocks}
        if self.loop is None:
            return
        with self._lock:
            queues = list(self.queues)
        for q in queues:
            self.loop.call_soon_threadsafe(q.put_nowait, msg)


def create_app(machine: Machine, hub: Hub) -> FastAPI:
    hub.mocks = machine.subs.mocks()

    @asynccontextmanager
    async def lifespan(_app):
        hub.loop = asyncio.get_running_loop()
        yield

    app = FastAPI(title="GCAL_CU", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def health() -> dict:
        return {
            "component": "GCAL_CU",
            "state": machine.state,
            "sync_mode": machine.sync_mode,
            "clock": machine.clock,
            "calendar": machine.rom.kind,
            "pc_incrementer": "calendar" if machine.rom.kind == "ok" else "fake",
            "subsystems": machine.subs.health(),
        }

    def fail(exc: CuError) -> JSONResponse:
        return JSONResponse(
            {"ok": False, "error": {"code": exc.code, "message": exc.message}},
            status_code=STATUS.get(exc.code, 500),
        )

    @app.get("/health")
    def get_health():
        return health()

    @app.get("/state")
    def get_state():
        try:
            return machine.get_state()
        except CuError as exc:
            return fail(exc)

    @app.get("/decoder")
    def get_decoder():
        try:
            cells = machine.rom.read_grid()
        except CalendarError as exc:
            return fail(CuError("CALENDAR_ERROR", str(exc)))
        return {
            "rom_week_start": isa.ROM_WEEK_START,
            "rows": [
                {"opcode": op, "mnemonic": isa.MNEMONIC[op], "slot": isa.ROW_SLOT[op][0]}
                for op in isa.OPCODES
            ],
            "columns": [{"day": c["day"], "Z": c["Z"], "N": c["N"]} for c in isa.COLUMNS],
            "cells": cells,
        }

    @app.get("/programs")
    def get_programs():
        return list_programs()

    @app.post("/control")
    def post_control(body: ControlBody):
        try:
            result = machine.control(body.action, body.program, body.sync_mode)
        except CuError as exc:
            return fail(exc)
        hub.publish("control", {"action": body.action, "health": health()})
        out = {"ok": True, "health": health(), "state": machine.get_state()}
        if result is not None:
            out["tick"] = result
        return out

    @app.post("/tick")
    async def post_tick(request: Request):
        try:
            info = await request.json()
        except ValueError:
            info = {}
        return machine.tick(info if isinstance(info, dict) else {})

    @app.post("/mock/input")
    def post_mock_input(body: MockInputBody):
        dev = machine.subs.input
        if dev.kind != "mock":
            return fail(CuError("BAD_REQUEST", "input is live, not mocked"))
        try:
            dev.push(body.data)
        except CuError as exc:
            return fail(CuError("BAD_REQUEST", exc.message))
        return {"ok": True, "data": isa.canonical(body.data), "ready": True}

    @app.websocket("/ws")
    async def ws(socket: WebSocket):
        await socket.accept()
        q: asyncio.Queue = asyncio.Queue()
        with hub._lock:
            hub.queues.add(q)
        try:
            h = await asyncio.to_thread(health)
            await socket.send_json({"type": "hello", "data": h, "mocks": hub.mocks})
            while True:
                await socket.send_json(await q.get())
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            with hub._lock:
                hub.queues.discard(q)

    @app.get("/")
    def index():
        page = STATIC_DIR / "index.html"
        if page.is_file():
            return FileResponse(page)
        return PlainTextResponse(
            "GCAL_CU control unit. Dashboard not built yet (static/index.html).\n"
            "Endpoints: /health /state /decoder /programs POST /control POST /tick WS /ws\n"
        )

    @app.get("/static/{path:path}")
    def static(path: str):
        root = STATIC_DIR.resolve()
        target = (root / path).resolve()
        if root not in target.parents or not target.is_file():
            return Response(status_code=404)
        return FileResponse(target)

    return app
