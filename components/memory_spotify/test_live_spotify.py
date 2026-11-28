#!/usr/bin/env python3
"""
test_live_spotify.py — Live End-to-End Smoke Test for OOS-8 Spotify Memory Service

Runs a 6-step verification sequence against a live running `spotify_mem.py` server:
  1. GET /health (confirms mock_mode=false and failover_mock=false)
  2. POST /mem/init (zero-fills 48 bytes)
  3. Assembles countdown.asm and flashes via POST /mem/flash
  4. GET /fetch/0 (verifies opcode == 0x01 LOAD and operand == 0x0E)
  5. PUT /mem/16 = 0x42, then GET /mem/16 (verifies 0x42 and seq increment)
  6. GET /mem/dump (verifies neighboring bytes 0x0E == 5 and 0x0F == 1 are intact)

Usage:
  python test_live_spotify.py --base-url http://127.0.0.1:5001
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import httpx

from oos8_asm import assemble

COMPONENT_DIR = Path(__file__).resolve().parent


def _diagnose_http(status: int, detail: object) -> str:
    """Produce actionable diagnostic hints for HTTP 401/403/404/429 without leaking secrets."""
    text = str(detail)
    effective = status
    if status == 502:
        match = re.search(r"\b(401|403|404|429)\b", text)
        if match:
            effective = int(match.group(1))

    hints = {
        401: (
            "HTTP 401 Unauthorized: Spotify rejected the OAuth token. "
            "Re-run `python get_spotify_token.py` to refresh SPOTIFY_REFRESH_TOKEN in .env "
            "and verify SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET."
        ),
        403: (
            "HTTP 403 Forbidden: Ensure the authenticated Spotify account owns the target "
            "playlist (or is an approved Development Mode user) and holds Spotify Premium "
            "with playlist-modify-private / playlist-modify-public scopes."
        ),
        404: (
            "HTTP 404 Not Found: Verify SPOTIFY_RAM_PLAYLIST_ID (and SPOTIFY_ROM_PLAYLIST_ID "
            "if MEMORY_LAYOUT=split) is a valid 22-character playlist ID (not a full URL)."
        ),
        429: (
            "HTTP 429 Rate Limited / Quota Exceeded: Spotify throttled requests. "
            "Increase MIN_REQUEST_INTERVAL_MS (e.g. 1500+) or wait for Retry-After to elapse."
        ),
    }
    hint = hints.get(effective, f"HTTP {status}: {text}")
    return f"{hint} (server detail: {text})"


def run_smoke_test(base_url: str, *, allow_mock: bool = False, timeout_s: float = 30.0) -> int:
    url = base_url.rstrip("/")
    countdown_path = COMPONENT_DIR / "countdown.asm"
    compiled = assemble(countdown_path.read_text(encoding="utf-8"))

    try:
        with httpx.Client(base_url=url, timeout=timeout_s) as client:
            # 1. GET /health
            print("[1/6] GET /health ...")
            resp = client.get("/health")
            if resp.status_code != 200:
                print(f"FAIL: {_diagnose_http(resp.status_code, resp.text)}", file=sys.stderr)
                return 1
            health = resp.json()
            if health.get("status") != "ok":
                print(f"FAIL: Unexpected /health status: {health}", file=sys.stderr)
                return 1
            if not allow_mock and (health.get("mock_mode") or health.get("failover_mock")):
                print(
                    "FAIL: Server is running in mock/failover mode "
                    f"(mock_mode={health.get('mock_mode')}, "
                    f"failover_mock={health.get('failover_mock')}). "
                    "Start with MOCK_MODE=false (or pass --allow-mock to override).",
                    file=sys.stderr,
                )
                return 1
            print(
                f"      OK (sync_mode={health.get('sync_mode')}, "
                f"layout={health.get('memory_layout')}, bank_size={health.get('bank_size')})"
            )

            # 2. POST /mem/init
            print("[2/6] POST /mem/init ...")
            resp = client.post("/mem/init")
            if resp.status_code != 200:
                print(f"FAIL: {_diagnose_http(resp.status_code, resp.text)}", file=sys.stderr)
                return 1
            init_data = resp.json()
            if not allow_mock and init_data.get("failover_mock"):
                print("FAIL: Entered failover_mock during /mem/init (Spotify 429 quota).", file=sys.stderr)
                return 1
            print(
                f"      OK (tracks_written={init_data.get('tracks_written')}, "
                f"seq={init_data.get('seq')}, snapshot_id={init_data.get('snapshot_id')})"
            )

            # 3. Flash countdown.asm
            print("[3/6] Assembling countdown.asm & POST /mem/flash ...")
            resp = client.post("/mem/flash", json=compiled)
            if resp.status_code != 200:
                print(f"FAIL: {_diagnose_http(resp.status_code, resp.text)}", file=sys.stderr)
                return 1
            flash_data = resp.json()
            seq_after_flash = int(flash_data["seq"])
            if flash_data.get("bytes_flashed") != 16:
                print(f"FAIL: Expected 16 bytes_flashed, got {flash_data}", file=sys.stderr)
                return 1
            print(
                f"      OK (bytes_flashed=16, seq={seq_after_flash}, "
                f"snapshot_id={flash_data.get('snapshot_id')})"
            )

            # 4. GET /fetch/0
            print("[4/6] GET /fetch/0 ...")
            resp = client.get("/fetch/0")
            if resp.status_code != 200:
                print(f"FAIL: {_diagnose_http(resp.status_code, resp.text)}", file=sys.stderr)
                return 1
            fetch0 = resp.json()
            if fetch0.get("opcode") != 0x01 or fetch0.get("operand") != 0x0E:
                print(
                    f"FAIL: Expected opcode=0x01 (LOAD) and operand=0x0E, got {fetch0}",
                    file=sys.stderr,
                )
                return 1
            print(
                f"      OK (opcode=0x{fetch0['opcode']:02X} [{fetch0.get('mnemonic')}], "
                f"operand=0x{fetch0['operand']:02X})"
            )

            # 5. PUT /mem/16 = 0x42, then GET /mem/16
            print("[5/6] PUT /mem/16 = 0x42 & GET /mem/16 ...")
            resp = client.put("/mem/16", json={"value": 0x42})
            if resp.status_code != 200:
                print(f"FAIL: {_diagnose_http(resp.status_code, resp.text)}", file=sys.stderr)
                return 1
            put_data = resp.json()
            seq_after_write = int(put_data["seq"])
            if seq_after_write <= seq_after_flash:
                print(
                    f"FAIL: Expected seq to increment past {seq_after_flash}, got {seq_after_write}",
                    file=sys.stderr,
                )
                return 1

            resp = client.get("/mem/16")
            if resp.status_code != 200:
                print(f"FAIL: {_diagnose_http(resp.status_code, resp.text)}", file=sys.stderr)
                return 1
            read16 = resp.json()
            if read16.get("value") != 0x42 or int(read16["seq"]) < seq_after_write:
                print(f"FAIL: Expected value=0x42 and seq>={seq_after_write}, got {read16}", file=sys.stderr)
                return 1
            print(
                f"      OK (value={read16.get('hex')}, seq={read16.get('seq')}, "
                f"stale_read={read16.get('stale_read')})"
            )

            # 6. GET /mem/dump integrity check
            print("[6/6] GET /mem/dump (verifying neighboring bytes 0x0E==5, 0x0F==1) ...")
            resp = client.get("/mem/dump")
            if resp.status_code != 200:
                print(f"FAIL: {_diagnose_http(resp.status_code, resp.text)}", file=sys.stderr)
                return 1
            dump = resp.json()
            mem = dump.get("bytes", [])
            if len(mem) < 17 or mem[0x0E] != 5 or mem[0x0F] != 1 or mem[16] != 0x42:
                print(
                    f"FAIL: Neighboring bytes corrupted or mismatch: "
                    f"mem[0x0E]={mem[0x0E] if len(mem) > 0x0E else None}, "
                    f"mem[0x0F]={mem[0x0F] if len(mem) > 0x0F else None}, "
                    f"mem[16]={mem[16] if len(mem) > 16 else None}",
                    file=sys.stderr,
                )
                return 1
            print(
                f"      OK (0x0E={mem[0x0E]}, 0x0F={mem[0x0F]}, 0x10=0x{mem[16]:02X}, "
                f"snapshot_id={dump.get('snapshot_id')})"
            )

    except httpx.ConnectError as exc:
        print(
            f"FAIL: Could not connect to {url}. Start the server first with .\\start_mem.ps1 "
            f"({exc})",
            file=sys.stderr,
        )
        return 1
    except httpx.HTTPError as exc:
        print(f"FAIL: HTTP transport error against {url}: {exc}", file=sys.stderr)
        return 1

    print("\nALL 6 LIVE SMOKE TEST STEPS PASSED.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OOS-8 Live Spotify Memory Smoke Test")
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:5001",
        help="Running spotify_mem.py server URL (default: http://127.0.0.1:5001)",
    )
    parser.add_argument(
        "--allow-mock",
        action="store_true",
        help="Allow running against a server in MOCK_MODE=true",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="HTTP client timeout in seconds (default: 30.0)",
    )
    args = parser.parse_args(argv)
    return run_smoke_test(args.base_url, allow_mock=args.allow_mock, timeout_s=args.timeout)


if __name__ == "__main__":
    sys.exit(main())
