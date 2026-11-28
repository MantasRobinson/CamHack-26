"""`run` resumes the Wikipedia clock, which pauses itself when the CU reports HLT."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import Rig
from control_calendar.adapters.clock import ClockLink
from control_calendar.errors import CuError


class RecordingClock:
    def __init__(self, result="resumed"):
        self.calls = 0
        self.result = result

    def resume(self) -> str:
        self.calls += 1
        return self.result


@pytest.fixture
def fake_wikiclock():
    """A stand-in for wikiclock --ui: counts POST /api/resume like the real hub."""
    hits = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            hits.append(self.path)
            body = json.dumps({"paused": False, "halted_by_cu": False}).encode()
            self.send_response(200 if self.path == "/api/resume" else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", hits
    srv.shutdown()


def test_clock_link_posts_resume(fake_wikiclock):
    url, hits = fake_wikiclock
    assert ClockLink(url).resume() == "resumed"
    assert hits == ["/api/resume"]


def test_clock_link_unreachable_is_reported_not_raised():
    result = ClockLink("http://127.0.0.1:9", timeout_s=0.5).resume()
    assert result.startswith("not resumed")


def test_run_resumes_the_wikipedia_clock():
    rig = Rig(clock="wikipedia")
    rig.m.clock_link = clock = RecordingClock()
    rig.m.control("run")
    assert rig.m.state == "running" and clock.calls == 1


def test_run_after_halt_and_load_resumes_again():
    rig = Rig(clock="wikipedia")
    rig.m.clock_link = clock = RecordingClock()
    rig.load([("0xF0", "0x00")])  # HLT
    rig.m.control("run")
    rig.step()  # the machine halts: the real clock would pause itself here
    assert rig.m.state == "halted"
    with pytest.raises(CuError):  # still halted: run is refused, the clock is left alone
        rig.m.control("run")
    assert clock.calls == 1
    rig.load([("0xF0", "0x00")])  # load a program again (resets)
    rig.m.control("run")
    assert clock.calls == 2  # ...and run brings the clock back


def test_manual_clock_never_calls_the_clock():
    rig = Rig(clock="manual")
    rig.m.clock_link = clock = RecordingClock()
    rig.m.control("run")
    rig.m.control("pause")  # stop the free-run loop
    assert clock.calls == 0


def test_clock_down_does_not_stop_run():
    rig = Rig(clock="wikipedia")
    rig.m.clock_link = RecordingClock(
        "not resumed: http://127.0.0.1:8765 unreachable (ConnectError)"
    )
    rig.m.control("run")
    assert rig.m.state == "running"
