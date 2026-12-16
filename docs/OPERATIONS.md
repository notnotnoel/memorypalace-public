# Operations

Below, `palace` means `~/MemoryPalace/.venv/bin/palace`.

Commands that change the store directly need the service stopped (`sh ops/install-service.sh uninstall`, run the command,
then `sh ops/install-service.sh`). Commands marked `--code` need a 6-digit code from your authenticator app.
The advanced features below are covered by automated tests but have had little real-world use.

- **Needs you (review queue):** dashboard `/review`. The daemon proposes, you decide.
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
