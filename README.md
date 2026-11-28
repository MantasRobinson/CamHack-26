**CamHack 26**

# The Out-of-Sync Computer

A working 8-bit computer whose parts are everyday apps, built for CamHack 2026 (theme: "Out of Sync").
Our code only moves data between apps and never computes: the real work happens inside a misused app.

## Components

| Role | App | Folder | Branch | Port | Owner |
|------|-----|--------|--------|------|-------|
| Clock | Wikipedia | [clock_wikipedia](components/clock_wikipedia/) | `feat/CLOCK` | 8001 | TBD |
| Control unit | n8n | [control_n8n](components/control_n8n/) | `feat/CONTROL` | 5678 | TBD |
| ALU | Google Maps | [alu_maps](components/alu_maps/) | `feat/ALU` | 8002 | TBD |
| Memory | Spotify | [memory_spotify](components/memory_spotify/) | `feat/MEMORY` | 8003 | TBD |
| Hard drive | Lichess | [disk_lichess](components/disk_lichess/) | `feat/DISK` | 8004 | TBD |
| Input | YouTube livestream | [input_youtube](components/input_youtube/) | `feat/INPUT` | 8005 | TBD |
| Input | Barcode | [input_barcode](components/input_barcode/) | `feat/INPUT` | 8005 | TBD |
| Output | Strava | [output_strava](components/output_strava/) | `feat/OUTPUT` | 8006 | TBD |
| Telemetry relay | — | — | — | 8080 (`ws://localhost:8080/telemetry`) | Gareth (with n8n) |

See [CONVENTIONS.md](CONVENTIONS.md) before contributing, and [docs/architecture.md](docs/architecture.md).
