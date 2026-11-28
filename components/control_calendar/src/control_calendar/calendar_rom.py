"""Google Calendar as the Decoder ROM, instruction register and logic-analyser trace.

Two backends share one small interface: ``GoogleCalendar`` (the real API, OAuth desktop flow) and
``FakeCalendar`` (in memory, for tests and for running without credentials). ``CalendarROM`` is
everything the control unit does with them.
"""

from __future__ import annotations

import itertools
import re
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from . import isa
from .microcode import MicrocodeError, MicroOp, description_lines, parse_program

SCOPES = ["https://www.googleapis.com/auth/calendar"]
ROM_NAME = "OoS-8 Decoder ROM"
IR_NAME = "OoS-8 IR"
TRACE_NAME = "OoS-8 Trace"
PC_NAME = "OoS-8 PC"


class CalendarError(RuntimeError):
    pass


class DecodeFailed(RuntimeError):
    pass


def rfc3339(day: str, hhmm: str) -> str:
    return f"{day}T{hhmm}:00Z"


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def minute_key(value: str) -> str:
    """Normalise an RFC 3339 time to "YYYY-MM-DDTHH:MM" in UTC (transcoding only)."""
    return parse_time(value).strftime("%Y-%m-%dT%H:%M")


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# ---- backends ------------------------------------------------------------------------------


class FakeCalendar:
    """In-memory stand-in with the same semantics the CU relies on (overlap-window lists)."""

    kind = "fake"

    def __init__(self) -> None:
        self._cals: dict[str, dict] = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self.calls: list[str] = []

    def find_calendar(self, summary: str) -> str | None:
        return next((cid for cid, c in self._cals.items() if c["summary"] == summary), None)

    def create_calendar(self, summary: str) -> str:
        with self._lock:
            cid = f"fake-cal-{next(self._ids)}@fake"
            self._cals[cid] = {"summary": summary, "timeZone": "UTC", "events": {}}
            return cid

    def list_events(self, cal_id: str, time_min: str, time_max: str) -> list[dict]:
        self.calls.append("list")
        lo, hi = parse_time(time_min), parse_time(time_max)
        with self._lock:
            evs = [
                dict(e)
                for e in self._cals[cal_id]["events"].values()
                if "recurrence" not in e  # recurring events are read via instances()
                and parse_time(e["start"]["dateTime"]) < hi
                and parse_time(e["end"]["dateTime"]) > lo
            ]
        return sorted(evs, key=lambda e: parse_time(e["start"]["dateTime"]))

    def list_masters(self, cal_id: str) -> list[dict]:
        with self._lock:
            return [dict(e) for e in self._cals[cal_id]["events"].values() if "recurrence" in e]

    def instances(self, cal_id: str, event_id: str, time_min: str, max_results: int = 1):
        """Expand a FREQ=DAILY;COUNT=n event like Google does (the fake may do date maths)."""
        self.calls.append("instances")
        with self._lock:
            ev = dict(self._cals[cal_id]["events"][event_id])
        count = int(re.search(r"COUNT=(\d+)", ev["recurrence"][0]).group(1))
        start, end = parse_time(ev["start"]["dateTime"]), parse_time(ev["end"]["dateTime"])
        lo, out = parse_time(time_min), []
        for k in range(count):
            s, e = start + timedelta(days=k), end + timedelta(days=k)
            if e >= lo:  # Google: timeMin is a lower bound on the instance's end time
                out.append(
                    {
                        "id": f"{event_id}_{s:%Y%m%dT%H%M%SZ}",
                        "recurringEventId": event_id,
                        "summary": ev.get("summary"),
                        "start": {"dateTime": iso(s)},
                        "end": {"dateTime": iso(e)},
                    }
                )
            if len(out) == max_results:
                break
        return out

    def insert_event(self, cal_id: str, body: dict) -> dict:
        self.calls.append("insert")
        with self._lock:
            ev = {**body, "id": f"ev{next(self._ids)}"}
            self._cals[cal_id]["events"][ev["id"]] = ev
            return dict(ev)

    def patch_event(self, cal_id: str, event_id: str, body: dict) -> dict:
        self.calls.append("patch")
        with self._lock:
            ev = self._cals[cal_id]["events"].get(event_id)
            if ev is None:
                raise CalendarError(f"no event {event_id}")
            ev.update(body)
            return dict(ev)

    def delete_event(self, cal_id: str, event_id: str) -> None:
        with self._lock:
            self._cals[cal_id]["events"].pop(event_id, None)

    def edit_description(self, cal_id: str, event_id: str, description: str) -> None:
        """Test hook: change a cell the way a human would in the Calendar UI."""
        self._cals[cal_id]["events"][event_id]["description"] = description


class GoogleCalendar:
    """Real Google Calendar API v3. All calls are serialised (the client is not thread-safe)."""

    kind = "ok"

    def __init__(self, credentials_path, token_path, max_retries: int = 6) -> None:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build

        try:  # use the OS certificate store (venue / corporate TLS proxies), as alu_maps does
            import truststore

            truststore.inject_into_ssl()
        except ImportError:
            pass
        creds = None
        if token_path.exists():
            creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
        if not creds or not creds.valid:
            if creds and creds.expired and creds.refresh_token:
                creds.refresh(Request())
            else:
                if not credentials_path.exists():
                    raise CalendarError(f"missing {credentials_path}")
                flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), SCOPES)
                creds = flow.run_local_server(port=0)
            token_path.write_text(creds.to_json(), encoding="utf-8")
        self._svc = build("calendar", "v3", credentials=creds, cache_discovery=False)
        self._lock = threading.Lock()
        self._max_retries = max_retries
        self.calls: list[str] = []

    def _run(self, name: str, request):
        from googleapiclient.errors import HttpError

        delay_s = 1.0
        for attempt in range(self._max_retries):
            try:
                with self._lock:
                    self.calls.append(name)
                    return request.execute()
            except HttpError as exc:
                status = exc.resp.status
                retryable = status == 429 or (status == 403 and b"ateLimit" in (exc.content or b""))
                if not retryable or attempt == self._max_retries - 1:
                    raise CalendarError(f"{name}: HTTP {status}: {exc}") from exc
                time.sleep(delay_s)
                delay_s *= 2
            except OSError as exc:
                if attempt == self._max_retries - 1:
                    raise CalendarError(f"{name}: {exc}") from exc
                time.sleep(delay_s)
                delay_s *= 2
        raise CalendarError(f"{name}: retries exhausted")

    def find_calendar(self, summary: str) -> str | None:
        page = None
        while True:
            resp = self._run("calendarList", self._svc.calendarList().list(pageToken=page))
            for c in resp.get("items", []):
                if c.get("summary") == summary:
                    return c["id"]
            page = resp.get("nextPageToken")
            if not page:
                return None

    def create_calendar(self, summary: str) -> str:
        body = {"summary": summary, "timeZone": "UTC"}
        return self._run("calendars.insert", self._svc.calendars().insert(body=body))["id"]

    def list_events(self, cal_id: str, time_min: str, time_max: str) -> list[dict]:
        items, page = [], None
        while True:
            req = self._svc.events().list(
                calendarId=cal_id,
                timeMin=time_min,
                timeMax=time_max,
                singleEvents=True,
                orderBy="startTime",
                timeZone="UTC",
                maxResults=250,
                pageToken=page,
            )
            resp = self._run("list", req)
            items += resp.get("items", [])
            page = resp.get("nextPageToken")
            if not page:
                return items

    def insert_event(self, cal_id: str, body: dict) -> dict:
        return self._run("insert", self._svc.events().insert(calendarId=cal_id, body=body))

    def patch_event(self, cal_id: str, event_id: str, body: dict) -> dict:
        req = self._svc.events().patch(calendarId=cal_id, eventId=event_id, body=body)
        return self._run("patch", req)

    def list_masters(self, cal_id: str) -> list[dict]:
        req = self._svc.events().list(calendarId=cal_id, singleEvents=False, maxResults=250)
        return [e for e in self._run("list", req).get("items", []) if "recurrence" in e]

    def instances(self, cal_id: str, event_id: str, time_min: str, max_results: int = 1):
        req = self._svc.events().instances(
            calendarId=cal_id,
            eventId=event_id,
            timeMin=time_min,
            maxResults=max_results,
            timeZone="UTC",
        )
        return self._run("instances", req).get("items", [])[:max_results]

    def delete_event(self, cal_id: str, event_id: str) -> None:
        self._run("delete", self._svc.events().delete(calendarId=cal_id, eventId=event_id))


# ---- the ROM -------------------------------------------------------------------------------


@dataclass(frozen=True)
class Cell:
    opcode: str
    col: int
    date: str
    time: str
    title: str
    microcode: tuple[MicroOp, ...]
    color: str | None


def cell_window(opcode: str, col: int) -> tuple[str, str, str, str]:
    """(day, start hh:mm, timeMin, timeMax) for a cell, by table."""
    day = isa.COLUMNS[col]["day"]
    start, end = isa.ROW_SLOT[opcode]
    return day, start, rfc3339(day, start), rfc3339(day, end)


class CalendarROM:
    def __init__(self, backend, ids: dict) -> None:
        self.backend = backend
        self.ids = ids

    @property
    def kind(self) -> str:
        return self.backend.kind

    def read_cell(self, opcode: str, col: int) -> Cell:
        """One events.list on the cell's 30-minute window. Exactly one event must start there."""
        day, start, tmin, tmax = cell_window(opcode, col)
        try:
            events = self.backend.list_events(self.ids["rom"], tmin, tmax)
        except CalendarError as exc:
            raise DecodeFailed(f"cell {opcode}/{day}: {exc}") from exc
        hits = [
            e
            for e in events
            if "dateTime" in e.get("start", {}) and minute_key(e["start"]["dateTime"]) == tmin[:16]
        ]
        if len(hits) != 1:
            raise DecodeFailed(f"cell {opcode}/{day} {start}: {len(hits)} events (need 1)")
        ev = hits[0]
        try:
            program = tuple(parse_program(ev.get("description")))
        except MicrocodeError as exc:
            raise DecodeFailed(f"cell {opcode}/{day} {start}: {exc}") from exc
        return Cell(opcode, col, day, start, ev.get("summary", ""), program, ev.get("colorId"))

    def read_grid(self) -> list[dict]:
        """All 64 cells in one list call over the ROM week (for GET /decoder)."""
        events = self.backend.list_events(
            self.ids["rom"], rfc3339(isa.COLUMNS[0]["day"], "00:00"), rfc3339("2001-01-05", "00:00")
        )
        found: dict[tuple[str, int], dict] = {}
        for e in events:
            key = minute_key(e["start"].get("dateTime", "2000-01-01T00:00:00Z"))
            column = isa.COLUMN_BY_DAY.get(key[:10])
            opcode = isa.SLOT_OPCODE.get(key[11:])
            if column is not None and opcode is not None:
                found.setdefault((opcode, column["col"]), e)
        cells = []
        for opcode in isa.OPCODES:
            for column in isa.COLUMNS:
                e = found.get((opcode, column["col"]))
                cells.append(
                    {
                        "opcode": opcode,
                        "col": column["col"],
                        "title": e.get("summary") if e else None,
                        "microcode": description_lines(e.get("description")) if e else [],
                        "color": e.get("colorId") if e else None,
                    }
                )
        return cells

    def patch_ir(self, cell_opcode: str, col: int, summary: str, description: str) -> None:
        _day, _start, tmin, tmax = cell_window(cell_opcode, col)
        body = {
            "summary": summary,
            "description": description,
            "start": {"dateTime": tmin, "timeZone": "UTC"},
            "end": {"dateTime": tmax, "timeZone": "UTC"},
        }
        self.backend.patch_event(self.ids["ir"], self.ids["ir_event"], body)

    def trace_insert(self, start: datetime, summary: str, description: str, color: str | None):
        body = {
            "summary": summary,
            "description": description,
            "start": {"dateTime": iso(start), "timeZone": "UTC"},
            "end": {"dateTime": iso(start + timedelta(minutes=1)), "timeZone": "UTC"},
        }
        if color:
            body["colorId"] = color
        return self.backend.insert_event(self.ids["trace"], body)["id"]

    def trace_patch(self, event_id: str, end: datetime, summary: str, description: str) -> None:
        body = {
            "summary": summary,
            "description": description,
            "end": {"dateTime": iso(end), "timeZone": "UTC"},
        }
        self.backend.patch_event(self.ids["trace"], event_id, body)

    def next_pc(self, pc: str) -> tuple[str | None, str | None]:
        """PC incrementer: ask Google's recurrence engine for the occurrence after PC's.

        Returns (next PC, its occurrence date); (None, None) when there is no next occurrence.
        """
        day = isa.PC_OCCURRENCE[pc]
        after = f"{day}T{isa.PC_EVENT['ends_at']}:01Z"  # just after occurrence PC ends
        items = self.backend.instances(self.ids["pc"], self.ids["pc_event"], after, 1)
        if not items:
            return None, None
        nxt_day = minute_key(items[0]["start"]["dateTime"])[:10]
        nxt = isa.PC_BY_DATE.get(nxt_day)
        if nxt is None:
            raise CalendarError(f"PC occurrence {nxt_day} is not in pc_table.json")
        return nxt, nxt_day

    def last_trace_end(self, since_day: str) -> datetime | None:
        """End of the latest trace event (used once at start-up to pick the next run's day)."""
        events = self.backend.list_events(
            self.ids["trace"], rfc3339(since_day, "00:00"), rfc3339("2002-01-01", "00:00")
        )
        ends = [parse_time(e["end"]["dateTime"]) for e in events if "dateTime" in e.get("end", {})]
        return max(ends) if ends else None
