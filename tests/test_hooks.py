import json
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pytest

from palace.cli import harness
from palace.core.scope import Backing, Clearance, Passport, SocketPeer
from palace.keeper import sessions, transcripts
from palace.server.app import create_app
from palace.server.uds import serve_uds

HOOK = Path(__file__).parent.parent / "hooks" / "palace-hook.sh"


def run_hook(event, payload, sock, spool, env_extra=None):
    env = {**os.environ, "PALACE_SOCK": sock, "PALACE_SPOOL": str(spool), **(env_extra or {})}
    t = time.perf_counter()
    r = subprocess.run([str(HOOK), event], input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=5)
    return r, (time.perf_counter() - t) * 1000


@pytest.fixture
def door(P, tmp_path):
    uid = os.getuid()
    P.gate.owner_uid = 999
    (P.home / "config.toml").write_text('[folders]\n"/work/proj" = "Builds/Proj"\n')
    P.gate.issue(Passport(agent="observer", backing=Backing.CLOUD, channel=SocketPeer(uid=uid), rooms=frozenset({"*"}), read=Clearance(level="none")))
    P.gate.issue(Passport(agent="claude-code-hook", backing=Backing.CLOUD, channel=SocketPeer(uid=uid), rooms=frozenset({"*"}), read=Clearance(level="open")))
    sock = tempfile.mktemp(prefix="pl", suffix=".sock", dir="/tmp")
    srv = serve_uds(create_app(P, {"palace"}), sock)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if os.path.exists(sock):
            break
        time.sleep(0.05)
    yield sock
    srv.should_exit = True
    t.join(5)


def test_hook_captures_and_starts_with_brief(P, door, tmp_path):
    spool = tmp_path / "spool.jsonl"
    p = {"session_id": "h1", "cwd": "/work/proj", "hook_event_name": "UserPromptSubmit", "prompt": "fix parser"}
    r, ms = run_hook("UserPromptSubmit", p, door, spool)
    assert r.returncode == 0 and not spool.exists()
    run_hook("Stop", {"session_id": "h1", "cwd": "/work/proj", "hook_event_name": "Stop"}, door, spool)
    r, _ = run_hook("SessionStart", {"session_id": "h2", "cwd": "/work/proj", "hook_event_name": "SessionStart"}, door, spool)
    assert "recent_sessions" in r.stdout and "fix parser" in r.stdout            # R1-18: new session starts with the brief


def test_hook_never_blocks_when_daemon_down_and_spools(P, tmp_path):
    spool = tmp_path / "spool.jsonl"
    r, ms = run_hook("PostToolUse", {"session_id": "d1", "hook_event_name": "PostToolUse", "tool_name": "Bash"}, "/tmp/nonexistent.sock", spool)
    assert r.returncode == 0 and spool.read_text().count("\n") == 1 and ms < 1000
    assert json.loads(spool.read_text())["session_id"] == "d1"


def test_hook_survives_slow_daemon(tmp_path):
    import socket
    sock = tempfile.mktemp(prefix="pl", suffix=".sock", dir="/tmp")
    s = socket.socket(socket.AF_UNIX)
    s.bind(sock)
    s.listen(1)                                                                  # accepts, never answers
    r, ms = run_hook("Stop", {"session_id": "x"}, sock, tmp_path / "sp.jsonl")
    s.close()
    assert r.returncode == 0 and ms < 1500                                       # 0.2 s max-time, then spool


def test_hook_latency_p99(P, door, tmp_path):
    ts = sorted(run_hook("PostToolUse", {"session_id": "lat", "cwd": "/work/proj", "hook_event_name": "PostToolUse", "tool_name": "Bash",
                                         "tool_use_id": f"t{i}", "tool_input": {"command": "ls"}, "tool_response": "x"}, door, tmp_path / "s.jsonl")[1] for i in range(40))
    print("hook ms p50/p99:", ts[20], ts[-2])
    assert ts[-2] < 200                                                          # process spawn + curl; NFR 30 ms measured in bench/


def test_transcript_and_hook_do_not_duplicate(P, tmp_path):
    obs = Passport(agent="observer", backing=Backing.CLOUD, rooms=frozenset({"*"}), read=Clearance(level="none"))
    tr = tmp_path / "t.jsonl"
    tr.write_text("\n".join(json.dumps(x) for x in [
        {"type": "user", "sessionId": "T1", "cwd": "/w", "timestamp": "2026-12-06T10:00:00Z", "message": {"content": "do the thing"}},
        {"type": "assistant", "sessionId": "T1", "timestamp": "2026-12-06T10:00:01Z", "message": {"content": [{"type": "tool_use", "id": "tu1", "name": "Bash", "input": {"command": "ls"}}]}},
        {"type": "user", "sessionId": "T1", "timestamp": "2026-12-06T10:00:02Z", "message": {"content": [{"type": "tool_result", "tool_use_id": "tu1", "content": "ok"}]}}]))
    sid, cwd, evs = transcripts.transcript_events(tr)
    assert sid == "T1" and len(evs) == 2
    hook_ev = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "ls"}, "tool_response": "ok", "tool_use_id": "tu1", "t": 5.0, "session_id": "T1"}
    a = sessions.observe(P, obs, "T1", "claude-code", cwd, [hook_ev])
    b = sessions.observe(P, obs, "T1", "claude-code", cwd, evs)
    assert a["accepted"] == 1 and b["accepted"] == 1 and b["duplicates"] == 1     # tool call deduped; prompt is new


def test_install_harness_dry_run_and_revert(tmp_path):
    f = tmp_path / "settings.json"
    f.write_text(json.dumps({"model": "x", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}))
    assert "Would write" in harness.install(f, HOOK, dry_run=True) and "palace-hook" not in f.read_text()
    harness.install(f, HOOK)
    d = json.loads(f.read_text())
    assert len(d["hooks"]) == 7 and any("echo mine" in json.dumps(g) for g in d["hooks"]["Stop"])
    harness.install(f, HOOK)                                                       # idempotent
    assert f.read_text().count("palace-hook.sh") == 7
    harness.install(f, HOOK, revert=True)
    assert json.loads(f.read_text()) == {"model": "x", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo mine"}]}]}}


def test_hook_keeps_events_when_the_daily_limit_is_hit(P, door, tmp_path):
    from palace.core.scope import DailyCaps
    P.gate.issue(Passport(agent="observer", backing=Backing.CLOUD, channel=SocketPeer(uid=os.getuid()), rooms=frozenset({"*"}),
                          read=Clearance(level="none"), caps=DailyCaps(captures=1)))
    spool = tmp_path / "spool.jsonl"
    for n in ("one", "two"):
        r, _ = run_hook("UserPromptSubmit", {"session_id": "cap", "cwd": "/work/proj", "hook_event_name": "UserPromptSubmit", "prompt": n}, door, spool)
        assert r.returncode == 0
    assert [json.loads(x)["prompt"] for x in spool.read_text().splitlines()] == ["two"]


def test_capture_is_not_held_to_the_memory_write_limit():
    from palace.core.scope import DailyCaps
    old = DailyCaps.model_validate({"writes": 2000, "reads": 20000})  # as stored by earlier versions
    assert old.captures == 200_000
