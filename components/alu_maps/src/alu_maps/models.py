"""Bus frames, ALU detail and errors (contract v2, docs/interfaces/alu.md)."""

from dataclasses import dataclass, field
from typing import ClassVar, Literal

from pydantic import BaseModel, Field

HEX = r"^0x[0-9A-Fa-f]{2}$"

Op = Literal["ADD", "SUB", "CMP"]
SyncMode = Literal["SYNC", "ASYNC"]
Backend = Literal["google", "osrm", "tape", "fake"]
BACKEND_LABEL = {
    "google": "Google Maps",
    "osrm": "OSRM (not Google)",
    "tape": "tape",
    "fake": "fake",
}


class AluError(Exception):
    """An error that maps to one HTTP status and contract error code."""

    STATUS: ClassVar[dict[str, int]] = {
        "BUSY": 409,
        "BAD_INPUT": 422,
        "NOT_CALIBRATED": 503,
        "MAPS_BLOCKED": 503,
        "MAPS_PAYLOAD_UNREADABLE": 503,
        "MAPS_TIMEOUT": 504,
        "AMBIGUOUS": 500,
        "ROUTE_REJECTED": 500,
        "DESYNC": 500,
    }

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status = self.STATUS[code]


@dataclass
class Reading:
    """One window's reading of one route, straight from Maps (no interpretation)."""

    url: str
    distance_m: float  # exact metres from the payload; 0.0 only for the detected zero state
    displayed_text: str  # e.g. "8.0 km"; "" for the zero state
    heading_text: str
    roads: list[str]
    tz_warning: bool
    zero: bool
    latency_ms: int
    stale_retries: int = 0
    stale_suspected: bool = False
    raw: dict = field(default_factory=dict)


class Flags(BaseModel):
    Z: bool = False
    N: bool = False
    C: bool = False
    IRQ: bool = False


class Timestamps(BaseModel):
    dispatched: int = 0
    completed: int = 0
    skew_ms: int = 0


class Endpoint(BaseModel):
    side: Literal["W", "E", "S"]
    index: int


class AluDetail(BaseModel):
    backend: Backend
    backend_label: str
    url: str
    origin: Endpoint
    destination: Endpoint
    distance_m_a: float
    distance_m_b: float | None
    displayed_text: str
    units: int
    residual_m: float
    heading_text: str
    roads: list[str]
    tz_warning: bool
    latency_ms_a: int
    latency_ms_b: int | None
    stale_retries: int
    desync_retries: int
    stale_suspected: bool


class AluRequest(BaseModel):
    cycle_id: int = Field(ge=0)
    bus_type: str = "CTRL"
    src: str
    dst: str = "MAPS_ALU"
    op: Op
    addr: str = Field(default="0x00", pattern=HEX)
    data: str = Field(pattern=HEX)
    data_b: str = Field(pattern=HEX)
    sync_mode: SyncMode = "SYNC"
    flags: dict = Field(default_factory=dict)
    timestamps_ms: dict = Field(default_factory=dict)


class AluResponse(BaseModel):
    cycle_id: int
    bus_type: str = "DATA"
    src: str = "MAPS_ALU"
    dst: str
    op: str
    addr: str
    data: str | None
    flags: Flags
    sync_mode: str
    timestamps_ms: Timestamps
    error: dict | None = None
    replay: bool
    alu: AluDetail | None = None
