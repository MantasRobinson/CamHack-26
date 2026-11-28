import socket
import threading
import time

from chatinput import ChatInput
from chatinput.twitch import TwitchSource, parse_line, to_message

quiet = dict(log=lambda *_: None)
LINE = ("@badge-info=;badges=broadcaster/1;display-name=Sam\sB;id=abc-123;mod=0;"
        "tmi-sent-ts=1764331200000;user-id=42 :sam!sam@sam.tmi.twitch.tv PRIVMSG #oos :what's 7 + 2 - 4?")


def test_parse_privmsg_with_tags():
    tags, prefix, cmd, params = parse_line(LINE)
    assert cmd == "PRIVMSG" and params == ["#oos", "what's 7 + 2 - 4?"]
    m = to_message(tags, prefix, params)
    assert (m.id, m.author, m.author_id, m.is_owner) == ("abc-123", "Sam B", "42", True)
    assert m.published_at.year == 2025


def test_action_and_ping():
    _, prefix, _, params = parse_line(":bob!bob@x PRIVMSG #oos :\x01ACTION 1+1\x01")
    assert to_message({}, prefix, params).text == "1+1"
    assert parse_line("PING :tmi.twitch.tv")[2:] == ("PING", ["tmi.twitch.tv"])


def _fake_server(script_per_connection):
    """Tiny IRC server: for each connection, record the client lines and send a script."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    received = []

    def serve():
        for script in script_per_connection:
            conn, _ = srv.accept()
            conn.settimeout(5)
            data = b""
            while b"JOIN" not in data:
                data += conn.recv(4096)
            for item in script:
                if item == "WAIT_PONG":
                    while b"PONG" not in data:
                        data += conn.recv(4096)
                else:
                    conn.sendall(item.encode() + b"\r\n")
            received.append(data.decode())
            conn.close()
        srv.close()

    threading.Thread(target=serve, daemon=True).start()
    return srv.getsockname()[1], received


def test_twitch_source_end_to_end():
    now = str(int(time.time() * 1000))
    first = LINE.replace("1764331200000", now)
    second = first.replace("abc-123", "def-456").replace("what's 7 + 2 - 4?", "!in 9")
    port, received = _fake_server([
        ["PING :tmi.twitch.tv", "WAIT_PONG", first, "RECONNECT"],
        [second],
    ])
    chat = ChatInput(cooldown=0, **quiet)   # started before the messages arrive
    src = TwitchSource("OOS", host="127.0.0.1", port=port, use_tls=False,
                       idle_timeout=5, max_reconnects=1, **quiet)
    msgs = list(src.messages())
    assert [m.text for m in msgs] == ["what's 7 + 2 - 4?", "!in 9"]
    assert src.connections == 2                     # reconnected after RECONNECT
    hello = received[0]
    assert "CAP REQ :twitch.tv/tags" in hello and "NICK justinfan" in hello and "JOIN #oos" in hello
    assert "PONG :tmi.twitch.tv" in hello

    assert [chat.feed(m) for m in msgs] == ["job", "input"]
    assert chat.next_job(0).expected() == [5]
