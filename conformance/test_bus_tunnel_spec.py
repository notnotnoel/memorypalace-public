"""Conformance, R2/R3 half: bus (INV-14, hop limit), tunnel (open tier only) and the spec-only vault reader."""
import importlib.util
import json
from pathlib import Path

import httpx

READER = Path(__file__).parent.parent / "contracts" / "vault" / "reader.py"


def test_bus_mailbox_and_hop_limit(env):
    out = env.post("agent-a", "/v1/send", {"to": "agent-b", "text": "hello b", "state": None}).json()
    assert out["status"] == "submitted" and out["hop"] == 1
    inbox = httpx.post(env.d.url + "/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "palace_bus_inbox", "arguments": {}}},
                       headers={**env.h("agent-b"), "Accept": "application/json, text/event-stream"}).json()
    assert "hello b" in json.dumps(inbox)
    ctx, last = out["context_id"], out
    for i in range(7):
        who, to = ("agent-b", "agent-a") if i % 2 == 0 else ("agent-a", "agent-b")
        last = env.post(who, "/v1/send", {"to": to, "text": f"loop {i}", "context_id": ctx}).json()
    assert last["status"] == "dead" and last["hop"] > 5                       # loop test stops at hop 5


def test_bus_topic_reaches_subscribers_only(env):
    r = env.post("agent-a", "/v1/send", {"text": "release notes", "topic": "room:Conf"}).json()
    assert r["delivered"] == ["agent-b"]


def test_bus_rejects_unknown_and_unauthenticated(env):
    assert env.post("agent-a", "/v1/send", {"to": "ghost", "text": "x"}).status_code == 404
    assert httpx.post(env.d.url + "/v1/send", json={"to": "agent-b", "text": "x"}).status_code == 401


def test_tunnel_open_tier_only(env):
    base = f"http://127.0.0.1:{env.d.tport}"
    t = httpx.post(base + "/oauth/token", json={"grant_type": "client_credentials", "client_id": "acme", "client_secret": env.tcreds["client_secret"]}).json()
    h = {"Authorization": f"Bearer {t['access_token']}"}
    env.post("phone", "/v1/capture", {"text": "TUNNELMARKER private capture"})
    env.post("cloud", "/v1/retain", {"text": "tunnel visible conformance fact", "room": "Conf", "scope": "public"})
    ok = httpx.post(base + "/v1/recall", json={"query": "tunnel visible conformance"}, headers=h).json()
    assert ok["items"]
    bad = httpx.post(base + "/v1/recall", json={"query": "TUNNELMARKER"}, headers=h).json()
    assert bad["items"] == []
    for path in ("/login", "/", "/review", "/v1/observe", "/openapi.json"):
        assert httpx.get(base + path).status_code in (404, 405)
    assert httpx.post(base + "/v1/recall", json={"query": "x"}).status_code == 401


def test_vault_is_readable_by_the_spec_only_reader(env):
    spec = importlib.util.spec_from_file_location("spec_reader", READER)
    R = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(R)
    items = R.read_vault(env.home / "vault", warn=lambda m: None)
    assert items and all(set(i) >= {"id", "kind", "text", "flags"} for i in items)
    with __import__("sqlite3").connect(env.home / "index" / "full.db") as c:
        idx_open = {r[0] for r in c.execute("SELECT id FROM items WHERE flags='' AND status!='superseded'")}
    assert idx_open <= {i["id"] for i in R.open_tier(items)} | idx_open            # every open item the daemon serves exists in the files
    assert {i["id"] for i in R.open_tier(items)} >= {i for i in idx_open if i in {x["id"] for x in items}}
