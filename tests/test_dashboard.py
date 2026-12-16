import re

import pyotp
import pytest
from fastapi.testclient import TestClient

from palace.server.app import create_app
from tests.conftest import mk


@pytest.fixture
def dash(P):
    with TestClient(create_app(P, {"testserver"}), follow_redirects=False) as c:
        yield c


def login(P, c):
    r = c.post("/login", content="code=" + pyotp.TOTP(P.gate.totp_secret()).now(), headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 303
    return c


def csrf(c, path="/"):
    return re.search(r'name="csrf" value="(\w+)"', c.get(path, follow_redirects=True).text).group(1)


def test_requires_login(dash):
    r = dash.get("/")
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    assert dash.get("/login").status_code == 200


def test_bad_code_rejected_with_inline_error(dash):
    r = dash.post("/login", content="code=000000", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 303 and "err=" in r.headers["location"]


def test_pages_render_with_landmarks(P, dash, local):
    P.retain(local, "private strategy note for the dashboard", room="R")
    P.retain(mk("x"), "public note for the dashboard", room="R")
    login(P, dash)
    for path in ["/", "/map", "/records", "/records?q=dashboard", "/sessions", "/import", "/drill", "/forget"]:
        r = dash.get(path, follow_redirects=True)
        assert r.status_code == 200, path
        assert '<html lang="en">' in r.text and 'id="main"' in r.text and 'class="skip"' in r.text and 'role="alert"' in r.text and 'role="status"' in r.text
        assert re.search(r"<title>[^<]+ · MemoryPalace</title>", r.text) and r.text.count("<h1>") == 1
    assert "private strategy note" in dash.get("/records?q=strategy", follow_redirects=True).text   # owner sees restricted


def test_forget_flow_with_undo_and_csrf(P, dash, clock):
    a = P.retain(mk("x"), "Forgettable note about gardening.", room="R")
    login(P, dash)
    page = dash.get(f"/forget/confirm/{a['event_id']}").text
    assert "Obsidian" in page and "Cancel" in page
    tok = csrf(dash)
    h = {"Content-Type": "application/x-www-form-urlencoded"}
    assert "err=" in dash.post("/forget", content=f"id={a['event_id']}&csrf=bad", headers=h).headers["location"]
    r = dash.post("/forget", content=f"id={a['event_id']}&csrf={tok}", headers=h)
    assert "msg=" in r.headers["location"] and "Undo" in dash.get("/forget").text
    assert dash.get("/forget").text.count("Undo until") == 1 or "You can undo until" in dash.get("/forget").text
    dash.post("/forget/undo", content=f"id={a['event_id']}&csrf={tok}", headers=h)
    clock.advance(700)
    P.tick()
    assert P.health()["records"] >= 1


def test_declassify_flow(P, dash, local):
    a = P.retain(local, "approve me for sharing", room="R")
    login(P, dash)
    assert "Declassify" in dash.get(f"/declassify/{a['event_id']}").text
    tok = csrf(dash)
    r = dash.post(f"/declassify/{a['event_id']}", content=f"to=public&csrf={tok}", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert "msg=" in r.headers["location"]
    assert len(P.recall(mk("cloud"), "approve")["items"]) == 1


def test_session_expiry_redirects(P, dash, clock):
    login(P, dash)
    assert dash.get("/map").status_code == 200
    clock.advance(16 * 60)
    r = dash.get("/map")
    assert r.status_code == 303 and "/login" in r.headers["location"]


def test_upgrade_pages_and_connect(P, dash, local, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    P.retain(mk("x"), "a public fact for the upgrade", room="R")
    P.retain(local, "private upgrade note", room="R")
    login(P, dash)
    for path in ["/", "/classes", "/latest", "/latest?kind=fact", "/connect"]:
        r = dash.get(path, follow_redirects=True)
        assert r.status_code == 200 and r.text.count("<h1>") == 1 and 'id="main"' in r.text, path
    assert "event" in dash.get("/classes", follow_redirects=True).text
    t = csrf(dash, "/connect")
    r = dash.post("/connect", content=f"csrf={t}&name=Test+Client&rooms=*&access=read", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 303 and "new=test-client" in r.headers["location"]
    assert "test-client" in P.gate.agents() and (tmp_path / ".palace" / "tokens" / "test-client").exists()
    page = dash.get("/connect?new=test-client", follow_redirects=True).text
    assert "mcp --agent test-client" in page and (tmp_path / ".palace" / "tokens" / "test-client").read_text() not in page
    dash.post("/connect/revoke", content=f"csrf={t}&agent=test-client", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert "test-client" not in P.gate.agents()
