"""Tests for the Spotify RAM & ROM subsystem (OOS-8 v0.1.1) in MOCK_MODE."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

COMPONENT_DIR = Path(__file__).resolve().parents[1]
if str(COMPONENT_DIR) not in sys.path:
    sys.path.insert(0, str(COMPONENT_DIR))

from lut_tool import (  # noqa: E402
    extract_lut_from_playlist_items,
    parse_nibble,
    parse_playlist_id,
    parse_track_uri,
    set_lut_entry,
)
from oos8_asm import SPOTIFY_LUT, assemble, assemble_bytes  # noqa: E402
from spotify_mem import ServiceConfig, create_app  # noqa: E402


def _make_client(**overrides) -> TestClient:
    cfg = ServiceConfig(
        memory_layout=overrides.get("memory_layout", "unified"),
        bank_size=overrides.get("bank_size", 48),
        mock_mode=overrides.get("mock_mode", True),
        sync_mode=overrides.get("sync_mode", "SYNC"),
        min_request_interval_ms=overrides.get("min_request_interval_ms", 0),
        mock_cdn_lag_ms=overrides.get("mock_cdn_lag_ms", 150),
        listen_cooldown_s=overrides.get("listen_cooldown_s", 3.0),
        telemetry_url=overrides.get("telemetry_url", "http://127.0.0.1:8080/emit"),
        ram_playlist_id=overrides.get("ram_playlist_id", "mock_ram_id"),
        rom_playlist_id=overrides.get("rom_playlist_id", "mock_rom_id"),
        ram_bank1_playlist_id=overrides.get("ram_bank1_playlist_id", ""),
        client_id=overrides.get("client_id", "test_cid"),
        client_secret=overrides.get("client_secret", "test_csec"),
        refresh_token=overrides.get("refresh_token", "test_rtok"),
    )
    app = create_app(config=cfg, http_client=overrides.get("http_client"))
    return TestClient(app)


def test_countdown_asm_exact_bytes_and_lut_encoding():
    source = (COMPONENT_DIR / "countdown.asm").read_text(encoding="utf-8")
    compiled = assemble(source)
    expected = [
        0x01, 0x0E,
        0x31, 0x00,
        0x12, 0x0F,
        0x21, 0x0A,
        0x20, 0x02,
        0x31, 0x00,
        0x00, 0x00,
        0x05, 0x01,
    ]
    assert compiled["bytes"] == expected
    assert " ".join(f"{b:02X}" for b in compiled["bytes"]) == (
        "01 0E 31 00 12 0F 21 0A 20 02 31 00 00 00 05 01"
    )
    assert len(compiled["tracks"]) == len(expected) * 2
    assert compiled["tracks"][0] == SPOTIFY_LUT[0x0]
    assert compiled["tracks"][1] == SPOTIFY_LUT[0x1]
    assert compiled["tracks"][2] == SPOTIFY_LUT[0x0]
    assert compiled["tracks"][3] == SPOTIFY_LUT[0xE]


def test_assembler_directives_labels_and_all_opcodes():
    src = """
    ; Full OOS-8 v0.1.1 opcode coverage
    start:  LOADI 0x05
            STORE val
            LOAD  val
            ADD   val
            ADDI  1
            SUB   val
            SUBI  0x01
            JMP   next
    next:   JZ    branch
            JNZ   branch
            JC    branch
    branch: IN
            OUT
            NOP
            HALT
            .org 0x20
    val:    .byte 0x10, 20
    """
    raw = assemble_bytes(src)
    assert raw[:30] == [
        0x02, 0x05,  # LOADI 0x05
        0x03, 0x20,  # STORE 0x20
        0x01, 0x20,  # LOAD 0x20
        0x10, 0x20,  # ADD 0x20
        0x11, 0x01,  # ADDI 1
        0x12, 0x20,  # SUB 0x20
        0x13, 0x01,  # SUBI 1
        0x20, 0x10,  # JMP next (0x10)
        0x21, 0x16,  # JZ branch (0x16)
        0x22, 0x16,  # JNZ branch (0x16)
        0x23, 0x16,  # JC branch (0x16)
        0x30, 0x00,  # IN
        0x31, 0x00,  # OUT
        0x0F, 0x00,  # NOP
        0x00, 0x00,  # HALT
    ]
    assert raw[30:32] == [0x00, 0x00]
    assert raw[32:34] == [0x10, 20]


def test_memory_endpoints_flash_fetch_read_write_and_dump():
    source = (COMPONENT_DIR / "countdown.asm").read_text(encoding="utf-8")
    compiled = assemble(source)

    with _make_client() as client:
        health = client.get("/health").json()
        assert health["status"] == "ok"
        assert health["sync_mode"] == "SYNC"
        assert health["memory_layout"] == "unified"
        assert health["mock_mode"] is True
        assert health["bank_size"] == 48
        assert health["seq"] == 0

        init_res = client.post("/mem/init")
        assert init_res.status_code == 200
        assert init_res.json()["tracks_written"] == 96
        assert init_res.json()["seq"] == 1

        flash_res = client.post("/mem/flash", json=compiled)
        assert flash_res.status_code == 200
        assert flash_res.json()["bytes_flashed"] == 16
        assert flash_res.json()["seq"] == 2

        fetch0 = client.get("/fetch/0").json()
        assert fetch0["pc"] == 0
        assert fetch0["opcode"] == 0x01
        assert fetch0["operand"] == 0x0E
        assert fetch0["mnemonic"] == "LOAD"
        assert fetch0["op_class"] == "MEMORY"
        assert fetch0["raw_bytes"] == [0x01, 0x0E]
        assert len(fetch0["tracks"]) == 4

        mem14 = client.get("/mem/14").json()
        assert mem14["addr"] == 14
        assert mem14["value"] == 5
        assert mem14["hex"] == "0x05"
        assert mem14["stale_read"] is False

        put14 = client.put("/mem/14", json={"value": 0x2A})
        assert put14.status_code == 200
        assert put14.json()["seq"] == 3
        assert put14.json()["hex"] == "0x2A"

        # Verify neighboring bytes 13 and 15 were untouched
        assert client.get("/mem/13").json()["value"] == 0x00
        assert client.get("/mem/14").json()["value"] == 0x2A
        assert client.get("/mem/15").json()["value"] == 0x01

        dump = client.get("/mem/dump").json()
        assert dump["bank_size"] == 48
        assert len(dump["bytes"]) == 48
        assert len(dump["tracks"]) == 96
        assert dump["bytes"][:16] == [
            0x01, 0x0E, 0x31, 0x00, 0x12, 0x0F, 0x21, 0x0A,
            0x20, 0x02, 0x31, 0x00, 0x00, 0x00, 0x2A, 0x01,
        ]


def test_sync_vs_async_mode_toggle_and_stale_read():
    with _make_client(mock_cdn_lag_ms=200) as client:
        client.post("/mem/init")
        client.put("/mem/20", json={"value": 0xAA})

        # SYNC guarantees fresh read immediately after write
        read_sync = client.get("/mem/20").json()
        assert read_sync["value"] == 0xAA
        assert read_sync["stale_read"] is False

        # Toggle to ASYNC
        mode_res = client.post("/mode", json={"sync_mode": "ASYNC"})
        assert mode_res.status_code == 200
        assert mode_res.json()["sync_mode"] == "ASYNC"

        # Write new value; immediate read observes stale CDN state
        client.put("/mem/20", json={"value": 0xBB})
        stale = client.get("/mem/20").json()
        assert stale["value"] == 0xAA
        assert stale["stale_read"] is True

        # After CDN lag window passes, read converges
        time.sleep(0.25)
        converged = client.get("/mem/20").json()
        assert converged["value"] == 0xBB
        assert converged["stale_read"] is False

        # Toggle back to SYNC
        assert client.post("/mode", json={"sync_mode": "SYNC"}).json()["sync_mode"] == "SYNC"


def test_split_layout_listen_cooldown_and_quota_failover():
    source = (COMPONENT_DIR / "countdown.asm").read_text(encoding="utf-8")
    compiled = assemble(source)

    with _make_client(memory_layout="split", listen_cooldown_s=3.0) as client:
        client.post("/mem/init")
        client.post("/mem/flash", json=compiled)

        # ROM has program while RAM at addr 0 stays 0x00
        assert client.get("/fetch/0").json()["raw_bytes"] == [0x01, 0x0E]
        assert client.get("/mem/0").json()["value"] == 0x00

        # Listen cooldown: first succeeds, immediate second returns 429
        assert client.post("/listen/0").status_code == 200
        second = client.post("/listen/1")
        assert second.status_code == 429
        assert "Retry-After" in second.headers

    # Simulate live mode HTTP 429 QUOTA_EXCEEDED -> automatic failover to mock mode
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "accounts.spotify.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        if request.url.host == "api.spotify.com":
            return httpx.Response(
                429,
                headers={"Retry-After": "60"},
                content=json.dumps({"error": {"status": 429, "message": "QUOTA_EXCEEDED"}}).encode(),
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(_handler)
    async_client = httpx.AsyncClient(transport=transport)
    with _make_client(mock_mode=False, http_client=async_client) as live_client:
        res = live_client.get("/mem/0")
        assert res.status_code == 200
        body = res.json()
        assert body["failover_mock"] is True
        assert body["value"] == 0
        assert live_client.get("/health").json()["failover_mock"] is True


def _run_oos8_test_vm(program_bytes: list[int], inputs: list[int] | None = None) -> list[int]:
    """Minimal test-only OOS-8 v0.1.1 VM to verify sample .asm programs."""
    mem = list(program_bytes) + [0] * (48 - len(program_bytes))
    queue = list(inputs or [])
    outputs: list[int] = []
    a = 0
    pc = 0
    z = False
    c = False

    for _ in range(500):
        op = mem[pc]
        x = mem[pc + 1]
        next_pc = pc + 2
        if op == 0x00:  # HALT
            return outputs
        if op == 0x01:  # LOAD
            a = mem[x]
        elif op == 0x02:  # LOADI
            a = x
        elif op == 0x03:  # STORE
            mem[x] = a
        elif op == 0x0F:  # NOP
            pass
        elif op in (0x10, 0x11):  # ADD / ADDI
            rhs = mem[x] if op == 0x10 else x
            total = a + rhs
            c = total > 0xFF
            a = total & 0xFF
            z = a == 0
        elif op in (0x12, 0x13):  # SUB / SUBI
            rhs = mem[x] if op == 0x12 else x
            diff = a - rhs
            c = diff < 0
            a = diff & 0xFF
            z = a == 0
        elif op == 0x20:  # JMP
            next_pc = x
        elif op == 0x21 and z:  # JZ
            next_pc = x
        elif op == 0x22 and not z:  # JNZ
            next_pc = x
        elif op == 0x23 and c:  # JC
            next_pc = x
        elif op == 0x30:  # IN
            a = queue.pop(0) & 0xFF
        elif op == 0x31:  # OUT
            outputs.append(a)
        pc = next_pc
    raise AssertionError("Program did not halt within 500 cycles")


def test_sample_programs_assemble_within_48_bytes_and_execute():
    programs_dir = COMPONENT_DIR / "programs"
    asm_files = sorted(programs_dir.glob("*.asm"))
    assert {p.name for p in asm_files} == {
        "add_inputs.asm",
        "countdown_input.asm",
        "fibonacci.asm",
    }

    compiled: dict[str, list[int]] = {}
    for path in asm_files:
        raw = assemble_bytes(path.read_text(encoding="utf-8"))
        assert 1 <= len(raw) <= 48, f"{path.name} exceeded 48 bytes ({len(raw)})"
        compiled[path.name] = raw

    assert _run_oos8_test_vm(compiled["fibonacci.asm"]) == [
        1, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233
    ]
    assert _run_oos8_test_vm(compiled["add_inputs.asm"], inputs=[19, 23]) == [42]
    assert _run_oos8_test_vm(compiled["countdown_input.asm"], inputs=[4]) == [4, 3, 2, 1, 0]
    assert _run_oos8_test_vm(compiled["countdown_input.asm"], inputs=[0]) == [0]


def test_lut_tool_rejects_duplicates_and_updates_cleanly(tmp_path: Path):
    tmp_lut = tmp_path / "lut.json"
    tmp_lut.write_text((COMPONENT_DIR / "lut.json").read_text(encoding="utf-8"), encoding="utf-8")

    assert parse_nibble("0xF") == 15
    assert parse_nibble("a") == 10
    assert (
        parse_track_uri("https://open.spotify.com/intl-en/track/1111111111111111111111?si=xyz")
        == "spotify:track:1111111111111111111111"
    )

    with pytest.raises(ValueError, match="Duplicate track rejected"):
        set_lut_entry("0x1", SPOTIFY_LUT[0], lut_path=tmp_lut)

    # Ensure rejected duplicate did not mutate lut.json
    assert json.loads(tmp_lut.read_text(encoding="utf-8")) == SPOTIFY_LUT

    updated = set_lut_entry(
        "0xF",
        "https://open.spotify.com/track/1111111111111111111111?si=demo",
        lut_path=tmp_lut,
    )
    assert updated[15] == "spotify:track:1111111111111111111111"
    assert json.loads(tmp_lut.read_text(encoding="utf-8"))[15] == "spotify:track:1111111111111111111111"


def test_player_html_lut_metadata_and_token_endpoints():
    with _make_client() as client:
        player_res = client.get("/player")
        assert player_res.status_code == 200
        assert "text/html" in player_res.headers["content-type"]
        assert "OOS-8 Spotify RAM Visualizer" in player_res.text
        assert "https://sdk.scdn.co/spotify-player.js" in player_res.text

        meta_res = client.get("/lut/metadata")
        assert meta_res.status_code == 200
        meta_body = meta_res.json()
        assert meta_body["mock"] is True
        assert len(meta_body["tracks"]) == 16
        assert meta_body["tracks"][0]["hex"] == "0x0"
        assert meta_body["tracks"][15]["hex"] == "0xF"

        tok_res = client.get("/player/token")
        assert tok_res.status_code == 200
        assert tok_res.json() == {"access_token": None, "mock_mode": True, "expires_in_s": 0}

    # Live mode metadata caching + single-track /tracks/{id} + /player/token secrecy + device_id forwarding
    seen_track_paths: list[str] = []
    play_queries: list[str] = []

    def _live_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "accounts.spotify.com":
            return httpx.Response(200, json={"access_token": "short_lived_tok", "expires_in": 3600})
        if request.url.host == "api.spotify.com":
            if request.url.path.startswith("/v1/tracks/"):
                assert "ids=" not in str(request.url)
                seen_track_paths.append(request.url.path)
                tid = request.url.path.rsplit("/", 1)[-1]
                return httpx.Response(
                    200,
                    json={
                        "name": f"Track-{tid[:4]}",
                        "artists": [{"name": "Artist One"}],
                        "album": {"images": [{"url": "https://img.example/lg.jpg"}, {"url": "https://img.example/sm.jpg"}]},
                    },
                )
            if request.url.path == "/v1/me/player/play":
                play_queries.append(str(request.url))
                return httpx.Response(204)
        return httpx.Response(404)

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(_live_handler))
    with _make_client(mock_mode=False, http_client=async_client) as live_client:
        tok = live_client.get("/player/token")
        assert tok.status_code == 200
        tok_json = tok.json()
        assert tok_json["access_token"] == "short_lived_tok"
        assert tok_json["mock_mode"] is False
        assert "test_csec" not in tok.text
        assert "test_rtok" not in tok.text

        meta1 = live_client.get("/lut/metadata")
        assert meta1.status_code == 200
        assert len(meta1.json()["tracks"]) == 16
        assert meta1.json()["tracks"][0]["album_art"] == "https://img.example/sm.jpg"
        assert len(seen_track_paths) == 16

        # Second call hits in-memory cache with 0 additional Spotify API calls
        meta2 = live_client.get("/lut/metadata")
        assert meta2.status_code == 200
        assert len(seen_track_paths) == 16

        listen = live_client.post("/listen/2?device_id=web_sdk_dev_99")
        assert listen.status_code == 200
        assert listen.json()["device_id"] == "web_sdk_dev_99"
        assert any("device_id=web_sdk_dev_99" in u for u in play_queries)


def test_out_of_range_bounds_and_optional_bank1():
    with _make_client() as client:
        for method, path, kwargs in [
            ("GET", "/mem/48", {}),
            ("PUT", "/mem/48", {"json": {"value": 1}}),
            ("GET", "/mem/-1", {}),
            ("POST", "/listen/48", {}),
        ]:
            res = client.request(method, path, **kwargs)
            assert res.status_code == 400
            detail = res.json()["detail"]
            assert detail["error"] == "ADDRESS_OUT_OF_RANGE"
            assert detail["bank_size"] == 48
            assert detail["active_limit"] == 48
            assert detail["spec_address_space"] == 256

        pc_res = client.get("/fetch/47")
        assert pc_res.status_code == 400
        assert pc_res.json()["detail"]["error"] == "PC_OUT_OF_RANGE"

        too_big = client.post("/mem/flash", json={"bytes": [0] * 49})
        assert too_big.status_code == 400
        assert too_big.json()["detail"]["error"] == "PROGRAM_TOO_LARGE"

    with _make_client(ram_bank1_playlist_id="mock_ram1_id") as ext_client:
        health = ext_client.get("/health").json()
        assert health["active_ram_size"] == 96
        assert health["bank1_configured"] is True

        assert ext_client.post("/mem/init").json()["tracks_written"] == 192
        assert ext_client.put("/mem/48", json={"value": 0x7B}).status_code == 200
        assert ext_client.get("/mem/48").json()["value"] == 0x7B

        dump = ext_client.get("/mem/dump").json()
        assert dump["bank_size"] == 96
        assert len(dump["bytes"]) == 96
        assert dump["bytes"][48] == 0x7B

        oob = ext_client.get("/mem/96")
        assert oob.status_code == 400
        assert oob.json()["detail"]["active_limit"] == 96


def test_lut_tool_from_playlist_parsing_and_extraction():
    pid = "37i9dQZF1DXcBWIGoYBM5M"
    assert parse_playlist_id(pid) == pid
    assert parse_playlist_id(f"spotify:playlist:{pid}") == pid
    assert parse_playlist_id(f"https://open.spotify.com/playlist/{pid}?si=abc123") == pid
    assert parse_playlist_id(f"https://open.spotify.com/intl-en/playlist/{pid}") == pid
    with pytest.raises(ValueError):
        parse_playlist_id("https://open.spotify.com/track/4cOdK2wGLETKBW3PvgPWqT")

    items = [
        {"item": {"uri": "spotify:local:artist:album:track:123"}},
        {"item": {"uri": "spotify:episode:1111111111111111111111"}},
    ]
    for i in range(18):
        tid = f"{i:02d}" + "A" * 20
        items.append({"item": {"uri": f"spotify:track:{tid}"}})
        if i == 0:
            # Duplicate first track should be skipped cleanly
            items.append({"item": {"uri": f"spotify:track:{tid}"}})

    extracted = extract_lut_from_playlist_items({"items": items})
    assert len(extracted) == 16
    assert len(set(extracted)) == 16
    assert extracted[0] == f"spotify:track:{'00' + 'A' * 20}"
    assert extracted[15] == f"spotify:track:{'15' + 'A' * 20}"

    with pytest.raises(ValueError, match="at least 16 distinct"):
        extract_lut_from_playlist_items({"items": items[:10]})


def test_quota_tracker_and_cached_dump():
    with _make_client() as mock_client:
        health = mock_client.get("/health").json()
        assert "quota" in health
        assert health["quota"]["estimated"] is True
        assert health["quota"]["budget_24h"] == 1000
        assert health["quota"]["calls_24h"] == 0

    spotify_calls: list[tuple[str, str]] = []
    zero_uri = SPOTIFY_LUT[0]
    current_tracks = [zero_uri] * 96
    snap_counter = 1

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal current_tracks, snap_counter
        if request.url.host == "accounts.spotify.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        if request.url.host == "api.spotify.com":
            spotify_calls.append((request.method, request.url.path))
            if request.url.path == "/v1/playlists/mock_ram_id/items" and request.method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "snapshot_id": f"snap-{snap_counter}",
                        "items": [{"item": {"uri": u}} for u in current_tracks],
                    },
                )
            if request.url.path == "/v1/playlists/mock_ram_id/items" and request.method == "PUT":
                payload = json.loads(request.content.decode("utf-8"))
                current_tracks = list(payload["uris"])
                snap_counter += 1
                return httpx.Response(200, json={"snapshot_id": f"snap-{snap_counter}"})
            if request.url.path == "/v1/playlists/mock_ram_id" and request.method == "GET":
                return httpx.Response(200, json={"snapshot_id": f"snap-{snap_counter}"})
            if request.url.path == "/v1/me/player/play":
                return httpx.Response(
                    429,
                    headers={"Retry-After": "120"},
                    content=json.dumps({"error": {"status": 429, "message": "QUOTA_EXCEEDED"}}).encode(),
                )
        return httpx.Response(404)

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    with _make_client(mock_mode=False, http_client=async_client) as live_client:
        put_res = live_client.put("/mem/0", json={"value": 0x5A})
        assert put_res.status_code == 200
        calls_after_write = len(spotify_calls)
        assert calls_after_write >= 2

        # Cached dump must make 0 Spotify API calls and still decode 0x5A
        cached_dump = live_client.get("/mem/dump?cached=true").json()
        assert cached_dump["cached"] is True
        assert cached_dump["bytes"][0] == 0x5A
        assert len(spotify_calls) == calls_after_write

        q1 = live_client.get("/health").json()["quota"]
        assert q1["calls_24h"] == calls_after_write
        assert q1["remaining_est"] == 1000 - calls_after_write

        # Trigger 429 QUOTA_EXCEEDED and confirm retry_after_s is recorded
        live_client.post("/listen/0")
        q2 = live_client.get("/health").json()["quota"]
        assert q2["retry_after_s"] > 0


def test_quota_tracker_resets_when_app_fingerprint_changes(tmp_path: Path):
    from spotify_mem import QuotaTracker

    state_file = tmp_path / ".spotify_quota.json"
    q_app1 = QuotaTracker(budget_24h=1000, state_path=state_file, app_fingerprint="app_aaa")
    q_app1.record_call()
    q_app1.record_429(3600)
    assert q_app1.snapshot()["calls_24h"] == 1
    assert q_app1.snapshot()["retry_after_s"] > 0

    # Same app fingerprint reloads persisted state
    q_same = QuotaTracker(budget_24h=1000, state_path=state_file, app_fingerprint="app_aaa")
    assert q_same.snapshot()["calls_24h"] == 1
    assert q_same.snapshot()["retry_after_s"] > 0

    # Different app fingerprint resets quota & cooldown cleanly
    q_app2 = QuotaTracker(budget_24h=1000, state_path=state_file, app_fingerprint="app_bbb")
    assert q_app2.snapshot()["calls_24h"] == 0
    assert q_app2.snapshot()["retry_after_s"] == 0


def test_live_read_byte_uses_targeted_offset_and_limit_2():
    seen_queries: list[tuple[str, dict[str, str]]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "accounts.spotify.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        if request.url.host == "api.spotify.com" and request.url.path == "/v1/playlists/mock_ram_id/items":
            seen_queries.append((request.url.path, dict(request.url.params)))
            return httpx.Response(
                200,
                json={
                    "snapshot_id": "snap-42",
                    "items": [
                        {"item": {"uri": SPOTIFY_LUT[0xA]}},
                        {"item": {"uri": SPOTIFY_LUT[0x5]}},
                    ],
                },
            )
        return httpx.Response(404)

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    with _make_client(mock_mode=False, http_client=async_client) as live_client:
        res = live_client.get("/mem/14")
        assert res.status_code == 200
        body = res.json()
        assert body["addr"] == 14
        assert body["value"] == 0xA5
        assert body["hex"] == "0xA5"
        assert body["snapshot_id"] == "snap-42"
        assert body["tracks"] == [SPOTIFY_LUT[0xA], SPOTIFY_LUT[0x5]]
        assert seen_queries == [("/v1/playlists/mock_ram_id/items", {"limit": "2", "offset": "28"})]


def test_isa_v1_split_endpoints_and_instruction_indexed_fetch():
    with _make_client(memory_layout="split") as client:
        words = [
            ["0x10", "0x00"],  # LDI R0, 0x00
            ["0x11", "0x05"],  # LDI R1, 0x05
            ["0x60", "0x01"],  # ADD R0, R1
            ["0xF0", "0x00"],  # HLT
        ]
        load_res = client.post("/rom/load", json={"words": words})
        assert load_res.status_code == 200
        assert load_res.json()["ok"] is True
        assert load_res.json()["words_loaded"] == 4

        # Fetch by hex instruction index (k -> tracks 4k..4k+3)
        f0 = client.get("/fetch/0x00").json()
        assert f0["word"] == ["0x10", "0x00"]
        f2 = client.get("/fetch/0x02").json()
        assert f2["word"] == ["0x60", "0x01"]

        # Write & read RAM via ISA v1 POST endpoints
        w = client.post("/mem/write", json={"addr": "0x04", "data": "0x02", "sync_mode": "SYNC"})
        assert w.status_code == 200
        assert w.json()["data"] == "0x02"
        r = client.post("/mem/read", json={"addr": "0x04", "sync_mode": "SYNC"})
        assert r.status_code == 200
        assert r.json()["data"] == "0x02"

        # Bulk 32-byte RAM readout
        ram = client.get("/mem/ram").json()
        assert len(ram["ram"]) == 32
        assert ram["ram"][4] == "0x02"

        # /mem/reset zeroes RAM without wiping ROM in split layout
        rst = client.post("/mem/reset")
        assert rst.status_code == 200
        assert client.post("/mem/read", json={"addr": "0x04"}).json()["data"] == "0x00"
        assert client.get("/fetch/0x02").json()["word"] == ["0x60", "0x01"]


def test_live_quota_optimizations_for_rom_fetch_and_sync_ram():
    spotify_calls: list[tuple[str, str]] = []
    zero_uri = SPOTIFY_LUT[0]
    playlists: dict[str, list[str]] = {
        "mock_ram_id": [zero_uri] * 96,
        "mock_rom_id": [zero_uri] * 96,
    }
    snaps = {"mock_ram_id": 1, "mock_rom_id": 1}

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "accounts.spotify.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        if request.url.host == "api.spotify.com":
            spotify_calls.append((request.method, request.url.path))
            parts = request.url.path.strip("/").split("/")
            if len(parts) >= 3 and parts[0] == "v1" and parts[1] == "playlists":
                pid = parts[2]
                if len(parts) == 4 and parts[3] == "items" and request.method == "PUT":
                    playlists[pid] = list(json.loads(request.content.decode("utf-8"))["uris"])
                    snaps[pid] += 1
                    return httpx.Response(200, json={"snapshot_id": f"snap-{snaps[pid]}"})
                if len(parts) == 4 and parts[3] == "items" and request.method == "GET":
                    offset = int(request.url.params.get("offset", "0"))
                    limit = int(request.url.params.get("limit", "100"))
                    sliced = playlists[pid][offset : offset + limit]
                    # Omit snapshot_id on targeted reads to verify SYNC skips extra GET /playlists/{id}
                    return httpx.Response(200, json={"items": [{"item": {"uri": u}} for u in sliced]})
                if len(parts) == 3 and request.method == "GET":
                    return httpx.Response(200, json={"snapshot_id": f"snap-{snaps[pid]}"})
        return httpx.Response(404)

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    with _make_client(memory_layout="split", mock_mode=False, http_client=async_client) as client:
        words = [["0x10", "0x00"], ["0x11", "0x05"], ["0x60", "0x01"], ["0xF0", "0x00"]]
        assert client.post("/rom/load", json={"words": words}).status_code == 200
        calls_after_rom = len(spotify_calls)

        # Repeated ROM fetches use 0 Spotify API calls in split layout
        assert client.get("/fetch/0x00").json()["word"] == ["0x10", "0x00"]
        assert client.get("/fetch/0x02").json()["word"] == ["0x60", "0x01"]
        assert client.get("/fetch/0x03").json()["word"] == ["0xF0", "0x00"]
        assert len(spotify_calls) == calls_after_rom

        # /mem/reset seeds RAM cache -> subsequent SYNC write skips pre-write full-bank GET
        assert client.post("/mem/reset").status_code == 200
        calls_before_write = len(spotify_calls)
        assert client.post("/mem/write", json={"addr": "0x04", "data": "0x02", "sync_mode": "SYNC"}).status_code == 200
        # 1 PUT + 1 snapshot_id barrier poll (no pre-write GET /items)
        assert len(spotify_calls) - calls_before_write == 2

        # Bulk SYNC /mem/ram uses 0 Spotify API calls
        calls_before_ram = len(spotify_calls)
        ram = client.get("/mem/ram?sync_mode=SYNC").json()["ram"]
        assert len(ram) == 32 and ram[4] == "0x02"
        assert len(spotify_calls) == calls_before_ram

        # Targeted SYNC read skips fallback GET /playlists/{id} when /items omits snapshot_id
        calls_before_read = len(spotify_calls)
        assert client.post("/mem/read", json={"addr": "0x04", "sync_mode": "SYNC"}).json()["data"] == "0x02"
        assert len(spotify_calls) - calls_before_read == 1





def _words(n: int) -> list[list[str]]:
    """n distinct instruction words (opcode varies by index, operand = index)."""
    return [[f"0x{0x10 + (i % 4):02X}", f"0x{i % 256:02X}"] for i in range(n)]


def test_rom_holds_the_whole_pc_range_in_mock_split_layout():
    with _make_client(memory_layout="split") as client:
        assert client.get("/health").json()["rom_size"] == 512
        words = _words(54)                                   # 108 bytes: more than a RAM bank
        assert client.post("/rom/load", json={"words": words}).status_code == 200
        assert client.get("/fetch/0x00").json()["word"] == words[0]
        assert client.get("/fetch/0x35").json()["word"] == words[53]
        assert client.get("/fetch/0x36").json()["word"] == ["0x00", "0x00"]   # past the program: NOP
        assert client.get("/fetch/0xFF").json()["word"] == ["0x00", "0x00"]
        dump = client.get("/mem/dump?bank=rom").json()
        assert len(dump["bytes"]) == 108 and dump["hex"][106:] == words[53]

        full = _words(256)
        assert client.post("/rom/load", json={"words": full}).status_code == 200
        assert client.get("/fetch/0xFF").json()["word"] == full[255]
        too_big = client.post("/rom/load", json={"words": _words(257)})
        assert too_big.status_code == 400
        assert too_big.json()["detail"]["error"] == "PROGRAM_TOO_LARGE"

        small = _words(3)                                    # reloading a short program clears the rest
        assert client.post("/rom/load", json={"words": small}).status_code == 200
        assert client.get("/fetch/0x02").json()["word"] == small[2]
        assert client.get("/fetch/0x30").json()["word"] == ["0x00", "0x00"]


def test_live_rom_load_writes_and_reads_in_pages_of_100_tracks():
    zero_uri = SPOTIFY_LUT[0]
    playlists: dict[str, list[str]] = {"mock_ram_id": [zero_uri] * 96, "mock_rom_id": [zero_uri] * 96}
    snaps = {"mock_ram_id": 1, "mock_rom_id": 1}
    calls: list[tuple[str, str, int]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "accounts.spotify.com":
            return httpx.Response(200, json={"access_token": "tok", "expires_in": 3600})
        parts = request.url.path.strip("/").split("/")
        pid = parts[2]
        if len(parts) == 4 and request.method in ("PUT", "POST"):
            uris = json.loads(request.content.decode("utf-8"))["uris"]
            assert len(uris) <= 100, "Spotify takes at most 100 tracks per request"
            calls.append((request.method, pid, len(uris)))
            playlists[pid] = list(uris) if request.method == "PUT" else playlists[pid] + list(uris)
            snaps[pid] += 1
            return httpx.Response(200, json={"snapshot_id": f"snap-{snaps[pid]}"})
        if len(parts) == 4 and request.method == "GET":
            offset = int(request.url.params.get("offset", "0"))
            limit = int(request.url.params.get("limit", "100"))
            assert limit <= 100
            calls.append(("GET", pid, offset))
            sliced = playlists[pid][offset : offset + limit]
            return httpx.Response(200, json={"items": [{"item": {"uri": u}} for u in sliced],
                                             "snapshot_id": f"snap-{snaps[pid]}"})
        if len(parts) == 3 and request.method == "GET":
            return httpx.Response(200, json={"snapshot_id": f"snap-{snaps[pid]}"})
        return httpx.Response(404)

    words = _words(200)                                      # 400 bytes = 800 tracks
    client_a = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    with _make_client(memory_layout="split", mock_mode=False, http_client=client_a) as client:
        assert client.post("/rom/load", json={"words": words}).status_code == 200
    writes = [c for c in calls if c[0] in ("PUT", "POST") and c[1] == "mock_rom_id"]
    assert writes == [("PUT", "mock_rom_id", 100)] + [("POST", "mock_rom_id", 100)] * 7
    assert len(playlists["mock_rom_id"]) == 800

    calls.clear()                                            # a fresh service: no ROM cache, read in pages
    client_b = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    with _make_client(memory_layout="split", mock_mode=False, http_client=client_b) as client:
        assert client.get("/fetch/0xC7").json()["word"] == words[199]
        assert client.get("/fetch/0x00").json()["word"] == words[0]
        assert client.get("/fetch/0xC8").json()["word"] == ["0x00", "0x00"]
    pages = [c[2] for c in calls if c[0] == "GET" and c[1] == "mock_rom_id"]
    assert pages == [0, 100, 200, 300, 400, 500, 600, 700, 800]   # read once, then cached
