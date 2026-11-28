"""YouTube live chat sources.

  StreamListSource  gRPC liveChatMessages.streamList: one long-lived connection,
                    YouTube pushes messages. 5 quota units per (re)connection.
  PollingSource     REST liveChatMessages.list: 5 units per poll. Fallback only.

Both need YOUTUBE_API_KEY (an API key from a Google Cloud project with the
YouTube Data API v3 enabled). Default quota is 10,000 units/day per project,
reset at midnight Pacific (08:00 UK). QuotaTracker stops before we burn it.

The gRPC message types are built at runtime from the handful of fields we use
(field numbers from Google's stream_list.proto, kept in proto/), so no protoc
code generation is needed. Unknown fields in responses are simply ignored.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone

import requests

try:  # trust the OS certificate store (same fix as the Lichess client)
    import truststore
    truststore.inject_into_ssl()
except ImportError:
    pass

from .core import ChatMessage

API = "https://www.googleapis.com/youtube/v3"
GRPC_TARGET = "dns:///youtube.googleapis.com:443"
STREAM_METHOD = "/youtube.api.v3.V3DataLiveChatMessageService/StreamList"
TEXT_MESSAGE_EVENT = 1


class QuotaExhausted(Exception):
    pass


class ChatUnavailable(Exception):
    """The stream isn't live, the chat ended, or it's disabled."""


class QuotaTracker:
    """Counts the units *this program* spends (YouTube doesn't tell us the remainder)."""

    def __init__(self, budget: int = 9000, log=print):
        self.budget = budget
        self.used = 0
        self.log = log

    def spend(self, units: int, what: str) -> None:
        if self.used + units > self.budget:
            raise QuotaExhausted(f"quota budget {self.budget} reached ({self.used} used); "
                                 "resets at midnight Pacific time")
        self.used += units
        if self.used // 1000 != (self.used - units) // 1000:
            self.log(f"[youtube] quota used: {self.used}/{self.budget} units")


def video_id_from(url_or_id: str) -> str:
    for pattern in (r"[?&]v=([\w-]{11})", r"youtu\.be/([\w-]{11})", r"/(?:live|shorts|embed)/([\w-]{11})"):
        if m := re.search(pattern, url_or_id):
            return m.group(1)
    if re.fullmatch(r"[\w-]{11}", url_or_id):
        return url_or_id
    raise ValueError(f"can't find a video id in {url_or_id!r}")


def _parse_time(s: str) -> datetime:
    if not s:
        return datetime.now(timezone.utc)
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def get_live_chat_id(video: str, api_key: str, quota: QuotaTracker) -> str:
    """videos.list part=liveStreamingDetails -> activeLiveChatId (1 unit)."""
    quota.spend(1, "videos.list")
    resp = requests.get(f"{API}/videos", timeout=20, params={
        "part": "liveStreamingDetails", "id": video_id_from(video), "key": api_key})
    if resp.status_code != 200:
        raise RuntimeError(f"videos.list -> {resp.status_code}: {resp.text[:300]}")
    items = resp.json().get("items", [])
    if not items:
        raise ChatUnavailable("video not found (is it public or unlisted, and the id right?)")
    chat_id = items[0].get("liveStreamingDetails", {}).get("activeLiveChatId")
    if not chat_id:
        raise ChatUnavailable("no active live chat: start the stream first (and enable chat)")
    return chat_id


# ---- gRPC streamList ---------------------------------------------------------

def _build_messages():
    from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

    F = descriptor_pb2.FieldDescriptorProto
    pkg = "oos.youtube"
    file = descriptor_pb2.FileDescriptorProto(name="oos_youtube_stream_list.proto",
                                              package=pkg, syntax="proto2")

    def message(name, *fields):
        m = file.message_type.add(name=name)
        for fname, number, ftype, *rest in fields:
            f = m.field.add(name=fname, number=number, type=ftype,
                            label=F.LABEL_REPEATED if "repeated" in rest else F.LABEL_OPTIONAL)
            if ftype == F.TYPE_MESSAGE:
                f.type_name = f".{pkg}.{rest[0]}"

    S, U, B, I, M = F.TYPE_STRING, F.TYPE_UINT32, F.TYPE_BOOL, F.TYPE_INT32, F.TYPE_MESSAGE
    message("Request", ("live_chat_id", 1, S), ("max_results", 98, U),
            ("page_token", 99, S), ("part", 100, S, "repeated"))
    message("Author", ("channel_id", 10101, S), ("display_name", 103, S),
            ("is_chat_owner", 5, B), ("is_chat_moderator", 7, B))
    message("Snippet", ("type", 1, I), ("published_at", 4, S),
            ("display_message", 16, S), ("author_channel_id", 301, S))
    message("Message", ("id", 101, S), ("snippet", 2, M, "Snippet"),
            ("author_details", 3, M, "Author"))
    message("Response", ("offline_at", 2, S), ("next_page_token", 100602, S),
            ("items", 1007, M, "Message", "repeated"))

    pool = descriptor_pool.DescriptorPool()
    pool.Add(file)
    get = lambda n: message_factory.GetMessageClass(pool.FindMessageTypeByName(f"{pkg}.{n}"))
    return get("Request"), get("Response")


class StreamListSource:
    def __init__(self, api_key: str, live_chat_id: str, quota: QuotaTracker, log=print,
                 min_reconnect: float = 2.0, target: str = GRPC_TARGET, insecure: bool = False):
        self.target = target
        self.insecure = insecure  # only for tests against a local fake server
        self.api_key = api_key
        self.live_chat_id = live_chat_id
        self.quota = quota
        self.log = log
        self.min_reconnect = min_reconnect
        self.page_token: str | None = None  # resume point: survives reconnects
        self.connections = 0

    def messages(self):
        import grpc

        Request, Response = _build_messages()
        channel = (grpc.insecure_channel(self.target) if self.insecure
                   else grpc.secure_channel(self.target, grpc.ssl_channel_credentials()))
        call = channel.unary_stream(STREAM_METHOD, request_serializer=lambda r: r.SerializeToString(),
                                    response_deserializer=Response.FromString)
        metadata = (("x-goog-api-key", self.api_key),)
        backoff = self.min_reconnect
        try:
            while True:
                self.quota.spend(5, "streamList")
                self.connections += 1
                started = time.monotonic()
                req = Request(live_chat_id=self.live_chat_id,
                              part=["id", "snippet", "authorDetails"])
                if self.page_token:
                    req.page_token = self.page_token
                try:
                    for resp in call(req, metadata=metadata):
                        if resp.next_page_token:
                            self.page_token = resp.next_page_token
                        for item in resp.items:
                            if item.snippet.type == TEXT_MESSAGE_EVENT:
                                yield ChatMessage(
                                    id=item.id, author=item.author_details.display_name,
                                    text=item.snippet.display_message,
                                    published_at=_parse_time(item.snippet.published_at),
                                    author_id=item.author_details.channel_id or item.snippet.author_channel_id,
                                    is_owner=item.author_details.is_chat_owner,
                                    is_moderator=item.author_details.is_chat_moderator)
                        if resp.offline_at:
                            raise ChatUnavailable(f"stream went offline at {resp.offline_at}")
                    self.log(f"[youtube] stream closed by server after "
                             f"{time.monotonic() - started:.0f}s; resuming")
                except grpc.RpcError as e:
                    code = e.code()
                    if code in (grpc.StatusCode.PERMISSION_DENIED, grpc.StatusCode.NOT_FOUND,
                                grpc.StatusCode.UNAUTHENTICATED, grpc.StatusCode.INVALID_ARGUMENT,
                                grpc.StatusCode.FAILED_PRECONDITION):
                        raise ChatUnavailable(f"{code.name}: {e.details()}") from None
                    wait = 60 if code == grpc.StatusCode.RESOURCE_EXHAUSTED else backoff
                    self.log(f"[youtube] {code.name}: {e.details()}; reconnecting in {wait:.0f}s")
                    time.sleep(wait)
                    backoff = min(backoff * 2, 60)
                    continue
                # Normal close: reset backoff, but never reconnect faster than min_reconnect.
                backoff = self.min_reconnect
                time.sleep(max(0.0, self.min_reconnect - (time.monotonic() - started)))
        finally:
            channel.close()


# ---- REST polling fallback -----------------------------------------------------

class PollingSource:
    def __init__(self, api_key: str, live_chat_id: str, quota: QuotaTracker, log=print,
                 min_interval: float = 10.0):
        """min_interval: seconds between polls; 10s = 2.5 hours per 9,000 units."""
        self.api_key = api_key
        self.live_chat_id = live_chat_id
        self.quota = quota
        self.log = log
        self.min_interval = min_interval
        self.page_token: str | None = None

    def messages(self):
        while True:
            self.quota.spend(5, "liveChatMessages.list")
            params = {"liveChatId": self.live_chat_id, "part": "id,snippet,authorDetails",
                      "maxResults": 2000, "key": self.api_key}
            if self.page_token:
                params["pageToken"] = self.page_token
            resp = requests.get(f"{API}/liveChat/messages", params=params, timeout=20)
            if resp.status_code == 403 and "quota" in resp.text.lower():
                raise QuotaExhausted("YouTube says the project's daily quota is used up")
            if resp.status_code in (403, 404):
                raise ChatUnavailable(f"{resp.status_code}: {resp.text[:300]}")
            if resp.status_code != 200:
                self.log(f"[youtube] list -> {resp.status_code}; retrying in 30s")
                time.sleep(30)
                continue
            body = resp.json()
            self.page_token = body.get("nextPageToken", self.page_token)
            for item in body.get("items", []):
                sn, au = item.get("snippet", {}), item.get("authorDetails", {})
                if sn.get("type") != "textMessageEvent":
                    continue
                yield ChatMessage(id=item["id"], author=au.get("displayName", "?"),
                                  text=sn.get("displayMessage", ""),
                                  published_at=_parse_time(sn.get("publishedAt", "")),
                                  author_id=au.get("channelId", ""),
                                  is_owner=au.get("isChatOwner", False),
                                  is_moderator=au.get("isChatModerator", False))
            if body.get("offlineAt"):
                raise ChatUnavailable(f"stream went offline at {body['offlineAt']}")
            time.sleep(max(self.min_interval, body.get("pollingIntervalMillis", 0) / 1000))
