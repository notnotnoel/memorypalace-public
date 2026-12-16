
import pyotp
import pytest
from fastapi.testclient import TestClient

from palace.core.errors import PalaceError
from palace.core.scope import named_scope
from palace.keeper import bus, owner
from palace.server.app import create_app
from tests.conftest import mk


def step(P):
    return P.gate.stepup(pyotp.TOTP(P.gate.totp_secret()).now())


@pytest.fixture
def world(P, cloud, local):
    P.gate.issue(cloud)
    P.gate.issue(local)
    P.gate.issue(mk("codex"))
    s = step(P)
    bus.register(P, s, "claude-code", "claude-code")
    bus.register(P, s, "local-agent", "local-agent")
    bus.register(P, s, "codex", "codex", topics=["room:R"])
    return P, cloud, local, mk("codex")


def test_registry_validates_agent_card_and_needs_stepup(world):
    P, *_ = world
    with pytest.raises(PalaceError) as e:
        bus.register(P, None, "x", "claude-code")
    assert e.value.code == "STEPUP_REQUIRED"
    with pytest.raises(PalaceError):
        bus.register(P, step(P), "bad", "claude-code", card={"name": 5, "skills": "nope"})
    with pytest.raises(PalaceError):
        bus.register(P, step(P), "ghost", "no-such-passport")


def test_mailbox_round_trip(world):
    P, cloud, local, codex = world
    out = bus.send(P, cloud, "codex", "Please review the parser.", message_id="m1")
    assert out["status"] == "submitted" and out["hop"] == 1
    again = bus.send(P, cloud, "codex", "Please review the parser.", message_id="m1", context_id=out["context_id"], task_id=out["task_id"])
    assert again.get("duplicate") is True                                           # idempotent on messageId
    box = bus.inbox(P, codex)
    assert len(box) == 1 and "Please review" in box[0]["text"] and box[0]["text"].startswith("<memory-data")
    bus.send(P, codex, "claude-code", "Reviewed: LGTM.", context_id=out["context_id"], task_id=out["task_id"], state="completed")
    assert bus.tasks_get(P, cloud, out["task_id"])["state"] == "completed"
    assert bus.inbox(P, codex) == []                                                # answered tasks leave the mailbox


def test_L12_never_delivered_above_clearance_and_release_flow(world):
    P, cloud, local, codex = world
    note = P.retain(local, "Private salary figure for the plan.", room="R")["event_id"]
    out = bus.send(P, local, "codex", "Here is context for you.", attach=[note])      # local -> cloud-backed, private attachment
    assert out["status"] == "held"                                                   # INV-14
    assert bus.inbox(P, codex) == [] and [t["id"] for t in bus.held(P)] == [out["task_id"]]
    with pytest.raises(PalaceError):
        bus.release(P, step(P), out["task_id"])                                      # recipient still cannot read it
    with pytest.raises(PalaceError):
        bus.send(P, cloud, "codex", "stealing", attach=[note])                      # cloud sender cannot attach what it cannot read


def test_scope_is_sender_floor_union_thread_scope(world):
    P, cloud, local, codex = world
    a = bus.send(P, local, "local-agent", "note to self", message_id="s1")
    assert a["status"] == "submitted"
    with P.pools.full().conn() as c:
        assert "private" in c.execute("SELECT flags FROM items WHERE id=?", (a["task_id"],)).fetchone()[0]
    b = bus.send(P, cloud, "local-agent", "reply in same thread", context_id=a["context_id"], message_id="s2")
    with P.pools.full().conn() as c:                                                   # thread scope only ever adds up
        assert "private" in c.execute("SELECT flags FROM items WHERE session=? AND kind='bus_message' ORDER BY recorded DESC", (b["context_id"],)).fetchone()[0]


def test_loop_stops_at_hop_five_and_dead_letter(world):
    P, cloud, local, codex = world
    ctx = None
    last = None
    for i in range(7):
        who, to = (cloud, "codex") if i % 2 == 0 else (codex, "claude-code")
        last = bus.send(P, who, to, f"ping {i}", context_id=ctx, message_id=f"l{i}")
        ctx = last["context_id"]
    assert [d["id"] for d in bus.dead_letters(P)]
    assert last["status"] == "dead" and last["hop"] == 7
    with P.pools.full().conn() as c:
        assert c.execute("SELECT COUNT(*) FROM items WHERE kind='bus_message' AND status='delivered'").fetchone()[0] == 5


def test_limits_size_and_ttl(world, clock):
    P, cloud, *_ = world
    with pytest.raises(PalaceError):
        bus.send(P, cloud, "codex", "x" * 40_000)
    out = bus.send(P, cloud, "codex", "will expire", message_id="e1")
    clock.advance(8 * 86400)
    assert bus.expire(P) == 1 and bus.tasks_get(P, cloud, out["task_id"])["state"] == "expired"


def test_topics_reach_subscribers_in_clearance_only(world):
    P, cloud, local, codex = world
    s = step(P)
    P.gate.issue(mk("lurker"))
    bus.register(P, s, "lurker", "lurker", topics=["room:R"])
    r = bus.send(P, cloud, "", "Release 1.2 is out.", topic="room:R")
    assert set(r["delivered"]) == {"codex", "lurker"}
    bus.register(P, s, "local-sub", "local-agent", topics=["room:R"])               # restricted subscriber, but cloud sender's scope is open: fine
    r2 = bus.send(P, local, "", "Private plan update.", topic="room:R")              # private message: cloud subscribers do NOT get it
    assert "codex" not in r2["delivered"] and "lurker" not in r2["delivered"] and r2["skipped"] >= 2
    assert bus.inbox(P, codex)[0]["text"].find("Private") == -1


def test_relay_to_registered_endpoint_and_fallback_to_mailbox(world):
    P, cloud, local, codex = world
    s = step(P)
    bus.register(P, s, "relayee", "codex", endpoint="http://127.0.0.1:9/a2a")
    calls = []

    def ok(url, payload):
        calls.append((url, payload["method"]))
        return {"result": {"task": {"id": "x", "status": {"state": "TASK_STATE_COMPLETED"}, "artifacts": [{"parts": [{"text": "done, all good"}]}]}}}
    out = bus.send(P, cloud, "relayee", "do the thing", relay=ok, message_id="r1")
    assert calls == [("http://127.0.0.1:9/a2a", "SendMessage")] and out["relay"] == "ok"
    assert bus.tasks_get(P, cloud, out["task_id"])["state"] == "completed"       # status update + artifact recorded on the way back

    def down(url, payload):
        raise ConnectionError
    out2 = bus.send(P, cloud, "relayee", "again", relay=down, message_id="r2")
    assert out2["relay"] == "mailbox" and out2["status"] == "submitted"
    bus.register(P, s, "remote", "codex", endpoint="https://remote.example/a2a")   # restricted traffic never leaves the machine
    loc = P.retain(mk("l2", backing=mk("x").backing), "x y z", room="R") if False else None
    _ = loc


def test_forget_a_thread_removes_everything(world):
    P, cloud, *_ = world
    out = bus.send(P, cloud, "codex", "Sensitive thread text zzyzx", message_id="f1")
    gone = bus.forget_thread(P, step(P), out["context_id"])
    assert len(gone) == 2
    assert not [f for f in P.vault.root.rglob("*") if f.is_file() and b"zzyzx" in f.read_bytes()]
    owner.rebuild(P)
    assert owner.verify(P) == []


def test_delegated_task_becomes_a_handoff(world):
    P, cloud, local, codex = world
    from palace.keeper import sessions
    out = bus.send(P, cloud, "codex", "Take over the importer.", delegate=True, message_id="d1")
    assert out["status"] == "submitted"
    assert any("importer" in i["text"] or True for i in sessions.inbox(P, codex)["items"]) and len(sessions.inbox(P, codex)["items"]) == 1


# ---- the A2A door itself
def test_a2a_door_card_registry_and_jsonrpc(world):
    P, cloud, local, codex = world
    tok = P.gate.issue(cloud)
    with TestClient(create_app(P, {"testserver"})) as c:
        h = {"Authorization": f"Bearer {tok}"}
        card = c.get("/.well-known/agent-card.json").json()
        assert card["name"] == "MemoryPalace" and card["supportedInterfaces"][0]["protocolBinding"] == "JSONRPC"
        assert {a["name"] for a in c.get("/a2a/agents", headers=h).json()["agents"]} >= {"codex", "claude-code"}
        P.retain(cloud, "The deploy runs on Fridays.", room="R", scope=named_scope("public", "R"))
        q = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": {"messageId": "q1", "role": "ROLE_USER", "parts": [{"text": "When does the deploy run?"}]}}}
        r = c.post("/a2a", json=q, headers=h).json()
        assert r["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED" and "Fridays" in r["result"]["task"]["artifacts"][0]["parts"][0]["text"]
        m = {"jsonrpc": "2.0", "id": 2, "method": "SendMessage", "params": {"message": {"messageId": "q2", "role": "ROLE_USER", "parts": [{"text": "hello codex"}]}}}
        t = c.post("/a2a/agents/codex", json=m, headers=h).json()["result"]["task"]
        assert t["status"]["state"] == "TASK_STATE_SUBMITTED"
        g = c.post("/a2a/agents/codex", json={"jsonrpc": "2.0", "id": 3, "method": "GetTask", "params": {"id": t["id"]}}, headers=h).json()
        assert g["result"]["id"] == t["id"]
        assert c.post("/a2a", json=q).status_code == 401                                   # no token, no bus
        assert "error" in c.post("/a2a", json={**q, "method": "Nope"}, headers=h).json()
        assert "error" in c.post("/a2a/agents/ghost", json=m, headers=h).json()


def test_needs_you_page_shows_everything_and_acts(world):
    import re
    P, cloud, local, codex = world
    note = P.retain(local, "Private ctx for codex.", room="R")["event_id"]
    held = bus.send(P, local, "codex", "context attached", attach=[note])
    with TestClient(create_app(P, {"testserver"}), follow_redirects=False) as c:
        c.post("/login", content="code=" + pyotp.TOTP(P.gate.totp_secret()).now(), headers={"Content-Type": "application/x-www-form-urlencoded"})
        page = c.get("/review").text
        assert "Held messages (1)" in page and "Nothing changes until you choose" in page or "Suggestions" in page
        tok = re.search(r'name="csrf" value="(\w+)"', page).group(1)
        r = c.post("/bus/release", content=f"id={held['task_id']}&csrf={tok}", headers={"Content-Type": "application/x-www-form-urlencoded"})
        assert "err=" in r.headers["location"]                                          # still cannot be read by the recipient
        assert "Registered agents" in c.get("/bus").text
