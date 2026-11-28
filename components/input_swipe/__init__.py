"""Dual-pane Tinder + Instagram Reels screen-capture swipe input service (OOS-8)."""

from __future__ import annotations

from .capture import (
    BYTE_TO_DIRECTION,
    DIRECTION_TO_BYTE,
    CaptureConfig,
    DragEvent,
    SwipeCaptureManager,
    classify_drag,
    compute_visual_diff,
)
from .server import SwipeInputService, create_app, main

__all__ = [
    "BYTE_TO_DIRECTION",
    "DIRECTION_TO_BYTE",
    "CaptureConfig",
    "DragEvent",
    "SwipeCaptureManager",
    "SwipeInputService",
    "classify_drag",
    "compute_visual_diff",
    "create_app",
    "main",
]
