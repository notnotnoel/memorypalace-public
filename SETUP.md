# MemoryPalace setup

One memory shared by your AI agents. It runs only on your own computer. You start with an empty memory.

**You need:** a Mac, internet for the first install, an authenticator app (Google Authenticator, 1Password, etc.)
and at least one AI agent (Claude Code, Codex, Gemini CLI, or any app that supports MCP, the standard way agents plug in tools).
**No API key or paid service is required.**

Type the commands below in the Terminal app.

## 1. Install

Get the code into your home folder from GitHub (if macOS offers to install developer tools, accept, then run it again):

```sh
git clone https://github.com/notnotnoel/memorypalace-public.git ~/MemoryPalace
```

Got `MemoryPalace.zip` instead? Save it to your Downloads folder and run `unzip ~/Downloads/MemoryPalace.zip -d ~`
(if your browser already unzipped it, move the `MemoryPalace` folder into your home folder).

Then install the tool that fetches the Python packages:

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh      # installs "uv", the Python package manager
```

Close Terminal, open it again, then:

```sh
cd ~/MemoryPalace
uv sync --frozen --no-dev
```

## 2. Create your own keys

```sh
.venv/bin/palace init
```

It prints `totp_secret`. In your authenticator app choose "enter a setup key" and paste it. Keep it private.
This creates your own empty memory in `~/.palace`.

## 3. Choose which folders your agents can share

```sh
cp ops/config.example.toml ~/.palace/config.toml
open -e ~/.palace/config.toml
```

Replace the example line with your own project folders. Work done in other folders is stored as private.

## 4. Start the service

```sh
sh ops/install-service.sh
```

It now starts by itself at every login. Open <http://127.0.0.1:7710> and sign in with the 6-digit code.
The status "Working, but the helper model is off" is normal until you add a local model (step 8).

## 5. Connect your agents

On the dashboard press **Connect an agent**, type a name (for example `claude-code`), choose its rooms, press **Connect**.
The page shows the command for each tool. For example:

| Agent | Command |
|---|---|
| Claude Code | `claude mcp add -s user palace -- ~/MemoryPalace/.venv/bin/palace mcp --agent claude-code` |
| Codex | `codex mcp add palace -- ~/MemoryPalace/.venv/bin/palace mcp --agent codex` |
| Gemini CLI | `gemini mcp add palace ~/MemoryPalace/.venv/bin/palace mcp --agent gemini` |
| Other apps | command: full path to `.venv/bin/palace`, arguments: `mcp --agent NAME` |

Add one client per agent, using the same name in the command.

## 6. Claude Code only: capture sessions automatically

```sh
.venv/bin/palace install-harness claude-code --dry-run    # shows what will change
.venv/bin/palace install-harness claude-code              # does it (keeps a backup of your settings)
```

## 7. Check that it works

This saves a note and finds it again, using the client named `claude-code` from step 5:

```sh
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"palace_retain","arguments":{"text":"Test note: the blue pineapple is ready.","room":"Builds/Test"}}}' | .venv/bin/palace mcp --agent claude-code
printf '%s\n' '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"palace_recall","arguments":{"query":"blue pineapple"}}}' | .venv/bin/palace mcp --agent claude-code
```

The second answer should contain "blue pineapple". Then start your agent and ask:
"Search the Palace for blue pineapple."

## 8. Optional extras

- **Local AI model:** copy `ops/model.env.example` to `~/.palace/secrets/model.env` (make the `secrets` folder first),
  fill it in, run `sh ops/install-service.sh` again. Later you can see and change the model on the dashboard: **Care**, **Helper model**.
- **Bring in past Claude Code sessions** (last 62 days). Stop the service first, then start it again:
  ```sh
  sh ops/install-service.sh uninstall
  .venv/bin/palace import-claude
  sh ops/install-service.sh
  ```
- **OpenCode and OpenBot users:** neither runs the Claude Code hooks, so run
  `.venv/bin/python hooks/palace-openbot-sync.py` on a schedule (for example every 15 minutes).
  It copies new OpenCode chats (desktop or inside OpenBot) and OpenBot's Claude sessions, replays events the hook set aside,
  and exits 1 if something could not be sent. For OpenBot tools, connect with a client named `openbot`.
- **Daily limit:** session capture allows 200,000 events per agent per day, separate from the limit on saved memories.
- **Back up** (stop the service first, as above): `.venv/bin/palace backup ~/PalaceBackup`.
  Without the `restic` tool installed, the backup is **not encrypted**.
- Notes import, sharing rules and advanced features: `docs/OPERATIONS.md`.

## If something is wrong

- Service log: `~/.palace/log/serve.err`
- "Another Palace process is running": stop the service before running that command.
- Agent says "Palace is not reachable": run `sh ops/install-service.sh`.
- `server/discover` warnings in that log are harmless.
- Agent finds nothing: check the folder is listed in `~/.palace/config.toml`.

## Remove it

```sh
.venv/bin/palace install-harness claude-code --revert
claude mcp remove -s user palace
sh ops/install-service.sh uninstall
```

Your memory stays in `~/.palace` until you delete that folder yourself.
