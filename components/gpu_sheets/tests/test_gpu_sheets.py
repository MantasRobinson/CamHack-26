import json
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from gpu_sheets.font import ROM  # noqa: E402
from gpu_sheets.gpu import (HEIGHT, NTILES, PALETTE, TILE_BASE, TILE_COLOURS, TILE_H,  # noqa: E402
                           TILE_ROWS, WIDTH, GpuEmulator, GpuError)
from gpu_sheets.service import GpuService, make_handler  # noqa: E402
from gpu_sheets.sheets import GoogleSheet, MemorySheet  # noqa: E402

quiet = {"log": lambda *a: None}


def T(row: int, col: int) -> int:
    """The CPU address of a tile."""
    return TILE_BASE + row * 16 + col


def IDX(addr: int) -> int:
    """A tile's index in tile memory (and in the tiles tab, row-major)."""
    return addr - TILE_BASE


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
    svc.publish()
    assert lit(sheet.vram) > 0 and [r[1] for r in sheet.rows[1:]] == ["PUTC", "PUTC", "FLIP"]
    assert sheet.rows[1][3] == "done"
    with pytest.raises(ValueError):
        svc.submit("WARP", [], sync_mode="SYNC")


def test_commands_run_at_once_and_the_sheet_gets_one_write_per_publish():
    sheet = MemorySheet()
    svc = GpuService(sheet, GpuEmulator(), **quiet)                # worker not started
    svc.submit("TFILL", [T(0, 0), 16, TILE_ROWS, 4], sync_mode="SYNC")
    for addr in (T(2, 3), T(2, 4), T(2, 5)):
        svc.submit("TILE", [addr, 1], sync_mode="SYNC")
        svc.submit("FLIP", [], sync_mode="SYNC")
    assert sheet.writes == 0 and sheet.reads == 0                  # no Sheet in the CPU's path
    assert svc.read_tile(T(2, 4), sync_mode="SYNC") == 1 and tile_pixels(svc.state()["framebuffer"], T(2, 4)) == {2}
    svc.publish()
    assert sheet.writes == 1 and len(sheet.rows) == 1 + 7 and sheet.tiles[IDX(T(2, 4))] == "0x01"
    svc.publish()                                                  # nothing new: no write
    assert sheet.writes == 1


# ---- a fake Google Sheets API, enough to check the requests GoogleSheet sends ----------

class FakeSheetsApi:
    def __init__(self):
        self.tabs = {}          # title -> sheetId
        self.cells = {}         # (title, row0, col0) -> str
        self.colors = {}        # (title, row0, col0) -> (r, g, b)
        self.pixel_size = {}
        self.grid = {}          # title -> (rows, cols): writes outside it fail, as on Google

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
                    g = r["addSheet"]["properties"].get("gridProperties", {})
                    self.grid[title] = (g.get("rowCount", 1000), g.get("columnCount", 26))
                    replies.append({"addSheet": {"properties": {"title": title, "sheetId": self.tabs[title]}}})
                    continue
                if "updateSheetProperties" in r:
                    pr = r["updateSheetProperties"]["properties"]
                    title = next(t for t, i in self.tabs.items() if i == pr["sheetId"])
                    g = pr.get("gridProperties", {})
                    self.grid[title] = (g.get("rowCount", self.grid[title][0]),
                                        g.get("columnCount", self.grid[title][1]))
                if "updateCells" in r:
                    u = r["updateCells"]
                    title = next(t for t, i in self.tabs.items() if i == u["range"]["sheetId"])
                    rows, cols = self.grid[title]
                    assert u["range"]["endRowIndex"] <= rows and u["range"]["endColumnIndex"] <= cols, \
                        f"write outside the {title} grid {rows}x{cols}: {u['range']}"
                    for dr, row in enumerate(u["rows"]):
                        for dc, cell in enumerate(row["values"]):
                            key = (title, u["range"]["startRowIndex"] + dr, u["range"]["startColumnIndex"] + dc)
                            if u["fields"] == "userEnteredValue":   # Sheets clears cells sent empty
                                self.cells[key] = cell.get("userEnteredValue", {}).get("stringValue", "")
                            else:
                                c = cell["userEnteredFormat"]["backgroundColor"]
                                self.colors[key] = (c["red"], c["green"], c["blue"])
                if "appendCells" in r:
                    a = r["appendCells"]
                    title = next(t for t, i in self.tabs.items() if i == a["sheetId"])
                    row0 = 1 + max([k[1] for k in self.cells if k[0] == title], default=-1)
                    for dr, row in enumerate(a["rows"]):
                        for dc, cell in enumerate(row["values"]):
                            self.cells[(title, row0 + dr, dc)] = cell["userEnteredValue"]["stringValue"]
                if "updateDimensionProperties" in r:
                    u = r["updateDimensionProperties"]
                    self.pixel_size[u["range"]["dimension"]] = u["properties"]["pixelSize"]
                replies.append({})
            return {"replies": replies}
        if method == "PUT" and rest.startswith("/values/commands!A1:G1"):
            for c, v in enumerate(body["values"][0]):
                self.cells[("commands", 0, c)] = v
            return {}
        m = re.match(r"/values/tiles!([A-P])(\d+)$", rest)
        if method == "GET" and m:
            key = ("tiles", int(m.group(2)) - 1, "ABCDEFGHIJKLMNOP".index(m.group(1)))
            return {"range": rest, "values": [[self.cells[key]]]} if self.cells.get(key) else {"range": rest}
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
    assert set(api.tabs) == {"commands", "vram", "tiles"} and api.pixel_size == {"COLUMNS": 16, "ROWS": 16}
    assert api.cells[("commands", 0, 0)] == "seq"
    svc = GpuService(sheet, GpuEmulator(), poll_s=0.01, **quiet)
    svc.start()
    for op, args in (("CLEAR", [1]), ("PUTC", [ord("A")]), ("FLIP", [])):
        assert svc.submit(op, args, sync_mode="SYNC")["status"] == "done"
    svc.publish()
    assert api.cells[("commands", 1, 1)] == "CLEAR" and api.cells[("commands", 3, 1)] == "FLIP"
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
        if op == 0x0D:
            self.out += bytes(self.gpu.tile_map())
            return
        if op == 0x0E:
            self.gpu.set_sync_mode("SYNC" if args[0] else "ASYNC")
        elif op == 0x0F:
            px = [c for row in self.gpu.front for c in row]
            self.out += bytes((px[i] << 4) | px[i + 1] for i in range(0, len(px), 2))
            return
        else:
            try:
                self.gpu.execute(self.names[op], args)
            except GpuError:                  # the only GPU error left here: a bad tile address
                self.out += bytes([0x5A, op, 3])
                return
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
    g._tiles = [0] * NTILES
    g.set_sync_mode("SYNC")
    for ch in "OK":
        g.execute("PUTC", [ord(ch)])
    assert g.execute("FLIP", []) is True and g.frames == 1
    fb = g.framebuffer()                      # one DUMP
    assert fb == board.gpu.framebuffer() and lit(fb) > 0
    assert board.frames == [0x0E, 0x06, 0x06, 0x0A, 0x0F]
    g.execute("TILE", [T(1, 5), 0x04])
    assert g.tile_map()[IDX(T(1, 5))] == 0x04 and board.frames[-1] == 0x0D
    with pytest.raises(GpuError, match="BAD_ADDRESS"):
        g.execute("TILE", [0x10, 0x04])


# ---- tile map ------------------------------------------------------------------------

def tile_pixels(fb, addr):
    i = IDX(addr)
    return {fb[(i // 16) * TILE_H + dy][(i % 16) * 4 + dx] for dy in range(TILE_H) for dx in range(4)}


def test_tile_stores_the_byte_and_paints_its_colour():
    g = GpuEmulator()
    g.set_sync_mode("ASYNC")
    g.execute("TILE", [T(1, 5), 0x04])                  # row 1, column 5: a wall
    assert g.tile_map()[IDX(T(1, 5))] == 0x04
    assert tile_pixels(g.framebuffer(), T(1, 5)) == {TILE_COLOURS[0x04]} == {7}
    g.execute("TILE", [0xFF, 0x77])                     # last tile; no colour for 0x77
    assert tile_pixels(g.framebuffer(), 0xFF) == {5} and g.framebuffer()[HEIGHT - 1][63] == 5
    g.execute("CLEAR", [0])                             # pictures clear, tile memory doesn't
    assert g.tile_map()[IDX(T(1, 5))] == 0x04 and lit(g.framebuffer()) == 0
    for addr in (0x00, TILE_BASE - 1):
        with pytest.raises(GpuError, match="BAD_ADDRESS"):
            g.execute("TILE", [addr, 1])


def test_tfill_clips_at_the_edges_and_follows_double_buffering():
    g = GpuEmulator()
    assert g.execute("TFILL", [T(11, 14), 5, 5, 0x03]) is False   # SYNC: back buffer only
    t = g.tile_map()
    filled = [i for i in range(NTILES) if t[i]]
    assert filled == [IDX(T(11, 14)), IDX(T(11, 15)), IDX(T(12, 14)), IDX(T(12, 15))]   # 2 x 2, no wrap
    assert lit(g.framebuffer()) == 0
    g.execute("FLIP", [])
    assert tile_pixels(g.framebuffer(), 0xFF) == {12}
    g.execute("TFILL", [T(0, 0), 0, 8, 0x04])                 # zero width: nothing
    assert g.tile_map()[0] == 0


def test_vram_read_is_current_in_sync_and_can_be_stale_in_async():
    sheet = MemorySheet()
    svc = GpuService(sheet, GpuEmulator(), **quiet)               # worker not started
    svc.submit("TILE", [0xA5, 0x02], sync_mode="ASYNC")
    assert svc.read_tile(0xA5, sync_mode="SYNC") == 0x02          # the GPU's tile memory
    assert svc.read_tile(0xA5, sync_mode="ASYNC") == 0x00         # stale: not in the Sheet yet
    svc.publish()
    assert svc.read_tile(0xA5, sync_mode="ASYNC") == 0x02 and sheet.tiles[IDX(0xA5)] == "0x02"
    sheet.tiles[IDX(0xA6)] = "0x04"                               # someone edits the Sheet
    assert svc.read_tile(0xA6, sync_mode="ASYNC") == 0x04         # ASYNC sees the edit
    assert svc.read_tile(0xA6, sync_mode="SYNC") == 0x00          # the GPU's memory doesn't
    with pytest.raises(ValueError):
        svc.submit("TFILL", [0x20, 1, 1, 4], sync_mode="SYNC")


def test_vram_http_endpoints():
    sheet = MemorySheet()
    svc = GpuService(sheet, GpuEmulator(), poll_s=0.01, **quiet)
    svc.start()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    ok = requests.post(url + "/gpu", json={"op": "TILE", "args": ["0x95", "0x03"], "sync_mode": "SYNC"})
    assert ok.status_code == 200 and ok.json()["gpu"]["status"] == "done"
    r = requests.post(url + "/vram/read", json={"addr": "0x95", "sync_mode": "SYNC", "src": "GCAL_CU"})
    assert r.status_code == 200 and r.json()["data"] == "0x03" and r.json()["dst"] == "GCAL_CU"
    bad = requests.post(url + "/gpu", json={"op": "TILE", "args": ["0x10", "0x03"]})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "BAD_ADDRESS"
    bad = requests.post(url + "/vram/read", json={"addr": "0x21"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "BAD_ADDRESS"
    svc.publish()
    sheet.tiles[IDX(0x95)] = "wall"                                # not a byte
    bad = requests.post(url + "/vram/read", json={"addr": "0x95", "sync_mode": "ASYNC"})
    assert bad.status_code == 502 and bad.json()["error"]["code"] == "BAD_TILE"
    srv.shutdown()


def test_google_sheet_tiles_tab_against_fake_api(fake_api):
    api, base = fake_api
    sheet = GoogleSheet("SHEET123", session=requests.Session(), api=base, min_interval_s=0)
    sheet.setup()
    svc = GpuService(sheet, GpuEmulator(), poll_s=0.01, **quiet)
    svc.start()
    assert svc.submit("TFILL", [T(0, 0), 16, 1, 0x04], sync_mode="SYNC")["status"] == "done"
    svc.publish()
    assert api.cells[("tiles", 0, 15)] == "0x04" and api.cells[("tiles", 1, 0)] == "0x00"
    assert svc.read_tile(T(0, 15), sync_mode="ASYNC") == 0x04      # P1, read from the Sheet
    api.cells[("tiles", 12, 0)] = "0x03"                           # a hand edit to A13
    assert svc.read_tile(T(12, 0), sync_mode="ASYNC") == 0x03
    assert svc.read_tile(T(12, 0), sync_mode="SYNC") == 0x00


def test_setup_resizes_a_tiles_tab_left_from_a_smaller_board(fake_api):
    api, base = fake_api
    api.tabs.update({"commands": 1, "vram": 2, "tiles": 3})
    api.grid.update({"commands": (1000, 26), "vram": (24, 64), "tiles": (8, 16)})   # the old 16 x 8
    sheet = GoogleSheet("SHEET123", session=requests.Session(), api=base, min_interval_s=0)
    sheet.setup()
    assert api.grid["tiles"] == (TILE_ROWS, 16) and api.grid["vram"] == (HEIGHT, WIDTH)
    svc = GpuService(sheet, GpuEmulator(), **quiet)
    svc.start()                                                   # writes all 13 rows: no error
    assert api.cells[("tiles", TILE_ROWS - 1, 15)] == "0x00"


def test_fresh_google_sheet_tiles_tab_is_valid_before_any_tile_command(fake_api):
    _, base = fake_api
    sheet = GoogleSheet("SHEET123", session=requests.Session(), api=base, min_interval_s=0)
    sheet.setup()
    svc = GpuService(sheet, GpuEmulator(), poll_s=0.01, **quiet)
    svc.start()                                                   # publishes the tile memory
    assert svc.read_tile(0xA5, sync_mode="ASYNC") == 0x00


def test_command_rows_typed_by_hand():
    sheet = MemorySheet()
    svc = GpuService(sheet, GpuEmulator(), poll_s=0.01, **quiet)
    svc.set_mode("ASYNC")
    sheet.rows.append(["", "tile", "0x95, 4", "queued", "", "", "a judge"])   # no seq, hex args
    sheet.rows.append(["", "TILE", "0x95,oops", "queued", "", "", ""])         # bad arg
    assert svc.poll_once() == 2                                   # handled, worker not killed
    assert sheet.rows[1][3] == "done" and sheet.rows[2][3].startswith("error")
    assert svc.read_tile(0x95, sync_mode="SYNC") == 0x04


def test_google_sheet_sends_only_the_cells_that_changed(fake_api):
    api, base = fake_api
    sheet = GoogleSheet("SHEET123", session=requests.Session(), api=base, min_interval_s=0)
    sheet.setup()
    sent = []
    real_req = sheet._req
    sheet._req = lambda method, path, write, **kw: (sent.append(kw.get("json")), real_req(method, path, write, **kw))[1]
    svc = GpuService(sheet, GpuEmulator(), **quiet)               # worker not started
    svc.submit("TFILL", [T(0, 0), 16, TILE_ROWS, 4], sync_mode="SYNC")
    svc.submit("FLIP", [], sync_mode="SYNC")
    svc.publish()                                                 # first: everything
    cells = lambda body: sum(len(r["updateCells"]["rows"][0]["values"])
                             for r in body["requests"] if "updateCells" in r)
    assert cells(sent[-1]) == WIDTH * HEIGHT + NTILES
    svc.submit("TILE", [T(2, 5), 0x02], sync_mode="SYNC")
    svc.submit("FLIP", [], sync_mode="SYNC")
    svc.publish()                                                 # then: one tile
    assert cells(sent[-1]) == 4 * TILE_H + 1                      # TILE_H rows of 4 pixels + 1 tile cell
    assert api.colors[("vram", TILE_H * 2, 4 * 5)] == tuple(c / 255 for c in PALETTE[14])   # yellow head
    assert api.cells[("tiles", 2, 5)] == "0x02"


def test_a_new_frame_is_published_at_once_not_at_the_next_tick():
    sheet = MemorySheet()
    svc = GpuService(sheet, GpuEmulator(), poll_s=30.0, idle_poll_s=30.0, **quiet)
    svc.start()
    time.sleep(0.2)                                               # the worker's first pass is done
    svc.submit("TILE", [0xA5, 0x02], sync_mode="SYNC")
    svc.submit("FLIP", [], sync_mode="SYNC")
    deadline = time.monotonic() + 2.0
    while sheet.tiles[IDX(0xA5)] != "0x02" and time.monotonic() < deadline:
        time.sleep(0.02)
    assert sheet.tiles[IDX(0xA5)] == "0x02"                       # well before the 30 s tick
