"""chatinput command line.

  python -m chatinput fake                 type chat yourself; see jobs compiled
  python -m chatinput youtube <video url>  listen to a real live chat (needs YOUTUBE_API_KEY)
        --poll                             use REST polling instead of gRPC streamList
        --budget 9000                      stop before spending this many quota units
        --style memory                     compile numbers into data memory (more Lichess reads)

Every job is printed with its assembly and the answer a correct CPU should give
(from the reference emulator, as a check). The real control unit takes jobs from
ChatInput.next_job() instead.
"""

from __future__ import annotations

import argparse
import os
import sys

from .core import ChatInput


def _consume(chat: ChatInput) -> None:
    try:
        while True:
            job = chat.next_job(timeout=0.5)
            while (word := chat.next_control()):
                print(f"  control: {word}")
            while chat.input_device.available():
                print(f"  IN byte ready: {chat.input_device.read()}")
            if job:
                print(job.asm.rstrip())
                print(f"  -> expected CPU output: {job.expected()}\n")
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
    chat.start()
    _consume(chat)
