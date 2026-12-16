import json

import pytest
from fastapi.testclient import TestClient

from palace.server.app import create_app
from tests.conftest import mk


@pytest.fixture
def web(P):
    tok = P.gate.issue(mk("claude-code"))
    ptok = P.gate.issue(mk("phone"))
    with TestClient(create_app(P, {"testserver"})) as c:
        c.tok, c.ptok = {"Authorization": f"Bearer {tok}"}, {"Authorization": f"Bearer {ptok}"}
        yield c


def test_auth_required(web):
    assert web.post("/v1/recall", json={"query": "x"}).status_code == 401
    assert web.post("/v1/recall", json={"query": "x"}, headers={"Authorization": "Bearer nope"}).status_code == 401


def test_host_and_origin_guard(web):
    r = web.post("/v1/recall", json={"query": "x"}, headers={**web.tok, "Host": "evil.example"})
    assert r.status_code == 403
    r = web.post("/v1/recall", json={"query": "x"}, headers={**web.tok, "Origin": "https://evil.example"})
    assert r.status_code == 403
    assert web.post("/v1/recall", json={"query": "x"}, headers={**web.tok, "Host": "localhost:7710"}).status_code == 200


def test_http_roundtrip(web):
    r = web.post("/v1/retain", json={"text": "The router lives in keeper/router.py", "room": "R", "scope": "public"}, headers=web.tok)
    assert r.status_code == 200 and r.json()["seq"] == 1
    r = web.post("/v1/recall", json={"query": "router"}, headers=web.tok).json()
    assert len(r["items"]) == 1 and r["tokens_used"] > 0
    assert web.get("/v1/map", headers=web.tok).json()["rooms"][0]["room"] == "R"
    b = web.post("/v1/brief", json={}, headers=web.tok).json()
    assert b["items"]


def test_error_shape_and_not_found(web):
    r = web.post("/v1/open", json={"ids": ["01AAAAAAAAAAAAAAAAAAAAAAAA"]}, headers=web.tok)
    assert r.status_code == 404 and set(r.json()) == {"code", "message", "hint"}


def test_capture_is_private_and_speaks(web, P, local):
    r = web.post("/v1/capture", json={"text": "buy oat milk and call the dentist"}, headers=web.ptok).json()
    assert r["ok"] and "Saved" in r["speech"]
    assert web.post("/v1/recall", json={"query": "dentist"}, headers=web.tok).json()["items"] == []   # cloud never sees it
    assert len(P.recall(local, "dentist")["items"]) == 1
    bad = web.post("/v1/capture", json={"text": "  "}, headers=web.ptok)
    assert bad.json()["ok"] is False and "Sorry" in bad.json()["speech"]


def test_openapi_is_3_1(web):
    spec = web.get("/openapi.json").json()
    assert spec["openapi"].startswith("3.1")
    assert "/v1/retain" in spec["paths"]


# ---- MCP over streamable HTTP
def rpc(web, method, params=None, id=1):
    return web.post("/mcp", json={"jsonrpc": "2.0", "id": id, "method": method, "params": params or {}},
                    headers={**web.tok, "Accept": "application/json, text/event-stream"})


def test_mcp_tools_list_and_call(web):
    init = rpc(web, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}})
    assert init.status_code == 200, init.text
    tl = rpc(web, "tools/list", id=2).json()["result"]["tools"]
    names = {t["name"] for t in tl}
    assert {"palace_brief", "palace_recall", "palace_retain", "palace_open", "palace_outcome", "palace_map", "palace_sessions",
            "palace_handoff", "palace_inbox", "palace_claim", "palace_checkpoint"} <= names
    assert all(t.get("outputSchema") for t in tl)                           # every tool declares outputSchema
    assert {t["name"] for t in tl if t["annotations"]["readOnlyHint"]} >= {"palace_brief", "palace_recall"}
    r = rpc(web, "tools/call", {"name": "palace_retain", "arguments": {"text": "mcp wrote this durable fact", "room": "R", "scope": "public"}}, id=3).json()
    assert r["result"]["structuredContent"]["seq"] == 1
    r = rpc(web, "tools/call", {"name": "palace_recall", "arguments": {"query": "durable"}}, id=4).json()
    assert r["result"]["structuredContent"]["items"][0]["text"].startswith("<memory-data")
    r = rpc(web, "tools/call", {"name": "palace_open", "arguments": {"ids": ["01AAAAAAAAAAAAAAAAAAAAAAAA"]}}, id=5).json()["result"]
    assert r["isError"] and json.loads(r["content"][0]["text"].split("Error executing tool palace_open: ")[-1])["code"] == "NOT_FOUND"


def test_mcp_requires_auth(web):
    r = web.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={"Accept": "application/json, text/event-stream"})
    assert r.status_code == 401


def test_owner_actions_not_on_mcp(web):
    tl = rpc(web, "tools/list", id=2).json()["result"]["tools"]
    assert not any(x in t["name"] for t in tl for x in ("forget", "declassify", "export", "passport"))   # INV-11
    paths = web.get("/openapi.json").json()["paths"]
    assert not any(x in p for p in paths for x in ("forget", "declassify", "export", "passport"))
