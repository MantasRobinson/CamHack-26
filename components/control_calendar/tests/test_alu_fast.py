"""--alu-fast: ASYNC first; a reading flagged stale_suspected is redone in SYNC."""

import httpx

from control_calendar.adapters.alu import AluAdapter


def _alu(stale_first: bool):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = __import__("json").loads(request.content)
        calls.append(body["sync_mode"])
        stale = stale_first and body["sync_mode"] == "ASYNC"
        data = "0x99" if stale else "0x08"                 # stale = the previous route's number
        return httpx.Response(200, json={"data": data, "flags": {"Z": False, "N": False, "C": False},
                                         "alu": {"backend": "google", "stale_suspected": stale}})

    a = AluAdapter("http://alu.test", fast=True)
    a._client = httpx.Client(base_url="http://alu.test", transport=httpx.MockTransport(handler))
    return a, calls


def test_fresh_async_reading_is_used_as_is():
    a, calls = _alu(stale_first=False)
    r = a.op("ADD", "0x03", "0x05", "SYNC", 1)
    assert r.data == "0x08" and calls == ["ASYNC"] and "ASYNC" in r.backend and a.fast_hits == 1


def test_stale_async_reading_is_redone_in_sync():
    a, calls = _alu(stale_first=True)
    r = a.op("ADD", "0x03", "0x05", "SYNC", 1)
    assert r.data == "0x08" and calls == ["ASYNC", "SYNC"] and a.fast_redos == 1
    assert "redone SYNC" in r.backend


def test_without_fast_the_cycle_sync_mode_is_used():
    a, calls = _alu(stale_first=True)
    a.fast = False
    a.op("ADD", "0x03", "0x05", "SYNC", 1)
    assert calls == ["SYNC"]
