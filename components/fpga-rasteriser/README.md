# Shelly Basys 3 2D Rasteriser (SystemVerilog + UVM 1.2)

Hardware-in-the-loop 16-opcode 2D rasteriser targeting the **Digilent Basys 3 (Xilinx Artix-7 `xc7a35tcpg236-1`)**, built for **Shelly**—a 9-platform custom-ISA 8-bit computer that won **2nd Place (£500) at CamHack 2026**.

Because the Shelly cloud CPU runs at ~0.2 Hz with 32 bytes of Spotify playlist RAM, rendering a 64×52 pixel display in software is infeasible. This FPGA offloads all framebuffer storage, tile expansion, Bresenham line/rectangle rasterisation, and 5×7 font blitting into 100 MHz Artix-7 silicon, streaming finished frames back over USB-UART to paint live pixel art in **Google Sheets** while keeping the Python host bus strictly stateless (zero rendering arithmetic in glue code).

---

## Architecture

```text
               [100 MHz sys_clk, 2-FF synced btnC & sw[1:0]]
                                     │
RsRx ──► uart_rx ──► rx_fifo ──► cmd_framer ──► raster_core ──► tx_fifo ──► uart_tx ──► RsTx
        (2-FF CDC)   (64×8b       (0xA5 + sum    (valid/ready,   (64×8b      (shift reg)
                      LUTRAM)      + watchdog)    16 opcodes)     LUTRAM)
                         │                            │               ▲
                         └─────── sw[0] loopback ─────┼───────────────┘
                                                      ├──► fb_mem: back_mem & front_mem (2× RAMB18E1)
                                                      ├──► tile_mem: 208×8b memory-mapped RAM (0x30..0xFF)
                                                      └──► sync ROMs: font.mem, decimal.mem, tiles.mem
```

### Key Hardware Features
* **Decoupled Streaming Pipeline:** Full `valid`/`ready` backpressure across `rx_fifo` (64×8b), `cmd_framer`, `raster_core`, and `tx_fifo` (64×8b), allowing back-to-back command bursts with zero dropped frames and full-rate UART readback.
* **16-Opcode Graphics ISA:** Single-pixel/cycle **Bresenham line** (multiplier-free integer datapath) and **rectangle** engines, **memory-mapped 16×13 tile RAM** (`0x30–0xFF`, 4×4 pixels/tile), hardware 5×7 bitmap font & decimal lookup ROMs, and 10×6 terminal text with pipelined 8-row hardware `SCROLL`.
* **Double-Buffered BRAM:** Separate `back_mem` and `front_mem` simple dual-port BRAMs (64×52 × 4-bit = 3,328 pixels each) with a pipelined 1-pixel/cycle `FLIP` (~33 µs @ 100 MHz) to prevent frame tearing (`SETMODE 1` SYNC vs. `SETMODE 0` ASYNC).
* **Protocol Hardening & Board Telemetry:** `(* ASYNC_REG = "TRUE" *)` 2-FF CDC synchronisers, start-bit glitch rejection, framing-error detection, 10 ms inter-byte framer watchdog, `sw[0]` hardware UART loopback, and live 7-segment / 16-LED diagnostics.

---

## Implementation & Verification Results

### Vivado Implementation (`xc7a35tcpg236-1` @ 100 MHz)

| Metric | Result | Available | Utilisation / Status |
| :--- | :---: | :---: | :---: |
| **Slice LUTs** | **890** | 20,800 | **4.28%** |
| **Block RAM Tiles** | **2** (`4 × RAMB18E1`) | 50 (`100 × RAMB18`) | **4.00%** (`back_mem`, `front_mem`, `font_rom`, `dec_rom`) |
| **Setup Slack (WNS)** | **+2.393 ns** | 10.000 ns period | **0 / 2,254 failing** ($F_{\max} \approx 131.5\text{ MHz}$) |
| **Hold Slack (WHS)** | **+0.072 ns** | — | **0 / 2,254 failing** |
| **Pulse Width (WPWS)** | **+3.750 ns** | — | **0 / 731 failing** |

### UVM 1.2 Verification (Vivado Simulator `xsim` 2025.2)

| Check | Result |
| :--- | :--- |
| **Test Suite (`oos8_full_test`)** | Directed all-opcodes + Snake + error suite, 8-command zero-gap FIFO burst, 40 constrained-random commands |
| **Pin-Level Scoreboard** | **88 commands** / **8,979 serial bytes** checked pixel-exact against golden model — **0 mismatches** |
| **UVM Severity Counts** | **0 `UVM_WARNING`**, **0 `UVM_ERROR`**, **0 `UVM_FATAL`** |
| **Functional Coverage** | **100.00%** across all 16 opcodes, illegal opcodes, checksum errors, tile bounds, buffering modes, and bursts |
| **Mutation Testing** | `tools/hw_test.py --mutate` injects Bresenham sign, font mirror, and checksum-bypass faults to verify scoreboard sensitivity |

---

## Wire Protocol (115,200 8N1)

* **Host → FPGA (8-byte command frame):** `[0xA5, op, a, b, c, d, e, checksum]` where `checksum = (op + a + b + c + d + e) & 0xFF`.
* **FPGA → Host (3-byte ACK):** `[0x5A, op, status]` for all commands except `TDUMP` and `DUMP`.
  * Status codes: `0x00` OK, `0x01` unknown opcode, `0x02` bad checksum, `0x03` tile address `< 0x30`.

| Opcode | Name | Arguments (`a, b, c, d, e`) | Behaviour |
| :---: | :--- | :--- | :--- |
| `0x00` | `NOP` | — | No-op; returns ACK |
| `0x01` | `CLEAR` | `c` | Fill active buffer with colour `c[3:0]`; reset cursor to `(0, 0)` |
| `0x02` | `PIXEL` | `x, y, c` | Plot single clipped pixel at `(x, y)` |
| `0x03` | `LINE` | `x0, y0, x1, y1, c` | Bresenham integer line across all 8 octants |
| `0x04` | `RECT` | `x, y, w, h, c` | Filled rectangle (`w × h`) |
| `0x05` | `CHAR` | `x, y, code, c` | Blit 5×7 glyph from `font.mem` |
| `0x06` | `PUTC` | `code` | Terminal character with line wrap and 8-row hardware `SCROLL` |
| `0x07` | `PUTN` | `val` | Print decimal `0–255` via `decimal.mem` and `PUTC` |
| `0x08` | `COLOR` | `c` | Set terminal foreground colour |
| `0x09` | `CURSOR` | `x, y` | Set terminal cursor position |
| `0x0A` | `FLIP` | — | Pipelined copy `back_mem -> front_mem`; increment frame counter |
| `0x0B` | `TILE` | `addr, val` | Write tile `addr` (`0x30–0xFF`) and paint 4×4 block via `tiles.mem` |
| `0x0C` | `TFILL` | `addr, w, h, val` | Fill clipped `w × h` tile region |
| `0x0D` | `TDUMP` | — | Stream 208 tile bytes in address order (no ACK) |
| `0x0E` | `SETMODE` | `m` | `m[0] = 1` double-buffered (SYNC); `0` single-buffered (ASYNC) |
| `0x0F` | `DUMP` | — | Stream 1,664 packed pixel bytes from `front_mem` (2 px/byte, no ACK) |

---

## Basys 3 Controls & Telemetry

| I/O | Function |
| :--- | :--- |
| `btnC` | Synchronous system reset (clears FSMs, FIFOs, counters, and sticky error LEDs) |
| `sw[0]` | `0` = normal rasteriser mode; `1` = hardware UART loopback (`rx_fifo -> tx_fifo`) |
| `sw[1]` | 7-segment display mode: `0` = hex `FLIP` frame count; `1` = hex total commands executed |
| `led[7:0]` | Last executed opcode |
| `led[12:8]` | Sticky error flags: `[8]` TX FIFO ovf, `[9]` RX FIFO ovf, `[10]` UART framing err, `[11]` watchdog timeout, `[12]` core err |
| `led[15:13]` | Status: `[13]` loopback active, `[14]` core busy, `[15]` double-buffered mode (`dbl`) |

---

## Repository Layout

```text
fpga/
├── rtl/
│   ├── oos8_pkg.sv          # Shared opcodes, status codes, geometry, cmd_t struct
│   ├── uart_rx.sv           # 8N1 UART RX (2-FF ASYNC_REG CDC, glitch + stop-bit checks)
│   ├── uart_tx.sv           # 8N1 UART TX (valid/ready shift register)
│   ├── sync_fifo.sv         # Parameterised FWFT distributed-RAM FIFO
│   ├── cmd_framer.sv        # 0xA5 frame parser, modular checksum, timeout watchdog
│   ├── fb_mem.sv            # Dual-BRAM framebuffers + tile RAM + synchronous ROMs
│   ├── raster_core.sv       # 16-opcode rasteriser & pipelined FLIP/SCROLL/DUMP engine
│   ├── seg7_hex.sv          # 4-digit multiplexed hexadecimal 7-segment driver
│   └── basys3_top.sv        # Top-level integration, loopback mux, LED/7-seg telemetry
├── mem/                     # Generated ROM tables (font.mem, decimal.mem, tiles.mem)
├── constraints/
│   └── basys3.xdc           # Basys 3 pinout & 100 MHz timing constraints
├── sim/
│   ├── oos8_uart_if.sv      # SystemVerilog serial interface
│   ├── oos8_uvm_pkg.sv      # UVM 1.2 driver, monitor, golden scoreboard, coverage, sequences
│   └── tb_uvm_top.sv        # Top-level UVM testbench
├── scripts/
│   ├── run_uvm.bat          # Vivado xsim UVM 1.2 batch runner
│   ├── build.tcl            # Non-project Vivado synthesis, PnR, reports, and bitstream
│   └── program.tcl          # Vivado JTAG programming script
└── tools/
    ├── gen_mems.py          # Deterministic ROM table generator
    └── hw_test.py           # Physical loopback, live HIL verifier, and UVM mutation runner
```

---

## Quickstart (Vivado CLI)

Run from the `fpga/` directory inside a command shell with Vivado's `settings64.bat` (or `settings64.sh`) sourced:

```bat
:: 1. Generate font.mem, decimal.mem, and tiles.mem
python tools\gen_mems.py

:: 2. Run Vivado UVM 1.2 verification (directed + burst + constrained-random)
scripts\run_uvm.bat

:: 3. Run automated RTL mutation checks against the UVM scoreboard
python tools\hw_test.py --mutate

:: 4. Synthesise, close 100 MHz timing, and generate build/basys3_top.bit
vivado -mode batch -source scripts\build.tcl

:: 5. Program Basys 3 and verify live silicon over USB-UART
vivado -mode batch -source scripts\program.tcl
python tools\hw_test.py --loopback --port COM3   :: with sw[0] UP
python tools\hw_test.py --hil      --port COM3   :: with sw[0] DOWN
```
