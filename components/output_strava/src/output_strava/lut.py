"""Static 256-byte lookup tables for Cambridge GPX digit polylines."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

_LUT_PATH = Path(__file__).resolve().with_name("data") / "glyph_lut.json"


@lru_cache(maxsize=1)
def load_lut() -> dict[str, dict]:
    """Load the precomputed 256-entry Cambridge glyph LUT from disk."""
    return json.loads(_LUT_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _index_tables() -> tuple[dict[str, str], dict[str, str]]:
    lut = load_lut()
    hex_map: dict[str, str] = {}
    dec_map: dict[str, str] = {}
    for hex_key, entry in lut.items():
        hex_map[hex_key.lower()] = hex_key
        dec_map[entry["decimal"]] = hex_key
    return hex_map, dec_map


def normalize_hex_byte(value: str) -> str:
    """Validate and canonicalize an 8-bit hex string ('0x00'..'0xFF') by table lookup."""
    if not isinstance(value, str):
        raise ValueError("data must be an 8-bit hex string like '0x7B'")
    cleaned = value.strip().lower()
    hex_map, _ = _index_tables()
    canonical = hex_map.get(cleaned)
    if canonical is None:
        raise ValueError(f"invalid 8-bit hex value {value!r}; expected '0x00'..'0xFF'")
    return canonical


def resolve_byte_input(value: str) -> str:
    """Resolve either an 8-bit hex string ('0x7B') or decimal ('123') via LUT lookup."""
    if not isinstance(value, str):
        raise ValueError("value must be a string in '0x00'..'0xFF' or '0'..'255'")
    cleaned = value.strip()
    hex_map, dec_map = _index_tables()
    if cleaned.lower() in hex_map:
        return hex_map[cleaned.lower()]
    if cleaned in dec_map:
        return dec_map[cleaned]
    raise ValueError(f"unsupported byte value {value!r}; expected '0x00'..'0xFF' or '0'..'255'")


def lookup_glyph(data_hex: str) -> dict:
    """Look up precomputed Cambridge route geometry for an 8-bit hex value."""
    canonical = normalize_hex_byte(data_hex)
    return load_lut()[canonical]
