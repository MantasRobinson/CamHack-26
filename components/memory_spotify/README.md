# memory_spotify

- **Role:** Pure Byte-Addressable RAM (`SPOTIFY_RAM`)
- **App:** Spotify (`/v1/playlists/{id}/items`)
- **Port:** `5001` (configurable via `SPOTIFY_MEM_PORT`)
- **Status:** Implemented & verified (`13` pytest tests passing)

## Quick Start

```powershell
.\start_mem.ps1          # Live Spotify mode
.\start_mem.ps1 -Mock    # Offline in-memory mock mode
```

- **Live RAM Visualizer & Audio Player:** `http://127.0.0.1:5001/player`
- **API Docs:** `http://127.0.0.1:5001/docs`
- **Full Specification & Guide:** [SUBSYSTEM_SPOTIFY_MEMORY.md](./SUBSYSTEM_SPOTIFY_MEMORY.md)
