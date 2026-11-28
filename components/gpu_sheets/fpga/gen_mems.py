"""Generate the FPGA's ROM files from the same tables the Python emulator uses.

  font.mem     256 x 7 rows, 5 bits each (binary, bit 4 = leftmost pixel), index = code*7 + row
  decimal.mem  256 entries, 24 bits hex: ASCII digits of the byte, 00 where unused ("7" -> 370000)
  tiles.mem    256 entries, 1 hex digit: the palette colour of each tile byte
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from gpu_sheets.font import DECIMAL, ROM  # noqa: E402
from gpu_sheets.gpu import TILE_COLOURS  # noqa: E402


def main(out_dir: Path = HERE / "rtl") -> None:
    out_dir.mkdir(exist_ok=True)
    rows = []
    for code in range(256):
        for row in ROM[code]:
            rows.append("".join("1" if on else "0" for on in row))
    lf = "\n"   # write LF on every OS, as the repo stores them
    (out_dir / "font.mem").write_text(lf.join(rows) + lf, encoding="ascii", newline=lf)
    dec = []
    for v in range(256):
        digits = list(DECIMAL[v]) + [0] * (3 - len(DECIMAL[v]))
        dec.append("".join(f"{d:02X}" for d in digits))
    (out_dir / "decimal.mem").write_text(lf.join(dec) + lf, encoding="ascii", newline=lf)
    (out_dir / "tiles.mem").write_text(lf.join(f"{c:X}" for c in TILE_COLOURS) + lf, encoding="ascii",
                                       newline=lf)
    print(f"wrote {out_dir / 'font.mem'} ({len(rows)} rows), {out_dir / 'decimal.mem'} and tiles.mem")


if __name__ == "__main__":
    main()
