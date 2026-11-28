"""Telemetry: every bus transaction becomes a canonical bus frame (architecture.md §3).

Frames are kept in a ring buffer and pushed to dashboard subscribers over
Server-Sent Events. Extra keys (phase, job_id, note, latency_ms) are for the
debug dashboard and are ignored by anything that only reads the canonical ones.
"""

from __future__ import annotations

import itertools
import json
import queue
import threading
import time
from collections import deque


def now_ms() -> int:
    return time.time_ns() // 1_000_000


class Telemetry:
    def __init__(self, history: int = 2000):
        self._frames: deque[dict] = deque(maxlen=history)
        self._subs: list[queue.Queue] = []
        self._lock = threading.Lock()
        self._ids = itertools.count(1)

    def emit(self, **frame) -> dict:
        frame.setdefault("bus_type", "CTRL")
        frame.setdefault("flags", {})
        frame.setdefault("error", None)
        frame.setdefault("replay", False)
        frame["seq"] = next(self._ids)
        frame.setdefault("timestamps_ms", {"dispatched": now_ms(), "completed": now_ms(), "skew_ms": 0})
        with self._lock:
            self._frames.append(frame)
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(frame)
            except queue.Full:
                pass  # a slow dashboard tab misses frames rather than stalling the CPU
        return frame

    def history(self) -> list[dict]:
        with self._lock:
            return list(self._frames)

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=5000)
        with self._lock:
            self._subs.append(q)
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            if q in self._subs:
                self._subs.remove(q)


def sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n".encode()
