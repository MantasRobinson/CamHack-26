"""Sector record format: what one chess game (study chapter) stores.

  byte 0-1  seq      write counter, used to detect stale reads
  byte 2    length   payload length (0..MAX_PAYLOAD)
  byte 3    next     next sector of a file, or 0xFF for "end of file"
  byte 4    check    (sum of all other bytes) mod 256
  byte 5..  payload

An empty chapter (no moves) reads as an empty sector with seq 0.
"""

from __future__ import annotations

from dataclasses import dataclass

import chess

from . import codec

HEADER = 5
MAX_PAYLOAD = 48          # ~90 plies per game; keeps chapters small
END = 0xFF


class CorruptSector(Exception):
    pass


@dataclass(frozen=True)
class Sector:
    seq: int = 0
    payload: bytes = b""
    next: int = END

    def to_bytes(self) -> bytes:
        if len(self.payload) > MAX_PAYLOAD:
            raise ValueError(f"payload too large ({len(self.payload)} > {MAX_PAYLOAD})")
        head = bytes([(self.seq >> 8) & 0xFF, self.seq & 0xFF, len(self.payload), self.next])
        check = (sum(head) + sum(self.payload)) & 0xFF
        return head + bytes([check]) + self.payload

    def to_moves(self) -> list[chess.Move]:
        return codec.encode(self.to_bytes())

    @classmethod
    def from_moves(cls, moves: list[chess.Move]) -> "Sector":
        if not moves:
            return cls()
        bits = codec.decode_bits(moves)
        raw = bytearray()

        def take(n: int) -> None:
            for _ in range(n):
                acc = 0
                for _ in range(8):
                    try:
                        acc = (acc << 1) | next(bits)
                    except StopIteration:
                        raise CorruptSector("game ended before the record did") from None
                raw.append(acc)

        take(HEADER)
        length = raw[2]
        if length > MAX_PAYLOAD:
            raise CorruptSector(f"bad length {length}")
        take(length)
        check = (sum(raw) - raw[4]) & 0xFF
        if check != raw[4]:
            raise CorruptSector("checksum mismatch")
        return cls(seq=(raw[0] << 8) | raw[1], payload=bytes(raw[HEADER:]), next=raw[3])
