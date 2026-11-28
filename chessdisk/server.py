"""HTTP server for LICHESS_HDD (chessdisk) on port 8004."""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from .drive import Drive, LichessStudyStore
from .lichess import FakeLichessClient, LichessClient
from .sector import CorruptSector

BYTE_TO_HEX: tuple[str, ...] = tuple(f"0x{b:02X}" for b in range(256))
HEX_TO_BYTE: dict[str, int] = {}
for _b in range(256):
    HEX_TO_BYTE[f"0x{_b:02X}"] = _b
    HEX_TO_BYTE[f"0x{_b:02x}"] = _b
    HEX_TO_BYTE[f"0X{_b:02X}"] = _b
    HEX_TO_BYTE[f"0X{_b:02x}"] = _b
    HEX_TO_BYTE[str(_b)] = _b

DEFAULT_PORT = 8004


class DiskError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class DiskWriteRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    data: str | int
    sync_mode: Literal["SYNC", "ASYNC"] = "SYNC"


def _resolve_byte(raw: str | int, what: str = "byte") -> int:
    if isinstance(raw, bool):
        raise DiskError(400, "BAD_INPUT", f"Invalid {what}: {raw!r}")
    if isinstance(raw, int):
        if 0 <= raw <= 255:
            return raw
        raise DiskError(400, "BAD_INPUT", f"{what} out of range (0..255): {raw}")
    if isinstance(raw, str):
        val = HEX_TO_BYTE.get(raw.strip())
        if val is not None:
            return val
    raise DiskError(400, "BAD_INPUT", f"Invalid {what}: {raw!r}")


class DiskService:
    """Thread-safe MMIO sector/data device backed by chessdisk.Drive."""

    def __init__(self, drive: Drive, *, mode: str = "live") -> None:
        self.drive = drive
        self.mode = mode
        self._lock = threading.Lock()
        self._sector_idx = 0
        self._sector_hex = BYTE_TO_HEX[0]

    def health(self) -> dict[str, Any]:
        with self._lock:
            sector = self._sector_hex
        return {
            "status": "ok",
            "component": "LICHESS_HDD",
            "mode": self.mode,
            "sectors": self.drive.num_sectors,
            "sector": sector,
            "stale_reads": self.drive.stale_reads,
        }

    def get_sector(self) -> dict[str, Any]:
        with self._lock:
            sector = self._sector_hex
        return {
            "data": sector,
            "addr": "0x22",
            "src": "LICHESS_HDD",
            "error": None,
        }

    def set_sector(self, raw_data: str | int) -> dict[str, Any]:
        idx = _resolve_byte(raw_data, "sector")
        if idx >= self.drive.num_sectors:
            raise DiskError(
                400,
                "BAD_SECTOR",
                f"Sector {BYTE_TO_HEX[idx]} out of range (0..{self.drive.num_sectors - 1})",
            )
        with self._lock:
            self._sector_idx = idx
            self._sector_hex = BYTE_TO_HEX[idx]
            sector = self._sector_hex
        return {
            "ok": True,
            "data": sector,
            "addr": "0x22",
            "src": "LICHESS_HDD",
            "error": None,
        }

    def get_data(self, sync_mode: str = "SYNC") -> dict[str, Any]:
        with self._lock:
            idx = self._sector_idx
            sector_hex = self._sector_hex
            try:
                sector = self.drive.read(idx)
            except CorruptSector as exc:
                raise DiskError(502, "DISK_CORRUPT", str(exc)) from exc
            except Exception as exc:
                raise DiskError(502, "DISK_ERROR", str(exc)) from exc
            val = sector.payload[0] if sector.payload else 0
            stale_reads = self.drive.stale_reads
        return {
            "data": BYTE_TO_HEX[val],
            "sector": sector_hex,
            "addr": "0x23",
            "src": "LICHESS_HDD",
            "sync_mode": sync_mode,
            "stale_reads": stale_reads,
            "error": None,
        }

    def set_data(self, raw_data: str | int, sync_mode: str = "SYNC") -> dict[str, Any]:
        val = _resolve_byte(raw_data, "data")
        mode = sync_mode.strip().upper()
        if mode not in {"SYNC", "ASYNC"}:
            raise DiskError(400, "BAD_INPUT", f"sync_mode must be SYNC or ASYNC, got {sync_mode!r}")
        with self._lock:
            idx = self._sector_idx
            sector_hex = self._sector_hex
            try:
                self.drive.write(idx, bytes([val]), wait=(mode == "SYNC"))
            except (TimeoutError, Exception) as exc:
                raise DiskError(502, "DISK_ERROR", str(exc)) from exc
            stale_reads = self.drive.stale_reads
        return {
            "ok": True,
            "data": BYTE_TO_HEX[val],
            "sector": sector_hex,
            "addr": "0x23",
            "src": "LICHESS_HDD",
            "sync_mode": mode,
            "stale_reads": stale_reads,
            "error": None,
        }


def _load_env_files() -> None:
    """Silently load repo root .env without overwriting existing env vars."""
    env_path = Path(__file__).resolve().parents[1] / ".env"
    if not env_path.is_file():
        return
    try:
        from dotenv import load_dotenv

        load_dotenv(env_path, override=False)
    except ImportError:
        pass


def build_service(
    *,
    fake: bool = False,
    sectors: int = 16,
    stale_reads: int = 0,
    state_file: Path = Path(".chessdisk.json"),
) -> DiskService:
    _load_env_files()
    if fake:
        client = FakeLichessClient(stale_reads=stale_reads)
        store = LichessStudyStore.format(client, num_sectors=sectors)
        drive = Drive(store, backoff=0.01)
        return DiskService(drive, mode="fake")
    token = os.environ.get("LICHESS_TOKEN", "").strip()
    if not token:
        raise RuntimeError("LICHESS_TOKEN is not set (or pass --fake for offline mode)")
    if not state_file.exists():
        raise RuntimeError(f"{state_file} not found: run `python -m chessdisk format` first")
    import json

    study_id = json.loads(state_file.read_text(encoding="utf-8"))["study_id"]
    drive = Drive(LichessStudyStore(LichessClient(token), study_id))
    return DiskService(drive, mode="live")


def create_app(service: DiskService) -> FastAPI:
    app = FastAPI(title="LICHESS_HDD", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _err(exc: DiskError) -> JSONResponse:
        return JSONResponse(
            {"data": None, "error": {"code": exc.code, "message": exc.message}},
            status_code=exc.status_code,
        )

    @app.get("/health")
    def get_health() -> dict[str, Any]:
        return service.health()

    @app.get("/disk/sector")
    def get_sector() -> dict[str, Any]:
        return service.get_sector()

    @app.post("/disk/sector")
    def post_sector(req: DiskWriteRequest):
        try:
            return service.set_sector(req.data)
        except DiskError as exc:
            return _err(exc)

    @app.get("/disk/data")
    def get_data(sync_mode: Literal["SYNC", "ASYNC"] = Query("SYNC")):
        try:
            return service.get_data(sync_mode=sync_mode)
        except DiskError as exc:
            return _err(exc)

    @app.post("/disk/data")
    def post_data(req: DiskWriteRequest):
        try:
            return service.set_data(req.data, sync_mode=req.sync_mode)
        except DiskError as exc:
            return _err(exc)

    return app
