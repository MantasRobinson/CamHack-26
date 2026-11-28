import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from chatinput import ChatInput  # noqa: E402
from chatinput.fake import message  # noqa: E402
from control_bridge import devices  # noqa: E402
from control_bridge.cu import A_ADDR, FLAGS_ADDR, PC_ADDR, ControlUnit  # noqa: E402
from control_bridge.telemetry import Telemetry  # noqa: E402
from cpu import assemble  # noqa: E402

REPO = Path(__file__).resolve().parents[3]


def make_cu(**kw):
    chat = ChatInput(cooldown=0, log=lambda *_: None)
    out = devices.FakeOutput(delay_s=0)
    cu = ControlUnit(memory=devices.FakeMemory(delay_s=0), alu=devices.FakeAlu(delay_s=0), output=out,
                     chat=chat, telemetry=Telemetry(), **kw)
    return cu, chat, out


def run_until_idle(cu, max_ticks=500):
    for _ in range(max_ticks):
        cu.tick("manual")
        if cu.state in ("HALTED", "FAULT", "IDLE") and cu.chat.jobs.empty() and cu.job is None:
            return
    raise AssertionError("did not finish")


@pytest.mark.parametrize("text, answer", [("1+1", [2]), ("what's 7 + 2 - 4?", [5]),
                                          ("200+100", [44]), ("2-5", [253]), ("5-5", [0])])
@pytest.mark.parametrize("pc_via_alu", [False, True])
def test_chat_job_runs_to_output(text, answer, pc_via_alu):
    cu, chat, out = make_cu(pc_via_alu=pc_via_alu)
    assert chat.feed(message(text, "viewer")) == "job"
    run_until_idle(cu)
    assert out.rendered == answer
    assert cu.jobs[-1]["correct"] and cu.jobs[-1]["status"] == "halted"


def test_flags_and_registers_live_in_memory():
    cu, chat, out = make_cu()
    chat.feed(message("2-5", "v"))
    run_until_idle(cu)
    m = cu.mem.dump()
    assert m[A_ADDR] == 253 and m[FLAGS_ADDR] == 2          # C (borrow) set, Z clear
    assert m[PC_ADDR] == 6                                  # stopped on HALT at 0x06


def _inject_program(cu, chat, source):
    """Queue a hand-written program as if it were a chat job."""
    from chatinput.compiler import Job
    from chatinput.parser import Expression
    img = assemble(source)
    chat.jobs.put(Job(99, "@test", "program", Expression((("+", 0), ("+", 0))), source, img))
    return img


def test_countdown_program_with_branches():
    cu, chat, out = make_cu()
    _inject_program(cu, chat, (REPO / "programs" / "countdown.asm").read_text())
    run_until_idle(cu)
    assert out.rendered == [5, 4, 3, 2, 1, 0]


def test_in_stalls_until_chat_input():
    cu, chat, out = make_cu()
    _inject_program(cu, chat, (REPO / "programs" / "add_inputs.asm").read_text())
    for _ in range(6):
        cu.tick("manual")
    assert cu.state == "WAITING"
    chat.feed(message("!in 7", "a"))
    for _ in range(4):
        cu.tick("manual")
    assert cu.state == "WAITING"           # waiting for the second number
    chat.feed(message("!in 35", "b"))
    run_until_idle(cu)
    assert out.rendered == [42]


def test_busy_cu_slips_ticks():
    cu, chat, out = make_cu()
    cu.mem.delay_s = 0.3
    chat.feed(message("1+1", "v"))
    import threading
    t = threading.Thread(target=cu.tick, args=("wiki",))
    t.start()
    time.sleep(0.05)
    assert cu.tick("wiki")["slipped"] is True
    t.join()
    assert cu.slips == 1


def test_device_error_faults_the_job_not_the_cu():
    cu, chat, out = make_cu()
    cu.alu = devices.MapsAlu("http://127.0.0.1:9")   # nothing listening
    cu.alu.timeout_s = 1
    chat.feed(message("1+1", "v"))
    run_until_idle(cu)
    assert cu.jobs[-1]["status"] == "fault" and "UNREACHABLE" in cu.jobs[-1]["note"]
    chat.feed(message("3-1", "w"))                   # next job still runs once ALU is back
    cu.alu = devices.FakeAlu(delay_s=0)
    run_until_idle(cu)
    assert out.rendered == [2]


def test_pause_and_skip_controls():
    cu, chat, out = make_cu()
    chat.feed(message("!pause", "me", is_owner=True))
    chat.feed(message("1+1", "v"))
    cu.tick("self")
    assert cu.paused and cu.state == "IDLE"
    chat.feed(message("!run", "me", is_owner=True))
    run_until_idle(cu)
    assert out.rendered == [2]


def test_guess_the_number_game():
    cu, chat, out = make_cu()
    chat.secret_source = lambda: 42
    assert chat.feed(message("!game", "host")) == "job"
    for _ in range(8):
        cu.tick("manual")
    assert cu.state == "WAITING" and cu.job.kind == "guess"
    for n, guess in enumerate([50, 25, 42]):
        chat.feed(message(f"!guess {guess}", f"viewer{n}"))
        for _ in range(40):
            cu.tick("manual")
            if cu.state in ("WAITING", "HALTED"):
                break
    run_until_idle(cu)
    assert out.rendered == [0, 1, 42, 3]          # lower, higher, correct: 42, in 3 guesses
    job = cu.jobs[-1]
    assert job["kind"] == "guess" and job["inputs"] == [50, 25, 42] and job["correct"]


def test_waiting_ticks_do_not_touch_memory():
    cu, chat, out = make_cu()
    chat.secret_source = lambda: 7
    chat.feed(message("!game", "host"))
    for _ in range(8):
        cu.tick("manual")
    assert cu.state == "WAITING"
    before = len(cu.t.history())
    for _ in range(5):
        cu.tick("self")
    assert len(cu.t.history()) == before          # no fetches while nobody has guessed


def test_leftover_inputs_do_not_leak_into_next_game():
    cu, chat, out = make_cu()
    chat.secret_source = lambda: 9
    chat.feed(message("!game", "host"))
    chat.feed(message("!guess 9", "a"))
    run_until_idle(cu)
    chat.feed(message("!guess 9", "b"))            # typed after the game ended
    chat.feed(message("!game", "host2"))
    for _ in range(10):
        cu.tick("manual")
    assert cu.state == "WAITING" and cu.job_inputs == []
    assert any(f.get("op") == "FLUSH" for f in cu.t.history())


def test_print_text_with_self_modifying_code():
    cu, chat, out = make_cu()
    assert chat.feed(message("!print Hi CamHack!", "v")) == "job"
    run_until_idle(cu)
    assert bytes(out.rendered).decode() == "Hi CamHack!\n"
    assert out.lines == ["Hi CamHack!"]
    assert cu.jobs[-1]["kind"] == "text" and cu.jobs[-1]["correct"]


def test_print_rejects_bad_text():
    from chatinput import parse
    from chatinput.parser import Rejected
    assert isinstance(parse("!print " + "x" * 26), Rejected)
    assert isinstance(parse("!print héllo"), Rejected)
    assert isinstance(parse("!print"), Rejected)


def test_out_is_mirrored_on_the_sheets_gpu():
    import threading
    from http.server import ThreadingHTTPServer
    sys.path.insert(0, str(REPO / "components" / "gpu_sheets" / "src"))
    from gpu_sheets.gpu import GpuEmulator
    from gpu_sheets.service import GpuService, make_handler
    from gpu_sheets.sheets import MemorySheet

    sheet = MemorySheet()
    svc = GpuService(sheet, GpuEmulator(), poll_s=0.01, log=lambda *a: None)
    svc.start()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    cu, chat, out = make_cu(gpu=devices.GpuOutput(f"http://127.0.0.1:{srv.server_address[1]}"))
    chat.feed(message("!print HI", "v"))
    chat.feed(message("6+1", "w"))
    run_until_idle(cu)
    ops = [r[1] for r in sheet.rows[1:]]
    assert ops == ["PUTC", "FLIP", "PUTC", "FLIP", "PUTC", "FLIP", "PUTN", "PUTC", "FLIP"]
    assert all(r[3] == "done" for r in sheet.rows[1:]) and svc.gpu.frames == 4
    assert sum(1 for row in sheet.vram for c in row if c) > 0     # "HI" and "7" are on screen
    srv.shutdown()
