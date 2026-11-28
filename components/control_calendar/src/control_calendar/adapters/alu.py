"""Maps ALU adapter: POST /alu with the canonical bus frame (docs/interfaces/alu.md)."""

from __future__ import annotations

import time
from dataclasses import dataclass

import httpx

from .. import isa
from ..errors import CuError
from .http import frame


@dataclass(frozen=True)
class AluResult:
    data: str
    flags: dict[str, bool]  # Z, N, C as reported by the ALU
    latency_ms: float
    backend: str
    replay: bool


class AluAdapter:
    kind = "live"

    def __init__(self, base_url: str, timeout_s: float = 90.0, busy_retries: int = 6) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout_s)
        self._busy_retries = busy_retries

    def health(self) -> str:
        try:
            return "live" if self._client.get("/health", timeout=2.0).status_code == 200 else "down"
        except httpx.HTTPError:
            return "down"

    def op(self, op: str, a: str, b: str, sync_mode: str, cycle_id: int) -> AluResult:
        body = frame("MAPS_ALU", op, data=a, data_b=b, sync_mode=sync_mode, cycle_id=cycle_id)
        t0 = time.monotonic()
        delay_s = 0.25
        for attempt in range(self._busy_retries):
            try:
                resp = self._client.post("/alu", json=body)
            except httpx.HTTPError as exc:
                raise CuError("SUBSYSTEM_DOWN", f"ALU {self.base_url}: {exc}") from exc
            try:
                out = resp.json()
            except ValueError as exc:
                raise CuError("ALU_ERROR", f"HTTP {resp.status_code}: not JSON") from exc
            err = out.get("error")
            if resp.status_code == 409 and attempt < self._busy_retries - 1:
                time.sleep(delay_s)  # another cycle holds the ALU (ASYNC): wait, never guess
                delay_s *= 2
                continue
            if err or resp.status_code != 200:
                code = (err or {}).get("code", f"HTTP {resp.status_code}")
                raise CuError("ALU_ERROR", f"{code}: {(err or {}).get('message', '')}")
            data = isa.canonical(out.get("data"))
            flags = out.get("flags") or {}
            if data is None or not all(isinstance(flags.get(k), bool) for k in ("Z", "N", "C")):
                raise CuError("ALU_ERROR", f"malformed ALU response {out!r:.200}")
            return AluResult(
                data=data,
                flags={k: flags[k] for k in ("Z", "N", "C")},
                latency_ms=round((time.monotonic() - t0) * 1000, 1),
                backend=(out.get("alu") or {}).get("backend", "?"),
                replay=bool(out.get("replay")),
            )
        raise CuError("ALU_ERROR", "BUSY after retries")
