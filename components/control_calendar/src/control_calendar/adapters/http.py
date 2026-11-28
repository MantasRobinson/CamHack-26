"""Shared HTTP helpers for live adapters."""

from __future__ import annotations

import time

import httpx

from ..errors import CuError

SRC = "GCAL_CU"


def frame(dst: str, op: str, *, addr: str = "0x00", data=None, sync_mode="SYNC", cycle_id=0, **kw):
    """The canonical bus frame (architecture.md section 3)."""
    now_ms = int(time.time() * 1000)
    return {
        "cycle_id": cycle_id,
        "bus_type": "CTRL",
        "src": SRC,
        "dst": dst,
        "op": op,
        "addr": addr,
        "data": data,
        "flags": {},
        "sync_mode": sync_mode,
        "timestamps_ms": {"dispatched": now_ms, "completed": 0, "skew_ms": 0},
        **kw,
    }


class HttpComponent:
    def __init__(self, base_url: str, name: str, timeout_s: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.name = name
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout_s)

    kind = "live"

    def health(self) -> str:
        try:
            return "live" if self._client.get("/health", timeout=2.0).status_code == 200 else "down"
        except httpx.HTTPError:
            return "down"

    def request(self, method: str, path: str, json=None) -> dict:
        try:
            resp = self._client.request(method, path, json=json)
        except httpx.HTTPError as exc:
            raise CuError("SUBSYSTEM_DOWN", f"{self.name} {self.base_url}{path}: {exc}") from exc
        try:
            body = resp.json()
        except ValueError:
            body = {}
        err = body.get("error") if isinstance(body, dict) else None
        if resp.status_code >= 400 or err:
            code = err.get("code") if isinstance(err, dict) else f"HTTP {resp.status_code}"
            msg = err.get("message") if isinstance(err, dict) else resp.text[:200]
            raise CuError("SUBSYSTEM_DOWN", f"{self.name} {path}: {code}: {msg}")
        return body
