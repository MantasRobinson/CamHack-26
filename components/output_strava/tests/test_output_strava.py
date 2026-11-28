import json
import math
import threading
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import pytest
import requests

from output_strava import (
    DryRunStravaClient,
    OutputStravaService,
    StravaClient,
    TapeRecorder,
    TapeReplayer,
    TimestampCursor,
    build_gpx,
    cli,
    create_server,
    load_lut,
)


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def test_lut_has_all_256_bytes_over_cambridge():
    lut = load_lut()
    assert len(lut) == 256
    for i in range(256):
        key = f"0x{i:02X}"
        assert key in lut
        assert lut[key]["decimal"] == str(i)

    entry = lut["0x7B"]
    assert entry["decimal"] == "123"
    pts = entry["points"]
    assert len(pts) > 50

    for idx, (lat, lon, offset_s) in enumerate(pts):
        assert 52.195 <= lat <= 52.215
        assert 0.105 <= lon <= 0.140
        if idx > 0:
            prev_lat, prev_lon, prev_s = pts[idx - 1]
            assert offset_s > prev_s
            dist_m = _haversine_m(prev_lat, prev_lon, lat, lon)
            assert dist_m / (offset_s - prev_s) <= 5.0


def test_build_gpx_xml_and_monotonic_cursor(tmp_path):
    cursor_path = tmp_path / "cursor.json"
    cursor = TimestampCursor(path=cursor_path)

    t0 = cursor.next_start_time()
    t1 = cursor.next_start_time()
    assert (t1 - t0).total_seconds() == 7200
    assert t1 < datetime.now(timezone.utc)

    # Persisted slot survives reload.
    cursor_reloaded = TimestampCursor(path=cursor_path)
    t2 = cursor_reloaded.next_start_time()
    assert (t2 - t1).total_seconds() == 7200

    gpx_xml, meta = build_gpx("0x7B", start_time_utc=t0)
    assert meta["decimal"] == "123"
    assert meta["data"] == "0x7B"

    root = ET.fromstring(gpx_xml)
    ns = {"gpx": "http://www.topografix.com/GPX/1/1"}
    trkpts = root.findall(".//gpx:trkpt", ns)
    assert len(trkpts) == meta["point_count"]
    first_time = trkpts[0].findtext("gpx:time", namespaces=ns)
    assert first_time == "2025-01-01T08:00:00Z"


def test_server_health_render_busy_preview_gpx_and_replay(tmp_path, capsys):
    tape_path = tmp_path / "capture.jsonl"
    recorder = TapeRecorder(tape_path)
    service = OutputStravaService(
        client=DryRunStravaClient(delay_s=0.0),
        recorder=recorder,
    )
    server = create_server(service, host="127.0.0.1", port=0)
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()

    try:
        health = requests.get(f"{base_url}/health", timeout=5).json()
        assert health["status"] == "ok"
        assert health["component"] == "output_strava"
        assert health["mode"] == "dry-run"

        frame = {
            "cycle_id": 7,
            "bus_type": "DATA",
            "src": "N8N_CU",
            "dst": "STRAVA_GPU",
            "op": "RENDER",
            "addr": "0x21",
            "data": "0x7B",
            "sync_mode": "SYNC",
            "timestamps_ms": {"dispatched": 1764330000000, "completed": 0, "skew_ms": 0},
        }
        r = requests.post(f"{base_url}/render", json=frame, timeout=5)
        assert r.status_code == 200
        body = r.json()
        assert body["src"] == "STRAVA_GPU"
        assert body["error"] is None
        assert body["replay"] is False
        assert body["render"]["decimal"] == "123"
        assert body["render"]["activity_id"] is not None

        bad = requests.post(f"{base_url}/render", json={**frame, "data": "0xZZ"}, timeout=5)
        assert bad.status_code == 400
        assert bad.json()["error"]["code"] == "INVALID_DATA"

        html = requests.get(f"{base_url}/preview", timeout=5)
        assert html.status_code == 200
        assert "text/html" in html.headers["Content-Type"]
        assert "STRAVA_GPU" in html.text

        prev = requests.get(f"{base_url}/api/preview?data=0x7B", timeout=5).json()
        assert prev["decimal"] == "123"
        assert len(prev["points"]) == body["render"]["point_count"]

        gpx_resp = requests.get(f"{base_url}/api/gpx?data=0x7B", timeout=5)
        assert gpx_resp.status_code == 200
        assert "gpx" in gpx_resp.headers["Content-Type"]
        ET.fromstring(gpx_resp.text)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    # Verify BUSY (409) when SYNC upload is already in flight.
    slow_service = OutputStravaService(client=DryRunStravaClient(delay_s=0.35))
    slow_server = create_server(slow_service, host="127.0.0.1", port=0)
    slow_url = f"http://127.0.0.1:{slow_server.server_address[1]}"
    slow_thread = threading.Thread(
        target=slow_server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    slow_thread.start()
    results: list[int] = []

    def post_one():
        resp = requests.post(
            f"{slow_url}/render",
            json={"data": "0x7B", "sync_mode": "SYNC"},
            timeout=5,
        )
        results.append(resp.status_code)

    try:
        t_first = threading.Thread(target=post_one)
        t_first.start()
        # Wait briefly until slow_service acquires its sync lock.
        for _ in range(40):
            if slow_service.busy:
                break
            threading.Event().wait(0.01)
        assert slow_service.busy
        busy_resp = requests.post(
            f"{slow_url}/render",
            json={"data": "0x01", "sync_mode": "SYNC"},
            timeout=5,
        )
        assert busy_resp.status_code == 409
        assert busy_resp.json()["error"]["code"] == "BUSY"
        t_first.join(timeout=5)
        assert results == [200]
    finally:
        slow_server.shutdown()
        slow_server.server_close()
        slow_thread.join(timeout=5)

    # Verify TapeReplayer replays captured tape with replay=True.
    replay_service = OutputStravaService(replayer=TapeReplayer(tape_path))
    status, replayed = replay_service.render({"data": "0x7B", "sync_mode": "SYNC"})
    assert status == 200
    assert replayed["replay"] is True
    assert replayed["render"]["decimal"] == "123"

    # Verify CLI render command accepts both hex and decimal.
    cli.main(["render", "123"])
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["data"] == "0x7B"
    assert cli_out["decimal"] == "123"


def test_strava_client_direct_access_token():
    client = StravaClient(
        access_token="tok_direct",
        client_id="",
        client_secret="",
        refresh_token="",
    )
    assert client.is_configured() is True
    assert client.get_access_token() == "tok_direct"
    client.close()



def test_ascii_text_mode_buffers_until_newline():
    from output_strava import text as text_mode
    from output_strava.server import OutputStravaService

    svc = OutputStravaService(dry_run=True)
    frame = {"cycle_id": 1, "bus_type": "DATA", "src": "N8N_CU", "dst": "STRAVA_GPU", "op": "RENDER",
             "addr": "0x21", "sync_mode": "SYNC", "glyph_set": "ascii"}
    results = [svc.render({**frame, "data": h})[1]["render"] for h in ("0x48", "0x69", "0x0A")]
    assert [r["flushed"] for r in results] == [False, False, True]
    assert results[1]["text_buffer"] == "HI"            # lower case drawn as upper case
    assert results[2]["text"] == "HI" and results[2]["activity_url"]
    assert results[2]["point_count"] == len(text_mode.line_points(["H", "I"]))
    # plain renders are unchanged
    assert svc.render({**frame, "glyph_set": None, "data": "0x07"})[1]["render"]["decimal"] == "7"


def test_text_line_timestamps_increase():
    from output_strava import text as text_mode
    pts = text_mode.line_points(list("HELLO CAMHAC"))
    times = [p[2] for p in pts]
    assert all(b >= a for a, b in zip(times, times[1:]))
