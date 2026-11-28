"""Twitch chat source: plain IRC over TLS, standard library only.

Reading chat needs no account, app or key: Twitch accepts anonymous,
read-only logins with a nickname of the form "justinfanNNNNN". There is no
daily quota. We request the tags capability, so every message carries its
id, display name, badges (broadcaster / moderator) and send timestamp.

Twitch sends PING about every 5 minutes (we answer PONG) and may send
RECONNECT before maintenance; we reconnect on that, on a dropped
connection, or if nothing arrives for a while.
"""

from __future__ import annotations

import random
import socket
import ssl
import time
from datetime import datetime, timezone

from .core import ChatMessage

HOST, TLS_PORT = "irc.chat.twitch.tv", 6697
_TAG_ESCAPES = {"s": " ", ":": ";", "\\": "\\", "r": "\r", "n": "\n"}


def _unescape(value: str) -> str:
    out, it = [], iter(value)
    for ch in it:
        if ch == "\\":
            nxt = next(it, "")
            out.append(_TAG_ESCAPES.get(nxt, nxt))
        else:
            out.append(ch)
    return "".join(out)


def parse_line(line: str) -> tuple[dict[str, str], str, str, list[str]]:
    """Split an IRC line into (tags, prefix, command, params)."""
    tags: dict[str, str] = {}
    prefix = ""
    if line.startswith("@"):
        raw, line = line[1:].split(" ", 1)
        for part in raw.split(";"):
            key, _, value = part.partition("=")
            tags[key] = _unescape(value)
    if line.startswith(":"):
        prefix, line = line[1:].split(" ", 1)
    trailing = None
    if " :" in line:
        line, trailing = line.split(" :", 1)
    params = line.split()
    command = params.pop(0) if params else ""
    if trailing is not None:
        params.append(trailing)
    return tags, prefix, command, params


def to_message(tags: dict[str, str], prefix: str, params: list[str]) -> ChatMessage:
    text = params[-1] if params else ""
    if text.startswith("\x01ACTION ") and text.endswith("\x01"):  # "/me does a thing"
        text = text[8:-1]
    login = prefix.split("!", 1)[0]
    badges = tags.get("badges", "")
    ts = tags.get("tmi-sent-ts")
    published = (datetime.fromtimestamp(int(ts) / 1000, timezone.utc) if ts and ts.isdigit()
                 else datetime.now(timezone.utc))
    return ChatMessage(
        id=tags.get("id") or f"{login}-{ts}-{hash(text)}",
        author=tags.get("display-name") or login,
        text=text,
        published_at=published,
        author_id=tags.get("user-id", login),
        is_owner="broadcaster/" in badges,
        is_moderator=tags.get("mod") == "1" or "moderator/" in badges,
    )


class TwitchSource:
    def __init__(self, channel: str, log=print, host: str = HOST, port: int = TLS_PORT,
                 use_tls: bool = True, idle_timeout: float = 360.0, max_reconnects: int | None = None):
        self.channels = [c.strip().lstrip("#").lower() for c in channel.split(",") if c.strip()]
        self.log = log
        self.host, self.port, self.use_tls = host, port, use_tls
        self.idle_timeout = idle_timeout
        self.max_reconnects = max_reconnects
        self.connections = 0

    def _connect(self) -> socket.socket:
        sock = socket.create_connection((self.host, self.port), timeout=15)
        if self.use_tls:
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=self.host)
        sock.settimeout(self.idle_timeout)
        nick = f"justinfan{random.randint(10000, 99999)}"
        joins = ",".join(f"#{c}" for c in self.channels)
        sock.sendall((f"CAP REQ :twitch.tv/tags twitch.tv/commands\r\n"
                      f"PASS anonymous\r\nNICK {nick}\r\nJOIN {joins}\r\n").encode())
        self.connections += 1
        return sock

    def messages(self):
        backoff = 1.0
        while True:
            try:
                sock = self._connect()
            except OSError as e:
                self.log(f"[twitch] connect failed ({e}); retrying in {backoff:.0f}s")
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            reason = "connection closed"
            try:
                buf = b""
                while True:
                    try:
                        data = sock.recv(65536)
                    except socket.timeout:
                        reason = f"nothing received for {self.idle_timeout:.0f}s"
                        break
                    if not data:
                        break
                    buf += data
                    *lines, buf = buf.split(b"\r\n")
                    for raw in lines:
                        if not raw:
                            continue
                        tags, prefix, command, params = parse_line(raw.decode("utf-8", "replace"))
                        if command == "PING":
                            sock.sendall(f"PONG :{params[-1] if params else 'tmi.twitch.tv'}\r\n".encode())
                        elif command == "PRIVMSG":
                            backoff = 1.0
                            yield to_message(tags, prefix, params)
                        elif command == "JOIN" and prefix.startswith("justinfan"):
                            self.log(f"[twitch] joined {params[0] if params else '?'}")
                        elif command == "RECONNECT":
                            reason = "server asked us to reconnect"
                            raise ConnectionResetError(reason)
                        elif command == "NOTICE":
                            self.log(f"[twitch] notice: {params[-1] if params else ''}")
            except (OSError, ConnectionResetError) as e:
                reason = str(e) or reason
            finally:
                sock.close()
            if self.max_reconnects is not None and self.connections > self.max_reconnects:
                return
            self.log(f"[twitch] {reason}; reconnecting in {backoff:.0f}s")
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
