import re

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from palace.core.errors import PalaceError
from palace.core.scope import Restrictions
from palace.keeper import owner
from palace.keeper.budget import pack, tokens
from tests.conftest import Fake, mk


def ids(reply):
    return [i["id"] for i in reply["items"]]


def test_retain_recall_brief_roundtrip(P, cloud):
    a = P.retain(cloud, "The harness uses oMLX for local models.", room="Builds/Proj", rtype="fact")
    assert a["seq"] == 1 and a["scope"] == {"flags": [], "rooms": []}
    r = P.recall(cloud, "oMLX local models")
    assert ids(r) == [a["event_id"]] and r["degraded"] is False  # fake embedder available
    assert "<memory-data nonce=" in r["items"][0]["text"] and a["event_id"] in r["items"][0]["text"]
    b = P.brief(cloud)
    assert a["event_id"] in ids(b) and b["cached"] is False
    assert P.brief(cloud)["cached"] is True


def test_nonce_is_fresh_per_reply(P, cloud):
    P.retain(cloud, "alpha beta gamma delta", room="R")
    n = [re.search(r'nonce="(\w+)"', P.recall(cloud, "alpha")["items"][0]["text"]).group(1) for _ in range(2)]
    assert n[0] != n[1]


def test_idempotent_retain(P, cloud):
    a = P.retain(cloud, "same thing twice", room="R", idem="k1")
    b = P.retain(cloud, "same thing twice", room="R", idem="k1")
    assert b["duplicate"] is True and b["event_id"] == a["event_id"]
    assert P.health()["records"] == 1


def test_no_room_no_scope_files_private_and_cloud_never_sees_it(P, cloud, local):
    a = P.retain(local, "secret plan about acquisition")             # local passport, no room, no scope
    assert a["scope"]["flags"] == ["local_only", "private"]
    assert ids(P.recall(cloud, "acquisition")) == []                 # L2
    assert ids(P.recall(local, "acquisition")) == [a["event_id"]]
    with pytest.raises(PalaceError) as e:
        P.open(cloud, [a["event_id"]])
    assert e.value.code == "NOT_FOUND"                               # invisible == missing (INV-10)
    with pytest.raises(PalaceError) as e2:
        P.open(cloud, ["01AAAAAAAAAAAAAAAAAAAAAAAA"])
    assert e2.value.as_dict() == e.value.as_dict()


def test_open_db_never_holds_restricted(P, cloud, local):
    P.retain(cloud, "public note about cats", room="R")
    P.retain(local, "private note about dogs", room="R")
    assert owner.verify(P) == []
    with P.pools.open.conn() as c:
        assert c.execute("SELECT COUNT(*) FROM items WHERE flags!=''").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1


def test_verify_catches_planted_restricted_row(P, cloud):
    P.retain(cloud, "public note about cats", room="R")
    from palace.store.db import connect
    c = connect(P.vault.index_dir / "open.db")
    c.execute("UPDATE items SET flags='private'")
    assert any("INV-8" in x for x in owner.verify(P))


def test_no_write_down_via_write_floor(P, local):
    a = P.retain(local, "anything", room="Open/Room", scope=Restrictions())
    assert set(a["scope"]["flags"]) >= {"local_only", "private"}


def test_room_grant_enforced(P):
    p = mk("narrow", rooms=frozenset({"A"}))
    with pytest.raises(PalaceError):
        P.retain(p, "x y z", room="B")
    from palace.core.scope import named_scope
    P.retain(mk("wide"), "needle in B", room="B", scope=named_scope("shared", "B"))
    P.retain(p, "needle in A", room="A", scope=named_scope("shared", "A"))
    assert len(P.recall(p, "needle")["items"]) == 1                  # B not granted


def test_degraded_when_model_down(tmp_path, clock, cloud):
    from palace.keeper.service import Palace
    P = Palace(tmp_path / "h", provider=Fake(down=True), clock=clock)
    P.retain(cloud, "keyword only retrieval works", room="R")
    r = P.recall(cloud, "keyword retrieval")
    assert r["degraded"] is True and len(r["items"]) == 1
    P.close()


def test_clerk_derives_facts_with_union_scope(P, cloud, local):
    a = P.retain(cloud, "Alex uses uv. The server runs macOS. Backups use restic.", room="R")
    b = P.retain(local, "Private salary figure is high. Another private sentence here.", room="R")
    P.tick()
    with P.pools.full().conn() as c:
        facts = c.execute("SELECT * FROM items WHERE kind='fact'").fetchall()
    assert len(facts) == 5
    for f in facts:
        src = a["event_id"] if a["event_id"] in f["sources"] else b["event_id"]
        assert (f["flags"] == "") == (src == a["event_id"])          # INV-7 union with source
    assert owner.verify(P) == []


def test_clerk_waits_when_model_down(tmp_path, clock, cloud):
    from palace.keeper.service import Palace
    P = Palace(tmp_path / "h", provider=Fake(down=True), clock=clock)
    P.retain(cloud, "Something durable happened today.", room="R")
    P.tick()
    assert P.health()["queued_jobs"] == 1
    P.close()


def test_clerk_race_forget_discards_output(P, cloud):
    from palace.keeper import clerk
    a = P.retain(cloud, "A fact that will vanish soon.", room="R")
    with P.pools.full().conn() as c:
        it = c.execute("SELECT * FROM items WHERE id=?", (a["event_id"],)).fetchone()
    out = clerk.ClerkOut(facts=[clerk.Fact(text="A fact that will vanish soon.")])
    owner.forget_now(P, [a["event_id"]])
    clerk._commit_facts(P, it, out)                                  # stale version: must discard
    with P.pools.full().conn() as c:
        assert c.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0


def test_session_aware_recall_and_cursor(P, cloud):
    for i in range(12):
        P.retain(cloud, f"zebra note number {i} with extra padding words to take up room in the reply", room="R")
    r1 = P.recall(cloud, "zebra", budget_tokens=250, session="s1")
    assert r1["truncated"] and r1["next_cursor"]
    r2 = P.recall(cloud, "zebra", cursor=r1["next_cursor"], budget_tokens=250)
    assert not set(ids(r1)) & set(ids(r2))
    other = mk("other")
    with pytest.raises(PalaceError):                                  # cursors are bound to the passport
        P.recall(other, "zebra", cursor=r1["next_cursor"])
    r3 = P.recall(cloud, "zebra", budget_tokens=2000, session="s1")   # repeat in session returns only new
    assert not set(ids(r1)) & set(ids(r3))


@settings(max_examples=60, suppress_health_check=[HealthCheck.function_scoped_fixture], deadline=None)
@given(st.lists(st.text(min_size=1, max_size=300), max_size=30), st.integers(100, 3000))
def test_reply_never_exceeds_budget(texts, budget):
    items = [{"id": str(i), "text": t} for i, t in enumerate(texts)]
    reply = pack(items, budget, {"query": "q", "degraded": False})
    assert tokens(reply) <= budget


def test_attention_flow_and_rebuild_equivalence(P, cloud, clock):
    a = P.retain(cloud, "durable fact about attention", room="R")
    b = P.retain(cloud, "second fact about attention", room="R")
    clock.advance(20 * 86400)
    P.open(cloud, [a["event_id"]], session="s")
    P.outcome(cloud, [a["event_id"]], "used", session="s")
    P.outcome(cloud, [b["event_id"]], "rejected", session="s")
    ans = ids(P.recall(cloud, "attention"))
    P.attn.flush(wait=True)
    before = owner.attention_state(P)
    assert before[a["event_id"]][0] > before[b["event_id"]][0]
    owner.rebuild(P)
    assert owner.attention_state(P) == before                         # INV-1 / INV-16
    assert ids(P.recall(cloud, "attention")) == ans
    assert owner.verify(P) == []


def test_keeper_reads_do_not_count_as_use(P, cloud, clock):
    a = P.retain(cloud, "keeper will read this one", room="R")
    before = owner.attention_state(P)
    P.tick()
    P.attn.flush(wait=True)
    assert owner.attention_state(P)[a["event_id"]] == before[a["event_id"]]


def test_forget_full_cycle(P, cloud, writer_only, clock):
    a = P.retain(cloud, "Please forget this sentence entirely.", room="R", source_id="notes/x.md")
    P.tick()
    P.open(cloud, [a["event_id"]], session="s")
    P.attn.flush(wait=True)
    sid = P.gate.stepup(__import__("pyotp").TOTP(P.gate.totp_secret()).now())
    out = owner.forget_request(P, sid, [a["event_id"]])
    assert "Obsidian" in " ".join(out["cannot_erase"])
    assert P.health()["records"] >= 1                                 # pending: nothing deleted yet
    clock.advance(601)
    P.tick()
    assert P.health()["records"] == 0                                 # derived fact cascaded too
    assert not list(P.vault.root.glob("bodies/*")) and not list(P.vault.root.glob("records/*/*.md"))
    assert a["event_id"] not in "".join(f.read_text() for f in (P.vault.root / "attention").glob("*.jsonl"))
    owner.rebuild(P)
    assert P.health()["records"] == 0 and owner.verify(P) == []
    assert P.vault.is_forgotten("notes/x.md")                          # source suppression


def test_forget_needs_stepup_and_undo(P, cloud, clock):
    a = P.retain(cloud, "keep me maybe", room="R")
    with pytest.raises(PalaceError) as e:
        owner.forget_request(P, None, [a["event_id"]])
    assert e.value.code == "STEPUP_REQUIRED"
    sid = P.gate.stepup(__import__("pyotp").TOTP(P.gate.totp_secret()).now())
    owner.forget_request(P, sid, [a["event_id"]])
    assert owner.forget_undo(P, sid, a["event_id"])
    clock.advance(1000)
    P.tick()
    assert [i["id"] for i in P.open(cloud, [a["event_id"]], "s")["items"]] == [a["event_id"]]


def test_declassify_makes_it_visible_and_frozen(P, cloud, local):
    a = P.retain(local, "shareable once approved", room="R")
    assert ids(P.recall(cloud, "shareable")) == []
    sid = P.gate.stepup(__import__("pyotp").TOTP(P.gate.totp_secret()).now())
    owner.declassify(P, sid, a["event_id"], Restrictions())
    assert ids(P.recall(cloud, "shareable")) == [a["event_id"]]
    assert owner.verify(P) == []
    with P.pools.full().conn() as c:
        assert c.execute("SELECT frozen FROM items").fetchone()[0] == 1


def test_stepup_expires(P, clock):
    import pyotp
    sid = P.gate.stepup(pyotp.TOTP(P.gate.totp_secret()).now())
    P.gate.require_stepup(sid)
    clock.advance(16 * 60)
    with pytest.raises(PalaceError):
        P.gate.require_stepup(sid)
    with pytest.raises(PalaceError):
        P.gate.stepup("000000")


def test_daily_cap(P):
    from palace.core.scope import DailyCaps
    p = mk("capped", caps=DailyCaps(writes=2, reads=100))
    P.retain(p, "one two three", room="R")
    P.retain(p, "four five six", room="R")
    with pytest.raises(PalaceError) as e:
        P.retain(p, "seven eight nine", room="R")
    assert e.value.code == "CAP_EXCEEDED"


def test_audit_and_errors_hold_no_content(P, cloud, local):
    a = P.retain(local, "TOPSECRET-CONTENT-123", room="R")
    try:
        P.open(cloud, [a["event_id"]])
    except PalaceError as e:
        assert "TOPSECRET" not in str(e.as_dict())
    rows = P.gate.ops.execute("SELECT * FROM audit").fetchall()
    assert rows and all("TOPSECRET" not in str(r) for r in rows)
