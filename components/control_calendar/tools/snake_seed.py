"""Set up a Snake game: draw the board on the GPU and write the food list to the Lichess disk.

    python tools/snake_seed.py               # GPU, disk and CU URLs from config.toml
    python tools/snake_seed.py --no-disk     # board only (the food list is already on the drive)

Loading a program resets RAM, not the board or the disk, so this can run before or after
`load snake`. It is an offline tool talking to the GPU and disk services directly, not through
the CPU. It also sets the heading to right (0x01): the CU's mock input, or the live joystick's
POST /reset (heading right, queued turns dropped). The layout must
match programs/snake.asm (tests/test_snake.py checks that).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from control_calendar import isa
from control_calendar.adapters.http import HttpComponent

WALL, EMPTY, HEADT, FOOD, RIGHT = 0x04, 0x00, 0x02, 0x03, 0x01
BASE, COLS = isa.VRAM_BASE, 16
ROWS = len(isa.VRAM_ADDRS) // COLS                      # 13: the board is 16 x 13 tiles
SNAKE = [(0xA3, RIGHT), (0xA4, RIGHT), (0xA5, HEADT)]  # tail .. head (row 7), heading right
FIRST_FOOD = 0xA9
FOOD_LIST = [0xC7, 0xB2, 0xDB, 0x9C, 0xE4, 0xBA]  # disk sectors 1, 2, ...; then 0x00 ends it


def board_commands() -> list[tuple[str, list[int]]]:
    """GPU commands: walls everywhere, a 14 x 11 empty playfield, the snake, the first food."""
    cmds = [("TFILL", [BASE, COLS, ROWS, WALL]), ("TFILL", [BASE + COLS + 1, COLS - 2, ROWS - 2, EMPTY])]
    cmds += [("TILE", [addr, value]) for addr, value in SNAKE]
    return cmds + [("TILE", [FIRST_FOOD, FOOD])]


def disk_writes(sectors: int | None = None) -> list[tuple[int, int]]:
    """(sector, byte) pairs: the food list from sector 1, then the 0x00 terminator. A disk with
    fewer sectors gets a shorter list (sector 0 is unused, the last one holds the terminator)."""
    foods = FOOD_LIST if sectors is None else FOOD_LIST[: max(0, sectors - 2)]
    pairs = [(i + 1, tile) for i, tile in enumerate(foods)]
    return pairs + [(len(foods) + 1, 0x00)]


def board_tiles() -> dict[int, int]:
    """The tile map board_commands() draws (for mocks and tests)."""
    tiles = {a: WALL for a in range(BASE, 0x100)}
    for row in range(1, ROWS - 1):
        for col in range(1, COLS - 1):
            tiles[BASE + row * COLS + col] = EMPTY
    tiles.update(dict(SNAKE))
    tiles[FIRST_FOOD] = FOOD
    return tiles


def seed_mocks(vram, disk=None) -> None:
    """Seed a MockVram (and a MockDisk) in-process (tests)."""
    for addr, value in board_tiles().items():
        vram.write(isa.BYTES[addr], isa.BYTES[value])
    for sector, value in disk_writes() if disk is not None else []:
        disk.write_sector(isa.BYTES[sector])
        disk.write_data(isa.BYTES[value])


def seed_live(gpu_url: str, disk_url: str | None = None, log=print) -> None:
    gpu = HttpComponent(gpu_url, "gpu", timeout_s=180.0)
    for op, args in board_commands():
        gpu.request("POST", "/gpu", {"op": op, "args": [isa.BYTES[a] for a in args],
                                     "sync_mode": "SYNC", "src": "SNAKE_SEED"})  # fmt: skip
        log(f"gpu  {op} {' '.join(isa.BYTES[a] for a in args)}")
    if gpu.request("GET", "/health").get("sync_mode") == "SYNC":  # double buffered: present it
        gpu.request("POST", "/gpu", {"op": "FLIP", "sync_mode": "SYNC", "src": "SNAKE_SEED"})
        log("gpu  FLIP")
    if disk_url:
        disk = HttpComponent(disk_url, "disk", timeout_s=120.0)
        sectors = disk.request("GET", "/health").get("sectors")
        writes = disk_writes(sectors if isinstance(sectors, int) else None)
        log(f"disk {sectors} sectors: {len(writes) - 1} more food after the first, then 0x00 (you've won)")
        for sector, value in writes:
            disk.request("POST", "/disk/sector", {"data": isa.BYTES[sector]})
            disk.request("POST", "/disk/data", {"data": isa.BYTES[value], "sync_mode": "SYNC"})
            log(f"disk sector {isa.BYTES[sector]} <- {isa.BYTES[value]}")


def start_heading(cu_url: str, input_url: str | None = None, log=print) -> None:
    """A 0x00 heading doesn't crash the game, it corrupts it (the tail overtakes the head), and
    a heading left over from the last game reverses into the neck, so start every game heading
    right: the CU's mock input, or the live joystick's /reset."""
    import httpx

    try:
        r = httpx.post(f"{cu_url}/mock/input", json={"data": isa.BYTES[RIGHT]}, timeout=5.0)
    except httpx.HTTPError:
        r = None
        log(f"cu   not reachable at {cu_url}")
    if r is not None and r.status_code == 200:
        log("cu   mock input heading <- 0x01 (right)")
        return
    try:
        r = httpx.post(f"{input_url}/reset", timeout=5.0) if input_url else None
    except httpx.HTTPError:
        r = None
    if r is not None and r.status_code == 200:
        log(f"in   joystick reset: heading {r.json().get('data')} (right), no queued turns")
    else:
        log("in   could not reset the joystick: make sure its heading is 0x01 (right) before RUN")


def main(argv: list[str] | None = None) -> int:
    from control_calendar.runtime import load_options

    o = load_options()
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--gpu", default=o.urls.get("vram", "http://127.0.0.1:8007"))
    ap.add_argument("--disk", default=o.urls.get("disk", "http://127.0.0.1:8004"))
    ap.add_argument("--no-disk", action="store_true", help="don't write the food list")
    ap.add_argument("--cu", default=f"http://127.0.0.1:{o.port}", help="to set the mock heading")
    ap.add_argument("--input", default=o.urls.get("input", "http://127.0.0.1:8005"),
                    help="the live joystick, reset to heading right")
    args = ap.parse_args(argv)
    seed_live(args.gpu, None if args.no_disk else args.disk)
    start_heading(args.cu, args.input)
    print("board ready: load snake, then run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
