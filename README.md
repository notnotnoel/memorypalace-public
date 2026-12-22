![MemoryPalace: one memory for all your agents](docs/art/banner.svg)

# MemoryPalace

One memory for all your agents. Python 3.13 daemon + CLI, running only on your computer. Files are the truth; indexes are disposable.

![Several agents save notes into one memory on your Mac; another agent recalls one](docs/art/flow.svg)

![What MemoryPalace can do: five types of memory with their own half-life, natural decay, and nine more features such as a start brief, hand-offs, private topics and automatic clean-up.](docs/art/features.svg)

**Install:** follow [SETUP.md](SETUP.md).

## What the latest upgrade changed

**Problem:** the store kept almost everything, but agents did not get enough of it back. Search missed long and old notes, the store held
many blank or repeated records, and start briefs were often empty.

**Upgrades:** rank by relevance and not by age, notes split into parts, past sessions in search, a check before each save, a clean-up you
can undo, approval of private topics with a 6-digit code, and a nightly test.

**Uplift**, measured on one real store. Results after the upgrade are rounded to the nearest 10%. Low results before it are given as an upper limit (<):

| Test | Before | After |
|---|---|---|
| Correct note in the first 3 results (headings not used for tuning) | <40% | **90%** |
| Hand-written questions answered, agent with access to all open rooms | <50% | **80%** |
| Start briefs with content | <40% | **100%** |
| Blank, repeated or test records | about 50% | **<1%** |

All tests, the method and the limits: [docs/RESULTS.md](docs/RESULTS.md).

## More

- `docs/RESULTS.md`: the problem, the upgrades and the measured uplift
- `docs/OPERATIONS.md`: day-to-day and advanced features
- `docs/restore.md`: restoring a backup
- `contracts/vault/SPEC.md`: the on-disk format
- Tests: `uv sync --frozen && uv run playwright install chromium && uv run pytest tests conformance`
- Tried on an Apple Silicon Mac only. The Codex and Gemini CLI commands are untested.

Code layers: `core <- store <- keeper <- server <- cli` (enforced by import-linter).
Comments that mention "design" or "brief" sections refer to planning documents that are not part of this package.

Licence: MIT, see [LICENSE](LICENSE).
