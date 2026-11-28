"""The GPU. GpuEmulator is a software stand-in for the FPGA, with the same command set,
so the pipeline works before the board is ready. FpgaGpu talks to the real board over
UART (protocol in docs/interfaces/gpu_sheets.md).

Rendering is the GPU's job (it is the hardware), so the emulator may do arithmetic:
it plays the part of the silicon, not the glue.

Framebuffer: 64 x 52 pixels, 16-colour CGA palette. Text: 5x7 glyphs on a 6x8 grid,
so 10 columns x 6 rows, with a terminal-style cursor (PUTC) and scrolling.
Double buffering: in SYNC mode drawing goes to the back buffer and FLIP presents it;
in ASYNC mode drawing goes straight to the visible buffer, so a half-drawn frame can be
seen (tearing).

Tile map: 208 tile bytes at CPU addresses 0x30..0xFF, 16 columns x 13 rows of square 4x4-pixel
tiles covering the whole screen. Address 0x30 + row*16 + col: high nibble 3..F = row 0..12,
low nibble = column (so one tile right is +0x01, one tile down is +0x10). TILE/TFILL store the byte in tile memory and paint the tile's colour
(TILE_COLOURS) into the drawing target, so it follows the same buffering as other drawing.
Tile memory is memory, not picture: CLEAR and text scrolling don't change it.
"""

from __future__ import annotations

import threading

from .font import DECIMAL, GLYPH_H, GLYPH_W, ROM

WIDTH, HEIGHT = 64, 52
CELL_W, CELL_H = GLYPH_W + 1, GLYPH_H + 1
PALETTE = [  # CGA: index -> (r, g, b)
    (0, 0, 0), (0, 0, 170), (0, 170, 0), (0, 170, 170), (170, 0, 0), (170, 0, 170),
    (170, 85, 0), (170, 170, 170), (85, 85, 85), (85, 85, 255), (85, 255, 85),
    (85, 255, 255), (255, 85, 85), (255, 85, 255), (255, 255, 85), (255, 255, 255),
]
OPS = {  # name -> (opcode, number of arguments)
    "NOP": (0x00, 0), "CLEAR": (0x01, 1), "PIXEL": (0x02, 3), "LINE": (0x03, 5),
    "RECT": (0x04, 5), "CHAR": (0x05, 4), "PUTC": (0x06, 1), "PUTN": (0x07, 1),
    "COLOR": (0x08, 1), "CURSOR": (0x09, 2), "FLIP": (0x0A, 0),
    "TILE": (0x0B, 2), "TFILL": (0x0C, 4),
}
TILE_OPS = ("TILE", "TFILL")
DEFAULT_FG = 14  # yellow

TILE_BASE, TILE_COLS, TILE_ROWS, TILE_W, TILE_H = 0x30, 16, 13, 4, 4
NTILES = TILE_COLS * TILE_ROWS
# tile byte -> palette colour. Snake: empty, body (by the heading it left in: right, left,
# down, up), head, food, wall. Anything else is magenta so a bad byte is visible.
TILE_COLOURS = [5] * 256
TILE_COLOURS[0x00], TILE_COLOURS[0x01], TILE_COLOURS[0xFF] = 0, 2, 10
TILE_COLOURS[0x10], TILE_COLOURS[0xF0] = 3, 11
TILE_COLOURS[0x02], TILE_COLOURS[0x03], TILE_COLOURS[0x04] = 14, 12, 7


class GpuError(Exception):
    pass


def blank(color: int = 0) -> list[list[int]]:
    return [[color] * WIDTH for _ in range(HEIGHT)]


class GpuEmulator:
    name = "emulator"
    label = "GPU emulator (software stand-in for the FPGA)"

    def __init__(self):
        self.front = blank()
        self.back = blank()
        self.double_buffer = True
        self.cx = self.cy = 0
        self.fg = DEFAULT_FG
        self.frames = 0
        self.executed = 0
        self.tiles = [0] * NTILES
        self._lock = threading.Lock()

    @property
    def target(self) -> list[list[int]]:
        return self.back if self.double_buffer else self.front

    def set_sync_mode(self, mode: str) -> None:
        self.double_buffer = mode == "SYNC"

    def framebuffer(self) -> list[list[int]]:
        with self._lock:
            return [row[:] for row in self.front]

    def tile_map(self) -> list[int]:
        with self._lock:
            return self.tiles[:]

    def execute(self, op: str, args: list[int]) -> bool:
        """Run one command. Returns True if the visible picture may have changed."""
        if op not in OPS:
            raise GpuError(f"unknown GPU op {op!r}")
        need = OPS[op][1]
        if len(args) < need:
            raise GpuError(f"{op} needs {need} arguments, got {len(args)}")
        with self._lock:
            self.executed += 1
            getattr(self, "_" + op.lower())(*args[:need])
            return op == "FLIP" or not self.double_buffer

    # ---- commands ---------------------------------------------------------------
    def _nop(self):
        pass

    def _clear(self, c):
        fb = self.target
        for row in fb:
            row[:] = [c & 15] * WIDTH
        self.cx = self.cy = 0

    def _plot(self, x, y, c):
        if 0 <= x < WIDTH and 0 <= y < HEIGHT:
            self.target[y][x] = c & 15

    def _pixel(self, x, y, c):
        self._plot(x, y, c)

    def _line(self, x0, y0, x1, y1, c):  # Bresenham, as the hardware line unit does it
        dx, dy = abs(x1 - x0), -abs(y1 - y0)
        sx, sy = (1 if x0 < x1 else -1), (1 if y0 < y1 else -1)
        err = dx + dy
        while True:
            self._plot(x0, y0, c)
            if x0 == x1 and y0 == y1:
                return
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x0 += sx
            if e2 <= dx:
                err += dx
                y0 += sy

    def _rect(self, x, y, w, h, c):
        for yy in range(y, y + h):
            for xx in range(x, x + w):
                self._plot(xx, yy, c)

    def _char(self, x, y, code, c):
        for r, row in enumerate(ROM[code & 255]):
            for col, on in enumerate(row):
                if on:
                    self._plot(x + col, y + r, c)

    def _scroll(self):
        fb = self.target
        del fb[:CELL_H]
        fb.extend([[0] * WIDTH for _ in range(CELL_H)])
        self.cy -= CELL_H

    def _putc(self, code):
        code &= 255
        if code == 10:  # newline
            self.cx, self.cy = 0, self.cy + CELL_H
        else:
            if self.cx + GLYPH_W > WIDTH:  # wrap
                self.cx, self.cy = 0, self.cy + CELL_H
            if self.cy + GLYPH_H > HEIGHT:
                self._scroll()
            self._rect(self.cx, self.cy, CELL_W, CELL_H, 0)   # erase the cell first
            self._char(self.cx, self.cy, code, self.fg)
            self.cx += CELL_W
        if self.cy + GLYPH_H > HEIGHT:
            self._scroll()

    def _putn(self, value):
        for digit in DECIMAL[value & 255]:
            self._putc(digit)

    def _color(self, c):
        self.fg = c & 15

    def _cursor(self, x, y):
        self.cx, self.cy = x, y

    def _flip(self):
        self.front = [row[:] for row in self.back]
        self.frames += 1

    def _set_tile(self, row, col, value):
        self.tiles[row * TILE_COLS + col] = value & 255
        self._rect(col * TILE_W, row * TILE_H, TILE_W, TILE_H, TILE_COLOURS[value & 255])

    def _tile(self, addr, value):
        if not TILE_BASE <= addr < TILE_BASE + NTILES:
            raise GpuError(f"BAD_ADDRESS: tile address {addr:#04x} is not in {TILE_BASE:#04x}..0xFF")
        self._set_tile((addr - TILE_BASE) // TILE_COLS, (addr - TILE_BASE) % TILE_COLS, value)

    def _tfill(self, addr, w, h, value):  # w x h tiles from addr, clipped at the map's edges
        if not TILE_BASE <= addr < TILE_BASE + NTILES:
            raise GpuError(f"BAD_ADDRESS: tile address {addr:#04x} is not in {TILE_BASE:#04x}..0xFF")
        r0, c0 = (addr - TILE_BASE) // TILE_COLS, (addr - TILE_BASE) % TILE_COLS
        for row in range(r0, min(r0 + h, TILE_ROWS)):
            for col in range(c0, min(c0 + w, TILE_COLS)):
                self._set_tile(row, col, value)


class FpgaGpu:
    """Placeholder for the real board: sends the same commands over UART.

    Wire format (see docs/interfaces/gpu_sheets.md): 8-byte frames
    [0xA5, opcode, a, b, c, d, e, checksum] and a 3-byte ack [0x5A, opcode, status].
    Framebuffer readback: opcode 0x0F returns WIDTH*HEIGHT nibbles packed 2 per byte.
    Tile readback: opcode 0x0D returns the NTILES (208) tile bytes. Neither has an ack.
    """
    name = "fpga"

    def __init__(self, port: str, baud: int = 115200):
        try:
            import serial  # pyserial
        except ImportError as e:
            raise GpuError("FPGA mode needs pyserial: pip install pyserial") from e
        self.port_name = port
        self.ser = serial.Serial(port, baud, timeout=2)
        self.frames = self.executed = 0
        self.double_buffer = True
        self._fb = blank()
        self._tiles = [0] * NTILES
        self._lock = threading.Lock()

    @property
    def label(self) -> str:
        return f"FPGA GPU on {self.port_name}"

    def set_sync_mode(self, mode: str) -> None:
        self.double_buffer = mode == "SYNC"
        self._send(0x0E, [1 if self.double_buffer else 0])   # SETMODE

    def _send(self, opcode: int, args: list[int]) -> None:
        a = (list(args) + [0] * 5)[:5]
        body = [opcode] + a
        frame = bytes([0xA5] + body + [sum(body) & 0xFF])
        self.ser.write(frame)
        ack = self.ser.read(3)
        if len(ack) == 3 and ack[0] == 0x5A and ack[1] == opcode and ack[2] == 3:
            raise GpuError(f"BAD_ADDRESS: the FPGA rejected tile address {a[0]:#04x}")
        if len(ack) != 3 or ack[0] != 0x5A or ack[1] != opcode or ack[2] != 0:
            raise GpuError(f"bad ack from FPGA for opcode {opcode:#04x}: {ack!r}")

    def execute(self, op: str, args: list[int]) -> bool:
        with self._lock:
            self._send(OPS[op][0], args)
            self.executed += 1
            if op == "FLIP":
                self.frames += 1
            return op == "FLIP" or not self.double_buffer

    def framebuffer(self) -> list[list[int]]:
        with self._lock:
            self.ser.write(bytes([0xA5, 0x0F, 0, 0, 0, 0, 0, 0x0F]))
            raw = self.ser.read(WIDTH * HEIGHT // 2)
            if len(raw) == WIDTH * HEIGHT // 2:
                px = [n for byte in raw for n in (byte >> 4, byte & 15)]
                self._fb = [px[r * WIDTH:(r + 1) * WIDTH] for r in range(HEIGHT)]
            return [row[:] for row in self._fb]

    def tile_map(self) -> list[int]:
        with self._lock:
            self.ser.write(bytes([0xA5, 0x0D, 0, 0, 0, 0, 0, 0x0D]))
            raw = self.ser.read(NTILES)
            if len(raw) != NTILES:
                raise GpuError(f"TDUMP returned {len(raw)} of {NTILES} tile bytes: the board runs an "
                               f"older bitstream (16 x 8 board?); rebuild and reprogram it (fpga/README.md)")
            self._tiles = list(raw)
            return self._tiles[:]
