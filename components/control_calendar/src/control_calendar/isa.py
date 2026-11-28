"""OoS-8 ISA v1 lookup tables.

Every conversion the control unit makes goes through one of these fixed tables. The 256-entry
tables are built once at import by enumerating byte strings; nothing here runs on data values
at run time, and a value missing from a table is an error, never a default.
"""

from __future__ import annotations

_DIGITS = "0123456789ABCDEF"

# Every byte as its canonical bus string, "0x00".."0xFF" (table construction only).
BYTES: tuple[str, ...] = tuple(f"0x{h}{lo}" for h in _DIGITS for lo in _DIGITS)

# Any spelling the bus may carry ("0x0a", "0X0A", "0x0A") -> canonical "0x0A".
CANONICAL: dict[str, str] = {}
for _b in BYTES:
    for _spelling in (_b, _b.lower(), "0X" + _b[2:], "0x" + _b[2:].lower()):
        CANONICAL[_spelling] = _b

# Byte 0 -> (opcode nibble "0x6", register nibble "1"), by table rather than shift/mask.
SPLIT_BYTE0: dict[str, tuple[str, str]] = {b: ("0x" + b[2], b[3]) for b in BYTES}

OPCODES: tuple[str, ...] = tuple("0x" + d for d in _DIGITS)

MNEMONIC: dict[str, str] = {
    "0x0": "NOP", "0x1": "LDI", "0x2": "LD", "0x3": "ST",
    "0x4": "LDP", "0x5": "STP", "0x6": "ADD", "0x7": "SUB",
    "0x8": "CMP", "0x9": "JMP", "0xA": "JZ", "0xB": "JN",
    "0xC": "IN", "0xD": "OUT", "0xE": "DSK", "0xF": "HLT",
}  # fmt: skip

# Operand layout per opcode, for disassembly by template (no arithmetic).
DISASM: dict[str, str] = {
    "0x0": "NOP", "0x1": "LDI {RD},{B1}", "0x2": "LD {RD},{B1}", "0x3": "ST {RD},{B1}",
    "0x4": "LDP {RD},{RS}", "0x5": "STP {RD},{RS}", "0x6": "ADD {RD},{RS}",
    "0x7": "SUB {RD},{RS}", "0x8": "CMP {RD},{RS}", "0x9": "JMP {B1}", "0xA": "JZ {B1}",
    "0xB": "JN {B1}", "0xC": "IN {RD}", "0xD": "OUT {RD}", "0xE": "DSK {RD},{B1}", "0xF": "HLT",
}  # fmt: skip

# Register fields.
REG_BY_NIBBLE: dict[str, str] = {"0": "R0", "1": "R1", "2": "R2", "3": "R3"}
REG_BY_BYTE: dict[str, str] = {"0x00": "R0", "0x01": "R1", "0x02": "R2", "0x03": "R3"}
REG_ADDR: dict[str, str] = {"R0": "0x00", "R1": "0x01", "R2": "0x02", "R3": "0x03"}

PC_ADDR = "0x04"
SP_ADDR = "0x05"
FLAGS_ADDR = "0x06"
ONE = "0x01"
ZERO = "0x00"

# RAM 0x00..0x1F; 0x20..0x23 are devices; 0x30..0xFF is VRAM (the GPU's tile map, 16 x 13 tiles,
# mirrored to Google Sheets). 0x24..0x2F is unmapped.
VRAM_BASE = 0x30
RAM_ADDRS: tuple[str, ...] = BYTES[:32]
VRAM_ADDRS: tuple[str, ...] = BYTES[VRAM_BASE:]
MEMORY_MAP: dict[str, tuple[str, str]] = {a: ("ram", "rw") for a in RAM_ADDRS}
MEMORY_MAP.update(
    {
        "0x20": ("input", "r"),
        "0x21": ("output", "w"),
        "0x22": ("disk_sector", "rw"),
        "0x23": ("disk_data", "rw"),
    }
)
MEMORY_MAP.update({a: ("vram", "rw") for a in VRAM_ADDRS})

# FLAGS byte (bit0 Z, bit1 N, bit2 C, bit3 IRQ) <-> flag tuple (Z, N, C, IRQ).
FLAGS_DECODE: dict[str, tuple[bool, bool, bool, bool]] = {
    "0x00": (False, False, False, False), "0x01": (True, False, False, False),
    "0x02": (False, True, False, False), "0x03": (True, True, False, False),
    "0x04": (False, False, True, False), "0x05": (True, False, True, False),
    "0x06": (False, True, True, False), "0x07": (True, True, True, False),
    "0x08": (False, False, False, True), "0x09": (True, False, False, True),
    "0x0A": (False, True, False, True), "0x0B": (True, True, False, True),
    "0x0C": (False, False, True, True), "0x0D": (True, False, True, True),
    "0x0E": (False, True, True, True), "0x0F": (True, True, True, True),
}  # fmt: skip
FLAGS_ENCODE: dict[tuple[bool, bool, bool, bool], str] = {v: k for k, v in FLAGS_DECODE.items()}
FLAG_NAMES = ("Z", "N", "C", "IRQ")

# Decoder ROM geometry. Row = opcode -> 30-minute slot; column = (Z, N) -> day of the ROM week.
ROM_WEEK_START = "2001-01-01"
ROW_SLOT: dict[str, tuple[str, str]] = {
    "0x0": ("08:00", "08:30"), "0x1": ("08:30", "09:00"), "0x2": ("09:00", "09:30"),
    "0x3": ("09:30", "10:00"), "0x4": ("10:00", "10:30"), "0x5": ("10:30", "11:00"),
    "0x6": ("11:00", "11:30"), "0x7": ("11:30", "12:00"), "0x8": ("12:00", "12:30"),
    "0x9": ("12:30", "13:00"), "0xA": ("13:00", "13:30"), "0xB": ("13:30", "14:00"),
    "0xC": ("14:00", "14:30"), "0xD": ("14:30", "15:00"), "0xE": ("15:00", "15:30"),
    "0xF": ("15:30", "16:00"),
}  # fmt: skip
SLOT_OPCODE: dict[str, str] = {v[0]: k for k, v in ROW_SLOT.items()}

COLUMNS: tuple[dict, ...] = (
    {"col": 0, "day": "2001-01-01", "Z": False, "N": False},
    {"col": 1, "day": "2001-01-02", "Z": True, "N": False},
    {"col": 2, "day": "2001-01-03", "Z": False, "N": True},
    {"col": 3, "day": "2001-01-04", "Z": True, "N": True},
)
COLUMN_BY_FLAGS: dict[tuple[bool, bool], dict] = {(c["Z"], c["N"]): c for c in COLUMNS}
COLUMN_BY_DAY: dict[str, dict] = {c["day"]: c for c in COLUMNS}

LATCHES = ("A", "B", "Y")
ALU_OPS = ("ADD", "SUB", "CMP")


def canonical(value: object) -> str | None:
    """Canonical bus string for ``value``, or None if it is not a byte string."""
    if not isinstance(value, str):
        return None
    return CANONICAL.get(value.strip())


def flags_dict(flags: tuple[bool, bool, bool, bool]) -> dict[str, bool]:
    return dict(zip(FLAG_NAMES, flags, strict=True))


# PC incrementer: PC value k <-> date of occurrence k of the recurring "PC" event (committed table,
# generated once by scripts/build_pc_table.py). No date arithmetic at run time.
def _load_pc_table() -> dict:
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "pc_table.json"
    return json.loads(path.read_text(encoding="utf-8"))


PC_TABLE = _load_pc_table()
PC_EVENT: dict[str, str] = PC_TABLE["event"]
PC_OCCURRENCE: dict[str, str] = PC_TABLE["occurrence_date"]  # "0x06" -> "2001-02-07"
PC_BY_DATE: dict[str, str] = {d: pc for pc, d in PC_OCCURRENCE.items()}
if tuple(PC_OCCURRENCE) != BYTES or len(PC_BY_DATE) != 256:
    raise RuntimeError("pc_table.json must map 0x00..0xFF to 256 distinct dates")
