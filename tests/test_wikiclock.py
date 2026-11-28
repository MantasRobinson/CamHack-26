import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from wikiclock import ClockHub, WebhookDispatcher, WikiClock, cli, iter_sse_events
from wikiclock.web import create_server


def _edit(
    delta: int,
    *,
    wiki: str = "enwiki",
    namespace: int = 0,
    bot: bool = False,
    event_type: str = "edit",
    canary: bool = False,
    title: str = "Test_Article",
    user: str = "Tester",
) -> dict:
    event = {
        "type": event_type,
        "wiki": wiki,
        "namespace": namespace,
        "bot": bot,
        "title": title,
        "user": user,
        "length": {"old": 1000, "new": 1000 + delta},
        "meta": {"uri": f"https://en.wikipedia.org/wiki/{title}"},
    }
    if canary:
        event["meta"]["domain"] = "canary"
    return event


def test_rising_and_falling_edges_alternate_on_delta_sign():
    clock = WikiClock()

    t1 = clock.process(_edit(120, title="First"), now=100.0)
    assert t1 is not None
    assert (t1.cycle, t1.level, t1.edge, t1.dt_s, t1.freq_hz, t1.delta) == (
        1,
        1,
        "RISING",
        None,
        None,
        120,
    )

    # Already HIGH: another positive delta must be ignored.
    assert clock.process(_edit(50), now=101.0) is None

    t2 = clock.process(_edit(-30, title="Second"), now=102.5)
    assert t2 is not None
    assert t2.cycle == 1
    assert t2.level == 0
    assert t2.edge == "FALLING"
    assert t2.dt_s == pytest.approx(2.5)
    assert t2.freq_hz is None
    assert t2.delta == -30

    # Already LOW: another negative delta must be ignored.
    assert clock.process(_edit(-10), now=103.0) is None

    t3 = clock.process(_edit(40, title="Third"), now=104.0)
    assert t3 is not None
    assert t3.cycle == 2
    assert t3.level == 1
    assert t3.edge == "RISING"
    assert t3.dt_s == pytest.approx(1.5)
    assert t3.freq_hz == pytest.approx(0.25)  # 1 / (104.0 - 100.0)


def test_filters_canary_bots_wiki_namespace_and_min_delta():
    clock = WikiClock(wiki="enwiki", namespace=0, include_bots=False, min_delta=20)

    assert clock.process(_edit(100, canary=True), now=1.0) is None
    assert clock.process(_edit(100, event_type="new"), now=2.0) is None
    assert clock.process(_edit(100, bot=True), now=3.0) is None
    assert clock.process(_edit(100, wiki="frwiki"), now=4.0) is None
    assert clock.process(_edit(100, namespace=2), now=5.0) is None
    assert clock.process({"type": "edit", "wiki": "enwiki", "namespace": 0, "length": None}, now=6.0) is None
    assert clock.process(_edit(0), now=7.0) is None
    assert clock.process(_edit(19), now=8.0) is None

    tick = clock.process(_edit(20), now=9.0)
    assert tick is not None and tick.edge == "RISING"

    # include_bots=True, wiki="all", namespace=-1 allow those events through.
    open_clock = WikiClock(wiki="all", namespace=-1, include_bots=True, min_delta=1)
    tick_bot = open_clock.process(_edit(5, wiki="frwiki", namespace=2, bot=True), now=10.0)
    assert tick_bot is not None
    assert tick_bot.wiki == "frwiki"
    assert tick_bot.edge == "RISING"


def test_divider_counts_only_matching_polarity():
    clock = WikiClock(divider=3)

    # Need 3 positive edits for RISING; interleaved negatives don't reset or advance count.
    assert clock.process(_edit(10), now=1.0) is None
    assert clock.process(_edit(-50), now=1.5) is None
    assert clock.process(_edit(20), now=2.0) is None
    t_rise = clock.process(_edit(30), now=3.0)
    assert t_rise is not None
    assert t_rise.edge == "RISING"
    assert t_rise.cycle == 1

    # Now HIGH: need 3 negative edits for FALLING; interleaved positives are ignored.
    assert clock.process(_edit(-5), now=4.0) is None
    assert clock.process(_edit(99), now=4.5) is None
    assert clock.process(_edit(-15), now=5.0) is None
    t_fall = clock.process(_edit(-25), now=6.0)
    assert t_fall is not None
    assert t_fall.edge == "FALLING"
    assert t_fall.cycle == 1


def test_sse_parser_framing():
    lines = [
        ": heartbeat comment\r",
        "id: evt-1\r",
        "event: message\r",
        'data: {"a": 1,\r',
        'data: "b": 2}\r',
        "\r",
        "event: custom\r",
        "data: hello\r",
        "",
        "data: incomplete-without-blank-line",
    ]
    events = list(iter_sse_events(lines))
    assert events == [
        ("message", '{"a": 1,\n"b": 2}', "evt-1"),
        ("custom", "hello", "evt-1"),
    ]


def test_cli_demo_text_and_json(capsys):
    cli.main(["--demo", "--count", "4"])
    out_lines = capsys.readouterr().out.strip().splitlines()
    assert len(out_lines) == 4
    assert "RISING" in out_lines[0]
    assert "FALLING" in out_lines[1]
    assert "RISING" in out_lines[2]
    assert "FALLING" in out_lines[3]

    cli.main(["--demo", "--json", "--count", "2"])
    json_lines = capsys.readouterr().out.strip().splitlines()
    assert len(json_lines) == 2
    first = json.loads(json_lines[0])
    second = json.loads(json_lines[1])
    assert first["edge"] == "RISING"
    assert first["cycle"] == 1
    assert first["delta"] > 0
    assert second["edge"] == "FALLING"
    assert second["cycle"] == 1
    assert second["delta"] < 0


def test_process_with_pulse_reports_ignored_and_triggered_edits():
    clock = WikiClock(divider=2)

    # First edit: negative while LOW -> filtered/passed filters, matched=False, triggered=False.
    pulse_ignored, tick_ignored = clock.process_with_pulse(_edit(-25, title="WrongSign"), now=10.0)
    assert tick_ignored is None
    assert pulse_ignored is not None
    assert pulse_ignored["matched"] is False
    assert pulse_ignored["triggered"] is False
    assert pulse_ignored["progress"] == 0

    # Second edit: positive (1/2 toward RISING).
    pulse_hit1, tick_hit1 = clock.process_with_pulse(_edit(30, title="HitOne"), now=11.0)
    assert tick_hit1 is None
    assert pulse_hit1 is not None
    assert pulse_hit1["matched"] is True
    assert pulse_hit1["triggered"] is False
    assert pulse_hit1["progress"] == 1
    assert pulse_hit1["divider"] == 2

    # Third edit: positive (2/2 -> RISING edge).
    pulse_hit2, tick_hit2 = clock.process_with_pulse(_edit(45, title="HitTwo"), now=12.0)
    assert tick_hit2 is not None
    assert tick_hit2.edge == "RISING"
    assert pulse_hit2 is not None
    assert pulse_hit2["matched"] is True
    assert pulse_hit2["triggered"] is True
    assert pulse_hit2["edge"] == "RISING"
    assert pulse_hit2["progress"] == 2

    snap = clock.snapshot()
    assert snap["config"] == {
        "divider": 2,
        "wiki": "enwiki",
        "namespace": 0,
        "include_bots": False,
        "min_delta": 1,
    }
    assert snap["state"]["level"] == 1
    assert snap["state"]["cycle"] == 1
    assert snap["state"]["ticks"] == 1


def test_clock_hub_config_update_and_validation():
    clock = WikiClock(divider=3)
    hub = ClockHub(clock, mode="demo")
    q = hub.subscribe()

    hub.publish_event(_edit(25, title="PartialHit"), now=5.0)
    assert clock._edge_hits == 1

    snap = hub.update_config({"divider": 5, "wiki": "all", "min_delta": 50})
    assert snap["config"]["divider"] == 5
    assert snap["config"]["wiki"] == "all"
    assert snap["config"]["min_delta"] == 50
    assert snap["state"]["edge_hits"] == 0

    events = []
    while not q.empty():
        events.append(q.get_nowait())
    assert [ev[0] for ev in events] == ["pulse", "config"]
    assert events[1][1]["config"]["divider"] == 5

    with pytest.raises(ValueError):
        hub.update_config({"divider": 0})
    with pytest.raises(ValueError):
        hub.update_config({"min_delta": 0})
    with pytest.raises(ValueError):
        hub.update_config({"unknown": 1})


def test_web_server_html_state_config_and_sse():
    hub = ClockHub(WikiClock(), mode="demo")
    stop_event = threading.Event()
    server = create_server(hub, host="127.0.0.1", port=0, stop_event=stop_event)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
    thread.start()

    try:
        html_resp = requests.get(f"{base_url}/", timeout=5)
        assert html_resp.status_code == 200
        assert "text/html" in html_resp.headers["Content-Type"]
        assert "scopeCanvas" in html_resp.text
        assert "WIKICLOCK" in html_resp.text

        health_resp = requests.get(f"{base_url}/health", timeout=5)
        assert health_resp.status_code == 200
        health_json = health_resp.json()
        assert health_json["status"] == "ok"
        assert health_json["component"] == "WIKI_CLK"

        state_resp = requests.get(f"{base_url}/api/state", timeout=5)
        assert state_resp.status_code == 200
        state_json = state_resp.json()
        assert {"config", "state", "ticks", "pulses"} <= set(state_json.keys())

        cfg_ok = requests.post(f"{base_url}/api/config", json={"divider": 2}, timeout=5)
        assert cfg_ok.status_code == 200
        assert cfg_ok.json()["config"]["divider"] == 2

        cfg_bad = requests.post(f"{base_url}/api/config", json={"divider": 0}, timeout=5)
        assert cfg_bad.status_code == 400

        # Reset divider to 1 so a single positive edit triggers a tick.
        assert requests.post(f"{base_url}/api/config", json={"divider": 1}, timeout=5).status_code == 200

        with requests.get(f"{base_url}/events", stream=True, timeout=5) as sse_resp:
            assert sse_resp.status_code == 200
            stream = iter_sse_events(sse_resp.iter_lines(chunk_size=1, decode_unicode=True))
            ev_name, ev_data, _ = next(stream)
            assert ev_name == "init"
            assert json.loads(ev_data)["mode"] == "demo"

            hub.publish_event(_edit(256, title="SSE_Live_Test"), now=1234.5)

            ev_pulse_name, ev_pulse_data, _ = next(stream)
            assert ev_pulse_name == "pulse"
            assert json.loads(ev_pulse_data)["title"] == "SSE_Live_Test"

            ev_tick_name, ev_tick_data, _ = next(stream)
            assert ev_tick_name == "tick"
            tick_payload = json.loads(ev_tick_data)
            assert tick_payload["edge"] == "RISING"
            assert tick_payload["delta"] == 256
            assert tick_payload["state"]["level"] == 1
    finally:
        stop_event.set()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_clock_step_and_reset():
    clock = WikiClock(divider=5)

    p1, t1 = clock.step(now=10.0)
    assert t1.edge == "RISING"
    assert t1.cycle == 1
    assert t1.level == 1
    assert p1["manual"] is True
    assert p1["triggered"] is True

    p2, t2 = clock.step(now=12.5)
    assert t2.edge == "FALLING"
    assert t2.cycle == 1
    assert t2.level == 0
    assert t2.dt_s == pytest.approx(2.5)

    clock.reset()
    assert clock.level == 0
    assert clock.cycle == 0
    assert clock.ticks == 0
    assert clock.divider == 5


def test_webhook_dispatcher_busy_gating_slips_and_halt():
    received: list[dict] = []
    request_started = threading.Event()
    release_request = threading.Event()
    halt_called = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8"))
            received.append(body)
            request_started.set()
            release_request.wait(timeout=5.0)
            resp = json.dumps({"halted": True}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    wh_server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    wh_server.daemon_threads = True
    wh_thread = threading.Thread(target=wh_server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    wh_thread.start()
    wh_url = f"http://127.0.0.1:{wh_server.server_address[1]}/hook"

    dispatcher = WebhookDispatcher(
        url=wh_url,
        trigger="both",
        timeout=5.0,
        on_halt=halt_called.set,
    )
    try:
        res1 = dispatcher.submit({"cycle": 1, "edge": "RISING", "delta": 100})
        assert res1 == {"dispatch": "sent", "slipped": False}
        assert request_started.wait(timeout=3.0)
        assert dispatcher.snapshot()["busy"] is True

        res2 = dispatcher.submit({"cycle": 1, "edge": "FALLING", "delta": -50})
        assert res2 == {"dispatch": "slipped", "slipped": True}
        assert dispatcher.snapshot()["clock_slips"] == 1

        release_request.set()
        assert dispatcher.wait_idle(timeout=5.0)
        assert halt_called.wait(timeout=2.0)

        snap = dispatcher.snapshot()
        assert snap["dispatched"] == 1
        assert snap["busy"] is False
        assert snap["errors"] == 0
        assert len(received) == 1
        assert received[0]["source"] == "wikiclock"

        dispatcher.configure(trigger="rising")
        res3 = dispatcher.submit({"cycle": 2, "edge": "FALLING", "delta": -10})
        assert res3 == {"dispatch": "skipped", "slipped": False}
    finally:
        release_request.set()
        dispatcher.close()
        wh_server.shutdown()
        wh_server.server_close()
        wh_thread.join(timeout=5)


def test_web_server_control_endpoints_and_webhook_integration():
    received: list[dict] = []

    class FastHookHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            received.append(json.loads(self.rfile.read(length).decode("utf-8")))
            resp = b'{"ok": true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    wh_server = ThreadingHTTPServer(("127.0.0.1", 0), FastHookHandler)
    wh_server.daemon_threads = True
    wh_thread = threading.Thread(target=wh_server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    wh_thread.start()
    wh_url = f"http://127.0.0.1:{wh_server.server_address[1]}/n8n"

    hub = ClockHub(WikiClock(), mode="demo")
    stop_event = threading.Event()
    server = create_server(hub, host="127.0.0.1", port=0, stop_event=stop_event)
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()

    try:
        # Invalid webhook URL/trigger rejected with 400.
        assert requests.post(f"{base_url}/api/config", json={"webhook_url": "ftp://bad"}, timeout=5).status_code == 400
        assert requests.post(f"{base_url}/api/config", json={"trigger": "invalid"}, timeout=5).status_code == 400

        cfg = requests.post(
            f"{base_url}/api/config",
            json={"webhook_url": wh_url, "trigger": "both"},
            timeout=5,
        )
        assert cfg.status_code == 200
        assert cfg.json()["webhook"]["url"] == wh_url

        # Pause blocks live stream edits from advancing the clock.
        pause_resp = requests.post(f"{base_url}/api/pause", timeout=5)
        assert pause_resp.status_code == 200
        assert pause_resp.json()["paused"] is True
        assert hub.publish_event(_edit(100, title="PausedIgnored"), now=10.0) == (None, None)
        assert hub.get_snapshot()["state"]["ticks"] == 0

        # Manual step works even while paused and pushes to webhook.
        step_resp = requests.post(f"{base_url}/api/step", timeout=5)
        assert step_resp.status_code == 200
        assert step_resp.json()["tick"]["edge"] == "RISING"
        assert hub.dispatcher.wait_idle(timeout=5.0)
        assert hub.dispatcher.snapshot()["dispatched"] == 1
        assert len(received) == 1
        assert received[0]["edge"] == "RISING"

        # Reset clears ticks/stats and emits `reset` on /events.
        with requests.get(f"{base_url}/events", stream=True, timeout=5) as sse_resp:
            stream = iter_sse_events(sse_resp.iter_lines(chunk_size=1, decode_unicode=True))
            ev_init, _, _ = next(stream)
            assert ev_init == "init"

            reset_resp = requests.post(f"{base_url}/api/reset", timeout=5)
            assert reset_resp.status_code == 200
            assert reset_resp.json()["state"]["ticks"] == 0
            assert reset_resp.json()["webhook"]["dispatched"] == 0

            ev_reset, ev_reset_data, _ = next(stream)
            assert ev_reset == "reset"
            assert json.loads(ev_reset_data)["ticks"] == []

        # Resume re-enables live edits.
        resume_resp = requests.post(f"{base_url}/api/resume", timeout=5)
        assert resume_resp.status_code == 200
        assert resume_resp.json()["paused"] is False

        pulse, tick = hub.publish_event(_edit(200, title="ResumedLive"), now=20.0)
        assert pulse is not None and tick is not None
        assert tick.edge == "RISING"
        assert hub.dispatcher.wait_idle(timeout=5.0)
        assert len(received) == 2
    finally:
        stop_event.set()
        hub.dispatcher.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        wh_server.shutdown()
        wh_server.server_close()
        wh_thread.join(timeout=5)


