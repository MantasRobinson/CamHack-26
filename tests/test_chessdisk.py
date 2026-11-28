import os
import random

import chess
import pytest

from chessdisk import codec
from chessdisk.drive import Drive, LichessStudyStore, MemoryStore
from chessdisk.lichess import FakeLichessClient, split_study_pgn
from chessdisk.sector import MAX_PAYLOAD, CorruptSector, Sector


@pytest.mark.parametrize("seed", range(20))
def test_codec_round_trip_random(seed):
    data = random.Random(seed).randbytes(random.Random(seed).randint(0, MAX_PAYLOAD + 5))
    moves = codec.encode(data)
    assert codec.decode(moves, len(data)) == data


def test_moves_are_legal_and_never_end_the_game():
    moves = codec.encode(bytes(range(53)))
    board = chess.Board()
    for m in moves:
        assert m in board.legal_moves
        board.push(m)
        assert not board.is_game_over(claim_draw=True)


def test_sector_round_trip_and_checksum():
    s = Sector(seq=513, payload=b"hello", next=7)
    assert Sector.from_moves(s.to_moves()) == s
    assert Sector.from_moves([]) == Sector()
    moves = Sector(seq=1, payload=b"x" * 20).to_moves()
    with pytest.raises((CorruptSector, ValueError)):
        Sector.from_moves(moves[:10])  # truncated game = half-written sector


def test_payload_limit():
    with pytest.raises(ValueError):
        Sector(payload=b"x" * (MAX_PAYLOAD + 1)).to_bytes()


def test_fake_lichess_drive_files_and_stale_reads():
    client = FakeLichessClient(stale_reads=2)
    store = LichessStudyStore.format(client, num_sectors=6)
    assert store.num_sectors == 6
    drive = Drive(store, backoff=0, log=lambda *_: None)
    drive.write(0, b"one")
    drive.write(0, b"two")
    assert drive.read(0).payload == b"two"
    assert drive.read(0).seq == 2
    data = os.urandom(MAX_PAYLOAD * 3 + 10)
    assert drive.put_file(data, start=1) == [1, 2, 3, 4]
    assert drive.get_file(1) == data
    assert drive.stale_reads > 0  # the lag was noticed, not silently returned
    # A fresh connection finds sectors by chapter name.
    again = LichessStudyStore(client, store.study_id)
    assert again.chapter_ids == store.chapter_ids
    assert [s.payload for s in again.read_all()][0] == b"two"


def test_memory_store():
    drive = Drive(MemoryStore(4), backoff=0)
    drive.write(3, b"abc")
    assert drive.read(3).payload == b"abc"


def test_parses_real_lichess_export_format():
    text = '''[Event "sector-00"]
[StudyName "chessdisk"]
[ChapterName "chessdisk - sector-00"]
[ChapterURL "https://lichess.org/study/keq5vaIF/oT4Ug6F7"]

1. e4 e5 *
'''
    (ch,) = split_study_pgn(text)
    assert ch.id == "oT4Ug6F7" and "sector-00" in ch.name
