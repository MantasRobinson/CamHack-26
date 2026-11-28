"""Strava API v3 GPX uploader, offline dry-run client, and tape record/replay."""

from __future__ import annotations

import copy
import json
import os
import ssl
import threading
import time
from pathlib import Path

import requests
from requests.adapters import HTTPAdapter

OAUTH_TOKEN_URL = "https://www.strava.com/oauth/token"
UPLOADS_URL = "https://www.strava.com/api/v3/uploads"


class StravaError(RuntimeError):
    """Raised when Strava OAuth or GPX upload processing fails."""


class _SystemSSLAdapter(HTTPAdapter):
    """HTTPS adapter combining OS root CAs with certifi's bundle."""

    def _build_ssl_context(self) -> ssl.SSLContext:
        ctx = ssl.create_default_context()
        cafile = requests.certs.where()
        if cafile:
            ctx.load_verify_locations(cafile=cafile)
        return ctx

    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = self._build_ssl_context()
        return super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, *args, **kwargs):
        kwargs["ssl_context"] = self._build_ssl_context()
        return super().proxy_manager_for(*args, **kwargs)

    def cert_verify(self, conn, url, verify, cert):
        super().cert_verify(conn, url, verify, cert)
        if verify is True:
            conn.ca_certs = None
            conn.ca_cert_dir = None


def load_dotenv_file(path: Path | None = None) -> dict[str, str]:
    """Read key=value pairs from .env without requiring external dependencies."""
    candidates = [path] if path is not None else [
        Path.cwd() / ".env",
        Path(__file__).resolve().parents[4] / ".env",
    ]
    env_file = next((p for p in candidates if p is not None and p.is_file()), None)
    if env_file is None:
        return {}

    parsed: dict[str, str] = {}
    for raw_line in env_file.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            val = val[1:-1]
        if key:
            parsed[key] = val
    return parsed


class StravaClient:
    """Strava API v3 GPX uploader with automatic OAuth2 refresh-token renewal."""

    def __init__(
        self,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        refresh_token: str | None = None,
        access_token: str | None = None,
        expires_at: float = 0.0,
        session: requests.Session | None = None,
        timeout_s: float = 20.0,
    ) -> None:
        dotenv = load_dotenv_file()
        self.client_id = (
            client_id if client_id is not None else (os.environ.get("STRAVA_CLIENT_ID") or dotenv.get("STRAVA_CLIENT_ID", ""))
        )
        self.client_secret = (
            client_secret
            if client_secret is not None
            else (os.environ.get("STRAVA_CLIENT_SECRET") or dotenv.get("STRAVA_CLIENT_SECRET", ""))
        )
        self.refresh_token = (
            refresh_token
            if refresh_token is not None
            else (os.environ.get("STRAVA_REFRESH_TOKEN") or dotenv.get("STRAVA_REFRESH_TOKEN", ""))
        )
        self._access_token = (
            access_token
            if access_token is not None
            else (os.environ.get("STRAVA_ACCESS_TOKEN") or dotenv.get("STRAVA_ACCESS_TOKEN"))
        )
        self._expires_at = expires_at
        self.timeout_s = timeout_s
        self._lock = threading.Lock()

        self._own_session = session is None
        if self._own_session:
            self._session = requests.Session()
            self._session.mount("https://", _SystemSSLAdapter())
        else:
            self._session = session

    def _has_refresh_credentials(self) -> bool:
        return bool(self.client_id and self.client_secret and self.refresh_token)

    def is_configured(self) -> bool:
        return bool(self._access_token or self._has_refresh_credentials())

    def get_access_token(self) -> str:
        with self._lock:
            if self._access_token and (
                self._expires_at > time.time() + 60.0 or not self._has_refresh_credentials()
            ):
                return self._access_token
            if not self._has_refresh_credentials():
                raise StravaError(
                    "Missing Strava credentials (STRAVA_ACCESS_TOKEN or STRAVA_CLIENT_ID + STRAVA_CLIENT_SECRET + STRAVA_REFRESH_TOKEN)"
                )
            try:
                resp = self._session.post(
                    OAUTH_TOKEN_URL,
                    data={
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                        "grant_type": "refresh_token",
                        "refresh_token": self.refresh_token,
                    },
                    timeout=self.timeout_s,
                )
            except requests.RequestException as exc:
                raise StravaError(f"Strava OAuth refresh failed: {exc}") from exc

            if resp.status_code >= 400:
                raise StravaError(f"Strava OAuth HTTP {resp.status_code}: {resp.text[:200]}")
            tokens = resp.json()
            access = tokens.get("access_token")
            if not access:
                raise StravaError("Strava OAuth response missing access_token")
            self._access_token = str(access)
            if tokens.get("refresh_token"):
                self.refresh_token = str(tokens["refresh_token"])
            self._expires_at = float(tokens.get("expires_at") or (time.time() + 3600.0))
            return self._access_token

    def upload_gpx(
        self,
        gpx_xml: str,
        *,
        name: str,
        description: str,
        external_id: str,
        sync: bool = True,
        poll_intervals_s: tuple[float, ...] = (2.0, 3.0, 5.0, 5.0, 5.0),
    ) -> dict:
        token = self.get_access_token()
        headers = {"Authorization": f"Bearer {token}"}
        try:
            resp = self._session.post(
                UPLOADS_URL,
                headers=headers,
                files={
                    "file": (
                        f"{external_id}.gpx",
                        gpx_xml.encode("utf-8"),
                        "application/gpx+xml",
                    )
                },
                data={
                    "data_type": "gpx",
                    "activity_type": "run",
                    "name": name,
                    "description": description,
                    "external_id": external_id,
                },
                timeout=self.timeout_s,
            )
        except requests.RequestException as exc:
            raise StravaError(f"Strava upload POST failed: {exc}") from exc

        rate_usage = resp.headers.get("X-RateLimit-Usage")
        rate_limit = resp.headers.get("X-RateLimit-Limit")
        if resp.status_code >= 400:
            raise StravaError(f"Strava upload HTTP {resp.status_code}: {resp.text[:200]}")

        body = resp.json()
        if body.get("error"):
            raise StravaError(str(body["error"]))

        upload_id = body.get("id")
        status = str(body.get("status") or "Your upload is pending.")
        activity_id = body.get("activity_id")

        if sync and activity_id is None and upload_id is not None:
            for wait_s in poll_intervals_s:
                time.sleep(wait_s)
                try:
                    poll = self._session.get(
                        f"{UPLOADS_URL}/{upload_id}",
                        headers=headers,
                        timeout=self.timeout_s,
                    )
                except requests.RequestException as exc:
                    raise StravaError(f"Strava upload poll failed: {exc}") from exc
                rate_usage = poll.headers.get("X-RateLimit-Usage") or rate_usage
                rate_limit = poll.headers.get("X-RateLimit-Limit") or rate_limit
                if poll.status_code >= 400:
                    raise StravaError(f"Strava poll HTTP {poll.status_code}: {poll.text[:200]}")
                pbody = poll.json()
                if pbody.get("error"):
                    raise StravaError(str(pbody["error"]))
                status = str(pbody.get("status") or status)
                activity_id = pbody.get("activity_id")
                if activity_id is not None:
                    break

        return {
            "upload_id": upload_id,
            "activity_id": activity_id,
            "activity_url": (
                f"https://www.strava.com/activities/{activity_id}"
                if activity_id is not None
                else None
            ),
            "status": status,
            "rate_limit_usage": rate_usage,
            "rate_limit_limit": rate_limit,
        }

    def close(self) -> None:
        if self._own_session:
            self._session.close()


class DryRunStravaClient:
    """Offline mock Strava client simulating async/sync uploads without network."""

    def __init__(self, *, delay_s: float = 0.0) -> None:
        self.delay_s = delay_s
        self._lock = threading.Lock()
        self._seq = 0

    def is_configured(self) -> bool:
        return False

    def upload_gpx(
        self,
        gpx_xml: str,
        *,
        name: str,
        description: str,
        external_id: str,
        sync: bool = True,
    ) -> dict:
        if self.delay_s > 0:
            time.sleep(self.delay_s)
        with self._lock:
            self._seq += 1
            seq = self._seq
        upload_id = 900_000 + seq
        activity_id = 7_000_000 + seq if sync else None
        return {
            "upload_id": upload_id,
            "activity_id": activity_id,
            "activity_url": (
                f"https://www.strava.com/activities/{activity_id}"
                if activity_id is not None
                else None
            ),
            "status": "dry-run (upload simulated)" if sync else "dry-run (queued async)",
            "rate_limit_usage": None,
            "rate_limit_limit": None,
        }

    def close(self) -> None:
        return


class TapeRecorder:
    """Appends render request/response pairs as JSONL tape entries."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, request_summary: dict, response_frame: dict) -> None:
        line = json.dumps(
            {"request": request_summary, "response": response_frame},
            ensure_ascii=False,
        )
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")


class TapeReplayer:
    """Replays pre-recorded JSONL render responses when offline."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._records = [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if not self._records:
            raise ValueError(f"replay tape {path} is empty")
        self._cursor = 0

    def match(self, *, data_hex: str, sync_mode: str) -> dict:
        with self._lock:
            n = len(self._records)
            chosen: dict | None = None
            for offset in range(n):
                idx = (self._cursor + offset) % n
                rec = self._records[idx]
                req = rec.get("request") or {}
                if req.get("data") == data_hex and req.get("sync_mode", sync_mode) == sync_mode:
                    chosen = rec["response"]
                    self._cursor = (idx + 1) % n
                    break
            if chosen is None:
                for offset in range(n):
                    idx = (self._cursor + offset) % n
                    rec = self._records[idx]
                    if (rec.get("request") or {}).get("data") == data_hex:
                        chosen = rec["response"]
                        self._cursor = (idx + 1) % n
                        break
            if chosen is None:
                chosen = self._records[self._cursor]
                self._cursor = (self._cursor + 1) % n

        out = copy.deepcopy(chosen)
        out["replay"] = True
        return out
