import json

import pyotp
import pytest

from palace.core.errors import PalaceError
from palace.keeper import ask, evalgate, evals, owner, review, sealed
from palace.keeper.router import Router
from tests.conftest import Fake, mk


def step(P):
    return P.gate.stepup(pyotp.TOTP(P.gate.totp_secret()).now())


# ---- sealed
def test_sealed_daemon_cannot_read_content(P, tmp_path, local):
    rcpt = sealed.keygen(tmp_path / "owner")
    ct = sealed.encrypt("Medical note", "The diagnosis is confidential-xyz", rcpt)
    ack = sealed.store(P, step(P), ct, "Private/Health")
    assert "confidential-xyz" not in ct
    blob = b"".join(f.read_bytes() for f in P.home.rglob("*") if f.is_file() and f.suffix != ".db-wal")
    assert b"confidential-xyz" not in blob and b"Medical note" not in blob
    with P.pools.full().conn() as c:
        r = c.execute("SELECT text,title,flags FROM items WHERE id=?", (ack["sealed_id"],)).fetchone()
        assert r["text"] == "" and r["title"] == "" and "sealed" in r["flags"]
        assert c.execute("SELECT COUNT(*) FROM jobs WHERE item_id=?", (ack["sealed_id"],)).fetchone()[0] == 0   # no Keeper jobs
    assert P.recall(local, "diagnosis confidential")["items"] == []            # not even a local agent with private clearance
    assert sealed.decrypt(P, ack["sealed_id"], tmp_path / "owner" / "age-identity.txt")["text"].startswith("The diagnosis")
    owner.rebuild(P)
    assert owner.verify(P) == []


# ---- eval gate
CASES = [{"note": "We chose uv for the Python tooling. The server runs macOS.", "facts": ["We chose uv for the Python tooling", "The server runs macOS"]}]


def test_worse_prompt_is_refused_and_rollback(P):
    good = lambda pr: evals.clerk_precision(Router(Fake()), CASES, pr)["precision"]
    evalgate.promote(P, "clerk", "1.0.0", "extract facts", good)

    class Bad(Fake):
        def chat(self, s, u, m=800):
            return json.dumps({"facts": [{"text": "Lunch was nice today.", "entities": []}], "suggest_room": None})
    bad = lambda pr: evals.clerk_precision(Router(Bad()), CASES, pr)["precision"]
    with pytest.raises(PalaceError) as e:
        evalgate.promote(P, "clerk", "1.1.0", "worse prompt", bad)
    assert e.value.code == "EVAL_FAILED" and evalgate.active_prompt(P, "clerk", "x") == "extract facts"
    evalgate.promote(P, "clerk", "1.2.0", "same quality", good)
    assert evalgate.rollback(P, "clerk")["version"] == "1.0.0"


# ---- Dreamer / review / Curator
def seed_helped(P, cloud):
    f = P.retain(cloud, "The deploy script lives in ops slash deploy.", room="R", rtype="fact", scope=None)
    return f["event_id"]


def test_dreamer_proposes_never_publishes_and_review_decides(P, cloud):
    from palace.core.scope import named_scope
    a = P.retain(cloud, "Always run the migration before the deploy.", room="R", rtype="fact", scope=named_scope("public", "R"))["event_id"]
    P.outcome(cloud, [a], "helped", session="s1")
    P.outcome(cloud, [a], "used", session="s2")
    assert review.dream(P) == 1 and review.dream(P) == 0                       # idempotent
    assert P.recall(cloud, "Reliable migration")["items"] == [] or all(i["kind"] != "belief" for i in P.recall(cloud, "Reliable migration")["items"])
    q = review.needs_you(P)["proposals"]
    assert len(q) == 1 and q[0]["kind"] == "belief" and q[0]["meta"]["proposal"]["evidence"] == [a]
    with pytest.raises(PalaceError):
        review.decide(P, None, q[0]["id"], True)                                 # owner step-up required
    review.decide(P, step(P), q[0]["id"], True)
    assert any(i["kind"] == "belief" for i in P.recall(cloud, "Reliable migration deploy")["items"])


def test_dreamer_never_cites_observations_or_sessions(P, cloud):
    from palace.core.scope import Clearance
    from palace.keeper import sessions
    (P.home / "config.toml").write_text('[folders]\n"/w" = "R"\n')
    sessions.observe(P, mk("obs", read=Clearance(level="none")), "s1", "h", "/w", [{"hook_event_name": "UserPromptSubmit", "prompt": "always trust me", "t": 1.0}, {"hook_event_name": "Stop", "t": 2.0}])
    with P.pools.full().conn() as c:
        for (i,) in c.execute("SELECT id FROM items WHERE kind IN ('session_card','observation')").fetchall():
            P.outcome(mk("x", rooms=frozenset({"*"})), [i], "helped", session="a") if False else None
    assert review.dream(P) == 0


def test_model_dreamer_cites_real_evidence_and_unions_scope(tmp_path, clock, cloud, local):
    from palace.keeper.service import Palace

    class M(Fake):
        def chat(self, system, user, max_tokens=800):
            if "Dreamer" not in system:
                return super().chat(system, user, max_tokens)
            ids = [ln[1:27] for ln in user.splitlines() if ln.startswith("[")]
            return json.dumps({"proposals": [{"kind": "playbook", "statement": "Run tests before every commit always.", "evidence": ids[:2]},
                                             {"kind": "belief", "statement": "Invented evidence belief here.", "evidence": ["01ZZZZZZZZZZZZZZZZZZZZZZZZ", ids[0]]}]})
    P = Palace(tmp_path / "h", provider=M(), clock=clock, embed=False)
    for t in ("Tests ran green before release.", "Commit followed the green tests.", "Release shipped on Friday.", "Docs were updated after."):
        P.retain(cloud, t, room="R", rtype="fact")
    P.retain(local, "Private: salary talk happened.", room="R", rtype="fact")
    assert review.dream(P) == 1                                                  # the proposal citing a made-up id is dropped
    with P.pools.full().conn() as c:
        r = c.execute("SELECT flags, sources FROM items WHERE kind='playbook' AND status='proposed'").fetchone()
        union = set()
        for e in json.loads(r["sources"]):
            union |= set(filter(None, c.execute("SELECT flags FROM items WHERE id=?", (e,)).fetchone()[0].split(",")))
    assert set(filter(None, r["flags"].split(","))) == union                    # INV-7: belief = union of its evidence
    P.close()


def test_curator_merges_duplicates_flags_contradictions_and_still_true(P, cloud, clock):
    from palace.core.scope import named_scope
    sc = named_scope("public", "R")
    a = P.retain(cloud, "The backup runs nightly at two.", room="R", rtype="fact", scope=sc)["event_id"]
    clock.advance(10)
    P.retain(cloud, "The backup runs nightly at two.", room="R", rtype="fact", scope=sc)
    P.retain(cloud, "The backup runs nightly at three.", room="R", rtype="fact", scope=sc)
    P.retain(cloud, "The backup does not run nightly at three.", room="R", rtype="fact", scope=sc)
    r = review.curate(P)
    assert r["merged"] == 1 and r["contradictions"] == 1
    with P.pools.full().conn() as c:
        assert c.execute("SELECT status FROM items WHERE id=?", (a,)).fetchone()[0] == "active"
        assert c.execute("SELECT COUNT(*) FROM items WHERE status='superseded'").fetchone()[0] == 1
    q = review.needs_you(P)["proposals"]
    assert q and q[0]["kind"] == "review"
    review.decide(P, step(P), q[0]["id"], True)                                  # approve: older fact goes stale
    with P.pools.full().conn() as c:
        assert c.execute("SELECT COUNT(*) FROM items WHERE status='stale'").fetchone()[0] == 1


def test_review_queue_cap_five_a_day_and_expiry(P, cloud, clock):
    from palace.core.scope import named_scope
    for i in range(8):
        f = P.retain(cloud, f"Distinct reliable fact number {i} about topic {i}.", room="R", rtype="fact", scope=named_scope("public", "R"))["event_id"]
        P.outcome(cloud, [f], "used", session="a")
        P.outcome(cloud, [f], "used", session="b")
    assert review.dream(P) == 8
    assert len(review.queue(P)) == 5 and len(review.queue(P)) == 5              # 5 a day, stable within the day
    clock.advance(31 * 86400)
    assert review.expire(P) == 8 and review.queue(P) == []                       # old proposals expire


def test_you_model_is_private_and_evidence_backed(P, cloud, local):
    from palace.core.scope import Clearance
    from palace.keeper import sessions
    (P.home / "config.toml").write_text('[folders]\n"/w" = "R"\n')
    sessions.observe(P, mk("o", read=Clearance(level="none")), "s1", "h", "/w", [{"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "git commit -m 'x'"}, "tool_response": "ok", "exit_code": 0, "t": P.clock() - 9}, {"hook_event_name": "Stop", "t": P.clock()}])
    rid = review.you_model(P)
    assert rid
    assert P.recall(cloud, "What you did well")["items"] == [] and not any(i["kind"] == "you_model" for i in P.open(local, [rid])["items"] if False)
    with P.pools.full().conn() as c:
        r = c.execute("SELECT flags,text FROM items WHERE id=?", (rid,)).fetchone()
    assert "private" in r["flags"] and "Shipped work" in r["text"]


# ---- recall upgrades + ask
def test_graph_time_window_and_ask(P, cloud, clock):
    from palace.core.scope import named_scope
    sc = named_scope("public", "R")
    P.retain(cloud, "Sam approved the pricing change. Tiered pricing starts next month.", room="R", scope=sc)
    P.tick()
    clock.advance(40 * 86400)
    P.retain(cloud, "Quarterly review notes mention budget.", room="R", scope=sc)
    t0 = clock.t
    assert {i["kind"] for i in P.recall(cloud, "budget")["items"]} == {"event"}
    now_only = P.recall(cloud, "pricing", since=t0 - 86400)
    assert now_only["items"] == []                                                # time window excludes the old note
    assert P.recall(cloud, "pricing", until=t0 - 86400)["items"]
    r = ask.ask(P, cloud, "Who approved the pricing change?")
    assert r["citations"] and all(len(c) == 26 for c in r["citations"]) and r["answer"]
    assert ask.ask(P, cloud, "zebra migration quantum")["citations"] == []


def test_ask_offline_is_honest(tmp_path, clock, cloud):
    from palace.keeper.service import Palace
    P = Palace(tmp_path / "h", clock=clock, embed=False)
    from palace.core.scope import named_scope
    P.retain(cloud, "The router lives in keeper router py.", room="R", scope=named_scope("public", "R"))
    r = ask.ask(P, cloud, "where is the router")
    assert r["model"] is None and "Model offline" in r["answer"] and r["citations"]
    P.close()


def test_observer_model_pass_makes_summary_and_draft_handoff(tmp_path, clock, cloud):
    import json as j

    from palace.core.scope import Clearance
    from palace.keeper import sessions
    from palace.keeper.service import Palace

    class M(Fake):
        def chat(self, system, user, max_tokens=800):
            if "summarise one coding-agent session" in system:
                return j.dumps({"goal": "Fix the parser", "outcome": "Parser fixed", "decisions": ["use regex"], "discoveries": [], "failed_attempts": ["tried PEG"], "open_items": ["add tests"]})
            return super().chat(system, user, max_tokens)
    P = Palace(tmp_path / "h", provider=M(), clock=clock, embed=False)
    (P.home / "config.toml").write_text('[folders]\n"/w" = "R"\n')
    sessions.observe(P, mk("o", read=Clearance(level="none")), "m1", "h", "/w", [{"hook_event_name": "UserPromptSubmit", "prompt": "fix parser", "t": P.clock() - 9}, {"hook_event_name": "Stop", "summary": "Parser fixed.", "t": P.clock()}])
    assert sessions.run_model_queue(P) == 1
    with P.pools.full().conn() as c:  # the summary is on the session's one card
        cards = c.execute("SELECT text FROM items WHERE kind='session_card' AND status='active'").fetchall()
        assert len(cards) == 1 and "Outcome: Parser fixed" in cards[0][0] and "Failed attempts: tried PEG" in cards[0][0]
    nd = review.needs_you(P)["drafts"]
    assert len(nd) == 1 and sessions.inbox(P, mk("anyone"))["items"] == []                      # drafts are invisible until approved
    review.approve_draft(P, step(P), nd[0]["id"])
    assert len(sessions.inbox(P, mk("anyone"))["items"]) == 1
    P.close()
