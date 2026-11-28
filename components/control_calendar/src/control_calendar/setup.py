"""Build the three calendars from microcode.yaml. Idempotent: safe to rerun.

Cells are matched by start time; a matching cell is patched only if it differs, missing cells are
inserted and stray events in the ROM week are deleted, so the grid is always exactly 64 events.
"""

from __future__ import annotations

from . import isa
from .calendar_rom import (
    IR_NAME,
    PC_NAME,
    ROM_NAME,
    TRACE_NAME,
    cell_window,
    minute_key,
    rfc3339,
)
from .microcode import CellSpec, build_cells


def _ensure_calendar(backend, name: str, log) -> str:
    cid = backend.find_calendar(name)
    if cid is None:
        cid = backend.create_calendar(name)
        log(f"created calendar {name!r}")
    return cid


def _start_key(event: dict) -> str | None:
    value = event.get("start", {}).get("dateTime")
    return minute_key(value) if value else None


def _ensure_pc_event(backend, cal_id: str, log) -> str:
    """Exactly one recurring "PC" event: FREQ=DAILY;COUNT=256 from 2001-02-01 09:00 UTC."""
    spec = isa.PC_EVENT
    keep = None
    for ev in backend.list_masters(cal_id):
        ok = (
            ev.get("summary") == spec["summary"]
            and ev.get("recurrence") == [spec["rrule"]]
            and minute_key(ev["start"]["dateTime"]) == spec["start"][:16]
            and minute_key(ev["end"]["dateTime"]) == spec["end"][:16]
        )
        if ok and keep is None:
            keep = ev["id"]
        else:
            backend.delete_event(cal_id, ev["id"])
    if keep is None:
        body = {
            "summary": spec["summary"],
            "description": "PC incrementer: occurrence k is PC value k (pc_table.json).",
            "start": {"dateTime": spec["start"], "timeZone": "UTC"},
            "end": {"dateTime": spec["end"], "timeZone": "UTC"},
            "recurrence": [spec["rrule"]],
            "colorId": "5",
        }
        keep = backend.insert_event(cal_id, body)["id"]
        log("created recurring PC event (256 daily occurrences)")
    return keep


def setup_calendars(backend, cells: list[CellSpec] | None = None, log=print) -> dict:
    cells = cells if cells is not None else build_cells()
    ids = {
        "rom": _ensure_calendar(backend, ROM_NAME, log),
        "ir": _ensure_calendar(backend, IR_NAME, log),
        "trace": _ensure_calendar(backend, TRACE_NAME, log),
        "pc": _ensure_calendar(backend, PC_NAME, log),
    }
    ids["pc_event"] = _ensure_pc_event(backend, ids["pc"], log)

    week = backend.list_events(
        ids["rom"], rfc3339(isa.COLUMNS[0]["day"], "00:00"), rfc3339("2001-01-08", "00:00")
    )
    by_start: dict[str, list[dict]] = {}
    for e in week:
        by_start.setdefault(_start_key(e) or "", []).append(e)

    inserted = patched = deleted = 0
    wanted = set()
    for c in cells:
        _day, _start, tmin, tmax = cell_window(c.opcode, c.col)
        key = tmin[:16]
        wanted.add(key)
        body = {
            "summary": c.title,
            "description": "\n".join(c.micro),
            "colorId": c.color,
            "start": {"dateTime": tmin, "timeZone": "UTC"},
            "end": {"dateTime": tmax, "timeZone": "UTC"},
        }
        existing = by_start.get(key, [])
        for extra in existing[1:]:
            backend.delete_event(ids["rom"], extra["id"])
            deleted += 1
        if not existing:
            backend.insert_event(ids["rom"], body)
            inserted += 1
            continue
        ev = existing[0]
        same = (
            ev.get("summary") == body["summary"]
            and (ev.get("description") or "") == body["description"]
            and ev.get("colorId") == body["colorId"]
            and minute_key(ev["end"]["dateTime"]) == tmax[:16]
        )
        if not same:
            backend.patch_event(ids["rom"], ev["id"], body)
            patched += 1
    for key, evs in by_start.items():
        if key not in wanted:
            for e in evs:
                backend.delete_event(ids["rom"], e["id"])
                deleted += 1

    # IR: exactly one event, parked on the NOP / Z0N0 cell until the first decode.
    ir_events = backend.list_events(ids["ir"], "2000-01-01T00:00:00Z", "2002-01-01T00:00:00Z")
    for extra in ir_events[1:]:
        backend.delete_event(ids["ir"], extra["id"])
    if ir_events:
        ids["ir_event"] = ir_events[0]["id"]
    else:
        _d, _s, tmin, tmax = cell_window("0x0", 0)
        ev = backend.insert_event(
            ids["ir"],
            {
                "summary": "IR (idle)",
                "description": "Instruction register: moved onto the cell being decoded.",
                "colorId": "11",
                "start": {"dateTime": tmin, "timeZone": "UTC"},
                "end": {"dateTime": tmax, "timeZone": "UTC"},
            },
        )
        ids["ir_event"] = ev["id"]

    log(f"ROM grid: {inserted} inserted, {patched} patched, {deleted} deleted, 64 cells")
    return ids
