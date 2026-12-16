#!/usr/bin/env python3
"""Send OpenBot agent transcripts to the running Palace daemon, same door as palace-hook.sh (observer passport, scrubbed, deduped).

OpenBot's Claude runtime does not load ~/.claude/settings.json hooks, so this replays its transcripts instead.
Safe to re-run: events are deduped by id. usage: palace-openbot-sync.py [--days N]
"""
import http.client
import json
import os
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from palace.keeper.transcripts import transcript_events  # noqa: E402  (read-only parse, no vault lock)

SOCK = os.environ.get("PALACE_SOCK", str(Path.home() / ".palace/run/palace.sock"))
PROJECTS = Path.home() / ".claude/projects"
days = int(sys.argv[sys.argv.index("--days") + 1]) if "--days" in sys.argv else 2


class Conn(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.connect(SOCK)


def post(c, ev):
    body = json.dumps(ev)
    c.request("POST", "/v1/hook/claude-code", body, {"Content-Type": "application/json", "X-Palace-Agent": "observer"})
    c.getresponse().read()


c = Conn("palace", timeout=5)
sent = sessions = 0
cutoff = time.time() - days * 86400
for f in sorted(PROJECTS.glob("-Users-*-OpenBot-Agents-*/*.jsonl")):
    if f.stat().st_mtime < cutoff:
        continue
    sid, cwd, evs = transcript_events(f)
    if not (sid and cwd and evs):
        continue
    sessions += 1
    for e in evs:
        post(c, {**e, "cwd": cwd, "session_id": sid})
        sent += 1
print(json.dumps({"sessions": sessions, "events_sent": sent}))
