"""CLI for output_strava: render Cambridge GPX shapes, authenticate, or serve port 8006."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .auth import build_authorize_url, exchange_code
from .gpx import TimestampCursor, build_gpx
from .lut import resolve_byte_input
from .server import DEFAULT_PORT, serve
from .strava import StravaClient, StravaError, load_dotenv_file


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def cmd_render(args: argparse.Namespace) -> None:
    try:
        data_hex = resolve_byte_input(args.value)
    except ValueError as exc:
        sys.exit(str(exc))

    cursor = TimestampCursor(path=Path(args.cursor_file)) if args.cursor_file else TimestampCursor()
    start_dt = cursor.next_start_time()
    gpx_xml, meta = build_gpx(data_hex, start_time_utc=start_dt)

    if args.out:
        out_path = Path(args.out)
        out_path.write_text(gpx_xml, encoding="utf-8")
        print(f"wrote {out_path} ({len(gpx_xml)} bytes)", file=sys.stderr)

    result = dict(meta)
    if args.upload:
        client = StravaClient()
        ext_id = f"oos8_{data_hex}_{start_dt.strftime('%Y%m%dT%H%M%SZ')}"
        name = f"OoS-8 Output: {meta['decimal']} ({data_hex})"
        desc = (
            f"Out-of-Sync Computer (OoS-8) STRAVA_GPU output {meta['decimal']} "
            f"({data_hex}) over Central Cambridge."
        )
        try:
            upload_res = client.upload_gpx(
                gpx_xml,
                name=name,
                description=desc,
                external_id=ext_id,
                sync=not args.async_mode,
            )
            result.update(upload_res)
        except StravaError as exc:
            sys.exit(f"Strava upload failed: {exc}")
        finally:
            client.close()

    print(json.dumps(result, indent=2))


def cmd_serve(args: argparse.Namespace) -> None:
    if args.record and args.replay:
        sys.exit("Pass either --record or --replay, not both.")
    serve(
        host=args.host,
        port=args.port,
        dry_run=args.dry_run,
        record_path=Path(args.record) if args.record else None,
        replay_path=Path(args.replay) if args.replay else None,
        open_browser=args.open,
    )


def cmd_auth(args: argparse.Namespace) -> None:
    dotenv = load_dotenv_file()
    client_id = args.client_id or os.environ.get("STRAVA_CLIENT_ID") or dotenv.get("STRAVA_CLIENT_ID")
    if not client_id:
        sys.exit("Provide --client-id or set STRAVA_CLIENT_ID in .env")

    if not args.code:
        print("1. Open this URL in your browser and authorize activity:write:\n")
        print(build_authorize_url(client_id))
        print("\n2. Re-run with --code <AUTHORIZATION_CODE> and --client-secret <SECRET>.")
        return

    client_secret = (
        args.client_secret
        or os.environ.get("STRAVA_CLIENT_SECRET")
        or dotenv.get("STRAVA_CLIENT_SECRET")
    )
    if not client_secret:
        sys.exit("Provide --client-secret or set STRAVA_CLIENT_SECRET in .env")

    try:
        tokens = exchange_code(client_id, client_secret, args.code)
    except StravaError as exc:
        sys.exit(str(exc))

    print("Add these to your root .env file:\n")
    print(f"STRAVA_CLIENT_ID={client_id}")
    print(f"STRAVA_CLIENT_SECRET={client_secret}")
    print(f"STRAVA_REFRESH_TOKEN={tokens.get('refresh_token', '')}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="output_strava",
        description="Strava GPU output subsystem for OoS-8 (Cambridge GPX numerals).",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("render", help="generate (and optionally upload) a Cambridge GPX run for a byte")
    r.add_argument("value", help="8-bit value as hex ('0x7B') or decimal ('123')")
    r.add_argument("--out", help="write GPX XML to this file path")
    r.add_argument("--upload", action="store_true", help="upload the GPX file to Strava")
    r.add_argument("--async", dest="async_mode", action="store_true", help="do not poll for activity_id")
    r.add_argument("--cursor-file", help="optional JSON path to persist the UTC start-time slot")
    r.set_defaults(fn=cmd_render)

    s = sub.add_parser("serve", help="run the STRAVA_GPU HTTP service and local preview UI")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("OUTPUT_PORT", str(DEFAULT_PORT))),
    )
    s.add_argument("--dry-run", action="store_true", help="simulate Strava uploads offline")
    s.add_argument("--record", help="record render requests/responses to a JSONL tape")
    s.add_argument("--replay", help="replay responses from a JSONL tape offline")
    s.add_argument("--open", action="store_true", help="open /preview?data=0x7B in browser")
    s.set_defaults(fn=cmd_serve)

    a = sub.add_parser("auth", help="one-time Strava OAuth helper")
    a.add_argument("--client-id")
    a.add_argument("--client-secret")
    a.add_argument("--code", help="authorization code from localhost redirect")
    a.set_defaults(fn=cmd_auth)

    return parser


def main(argv: list[str] | None = None) -> None:
    _configure_stdio()
    args = build_parser().parse_args(argv)
    args.fn(args)
