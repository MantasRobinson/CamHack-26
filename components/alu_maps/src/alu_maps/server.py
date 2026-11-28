"""HTTP + WebSocket server. Routes and transcodes only; every value comes from MapsALU."""

import asyncio
import contextlib
import logging
import mimetypes
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError

from .engine import MapsALU, load_json, now_ms
from .models import BACKEND_LABEL, AluError, AluRequest, AluResponse, Flags, Timestamps

mimetypes.add_type("text/javascript", ".js")
log = logging.getLogger("alu_maps.server")
STATIC_DIR = Path(__file__).resolve().parent / "static"
LOCAL_ORIGIN = r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$"


def _bad_input_frame(body: object, message: str, replay: bool) -> AluResponse:
    b = body if isinstance(body, dict) else {}

    def text(key: str, default: str) -> str:
        v = b.get(key, default)
        return v if isinstance(v, str) else default

    cycle = b.get("cycle_id")
    t = now_ms()
    return AluResponse(
        cycle_id=cycle if isinstance(cycle, int) and not isinstance(cycle, bool) else 0,
        dst=text("src", "UNKNOWN"),
        op=text("op", ""),
        addr=text("addr", "0x00"),
        data=None,
        flags=Flags(),
        sync_mode=text("sync_mode", "SYNC"),
        timestamps_ms=Timestamps(dispatched=t, completed=t, skew_ms=0),
        error={"code": "BAD_INPUT", "message": message},
        replay=replay,
    )


def create_app(alu: MapsALU, backend, mode: str) -> FastAPI:
    clients: set[WebSocket] = set()

    def health() -> dict:
        return {
            "component": "MAPS_ALU",
            "mode": mode,
            "backend": backend.name,
            "backend_label": BACKEND_LABEL[backend.name],
            "calibrated": alu.calibration is not None,
            "busy": alu.busy,
            "unit_m": alu.nl.unit_m,
            "self_test": backend.self_test_status(),
        }

    async def broadcast(kind: str, data: dict) -> None:
        for ws in list(clients):
            try:
                await ws.send_json({"type": kind, "data": data})
            except Exception:  # noqa: BLE001 dead client
                clients.discard(ws)

    alu.sinks.append(broadcast)
    tasks: set[asyncio.Task] = set()

    async def self_test() -> None:
        try:
            await backend.run_self_test()
        except Exception:
            log.exception("self-test crashed")

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        await backend.start()
        if hasattr(backend, "run_self_test"):
            task = asyncio.create_task(self_test())
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        try:
            yield
        finally:
            for task in list(tasks):
                task.cancel()
            await backend.close()

    app = FastAPI(title="MAPS_ALU", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=LOCAL_ORIGIN,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health")
    async def get_health() -> dict:
        return health()

    @app.get("/number_line")
    async def get_number_line() -> dict:
        return alu.nl.public()

    @app.get("/calibration")
    async def get_calibration():
        cal = alu.calibration if alu.calibration is not None else load_json("calibration.json")
        if cal is None:
            err = {"code": "NOT_CALIBRATED", "message": "no calibration.json"}
            return JSONResponse({"error": err}, status_code=503)
        return cal

    @app.post("/alu")
    async def post_alu(request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        try:
            req = AluRequest.model_validate(body)
        except ValidationError as e:
            msg = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors())
            frame = _bad_input_frame(body, msg, backend.replay)
            await broadcast("error", frame.error)
            return JSONResponse(frame.model_dump(), status_code=422)
        dispatched = now_ms()
        try:
            return (await alu.compute(req)).model_dump()
        except AluError as e:
            await broadcast("error", {"code": e.code, "message": e.message})
            frame = alu.error_frame(req, e, dispatched)
            return JSONResponse(frame.model_dump(), status_code=e.status)

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        clients.add(ws)
        try:
            await ws.send_json({"type": "hello", "data": health()})
            while True:
                await ws.receive_text()  # server-to-client only; wait for disconnect
        except WebSocketDisconnect:
            pass
        finally:
            clients.discard(ws)

    @app.get("/")
    async def index():
        page = STATIC_DIR / "index.html"
        if page.exists():
            return FileResponse(page, media_type="text/html")
        return PlainTextResponse("MAPS_ALU: see /health, /number_line, POST /alu")

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app
