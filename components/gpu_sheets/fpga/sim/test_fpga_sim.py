"""Simulate the Verilog GPU with Yosys and compare it with the Python GpuEmulator.

The testbench (tb_top.v) drives the board's UART pins like the PC does: it sends command
frames, waits for each ack, then sends DUMP. Yosys turns the design into C++ (CXXRTL), zig
compiles it, and the driver prints every byte the board sent back; we check the acks and
the dumped framebuffer pixel by pixel, plus the real baud rate and the VGA timing.

Needs: pip install yowasp-yosys ziglang.  Run:  pytest components/gpu_sheets/fpga/sim
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
RTL = HERE.parent / "rtl"
sys.path.insert(0, str(HERE.parents[1] / "src"))

from gpu_sheets.gpu import HEIGHT, OPS, WIDTH, GpuEmulator  # noqa: E402

YOSYS = (shutil.which("yowasp-yosys")
         or shutil.which("yowasp-yosys", path=str(Path(sys.executable).parent)) or "")
try:
    import ziglang  # noqa: F401  (pip install ziglang: a C++ compiler for the simulation)
    HAVE_ZIG = True
except ImportError:
    HAVE_ZIG = False
CLKS_PER_BIT = 4


def frame(op: str | int, args=()) -> bytes:
    opcode = op if isinstance(op, int) else (OPS[op][0] if op in OPS else {"SETMODE": 0x0E, "DUMP": 0x0F}[op])
    a = (list(args) + [0] * 5)[:5]
    body = [opcode] + a
    return bytes([0xA5] + body + [sum(body) & 0xFF])


def cxxrtl_include() -> str:
    import yowasp_yosys
    return str(Path(yowasp_yosys.__file__).parent / "share" / "include" / "backends" / "cxxrtl" / "runtime")


def run_hardware(frames: list[bytes], expected_bytes: int, workdir: Path,
                 max_cycles: int = 2_000_000, clks_per_bit: int = CLKS_PER_BIT,
                 main: str = "sim_main.cpp", with_video: int = 0) -> list[int] | str:
    """Yosys turns the Verilog into a C++ simulation (CXXRTL), zig compiles it, we run it."""
    workdir.mkdir(parents=True, exist_ok=True)
    # the WebAssembly Yosys can only see files under its working directory
    for src in (RTL / "font.mem", RTL / "decimal.mem", RTL / "uart.v", RTL / "gpu_core.v",
                RTL / "video.v", RTL / "top_basys3.v", HERE / "tb_top.v", HERE / main):
        shutil.copy(src, workdir / src.name)
    data = len(frames).to_bytes(2, "big") + b"".join(frames)
    (workdir / "tb_cmds.mem").write_text("".join(f"{b:02X}\n" for b in data))
    script = (f"read_verilog uart.v gpu_core.v video.v top_basys3.v tb_top.v; "
              f"chparam -set CLKS_PER_BIT {clks_per_bit} -set WITH_VIDEO {with_video} tb_top; "
              f"hierarchy -top tb_top; "
              f"write_cxxrtl tb.cpp")
    res = subprocess.run([YOSYS, "-q", "-p", script], cwd=workdir, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError("yosys: " + res.stdout[-2000:] + res.stderr[-2000:])
    res = subprocess.run([sys.executable, "-m", "ziglang", "c++", "-std=c++14", "-O2", "-w",
                          "-I", cxxrtl_include(), main, "-o", "sim.exe"],
                         cwd=workdir, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError("zig c++: " + res.stderr[-3000:])
    for attempt in range(3):   # Windows Application Control sometimes holds a brand-new .exe briefly
        try:
            res = subprocess.run([str(workdir / "sim.exe"), str(max_cycles), str(expected_bytes)],
                                 cwd=workdir, capture_output=True, text=True, timeout=600)
            break
        except OSError:
            if attempt == 2:
                raise
            import time
            time.sleep(3)
    print(res.stderr.strip())
    if main != "sim_main.cpp":
        return res.stdout
    return [int(line, 16) for line in res.stdout.split()]


def script() -> list[tuple[str, list[int]]]:
    """Every command, including text wrap, scrolling, single buffering and an unknown op."""
    cmds = [("CLEAR", [1]), ("PUTC", [ord("H")]), ("PUTC", [ord("i")]), ("PUTC", [10]),
            ("PUTN", [42]), ("COLOR", [10]), ("PUTC", [ord(" ")]), ("PUTN", [7]),
            ("LINE", [0, 23, 63, 12, 12]), ("LINE", [60, 0, 50, 20, 13]),
            ("RECT", [40, 2, 10, 5, 4]), ("CHAR", [52, 9, ord("Z"), 15]), ("PIXEL", [63, 0, 11])]
    cmds += [("PUTC", [ord(c)]) for c in "OUT OF SYNC!"]          # wraps after 10 columns
    cmds += [("PUTC", [10]), ("PUTC", [ord("8")]), ("FLIP", [])]  # third line -> scroll
    cmds += [("SETMODE", [0]), ("PIXEL", [0, 0, 14]), ("RECT", [30, 20, 70, 9, 5])]  # clipped
    return cmds


def emulate(cmds) -> list[list[int]]:
    g = GpuEmulator()
    for op, args in cmds:
        if op == "SETMODE":
            g.set_sync_mode("SYNC" if args[0] else "ASYNC")
        else:
            g.execute(op, args)
    return g.framebuffer()


@pytest.mark.skipif(not (YOSYS and HAVE_ZIG), reason="needs: pip install yowasp-yosys ziglang")
def test_verilog_gpu_matches_emulator(tmp_path):
    cmds = script()
    frames = [frame(op, args) for op, args in cmds] + [frame(0x55), frame("DUMP")]  # 0x55: unknown op
    got = run_hardware(frames, 3 * (len(cmds) + 1) + WIDTH * HEIGHT // 2, tmp_path)

    acks, dump = got[:3 * (len(cmds) + 1)], got[3 * (len(cmds) + 1):]
    want_acks = []
    for op, _ in cmds:
        want_acks += [0x5A, OPS[op][0] if op in OPS else 0x0E, 0]
    want_acks += [0x5A, 0x55, 1]                                    # unknown opcode -> status 1
    assert acks == want_acks
    assert len(dump) == WIDTH * HEIGHT // 2, f"dump has {len(dump)} bytes"

    pixels = [n for byte in dump for n in (byte >> 4, byte & 15)]
    hw = [pixels[r * WIDTH:(r + 1) * WIDTH] for r in range(HEIGHT)]
    ref = emulate(cmds)
    bad = [(x, y, hw[y][x], ref[y][x]) for y in range(HEIGHT) for x in range(WIDTH) if hw[y][x] != ref[y][x]]
    assert not bad, f"{len(bad)} pixels differ, first: {bad[:5]}"


needs_tools = pytest.mark.skipif(not (YOSYS and HAVE_ZIG), reason="needs: pip install yowasp-yosys ziglang")


@needs_tools
def test_real_baud_rate(tmp_path):
    """Same check at the board's real 115200 baud (868 clocks per bit)."""
    cmds = [("PUTC", [ord("A")]), ("PUTN", [99]), ("FLIP", [])]
    frames = [frame(op, a) for op, a in cmds] + [frame("DUMP")]
    got = run_hardware(frames, 3 * len(cmds) + 768, tmp_path, max_cycles=20_000_000, clks_per_bit=868)
    assert got[:9] == [0x5A, 0x06, 0, 0x5A, 0x07, 0, 0x5A, 0x0A, 0]
    px = [n for b in got[9:] for n in (b >> 4, b & 15)]
    ref = emulate(cmds)
    assert px == [c for row in ref for c in row]


@needs_tools
def test_vga_timing_and_picture(tmp_path):
    """640x480@60: 3200-clock lines (800 px), 96-px hsync, 2-line vsync, 525 lines;
    the framebuffer (here all red) fills the 640x240 window, with grey lines above and below."""
    frames = [frame("CLEAR", [4]), frame("FLIP")]
    out = run_hardware(frames, 0, tmp_path, main="vga_main.cpp", with_video=1)
    nums = next(line for line in out.splitlines() if line.startswith("h_period")).split()
    vals = {nums[i]: int(nums[i + 1]) for i in range(0, len(nums), 2)}
    assert vals["h_period"] == 3200 and vals["h_width"] == 384
    assert vals["v_width"] == 2 * 3200 and vals["lines"] in (1049, 1050, 1051)
    colours = {line.split()[1]: int(line.split()[2]) for line in out.splitlines() if line.startswith("colour")}
    assert colours["A00"] == 2 * 640 * 240                        # red framebuffer window
    assert colours["333"] == 2 * 2 * 640                          # frame lines above and below
    assert set(colours) == {"A00", "333", "000"}


if __name__ == "__main__":   # print the two pictures side by side
    import tempfile
    cmds = script()
    frames = [frame(op, a) for op, a in cmds] + [frame("DUMP")]
    got = run_hardware(frames, 3 * len(cmds) + WIDTH * HEIGHT // 2, Path(tempfile.mkdtemp()))
    dump = got[3 * len(cmds):]
    px = [n for b in dump for n in (b >> 4, b & 15)]
    ref = emulate(cmds)
    for y in range(HEIGHT):
        hw = "".join(".123456789ABCDEF"[px[y * WIDTH + x]] if len(px) == WIDTH * HEIGHT else "?" for x in range(WIDTH))
        em = "".join(".123456789ABCDEF"[ref[y][x]] for x in range(WIDTH))
        print(hw, " ", em)
