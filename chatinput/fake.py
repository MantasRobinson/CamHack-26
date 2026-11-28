"""Fake chat sources, for development without spending YouTube quota."""

from __future__ import annotations

import itertools
import sys
import time

from .core import ChatMessage

_ids = itertools.count(1)


def message(text: str, author: str = "viewer", **kw) -> ChatMessage:
    return ChatMessage(id=f"fake-{next(_ids)}", author=author, text=text, **kw)


class ListSource:
    """Replay a script of (author, text) pairs, optionally with a delay between them."""

    def __init__(self, script, delay: float = 0.0):
        self.script = list(script)
        self.delay = delay

    def messages(self):
        for author, text in self.script:
            if self.delay:
                time.sleep(self.delay)
            yield message(text, author)


class StdinSource:
    """Type chat lines yourself. Prefix with 'name:' to pretend to be someone else;
    'owner:' messages count as the channel owner (for !run etc)."""

    def messages(self):
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            author, sep, text = line.partition(":")
            if not sep or " " in author:
                author, text = "you", line
            yield message(text.strip(), author, is_owner=(author in ("you", "owner")))
