import json
import socket
import threading
import time

import httpx
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from palace.core.errors import PalaceError
from palace.core.scope import Restrictions
from palace.egress.app import create_egress
from palace.keeper import typed
from palace.keeper.router import Cloud, HybridRouter, Omlx
from tests.conftest import Fake


class Upstream(httpx.AsyncBaseTransport):
    def __init__(self):
        self.seen = []

    async def handle_async_request(self, req):
        self.seen.append((req.url.host, req.url.path, dict(req.headers), req.content))
        if "anthropic" in req.url.host:
            return httpx.Response(200, json={"content": [{"type": "text", "text": json.dumps({"answer": "cloud says hi", "citations": []})}]})
        return httpx.Response(200, json={"ok": True})


@pytest.fixture
def egress(tmp_path):
    import uvicorn
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    up = Upstream()
    app = create_egress("sekret", {"api.anthropic.com": "sk-ant-REAL", "api.telegram.org": "TGTOKEN"}, tmp_path / "eg", daily_calls=3, transport=up)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True); t.start(); time.sleep(0.6)
    yield f"http://127.0.0.1:{port}", up, tmp_path / "eg"
    srv.should_exit = True; t.join(5)


def fwd(url, body, secret="sekret"):
    return httpx.post(url + "/forward", json=body, headers={"Authorization": f"Bearer {secret}"})


def test_egress_allowlist_auth_caps_killswitch(egress):
    url, up, state = egress
    assert fwd(url, {"host": "api.anthropic.com", "path": "/v1/messages", "json_body": {}}, "wrong").status_code == 401
    assert fwd(url, {"host": "evil.example", "path": "/x"}).status_code == 403
    assert fwd(url, {"host": "api.anthropic.com", "path": "//evil.example/x"}).status_code == 403
    r = fwd(url, {"host": "api.anthropic.com", "path": "/v1/messages", "json_body": {"m": 1}})
    assert r.status_code == 200 and up.seen[0][2]["x-api-key"] == "sk-ant-REAL"                    # key added here, only here
    fwd(url, {"host": "api.telegram.org", "path": "/sendMessage", "json_body": {"chat_id": 1}})
    assert up.seen[1][1] == "/botTGTOKEN/sendMessage"
    assert fwd(url, {"host": "api.anthropic.com", "path": "/v1/messages"}).status_code == 200      # 3rd call
    assert fwd(url, {"host": "api.anthropic.com", "path": "/v1/messages"}).status_code == 429       # daily cap
    (state / "KILL").write_text("")
    assert fwd(url, {"host": "api.anthropic.com", "path": "/v1/messages"}).status_code == 503       # kill switch


def test_cloud_provider_goes_through_egress_and_never_holds_a_key(egress):
    url, up, _ = egress
    c = Cloud(url, "sekret")
    assert "cloud says hi" in c.chat("sys", "hello")
    assert "sk-ant" not in json.dumps(c.__dict__) and up.seen[0][2]["x-api-key"] == "sk-ant-REAL"
    with pytest.raises(PalaceError):
        Cloud("http://evil.example:9", "x")                                                          # egress must be loopback
    with pytest.raises(PalaceError):
        Omlx("http://10.0.0.5:8000/v1")


def test_hybrid_cap_falls_back_local_then_rules(egress):
    url, up, _ = egress
    from palace.keeper.ask import AskOut
    cloud = Cloud(url, "sekret", daily_cap=1)
    r = HybridRouter(Fake(), cloud)
    recs = [typed.OpenRecord("01AAAAAAAAAAAAAAAAAAAAAAAA", "open fact")]
    pr = typed.build_cloud("Answer.", recs, "q?")
    a = r.structured_typed(pr, AskOut)
    assert a is not None and a.answer == "cloud says hi"
    b = r.structured_typed(pr, AskOut)                                                               # cap hit -> local Fake
    assert b is None or b.answer != "cloud says hi"
    assert HybridRouter(None, None).structured_typed(pr, AskOut) is None                            # rules-only: no crash


def test_L1_restricted_never_in_a_cloud_prompt(P, cloud, local):
    a = P.retain(cloud, "open fact alpha")  # no room and no scope -> private
    from palace.core.scope import named_scope
    o = P.retain(cloud, "open fact beta", room="R", scope=named_scope("public", "R"))["event_id"]
    pr = P.retain(local, "private fact gamma", room="R")["event_id"]
    got = typed.open_records(P.pools.open, [a["event_id"], o, pr])
    assert [g.id for g in got] == [o]                                                                 # restricted ids are filtered out
    with pytest.raises(PalaceError):
        typed.open_records(P.pools.full(), [o])                                                       # refuses the full pool outright
    with pytest.raises(PalaceError):
        typed.Prompt(object(), "s", "u", (), Restrictions())                                         # no hand-built prompts
    r = HybridRouter(None, None)
    with pytest.raises(PalaceError):
        r.cloud_only(typed.build_local("s", "u", Restrictions(flags=frozenset({"private"}))))       # runtime assertion fails closed


@settings(max_examples=25, suppress_health_check=[HealthCheck.function_scoped_fixture], deadline=None)
@given(st.lists(st.sampled_from(["public", "private"]), min_size=1, max_size=8))
def test_L1_property_mixed_scope_sets(P, cloud, local, scopes):
    from palace.core.scope import named_scope
    ids = {}
    for i, sc in enumerate(scopes):
        who = cloud if sc == "public" else local
        ids[P.retain(who, f"fact number {i} {sc}", room="R", scope=named_scope(sc, "R"), idem=f"{i}-{sc}-{len(scopes)}")["event_id"]] = sc
    prompt = typed.build_cloud("sys", typed.open_records(P.pools.open, list(ids)))
    assert all(ids[i] == "public" for i in prompt.ids) and all(i not in prompt.user for i, sc in ids.items() if sc == "private")
