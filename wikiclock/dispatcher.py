"""Non-blocking webhook push dispatcher with busy-gating and clock-slip tracking."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from urllib.parse import urlsplit

import requests

from .clock import _SystemSSLAdapter

VALID_TRIGGERS = ("both", "rising", "falling")
_UNSET = object()


def validate_webhook_url(url: str | None) -> str | None:
    """Validate an HTTP(S) webhook URL, treating None/empty as detached."""
    if url is None:
        return None
    if not isinstance(url, str):
        raise ValueError("webhook_url must be a string or null")
    cleaned = url.strip()
    if not cleaned:
        return None
    parsed = urlsplit(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("webhook_url must be an http:// or https:// URL")
    return cleaned


def validate_trigger(trigger: str) -> str:
    """Validate webhook edge trigger mode."""
    if not isinstance(trigger, str):
        raise ValueError(f"trigger must be one of: {', '.join(VALID_TRIGGERS)}")
    normalized = trigger.strip().lower()
    if normalized not in VALID_TRIGGERS:
        raise ValueError(f"trigger must be one of: {', '.join(VALID_TRIGGERS)}")
    return normalized


def validate_timeout(timeout: float) -> float:
    """Validate positive numeric webhook timeout in seconds."""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
        raise ValueError("webhook_timeout must be a number > 0")
    return float(timeout)


class WebhookDispatcher:
    """Single-slot non-blocking HTTP POST dispatcher with in-flight busy-gating."""

    def __init__(
        self,
        *,
        url: str | None = None,
        trigger: str = "both",
        timeout: float = 30.0,
        session: requests.Session | None = None,
        on_update: Callable[[dict], None] | None = None,
        on_halt: Callable[[], None] | None = None,
    ) -> None:
        self.url = validate_webhook_url(url)
        self.trigger = validate_trigger(trigger)
        self.timeout = validate_timeout(timeout)

        self._lock = threading.Lock()
        self._event = threading.Event()
        self._stop = threading.Event()
        self._pending: tuple[str, float, dict] | None = None

        self.busy = False
        self.in_flight: dict | None = None
        self.dispatched = 0
        self.clock_slips = 0
        self.errors = 0
        self.last_status: int | str | None = None
        self.last_latency_ms: float | None = None
        self.last_error: str | None = None

        self._on_update = on_update
        self._on_halt = on_halt

        self._own_session = session is None
        if self._own_session:
            self._session = requests.Session()
            self._session.mount("https://", _SystemSSLAdapter())
        else:
            self._session = session

        self._worker = threading.Thread(target=self._worker_loop, daemon=True)
        self._worker.start()

    def _snapshot_unlocked(self) -> dict:
        return {
            "url": self.url,
            "trigger": self.trigger,
            "timeout": self.timeout,
            "busy": self.busy,
            "in_flight": dict(self.in_flight) if self.in_flight is not None else None,
            "dispatched": self.dispatched,
            "clock_slips": self.clock_slips,
            "errors": self.errors,
            "last_status": self.last_status,
            "last_latency_ms": self.last_latency_ms,
            "last_error": self.last_error,
        }

    def snapshot(self) -> dict:
        with self._lock:
            return self._snapshot_unlocked()

    def set_callbacks(
        self,
        *,
        on_update: Callable[[dict], None] | None = None,
        on_halt: Callable[[], None] | None = None,
    ) -> None:
        with self._lock:
            self._on_update = on_update
            self._on_halt = on_halt

    def configure(
        self,
        *,
        url: str | None | object = _UNSET,
        trigger: str | object = _UNSET,
        timeout: float | object = _UNSET,
    ) -> dict:
        new_url = validate_webhook_url(url) if url is not _UNSET else _UNSET
        new_trigger = validate_trigger(trigger) if trigger is not _UNSET else _UNSET
        new_timeout = validate_timeout(timeout) if timeout is not _UNSET else _UNSET

        with self._lock:
            if new_url is not _UNSET:
                self.url = new_url
            if new_trigger is not _UNSET:
                self.trigger = new_trigger
            if new_timeout is not _UNSET:
                self.timeout = new_timeout
            return self._snapshot_unlocked()

    def reset_stats(self) -> dict:
        with self._lock:
            self.dispatched = 0
            self.clock_slips = 0
            self.errors = 0
            self.last_status = None
            self.last_latency_ms = None
            self.last_error = None
            return self._snapshot_unlocked()

    def submit(self, tick_dict: dict) -> dict:
        cb: Callable[[dict], None] | None = None
        snap: dict | None = None
        result: dict

        with self._lock:
            if self.url is None:
                return {"dispatch": "none", "slipped": False}
            edge_lower = str(tick_dict.get("edge", "")).lower()
            if self.trigger != "both" and edge_lower != self.trigger:
                return {"dispatch": "skipped", "slipped": False}
            if self.busy:
                self.clock_slips += 1
                snap = self._snapshot_unlocked()
                cb = self._on_update
                result = {"dispatch": "slipped", "slipped": True}
            else:
                self.busy = True
                self.in_flight = {
                    "cycle": tick_dict.get("cycle"),
                    "edge": tick_dict.get("edge"),
                    "started_at": time.time(),
                }
                payload = {
                    **tick_dict,
                    "source": "wikiclock",
                    "clock_slips": self.clock_slips,
                }
                self._pending = (self.url, self.timeout, payload)
                self._event.set()
                snap = self._snapshot_unlocked()
                cb = self._on_update
                result = {"dispatch": "sent", "slipped": False}

        if cb is not None and snap is not None:
            cb(snap)
        return result

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            self._event.wait(timeout=0.5)
            with self._lock:
                job = self._pending
                self._pending = None
                self._event.clear()
            if job is None:
                continue

            url, timeout, payload = job
            t0 = time.monotonic()
            halted = False
            status_val: int | str | None = None
            error_msg: str | None = None
            succeeded = False

            try:
                resp = self._session.post(url, json=payload, timeout=timeout)
                latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
                if 200 <= resp.status_code < 300:
                    succeeded = True
                    status_val = resp.status_code
                    try:
                        body = resp.json()
                        if isinstance(body, dict) and (body.get("halt") or body.get("halted")):
                            halted = True
                    except ValueError:
                        pass
                else:
                    status_val = f"HTTP {resp.status_code}"
                    error_msg = f"HTTP {resp.status_code}: {resp.text[:120]}"
            except requests.RequestException as exc:
                latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
                status_val = "ERROR"
                error_msg = str(exc)[:180]

            with self._lock:
                if succeeded:
                    self.dispatched += 1
                    self.last_error = None
                else:
                    self.errors += 1
                    self.last_error = error_msg
                self.last_status = status_val
                self.last_latency_ms = latency_ms
                self.busy = False
                self.in_flight = None
                snap = self._snapshot_unlocked()
                cb_update = self._on_update
                cb_halt = self._on_halt

            if cb_update is not None:
                cb_update(snap)
            if halted and cb_halt is not None:
                cb_halt()

    def wait_idle(self, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if not self.busy and self._pending is None:
                    return True
            time.sleep(0.01)
        with self._lock:
            return not self.busy and self._pending is None

    def close(self) -> None:
        self._stop.set()
        self._event.set()
        self._worker.join(timeout=2.0)
        if self._own_session:
            self._session.close()
