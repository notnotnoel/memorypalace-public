import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from palace.keeper import sessions
from tests.test_hooks import door  # noqa: F401  (fixture: daemon on a socket with the observer passport)

SYNC = Path(__file__).parent.parent / "hooks" / "palace-openbot-sync.py"


def make_db(path):
    db = sqlite3.connect(path)
    db.execute("create table session_v2 (id, directory)")
    db.execute("create table session_message (id, session_id, type, seq, time_created, time_updated, data)")
    db.execute("create table session_part (message_id, session_id, ordinal, type, time_updated, data)")
    now = int(time.time() * 1000)
    db.execute("insert into session_v2 values ('ses_1', '/work/proj')")
    prompt = "<openbot-developer-instructions>\nINJECTED\n</openbot-developer-instructions>\nfix the parser"
    for seq, (mid, kind, data) in enumerate([("m1", "user", {"text": prompt}), ("m2", "assistant", {})]):
        db.execute("insert into session_message values (?, 'ses_1', ?, ?, ?, ?, ?)", (mid, kind, seq, now, now, json.dumps(data)))

    def tool(i, name, inp, out):
        return {"type": "tool", "id": f"c{i}", "name": name,
                "state": {"status": "completed", "input": inp, "content": [{"type": "text", "text": out}], "metadata": {"exit": 0}}}
    parts = [tool(1, "shell", {"command": "pytest -q"}, "ok token=abcdefgh12345678"),
             tool(2, "edit", {"path": "/work/proj/.env", "oldString": "OLDVALUE", "newString": "NEWVALUE"}, "done"),
             tool(3, "patch", {"patchText": "*** Begin Patch\n*** Update File: .env\n+PATCHVALUE\n*** End Patch"}, "done"),
             tool(4, "openbot_tool_call", {"name": "openbot.save_api_key", "arguments": {"key": "VAULTVALUE"}}, "saved"),
             {"type": "reasoning", "text": "THINKING"}, {"type": "text", "text": "Parser fixed."}]
    for i, p in enumerate(parts):
        db.execute("insert into session_part values ('m2', 'ses_1', ?, ?, ?, ?)", (i, p["type"], now, json.dumps(p)))
    db.commit()
    db.close()


def sync(sock, tmp_path, **env):
    env = {**os.environ, "PALACE_SOCK": sock, "OPENCODE_DB": str(tmp_path / "oc.db"), "CLAUDE_PROJECTS": str(tmp_path / "none"),
           "PALACE_SYNC_STATE": str(tmp_path / "state.json"),
           "PALACE_SPOOL": str(tmp_path / "spool.jsonl"), **env}
    r = subprocess.run([sys.executable, str(SYNC)], capture_output=True, text=True, env=env, timeout=60)
    return r.returncode, json.loads(r.stdout)


def test_opencode_session_is_captured_once_and_without_secrets(P, door, tmp_path):  # noqa: F811
    make_db(tmp_path / "oc.db")
    code, out = sync(door, tmp_path)
    assert code == 0 and out["events_new"] == 5 and not out["errors"]  # prompt, 3 tools, closing words; vault call dropped
    raw = json.dumps(sessions.read_raw(P, "ses_1"))
    assert "fix the parser" in raw and "Parser fixed." in raw
    for leaked in ("INJECTED", "abcdefgh12345678", "OLDVALUE", "NEWVALUE", "PATCHVALUE", "VAULTVALUE", "THINKING"):
        assert leaked not in raw, leaked
    assert sessions.read_meta(P, "ses_1")["harness"] == "opencode"
    again = sync(door, tmp_path)[1]
    assert again["sessions"] == 0 and again["events_new"] == 0  # unchanged: no requests


def test_failed_send_is_reported_and_retried(P, door, tmp_path):  # noqa: F811
    make_db(tmp_path / "oc.db")
    code, out = sync("/tmp/nonexistent.sock", tmp_path)
    assert code == 1 and out["errors"]
    assert sync(door, tmp_path)[1]["events_new"] == 5


def test_spooled_hook_events_are_replayed(P, door, tmp_path):  # noqa: F811
    spool = tmp_path / "spool.jsonl"
    ev = {"session_id": "sp1", "cwd": "/work/proj", "hook_event_name": "UserPromptSubmit", "prompt": "spooled words"}
    spool.write_text(json.dumps(ev) + "\n{half\n" + json.dumps({**ev, "session_id": "bad id"}) + "\n")
    code, out = sync("/tmp/nonexistent.sock", tmp_path)
    assert code == 1 and spool.with_suffix(".replaying").exists()  # kept while the daemon is down
    code, out = sync(door, tmp_path)
    assert code == 0 and out["events_new"] == 1
    assert "spooled words" in json.dumps(sessions.read_raw(P, "sp1"))
    assert not spool.exists() and not spool.with_suffix(".replaying").exists()


@pytest.mark.parametrize("change", ["delete from session_part", "update session_message set data='{}' where type='user'",
                                    "alter table session_v2 rename to session_v3", None])
def test_changed_opencode_storage_is_reported(P, door, tmp_path, change):  # noqa: F811
    make_db(tmp_path / "oc.db")
    if change is None:  # database moved away after it had been read
        assert sync(door, tmp_path)[0] == 0
        (tmp_path / "oc.db").unlink()
    else:
        db = sqlite3.connect(tmp_path / "oc.db")
        db.execute("update session_message set data=? where type='assistant'", (json.dumps({"finish": "stop"}),))
        db.execute(change)
        db.commit()
        db.close()
    code, out = sync(door, tmp_path)
    assert code == 1 and out["errors"]
