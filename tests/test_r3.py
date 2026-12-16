import json
import re

import pyotp
import pytest
from fastapi.testclient import TestClient

from palace.core.errors import PalaceError
from palace.core.scope import Clearance, named_scope
from palace.keeper import bus, owner, passport
from palace.keeper.service import Palace
from palace.server import tunnel
from tests.conftest import Fake, mk


def step(P):
    return P.gate.stepup(pyotp.TOTP(P.gate.totp_secret()).now())


def test_passport_export_import_round_trip_and_conformance(P, cloud, local, tmp_path, clock):
    from palace.keeper import sealed
    P.retain(cloud, "Open fact about trains.", room="R", scope=named_scope("public", "R"))
    P.retain(local, "Private fact about money.", room="R")
    rcpt = sealed.keygen(tmp_path / "own")
    sealed.store(P, step(P), sealed.encrypt("t", "sealed words", rcpt), "R")
    P.tick()
    z = tmp_path / "me.palace.zip"
    out = passport.export_passport(P, step(P), z)
    assert out["files"] > 5 and "Plaintext" in out["warning"]
    with pytest.raises(PalaceError):
        passport.export_passport(P, None, z)                                       # step-up required
    with pytest.raises(PalaceError):
        passport.export_passport(P, step(P), P.vault.root / "x.zip")               # not inside the vault
    home2 = passport.import_passport(z, tmp_path / "new")
    Q = Palace(home2, provider=Fake(), clock=clock, embed=False)
    owner.rebuild(Q)
    assert owner.verify(Q) == []                                                   # conformance: invariants hold on the imported vault
    assert [i["title"] for i in Q.recall(mk("c"), "trains")["items"]] and Q.recall(mk("c"), "money")["items"] == []
    assert len(Q.recall(local, "money")["items"]) >= 1
    with Q.pools.full().conn() as c:
        assert c.execute("SELECT text FROM items WHERE kind='sealed'").fetchone()[0] == ""
    Q.close()
    import zipfile
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(z) as zi, zipfile.ZipFile(bad, "w") as zo:
        for n in zi.namelist():
            zo.writestr(n, zi.read(n) + (b"x" if n.startswith("bodies/") else b""))
    with pytest.raises(PalaceError):
        passport.import_passport(bad, tmp_path / "new2")                           # tampered file is refused


@pytest.mark.parametrize("name", ["mem0", "zep", "hindsight", "letta"])
def test_adapter_round_trip(P, cloud, tmp_path, name, clock):
    P.retain(cloud, f"Adapter fact {name} about gardening.", room="Home", scope=named_scope("public", "Home"), rtype="fact")
    P.retain(cloud, f"Second {name} fact about cooking.", room="Home", scope=named_scope("public", "Home"), rtype="fact")
    f = tmp_path / f"{name}.json"
    assert passport.export_adapter(P, step(P), name, f)["records"] >= 2
    Q = Palace(tmp_path / "q", provider=Fake(), clock=clock, embed=False)
    sync = mk("obsidian-sync", read=Clearance(level="none"))
    assert passport.import_adapter(Q, sync, name, f)["imported"] >= 2
    assert passport.import_adapter(Q, sync, name, f)["imported"] >= 2
    assert Q.health()["records"] == Q.health()["records"] and owner.verify(Q) == []
    with Q.pools.full().conn() as c:
        assert c.execute("SELECT COUNT(*) FROM items WHERE flags=''").fetchone()[0] == 0     # foreign imports land PRIVATE
        n = c.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    passport.import_adapter(Q, sync, name, f)
    with Q.pools.full().conn() as c:
        assert c.execute("SELECT COUNT(*) FROM items").fetchone()[0] == n                     # idempotent
    Q.close()


def test_chatgpt_and_claude_memory_import(P, tmp_path):
    sync = mk("obsidian-sync", read=Clearance(level="none"))
    (tmp_path / "gpt.json").write_text(json.dumps(["Prefers metric units", "Lives in Exampleville"]))
    (tmp_path / "claude.md").write_text("# Memory\n- Works on ProjectX\n- Likes short answers\n")
    assert passport.import_adapter(P, sync, "chatgpt", tmp_path / "gpt.json") == {"imported": 2}
    assert passport.import_adapter(P, sync, "claude", tmp_path / "claude.md") == {"imported": 2}


# ---- OAuth tunnel
@pytest.fixture
def tun(P, cloud, local):
    P.gate.issue(mk("remote-agent"))
    P.gate.issue(local)
    s = step(P)
    creds = tunnel.add_client(P, s, "acme", "remote-agent")
    bus.register(P, s, "remote-agent", "remote-agent")
    bus.register(P, s, "local-agent", "local-agent")
    P.retain(cloud, "Public roadmap item: ship the tunnel.", room="R", scope=named_scope("public", "R"))
    P.retain(local, "PRIVATE-MARKER salary details", room="R")
    with TestClient(tunnel.create_tunnel(P), base_url="http://testserver") as c:
        c.creds = creds
        yield c


def token(c, secret=None):
    r = c.post("/oauth/token", json={"grant_type": "client_credentials", "client_id": "acme", "client_secret": secret or c.creds["client_secret"]})
    return r


def test_tunnel_oauth_and_open_tier_only(tun, P, local):
    assert token(tun, "wrong").status_code == 401
    t = token(tun).json()
    assert t["token_type"] == "Bearer"
    h = {"Authorization": f"Bearer {t['access_token']}"}
    assert tun.post("/v1/recall", json={"query": "tunnel roadmap"}, headers=h).json()["items"]
    leak = [tun.post("/v1/recall", json={"query": "PRIVATE-MARKER salary"}, headers=h).text, tun.post("/v1/brief", json={}, headers=h).text, tun.get("/v1/map", headers=h).text,
            tun.post("/v1/ask", json={"question": "salary details?"}, headers=h).text]
    strip = lambda t: json.dumps({k: v for k, v in json.loads(t).items() if k != "query"})   # a reply echoes the caller's own query
    assert all("PRIVATE-MARKER" not in strip(x) and "$999" not in x for x in leak)       # leak test through the tunnel
    with P.pools.full().conn() as c:
        rid = c.execute("SELECT id FROM items WHERE text LIKE '%PRIVATE-MARKER%'").fetchone()[0]
    assert tun.post("/v1/open", json={"ids": [rid]}, headers=h).status_code == 404
    for path in ("/", "/login", "/review", "/forget", "/v1/observe", "/v1/hook/x", "/mcp"):
        assert tun.get(path).status_code in (404, 405) and tun.post(path, json={}).status_code in (404, 405)               # nothing else is exposed
    assert tun.post("/v1/recall", json={"query": "x"}).status_code == 401
    assert tun.post("/v1/recall", json={"query": "x"}, headers={"Authorization": "Bearer nope"}).status_code == 401


def test_tunnel_refuses_restricted_clients_and_rechecks_each_request(P, local, tun):
    with pytest.raises(PalaceError):
        tunnel.add_client(P, step(P), "evil", "local-agent")                                                              # local/restricted passport can never be a tunnel client
    h = {"Authorization": f"Bearer {token(tun).json()['access_token']}"}
    P.gate.revoke("remote-agent")                                                                                         # passport revoked: token dies at once
    assert tun.post("/v1/recall", json={"query": "x"}, headers=h).status_code == 401


def test_remote_a2a_agent_through_tunnel(tun, P):
    h = {"Authorization": f"Bearer {token(tun).json()['access_token']}"}
    m = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": {"message": {"messageId": "r1", "role": "ROLE_USER", "parts": [{"text": "ping from remote"}]}}}
    t = tun.post("/a2a/agents/local-agent", json=m, headers=h).json()["result"]["task"]
    assert t["status"]["state"] == "TASK_STATE_SUBMITTED"                                                                 # open message to a local agent: delivered
    q = {"jsonrpc": "2.0", "id": 2, "method": "SendMessage", "params": {"message": {"messageId": "r2", "role": "ROLE_USER", "parts": [{"text": "What is on the roadmap?"}]}}}
    assert "tunnel" in tun.post("/a2a", json=q, headers=h).json()["result"]["task"]["artifacts"][0]["parts"][0]["text"]
    with P.pools.full().conn() as c:
        sc = {r[0] for r in c.execute("SELECT flags FROM items WHERE kind='bus_task'")}
    assert sc == {""}


def test_remote_restricted_message_is_held_not_delivered(tun, P, local):
    h = {"Authorization": f"Bearer {token(tun).json()['access_token']}"}
    rec = P.retain(local, "private attachment body", room="R")["event_id"]
    out = bus.send(P, local, "remote-agent", "FYI private context", attach=[rec])
    assert out["status"] == "held"                                                                                        # restricted never reaches an open-tier remote
    assert tun.post("/v1/open", json={"ids": [rec]}, headers=h).status_code == 404
    _ = re
