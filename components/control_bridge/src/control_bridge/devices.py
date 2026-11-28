"""Adapters the control unit talks to. Each has a real client (HTTP, per the team's
contracts) and an offline fake with the same methods, so any part can be missing.

  Memory  SpotifyMemory (memory_spotify, :5001)  | FakeMemory
  ALU     MapsAlu       (alu_maps, :8002)        | FakeAlu   (Python maths: dev only, labelled)
  Output  StravaOutput  (output_strava, :8006)   | FakeOutput
  Disk    LichessDisk   (chessdisk, real study)  | none
Input is chatinput.ChatInput (Twitch), wired in app.py.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import requests

TABLES = json.loads((Path(__file__).with_name("tables.json")).read_text(encoding="utf-8"))
HEX = TABLES["hex"]                                  # byte -> "0xNN"
HEX_TO_BYTE = {h: b for b, h in enumerate(HEX)}      # "0xNN" -> byte (also lower-case below)
HEX_TO_BYTE.update({h.lower(): b for h, b in list(HEX_TO_BYTE.items())})
BANK_SIZE = 48


class DeviceError(Exception):
    def __init__(self, device: str, code: str, message: str):
        super().__init__(f"{device}: {code}: {message}")
        self.device, self.code, self.message = device, code, message


def _hex_to_byte(device: str, value) -> int:
    if isinstance(value, int):
        return value
    if value in HEX_TO_BYTE:
        return HEX_TO_BYTE[value]
    raise DeviceError(device, "BAD_DATA", f"not a bus byte: {value!r}")


class _Http:
    bus = "?"

    def __init__(self, url: str, timeout_s: float = 60.0):
        self.url = url.rstrip("/")
        self.timeout_s = timeout_s
        self.session = requests.Session()

    def _call(self, method: str, path: str, **kw) -> dict:
        try:
            r = self.session.request(method, self.url + path, timeout=self.timeout_s, **kw)
        except requests.RequestException as e:
            raise DeviceError(self.bus, "UNREACHABLE", f"{self.url}: {e}") from None
        try:
            body = r.json()
        except ValueError:
            body = {"raw": r.text[:300]}
        if r.status_code >= 400 or (isinstance(body, dict) and body.get("error")):
            err = body.get("error") if isinstance(body, dict) else None
            if isinstance(err, dict):
                raise DeviceError(self.bus, err.get("code", f"HTTP_{r.status_code}"), err.get("message", ""))
            detail = body.get("detail", body) if isinstance(body, dict) else body
            raise DeviceError(self.bus, f"HTTP_{r.status_code}", str(detail)[:300])
        return body

    def health(self) -> dict:
        return self._call("GET", "/health")


# ---- memory ----------------------------------------------------------------------

class FakeMemory:
    """48-byte in-process memory with an optional delay, shaped like memory_spotify."""
    bus = "SPOTIFY_RAM"
    label = "fake memory (in-process)"

    def __init__(self, delay_s: float = 0.15):
        self.cells = [0] * BANK_SIZE
        self.delay_s = delay_s

    def _wait(self):
        if self.delay_s:
            time.sleep(self.delay_s)

    def _check(self, addr: int):
        if not 0 <= addr < BANK_SIZE:
            raise DeviceError(self.bus, "ADDRESS_OUT_OF_RANGE", f"{addr} not in 0..{BANK_SIZE - 1}")

    def flash(self, image: bytes) -> dict:
        if len(image) > BANK_SIZE:
            raise DeviceError(self.bus, "TOO_BIG", f"{len(image)} bytes > {BANK_SIZE}")
        self._wait()
        self.cells = list(image) + [0] * (BANK_SIZE - len(image))
        return {"replay": True}

    def fetch(self, pc: int) -> tuple[int, int, dict]:
        self._check(pc)
        self._wait()
        pair = self.cells[pc:pc + 2] + [0]  # the memory app returns [M[pc], M[pc+1]]
        return pair[0], pair[1], {"replay": True}

    def read(self, addr: int) -> tuple[int, dict]:
        self._check(addr)
        self._wait()
        return self.cells[addr], {"replay": True, "stale_read": False}

    def write(self, addr: int, value: int) -> dict:
        self._check(addr)
        self._wait()
        self.cells[addr] = value
        return {"replay": True}

    def dump(self) -> list[int]:
        return list(self.cells)


class SpotifyMemory(_Http):
    bus = "SPOTIFY_RAM"

    @property
    def label(self) -> str:
        return f"Spotify memory ({self.url})"

    def flash(self, image: bytes) -> dict:
        body = self._call("POST", "/mem/flash", json={"bytes": list(image)})
        return {"replay": bool(body.get("mock_mode") or body.get("replay"))}

    def fetch(self, pc: int) -> tuple[int, int, dict]:
        b = self._call("GET", f"/fetch/{pc}")
        return int(b["opcode"]), int(b["operand"]), {"replay": bool(b.get("replay"))}

    def read(self, addr: int) -> tuple[int, dict]:
        b = self._call("GET", f"/mem/{addr}")
        return int(b["value"]), {"stale_read": bool(b.get("stale_read")), "replay": bool(b.get("replay"))}

    def write(self, addr: int, value: int) -> dict:
        b = self._call("PUT", f"/mem/{addr}", json={"value": value})
        return {"replay": bool(b.get("replay"))}

    def dump(self) -> list[int]:
        b = self._call("GET", "/mem/dump")
        if "bytes" in b:
            return [int(x) for x in b["bytes"]]
        return [_hex_to_byte(self.bus, h) for h in b.get("hex", [])]


# ---- ALU ---------------------------------------------------------------------------

class FakeAlu:
    """Offline stand-in. It does the maths in Python, which breaks the project rule,
    so it is only for development and is labelled as such everywhere."""
    bus = "MAPS_ALU"
    label = "FAKE ALU (Python maths, not Google Maps)"

    def __init__(self, delay_s: float = 0.4):
        self.delay_s = delay_s

    def compute(self, op: str, a: int, b: int, *, sync_mode: str, cycle_id: int) -> tuple[int, dict, dict]:
        from cpu.isa import Op, alu

        if self.delay_s:
            time.sleep(self.delay_s)
        result, z, c = alu(Op.ADD if op == "ADD" else Op.SUB, a, b)
        # Shape the flags like the Maps ALU: SUB reports A < B in N, with C = 0.
        flags = {"Z": z, "C": c, "N": False} if op == "ADD" else {"Z": z, "N": c, "C": False}
        return result, flags, {"replay": True, "backend": "fake-python"}


class MapsAlu(_Http):
    bus = "MAPS_ALU"

    @property
    def label(self) -> str:
        return f"Google Maps ALU ({self.url})"

    def compute(self, op: str, a: int, b: int, *, sync_mode: str, cycle_id: int) -> tuple[int, dict, dict]:
        frame = {"cycle_id": cycle_id, "bus_type": "CTRL", "src": "N8N_CU", "dst": "MAPS_ALU",
                 "op": op, "addr": "0x00", "data": HEX[a], "data_b": HEX[b],
                 "sync_mode": sync_mode, "flags": {}, "timestamps_ms": {}}
        body = self._call("POST", "/alu", json=frame)
        flags = body.get("flags") or {}
        detail = body.get("alu") or {}
        return (_hex_to_byte(self.bus, body.get("data")),
                {"Z": bool(flags.get("Z")), "N": bool(flags.get("N")), "C": bool(flags.get("C"))},
                {"replay": bool(body.get("replay")), "skew_ms": body.get("timestamps_ms", {}).get("skew_ms"),
                 "backend": detail.get("backend") if isinstance(detail, dict) else None})


# ---- output ------------------------------------------------------------------------

class FakeOutput:
    bus = "STRAVA_GPU"
    label = "fake output (log only)"

    def __init__(self, delay_s: float = 0.3):
        self.delay_s = delay_s
        self.rendered: list[int] = []

    def render(self, value: int, *, sync_mode: str, cycle_id: int, glyph_set: str = "decimal") -> dict:
        if self.delay_s:
            time.sleep(self.delay_s)
        self.rendered.append(value)
        info = {"replay": True, "activity_url": None, "preview_url": None}
        if glyph_set == "ascii":   # mimic the Strava line buffer
            self.lines = getattr(self, "lines", [])
            self._buf = getattr(self, "_buf", "")
            if value == 10:
                self.lines.append(self._buf)
                info.update(flushed=True, text=self._buf, text_buffer="")
                self._buf = ""
            else:
                self._buf += chr(value)
                info.update(flushed=False, text_buffer=self._buf)
        return info


class StravaOutput(_Http):
    bus = "STRAVA_GPU"

    def __init__(self, url: str, timeout_s: float = 180.0, busy_retries: int = 30):
        super().__init__(url, timeout_s)
        self.busy_retries = busy_retries

    @property
    def label(self) -> str:
        return f"Strava output ({self.url})"

    def render(self, value: int, *, sync_mode: str, cycle_id: int, glyph_set: str = "decimal") -> dict:
        frame = {"cycle_id": cycle_id, "bus_type": "DATA", "src": "N8N_CU", "dst": "STRAVA_GPU",
                 "op": "RENDER", "addr": "0x21", "data": HEX[value], "sync_mode": sync_mode,
                 "flags": {}, "timestamps_ms": {}}
        if glyph_set != "decimal":
            frame["glyph_set"] = glyph_set
        for _ in range(self.busy_retries):
            try:
                body = self._call("POST", "/render", json=frame)
                break
            except DeviceError as e:
                if e.code != "BUSY":
                    raise
                time.sleep(2)  # another upload is in flight: wait-state, then retry
        else:
            raise DeviceError(self.bus, "BUSY", "Strava stayed busy")
        r = body.get("render") or {}
        dry_run = "dry-run" in str(r.get("status", "")).lower()
        return {"replay": bool(body.get("replay")) or dry_run,
                # dry-run activity ids are made up: link to the local preview instead
                "activity_url": None if dry_run else r.get("activity_url"),
                "preview_url": r.get("preview_url"), "status": r.get("status"), "dry_run": dry_run,
                **{k: r[k] for k in ("flushed", "text", "text_buffer") if k in r}}


# ---- disk --------------------------------------------------------------------------

class LichessDisk:
    """Boot device: each job's program is saved as a chess game, then loaded back."""
    bus = "LICHESS_HDD"

    def __init__(self, state_file: str, token: str, sector: int = 0):
        from chessdisk.drive import Drive, LichessStudyStore
        from chessdisk.lichess import LichessClient

        study_id = json.loads(Path(state_file).read_text())["study_id"]
        self.store = LichessStudyStore(LichessClient(token), study_id)
        self.drive = Drive(self.store, log=lambda *a: None)
        self.sector = sector

    @property
    def label(self) -> str:
        return f"Lichess drive (study {self.store.study_id}, sector {self.sector})"

    def save(self, image: bytes) -> dict:
        s = self.drive.write(self.sector, image)
        return {"seq": s.seq, "stale_reads": self.drive.stale_reads, "url": self.store.url(self.sector)}

    def load(self) -> tuple[bytes, dict]:
        s = self.drive.read(self.sector)
        return s.payload, {"seq": s.seq, "url": self.store.url(self.sector)}


# ---- GPU (gpu_sheets: Google Sheets VRAM, FPGA or emulator) ----------------------------

class GpuOutput(_Http):
    """Mirrors OUT onto the GPU: text -> PUTC, numbers -> PUTN + newline, then FLIP."""
    bus = "GPU_SHEETS"

    @property
    def label(self) -> str:
        return f"Sheets GPU ({self.url})"

    def _cmd(self, op: str, args: list[int], sync_mode: str, cycle_id: int) -> dict:
        body = self._call("POST", "/gpu", json={
            "cycle_id": cycle_id, "bus_type": "DATA", "src": "N8N_CU", "dst": "GPU_SHEETS",
            "op": op, "args": [HEX[a] for a in args], "sync_mode": sync_mode})
        return body.get("gpu") or {}

    def draw(self, value: int, *, glyph_set: str, sync_mode: str, cycle_id: int) -> dict:
        if glyph_set == "ascii":
            self._cmd("PUTC", [value], sync_mode, cycle_id)
        else:
            self._cmd("PUTN", [value], sync_mode, cycle_id)
            self._cmd("PUTC", [10], sync_mode, cycle_id)
        g = self._cmd("FLIP", [], sync_mode, cycle_id)
        return {"replay": True, "frames": g.get("frames"), "sheet_url": g.get("sheet_url")}
