"""Server tests with the fake backend (no browser, no network)."""

import json

from fastapi.testclient import TestClient

from alu_maps import COMPONENT_DIR
from alu_maps.engine import FakeBackend, MapsALU, NumberLine
from alu_maps.server import create_app

NL = NumberLine(json.loads((COMPONENT_DIR / "number_line.json").read_text(encoding="utf-8")))
GOOD = {"cycle_id": 7, "src": "CTRL_UNIT", "op": "ADD", "data": "0x03", "data_b": "0x05"}


def client(calibrated: bool = True) -> TestClient:
    backend = FakeBackend(NL, delay_s=(0, 0), seed=1)
    alu = MapsALU(backend, NL, {"dummy": True} if calibrated else None)
    return TestClient(create_app(alu, backend, "fake"))


def test_health():
    with client() as c:
        h = c.get("/health").json()
    assert h["component"] == "MAPS_ALU" and h["mode"] == "fake" and h["backend"] == "fake"
    assert h["calibrated"] is True and h["busy"] is False and h["unit_m"] == NL.unit_m
    assert h["backend_label"] == "fake" and h["self_test"] == {}


def test_number_line():
    with client() as c:
        nl = c.get("/number_line").json()
    for k in ("p0", "p0_name", "unit_m", "time_zones", "W", "E", "S"):
        assert k in nl
    assert len(nl["S"]) == 256


def test_alu_success():
    with client() as c:
        r = c.post("/alu", json=GOOD)
    f = r.json()
    assert r.status_code == 200
    assert f["dst"] == "CTRL_UNIT" and f["data"] == "0x08" and f["error"] is None
    assert f["flags"]["Z"] is False and f["alu"]["backend"] == "fake" and f["replay"] is True


def test_bad_input_frames():
    with client() as c:
        bad_hex = c.post("/alu", json={**GOOD, "data": "0xZZ"})
        bad_op = c.post("/alu", json={**GOOD, "op": "MUL"})
        junk = c.post("/alu", content="not json")
    for r in (bad_hex, bad_op):
        f = r.json()
        assert r.status_code == 422
        assert f["error"]["code"] == "BAD_INPUT" and f["data"] is None
        assert f["cycle_id"] == 7 and f["dst"] == "CTRL_UNIT" and f["replay"] is True
        assert f["flags"] == {"Z": False, "N": False, "C": False, "IRQ": False}
    assert junk.status_code == 422 and junk.json()["error"]["code"] == "BAD_INPUT"


def test_not_calibrated():
    with client(calibrated=False) as c:
        r = c.post("/alu", json=GOOD)
        assert c.get("/health").json()["calibrated"] is False
    assert r.status_code == 503
    assert r.json()["error"]["code"] == "NOT_CALIBRATED" and r.json()["data"] is None


def test_ws_events():
    with client() as c, c.websocket_connect("/ws") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["data"]["component"] == "MAPS_ALU"
        assert c.post("/alu", json=GOOD).status_code == 200
        start, done = ws.receive_json(), ws.receive_json()
    assert start["type"] == "alu_start" and "url" in start["data"]
    assert done["type"] == "alu_done" and done["data"]["data"] == "0x08"


def test_ws_error_event():
    with client(calibrated=False) as c, c.websocket_connect("/ws") as ws:
        ws.receive_json()
        c.post("/alu", json=GOOD)
        err = ws.receive_json()
    assert err["type"] == "error" and err["data"]["code"] == "NOT_CALIBRATED"


def test_cors_and_index():
    with client() as c:
        r = c.get("/health", headers={"Origin": "http://localhost:5173"})
        evil = c.get("/health", headers={"Origin": "http://example.com"})
        assert c.get("/").status_code == 200
    assert r.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert "access-control-allow-origin" not in evil.headers
