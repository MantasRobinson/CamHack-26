"""Snake (programs/snake.asm) on the mock machine, plus the VRAM routing and its live adapter."""

from __future__ import annotations

import json

import httpx
import pytest
from conftest import Rig

from control_calendar import isa
from control_calendar.adapters.vram import LiveVram
from control_calendar.errors import CuError
from control_calendar.programs import load_words
from tools import snake_seed

RIGHT, LEFT, DOWN, UP = "0x01", "0xFF", "0x10", "0xF0"


def game(heading: str = RIGHT) -> Rig:
    rig = Rig()
    snake_seed.seed_mocks(rig.subs.vram, rig.subs.disk)
    rig.load(load_words("snake"))
    rig.subs.input.push(heading)
    return rig


def tile(rig: Rig, addr: int) -> str:
    return rig.subs.vram.read(isa.BYTES[addr])


def run_until(rig: Rig, done, max_steps: int = 400) -> None:
    for _ in range(max_steps):
        if done() or rig.m.state in ("halted", "paused"):
            return
        rig.step()
    raise AssertionError("did not get there")


def head_at(rig: Rig, addr: str) -> None:
    run_until(rig, lambda: rig.ram("0x08") == addr)
    assert rig.ram("0x08") == addr


def tail_at(rig: Rig, addr: str) -> None:
    run_until(rig, lambda: rig.ram("0x09") == addr)
    assert rig.ram("0x09") == addr


# ---- VRAM routing ---------------------------------------------------------------------------


def test_vram_is_mapped_at_0x30_to_0xff():
    assert all(isa.MEMORY_MAP[a] == ("vram", "rw") for a in isa.VRAM_ADDRS)
    assert len(isa.VRAM_ADDRS) == 16 * 13 and isa.VRAM_ADDRS[0] == "0x30"
    assert "0x24" not in isa.MEMORY_MAP and "0x2F" not in isa.MEMORY_MAP


def test_st_ld_ldp_stp_reach_vram(rig):
    rig.load([("0x10", "0x95"), ("0x11", "0x04"),   # R0 = 0x95, R1 = 0x04
              ("0x50", "0x01"),                     # STP R0,R1: M[0x95] <- 0x04
              ("0x42", "0x00"),                     # LDP R2,R0: R2 <- M[0x95]
              ("0x31", "0xA0"),                     # ST R1,0xA0: M[0xA0] <- 0x04
              ("0x23", "0xA0"),                     # LD R3,0xA0
              ("0xF0", "0x00")])
    rig.run_to_halt()
    assert rig.m.state == "halted"
    assert tile(rig, 0x95) == "0x04" and tile(rig, 0xA0) == "0x04"
    assert rig.reg("R2") == "0x04" and rig.reg("R3") == "0x04"


def test_unmapped_address_still_faults(rig):
    rig.load([("0x10", "0x2F"), ("0x41", "0x00")])  # LDI R0,0x2F; LDP R1,R0
    rig.step(2)
    assert rig.m.state == "paused" and rig.kinds("error")[-1]["code"] == "BAD_ADDRESS"


# ---- the game -------------------------------------------------------------------------------


def test_committed_snake_matches_source_and_fits_the_rom():
    from control_calendar.programs import PROGRAMS_DIR
    from tools.assemble import assemble

    words = assemble((PROGRAMS_DIR / "snake.asm").read_text(encoding="utf-8"))
    assert json.loads((PROGRAMS_DIR / "snake.json").read_text())["words"] == words
    assert len(words) <= 256     # memory_spotify's ROM: up to 256 instructions (ROM_SIZE)


def test_seed_matches_the_program():
    tiles = snake_seed.board_tiles()
    assert [tiles[a] for a in (0xA3, 0xA4, 0xA5)] == [0x01, 0x01, 0x02]   # tail, body, head
    words = load_words("snake")
    assert words[0] == ["0x11", "0xA5"] and words[2] == ["0x11", "0xA3"]   # LDI head / tail
    assert all(tiles[a] == 0x04 for a in range(0x30, 0x40))               # top wall
    assert all(tiles[a] == 0x04 for a in range(0xF0, 0x100))              # bottom wall (row 12)
    assert tiles[0x41] == tiles[0xEE] == 0x00                             # playfield corners
    assert tiles[snake_seed.FIRST_FOOD] == 0x03
    assert all(tiles[f] == 0x00 for f in snake_seed.FOOD_LIST)            # disk food on free tiles


def test_one_step_moves_head_and_tail():
    rig = game(RIGHT)
    head_at(rig, "0xA6")
    tail_at(rig, "0xA4")                                      # the tail followed
    assert [tile(rig, a) for a in (0xA3, 0xA4, 0xA5, 0xA6)] == ["0x00", "0x01", "0x01", "0x02"]
    alu_ops = [c[0] for c in rig.alu.calls]
    assert alu_ops.count("ADD") == 2 and alu_ops.count("CMP") == 1   # 3 Maps calls per step
    assert rig.reg("R0") == "0x00"                            # the zero register


def test_eating_grows_scores_and_places_the_next_food_from_disk():
    rig = game(RIGHT)
    run_until(rig, lambda: tile(rig, 0xC7) == "0x03")         # ate 0xA9; next food: disk sector 1
    assert rig.ram("0x08") == "0xA9" and rig.ram("0x0B") == "0x01" and rig.ram("0x0A") == "0x01"
    assert rig.subs.output.sent() == ["0x01"]                 # the score, on Strava
    head_at(rig, "0xAA")
    tail_at(rig, "0xA7")                                      # the tail waited one step
    assert [tile(rig, a) for a in range(0xA6, 0xAB)] == ["0x00", "0x01", "0x01", "0x01", "0x02"]


def test_food_under_the_snake_is_skipped_and_an_empty_list_wins():
    rig = Rig()
    snake_seed.seed_mocks(rig.subs.vram)
    for sector, value in (("0x01", "0xA7"), ("0x02", "0xC1"), ("0x03", "0x00")):  # 0xA7: body
        rig.subs.disk.write_sector(sector)
        rig.subs.disk.write_data(value)
    rig.load(load_words("snake"))
    rig.subs.input.push(RIGHT)
    run_until(rig, lambda: tile(rig, 0xC1) == "0x03")
    assert rig.ram("0x0A") == "0x02" and tile(rig, 0xA7) == RIGHT  # skipped: still body
    rig.subs.input.push(DOWN)                                 # 0xA9 down two rows, then left
    head_at(rig, "0xC9")
    rig.subs.input.push(LEFT)
    run_until(rig, lambda: False, max_steps=800)              # eat 0xC1; the list ends: won
    assert rig.m.state == "halted" and rig.ram("0x0B") == "0x02" and rig.ram("0x08") == "0xC1"
    assert rig.subs.output.sent() == ["0x01", "0x02"]


def test_turning_stores_the_heading_and_the_tail_follows_the_corner():
    rig = game(RIGHT)
    head_at(rig, "0xA6")
    rig.subs.input.push(DOWN)
    head_at(rig, "0xB6")
    assert tile(rig, 0xA6) == DOWN                            # the corner remembers the turn
    tail_at(rig, "0xB6")                                      # the tail went round it
    assert tile(rig, 0xA6) == "0x00" and tile(rig, 0xA5) == "0x00"
    assert rig.ram("0x08") == "0xD6" and tile(rig, 0xD6) == "0x02"


def test_hitting_a_wall_ends_the_game_with_the_head_on_it():
    rig = game(UP)                                            # 0xA5 up to row 1 (0x45); 0x35 is wall
    run_until(rig, lambda: False)
    assert rig.m.state == "halted" and rig.ram("0x08") == "0x35" and tile(rig, 0x35) == "0x02"
    assert rig.kinds("halt")


def test_reversing_into_the_neck_ends_the_game():
    rig = game(LEFT)                                          # 0xA4 is the snake's own body
    run_until(rig, lambda: False)
    assert rig.m.state == "halted" and rig.ram("0x08") == "0xA4"


# ---- live adapter -----------------------------------------------------------------------------


def fake_gpu(mode: str, calls: list):
    def handle(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        calls.append((req.method, req.url.path, body))
        if req.url.path == "/health":
            return httpx.Response(200, json={"status": "ok", "sync_mode": mode})
        if req.url.path == "/vram/read":
            if body["addr"] == "0x2F":
                return httpx.Response(400, json={"error": {"code": "BAD_ADDRESS", "message": "no"}})
            return httpx.Response(200, json={"data": "0x04", "error": None})
        return httpx.Response(200, json={"error": None, "gpu": {"status": "done"}})

    return handle


@pytest.mark.parametrize("mode,ops", [("SYNC", ["TILE", "FLIP"]), ("ASYNC", ["TILE"])])
def test_live_vram_write_flips_only_when_double_buffered(mode, ops):
    calls: list = []
    v = LiveVram("http://gpu.test")
    v._client = httpx.Client(base_url="http://gpu.test", transport=httpx.MockTransport(fake_gpu(mode, calls)))
    v.write("0x95", "0x02", "SYNC", 7)
    sent = [b for m, p, b in calls if p == "/gpu"]
    assert [b["op"] for b in sent] == ops
    assert sent[0]["args"] == ["0x95", "0x02"] and sent[0]["cycle_id"] == 7


def test_live_vram_read_and_errors():
    calls: list = []
    v = LiveVram("http://gpu.test")
    v._client = httpx.Client(base_url="http://gpu.test", transport=httpx.MockTransport(fake_gpu("SYNC", calls)))
    assert v.read("0x95", "ASYNC", 3) == "0x04"
    assert calls[-1][2]["sync_mode"] == "ASYNC" and calls[-1][2]["addr"] == "0x95"
    with pytest.raises(CuError):
        v.read("0x2F")
