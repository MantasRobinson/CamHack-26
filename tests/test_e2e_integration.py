"""Full 7-service end-to-end HTTP integration tests for OOS-8 on ISA v1.

Boots all subsystems as real localhost HTTP services in offline/mock backend mode
with ZERO --mock flags on control_calendar (all 5 CU adapters talk over HTTP).
"""

from __future__ import annotations

import json
import socket
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest
import uvicorn

REPO_ROOT = Path(__file__).resolve().parents[1]
MEM_DIR = REPO_ROOT / "components" / "memory_spotify"
CU_DIR = REPO_ROOT / "components" / "control_calendar"
GPU_SRC = REPO_ROOT / "components" / "gpu_sheets" / "src"
for _p in (str(MEM_DIR), str(CU_DIR), str(GPU_SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from alu_maps import COMPONENT_DIR as ALU_DIR  # noqa: E402
from alu_maps.engine import FakeBackend, MapsALU, NumberLine  # noqa: E402
from alu_maps.server import create_app as create_alu_app  # noqa: E402
from chatinput.server import InputService, create_app as create_input_app  # noqa: E402
from chessdisk.server import build_service as build_disk_service, create_app as create_disk_app  # noqa: E402
from control_calendar.adapters import build as build_adapters  # noqa: E402
from control_calendar.calendar_rom import CalendarROM, FakeCalendar  # noqa: E402
from control_calendar.sequencer import Machine  # noqa: E402
from control_calendar.server import Hub as CuHub, create_app as create_cu_app  # noqa: E402
from control_calendar.setup import setup_calendars  # noqa: E402
from gpu_sheets.gpu import OPS as GPU_OPS, GpuEmulator  # noqa: E402
from gpu_sheets.service import GpuService, make_handler as make_gpu_handler  # noqa: E402
from gpu_sheets.sheets import MemorySheet  # noqa: E402
from output_strava import DryRunStravaClient, OutputStravaService, create_server as create_out_server  # noqa: E402
from spotify_mem import ServiceConfig as MemConfig, create_app as create_mem_app  # noqa: E402
from tools.assemble import assemble as assemble_v1  # noqa: E402
from wikiclock import ClockHub, WebhookDispatcher, WikiClock  # noqa: E402
from wikiclock.web import create_server as create_clk_server  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _UvicornRunner:
    def __init__(self, app, name: str) -> None:
        self.port = _free_port()
        self.base_url = f"http://127.0.0.1:{self.port}"
        config = uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error")
        self._server = uvicorn.Server(config)
        self._server.install_signal_handlers = lambda: None
        self._thread = threading.Thread(target=self._server.run, name=f"e2e-{name}", daemon=True)

    def start(self) -> str:
        self._thread.start()
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if not self._thread.is_alive():
                raise RuntimeError(f"{self._thread.name} exited prematurely")
            try:
                r = httpx.get(f"{self.base_url}/health", timeout=0.5)
                if r.status_code == 200:
                    return self.base_url
            except httpx.HTTPError:
                pass
            time.sleep(0.05)
        raise TimeoutError(f"Timed out waiting for {self._thread.name} on {self.base_url}")

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=5.0)


@pytest.fixture(scope="module")
def oos8_stack():
    # 1. MAPS_ALU
    nl = NumberLine(json.loads((ALU_DIR / "number_line.json").read_text(encoding="utf-8")))
    alu_backend = FakeBackend(nl, delay_s=(0, 0), seed=1)
    alu_app = create_alu_app(MapsALU(alu_backend, nl, {"dummy": True}), alu_backend, "fake")
    alu_srv = _UvicornRunner(alu_app, "alu")
    alu_url = alu_srv.start()

    # 2. SPOTIFY_MEM (Harvard split, mock_mode=True)
    mem_cfg = MemConfig(
        memory_layout="split",
        bank_size=48,
        mock_mode=True,
        sync_mode="SYNC",
        min_request_interval_ms=0,
        mock_cdn_lag_ms=0,
        telemetry_url="",
    )
    mem_srv = _UvicornRunner(create_mem_app(config=mem_cfg), "memory")
    mem_url = mem_srv.start()

    # 3. LICHESS_HDD (FakeLichessClient)
    disk_srv = _UvicornRunner(
        create_disk_app(build_disk_service(fake=True, sectors=8, stale_reads=0)),
        "disk",
    )
    disk_url = disk_srv.start()

    # 4. TWITCH_IN (fake HTTP-injectable latch)
    input_service = InputService(fake=True, default_sync_timeout_s=5.0)
    in_srv = _UvicornRunner(create_input_app(input_service), "input")
    in_url = in_srv.start()

    # 5. STRAVA_GPU (dry-run stdlib HTTP server)
    out_service = OutputStravaService(client=DryRunStravaClient(delay_s=0.0))
    out_http = create_out_server(out_service, host="127.0.0.1", port=0)
    out_url = f"http://127.0.0.1:{out_http.server_address[1]}"
    out_thread = threading.Thread(
        target=out_http.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    out_thread.start()

    # 6. GPU_SHEETS (emulator + in-memory sheet): VRAM 0x30..0xFF
    gpu_service = GpuService(MemorySheet(), GpuEmulator(), poll_s=0.01, log=lambda *_: None)
    gpu_service.start()
    gpu_http = ThreadingHTTPServer(("127.0.0.1", 0), make_gpu_handler(gpu_service))
    gpu_http.daemon_threads = True
    gpu_url = f"http://127.0.0.1:{gpu_http.server_address[1]}"
    gpu_thread = threading.Thread(target=gpu_http.serve_forever, daemon=True)
    gpu_thread.start()

    # 7. GCAL_CU (fake calendar, ZERO --mock flags: all 6 adapters talk over HTTP)
    cal = FakeCalendar()
    ids = setup_calendars(cal, log=lambda *_: None)
    subs = build_adapters(
        {
            "alu": alu_url,
            "memory": mem_url,
            "disk": disk_url,
            "input": in_url,
            "output": out_url,
            "vram": gpu_url,
        },
        mock=set(),
    )
    cu_hub = CuHub()
    cu_machine = Machine(
        CalendarROM(cal, ids),
        subs,
        cu_hub.publish,
        sync_mode="SYNC",
        clock="wikipedia",
        log=lambda *_: None,
    )
    cu_srv = _UvicornRunner(create_cu_app(cu_machine, cu_hub), "cu")
    cu_url = cu_srv.start()

    # 8. WIKI_CLK (ClockHub + WebhookDispatcher -> CU /tick)
    dispatcher = WebhookDispatcher(url=f"{cu_url}/tick", trigger="rising", timeout=10.0)
    clk_hub = ClockHub(WikiClock(), mode="demo", dispatcher=dispatcher)
    clk_stop = threading.Event()
    clk_http = create_clk_server(clk_hub, host="127.0.0.1", port=0, stop_event=clk_stop)
    clk_url = f"http://127.0.0.1:{clk_http.server_address[1]}"
    clk_thread = threading.Thread(
        target=clk_http.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    clk_thread.start()

    try:
        yield {
            "alu": alu_url,
            "memory": mem_url,
            "disk": disk_url,
            "input": in_url,
            "output": out_url,
            "gpu": gpu_url,
            "cu": cu_url,
            "clock": clk_url,
            "cu_machine": cu_machine,
            "clk_hub": clk_hub,
        }
    finally:
        clk_stop.set()
        dispatcher.close()
        clk_http.shutdown()
        clk_http.server_close()
        clk_thread.join(timeout=5.0)
        cu_srv.stop()
        gpu_http.shutdown()
        gpu_http.server_close()
        gpu_thread.join(timeout=5.0)
        out_http.shutdown()
        out_http.server_close()
        out_thread.join(timeout=5.0)
        in_srv.stop()
        disk_srv.stop()
        mem_srv.stop()
        alu_srv.stop()


def test_e2e_health_and_fib_short_over_real_http(oos8_stack):
    for key in ("alu", "memory", "disk", "input", "output", "gpu", "cu", "clock"):
        r = httpx.get(f"{oos8_stack[key]}/health", timeout=5.0)
        assert r.status_code == 200, f"{key} /health returned {r.status_code}: {r.text}"

    cu_health = httpx.get(f"{oos8_stack['cu']}/health", timeout=5.0).json()
    assert cu_health["subsystems"] == {
        "alu": "live",
        "memory": "live",
        "disk": "live",
        "input": "live",
        "output": "live",
        "vram": "live",
    }

    cu_url = oos8_stack["cu"]
    cu_machine: Machine = oos8_stack["cu_machine"]
    clk_hub: ClockHub = oos8_stack["clk_hub"]
    clk_hub.reset()

    load_resp = httpx.post(
        f"{cu_url}/control",
        json={"action": "load", "program": "fib_short", "sync_mode": "SYNC"},
        timeout=10.0,
    )
    assert load_resp.status_code == 200
    assert load_resp.json()["state"]["pc"] == "0x00"

    run_resp = httpx.post(f"{cu_url}/control", json={"action": "run"}, timeout=5.0)
    assert run_resp.status_code == 200

    for _ in range(120):
        st = httpx.get(f"{cu_url}/state", timeout=5.0).json()
        if st["halted"]:
            break
        clk_hub.step()
        assert clk_hub.dispatcher.wait_idle(timeout=10.0)
        assert cu_machine.wait_idle(timeout_s=10.0)

    final_state = httpx.get(f"{cu_url}/state", timeout=5.0).json()
    assert final_state["halted"] is True
    assert final_state["outputs"] == ["0x00", "0x01", "0x01", "0x02", "0x03"]

    # Next rising edge sees halted: true from CU /tick and auto-pauses wikiclock.
    if clk_hub.clock.level == 1:
        clk_hub.step()  # falling edge (skipped by rising trigger)
    clk_hub.step()  # rising edge -> CU returns halted=True
    assert clk_hub.dispatcher.wait_idle(timeout=5.0)
    assert clk_hub.halted_by_cu is True
    assert clk_hub.paused is True

    preview = httpx.get(f"{oos8_stack['output']}/api/preview", timeout=5.0).json()
    assert preview["data"] == "0x03"
    assert preview["last_render"]["decimal"] == "3"


def test_e2e_twitch_input_and_lichess_disk_over_real_http(oos8_stack):
    cu_url = oos8_stack["cu"]
    mem_url = oos8_stack["memory"]
    in_url = oos8_stack["input"]
    disk_url = oos8_stack["disk"]
    cu_machine: Machine = oos8_stack["cu_machine"]
    clk_hub: ClockHub = oos8_stack["clk_hub"]

    asm_src = """
        IN  R0
        LDI R1, 0x02
        ST  R1, 0x22
        DSK R0, 0x01
        LDI R2, 0x00
        DSK R2, 0x00
        OUT R2
        HLT
    """
    words = assemble_v1(asm_src)
    assert httpx.post(f"{mem_url}/rom/load", json={"words": words}, timeout=5.0).status_code == 200
    assert httpx.post(f"{cu_url}/control", json={"action": "reset"}, timeout=5.0).status_code == 200
    assert httpx.post(f"{in_url}/fake/push", json={"byte": "0x2A"}, timeout=5.0).status_code == 200
    assert httpx.get(f"{in_url}/latch", timeout=5.0).json()["ready"] is True

    clk_hub.reset()
    clk_hub.resume()
    assert httpx.post(f"{cu_url}/control", json={"action": "run"}, timeout=5.0).status_code == 200

    for _ in range(30):
        st = httpx.get(f"{cu_url}/state", timeout=5.0).json()
        if st["halted"]:
            break
        clk_hub.step()
        assert clk_hub.dispatcher.wait_idle(timeout=10.0)
        assert cu_machine.wait_idle(timeout_s=10.0)

    st = httpx.get(f"{cu_url}/state", timeout=5.0).json()
    assert st["halted"] is True
    assert st["regs"]["R0"] == "0x2A"
    assert st["regs"]["R2"] == "0x2A"
    assert st["outputs"] == ["0x2A"]
    assert httpx.get(f"{in_url}/latch", timeout=5.0).json()["ready"] is False
    assert httpx.get(f"{disk_url}/disk/sector", timeout=5.0).json()["data"] == "0x02"
    assert httpx.get(f"{disk_url}/disk/data", timeout=5.0).json()["data"] == "0x2A"


def test_e2e_memory_bulk_ram_and_async_input_stale(oos8_stack):
    mem_url = oos8_stack["memory"]
    in_url = oos8_stack["input"]

    ram_resp = httpx.get(f"{mem_url}/mem/ram", timeout=5.0)
    assert ram_resp.status_code == 200
    ram_body = ram_resp.json()
    assert len(ram_body["ram"]) == 32

    # Empty latch in ASYNC returns last latched value (0x2A from previous test) with stale=True
    async_read = httpx.post(f"{in_url}/latch/read", json={"sync_mode": "ASYNC"}, timeout=2.0)
    assert async_read.status_code == 200
    body = async_read.json()
    assert body["data"] == "0x2A"
    assert body["stale"] is True


@pytest.mark.skipif("TILE" not in GPU_OPS, reason="needs the gpu_sheets tile map (feat/GPU)")
def test_e2e_snake_eats_over_real_http(oos8_stack):
    """snake.asm (44 instructions, over the old 48-byte ROM limit) on live HTTP: Spotify mock ROM
    and RAM, Maps fake ALU, Lichess fake disk (the food list), Twitch fake latch, Strava dry run
    (the score) and the GPU's tile map. The Twitch latch is a keypress (each IN takes one byte),
    so one heading is pushed per move: four moves right, the fourth onto the food at 0xA9."""
    from control_calendar.programs import load_words
    from control_calendar.isa import VRAM_BASE
    from tools import snake_seed

    cu_url, in_url, gpu_url = oos8_stack["cu"], oos8_stack["input"], oos8_stack["gpu"]
    cu_machine: Machine = oos8_stack["cu_machine"]
    snake_seed.seed_live(gpu_url, oos8_stack["disk"], log=lambda *_: None)
    words = load_words("snake")
    assert len(words) > 24
    r = httpx.post(f"{oos8_stack['memory']}/rom/load", json={"words": words}, timeout=5.0)
    assert r.status_code == 200, r.text
    assert httpx.post(f"{cu_url}/control", json={"action": "reset"}, timeout=5.0).status_code == 200
    for _ in range(4):
        assert httpx.post(f"{in_url}/fake/push", json={"byte": "0x01"}, timeout=5.0).status_code == 200

    def tiles():
        return httpx.get(f"{gpu_url}/api/state", timeout=5.0).json()["tiles"]

    for _ in range(300):
        if tiles()[0xC7 - VRAM_BASE] == 3:                 # the next food, from disk sector 1
            break
        assert httpx.post(f"{cu_url}/control", json={"action": "step"}, timeout=5.0).status_code == 200
        assert cu_machine.wait_idle(timeout_s=30.0)
        assert cu_machine.state != "paused", "the CU faulted"
    st = httpx.get(f"{cu_url}/state", timeout=5.0).json()
    assert st["ram"][0x08] == "0xA9" and st["ram"][0x09] == "0xA6"   # 4 long: it grew
    assert st["ram"][0x0B] == "0x01" and st["outputs"] == ["0x01"]
    t = tiles()
    assert [t[a - VRAM_BASE] for a in (0xA6, 0xA7, 0xA8, 0xA9, 0xC7)] == [0x01, 0x01, 0x01, 0x02, 0x03]
