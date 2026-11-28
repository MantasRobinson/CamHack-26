"""The control unit's sequencer: fetch, decode from Calendar, execute micro-ops, retire.

The CU is a small interpreter with one handler per micro-op. Which micro-ops run, and in which
order, always comes from the Calendar cell. Our code only routes bytes through lookup tables;
the only arithmetic here is on timing telemetry (timestamps, latencies, counters).
"""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from . import isa
from .calendar_rom import CalendarError, CalendarROM, DecodeFailed, iso
from .errors import CuError
from .microcode import MicroOp
from .programs import load_words

Emit = Callable[[str, dict], None]


@dataclass
class Ctx:
    cycle_id: int
    sync_mode: str
    pc: str = ""
    flags: tuple[bool, bool, bool, bool] = (False, False, False, False)
    word: tuple[str, str] = ("", "")
    fields: dict = field(default_factory=dict)
    latches: dict[str, str] = field(default_factory=dict)
    f: dict[str, bool] = field(default_factory=dict)
    pc_next: str | None = None
    written: str | None = None
    halted: bool = False
    timings: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)  # extra fields for the current micro message


def decode_fields(word: tuple[str, str]) -> dict:
    """Instruction word -> fields, entirely by table."""
    b0, b1 = word
    opcode, rnib = isa.SPLIT_BYTE0[b0]
    rd = isa.REG_BY_NIBBLE.get(rnib)
    rs = isa.REG_BY_BYTE.get(b1)
    disasm = isa.DISASM[opcode].format(RD=rd or f"R?{rnib}", RS=rs or f"R?{b1}", B1=b1)
    return {
        "opcode": opcode,
        "mnemonic": isa.MNEMONIC[opcode],
        "RD": rd,
        "RS": rs,
        "B1": b1,
        "rnib": rnib,
        "disasm": disasm,
    }


class Machine:
    def __init__(
        self,
        rom: CalendarROM,
        subs,
        emit: Emit | None = None,
        *,
        sync_mode: str = "SYNC",
        clock: str = "manual",
        trace_scale: float = 60.0,
        trace_start: str = "2001-01-08",
        log=print,
        clock_link=None,
    ) -> None:
        self.rom = rom
        self.clock_link = clock_link  # adapters.clock.ClockLink when the clock is Wikipedia
        self.subs = subs
        self._emit = emit or (lambda _t, _d: None)
        self.sync_mode = sync_mode
        self.clock = clock
        self.trace_scale = trace_scale
        self.log = log
        self.state = "idle"
        self.program: str | None = None
        self.retired = 0
        self.dropped_ticks = 0
        self.hazards = 0
        self.acc: str | None = None
        self._ids = itertools.count(1)
        self._busy = threading.Lock()
        self._lock = threading.Lock()
        self._inflight: dict[int, str | None] = {}
        self._threads: list[threading.Thread] = []
        self._run_gen = 0  # bumped by every `run`, so an older free-run loop stops
        # Trace day: one calendar day per run (timing telemetry only).
        last = None
        try:
            last = rom.last_trace_end(trace_start)
        except CalendarError as exc:
            log(f"[cu] could not read last trace end: {exc}")
        first = date.fromisoformat(trace_start)
        self._run_day = max(first, last.date() + timedelta(days=1)) if last else first
        self._run_t0: float | None = None
        self._last_end: datetime | None = last
        self._handlers = {
            "MEM_READ": self._mem_read,
            "MEM_WRITE": self._mem_write,
            "LOAD_IMM": self._load_imm,
            "ALU": self._alu,
            "FLAGS_WRITE": self._flags_write,
            "DEV_READ": self._dev_read,
            "DEV_WRITE": self._dev_write,
            "PC_INC": self._pc_inc,
            "PC_LOAD": self._pc_load,
            "HALT": self._halt,
        }
        self._readers = {
            "ram": lambda a, c: self.subs.memory.read(a, sync_mode=c.sync_mode),
            "input": lambda _a, c: self.subs.input.read(sync_mode=c.sync_mode),
            "disk_sector": lambda _a, _c: self.subs.disk.read_sector(),
            "disk_data": lambda _a, c: self.subs.disk.read_data(sync_mode=c.sync_mode),
            "vram": lambda a, c: self.subs.vram.read(a, c.sync_mode, c.cycle_id),
        }
        self._writers = {
            "ram": lambda a, v, c: self.subs.memory.write(a, v, sync_mode=c.sync_mode),
            "output": lambda _a, v, c: self.subs.output.write(v, c.sync_mode, c.cycle_id),
            "disk_sector": lambda _a, v, _c: self.subs.disk.write_sector(v),
            "disk_data": lambda _a, v, c: self.subs.disk.write_data(v, sync_mode=c.sync_mode),
            "vram": lambda a, v, c: self.subs.vram.write(a, v, c.sync_mode, c.cycle_id),
        }

    # ---- events ----------------------------------------------------------------------------

    def emit(self, kind: str, data: dict) -> None:
        try:
            self._emit(kind, data)
        except Exception as exc:  # noqa: BLE001 - a broken listener must never stop the machine
            self.log(f"[cu] emit {kind} failed: {exc}")

    # ---- clock ---------------------------------------------------------------------------

    def tick(self, info: dict | None = None, *, manual: bool = False, run_gen: int | None = None) -> dict:
        info = info or {}
        edge = str(info.get("edge") or "RISING").upper()
        reason = None
        if self.state == "halted":
            reason = "halted"
        elif edge != "RISING":
            reason = "falling_edge"
        elif not manual and self.clock == "manual":
            reason = "manual_clock"
        elif not manual and self.state != "running":
            reason = "not_running"
        locked = False
        if reason is None and self.sync_mode == "SYNC":
            locked = self._busy.acquire(blocking=False)
            if not locked:
                reason = "busy"
                with self._lock:
                    self.dropped_ticks += 1
        tick_msg = {
            "cycle_id": info.get("cycle_id", info.get("cycle")),
            "article_title": info.get("article_title", info.get("title")),
            "delta_bytes": info.get("delta_bytes", info.get("delta")),
            "accepted": reason is None,
            "reason": reason,
        }
        self.emit("tick", tick_msg)
        if reason is not None:
            return {"accepted": False, "reason": reason, "cu_cycle_id": None,
                    "halted": self.state == "halted"}  # fmt: skip
        cid = next(self._ids)
        sync_mode = self.sync_mode
        t = threading.Thread(target=self._cycle, args=(cid, sync_mode, locked), daemon=True)
        with self._lock:
            # a free-run tick re-checks under the lock Pause takes, so none slips in after Pause
            if run_gen is not None and (self.state != "running" or run_gen != self._run_gen):
                if locked:
                    self._busy.release()
                return {"accepted": False, "reason": "not_running", "cu_cycle_id": None,
                        "halted": self.state == "halted"}
            self._threads = [th for th in self._threads if th.is_alive()] + [t]
            t.start()   # inside the lock: wait_idle never sees it registered but not yet alive
        return {"accepted": True, "reason": None, "cu_cycle_id": cid, "halted": False}

    def wait_idle(self, timeout_s: float = 30.0) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with self._lock:
                threads = list(self._threads)
            if not any(t.is_alive() for t in threads):
                return True
            for t in threads:
                t.join(timeout=0.05)
        return False

    # ---- one instruction -------------------------------------------------------------------

    def _trace_time(self, t_real: float) -> datetime:
        if self._run_t0 is None:
            self._run_t0 = t_real
        midnight = datetime(self._run_day.year, self._run_day.month, self._run_day.day, tzinfo=UTC)
        return midnight + timedelta(seconds=(t_real - self._run_t0) * self.trace_scale)

    def _cycle(self, cid: int, sync_mode: str, locked: bool) -> None:
        t0 = time.time()
        ctx = Ctx(cycle_id=cid, sync_mode=sync_mode)
        trace_id = None
        trace_start = None
        index = -1
        try:
            with self._lock:
                others = sorted(self._inflight)
                self._inflight[cid] = None
            if others:
                self._hazard([*others, cid], "overlap", None)
            ctx.pc = self.subs.memory.read(isa.PC_ADDR, sync_mode=sync_mode)
            flags_byte = self.subs.memory.read(isa.FLAGS_ADDR, sync_mode=sync_mode)
            if flags_byte not in isa.FLAGS_DECODE:
                raise CuError("DECODE_FAILED", f"FLAGS byte {flags_byte} is not in the flags table")
            ctx.flags = isa.FLAGS_DECODE[flags_byte]
            ctx.word = self.subs.memory.fetch(ctx.pc)
            with self._lock:
                self._inflight[cid] = ctx.pc
                racers = sorted(c for c, p in self._inflight.items() if p == ctx.pc and c != cid)
            if racers:
                self._hazard([*racers, cid], "pc_race", ctx.pc)
            ctx.fields = f = decode_fields(ctx.word)
            self.emit("fetch", {"cycle_id": cid, "pc": ctx.pc, "word": list(ctx.word),
                                "disasm": f["disasm"]})  # fmt: skip

            column = isa.COLUMN_BY_FLAGS[(ctx.flags[0], ctx.flags[1])]
            label = f"PC {ctx.pc[2:]} · {f['disasm']}"
            self.rom.patch_ir(
                f["opcode"],
                column["col"],
                f"IR ▸ {label}",
                f"word {ctx.word[0]} {ctx.word[1]}\ncycle_id {cid}\nsync {sync_mode}",
            )
            cell = self.rom.read_cell(f["opcode"], column["col"])
            micro = list(cell.microcode)
            self.emit(
                "decode",
                {
                    "cycle_id": cid,
                    "opcode": f["opcode"],
                    "mnemonic": f["mnemonic"],
                    "column": {"day": column["day"], "Z": column["Z"], "N": column["N"]},
                    "cell": {"date": cell.date, "time": cell.time, "title": cell.title},
                    "microcode": [m.text for m in micro],
                },
            )
            trace_start = self._trace_time(t0)
            trace_id = self.rom.trace_insert(
                trace_start, label, self._trace_desc(ctx, t0, None, "running"), cell.color
            )

            guards = {m.guard for m in micro if m.guard is not None}
            if guards and f["B1"] not in guards:
                raise CuError("BAD_MODE", f"mode {f['B1']} not in {sorted(guards)}")
            for index, m in enumerate(micro):
                self._run_micro(ctx, index, m)
                if ctx.halted:
                    break

            if ctx.pc_next is None:
                ctx.pc_next = ctx.pc
            t1 = time.time()
            result = f" -> {ctx.written}" if ctx.written else ""
            end = self._trace_end(trace_start, t0, t1)
            self.rom.trace_patch(trace_id, end, label + result,
                                 self._trace_desc(ctx, t0, t1, "retired"))  # fmt: skip
            with self._lock:
                self.retired += 1
                self.acc = ctx.latches.get("Y")
            self.emit(
                "retire",
                {
                    "cycle_id": cid,
                    "pc_next": ctx.pc_next,
                    "duration_ms": round((t1 - t0) * 1000, 1),
                    "trace_event_id": trace_id,
                    "state": self.get_state(),
                },
            )
            if ctx.halted:
                self.emit("halt", {"cycle_id": cid, "reason": "HLT"})
        except (CuError, DecodeFailed, CalendarError) as exc:
            code = getattr(exc, "code", "DECODE_FAILED" if isinstance(exc, DecodeFailed)
                           else "CALENDAR_ERROR")  # fmt: skip
            message = getattr(exc, "message", str(exc))
            self.log(f"[cu] cycle {cid} {code}: {message}")
            if index >= 0:
                self.emit("micro", {"cycle_id": cid, "index": index, "op": micro[index].text,
                                    "status": "error", "detail": message, "latency_ms": None})  # fmt: skip
            self.emit("error", {"code": code, "message": message, "cycle_id": cid})
            with self._lock:
                if self.state != "halted":
                    self.state = "paused"
            if trace_id is not None:
                try:
                    t1 = time.time()
                    self.rom.trace_patch(
                        trace_id, self._trace_end(trace_start, t0, t1),
                        f"ERROR {code} · cycle {cid}", self._trace_desc(ctx, t0, t1, message),
                    )  # fmt: skip
                except CalendarError as exc2:
                    self.log(f"[cu] trace patch failed: {exc2}")
        except Exception as exc:  # noqa: BLE001 - never die silently in a worker thread
            self.log(f"[cu] cycle {cid} crashed: {exc!r}")
            self.emit("error", {"code": "INTERNAL", "message": repr(exc), "cycle_id": cid})
            with self._lock:
                self.state = "paused"
        finally:
            with self._lock:
                self._inflight.pop(cid, None)
            if locked:
                self._busy.release()

    def _trace_end(self, start: datetime, t0: float, t1: float) -> datetime:
        end = start + timedelta(seconds=(t1 - t0) * self.trace_scale)
        end = max(end, start + timedelta(minutes=1))
        with self._lock:
            if self._last_end is None or end > self._last_end:
                self._last_end = end
        return end

    def _trace_desc(self, ctx: Ctx, t0: float, t1: float | None, status: str) -> str:
        lines = [
            f"cycle_id {ctx.cycle_id} · sync {ctx.sync_mode} · {status}",
            f"dispatched {iso(datetime.fromtimestamp(t0, UTC))}",
        ]
        if t1 is not None:
            lines += [
                f"retired {iso(datetime.fromtimestamp(t1, UTC))}",
                f"latency {round((t1 - t0) * 1000, 1)} ms",
            ]
        lines += [f"word {ctx.word[0]} {ctx.word[1]} · PC {ctx.pc} -> {ctx.pc_next}"]
        lines += ctx.timings
        if self.subs.mocks():
            lines.append(f"mocks: {', '.join(self.subs.mocks())}")
        return "\n".join(lines)

    def _hazard(self, ids: list[int], kind: str, pc: str | None) -> None:
        with self._lock:
            self.hazards += 1
        self.log(f"[cu] HAZARD {kind} cycles {ids} pc {pc}")
        self.emit("hazard", {"cycle_ids": ids, "kind": kind, "pc": pc})

    def _run_micro(self, ctx: Ctx, index: int, m: MicroOp) -> None:
        base = {"cycle_id": ctx.cycle_id, "index": index, "op": m.text}
        if m.guard is not None and m.guard != ctx.fields["B1"]:
            self.emit("micro", {**base, "status": "skipped", "detail": f"MODE is not {m.guard}",
                                "latency_ms": 0.0})  # fmt: skip
            return
        self.emit("micro", {**base, "status": "start", "detail": "", "latency_ms": None})
        t = time.monotonic()
        ctx.extra = {}
        detail = self._handlers[m.op](ctx, *m.args)
        ms = round((time.monotonic() - t) * 1000, 1)
        ctx.timings.append(f"{index}. {m.text} · {ms} ms · {detail}")
        self.emit("micro", {**base, "status": "done", "detail": detail, "latency_ms": ms,
                            **ctx.extra})  # fmt: skip

    # ---- micro-op handlers ------------------------------------------------------------------

    def _latch(self, ctx: Ctx, name: str) -> str:
        if name not in ctx.latches:
            raise CuError("DECODE_FAILED", f"latch {name} read before it was written")
        return ctx.latches[name]

    def _reg(self, ctx: Ctx, field_name: str) -> str:
        reg = ctx.fields[field_name]
        if reg is None:
            bad = ctx.fields["rnib"] if field_name == "RD" else ctx.fields["B1"]
            raise CuError("BAD_REGISTER", f"{field_name} field {bad} is not R0..R3")
        return reg

    def _addr(self, ctx: Ctx, operand: str) -> tuple[str, str]:
        """Operand -> (address, label)."""
        if operand in ("RD", "RS"):
            reg = self._reg(ctx, operand)
            return isa.REG_ADDR[reg], reg
        if operand == "ADDR":
            return ctx.fields["B1"], f"M[{ctx.fields['B1']}]"
        a = self._latch(ctx, "A")
        return a, f"M[{a}]"

    def _route(self, addr: str, need: str) -> str:
        entry = isa.MEMORY_MAP.get(addr)
        if entry is None or need not in entry[1]:
            raise CuError(
                "BAD_ADDRESS", f"{addr} is not {'readable' if need == 'r' else 'writable'}"
            )
        return entry[0]

    def _mem_read(self, ctx: Ctx, latch: str, src: str) -> str:
        addr, label = self._addr(ctx, src)
        unit = self._route(addr, "r")
        ctx.latches[latch] = self._readers[unit](addr, ctx)
        return f"{latch} <- {label} ({unit} {addr}) = {ctx.latches[latch]}"

    def _mem_write(self, ctx: Ctx, dst: str, latch: str) -> str:
        value = self._latch(ctx, latch)
        addr, label = self._addr(ctx, dst)
        unit = self._route(addr, "w")
        out = self._writers[unit](addr, value, ctx)
        ctx.written = value
        return f"{label} ({unit} {addr}) <- {latch} = {value}" + (f" · {out}" if out else "")

    def _load_imm(self, ctx: Ctx, latch: str) -> str:
        ctx.latches[latch] = ctx.fields["B1"]
        return f"{latch} <- imm {ctx.fields['B1']}"

    def _alu(self, ctx: Ctx, op: str, a: str, b: str, _arrow: str, y: str) -> str:
        va, vb = self._latch(ctx, a), self._latch(ctx, b)
        r = self.subs.alu.op(op, va, vb, ctx.sync_mode, ctx.cycle_id)
        ctx.latches[y] = r.data
        ctx.f = dict(r.flags)
        fl = " ".join(f"{k}{int(v)}" for k, v in r.flags.items())
        return f"Maps {op} {va}, {vb} = {r.data} ({fl}, {r.latency_ms} ms, {r.backend})"

    def _flags_write(self, ctx: Ctx) -> str:
        z, n, c, _irq = ctx.flags
        new = (ctx.f.get("Z", z), ctx.f.get("N", n), ctx.f.get("C", c), self.subs.input.ready())
        byte = isa.FLAGS_ENCODE[new]
        self.subs.memory.write(isa.FLAGS_ADDR, byte, sync_mode=ctx.sync_mode)
        names = " ".join(f"{k}{int(v)}" for k, v in isa.flags_dict(new).items())
        return f"FLAGS <- {byte} ({names})"

    def _dev_read(self, ctx: Ctx, dev: str, _arrow: str, latch: str) -> str:
        ctx.latches[latch] = (
            self.subs.input.read(sync_mode=ctx.sync_mode)
            if dev == "input"
            else self.subs.disk.read_data(sync_mode=ctx.sync_mode)
        )
        return f"{latch} <- {dev} = {ctx.latches[latch]}"

    def _dev_write(self, ctx: Ctx, dev: str, latch: str) -> str:
        value = self._latch(ctx, latch)
        if dev == "output":
            out = self.subs.output.write(value, ctx.sync_mode, ctx.cycle_id)
        else:
            self.subs.disk.write_data(value, sync_mode=ctx.sync_mode)
            out = "disk data written"
        ctx.written = value
        return f"{dev} <- {latch} = {value} · {out}"

    def _pc_inc(self, ctx: Ctx) -> str:
        """The PC incrementer is Google Calendar's recurrence engine, not the ALU."""
        t = time.monotonic()
        nxt, day = self.rom.next_pc(ctx.pc)
        ms = round((time.monotonic() - t) * 1000, 1)
        ctx.extra = {"occurrence_date": day, "calendar_latency_ms": ms}
        if nxt is None:
            raise CuError("PC_OVERFLOW", f"no PC occurrence after {ctx.pc}")
        self.subs.memory.write(isa.PC_ADDR, nxt, sync_mode=ctx.sync_mode)
        ctx.pc_next = nxt
        return f"Calendar next occurrence: {day} -> PC {nxt}"

    def _pc_load(self, ctx: Ctx, _operand: str) -> str:
        self.subs.memory.write(isa.PC_ADDR, ctx.fields["B1"], sync_mode=ctx.sync_mode)
        ctx.pc_next = ctx.fields["B1"]
        return f"PC <- {ctx.fields['B1']}"

    def _halt(self, ctx: Ctx) -> str:
        ctx.halted = True
        with self._lock:
            self.state = "halted"
        return "halted"

    # ---- control + state ---------------------------------------------------------------------

    def get_state(self) -> dict:
        ram = self.subs.memory.read_ram(sync_mode=self.sync_mode)
        by_addr = dict(zip(isa.RAM_ADDRS, ram, strict=True))
        flags = isa.FLAGS_DECODE.get(by_addr[isa.FLAGS_ADDR])
        return {
            "pc": by_addr[isa.PC_ADDR],
            "regs": {r: by_addr[a] for r, a in isa.REG_ADDR.items()},
            "sp": by_addr[isa.SP_ADDR],
            "acc": self.acc,
            "flags": isa.flags_dict(flags) if flags else {k: None for k in isa.FLAG_NAMES},
            "ram": ram,
            "program": self.program,
            "retired": self.retired,
            "dropped_ticks": self.dropped_ticks,
            "hazards": self.hazards,
            "outputs": self.subs.output.sent(),
            "halted": self.state == "halted",
        }

    def control(self, action: str, program: str | None = None, sync_mode: str | None = None):
        if sync_mode is not None:
            if sync_mode not in ("SYNC", "ASYNC"):
                raise CuError("BAD_REQUEST", f"sync_mode must be SYNC or ASYNC, not {sync_mode!r}")
            self.sync_mode = sync_mode
        if action == "run":
            if self.state == "halted":
                raise CuError("HALTED", "machine is halted: reset or load first")
            self.state = "running"
            self._resume_clock()
            if self.clock == "manual":
                self._run_gen += 1
                threading.Thread(target=self._free_run, args=(self._run_gen,), daemon=True,
                                 name="cu-free-run").start()
        elif action == "pause":
            with self._lock:
                if self.state != "halted":
                    self.state = "paused"
        elif action == "step":
            return self.tick({"edge": "RISING", "title": "manual step"}, manual=True)
        elif action == "reset":
            self._reset()
        elif action == "load":
            if not program:
                raise CuError("NO_PROGRAM", "load needs a program")
            words = load_words(program)
            self.subs.memory.load_rom(words)
            self.program = program
            self._reset()
        else:
            raise CuError("BAD_REQUEST", f"unknown action {action!r}")
        return None

    def _free_run(self, gen: int) -> None:
        """Manual clock + Run: tick again as soon as each instruction retires, until Pause,
        HLT, an error (which pauses) or a newer Run."""
        while self.state == "running" and gen == self._run_gen:
            r = self.tick({"edge": "RISING", "title": "free run"}, manual=True, run_gen=gen)
            if not r["accepted"]:
                time.sleep(0.05)  # busy: an instruction is still running (or paused: loop exits)
            self.wait_idle(timeout_s=600.0)

    def _resume_clock(self) -> None:
        """The clock pauses itself when we report HLT; `run` starts it again (best effort)."""
        if self.clock == "wikipedia" and self.clock_link is not None:
            self.log(f"[cu] run: Wikipedia clock {self.clock_link.resume()}")

    def _reset(self) -> None:
        self.wait_idle(timeout_s=60.0)
        self.subs.memory.reset()
        self.subs.memory.write(isa.PC_ADDR, isa.ZERO, sync_mode=self.sync_mode)
        self.subs.output.clear()
        with self._lock:
            self.retired = self.dropped_ticks = self.hazards = 0
            self.acc = None
            self.state = "idle"
            if self._run_t0 is not None:  # the old run used its day: start a new trace day
                nxt = self._run_day + timedelta(days=1)
                if self._last_end is not None:
                    nxt = max(nxt, self._last_end.date() + timedelta(days=1))
                self._run_day = nxt
                self._run_t0 = None
