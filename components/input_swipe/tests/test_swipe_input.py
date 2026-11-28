"""Unit and integration tests for dual-pane Tinder + Reels swipe input and Snake ISA v1."""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[3]
CU_DIR = REPO_ROOT / "components" / "control_calendar"
CU_SRC = CU_DIR / "src"
CU_TESTS = CU_DIR / "tests"
for _p in (str(REPO_ROOT), str(CU_DIR), str(CU_SRC), str(CU_TESTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from components.input_swipe.capture import (  # noqa: E402
    CaptureConfig,
    SwipeCaptureManager,
    classify_drag,
)
from components.input_swipe.server import SwipeInputService, create_app  # noqa: E402
from conftest import Rig  # noqa: E402
from control_calendar.programs import PROGRAMS_DIR, list_programs, load_words  # noqa: E402
from tools.assemble import assemble  # noqa: E402


class _SwipeServiceInputAdapter:
    """Thin control_calendar input adapter backed by SwipeInputService."""

    kind = "live"

    def __init__(self, svc: SwipeInputService) -> None:
        self._svc = svc

    def health(self) -> str:
        return "live"

    def ready(self) -> bool:
        return bool(self._svc.latch()["ready"])

    def read(self, sync_mode: str = "SYNC") -> str:
        status, body = self._svc.read_latch(sync_mode=sync_mode, timeout_s=1.0)
        assert status == 200, f"unexpected latch read status {status}: {body}"
        return body["data"]


# ---- 1 & 2 & 3. Gesture classification + thresholds + visual diff ----------------------------


def test_left_pane_tinder_horizontal_drags_and_vertical_ignore():
    kw = {
        "region_left": 0,
        "region_top": 0,
        "region_width": 1000,
        "region_height": 800,
        "split_x_rel": 500,
        "min_drag_px": 80,
        "axis_ratio": 1.5,
    }
    right = classify_drag(200, 400, 340, 410, **kw)
    assert right.accepted is True
    assert right.pane == "TINDER"
    assert right.direction == "RIGHT"
    assert right.byte == "0x01"

    left = classify_drag(340, 400, 180, 390, **kw)
    assert left.accepted is True
    assert left.pane == "TINDER"
    assert left.direction == "LEFT"
    assert left.byte == "0xFF"

    # Vertical drag in Tinder pane must be ignored
    vert = classify_drag(250, 200, 255, 420, **kw)
    assert vert.accepted is False
    assert vert.pane == "TINDER"
    assert vert.direction is None
    assert vert.reject_reason == "wrong_axis"


def test_right_pane_reels_vertical_drags_and_horizontal_ignore():
    kw = {
        "region_left": 0,
        "region_top": 0,
        "region_width": 1000,
        "region_height": 800,
        "split_x_rel": 500,
        "min_drag_px": 80,
        "axis_ratio": 1.5,
    }
    up = classify_drag(750, 500, 760, 350, **kw)
    assert up.accepted is True
    assert up.pane == "REELS"
    assert up.direction == "UP"
    assert up.byte == "0xF8"

    down = classify_drag(750, 300, 740, 480, **kw)
    assert down.accepted is True
    assert down.pane == "REELS"
    assert down.direction == "DOWN"
    assert down.byte == "0x08"

    # Horizontal drag in Reels pane must be ignored
    horiz = classify_drag(650, 400, 850, 405, **kw)
    assert horiz.accepted is False
    assert horiz.pane == "REELS"
    assert horiz.direction is None
    assert horiz.reject_reason == "wrong_axis"


def test_accidental_small_clicks_diagonals_and_visual_diff():
    cfg = CaptureConfig(
        bbox=(0, 0, 1000, 800),
        split_x=500,
        min_drag_px=80,
        axis_ratio=1.5,
        require_visual_change=False,
        headless=True,
    )
    mgr = SwipeCaptureManager(cfg)

    # Small click/jitter in both panes
    assert mgr.evaluate_drag(200, 200, 225, 210).reject_reason == "below_threshold"
    assert mgr.evaluate_drag(700, 200, 710, 250).reject_reason == "below_threshold"

    # Diagonal drag failing 1.5x axis ratio
    diag = mgr.evaluate_drag(200, 200, 300, 290)
    assert diag.accepted is False
    assert diag.reject_reason == "wrong_axis"

    # Visual diff verification when require_visual_change=True
    strict_cfg = CaptureConfig(
        bbox=(0, 0, 1000, 800),
        split_x=500,
        min_drag_px=80,
        axis_ratio=1.5,
        require_visual_change=True,
        visual_diff_threshold=5.0,
        headless=True,
    )
    strict_mgr = SwipeCaptureManager(strict_cfg)
    same_a = Image.new("RGB", (200, 200), (30, 30, 30))
    same_b = Image.new("RGB", (200, 200), (30, 30, 30))
    rejected = strict_mgr.evaluate_drag(200, 400, 340, 400, before_img=same_a, after_img=same_b)
    assert rejected.accepted is False
    assert rejected.reject_reason == "no_visual_change"
    assert rejected.diff_score == 0.0

    changed = Image.new("RGB", (200, 200), (220, 40, 120))
    accepted = strict_mgr.evaluate_drag(200, 400, 340, 400, before_img=same_a, after_img=changed)
    assert accepted.accepted is True
    assert accepted.direction == "RIGHT"
    assert accepted.byte == "0x01"
    assert accepted.diff_score is not None and accepted.diff_score > 5.0


# ---- 4. HTTP server contract (SYNC / ASYNC / HUD / CORS) -------------------------------------


def _make_client(*, sync_timeout_s: float = 0.5) -> tuple[SwipeInputService, TestClient]:
    svc = SwipeInputService(
        CaptureConfig(headless=True),
        default_sync_timeout_s=sync_timeout_s,
    )
    return svc, TestClient(create_app(svc))


def test_http_health_latch_sync_and_async():
    _svc, client = _make_client(sync_timeout_s=0.3)
    with client:
        h = client.get("/health").json()
        assert h["ok"] is True
        assert h["component"] == "SWIPE_INPUT"
        assert h["queue_len"] == 0
        assert h["capture_active"] is False

        # Empty latch peek
        l0 = client.get("/latch").json()
        assert l0["ready"] is False

        # Invalid fake swipe
        assert client.post("/fake/swipe", json={"direction": "DIAGONAL"}).status_code == 422

        # Enqueue two swipes
        r1 = client.post("/fake/swipe", json={"direction": "LEFT"}).json()
        r2 = client.post("/fake/swipe", json={"direction": "UP"}).json()
        assert r1["data"] == "0xFF" and r2["data"] == "0xF8"

        # GET /latch is non-destructive
        peek1 = client.get("/latch").json()
        peek2 = client.get("/latch").json()
        assert peek1["ready"] is True and peek1["data"] == "0xFF"
        assert peek2["ready"] is True and peek2["data"] == "0xFF"
        assert peek2["queue_len"] == 2

        # SYNC pop (accepts canonical bus frame from LiveInput)
        pop1 = client.post(
            "/latch/read",
            json={"dst": "SWIPE_INPUT", "op": "READ", "addr": "0x20", "sync_mode": "SYNC"},
        ).json()
        assert pop1["data"] == "0xFF"
        assert pop1["direction"] == "LEFT"
        assert pop1["stale"] is False

        # ASYNC pop consumes second item, then repeats last latched byte with stale=True
        pop2 = client.post("/latch/read", json={"sync_mode": "ASYNC"}).json()
        assert pop2["data"] == "0xF8"
        assert pop2["direction"] == "UP"
        assert pop2["stale"] is False

        stale = client.post("/latch/read", json={"sync_mode": "ASYNC"}).json()
        assert stale["data"] == "0xF8"
        assert stale["direction"] == "UP"
        assert stale["stale"] is True
        assert stale["ready"] is False

        # SYNC timeout when FIFO stays empty
        timed_out = client.post("/latch/read", json={"sync_mode": "SYNC", "timeout_s": 0.1})
        assert timed_out.status_code == 504
        assert timed_out.json()["error"]["code"] == "INPUT_TIMEOUT"

        # Preview HUD & PNG snapshot
        hud = client.get("/preview")
        assert hud.status_code == 200 and "TINDER (L/R)" in hud.text
        png = client.get("/preview/frame.png")
        assert png.status_code == 200 and png.content.startswith(b"\x89PNG")

        # CORS header check for http://localhost:8000
        cors = client.get("/health", headers={"Origin": "http://localhost:8000"})
        assert cors.headers.get("access-control-allow-origin") == "http://localhost:8000"


def test_sync_read_blocks_until_swipe_arrives():
    svc, client = _make_client(sync_timeout_s=3.0)
    with client:
        def _push_later() -> None:
            time.sleep(0.12)
            svc.enqueue_swipe("DOWN", source="test")

        t = threading.Thread(target=_push_later, daemon=True)
        t.start()
        resp = client.post("/latch/read", json={"sync_mode": "SYNC", "timeout_s": 2.0})
        t.join(timeout=2.0)
        assert resp.status_code == 200
        body = resp.json()
        assert body["data"] == "0x08"
        assert body["direction"] == "DOWN"
        assert body["stale"] is False


# ---- 5. Snake ISA v1 assembly + control_calendar execution -----------------------------------


def test_snake_asm_assembles_and_runs_multi_move_sequence():
    asm_path = PROGRAMS_DIR / "snake_swipe.asm"
    json_path = PROGRAMS_DIR / "snake_swipe.json"
    words = assemble(asm_path.read_text(encoding="utf-8"))

    assert len(words) <= 24
    assert "snake_swipe" in list_programs()
    assert load_words("snake_swipe") == words
    doc = json.loads(json_path.read_text(encoding="utf-8"))
    assert doc == {"name": "snake_swipe", "source": "snake_swipe.asm", "words": words}

    svc = SwipeInputService(CaptureConfig(headless=True))
    rig = Rig()
    rig.subs.input = _SwipeServiceInputAdapter(svc)
    rig.m.control("load", "snake_swipe")

    for d in ("RIGHT", "DOWN", "LEFT", "UP"):
        svc.enqueue_swipe(d, source="test")

    # Initial emit: LDI x3, JMP, ST, OUT (6 instrs) -> outputs ["0x1B"]
    # Each move loop: JMP, IN, ST, ADD, CMP, JN(taken), ST, OUT (8 instrs)
    # 4 moves * 8 + 6 = 38 instructions
    rig.step(38)
    st = rig.m.get_state()
    assert st["outputs"] == ["0x1B", "0x1C", "0x24", "0x23", "0x1B"]
    assert st["ram"][0x08] == "0x1B"
    assert st["ram"][0x09] == "0xF8"


def test_snake_8x8_toroidal_wrap_via_maps_alu():
    svc = SwipeInputService(CaptureConfig(headless=True))
    rig = Rig()
    rig.subs.input = _SwipeServiceInputAdapter(svc)
    rig.m.control("load", "snake_swipe")

    # 4x UP from (3,3)=0x1B -> 0x13, 0x0B, 0x03, then wrap to 0x3B (7,3); then DOWN -> 0x03
    for d in ("UP", "UP", "UP", "UP", "DOWN"):
        svc.enqueue_swipe(d, source="test")

    # Run until all 5 swipes are consumed and the 6th OUT has occurred
    for _ in range(100):
        rig.step(1)
        if len(rig.m.get_state()["outputs"]) == 6 and not svc.latch()["ready"]:
            break

    st = rig.m.get_state()
    assert st["outputs"] == ["0x1B", "0x13", "0x0B", "0x03", "0x3B", "0x03"]
    assert all(0x00 <= int(b, 16) <= 0x3F for b in st["outputs"])


# ---- 6. tile16 encoding drives the teammates' GPU tile-map Snake (programs/snake.asm) --------


def test_tile16_swipe_bytes_steer_the_gpu_snake():
    from tools import snake_seed

    svc = SwipeInputService(CaptureConfig(headless=True, encoding="tile16"))
    for d, b in (("RIGHT", "0x01"), ("LEFT", "0xFF"), ("DOWN", "0x10"), ("UP", "0xF0")):
        assert svc.enqueue_swipe(d)["data"] == b
        assert svc.read_latch("ASYNC")[1]["data"] == b

    mgr = SwipeCaptureManager(CaptureConfig(bbox=(0, 0, 1000, 800), split_x=500,
                                            encoding="tile16", headless=True))
    assert mgr.evaluate_drag(750, 500, 760, 350).byte == "0xF0"   # Reels drag up
    assert mgr.evaluate_drag(200, 400, 340, 400).byte == "0x01"   # Tinder drag right

    rig = Rig()
    snake_seed.seed_mocks(rig.subs.vram, rig.subs.disk)
    rig.load(load_words("snake"))
    rig.subs.input = _SwipeServiceInputAdapter(svc)
    svc.enqueue_swipe("RIGHT")
    svc.enqueue_swipe("DOWN")
    for _ in range(400):
        if rig.ram("0x08") == "0xB6":
            break
        rig.step()
    assert rig.ram("0x08") == "0xB6"   # right to 0xA6, then down one tile to 0xB6
