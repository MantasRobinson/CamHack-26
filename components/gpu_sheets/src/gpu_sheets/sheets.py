"""Where the GPU's memory lives: a Google Sheet (or an in-memory stand-in).

Tabs:
  commands  the command log: seq | op | args | status | issued_ms | done_ms | note
            The CPU's commands run on the GPU at once and are logged here ("done") at the
            next publish. A row typed in by hand with status "queued" is run, then marked.
  vram      the framebuffer: WIDTH x HEIGHT cells, each cell's background colour is a pixel.
  tiles     the tile map: 16 x 13 cells, each holding one tile byte as hex text ("0x04"),
            published from the GPU's tile memory. The CPU's ASYNC VRAM reads come from here.

Google allows about 60 reads and 60 writes a minute per user, so every request goes
through one throttle, and each publish (log rows, status marks, picture, tiles) is one write.
"""

from __future__ import annotations

import threading
import time

from .gpu import HEIGHT, NTILES, PALETTE, TILE_BASE, TILE_COLS, TILE_ROWS, WIDTH

API = "https://sheets.googleapis.com/v4/spreadsheets"
SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
HEADER = ["seq", "op", "args", "status", "issued_ms", "done_ms", "note"]
HEX = [f"0x{b:02X}" for b in range(256)]
# tile address -> index in tile memory, and -> its cell in the "tiles" tab (fixed tables)
TILE_INDEX = {TILE_BASE + i: i for i in range(NTILES)}
TILE_A1 = {TILE_BASE + r * TILE_COLS + c: f"{'ABCDEFGHIJKLMNOP'[c]}{r + 1}"
           for r in range(TILE_ROWS) for c in range(TILE_COLS)}


class SheetError(Exception):
    pass


def _rgb(c: int) -> dict:
    r, g, b = PALETTE[c & 15]
    return {"red": r / 255, "green": g / 255, "blue": b / 255}


def _changed_spans(old: list[list[int]] | None, new: list[list[int]] | None):
    """(row, first, end) per row whose cells differ: the whole row when there is nothing to
    compare with."""
    if new is None:
        return []
    out = []
    for r, row in enumerate(new):
        cols = range(len(row)) if old is None else [c for c, v in enumerate(row) if old[r][c] != v]
        if cols:
            out.append((r, min(cols), max(cols) + 1))
    return out


class MemorySheet:
    """Offline stand-in with the same methods as GoogleSheet."""
    label = "in-memory sheet (offline)"
    url = None

    def __init__(self):
        self.rows: list[list] = [HEADER[:]]
        self.vram = [[0] * WIDTH for _ in range(HEIGHT)]
        self.tiles = [HEX[0]] * NTILES      # cell text, as the Sheet would hold it
        self.writes = self.reads = 0
        self._lock = threading.Lock()

    def setup(self) -> None:
        pass

    def queued_commands(self) -> list[tuple[int, list]]:
        with self._lock:
            self.reads += 1
            return [(i + 1, r[:]) for i, r in enumerate(self.rows) if i and r[3] == "queued"]

    def commit(self, done: list[tuple[int, str, int]], framebuffer: list[list[int]] | None,
               tiles: list[int] | None = None, log: list[list] | None = None) -> None:
        with self._lock:
            self.writes += 1
            self.rows += [[str(v) for v in row] for row in log or []]
            for row_no, status, done_ms in done:
                self.rows[row_no - 1][3] = status
                self.rows[row_no - 1][5] = str(done_ms)
            if framebuffer is not None:
                self.vram = [r[:] for r in framebuffer]
            if tiles is not None:
                self.tiles = [HEX[t] for t in tiles]

    def read_tile(self, addr: int) -> str:
        with self._lock:
            self.reads += 1
            return self.tiles[TILE_INDEX[addr]]


class GoogleSheet:
    def __init__(self, spreadsheet_id: str, credentials_file: str | None = None,
                 min_interval_s: float = 1.1, session=None, api: str = API):
        """session/api are for tests (a fake Sheets server); normally a service account is used."""
        if session is None:
            from google.auth.transport.requests import AuthorizedSession
            from google.oauth2 import service_account
            try:
                import truststore
                truststore.inject_into_ssl()
            except ImportError:
                pass
            creds = service_account.Credentials.from_service_account_file(credentials_file, scopes=SCOPES)
            self.service_account = creds.service_account_email
            session = AuthorizedSession(creds)
        else:
            self.service_account = "test@example.invalid"
        self.session = session
        self.api = api
        self.id = spreadsheet_id
        self.min_interval_s = min_interval_s
        self.writes = self.reads = 0
        self._last = 0.0
        self._lock = threading.Lock()
        self.vram_sheet_id: int | None = None
        self.command_sheet_id: int | None = None
        self.tiles_sheet_id: int | None = None
        # what the Sheet holds (last successful commit): later commits send only changed cells,
        # so a game move is a few small ranges instead of the whole picture
        self._fb_sent: list[list[int]] | None = None
        self._tiles_sent: list[list[int]] | None = None

    @property
    def url(self) -> str:
        return f"https://docs.google.com/spreadsheets/d/{self.id}/edit"

    @property
    def label(self) -> str:
        return f"Google Sheet {self.id}"

    def _req(self, method: str, path: str, write: bool, **kw) -> dict:
        with self._lock:  # one request at a time, spaced to stay under the per-minute quota
            for _ in range(5):
                wait = self._last + self.min_interval_s - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                try:
                    r = self.session.request(method, f"{self.api}/{self.id}{path}", timeout=30, **kw)
                except OSError as e:   # requests' network errors: a Wi-Fi blip mustn't kill the worker
                    self._last = time.monotonic()
                    raise SheetError(f"{method} {path}: {e}") from e
                self._last = time.monotonic()
                if r.status_code == 429:
                    time.sleep(30)
                    continue
                if r.status_code >= 400:
                    hint = (f" (share the sheet with {self.service_account} as an editor)"
                            if r.status_code in (403, 404) else "")
                    raise SheetError(f"{method} {path} -> {r.status_code}: {r.text[:300]}{hint}")
                if write:
                    self.writes += 1
                else:
                    self.reads += 1
                return r.json() if r.content else {}
            raise SheetError("Sheets API kept rate limiting")

    def setup(self) -> None:
        meta = self._req("GET", "?fields=sheets.properties", write=False)
        tabs = {s["properties"]["title"]: s["properties"]["sheetId"] for s in meta.get("sheets", [])}
        adds = []
        if "commands" not in tabs:
            adds.append({"addSheet": {"properties": {"title": "commands"}}})
        if "vram" not in tabs:
            adds.append({"addSheet": {"properties": {"title": "vram", "gridProperties": {
                "rowCount": HEIGHT, "columnCount": WIDTH, "hideGridlines": True}}}})
        if "tiles" not in tabs:
            adds.append({"addSheet": {"properties": {"title": "tiles", "gridProperties": {
                "rowCount": TILE_ROWS, "columnCount": TILE_COLS}}}})
        if adds:
            reply = self._req("POST", ":batchUpdate", write=True, json={"requests": adds})
            for rep in reply.get("replies", []):
                p = rep.get("addSheet", {}).get("properties", {})
                tabs[p.get("title")] = p.get("sheetId")
        self.vram_sheet_id = tabs["vram"]
        self.command_sheet_id = tabs["commands"]
        self.tiles_sheet_id = tabs["tiles"]
        self._req("PUT", "/values/commands!A1:G1?valueInputOption=RAW", write=True,
                  json={"values": [HEADER]})
        # square pixels, no gridlines
        sid = self.vram_sheet_id
        self._req("POST", ":batchUpdate", write=True, json={"requests": [
            {"updateSheetProperties": {"properties": {"sheetId": sid, "gridProperties": {
                "rowCount": HEIGHT, "columnCount": WIDTH, "hideGridlines": True}},
                "fields": "gridProperties(rowCount,columnCount,hideGridlines)"}},
            # an existing tiles tab may be from a smaller board: resize it to the tile map
            {"updateSheetProperties": {"properties": {"sheetId": self.tiles_sheet_id, "gridProperties": {
                "rowCount": TILE_ROWS, "columnCount": TILE_COLS}},
                "fields": "gridProperties(rowCount,columnCount)"}},
            {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "COLUMNS",
                                                     "startIndex": 0, "endIndex": WIDTH},
                                           "properties": {"pixelSize": 16}, "fields": "pixelSize"}},
            {"updateDimensionProperties": {"range": {"sheetId": sid, "dimension": "ROWS",
                                                     "startIndex": 0, "endIndex": HEIGHT},
                                           "properties": {"pixelSize": 16}, "fields": "pixelSize"}},
        ]})

    def queued_commands(self) -> list[tuple[int, list]]:
        reply = self._req("GET", "/values/commands!A2:G", write=False)
        out = []
        for i, row in enumerate(reply.get("values", [])):
            row = (row + [""] * 7)[:7]
            if row[3] == "queued":
                out.append((i + 2, row))
        return out

    def commit(self, done: list[tuple[int, str, int]], framebuffer: list[list[int]] | None,
               tiles: list[int] | None = None, log: list[list] | None = None) -> None:
        def cell(row_no: int, col: int, text: str) -> dict:
            return {"updateCells": {
                "range": {"sheetId": self.command_sheet_id, "startRowIndex": row_no - 1,
                          "endRowIndex": row_no, "startColumnIndex": col, "endColumnIndex": col + 1},
                "rows": [{"values": [{"userEnteredValue": {"stringValue": text}}]}],
                "fields": "userEnteredValue"}}
        requests = []
        for row_no, status, done_ms in done:
            requests += [cell(row_no, 3, status), cell(row_no, 5, str(done_ms))]   # D = status, F = done_ms
        fb_rows = [row[:] for row in framebuffer] if framebuffer is not None else None
        tile_rows = ([list(tiles[r * TILE_COLS:(r + 1) * TILE_COLS]) for r in range(TILE_ROWS)]
                     if tiles is not None else None)
        for r, c0, c1 in _changed_spans(self._fb_sent, fb_rows):
            requests.append({"updateCells": {
                "range": {"sheetId": self.vram_sheet_id, "startRowIndex": r, "endRowIndex": r + 1,
                          "startColumnIndex": c0, "endColumnIndex": c1},
                "rows": [{"values": [{"userEnteredFormat": {"backgroundColor": _rgb(c)}}
                                     for c in fb_rows[r][c0:c1]]}],
                "fields": "userEnteredFormat.backgroundColor"}})
        for r, c0, c1 in _changed_spans(self._tiles_sent, tile_rows):
            requests.append({"updateCells": {
                "range": {"sheetId": self.tiles_sheet_id, "startRowIndex": r, "endRowIndex": r + 1,
                          "startColumnIndex": c0, "endColumnIndex": c1},
                "rows": [{"values": [{"userEnteredValue": {"stringValue": HEX[t]}}
                                     for t in tile_rows[r][c0:c1]]}],
                "fields": "userEnteredValue"}})
        if log:   # the CPU's commands since the last publish, as new rows at the end
            requests.append({"appendCells": {
                "sheetId": self.command_sheet_id, "fields": "userEnteredValue",
                "rows": [{"values": [{"userEnteredValue": {"stringValue": str(v)}} for v in row]}
                         for row in log]}})
        if requests:
            self._req("POST", ":batchUpdate", write=True, json={"requests": requests})
        if fb_rows is not None:
            self._fb_sent = fb_rows
        if tile_rows is not None:
            self._tiles_sent = tile_rows

    def read_tile(self, addr: int) -> str:
        """One tile byte, read from the Sheet itself (so a stale or hand-edited cell is what the CPU sees)."""
        reply = self._req("GET", f"/values/tiles!{TILE_A1[addr]}", write=False)
        values = reply.get("values") or [[""]]
        return str((values[0] or [""])[0]).strip()
