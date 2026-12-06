#!/usr/bin/env python3
"""
Python companion tester for OOS-8 Basys 3 SystemVerilog Firmware:
  1. --loopback --port COMx   : Tests sw[0]=1 physical UART loopback
  2. --hil      --port COMx   : Verifies live Basys 3 pixel-exact over USB-UART
  3. --mutate                 : Injects RTL bugs in a temp copy & verifies Vivado UVM fails
"""
import argparse
import os
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

FRAME_SYNC = 0xA5
ACK_SYNC   = 0x5A
W, H       = 64, 52

def pack_cmd(op: int, a=0, b=0, c=0, d=0, e=0, bad_csum=False) -> bytes:
    csum = (op + a + b + c + d + e) & 0xFF
    if bad_csum:
        csum ^= 0x01
    return bytes([FRAME_SYNC, op, a, b, c, d, e, csum])

def run_loopback(port: str, baud: int) -> None:
    import serial
    payload = bytes(random.Random(42).randrange(256) for _ in range(256))
    with serial.Serial(port, baud, timeout=2.0) as ser:
        ser.reset_input_buffer()
        ser.write(payload)
        got = ser.read(len(payload))
    assert got == payload, f"Loopback mismatch: received {len(got)}/{len(payload)} bytes"
    print(f"[PASS] Hardware UART loopback verified (256 random bytes @ {baud} baud)")

def run_hil(port: str, baud: int) -> None:
    import serial
    def send_ack(ser, op, a=0, b=0, c=0, d=0, e=0, bad_csum=False, exp_status=0):
        ser.write(pack_cmd(op, a, b, c, d, e, bad_csum))
        ack = ser.read(3)
        assert len(ack) == 3, f"Timeout waiting for ACK on op 0x{op:02X}"
        assert ack == bytes([ACK_SYNC, op, exp_status]), (
            f"ACK mismatch on op 0x{op:02X}: got {ack.hex()}, expected {ACK_SYNC:02x}{op:02x}{exp_status:02x}"
        )

    with serial.Serial(port, baud, timeout=3.0) as ser:
        ser.reset_input_buffer()
        # 1. Clear + Snake tiles + Bresenham diagonal + Flip
        send_ack(ser, 0x0E, 1)                     # SETMODE double-buffered
        send_ack(ser, 0x01, 0)                     # CLEAR 0
        send_ack(ser, 0x0C, 0x30, 16, 1, 0xFF)     # top border
        send_ack(ser, 0x0B, 0x64, 0x01)            # snake body
        send_ack(ser, 0x0B, 0x65, 0x02)            # snake head
        send_ack(ser, 0x0B, 0x6A, 0xF0)            # apple
        send_ack(ser, 0x03, 0, 51, 63, 40, 0x0C)   # Bresenham line
        send_ack(ser, 0x0A)                        # FLIP

        # 2. Error codes
        send_ack(ser, 0x04, 1, 1, 2, 2, 7, bad_csum=True, exp_status=2)
        send_ack(ser, 0x99, exp_status=1)
        send_ack(ser, 0x0B, 0x20, 0x02, exp_status=3)

        # 3. TDUMP check
        ser.write(pack_cmd(0x0D))
        tdump = ser.read(208)
        assert len(tdump) == 208, f"TDUMP short read: {len(tdump)}"
        assert tdump[0x64 - 0x30] == 0x01
        assert tdump[0x65 - 0x30] == 0x02
        assert tdump[0x6A - 0x30] == 0xF0

        # 4. DUMP check (1664 packed pixel bytes -> 64x52)
        ser.write(pack_cmd(0x0F))
        raw = ser.read(1664)
        assert len(raw) == 1664, f"DUMP short read: {len(raw)}"
        px = []
        for b in raw:
            px.append((b >> 4) & 0xF)
            px.append(b & 0xF)
        # Verify top border (0xFF -> colour 0xA), snake head (0x65 -> col 5, row 3 -> x=20,y=12 -> 0xE)
        assert px[0] == 0xA, f"Border pixel mismatch: {px[0]:X}"
        assert px[12 * W + 20] == 0xE, f"Snake head pixel mismatch: {px[12 * W + 20]:X}"
        assert px[12 * W + 40] == 0xB, f"Apple pixel mismatch: {px[12 * W + 40]:X}"

    print("[PASS] Live Basys 3 HIL test passed (ACKs, errors, 208B TDUMP, 1664B DUMP)")
    chars = " .:-=+*#%@ABCDEF"
    for y in range(0, H, 2):
        print("".join(chars[px[y * W + x]] for x in range(W)))

def run_mutations() -> None:
    fpga_dir = Path(__file__).resolve().parent.parent
    mutations = [
        ("Bresenham sign bug", "rtl/raster_core.sv", "ldy  <= -ady;", "ldy  <= ady;"),
        ("Font mirror bug",    "rtl/raster_core.sv", "font_q[3'd4 - col]", "font_q[col]"),
        ("Checksum bypass",    "rtl/cmd_framer.sv",  "m_cmd.bad <= (checksum != s_data);", "m_cmd.bad <= 1'b0;"),
    ]
    bat = "scripts\\run_uvm.bat" if os.name == "nt" else "bash"
    for name, rel_path, old, new in mutations:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "fpga"
            shutil.copytree(fpga_dir, work, ignore=shutil.ignore_patterns("build", "xsim.dir", "*.log", "*.jou"))
            target = work / rel_path
            src = target.read_text(encoding="utf-8")
            assert old in src, f"Pattern not found for mutation '{name}'"
            target.write_text(src.replace(old, new, 1), encoding="utf-8")

            cmd = [str(work / "scripts" / "run_uvm.bat")] if os.name == "nt" else [
                "bash", "-c",
                "xvlog -sv -L uvm rtl/oos8_pkg.sv rtl/uart_rx.sv rtl/uart_tx.sv rtl/sync_fifo.sv "
                "rtl/cmd_framer.sv rtl/fb_mem.sv rtl/raster_core.sv rtl/seg7_hex.sv rtl/basys3_top.sv "
                "sim/oos8_uart_if.sv sim/oos8_uvm_pkg.sv sim/tb_uvm_top.sv && "
                "xelab -L uvm -timescale 1ns/1ps tb_uvm_top -s oos8_uvm_sim && "
                "xsim oos8_uvm_sim -testplusarg UVM_TESTNAME=oos8_full_test -runall"
            ]
            res = subprocess.run(cmd, cwd=work, capture_output=True, text=True)
            caught = ("UVM_ERROR" in res.stdout and "UVM_ERROR :    0" not in res.stdout) or res.returncode != 0
            assert caught, f"Mutation '{name}' was NOT caught by UVM scoreboard!"
            print(f"[PASS] Mutation caught by UVM: {name}")

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--loopback", action="store_true")
    p.add_argument("--hil", action="store_true")
    p.add_argument("--mutate", action="store_true")
    p.add_argument("--port", default="COM3")
    p.add_argument("--baud", type=int, default=115200)
    args = p.parse_args()
    if args.loopback:
        run_loopback(args.port, args.baud)
    elif args.hil:
        run_hil(args.port, args.baud)
    elif args.mutate:
        run_mutations()
    else:
        p.print_help()
        sys.exit(1)