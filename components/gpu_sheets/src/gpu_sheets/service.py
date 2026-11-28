"""gpu_sheets service (port 8007): POST bus frames in; the GPU runs them, the Sheet mirrors it.

  POST /gpu        canonical bus frame: {"op": "PUTC", "data": "0x48", "args": [...], "sync_mode"}
                   -> run on the GPU at once; logged to the Sheet's commands tab at the next publish.
  POST /vram/read  {"addr": "0x95", "sync_mode"} -> {"data": tile byte}. SYNC reads the GPU's
                   tile memory (current); ASYNC reads the Sheet's "tiles" tab, which lags by up
                   to a publish (a real stale read) and shows hand edits.
  POST /mode       {"sync_mode": "SYNC" | "ASYNC"}  (ASYNC = single buffer, tearing visible)
  GET  /api/state  framebuffer, palette, recent commands, stats
  GET  /health     plain JSON
  GET  /           local viewer (live: the GPU's picture, ahead of the Sheet)

The worker publishes to the Sheet every poll_s: the picture, the tile map and the command log
in one batchUpdate, so the game runs at CPU speed and the Sheet trails it by about a second.
Every idle_poll_s it also runs rows typed into the commands tab by hand.
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .gpu import HEIGHT, NTILES, OPS, PALETTE, TILE_BASE, TILE_OPS, WIDTH, FpgaGpu, GpuEmulator, GpuError
from .sheets import HEX, TILE_A1, TILE_INDEX, GoogleSheet, MemorySheet, SheetError

STATIC = Path(__file__).with_name("static")
HEX_TO_BYTE = {f"0x{b:02X}": b for b in range(256)}
HEX_TO_BYTE.update({k.lower(): v for k, v in list(HEX_TO_BYTE.items())})


class BadAddress(ValueError):
    """A tile address outside the tile map (TILE_BASE..0xFF)."""


class BadTile(ValueError):
    """The Sheet's tile cell doesn't hold a byte (e.g. someone typed text into it)."""


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def to_byte(v) -> int:
    if isinstance(v, int) and 0 <= v <= 255:
        return v
    if isinstance(v, str) and v in HEX_TO_BYTE:
        return HEX_TO_BYTE[v]
    raise ValueError(f"not a byte: {v!r}")


def _seq(text: str) -> int:
    """A command row's seq; 0 for a row typed by hand without one."""
    text = str(text).strip()
    return int(text) if text.isdigit() else 0


def _arg(text: str) -> int:
    """A command row argument: decimal as the service writes it, or hex typed by hand."""
    text = text.strip()
    return to_byte(int(text)) if text.isdigit() else to_byte(text)


class GpuService:
    """The CPU's commands run on the GPU at once; the Sheet is a live mirror.

    Every poll_s the worker publishes what changed in one batched write: the picture, the tile
    map and a log row per command run since the last publish. Every idle_poll_s it also reads
    the commands tab for rows typed in by hand and runs those.
    """

    def __init__(self, sheet, gpu, *, sync_mode: str = "SYNC", poll_s: float = 1.0,
                 idle_poll_s: float = 5.0, log=print):
        self.sheet, self.gpu = sheet, gpu
        self.sync_mode = sync_mode
        self.gpu.set_sync_mode(sync_mode)
        self.poll_s = poll_s
        self.idle_poll_s = idle_poll_s
        self.log = log
        self.seq = 0
        self.recent: deque[dict] = deque(maxlen=60)
        self.mirror = [[0] * WIDTH for _ in range(HEIGHT)]   # the picture as last published
        self.tiles_mirror = [0] * NTILES                      # the tile map as last published
        self.tiles_live = [0] * NTILES                        # the GPU's tile memory, now
        self.live = self.mirror                               # the GPU's picture, now
        self.tears = 0
        self.errors = 0
        self._pending: list[list] = []     # command log rows not yet in the Sheet
        self._dirty = False                # the picture or tiles changed since the last publish
        self._fb_stale = False             # self.live is older than the GPU's picture
        self._lock = threading.Lock()      # the fields above
        self._gpu_lock = threading.Lock()  # one GPU (UART) conversation at a time
        self._publish_lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()     # the picture changed: publish now, not at the next tick

    # ---- CPU side -------------------------------------------------------------------
    def submit(self, op: str, args: list[int], *, sync_mode: str, note: str = "") -> dict:
        """Run a command on the GPU now. SYNC and ASYNC both return once it ran; the Sheet
        catches up at the next publish."""
        if op not in OPS:
            raise ValueError(f"unknown op {op!r}; known: {', '.join(OPS)}")
        if op in TILE_OPS and (not args or args[0] not in TILE_INDEX):
            raise BadAddress(f"{op} needs a tile address in {TILE_BASE:#04x}..0xFF, got {args[:1]}")
        with self._lock:
            self.seq += 1
            seq = self.seq
        issued = now_ms()
        status = self._run(op, args)
        done = now_ms()
        entry = {"seq": seq, "op": op, "args": args, "status": status, "issued_ms": issued,
                 "done_ms": done, "row": None, "note": note}
        with self._lock:
            self._pending.append([seq, op, ",".join(str(a) for a in args), status, issued, done, note])
        self.recent.appendleft(entry)
        return entry

    def read_tile(self, addr: int, *, sync_mode: str) -> int:
        """SYNC: the GPU's tile memory, current. ASYNC: the Sheet's tiles tab, which lags by up
        to a publish and shows hand edits (a real stale read)."""
        if addr not in TILE_INDEX:
            raise BadAddress(f"tile address {addr:#04x} is not in {TILE_BASE:#04x}..0xFF")
        if sync_mode == "SYNC":
            with self._lock:
                return self.tiles_live[TILE_INDEX[addr]]
        text = self.sheet.read_tile(addr)
        try:
            return to_byte(text)
        except ValueError:
            raise BadTile(f"tiles!{TILE_A1[addr]} holds {text!r}, not a byte") from None

    # ---- GPU side ---------------------------------------------------------------------
    def _run(self, op: str, args: list[int]) -> str:
        with self._gpu_lock:
            try:
                changed = self.gpu.execute(op, args)
                tiles = self.gpu.tile_map() if op in TILE_OPS else None
                status = "done"
            except GpuError as e:
                changed, tiles, status = False, None, f"error: {e}"
            with self._lock:
                if status != "done":
                    self.errors += 1
                if tiles is not None:
                    self.tiles_live = tiles
                self._fb_stale |= changed
                if changed:
                    self._wake.set()
                self._dirty |= changed or tiles is not None
                if not self.gpu.double_buffer:
                    self.tears += 1   # single-buffered: each command is visible as soon as it lands
        return status

    def _picture(self) -> list[list[int]]:
        """The GPU's picture, read back only when it changed (an FPGA DUMP is ~70 ms)."""
        with self._gpu_lock:
            with self._lock:
                stale = self._fb_stale
                self._fb_stale = False
            if stale:
                fb = self.gpu.framebuffer()
                with self._lock:
                    self.live = fb
            with self._lock:
                return self.live

    def start(self) -> None:
        # publish the GPU's tile memory once, so a fresh Sheet's "tiles" tab is valid (and a
        # board that kept its memory shows what it really holds) before any tile command
        with self._gpu_lock:
            self.tiles_live = self.tiles_mirror = self.gpu.tile_map()
        self.sheet.commit([], None, self.tiles_mirror)
        threading.Thread(target=self._worker, daemon=True, name="gpu-worker").start()

    def _worker(self) -> None:
        next_poll = 0.0
        while not self._stop.is_set():
            self._wake.clear()
            try:
                if time.monotonic() >= next_poll:
                    next_poll = time.monotonic() + self.idle_poll_s
                    self.poll_once()
                self.publish()
            except (SheetError, GpuError) as e:
                self.errors += 1
                self.log(f"[gpu] {e}")
                time.sleep(5)
            self._wake.wait(self.poll_s)   # Google's request spacing (1.1 s) still applies

    def poll_once(self) -> int:
        """Run the rows typed into the commands tab by hand (status "queued")."""
        queued = sorted(self.sheet.queued_commands(), key=lambda rw: _seq(rw[1][0]))
        done = []
        for row_no, row in queued:
            # rows typed into the Sheet by hand may have no seq, lower case, or hex args
            op, args, t0 = row[1].strip().upper(), [], now_ms()
            try:
                if op not in OPS:
                    raise ValueError(f"unknown op {op!r}")
                args = [_arg(a) for a in row[2].split(",") if a.strip()] if row[2] else []
                status = self._run(op, args)
            except ValueError as e:
                status = f"error: {e}"
                self.errors += 1
            done.append((row_no, status, now_ms()))
            self.recent.appendleft({"seq": _seq(row[0]), "op": op, "args": args, "status": status,
                                    "issued_ms": t0, "done_ms": now_ms(), "row": row_no,
                                    "note": row[6]})
        if done:
            self.publish(done)
        return len(done)

    def publish(self, done: list[tuple[int, str, int]] = ()) -> None:
        """One batched Sheet write: status marks for hand rows, the command log, the picture
        and the tile map. Nothing if nothing changed."""
        with self._publish_lock:
            with self._lock:
                log, self._pending = self._pending, []
                dirty, self._dirty = self._dirty, False
                tiles = self.tiles_live[:]
            if not (done or log or dirty):
                return
            fb = self._picture() if dirty else None
            try:
                self.sheet.commit(list(done), fb, tiles if dirty else None, log)
            except SheetError:
                with self._lock:   # try again next time
                    self._pending[:0] = log
                    self._dirty |= dirty
                raise
            if dirty:
                self.mirror, self.tiles_mirror = fb, tiles

    def set_mode(self, mode: str) -> None:
        self.sync_mode = mode
        with self._gpu_lock:
            self.gpu.set_sync_mode(mode)

    def state(self) -> dict:
        return {"width": WIDTH, "height": HEIGHT, "palette": PALETTE, "framebuffer": self._picture(),
                "tiles": self.tiles_live[:],
                "recent": list(self.recent)[:30], "sync_mode": self.sync_mode,
                "gpu": self.gpu.label, "sheet": self.sheet.label, "sheet_url": self.sheet.url,
                "stats": {"frames": self.gpu.frames, "executed": self.gpu.executed,
                          "unpublished": len(self._pending),
                          "sheet_reads": self.sheet.reads, "sheet_writes": self.sheet.writes,
                          "single_buffer_draws": self.tears, "errors": self.errors}}


def make_handler(svc: GpuService):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body, ctype="application/json") -> None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/viewer"):
                self._send(200, (STATIC / "viewer.html").read_bytes(), "text/html; charset=utf-8")
            elif path == "/health":
                self._send(200, {"status": "ok", "component": "gpu_sheets", "gpu": svc.gpu.name,
                                 "sheet": svc.sheet.label, "sync_mode": svc.sync_mode})
            elif path == "/api/state":
                self._send(200, svc.state())
            else:
                self._send(404, {"error": {"code": "NOT_FOUND", "message": path}})

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except ValueError:
                return self._send(400, {"error": {"code": "INVALID_JSON", "message": "bad JSON"}})
            if path == "/mode":
                mode = str(body.get("sync_mode", "")).upper()
                if mode not in ("SYNC", "ASYNC"):
                    return self._send(400, {"error": {"code": "INVALID_SYNC_MODE", "message": mode}})
                svc.set_mode(mode)
                return self._send(200, {"sync_mode": mode})
            if path == "/vram/read":
                return self._vram_read(body)
            if path != "/gpu":
                return self._send(404, {"error": {"code": "NOT_FOUND", "message": path}})
            t0 = now_ms()
            sync = str(body.get("sync_mode") or svc.sync_mode).upper()
            try:
                op = str(body.get("op", "")).upper()
                raw = body.get("args")
                if raw is None:
                    raw = [] if body.get("data") is None else [body["data"]]
                args = [to_byte(a) for a in raw]
                res = svc.submit(op, args, sync_mode=sync, note=str(body.get("note", ""))[:60])
            except BadAddress as e:
                return self._send(400, {**body, "src": "GPU_SHEETS", "data": None,
                                        "error": {"code": "BAD_ADDRESS", "message": str(e)}})
            except ValueError as e:
                return self._send(400, {**body, "src": "GPU_SHEETS", "data": None,
                                        "error": {"code": "INVALID_COMMAND", "message": str(e)}})
            except SheetError as e:
                return self._send(502, {**body, "src": "GPU_SHEETS", "data": None,
                                        "error": {"code": "SHEETS_ERROR", "message": str(e)}})
            status = res["status"]
            err = None if status in ("done", "queued") else {"code": "GPU_ERROR", "message": status}
            self._send(200 if err is None else 502, {
                "cycle_id": body.get("cycle_id", 0), "bus_type": "DATA", "src": "GPU_SHEETS",
                "dst": body.get("src", "N8N_CU"), "op": op, "addr": body.get("addr"),
                "data": body.get("data"), "flags": body.get("flags") or {}, "sync_mode": sync,
                "error": err, "replay": svc.gpu.name != "fpga",
                "timestamps_ms": {"dispatched": t0, "completed": now_ms(), "skew_ms": 0},
                "gpu": {"seq": res["seq"], "row": res["row"], "status": status,
                        "frames": svc.gpu.frames, "sheet_url": svc.sheet.url}})

        def _vram_read(self, body: dict):
            t0 = now_ms()
            sync = str(body.get("sync_mode") or svc.sync_mode).upper()

            def reply(code: int, data, err) -> None:
                self._send(code, {
                    "cycle_id": body.get("cycle_id", 0), "bus_type": "DATA", "src": "GPU_SHEETS",
                    "dst": body.get("src", "GCAL_CU"), "op": "READ", "addr": body.get("addr"),
                    "data": data, "flags": body.get("flags") or {}, "sync_mode": sync, "error": err,
                    "replay": svc.sheet.url is None,
                    "timestamps_ms": {"dispatched": t0, "completed": now_ms(), "skew_ms": 0}})
            try:
                value = svc.read_tile(to_byte(body.get("addr")), sync_mode=sync)
            except BadTile as e:
                return reply(502, None, {"code": "BAD_TILE", "message": str(e)})
            except ValueError as e:   # BadAddress, or an addr that isn't a byte
                return reply(400, None, {"code": "BAD_ADDRESS", "message": str(e)})
            except SheetError as e:
                return reply(502, None, {"code": "SHEETS_ERROR", "message": str(e)})
            reply(200, HEX[value], None)
    return H


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="gpu_sheets", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--sheet", default=os.environ.get("GPU_SHEETS_ID"),
                   help="spreadsheet id (env GPU_SHEETS_ID); omit for an in-memory sheet")
    p.add_argument("--credentials", default=os.environ.get("GPU_SHEETS_CREDENTIALS"),
                   help="service account JSON (env GPU_SHEETS_CREDENTIALS)")
    p.add_argument("--fpga", default=os.environ.get("GPU_FPGA_PORT"),
                   help="serial port of the FPGA (e.g. COM5); omit to use the emulator")
    p.add_argument("--baud", type=int, default=115200)
    p.add_argument("--sync", default="SYNC", choices=["SYNC", "ASYNC"])
    p.add_argument("--poll-s", type=float, default=1.0, help="seconds between Sheet publishes")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=int(os.environ.get("GPU_PORT", "8007")))
    args = p.parse_args(argv)

    if args.sheet:
        if not args.credentials:
            raise SystemExit("--sheet needs --credentials (service account JSON)")
        sheet = GoogleSheet(args.sheet, args.credentials)
    else:
        sheet = MemorySheet()
    gpu = FpgaGpu(args.fpga, args.baud) if args.fpga else GpuEmulator()
    sheet.setup()
    svc = GpuService(sheet, gpu, sync_mode=args.sync, poll_s=args.poll_s)
    svc.start()
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(svc))
    srv.daemon_threads = True
    print(f"gpu_sheets on http://{args.host}:{args.port}  gpu={gpu.label}  sheet={sheet.label}")
    if getattr(sheet, "service_account", None):
        print(f"  share the sheet with {sheet.service_account} (editor): {sheet.url}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
