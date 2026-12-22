"""Quality rules and the repair service. The same rules run every night and, with `palace repair`, over everything stored so far.
A record of no use goes on the shelf: hidden from replies, still in the vault, and one command takes a whole run back.
After `[shelf] keep_days` (30) on the shelf, `clear_shelf` deletes it for good."""
from __future__ import annotations

import json
import re
import time
from collections import Counter
from typing import TYPE_CHECKING, Any

from palace.core.ids import ulid
from palace.core.scope import PRIVATE
from palace.keeper import backup, sessions
from palace.store.writer import Op, Writer

if TYPE_CHECKING:
    from palace.keeper.service import Palace

TEST_NOTE = re.compile(r"\b(smoke|capture|wiring|connection) test\b", re.I)
GENERIC_GOAL = "Continue the session's work"
NAMES = {"blank": "Summary with no goal and no result", "repeat": "Same line saved again for the same session", "test": "Connection test",
         "in-card": "Older summary, now on the session's card", "source-changed": "Fact from an older version of a note", "generic": "Draft hand-off that names no work", "late": "Draft hand-off written long after its session"}


def _rows(P: Palace, q: str, *a: Any) -> list[Any]:
    with P.pools.full().conn() as c:
        return c.execute(q, a).fetchall()


def plan(P: Palace) -> list[dict[str, str]]:
    """What the rules would change: id, new status and reason. Reads only."""
    out: dict[str, dict[str, str]] = {}

    def add(r: Any, status: str, why: str) -> None:
        out.setdefault(r["id"], {"id": r["id"], "status": status, "why": why, "kind": r["kind"]})

    carded = {r["session"] for r in _rows(P, "SELECT session FROM items WHERE kind='session_card' AND status='active' AND text LIKE '%' || char(10) || 'Outcome: %'")}
    seen: set[tuple[str, str]] = set()
    for r in _rows(P, "SELECT * FROM items WHERE kind IN ('observation','session_card') AND status='active' ORDER BY recorded, seq"):
        summary = r["kind"] == "session_card" or "model summary" in r["text"][:200]
        if summary and sessions.is_blank(r["text"]):
            add(r, "shelved", "blank")
        elif summary and r["kind"] == "observation" and r["session"] in carded:
            add(r, "shelved", "in-card")
        elif r["kind"] == "observation":
            k = (r["session"] or "", r["text"])
            if k in seen:
                add(r, "shelved", "repeat")
            seen.add(k)
    for r in _rows(P, "SELECT * FROM items WHERE kind='event' AND status='active' AND length(text)<500"):
        if TEST_NOTE.search(r["text"]):
            add(r, "shelved", "test")
    for r in _rows(P, "SELECT * FROM items WHERE kind='fact' AND author='clerk' AND status IN ('active','stale') AND sources<>'[]'"):
        src = json.loads(r["sources"])
        st = {s["id"]: s for s in _rows(P, f"SELECT id, status, source_id FROM items WHERE id IN ({','.join('?' * len(src))})", *src)}
        if src and all(out.get(s, {}).get("why") == "test" for s in src):
            add(r, "shelved", "test")
        elif st and all(s["status"] == "superseded" and _reread(P, s["source_id"]) for s in st.values()):
            add(r, "superseded", "source-changed")
    for r in _rows(P, "SELECT * FROM items WHERE kind='handoff' AND status='draft'"):
        try:
            h = json.loads(r["text"])
        except ValueError:
            continue
        if h.get("goal", "").strip() in ("", GENERIC_GOAL):
            add(r, "expired", "generic")
        elif (evs := sessions.read_raw(P, r["session"] or "")) and r["recorded"] - evs[-1]["t"] > 2 * 86400:
            add(r, "expired", "late")
    return list(out.values())


def _reread(P: Palace, source_id: str | None) -> bool:
    """The note's newest version has its facts (or needed none), so the older facts can go."""
    return bool(source_id) and bool(_rows(P, "SELECT 1 FROM items i JOIN jobs j ON j.item_id=i.id WHERE i.source_id=? AND i.status='active' AND j.status='done'", source_id))


def apply(P: Palace, actions: list[dict[str, str]], run: str) -> int:
    """Status changes only, each marked with the run so that `undo` can take them back."""
    for i in range(0, len(actions), 200):
        part = actions[i:i + 200]

        def build(w: Writer, part: list[dict[str, str]] = part):
            evs = []
            for a in part:
                r = w.full.execute("SELECT status, flags, rooms FROM items WHERE id=?", (a["id"],)).fetchone()
                if r is None or r["status"] == a["status"]:
                    continue
                evs.append(w.new_event("status_changed", target=a["id"], status=a["status"], author="quality", meta={"shelf": a["why"], "was": r["status"], "run": run, "at": P.clock()},
                                       scope={"flags": [x for x in r["flags"].split(",") if x], "rooms": [x for x in r["rooms"].split(",") if x]}))
            return evs, {}, {}
        P.writer.submit(Op(build, lane="background")).result(timeout=60)
    P.brief_cache.clear()
    return len(actions)


def undo(P: Palace, run: str) -> int:
    rows = _rows(P, "SELECT * FROM items WHERE json_extract(meta,'$.run')=?", run)

    def build(w: Writer):
        return [w.new_event("status_changed", target=r["id"], status=json.loads(r["meta"])["was"], author="quality", meta={"run": None, "shelf": None},
                            scope={"flags": [x for x in r["flags"].split(",") if x], "rooms": [x for x in r["rooms"].split(",") if x]}) for r in rows], {}, {}
    P.writer.submit(Op(build)).result(timeout=60)
    P.brief_cache.clear()
    return len(rows)


def requeue_parked(P: Palace) -> int:
    """Notes the model could not read before get another try with the current prompt."""
    n = _rows(P, "SELECT COUNT(*) n FROM jobs WHERE status='parked'")[0]["n"]

    def build(w: Writer):
        w.full.execute("UPDATE jobs SET status='queued', reason='' WHERE status='parked'")
        return [], {}, {}
    P.writer.submit(Op(build)).result(timeout=30)
    return n


def session_ids(P: Palace) -> list[str]:
    return sorted(f.name.removesuffix(".meta.json") for f in P.vault.p("sessions/raw").glob("*.meta.json"))


def queue_summaries(P: Palace) -> int:
    """Every session that still has no summary waits for the model; the daemon works through them."""
    todo = [s for s in session_ids(P) if ((sessions.read_meta(P, s) or {}).get("summary") or {}).get("v") != sessions.SUMMARY_V]
    P.model_queue.update(todo)
    return len(todo)


def lock(P: Palace, ids: list[str]) -> int:
    """Make records private, with everything made from them; for a session card, the whole session. Only the owner can open them again (Declassify)."""
    add = {"flags": sorted(PRIVATE.flags), "rooms": []}

    def build(w: Writer):
        todo, seen = list(ids), set[str]()
        while todo:
            i = todo.pop()
            if i in seen or w.full.execute("SELECT 1 FROM items WHERE id=?", (i,)).fetchone() is None:
                continue
            seen.add(i)
            me = w.full.execute("SELECT kind, session FROM items WHERE id=?", (i,)).fetchone()
            if me["kind"] == "session_card" and me["session"]:  # older cards say the same, and the next card takes its scope from the session
                todo += [r["id"] for r in w.full.execute("SELECT id FROM items WHERE session=?", (me["session"],))]
                if (m := sessions.read_meta(P, me["session"])):
                    m["scope"]["flags"] = sorted({*m["scope"]["flags"], *PRIVATE.flags})
                    w.vault.write_atomic(f"sessions/raw/{me['session']}.meta.json", json.dumps(m).encode())
            todo += [r["id"] for r in w.full.execute("SELECT id, sources FROM items WHERE sources LIKE ?", (f"%{i}%",)) if i in json.loads(r["sources"])]
        return [w.new_event("scope_added", target=i, add=add, author="owner", scope=add) for i in sorted(seen)], {}, {"locked": len(seen)}
    n = P.writer.submit(Op(build)).result(timeout=30)["locked"]
    P.brief_cache.clear()
    return n


def keep_days(P: Palace) -> int:
    return int(P.config().get("shelf", {}).get("keep_days", 30))


def _shelved_at(meta: dict[str, Any]) -> float:
    if meta.get("at"):
        return float(meta["at"])
    n = 0
    for ch in str(meta.get("run") or "").rsplit("-", 1)[-1][:10]:  # runs before 2026-12-23: the time is in the run id
        n = n * 32 + "0123456789ABCDEFGHJKMNPQRSTVWXYZ".index(ch)
    return n / 1000


def clear_shelf(P: Palace, days: int | None = None, dry_run: bool = False) -> dict[str, Any]:
    """Delete what has been on the shelf for `days`. Not deleted: a record that a live record is made from, and a repeat whose twin is gone."""
    days = keep_days(P) if days is None else days
    if days <= 0:
        return {"off": True, "deleted": 0}
    rows = _rows(P, "SELECT id, text, session, meta FROM items WHERE status='shelved'")
    metas = {r["id"]: json.loads(r["meta"]) for r in rows}
    since = {i: _shelved_at(m) for i, m in metas.items()}
    since = {i: t for i, t in since.items() if t}  # no known date: it stays
    old = [r for r in rows if r["id"] in since and since[r["id"]] <= P.clock() - days * 86400]
    used = {s for r in _rows(P, "SELECT sources FROM items WHERE status<>'shelved' AND sources<>'[]'") for s in json.loads(r["sources"])}
    live = {(r["session"], r["text"]) for r in _rows(P, "SELECT session, text FROM items WHERE status='active' AND kind='observation'")}
    gone = [r["id"] for r in old if r["id"] not in used and (metas[r["id"]].get("shelf") != "repeat" or (r["session"], r["text"]) in live)]
    out = {"deleted": len(gone), "kept_because_used": len(old) - len(gone), "still_waiting": len(rows) - len(old),
           "next": time.strftime("%Y-%m-%d", time.localtime(min(since.values()) + days * 86400)) if since else None}
    if dry_run or not gone:
        return out | {"dry_run": dry_run}

    def build(w: Writer):
        now = [i for i in gone if (r := w.full.execute("SELECT status FROM items WHERE id=?", (i,)).fetchone()) and r["status"] == "shelved"]
        day = time.strftime("%Y-%m-%d", time.gmtime(P.clock()))
        for i in now:  # ledger first, as in owner.forget_now: a crash can only finish the job. The source note is not suppressed.
            w.vault.ledger_add(i, None, day)
        ev = w.new_event("forgotten", targets=sorted(now), author="quality", scope={"flags": [], "rooms": []})
        for i in now:
            w.vault.delete_files_for(i)
        return [ev] if now else [], {}, {}
    P.writer.submit(Op(build, lane="background")).result(timeout=120)
    backup.push_ledger(P)
    return out


def move(P: Palace, ids: list[str], room: str) -> int:
    """File records in another room. Who may read them does not change."""
    def build(w: Writer):
        evs = []
        for i in ids:
            r = w.full.execute("SELECT flags, rooms, room FROM items WHERE id=?", (i,)).fetchone()
            if r is not None and r["room"] != room:
                evs.append(w.new_event("moved", target=i, room=room, was=r["room"], author="owner",
                                       scope={"flags": [x for x in r["flags"].split(",") if x], "rooms": [x for x in r["rooms"].split(",") if x]}))
        return evs, {}, {"moved": len(evs)}
    n = P.writer.submit(Op(build)).result(timeout=30)["moved"]
    P.brief_cache.clear()
    return n


def repair(P: Palace, dry_run: bool = False) -> dict[str, Any]:
    """Bring everything stored so far to today's rules. Safe to run again: a second run finds nothing to do."""
    parked = _rows(P, "SELECT COUNT(*) n FROM jobs WHERE status='parked'")[0]["n"]
    if dry_run:
        acts = plan(P)
        return {"dry_run": True, "sessions": len(session_ids(P)), "notes_to_read_again": parked, "changes": dict(Counter(a["why"] for a in acts)), "total": len(acts)}
    run = f"repair-{ulid()}"
    for s in session_ids(P):
        sessions.distill(P, s)  # one clean card per session; the older cards stay in the history
    alias = P.config().get("room_alias", {})
    moved = sum(move(P, [r["id"] for r in _rows(P, "SELECT id FROM items WHERE room=?", old)], new) for old, new in alias.items())
    acts = plan(P)
    apply(P, acts, run)
    return {"run": run, "changes": dict(Counter(a["why"] for a in acts)), "total": len(acts), "moved": moved,
            "notes_to_read_again": requeue_parked(P), "summaries_waiting": queue_summaries(P)}


def health(P: Palace) -> dict[str, Any]:
    """How much of what agents can be given is worth giving."""
    live = _rows(P, "SELECT id, kind, text, flags FROM items WHERE status IN ('active','stale') AND kind NOT IN ('you_model','report','sealed')")
    bad = {a["id"] for a in plan(P)}
    cards = [r for r in live if r["kind"] == "session_card"]
    good_cards = [r for r in cards if re.search(r"^Outcome: (?!Result not recorded)", r["text"], re.M)]
    poor = bad | {r["id"] for r in cards} - {r["id"] for r in good_cards}
    shelf = {r["why"] or "other": r["n"] for r in _rows(P, "SELECT json_extract(meta,'$.shelf') why, COUNT(*) n FROM items WHERE status='shelved' GROUP BY 1")}
    return {"live": len(live), "useful": sum(r["id"] not in poor for r in live), "cards": len(cards), "cards_with_result": len(good_cards),
            "open_to_cloud": sum(not r["flags"] for r in live), "shelf": shelf,
            "parked_notes": _rows(P, "SELECT COUNT(*) n FROM jobs WHERE status='parked'")[0]["n"], "waiting_summaries": len(P.model_queue)}
