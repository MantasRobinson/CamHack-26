from __future__ import annotations

from conftest import Rig
from control_calendar.server import Hub, create_app
from fastapi.testclient import TestClient


def _client():
    rig = Rig(clock="wikipedia")
    hub = Hub()
    rig.m._emit = hub.publish
    return rig, TestClient(create_app(rig.m, hub))


def test_health_decoder_programs():
    _rig, c = _client()
    with c:
        h = c.get("/health").json()
        assert h["component"] == "GCAL_CU" and h["calendar"] == "fake"
        assert h["subsystems"] == {"alu": "live", "memory": "mock", "disk": "mock",
                                   "input": "mock", "output": "mock", "vram": "mock"}  # fmt: skip
        d = c.get("/decoder").json()
        assert len(d["rows"]) == 16 and len(d["columns"]) == 4 and len(d["cells"]) == 64
        add = next(x for x in d["cells"] if x["opcode"] == "0x6" and x["col"] == 0)
        assert add["microcode"][2] == "ALU ADD A B -> Y" and add["color"] == "9"
        assert {"fib", "fib_short"} <= set(c.get("/programs").json())
        assert c.get("/").status_code == 200
        assert c.get("/static/../server.py").status_code == 404


def test_control_tick_and_ws():
    rig, c = _client()
    with c, c.websocket_connect("/ws") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and "memory" in hello["mocks"]
        r = c.post("/control", json={"action": "load", "program": "fib_short"}).json()
        assert r["ok"] and r["state"]["pc"] == "0x00" and r["state"]["program"] == "fib_short"
        assert c.post("/control", json={"action": "load", "program": "nope"}).status_code == 404
        c.post("/control", json={"action": "run"})
        # wikiclock's native webhook payload
        t = c.post("/tick", json={"cycle": 7, "edge": "RISING", "title": "Cambridge",
                                  "delta": 184, "dt_s": 1.1, "source": "wikiclock"}).json()  # fmt: skip
        assert t["accepted"] and t["cu_cycle_id"] == 1
        assert rig.m.wait_idle(10)
        seen = []
        while not seen or seen[-1]["type"] != "retire":
            seen.append(ws.receive_json())
        types = [m["type"] for m in seen]
        for kind in ("tick", "fetch", "decode", "micro", "retire"):
            assert kind in types
        assert all(m["mocks"] for m in seen)
        retire = seen[-1]["data"]
        assert retire["pc_next"] == "0x01" and retire["state"]["regs"]["R0"] == "0x00"
        st = c.get("/state").json()
        assert len(st["ram"]) == 32 and st["retired"] == 1
        assert c.post("/tick", json={"cycle": 8, "edge": "FALLING"}).json()["accepted"] is False


def test_mock_input_endpoint():
    rig, c = _client()
    with c:
        assert c.post("/mock/input", json={"data": "0x2a"}).json()["data"] == "0x2A"
        assert rig.subs.input.ready() is True
