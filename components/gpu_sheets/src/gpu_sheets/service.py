"""gpu_sheets service (port 8007): POST bus frames in, the Sheet is the GPU's memory.

  POST /gpu        canonical bus frame: {"op": "PUTC", "data": "0x48", "args": [...], "sync_mode"}
                   -> appended to the Sheet's command buffer; SYNC waits until the GPU ran it.
  POST /mode       {"sync_mode": "SYNC" | "ASYNC"}  (ASYNC = single buffer, tearing visible)
  GET  /api/state  framebuffer, palette, recent commands, stats
  GET  /health     plain JSON
  GET  /           local viewer (mirrors the Sheet)

The worker polls the Sheet's command buffer, runs queued rows on the GPU (FPGA or
emulator), then writes status marks and, if the picture changed, the whole VRAM in one go.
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

from .gpu import HEIGHT, OPS, PALETTE, WIDTH, FpgaGpu, GpuEmulator, GpuError
from .sheets import GoogleSheet, MemorySheet, SheetError

STATIC = Path(__file__).with_name("static")
HEX_TO_BYTE = {f"0x{b:02X}": b for b in range(256)}
HEX_TO_BYTE.update({k.lower(): v for k, v in list(HEX_TO_BYTE.items())})


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def to_byte(v) -> int:
    if isinstance(v, int) and 0 <= v <= 255:
        return v
    if isinstance(v, str) and v in HEX_TO_BYTE:
        return HEX_TO_BYTE[v]
    raise ValueError(f"not a byte: {v!r}")


class GpuService:
    def __init__(self, sheet, gpu, *, sync_mode: str = "SYNC", poll_s: float = 1.0,
                 idle_poll_s: float = 5.0, log=print):
        self.sheet, self.gpu = sheet, gpu
        self.sync_mode = sync_mode
        self.gpu.set_sync_mode(sync_mode)
        self.poll_s = poll_s
        self.idle_poll_s = idle_poll_s
        self._wake = threading.Event()
        self.log = log
        self.seq = 0
        self.recent: deque[dict] = deque(maxlen=60)
        self.mirror = [[0] * WIDTH for _ in range(HEIGHT)]
        self.tears = 0
        self.errors = 0
        self._done: dict[int, threading.Event] = {}
        self._status: dict[int, str] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()

    # ---- CPU side -------------------------------------------------------------------
    def submit(self, op: str, args: list[int], *, sync_mode: str, note: str = "",
               timeout_s: float = 120.0) -> dict:
        if op not in OPS:
            raise ValueError(f"unknown op {op!r}; known: {', '.join(OPS)}")
        with self._lock:
            self.seq += 1
            seq = self.seq
            ev = self._done[seq] = threading.Event()
        issued = now_ms()
        row = self.sheet.append_command([seq, op, ",".join(str(a) for a in args), "queued", issued, "", note])
        entry = {"seq": seq, "op": op, "args": args, "status": "queued", "issued_ms": issued,
                 "row": row, "note": note}
        self.recent.appendleft(entry)
        self._wake.set()   # new work: poll now instead of waiting out the idle interval
        if sync_mode == "SYNC" and not ev.wait(timeout_s):
            return {**entry, "status": "timeout"}
        return {**entry, "status": self._status.get(seq, "queued")}

    # ---- GPU side ---------------------------------------------------------------------
    def start(self) -> None:
        threading.Thread(target=self._worker, daemon=True, name="gpu-worker").start()

    def _worker(self) -> None:
        # Poll quickly while our own commands are waiting; otherwise only now and then
        # (rows added to the Sheet by hand or by another writer still get picked up).
        while not self._stop.is_set():
            try:
                self.poll_once()
            except (SheetError, GpuError) as e:
                self.errors += 1
                self.log(f"[gpu] {e}")
                time.sleep(5)
            with self._lock:
                busy = bool(self._done)
            self._wake.wait(self.poll_s if busy else self.idle_poll_s)
            self._wake.clear()

    def poll_once(self) -> int:
        queued = sorted(self.sheet.queued_commands(), key=lambda rw: int(rw[1][0] or 0))
        if not queued:
            return 0
        done, changed = [], False
        for row_no, row in queued:
            seq, op = int(row[0]), row[1]
            args = [int(a) for a in row[2].split(",") if a.strip()] if row[2] else []
            try:
                changed |= self.gpu.execute(op, args)
                status = "done"
            except (GpuError, ValueError) as e:
                status = f"error: {e}"
                self.errors += 1
            done.append((row_no, status, now_ms()))
            self._status[seq] = status
            if not self.gpu.double_buffer:
                self.tears += 1   # single-buffered: each command is visible as soon as it lands
        fb = self.gpu.framebuffer() if changed else None
        self.sheet.commit(done, fb)
        if fb is not None:
            self.mirror = fb
        for row_no, status, done_ms in done:
            for e in self.recent:
                if e["row"] == row_no:
                    e["status"], e["done_ms"] = status, done_ms
        with self._lock:
            for row_no, row in queued:
                ev = self._done.pop(int(row[0]), None)
                if ev:
                    ev.set()
        return len(done)

    def set_mode(self, mode: str) -> None:
        self.sync_mode = mode
        self.gpu.set_sync_mode(mode)

    def state(self) -> dict:
        return {"width": WIDTH, "height": HEIGHT, "palette": PALETTE, "framebuffer": self.mirror,
                "recent": list(self.recent)[:30], "sync_mode": self.sync_mode,
                "gpu": self.gpu.label, "sheet": self.sheet.label, "sheet_url": self.sheet.url,
                "stats": {"frames": self.gpu.frames, "executed": self.gpu.executed,
                          "queued": sum(1 for e in self.recent if e["status"] == "queued"),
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
    p.add_argument("--poll-s", type=float, default=1.0)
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
