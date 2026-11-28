import json

import pytest

from wikiclock import WikiClock, cli, iter_sse_events


def _edit(
    delta: int,
    *,
    wiki: str = "enwiki",
    namespace: int = 0,
    bot: bool = False,
    event_type: str = "edit",
    canary: bool = False,
    title: str = "Test_Article",
    user: str = "Tester",
) -> dict:
    event = {
        "type": event_type,
        "wiki": wiki,
        "namespace": namespace,
        "bot": bot,
        "title": title,
        "user": user,
        "length": {"old": 1000, "new": 1000 + delta},
        "meta": {"uri": f"https://en.wikipedia.org/wiki/{title}"},
    }
    if canary:
        event["meta"]["domain"] = "canary"
    return event


def test_rising_and_falling_edges_alternate_on_delta_sign():
    clock = WikiClock()

    t1 = clock.process(_edit(120, title="First"), now=100.0)
    assert t1 is not None
    assert (t1.cycle, t1.level, t1.edge, t1.dt_s, t1.freq_hz, t1.delta) == (
        1,
        1,
        "RISING",
        None,
        None,
        120,
    )

    # Already HIGH: another positive delta must be ignored.
    assert clock.process(_edit(50), now=101.0) is None

    t2 = clock.process(_edit(-30, title="Second"), now=102.5)
    assert t2 is not None
    assert t2.cycle == 1
    assert t2.level == 0
    assert t2.edge == "FALLING"
    assert t2.dt_s == pytest.approx(2.5)
    assert t2.freq_hz is None
    assert t2.delta == -30

    # Already LOW: another negative delta must be ignored.
    assert clock.process(_edit(-10), now=103.0) is None

    t3 = clock.process(_edit(40, title="Third"), now=104.0)
    assert t3 is not None
    assert t3.cycle == 2
    assert t3.level == 1
    assert t3.edge == "RISING"
    assert t3.dt_s == pytest.approx(1.5)
    assert t3.freq_hz == pytest.approx(0.25)  # 1 / (104.0 - 100.0)


def test_filters_canary_bots_wiki_namespace_and_min_delta():
    clock = WikiClock(wiki="enwiki", namespace=0, include_bots=False, min_delta=20)

    assert clock.process(_edit(100, canary=True), now=1.0) is None
    assert clock.process(_edit(100, event_type="new"), now=2.0) is None
    assert clock.process(_edit(100, bot=True), now=3.0) is None
    assert clock.process(_edit(100, wiki="frwiki"), now=4.0) is None
    assert clock.process(_edit(100, namespace=2), now=5.0) is None
    assert clock.process({"type": "edit", "wiki": "enwiki", "namespace": 0, "length": None}, now=6.0) is None
    assert clock.process(_edit(0), now=7.0) is None
    assert clock.process(_edit(19), now=8.0) is None

    tick = clock.process(_edit(20), now=9.0)
    assert tick is not None and tick.edge == "RISING"

    # include_bots=True, wiki="all", namespace=-1 allow those events through.
    open_clock = WikiClock(wiki="all", namespace=-1, include_bots=True, min_delta=1)
    tick_bot = open_clock.process(_edit(5, wiki="frwiki", namespace=2, bot=True), now=10.0)
    assert tick_bot is not None
    assert tick_bot.wiki == "frwiki"
    assert tick_bot.edge == "RISING"


def test_divider_counts_only_matching_polarity():
    clock = WikiClock(divider=3)

    # Need 3 positive edits for RISING; interleaved negatives don't reset or advance count.
    assert clock.process(_edit(10), now=1.0) is None
    assert clock.process(_edit(-50), now=1.5) is None
    assert clock.process(_edit(20), now=2.0) is None
    t_rise = clock.process(_edit(30), now=3.0)
    assert t_rise is not None
    assert t_rise.edge == "RISING"
    assert t_rise.cycle == 1

    # Now HIGH: need 3 negative edits for FALLING; interleaved positives are ignored.
    assert clock.process(_edit(-5), now=4.0) is None
    assert clock.process(_edit(99), now=4.5) is None
    assert clock.process(_edit(-15), now=5.0) is None
    t_fall = clock.process(_edit(-25), now=6.0)
    assert t_fall is not None
    assert t_fall.edge == "FALLING"
    assert t_fall.cycle == 1


def test_sse_parser_framing():
    lines = [
        ": heartbeat comment\r",
        "id: evt-1\r",
        "event: message\r",
        'data: {"a": 1,\r',
        'data: "b": 2}\r',
        "\r",
        "event: custom\r",
        "data: hello\r",
        "",
        "data: incomplete-without-blank-line",
    ]
    events = list(iter_sse_events(lines))
    assert events == [
        ("message", '{"a": 1,\n"b": 2}', "evt-1"),
        ("custom", "hello", "evt-1"),
    ]


def test_cli_demo_text_and_json(capsys):
    cli.main(["--demo", "--count", "4"])
    out_lines = capsys.readouterr().out.strip().splitlines()
    assert len(out_lines) == 4
    assert "RISING" in out_lines[0]
    assert "FALLING" in out_lines[1]
    assert "RISING" in out_lines[2]
    assert "FALLING" in out_lines[3]

    cli.main(["--demo", "--json", "--count", "2"])
    json_lines = capsys.readouterr().out.strip().splitlines()
    assert len(json_lines) == 2
    first = json.loads(json_lines[0])
    second = json.loads(json_lines[1])
    assert first["edge"] == "RISING"
    assert first["cycle"] == 1
    assert first["delta"] > 0
    assert second["edge"] == "FALLING"
    assert second["cycle"] == 1
    assert second["delta"] < 0
