"""SWIPE_INPUT (port 8005): the Snake joystick. Instagram Reels steers up/down, Discord left/right.

Joystick mode (--encoding tile16, the GPU snake): the CPU's IN reads the heading. A read never blocks: it returns the next queued turn if there is
one, else the current heading again (sticky, level-triggered; starts RIGHT, never 0x00). Turns
that repeat or reverse the heading are dropped (reversing into the neck would end the game), and
at most `max_queue` turns wait, so old swipes are never replayed. POST /reset re-arms it for a
new game (heading RIGHT, queue empty).

Joystick LED: a queued turn lights the board's top-left corner tile (0x30, always wall, never
reachable) in that heading's colour at once, through the GPU; it goes back to wall when the CPU
has taken the turn. The audience sees the input land seconds before the snake turns.

FIFO mode (--encoding grid8, the 8x8 snake_swipe program): every swipe is one move, and a SYNC
read waits for the next swipe (up to --sync-timeout s, then 504).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading
import urllib.request
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import uvicorn
from fastapi import Body, FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict

if __package__ in (None, ""):
    _THIS_DIR = str(Path(__file__).resolve().parent)
    if _THIS_DIR not in sys.path:
        sys.path.insert(0, _THIS_DIR)
    from discord_buttons import DiscordButtons
    from capture import (
        ENCODINGS,
        OPPOSITE,
        VALID_DIRECTIONS,
        CaptureConfig,
        DragEvent,
        SwipeCaptureManager,
    )
else:
    from .discord_buttons import DiscordButtons
    from .capture import (
        ENCODINGS,
        OPPOSITE,
        VALID_DIRECTIONS,
        CaptureConfig,
        DragEvent,
        SwipeCaptureManager,
    )

DEFAULT_PORT = 8005
LED_TILE, LED_OFF = "0x30", "0x04"   # the top-left wall tile (the tile map starts at 0x30); off = wall


class GpuLed:
    """Sets the LED tile on the GPU from a background thread (latest value wins), so a turn
    never waits for HTTP. Errors are logged once and otherwise ignored."""

    def __init__(self, gpu_url: str, log=print) -> None:
        self.gpu_url = gpu_url.rstrip("/")
        self.log = log
        self._want: str | None = None
        self._cond = threading.Condition()
        self._failed = False
        threading.Thread(target=self._run, daemon=True, name="gpu-led").start()

    def __call__(self, value: str) -> None:
        with self._cond:
            self._want = value
            self._cond.notify()

    def _post(self, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(self.gpu_url + path, data=json.dumps(body).encode() if body else None,
                                     headers={"Content-Type": "application/json"},
                                     method="POST" if body else "GET")
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.loads(r.read() or b"{}")

    def _run(self) -> None:
        while True:
            with self._cond:
                self._cond.wait_for(lambda: self._want is not None)
                value, self._want = self._want, None
            try:
                self._post("/gpu", {"op": "TILE", "args": [LED_TILE, value], "sync_mode": "ASYNC",
                                    "src": "SWIPE_INPUT", "note": "joystick LED"})
                if self._post("/health").get("sync_mode") == "SYNC":   # double buffered: present it
                    self._post("/gpu", {"op": "FLIP", "sync_mode": "ASYNC", "src": "SWIPE_INPUT"})
                self._failed = False
            except Exception as exc:  # noqa: BLE001 - the LED is decoration; never break input
                if not self._failed:
                    self.log(f"[input] joystick LED: GPU at {self.gpu_url} unreachable ({type(exc).__name__})")
                self._failed = True


class SwipeInputError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


class LatchReadRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sync_mode: Literal["SYNC", "ASYNC"] = "SYNC"
    timeout_s: float | None = None


class FakeSwipeRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")
    direction: str


class SwipeInputService:
    """Thread-safe sticky joystick latch compatible with control_calendar LiveInput."""

    def __init__(
        self,
        config: CaptureConfig | None = None,
        *,
        max_queue: int | None = None,
        joystick: bool | None = None,
        default_sync_timeout_s: float = 90.0,
        discord: DiscordButtons | None = None,
        led=None,
    ) -> None:
        self.config = config or CaptureConfig()
        # joystick (tile16 / snake): sticky heading, never blocks, drops repeats and reversals.
        # FIFO (grid8 / snake_swipe): every swipe is one move; SYNC waits for the next one.
        self.joystick = self.config.encoding == "tile16" if joystick is None else joystick
        if max_queue is None:
            max_queue = 2 if self.joystick else 64
        self.default_sync_timeout_s = default_sync_timeout_s
        self.led = led if self.joystick else None   # callable(byte hex): the joystick LED tile
        self.discord = discord
        if discord is not None:
            discord.on_press = lambda direction: self.enqueue_swipe(direction, source="discord")
        self.byte_map = ENCODINGS[self.config.encoding]
        self._cond = threading.Condition()
        self._queue: deque[str] = deque(maxlen=max_queue)
        self._last_dir: str = "RIGHT"
        self._last_data: str = self.byte_map["RIGHT"]
        self._last_event: DragEvent | None = None
        self._last_diff_score: float | None = None
        self._recent_events: deque[dict[str, Any]] = deque(maxlen=20)
        self.capture = SwipeCaptureManager(
            self.config,
            on_swipe=self._on_captured_swipe,
            on_reject=self._on_rejected_drag,
        )

    def start(self) -> None:
        self.capture.start()
        if self.discord is not None:
            self.discord.start()

    def reset(self) -> dict[str, Any]:
        """A new game: heading RIGHT, no queued turns."""
        with self._cond:
            self._queue.clear()
            self._last_dir, self._last_data = "RIGHT", self.byte_map["RIGHT"]
        if self.led:
            self.led(LED_OFF)
        return {"ok": True, "direction": "RIGHT", "data": self.byte_map["RIGHT"]}

    def stop(self) -> None:
        self.capture.stop()

    def _on_captured_swipe(self, direction: str, event: DragEvent) -> None:
        self.enqueue_swipe(direction, source="capture", event=event)

    def _on_rejected_drag(self, event: DragEvent) -> None:
        with self._cond:
            self._last_event = event
            if event.diff_score is not None:
                self._last_diff_score = event.diff_score
            self._recent_events.appendleft({"source": "rejected", **event.to_dict()})

    def enqueue_swipe(
        self,
        direction: str,
        *,
        source: str = "manual",
        event: DragEvent | None = None,
    ) -> dict[str, Any]:
        norm = str(direction).strip().upper()
        if norm not in VALID_DIRECTIONS:
            raise SwipeInputError(
                422,
                "BAD_DIRECTION",
                f"direction must be one of {VALID_DIRECTIONS}, got {direction!r}",
            )
        byte_val = self.byte_map[norm]
        with self._cond:
            full = self._queue.maxlen is not None and len(self._queue) >= self._queue.maxlen
            ahead = self._queue[-1] if self._queue else self._last_dir   # heading once the queue runs
            if not self.joystick:
                if full:
                    raise SwipeInputError(409, "BUFFER_FULL", "Swipe input FIFO buffer is full")
                ignored = None
            elif norm == ahead or norm == OPPOSITE[ahead]:
                ignored = "same_heading" if norm == ahead else "reverse"
            else:
                ignored = "queue_full" if full else None
            if ignored:
                self._recent_events.appendleft({"source": source, "pane": source.upper(),
                                                "direction": norm, "byte": byte_val,
                                                "accepted": False, "reject_reason": ignored,
                                                "diff_score": None})
                return {"ok": False, "ignored": ignored, "direction": norm, "data": byte_val,
                        "queue_len": len(self._queue)}
            self._queue.append(norm)
            if self.led:
                self.led(byte_val)   # the newest queued turn
            if event is not None:
                self._last_event = event
                if event.diff_score is not None:
                    self._last_diff_score = event.diff_score
                self._recent_events.appendleft({"source": source, **event.to_dict()})
            else:
                self._recent_events.appendleft(
                    {
                        "source": source,
                        "pane": source.upper(),
                        "direction": norm,
                        "byte": byte_val,
                        "accepted": True,
                        "reject_reason": None,
                        "diff_score": None,
                    }
                )
            q_len = len(self._queue)
            self._cond.notify_all()
        return {
            "ok": True,
            "direction": norm,
            "data": byte_val,
            "ready": True,
            "queue_len": q_len,
        }

    def health(self) -> dict[str, Any]:
        with self._cond:
            q_len = len(self._queue)
            last_dir = self._last_dir
            last_data = self._last_data
            last_diff = self._last_diff_score
        return {
            "ok": True,
            "status": "ok",
            "component": "SWIPE_INPUT",
            "queue_len": q_len,
            "last_dir": last_dir,
            "last_data": last_data,
            "capture_active": self.capture.capture_active,
            "capture_error": self.capture.capture_error,
            "encoding": self.config.encoding,
            "mode": "joystick" if self.joystick else "fifo",
            "discord": self.discord.status if self.discord else {"state": "off"},
            "require_visual_change": self.config.require_visual_change,
            "visual_diff_threshold": self.config.visual_diff_threshold,
            "last_diff_score": last_diff,
        }

    def latch(self) -> dict[str, Any]:
        with self._cond:
            if self._queue:
                direction = self._queue[0]
                data = self.byte_map[direction]
                ready = True
            else:
                direction = self._last_dir
                data = self._last_data
                ready = False
            q_len = len(self._queue)
        return {
            "ready": ready,
            "data": data,
            "direction": direction,
            "queue_len": q_len,
            "src": "SWIPE_INPUT",
            "error": None,
        }

    def read_latch(
        self, sync_mode: str = "SYNC", timeout_s: float | None = None
    ) -> tuple[int, dict[str, Any]]:
        mode = sync_mode.strip().upper()
        if mode not in {"SYNC", "ASYNC"}:
            raise SwipeInputError(
                400, "BAD_INPUT", f"sync_mode must be SYNC or ASYNC, got {sync_mode!r}"
            )

        with self._cond:
            if mode == "ASYNC":
                if self._queue:
                    direction = self._queue.popleft()
                    data = self.byte_map[direction]
                    self._last_dir = direction
                    self._last_data = data
                    if self.led:
                        self.led(self.byte_map[self._queue[-1]] if self._queue else LED_OFF)
                    return 200, {
                        "data": data,
                        "direction": direction,
                        "stale": False,
                        "ready": bool(self._queue),
                        "queue_len": len(self._queue),
                        "src": "SWIPE_INPUT",
                        "sync_mode": mode,
                        "error": None,
                    }
                return 200, {
                    "data": self._last_data,
                    "direction": self._last_dir,
                    "stale": True,
                    "ready": False,
                    "queue_len": 0,
                    "src": "SWIPE_INPUT",
                    "sync_mode": mode,
                    "error": None,
                }

            if not self.joystick:   # FIFO (snake_swipe): SYNC waits for the next swipe
                wait_s = self.default_sync_timeout_s if timeout_s is None else float(timeout_s)
                if not self._queue:
                    self._cond.wait_for(lambda: len(self._queue) > 0, timeout=max(0.0, wait_s))
                if not self._queue:
                    return 504, {
                        "data": None,
                        "error": {
                            "code": "INPUT_TIMEOUT",
                            "message": f"No swipe gesture received within {wait_s:.1f}s",
                        },
                    }
            # joystick: the next queued turn, else the current heading again, at once (sticky).
            if not self._queue:
                return 200, {
                    "data": self._last_data,
                    "direction": self._last_dir,
                    "stale": False,
                    "held": True,
                    "ready": False,
                    "queue_len": 0,
                    "src": "SWIPE_INPUT",
                    "sync_mode": mode,
                    "error": None,
                }
            direction = self._queue.popleft()
            data = self.byte_map[direction]
            self._last_dir = direction
            self._last_data = data
            if self.led:
                self.led(self.byte_map[self._queue[-1]] if self._queue else LED_OFF)
            return 200, {
                "data": data,
                "direction": direction,
                "stale": False,
                "ready": bool(self._queue),
                "queue_len": len(self._queue),
                "src": "SWIPE_INPUT",
                "sync_mode": mode,
                "error": None,
            }

    def telemetry(self) -> dict[str, Any]:
        with self._cond:
            return {
                "health": {
                    "ok": True,
                    "component": "SWIPE_INPUT",
                    "queue_len": len(self._queue),
                    "last_dir": self._last_dir,
                    "last_data": self._last_data,
                    "capture_active": self.capture.capture_active,
                    "last_diff_score": self._last_diff_score,
                    "discord": self.discord.status if self.discord else {"state": "off"},
                },
                "region": self.capture.region,
                "byte_map": self.byte_map,
                "queue": list(self._queue),
                "recent": list(self._recent_events),
            }

    def preview_png(self) -> bytes:
        with self._cond:
            queue_items = list(self._queue)
            last_dir = self._last_dir
            last_event = self._last_event
            last_diff = self._last_diff_score
        return self.capture.render_preview_png(queue_items, last_dir, last_event, last_diff)


_PREVIEW_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Snake Joystick HUD</title>
<style>
:root{color-scheme:dark;--bg:#0d1117;--panel:#141b23;--line:#283442;--text:#dce5ed;--muted:#8fa0b2;--green:#2ea043;--pink:#eb40c4;--cyan:#58c9df}
*{box-sizing:border-box}
body{margin:0;padding:18px 22px;background:var(--bg);color:var(--text);font:13px ui-monospace,SFMono-Regular,Consolas,monospace}
header{display:flex;justify-content:space-between;align-items:center;gap:12px;margin-bottom:14px;flex-wrap:wrap}
h1{margin:0;font-size:17px;letter-spacing:.6px}
.sub{color:var(--muted);font-size:11px;margin-top:4px}
.grid{display:grid;grid-template-columns:minmax(0,2fr) minmax(280px,1fr);gap:14px;align-items:start}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px}
.panel h2{margin:0 0 10px;font-size:11px;letter-spacing:1.2px;color:var(--muted)}
#frame{width:100%;display:block;border-radius:5px;border:1px solid var(--line);background:#090d12}
.pad{display:grid;grid-template-columns:repeat(3,68px);gap:6px;justify-content:center;margin:8px 0 12px}
button{background:#18222d;color:var(--text);border:1px solid #394859;border-radius:5px;padding:9px 8px;font:inherit;cursor:pointer}
button:hover{border-color:var(--cyan);background:#1c2b38}
.stat{display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px solid #222d39;font-size:12px}
.stat b{color:var(--cyan)}
.queue{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px;min-height:28px}
.pill{padding:3px 7px;border-radius:4px;border:1px solid #355041;background:#11251c;color:#98e2aa;font-size:11px}
.log{margin:8px 0 0;padding:0;list-style:none;max-height:200px;overflow:auto;font-size:11px;color:var(--muted)}
.log li{padding:4px 0;border-bottom:1px solid #1e2833}
@media(max-width:900px){.grid{grid-template-columns:1fr}}
</style>
</head>
<body>
<header>
  <div>
    <h1>SWIPE_INPUT · INSTAGRAM REELS (U/D) + DISCORD (L/R)</h1>
    <div class="sub">Sticky joystick latch on port 8005 · Zero glue-code arithmetic</div>
  </div>
  <div id="status" class="sub">CONNECTING…</div>
</header>
<div class="grid">
  <section class="panel">
    <h2>REELS WINDOW (~500ms)</h2>
    <img id="frame" src="/preview/frame.png" alt="Reels window capture preview">
  </section>
  <aside class="panel">
    <h2>MANUAL FALLBACK / DEMO PAD</h2>
    <div class="pad">
      <span></span><button onclick="sendSwipe('UP')">▲ UP</button><span></span>
      <button onclick="sendSwipe('LEFT')">◀ LEFT</button>
      <button onclick="sendSwipe('DOWN')">▼ DOWN</button>
      <button onclick="sendSwipe('RIGHT')">▶ RIGHT</button>
    </div>
    <div class="pad" style="grid-template-columns:1fr">
      <button onclick="fetch('/reset',{method:'POST'}).then(refreshTelemetry)">RESET (new game: RIGHT)</button>
    </div>
    <h2>TELEMETRY</h2>
    <div class="stat"><span>Reels Capture</span><b id="cap">—</b></div>
    <div class="stat"><span>Discord</span><b id="dc">—</b></div>
    <div class="stat"><span>Heading (last read)</span><b id="last">—</b></div>
    <div class="stat"><span>Visual Diff Score</span><b id="diff">—</b></div>
    <div class="stat"><span>Queue Length</span><b id="qlen">0</b></div>
    <h2 style="margin-top:12px">QUEUED TURNS</h2>
    <div id="queue" class="queue"><span class="sub">empty</span></div>
    <h2 style="margin-top:12px">RECENT GESTURES</h2>
    <ul id="recent" class="log"></ul>
  </aside>
</div>
<script>
async function sendSwipe(dir){
  await fetch('/fake/swipe',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({direction:dir})});
  refreshTelemetry();
}
async function refreshTelemetry(){
  try{
    const r = await fetch('/telemetry');
    const t = await r.json();
    const h = t.health || {};
    document.getElementById('status').textContent = h.capture_active ? 'LIVE CAPTURE ACTIVE' : 'HEADLESS / MANUAL FALLBACK';
    document.getElementById('cap').textContent = String(Boolean(h.capture_active));
    const d = h.discord || {};
    document.getElementById('dc').textContent = (d.state || 'off') + (d.error ? ': ' + d.error : '') + (d.presses ? ' · ' + d.presses + ' presses' : '');
    document.getElementById('last').textContent = (h.last_dir || '—') + ' (' + (h.last_data || '—') + ')';
    document.getElementById('diff').textContent = h.last_diff_score == null ? 'n/a' : Number(h.last_diff_score).toFixed(2);
    document.getElementById('qlen').textContent = String(h.queue_len ?? 0);
    const q = document.getElementById('queue');
    q.replaceChildren();
    if(!(t.queue||[]).length){
      const s = document.createElement('span'); s.className='sub'; s.textContent='empty'; q.append(s);
    } else {
      for(const item of t.queue){
        const p = document.createElement('span'); p.className='pill'; p.textContent=item; q.append(p);
      }
    }
    const rec = document.getElementById('recent');
    rec.replaceChildren();
    for(const ev of (t.recent||[]).slice(0,10)){
      const li = document.createElement('li');
      const diff = ev.diff_score == null ? '' : ' diff=' + Number(ev.diff_score).toFixed(1);
      li.textContent = ev.accepted
        ? `[${ev.pane}] ${ev.direction} (${ev.byte})${diff}`
        : `[${ev.pane}] REJECTED (${ev.reject_reason})${diff}`;
      rec.append(li);
    }
  }catch(_e){}
}
setInterval(() => {
  document.getElementById('frame').src = '/preview/frame.png?t=' + Date.now();
  refreshTelemetry();
}, 500);
refreshTelemetry();
</script>
</body>
</html>
"""


def create_app(service: SwipeInputService) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        service.start()
        try:
            yield
        finally:
            service.stop()

    app = FastAPI(title="SWIPE_INPUT", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def _err(exc: SwipeInputError) -> JSONResponse:
        return JSONResponse(
            {"data": None, "error": {"code": exc.code, "message": exc.message}},
            status_code=exc.status_code,
        )

    @app.get("/health")
    def get_health() -> dict[str, Any]:
        return service.health()

    @app.get("/latch")
    def get_latch() -> dict[str, Any]:
        return service.latch()

    @app.post("/latch/read")
    async def post_latch_read(req: LatchReadRequest | None = Body(default=None)):
        sync_mode = req.sync_mode if req else "SYNC"
        timeout_s = req.timeout_s if req else None
        try:
            status, payload = await asyncio.to_thread(service.read_latch, sync_mode, timeout_s)
        except SwipeInputError as exc:
            return _err(exc)
        return JSONResponse(payload, status_code=status)

    @app.post("/fake/swipe")
    def post_fake_swipe(req: FakeSwipeRequest):
        try:
            return service.enqueue_swipe(req.direction, source="fake")
        except SwipeInputError as exc:
            return _err(exc)

    @app.post("/reset")
    def post_reset() -> dict[str, Any]:
        return service.reset()

    @app.get("/telemetry")
    def get_telemetry() -> dict[str, Any]:
        return service.telemetry()

    @app.get("/preview/frame.png")
    def get_preview_frame() -> Response:
        png = service.preview_png()
        return Response(
            content=png,
            media_type="image/png",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/preview", response_class=HTMLResponse)
    def get_preview() -> HTMLResponse:
        return HTMLResponse(_PREVIEW_HTML)

    return app


def _parse_bbox(raw: str | None) -> tuple[int, int, int, int] | None:
    if not raw:
        return None
    parts = [int(p.strip()) for p in raw.split(",")]
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("--bbox must be left,top,width,height")
    return parts[0], parts[1], parts[2], parts[3]


def _load_dotenv() -> None:
    """Repo-root .env (DISCORD_BOT_TOKEN, DISCORD_CHANNEL_ID), without overriding the environment."""
    env = Path(__file__).resolve().parents[2] / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key and not key.startswith("#"):
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="input_swipe",
        description="OOS-8 Snake joystick: Instagram Reels (up/down) + Discord buttons (left/right)",
    )
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--monitor", type=int, default=1, help="mss monitor index (default 1)")
    ap.add_argument("--bbox", default=None,
                    help="Reels window: left,top,width,height (default: right half of the monitor)")
    ap.add_argument("--min-drag-px", type=int, default=80, help="Minimum drag length in pixels")
    ap.add_argument("--axis-ratio", type=float, default=1.5, help="Primary/secondary axis ratio")
    ap.add_argument("--scroll-debounce-ms", type=int, default=600,
                    help="Quiet time that ends one scroll-wheel gesture")
    ap.add_argument(
        "--require-visual-change",
        action="store_true",
        help="Count a drag only if the Reels window visibly changed (not applied to the wheel)",
    )
    ap.add_argument(
        "--visual-diff-threshold",
        type=float,
        default=5.0,
        help="Mean absolute RGB diff threshold when --require-visual-change is set",
    )
    ap.add_argument(
        "--after-delay-ms",
        type=int,
        default=250,
        help="Milliseconds after mouse-up before taking after-drag snapshot",
    )
    ap.add_argument(
        "--encoding",
        choices=sorted(ENCODINGS),
        default="grid8",
        help="Direction bytes: grid8 (snake_swipe, UP=0xF8 DOWN=0x08, FIFO) or tile16 (GPU snake, UP=0xF0 DOWN=0x10, joystick)",
    )
    ap.add_argument("--max-queue", type=int, default=None,
                    help="Turns that may wait for the CPU (default 2 joystick, 64 FIFO)")
    ap.add_argument("--sync-timeout", type=float, default=90.0, help="FIFO SYNC read timeout (s)")
    ap.add_argument("--discord-channel", default=None,
                    help="Channel id for the buttons (env DISCORD_CHANNEL_ID); token from DISCORD_BOT_TOKEN")
    ap.add_argument("--no-discord", action="store_true", help="Don't start the Discord bot")
    ap.add_argument("--gpu", default="http://127.0.0.1:8007",
                    help="GPU for the joystick LED tile (tile16 only)")
    ap.add_argument("--no-led", action="store_true", help="Don't light the joystick LED tile")
    ap.add_argument(
        "--headless",
        "--no-capture",
        dest="headless",
        action="store_true",
        help="Disable global mouse listener and screen capture (headless/test mode)",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    _load_dotenv()
    args = build_parser().parse_args(argv)
    cfg = CaptureConfig(
        monitor_index=args.monitor,
        bbox=_parse_bbox(args.bbox),
        min_drag_px=args.min_drag_px,
        axis_ratio=args.axis_ratio,
        scroll_debounce_s=max(0.0, args.scroll_debounce_ms / 1000.0),
        require_visual_change=args.require_visual_change,
        visual_diff_threshold=args.visual_diff_threshold,
        after_snapshot_delay_s=max(0.0, args.after_delay_ms / 1000.0),
        headless=args.headless,
        encoding=args.encoding,
    )
    discord = None
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    channel = (args.discord_channel or os.environ.get("DISCORD_CHANNEL_ID", "")).strip()
    if args.no_discord:
        print("[input] Discord off (--no-discord): left/right from the /preview pad only", flush=True)
    elif token and channel.isdigit():
        discord = DiscordButtons(token, int(channel), on_press=lambda _d: None)
    else:
        print("[input] Discord off: set DISCORD_BOT_TOKEN and DISCORD_CHANNEL_ID in .env", flush=True)
    led = None if args.no_led or cfg.encoding != "tile16" else GpuLed(args.gpu)
    service = SwipeInputService(cfg, max_queue=args.max_queue, discord=discord, led=led,
                                default_sync_timeout_s=args.sync_timeout)
    print(f"[input] SWIPE_INPUT on http://{args.host}:{args.port}  encoding={cfg.encoding}  "
          f"mode={'joystick' if service.joystick else 'fifo'}  "
          f"Reels window={service.capture.region}  HUD: /preview", flush=True)
    app = create_app(service)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
