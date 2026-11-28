"""One-time OAuth 2.0 helper for obtaining a Strava activity:write refresh token."""

from __future__ import annotations

from urllib.parse import urlencode

import requests

from .strava import OAUTH_TOKEN_URL, StravaError, _SystemSSLAdapter

AUTHORIZE_URL = "https://www.strava.com/oauth/authorize"


def build_authorize_url(
    client_id: str,
    *,
    redirect_uri: str = "http://localhost",
    scope: str = "activity:write,activity:read_all",
) -> str:
    """Return the browser URL to authorize Strava activity uploads."""
    query = urlencode(
        {
            "client_id": client_id.strip(),
            "response_type": "code",
            "redirect_uri": redirect_uri,
            "approval_prompt": "force",
            "scope": scope,
        }
    )
    return f"{AUTHORIZE_URL}?{query}"


def exchange_code(client_id: str, client_secret: str, code: str) -> dict:
    """Exchange a one-time OAuth authorization code for access + refresh tokens."""
    sess = requests.Session()
    sess.mount("https://", _SystemSSLAdapter())
    try:
        resp = sess.post(
            OAUTH_TOKEN_URL,
            data={
                "client_id": client_id.strip(),
                "client_secret": client_secret.strip(),
                "code": code.strip(),
                "grant_type": "authorization_code",
            },
            timeout=20.0,
        )
    except requests.RequestException as exc:
        raise StravaError(f"Strava code exchange failed: {exc}") from exc
    finally:
        sess.close()

    if resp.status_code >= 400:
        raise StravaError(f"Strava OAuth HTTP {resp.status_code}: {resp.text[:200]}")
    return resp.json()
