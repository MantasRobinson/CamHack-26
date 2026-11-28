#!/usr/bin/env python3
"""
oos8_asm.py — OOS-8 v0.1.1 Assembler & Spotify Playlist Flasher

Assembles 8-bit accumulator OOS-8 v0.1.1 assembly into fixed 2-byte
[opcode][operand] instructions and encodes each byte as a pair of Spotify
track URIs using the shared 16-nibble lookup table in lut.json.

Usage:
  python oos8_asm.py countdown.asm --out rom.json
  python oos8_asm.py countdown.asm --flash
  python oos8_asm.py countdown.asm --flash --playlist-id PLAYLIST_ID --token ACCESS_TOKEN
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sys
from pathlib import Path
from typing import Any
from urllib import error, parse, request

LUT_PATH = Path(__file__).with_name("lut.json")
with LUT_PATH.open("r", encoding="utf-8") as _f:
    SPOTIFY_LUT: list[str] = json.load(_f)

if len(SPOTIFY_LUT) != 16:
    raise ValueError(f"lut.json must contain exactly 16 URIs, got {len(SPOTIFY_LUT)}")

# Precomputed byte -> (high_nibble_uri, low_nibble_uri) lookup table
BYTE_TO_TRACKS: tuple[tuple[str, str], ...] = tuple(
    (hi_uri, lo_uri) for hi_uri in SPOTIFY_LUT for lo_uri in SPOTIFY_LUT
)

OPCODES: dict[str, tuple[int, str, int]] = {
    "HALT": (0x00, "CONTROL", 0),
    "LOAD": (0x01, "MEMORY", 1),
    "LOADI": (0x02, "MEMORY", 1),
    "STORE": (0x03, "MEMORY", 1),
    "NOP": (0x0F, "CONTROL", 0),
    "ADD": (0x10, "ALU", 1),
    "ADDI": (0x11, "ALU", 1),
    "SUB": (0x12, "ALU", 1),
    "SUBI": (0x13, "ALU", 1),
    "JMP": (0x20, "BRANCH", 1),
    "JZ": (0x21, "BRANCH", 1),
    "JNZ": (0x22, "BRANCH", 1),
    "JC": (0x23, "BRANCH", 1),
    "IN": (0x30, "IO", 0),
    "OUT": (0x31, "IO", 0),
}

_LABEL_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*)$")


class AssemblyError(ValueError):
    """Raised when OOS-8 assembly source contains invalid syntax or operands."""


def _load_env_files() -> None:
    """Silently load .env from component dir and repo root without overwriting OS env."""
    candidates = [
        Path(__file__).with_name(".env"),
        Path(__file__).resolve().parents[2] / ".env",
    ]
    try:
        from dotenv import load_dotenv  # type: ignore

        for path in candidates:
            if path.is_file():
                load_dotenv(path, override=False)
        return
    except ImportError:
        pass

    for path in candidates:
        if not path.is_file():
            continue
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val


def _parse_int(token: str, lineno: int) -> int:
    try:
        val = int(token, 0)
    except ValueError as exc:
        raise AssemblyError(f"Line {lineno}: invalid integer literal '{token}'") from exc
    if not 0 <= val <= 0xFF:
        raise AssemblyError(f"Line {lineno}: value {val} out of 8-bit range (0..255)")
    return val


def _resolve_value(token: str, labels: dict[str, int] | None, lineno: int) -> int:
    t = token.strip()
    if labels is not None and t in labels:
        return labels[t]
    try:
        return _parse_int(t, lineno)
    except AssemblyError:
        if labels is None:
            return 0
        raise AssemblyError(f"Line {lineno}: unknown label or value '{t}'") from None


def _split_args(rest: str) -> list[str]:
    if not rest.strip():
        return []
    return [part for part in re.split(r"[\s,]+", rest.strip()) if part]


def _pass_statements(
    source: str,
    labels: dict[str, int] | None,
    record_labels: dict[str, int],
) -> list[tuple[int, int, list[int], str]]:
    statements: list[tuple[int, int, list[int], str]] = []
    pc = 0

    for lineno, raw in enumerate(source.splitlines(), 1):
        line = raw.split(";", 1)[0].strip()
        if not line:
            continue

        while match := _LABEL_RE.match(line):
            lbl, line = match.group(1), match.group(2).strip()
            if labels is None:
                if lbl in record_labels:
                    raise AssemblyError(f"Line {lineno}: duplicate label '{lbl}'")
                record_labels[lbl] = pc

        if not line:
            continue

        parts = line.split(None, 1)
        head = parts[0]
        rest = parts[1] if len(parts) > 1 else ""
        head_lower = head.lower()

        if head_lower == ".org":
            args = _split_args(rest)
            if len(args) != 1:
                raise AssemblyError(f"Line {lineno}: .org requires exactly 1 address")
            pc = _parse_int(args[0], lineno)
            continue

        if head_lower == ".byte":
            args = _split_args(rest)
            if not args:
                raise AssemblyError(f"Line {lineno}: .byte requires at least 1 byte value")
            data = [_resolve_value(arg, labels, lineno) for arg in args]
            statements.append((lineno, pc, data, line))
            pc += len(data)
            continue

        mnemonic = head.upper()
        if mnemonic not in OPCODES:
            raise AssemblyError(f"Line {lineno}: unknown mnemonic '{head}'")

        opcode, _, arity = OPCODES[mnemonic]
        args = _split_args(rest)
        if arity == 0:
            if len(args) > 1:
                raise AssemblyError(f"Line {lineno}: {mnemonic} takes at most 1 operand")
            operand = _resolve_value(args[0], labels, lineno) if args else 0x00
        else:
            if len(args) != 1:
                raise AssemblyError(f"Line {lineno}: {mnemonic} requires 1 operand")
            operand = _resolve_value(args[0], labels, lineno)

        statements.append((lineno, pc, [opcode, operand], line))
        pc += 2

    return statements


def assemble(source: str) -> dict[str, Any]:
    """Assemble OOS-8 v0.1.1 source into byte image, entries, labels, and track URIs."""
    labels: dict[str, int] = {}
    _pass_statements(source, None, labels)
    statements = _pass_statements(source, labels, {})

    memory = [0] * 256
    written = [False] * 256
    max_end = 0
    entries: list[dict[str, Any]] = []

    for lineno, addr, data, src_line in statements:
        for offset, byte_val in enumerate(data):
            target = addr + offset
            if not 0 <= target <= 0xFF:
                raise AssemblyError(f"Line {lineno}: address 0x{target:02X} exceeds 256-byte space")
            if written[target]:
                raise AssemblyError(f"Line {lineno}: address 0x{target:02X} written twice")
            written[target] = True
            memory[target] = byte_val

        end = addr + len(data)
        if end > max_end:
            max_end = end

        tracks = [uri for b in data for uri in BYTE_TO_TRACKS[b]]
        entries.append(
            {
                "addr": f"0x{addr:02X}",
                "src": src_line,
                "bytes": [f"0x{b:02X}" for b in data],
                "tracks": tracks,
            }
        )

    image = memory[:max_end]
    flat_tracks = [uri for b in image for uri in BYTE_TO_TRACKS[b]]
    return {
        "isa": "OOS-8 v0.1.1",
        "bytes": image,
        "hex": [f"0x{b:02X}" for b in image],
        "labels": {k: f"0x{v:02X}" for k, v in labels.items()},
        "entries": entries,
        "tracks": flat_tracks,
    }


def assemble_bytes(source: str) -> list[int]:
    """Convenience helper returning only the assembled byte list."""
    return assemble(source)["bytes"]


def bytes_to_tracks(data: list[int], bank_size: int | None = None) -> list[str]:
    """Encode bytes into Spotify track URIs, optionally zero-padding to bank_size."""
    padded = list(data)
    if bank_size is not None:
        if len(padded) > bank_size:
            raise ValueError(f"Image size {len(padded)} exceeds bank_size {bank_size}")
        padded.extend([0] * (bank_size - len(padded)))
    uris: list[str] = []
    for b in padded:
        if not 0 <= b <= 0xFF:
            raise ValueError(f"Byte out of range (0..255): {b}")
        uris.extend(BYTE_TO_TRACKS[b])
    return uris


def refresh_access_token_from_env() -> str:
    """Refresh a Spotify OAuth access token using credentials in env / .env."""
    _load_env_files()
    client_id = os.environ.get("SPOTIFY_CLIENT_ID", "").strip()
    client_secret = os.environ.get("SPOTIFY_CLIENT_SECRET", "").strip()
    refresh_token = os.environ.get("SPOTIFY_REFRESH_TOKEN", "").strip()
    if not client_id or not client_secret or not refresh_token:
        raise RuntimeError(
            "Missing SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET, or SPOTIFY_REFRESH_TOKEN in environment/.env"
        )

    basic = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("ascii")
    body = parse.urlencode(
        {"grant_type": "refresh_token", "refresh_token": refresh_token}
    ).encode("utf-8")
    req = request.Request(
        "https://accounts.spotify.com/api/token",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Basic {basic}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    try:
        with request.urlopen(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        raise RuntimeError(f"Spotify token refresh failed with HTTP {exc.code}") from exc

    access_token = payload.get("access_token")
    if not access_token:
        raise RuntimeError("Spotify token refresh response omitted access_token")
    return str(access_token)


def resolve_target_playlist_id(explicit_id: str | None) -> str:
    """Resolve target playlist ID from CLI arg or env (respecting MEMORY_LAYOUT)."""
    if explicit_id:
        return explicit_id.strip()
    _load_env_files()
    layout = os.environ.get("MEMORY_LAYOUT", "unified").strip().lower()
    if layout == "split":
        pid = os.environ.get("SPOTIFY_ROM_PLAYLIST_ID") or os.environ.get("SPOTIFY_RAM_PLAYLIST_ID")
    else:
        pid = os.environ.get("SPOTIFY_RAM_PLAYLIST_ID") or os.environ.get("SPOTIFY_ROM_PLAYLIST_ID")
    if not pid or not pid.strip():
        raise RuntimeError(
            "No playlist ID provided (--playlist-id) and no SPOTIFY_RAM_PLAYLIST_ID / "
            "SPOTIFY_ROM_PLAYLIST_ID found in environment/.env"
        )
    return pid.strip()


def flash_spotify_playlist(playlist_id: str, token: str, uris: list[str]) -> dict[str, Any]:
    """Replace playlist contents atomically via Spotify 2026 /items endpoint."""
    if len(uris) > 100:
        raise ValueError(f"Program uses {len(uris)} tracks (>100 Spotify single-PUT limit).")
    url = f"https://api.spotify.com/v1/playlists/{playlist_id}/items"
    payload = json.dumps({"uris": uris}).encode("utf-8")
    req = request.Request(
        url,
        data=payload,
        method="PUT",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8")
        result = json.loads(raw) if raw else {}
        return {"status": resp.status, "snapshot_id": result.get("snapshot_id")}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OOS-8 v0.1.1 Assembler & Spotify Flasher")
    parser.add_argument("asm_file", help="Path to .asm source file")
    parser.add_argument("--out", default="rom.json", help="Output JSON path (default: rom.json)")
    parser.add_argument("--flash", action="store_true", help="Flash assembled tracks to Spotify")
    parser.add_argument("--playlist-id", help="Override target Spotify playlist ID")
    parser.add_argument("--token", help="Optional Spotify OAuth Bearer token (auto-refreshes if omitted)")
    parser.add_argument("--bank-size", type=int, default=48, help="Pad flashed image to N bytes (default: 48)")
    parser.add_argument("--no-pad", action="store_true", help="Do not zero-pad flashed tracks to bank-size")
    args = parser.parse_args(argv)

    source = Path(args.asm_file).read_text(encoding="utf-8")
    compiled = assemble(source)

    out_path = Path(args.out)
    out_path.write_text(json.dumps(compiled, indent=2) + "\n", encoding="utf-8")

    for entry in compiled["entries"]:
        print(f"{entry['addr']}: {' '.join(entry['bytes'])}  ; {entry['src']}")
    print("Bytes:", " ".join(f"{b:02X}" for b in compiled["bytes"]))
    print(
        f"Wrote {len(compiled['bytes'])} bytes ({len(compiled['tracks'])} Spotify tracks) to {out_path}"
    )

    if args.flash:
        token = args.token or refresh_access_token_from_env()
        playlist_id = resolve_target_playlist_id(args.playlist_id)
        uris = bytes_to_tracks(
            compiled["bytes"],
            bank_size=None if args.no_pad else args.bank_size,
        )
        res = flash_spotify_playlist(playlist_id, token, uris)
        print(
            f"Flashed {len(uris)} tracks to playlist {playlist_id} "
            f"(HTTP {res['status']}, snapshot_id={res['snapshot_id']})"
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())
