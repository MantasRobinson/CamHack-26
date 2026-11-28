"""The drive: numbered sectors, each one a chess game.

Stores (where sectors physically live):
  MemoryStore        - a Python list (for the CPU emulator and tests)
  LichessStudyStore  - one private Lichess study, one chapter per sector

Drive wraps a store and adds the out-of-sync handling: every write bumps the
sector's sequence number, then re-reads until Lichess serves that number
back (read-after-write consistency). Stale reads are counted so the demo can
show them.
"""

from __future__ import annotations

import io
import re
import time

import chess.pgn

from . import codec
from .sector import END, MAX_PAYLOAD, CorruptSector, Sector

_SECTOR_NAME = re.compile(r"sector-(\d+)")


class MemoryStore:
    def __init__(self, num_sectors: int = 16):
        self.sectors = [Sector() for _ in range(num_sectors)]

    @property
    def num_sectors(self) -> int:
        return len(self.sectors)

    def read_sector(self, i: int) -> Sector:
        return self.sectors[i]

    def read_all(self) -> list[Sector]:
        return list(self.sectors)

    def write_sector(self, i: int, sector: Sector) -> None:
        # Round-trip through chess moves anyway, so the codec gets exercised.
        self.sectors[i] = Sector.from_moves(sector.to_moves())


def _moves_from_pgn(pgn: str) -> list[chess.Move]:
    game = chess.pgn.read_game(io.StringIO(pgn))
    return list(game.mainline_moves()) if game else []


class LichessStudyStore:
    def __init__(self, client, study_id: str):
        self.client = client
        self.study_id = study_id
        self.chapter_ids: dict[int, str] = {}
        self._scan()

    @classmethod
    def format(cls, client, num_sectors: int = 16, name: str = "chessdisk") -> "LichessStudyStore":
        """Create a new private study with num_sectors empty sector chapters."""
        if not 1 <= num_sectors <= 63:  # 64-chapter cap, minus the default chapter
            raise ValueError("num_sectors must be 1..63")
        study_id = client.create_study(name)
        default = [c.id for c in _chapters(client.export_study(study_id))]
        pgn = "\n\n".join(
            f'[Event "sector-{i:02d}"]\n[White "chessdisk"]\n[Black "sector-{i:02d}"]\n\n*'
            for i in range(num_sectors))
        created = client.import_pgn(study_id, pgn)
        for cid in default:  # drop the empty "Chapter 1" Lichess makes for us
            client.delete_chapter(study_id, cid)
        store = cls(client, study_id)
        if len(store.chapter_ids) != num_sectors:  # names not what we expected:
            store.chapter_ids = {i: c["id"] for i, c in enumerate(created)}  # use order
        return store

    def _scan(self) -> list:
        chapters = _chapters(self.client.export_study(self.study_id))
        found = {}
        for ch in chapters:
            m = _SECTOR_NAME.search(ch.name)
            if m:
                found[int(m.group(1))] = ch
        if found:
            self.chapter_ids = {i: ch.id for i, ch in found.items()}
        return [found.get(i) for i in range(len(self.chapter_ids))]

    @property
    def num_sectors(self) -> int:
        return len(self.chapter_ids)

    def read_sector(self, i: int) -> Sector:
        pgn = self.client.export_chapter(self.study_id, self.chapter_ids[i])
        return Sector.from_moves(_moves_from_pgn(pgn))

    def read_all(self) -> list[Sector]:
        """The whole drive in a single request."""
        return [Sector.from_moves(_moves_from_pgn(ch.pgn)) if ch else Sector()
                for ch in self._scan()]

    def write_sector(self, i: int, sector: Sector) -> None:
        movetext = codec.to_pgn_movetext(sector.to_moves())
        self.client.update_moves(self.study_id, self.chapter_ids[i], movetext)

    def url(self, i: int | None = None) -> str:
        base = f"https://lichess.org/study/{self.study_id}"
        return base if i is None else f"{base}/{self.chapter_ids[i]}"


def _chapters(text: str):
    from .lichess import split_study_pgn
    return split_study_pgn(text)


class Drive:
    def __init__(self, store, max_retries: int = 8, backoff: float = 0.5, log=print):
        self.store = store
        self.max_retries = max_retries
        self.backoff = backoff
        self.log = log
        self.seq: dict[int, int] = {}   # last sequence number we know per sector
        self.stale_reads = 0

    @property
    def num_sectors(self) -> int:
        return self.store.num_sectors

    def read(self, i: int) -> Sector:
        s = self.store.read_sector(i)
        self.seq[i] = max(self.seq.get(i, 0), s.seq)
        return s

    def write(self, i: int, payload: bytes, next: int = END, wait: bool = True) -> Sector:
        """Write sector i. wait=False skips the read-back; call await_consistent later."""
        if i not in self.seq:
            try:
                self.read(i)
            except CorruptSector:  # garbage in the sector: overwrite it anyway
                self.seq[i] = 0
        sector = Sector(seq=(self.seq[i] + 1) & 0xFFFF, payload=payload, next=next)
        self.store.write_sector(i, sector)
        self.seq[i] = sector.seq
        if wait:
            self.await_consistent(i, sector.seq)
        return sector

    def await_consistent(self, i: int, seq: int) -> None:
        """Re-read sector i until it shows sequence number seq (a memory barrier)."""
        delay = self.backoff
        for _ in range(self.max_retries):
            try:
                got = self.store.read_sector(i)
                if got.seq == seq:
                    return
                self.log(f"  [desync] sector {i}: wrote seq {seq}, read back seq {got.seq}; retrying")
            except CorruptSector as e:
                self.log(f"  [desync] sector {i}: half-written read ({e}); retrying")
            self.stale_reads += 1
            time.sleep(delay)
            delay = min(delay * 2, 8)
        raise TimeoutError(f"sector {i} never showed seq {seq}")

    # Files: a chain of sectors linked by their `next` field.
    def put_file(self, data: bytes, start: int) -> list[int]:
        chunks = [data[k:k + MAX_PAYLOAD] for k in range(0, len(data), MAX_PAYLOAD)] or [b""]
        used = list(range(start, start + len(chunks)))
        if used[-1] >= self.num_sectors:
            raise ValueError(f"file needs {len(chunks)} sectors from {start}; drive has {self.num_sectors}")
        # Write back to front, so the chain is never pointing at unwritten sectors.
        for idx in reversed(range(len(chunks))):
            nxt = used[idx + 1] if idx + 1 < len(used) else END
            self.write(used[idx], chunks[idx], next=nxt)
        return used

    def get_file(self, start: int) -> bytes:
        out, i, seen = bytearray(), start, set()
        while i != END:
            if i in seen:
                raise CorruptSector(f"loop in file chain at sector {i}")
            seen.add(i)
            s = self.read(i)
            out += s.payload
            i = s.next
        return bytes(out)
