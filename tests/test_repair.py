"""The 2026-12 repair: search in parts, honest answers, fact history, access for 24 hours, quality shelf, nightly run."""
import json

import pyotp
import pytest

from palace.core.errors import PalaceError
from palace.core.scope import PRIVATE, Clearance
from palace.keeper import access, nightly, owner, quality, review, sessions
from palace.keeper.recall import excerpt
from palace.keeper.router import form
from palace.keeper.service import Palace
from palace.store import db
from palace.store.writer import Op
from tests.conftest import Fake, mk


def step(P):
    return P.gate.stepup(pyotp.TOTP(P.gate.totp_secret()).now())


def ids(r):
    return [i["id"] for i in r["items"]]


def obs():
    return mk("observer", read=Clearance(level="none"))


def note(P, name, text, **kw):
    return P.retain(mk("obsidian-sync"), text, room=kw.pop("room", "Notes/AI"), source_id=name, **kw)["event_id"]


def test_long_note_is_found_by_its_part_and_named_by_its_file(P, cloud):
    text = "---\ntags: [x]\n---\n# Intro\n" + "filler words here. " * 300 + "\n\n# Deployment\nThe zephyr gateway listens on port 9911.\n\n" + "tail words. " * 300
    i = note(P, "AI/Gateway Notes.md", text)
    it = P.recall(cloud, "zephyr gateway port")["items"][0]
    assert it["id"] == i and it["title"] == "Gateway Notes" and "9911" in it["text"] and it["partial"] and len(it["text"]) < 1000
    assert "tail words" in P.open(cloud, [i])["items"][0]["text"]
    assert all(len(p) <= db.PART for p in db.split(text)) and "9911" in "".join(db.split(text))


def test_excerpt_keeps_the_matching_lines():
    t = "a b c. " * 200 + "\nthe budget cap is 40 dollars\n" + "x y z. " * 200
    assert "40 dollars" in excerpt(t, ["budget", "cap"], 200) and len(excerpt(t, ["budget"], 200)) <= 204


def test_excerpt_without_a_question_begins_at_the_start():
    assert excerpt("Goal: fix it. " + "z. " * 300, [], 100).startswith("Goal: fix it") and excerpt("Goal: fix it. " + "z. " * 300, ["nope"], 100).startswith("Goal")


def test_old_fact_keeps_its_rank_and_newest_version_wins(P, cloud, clock):
    words = "The orchid server backup runs from the basement machine every night and keeps thirty days of copies"
    a = P.retain(cloud, words + " at 2.", room="R")["event_id"]
    clock.advance(86400 * 400)
    b = P.retain(cloud, words + " at 4.", room="R")["event_id"]
    r = P.recall(cloud, "orchid server backup")
    assert ids(r) == [b] and r["items"][0]["older"] == [a]
    only = P.retain(cloud, "The lighthouse code is kept by Priya.", room="R")["event_id"]
    clock.advance(86400 * 900)
    P.retain(cloud, "A lighthouse was painted.", room="R")
    assert ids(P.recall(cloud, "who keeps the lighthouse code"))[0] == only


def test_reply_says_how_complete_it_is(P, cloud):
    P.retain(cloud, "MyApp uses SQLite for storage.", room="R")
    assert P.recall(cloud, "MyApp storage")["state"] == "found"
    r = P.recall(cloud, "MyApp billing invoices vendor")
    assert r["state"] == "not_found" and "billing" in r["note"]


def test_key_ends_the_older_value_and_history_stays(P, cloud, clock):
    a = P.retain(cloud, "MyApp version is 1.2", room="R", key="myapp.version")["event_id"]
    then = clock()
    clock.advance(86400 * 5)
    b = P.retain(cloud, "MyApp version is 1.3", room="R", key="MyApp.Version", basis="tool")["event_id"]
    assert ids(P.recall(cloud, "MyApp version")) == [b]
    assert ids(P.recall(cloud, "MyApp version", as_of=then + 60)) == [a]
    P.retain(cloud, "MyApp version is 9.9", room="R", key="myapp.version", basis="external")
    assert b in ids(P.recall(cloud, "MyApp version"))                       # a web page cannot end a proven value
    owner.rebuild(P)
    assert owner.verify(P) == [] and a not in ids(P.recall(cloud, "MyApp version"))


def test_agent_cannot_speak_as_the_owner(P, cloud):
    P.retain(cloud, "Alex said the launch is in March.", room="R", basis="owner")
    assert 'basis="reported"' in P.recall(cloud, "launch March")["items"][0]["text"]
    with pytest.raises(PalaceError):
        P.retain(cloud, "x y z", room="R", basis="trust me")


def test_wrong_fact_is_hidden_at_once_and_the_owner_decides(P, cloud):
    i = P.retain(cloud, "The kestrel service runs on port 80.", room="R")["event_id"]
    mine = note(P, "k.md", "My kestrel plan is final.")
    P.outcome(cloud, [i, mine], "wrong", note="port is 81")
    assert ids(P.recall(cloud, "kestrel")) == [mine]                              # the owner's own words are only questioned
    q = {p["meta"]["actions"][0]["target"]: p["id"] for p in review.needs_you(P)["proposals"]}
    review.decide(P, step(P), q[i], False)
    assert i in ids(P.recall(cloud, "kestrel"))


def test_save_without_a_room_works_for_a_limited_passport(P, local):
    p = mk("cc", rooms=frozenset({"R"}))
    a = P.retain(p, "A thought about quokkas.")
    assert a["room"] == "Unsorted" and a["scope"]["flags"] and "R" in a["note"] and P.recall(p, "quokkas")["items"] == []
    with pytest.raises(PalaceError) as e:
        P.retain(p, "x", room="Other")
    assert "R" in e.value.hint


# ------------------------------------------------------------ personal data
def test_access_is_per_topic_per_agent_for_24_hours(P, cloud, clock):
    i = note(P, "Career/Plan.md", "The career plan targets the platform lead role.", room="Notes/Career", scope=PRIVATE)
    r = P.recall(cloud, "career plan platform role")
    assert r["items"] == [] and r["locked"] == [{"topic": "Career", "matches": 1}] and i not in json.dumps(r) and "Plan.md" not in json.dumps(r)
    with pytest.raises(PalaceError):
        P.open(cloud, [i])
    assert access.request(P, cloud, "Career", "to prepare the CV")["status"] == "waiting"
    w = access.view(P)["waiting"]
    with pytest.raises(PalaceError):
        access.decide(P, None, w[0]["id"], True)                                  # only with the owner's code
    access.decide(P, step(P), w[0]["id"], True)
    assert ids(P.recall(cloud, "career plan platform role")) == [i] and P.open(cloud, [i])["items"]
    assert P.recall(mk("other"), "career plan platform role")["items"] == []      # another agent stays closed
    assert access.view(P)["shares"][0]["records"][0]["id"] == i
    clock.advance(86400 + 1)
    assert P.recall(cloud, "career plan platform role")["items"] == []
    with pytest.raises(PalaceError):
        P.open(cloud, [i])


def test_family_health_money_are_asked_every_time(P, cloud):
    a = note(P, "Career/Pay.md", "Career plan: my salary target for the platform role.", room="Notes/Career", scope=PRIVATE)
    s = step(P)
    for t in ("Career", "Money"):
        access.request(P, cloud, t, "offer talk")
        access.decide(P, s, access.view(P)["waiting"][0]["id"], True)
        got = ids(P.recall(cloud, "career plan salary platform"))
        assert got == ([a] if t == "Money" else [])                               # the room alone does not open a salary
    b = note(P, "Career/Pay2.md", "Another salary note for a bank role.", room="Notes/Career", scope=PRIVATE)
    assert P.recall(cloud, "another salary bank role")["items"] == []             # the one use is spent
    assert P.open(cloud, [a])["items"]                                            # what was given stays readable for the day
    with pytest.raises(PalaceError):
        P.open(cloud, [b])


def test_secrets_work_and_employer_data_never_open(P, cloud):
    (P.home / "config.toml").write_text('[never_share]\nterms = ["AcmeCorp"]\n')
    from palace.core.scope import WORK
    note(P, "a.md", "The wifi password for the falcon router is hunter2.", room="Notes/AI", scope=PRIVATE)
    note(P, "b.md", "AcmeCorp falcon roadmap.", room="Notes/AI", scope=PRIVATE)
    note(P, "c.md", "Falcon work item.", room="Notes/AI", scope=WORK)
    access.request(P, cloud, "AI", "x")
    access.decide(P, step(P), access.view(P)["waiting"][0]["id"], True)
    r = P.recall(cloud, "falcon")
    assert r["items"] == [] and r["locked"] is None


def test_derived_fact_is_as_closed_as_its_note(P, cloud):
    note(P, "f.md", "My wife likes the heron park. The heron park opens at nine.", room="Notes/AI", scope=PRIVATE)
    P.tick()
    access.request(P, cloud, "AI", "x")
    access.decide(P, step(P), access.view(P)["waiting"][0]["id"], True)
    assert P.recall(cloud, "heron park opens nine")["items"] == []


# ------------------------------------------------------------ sessions
def test_form_and_unwrapped_answer(tmp_path, clock):
    f = form(sessions.SessionSummary)
    assert f["goal"] == "<what the person wanted>" and f["open_items"] == ["<work left to do>"]

    class M(Fake):
        def chat(self, system, user, max_tokens=800):
            return json.dumps({"properties": {"goal": "Fix it", "outcome": "Fixed"}})
    P = Palace(tmp_path / "h", provider=M(), clock=clock, embed=False)
    assert P.router.structured("s", "u", sessions.SessionSummary).goal == "Fix it"
    M.chat = lambda *a, **k: json.dumps({"properties": {}})
    assert P.router.structured("s", "u", sessions.SessionSummary) is None         # a blank summary is refused
    P.close()


@pytest.mark.parametrize("raw,want", [
    ("This message is from member 86-ab.\nMake it shorter\n\nAttached local files:\n- a.png: /x/a.png", "Make it shorter"),
    ("You have one assignment in a chat.\n\nCurrent assignment:\nWeekly run\nExpected result: Complete it.", "Weekly run"),
    ("<system-reminder>\nnoise\n</system-reminder>\nFix the bug", "Fix the bug"),
    ("This session is being continued from a previous conversation", ""), ("[Image: original 1x2]", ""), ("Fix <b> tags", "Fix <b> tags")])
def test_clean_prompt(raw, want):
    assert sessions.clean_prompt(raw) == want


def _session(P, sid="s1", cwd="/w", prompt="fix the parser"):
    (P.home / "config.toml").write_text('[folders]\n"/w" = "R"\n')
    t = P.clock()
    evs = [{"hook_event_name": "UserPromptSubmit", "prompt": prompt, "t": t}, {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "make"}, "exit_code": 2, "t": t + 1}]
    for n in range(3):
        sessions.observe(P, obs(), sid, "claude-code", cwd, [*evs, {"hook_event_name": "Stop", "last_assistant_message": f"done {n}", "t": t + 10 + n}])


def test_one_observation_per_session_line_and_word_search(P, cloud):
    _session(P)
    assert len(sessions.sessions_search(P, cloud, session_id="s1", level="observations")["items"]) == 1
    assert sessions.sessions_search(P, cloud, "parser that I wanted to fix")["items"]


# ------------------------------------------------------------ repair + nightly
def _old_record(P, rtype, text, session, status="active"):
    from palace.core.ids import sha256
    from palace.store.vault import Vault
    from palace.store.writer import Op

    def build(w):
        ev = w.new_event("record_written", rtype=rtype, room="R", author="observer", session=session, scope={"flags": [], "rooms": ["R"]}, sources=[])
        data = Vault.dump_record({"id": ev["ulid"], "rtype": rtype, "author": "observer", "session": session, "sources": [], "status": status, "meta": {}}, text)
        ev["body_hash"] = sha256(data)
        return [ev], {w.vault.record_path(rtype, ev["ulid"]): data}, {"id": ev["ulid"]}
    return P.writer.submit(Op(build)).result(timeout=10)["id"]


def test_repair_shelves_only_the_useless_twice_is_the_same_and_undo(P, cloud):
    _session(P)
    blank = _old_record(P, "observation", "Session x — model summary\nGoal: \nOutcome: ", "x")
    rep = [_old_record(P, "observation", "[failure] make -> exit 1", "x") for _ in range(3)]
    draft = _old_record(P, "handoff", json.dumps({"goal": quality.GENERIC_GOAL}), "x", "draft")
    test = P.retain(cloud, "Functional smoke test: the wire works.", room="R")["event_id"]
    good = P.retain(cloud, "The parser uses a table.", room="R")["event_id"]
    dry = quality.repair(P, dry_run=True)
    assert dry["changes"] == {"blank": 1, "repeat": 2, "test": 1, "generic": 1}
    out = quality.repair(P)
    st = {r["id"]: r["status"] for r in quality._rows(P, "SELECT id, status FROM items")}
    assert [st[i] for i in (blank, *rep, draft, test, good)] == ["shelved", "active", "shelved", "shelved", "expired", "shelved", "active"]
    assert quality.repair(P)["total"] == 0 and owner.verify(P) == []
    owner.rebuild(P)
    assert {r["id"]: r["status"] for r in quality._rows(P, "SELECT id, status FROM items")} == st
    quality.undo(P, out["run"])
    assert not quality._rows(P, "SELECT id FROM items WHERE status='shelved'")


def test_old_index_layout_is_rebuilt_and_done_jobs_stay_done(tmp_path, clock, cloud):
    P = Palace(tmp_path / "h", provider=Fake(), clock=clock)
    P.retain(cloud, "The heron uses uv. It runs on macOS.", room="R", idem="k")
    P.tick()
    calls = P.router.p.calls
    P.writer.submit(__import__("palace.store.writer", fromlist=["Op"]).Op(lambda w: (w.full.execute("UPDATE meta SET v='1' WHERE k='schema'"), ([], {}, {}))[1])).result()
    P.close()
    P = Palace(tmp_path / "h", provider=(f := Fake()), clock=clock)
    assert P.recall(cloud, "heron")["items"] and owner.verify(P) == [] and P.retain(cloud, "again", room="R", idem="k")["duplicate"]
    from palace.keeper import clerk
    clerk.run_clerk(P)
    assert f.calls == 0 and calls
    P.close()


def test_nightly_report_page_and_tuning_gate(P, cloud):
    _session(P)
    m = sessions.read_meta(P, "s1")
    P.vault.write_atomic("sessions/raw/s1.meta.json", json.dumps({**m, "summary": {"goal": "Fix the parser", "outcome": "The parser works", "decisions": ["use a table"], "open_items": ["add tests"]}}).encode())
    sessions.distill(P, "s1")
    got = [P.retain(cloud, f"Subject{n} thing{n} is kept in drawer{n}.", room="R")["event_id"] for n in range(40)]
    P.vault.append_lines(nightly.QUESTIONS, [json.dumps({"q": f"where is thing{n} of subject{n}", "target": i, "kind": "event"}) for n, i in enumerate(got)])
    P.recall(cloud, "walrus tusk polish")
    before = dict(nightly.R.PARAMS)
    r = nightly.run(P)
    assert not [k for k, v in r.items() if isinstance(v, dict) and "error" in v], r
    assert r["test_all"]["share"] == 1.0 and r["tune"]["kept"] is False and nightly.R.PARAMS == before      # nothing better: nothing changes
    assert r["usage"]["unanswered"] == ["walrus tusk polish"] and not nightly.due(P)
    b = P.brief(cloud, folder="/w")
    pg = [i for i in b["items"] if i["section"] == "project_page"]
    assert pg and "The parser works" in pg[0]["text"] and "add tests" in pg[0]["text"]
    assert nightly.pages(P) and len(quality._rows(P, "SELECT id FROM items WHERE kind='page' AND status='active' AND room='R'")) == 1
    assert "Searches" in nightly.weekly(P, "2027-01-17")


def test_brief_is_not_empty_for_an_unknown_folder(P, cloud):
    P.retain(cloud, "The parser uses a table.", room="R", rtype="fact")
    b = P.brief(cloud, folder="/somewhere/else")
    assert b["items"] and "other rooms" in b["note"]


def test_forget_takes_older_versions_and_test_questions_too(P, cloud):
    a = note(P, "AI/Osprey.md", "The osprey plan is old.")
    b = note(P, "AI/Osprey.md", "The osprey plan is new.")
    P.vault.append_lines(nightly.QUESTIONS, [json.dumps({"q": "what is the osprey plan", "target": "AI/Osprey.md", "kind": "event"})])
    P.recall(cloud, "osprey plan")
    owner.forget_now(P, [b])
    assert not quality._rows(P, "SELECT id FROM items WHERE id IN (?,?)", a, b) and nightly.questions(P) == []
    assert not P.gate.rows("SELECT 1 FROM searches WHERE query LIKE '%osprey%'") and owner.verify(P) == []


def test_move_changes_the_room_and_not_the_readers(P, cloud):
    i = P.retain(mk("obsidian-sync"), "Secret osprey.", room="Old", scope=PRIVATE)["event_id"]
    assert quality.move(P, [i], "New") == 1 and quality.move(P, [i], "New") == 0
    r = quality._rows(P, "SELECT room, flags FROM items WHERE id=?", i)[0]
    assert r["room"] == "New" and r["flags"] and P.recall(cloud, "osprey")["items"] == []


def test_dashboard_approves_access(P, cloud):
    from fastapi.testclient import TestClient

    from palace.server.app import create_app
    access.request(P, cloud, "Career", "<b>why</b>")
    with TestClient(create_app(P), base_url="http://127.0.0.1:7710", follow_redirects=True) as web:
        assert "Career" not in web.get("/access").text
        web.post("/login", data={"code": pyotp.TOTP(P.gate.totp_secret()).now()})
        page = web.get("/access").text
        assert "Allow Career for" in page and "<b>why</b>" not in page
        csrf = page.split('name="csrf" value="')[1].split('"')[0]
        i = access.view(P)["waiting"][0]["id"]
        web.post("/access", data={"id": i, "do": "approve"})
        assert access.view(P)["waiting"]                                          # no csrf token: nothing happens
        web.post("/access", data={"id": i, "do": "approve", "csrf": csrf})
        assert access.view(P)["open"][0]["topic"] == "Career" and web.get("/quality").status_code == 200


def test_old_session_without_closing_words_gets_no_guesses_and_no_draft(tmp_path, clock):
    class M(Fake):
        def chat(self, system, user, max_tokens=800):
            return json.dumps({"goal": "Fix the parser", "outcome": "All done", "decisions": ["guess"], "open_items": ["guess"]})
    P = Palace(tmp_path / "h", provider=M(), clock=clock, embed=False)
    t = clock() - 5 * 86400
    sessions.observe(P, obs(), "s9", "h", "/w", [{"hook_event_name": "UserPromptSubmit", "prompt": "fix it", "t": t}, {"hook_event_name": "Stop", "t": t + 1}])
    sessions.observe(P, obs(), "s8", "h", "/w", [{"hook_event_name": "UserPromptSubmit", "prompt": "fix it", "t": t}, {"hook_event_name": "Stop", "summary": "Fixed.", "t": t + 1}])
    assert sessions.run_model_queue(P) == 2 and quality.queue_summaries(P) == 0
    text = {r["session"]: r["text"] for r in quality._rows(P, "SELECT session, text FROM items WHERE kind='session_card' AND status='active'")}
    assert "guess" not in text["s9"] and "Result not recorded" in text["s9"] and "Decisions: guess" in text["s8"]
    assert review.needs_you(P)["drafts"] == []
    P.close()


def test_clear_shelf_deletes_only_old_useless_records(P, clock):
    sessions.observe(P, obs(), "s1", "h", "/w", [{"hook_event_name": "UserPromptSubmit", "prompt": "fix it", "t": clock()}])
    keep, useless, source = (P.retain(mk("claude-code"), t, room="AI")["event_id"] for t in ("Good osprey note.", "Useless walrus note.", "Heron note behind a fact."))
    w = lambda i, why: {"id": i, "status": "shelved", "why": why, "kind": "event"}  # noqa: E731
    P.writer.submit(Op(lambda w: ([], {}, w.full.execute("UPDATE items SET sources=? WHERE id=?", (json.dumps([source]), keep)) and {}))).result()
    quality.apply(P, [w(useless, "test"), w(source, "test")], "nightly-x")
    assert quality.clear_shelf(P)["deleted"] == 0                                    # too early
    clock.t += 31 * 86400
    assert quality.clear_shelf(P, dry_run=True)["deleted"] == 1 and quality._rows(P, "SELECT 1 FROM items WHERE id=?", useless)
    out = quality.clear_shelf(P)
    assert out["deleted"] == 1 and out["kept_because_used"] == 1
    assert [bool(quality._rows(P, "SELECT 1 FROM items WHERE id=?", i)) for i in (keep, useless, source)] == [True, False, True]
    assert not P.vault.p(P.vault.body_path(useless)).exists() and owner.verify(P) == []
    owner.rebuild(P)
    assert not quality._rows(P, "SELECT 1 FROM items WHERE id=?", useless)


def test_shelf_date_of_an_older_run_comes_from_its_id():
    from palace.core.ids import ulid
    assert quality._shelved_at({"run": f"repair-{ulid(1_800_000_000_000)}"}) == 1_800_000_000 and quality._shelved_at({}) == 0


def test_lock_closes_a_record_and_what_was_made_from_it(P, cloud):
    i = P.retain(mk("claude-code"), "Osprey employer note.", room="AI")["event_id"]
    j = P.retain(mk("claude-code"), "Osprey page made from it.", room="AI")["event_id"]
    P.writer.submit(Op(lambda w: ([], {}, w.full.execute("UPDATE items SET sources=? WHERE id=?", (json.dumps([i]), j)) and {}))).result()
    assert len(P.recall(cloud, "osprey")["items"]) == 2
    assert quality.lock(P, [i]) == 2 and P.recall(cloud, "osprey")["items"] == []


def test_owner_approves_with_the_code_on_the_request_page(P, cloud, clock):
    from fastapi.testclient import TestClient

    from palace.server.app import create_app
    note(P, "Career/Plan.md", "The career plan targets the platform lead role.", room="Notes/Career", scope=PRIVATE)
    link = access.request(P, cloud, "Career", "<b>why</b>")["message"].split("7710")[1].split(" ")[0]
    code = pyotp.TOTP(P.gate.totp_secret()).now()
    with TestClient(create_app(P), base_url="http://127.0.0.1:7710") as web:
        assert web.get("/icon.png").content[:4] == b"\x89PNG" and web.get("/logo.svg").status_code == 200
        assert "Career" in web.get(link).text and "<b>why</b>" not in web.get(link).text and web.get("/approve/x").status_code == 404
        wrong = "000000" if code != "000000" else "111111"
        assert web.post(link, data={"code": wrong, "do": "approve"}).status_code == 403 and access.view(P)["open"] == []
        r = web.post(link, data={"code": code, "do": "approve"})
        assert r.status_code == 200 and "palace_session" not in r.headers.get("set-cookie", "")
        assert access.view(P)["open"][0]["topic"] == "Career" and P.recall(cloud, "career plan platform role")["items"]
        assert web.get("/access", follow_redirects=False).status_code == 303               # the code opened one request, not the dashboard
        for _ in range(10):
            web.post("/login", data={"code": wrong})
        with pytest.raises(PalaceError, match="Too many"):
            P.gate.stepup(code)
        clock.t += 301
        P.gate.stepup(code)


def test_lock_of_a_session_card_keeps_its_next_card_private(P, cloud):
    (P.home / "config.toml").write_text('[folders]\n"/work/proj" = "Builds/Proj"\n')
    ev = [{"hook_event_name": "UserPromptSubmit", "prompt": "fix the osprey rent plan", "t": P.clock()}, {"hook_event_name": "Stop", "t": P.clock()}]
    sessions.observe(P, obs(), "s1", "h", "/work/proj", ev)
    card = quality._rows(P, "SELECT id, flags FROM items WHERE kind='session_card' AND status='active'")[0]
    assert not card["flags"] and quality.lock(P, [card["id"]]) >= 1
    sessions.observe(P, obs(), "s1", "h", "/work/proj", [{"hook_event_name": "UserPromptSubmit", "prompt": "and more osprey", "t": P.clock() + 1}, {"hook_event_name": "Stop", "t": P.clock() + 2}])
    assert all(r["flags"] for r in quality._rows(P, "SELECT flags FROM items WHERE session='s1'")) and P.recall(cloud, "osprey rent")["items"] == []


def test_word_search_is_normal_and_a_worse_private_match_is_not_named(tmp_path, clock, cloud):
    f = Fake()
    f.embed_model, f.embed = None, lambda texts: None
    P = Palace(tmp_path / "h", provider=f, clock=clock)
    a = P.retain(cloud, "The heron pump uses the backup model Alpha.", room="R")["event_id"]
    note(P, "p.md", "The heron pump and its backup.", room="Notes/Career", scope=PRIVATE)
    r = P.recall(cloud, "heron pump backup model")
    assert ids(r) == [a] and r["degraded"] is False and r["locked"] is None
    P.close()


def test_a_new_summary_is_on_the_project_page_at_once(P, cloud, clock, monkeypatch):
    (P.home / "config.toml").write_text('[folders]\n"/w" = "R"\n')
    P.retain(cloud, "The parser uses a table.", room="R", rtype="fact")
    sessions.observe(P, obs(), "s1", "h", "/w", [{"hook_event_name": "UserPromptSubmit", "prompt": "Fix the parser", "t": clock() - 9},
                                                {"hook_event_name": "Stop", "last_assistant_message": "The parser works", "t": clock()}])
    monkeypatch.setattr(P.router, "structured", lambda *a, **k: sessions.SessionSummary(goal="Fix the parser", outcome="The parser works"))
    assert sessions.distill_model(P, "s1")
    assert "The parser works" in quality._rows(P, "SELECT text FROM items WHERE kind='page' AND status='active' AND room='R'")[0]["text"]


def test_every_result_of_a_long_session_is_kept_and_personal_ones_are_not_in_the_open_card(P, cloud, tmp_path):
    from palace.keeper.transcripts import transcript_events
    (P.home / "config.toml").write_text('[folders]\n"/w" = "R"\n')
    P.retain(cloud, "The parser uses a table.", room="R", rtype="fact")
    say = lambda who, n, text: {"type": who, "sessionId": "L1", "cwd": "/w", "timestamp": f"2026-12-06T10:{n:02d}:00Z", "message": {"content": text if who == "user" else [{"type": "text", "text": text}]}}  # noqa: E731
    f = tmp_path / "t.jsonl"
    f.write_text("\n".join(json.dumps(x) for x in [
        say("user", 0, "set the backups"), say("assistant", 1, "The heron agent now falls back to model Alpha when its limit is reached."),
        say("user", 2, "and the pay"), say("assistant", 3, "Your salary of the heron job is in the sheet, and the sheet is up to date."),
        say("user", 4, "draw the poster"), say("assistant", 5, "The poster is ready and it has three colours in total.")]))
    sid, cwd, evs = transcript_events(f)
    assert [e["hook_event_name"] for e in evs] == ["UserPromptSubmit", "Stop"] * 3
    sessions.observe(P, obs(), sid, "claude-code", cwd, evs[-2:])                  # the newest part came first; the full transcript is read later
    sessions.observe(P, obs(), sid, "claude-code", cwd, evs)
    r = P.recall(cloud, "heron agent falls back to which model")
    assert r["items"] and "model Alpha" in r["items"][0]["text"]
    full = P.open(cloud, [r["items"][0]["id"]])["items"][0]["text"]
    assert "Checkpoint: The poster is ready" in full and "salary" not in full
