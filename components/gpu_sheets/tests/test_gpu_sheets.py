import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from gpu_sheets.font import ROM  # noqa: E402
from gpu_sheets.gpu import HEIGHT, WIDTH, GpuEmulator, GpuError  # noqa: E402
from gpu_sheets.service import GpuService, make_handler  # noqa: E402
from gpu_sheets.sheets import GoogleSheet, MemorySheet  # noqa: E402

quiet = {"log": lambda *a: None}


def lit(fb):
    return sum(1 for row in fb for c in row if c)


def test_double_buffering_and_flip():
    g = GpuEmulator()
    assert g.execute("PUTC", [ord("H")]) is False      # drawn to the back buffer only
    assert lit(g.framebuffer()) == 0
    assert g.execute("FLIP", []) is True
    assert lit(g.framebuffer()) == sum(sum(r) for r in ROM[ord("H")]) and g.frames == 1


def test_single_buffer_draws_are_visible_at_once():
    g = GpuEmulator()
    g.set_sync_mode("ASYNC")
    assert g.execute("PIXEL", [3, 4, 12]) is True
    assert g.framebuffer()[4][3] == 12


def test_text_cursor_wraps_and_scrolls():
    g = GpuEmulator()
    for ch in "ABCDEFGHIJK":                            # 10 per line: K wraps to line 2
        g.execute("PUTC", [ord(ch)])
    assert (g.cx, g.cy) == (6, 8)
    for _ in range(3):
        g.execute("PUTC", [10])
    assert g.cy <= HEIGHT - 8                           # scrolled, not off screen
    g.execute("PUTN", [255])
    g.execute("FLIP", [])
    assert lit(g.framebuffer()) > 0


def test_line_and_errors():
    g = GpuEmulator()
    g.set_sync_mode("ASYNC")
    g.execute("LINE", [0, 0, 63, 23, 15])
    fb = g.framebuffer()
    assert fb[0][0] == 15 and fb[23][63] == 15
    with pytest.raises(GpuError):
        g.execute("WARP", [])
    with pytest.raises(GpuError):
        g.execute("LINE", [1, 2])


def test_service_round_trip_through_memory_sheet():
    sheet = MemorySheet()
    svc = GpuService(sheet, GpuEmulator(), poll_s=0.01, **quiet)
    svc.start()
    for ch in "HI":
        assert svc.submit("PUTC", [ord(ch)], sync_mode="SYNC")["status"] == "done"
    assert svc.submit("FLIP", [], sync_mode="SYNC")["status"] == "done"
    assert lit(sheet.vram) > 0 and sheet.rows[1][3] == "done"
    with pytest.raises(ValueError):
        svc.submit("WARP", [], sync_mode="SYNC")


# ---- a fake Google Sheets API, enough to check the requests GoogleSheet sends ----------

class FakeSheetsApi:
    def __init__(self):
        self.tabs = {}          # title -> sheetId
        self.cells = {}         # (title, row0, col0) -> str
        self.colors = {}        # (title, row0, col0) -> (r, g, b)
        self.pixel_size = {}

    def handle(self, method, path, body):
        rest = unquote(re.match(r"/v4/spreadsheets/\w+(.*)", path).group(1))
        if method == "GET" and rest.startswith("?fields=sheets.properties"):
            return {"sheets": [{"properties": {"title": t, "sheetId": i}} for t, i in self.tabs.items()]}
        if method == "POST" and rest == ":batchUpdate":
            replies = []
            for r in body["requests"]:
                if "addSheet" in r:
                    title = r["addSheet"]["properties"]["title"]
                    self.tabs[title] = 100 + len(self.tabs)
                    replies.append({"addSheet": {"properties": {"title": title, "sheetId": self.tabs[title]}}})
                    continue
                if "updateCells" in r:
                    u = r["updateCells"]
                    title = next(t for t, i in self.tabs.items() if i == u["range"]["sheetId"])
                    for dr, row in enumerate(u["rows"]):
                        for dc, cell in enumerate(row["values"]):
                            key = (title, u["range"]["startRowIndex"] + dr, u["range"]["startColumnIndex"] + dc)
                            if u["fields"] == "userEnteredValue":   # Sheets clears cells sent empty
                                self.cells[key] = cell.get("userEnteredValue", {}).get("stringValue", "")
                            else:
                                c = cell["userEnteredFormat"]["backgroundColor"]
                                self.colors[key] = (c["red"], c["green"], c["blue"])
                if "updateDimensionProperties" in r:
                    u = r["updateDimensionProperties"]
                    self.pixel_size[u["range"]["dimension"]] = u["properties"]["pixelSize"]
                replies.append({})
            return {"replies": replies}
        if method == "PUT" and rest.startswith("/values/commands!A1:G1"):
            for c, v in enumerate(body["values"][0]):
                self.cells[("commands", 0, c)] = v
            return {}
        if method == "POST" and rest.startswith("/values/commands!A:G:append"):
            row0 = 1 + max([r for (t, r, c) in self.cells if t == "commands"], default=0)
            for c, v in enumerate(body["values"][0]):
                self.cells[("commands", row0, c)] = v
            return {"updates": {"updatedRange": f"commands!A{row0 + 1}:G{row0 + 1}"}}
        if method == "GET" and rest.startswith("/values/commands!A2:G"):
            rows = sorted({r for (t, r, c) in self.cells if t == "commands" and r >= 1})
            return {"values": [[self.cells.get(("commands", r, c), "") for c in range(7)] for r in rows]}
        raise AssertionError(f"unexpected {method} {path}")


@pytest.fixture
def fake_api():
    api = FakeSheetsApi()

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _do(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n)) if n else None
            out = json.dumps(api.handle(self.command, self.path, body)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        do_GET = do_POST = do_PUT = _do

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield api, f"http://127.0.0.1:{srv.server_address[1]}/v4/spreadsheets"
    srv.shutdown()


def test_google_sheet_backend_against_fake_api(fake_api):
    api, base = fake_api
    sheet = GoogleSheet("SHEET123", session=requests.Session(), api=base, min_interval_s=0)
    sheet.setup()
    assert set(api.tabs) == {"commands", "vram"} and api.pixel_size == {"COLUMNS": 16, "ROWS": 16}
    assert api.cells[("commands", 0, 0)] == "seq"
    svc = GpuService(sheet, GpuEmulator(), poll_s=0.01, **quiet)
    svc.start()
    for op, args in (("CLEAR", [1]), ("PUTC", [ord("A")]), ("FLIP", [])):
        assert svc.submit(op, args, sync_mode="SYNC")["status"] == "done"
    assert api.cells[("commands", 1, 3)] == "done"
    assert api.cells[("commands", 1, 4)] != ""                    # issued_ms survived the status write
    assert len([k for k in api.colors if k[0] == "vram"]) == WIDTH * HEIGHT
    assert api.colors[("vram", HEIGHT - 1, WIDTH - 1)] == (0, 0, 170 / 255)   # CLEAR 1 = blue


def test_http_endpoint():
    svc = GpuService(MemorySheet(), GpuEmulator(), poll_s=0.01, **quiet)
    svc.start()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    r = requests.post(url + "/gpu", json={"op": "PUTN", "data": "0x2A", "sync_mode": "SYNC", "src": "N8N_CU"})
    assert r.status_code == 200 and r.json()["gpu"]["status"] == "done" and r.json()["error"] is None
    bad = requests.post(url + "/gpu", json={"op": "PUTC", "data": "0x1FF"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "INVALID_COMMAND"
    assert requests.get(url + "/api/state").json()["stats"]["executed"] == 1
    srv.shutdown()


class FakeBoard:
    """Stands in for pyserial: decodes frames like the FPGA and answers from a GpuEmulator."""

    def __init__(self):
        self.gpu = GpuEmulator()
        self.out = b""
        self.frames = []
        names = {code: name for name, (code, _) in __import__("gpu_sheets.gpu", fromlist=["OPS"]).OPS.items()}
        self.names = names

    def write(self, data: bytes):
        assert len(data) == 8 and data[0] == 0xA5 and (sum(data[1:7]) & 0xFF) == data[7]
        op, args = data[1], list(data[2:7])
        self.frames.append(op)
        if op == 0x0E:
            self.gpu.set_sync_mode("SYNC" if args[0] else "ASYNC")
        elif op == 0x0F:
            px = [c for row in self.gpu.front for c in row]
            self.out += bytes((px[i] << 4) | px[i + 1] for i in range(0, len(px), 2))
            return
        else:
            self.gpu.execute(self.names[op], args)
        self.out += bytes([0x5A, op, 0])

    def read(self, n: int) -> bytes:
        chunk, self.out = self.out[:n], self.out[n:]
        return chunk


def test_fpga_client_speaks_the_uart_protocol():
    from gpu_sheets.gpu import FpgaGpu
    board = FakeBoard()
    g = FpgaGpu.__new__(FpgaGpu)            # skip opening a real serial port
    g.ser, g.port_name, g.frames, g.executed, g.double_buffer = board, "FAKE", 0, 0, True
    g._fb, g._lock = [[0] * WIDTH for _ in range(HEIGHT)], threading.Lock()
    g.set_sync_mode("SYNC")
    for ch in "OK":
        g.execute("PUTC", [ord(ch)])
    assert g.execute("FLIP", []) is True and g.frames == 1
    fb = g.framebuffer()                      # one DUMP
    assert fb == board.gpu.framebuffer() and lit(fb) > 0
    assert board.frames == [0x0E, 0x06, 0x06, 0x0A, 0x0F]
