#!/usr/bin/env python3
"""Send OpenBot (Claude runtime) transcripts and OpenCode sessions to the running Palace daemon, observer passport.

Neither loads ~/.claude/settings.json hooks, so this replays what they stored. The daemon scrubs and dedupes.
Only sessions that changed since the last good send go out, in batches. Also replays the hook spool. Exits 1 if anything could not be sent. usage: palace-openbot-sync.py [--days N]
"""
import http.client
import json
import os
import re
import socket
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from palace.keeper.scrub import is_credential_path  # noqa: E402
from palace.keeper.transcripts import transcript_events  # noqa: E402  (read-only parse, no vault lock)

HOME = Path.home()
SOCK = os.environ.get("PALACE_SOCK", str(HOME / ".palace/run/palace.sock"))
PROJECTS = Path(os.environ.get("CLAUDE_PROJECTS", HOME / ".claude/projects"))
OPENCODE_DB = Path(os.environ.get("OPENCODE_DB", HOME / ".local/share/opencode/opencode.db"))
STATE = Path(os.environ.get("PALACE_SYNC_STATE", HOME / ".palace/openbot-sync-state.json"))
SPOOL = Path(os.environ.get("PALACE_SPOOL", HOME / ".palace/spool/claude-code.jsonl"))
BATCH = 200
SECRET_TOOLS = re.compile(r"save_api_key|save_vault_item|save_mcp_server")  # their arguments are raw secrets
INJECTED = re.compile(r"<(openbot[\w-]*|agent_profile)>[\s\S]*?</\1>")  # OpenBot's own instructions, not the user's words
TOOLS = {"shell": "Bash", "read": "Read", "edit": "Edit", "write": "Write", "patch": "Edit", "grep": "Grep", "glob": "Glob"}


class Conn(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCK)


def send(harness, sid, cwd, evs):
    for i in range(0, len(evs), BATCH):
        c = Conn("palace", timeout=60)
        c.request("POST", "/v1/observe", json.dumps({"session_id": sid, "harness": harness, "cwd": cwd, "events": evs[i:i + BATCH]}),
                  {"Content-Type": "application/json", "X-Palace-Agent": "observer"})
        r = c.getresponse()
        body = r.read().decode(errors="replace")
        c.close()
        if r.status != 200:
            raise RuntimeError(f"{r.status} {body[:200]}")
        yield json.loads(body)["accepted"]


def tool_event(part):
    state = part.get("state") or {}
    if state.get("status") not in ("completed", "error"):
        return None
    name, inp = part.get("name", ""), state.get("input")
    inp = dict(inp) if isinstance(inp, dict) else {}
    for old, new in (("oldString", "old_string"), ("newString", "new_string")):  # names the daemon drops for credential files
        if old in inp:
            inp[new] = inp.pop(old)
    if name == "patch":  # the file names live inside the patch text
        files = re.findall(r"^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (.+)$", str(inp.get("patchText", "")), re.M)
        secret = next((f for f in files if is_credential_path(f.strip())), None)
        if files:
            inp = {"file_path": secret.strip()} if secret else {**inp, "file_path": files[0].strip()}
    content = state.get("content") or []
    resp = "\n".join(c.get("text", "") for c in content if isinstance(c, dict)) or json.dumps(state.get("error") or "")
    return {"hook_event_name": "PostToolUse", "tool_name": TOOLS.get(name, name), "tool_input": inp, "tool_response": resp,
            "tool_use_id": part.get("id"), "exit_code": (state.get("metadata") or {}).get("exit")}


def opencode_events(db, sid):
    out, last, finished, readable = [], None, False, False
    parts = {}
    for mid, data in db.execute("select message_id, data from session_part where session_id=? order by message_id, ordinal", (sid,)):
        parts.setdefault(mid, []).append(json.loads(data))
    for mid, kind, created, data in db.execute("select id, type, time_created, data from session_message where session_id=? order by seq", (sid,)):
        t = created / 1000
        if kind == "user":
            # a restarted chat replays old history before the new message: keep only the new one
            text = json.loads(data)["text"].split("--- current message ---")[-1]
            text = INJECTED.sub("", text).strip()
            if text:
                out.append({"hook_event_name": "UserPromptSubmit", "prompt": text, "t": t, "session_id": sid})
        elif kind == "assistant":
            finished = finished or json.loads(data).get("finish") == "stop"
            for p in parts.get(mid, []):
                readable = readable or p.get("type") in ("text", "tool")
                if p.get("type") == "text" and p.get("text", "").strip():
                    last = {"hook_event_name": "Stop", "summary": p["text"].strip()[:1500], "t": t, "eid": f"stop-{mid}-{len(p['text'])}"}
                elif p.get("type") == "tool" and (ev := tool_event(p)):
                    out.append({**ev, "t": t, "session_id": sid})
    if finished and not readable:
        raise RuntimeError("OpenCode chat format changed: a finished answer has no readable parts")
    if out and last:  # the session's closing words become the card's "Checkpoint" line
        out.append({**last, "session_id": sid})
    return out


def claude_sessions(cutoff, seen_before):
    for f in sorted(PROJECTS.glob("-Users-*-OpenBot-Agents-*/*.jsonl")):
        st = f.stat()
        if st.st_mtime >= cutoff:
            yield "claude-code", f"claude:{f.stem}", f"{st.st_mtime_ns}:{st.st_size}", lambda f=f: transcript_events(f)


def opencode_sessions(cutoff, seen_before):
    if not OPENCODE_DB.exists():
        if seen_before:
            raise RuntimeError(f"OpenCode chat database is gone from {OPENCODE_DB}")
        return
    db = sqlite3.connect(f"{OPENCODE_DB.as_uri()}?mode=ro", uri=True, timeout=10)
    changed = """select s.id, s.directory,
        (select count(*) || ':' || max(time_updated) from session_message where session_id=s.id) || ':' ||
        (select count(*) || ':' || coalesce(max(time_updated), 0) from session_part where session_id=s.id),
        (select max(time_updated) from session_message where session_id=s.id) from session_v2 s"""
    for sid, cwd, stamp, updated in db.execute(changed).fetchall():
        if updated and updated / 1000 >= cutoff:
            yield "opencode", f"opencode:{sid}", stamp, lambda sid=sid, cwd=cwd: (sid, cwd, opencode_events(db, sid))


def replay_spool():
    """Send the events palace-hook.sh set aside while the daemon was down or refusing."""
    held = SPOOL.with_suffix(".replaying")
    if not held.exists():
        if not SPOOL.exists():
            return 0
        SPOOL.replace(held)  # the hook starts a fresh spool meanwhile
    t, sessions = held.stat().st_mtime, {}
    for line in held.read_text(errors="replace").splitlines():
        try:
            d = json.loads(line)
            sessions.setdefault((str(d["session_id"]), d.get("cwd")), []).append({"t": t, **d})
        except (ValueError, KeyError, TypeError):
            continue  # a half-written line can never be sent
    sent = 0
    for (sid, cwd), evs in sessions.items():
        try:
            sent += sum(send("claude-code", sid, cwd, evs))
        except RuntimeError as e:
            if not str(e).startswith("400"):  # 400 = this event is invalid for good; anything else is retried
                raise
    held.unlink()
    return sent


def main():
    days = int(sys.argv[sys.argv.index("--days") + 1]) if "--days" in sys.argv else 2
    cutoff = time.time() - days * 86400
    try:
        state = json.loads(STATE.read_text())
    except (OSError, ValueError):
        state = {}
    sessions = sent = 0
    errors = []
    try:
        sent += replay_spool()
    except Exception as e:
        errors.append(f"spool: {type(e).__name__}: {e}")
    for source in (claude_sessions, opencode_sessions):
        try:
            for harness, key, stamp, load in source(cutoff, any(k.startswith("opencode:") for k in state)):
                if state.get(key) == stamp:
                    continue
                try:
                    sid, cwd, evs = load()
                    evs = [{**e, "cwd": cwd} for e in evs if not SECRET_TOOLS.search(json.dumps([e.get("tool_name"), e.get("tool_input")]))]
                    if sid and cwd and evs:
                        sent += sum(send(harness, sid, cwd, evs))
                        sessions += 1
                    state[key] = stamp
                except Exception as e:  # one bad session must not hide the others; it is retried next run
                    errors.append(f"{key}: {type(e).__name__}: {e}")
                    if isinstance(e, OSError) or str(e).startswith("429"):  # daemon down or limit hit: stop knocking
                        break
        except Exception as e:  # a source that cannot be listed must not hide the other
            errors.append(f"{source.__name__}: {type(e).__name__}: {e}")
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state))
    tmp.replace(STATE)
    print(json.dumps({"at": time.strftime("%F %T"), "sessions": sessions, "events_new": sent, "errors": errors}))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
