# Architecture (DRAFT, for the team to edit)

## Components

| Role | App | Folder | Branch | Port | Owner |
|------|-----|--------|--------|------|-------|
| Clock | Wikipedia | [clock_wikipedia](../components/clock_wikipedia/) | `feat/CLOCK` | 8001 | TBD |
| Control unit | n8n | [control_n8n](../components/control_n8n/) | `feat/CONTROL` | 5678 | TBD |
| ALU | Google Maps | [alu_maps](../components/alu_maps/) | `feat/ALU` | 8002 | TBD |
| Memory | Spotify | [memory_spotify](../components/memory_spotify/) | `feat/MEMORY` | 8003 | TBD |
| Hard drive | Lichess | [disk_lichess](../components/disk_lichess/) | `feat/DISK` | 8004 | TBD |
| Input | YouTube livestream | [input_youtube](../components/input_youtube/) | `feat/INPUT` | 8005 | TBD |
| Input | Barcode | [input_barcode](../components/input_barcode/) | `feat/INPUT` | 8005 | TBD |
| Output | Strava | [output_strava](../components/output_strava/) | `feat/OUTPUT` | 8006 | TBD |

## Data flow

```
                 Clock (Wikipedia)
                        | tick
                        v
Input ----------> Control (n8n) ----------> Output (Strava)
(YouTube /              ^
 barcode)               |
                        +--> ALU (Google Maps)
                        +--> Memory (Spotify)
                        +--> Disk (Lichess)
```

Control sends requests to ALU, Memory and Disk, and gets their results back before driving Output.
