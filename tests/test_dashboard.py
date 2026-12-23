import re

import pyotp
import pytest
from fastapi.testclient import TestClient

from palace.keeper.router import RulesOnly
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
    assert "Share" in dash.get(f"/declassify/{a['event_id']}").text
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


H = {"Content-Type": "application/x-www-form-urlencoded"}


def test_make_room_limits_who_reads_it(P, dash):
    login(P, dash)
    t = csrf(dash)
    post = lambda **f: dash.post("/rooms", data={"csrf": t, **f}).headers["location"]
    assert "msg=" in post(name=" Projects/Website ", who="room")
    assert "Projects/Website" in dash.get("/map").text and "Projects/Website" in dash.get("/connect").text      # it shows while it is still empty
    P.retain(mk("other", rooms=frozenset({"Projects/Website"})), "The plan is a blue logo.", room="Projects/Website")
    assert P.recall(mk("in", rooms=frozenset({"Projects/Website"})), "blue logo plan")["items"]
    assert not P.recall(mk("out", rooms=frozenset({"Builds"})), "blue logo plan")["items"]
    for bad in ("projects/website", "../../x", "a/b/c", "/etc", "a,b", "*", "", "x" * 61):
        assert "err=" in post(name=bad, who="room"), bad
    assert "err=" in post(name="New", who="everybody") and "err=" in dash.post("/rooms", data={"csrf": "bad", "name": "New", "who": "room"}).headers["location"]
    assert [f.name for f in (P.vault.root / "charters").rglob("*.md")] == ["Website.md"]


def test_change_agent_keeps_its_key(P, dash, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    login(P, dash)
    t = csrf(dash)
    for r in ("A", "B", "C"):
        dash.post("/rooms", data={"csrf": t, "name": r, "who": "room"})
    assert "err=" in dash.post("/connect", data={"csrf": t, "name": "bot", "access": "read"}).headers["location"]      # no room chosen
    r = dash.post("/connect", content=f"csrf={t}&name=bot&rooms=A&rooms=B&access=read&tool=codex", headers=H)
    page = dash.get(r.headers["location"]).text
    assert "codex mcp add" in page and "gemini mcp add" not in page
    key = (tmp_path / ".palace" / "tokens" / "bot").read_text()
    assert P.gate.by_token(key).rooms == {"A", "B"}
    assert "err=" in dash.post("/connect", data={"csrf": t, "name": "bot", "rooms": "*", "access": "read"}).headers["location"]      # a second key would stop it
    dash.post("/connect/change", content=f"csrf={t}&agent=bot&rooms=B&rooms=C&access=write", headers=H)
    p = P.gate.by_token(key)
    assert p.rooms == {"B", "C"} and p.read.level == "none"
    assert "err=" in dash.post("/connect/change", data={"csrf": t, "agent": "bot"}).headers["location"] and P.gate.by_token(key).rooms == {"B", "C"}
    assert "err=" in dash.post("/connect/change", data={"csrf": t, "agent": "nobody", "rooms": "A"}).headers["location"]


def test_change_never_opens_or_loses_private_clearance(P, local):
    import pyotp as o
    P.gate.issue(local)
    P.gate.change(P.gate.stepup(o.TOTP(P.gate.totp_secret()).now()), local.agent, frozenset({"A"}), True)
    assert P.gate.passport(local.agent).read == local.read and P.gate.passport(local.agent).write_floor == local.write_floor
    with pytest.raises(Exception, match="step-up"):
        P.gate.change(None, local.agent, frozenset({"*"}), True)


def test_add_memory_ask_lock_and_move(P, dash):
    login(P, dash)
    t = csrf(dash)
    dash.post("/rooms", data={"csrf": t, "name": "Garden", "who": "room"})
    save = lambda text, who, room="Garden": dash.post("/remember", data={"csrf": t, "text": text, "room": room, "who": who}).headers["location"]
    inside, outside = mk("in", rooms=frozenset({"Garden"})), mk("out", rooms=frozenset({"Other"}))
    private, shared = save("The roses need water on Tuesday.", "private"), save("The tulips need water on Monday.", "room")
    assert not P.recall(inside, "roses water Tuesday", types=["fact"])["items"] or "roses" not in str(P.recall(inside, "roses water Tuesday")["items"])
    assert "tulips" in str(P.recall(inside, "tulips water Monday")["items"]) and "tulips" not in str(P.recall(outside, "tulips water Monday")["items"])
    assert "err=" in save("x y z", "private", "No such room") and "err=" in save("  ", "private") and "err=" in save("x y z", "nobody")
    rec = shared.split("?")[0]
    dash.post("/rooms", data={"csrf": t, "name": "House", "who": "all"})
    dash.post(rec, data={"csrf": t, "do": "move", "room": "House"})
    assert "House" in dash.get(rec).text and "tulips" not in str(P.recall(outside, "tulips water Monday")["items"])       # a move does not open it
    dash.post(rec, data={"csrf": t, "do": "lock"})
    assert "tulips" not in str(P.recall(inside, "tulips water Monday")["items"])
    pid = private.split("?")[0].split("/")[-1]
    dash.post(f"/declassify/{pid}", data={"csrf": t, "to": "shared"})
    assert "roses" in str(P.recall(inside, "roses water Tuesday")["items"])
    dash.post(f"/record/{pid}", data={"csrf": t, "do": "lock"})                                                           # shared, then private again
    assert "roses" not in str(P.recall(inside, "roses water Tuesday")["items"])


def test_backup_buttons(P, dash, tmp_path):
    login(P, dash)
    t = csrf(dash)
    P.retain(mk("x"), "a fact to back up", room="R")
    assert "err=" in dash.post("/drill", data={"csrf": t, "do": "backup"}).headers["location"]                            # no folder: nothing is written in the clear
    (P.home / "config.toml").write_text(f'backup_dest = "{tmp_path / "disk"}"\n')
    assert "msg=" in dash.post("/drill", data={"csrf": t, "do": "backup"}).headers["location"] and list((tmp_path / "disk").glob("vault-seq*"))
    assert "msg=" in dash.post("/drill", data={"csrf": t, "do": "check"}).headers["location"] and "Passed" in dash.get("/drill").text


def test_close_all_private_data(P, dash):
    from palace.keeper import access
    login(P, dash)
    t = csrf(dash)
    for topic in ("Career", "Travel"):
        access.request(P, mk("cloud"), topic, "for a test")
    for a in access.view(P)["waiting"]:
        dash.post("/access", data={"csrf": t, "id": a["id"], "do": "approve"})
    assert len(access.view(P)["open"]) == 2 and "2 open now" in dash.get("/").text
    dash.post("/access/stop-all", data={"csrf": t})
    assert access.view(P)["open"] == []


def test_hand_off_reads_as_text(P, dash):
    from palace.keeper import sessions
    h = sessions.handoff(P, mk("x"), to="any", room="R", goal="Finish the pictures", session="s-handoff-1", remaining=["Add three pictures"])
    login(P, dash)
    page = dash.get(f"/record/{h['handoff_id']}").text
    assert "<h1>Finish the pictures</h1>" in page and "- Add three pictures" in page and "from_agent" not in page
    for path in ("/sessions", "/records"):
        assert "Finish the pictures" in dash.get(path).text and "from_agent" not in dash.get(path).text, path


def test_chat_reads_private_memories_keeps_the_talk_and_shows_when_it_is_off(P, dash):
    seen = []

    class Helper:
        name, up = "Test/helper-1", True

        def ready(self):
            return self.up

        def embed(self, texts):
            return None

        def chat(self, system, user, max_tokens=800):
            seen.append(user)
            ids = re.findall(r'id="(\w{26})"', user)
            return f"On **Tuesday** [{ids[0]}] [01AAAAAAAAAAAAAAAAAAAAAAAA]." if ids else "Memory does not have it."
    P.router.p = RulesOnly()
    login(P, dash)
    t = csrf(dash)
    assert "Inactive" in dash.get("/").text and 'name="q"' not in dash.get("/").text                                       # no model: no box to type in
    assert "err=" in dash.post("/chat", data={"csrf": t, "q": "Hello?"}).headers["location"]
    P.router.p = helper = Helper()
    dash.post("/remember", data={"csrf": t, "text": "The roses need water on Tuesday.", "room": "Unsorted", "who": "private"})
    assert dash.post("/chat", data={"csrf": t, "q": "When do the <b>roses</b> need water?"}).headers["location"] == "/#chat"
    page = dash.get("/").text
    assert "On Tuesday." in page and "&lt;b&gt;roses" in page and "01AAAAAAAA" not in page and page.count('<a href="/record/') == 1 and "helper-1" in page
    dash.post("/chat", data={"csrf": t, "q": "And the day after?"})
    assert "Owner: When do the" in seen[-1] and "roses need water" in seen[-1]                                              # a short question keeps the subject
    assert "err=" in dash.post("/chat", data={"csrf": "bad", "q": "roses"}).headers["location"] and len(seen) == 2
    dash.post("/chat", data={"csrf": t, "do": "clear"})
    assert "On Tuesday." not in dash.get("/").text
    helper.up = False
    assert "Inactive" in dash.get("/").text


def test_owner_chooses_the_helper_model(P, dash, monkeypatch):
    from palace.keeper import router
    base = router.SERVERS[1][1]
    P.router.p = RulesOnly()
    monkeypatch.delenv("PALACE_OMLX_URL", raising=False)
    monkeypatch.setattr(router.Omlx, "models", lambda self: ["good", "broken"] if self.base == base else None)
    monkeypatch.setattr(router.Omlx, "chat", lambda self, s, u, max_tokens=800: "OK" if self.model == "good" else None)
    login(P, dash)
    t = csrf(dash)
    use = lambda v: dash.post("/model", data={"csrf": t, "model": v}).headers["location"]
    for bad in (f"{base} broken", f"{base} missing", "http://127.0.0.1:9/v1 good", "http://evil.example/v1 good", ""):
        assert "err=" in use(bad) and router.chosen(P.home) is None and P.router.rules_only, bad
    assert "msg=" in use(f"{base} good") and P.router.p.name == "good" and P.router.ready()
    assert router.Omlx(base, "").ready() and not router.Omlx(base, "missing").ready()                                      # an empty name in the settings means: use the first model
    monkeypatch.setenv("PALACE_OMLX_URL", "http://127.0.0.1:8453/v1")
    assert router.chosen(P.home).name == "good"                                                                             # the choice stays after a restart
    page = dash.get("/model").text
    assert "Ready" in page and re.search(r'value="[^"]* good" required checked', page) and "LM Studio" in page
