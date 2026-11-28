# memory_spotify

- **Role:** Pure Byte-Addressable RAM (`SPOTIFY_RAM`)
- **App:** Spotify (`/v1/playlists/{id}/items`)
- **Port:** `5001` (configurable via `SPOTIFY_MEM_PORT`)
- **Status:** Implemented & verified (`17` pytest tests passing)
- **ROM size:** up to 256 instructions (`ROM_SIZE`, default 512 bytes = 1024 tracks). A load is one
  `PUT` of the first 100 tracks then `POST` appends of 100; the first fetch reads the ROM in pages of
  100 and caches it. Past the end of the program the ROM reads as `NOP`.

## Quick Start

```powershell
.\start_mem.ps1          # Live Spotify mode
.\start_mem.ps1 -Mock    # Offline in-memory mock mode
```

- **Live RAM Visualizer & Audio Player:** `http://127.0.0.1:5001/player`
- **API Docs:** `http://127.0.0.1:5001/docs`
- **Full Specification & Guide:** [SUBSYSTEM_SPOTIFY_MEMORY.md](./SUBSYSTEM_SPOTIFY_MEMORY.md)
