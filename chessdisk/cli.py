"""chessdisk command line.

  python -m chessdisk encode "hi"              show the chess game that stores "hi" (offline)
  python -m chessdisk demo                     full offline demo against a fake, lagging Lichess
  python -m chessdisk format --sectors 16      create a real drive (a private Lichess study)
  python -m chessdisk write 3 "hello"          write text to sector 3
  python -m chessdisk read 3                   read sector 3
  python -m chessdisk dump                     read every sector in one request
  python -m chessdisk put notes.txt --start 4  store a file across sectors 4, 5, ...
  python -m chessdisk get --start 4            read that file back

Real-drive commands need LICHESS_TOKEN (a personal token with study:read and
study:write). The study id is kept in .chessdisk.json.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import codec
from .drive import Drive, LichessStudyStore
from .lichess import FakeLichessClient, LichessClient
from .sector import MAX_PAYLOAD, Sector

STATE = Path(".chessdisk.json")


def _client():
    token = os.environ.get("LICHESS_TOKEN")
    if not token:
        sys.exit("Set LICHESS_TOKEN (create one at https://lichess.org/account/oauth/token "
                 "with study:read and study:write).")
    return LichessClient(token)


def _drive() -> Drive:
    if not STATE.exists():
        sys.exit("No drive yet: run `python -m chessdisk format` first.")
    study_id = json.loads(STATE.read_text())["study_id"]
    return Drive(LichessStudyStore(_client(), study_id))


def _show(i: int, s: Sector) -> str:
    nxt = "end" if s.next == 0xFF else s.next
    return f"sector {i:2d}  seq {s.seq:<4d} next {str(nxt):<3s}  {s.payload!r}"


def cmd_encode(args) -> None:
    data = args.text.encode()
    sector = Sector(seq=1, payload=data)
    moves = sector.to_moves()
    print(f"{len(data)} bytes (+5 header) -> {len(moves)} plies:\n")
    print(codec.to_pgn_movetext(moves))
    back = Sector.from_moves(moves)
    print(f"\ndecoded: {back.payload!r}")


def cmd_demo(args) -> None:
    client = FakeLichessClient(stale_reads=args.stale)
    store = LichessStudyStore.format(client, num_sectors=8)
    drive = Drive(store, backoff=0.01)
    print(f"Fake Lichess, each chapter serves stale moves for {args.stale} read(s) after a write.\n")

    print("write sector 0 = b'hello, chess'")
    drive.write(0, b"hello, chess")
    print("write sector 0 = b'overwritten'")
    drive.write(0, b"overwritten")
    text = ("Out of Sync: this sentence is stored as chess moves, split across "
            "several games that link to each other like a FAT file system.").encode()
    print(f"put a {len(text)}-byte file at sector 2")
    used = drive.put_file(text, start=2)
    print(f"  used sectors {used}\n")

    for i, s in enumerate(store.read_all()):
        print(_show(i, s))
    assert drive.get_file(2) == text
    print(f"\nfile read back intact; {drive.stale_reads} stale read(s) caught and retried; "
          f"{client.requests_made} API requests")
    print("\nsector 0 as it would appear in the Lichess study:")
    print(codec.to_pgn_movetext(store.read_sector(0).to_moves()))


def cmd_format(args) -> None:
    if STATE.exists() and not args.force:
        sys.exit(f"{STATE} already exists (drive {json.loads(STATE.read_text())['study_id']}); "
                 "pass --force to make a new one.")
    store = LichessStudyStore.format(_client(), num_sectors=args.sectors, name=args.name)
    STATE.write_text(json.dumps({"study_id": store.study_id}))
    print(f"Formatted {store.num_sectors} sectors: {store.url()}")


def cmd_write(args) -> None:
    data = args.text.encode()
    if len(data) > MAX_PAYLOAD:
        sys.exit(f"max {MAX_PAYLOAD} bytes per sector; use `put` for longer data")
    drive = _drive()
    s = drive.write(args.sector, data)
    print(_show(args.sector, s))
    print(f"stale reads: {drive.stale_reads}   view: {drive.store.url(args.sector)}")


def cmd_read(args) -> None:
    print(_show(args.sector, _drive().read(args.sector)))


def cmd_dump(args) -> None:
    drive = _drive()
    for i, s in enumerate(drive.store.read_all()):
        print(_show(i, s))


def cmd_put(args) -> None:
    drive = _drive()
    used = drive.put_file(Path(args.file).read_bytes(), args.start)
    print(f"stored in sectors {used}; stale reads: {drive.stale_reads}")


def cmd_get(args) -> None:
    data = _drive().get_file(args.start)
    if args.output:
        Path(args.output).write_bytes(data)
        print(f"wrote {len(data)} bytes to {args.output}")
    else:
        sys.stdout.write(data.decode(errors="replace") + "\n")


def cmd_serve(args) -> None:
    import uvicorn

    from .server import build_service, create_app

    service = build_service(
        fake=args.fake,
        sectors=args.sectors,
        stale_reads=args.stale,
        state_file=Path(args.state_file),
    )
    print(
        f"[chessdisk] LICHESS_HDD on http://{args.host}:{args.port} "
        f"mode={service.mode} sectors={service.drive.num_sectors}",
        file=sys.stderr,
        flush=True,
    )
    uvicorn.run(create_app(service), host=args.host, port=args.port, log_level="warning")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="chessdisk", description="A hard drive made of Lichess games.")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("encode", help="show the game that stores some text (offline)")
    s.add_argument("text"); s.set_defaults(fn=cmd_encode)
    s = sub.add_parser("demo", help="offline demo against a fake, lagging Lichess")
    s.add_argument("--stale", type=int, default=2); s.set_defaults(fn=cmd_demo)
    s = sub.add_parser("format", help="create a drive as a private Lichess study")
    s.add_argument("--sectors", type=int, default=16)
    s.add_argument("--name", default="chessdisk")
    s.add_argument("--force", action="store_true"); s.set_defaults(fn=cmd_format)
    s = sub.add_parser("write"); s.add_argument("sector", type=int); s.add_argument("text")
    s.set_defaults(fn=cmd_write)
    s = sub.add_parser("read"); s.add_argument("sector", type=int); s.set_defaults(fn=cmd_read)
    s = sub.add_parser("dump"); s.set_defaults(fn=cmd_dump)
    s = sub.add_parser("put"); s.add_argument("file"); s.add_argument("--start", type=int, default=0)
    s.set_defaults(fn=cmd_put)
    s = sub.add_parser("get"); s.add_argument("--start", type=int, default=0)
    s.add_argument("-o", "--output"); s.set_defaults(fn=cmd_get)
    s = sub.add_parser("serve", help="run the LICHESS_HDD HTTP service on port 8004")
    s.add_argument("--fake", action="store_true", help="use in-memory FakeLichessClient")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=int(os.environ.get("DISK_PORT", "8004")))
    s.add_argument("--sectors", type=int, default=16)
    s.add_argument("--stale", type=int, default=0, help="simulated stale reads in --fake mode")
    s.add_argument("--state-file", default=str(STATE))
    s.set_defaults(fn=cmd_serve)

    args = p.parse_args(argv)
    args.fn(args)
