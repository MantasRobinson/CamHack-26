"""Thin Lichess Studies API client, plus an offline fake with the same methods.

Endpoints used (all need a personal token with study:read + study:write):
  POST   /api/study                              create a study
  POST   /api/study/{id}/import-pgn              add chapters (max 64 per study)
  GET    /api/study/{id}.pgn                     export every chapter
  GET    /api/study/{id}/{chapter}.pgn           export one chapter
  POST   /api/study/{id}/{chapter}/moves         replace a chapter's moves
  DELETE /api/study/{id}/{chapter}               delete a chapter

Lichess asks for one request at a time and a wait of about a minute after an
HTTP 429, and wants a User-Agent naming the app. This client does all three.
"""

from __future__ import annotations

import io
import re
import threading
import time
from dataclasses import dataclass, field

import chess.pgn
import requests

try:  # trust the OS certificate store (fixes CERTIFICATE_VERIFY_FAILED on some networks)
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

BASE = "https://lichess.org"
USER_AGENT = "chessdisk/0.1 (CamHack 2026 project)"
_CHAPTER_URL = re.compile(r"/study/(\w{8})/(\w{8})")


@dataclass
class Chapter:
    id: str
    name: str
    pgn: str  # full PGN text of this chapter


def split_study_pgn(text: str) -> list[Chapter]:
    """Parse a whole-study export into chapters (id from the ChapterURL tag)."""
    chapters = []
    stream = io.StringIO(text)
    while (game := chess.pgn.read_game(stream)) is not None:
        url = game.headers.get("ChapterURL", "")
        m = _CHAPTER_URL.search(url)
        if not m:
            continue
        exporter = chess.pgn.StringExporter(headers=True, comments=False, variations=False)
        chapters.append(Chapter(id=m.group(2), name=game.headers.get("ChapterName", ""),
                                pgn=game.accept(exporter)))
    return chapters


class LichessClient:
    def __init__(self, token: str, min_interval: float = 1.0, base: str = BASE):
        self.base = base
        self.min_interval = min_interval
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {token}",
                                     "User-Agent": USER_AGENT})
        self._lock = threading.Lock()
        self._last = 0.0
        self.requests_made = 0

    def _request(self, method: str, path: str, **kw) -> requests.Response:
        # One request at a time, spaced out; back off for 60s on 429.
        with self._lock:
            for attempt in range(5):
                wait = self._last + self.min_interval - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                resp = self.session.request(method, self.base + path, timeout=30, **kw)
                self._last = time.monotonic()
                self.requests_made += 1
                if resp.status_code != 429:
                    if resp.status_code >= 400:
                        raise RuntimeError(f"{method} {path} -> {resp.status_code}: {resp.text[:300]}")
                    return resp
                print("[lichess] 429 rate limited, waiting 60s")
                time.sleep(60)
            raise RuntimeError(f"{method} {path}: still rate limited after retries")

    def create_study(self, name: str) -> str:
        data = {"name": name, "visibility": "private", "computer": "owner",
                "explorer": "owner", "cloneable": "owner", "shareable": "owner",
                "chat": "owner", "sticky": "false"}
        return self._request("POST", "/api/study", data=data).json()["id"]

    def import_pgn(self, study_id: str, pgn: str) -> list[dict]:
        resp = self._request("POST", f"/api/study/{study_id}/import-pgn", data={"pgn": pgn})
        body = resp.json()
        if body.get("error"):
            raise RuntimeError(f"import-pgn: {body['error']}")
        return body["chapters"]

    _EXPORT = {"clocks": "false", "comments": "false", "variations": "false"}

    def export_study(self, study_id: str) -> str:
        return self._request("GET", f"/api/study/{study_id}.pgn", params=self._EXPORT).text

    def export_chapter(self, study_id: str, chapter_id: str) -> str:
        return self._request("GET", f"/api/study/{study_id}/{chapter_id}.pgn",
                             params=self._EXPORT).text

    def update_moves(self, study_id: str, chapter_id: str, pgn: str) -> None:
        self._request("POST", f"/api/study/{study_id}/{chapter_id}/moves", data={"pgn": pgn})

    def delete_chapter(self, study_id: str, chapter_id: str) -> None:
        self._request("DELETE", f"/api/study/{study_id}/{chapter_id}")


@dataclass
class FakeLichessClient:
    """In-memory stand-in for LichessClient, for tests and offline demos.

    stale_reads=N makes each chapter keep serving its *previous* moves for N
    reads after an update, like a lagging cache. That's the out-of-sync case
    the drive has to cope with.
    """
    stale_reads: int = 0
    studies: dict = field(default_factory=dict)  # id -> list[[chapter_id, name, movetext]]
    _pending: dict = field(default_factory=dict)  # (study, chapter) -> [old_movetext, reads_left]
    _n: int = 0
    requests_made: int = 0

    def _id(self) -> str:
        self._n += 1
        return f"{self._n:08d}"

    def create_study(self, name: str) -> str:
        self.requests_made += 1
        sid = self._id()
        self.studies[sid] = [[self._id(), "Chapter 1", "*"]]
        return sid

    def import_pgn(self, study_id: str, pgn: str) -> list[dict]:
        self.requests_made += 1
        out = []
        stream = io.StringIO(pgn)
        while (game := chess.pgn.read_game(stream)) is not None:
            if len(self.studies[study_id]) >= 64:
                raise RuntimeError("a study can contain at most 64 chapters")
            name = f"{game.headers.get('White', '?')} - {game.headers.get('Black', '?')}"
            movetext = game.accept(chess.pgn.StringExporter(headers=False))
            cid = self._id()
            self.studies[study_id].append([cid, name, movetext])
            out.append({"id": cid, "name": name})
        return out

    def _movetext(self, study_id: str, ch: list) -> str:
        key = (study_id, ch[0])
        if key in self._pending:
            old, left = self._pending[key]
            if left > 0:
                self._pending[key][1] -= 1
                return old
            del self._pending[key]
        return ch[2]

    def _render(self, study_id: str, ch: list) -> str:
        return (f'[Event "{ch[1]}"]\n[ChapterName "{ch[1]}"]\n'
                f'[ChapterURL "https://lichess.org/study/{study_id}/{ch[0]}"]\n\n'
                f'{self._movetext(study_id, ch)}\n\n\n')

    def export_study(self, study_id: str) -> str:
        self.requests_made += 1
        return "".join(self._render(study_id, ch) for ch in self.studies[study_id])

    def export_chapter(self, study_id: str, chapter_id: str) -> str:
        self.requests_made += 1
        ch = next(c for c in self.studies[study_id] if c[0] == chapter_id)
        return self._render(study_id, ch)

    def update_moves(self, study_id: str, chapter_id: str, pgn: str) -> None:
        self.requests_made += 1
        game = chess.pgn.read_game(io.StringIO(pgn))
        ch = next(c for c in self.studies[study_id] if c[0] == chapter_id)
        if self.stale_reads:
            self._pending[(study_id, chapter_id)] = [ch[2], self.stale_reads]
        ch[2] = game.accept(chess.pgn.StringExporter(headers=False))

    def delete_chapter(self, study_id: str, chapter_id: str) -> None:
        self.requests_made += 1
        self.studies[study_id] = [c for c in self.studies[study_id] if c[0] != chapter_id]
