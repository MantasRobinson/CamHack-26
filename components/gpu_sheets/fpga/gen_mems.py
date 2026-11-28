"""Generate the FPGA's ROM files from the same tables the Python emulator uses.

  font.mem     256 x 7 rows, 5 bits each (binary, bit 4 = leftmost pixel), index = code*7 + row
  decimal.mem  256 entries, 24 bits hex: ASCII digits of the byte, 00 where unused ("7" -> 370000)
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

from gpu_sheets.font import DECIMAL, ROM  # noqa: E402


def main(out_dir: Path = HERE / "rtl") -> None:
    out_dir.mkdir(exist_ok=True)
    rows = []
    for code in range(256):
        for row in ROM[code]:
            rows.append("".join("1" if on else "0" for on in row))
    (out_dir / "font.mem").write_text("\n".join(rows) + "\n", encoding="ascii")
    dec = []
    for v in range(256):
        digits = list(DECIMAL[v]) + [0] * (3 - len(DECIMAL[v]))
        dec.append("".join(f"{d:02X}" for d in digits))
    (out_dir / "decimal.mem").write_text("\n".join(dec) + "\n", encoding="ascii")
    print(f"wrote {out_dir / 'font.mem'} ({len(rows)} rows) and {out_dir / 'decimal.mem'}")


if __name__ == "__main__":
    main()
