"""ChatInput: chat messages in, jobs / input bytes / control commands out.

    source (YouTube or fake) ─► ChatInput.feed() ─► job queue      (next_job)
                                                 ├► input FIFO     (input_device: IN instruction)
                                                 └► control queue  (next_control)

Out-of-sync handling done here:
  * duplicate messages (same id seen twice after a reconnect) are dropped
  * backlog from before the computer started is skipped, not executed
  * every message's lateness (now - publishedAt) is logged
  * per-viewer cooldown, and bounded queues that refuse rather than grow
"""

from __future__ import annotations

import queue
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .compiler import Job, compile_job
from .parser import Control, Expression, InputByte, Rejected, parse


@dataclass(frozen=True)
class ChatMessage:
    id: str
    author: str
    text: str
    published_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    author_id: str = ""
    is_owner: bool = False
    is_moderator: bool = False


class InputFIFO:
    """The IN instruction's device: bytes from `!in N`, oldest first."""

    def __init__(self, maxsize: int = 32):
        self._q: queue.Queue[int] = queue.Queue(maxsize)

    def available(self) -> bool:
        """The 'input ready' flag."""
        return not self._q.empty()

    def read(self, timeout: float | None = None) -> int:
        """Next byte; waits up to `timeout` seconds (None = forever). Raises queue.Empty."""
        return self._q.get(timeout=timeout)

    def push(self, value: int) -> bool:
        try:
            self._q.put_nowait(value)
            return True
        except queue.Full:
            return False

    def __len__(self) -> int:
        return self._q.qsize()


class ChatInput:
    def __init__(self, source=None, *, max_jobs: int = 20, cooldown: float = 5.0,
                 control_from: str = "owner", style: str = "immediate",
                 skip_backlog: bool = True, backlog_grace: float = 5.0, log=print,
                 clock=time.monotonic):
        """control_from: "owner" (owner + moderators) or "anyone".

        backlog_grace: messages up to this many seconds older than our start time
        still count, because the chat server's clock and ours never agree exactly.
        """
        self.source = source
        self.cooldown = cooldown
        self.control_from = control_from
        self.style = style
        self.log = log
        self.clock = clock
        self.started_at = (datetime.now(timezone.utc) - timedelta(seconds=backlog_grace)
                           if skip_backlog else None)
        self.jobs: queue.Queue[Job] = queue.Queue(max_jobs)
        self.controls: queue.Queue[str] = queue.Queue(maxsize=32)
        self.input_device = InputFIFO()
        self._seen: deque[str] = deque(maxlen=5000)
        self._seen_set: set[str] = set()
        self._last_by_author: dict[str, float] = {}
        self._next_id = 1
        self._thread: threading.Thread | None = None
        self.stats = {"messages": 0, "jobs": 0, "inputs": 0, "controls": 0,
                      "rejected": 0, "duplicates": 0, "backlog": 0, "throttled": 0, "full": 0}

    # ---- for the control unit -------------------------------------------------
    def next_job(self, timeout: float | None = None) -> Job | None:
        try:
            return self.jobs.get(timeout=timeout)
        except queue.Empty:
            return None

    def next_control(self) -> str | None:
        try:
            return self.controls.get_nowait()
        except queue.Empty:
            return None

    def start(self) -> None:
        """Read the source on a background thread."""
        def pump():
            try:
                for msg in self.source.messages():
                    self.feed(msg)
            except Exception as e:  # surface it instead of dying silently
                self.log(f"[chat] source stopped: {type(e).__name__}: {e}")
        self._thread = threading.Thread(target=pump, name="chat-input", daemon=True)
        self._thread.start()

    # ---- message handling -----------------------------------------------------
    def feed(self, msg: ChatMessage) -> str:
        """Process one message. Returns what happened (also logged)."""
        self.stats["messages"] += 1
        if msg.id in self._seen_set:
            self.stats["duplicates"] += 1
            return "duplicate"
        if len(self._seen) == self._seen.maxlen:
            self._seen_set.discard(self._seen[0])
        self._seen.append(msg.id)
        self._seen_set.add(msg.id)

        if self.started_at and msg.published_at < self.started_at:
            self.stats["backlog"] += 1
            return "backlog"

        cmd = parse(msg.text)
        if cmd is None:
            return "chat"
        lag = (datetime.now(timezone.utc) - msg.published_at).total_seconds()
        who = f"@{msg.author}"
        lag_note = f" [{lag:.1f}s late]" if lag >= 1 else ""

        if isinstance(cmd, Rejected):
            self.stats["rejected"] += 1
            self.log(f"[chat] {who}: {msg.text!r} rejected: {cmd.reason}")
            return "rejected"

        if isinstance(cmd, Control):
            if self.control_from == "owner" and not (msg.is_owner or msg.is_moderator):
                self.stats["rejected"] += 1
                return "not allowed"
            try:
                self.controls.put_nowait(cmd.word)
            except queue.Full:
                self.stats["full"] += 1
                return "full"
            self.stats["controls"] += 1
            self.log(f"[chat] {who}: !{cmd.word}{lag_note}")
            return "control"

        now = self.clock()
        last = self._last_by_author.get(msg.author_id or msg.author)
        if last is not None and now - last < self.cooldown:
            self.stats["throttled"] += 1
            return "throttled"
        self._last_by_author[msg.author_id or msg.author] = now

        if isinstance(cmd, InputByte):
            if not self.input_device.push(cmd.value):
                self.stats["full"] += 1
                self.log(f"[chat] {who}: input buffer full, dropped {cmd.value}")
                return "full"
            self.stats["inputs"] += 1
            self.log(f"[chat] {who}: input {cmd.value} (buffered: {len(self.input_device)}){lag_note}")
            return "input"

        assert isinstance(cmd, Expression)
        job = compile_job(cmd, self._next_id, who, msg.text, self.style)
        try:
            self.jobs.put_nowait(job)
        except queue.Full:
            self.stats["full"] += 1
            self.log(f"[chat] {who}: {cmd} dropped, job queue full")
            return "full"
        self._next_id += 1
        self.stats["jobs"] += 1
        self.log(f"[chat] {who}: {msg.text!r} -> job #{job.id} {cmd} "
                 f"({len(job.image)} bytes, queue {self.jobs.qsize()}){lag_note}")
        return "job"
