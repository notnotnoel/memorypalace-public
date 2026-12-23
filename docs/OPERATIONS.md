# Operations

Below, `palace` means `~/MemoryPalace/.venv/bin/palace`.

Commands that change the store directly need the service stopped (`sh ops/install-service.sh uninstall`, run the command,
then `sh ops/install-service.sh`). Commands marked `--code` need a 6-digit code from your authenticator app.
The advanced features below are covered by automated tests but have had little real-world use.

- **Overview:** buttons for the main jobs (add or find a memory, make a room, connect an agent, change its access, answer
  requests, close private data, back up) and a chat with the helper model. The chat reads all your memories, also private ones,
  uses only the local model, and is not saved. It shows "Inactive" when the model does not answer.
- **Rooms:** a room holds one project. **Memories**, **Rooms**, **Make a room**: choose who can read it, then give agents the room under **Agents**.
- **Needs you (review queue):** dashboard `/review`. The daemon proposes, you decide.
- **Access to private records:** agents may ask for one private topic (`palace_request_access`). The agent
  gives you a link (`/approve/ID`); type your 6-digit code there: one agent, one topic, 24 hours; family, health and money for
  one use. `/access` shows all requests, and each use is recorded. Do not type the code in a chat: the agent could use it.
  Ten wrong codes stop all codes for 5 minutes.
  Words that must never be shared go in `~/.palace/config.toml`: `[never_share]` with `terms = ["MyEmployer"]`.
  Known limit: a program that runs as your macOS user can still read the files in `~/.palace`.
- **Quality:** dashboard `/quality`. Each night the daemon puts useless records on a shelf (hidden, not deleted), tests the
  search and writes a report to `~/.palace/reports`; a summary comes each Sunday. After 30 days on the shelf a record is
  deleted for good. `[shelf]` with `keep_days = 0` in `config.toml` stops that.
- **Repair older records:** `palace repair --dry-run`, `palace repair`, `palace repair --undo RUN`. `palace clear-shelf --dry-run`
  shows what the clean-up would delete. `palace lock ID` makes a record private (for a session card, the whole session).
- **Helper model:** dashboard `/model` shows if the model works and lists the models of BaseRT, oMLX, LM Studio and Ollama on this
  computer. A model must answer a test before it is saved (in `~/.palace/model.json`; delete this file and restart to go back to the settings below).
  If an app needs a key, put `API_KEY=...` in `~/.palace/secrets/` in `basert.env`, `omlx.env`, `lmstudio.env` or `ollama.env`.
- **Choose the local model in the settings:** set `PALACE_MODEL` in `~/.palace/secrets/model.env`. If it is not set, the first model of the server is used.
  Any server with the OpenAI API works (`PALACE_OMLX_URL`, for example oMLX or BaseRT). On a Mac mini with 24 GB, Qwen3.5-9B at 4 bits gave
  the best session summaries for its size; larger models were slower and not better.
- **Import notes (Obsidian or a Markdown folder):** write a scope map, for example
  ```toml
  [[rule]]
  path = "Projects"
  room = "Builds/MyProject"
  scope = "shared"      # open | shared | private | work
  ```
  then `palace import map NOTES_FOLDER --map scope-map.toml --check --plain`, the same with `--sign`,
  then `palace import notes NOTES_FOLDER --map scope-map.toml`. Notes not covered by a rule are private.
- **Agent bus:** `palace bus register NAME PASSPORT [--topic room:X] --code CODE`. Agents then use
  `palace_agents`, `palace_send`, `palace_bus_inbox`. Held messages show on `/review`.
- **Sealed notes:** `palace seal "text" --code CODE`; `palace unseal ID`. The key lives in `~/.palace-owner/`.
  Back it up separately; a lost key cannot be recovered.
- **Export / import:** `palace export-passport FILE --code CODE`, `palace import-passport FILE NEWFOLDER`,
  `palace rebuild --home NEWFOLDER`. Other products: `export-adapter` / `import-adapter`.
- **Telegram notifications (optional, off):** run `TELEGRAM_BOT_TOKEN=... palace egress` in its own window, put
  `[telegram]` with `chat_ids = [...]` and `egress_url = "http://127.0.0.1:7730"` in `~/.palace/config.toml`,
  and copy `~/.palace-egress/secret` to `~/.palace/vault/secrets/egress.secret`.
- **Remote access (optional, off):** `palace tunnel client-add NAME PASSPORT --code CODE`, run the daemon with
  `--tunnel-port 7720`, and point an HTTPS tunnel at `127.0.0.1:7720` only, never at port 7710.
- **SDKs:** `sdk/python`, `sdk/typescript`.
