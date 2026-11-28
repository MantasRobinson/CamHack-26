"""Link to the Wikipedia clock's control API (wikiclock --ui, POST /api/resume).

On HLT the CU replies `halted: true` to the clock's webhook and the clock pauses itself
(`halted_by_cu`). Nothing un-paused it afterwards, so after the first program halted, `load`
+ `run` left the machine waiting for ticks that never came. `run` now resumes the clock.

Best effort: the clock is a separate process, so if it is down the CU still runs (ticks can
also come from the Step button) and the result is only logged.
"""

from __future__ import annotations

import httpx


class ClockLink:
    def __init__(self, base_url: str, timeout_s: float = 3.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    def resume(self) -> str:
        """Ask the clock to start ticking again. Returns a short status for the log."""
        try:
            resp = httpx.post(f"{self.base_url}/api/resume", timeout=self.timeout_s)
        except httpx.HTTPError as exc:
            return f"not resumed: {self.base_url} unreachable ({type(exc).__name__})"
        if resp.status_code >= 400:
            return f"not resumed: {self.base_url}/api/resume -> HTTP {resp.status_code}"
        return "resumed"
