#!/usr/bin/env python3
"""
demo_ram_writes.py — Live RAM Write Demo Driver for the OOS-8 Visualizer

Drives realistic memory initialization, program flashes, and individual byte
writes against a running `spotify_mem.py` server so `/player` flashes modified
slots and plays Chiptune Chime / Spotify Web Playback audio in real time.

Usage:
  python demo_ram_writes.py --mode fib
  python demo_ram_writes.py --mode countdown --delay 2.0 --loop
  python demo_ram_writes.py --mode sweep
  python demo_ram_writes.py --mode async-race
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import httpx

from oos8_asm import assemble

COMPONENT_DIR = Path(__file__).resolve().parent


def _put_byte(client: httpx.Client, addr: int, value: int) -> dict:
    resp = client.put(f"/mem/{addr}", json={"value": value})
    resp.raise_for_status()
    data = resp.json()
    print(
        f"  PUT /mem/0x{addr:02X} ({addr:2d}) <- 0x{value:02X} ({value:3d})  "
        f"[seq={data.get('seq')}, snap={data.get('snapshot_id')}]"
    )
    return data


def _flash_asm(client: httpx.Client, rel_path: str) -> None:
    asm_path = COMPONENT_DIR / rel_path
    compiled = assemble(asm_path.read_text(encoding="utf-8"))
    resp = client.post("/mem/flash", json=compiled)
    resp.raise_for_status()
    data = resp.json()
    print(
        f"  FLASH {rel_path} ({data.get('bytes_flashed')} bytes)  "
        f"[seq={data.get('seq')}, snap={data.get('snapshot_id')}]"
    )


def _init_ram(client: httpx.Client) -> None:
    resp = client.post("/mem/init")
    resp.raise_for_status()
    data = resp.json()
    print(
        f"  INIT RAM ({data.get('tracks_written')} tracks zeroed)  "
        f"[seq={data.get('seq')}, snap={data.get('snapshot_id')}]"
    )


def run_fib(client: httpx.Client, delay_s: float) -> None:
    """Flash fibonacci.asm and write Fibonacci terms into 0x20..0x2C."""
    print("\n[demo: fib] Initializing RAM & flashing programs/fibonacci.asm ...")
    _init_ram(client)
    time.sleep(delay_s)
    _flash_asm(client, "programs/fibonacci.asm")
    time.sleep(delay_s)

    fib_seq = [1, 1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233]
    for offset, val in enumerate(fib_seq):
        _put_byte(client, 0x20 + offset, val)
        time.sleep(delay_s)


def run_countdown(client: httpx.Client, delay_s: float) -> None:
    """Flash countdown.asm and step memory counter at 0x0E from 5 down to 0."""
    print("\n[demo: countdown] Flashing countdown.asm and counting down 0x0E (5 -> 0) ...")
    _init_ram(client)
    time.sleep(delay_s)
    _flash_asm(client, "countdown.asm")
    time.sleep(delay_s)

    for val in (4, 3, 2, 1, 0):
        _put_byte(client, 0x0E, val)
        time.sleep(delay_s)


def run_sweep(client: httpx.Client, delay_s: float) -> None:
    """Write all 16 nibble patterns across 0x10..0x2F to showcase LUT tracks."""
    print("\n[demo: sweep] Writing nibble patterns across 0x10..0x2F ...")
    _init_ram(client)
    time.sleep(delay_s)

    values = [((n << 4) | n) for n in range(1, 16)] + [((n << 4) | (15 - n)) for n in range(16)]
    for idx, val in enumerate(values):
        _put_byte(client, 0x10 + idx, val)
        time.sleep(delay_s)


def run_async_race(client: httpx.Client, delay_s: float) -> None:
    """Toggle ASYNC mode, write to 0x20, and read immediately to show stale reads."""
    print("\n[demo: async-race] Switching to ASYNC mode to demonstrate stale CDN reads ...")
    _init_ram(client)
    time.sleep(delay_s)

    try:
        mode_res = client.post("/mode", json={"sync_mode": "ASYNC"})
        mode_res.raise_for_status()
        print("  MODE -> ASYNC")

        for val in (0xAA, 0xBB, 0xCC, 0xDD):
            _put_byte(client, 0x20, val)
            read_res = client.get("/mem/20")
            read_res.raise_for_status()
            rd = read_res.json()
            print(
                f"  GET /mem/0x20 -> {rd.get('hex')} (expected 0x{val:02X})  "
                f"stale_read={rd.get('stale_read')} [seq={rd.get('seq')}]"
            )
            time.sleep(delay_s)
    finally:
        client.post("/mode", json={"sync_mode": "SYNC"}).raise_for_status()
        print("  MODE -> SYNC (restored)")


MODES = {
    "fib": run_fib,
    "countdown": run_countdown,
    "sweep": run_sweep,
    "async-race": run_async_race,
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OOS-8 Spotify RAM Visualizer Demo Writer")
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:5001",
        help="Running spotify_mem.py server URL (default: http://127.0.0.1:5001)",
    )
    parser.add_argument(
        "--mode",
        choices=tuple(MODES),
        default="fib",
        help="Demo pattern to run (default: fib)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.2,
        help="Seconds to pause between writes (default: 1.2 so 1.0s polling catches every write)",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Repeat the demo sequence continuously until Ctrl+C",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=60.0,
        help="HTTP request timeout in seconds (default: 60.0 for live Spotify barriers)",
    )
    args = parser.parse_args(argv)

    base_url = args.base_url.rstrip("/")
    runner = MODES[args.mode]

    try:
        with httpx.Client(base_url=base_url, timeout=args.timeout) as client:
            health = client.get("/health")
            health.raise_for_status()
            h = health.json()
            print(
                f"Connected to {base_url} (mock_mode={h.get('mock_mode')}, "
                f"sync_mode={h.get('sync_mode')}, bank_size={h.get('bank_size')})"
            )
            print(f"Open {base_url}/player in your browser to watch live RAM writes.")

            while True:
                runner(client, args.delay)
                if not args.loop:
                    break
    except KeyboardInterrupt:
        print("\nDemo stopped by user.")
        return 0
    except httpx.TimeoutException as exc:
        print(
            f"Error: Request timed out against {base_url} after {args.timeout}s "
            f"(live Spotify rate limiting/barrier took longer than timeout). "
            f"Try --timeout 120 or ensure /player isn't hammering an uncached cold start. ({exc})",
            file=sys.stderr,
        )
        return 1
    except httpx.ConnectError as exc:
        print(
            f"Error: Could not connect to {base_url}. Start the server first with .\\start_mem.ps1 ({exc})",
            file=sys.stderr,
        )
        return 1
    except httpx.HTTPStatusError as exc:
        print(
            f"Error: HTTP {exc.response.status_code} from {exc.request.url}: {exc.response.text}",
            file=sys.stderr,
        )
        return 1

    print("\nDemo complete.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
