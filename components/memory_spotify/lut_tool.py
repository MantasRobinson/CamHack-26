#!/usr/bin/env python3
"""
lut_tool.py — LUT Track Swapper Utility for OOS-8 Spotify Memory

Lists or swaps the 16 nibble track URIs (0x0..0xF) in lut.json while rejecting
duplicate track assignments so inverse byte decoding always stays bijective.

Usage:
  python lut_tool.py --list
  python lut_tool.py --list --no-fetch
  python lut_tool.py --set 0xF "https://open.spotify.com/track/2takcwOaAZWiXQijPHIx7B"
  python lut_tool.py --from-playlist "https://open.spotify.com/playlist/..."
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib import error, request

from oos8_asm import refresh_access_token_from_env

LUT_PATH = Path(__file__).with_name("lut.json")
_TRACK_ID_RE = re.compile(r"^[A-Za-z0-9]{22}$")
_SPOTIFY_URL_RE = re.compile(
    r"^https?://open\.spotify\.com/(?:intl-[A-Za-z0-9-]+/)?track/([A-Za-z0-9]{22})(?:[/?#].*)?$"
)
_PLAYLIST_URL_RE = re.compile(
    r"^https?://open\.spotify\.com/(?:intl-[A-Za-z0-9-]+/)?playlist/([A-Za-z0-9]{22})(?:[/?#].*)?$"
)


def parse_nibble(raw: str | int) -> int:
    """Parse a hex nibble (0x0..0xF, 0..15, or a..f) into an integer 0..15."""
    if isinstance(raw, bool):
        raise ValueError(f"Invalid nibble {raw!r}; expected 0x0..0xF")
    if isinstance(raw, int):
        val = raw
    else:
        token = raw.strip()
        try:
            if len(token) == 1 and token.lower() in "abcdef":
                val = int(token, 16)
            else:
                val = int(token, 0)
        except ValueError as exc:
            raise ValueError(f"Invalid nibble {raw!r}; expected 0x0..0xF") from exc
    if not 0 <= val <= 15:
        raise ValueError(f"Nibble {raw!r} out of range (expected 0x0..0xF)")
    return val


def parse_track_uri(raw: str) -> str:
    """Normalize a Spotify track URI or open.spotify.com track URL to spotify:track:<id>."""
    token = raw.strip()
    if token.startswith("spotify:track:"):
        track_id = token.split(":", 2)[2]
        if _TRACK_ID_RE.match(track_id):
            return f"spotify:track:{track_id}"
        raise ValueError(f"Invalid Spotify track URI: {raw!r}")

    match = _SPOTIFY_URL_RE.match(token)
    if match:
        return f"spotify:track:{match.group(1)}"

    raise ValueError(
        f"Unsupported track reference {raw!r}; expected spotify:track:<id> or "
        "https://open.spotify.com/track/<id>"
    )


def parse_playlist_id(raw: str) -> str:
    """Normalize a Spotify playlist URL, URI, or bare 22-char ID to its playlist ID."""
    token = raw.strip()
    if _TRACK_ID_RE.match(token):
        return token
    if token.startswith("spotify:playlist:"):
        pid = token.split(":", 2)[2]
        if _TRACK_ID_RE.match(pid):
            return pid
        raise ValueError(f"Invalid Spotify playlist URI: {raw!r}")
    match = _PLAYLIST_URL_RE.match(token)
    if match:
        return match.group(1)
    raise ValueError(
        f"Unsupported playlist reference {raw!r}; expected a 22-char ID, "
        "spotify:playlist:<id>, or https://open.spotify.com/playlist/<id>"
    )


def extract_lut_from_playlist_items(payload: dict[str, Any]) -> list[str]:
    """Extract the first 16 distinct spotify:track:<id> URIs from a /items response."""
    uris: list[str] = []
    seen: set[str] = set()
    for entry in payload.get("items", []):
        if not isinstance(entry, dict):
            continue
        item = entry.get("item") or entry.get("track") or {}
        if not isinstance(item, dict):
            continue
        raw_uri = str(item.get("uri") or "").strip()
        if not raw_uri.startswith("spotify:track:"):
            continue
        track_id = raw_uri.split(":", 2)[2]
        if not _TRACK_ID_RE.match(track_id):
            continue
        canonical = f"spotify:track:{track_id}"
        if canonical in seen:
            continue
        seen.add(canonical)
        uris.append(canonical)
        if len(uris) == 16:
            break

    if len(uris) < 16:
        raise ValueError(
            f"Playlist only has {len(uris)} unique Spotify track(s); need at least 16 distinct "
            "tracks (local files, episodes, and duplicates are skipped)."
        )
    return uris


def fetch_playlist_items(playlist_id: str, token: str) -> dict[str, Any]:
    """Fetch playlist items via Spotify 2026 GET /v1/playlists/{id}/items endpoint."""
    req = request.Request(
        f"https://api.spotify.com/v1/playlists/{playlist_id}/items?limit=100&offset=0",
        method="GET",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        retry_after = exc.headers.get("Retry-After") if exc.headers else None
        body_detail = ""
        try:
            raw_err = exc.read().decode("utf-8", errors="replace").strip()
            if raw_err:
                body_detail = f" Detail: {raw_err[:240]}"
        except Exception:
            pass
        hints = {
            401: "Token expired or invalid — re-run `python get_spotify_token.py`.",
            403: "Access forbidden — make sure your account owns this playlist in Spotify Dev Mode.",
            404: "Playlist not found — verify the playlist URL/ID is correct and accessible.",
            429: (
                f"Rate limited / quota exceeded (Retry-After={retry_after or 'unknown'}s). "
                "Pause /player polling or wait for cooldown."
            ),
        }
        hint = hints.get(exc.code, f"Spotify API returned HTTP {exc.code}.")
        raise RuntimeError(f"Failed to read playlist {playlist_id}: {hint}{body_detail}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"Network error contacting Spotify API: {exc.reason}") from exc


def set_lut_from_playlist(
    playlist_ref: str, token: str, lut_path: Path = LUT_PATH
) -> list[str]:
    """Populate lut.json with the first 16 unique tracks from a Spotify playlist."""
    pid = parse_playlist_id(playlist_ref)
    payload = fetch_playlist_items(pid, token)
    uris = extract_lut_from_playlist_items(payload)
    save_lut(uris, lut_path)
    return uris


def load_lut(lut_path: Path = LUT_PATH) -> list[str]:
    """Load and validate the 16-entry LUT from JSON."""
    data = json.loads(lut_path.read_text(encoding="utf-8"))
    if not isinstance(data, list) or len(data) != 16:
        raise ValueError(f"{lut_path} must contain a JSON array of 16 track URIs")
    return [str(uri).strip() for uri in data]


def save_lut(lut: list[str], lut_path: Path = LUT_PATH) -> None:
    """Persist the 16-entry LUT cleanly to JSON."""
    if len(lut) != 16:
        raise ValueError(f"LUT must have 16 entries, got {len(lut)}")
    lut_path.write_text(json.dumps(lut, indent=2) + "\n", encoding="utf-8")


def set_lut_entry(
    nibble: int | str, track_ref: str, lut_path: Path = LUT_PATH
) -> list[str]:
    """Update a single nibble in lut.json, rejecting duplicate track URIs across nibbles."""
    idx = parse_nibble(nibble)
    uri = parse_track_uri(track_ref)
    lut = load_lut(lut_path)

    for other_idx, existing_uri in enumerate(lut):
        if other_idx != idx and existing_uri == uri:
            raise ValueError(
                f"Duplicate track rejected: {uri} is already assigned to nibble 0x{other_idx:X}"
            )

    lut[idx] = uri
    save_lut(lut, lut_path)
    return lut


def fetch_track_name(track_id: str, token: str) -> str | None:
    """Fetch a single track's title and primary artist via GET /v1/tracks/{id}."""
    req = request.Request(
        f"https://api.spotify.com/v1/tracks/{track_id}",
        method="GET",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with request.urlopen(req, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (error.HTTPError, error.URLError, TimeoutError, ValueError):
        return None
    name = payload.get("name")
    artists = ", ".join(a.get("name", "") for a in payload.get("artists", []) if a.get("name"))
    if name and artists:
        return f"{name} — {artists}"
    return str(name) if name else None


def _try_get_token(explicit_token: str | None) -> str | None:
    if explicit_token:
        return explicit_token.strip()
    try:
        return refresh_access_token_from_env()
    except Exception:
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OOS-8 Spotify LUT Track Swapper")
    parser.add_argument("--list", action="store_true", help="List all 16 nibble URIs")
    parser.add_argument(
        "--set",
        nargs=2,
        metavar=("NIBBLE", "TRACK_URL_OR_URI"),
        help="Assign a Spotify track URL or URI to nibble 0x0..0xF",
    )
    parser.add_argument(
        "--from-playlist",
        metavar="PLAYLIST_URL_OR_ID",
        help="Populate lut.json with the first 16 unique tracks from a Spotify playlist",
    )
    parser.add_argument("--lut", type=Path, default=LUT_PATH, help="Path to lut.json")
    parser.add_argument("--token", help="Optional Spotify Bearer token for Spotify API calls")
    parser.add_argument(
        "--no-fetch",
        action="store_true",
        help="Skip fetching track names from Spotify during --list",
    )
    args = parser.parse_args(argv)

    if not args.list and not args.set and not args.from_playlist:
        args.list = True

    if args.from_playlist:
        token = _try_get_token(args.token)
        if not token:
            print(
                "Error: No Spotify OAuth token available. Populate .env or pass --token.",
                file=sys.stderr,
            )
            return 1
        try:
            updated = set_lut_from_playlist(args.from_playlist, token, lut_path=args.lut)
        except (ValueError, RuntimeError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(f"Updated {args.lut} with 16 unique tracks from playlist:")
        for idx, uri in enumerate(updated):
            track_id = uri.rsplit(":", 1)[-1]
            label = None if args.no_fetch else fetch_track_name(track_id, token)
            suffix = f"  ({label})" if label else ""
            print(f"  0x{idx:X}  {uri}{suffix}")
        print("\nNext: restart .\\start_mem.ps1 and run POST /mem/init (or click Init / Zero RAM).")

    if args.set:
        nibble_raw, track_raw = args.set
        try:
            idx = parse_nibble(nibble_raw)
            updated = set_lut_entry(idx, track_raw, lut_path=args.lut)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        print(f"Updated nibble 0x{idx:X} -> {updated[idx]} in {args.lut}")

    if args.list:
        lut = load_lut(args.lut)
        token = None if args.no_fetch else _try_get_token(args.token)
        for idx, uri in enumerate(lut):
            track_id = uri.rsplit(":", 1)[-1]
            label = fetch_track_name(track_id, token) if token else None
            suffix = f"  ({label})" if label else ""
            print(f"0x{idx:X}  {uri}{suffix}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
