"""Instagram Reels gesture detector: UP/DOWN from the Reels window (drags and the scroll wheel).

LEFT/RIGHT come from Discord buttons (discord_buttons.py). Directions are translated into
OOS-8 direction bytes through static lookup tables; no user-program arithmetic happens here.

The Reels window is a screen rectangle (--bbox, default the right half of the monitor):
- a left-button drag that is mostly vertical and at least min_drag_px long, or
- one scroll-wheel gesture (debounced: a trackpad flick sends many events).
"Next reel" (drag up, or wheel down: the feed moves up) is UP; "previous reel" is DOWN.
"""

from __future__ import annotations

import io
import math
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageStat

# Static direction <-> OOS-8 8x8 grid delta byte lookup tables.
DIRECTION_TO_BYTE: dict[str, str] = {
    "RIGHT": "0x01",
    "LEFT": "0xFF",
    "DOWN": "0x08",
    "UP": "0xF8",
}
BYTE_TO_DIRECTION: dict[str, str] = {v: k for k, v in DIRECTION_TO_BYTE.items()}
# Selectable direction-byte encodings (static tables). grid8 = 8x8 board (pos = y*8 + x);
# tile16 = the GPU tile-map Snake (programs/snake.asm: 16 x 8 tiles, one tile down = +0x10).
ENCODINGS: dict[str, dict[str, str]] = {
    "grid8": DIRECTION_TO_BYTE,
    "tile16": {"RIGHT": "0x01", "LEFT": "0xFF", "DOWN": "0x10", "UP": "0xF0"},
}
VALID_DIRECTIONS: tuple[str, ...] = ("UP", "DOWN", "LEFT", "RIGHT")
OPPOSITE: dict[str, str] = {"UP": "DOWN", "DOWN": "UP", "LEFT": "RIGHT", "RIGHT": "LEFT"}


@dataclass(slots=True)
class CaptureConfig:
    monitor_index: int = 1
    bbox: tuple[int, int, int, int] | None = None  # Reels window (left, top, width, height)
    min_drag_px: int = 80
    axis_ratio: float = 1.5
    scroll_debounce_s: float = 0.6
    require_visual_change: bool = False
    visual_diff_threshold: float = 5.0
    after_snapshot_delay_s: float = 0.25
    headless: bool = False
    encoding: str = "grid8"  # key of ENCODINGS (the CLI defaults to tile16)


@dataclass(slots=True)
class DragEvent:
    start_x: int
    start_y: int
    end_x: int
    end_y: int
    pane: str  # "REELS" | "OUTSIDE"
    direction: str | None
    byte: str | None
    accepted: bool
    reject_reason: str | None = None
    diff_score: float | None = None
    timestamp_ms: int = 0
    gesture: str = "drag"  # "drag" | "scroll"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def classify_drag(
    start_x: int,
    start_y: int,
    end_x: int,
    end_y: int,
    *,
    region_left: int,
    region_top: int,
    region_width: int,
    region_height: int,
    min_drag_px: int = 80,
    axis_ratio: float = 1.5,
    byte_map: dict[str, str] | None = None,
) -> DragEvent:
    """Classify a mouse drag that started in the Reels window: vertical only."""
    now_ms = int(time.time() * 1000)
    ev = DragEvent(start_x, start_y, end_x, end_y, "REELS", None, None, False, timestamp_ms=now_ms)
    if not (region_left <= start_x < region_left + region_width
            and region_top <= start_y < region_top + region_height):
        ev.pane, ev.reject_reason = "OUTSIDE", "outside_region"
        return ev
    dx, dy = end_x - start_x, end_y - start_y
    if abs(dy) < min_drag_px:
        ev.reject_reason = "below_threshold" if abs(dx) < min_drag_px else "wrong_axis"
        return ev
    if abs(dy) <= abs(dx) * axis_ratio:
        ev.reject_reason = "wrong_axis"
        return ev
    ev.direction = "UP" if dy < 0 else "DOWN"
    ev.byte = (byte_map or DIRECTION_TO_BYTE)[ev.direction]
    ev.accepted = True
    return ev


def compute_visual_diff(before: Image.Image, after: Image.Image) -> float:
    """Compute mean absolute RGB pixel difference (0..255) over normalized thumbnails."""
    thumb_size = (160, 90)
    a = before.convert("RGB").resize(thumb_size, Image.Resampling.BILINEAR)
    b = after.convert("RGB").resize(thumb_size, Image.Resampling.BILINEAR)
    diff = ImageChops.difference(a, b)
    means = ImageStat.Stat(diff).mean
    return round(sum(means) / len(means), 3)


def _grab_mss_region(left: int, top: int, width: int, height: int) -> Image.Image | None:
    try:
        import mss

        with mss.mss() as sct:
            raw = sct.grab({"left": left, "top": top, "width": width, "height": height})
            return Image.frombytes("RGB", raw.size, raw.rgb)
    except Exception:  # noqa: BLE001 - capture may be unavailable in headless sessions
        return None


def _resolve_region(config: CaptureConfig) -> tuple[int, int, int, int]:
    """The Reels window: --bbox, else the right half of the monitor."""
    if config.bbox is not None:
        left, top, width, height = config.bbox
        return int(left), int(top), max(2, int(width)), max(2, int(height))
    left, top, width, height = 0, 0, 1920, 1080
    if not config.headless:
        try:
            import mss

            with mss.mss() as sct:
                idx = config.monitor_index
                if idx < 0 or idx >= len(sct.monitors):
                    idx = 1 if len(sct.monitors) > 1 else 0
                mon = sct.monitors[idx]
                left, top = int(mon["left"]), int(mon["top"])
                width, height = int(mon["width"]), int(mon["height"])
        except Exception:  # noqa: BLE001
            pass
    half = width // 2
    return left + half, top, width - half, height


class SwipeCaptureManager:
    """Global mouse listener (drags + wheel) over the Reels window, with optional visual check."""

    def __init__(
        self,
        config: CaptureConfig,
        on_swipe: Callable[[str, DragEvent], None] | None = None,
        on_reject: Callable[[DragEvent], None] | None = None,
    ) -> None:
        self.config = config
        self._on_swipe = on_swipe
        self._on_reject = on_reject
        self._lock = threading.Lock()
        self._listener: Any = None
        self._capture_active = False
        self._capture_error: str | None = None
        self._press_state: tuple[int, int, Image.Image | None] | None = None
        self._last_scroll = 0.0
        self._region = _resolve_region(config)

    @property
    def byte_map(self) -> dict[str, str]:
        return ENCODINGS[self.config.encoding]

    @property
    def capture_active(self) -> bool:
        with self._lock:
            return self._capture_active

    @property
    def capture_error(self) -> str | None:
        with self._lock:
            return self._capture_error

    @property
    def region(self) -> tuple[int, int, int, int]:
        return self._region

    def _inside(self, x: int, y: int) -> bool:
        left, top, width, height = self._region
        return left <= x < left + width and top <= y < top + height

    def start(self) -> bool:
        if self.config.headless:
            with self._lock:
                self._capture_active = False
                self._capture_error = None
            return False
        with self._lock:
            if self._listener is not None:
                return self._capture_active
        try:
            from pynput import mouse

            self._region = _resolve_region(self.config)
            listener = mouse.Listener(on_click=self._handle_click, on_scroll=self._handle_scroll)
            listener.start()
            with self._lock:
                self._listener = listener
                self._capture_active = True
                self._capture_error = None
            return True
        except Exception as exc:  # noqa: BLE001 - headless CI may lack GUI backend
            with self._lock:
                self._listener = None
                self._capture_active = False
                self._capture_error = str(exc)
            return False

    def stop(self) -> None:
        with self._lock:
            listener = self._listener
            self._listener = None
            self._capture_active = False
        if listener is not None:
            try:
                listener.stop()
            except Exception:  # noqa: BLE001
                pass

    def evaluate_drag(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        *,
        before_img: Image.Image | None = None,
        after_img: Image.Image | None = None,
    ) -> DragEvent:
        """Synchronously classify a drag and apply optional visual-change verification."""
        left, top, width, height = self._region
        event = classify_drag(
            start_x, start_y, end_x, end_y,
            region_left=left, region_top=top, region_width=width, region_height=height,
            min_drag_px=self.config.min_drag_px, axis_ratio=self.config.axis_ratio,
            byte_map=self.byte_map,
        )
        if before_img is not None and after_img is not None:
            event.diff_score = compute_visual_diff(before_img, after_img)
        if event.accepted and self.config.require_visual_change:
            if event.diff_score is None:
                event.accepted, event.direction, event.byte = False, None, None
                event.reject_reason = "no_visual_snapshot"
            elif event.diff_score < self.config.visual_diff_threshold:
                event.accepted, event.direction, event.byte = False, None, None
                event.reject_reason = "no_visual_change"
        return event

    def evaluate_scroll(self, x: int, y: int, dy: float, now: float | None = None) -> DragEvent | None:
        """One wheel gesture in the Reels window -> UP/DOWN; None while debouncing or outside."""
        now = time.monotonic() if now is None else now
        if dy == 0 or not self._inside(x, y):
            return None
        with self._lock:
            if now - self._last_scroll < self.config.scroll_debounce_s:
                self._last_scroll = now   # a continuing flick keeps extending the quiet period
                return None
            self._last_scroll = now
        direction = "UP" if dy < 0 else "DOWN"   # wheel down = next reel = the feed moves up
        return DragEvent(x, y, x, y, "REELS", direction, self.byte_map[direction], True,
                         timestamp_ms=int(time.time() * 1000), gesture="scroll")

    def _handle_scroll(self, x: int, y: int, _dx: Any, dy: Any) -> None:
        event = self.evaluate_scroll(int(x), int(y), float(dy))
        if event is not None and self._on_swipe is not None:
            self._on_swipe(event.direction, event)

    def _handle_click(self, x: int, y: int, button: Any, pressed: bool) -> None:
        if getattr(button, "name", str(button)) != "left":
            return
        ix, iy = int(x), int(y)
        if pressed:
            if not self._inside(ix, iy):
                with self._lock:
                    self._press_state = None
                return
            before_img = _grab_mss_region(*self._region) if self.config.require_visual_change else None
            with self._lock:
                self._press_state = (ix, iy, before_img)
            return

        with self._lock:
            press_state = self._press_state
            self._press_state = None
        if press_state is None:
            return
        start_x, start_y, before_img = press_state
        prelim = self.evaluate_drag(start_x, start_y, ix, iy)
        if not prelim.accepted:
            if self._on_reject is not None:
                self._on_reject(prelim)
            return
        if not self.config.require_visual_change:
            if self._on_swipe is not None:
                self._on_swipe(prelim.direction, prelim)
            return
        # Offload post-release sleep + mss snapshot so the mouse hook returns immediately.
        threading.Thread(target=self._finalize_live_drag, daemon=True,
                         args=(start_x, start_y, ix, iy, before_img)).start()

    def _finalize_live_drag(
        self, start_x: int, start_y: int, end_x: int, end_y: int, before_img: Image.Image | None
    ) -> None:
        if self.config.after_snapshot_delay_s > 0:
            time.sleep(self.config.after_snapshot_delay_s)
        after_img = _grab_mss_region(*self._region)
        event = self.evaluate_drag(start_x, start_y, end_x, end_y,
                                   before_img=before_img, after_img=after_img)
        if event.accepted and event.direction is not None:
            if self._on_swipe is not None:
                self._on_swipe(event.direction, event)
        elif self._on_reject is not None:
            self._on_reject(event)

    def render_preview_png(
        self,
        queue_items: list[str],
        last_dir: str,
        last_event: DragEvent | None,
        last_diff_score: float | None,
    ) -> bytes:
        """Capture the Reels window (or a synthetic fallback) with HUD overlays as PNG bytes."""
        left, top, width, height = self._region
        frame: Image.Image | None = None
        if not self.config.headless:
            frame = _grab_mss_region(left, top, width, height)
        if frame is None:
            frame = Image.new("RGB", (540, 540), (14, 18, 24))
            ImageDraw.Draw(frame).rectangle([(12, 12), (528, 490)], fill=(18, 28, 34),
                                            outline=(44, 72, 84))
            src_w, src_h = width, height
        else:
            src_w, src_h = frame.size
            max_w = 720
            if src_w > max_w:
                frame = frame.resize((max_w, max(1, int(src_h * (max_w / src_w)))),
                                     Image.Resampling.BILINEAR)

        dst_w, dst_h = frame.size
        scale_x = dst_w / max(1, src_w)
        scale_y = dst_h / max(1, src_h)
        draw = ImageDraw.Draw(frame)
        font = ImageFont.load_default()
        draw.rectangle([(10, 10), (250, 34)], fill=(16, 28, 24), outline=(46, 224, 112))
        draw.text((18, 16), "REELS (U/D)  +  DISCORD (L/R)", fill=(134, 247, 174), font=font)

        # Last drag vector arrow
        if last_event is not None and last_event.gesture == "drag":
            sx = int((last_event.start_x - left) * scale_x)
            sy = int((last_event.start_y - top) * scale_y)
            ex = int((last_event.end_x - left) * scale_x)
            ey = int((last_event.end_y - top) * scale_y)
            color = (72, 235, 130) if last_event.accepted else (245, 166, 35)
            draw.line([(sx, sy), (ex, ey)], fill=color, width=4)
            draw.ellipse([(sx - 5, sy - 5), (sx + 5, sy + 5)], fill=color)
            angle = math.atan2(ey - sy, ex - sx)
            for offset in (2.6, -2.6):
                hx = int(ex + 14 * math.cos(angle + offset))
                hy = int(ey + 14 * math.sin(angle + offset))
                draw.line([(ex, ey), (hx, hy)], fill=color, width=4)

        # Bottom telemetry bar
        bar_y = max(40, dst_h - 32)
        draw.rectangle([(0, bar_y), (dst_w, dst_h)], fill=(11, 15, 20))
        diff_txt = f"{last_diff_score:.2f}" if last_diff_score is not None else "n/a"
        q_txt = ",".join(queue_items) if queue_items else "empty"
        status_line = (f"HEADING: {last_dir} ({self.byte_map.get(last_dir, '0x01')})  |  "
                       f"DIFF: {diff_txt}  |  QUEUED: [{q_txt}]")
        draw.text((12, bar_y + 10), status_line, fill=(220, 230, 240), font=font)

        buf = io.BytesIO()
        frame.save(buf, format="PNG")
        return buf.getvalue()
