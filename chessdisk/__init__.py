"""chessdisk: a hard drive made of Lichess chess games.

For the CPU, use the Memory interface:

    from chessdisk import open_memory
    mem = open_memory("lichess")      # or "fake", "chess-local", "lichess-fake"
    mem.write(10, 5); mem.read(10); mem.await_consistent()
"""

from .drive import Drive, LichessStudyStore, MemoryStore
from .memory import ChessMemory, FakeMemory, Memory, open_memory
from .sector import MAX_PAYLOAD, CorruptSector, Sector

__all__ = ["ChessMemory", "CorruptSector", "Drive", "FakeMemory", "LichessStudyStore",
           "MAX_PAYLOAD", "Memory", "MemoryStore", "Sector", "open_memory"]
