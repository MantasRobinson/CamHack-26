"""Assembled programs: programs/<name>.json, written offline by tools/assemble.py."""

from __future__ import annotations

import json
from pathlib import Path

from . import isa
from .errors import CuError

PROGRAMS_DIR = Path(__file__).resolve().parents[2] / "programs"


def list_programs(directory: Path = PROGRAMS_DIR) -> list[str]:
    return sorted(p.stem for p in directory.glob("*.json"))


def load_words(name: str, directory: Path = PROGRAMS_DIR) -> list[list[str]]:
    if name not in list_programs(directory):
        raise CuError("NO_PROGRAM", f"unknown program {name!r}")
    doc = json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))
    words = []
    for word in doc["words"]:
        canon = [isa.canonical(b) for b in word]
        if len(canon) != 2 or None in canon:
            raise CuError("NO_PROGRAM", f"{name}: bad word {word!r}")
        words.append(canon)
    return words
