"""python components/control_bridge/run.py [options]

Runs the stand-in control unit, its clock and the debug dashboard (http://127.0.0.1:8000).

  --twitch CHANNEL     read jobs from twitch.tv/CHANNEL chat (omit: type into the dashboard)
  --memory fake|URL    Spotify memory service, e.g. http://127.0.0.1:5001   (default fake)
  --alu fake|URL       Google Maps ALU, e.g. http://127.0.0.1:8002          (default fake)
  --output fake|URL    Strava output, e.g. http://127.0.0.1:8006             (default fake)
  --disk none|lichess  save + load each program through the Lichess drive  (default none)
  --gpu none|URL       also draw every OUT on the Sheets GPU, e.g. http://127.0.0.1:8007
  --clock self|wiki|manual
                       self: next tick as soon as the last finishes (self-timed)
                       wiki: one tick per rising edge of the live Wikipedia clock
                       manual: only the dashboard's Step button
                       (any mode also accepts wikiclock's webhook at POST /clock)
  --sync SYNC|ASYNC    passed to every component
  --pc-via-alu         compute PC+2 on the Maps ALU instead of the NEXT_PC table
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from chatinput import ChatInput
from chatinput.fake import message

from . import devices
from .cu import ControlUnit
from .telemetry import Telemetry, sse

STATIC = Path(__file__).with_name("static")


def build_devices(args, log):
    mem = devices.FakeMemory() if args.memory == "fake" else devices.SpotifyMemory(args.memory)
    alu = devices.FakeAlu() if args.alu == "fake" else devices.MapsAlu(args.alu)
    out = devices.FakeOutput() if args.output == "fake" else devices.StravaOutput(args.output)
    disk = None
    if args.disk == "lichess":
        token = os.environ.get("LICHESS_TOKEN")
        if not token:
            raise SystemExit("--disk lichess needs LICHESS_TOKEN")
        disk = devices.LichessDisk(args.disk_state, token)
    gpu = None if args.gpu == "none" else devices.GpuOutput(args.gpu)
    return mem, alu, out, disk, gpu


class Bridge:
    def __init__(self, args):
        self.args = args
        self.t = Telemetry()
        source = None
        if args.twitch:
            from chatinput.twitch import TwitchSource
            source = TwitchSource(args.twitch, log=self._chat_log)
        self.chat = ChatInput(source, cooldown=args.cooldown_s, log=self._chat_log,
                              control_from="anyone" if args.anyone_controls else "owner")
        mem, alu, out, disk, gpu = build_devices(args, self._chat_log)
        self.cu = ControlUnit(memory=mem, alu=alu, output=out, chat=self.chat, telemetry=self.t,
                              disk=disk, gpu=gpu, sync_mode=args.sync, pc_via_alu=args.pc_via_alu)
        self.clock_mode = args.clock
        self._stop = threading.Event()

    def _chat_log(self, text: str) -> None:
        print(text, flush=True)
        src = "TWITCH_IN" if text.startswith(("[chat]", "[twitch]")) else "BRIDGE"
        self.t.emit(cycle_id=getattr(getattr(self, "cu", None), "cycle", 0), src=src, dst="N8N_CU",
                    op="LOG", note=text)

    # ---- clocks ------------------------------------------------------------------
    def start(self) -> None:
        if self.chat.source is not None:
            self.chat.start()
        threading.Thread(target=self._self_clock, daemon=True, name="self-clock").start()
        threading.Thread(target=self._wiki_clock, daemon=True, name="wiki-clock").start()

    def _self_clock(self) -> None:
        while not self._stop.is_set():
            if self.clock_mode == "self":
                self.cu.tick("self")
                time.sleep(self.args.interval_s if self.cu.busy_with_work() else 0.25)
            else:
                time.sleep(0.2)

    def _wiki_clock(self) -> None:
        """Live Wikipedia clock (rising edges only). Busy CU = clock slip, as in wikiclock."""
        from wikiclock import WikiClock, iter_recent_changes
        while not self._stop.is_set():
            if self.clock_mode != "wiki":
                time.sleep(0.5)
                continue
            try:
                clock = WikiClock(divider=self.args.wiki_divider, min_delta=self.args.wiki_min_delta)
                for event, ts in _events(iter_recent_changes()):
                    if self.clock_mode != "wiki" or self._stop.is_set():
                        break
                    tick = clock.process(event, now=ts)
                    if tick is not None and tick.edge == "RISING":
                        info = {"title": tick.title, "delta": tick.delta, "freq_hz": tick.freq_hz,
                                "url": tick.url}
                        threading.Thread(target=self.cu.tick, args=("wiki", info), daemon=True).start()
            except Exception as e:  # network blip: report and reconnect
                self._chat_log(f"[clock] Wikipedia stream error: {e}; reconnecting")
                time.sleep(3)


def _events(stream):
    """iter_recent_changes may yield events or (event, ts) pairs; normalise."""
    for item in stream:
        if isinstance(item, tuple):
            yield item
        else:
            yield item, time.time()


def make_handler(bridge: Bridge):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # keep the console for chat/CU logs
            pass

        def _json(self, code: int, body) -> None:
            data = json.dumps(body, default=str).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return {}
            try:
                return json.loads(self.rfile.read(n))
            except ValueError:
                return {}

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                data = (STATIC / "dashboard.html").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            elif path == "/health":
                self._json(200, {"status": "ok", "component": "control_bridge",
                                 "state": bridge.cu.state, "clock": bridge.clock_mode})
            elif path == "/state":
                self._json(200, {**bridge.cu.snapshot(), "clock": bridge.clock_mode})
            elif path == "/memory":
                try:
                    self._json(200, {"bytes": bridge.cu.mem.dump()})
                except devices.DeviceError as e:
                    self._json(502, {"error": {"code": e.code, "message": e.message}})
            elif path == "/events":
                self._stream()
            else:
                self._json(404, {"error": {"code": "NOT_FOUND", "message": path}})

        def _stream(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            q = bridge.t.subscribe()
            try:
                for frame in bridge.t.history():
                    self.wfile.write(sse("frame", frame))
                self.wfile.write(sse("state", {**bridge.cu.snapshot(), "clock": bridge.clock_mode}))
                self.wfile.flush()
                last_state = time.monotonic()
                while True:
                    try:
                        frame = q.get(timeout=1.0)
                        self.wfile.write(sse("frame", frame))
                    except Exception:
                        pass
                    if time.monotonic() - last_state > 1.0:
                        self.wfile.write(sse("state", {**bridge.cu.snapshot(), "clock": bridge.clock_mode}))
                        last_state = time.monotonic()
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                pass
            finally:
                bridge.t.unsubscribe(q)

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            body = self._body()
            if path == "/clock":  # wikiclock --webhook http://127.0.0.1:8000/clock --trigger rising
                self._json(200, bridge.cu.tick("webhook", body))
            elif path == "/control":
                action = body.get("action")
                cu = bridge.cu
                if action == "step":
                    threading.Thread(target=cu.tick, args=("manual",), daemon=True).start()
                elif action == "pause":
                    cu.paused = True
                elif action == "run":
                    cu.paused = False
                elif action == "clock" and body.get("value") in ("self", "wiki", "manual"):
                    bridge.clock_mode = body["value"]
                elif action == "sync" and body.get("value") in ("SYNC", "ASYNC"):
                    cu.sync_mode = body["value"]
                elif action == "skip" and cu.job:
                    cu.chat.controls.put("skip")
                else:
                    return self._json(400, {"error": {"code": "BAD_ACTION", "message": str(body)}})
                self._json(200, {**cu.snapshot(), "clock": bridge.clock_mode})
            elif path == "/chat":  # debug: pretend to be a Twitch viewer (as the broadcaster)
                text = str(body.get("text", "")).strip()
                author = str(body.get("author") or "dashboard")
                # each dashboard message counts as its own viewer, so the cooldown doesn't throttle debugging
                msg = message(text, author, is_owner=True, author_id=f"dashboard-{time.monotonic_ns()}")
                result = bridge.chat.feed(msg) if text else "empty"
                self._json(200, {"result": result})
            else:
                self._json(404, {"error": {"code": "NOT_FOUND", "message": path}})

    return Handler


def parse_args(argv=None):
    p = argparse.ArgumentParser(prog="control_bridge", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--twitch", help="Twitch channel to read jobs from")
    p.add_argument("--memory", default="fake")
    p.add_argument("--alu", default="fake")
    p.add_argument("--output", default="fake")
    p.add_argument("--disk", default="none", choices=["none", "lichess"])
    p.add_argument("--gpu", default="none", help="gpu_sheets service, e.g. http://127.0.0.1:8007")
    p.add_argument("--disk-state", default=".chessdisk.json", help="chessdisk state file (study id)")
    p.add_argument("--clock", default="self", choices=["self", "wiki", "manual"])
    p.add_argument("--interval-s", type=float, default=0.3, help="gap between self-timed ticks")
    p.add_argument("--wiki-divider", type=int, default=1)
    p.add_argument("--wiki-min-delta", type=int, default=1)
    p.add_argument("--sync", default="SYNC", choices=["SYNC", "ASYNC"])
    p.add_argument("--pc-via-alu", action="store_true")
    p.add_argument("--cooldown-s", type=float, default=5.0)
    p.add_argument("--anyone-controls", action="store_true")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=int(os.environ.get("CONTROL_BRIDGE_PORT", "8000")))
    return p.parse_args(argv)


def main(argv=None) -> None:
    args = parse_args(argv)
    bridge = Bridge(args)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(bridge))
    server.daemon_threads = True
    bridge.start()
    d = bridge.cu.snapshot()["devices"]
    print(f"control_bridge on http://{args.host}:{args.port}  clock={args.clock} sync={args.sync}")
    for k, v in d.items():
        print(f"  {k:7s} {v}")
    print(f"  input   {'twitch.tv/' + args.twitch if args.twitch else 'dashboard chat box only'}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
