# Conventions

**Project rule:** our code only moves data between apps and never computes. Real work happens inside a misused app.

## Tooling

- Python 3.11+. One venv per component at `components/<name>/.venv`. `pyproject.toml` with src layout.
- ruff for lint and format (shared root `ruff.toml`, line length 100). pytest for tests.
- Frontend: vanilla HTML/CSS/JS, no build step, no CDNs or external fonts (venue Wi-Fi may fail).

## Naming

- Component folders and Python packages: `<role>_<app>` in snake_case (`alu_maps`, `clock_wikipedia`, ...).
- Python: modules and functions `snake_case`, classes `PascalCase`, constants `UPPER_SNAKE`.
- Units are always in the name as a suffix: `latency_ms`, `distance_m`, `timeout_s`.
- Data words are 8-bit unsigned integers 0..255 in JSON, never bit strings. `bit_index` 0 is the LSB.
  Bit strings appear only in UIs, MSB on the left.
- Env vars: `<COMPONENT>_<NAME>` in UPPER_SNAKE (`ALU_PORT`, `SPOTIFY_CLIENT_ID`).
- Docs files: `lower-kebab-case.md`.

## Git

- `main` holds only shared scaffolding and merged, working components. No component work directly on main.
- Branches: `feat/<COMPONENT>` in capitals: `feat/ALU`, `feat/CLOCK`, `feat/CONTROL`, `feat/MEMORY`,
  `feat/DISK`, `feat/INPUT`, `feat/OUTPUT`. Fixes: `fix/<COMPONENT>-<short-slug>`.
- A component branch edits only `components/<name>/` and `docs/interfaces/<name>.md`.
  Anything else goes in a separate small PR to main.
- Commits use Conventional Commits: `<type>(<scope>): <summary>`.
  - Types: `feat`, `fix`, `chore`, `docs`, `test`, `refactor`.
  - Scopes: `alu`, `clock`, `control`, `memory`, `disk`, `input`, `output`, `repo`.
- Always stage explicit paths. Never `git add -A` or `git add .` (two agents may share one working tree).
- Never force push a shared branch. Never switch branches inside a working tree another agent is using.

## Service contract

Applies to every component that runs a service.

- HTTP on localhost. Ports:

  | control (n8n) | clock | alu  | memory | disk | input | output |
  |---------------|-------|------|--------|------|-------|--------|
  | 5678          | 8001  | 8002 | 8003   | 8004 | 8005  | 8006   |

- `GET /health` is required.
- Every JSON response uses one envelope:

  ```
  {"ok": bool, "data": object | null, "error": {"code": str, "message": str} | null, "replay": bool}
  ```

- Busy returns 409 with code `BUSY`. Errors never silently produce values.
- Each component documents its contract in `docs/interfaces/<name>.md` before implementing it.
  Changing a contract means telling the team.

## Record / replay

- Each component supports `--record` and `--replay`. Tapes live in `components/<name>/tapes/*.jsonl`,
  are kept small and are committed, so the demo survives a Wi-Fi failure.
- Replayed data is always marked `replay: true`.

## Secrets

- `.env` lives at the repo root and is never committed. Update `.env.example` whenever a variable is added.
