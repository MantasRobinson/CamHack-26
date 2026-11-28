"""The control unit: one OoS-8 instruction per clock tick, done entirely by routing.

Registers live in memory (architecture.md §1): A = 0x2D, PC = 0x2E, FLAGS = 0x2F.
The CU keeps only control state (which job, which phase) and never computes data:
PC + 2 comes from the NEXT_PC table (or the Maps ALU with pc_via_alu), flags go
through the FLAGS tables, jumps just choose between two values, and every
arithmetic result comes from the ALU.

Per tick:
  IDLE/HALTED  -> take the next chat job: (save to + load from Lichess) -> flash memory
  RUNNING      -> fetch, decode, advance PC, execute
  WAITING      -> IN with no input yet: stall (PC unchanged) until "!in N" arrives
"""

from __future__ import annotations

import threading

from cpu.isa import ADDRESS_OPS, Op, OpClass, op_class

from .devices import HEX, TABLES, DeviceError
from .telemetry import Telemetry, now_ms

A_ADDR, PC_ADDR, FLAGS_ADDR = 0x2D, 0x2E, 0x2F
MAX_PROGRAM_BYTES = 0x2D  # program + data must stay below the registers
NEXT_PC = TABLES["next_pc"]
FLAGS_BYTE = TABLES["flags_byte"]
BYTE_FLAGS = TABLES["byte_flags"]
BOOL_KEY = {False: "0", True: "1"}
SRC_FOR_CLOCK = {"wiki": "WIKI_CLK", "self": "SELF_CLK", "manual": "MANUAL_CLK", "webhook": "WIKI_CLK"}


class ControlUnit:
    def __init__(self, *, memory, alu, output, chat, telemetry: Telemetry, disk=None, gpu=None,
                 sync_mode: str = "SYNC", pc_via_alu: bool = False, max_steps_per_job: int = 500):
        self.mem, self.alu, self.out, self.chat, self.disk = memory, alu, output, chat, disk
        self.gpu = gpu
        self.t = telemetry
        self.sync_mode = sync_mode
        self.pc_via_alu = pc_via_alu
        self.max_steps_per_job = max_steps_per_job
        self.state = "IDLE"
        self.paused = False
        self.job = None
        self.job_steps = 0
        self.job_outputs: list[dict] = []
        self.job_inputs: list[int] = []
        self.jobs: list[dict] = []           # finished/failed jobs, newest last
        self.cycle = 0                       # telemetry counter, not machine data
        self.slips = 0
        self.last_input: int | None = None
        self.current: dict = {}              # what the CU is doing right now, for the dashboard
        self._lock = threading.Lock()

    # ---- bus helper ---------------------------------------------------------------
    def _bus(self, dst: str, op: str, fn, *, addr=None, data=None, phase: str, note: str = ""):
        """Run one device call and emit its bus frame (with latency and any error)."""
        t0 = now_ms()
        self.current = {"phase": phase, "dst": dst, "op": op, "since_ms": t0}
        self.t.emit(cycle_id=self.cycle, bus_type="ADDR" if addr is not None else "CTRL", src="N8N_CU",
                    dst=dst, op=op, addr=addr, data=data, phase=phase, note=note, status="start",
                    sync_mode=self.sync_mode, job_id=self._job_id())
        try:
            result = fn()
        except DeviceError as e:
            self.t.emit(cycle_id=self.cycle, bus_type="DATA", src=dst, dst="N8N_CU", op=op, addr=addr,
                        phase=phase, status="error", latency_ms=now_ms() - t0, sync_mode=self.sync_mode,
                        error={"code": e.code, "message": e.message}, job_id=self._job_id())
            raise
        info = result[-1] if isinstance(result, tuple) else (result if isinstance(result, dict) else {})
        value = result[0] if isinstance(result, tuple) else None
        extra = {k: v for k, v in (info or {}).items() if k != "replay"}
        self.t.emit(cycle_id=self.cycle, bus_type="DATA", src=dst, dst="N8N_CU", op=op, addr=addr,
                    data=HEX[value] if isinstance(value, int) else data, phase=phase, status="done",
                    latency_ms=now_ms() - t0, replay=bool((info or {}).get("replay")),
                    sync_mode=self.sync_mode, job_id=self._job_id(), info=extra,
                    timestamps_ms={"dispatched": t0, "completed": now_ms(), "skew_ms": 0})
        return result

    def _job_id(self):
        return self.job.id if self.job else None

    def _read(self, addr: int, phase: str) -> int:
        return self._bus("SPOTIFY_RAM", "READ", lambda: self.mem.read(addr), addr=HEX[addr], phase=phase)[0]

    def _write(self, addr: int, value: int, phase: str) -> None:
        self._bus("SPOTIFY_RAM", "WRITE", lambda: self.mem.write(addr, value), addr=HEX[addr],
                  data=HEX[value], phase=phase)

    # ---- clock ----------------------------------------------------------------------
    def tick(self, source: str = "self", info: dict | None = None) -> dict:
        """One clock edge. If the CU is still busy with the last one, the tick slips."""
        if not self._lock.acquire(blocking=False):
            self.slips += 1
            self.t.emit(cycle_id=self.cycle, bus_type="CLK", src=SRC_FOR_CLOCK.get(source, source),
                        dst="N8N_CU", op="TICK", status="slipped", note="CU busy: clock slip",
                        slips=self.slips, sync_mode=self.sync_mode)
            return {"slipped": True, "halt": False}
        try:
            if source == "self" and not self.busy_with_work():
                return {"slipped": False, "halt": False, "idle": True}   # nothing to do: don't log it
            if (self.state == "WAITING" and not self.chat.input_device.available()
                    and self.chat.controls.empty()):
                return {"slipped": False, "halt": False, "waiting": True}  # still no input: stay stalled
            self.cycle += 1
            self.t.emit(cycle_id=self.cycle, bus_type="CLK", src=SRC_FOR_CLOCK.get(source, source),
                        dst="N8N_CU", op="TICK", status="done", info=info or {}, sync_mode=self.sync_mode)
            self._apply_controls()
            if self.paused and source != "manual":
                return {"slipped": False, "halt": False, "paused": True}
            if self.state in ("IDLE", "HALTED", "FAULT"):
                self._start_next_job()
            elif self.state in ("RUNNING", "WAITING"):
                self._step()
            return {"slipped": False, "halt": False, "state": self.state}
        finally:
            self.current = {}
            self._lock.release()

    def busy_with_work(self) -> bool:
        """Is there a job running, or anything queued for the CU?"""
        return (self.job is not None or not self.chat.jobs.empty() or not self.chat.controls.empty())

    def _apply_controls(self) -> None:
        while (word := self.chat.next_control()):
            self.t.emit(cycle_id=self.cycle, src="TWITCH_IN", dst="N8N_CU", op="CTRL", note=f"!{word}")
            if word == "pause":
                self.paused = True
            elif word == "run":
                self.paused = False
            elif word in ("skip", "reset") and self.job:
                self._finish("skipped", "skipped by !" + word)

    # ---- jobs -----------------------------------------------------------------------
    def _start_next_job(self) -> None:
        job = self.chat.next_job(timeout=0)
        if job is None:
            if self.state != "IDLE":
                self.state = "IDLE"
            return
        self.job, self.job_steps, self.job_outputs, self.job_inputs = job, 0, [], []
        stale = self.chat.input_device.drain_before(job.input_mark)  # typed before this job: not for it
        if stale:
            self.t.emit(cycle_id=self.cycle, src="TWITCH_IN", dst="N8N_CU", op="FLUSH", phase="load",
                        job_id=job.id, info={"stale": True},
                        note=f"discarded {len(stale)} leftover input(s) from the last job: {stale}")
        self.state = "LOADING"
        self.t.emit(cycle_id=self.cycle, src="TWITCH_IN", dst="N8N_CU", op="JOB", phase="load",
                    job_id=job.id, note=f"{job.author}: {job.text}", asm=job.asm, kind=job.kind,
                    image=[HEX[b] for b in job.image])
        try:
            if len(job.image) > MAX_PROGRAM_BYTES:
                raise DeviceError("N8N_CU", "TOO_BIG", f"program is {len(job.image)} bytes; max {MAX_PROGRAM_BYTES}")
            image = job.image
            if self.disk is not None:
                self._bus("LICHESS_HDD", "WRITE", lambda: self.disk.save(job.image), phase="boot",
                          note="save program as a chess game")
                image = self._bus("LICHESS_HDD", "READ", lambda: self.disk.load(), phase="boot",
                                  note="load program back from the game")[0]
                if image != job.image:
                    raise DeviceError("LICHESS_HDD", "DESYNC", "program read back from Lichess differs")
            self._bus("SPOTIFY_RAM", "FLASH", lambda: self.mem.flash(image), phase="boot",
                      data=f"{len(image)} bytes", note="flash program; registers reset to 0")
            self.t.emit(cycle_id=self.cycle, src="N8N_CU", dst="SPOTIFY_RAM", op="IMAGE", phase="boot",
                        job_id=job.id, image=[HEX[b] for b in image])
            self.state = "RUNNING"
        except DeviceError as e:
            self._finish("fault", str(e))

    def _finish(self, status: str, note: str = "") -> None:
        job = self.job
        if job is None:
            return
        expected = _expected(job.image, self.job_inputs)  # a CHECK on the result, never used as output
        got = [o["value"] for o in self.job_outputs]
        record = {"id": job.id, "author": job.author, "text": job.text, "status": status,
                  "kind": job.kind, "inputs": list(self.job_inputs),
                  "outputs": self.job_outputs, "expected": expected, "steps": self.job_steps,
                  "correct": status == "halted" and got == expected, "note": note}
        self.jobs.append(record)
        self.t.emit(cycle_id=self.cycle, src="N8N_CU", dst="DASH", op="DONE", phase=status,
                    job_id=job.id, result=record, error=None if status == "halted" else
                    {"code": status.upper(), "message": note})
        self.job = None
        self.state = {"halted": "HALTED", "fault": "FAULT"}.get(status, "IDLE")

    # ---- one instruction -------------------------------------------------------------
    def _step(self) -> None:
        try:
            self.job_steps += 1
            if self.job_steps > self.max_steps_per_job:
                raise DeviceError("N8N_CU", "RUNAWAY", f"no HALT after {self.max_steps_per_job} instructions")
            pc = self._read(PC_ADDR, "fetch")
            opcode, x, _ = self._bus("SPOTIFY_RAM", "FETCH", lambda: self.mem.fetch(pc), addr=HEX[pc],
                                     phase="fetch")
            try:
                op = Op(opcode)
            except ValueError:
                raise DeviceError("N8N_CU", "ILLEGAL", f"opcode {HEX[opcode]} at {HEX[pc]}") from None
            self.t.emit(cycle_id=self.cycle, src="N8N_CU", dst="N8N_CU", op="DECODE", phase="decode",
                        addr=HEX[pc], data=HEX[x], job_id=self._job_id(),
                        note=f"{op.name} {x}" if op not in (Op.HALT, Op.NOP, Op.IN, Op.OUT) else op.name,
                        op_class=op_class(op).name, pc=HEX[pc])

            if op == Op.HALT:
                self._finish("halted")
                return
            if op == Op.IN and not self.chat.input_device.available():
                if self.sync_mode == "SYNC" or self.last_input is None:
                    self.state = "WAITING"
                    self.t.emit(cycle_id=self.cycle, src="N8N_CU", dst="TWITCH_IN", op="STALL",
                                phase="execute", job_id=self._job_id(),
                                note=("waiting for a guess: type '!guess N' in Twitch chat"
                                      if self.job.kind == "guess" else
                                      "IN: waiting for '!in N' in Twitch chat (PC held)"))
                    return

            # PC <- PC + 2 without arithmetic in the CU
            if self.pc_via_alu:
                nxt = self._bus("MAPS_ALU", "ADD", lambda: self.alu.compute(
                    "ADD", pc, 2, sync_mode=self.sync_mode, cycle_id=self.cycle),
                    data=HEX[pc], phase="pc+2")[0]
            else:
                nxt = NEXT_PC[pc]
            self._write(PC_ADDR, nxt, "pc+2")
            self.state = "RUNNING"
            self._execute(op, x)
        except DeviceError as e:
            self._finish("fault", str(e))

    def _execute(self, op: Op, x: int) -> None:
        cls = op_class(op)
        if op == Op.LOAD:
            self._write(A_ADDR, self._read(x, "execute"), "writeback")
        elif op == Op.LOADI:
            self._write(A_ADDR, x, "writeback")
        elif op == Op.STORE:
            self._write(x, self._read(A_ADDR, "execute"), "writeback")
        elif cls == OpClass.ALU:
            a = self._read(A_ADDR, "execute")
            b = self._read(x, "execute") if op in ADDRESS_OPS else x
            name = "ADD" if op in (Op.ADD, Op.ADDI) else "SUB"
            result, flags, _ = self._bus("MAPS_ALU", name, lambda: self.alu.compute(
                name, a, b, sync_mode=self.sync_mode, cycle_id=self.cycle),
                data=f"{HEX[a]},{HEX[b]}", phase="execute")
            carry = flags["C"] if name == "ADD" else flags["N"]   # SUB: ALU's N (A<B) is our borrow
            self._write(A_ADDR, result, "writeback")
            self._write(FLAGS_ADDR, FLAGS_BYTE[BOOL_KEY[flags["Z"]] + BOOL_KEY[carry]], "writeback")
        elif op == Op.JMP:
            self._write(PC_ADDR, x, "writeback")
        elif op in (Op.JZ, Op.JNZ, Op.JC):
            z, c = BYTE_FLAGS[str(self._read(FLAGS_ADDR, "execute"))]
            taken = {Op.JZ: z, Op.JNZ: not z, Op.JC: c}[op]
            self.t.emit(cycle_id=self.cycle, src="N8N_CU", dst="N8N_CU", op="BRANCH", phase="execute",
                        job_id=self._job_id(), note=f"{op.name} {'taken' if taken else 'not taken'}")
            if taken:
                self._write(PC_ADDR, x, "writeback")
        elif op == Op.IN:
            stale = False
            if self.chat.input_device.available():
                value = self.chat.input_device.read(timeout=0)
                self.last_input = value
                self.job_inputs.append(value)
            else:  # ASYNC: reuse the latched value, and say so
                value, stale = self.last_input, True
            self.t.emit(cycle_id=self.cycle, bus_type="DATA", src="TWITCH_IN", dst="N8N_CU", op="READ",
                        data=HEX[value], phase="execute", job_id=self._job_id(),
                        info={"stale": stale}, note="stale latched input (ASYNC)" if stale else "")
            self._write(A_ADDR, value, "writeback")
        elif op == Op.OUT:
            value = self._read(A_ADDR, "execute")
            glyph_set = "ascii" if self.job and self.job.kind == "text" else "decimal"
            info = self._bus("STRAVA_GPU", "RENDER", lambda: self.out.render(
                value, sync_mode=self.sync_mode, cycle_id=self.cycle, glyph_set=glyph_set),
                data=HEX[value], phase="output")
            self.job_outputs.append({"value": value, "hex": HEX[value], **{
                k: info.get(k) for k in ("activity_url", "preview_url", "replay", "flushed", "text",
                                         "text_buffer")}})
            if self.gpu is not None:   # optional display: a GPU problem doesn't fault the job
                try:
                    self._bus("GPU_SHEETS", "DRAW", lambda: self.gpu.draw(
                        value, glyph_set=glyph_set, sync_mode=self.sync_mode, cycle_id=self.cycle),
                        data=HEX[value], phase="output")
                except DeviceError:
                    pass
        # NOP: nothing

    # ---- for the dashboard -------------------------------------------------------------
    def snapshot(self) -> dict:
        return {"state": self.state, "paused": self.paused, "sync_mode": self.sync_mode,
                "cycle": self.cycle, "slips": self.slips, "pc_via_alu": self.pc_via_alu,
                "job": None if not self.job else {"id": self.job.id, "author": self.job.author,
                                                  "kind": self.job.kind, "inputs": list(self.job_inputs),
                                                  "text": self.job.text, "asm": self.job.asm,
                                                  "steps": self.job_steps, "outputs": self.job_outputs},
                "jobs": self.jobs[-30:], "current": self.current,
                "queue": {"jobs": self.chat.jobs.qsize(), "inputs": len(self.chat.input_device)},
                "chat_stats": self.chat.stats,
                "devices": {"memory": self.mem.label, "alu": self.alu.label, "output": self.out.label,
                            "disk": self.disk.label if self.disk else "not used",
                            "gpu": self.gpu.label if self.gpu else "not used"},
                "registers_at": {"A": HEX[A_ADDR], "PC": HEX[PC_ADDR], "FLAGS": HEX[FLAGS_ADDR]},
                "time_ms": now_ms()}


def _expected(image: bytes, inputs: list[int]) -> list[int] | None:
    """What a correct CPU would output, from the reference emulator. Debug check only."""
    from chessdisk import FakeMemory
    from cpu import run
    mem = FakeMemory(256)
    for addr, b in enumerate(image):
        mem.write(addr, b)
    try:
        return run(mem, inputs=list(inputs), max_steps=2000).outputs
    except Exception:
        return None
