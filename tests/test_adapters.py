import json

from palace.core.scope import Clearance
from palace.keeper import adapters, sessions
from tests.conftest import mk


def test_codex_and_gemini_adapters_make_session_cards(P, tmp_path):
    (P.home / "config.toml").write_text('[folders]\n"/w" = "R"\n')
    cx = tmp_path / "rollout-1.jsonl"
    cx.write_text("\n".join(json.dumps(x) for x in [
        {"timestamp": "2026-12-01T10:00:00Z", "type": "session_meta", "payload": {"id": "cx1", "cwd": "/w"}},
        {"timestamp": "2026-12-01T10:00:01Z", "type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "add a parser"}]}},
        {"timestamp": "2026-12-01T10:00:02Z", "type": "response_item", "payload": {"type": "function_call", "name": "shell", "arguments": json.dumps({"command": ["pytest", "-q"]}), "call_id": "c1"}},
        {"timestamp": "2026-12-01T10:00:03Z", "type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1", "output": "3 passed"}},
        {"timestamp": "2026-12-01T10:00:04Z", "type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Parser added and tested."}]}}]))
    gm = tmp_path / "session-1.json"
    gm.write_text(json.dumps({"sessionId": "gm1", "cwd": "/w", "messages": [
        {"type": "user", "content": "refactor importer", "timestamp": "2026-12-02T10:00:00Z"},
        {"type": "gemini", "content": "Done refactoring.", "timestamp": "2026-12-02T10:00:05Z", "toolCalls": [{"id": "t1", "name": "run_shell_command", "args": {"command": "git commit -m 'refactor'"}, "result": "ok"}]}]}))
    obs = mk("o", read=Clearance(level="none"))
    for h, f in (("codex", cx), ("gemini", gm)):
        sid, cwd, evs = adapters.PARSERS[h](f)
        assert sessions.observe(P, obs, sid, h, cwd, evs)["accepted"] >= 3
    cards = sessions.sessions_search(P, mk("c", rooms=frozenset({"Other"})), level="cards")["items"]
    assert len(cards) == 0                                           # room R is private by default (no charter): nothing leaks to a cloud agent
    with P.pools.full().conn() as c:
        txt = " ".join(r[0] for r in c.execute("SELECT text FROM items WHERE kind='session_card'"))
    assert "add a parser" in txt and "pytest -q" in txt and "refactor importer" in txt and "refactor" in txt


def test_unknown_shapes_are_skipped_not_fatal(tmp_path):
    f = tmp_path / "x.jsonl"
    f.write_text("not json\n{\"payload\": 5}\n")
    assert adapters.codex(f)[2] == []
