import pytest

from chessdisk import Memory, open_memory
from chessdisk.sector import MAX_PAYLOAD

BACKENDS = ["fake", "chess-local", "lichess-fake"]


@pytest.mark.parametrize("backend", BACKENDS)
@pytest.mark.parametrize("sync", [True, False])
def test_memory_contract(backend, sync):
    mem = open_memory(backend, sectors=3, sync=sync, log=lambda *_: None)
    assert isinstance(mem, Memory)
    assert mem.size == 3 * MAX_PAYLOAD
    assert mem.read(0) == 0
    # Two bytes in the same sector, plus the last address: no lost updates.
    mem.write(10, 5)
    mem.write(11, 1)
    mem.write(mem.size - 1, 255)
    assert (mem.read(10), mem.read(11), mem.read(mem.size - 1)) == (5, 1, 255)  # read-your-writes
    mem.await_consistent()
    assert (mem.read(10), mem.read(11), mem.read(mem.size - 1)) == (5, 1, 255)
    with pytest.raises(IndexError):
        mem.read(mem.size)
    with pytest.raises(ValueError):
        mem.write(0, 256)


@pytest.mark.parametrize("backend", ["chess-local", "lichess-fake"])
def test_bulk_load_across_sectors(backend):
    mem = open_memory(backend, sectors=3, log=lambda *_: None)
    data = bytes(range(100))
    mem.load(data, base=40)  # spans sectors 0, 1 and 2
    mem.await_consistent()
    assert bytes(mem.read(a) for a in range(40, 140)) == data
    assert mem.read(39) == 0


def test_async_writes_are_visible_after_barrier():
    mem = open_memory("lichess-fake", sectors=2, sync=False, log=lambda *_: None)
    mem.write(0, 42)
    mem.await_consistent()
    assert mem._buffer == {}
    assert mem.drive.read(0).payload[0] == 42  # really on "Lichess"
