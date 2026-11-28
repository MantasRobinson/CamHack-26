"""HTTP server for TWITCH_IN (chatinput) on port 8005.

Zero runtime arithmetic on data values; never invokes cpu.reference.run().
"""

from __future__ import annotations

import asyncio
import queue
import threading
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import Body, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from .core import ChatInput
from .twitch import TwitchSource

BYTE_TO_HEX: tuple[str, ...] = tuple(f"0x{b:02X}" for b in range(256))
HEX_TO_BYTE: dict[str, int] = {}
for _b in range(256):
    HEX_TO_BYTE[f"0x{_b:02X}"] = _b
    HEX_TO_BYTE[f"0x{_b:02x}"] = _b
    HEX_TO_BYTE[f"0X{_b:02X}"] = _b
    HEX_TO_BYTE[f"0X{_b:02x}"] = _b
    HEX_TO_BYTE[str(_b)] = _b

DEFAULT_PORT = 8005


class InputError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class LatchReadRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sync_mode: Literal["SYNC", "ASYNC"] = "SYNC"
    timeout_s: float | None = None


class FakePushRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    byte: str | int | None = None
    data: str | int | None = None


def _resolve_byte(raw: str | int | None, what: str = "byte") -> int:
    if isinstance(raw, bool):
        raise InputError(400, "BAD_INPUT", f"Invalid {what}: {raw!r}")
    if isinstance(raw, int):
        if 0 <= raw <= 255:
            return raw
        raise InputError(400, "BAD_INPUT", f"{what} out of range (0..255): {raw}")
    if isinstance(raw, str):
        val = HEX_TO_BYTE.get(raw.strip())
        if val is not None:
            return val
    raise InputError(400, "BAD_INPUT", f"Invalid {what}: {raw!r}")


class InputService:
    """Thread-safe input latch service over ChatInput.input_device."""

    def __init__(
        self,
        *,
        channel: str | None = None,
        fake: bool = False,
        cooldown: float = 5.0,
        anyone_controls: bool = False,
        default_sync_timeout_s: float = 90.0,
    ) -> None:
        if not fake and not channel:
            raise ValueError("Provide a Twitch channel name or fake=True")
        self.mode = "fake" if fake else "live"
        self.channel = None if fake else channel
        self.default_sync_timeout_s = default_sync_timeout_s
        source = None if fake else TwitchSource(channel or "")
        self.chat = ChatInput(
            source,
            cooldown=0.0 if fake else cooldown,
            control_from="anyone" if anyone_controls else "owner",
            skip_backlog=not fake,
        )
        self._lock = threading.Lock()
        self._last_latched = BYTE_TO_HEX[0]
        self._started = False

    def start(self) -> None:
        if self.mode == "live" and not self._started:
            self.chat.start()
            self._started = True

    def _peek_head(self) -> int | None:
        q = self.chat.input_device._q
        with q.mutex:
            return q.queue[0] if q.queue else None

    def health(self) -> dict[str, Any]:
        head = self._peek_head()
        return {
            "status": "ok",
            "component": "TWITCH_IN",
            "mode": self.mode,
            "channel": self.channel,
            "ready": head is not None,
            "buffered": len(self.chat.input_device),
        }

    def latch(self) -> dict[str, Any]:
        head = self._peek_head()
        with self._lock:
            last = self._last_latched
        return {
            "ready": head is not None,
            "data": BYTE_TO_HEX[head] if head is not None else last,
            "buffered": len(self.chat.input_device),
            "src": "TWITCH_IN",
            "error": None,
        }

    def read_latch(
        self, sync_mode: str = "SYNC", timeout_s: float | None = None
    ) -> tuple[int, dict[str, Any]]:
        mode = sync_mode.strip().upper()
        if mode not in {"SYNC", "ASYNC"}:
            raise InputError(400, "BAD_INPUT", f"sync_mode must be SYNC or ASYNC, got {sync_mode!r}")

        if mode == "ASYNC":
            try:
                val = self.chat.input_device._q.get_nowait()
                hex_val = BYTE_TO_HEX[val]
                with self._lock:
                    self._last_latched = hex_val
                return 200, {
                    "data": hex_val,
                    "stale": False,
                    "ready": self.chat.input_device.available(),
                    "src": "TWITCH_IN",
                    "sync_mode": mode,
                    "error": None,
                }
            except queue.Empty:
                with self._lock:
                    last = self._last_latched
                return 200, {
                    "data": last,
                    "stale": True,
                    "ready": False,
                    "src": "TWITCH_IN",
                    "sync_mode": mode,
                    "error": None,
                }

        wait_s = self.default_sync_timeout_s if timeout_s is None else float(timeout_s)
        try:
            val = self.chat.input_device.read(timeout=wait_s)
        except queue.Empty:
            return 504, {
                "data": None,
                "error": {
                    "code": "INPUT_TIMEOUT",
                    "message": f"No !in byte received within {wait_s:.1f}s",
                },
            }
        hex_val = BYTE_TO_HEX[val]
        with self._lock:
            self._last_latched = hex_val
        return 200, {
            "data": hex_val,
            "stale": False,
            "ready": self.chat.input_device.available(),
            "src": "TWITCH_IN",
            "sync_mode": mode,
            "error": None,
        }

    def fake_push(self, raw_byte: str | int | None) -> dict[str, Any]:
        if self.mode != "fake":
            raise InputError(422, "NOT_FAKE_MODE", "/fake/push is only available in --fake mode")
        val = _resolve_byte(raw_byte, "byte")
        if not self.chat.input_device.push(val):
            raise InputError(409, "BUFFER_FULL", "Input FIFO buffer is full")
        return {
            "ok": True,
            "data": BYTE_TO_HEX[val],
            "ready": True,
            "buffered": len(self.chat.input_device),
        }


def create_app(service: InputService) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        service.start()
        yield

    app = FastAPI(title="TWITCH_IN", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _err(exc: InputError) -> JSONResponse:
        return JSONResponse(
            {"data": None, "error": {"code": exc.code, "message": exc.message}},
            status_code=exc.status_code,
        )

    @app.get("/health")
    def get_health() -> dict[str, Any]:
        return service.health()

    @app.get("/latch")
    def get_latch() -> dict[str, Any]:
        return service.latch()

    @app.post("/latch/read")
    async def post_latch_read(req: LatchReadRequest | None = Body(default=None)):
        sync_mode = req.sync_mode if req else "SYNC"
        timeout_s = req.timeout_s if req else None
        try:
            status, payload = await asyncio.to_thread(service.read_latch, sync_mode, timeout_s)
        except InputError as exc:
            return _err(exc)
        return JSONResponse(payload, status_code=status)

    @app.post("/fake/push")
    def post_fake_push(req: FakePushRequest):
        raw = req.byte if req.byte is not None else req.data
        try:
            return service.fake_push(raw)
        except InputError as exc:
            return _err(exc)

    return app
