"""Screen-capture and mouse-drag gesture detector for dual-pane Tinder + Reels input.

Pure gesture classification maps drag vectors in the left pane (Tinder) to LEFT/RIGHT
and drag vectors in the right pane (Instagram Reels) to UP/DOWN, then translates via
static lookup tables into OOS-8 direction delta bytes. Zero user-program arithmetic
is performed here.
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


@dataclass(slots=True)
class CaptureConfig:
    monitor_index: int = 1
    bbox: tuple[int, int, int, int] | None = None  # (left, top, width, height)
    split_x: int | None = None  # relative to capture left; None uses split_ratio
    split_ratio: float = 0.5
    min_drag_px: int = 80
    axis_ratio: float = 1.5
    require_visual_change: bool = False
    visual_diff_threshold: float = 5.0
    after_snapshot_delay_s: float = 0.25
    headless: bool = False
    encoding: str = "grid8"  # key of ENCODINGS


@dataclass(slots=True)
class DragEvent:
    start_x: int
    start_y: int
    end_x: int
    end_y: int
    pane: str  # "TINDER" | "REELS" | "OUTSIDE"
    direction: str | None
    byte: str | None
    accepted: bool
    reject_reason: str | None = None
    diff_score: float | None = None
    timestamp_ms: int = 0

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
    split_x_rel: int,
    min_drag_px: int = 80,
    axis_ratio: float = 1.5,
    byte_map: dict[str, str] | None = None,
) -> DragEvent:
    """Classify a mouse-drag vector within the dual-pane region."""
    now_ms = int(time.time() * 1000)
    in_bounds = (
        region_left <= start_x < region_left + region_width
        and region_top <= start_y < region_top + region_height
    )
    if not in_bounds:
        return DragEvent(
            start_x=start_x,
            start_y=start_y,
            end_x=end_x,
            end_y=end_y,
            pane="OUTSIDE",
            direction=None,
            byte=None,
            accepted=False,
            reject_reason="outside_region",
            timestamp_ms=now_ms,
        )

    rel_x = start_x - region_left
    dx = end_x - start_x
    dy = end_y - start_y
    abs_dx = abs(dx)
    abs_dy = abs(dy)

    if rel_x < split_x_rel:
        pane = "TINDER"
        if abs_dx < min_drag_px:
            reason = "below_threshold" if abs_dy < min_drag_px else "wrong_axis"
            return DragEvent(
                start_x=start_x,
                start_y=start_y,
                end_x=end_x,
                end_y=end_y,
                pane=pane,
                direction=None,
                byte=None,
                accepted=False,
                reject_reason=reason,
                timestamp_ms=now_ms,
            )
        if abs_dx <= abs_dy * axis_ratio:
            return DragEvent(
                start_x=start_x,
                start_y=start_y,
                end_x=end_x,
                end_y=end_y,
                pane=pane,
                direction=None,
                byte=None,
                accepted=False,
                reject_reason="wrong_axis",
                timestamp_ms=now_ms,
            )
        direction = "RIGHT" if dx > 0 else "LEFT"
        return DragEvent(
            start_x=start_x,
            start_y=start_y,
            end_x=end_x,
            end_y=end_y,
            pane=pane,
            direction=direction,
            byte=(byte_map or DIRECTION_TO_BYTE)[direction],
            accepted=True,
            timestamp_ms=now_ms,
        )

    pane = "REELS"
    if abs_dy < min_drag_px:
        reason = "below_threshold" if abs_dx < min_drag_px else "wrong_axis"
        return DragEvent(
            start_x=start_x,
            start_y=start_y,
            end_x=end_x,
            end_y=end_y,
            pane=pane,
            direction=None,
            byte=None,
            accepted=False,
            reject_reason=reason,
            timestamp_ms=now_ms,
        )
    if abs_dy <= abs_dx * axis_ratio:
        return DragEvent(
            start_x=start_x,
            start_y=start_y,
            end_x=end_x,
            end_y=end_y,
            pane=pane,
            direction=None,
            byte=None,
            accepted=False,
            reject_reason="wrong_axis",
            timestamp_ms=now_ms,
        )
    direction = "UP" if dy < 0 else "DOWN"
    return DragEvent(
        start_x=start_x,
        start_y=start_y,
        end_x=end_x,
        end_y=end_y,
        pane=pane,
        direction=direction,
        byte=(byte_map or DIRECTION_TO_BYTE)[direction],
        accepted=True,
        timestamp_ms=now_ms,
    )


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
    if config.bbox is not None:
        left, top, width, height = config.bbox
        return int(left), int(top), max(2, int(width)), max(2, int(height))
    if not config.headless:
        try:
            import mss

            with mss.mss() as sct:
                idx = config.monitor_index
                if idx < 0 or idx >= len(sct.monitors):
                    idx = 1 if len(sct.monitors) > 1 else 0
                mon = sct.monitors[idx]
                return int(mon["left"]), int(mon["top"]), int(mon["width"]), int(mon["height"])
        except Exception:  # noqa: BLE001
            pass
    return 0, 0, 1920, 1080


class SwipeCaptureManager:
    """Manages global mouse-drag listening, screen-capture diff verification, and HUD preview."""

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
        self._press_state: tuple[int, int, str, Image.Image | None] | None = None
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

    @property
    def split_x_rel(self) -> int:
        _left, _top, width, _height = self._region
        if self.config.split_x is not None:
            return max(1, min(width - 1, int(self.config.split_x)))
        ratio = max(0.05, min(0.95, float(self.config.split_ratio)))
        return max(1, min(width - 1, int(width * ratio)))

    def pane_bbox(self, pane: str) -> tuple[int, int, int, int]:
        left, top, width, height = self._region
        split = self.split_x_rel
        if pane == "TINDER":
            return left, top, split, height
        return left + split, top, max(1, width - split), height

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
            listener = mouse.Listener(on_click=self._handle_click)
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
            start_x,
            start_y,
            end_x,
            end_y,
            region_left=left,
            region_top=top,
            region_width=width,
            region_height=height,
            split_x_rel=self.split_x_rel,
            min_drag_px=self.config.min_drag_px,
            axis_ratio=self.config.axis_ratio,
            byte_map=self.byte_map,
        )
        if before_img is not None and after_img is not None:
            event.diff_score = compute_visual_diff(before_img, after_img)
        if event.accepted and self.config.require_visual_change:
            if event.diff_score is None:
                event.accepted = False
                event.direction = None
                event.byte = None
                event.reject_reason = "no_visual_snapshot"
            elif event.diff_score < self.config.visual_diff_threshold:
                event.accepted = False
                event.direction = None
                event.byte = None
                event.reject_reason = "no_visual_change"
        return event

    def _handle_click(self, x: int, y: int, button: Any, pressed: bool) -> None:
        if getattr(button, "name", str(button)) != "left":
            return
        ix, iy = int(x), int(y)
        left, top, width, height = self._region
        if pressed:
            if not (left <= ix < left + width and top <= iy < top + height):
                with self._lock:
                    self._press_state = None
                return
            pane = "TINDER" if (ix - left) < self.split_x_rel else "REELS"
            p_left, p_top, p_w, p_h = self.pane_bbox(pane)
            before_img = _grab_mss_region(p_left, p_top, p_w, p_h)
            with self._lock:
                self._press_state = (ix, iy, pane, before_img)
            return

        with self._lock:
            press_state = self._press_state
            self._press_state = None
        if press_state is None:
            return
        start_x, start_y, pane, before_img = press_state
        prelim = self.evaluate_drag(start_x, start_y, ix, iy)
        if not prelim.accepted and prelim.reject_reason in (
            "outside_region",
            "below_threshold",
            "wrong_axis",
        ):
            if self._on_reject is not None:
                self._on_reject(prelim)
            return

        # Offload post-release sleep + mss snapshot so the mouse hook returns immediately.
        worker = threading.Thread(
            target=self._finalize_live_drag,
            args=(start_x, start_y, ix, iy, pane, before_img),
            daemon=True,
        )
        worker.start()

    def _finalize_live_drag(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        pane: str,
        before_img: Image.Image | None,
    ) -> None:
        if self.config.after_snapshot_delay_s > 0:
            time.sleep(self.config.after_snapshot_delay_s)
        p_left, p_top, p_w, p_h = self.pane_bbox(pane)
        after_img = _grab_mss_region(p_left, p_top, p_w, p_h)
        event = self.evaluate_drag(
            start_x,
            start_y,
            end_x,
            end_y,
            before_img=before_img,
            after_img=after_img,
        )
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
        """Capture split-screen frame (or synthetic fallback) with HUD overlays as PNG bytes."""
        left, top, width, height = self._region
        frame: Image.Image | None = None
        if not self.config.headless:
            frame = _grab_mss_region(left, top, width, height)
        if frame is None:
            frame = Image.new("RGB", (960, 540), (14, 18, 24))
            draw_bg = ImageDraw.Draw(frame)
            draw_bg.rectangle([(12, 12), (470, 490)], fill=(26, 20, 30), outline=(66, 48, 72))
            draw_bg.rectangle([(490, 12), (948, 490)], fill=(18, 28, 34), outline=(44, 72, 84))
            src_w, src_h = width, height
        else:
            src_w, src_h = frame.size
            max_w = 960
            if src_w > max_w:
                new_h = max(1, int(src_h * (max_w / src_w)))
                frame = frame.resize((max_w, new_h), Image.Resampling.BILINEAR)

        dst_w, dst_h = frame.size
        scale_x = dst_w / max(1, src_w)
        scale_y = dst_h / max(1, src_h)
        split_px = int(self.split_x_rel * scale_x)

        draw = ImageDraw.Draw(frame)
        font = ImageFont.load_default()

        # Dual-pane divider (green/magenta)
        draw.line([(split_px, 0), (split_px, dst_h)], fill=(46, 224, 112), width=3)
        draw.line([(split_px + 3, 0), (split_px + 3, dst_h)], fill=(235, 64, 196), width=2)

        # Pane header badges
        draw.rectangle([(10, 10), (205, 34)], fill=(22, 18, 28), outline=(235, 64, 196))
        draw.text((18, 16), "TINDER (L/R)", fill=(255, 160, 232), font=font)

        rx = min(dst_w - 190, split_px + 14)
        draw.rectangle([(rx, 10), (rx + 180, 34)], fill=(16, 28, 24), outline=(46, 224, 112))
        draw.text((rx + 8, 16), "REELS (U/D)", fill=(134, 247, 174), font=font)

        # Last drag vector arrow
        if last_event is not None:
            sx = int((last_event.start_x - left) * scale_x)
            sy = int((last_event.start_y - top) * scale_y)
            ex = int((last_event.end_x - left) * scale_x)
            ey = int((last_event.end_y - top) * scale_y)
            color = (72, 235, 130) if last_event.accepted else (245, 166, 35)
            draw.line([(sx, sy), (ex, ey)], fill=color, width=4)
            draw.ellipse([(sx - 5, sy - 5), (sx + 5, sy + 5)], fill=color)
            angle = math.atan2(ey - sy, ex - sx)
            head_len = 14
            for offset in (2.6, -2.6):
                hx = int(ex + head_len * math.cos(angle + offset))
                hy = int(ey + head_len * math.sin(angle + offset))
                draw.line([(ex, ey), (hx, hy)], fill=color, width=4)

        # Bottom telemetry bar
        bar_y = max(40, dst_h - 32)
        draw.rectangle([(0, bar_y), (dst_w, dst_h)], fill=(11, 15, 20))
        diff_txt = f"{last_diff_score:.2f}" if last_diff_score is not None else "n/a"
        q_txt = ",".join(queue_items[:8]) if queue_items else "empty"
        if len(queue_items) > 8:
            q_txt += f",+{len(queue_items) - 8}"
        status_line = (
            f"LAST: {last_dir} ({self.byte_map.get(last_dir, '0x00')})  |  "
            f"DIFF: {diff_txt}  |  FIFO[{len(queue_items)}]: [{q_txt}]"
        )
        draw.text((12, bar_y + 10), status_line, fill=(220, 230, 240), font=font)

        buf = io.BytesIO()
        frame.save(buf, format="PNG")
        return buf.getvalue()
