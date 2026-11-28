"""Turn a chat message into a command for the computer.

Viewers type normal-looking things:
    "1+1"                    -> Expression: compiled into a program and run
    "what's 7 + 2 - 4?"      -> Expression (the maths is found inside the text)
    "!in 42"                 -> InputByte: feeds the running program's IN instruction
    "!run" / "!pause" / ...  -> Control (owner/moderators only, by default)
Anything else is ordinary chat and is ignored (parse returns None).

Nothing here computes the answer: an Expression is just the list of terms.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MAX_TERMS = 8          # keeps every job inside one 48-byte Lichess sector
CONTROL_WORDS = {"run", "step", "pause", "reset", "skip"}

_EXPR = re.compile(r"\d+(?:\s*[-+*/×x÷]\s*\d+)+")
_TOKEN = re.compile(r"\d+|[-+*/×x÷]")
_IN = re.compile(r"^!(?:in|guess)\s+(\S+)$")   # "!guess 42" is the game's alias for "!in 42"
_CONTROL = re.compile(r"^!(\w+)$")


@dataclass(frozen=True)
class Expression:
    terms: tuple[tuple[str, int], ...]   # (("+", 7), ("+", 2), ("-", 4)); first sign is always "+"

    def __str__(self) -> str:
        first, *rest = self.terms
        return str(first[1]) + "".join(f"{s}{n}" for s, n in rest)


@dataclass(frozen=True)
class PrintText:
    """!print TEXT: print ASCII text on Strava."""
    text: str


MAX_PRINT_CHARS = 25   # the print program is 18 bytes; text + newline + terminator fill the rest


@dataclass(frozen=True)
class StartGame:
    """!game: start guess-the-number."""


@dataclass(frozen=True)
class InputByte:
    value: int


@dataclass(frozen=True)
class Control:
    word: str


@dataclass(frozen=True)
class Rejected:
    reason: str


Command = Expression | InputByte | Control | StartGame | PrintText | Rejected


def _byte(tok: str) -> int | Rejected:
    if not tok.isdigit():
        return Rejected(f"{tok!r} is not a number")
    n = int(tok)
    if n > 255:
        return Rejected(f"{n} doesn't fit in a byte (0-255)")
    return n


def parse(text: str) -> Command | None:
    text = text.strip()
    low = text.lower()

    if m := _IN.match(low):
        value = _byte(m.group(1))
        return value if isinstance(value, Rejected) else InputByte(value)
    if low.startswith("!print"):
        payload = text[len("!print"):].strip()
        if not payload:
            return Rejected("usage: !print HELLO")
        bad = sorted({c for c in payload if not 32 <= ord(c) < 127})
        if bad:
            return Rejected(f"only plain ASCII can be printed (got {''.join(bad)!r})")
        if len(payload) > MAX_PRINT_CHARS:
            return Rejected(f"too long: at most {MAX_PRINT_CHARS} characters")
        return PrintText(payload)
    if low in ("!game", "!guessgame", "!newgame"):
        return StartGame()
    if m := _CONTROL.match(low):
        word = m.group(1)
        return Control(word) if word in CONTROL_WORDS else Rejected(f"unknown command !{word}")
    if low.startswith("!"):
        return Rejected("unknown command")

    m = _EXPR.search(low)
    if not m:
        return None  # just chat
    tokens = _TOKEN.findall(m.group(0))
    numbers, ops = tokens[0::2], tokens[1::2]
    bad = sorted({op for op in ops if op not in "+-"})
    if bad:
        return Rejected(f"only + and - are supported so far (got {' '.join(bad)})")
    if len(numbers) > MAX_TERMS:
        return Rejected(f"too long: at most {MAX_TERMS} numbers")
    terms = []
    for sign, tok in zip(["+"] + ops, numbers):
        n = _byte(tok)
        if isinstance(n, Rejected):
            return n
        terms.append((sign, n))
    return Expression(tuple(terms))
