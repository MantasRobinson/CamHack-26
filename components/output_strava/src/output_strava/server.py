"""HTTP server and OoS-8 bus handler for output_strava (STRAVA_GPU, port 8006)."""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .gpx import TimestampCursor, build_gpx
from .lut import lookup_glyph, normalize_hex_byte, resolve_byte_input
from .strava import (
    DryRunStravaClient,
    StravaClient,
    StravaError,
    TapeRecorder,
    TapeReplayer,
)

PREVIEW_HTML_PATH = Path(__file__).with_name("preview.html")
DEFAULT_PORT = 8006
_LOCAL_ORIGIN_RE = re.compile(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$")


class OutputStravaService:
    """Handles OoS-8 STRAVA_GPU bus frames, SYNC busy locking, and preview queries."""

    def __init__(
        self,
        *,
        client: StravaClient | DryRunStravaClient | None = None,
        dry_run: bool = False,
        cursor: TimestampCursor | None = None,
        recorder: TapeRecorder | None = None,
        replayer: TapeReplayer | None = None,
        preview_base_url: str = f"http://127.0.0.1:{DEFAULT_PORT}",
    ) -> None:
        if client is not None:
            self.client = client
        elif dry_run:
            self.client = DryRunStravaClient()
        else:
            self.client = StravaClient()

        self.cursor = cursor or TimestampCursor()
        self.recorder = recorder
        self.replayer = replayer
        self.preview_base_url = preview_base_url.rstrip("/")

        if self.replayer is not None:
            self.mode = "replay"
        elif dry_run or isinstance(self.client, DryRunStravaClient):
            self.mode = "dry-run"
        else:
            self.mode = "live"

        self._sync_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._busy = False
        self._last_data = "0x7B"
        self._last_render: dict | None = None

    @property
    def busy(self) -> bool:
        with self._state_lock:
            return self._busy

    def health(self) -> dict:
        return {
            "status": "ok",
            "component": "output_strava",
            "mode": self.mode,
            "busy": self.busy,
            "strava_configured": self.client.is_configured(),
        }

    def _error_frame(
        self,
        req: dict,
        *,
        data_hex: str | None = None,
        sync_mode: str = "SYNC",
        code: str,
        message: str,
    ) -> dict:
        dispatched_ms = int((req.get("timestamps_ms") or {}).get("dispatched") or int(time.time() * 1000))
        completed_ms = int(time.time() * 1000)
        return {
            "cycle_id": req.get("cycle_id", 0),
            "bus_type": req.get("bus_type", "DATA"),
            "src": "STRAVA_GPU",
            "dst": req.get("src", "N8N_CU"),
            "op": req.get("op", "RENDER"),
            "addr": req.get("addr", "0x21"),
            "data": data_hex if data_hex is not None else req.get("data", "0x00"),
            "flags": req.get("flags") or {"Z": False, "N": False, "C": False, "IRQ": False},
            "sync_mode": sync_mode,
            "error": {"code": code, "message": message},
            "replay": False,
            "timestamps_ms": {
                "dispatched": dispatched_ms,
                "completed": completed_ms,
                "skew_ms": max(0, completed_ms - dispatched_ms),
            },
        }

    def render(self, frame: dict) -> tuple[int, dict]:
        if not isinstance(frame, dict):
            return 400, self._error_frame({}, code="INVALID_FRAME", message="payload must be a JSON object")

        raw_sync = str(frame.get("sync_mode") or "SYNC").strip().upper()
        if raw_sync not in ("SYNC", "ASYNC"):
            return 400, self._error_frame(
                frame,
                sync_mode=raw_sync,
                code="INVALID_SYNC_MODE",
                message="sync_mode must be 'SYNC' or 'ASYNC'",
            )

        try:
            data_hex = normalize_hex_byte(frame.get("data"))
        except ValueError as exc:
            return 400, self._error_frame(
                frame,
                sync_mode=raw_sync,
                code="INVALID_DATA",
                message=str(exc),
            )

        if self.replayer is not None:
            replayed = self.replayer.match(data_hex=data_hex, sync_mode=raw_sync)
            with self._state_lock:
                self._last_data = data_hex
                self._last_render = replayed.get("render")
            return 200, replayed

        acquired_sync = False
        if raw_sync == "SYNC":
            if not self._sync_lock.acquire(blocking=False):
                return 409, self._error_frame(
                    frame,
                    data_hex=data_hex,
                    sync_mode=raw_sync,
                    code="BUSY",
                    message="Strava GPU upload already in flight",
                )
            acquired_sync = True
            with self._state_lock:
                self._busy = True

        try:
            start_dt = self.cursor.next_start_time()
            gpx_xml, meta = build_gpx(data_hex, start_time_utc=start_dt)
            ext_id = f"oos8_{data_hex}_{start_dt.strftime('%Y%m%dT%H%M%SZ')}"
            name = f"OoS-8 Output: {meta['decimal']} ({data_hex})"
            desc = (
                f"Out-of-Sync Computer (OoS-8) STRAVA_GPU output {meta['decimal']} "
                f"({data_hex}) over Central Cambridge."
            )

            try:
                upload_res = self.client.upload_gpx(
                    gpx_xml,
                    name=name,
                    description=desc,
                    external_id=ext_id,
                    sync=(raw_sync == "SYNC"),
                )
            except StravaError as exc:
                return 502, self._error_frame(
                    frame,
                    data_hex=data_hex,
                    sync_mode=raw_sync,
                    code="STRAVA_ERROR",
                    message=str(exc),
                )

            dispatched_ms = int(
                (frame.get("timestamps_ms") or {}).get("dispatched") or int(time.time() * 1000)
            )
            completed_ms = int(time.time() * 1000)
            render_info = {
                "decimal": meta["decimal"],
                "distance_m": meta["distance_m"],
                "duration_s": meta["duration_s"],
                "point_count": meta["point_count"],
                "bbox": meta["bbox"],
                "start_time_utc": meta["start_time_utc"],
                "upload_id": upload_res["upload_id"],
                "activity_id": upload_res["activity_id"],
                "activity_url": upload_res["activity_url"],
                "status": upload_res["status"],
                "preview_url": f"{self.preview_base_url}/preview?data={data_hex}",
            }
            resp_frame = {
                "cycle_id": frame.get("cycle_id", 0),
                "bus_type": frame.get("bus_type", "DATA"),
                "src": "STRAVA_GPU",
                "dst": frame.get("src", "N8N_CU"),
                "op": frame.get("op", "RENDER"),
                "addr": frame.get("addr", "0x21"),
                "data": data_hex,
                "flags": frame.get("flags") or {"Z": False, "N": False, "C": False, "IRQ": False},
                "sync_mode": raw_sync,
                "error": None,
                "replay": False,
                "timestamps_ms": {
                    "dispatched": dispatched_ms,
                    "completed": completed_ms,
                    "skew_ms": max(0, completed_ms - dispatched_ms),
                },
                "render": render_info,
            }

            with self._state_lock:
                self._last_data = data_hex
                self._last_render = render_info

            if self.recorder is not None:
                self.recorder.record({"data": data_hex, "sync_mode": raw_sync}, resp_frame)
            return 200, resp_frame
        finally:
            if acquired_sync:
                with self._state_lock:
                    self._busy = False
                self._sync_lock.release()

    def preview_data(self, raw_data: str | None = None) -> dict:
        with self._state_lock:
            default_hex = self._last_data
            last_render = self._last_render
        data_hex = resolve_byte_input(raw_data) if raw_data else default_hex
        entry = lookup_glyph(data_hex)
        return {
            "data": data_hex,
            "decimal": entry["decimal"],
            "distance_m": entry["distance_m"],
            "duration_s": entry["duration_s"],
            "point_count": len(entry["points"]),
            "bbox": entry["bbox"],
            "points": entry["points"],
            "last_render": last_render if data_hex == default_hex else None,
        }

    def gpx_for_data(self, raw_data: str | None = None) -> tuple[str, dict]:
        with self._state_lock:
            default_hex = self._last_data
        data_hex = resolve_byte_input(raw_data) if raw_data else default_hex
        return build_gpx(data_hex)


class _OutputHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        service: OutputStravaService,
        preview_html: bytes,
    ) -> None:
        self.service = service
        self.preview_html = preview_html
        super().__init__(server_address, _OutputHandler)


class _OutputHandler(BaseHTTPRequestHandler):
    server: _OutputHTTPServer

    def log_message(self, format: str, *args) -> None:
        return

    def _send_cors_headers(self) -> None:
        origin = self.headers.get("Origin", "")
        if origin and _LOCAL_ORIGIN_RE.match(origin):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._send_cors_headers()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_bytes(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self._send_cors_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", body)

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        raw_data = qs.get("data", [None])[0]

        if path == "/health":
            self._send_json(200, self.server.service.health())
            return
        if path in ("/", "/preview", "/preview.html"):
            self._send_bytes(200, "text/html; charset=utf-8", self.server.preview_html)
            return
        if path == "/api/preview":
            try:
                payload = self.server.service.preview_data(raw_data)
            except ValueError as exc:
                self._send_json(400, {"error": {"code": "INVALID_DATA", "message": str(exc)}})
                return
            self._send_json(200, payload)
            return
        if path == "/api/gpx":
            try:
                gpx_xml, _ = self.server.service.gpx_for_data(raw_data)
            except ValueError as exc:
                self._send_json(400, {"error": {"code": "INVALID_DATA", "message": str(exc)}})
                return
            self._send_bytes(200, "application/gpx+xml; charset=utf-8", gpx_xml.encode("utf-8"))
            return

        self._send_json(404, {"error": {"code": "NOT_FOUND", "message": "unknown route"}})

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path != "/render":
            self._send_json(404, {"error": {"code": "NOT_FOUND", "message": "unknown route"}})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"error": {"code": "INVALID_REQUEST", "message": "invalid Content-Length"}})
            return
        if length <= 0 or length > 65536:
            self._send_json(
                400,
                {"error": {"code": "INVALID_REQUEST", "message": "request body must be 1..65536 bytes"}},
            )
            return

        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            self._send_json(400, {"error": {"code": "INVALID_JSON", "message": str(exc)}})
            return

        status, resp = self.server.service.render(body)
        self._send_json(status, resp)


def create_server(
    service: OutputStravaService,
    *,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
) -> _OutputHTTPServer:
    """Create a configured HTTP server for OutputStravaService."""
    preview_html = PREVIEW_HTML_PATH.read_bytes()
    return _OutputHTTPServer((host, port), service, preview_html)


def serve(
    *,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    dry_run: bool = False,
    record_path: Path | None = None,
    replay_path: Path | None = None,
    open_browser: bool = False,
) -> None:
    """Run the output_strava HTTP service on localhost:8006."""
    recorder = TapeRecorder(record_path) if record_path else None
    replayer = TapeReplayer(replay_path) if replay_path else None
    display_host = "127.0.0.1" if host == "0.0.0.0" else host
    base_url = f"http://{display_host}:{port}"

    cursor = (
        TimestampCursor(path=Path(__file__).resolve().parents[2] / ".strava_cursor.json")
        if not dry_run and replay_path is None
        else TimestampCursor()
    )
    service = OutputStravaService(
        dry_run=dry_run,
        cursor=cursor,
        recorder=recorder,
        replayer=replayer,
        preview_base_url=base_url,
    )
    server = create_server(service, host=host, port=port)
    actual_port = server.server_address[1]
    service.preview_base_url = f"http://{display_host}:{actual_port}"
    preview_url = f"{service.preview_base_url}/preview?data=0x7B"

    print(
        f"STRAVA_GPU listening at {service.preview_base_url} "
        f"[mode={service.mode}] | preview={preview_url}",
        file=sys.stderr,
        flush=True,
    )
    if open_browser:
        webbrowser.open(preview_url)

    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        service.client.close()
        print("STRAVA_GPU stopped", file=sys.stderr, flush=True)
