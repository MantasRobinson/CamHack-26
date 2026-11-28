"""FastAPI HTTP latch server + live split-screen debug HUD for SWIPE_INPUT (port 8005)."""

from __future__ import annotations

import argparse
import asyncio
import sys
import threading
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
    from capture import (
        DIRECTION_TO_BYTE,
    ENCODINGS,
        VALID_DIRECTIONS,
        CaptureConfig,
        DragEvent,
        SwipeCaptureManager,
    )
else:
    from .capture import (
        DIRECTION_TO_BYTE,
    ENCODINGS,
        VALID_DIRECTIONS,
        CaptureConfig,
        DragEvent,
        SwipeCaptureManager,
    )

DEFAULT_PORT = 8005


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
    """Thread-safe FIFO swipe latch compatible with control_calendar LiveInput."""

    def __init__(
        self,
        config: CaptureConfig | None = None,
        *,
        max_queue: int = 64,
        default_sync_timeout_s: float = 90.0,
    ) -> None:
        self.config = config or CaptureConfig()
        self.default_sync_timeout_s = default_sync_timeout_s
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
            if self._queue.maxlen is not None and len(self._queue) >= self._queue.maxlen:
                raise SwipeInputError(409, "BUFFER_FULL", "Swipe input FIFO buffer is full")
            self._queue.append(norm)
            if event is not None:
                self._last_event = event
                if event.diff_score is not None:
                    self._last_diff_score = event.diff_score
                self._recent_events.appendleft({"source": source, **event.to_dict()})
            else:
                self._recent_events.appendleft(
                    {
                        "source": source,
                        "pane": "FAKE",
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
            direction = self._queue.popleft()
            data = self.byte_map[direction]
            self._last_dir = direction
            self._last_data = data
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
                },
                "region": self.capture.region,
                "split_x_rel": self.capture.split_x_rel,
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
<title>OOS-8 Swipe Input HUD (Tinder + Reels)</title>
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
    <h1>SWIPE_INPUT · TINDER (L/R) + INSTAGRAM REELS (U/D)</h1>
    <div class="sub">Split-screen screen-capture latch on port 8005 · Zero glue-code arithmetic</div>
  </div>
  <div id="status" class="sub">CONNECTING…</div>
</header>
<div class="grid">
  <section class="panel">
    <h2>LIVE CAPTURE PREVIEW (~500ms)</h2>
    <img id="frame" src="/preview/frame.png" alt="Split-screen capture preview">
  </section>
  <aside class="panel">
    <h2>MANUAL FALLBACK / DEMO PAD</h2>
    <div class="pad">
      <span></span><button onclick="sendSwipe('UP')">▲ UP<br><small>0xF8</small></button><span></span>
      <button onclick="sendSwipe('LEFT')">◀ LEFT<br><small>0xFF</small></button>
      <button onclick="sendSwipe('DOWN')">▼ DOWN<br><small>0x08</small></button>
      <button onclick="sendSwipe('RIGHT')">▶ RIGHT<br><small>0x01</small></button>
    </div>
    <h2>TELEMETRY</h2>
    <div class="stat"><span>Capture Active</span><b id="cap">—</b></div>
    <div class="stat"><span>Last Direction</span><b id="last">—</b></div>
    <div class="stat"><span>Visual Diff Score</span><b id="diff">—</b></div>
    <div class="stat"><span>Queue Length</span><b id="qlen">0</b></div>
    <h2 style="margin-top:12px">FIFO QUEUE</h2>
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


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="input_swipe",
        description="OOS-8 dual-pane Tinder + Instagram Reels screen-capture swipe input server",
    )
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--monitor", type=int, default=1, help="mss monitor index (default 1)")
    ap.add_argument("--bbox", default=None, help="Capture bounding box: left,top,width,height")
    ap.add_argument("--split-x", type=int, default=None, help="Divider x offset inside capture")
    ap.add_argument("--split-ratio", type=float, default=0.5, help="Divider ratio (default 0.5)")
    ap.add_argument("--min-drag-px", type=int, default=80, help="Minimum drag length in pixels")
    ap.add_argument("--axis-ratio", type=float, default=1.5, help="Primary/secondary axis ratio")
    ap.add_argument(
        "--require-visual-change",
        action="store_true",
        help="Require active pane frame to visually change after swipe",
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
        help="Direction bytes: grid8 (8x8, UP=0xF8 DOWN=0x08) or tile16 (GPU snake, UP=0xF0 DOWN=0x10)",
    )
    ap.add_argument("--sync-timeout", type=float, default=90.0, help="SYNC read timeout (seconds)")
    ap.add_argument(
        "--headless",
        "--no-capture",
        dest="headless",
        action="store_true",
        help="Disable global mouse listener and screen capture (headless/test mode)",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = CaptureConfig(
        monitor_index=args.monitor,
        bbox=_parse_bbox(args.bbox),
        split_x=args.split_x,
        split_ratio=args.split_ratio,
        min_drag_px=args.min_drag_px,
        axis_ratio=args.axis_ratio,
        require_visual_change=args.require_visual_change,
        visual_diff_threshold=args.visual_diff_threshold,
        after_snapshot_delay_s=max(0.0, args.after_delay_ms / 1000.0),
        headless=args.headless,
        encoding=args.encoding,
    )
    service = SwipeInputService(cfg, default_sync_timeout_s=args.sync_timeout)
    app = create_app(service)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
