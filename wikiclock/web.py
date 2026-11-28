"""HTTP + SSE presentation server for the wikiclock oscilloscope dashboard."""

from __future__ import annotations

import json
import queue
import random
import re
import sys
import threading
import time
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from .clock import DEFAULT_USER_AGENT, ClockTick, WikiClock, iter_recent_changes
from .dispatcher import (
    _UNSET,
    WebhookDispatcher,
    validate_timeout,
    validate_trigger,
    validate_webhook_url,
)

UI_HTML_PATH = Path(__file__).with_name("ui.html")
_LOCAL_ORIGIN_RE = re.compile(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$")

_DEMO_ARTICLES = [
    ("enwiki", 0, False, "Cambridge", "AdaL", 184),
    ("enwiki", 0, False, "Clock signal", "GraceH", -58),
    ("enwiki", 0, False, "Alan Turing", "EditorB", 52),
    ("enwiki", 0, False, "Synchronization", "EdsgerD", 420),
    ("enwiki", 0, True, "Quartz", "BotIgnored", 310),
    ("enwiki", 0, False, "Oscillator", "ClaudeS", -115),
    ("frwiki", 0, False, "Horloge atomique", "PierreF", 240),
    ("enwiki", 0, False, "Lichess", "ChessFan", 128),
    ("enwiki", 0, False, "Spotify", "AudioDev", -90),
    ("enwiki", 0, False, "Phase-locked loop", "HarryN", 1640),
    ("enwiki", 0, False, "Strava", "RunnerX", -480),
    ("enwiki", 0, False, "Google Maps", "NavBot2", 34),
    ("enwiki", 0, False, "n8n", "FlowOps", -18),
    ("dewiki", 0, False, "Taktgeber", "LukasM", -620),
    ("enwiki", 0, False, "Metastability (electronics)", "LeslieL", 2890),
    ("enwiki", 0, False, "Clock skew", "BarbaraL", -1340),
    ("enwiki", 0, False, "Duty cycle", "NikolaT", 75),
    ("enwiki", 0, False, "Jitter", "VintC", -265),
    ("enwiki", 0, False, "YouTube", "Stream99", 512),
    ("enwiki", 0, False, "Wikipedia", "WikiGnome", -44),
]


class ClockHub:
    """Thread-safe clock state, webhook dispatcher bridge, and SSE pub/sub hub."""

    def __init__(
        self,
        clock: WikiClock,
        *,
        mode: str = "live",
        dispatcher: WebhookDispatcher | None = None,
        paused: bool = False,
        max_ticks: int = 200,
        max_pulses: int = 400,
    ) -> None:
        self._lock = threading.Lock()
        self.clock = clock
        self.mode = mode
        self.paused = paused
        self.halted_by_cu = False
        self.started_at = time.time()
        self.edits_seen = 0
        self.ticks: deque[dict] = deque(maxlen=max_ticks)
        self.pulses: deque[dict] = deque(maxlen=max_pulses)
        self.last_error: str | None = None
        self._subscribers: set[queue.Queue[tuple[str, dict]]] = set()
        self.dispatcher = dispatcher or WebhookDispatcher()
        self.dispatcher.set_callbacks(
            on_update=self._on_webhook_update,
            on_halt=self._on_cu_halt,
        )

    def _on_webhook_update(self, snap: dict) -> None:
        self._broadcast("webhook", snap)

    def _on_cu_halt(self) -> None:
        self.pause(halted=True)

    def subscribe(self) -> queue.Queue[tuple[str, dict]]:
        q: queue.Queue[tuple[str, dict]] = queue.Queue(maxsize=256)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[tuple[str, dict]]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def _broadcast(self, event_name: str, payload: dict) -> None:
        with self._lock:
            subs = list(self._subscribers)
        item = (event_name, payload)
        for q in subs:
            try:
                q.put_nowait(item)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(item)
                except queue.Full:
                    pass

    def publish_event(
        self, event: dict, *, now: float | None = None
    ) -> tuple[dict | None, ClockTick | None]:
        tick_dict: dict | None = None
        state_snap: dict | None = None
        edits_seen = 0
        with self._lock:
            if self.paused:
                return None, None
            pulse, tick = self.clock.process_with_pulse(event, now=now)
            if pulse is None:
                return None, None
            self.edits_seen += 1
            edits_seen = self.edits_seen
            self.last_error = None
            if tick is not None:
                tick_dict = tick.to_dict()
                state_snap = self.clock.snapshot()["state"]

        webhook_snap: dict | None = None
        if tick_dict is not None:
            dispatch_res = self.dispatcher.submit(tick_dict)
            tick_dict.update(dispatch_res)
            pulse["dispatch"] = dispatch_res["dispatch"]
            pulse["slipped"] = dispatch_res["slipped"]
            webhook_snap = self.dispatcher.snapshot()

        with self._lock:
            self.pulses.append(pulse)
            if tick_dict is not None:
                self.ticks.append(tick_dict)

        self._broadcast("pulse", {**pulse, "edits_seen": edits_seen})
        if tick_dict is not None and state_snap is not None:
            self._broadcast(
                "tick",
                {**tick_dict, "state": state_snap, "webhook": webhook_snap},
            )
        return pulse, tick

    def set_error(self, message: str) -> None:
        with self._lock:
            self.last_error = message
        self._broadcast("status", {"error": message})

    def get_control_snapshot(self) -> dict:
        with self._lock:
            paused = self.paused
            halted = self.halted_by_cu
            clock_snap = self.clock.snapshot()
        return {
            "paused": paused,
            "halted_by_cu": halted,
            **clock_snap,
            "webhook": self.dispatcher.snapshot(),
        }

    def pause(self, *, halted: bool = False) -> dict:
        with self._lock:
            self.paused = True
            self.halted_by_cu = halted
        snap = self.get_control_snapshot()
        self._broadcast("control", snap)
        return snap

    def resume(self) -> dict:
        with self._lock:
            self.paused = False
            self.halted_by_cu = False
        snap = self.get_control_snapshot()
        self._broadcast("control", snap)
        return snap

    def step(self, *, now: float | None = None) -> dict:
        with self._lock:
            pulse, tick = self.clock.step(now=now)
            self.edits_seen += 1
            edits_seen = self.edits_seen
            tick_dict = tick.to_dict()
            state_snap = self.clock.snapshot()["state"]

        dispatch_res = self.dispatcher.submit(tick_dict)
        tick_dict.update(dispatch_res)
        pulse["dispatch"] = dispatch_res["dispatch"]
        pulse["slipped"] = dispatch_res["slipped"]
        webhook_snap = self.dispatcher.snapshot()

        with self._lock:
            self.pulses.append(pulse)
            self.ticks.append(tick_dict)

        self._broadcast("pulse", {**pulse, "edits_seen": edits_seen})
        self._broadcast(
            "tick",
            {**tick_dict, "state": state_snap, "webhook": webhook_snap},
        )
        return {"tick": tick_dict, "state": state_snap, "webhook": webhook_snap}

    def reset(self) -> dict:
        with self._lock:
            self.clock.reset()
            self.ticks.clear()
            self.pulses.clear()
            self.edits_seen = 0
            self.halted_by_cu = False
            self.last_error = None
        self.dispatcher.reset_stats()
        snap = self.get_snapshot()
        self._broadcast("reset", snap)
        return snap

    def update_config(self, updates: dict) -> dict:
        if not isinstance(updates, dict):
            raise ValueError("config payload must be a JSON object")
        allowed = {
            "divider",
            "min_delta",
            "wiki",
            "namespace",
            "include_bots",
            "webhook_url",
            "trigger",
            "webhook_timeout",
        }
        unknown = set(updates) - allowed
        if unknown:
            raise ValueError(f"unknown config field(s): {', '.join(sorted(unknown))}")

        new_divider: int | None = None
        new_min_delta: int | None = None
        new_wiki_set = False
        new_wiki: str | None = None
        new_ns_set = False
        new_ns: int | None = None
        new_bots: bool | None = None

        if "divider" in updates:
            val = updates["divider"]
            if not isinstance(val, int) or isinstance(val, bool) or val < 1:
                raise ValueError("divider must be an integer >= 1")
            new_divider = val

        if "min_delta" in updates:
            val = updates["min_delta"]
            if not isinstance(val, int) or isinstance(val, bool) or val < 1:
                raise ValueError("min_delta must be an integer >= 1")
            new_min_delta = val

        if "wiki" in updates:
            val = updates["wiki"]
            if not isinstance(val, str) or not val.strip():
                raise ValueError("wiki must be a non-empty string")
            cleaned = val.strip()
            new_wiki_set = True
            new_wiki = None if cleaned.lower() == "all" else cleaned

        if "namespace" in updates:
            val = updates["namespace"]
            if not isinstance(val, int) or isinstance(val, bool):
                raise ValueError("namespace must be an integer")
            new_ns_set = True
            new_ns = None if val < 0 else val

        if "include_bots" in updates:
            val = updates["include_bots"]
            if not isinstance(val, bool):
                raise ValueError("include_bots must be a boolean")
            new_bots = val

        new_wh_url = (
            validate_webhook_url(updates["webhook_url"])
            if "webhook_url" in updates
            else _UNSET
        )
        new_trigger = (
            validate_trigger(updates["trigger"])
            if "trigger" in updates
            else _UNSET
        )
        new_wh_timeout = (
            validate_timeout(updates["webhook_timeout"])
            if "webhook_timeout" in updates
            else _UNSET
        )

        with self._lock:
            if new_divider is not None and new_divider != self.clock.divider:
                self.clock.divider = new_divider
                self.clock._edge_hits = 0
            if new_min_delta is not None:
                self.clock.min_delta = new_min_delta
            if new_wiki_set:
                self.clock.wiki = new_wiki
            if new_ns_set:
                self.clock.namespace = new_ns
            if new_bots is not None:
                self.clock.include_bots = new_bots

        if new_wh_url is not _UNSET or new_trigger is not _UNSET or new_wh_timeout is not _UNSET:
            self.dispatcher.configure(
                url=new_wh_url,
                trigger=new_trigger,
                timeout=new_wh_timeout,
            )

        snap = self.get_control_snapshot()
        self._broadcast("config", snap)
        return snap

    def get_snapshot(self) -> dict:
        with self._lock:
            snap = {
                "mode": self.mode,
                "paused": self.paused,
                "halted_by_cu": self.halted_by_cu,
                "started_at": self.started_at,
                "server_time": time.time(),
                "edits_seen": self.edits_seen,
                "last_error": self.last_error,
                **self.clock.snapshot(),
                "ticks": list(self.ticks),
                "pulses": list(self.pulses),
            }
        snap["webhook"] = self.dispatcher.snapshot()
        return snap


class _ClockHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        hub: ClockHub,
        stop_event: threading.Event,
        ui_html: bytes,
    ) -> None:
        self.hub = hub
        self.stop_event = stop_event
        self.ui_html = ui_html
        super().__init__(server_address, _ClockRequestHandler)


class _ClockRequestHandler(BaseHTTPRequestHandler):
    server: _ClockHTTPServer

    def log_message(self, format: str, *args) -> None:
        return

    def _send_cors_headers(self) -> None:
        origin = self.headers.get("Origin", "")
        if origin and _LOCAL_ORIGIN_RE.match(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._send_cors_headers()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_bytes(
        self, status: int, content_type: str, body: bytes
    ) -> None:
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", body)

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path in ("/", "/index.html"):
            self._send_bytes(200, "text/html; charset=utf-8", self.server.ui_html)
            return
        if path == "/health":
            snap = self.server.hub.get_control_snapshot()
            self._send_json(
                200,
                {
                    "status": "ok",
                    "component": "WIKI_CLK",
                    "mode": self.server.hub.mode,
                    "paused": snap["paused"],
                    "halted_by_cu": snap["halted_by_cu"],
                    "webhook": snap["webhook"],
                },
            )
            return
        if path == "/api/state":
            self._send_json(200, self.server.hub.get_snapshot())
            return
        if path == "/events":
            self._handle_sse()
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path in ("/api/pause", "/api/resume", "/api/step", "/api/reset"):
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if 0 < length <= 16384:
                self.rfile.read(length)
            if path == "/api/pause":
                self._send_json(200, self.server.hub.pause())
            elif path == "/api/resume":
                self._send_json(200, self.server.hub.resume())
            elif path == "/api/step":
                self._send_json(200, self.server.hub.step())
            else:
                self._send_json(200, self.server.hub.reset())
            return

        if path != "/api/config":
            self._send_json(404, {"error": "not found"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"error": "invalid Content-Length"})
            return
        if length <= 0 or length > 16384:
            self._send_json(400, {"error": "request body must be between 1 and 16384 bytes"})
            return

        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
            snap = self.server.hub.update_config(body)
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            self._send_json(400, {"error": str(exc)})
            return

        self._send_json(200, snap)

    def _handle_sse(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        hub = self.server.hub
        q = hub.subscribe()
        last_activity = time.monotonic()
        try:
            init_data = json.dumps(hub.get_snapshot(), ensure_ascii=False)
            self.wfile.write(f"event: init\ndata: {init_data}\n\n".encode("utf-8"))
            self.wfile.flush()

            while not self.server.stop_event.is_set():
                try:
                    ev_name, payload = q.get(timeout=0.5)
                except queue.Empty:
                    if time.monotonic() - last_activity >= 15.0:
                        self.wfile.write(b": keepalive\n\n")
                        self.wfile.flush()
                        last_activity = time.monotonic()
                    continue

                data = json.dumps(payload, ensure_ascii=False)
                self.wfile.write(f"event: {ev_name}\ndata: {data}\n\n".encode("utf-8"))
                self.wfile.flush()
                last_activity = time.monotonic()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass
        finally:
            hub.unsubscribe(q)


def create_server(
    hub: ClockHub,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    stop_event: threading.Event | None = None,
) -> _ClockHTTPServer:
    """Create a configured HTTP + SSE server for a ClockHub."""
    ui_html = UI_HTML_PATH.read_bytes()
    event = stop_event or threading.Event()
    return _ClockHTTPServer((host, port), hub, event, ui_html)


def _run_demo_producer(hub: ClockHub, stop_event: threading.Event) -> None:
    rng = random.Random(26)
    idx = 0
    while not stop_event.is_set():
        wiki, ns, bot, title, user, delta = _DEMO_ARTICLES[idx % len(_DEMO_ARTICLES)]
        idx += 1
        base = 4000
        host = wiki.replace("wiki", "") + ".wikipedia.org"
        slug = title.replace(" ", "_")
        event = {
            "type": "edit",
            "wiki": wiki,
            "namespace": ns,
            "bot": bot,
            "title": title,
            "user": user,
            "length": {"old": base, "new": base + delta},
            "meta": {"uri": f"https://{host}/wiki/{slug}"},
        }
        hub.publish_event(event)
        if stop_event.wait(rng.uniform(0.35, 1.85)):
            break


def _run_live_producer(
    hub: ClockHub,
    stop_event: threading.Event,
    *,
    user_agent: str,
    since: str | None,
) -> None:
    def on_error(exc: Exception, backoff: float) -> None:
        hub.set_error(f"{exc} (retrying in {backoff:.0f}s)")

    for event in iter_recent_changes(
        user_agent=user_agent, since=since, on_error=on_error
    ):
        if stop_event.is_set():
            break
        hub.publish_event(event)


def serve_ui(
    *,
    clock: WikiClock,
    host: str = "127.0.0.1",
    port: int = 8765,
    demo: bool = False,
    user_agent: str = DEFAULT_USER_AGENT,
    since: str | None = None,
    open_browser: bool = True,
    webhook_url: str | None = None,
    trigger: str = "both",
    webhook_timeout: float = 30.0,
    start_paused: bool = False,
) -> None:
    """Start the HTTP/SSE oscilloscope server and stream Wikipedia clock ticks."""
    stop_event = threading.Event()
    dispatcher = WebhookDispatcher(
        url=webhook_url,
        trigger=trigger,
        timeout=webhook_timeout,
    )
    hub = ClockHub(
        clock,
        mode="demo" if demo else "live",
        dispatcher=dispatcher,
        paused=start_paused,
    )
    server = create_server(hub, host=host, port=port, stop_event=stop_event)
    actual_host, actual_port = server.server_address[:2]
    display_host = "127.0.0.1" if actual_host == "0.0.0.0" else actual_host
    url = f"http://{display_host}:{actual_port}"

    if demo:
        producer = threading.Thread(
            target=_run_demo_producer, args=(hub, stop_event), daemon=True
        )
    else:
        producer = threading.Thread(
            target=_run_live_producer,
            args=(hub, stop_event),
            kwargs={"user_agent": user_agent, "since": since},
            daemon=True,
        )
    producer.start()

    wh_note = (
        f" | CU webhook={dispatcher.url} (trigger={dispatcher.trigger})"
        if dispatcher.url
        else ""
    )
    pause_note = " | PAUSED" if start_paused else ""
    print(
        f"wikiclock UI listening at {url}{wh_note}{pause_note} (Ctrl+C to stop)",
        file=sys.stderr,
        flush=True,
    )
    if open_browser:
        webbrowser.open(url)

    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        server.shutdown()
        server.server_close()
        dispatcher.close()
        snap = hub.get_snapshot()
        st = snap["state"]
        wh = snap["webhook"]
        freq = st["last_freq_hz"]
        freq_str = f"{freq:.3f} Hz" if freq is not None else "n/a"
        print(
            f"wikiclock UI stopped | ticks={st['ticks']} | "
            f"cycles={st['cycle']} | last_freq={freq_str} | "
            f"dispatched={wh['dispatched']} | slips={wh['clock_slips']}",
            file=sys.stderr,
            flush=True,
        )
