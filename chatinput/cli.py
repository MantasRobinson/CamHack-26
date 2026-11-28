"""chatinput command line.

  python -m chatinput fake                 type chat yourself; see jobs compiled
  python -m chatinput twitch <channel>     listen to a Twitch channel's chat (no key needed)
  python -m chatinput youtube <video url>  listen to a real live chat (needs YOUTUBE_API_KEY)
        --poll                             use REST polling instead of gRPC streamList
        --budget 9000                      stop before spending this many quota units
        --style memory                     compile numbers into data memory (more Lichess reads)
  any mode: --memory lichess|chess-local   load each job into that memory and run it there

Every job is printed with its assembly and the answer a correct CPU should give
(from the reference emulator, as a check). The real control unit takes jobs from
ChatInput.next_job() instead.
"""

from __future__ import annotations

import argparse
import os
import sys
import time

from .core import ChatInput


def _run_on(mem, job) -> list[int]:
    """Stand-in for the control unit: load the job, run it with the reference emulator."""
    from cpu import run
    t = time.monotonic()
    mem.load(job.image)
    mem.await_consistent()
    out = run(mem).outputs
    print(f"  -> ran from {type(mem).__name__} in {time.monotonic() - t:.1f}s: output {out}")
    return out


def _consume(chat: ChatInput, mem=None) -> None:
    try:
        while True:
            job = chat.next_job(timeout=0.5)
            while (word := chat.next_control()):
                print(f"  control: {word}")
            while chat.input_device.available():
                print(f"  IN byte ready: {chat.input_device.read()}")
            if job:
                print(job.asm.rstrip())
                print(f"  -> expected CPU output: {job.expected()}")
                if mem is not None:
                    _run_on(mem, job)
                print()
            if chat._thread and not chat._thread.is_alive() and chat.jobs.empty():
                break
    except KeyboardInterrupt:
        pass
    print(f"stats: {chat.stats}")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="chatinput")
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fake", help="type chat messages on stdin")
    f.add_argument("--style", default="immediate", choices=["immediate", "memory"])
    t = sub.add_parser("twitch", help="read a Twitch channel's chat (anonymous, read-only)")
    t.add_argument("channel", help="channel name, e.g. camhack_oos (comma-separate for several)")
    t.add_argument("--style", default="immediate", choices=["immediate", "memory"])
    t.add_argument("--cooldown", type=float, default=5.0, help="seconds between jobs per viewer")
    t.add_argument("--anyone-controls", action="store_true", help="let any viewer !run/!pause")
    for sp in (f, t):
        sp.add_argument("--memory", choices=["lichess", "chess-local", "lichess-fake"],
                        help="also load + run each job in this memory")
    y = sub.add_parser("youtube", help="read a real YouTube live chat")
    y.add_argument("video", help="video URL or 11-character id of the live stream")
    y.add_argument("--poll", action="store_true", help="REST polling instead of gRPC")
    y.add_argument("--interval", type=float, default=10.0, help="seconds between polls")
    y.add_argument("--budget", type=int, default=9000, help="quota units to allow")
    y.add_argument("--style", default="immediate", choices=["immediate", "memory"])
    y.add_argument("--anyone-controls", action="store_true", help="let any viewer !run/!pause")
    args = p.parse_args(argv)

    if args.cmd == "fake":
        from .fake import StdinSource
        print("Type chat lines (e.g. 1+1, what's 7 + 2 - 4?, !in 42, sam: 3-1). Ctrl+Z/Ctrl+D to end.")
        chat = ChatInput(StdinSource(), style=args.style, cooldown=0)
    elif args.cmd == "twitch":
        from .twitch import TwitchSource
        print(f"Listening to twitch.tv/{args.channel} chat. Type 1+1 there. Ctrl+C to stop.")
        chat = ChatInput(TwitchSource(args.channel), style=args.style, cooldown=args.cooldown,
                         control_from="anyone" if args.anyone_controls else "owner")
    else:
        from .youtube import (PollingSource, QuotaTracker, StreamListSource,
                              get_live_chat_id)
        key = os.environ.get("YOUTUBE_API_KEY")
        if not key:
            sys.exit("Set YOUTUBE_API_KEY (Google Cloud console -> APIs & Services -> "
                     "Credentials, with YouTube Data API v3 enabled).")
        quota = QuotaTracker(args.budget)
        chat_id = get_live_chat_id(args.video, key, quota)
        print(f"live chat id: {chat_id}")
        source = (PollingSource(key, chat_id, quota, min_interval=args.interval) if args.poll
                  else StreamListSource(key, chat_id, quota))
        chat = ChatInput(source, style=args.style,
                         control_from="anyone" if args.anyone_controls else "owner")
    mem = None
    if getattr(args, "memory", None):
        from chessdisk import open_memory
        mem = open_memory(args.memory, sectors=4)
    chat.start()
    _consume(chat, mem)
