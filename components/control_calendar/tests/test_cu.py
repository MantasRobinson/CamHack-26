from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from conftest import Rig
from control_calendar import isa
from control_calendar.calendar_rom import FakeCalendar, cell_window
from control_calendar.microcode import build_cells
from control_calendar.programs import PROGRAMS_DIR, load_words
from control_calendar.setup import setup_calendars
from tools.assemble import assemble

# ---- tables, assembler, setup --------------------------------------------------------------


def test_tables():
    assert len(isa.BYTES) == 256 and isa.BYTES[0x9C] == "0x9C"
    assert isa.canonical("0x0a") == "0x0A" and isa.canonical("0x100") is None
    assert isa.SPLIT_BYTE0["0x6A"] == ("0x6", "A")
    for byte, flags in isa.FLAGS_DECODE.items():
        assert isa.FLAGS_ENCODE[flags] == byte
    assert isa.FLAGS_DECODE["0x0A"] == (False, True, False, True)  # bit1 N, bit3 IRQ
    assert len(isa.ROW_SLOT) == 16 and isa.ROW_SLOT["0xF"] == ("15:30", "16:00")


@pytest.mark.parametrize("name", ["fib", "fib_short"])
def test_committed_programs_match_source(name):
    words = assemble((PROGRAMS_DIR / f"{name}.asm").read_text(encoding="utf-8"))
    assert load_words(name) == words
    assert json.loads((PROGRAMS_DIR / f"{name}.json").read_text())["words"] == words


def test_setup_is_idempotent_and_grid_shape():
    cal = FakeCalendar()
    ids = setup_calendars(cal, log=lambda *_: None)
    before = cal.list_events(ids["rom"], "2001-01-01T00:00:00Z", "2001-01-08T00:00:00Z")
    assert len(before) == 64
    cal.calls.clear()
    ids2 = setup_calendars(cal, log=lambda *_: None)
    assert ids2 == ids and "insert" not in cal.calls and "patch" not in cal.calls
    cells = {(c.opcode, c.col): c for c in build_cells()}
    for op in isa.OPCODES:
        programs = {cells[(op, col)].micro for col in range(4)}
        assert len(programs) == (2 if op in ("0xA", "0xB") else 1), op
    assert cells[("0xA", 1)].micro == ("PC_LOAD ADDR",)  # JZ, Z=1 column
    assert cells[("0xB", 2)].micro == ("PC_LOAD ADDR",)  # JN, N=1 column
    assert cells[("0xA", 2)].micro == ("PC_INC",)


# ---- every opcode --------------------------------------------------------------------------


def test_nop(rig):
    rig.load([("0x00", "0x00")])
    rig.step()
    assert rig.m.get_state()["pc"] == "0x01"


def test_ldi_ld_st(rig):
    rig.load([("0x12", "0x2A"), ("0x32", "0x09"), ("0x23", "0x09")])
    rig.step(3)
    assert rig.reg("R2") == "0x2A" and rig.ram("0x09") == "0x2A" and rig.reg("R3") == "0x2A"


def test_ldp_stp(rig):
    # R1 <- 0x10; R2 <- 0x77; STP R1,R2 (M[0x10] <- 0x77); LDP R0,R1 (R0 <- M[0x10])
    rig.load([("0x11", "0x10"), ("0x12", "0x77"), ("0x51", "0x02"), ("0x40", "0x01")])
    rig.step(4)
    assert rig.ram("0x10") == "0x77" and rig.reg("R0") == "0x77"


def test_add_carry_and_zero(rig):
    rig.load([("0x10", "0xC8"), ("0x11", "0x38"), ("0x60", "0x01")])
    rig.step(3)
    st = rig.m.get_state()
    assert st["regs"]["R0"] == "0x00" and st["flags"] == {"Z": True, "N": False, "C": True,
                                                          "IRQ": False}  # fmt: skip
    assert st["acc"] == "0x00"


def test_sub_borrow_is_n_not_c(rig):
    rig.load([("0x10", "0x03"), ("0x11", "0x05"), ("0x70", "0x01")])
    rig.step(3)
    st = rig.m.get_state()
    assert st["regs"]["R0"] == "0xFE"
    assert st["flags"] == {"Z": False, "N": True, "C": False, "IRQ": False}


def test_cmp_leaves_register(rig):
    rig.load([("0x10", "0x05"), ("0x11", "0x05"), ("0x80", "0x01")])
    rig.step(3)
    st = rig.m.get_state()
    assert st["regs"]["R0"] == "0x05" and st["flags"]["Z"] is True


def test_jmp(rig):
    rig.load([("0x90", "0x07")])
    rig.step()
    assert rig.m.get_state()["pc"] == "0x07"


@pytest.mark.parametrize(
    "a,b,jump,taken,day",
    [
        ("0x02", "0x02", "0xA0", True, "2001-01-02"),  # JZ, Z1N0 -> taken
        ("0x03", "0x02", "0xA0", False, "2001-01-01"),  # JZ, Z0N0 -> fall through
        ("0x01", "0x02", "0xA0", False, "2001-01-03"),  # JZ, Z0N1 -> fall through
        ("0x01", "0x02", "0xB0", True, "2001-01-03"),  # JN, Z0N1 -> taken
        ("0x03", "0x02", "0xB0", False, "2001-01-01"),  # JN, Z0N0 -> fall through
        ("0x02", "0x02", "0xB0", False, "2001-01-02"),  # JN, Z1N0 -> fall through
    ],
)
def test_conditional_jumps_read_the_flag_column(rig, a, b, jump, taken, day):
    rig.load([("0x10", a), ("0x11", b), ("0x80", "0x01"), (jump, "0x09")])
    rig.step(4)
    decode = rig.kinds("decode")[-1]
    assert decode["column"]["day"] == day
    assert rig.m.get_state()["pc"] == ("0x09" if taken else "0x04")


def test_jz_jn_with_both_flags_set_column(rig):
    # Z1N1 never comes from the ALU, but the column exists: write FLAGS = 0x03 by hand.
    rig.load([("0x10", "0x03"), ("0x30", "0x06"), ("0xA0", "0x09")])
    rig.step(3)
    assert rig.kinds("decode")[-1]["column"] == {"day": "2001-01-04", "Z": True, "N": True}
    assert rig.m.get_state()["pc"] == "0x09"


def test_in_clears_irq_and_irq_mirrors_latch(rig):
    rig.subs.input.push("0x2A")
    # ADD writes FLAGS while a byte waits (IRQ=1), then IN reads it (IRQ=0).
    rig.load([("0x60", "0x00"), ("0xC1", "0x00")])
    rig.step()
    assert rig.m.get_state()["flags"]["IRQ"] is True
    rig.step()
    st = rig.m.get_state()
    assert st["regs"]["R1"] == "0x2A" and st["flags"]["IRQ"] is False


def test_out_and_mmio_output(rig):
    rig.load([("0x10", "0x42"), ("0xD0", "0x00"), ("0x30", "0x21")])
    rig.step(3)
    assert rig.m.get_state()["outputs"] == ["0x42", "0x42"]


def test_dsk_modes_and_sector_register(rig):
    rig.load(
        [
            ("0x10", "0x05"),
            ("0x30", "0x22"),  # sector <- 5
            ("0x11", "0x99"),
            ("0xE1", "0x01"),  # disk data <- R1
            ("0xE2", "0x00"),  # R2 <- disk data
            ("0x23", "0x22"),  # R3 <- sector register
            ("0xE2", "0x02"),  # bad mode
        ]
    )
    rig.step(6)
    assert rig.reg("R2") == "0x99" and rig.reg("R3") == "0x05"
    skipped = [d for d in rig.kinds("micro") if d["status"] == "skipped"]
    assert len(skipped) == 4
    rig.step()
    assert rig.kinds("error")[-1]["code"] == "BAD_MODE" and rig.m.state == "paused"


def test_hlt_stops_the_clock(rig):
    rig.load([("0xF0", "0x00")])
    rig.step()
    assert rig.m.state == "halted" and rig.kinds("halt")
    assert rig.m.tick({"cycle": 9})["reason"] == "halted"
    assert rig.m.control("step")["halted"] is True


def test_bad_register_and_bad_address(rig):
    rig.load([("0x64", "0x00")])
    rig.step()
    assert rig.kinds("error")[-1]["code"] == "BAD_REGISTER"
    rig.load([("0x20", "0x2F")])     # LD R0,0x2F: unmapped
    rig.m.state = "idle"
    rig.step()
    assert rig.kinds("error")[-1]["code"] == "BAD_ADDRESS"


def test_decode_reads_calendar_not_yaml(rig):
    """Editing a cell in Calendar changes what the instruction does."""
    rig.load([("0x00", "0x05")])
    _d, _s, tmin, tmax = cell_window("0x0", 0)
    ev = rig.cal.list_events(rig.ids["rom"], tmin, tmax)[0]
    rig.cal.edit_description(rig.ids["rom"], ev["id"], "# rewired by hand<br>PC_LOAD ADDR")
    rig.step()
    assert rig.m.get_state()["pc"] == "0x05"


def test_unparseable_or_missing_cell_is_decode_failed(rig):
    rig.load([("0x00", "0x00"), ("0x00", "0x00")])
    _d, _s, tmin, tmax = cell_window("0x0", 0)
    ev = rig.cal.list_events(rig.ids["rom"], tmin, tmax)[0]
    rig.cal.edit_description(rig.ids["rom"], ev["id"], "ADD EVERYTHING")
    rig.step()
    assert rig.kinds("error")[-1]["code"] == "DECODE_FAILED"
    rig.cal.delete_event(rig.ids["rom"], ev["id"])
    rig.m.state = "idle"
    rig.step()
    assert rig.kinds("error")[-1]["code"] == "DECODE_FAILED"
    assert rig.m.get_state()["pc"] == "0x00"


def test_calendar_budget_per_instruction(rig):
    rig.load([("0x10", "0x01")])
    rig.cal.calls.clear()
    rig.step()
    assert rig.cal.calls == ["patch", "list", "insert", "instances", "patch"]


def test_trace_event_scaled_and_described():
    r = Rig(alu_latency_s=0.05)
    r.load([("0x10", "0x01"), ("0x60", "0x00")])
    r.step(2)
    evs = r.cal.list_events(r.ids["trace"], "2001-01-08T00:00:00Z", "2001-01-09T00:00:00Z")
    assert len(evs) == 2 and evs[1]["summary"].startswith("PC 01 · ADD R0,R0 -> 0x02")
    assert "latency" in evs[1]["description"] and "mocks: memory" in evs[1]["description"]
    r.m.control("reset")
    r.load([("0x00", "0x00")])
    r.step()
    nxt = r.cal.list_events(r.ids["trace"], "2001-01-09T00:00:00Z", "2001-01-10T00:00:00Z")
    assert len(nxt) == 1  # a new run gets a new trace day


# ---- programs ------------------------------------------------------------------------------


def _run_program(name: str) -> Rig:
    r = Rig()
    r.m.control("load", name)
    r.run_to_halt()
    return r


def test_fib_short():
    r = _run_program("fib_short")
    st = r.m.get_state()
    assert r.m.state == "halted"
    assert st["outputs"] == ["0x00", "0x01", "0x01", "0x02", "0x03"]


def test_fib_full():
    r = _run_program("fib")
    out = r.m.get_state()["outputs"]
    assert r.m.state == "halted" and len(out) == 14
    assert out[:3] == ["0x00", "0x01", "0x01"] and out[-2:] == ["0x90", "0xE9"]


# ---- SYNC vs ASYNC -------------------------------------------------------------------------


def _burst(r: Rig, n: int, gap_s: float = 0.0) -> list[dict]:
    out = []
    for i in range(n):
        out.append(r.m.tick({"cycle": i, "edge": "RISING", "title": "Burst", "delta": 500}))
        time.sleep(gap_s)
    assert r.m.wait_idle(30)
    return out


def test_sync_drops_ticks_while_busy():
    r = Rig(mem_latency_s=0.1, clock="wikipedia")
    r.m.control("load", "fib_short")
    r.m.control("run")
    res = _burst(r, 3)
    assert [x["accepted"] for x in res] == [True, False, False]
    assert {x["reason"] for x in res[1:]} == {"busy"}
    st = r.m.get_state()
    assert st["dropped_ticks"] == 2 and st["hazards"] == 0 and st["retired"] == 1


def test_async_reports_overlap_and_pc_race():
    r = Rig(mem_latency_s=0.05, sync_mode="ASYNC", clock="wikipedia")
    r.m.control("load", "fib_short")
    r.m.control("run")
    res = _burst(r, 3, gap_s=0.01)
    assert all(x["accepted"] for x in res)
    kinds = {h["kind"] for h in r.kinds("hazard")}
    assert kinds == {"overlap", "pc_race"}
    assert r.m.get_state()["hazards"] == len(r.kinds("hazard")) >= 2


def test_tick_filters():
    r = Rig(clock="wikipedia")
    r.m.control("load", "fib_short")
    assert r.m.tick({"cycle": 1})["reason"] == "not_running"
    r.m.control("run")
    assert r.m.tick({"cycle": 2, "edge": "FALLING"})["reason"] == "falling_edge"
    r.m.control("pause")
    ddr = Rig(clock="wikipedia", clock_edges="both")       # both edges tick (double data rate)
    ddr.m.control("load", "fib_short")
    ddr.m.control("run")
    assert ddr.m.tick({"cycle": 2, "edge": "FALLING"})["accepted"] is True
    ddr.m.control("pause")
    m = Rig(clock="manual")
    m.m.control("run")
    assert m.m.tick({"cycle": 3})["reason"] == "manual_clock"  # outside ticks; Run free-runs
    m.m.control("pause")


def test_manual_clock_run_free_runs_to_halt_and_pause_stops_it():
    r = Rig(clock="manual")
    r.m.control("load", "fib_short")
    r.m.control("run")                       # no Step, no clock: runs by itself
    deadline = time.monotonic() + 30
    while r.m.state != "halted" and time.monotonic() < deadline:
        time.sleep(0.02)
    assert r.m.state == "halted" and r.m.get_state()["outputs"] == ["0x00", "0x01", "0x01", "0x02", "0x03"]
    r.load([("0x90", "0x00")])               # JMP 0x00: never halts
    r.m.control("run")
    time.sleep(0.2)
    r.m.control("pause")
    assert r.m.wait_idle(10)
    retired = r.m.get_state()["retired"]
    time.sleep(0.2)
    assert r.m.state == "paused" and 0 < retired == r.m.get_state()["retired"]


def test_no_arithmetic_operators_on_data_in_glue():
    """Cheap guard: the run-time modules never shift or mask."""
    src = Path(__file__).resolve().parents[1] / "src" / "control_calendar"
    for name in ("sequencer.py", "calendar_rom.py", "server.py", "adapters", "mocks"):
        for f in (src / name).rglob("*.py") if (src / name).is_dir() else [src / name]:
            text = f.read_text(encoding="utf-8")
            for op in (">>", "<<", " & ", " % "):
                assert op not in text, f"{f.name} uses {op!r}"


# ---- PC incrementer (Google Calendar recurrence) -------------------------------------------


def test_pc_table_matches_build_script_and_recurrence(rig):
    from scripts.build_pc_table import build

    assert build()["occurrence_date"] == isa.PC_OCCURRENCE
    assert isa.PC_OCCURRENCE["0x06"] == "2001-02-07"
    masters = rig.cal.list_masters(rig.ids["pc"])
    assert len(masters) == 1 and masters[0]["recurrence"] == ["RRULE:FREQ=DAILY;COUNT=256"]
    setup_calendars(rig.cal, log=lambda *_: None)  # idempotent: still exactly one
    assert [m["id"] for m in rig.cal.list_masters(rig.ids["pc"])] == [masters[0]["id"]]


@pytest.mark.parametrize("pc,nxt,day", [("0x00", "0x01", "2001-02-02"),
                                        ("0x0A", "0x0B", "2001-02-12")])  # fmt: skip
def test_pc_inc_uses_calendar_not_alu(rig, pc, nxt, day):
    rig.load([("0x00", "0x00")] * 12)
    rig.subs.memory.write(isa.PC_ADDR, pc)
    rig.step()
    assert rig.m.get_state()["pc"] == nxt
    assert rig.alu.calls == []  # the Maps ALU is not involved
    done = [d for d in rig.kinds("micro") if d["op"] == "PC_INC" and d["status"] == "done"][-1]
    assert done["occurrence_date"] == day and done["latency_ms"] is not None
    assert done["detail"] == f"Calendar next occurrence: {day} -> PC {nxt}"


def test_pc_overflow_at_0xff(rig):
    words = [("0x00", "0x00")] * 256
    rig.load(words)
    rig.subs.memory.write(isa.PC_ADDR, "0xFF")
    rig.step()
    assert rig.kinds("error")[-1]["code"] == "PC_OVERFLOW"
    assert rig.m.get_state()["pc"] == "0xFF" and rig.m.state == "paused"
