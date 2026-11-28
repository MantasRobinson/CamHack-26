"""Wikipedia edit-stream clock: turns live edit byte deltas into clock edges."""

from __future__ import annotations

import json
import ssl
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass
from datetime import datetime

import requests
from requests.adapters import HTTPAdapter

STREAM_URL = "https://stream.wikimedia.org/v2/stream/recentchange"
DEFAULT_USER_AGENT = (
    "CamHackOutOfSyncCPU/1.0 (https://github.com/CamHack-26; wikiclock@camhack.local)"
)


@dataclass(frozen=True)
class ClockTick:
    """One emitted rising or falling edge of the Wikipedia clock."""

    cycle: int
    level: int
    edge: str
    timestamp: float
    dt_s: float | None
    freq_hz: float | None
    delta: int
    wiki: str
    title: str
    user: str
    url: str

    def to_dict(self) -> dict:
        data = asdict(self)
        if data["dt_s"] is not None:
            data["dt_s"] = round(data["dt_s"], 3)
        if data["freq_hz"] is not None:
            data["freq_hz"] = round(data["freq_hz"], 4)
        return data

    def format_line(self) -> str:
        dt = datetime.fromtimestamp(self.timestamp)
        ts_str = f"{dt:%H:%M:%S}.{dt.microsecond // 1000:03d}"
        edge_str = "^ RISING " if self.level == 1 else "v FALLING"
        dt_str = f"{self.dt_s:5.2f}s" if self.dt_s is not None else "  --  "
        freq_str = f"{self.freq_hz:5.3f}Hz" if self.freq_hz is not None else "   --  "
        return (
            f"[{ts_str}] CLK={self.level} {edge_str} | cycle={self.cycle:04d} | "
            f"dt={dt_str} | freq={freq_str} | delta={self.delta:+6d}B | "
            f'{self.wiki} "{self.title}" by {self.user}'
        )


class WikiClock:
    """State machine emitting rising edges on +byte edits and falling edges on -byte edits."""

    def __init__(
        self,
        *,
        divider: int = 1,
        wiki: str | None = "enwiki",
        namespace: int | None = 0,
        include_bots: bool = False,
        min_delta: int = 1,
    ) -> None:
        if divider < 1:
            raise ValueError("divider must be >= 1")
        if min_delta < 1:
            raise ValueError("min_delta must be >= 1")

        self.divider = divider
        self.wiki = None if (wiki is None or wiki.lower() == "all") else wiki
        self.namespace = None if (namespace is not None and namespace < 0) else namespace
        self.include_bots = include_bots
        self.min_delta = min_delta

        self.level = 0
        self.cycle = 0
        self.ticks = 0
        self._edge_hits = 0
        self._last_tick_ts: float | None = None
        self._last_rising_ts: float | None = None
        self._last_freq_hz: float | None = None

    def _emit_edge(
        self,
        *,
        ts: float,
        delta: int,
        wiki: str,
        title: str,
        user: str,
        url: str,
    ) -> ClockTick:
        dt_s = None if self._last_tick_ts is None else max(0.0, ts - self._last_tick_ts)
        self._last_tick_ts = ts

        self.level = 1 - self.level
        self.ticks += 1
        if self.level == 1:
            edge = "RISING"
            self.cycle += 1
            if self._last_rising_ts is not None:
                cycle_period = ts - self._last_rising_ts
                if cycle_period > 0:
                    self._last_freq_hz = 1.0 / cycle_period
            self._last_rising_ts = ts
        else:
            edge = "FALLING"

        return ClockTick(
            cycle=self.cycle,
            level=self.level,
            edge=edge,
            timestamp=ts,
            dt_s=dt_s,
            freq_hz=self._last_freq_hz,
            delta=delta,
            wiki=wiki,
            title=title,
            user=user,
            url=url,
        )

    def reset(self) -> None:
        """Reset clock level, counters, and timing history without changing config."""
        self.level = 0
        self.cycle = 0
        self.ticks = 0
        self._edge_hits = 0
        self._last_tick_ts = None
        self._last_rising_ts = None
        self._last_freq_hz = None

    def step(
        self,
        *,
        now: float | None = None,
        title: str = "Manual step",
        user: str = "ControlUnit",
    ) -> tuple[dict, ClockTick]:
        """Emit one synthetic clock edge regardless of divider."""
        self._edge_hits = 0
        delta = 1 if self.level == 0 else -1
        ts = time.time() if now is None else now
        tick = self._emit_edge(
            ts=ts,
            delta=delta,
            wiki="manual",
            title=title,
            user=user,
            url="",
        )
        pulse = {
            "timestamp": ts,
            "delta": delta,
            "wiki": "manual",
            "title": title,
            "user": user,
            "url": "",
            "matched": True,
            "triggered": True,
            "edge": tick.edge,
            "progress": self.divider,
            "divider": self.divider,
            "manual": True,
        }
        return pulse, tick

    def process_with_pulse(
        self, event: dict, *, now: float | None = None
    ) -> tuple[dict | None, ClockTick | None]:
        """Process one event, returning (pulse_info, clock_tick) when it passes filters."""
        if not isinstance(event, dict):
            return None, None
        meta = event.get("meta")
        if isinstance(meta, dict) and meta.get("domain") == "canary":
            return None, None
        if event.get("type") != "edit":
            return None, None
        if self.wiki is not None and event.get("wiki") != self.wiki:
            return None, None
        if self.namespace is not None and event.get("namespace") != self.namespace:
            return None, None
        if not self.include_bots and event.get("bot"):
            return None, None

        length = event.get("length")
        if not isinstance(length, dict):
            return None, None
        old_len = length.get("old")
        new_len = length.get("new")
        if not (
            isinstance(old_len, int)
            and not isinstance(old_len, bool)
            and isinstance(new_len, int)
            and not isinstance(new_len, bool)
        ):
            return None, None

        delta = new_len - old_len
        if abs(delta) < self.min_delta:
            return None, None

        ts = time.time() if now is None else now
        want_positive = self.level == 0
        matched = (delta > 0) == want_positive
        meta_uri = (
            (meta.get("uri") if isinstance(meta, dict) else None)
            or event.get("title_url")
            or ""
        )
        wiki_name = str(event.get("wiki") or "")
        title = str(event.get("title") or "")
        user = str(event.get("user") or "")

        tick: ClockTick | None = None
        if matched:
            self._edge_hits += 1
            if self._edge_hits >= self.divider:
                self._edge_hits = 0
                tick = self._emit_edge(
                    ts=ts,
                    delta=delta,
                    wiki=wiki_name,
                    title=title,
                    user=user,
                    url=str(meta_uri),
                )

        pulse = {
            "timestamp": ts,
            "delta": delta,
            "wiki": wiki_name,
            "title": title,
            "user": user,
            "url": str(meta_uri),
            "matched": matched,
            "triggered": tick is not None,
            "edge": tick.edge if tick is not None else None,
            "progress": self.divider if tick is not None else self._edge_hits,
            "divider": self.divider,
        }
        return pulse, tick

    def process(self, event: dict, *, now: float | None = None) -> ClockTick | None:
        return self.process_with_pulse(event, now=now)[1]

    def snapshot(self) -> dict:
        return {
            "config": {
                "divider": self.divider,
                "wiki": "all" if self.wiki is None else self.wiki,
                "namespace": -1 if self.namespace is None else self.namespace,
                "include_bots": self.include_bots,
                "min_delta": self.min_delta,
            },
            "state": {
                "level": self.level,
                "cycle": self.cycle,
                "ticks": self.ticks,
                "edge_hits": self._edge_hits,
                "last_freq_hz": (
                    round(self._last_freq_hz, 4) if self._last_freq_hz is not None else None
                ),
                "last_tick_ts": self._last_tick_ts,
            },
        }


def iter_sse_events(lines: Iterable[str]) -> Iterator[tuple[str, str, str | None]]:
    """Parse Server-Sent Events lines into (event_type, data, event_id) tuples."""
    event_type = "message"
    data_lines: list[str] = []
    event_id: str | None = None

    for raw_line in lines:
        line = raw_line.rstrip("\r\n")
        if line == "":
            if data_lines:
                yield (event_type, "\n".join(data_lines), event_id)
            event_type = "message"
            data_lines = []
            continue
        if line.startswith(":"):
            continue

        field, sep, value = line.partition(":")
        if not sep:
            value = ""
        elif value.startswith(" "):
            value = value[1:]

        if field == "data":
            data_lines.append(value)
        elif field == "event":
            event_type = value or "message"
        elif field == "id" and "\x00" not in value:
            event_id = value


class _SystemSSLAdapter(HTTPAdapter):
    """HTTPS adapter combining OS root CAs with certifi's bundle."""

    def _build_ssl_context(self) -> ssl.SSLContext:
        ctx = ssl.create_default_context()
        cafile = requests.certs.where()
        if cafile:
            ctx.load_verify_locations(cafile=cafile)
        return ctx

    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = self._build_ssl_context()
        return super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, *args, **kwargs):
        kwargs["ssl_context"] = self._build_ssl_context()
        return super().proxy_manager_for(*args, **kwargs)

    def cert_verify(self, conn, url, verify, cert):
        super().cert_verify(conn, url, verify, cert)
        if verify is True:
            conn.ca_certs = None
            conn.ca_cert_dir = None


def iter_recent_changes(
    *,
    url: str = STREAM_URL,
    user_agent: str = DEFAULT_USER_AGENT,
    since: str | None = None,
    session: requests.Session | None = None,
    connect_timeout: float = 10.0,
    read_timeout: float = 90.0,
    max_backoff: float = 15.0,
    on_error: Callable[[Exception, float], None] | None = None,
) -> Iterator[dict]:
    """Stream JSON payloads from Wikimedia EventStreams with reconnect backoff."""
    own_session = session is None
    if own_session:
        sess = requests.Session()
        sess.mount("https://", _SystemSSLAdapter())
    else:
        sess = session
    backoff = 1.0
    last_event_id: str | None = None

    try:
        while True:
            headers = {
                "User-Agent": user_agent,
                "Accept": "text/event-stream",
            }
            params: dict[str, str] | None = None
            if last_event_id is not None:
                headers["Last-Event-ID"] = last_event_id
            elif since is not None:
                params = {"since": since}

            try:
                with sess.get(
                    url,
                    headers=headers,
                    params=params,
                    stream=True,
                    timeout=(connect_timeout, read_timeout),
                ) as resp:
                    resp.raise_for_status()
                    for event_type, data, event_id in iter_sse_events(
                        resp.iter_lines(chunk_size=512, decode_unicode=True)
                    ):
                        if event_id:
                            last_event_id = event_id
                        backoff = 1.0
                        if event_type != "message" or not data:
                            continue
                        try:
                            payload = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(payload, dict):
                            yield payload
            except requests.RequestException as exc:
                if on_error is not None:
                    on_error(exc, backoff)
                time.sleep(backoff)
                backoff = min(max_backoff, backoff * 2.0)
                continue

            time.sleep(backoff)
            backoff = min(max_backoff, backoff * 2.0)
    finally:
        if own_session:
            sess.close()
