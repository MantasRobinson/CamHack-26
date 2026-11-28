"""wikiclock command line."""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from collections.abc import Iterator

from .clock import DEFAULT_USER_AGENT, WikiClock, iter_recent_changes
from .dispatcher import VALID_TRIGGERS, WebhookDispatcher
from .web import serve_ui


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def demo_events(base_ts: float = 1764330000.0) -> Iterator[tuple[dict, float]]:
    """Yield synthetic Wikipedia recentchange events with deterministic timestamps."""
    samples = [
        (0.0, {"type": "edit", "wiki": "enwiki", "namespace": 0, "bot": False, "title": "Cambridge", "user": "AdaL", "length": {"old": 4200, "new": 4384}, "meta": {"uri": "https://en.wikipedia.org/wiki/Cambridge"}}),
        (0.4, {"type": "edit", "wiki": "enwiki", "namespace": 0, "bot": False, "title": "Alan Turing", "user": "EditorB", "length": {"old": 9000, "new": 9050}}),
        (1.1, {"type": "edit", "wiki": "enwiki", "namespace": 0, "bot": False, "title": "Clock signal", "user": "GraceH", "length": {"old": 3100, "new": 3042}, "meta": {"uri": "https://en.wikipedia.org/wiki/Clock_signal"}}),
        (1.5, {"type": "edit", "wiki": "enwiki", "namespace": 0, "bot": True, "title": "Quartz", "user": "BotIgnored", "length": {"old": 1000, "new": 1250}}),
        (2.3, {"type": "edit", "wiki": "enwiki", "namespace": 0, "bot": False, "title": "Synchronization", "user": "EdsgerD", "length": {"old": 5500, "new": 5920}, "meta": {"uri": "https://en.wikipedia.org/wiki/Synchronization"}}),
        (3.6, {"type": "edit", "wiki": "enwiki", "namespace": 0, "bot": False, "title": "Oscillator", "user": "ClaudeS", "length": {"old": 6200, "new": 6085}, "meta": {"uri": "https://en.wikipedia.org/wiki/Oscillator"}}),
        (4.8, {"type": "edit", "wiki": "enwiki", "namespace": 0, "bot": False, "title": "Lichess", "user": "ChessFan", "length": {"old": 8400, "new": 8528}, "meta": {"uri": "https://en.wikipedia.org/wiki/Lichess"}}),
        (5.9, {"type": "edit", "wiki": "enwiki", "namespace": 0, "bot": False, "title": "Spotify", "user": "AudioDev", "length": {"old": 7300, "new": 7210}, "meta": {"uri": "https://en.wikipedia.org/wiki/Spotify"}}),
    ]
    for offset, event in samples:
        yield event, base_ts + offset


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wikiclock",
        description="Wikipedia edit-delta CPU clock (rising edge on +bytes, falling edge on -bytes).",
    )
    parser.add_argument("--divider", type=int, default=1, help="matching-polarity edits per clock edge (default: 1)")
    parser.add_argument("--wiki", default="enwiki", help="wiki db name (e.g. enwiki, or 'all'; default: enwiki)")
    parser.add_argument("--namespace", type=int, default=0, help="MediaWiki namespace (0=articles, -1=all; default: 0)")
    parser.add_argument("--include-bots", action="store_true", help="include bot edits")
    parser.add_argument("--min-delta", type=int, default=1, help="minimum absolute byte delta (default: 1)")
    parser.add_argument("--count", type=int, default=None, help="stop after emitting N clock edges")
    parser.add_argument("--since", default=None, help="ISO-8601 EventStreams replay start time")
    parser.add_argument("--json", action="store_true", help="emit one JSON object per line")
    parser.add_argument("--demo", action="store_true", help="run offline using synthetic Wikipedia edit events")
    parser.add_argument("--ui", action="store_true", help="launch the live presentation web visualization")
    parser.add_argument("--host", default="127.0.0.1", help="bind address for --ui (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="port for --ui (default: 8765)")
    parser.add_argument("--no-open", action="store_true", help="do not auto-open browser when running --ui")
    parser.add_argument("--webhook", default=None, help="POST clock edges as JSON to this webhook URL (e.g. n8n)")
    parser.add_argument(
        "--trigger",
        choices=VALID_TRIGGERS,
        default="rising",
        help="edges that fire the webhook (default: rising)",
    )
    parser.add_argument(
        "--webhook-timeout",
        type=float,
        default=30.0,
        help="HTTP timeout in seconds for webhook POSTs (default: 30)",
    )
    parser.add_argument("--paused", action="store_true", help="start --ui paused for manual stepping")
    parser.add_argument(
        "--user-agent",
        default=os.environ.get("WIKICLOCK_USER_AGENT", DEFAULT_USER_AGENT),
        help="User-Agent header sent to Wikimedia EventStreams",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    _configure_stdio()
    args = build_parser().parse_args(argv)
    if args.count is not None and args.count < 1:
        sys.exit("--count must be >= 1")

    try:
        clock = WikiClock(
            divider=args.divider,
            wiki=args.wiki,
            namespace=args.namespace,
            include_bots=args.include_bots,
            min_delta=args.min_delta,
        )
    except ValueError as exc:
        sys.exit(str(exc))

    if args.ui:
        try:
            serve_ui(
                clock=clock,
                host=args.host,
                port=args.port,
                demo=args.demo,
                user_agent=args.user_agent,
                since=args.since,
                open_browser=not args.no_open,
                webhook_url=args.webhook,
                trigger=args.trigger,
                webhook_timeout=args.webhook_timeout,
                start_paused=args.paused,
            )
        except ValueError as exc:
            sys.exit(str(exc))
        return

    dispatcher: WebhookDispatcher | None = None
    halted_event = threading.Event()
    if args.webhook is not None and args.webhook.strip():
        try:
            dispatcher = WebhookDispatcher(
                url=args.webhook,
                trigger=args.trigger,
                timeout=args.webhook_timeout,
                on_halt=halted_event.set,
            )
        except ValueError as exc:
            sys.exit(str(exc))

    source_desc = "offline demo" if args.demo else f"live ({args.wiki})"
    ns_desc = "all" if clock.namespace is None else str(clock.namespace)
    wh_desc = f" | webhook={dispatcher.url} ({dispatcher.trigger})" if dispatcher else ""
    print(
        f"wikiclock started [{source_desc}] | divider={clock.divider} | "
        f"ns={ns_desc} | bots={'on' if clock.include_bots else 'off'} | min_delta={clock.min_delta}B{wh_desc}",
        file=sys.stderr,
        flush=True,
    )

    last_freq_hz: float | None = None

    def on_error(exc: Exception, backoff: float) -> None:
        print(f"stream error ({exc}); reconnecting in {backoff:.1f}s...", file=sys.stderr, flush=True)

    events: Iterator[tuple[dict, float | None]]
    if args.demo:
        events = demo_events()
    else:
        events = ((ev, None) for ev in iter_recent_changes(user_agent=args.user_agent, since=args.since, on_error=on_error))

    interrupted = False
    try:
        for event, fake_now in events:
            if halted_event.is_set():
                print("wikiclock paused: control unit halted", file=sys.stderr, flush=True)
                break
            tick = clock.process(event, now=fake_now)
            if tick is None:
                continue
            last_freq_hz = tick.freq_hz
            tick_dict = tick.to_dict()
            if dispatcher is not None:
                res = dispatcher.submit(tick_dict)
                out = (
                    json.dumps({**tick_dict, **res}, ensure_ascii=False)
                    if args.json
                    else f"{tick.format_line()} | CU:{res['dispatch'].upper()}"
                )
            else:
                out = json.dumps(tick_dict, ensure_ascii=False) if args.json else tick.format_line()
            print(out, flush=True)
            if halted_event.is_set():
                print("wikiclock paused: control unit halted", file=sys.stderr, flush=True)
                break
            if args.count is not None and clock.ticks >= args.count:
                break
    except KeyboardInterrupt:
        interrupted = True
    finally:
        if dispatcher is not None:
            dispatcher.wait_idle(timeout=min(args.webhook_timeout, 5.0))
            wh_snap = dispatcher.snapshot()
            dispatcher.close()
            print(
                f"webhook summary | dispatched={wh_snap['dispatched']} | "
                f"clock_slips={wh_snap['clock_slips']} | errors={wh_snap['errors']}",
                file=sys.stderr,
                flush=True,
            )
        if interrupted:
            freq_str = f"{last_freq_hz:.3f} Hz" if last_freq_hz is not None else "n/a"
            print(
                f"wikiclock stopped | ticks={clock.ticks} | cycles={clock.cycle} | last_freq={freq_str}",
                file=sys.stderr,
                flush=True,
            )
