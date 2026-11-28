"""Fake-backend tests: tables, every ADD/SUB pair, ambiguity, desync, ASYNC staleness, route checks."""

import asyncio
import dataclasses
import json
import random

import pytest

from alu_maps import COMPONENT_DIR
from alu_maps.browser import agrees, page_coords, parse_distance_text, parse_payload, via_roads
from alu_maps.decode import decode, tables
from alu_maps.engine import FakeBackend, MapsALU, NumberLine
from alu_maps.models import AluError, AluRequest

NL = NumberLine(json.loads((COMPONENT_DIR / "number_line.json").read_text(encoding="utf-8")))
CAL = {"fake": True}


def hx(v: int) -> str:
    return f"0x{v:02X}"


def req(op: str, a: int, b: int, sync: str = "SYNC") -> AluRequest:
    return AluRequest(cycle_id=1, src="TEST", op=op, data=hx(a), data_b=hx(b), sync_mode=sync)


def alu(seed: int = 1, noise: float = 0.2) -> tuple[MapsALU, FakeBackend]:
    fake = FakeBackend(NL, noise_units=noise, delay_s=(0.0, 0.0), seed=seed)
    return MapsALU(fake, NL, CAL), fake


def run(coro):
    return asyncio.run(coro)


def expected(op: str, a: int, b: int) -> tuple[int, bool, bool, bool]:
    if op == "ADD":
        return (a + b) % 256, (a + b) % 256 == 0, False, a + b > 255
    return (a - b) % 256, a == b, a < b, False


# ---------------------------------------------------------------- tables


def test_tables_shape():
    t = tables()
    assert len(t["ADD"]) == 511
    assert len(t["SUB"]) == 511
    assert t["ADD"][256] == {"data": "0x00", "Z": True, "N": False, "C": True}
    assert t["SUB"]["2:east"] == {"data": "0xFE", "Z": False, "N": True, "C": False}
    assert t["SUB"]["0:zero"]["Z"] is True


@pytest.mark.parametrize("op", ["ADD", "SUB"])
def test_every_pair_decodes_with_noise(op):
    fake = FakeBackend(NL, noise_units=0.2, delay_s=(0.0, 0.0), seed=7)
    for a in range(256):
        for b in range(256):
            o = NL.point("W" if op == "ADD" else "S", a)
            d = NL.point("E" if op == "ADD" else "S", b)
            row, _, _ = decode(op, fake._true(o, d), NL.unit_m)
            data, z, n, c = expected(op, a, b)
            assert (row["data"], row["Z"], row["N"], row["C"]) == (hx(data), z, n, c), (a, b)


def test_cmp_flags_match_sub():
    a_lu, _ = alu()
    for a, b in [(3, 5), (7, 7), (9, 2)]:
        s = run(a_lu.compute(req("SUB", a, b)))
        c = run(a_lu.compute(req("CMP", a, b)))
        assert s.flags == c.flags


def test_smoke_cases_through_engine():
    a_lu, _ = alu()
    cases = [
        ("ADD", 0x03, 0x05, "0x08", {}),
        ("ADD", 0xFF, 0x01, "0x00", {"C": True, "Z": True}),
        ("ADD", 0x90, 0x59, "0xE9", {}),
        ("ADD", 0x2A, 0x01, "0x2B", {}),
        ("SUB", 0x05, 0x03, "0x02", {"N": False}),
        ("CMP", 0x03, 0x05, None, {"N": True}),
        ("CMP", 0x07, 0x07, None, {"Z": True}),
    ]
    for op, a, b, data, flags in cases:
        r = run(a_lu.compute(req(op, a, b)))
        assert r.error is None and r.replay is True
        if data:
            assert r.data == data
        for k, v in flags.items():
            assert getattr(r.flags, k) is v
        assert r.alu.backend == "fake" and r.alu.distance_m_b is not None


def test_random_pairs_through_engine():
    a_lu, _ = alu(seed=3)
    rng = random.Random(11)
    for _ in range(200):
        op, a, b = rng.choice(["ADD", "SUB", "CMP"]), rng.randrange(256), rng.randrange(256)
        r = run(a_lu.compute(req(op, a, b)))
        data, z, n, c = expected(op, a, b)
        assert r.data == hx(data) and (r.flags.Z, r.flags.N, r.flags.C) == (z, n, c)


# ---------------------------------------------------------------- failure handling


def shift(units: float, window: int | None = None, times: int | None = None):
    """Fault: add `units` to the distance on one window (or both), optionally only `times` times."""
    left = [times]

    def fault(w, r):
        if window is not None and w != window:
            return None
        if left[0] is not None:
            if left[0] == 0:
                return None
            left[0] -= 1
        return dataclasses.replace(r, distance_m=r.distance_m + units * NL.unit_m)

    return fault


def test_ambiguous_retries_once_then_succeeds():
    a_lu, fake = alu(noise=0.0)
    fake.faults.append(shift(0.45, times=2))  # both windows misread on the first attempt
    r = run(a_lu.compute(req("ADD", 3, 5)))
    assert r.data == "0x08"


def test_ambiguous_twice_raises():
    a_lu, fake = alu(noise=0.0)
    fake.faults.append(shift(0.45))
    with pytest.raises(AluError) as e:
        run(a_lu.compute(req("ADD", 3, 5)))
    assert e.value.code == "AMBIGUOUS" and e.value.status == 500


def test_desync_reloads_then_agrees():
    a_lu, fake = alu(noise=0.0)
    fake.faults.append(shift(1.0, window=1, times=1))
    r = run(a_lu.compute(req("ADD", 3, 5)))
    assert r.data == "0x08" and r.alu.desync_retries == 1


def test_desync_persistent_raises():
    a_lu, fake = alu(noise=0.0)
    fake.faults.append(shift(1.0, window=1))
    with pytest.raises(AluError) as e:
        run(a_lu.compute(req("ADD", 3, 5)))
    assert e.value.code == "DESYNC"
    assert fake.calls == 6  # first load + 2 reloads, two windows each


def test_async_uses_one_window_and_flags_stale():
    a_lu, fake = alu(noise=0.0)
    fake.faults.append(lambda w, r: dataclasses.replace(r, stale_suspected=True))
    r = run(a_lu.compute(req("ADD", 3, 5, sync="ASYNC")))
    assert fake.calls == 1
    assert r.alu.stale_suspected is True
    assert r.alu.distance_m_b is None and r.timestamps_ms.skew_ms == 0


def test_old_eyre_route_rejected():
    a_lu, fake = alu(noise=0.0)
    fake.faults.append(
        lambda w, r: dataclasses.replace(r, roads=["National Highway 1", "Old Eyre Highway"])
    )
    with pytest.raises(AluError) as e:
        run(a_lu.compute(req("ADD", 3, 5)))
    assert e.value.code == "ROUTE_REJECTED"


def test_other_road_rejected():
    a_lu, fake = alu(noise=0.0)
    fake.faults.append(lambda w, r: dataclasses.replace(r, roads=["Forrest-Mundrabilla Rd"]))
    with pytest.raises(AluError) as e:
        run(a_lu.compute(req("SUB", 9, 3)))
    assert e.value.code == "ROUTE_REJECTED"


def test_sub_without_heading_is_ambiguous():
    a_lu, fake = alu(noise=0.0)
    fake.faults.append(lambda w, r: dataclasses.replace(r, heading_text="Head toward Somewhere"))
    with pytest.raises(AluError) as e:
        run(a_lu.compute(req("SUB", 9, 3)))
    assert e.value.code == "AMBIGUOUS"


def test_not_calibrated_and_busy():
    fake = FakeBackend(NL, delay_s=(0.2, 0.2), seed=1)
    with pytest.raises(AluError) as e:
        run(MapsALU(fake, NL, None).compute(req("ADD", 1, 1)))
    assert e.value.code == "NOT_CALIBRATED"

    a_lu = MapsALU(fake, NL, CAL)

    async def two():
        return await asyncio.gather(
            a_lu.compute(req("ADD", 1, 1)), a_lu.compute(req("ADD", 1, 1)), return_exceptions=True
        )

    results = run(two())
    assert sum(isinstance(x, AluError) and x.code == "BUSY" for x in results) == 1


def test_bad_hex():
    a_lu, _ = alu()
    bad = AluRequest.model_construct(
        cycle_id=1, src="T", op="ADD", data="0xZZ", data_b="0x01", sync_mode="SYNC", addr="0x00"
    )
    with pytest.raises(AluError) as e:
        run(a_lu.compute(bad))
    assert e.value.code == "BAD_INPUT"


# ---------------------------------------------------------------- parsers (shapes seen in the spike)

PAYLOAD = (
    ')]}\'\n[[[[0,"National Highway 1",[7985,"8.0 km",0],[300,"6 min"]],'
    '[[2,["Head "]],[2,["northeast",1]],[2,[" on "]],[2,["National Highway 1",1]]],'
    '[[2,["Continue onto "]],[2,["National Highway A1",1]]],'
    '[[2,["Fastest route, the usual traffic"]]],'
    '[[1,"Your destination is in a different time zone.",null]]]]]'
)


def test_parse_payload():
    p = parse_payload(PAYLOAD)
    assert p["distance_m"] == 7985 and p["distance_text"] == "8.0 km"
    assert p["heading_text"] == "Head northeast on National Highway 1"
    assert p["roads"] == ["National Highway 1", "National Highway A1"]
    assert p["tz_warning"] is True and p["old_eyre"] is False


def test_toward_target_is_not_a_road():
    body = '[[123,"0.1 km",0]],[[2,["Head toward "]],[2,["Forrest-Mundrabilla Rd",1]]]'
    p = parse_payload(body)
    assert p["roads"] == [] and p["heading_text"] == "Head toward Forrest-Mundrabilla Rd"


def test_unreadable_payload():
    with pytest.raises(AluError) as e:
        parse_payload("\x01binary")
    assert e.value.code == "MAPS_PAYLOAD_UNREADABLE"


def test_distance_text_and_agreement():
    assert parse_distance_text("Driving 6 min 8.0 km via X")[:2] == ("8.0 km", 8000.0)
    assert parse_distance_text("1.1 miles")[1] == pytest.approx(1770.28, abs=0.01)
    assert parse_distance_text("6 min") is None
    assert agrees(196762, "197 km") and not agrees(196400, "197 km")
    assert agrees(7985, "8.0 km") and not agrees(7900, "8.0 km")
    assert agrees(481, "500 m")


def test_page_coords_and_via():
    url = (
        "https://www.google.com/maps/dir/-31.63475,129.029031/-31.637252,129.049907/@-31.6,129,14z"
    )
    assert page_coords(url) == [(-31.63475, 129.029031), (-31.637252, 129.049907)]
    link = "Driving 4 hr 399 km via National Highway 1 and National Highway A1 Fastest route"
    assert via_roads(link) == ["National Highway 1", "National Highway A1"]


DETOUR = (
    '[[29342,"29.3 km",0]],[[2,["Head "]],[2,["west",1]],[2,[" on "]],[2,["National Highway A1",1]]],'
    '[[2,["Continue onto "]],[2,["National Highway 1",1]]],'
    '[[2,["Turn "]],[14,["left",1]],[2,[" toward "]],[2,["Eucla Telegraph Sta Rd",1]]],'
    '[[2,["Sharp right onto "]],[2,["Eucla Telegraph Sta Rd",1]]]'
)


def reading_from(body: str, link_roads: list[str] | None = None):
    from alu_maps.models import Reading

    p = parse_payload(body)
    roads = list(dict.fromkeys([*p["roads"], *(link_roads or [])]))
    return Reading("u", p["distance_m"], p["distance_text"], p["heading_text"], roads,
                   p["tz_warning"], False, 0, raw={"maneuvers": p["maneuvers"]})  # fmt: skip


def test_detour_with_turns_is_rejected():
    r = reading_from(DETOUR)
    assert "left" not in r.roads and "Eucla Telegraph Sta Rd" in r.roads
    with pytest.raises(AluError) as e:
        decode("SUB", r, NL.unit_m)
    assert e.value.code == "ROUTE_REJECTED"


def test_detour_rejected_even_on_allowed_roads():
    body = DETOUR.replace("Eucla Telegraph Sta Rd", "National Highway 1")
    with pytest.raises(AluError) as e:
        decode("SUB", reading_from(body), NL.unit_m)
    assert e.value.code == "ROUTE_REJECTED"


def test_toward_old_eyre_landmark_is_allowed_for_add():
    body = '[[3997,"4.0 km",0]],[[2,["Head toward "]],[2,["Old Eyre Hwy",1]]]'
    row, units, _ = decode("ADD", reading_from(body, ["National Highway A1"]), NL.unit_m)
    assert units == 4 and row["data"] == "0x04"


def toward_from(indices: set[int]):
    """Fault: SUB origins S[k] for k in indices give 'Head toward X' (no compass), as on Google."""
    toward = {NL.point("S", k) for k in indices}

    def fault(w, r):
        o = next(
            (p for p in toward if r.url.split("origin=")[1].startswith(f"{p[0]},{p[1]}&")), None
        )
        return dataclasses.replace(r, heading_text="Head toward Koonalda Rd") if o else None

    return fault


def test_sub_sign_from_reverse_route():
    a_lu, fake = alu(noise=0.0)
    fake.faults.append(toward_from({86}))
    for a, b, data, n in [(86, 3, "0x53", False), (86, 200, "0x8E", True)]:
        r = run(a_lu.compute(req("SUB", a, b)))
        assert (r.data, r.flags.N) == (data, n)
        assert "reverse" in r.alu.heading_text


def test_sub_both_in_toward_stretch_is_ambiguous():
    a_lu, fake = alu(noise=0.0)
    fake.faults.append(toward_from({86, 87}))
    with pytest.raises(AluError) as e:
        run(a_lu.compute(req("SUB", 86, 87)))
    assert e.value.code == "AMBIGUOUS"
