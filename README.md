![MemoryPalace: one memory for all your agents](docs/art/banner.svg)

# MemoryPalace

One memory for all your agents. Python 3.13 daemon + CLI, running only on your computer. Files are the truth; indexes are disposable.

![Several agents save notes into one memory on your Mac; another agent recalls one](docs/art/flow.svg)

**Install:** follow [SETUP.md](SETUP.md).

- `docs/OPERATIONS.md`: day-to-day and advanced features
- `docs/restore.md`: restoring a backup
- `contracts/vault/SPEC.md`: the on-disk format
- Tests: `uv sync --frozen && uv run playwright install chromium && uv run pytest tests conformance`
- Tried on an Apple Silicon Mac only. The Codex and Gemini CLI commands are untested.

Code layers: `core <- store <- keeper <- server <- cli` (enforced by import-linter).
Comments that mention "design" or "brief" sections refer to planning documents that are not part of this package.

Licence: MIT, see [LICENSE](LICENSE).
