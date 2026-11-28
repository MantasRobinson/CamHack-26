"""Maps ALU adapter: POST /alu with the canonical bus frame (docs/interfaces/alu.md).

fast=True (`--alu-fast`): every op goes ASYNC first (one Maps window, about 0.6 s instead of about
4 s). A reading the ALU flags `stale_suspected` (Maps had not loaded the new route yet, so the
number is the previous route's) is thrown away and the op is redone in SYNC, so a flagged stale
read never reaches the CPU. An unflagged wrong ASYNC reading would, which is the risk.
"""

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
    stale: bool = False  # ASYNC reading flagged stale_suspected


class AluAdapter:
    kind = "live"

    def __init__(self, base_url: str, timeout_s: float = 90.0, busy_retries: int = 6,
                 fast: bool = False) -> None:
        self.base_url = base_url.rstrip("/")
        self._client = httpx.Client(base_url=self.base_url, timeout=timeout_s)
        self._busy_retries = busy_retries
        self.fast = fast
        self.fast_hits = self.fast_redos = 0

    def health(self) -> str:
        try:
            return "live" if self._client.get("/health", timeout=2.0).status_code == 200 else "down"
        except httpx.HTTPError:
            return "down"

    def op(self, op: str, a: str, b: str, sync_mode: str, cycle_id: int) -> AluResult:
        if not self.fast:
            return self._op(op, a, b, sync_mode, cycle_id)
        t0 = time.monotonic()
        r = self._op(op, a, b, "ASYNC", cycle_id)
        if not r.stale:
            self.fast_hits += 1
            return r
        self.fast_redos += 1   # stale: the previous route's number; ask again, properly
        r = self._op(op, a, b, "SYNC", cycle_id)
        return AluResult(r.data, r.flags, round((time.monotonic() - t0) * 1000, 1),
                         f"{r.backend} (ASYNC stale, redone SYNC)", r.replay)

    def _op(self, op: str, a: str, b: str, sync_mode: str, cycle_id: int) -> AluResult:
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
                backend=(out.get("alu") or {}).get("backend", "?") + (" ASYNC" if sync_mode == "ASYNC" else ""),
                replay=bool(out.get("replay")),
                stale=bool((out.get("alu") or {}).get("stale_suspected")),
            )
        raise CuError("ALU_ERROR", "BUSY after retries")
