#!/usr/bin/env python3
"""
spotify_mem.py — Pure Spotify RAM Subsystem Service (OOS-8)

Provides flat, byte-addressable RAM backed by a Spotify playlist for the
external OOS-8 CPU and control unit. Transcodes bytes <-> Spotify track URIs via
the shared 16-nibble lookup table in lut.json, enforces Spotify 2026 /items API
compliance (targeted offset={2*addr}&limit=2 reads, atomic full-bank
GET -> splice -> PUT writes, never DELETE by URI, never /tracks), and provides
SYNC/ASYNC coherence barriers, automatic OAuth refresh, rate limiting, and
429 QUOTA_EXCEEDED failover to in-memory mock mode.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import httpx
from dotenv import load_dotenv
from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

# ---------------------------------------------------------------------------
# Static Lookup Tables (zero user-program arithmetic at runtime)
# ---------------------------------------------------------------------------

LUT_PATH = Path(__file__).with_name("lut.json")
with LUT_PATH.open("r", encoding="utf-8") as _lut_file:
    SPOTIFY_LUT: list[str] = json.load(_lut_file)

if len(SPOTIFY_LUT) != 16:
    raise ValueError(f"lut.json must contain exactly 16 track URIs, got {len(SPOTIFY_LUT)}")

BYTE_TO_TRACKS: tuple[tuple[str, str], ...] = tuple(
    (hi_uri, lo_uri) for hi_uri in SPOTIFY_LUT for lo_uri in SPOTIFY_LUT
)
TRACKS_TO_BYTE: dict[tuple[str, str], int] = {
    pair: byte_val for byte_val, pair in enumerate(BYTE_TO_TRACKS)
}
BYTE_TO_HEX: tuple[str, ...] = tuple(f"0x{b:02X}" for b in range(256))
HEX_TO_BYTE: dict[str, int] = {}
for _b in range(256):
    HEX_TO_BYTE[f"0x{_b:02X}"] = _b
    HEX_TO_BYTE[f"0x{_b:02x}"] = _b
    HEX_TO_BYTE[f"0X{_b:02X}"] = _b
    HEX_TO_BYTE[f"0X{_b:02x}"] = _b
    HEX_TO_BYTE[str(_b)] = _b

MAX_BANK_SIZE = 50
# The ROM is its own playlist and may be longer than a RAM bank: up to 256 instructions (the
# whole PC range) = 512 bytes = 1024 tracks, written and read in pages of SPOTIFY_PAGE tracks.
MAX_ROM_SIZE = 512
SPOTIFY_PAGE = 100
ADDR_TO_SLOTS: tuple[tuple[int, int], ...] = tuple((2 * i, 2 * i + 1) for i in range(MAX_ROM_SIZE))
INSTR_TO_BYTES: tuple[tuple[int, int], ...] = tuple(
    (2 * k, 2 * k + 1) for k in range(MAX_ROM_SIZE // 2)
)
ADDR_NEXT: tuple[int, ...] = tuple(i + 1 for i in range(256))
HEX_NIBBLES: tuple[str, ...] = tuple(f"0x{n:X}" for n in range(16))
MOCK_LUT_METADATA: tuple[dict[str, Any], ...] = tuple(
    {
        "nibble": idx,
        "hex": HEX_NIBBLES[idx],
        "uri": uri,
        "track_id": uri.rsplit(":", 1)[-1],
        "name": f"Nibble {HEX_NIBBLES[idx]} Track",
        "artist": "OOS-8 Mock LUT",
        "album_art": "",
    }
    for idx, uri in enumerate(SPOTIFY_LUT)
)
PLAYER_HTML_PATH = Path(__file__).parent / "static" / "ram_player.html"

OPCODE_META: dict[int, tuple[str, str]] = {
    0x00: ("HALT", "CONTROL"),
    0x01: ("LOAD", "MEMORY"),
    0x02: ("LOADI", "MEMORY"),
    0x03: ("STORE", "MEMORY"),
    0x0F: ("NOP", "CONTROL"),
    0x10: ("ADD", "ALU"),
    0x11: ("ADDI", "ALU"),
    0x12: ("SUB", "ALU"),
    0x13: ("SUBI", "ALU"),
    0x20: ("JMP", "BRANCH"),
    0x21: ("JZ", "BRANCH"),
    0x22: ("JNZ", "BRANCH"),
    0x23: ("JC", "BRANCH"),
    0x30: ("IN", "IO"),
    0x31: ("OUT", "IO"),
}

SPOTIFY_API_BASE = "https://api.spotify.com/v1"
SPOTIFY_TOKEN_URL = "https://accounts.spotify.com/api/token"


def _load_env_files() -> None:
    """Load .env silently without overwriting existing env vars or logging secrets."""
    for candidate in (
        Path(__file__).with_name(".env"),
        Path(__file__).resolve().parents[2] / ".env",
    ):
        if candidate.is_file():
            load_dotenv(candidate, override=False)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


# ---------------------------------------------------------------------------
# Request / Response Models
# ---------------------------------------------------------------------------


class ModeRequest(BaseModel):
    sync_mode: Literal["SYNC", "ASYNC"]


class WriteByteRequest(BaseModel):
    value: int = Field(..., ge=0, le=255)


class FlashRequest(BaseModel):
    bytes: list[int | str]


class ListenRequest(BaseModel):
    device_id: str | None = None


class MemReadRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    addr: str | int
    sync_mode: Literal["SYNC", "ASYNC"] | None = None


class MemWriteRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    addr: str | int
    data: str | int
    sync_mode: Literal["SYNC", "ASYNC"] | None = None


class MemResetRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sync_mode: Literal["SYNC", "ASYNC"] | None = None


class RomLoadRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    words: list[list[str | int]]
    sync_mode: Literal["SYNC", "ASYNC"] | None = None


def _resolve_byte_param(raw: str | int, label: str = "value") -> int:
    if isinstance(raw, bool):
        raise HTTPException(status_code=400, detail=f"Invalid {label}: {raw!r}")
    if isinstance(raw, int):
        if 0 <= raw <= 255:
            return raw
        raise HTTPException(status_code=400, detail=f"{label} out of range (0..255): {raw}")
    if isinstance(raw, str):
        found = HEX_TO_BYTE.get(raw.strip())
        if found is not None:
            return found
    raise HTTPException(status_code=400, detail=f"Invalid {label}: {raw!r}")


# ---------------------------------------------------------------------------
# OAuth Token Manager & Async Rate Limiter
# ---------------------------------------------------------------------------


class SpotifyTokenManager:
    """Automatically refreshes Spotify OAuth access tokens with a 60s buffer."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        http_client: httpx.AsyncClient,
        refresh_buffer_s: float = 60.0,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._refresh_token = refresh_token
        self._http = http_client
        self._refresh_buffer_s = refresh_buffer_s
        self._access_token: str | None = None
        self._expires_at: float = 0.0
        self._lock = asyncio.Lock()

    def invalidate(self) -> None:
        self._access_token = None
        self._expires_at = 0.0

    async def get_token(self, force_refresh: bool = False) -> str:
        async with self._lock:
            now = time.monotonic()
            if (
                not force_refresh
                and self._access_token is not None
                and now < (self._expires_at - self._refresh_buffer_s)
            ):
                return self._access_token

            if not (self._client_id and self._client_secret and self._refresh_token):
                raise HTTPException(
                    status_code=500,
                    detail="Spotify OAuth credentials missing in environment/.env",
                )

            creds = base64.b64encode(
                f"{self._client_id}:{self._client_secret}".encode("utf-8")
            ).decode("ascii")
            resp = await self._http.post(
                SPOTIFY_TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": self._refresh_token,
                },
                headers={
                    "Authorization": f"Basic {creds}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                timeout=15.0,
            )
            if resp.status_code != 200:
                raise HTTPException(
                    status_code=502,
                    detail=f"Spotify token refresh failed with HTTP {resp.status_code}",
                )
            payload = resp.json()
            token = payload.get("access_token")
            if not token:
                raise HTTPException(status_code=502, detail="Spotify token response missing token")
            expires_in = float(payload.get("expires_in", 3600))
            self._access_token = str(token)
            self._expires_at = time.monotonic() + expires_in
            return self._access_token


class AsyncRateLimiter:
    """Shared async rate limiter enforcing minimum spacing between live API calls."""

    def __init__(self, min_interval_ms: int = 350) -> None:
        self._min_interval_s = max(0.0, min_interval_ms / 1000.0)
        self._lock = asyncio.Lock()
        self._last_call: float = 0.0

    async def wait(self) -> None:
        if self._min_interval_s <= 0:
            return
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_call
            if self._last_call > 0 and elapsed < self._min_interval_s:
                await asyncio.sleep(self._min_interval_s - elapsed)
            self._last_call = time.monotonic()


class QuotaTracker:
    """Tracks rolling 24h Spotify API calls and 429 Retry-After cooldown locally."""

    WINDOW_S = 86400.0

    def __init__(
        self,
        budget_24h: int = 1000,
        state_path: Path | None = None,
        app_fingerprint: str = "",
    ) -> None:
        self.budget_24h = max(1, int(budget_24h))
        self._state_path = state_path
        self.app_fingerprint = app_fingerprint
        self._timestamps: list[float] = []
        self._cooldown_until: float = 0.0
        self._load()

    def _load(self) -> None:
        if not self._state_path or not self._state_path.is_file():
            return
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
            if self.app_fingerprint and data.get("app_fingerprint") != self.app_fingerprint:
                # Credentials switched to a different Spotify app; discard old app's quota state
                return
            now = time.time()
            cutoff = now - self.WINDOW_S
            self._timestamps = [
                float(ts) for ts in data.get("timestamps", []) if float(ts) >= cutoff
            ]
            cooldown_until = float(data.get("cooldown_until", 0.0))
            if cooldown_until > now:
                self._cooldown_until = cooldown_until
        except Exception:
            pass

    def _save(self) -> None:
        if not self._state_path:
            return
        try:
            payload = {
                "app_fingerprint": self.app_fingerprint,
                "timestamps": self._timestamps,
                "cooldown_until": self._cooldown_until,
            }
            self._state_path.write_text(json.dumps(payload), encoding="utf-8")
        except Exception:
            pass

    def _prune(self, now: float) -> None:
        cutoff = now - self.WINDOW_S
        if self._timestamps and self._timestamps[0] < cutoff:
            self._timestamps = [ts for ts in self._timestamps if ts >= cutoff]

    def record_call(self) -> None:
        now = time.time()
        self._prune(now)
        self._timestamps.append(now)
        self._save()

    def record_429(self, retry_after_s: float) -> None:
        now = time.time()
        self._cooldown_until = max(self._cooldown_until, now + max(1.0, float(retry_after_s)))
        self._save()

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        self._prune(now)
        calls_24h = len(self._timestamps)
        min_cutoff = now - 60.0
        calls_last_min = sum(1 for ts in self._timestamps if ts >= min_cutoff)
        remaining_est = max(0, self.budget_24h - calls_24h)
        pct_remaining = round((remaining_est / self.budget_24h) * 100.0, 1)
        retry_after_s = max(0, int(self._cooldown_until - now))
        return {
            "calls_24h": calls_24h,
            "budget_24h": self.budget_24h,
            "remaining_est": remaining_est,
            "pct_remaining": pct_remaining,
            "calls_last_min": calls_last_min,
            "retry_after_s": retry_after_s,
            "estimated": True,
        }


# ---------------------------------------------------------------------------
# In-Memory Mock Bank (with simulated CDN lag for ASYNC mode)
# ---------------------------------------------------------------------------


@dataclass
class MockBank:
    bank_size: int
    cdn_lag_s: float
    committed_tracks: list[str] = field(default_factory=list)
    cdn_tracks: list[str] = field(default_factory=list)
    version: int = 1
    committed_snapshot_id: str = "mock-snap-1"
    cdn_snapshot_id: str = "mock-snap-1"
    cdn_sync_at: float = 0.0

    def __post_init__(self) -> None:
        if not self.committed_tracks:
            zero_track = SPOTIFY_LUT[0]
            slot_count = self.bank_size * 2
            self.committed_tracks = [zero_track] * slot_count
        if not self.cdn_tracks:
            self.cdn_tracks = list(self.committed_tracks)

    def _refresh_cdn(self) -> None:
        if time.monotonic() >= self.cdn_sync_at:
            self.cdn_tracks = list(self.committed_tracks)
            self.cdn_snapshot_id = self.committed_snapshot_id

    def seed(self, tracks: list[str], snapshot_id: str | None = None) -> None:
        self.committed_tracks = list(tracks)
        self.cdn_tracks = list(tracks)
        if snapshot_id:
            self.committed_snapshot_id = snapshot_id
            self.cdn_snapshot_id = snapshot_id
        self.cdn_sync_at = 0.0

    def get_tracks(self, sync_mode: str) -> tuple[list[str], str]:
        if sync_mode == "SYNC":
            self.committed_tracks = list(self.committed_tracks)
            self.cdn_tracks = list(self.committed_tracks)
            self.cdn_snapshot_id = self.committed_snapshot_id
            self.cdn_sync_at = 0.0
            return list(self.committed_tracks), self.committed_snapshot_id

        self._refresh_cdn()
        return list(self.cdn_tracks), self.cdn_snapshot_id

    def put_tracks(self, tracks: list[str], sync_mode: str) -> str:
        self._refresh_cdn()
        prev_tracks = list(self.cdn_tracks)
        prev_snap = self.cdn_snapshot_id

        self.version += 1
        new_snap = f"mock-snap-{self.version}"
        self.committed_tracks = list(tracks)
        self.committed_snapshot_id = new_snap

        if sync_mode == "SYNC" or self.cdn_lag_s <= 0:
            self.cdn_tracks = list(tracks)
            self.cdn_snapshot_id = new_snap
            self.cdn_sync_at = 0.0
        else:
            self.cdn_tracks = prev_tracks
            self.cdn_snapshot_id = prev_snap
            self.cdn_sync_at = time.monotonic() + self.cdn_lag_s

        return new_snap


# ---------------------------------------------------------------------------
# Core Memory Service
# ---------------------------------------------------------------------------


@dataclass
class ServiceConfig:
    memory_layout: str = "split"
    bank_size: int = 48
    rom_size: int = MAX_ROM_SIZE  # bytes of ROM (split layout); 2 per instruction
    mock_mode: bool = False
    sync_mode: str = "SYNC"
    min_request_interval_ms: int = 350
    mock_cdn_lag_ms: int = 150
    listen_cooldown_s: float = 3.0
    telemetry_url: str = "http://localhost:8080/emit"
    ram_playlist_id: str = ""
    rom_playlist_id: str = ""
    ram_bank1_playlist_id: str = ""
    client_id: str = ""
    client_secret: str = ""
    refresh_token: str = ""
    barrier_poll_interval_s: float = 0.25
    barrier_max_polls: int = 4
    daily_quota_budget: int = 1000
    quota_state_path: str = ""

    @classmethod
    def from_env(cls) -> "ServiceConfig":
        _load_env_files()
        layout = os.environ.get("MEMORY_LAYOUT", "split").strip().lower()
        if layout not in {"unified", "split"}:
            raise ValueError(f"Invalid MEMORY_LAYOUT={layout!r}; expected 'unified' or 'split'")

        bank_size = int(os.environ.get("BANK_SIZE", "48"))
        if not (2 <= bank_size <= MAX_BANK_SIZE):
            raise ValueError(f"BANK_SIZE must be between 2 and {MAX_BANK_SIZE}, got {bank_size}")

        rom_size = int(os.environ.get("ROM_SIZE", str(MAX_ROM_SIZE)))
        if not (2 <= rom_size <= MAX_ROM_SIZE) or rom_size % 2:
            raise ValueError(f"ROM_SIZE must be even, 2..{MAX_ROM_SIZE} bytes, got {rom_size}")

        sync_mode = os.environ.get("SYNC_MODE", "SYNC").strip().upper()
        if sync_mode not in {"SYNC", "ASYNC"}:
            sync_mode = "SYNC"

        mock_mode = _env_bool("MOCK_MODE", False)
        quota_state_path = (
            "" if mock_mode else str(Path(__file__).with_name(".spotify_quota.json"))
        )

        return cls(
            memory_layout=layout,
            bank_size=bank_size,
            rom_size=rom_size,
            mock_mode=mock_mode,
            sync_mode=sync_mode,
            min_request_interval_ms=int(os.environ.get("MIN_REQUEST_INTERVAL_MS", "350")),
            mock_cdn_lag_ms=int(os.environ.get("MOCK_CDN_LAG_MS", "150")),
            listen_cooldown_s=float(os.environ.get("LISTEN_COOLDOWN_S", "3.0")),
            telemetry_url=os.environ.get("TELEMETRY_URL", "http://localhost:8080/emit").strip(),
            ram_playlist_id=os.environ.get("SPOTIFY_RAM_PLAYLIST_ID", "").strip(),
            rom_playlist_id=os.environ.get("SPOTIFY_ROM_PLAYLIST_ID", "").strip(),
            ram_bank1_playlist_id=os.environ.get("SPOTIFY_RAM_BANK1_PLAYLIST_ID", "").strip(),
            client_id=os.environ.get("SPOTIFY_CLIENT_ID", "").strip(),
            client_secret=os.environ.get("SPOTIFY_CLIENT_SECRET", "").strip(),
            refresh_token=os.environ.get("SPOTIFY_REFRESH_TOKEN", "").strip(),
            daily_quota_budget=int(os.environ.get("SPOTIFY_DAILY_QUOTA_BUDGET", "1000")),
            quota_state_path=quota_state_path,
        )


class SpotifyMemoryService:
    """Manages Spotify playlist-backed RAM/ROM banks, coherence barriers, and telemetry."""

    def __init__(
        self,
        config: ServiceConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.config = config
        self.sync_mode: str = config.sync_mode
        self.failover_mock: bool = False
        self.seq: int = 0
        self.cycle_id: int = 0
        self.stale_read_count: int = 0

        self._owns_client = http_client is None
        self._http = http_client or httpx.AsyncClient(timeout=20.0)
        self._rate_limiter = AsyncRateLimiter(config.min_request_interval_ms)
        app_fp = (
            hashlib.sha256(config.client_id.encode("utf-8")).hexdigest()[:12]
            if config.client_id
            else ""
        )
        self._quota = QuotaTracker(
            budget_24h=config.daily_quota_budget,
            state_path=Path(config.quota_state_path) if config.quota_state_path else None,
            app_fingerprint=app_fp,
        )
        self._token_manager = SpotifyTokenManager(
            client_id=config.client_id,
            client_secret=config.client_secret,
            refresh_token=config.refresh_token,
            http_client=self._http,
        )

        cdn_lag_s = max(0.0, config.mock_cdn_lag_ms / 1000.0)
        self._mock_banks: dict[str, MockBank] = {
            "ram": MockBank(bank_size=config.bank_size, cdn_lag_s=cdn_lag_s),
            "ram1": MockBank(bank_size=config.bank_size, cdn_lag_s=cdn_lag_s),
            "rom": MockBank(bank_size=config.bank_size, cdn_lag_s=cdn_lag_s),
        }
        self._bank_locks: dict[str, asyncio.Lock] = {
            "ram": asyncio.Lock(),
            "ram1": asyncio.Lock(),
            "rom": asyncio.Lock(),
        }
        self._last_written_snap: dict[str, str | None] = {"ram": None, "ram1": None, "rom": None}
        self._last_known_tracks: dict[str, list[str] | None] = {
            "ram": None,
            "ram1": None,
            "rom": None,
        }
        self._cached_snap_tracks: dict[str, tuple[str, list[str]] | None] = {
            "ram": None,
            "ram1": None,
            "rom": None,
        }
        self._rom_cache: tuple[list[str], str] | None = None
        self._last_listen_ts: float = 0.0
        self._listen_lock = asyncio.Lock()
        self._telemetry_tasks: set[asyncio.Task[None]] = set()
        self._lut_metadata_cache: list[dict[str, Any]] | None = None
        self._lut_metadata_lock = asyncio.Lock()
        self._harvested_track_meta: dict[str, dict[str, str]] = {}

        addr_map: list[tuple[str, int, int]] = [
            ("ram", slot_hi, slot_lo) for slot_hi, slot_lo in ADDR_TO_SLOTS[: config.bank_size]
        ]
        if config.ram_bank1_playlist_id:
            addr_map.extend(
                ("ram1", slot_hi, slot_lo) for slot_hi, slot_lo in ADDR_TO_SLOTS[: config.bank_size]
            )
        self._ram_addr_map: tuple[tuple[str, int, int], ...] = tuple(addr_map)

    @property
    def active_ram_size(self) -> int:
        return len(self._ram_addr_map)

    @property
    def using_mock(self) -> bool:
        return self.config.mock_mode or self.failover_mock

    def _effective_bank_key(self, role: Literal["rom", "ram"]) -> str:
        if self.config.memory_layout == "unified":
            return "ram"
        return role

    def _playlist_id_for_key(self, bank_key: str) -> str:
        if bank_key == "rom":
            pid = self.config.rom_playlist_id
            env_name = "SPOTIFY_ROM_PLAYLIST_ID"
        elif bank_key == "ram1":
            pid = self.config.ram_bank1_playlist_id
            env_name = "SPOTIFY_RAM_BANK1_PLAYLIST_ID"
        else:
            pid = self.config.ram_playlist_id
            env_name = "SPOTIFY_RAM_PLAYLIST_ID"
        if not pid:
            if self.using_mock:
                return f"mock-{bank_key}-playlist"
            raise HTTPException(status_code=500, detail=f"{env_name} is not configured")
        return pid

    def _validate_addr(self, addr: int, *, bank: Literal["ram", "rom"] = "ram") -> None:
        limit = (
            self.active_ram_size
            if (bank == "ram" or self.config.memory_layout == "unified")
            else self.config.rom_size
        )
        if not 0 <= addr < limit:
            max_valid = limit - 1
            hint = (
                " Set SPOTIFY_RAM_BANK1_PLAYLIST_ID to extend RAM with a second playlist."
                if not self.config.ram_bank1_playlist_id
                else ""
            )
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "ADDRESS_OUT_OF_RANGE",
                    "message": (
                        f"Address 0x{addr:02X} ({addr}) is outside the active {bank.upper()} bank "
                        f"limit (0x00–0x{max_valid:02X}, {limit} bytes) of the 256-byte OOS-8 "
                        f"address space.{hint}"
                    ),
                    "addr": addr,
                    "bank_size": self.config.bank_size,
                    "active_limit": limit,
                    "max_valid_addr": max_valid,
                    "spec_address_space": 256,
                    "bank1_configured": bool(self.config.ram_bank1_playlist_id),
                },
            )

    def _effective_sync_mode(self, sync_mode: str | None = None) -> str:
        if sync_mode is None:
            return self.sync_mode
        mode = sync_mode.strip().upper()
        return mode if mode in {"SYNC", "ASYNC"} else self.sync_mode

    def _validate_pc(self, pc: int) -> None:
        limit = (
            self.active_ram_size
            if self.config.memory_layout == "unified"
            else self.config.rom_size
        )
        max_valid_pc = (limit // 2) - 1
        if not (0 <= pc <= max_valid_pc):
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "PC_OUT_OF_RANGE",
                    "message": (
                        f"PC 0x{pc:02X} ({pc}) is outside valid instruction index bounds "
                        f"(0x00–0x{max_valid_pc:02X}) for active limit={limit} bytes of the "
                        f"256-byte OOS-8 address space."
                    ),
                    "pc": pc,
                    "bank_size": self.config.bank_size,
                    "active_limit": limit,
                    "max_valid_pc": max_valid_pc,
                    "spec_address_space": 256,
                },
            )

    def _emit_telemetry(
        self,
        *,
        bus_type: str,
        src: str,
        dst: str,
        op: str,
        addr: int,
        data: int,
        dispatched_ms: int,
        completed_ms: int,
        sync_mode: str | None = None,
    ) -> None:
        if not self.config.telemetry_url:
            return
        mode = self._effective_sync_mode(sync_mode)
        self.cycle_id += 1
        frame = {
            "cycle_id": self.cycle_id,
            "bus_type": bus_type,
            "src": src,
            "dst": dst,
            "op": op,
            "addr": BYTE_TO_HEX[addr] if 0 <= addr <= 0xFF else f"0x{addr:02X}",
            "data": BYTE_TO_HEX[data] if 0 <= data <= 0xFF else f"0x{data:02X}",
            "sync_mode": mode,
            "timestamps_ms": {
                "dispatched": dispatched_ms,
                "completed": completed_ms,
                "skew_ms": max(0, completed_ms - dispatched_ms),
            },
        }

        async def _send() -> None:
            try:
                await self._http.post(self.config.telemetry_url, json=frame, timeout=0.25)
            except Exception:
                pass

        task = asyncio.create_task(_send())
        self._telemetry_tasks.add(task)
        task.add_done_callback(self._telemetry_tasks.discard)

    async def close(self) -> None:
        for task in list(self._telemetry_tasks):
            task.cancel()
        if self._telemetry_tasks:
            await asyncio.gather(*self._telemetry_tasks, return_exceptions=True)
        if self._owns_client:
            await self._http.aclose()

    def _trigger_quota_failover(self) -> None:
        self.failover_mock = True
        for key, tracks in self._last_known_tracks.items():
            if tracks:
                self._mock_banks[key].seed(tracks, self._last_written_snap.get(key))

    async def _spotify_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        url = f"{SPOTIFY_API_BASE}{path}"
        refreshed_on_401 = False

        for attempt in range(4):
            await self._rate_limiter.wait()
            token = await self._token_manager.get_token(force_refresh=refreshed_on_401)
            self._quota.record_call()
            resp = await self._http.request(
                method,
                url,
                params=params,
                json=json_body,
                headers={"Authorization": f"Bearer {token}"},
                timeout=20.0,
            )

            if resp.status_code == 401 and not refreshed_on_401:
                self._token_manager.invalidate()
                refreshed_on_401 = True
                continue

            if resp.status_code == 429:
                body_text = resp.text or ""
                retry_raw = resp.headers.get("Retry-After", "1")
                try:
                    delay_s = max(0.1, float(retry_raw))
                except ValueError:
                    delay_s = 1.0
                self._quota.record_429(delay_s)
                if "QUOTA_EXCEEDED" in body_text.upper() or delay_s > 5.0:
                    self._trigger_quota_failover()
                    raise _QuotaExceededFailover()
                if attempt < 2:
                    await asyncio.sleep(min(delay_s, 5.0))
                    continue

            if resp.status_code >= 400:
                raise HTTPException(
                    status_code=502,
                    detail=f"Spotify API error {resp.status_code} on {method} {path}",
                )
            return resp

        raise HTTPException(status_code=502, detail="Spotify API retry budget exhausted")

    def _extract_item_uris(self, payload: dict[str, Any]) -> list[str]:
        uris: list[str] = []
        for entry in payload.get("items", []):
            item = entry.get("item") or entry.get("track") or {}
            uri = item.get("uri")
            if uri:
                uris.append(uri)
                name = item.get("name")
                if name and uri not in self._harvested_track_meta:
                    artists = ", ".join(
                        a.get("name", "") for a in item.get("artists", []) if a.get("name")
                    )
                    images = (item.get("album") or {}).get("images") or []
                    album_art = (
                        images[1]["url"]
                        if len(images) > 1
                        else (images[0]["url"] if images else "")
                    )
                    self._harvested_track_meta[uri] = {
                        "name": str(name),
                        "artist": artists,
                        "album_art": str(album_art),
                    }
        return uris

    async def _get_bank_snapshot_id(self, bank_key: str, *, sync_mode: str | None = None) -> str:
        mode = self._effective_sync_mode(sync_mode)
        if self.using_mock:
            _, snap = self._mock_banks[bank_key].get_tracks(mode)
            return snap
        pid = self._playlist_id_for_key(bank_key)
        resp = await self._spotify_request(
            "GET",
            f"/playlists/{pid}",
            params={"fields": "snapshot_id"},
        )
        return str(resp.json().get("snapshot_id", ""))

    async def _get_byte_tracks(
        self, bank_key: str, slot_hi: int, slot_lo: int, *, sync_mode: str | None = None
    ) -> tuple[str, str, str]:
        """Targeted random-access READ(addr): fetch only 2 tracks at offset=2*addr, limit=2."""
        mode = self._effective_sync_mode(sync_mode)
        if self.using_mock:
            tracks, snap = self._mock_banks[bank_key].get_tracks(mode)
            return tracks[slot_hi], tracks[slot_lo], snap

        pid = self._playlist_id_for_key(bank_key)
        try:
            resp = await self._spotify_request(
                "GET",
                f"/playlists/{pid}/items",
                params={"limit": 2, "offset": slot_hi},
            )
            data = resp.json()
            uris = self._extract_item_uris(data)
            hi_uri = uris[0] if len(uris) > 0 else SPOTIFY_LUT[0]
            lo_uri = uris[1] if len(uris) > 1 else SPOTIFY_LUT[0]
            snap = data.get("snapshot_id")
            if not snap:
                if mode == "ASYNC":
                    snap = await self._get_bank_snapshot_id(bank_key, sync_mode=mode)
                else:
                    snap = self._last_written_snap.get(bank_key) or ""
            return hi_uri, lo_uri, str(snap or "")
        except _QuotaExceededFailover:
            tracks, snap = self._mock_banks[bank_key].get_tracks(mode)
            return tracks[slot_hi], tracks[slot_lo], snap

    async def _get_bank_tracks(
        self, bank_key: str, *, need_snapshot: bool = True, sync_mode: str | None = None
    ) -> tuple[list[str], str]:
        mode = self._effective_sync_mode(sync_mode)
        if self.using_mock:
            tracks, snap = self._mock_banks[bank_key].get_tracks(mode)
            self._last_known_tracks[bank_key] = tracks
            return tracks, snap

        pid = self._playlist_id_for_key(bank_key)
        try:
            resp = await self._spotify_request(
                "GET",
                f"/playlists/{pid}/items",
                params={"limit": SPOTIFY_PAGE, "offset": 0},
            )
            data = resp.json()
            uris = self._extract_item_uris(data)
            snap = data.get("snapshot_id")
            if bank_key == "rom":  # the ROM can be longer than one page: read the rest
                page = uris
                while len(page) == SPOTIFY_PAGE and len(uris) < 2 * self.config.rom_size:
                    more = await self._spotify_request(
                        "GET",
                        f"/playlists/{pid}/items",
                        params={"limit": SPOTIFY_PAGE, "offset": len(uris)},
                    )
                    page = self._extract_item_uris(more.json())
                    uris.extend(page)
            if need_snapshot and not snap:
                snap = await self._get_bank_snapshot_id(bank_key, sync_mode=mode)
            expected = self.config.bank_size * 2
            if bank_key == "rom":  # at least a bank's worth, at most the ROM size
                expected = min(max(expected, len(uris)), 2 * self.config.rom_size)
            if len(uris) < expected:
                uris.extend([SPOTIFY_LUT[0]] * (expected - len(uris)))
            else:
                uris = uris[:expected]
            snap_str = str(snap or "")
            self._last_known_tracks[bank_key] = uris
            if snap_str:
                self._cached_snap_tracks[bank_key] = (snap_str, list(uris))
            return uris, snap_str
        except _QuotaExceededFailover:
            tracks, snap = self._mock_banks[bank_key].get_tracks(mode)
            return tracks, snap

    async def _get_bank_tracks_for_dump(
        self, bank_key: str, *, sync_mode: str | None = None
    ) -> tuple[list[str], str]:
        mode = self._effective_sync_mode(sync_mode)
        if self.using_mock:
            return await self._get_bank_tracks(bank_key, sync_mode=mode)
        try:
            observed_snap = await self._get_bank_snapshot_id(bank_key, sync_mode=mode)
        except _QuotaExceededFailover:
            tracks, snap = self._mock_banks[bank_key].get_tracks(mode)
            return tracks, snap
        cached = self._cached_snap_tracks.get(bank_key)
        if observed_snap and cached is not None and cached[0] == observed_snap:
            return list(cached[1]), observed_snap
        return await self._get_bank_tracks(bank_key, sync_mode=mode)

    async def _put_bank_tracks(
        self, bank_key: str, tracks: list[str], *, sync_mode: str | None = None
    ) -> str:
        mode = self._effective_sync_mode(sync_mode)
        if self.using_mock:
            snap = self._mock_banks[bank_key].put_tracks(tracks, mode)
            self._last_written_snap[bank_key] = snap
            self._last_known_tracks[bank_key] = list(tracks)
            return snap

        pid = self._playlist_id_for_key(bank_key)
        try:
            # One request takes at most SPOTIFY_PAGE tracks: the first page replaces the
            # playlist, the rest are appended in order (only a long ROM needs more than one).
            resp = await self._spotify_request(
                "PUT",
                f"/playlists/{pid}/items",
                json_body={"uris": tracks[:SPOTIFY_PAGE]},
            )
            for start in range(SPOTIFY_PAGE, len(tracks), SPOTIFY_PAGE):
                resp = await self._spotify_request(
                    "POST",
                    f"/playlists/{pid}/items",
                    json_body={"uris": tracks[start : start + SPOTIFY_PAGE]},
                )
            data = resp.json() if resp.content else {}
            new_snap = str(data.get("snapshot_id", ""))
            self._last_written_snap[bank_key] = new_snap or None
            self._last_known_tracks[bank_key] = list(tracks)
            if new_snap:
                self._cached_snap_tracks[bank_key] = (new_snap, list(tracks))

            if mode == "SYNC" and new_snap:
                for _ in range(self.config.barrier_max_polls):
                    observed_snap = await self._get_bank_snapshot_id(bank_key, sync_mode=mode)
                    if observed_snap == new_snap:
                        break
                    await asyncio.sleep(self.config.barrier_poll_interval_s)
            return new_snap
        except _QuotaExceededFailover:
            snap = self._mock_banks[bank_key].put_tracks(tracks, mode)
            self._last_written_snap[bank_key] = snap
            return snap

    @staticmethod
    def _decode_byte(hi_uri: str, lo_uri: str) -> int:
        pair = (hi_uri, lo_uri)
        if pair not in TRACKS_TO_BYTE:
            raise HTTPException(
                status_code=500,
                detail=f"Unrecognized track URI pair in playlist: {pair}",
            )
        return TRACKS_TO_BYTE[pair]

    async def _write_bank_tracks(
        self, bank_key: str, tracks: list[str], *, sync_mode: str | None = None
    ) -> str:
        mode = self._effective_sync_mode(sync_mode)
        if mode == "SYNC":
            async with self._bank_locks[bank_key]:
                return await self._put_bank_tracks(bank_key, tracks, sync_mode=mode)
        return await self._put_bank_tracks(bank_key, tracks, sync_mode=mode)

    async def init_ram(self, *, sync_mode: str | None = None) -> dict[str, Any]:
        mode = self._effective_sync_mode(sync_mode)
        dispatched_ms = int(time.time() * 1000)
        bank_key = self._effective_bank_key("ram")
        zero_hi, zero_lo = BYTE_TO_TRACKS[0]
        tracks = [uri for _ in range(self.config.bank_size) for uri in (zero_hi, zero_lo)]

        snap = await self._write_bank_tracks(bank_key, tracks, sync_mode=mode)
        tracks_written = len(tracks)
        if self.config.ram_bank1_playlist_id:
            await self._write_bank_tracks("ram1", list(tracks), sync_mode=mode)
            tracks_written += len(tracks)

        self.seq += 1
        completed_ms = int(time.time() * 1000)
        self._emit_telemetry(
            bus_type="CTRL",
            src="GCAL_CU",
            dst="SPOTIFY_RAM",
            op="WRITE",
            addr=0,
            data=0,
            dispatched_ms=dispatched_ms,
            completed_ms=completed_ms,
            sync_mode=mode,
        )
        return {
            "status": "initialized",
            "bank_size": self.active_ram_size,
            "tracks_written": tracks_written,
            "snapshot_id": snap,
            "seq": self.seq,
            "failover_mock": self.failover_mock,
        }

    async def flash_bytes(
        self,
        raw_bytes: list[int | str],
        target: Literal["auto", "rom", "ram"] = "auto",
        *,
        sync_mode: str | None = None,
    ) -> dict[str, Any]:
        mode = self._effective_sync_mode(sync_mode)
        dispatched_ms = int(time.time() * 1000)
        if target == "auto":
            role: Literal["rom", "ram"] = "rom" if self.config.memory_layout == "split" else "ram"
        else:
            role = target
        bank_key = self._effective_bank_key(role)
        active_limit = self.active_ram_size if bank_key == "ram" else self.config.rom_size

        if len(raw_bytes) > active_limit:
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "PROGRAM_TOO_LARGE",
                    "message": (
                        f"Program length {len(raw_bytes)} exceeds active limit={active_limit} "
                        f"(bank_size={self.config.bank_size}, spec_address_space=256)."
                    ),
                    "program_length": len(raw_bytes),
                    "bank_size": self.config.bank_size,
                    "active_limit": active_limit,
                    "spec_address_space": 256,
                },
            )
        normalized: list[int] = []
        for idx, item in enumerate(raw_bytes):
            if isinstance(item, bool):
                raise HTTPException(
                    status_code=400,
                    detail=f"Byte at index {idx} ({item!r}) must be an int in 0..255",
                )
            if isinstance(item, str):
                try:
                    b = int(item, 0)
                except ValueError as exc:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Byte at index {idx} ({item!r}) is not a valid integer/hex",
                    ) from exc
            elif isinstance(item, int):
                b = item
            else:
                raise HTTPException(
                    status_code=400,
                    detail=f"Byte at index {idx} ({item!r}) must be an int in 0..255",
                )
            if not (0 <= b <= 255):
                raise HTTPException(
                    status_code=400,
                    detail=f"Byte at index {idx} ({b!r}) must be an int in 0..255",
                )
            normalized.append(b)

        # RAM: one bank (plus bank 1 below). ROM: the whole program, padded to at least a bank.
        bank0_len = self.config.bank_size
        if bank_key == "rom":
            bank0_len = max(self.config.bank_size, len(normalized))
        bank0_bytes = normalized[:bank0_len]
        bank0_padded = bank0_bytes + [0] * (bank0_len - len(bank0_bytes))
        tracks0 = [uri for b in bank0_padded for uri in BYTE_TO_TRACKS[b]]
        if bank_key == "rom":
            self._rom_cache = None
        snap = await self._write_bank_tracks(bank_key, tracks0, sync_mode=mode)
        if bank_key == "rom":
            self._rom_cache = (list(tracks0), snap)

        if bank_key == "ram" and self.config.ram_bank1_playlist_id:
            bank1_bytes = normalized[self.config.bank_size :]
            bank1_padded = bank1_bytes + [0] * (self.config.bank_size - len(bank1_bytes))
            tracks1 = [uri for b in bank1_padded for uri in BYTE_TO_TRACKS[b]]
            await self._write_bank_tracks("ram1", tracks1, sync_mode=mode)

        self.seq += 1
        completed_ms = int(time.time() * 1000)
        self._emit_telemetry(
            bus_type="DATA",
            src="GCAL_CU",
            dst="SPOTIFY_ROM" if role == "rom" else "SPOTIFY_RAM",
            op="WRITE",
            addr=0,
            data=normalized[0] if normalized else 0,
            dispatched_ms=dispatched_ms,
            completed_ms=completed_ms,
            sync_mode=mode,
        )
        return {
            "status": "flashed",
            "target": bank_key,
            "bytes_flashed": len(normalized),
            "bank_size": active_limit,
            "snapshot_id": snap,
            "seq": self.seq,
            "failover_mock": self.failover_mock,
        }

    async def fetch_instruction(
        self, pc: int, *, sync_mode: str | None = None
    ) -> dict[str, Any]:
        """Fetch 2-byte instruction at instruction index `pc` (ROM tracks 4*pc..4*pc+3)."""
        self._validate_pc(pc)
        mode = self._effective_sync_mode(sync_mode)
        dispatched_ms = int(time.time() * 1000)
        bank_key = self._effective_bank_key("rom")
        b0_addr, b1_addr = INSTR_TO_BYTES[pc]

        if bank_key == "ram":
            bank0, s0_hi, s0_lo = self._ram_addr_map[b0_addr]
            bank1, s1_hi, s1_lo = self._ram_addr_map[b1_addr]
            tracks0, snap = await self._get_bank_tracks(bank0, sync_mode=mode)
            if bank1 == bank0:
                tracks1 = tracks0
            else:
                tracks1, _ = await self._get_bank_tracks(bank1, sync_mode=mode)
        else:
            if not self.using_mock and self._rom_cache is not None:
                tracks0, snap = self._rom_cache
            else:
                tracks0, snap = await self._get_bank_tracks(bank_key, sync_mode=mode)
                if not self.using_mock:
                    self._rom_cache = (list(tracks0), snap)
            tracks1 = tracks0
            s0_hi, s0_lo = ADDR_TO_SLOTS[b0_addr]
            s1_hi, s1_lo = ADDR_TO_SLOTS[b1_addr]

        # Past the end of the loaded program the ROM reads as zero tracks (NOP), like erased ROM.
        instr_tracks = [
            tracks0[s0_hi] if s0_hi < len(tracks0) else SPOTIFY_LUT[0],
            tracks0[s0_lo] if s0_lo < len(tracks0) else SPOTIFY_LUT[0],
            tracks1[s1_hi] if s1_hi < len(tracks1) else SPOTIFY_LUT[0],
            tracks1[s1_lo] if s1_lo < len(tracks1) else SPOTIFY_LUT[0],
        ]
        opcode = self._decode_byte(instr_tracks[0], instr_tracks[1])
        operand = self._decode_byte(instr_tracks[2], instr_tracks[3])
        mnemonic, op_class = OPCODE_META.get(opcode, ("ILLEGAL", "ILLEGAL"))

        completed_ms = int(time.time() * 1000)
        self._emit_telemetry(
            bus_type="ADDR",
            src="SPOTIFY_ROM" if bank_key == "rom" else "SPOTIFY_RAM",
            dst="GCAL_CU",
            op="READ",
            addr=pc,
            data=opcode,
            dispatched_ms=dispatched_ms,
            completed_ms=completed_ms,
            sync_mode=mode,
        )
        return {
            "pc": pc,
            "word": [BYTE_TO_HEX[opcode], BYTE_TO_HEX[operand]],
            "opcode": opcode,
            "operand": operand,
            "mnemonic": mnemonic,
            "op_class": op_class,
            "raw_bytes": [opcode, operand],
            "tracks": instr_tracks,
            "snapshot_id": snap,
            "seq": self.seq,
            "failover_mock": self.failover_mock,
        }

    async def read_byte(self, addr: int, *, sync_mode: str | None = None) -> dict[str, Any]:
        self._validate_addr(addr, bank="ram")
        mode = self._effective_sync_mode(sync_mode)
        dispatched_ms = int(time.time() * 1000)
        if self.config.memory_layout == "unified" or self.config.ram_bank1_playlist_id:
            bank_key, slot_hi, slot_lo = self._ram_addr_map[addr]
        else:
            bank_key = "ram"
            slot_hi, slot_lo = ADDR_TO_SLOTS[addr]
        hi_uri, lo_uri, snap = await self._get_byte_tracks(
            bank_key, slot_hi, slot_lo, sync_mode=mode
        )

        value = self._decode_byte(hi_uri, lo_uri)
        expected_snap = self._last_written_snap.get(bank_key)
        stale_read = expected_snap is not None and snap != expected_snap
        if stale_read:
            self.stale_read_count += 1

        completed_ms = int(time.time() * 1000)
        self._emit_telemetry(
            bus_type="DATA",
            src="SPOTIFY_RAM",
            dst="GCAL_CU",
            op="READ",
            addr=addr,
            data=value,
            dispatched_ms=dispatched_ms,
            completed_ms=completed_ms,
            sync_mode=mode,
        )
        return {
            "addr": addr,
            "value": value,
            "hex": BYTE_TO_HEX[value],
            "tracks": [hi_uri, lo_uri],
            "snapshot_id": snap,
            "seq": self.seq,
            "stale_read": stale_read,
            "failover_mock": self.failover_mock,
        }

    async def write_byte(
        self, addr: int, value: int, *, sync_mode: str | None = None
    ) -> dict[str, Any]:
        self._validate_addr(addr, bank="ram")
        mode = self._effective_sync_mode(sync_mode)
        dispatched_ms = int(time.time() * 1000)
        bank_key, slot_hi, slot_lo = self._ram_addr_map[addr]
        new_hi, new_lo = BYTE_TO_TRACKS[value]

        async def _rmw() -> str:
            known = self._last_known_tracks.get(bank_key)
            if mode == "SYNC" and not self.using_mock and known is not None:
                tracks = list(known)
            else:
                tracks, _ = await self._get_bank_tracks(
                    bank_key, need_snapshot=False, sync_mode=mode
                )
            if mode == "ASYNC" and self.using_mock:
                # Yield between GET and PUT so concurrent ASYNC writes can expose lost updates
                await asyncio.sleep(0.01)
            updated = list(tracks)
            updated[slot_hi] = new_hi
            updated[slot_lo] = new_lo
            return await self._put_bank_tracks(bank_key, updated, sync_mode=mode)

        if mode == "SYNC":
            async with self._bank_locks[bank_key]:
                snap = await _rmw()
        else:
            snap = await _rmw()

        self.seq += 1
        completed_ms = int(time.time() * 1000)
        self._emit_telemetry(
            bus_type="DATA",
            src="GCAL_CU",
            dst="SPOTIFY_RAM",
            op="WRITE",
            addr=addr,
            data=value,
            dispatched_ms=dispatched_ms,
            completed_ms=completed_ms,
            sync_mode=mode,
        )
        return {
            "addr": addr,
            "value": value,
            "hex": BYTE_TO_HEX[value],
            "snapshot_id": snap,
            "seq": self.seq,
            "failover_mock": self.failover_mock,
        }

    def _bank0_bytes(self, bank_key: str, tracks: list[str]) -> int:
        """Bytes to decode from a bank's tracks: a RAM bank is fixed, the ROM is as long as it is."""
        if bank_key == "rom":
            return min(len(tracks) // 2, self.config.rom_size)
        return self.config.bank_size

    async def dump_bank(
        self,
        bank: Literal["ram", "rom"] = "ram",
        *,
        cached: bool = False,
        sync_mode: str | None = None,
    ) -> dict[str, Any]:
        mode = self._effective_sync_mode(sync_mode)
        bank_key = self._effective_bank_key(bank)
        has_bank1 = bank_key == "ram" and bool(self.config.ram_bank1_playlist_id)

        if cached and not self.using_mock:
            t0 = self._last_known_tracks.get(bank_key)
            t1 = self._last_known_tracks.get("ram1") if has_bank1 else None
            if t0 is not None and (not has_bank1 or t1 is not None):
                decoded = [
                    self._decode_byte(t0[slot_hi], t0[slot_lo])
                    for slot_hi, slot_lo in ADDR_TO_SLOTS[: self._bank0_bytes(bank_key, t0)]
                ]
                all_tracks = list(t0)
                if has_bank1 and t1 is not None:
                    decoded.extend(
                        self._decode_byte(t1[slot_hi], t1[slot_lo])
                        for slot_hi, slot_lo in ADDR_TO_SLOTS[: self.config.bank_size]
                    )
                    all_tracks.extend(t1)
                return {
                    "bank": bank_key,
                    "bank_size": len(decoded),
                    "bytes": decoded,
                    "hex": [BYTE_TO_HEX[b] for b in decoded],
                    "tracks": all_tracks,
                    "snapshot_id": self._last_written_snap.get(bank_key) or "cached",
                    "seq": self.seq,
                    "stale_read": False,
                    "stale_read_count": self.stale_read_count,
                    "cached": True,
                    "failover_mock": self.failover_mock,
                }

        tracks, snap = await self._get_bank_tracks_for_dump(bank_key, sync_mode=mode)
        expected_snap = self._last_written_snap.get(bank_key)
        stale_read = expected_snap is not None and snap != expected_snap

        decoded = [
            self._decode_byte(tracks[slot_hi], tracks[slot_lo])
            for slot_hi, slot_lo in ADDR_TO_SLOTS[: self._bank0_bytes(bank_key, tracks)]
        ]
        all_tracks = list(tracks)

        if has_bank1:
            tracks1, snap1 = await self._get_bank_tracks_for_dump("ram1", sync_mode=mode)
            expected_snap1 = self._last_written_snap.get("ram1")
            if expected_snap1 is not None and snap1 != expected_snap1:
                stale_read = True
            decoded.extend(
                self._decode_byte(tracks1[slot_hi], tracks1[slot_lo])
                for slot_hi, slot_lo in ADDR_TO_SLOTS[: self.config.bank_size]
            )
            all_tracks.extend(tracks1)

        if stale_read:
            self.stale_read_count += 1

        return {
            "bank": bank_key,
            "bank_size": len(decoded),
            "bytes": decoded,
            "hex": [BYTE_TO_HEX[b] for b in decoded],
            "tracks": all_tracks,
            "snapshot_id": snap,
            "seq": self.seq,
            "stale_read": stale_read,
            "stale_read_count": self.stale_read_count,
            "cached": False,
            "failover_mock": self.failover_mock,
        }

    async def listen_addr(
        self,
        addr: int,
        bank: Literal["ram", "rom"] = "ram",
        device_id: str | None = None,
    ) -> dict[str, Any]:
        effective_bank = self._effective_bank_key(bank)
        self._validate_addr(addr, bank="ram" if effective_bank == "ram" else "rom")
        async with self._listen_lock:
            now = time.monotonic()
            elapsed = now - self._last_listen_ts
            if self._last_listen_ts > 0 and elapsed < self.config.listen_cooldown_s:
                remaining = max(1, int(self.config.listen_cooldown_s - elapsed + 0.999))
                raise HTTPException(
                    status_code=429,
                    detail=f"Playback cooldown active; retry after {remaining}s",
                    headers={"Retry-After": str(remaining)},
                )
            self._last_listen_ts = now

        if effective_bank == "ram":
            bank_key, slot_hi, _ = self._ram_addr_map[addr]
        else:
            bank_key = "rom"
            slot_hi, _ = ADDR_TO_SLOTS[addr]

        pid = self._playlist_id_for_key(bank_key)
        payload = {
            "context_uri": f"spotify:playlist:{pid}",
            "offset": {"position": slot_hi},
        }

        if not self.using_mock:
            try:
                await self._spotify_request(
                    "PUT",
                    "/me/player/play",
                    params={"device_id": device_id} if device_id else None,
                    json_body=payload,
                )
            except _QuotaExceededFailover:
                pass

        return {
            "status": "playing" if not self.using_mock else "mock_playing",
            "addr": addr,
            "offset_position": slot_hi,
            "context_uri": payload["context_uri"],
            "device_id": device_id,
            "cooldown_s": self.config.listen_cooldown_s,
            "failover_mock": self.failover_mock,
        }

    async def get_lut_metadata(self) -> dict[str, Any]:
        """Return track titles, artists, and album art for the 16 LUT nibbles."""
        if self.using_mock:
            return {"mock": True, "tracks": [dict(item) for item in MOCK_LUT_METADATA]}

        async with self._lut_metadata_lock:
            if self._lut_metadata_cache is not None:
                return {"mock": self.using_mock, "tracks": list(self._lut_metadata_cache)}

            results: list[dict[str, Any]] = []
            all_ok = True
            for idx, uri in enumerate(SPOTIFY_LUT):
                track_id = uri.rsplit(":", 1)[-1]
                harvested = self._harvested_track_meta.get(uri)
                if harvested is not None:
                    results.append(
                        {
                            "nibble": idx,
                            "hex": HEX_NIBBLES[idx],
                            "uri": uri,
                            "track_id": track_id,
                            "name": harvested["name"],
                            "artist": harvested["artist"],
                            "album_art": harvested["album_art"],
                        }
                    )
                    continue

                if self.using_mock:
                    results.append(dict(MOCK_LUT_METADATA[idx]))
                    all_ok = False
                    continue

                try:
                    # Spotify Feb 2026 Dev Mode removed batch GET /v1/tracks?ids=...
                    # Fetch individually via GET /v1/tracks/{id} and cache once.
                    resp = await self._spotify_request("GET", f"/tracks/{track_id}")
                    data = resp.json()
                    artists = ", ".join(
                        a.get("name", "") for a in data.get("artists", []) if a.get("name")
                    )
                    images = (data.get("album") or {}).get("images") or []
                    album_art = (
                        images[1]["url"]
                        if len(images) > 1
                        else (images[0]["url"] if images else "")
                    )
                    results.append(
                        {
                            "nibble": idx,
                            "hex": HEX_NIBBLES[idx],
                            "uri": uri,
                            "track_id": track_id,
                            "name": str(data.get("name") or f"Nibble {HEX_NIBBLES[idx]}"),
                            "artist": artists or "Spotify Track",
                            "album_art": str(album_art),
                        }
                    )
                except (_QuotaExceededFailover, HTTPException):
                    all_ok = False
                    results.append(dict(MOCK_LUT_METADATA[idx]))

            if all_ok and not self.using_mock:
                self._lut_metadata_cache = results
            return {"mock": self.using_mock, "tracks": results}

    async def get_player_token(self) -> dict[str, Any]:
        """Return only a short-lived access_token for the Web Playback SDK (never secrets)."""
        if self.using_mock:
            return {"access_token": None, "mock_mode": True, "expires_in_s": 0}
        token = await self._token_manager.get_token()
        expires_in_s = max(0, int(self._token_manager._expires_at - time.monotonic()))
        return {
            "access_token": token,
            "mock_mode": False,
            "expires_in_s": expires_in_s,
        }


class _QuotaExceededFailover(Exception):
    """Internal signal that Spotify returned 429 QUOTA_EXCEEDED."""


# ---------------------------------------------------------------------------
# FastAPI App Factory
# ---------------------------------------------------------------------------


def create_app(
    config: ServiceConfig | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> FastAPI:
    cfg = config or ServiceConfig.from_env()
    service = SpotifyMemoryService(cfg, http_client=http_client)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.service = service
        try:
            yield
        finally:
            await service.close()

    app = FastAPI(
        title="OOS-8 Pure Spotify RAM Service",
        version="0.2.0",
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.state.service = service

    @app.get("/health")
    async def health() -> dict[str, Any]:
        ram_key = service._effective_bank_key("ram")
        snap = service._last_written_snap.get(ram_key)
        if not snap:
            cached = service._cached_snap_tracks.get(ram_key)
            if cached:
                snap = cached[0]
            elif service.using_mock:
                snap = service._mock_banks[ram_key].cdn_snapshot_id
        return {
            "status": "ok",
            "sync_mode": service.sync_mode,
            "memory_layout": service.config.memory_layout,
            "mock_mode": service.config.mock_mode,
            "failover_mock": service.failover_mock,
            "bank_size": service.config.bank_size,
            "rom_size": service.config.rom_size,
            "active_ram_size": service.active_ram_size,
            "bank1_configured": bool(service.config.ram_bank1_playlist_id),
            "snapshot_id": snap,
            "stale_read_count": service.stale_read_count,
            "seq": service.seq,
            "quota": service._quota.snapshot(),
        }

    @app.get("/player", response_class=HTMLResponse)
    async def player_ui() -> HTMLResponse:
        if not PLAYER_HTML_PATH.is_file():
            raise HTTPException(status_code=404, detail="static/ram_player.html not found")
        return HTMLResponse(content=PLAYER_HTML_PATH.read_text(encoding="utf-8"))

    @app.get("/lut/metadata")
    async def lut_metadata() -> dict[str, Any]:
        return await service.get_lut_metadata()

    @app.get("/player/token")
    async def player_token() -> dict[str, Any]:
        return await service.get_player_token()

    @app.post("/mode")
    async def set_mode(req: ModeRequest) -> dict[str, Any]:
        service.sync_mode = req.sync_mode
        return {
            "status": "ok",
            "sync_mode": service.sync_mode,
            "failover_mock": service.failover_mock,
        }

    @app.post("/mem/init")
    async def mem_init() -> dict[str, Any]:
        return await service.init_ram()

    @app.post("/mem/flash")
    async def mem_flash(
        req: FlashRequest,
        target: Literal["auto", "rom", "ram"] = Query("auto"),
    ) -> dict[str, Any]:
        return await service.flash_bytes(req.bytes, target=target)

    @app.get("/mem/dump")
    async def mem_dump(
        bank: Literal["ram", "rom"] = Query("ram"),
        cached: bool = Query(False),
    ) -> dict[str, Any]:
        return await service.dump_bank(bank=bank, cached=cached)

    @app.get("/fetch/{pc}")
    async def fetch(
        pc: str,
        sync_mode: Literal["SYNC", "ASYNC"] | None = Query(None),
    ) -> dict[str, Any]:
        pc_idx = _resolve_byte_param(pc, "pc")
        return await service.fetch_instruction(pc_idx, sync_mode=sync_mode)

    @app.post("/mem/read")
    async def isa_mem_read(req: MemReadRequest) -> dict[str, Any]:
        addr_int = _resolve_byte_param(req.addr, "addr")
        res = await service.read_byte(addr_int, sync_mode=req.sync_mode)
        return {
            "data": res["hex"],
            "addr": BYTE_TO_HEX[addr_int],
            "stale_read": res["stale_read"],
            "snapshot_id": res["snapshot_id"],
            "seq": res["seq"],
            "error": None,
            "failover_mock": res["failover_mock"],
        }

    @app.post("/mem/write")
    async def isa_mem_write(req: MemWriteRequest) -> dict[str, Any]:
        addr_int = _resolve_byte_param(req.addr, "addr")
        data_int = _resolve_byte_param(req.data, "data")
        res = await service.write_byte(addr_int, data_int, sync_mode=req.sync_mode)
        return {
            "ok": True,
            "data": res["hex"],
            "addr": BYTE_TO_HEX[addr_int],
            "snapshot_id": res["snapshot_id"],
            "seq": res["seq"],
            "error": None,
            "failover_mock": res["failover_mock"],
        }

    @app.post("/mem/reset")
    async def isa_mem_reset(req: MemResetRequest | None = Body(default=None)) -> dict[str, Any]:
        res = await service.init_ram(sync_mode=req.sync_mode if req else None)
        return {"ok": True, "error": None, **res}

    @app.post("/rom/load")
    async def isa_rom_load(req: RomLoadRequest) -> dict[str, Any]:
        flat_bytes: list[int] = []
        for idx, word in enumerate(req.words):
            if len(word) != 2:
                raise HTTPException(
                    status_code=400,
                    detail=f"Instruction word at index {idx} must have 2 bytes, got {word!r}",
                )
            flat_bytes.append(_resolve_byte_param(word[0], f"words[{idx}][0]"))
            flat_bytes.append(_resolve_byte_param(word[1], f"words[{idx}][1]"))
        res = await service.flash_bytes(flat_bytes, target="rom", sync_mode=req.sync_mode)
        return {"ok": True, "words_loaded": len(req.words), "error": None, **res}

    @app.get("/mem/ram")
    async def isa_mem_ram(
        sync_mode: Literal["SYNC", "ASYNC"] | None = Query(None),
    ) -> dict[str, Any]:
        effective_mode = service._effective_sync_mode(sync_mode)
        dump = await service.dump_bank(
            bank="ram",
            cached=(effective_mode == "SYNC"),
            sync_mode=sync_mode,
        )
        return {
            "ram": dump["hex"][:32],
            "bank_size": dump["bank_size"],
            "snapshot_id": dump["snapshot_id"],
            "seq": dump["seq"],
            "stale_read": dump["stale_read"],
            "error": None,
            "failover_mock": dump["failover_mock"],
        }

    @app.get("/mem/{addr}")
    async def mem_read(addr: int) -> dict[str, Any]:
        return await service.read_byte(addr)

    @app.put("/mem/{addr}")
    async def mem_write(addr: int, req: WriteByteRequest) -> dict[str, Any]:
        return await service.write_byte(addr, req.value)

    @app.post("/listen/{addr}")
    async def listen(
        addr: int,
        bank: Literal["ram", "rom"] = Query("ram"),
        device_id: str | None = Query(None),
        req: ListenRequest | None = Body(default=None),
    ) -> dict[str, Any]:
        resolved_device = device_id or (req.device_id if req else None)
        return await service.listen_addr(addr, bank=bank, device_id=resolved_device)

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("SPOTIFY_MEM_PORT", "8003"))
    uvicorn.run(app, host="0.0.0.0", port=port)
