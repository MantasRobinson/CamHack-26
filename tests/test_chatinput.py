from concurrent import futures
from datetime import datetime, timedelta, timezone

import grpc
import pytest

from chatinput import ChatInput, Control, Expression, InputByte, Rejected, compile_job, parse
from chatinput.fake import ListSource, message
from chatinput.youtube import (STREAM_METHOD, QuotaExhausted, QuotaTracker, StreamListSource,
                               _build_messages, video_id_from)

quiet = dict(log=lambda *_: None)


@pytest.mark.parametrize("text, expected", [
    ("1+1", Expression((("+", 1), ("+", 1)))),
    ("what's 7 + 2 - 4?", Expression((("+", 7), ("+", 2), ("-", 4)))),
    ("!in 42", InputByte(42)),
    ("!RUN", Control("run")),
    ("hello everyone", None),
    ("I have 3 cats", None),
])
def test_parse(text, expected):
    assert parse(text) == expected


@pytest.mark.parametrize("text, reason", [
    ("300+1", "doesn't fit in a byte"),
    ("6*7", "only + and -"),
    ("!in 999", "doesn't fit"),
    ("!in lots", "not a number"),
    ("!explode", "unknown command"),
    ("1+1+1+1+1+1+1+1+1", "too long"),
])
def test_parse_rejections(text, reason):
    r = parse(text)
    assert isinstance(r, Rejected) and reason in r.reason


@pytest.mark.parametrize("text, answer", [
    ("1+1", [2]), ("7+2-4", [5]), ("200+100", [44]), ("2-5", [253]), ("255-255", [0]),
])
@pytest.mark.parametrize("style", ["immediate", "memory"])
def test_compiled_jobs_give_right_answer(text, answer, style):
    job = compile_job(parse(text), 1, "@t", text, style)
    assert job.expected() == answer
    assert len(job.image) <= 48  # one Lichess sector


def test_compiled_asm_is_readable():
    asm = compile_job(parse("7+2-4"), 3, "@sam", "7+2-4").asm
    assert "LOADI 7" in asm and "ADDI 2" in asm and "SUBI 4" in asm and "OUT" in asm


def test_chat_input_routes_and_guards():
    t = [0.0]
    chat = ChatInput(cooldown=5, clock=lambda: t[0], **quiet)
    old = datetime.now(timezone.utc) - timedelta(minutes=5)
    assert chat.feed(message("1+1", published_at=old)) == "backlog"
    m = message("1+1", "sam")
    assert chat.feed(m) == "job"
    assert chat.feed(m) == "duplicate"           # same message id again (reconnect)
    assert chat.feed(message("2+2", "sam")) == "throttled"
    t[0] = 10
    assert chat.feed(message("!in 9", "sam")) == "input"
    assert chat.feed(message("!run", "sam")) == "not allowed"
    assert chat.feed(message("!run", "me", is_owner=True)) == "control"
    assert chat.feed(message("nice stream", "bob")) == "chat"
    assert chat.next_job(0).expression == parse("1+1")
    assert chat.input_device.available() and chat.input_device.read(0) == 9
    assert chat.next_control() == "run" and chat.next_control() is None


def test_job_queue_is_bounded():
    chat = ChatInput(max_jobs=2, cooldown=0, **quiet)
    results = [chat.feed(message(f"{n}+1", f"u{n}")) for n in range(3)]
    assert results == ["job", "job", "full"]


def test_background_thread_with_list_source():
    chat = ChatInput(ListSource([("a", "1+2"), ("b", "!in 7")]), cooldown=0, **quiet)
    chat.start()
    job = chat.next_job(timeout=5)
    assert job.expected() == [3]
    assert chat.input_device.read(timeout=5) == 7


def test_video_id_from_urls():
    vid = "dQw4w9WgXcQ"
    for s in (vid, f"https://www.youtube.com/watch?v={vid}&t=1", f"https://youtu.be/{vid}",
              f"https://www.youtube.com/live/{vid}?si=x"):
        assert video_id_from(s) == vid


def test_quota_tracker():
    q = QuotaTracker(budget=10, **quiet)
    q.spend(5, "a"); q.spend(5, "b")
    with pytest.raises(QuotaExhausted):
        q.spend(5, "c")


def test_stream_list_against_local_grpc_server():
    """End to end over real gRPC: method path, API key header, resume token, reconnect."""
    Request, Response = _build_messages()
    seen = []

    def stream_list(req, context):
        seen.append((dict(context.invocation_metadata()).get("x-goog-api-key"), req.page_token))
        r = Response(next_page_token=f"tok{len(seen)}")
        item = r.items.add(id=f"m{len(seen)}")
        item.snippet.type = 1
        item.snippet.display_message = "1+1" if len(seen) == 1 else "!in 5"
        item.snippet.published_at = datetime.now(timezone.utc).isoformat()
        item.author_details.display_name = f"viewer{len(seen)}"
        yield r
        if len(seen) >= 2:
            r2 = Response(offline_at="2026-11-28T12:00:00Z")
            yield r2

    server = grpc.server(futures.ThreadPoolExecutor(2))
    service, method = STREAM_METHOD.strip("/").split("/")
    server.add_generic_rpc_handlers([grpc.method_handlers_generic_handler(service, {
        method: grpc.unary_stream_rpc_method_handler(
            stream_list, request_deserializer=Request.FromString,
            response_serializer=lambda r: r.SerializeToString())})])
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    try:
        quota = QuotaTracker(100, **quiet)
        src = StreamListSource("KEY", "chat", quota, min_reconnect=0,
                               target=f"127.0.0.1:{port}", insecure=True, **quiet)
        got = []
        with pytest.raises(Exception, match="offline"):
            for msg in src.messages():
                got.append((msg.author, msg.text))
        assert got == [("viewer1", "1+1"), ("viewer2", "!in 5")]
        assert seen == [("KEY", ""), ("KEY", "tok1")]   # resumed from the saved token
        assert quota.used == 10                           # 5 units per connection
    finally:
        server.stop(0)
