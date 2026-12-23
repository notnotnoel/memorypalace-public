"""Personal data for cloud agents: closed by default, opened by the owner for one topic and one agent, for 24 hours.
Family, health and money are asked every time. Passwords, keys and employer data never open. Each use is recorded."""
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from palace.core.errors import invalid, not_found
from palace.core.ids import ulid
from palace.core.scope import PRIVATE, Passport
from palace.keeper import recall as R
from palace.keeper import scrub

if TYPE_CHECKING:
    from palace.keeper.service import Palace

TTL = 86400
ASK_EACH_TIME = ("Family", "Health", "Money")
# shortcut: topics come from the room and from words; a note that names none of these words keeps its room's topic. Upgrade: a checked local model.
_SENSITIVE = (
    ("Health", re.compile(r"\b(doctor|hospital|clinic|diagnos\w*|medic(?:al|ine|ation)s?|symptoms?|surgery|therap(?:y|ist)|pregnan\w*|blood (?:test|pressure)|mental health|illness|disease|prescription)\b", re.I)),
    ("Money", re.compile(r"\b(salar(?:y|ies)|bank(?:ing)?|account (?:number|balance)|loans?|mortgage|debts?|tax(?:es)?|net worth|savings|investments?|portfolio value|expenses?|payslip|credit card|insurance|CPF|(?:USD|SGD|EUR|INR) ?\d)|\$ ?\d", re.I)),
    ("Family", re.compile(r"\b(wife|husband|spouse|son|daughter|child(?:ren)?|kids?|baby|mother|father|mom|mum|dad|parents?|brother|sister|family|wedding|marriage)\b", re.I)),
)
_SECRET_WORDS = re.compile(r"\b(passwords?|passcodes?|passphrase|private key|recovery codes?|seed phrase|api key|passport (?:no|number)|NRIC|FIN number)\b|\[REDACTED\]", re.I)


def _never(P: Palace, text: str) -> bool:
    employer = [t.lower() for t in P.config().get("never_share", {}).get("terms", [])]
    return bool(_SECRET_WORDS.search(text)) or scrub.redact_secrets(text) != text or any(t in text.lower() for t in employer)


def personal(P: Palace, text: str) -> bool:
    return _never(P, text) or any(rx.search(text) for _, rx in _SENSITIVE)


def topics_of(P: Palace, c: sqlite3.Connection, row: sqlite3.Row, depth: int = 3) -> frozenset[str] | None:
    """Every topic that must be open before this record may be shared. None = never shared."""
    flags = set(filter(None, row["flags"].split(",")))
    text = f"{row['title']}\n{row['text']}\n{row['source_id'] or ''}"
    if not flags <= PRIVATE.flags or _never(P, text):
        return None
    room = row["room"].split("/")[-1]
    if room == "Unsorted" and row["session"]:  # the work folder says more than "Unsorted"
        from palace.keeper import sessions
        room = ((sessions.read_meta(P, row["session"]) or {}).get("cwd") or room).rstrip("/").split("/")[-1]
    out = {name for name, rx in _SENSITIVE if rx.search(text)}
    if room not in ASK_EACH_TIME or not out:
        out.add(room)
    for s in json.loads(row["sources"]) if depth else []:  # a fact taken from a note is as closed as the note
        src = c.execute("SELECT * FROM items WHERE id=?", (s,)).fetchone()
        t = topics_of(P, c, src, depth - 1) if src is not None else frozenset()
        if t is None:
            return None
        out |= t
    return frozenset(out)


def _live(P: Palace, agent: str) -> dict[str, tuple[str, bool, str]]:
    """topic -> (approval id, asked each time, ids already shared under it)."""
    return {t: (i, bool(o), ids) for i, t, o, ids in
            P.gate.rows("SELECT id, topic, once, ids FROM access WHERE agent=? AND status IN ('approved','used') AND until>? ORDER BY ts", agent, P.clock())}


def _spent(P: Palace) -> set[str]:
    return {r[0] for r in P.gate.rows("SELECT id FROM access WHERE status='used'")}


def opener(P: Palace, p: Passport) -> Callable[[sqlite3.Connection, sqlite3.Row], bool]:
    """The grant check for load_for. An ask-each-time approval that was used still opens the records it already gave, no others."""
    live, spent = _live(P, p.agent), _spent(P)

    def ok(c: sqlite3.Connection, row: sqlite3.Row) -> bool:
        if not live or p.read.level == "none" or not ("*" in p.rooms or R.restr(row).rooms <= p.rooms):
            return False
        ts = topics_of(P, c, row)
        return bool(ts) and all(t in live and (live[t][0] not in spent or row["id"] in live[t][2].split(",")) for t in ts)
    return ok


def look(P: Palace, p: Passport, query: str, qvec: list[float] | None, types: list[str] | None, room: str | None, limit: int, budget: int, best: float = 0.0) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Private records that match: those the owner opened for this agent, and per closed topic only a count.
    A closed topic is named only when it matches better than the best open record (`best`): else the agent does not need it."""
    if p.tier == "full" or p.read.level == "none":
        return [], []
    pool, now, hits = P.pools.full(), P.clock(), {}
    ids = R.candidates(pool, p, query, qvec, types, room, now, limit=30, hits=hits, private=True)
    ok, opened, closed = opener(P, p), [], {}
    with pool.conn() as c:
        for i in ids:
            row = c.execute("SELECT * FROM items WHERE id=?", (i,)).fetchone()
            match = R.coverage(query, f"{row['title']} {row['text']}")
            if match < 0.6 or not ("*" in p.rooms or R.restr(row).rooms <= p.rooms):
                continue
            if ok(c, row):
                opened.append(i)
            elif match > best:
                ts = topics_of(P, c, row)
                for t in ts or ():
                    closed[t] = closed.get(t, 0) + 1
    recs = R.load_for(p, pool, opened[:budget], now, hits=hits, limit=limit, query=query, grant=ok)
    return recs, [{"topic": t, "matches": n} for t, n in sorted(closed.items())]


def used(P: Palace, p: Passport, ids: list[str]) -> None:
    """Record what was really sent. An ask-each-time approval is spent by it."""
    live, by_topic = _live(P, p.agent), {}
    with P.pools.full().conn() as c:
        for i in ids:
            row = c.execute("SELECT * FROM items WHERE id=?", (i,)).fetchone()
            if row is not None and row["flags"]:
                for t in topics_of(P, c, row) or ():
                    by_topic.setdefault(t, []).append(i)
    for t, got in by_topic.items():
        if t in live:
            aid, once, before = live[t]
            P.gate.rows("INSERT INTO shares VALUES(?,?,?,?,?)", P.clock(), p.agent, t, aid, ",".join(got))
            if once:
                P.gate.rows("UPDATE access SET status='used', ids=? WHERE id=?", ",".join(filter(None, [before, *got])), aid)


def request(P: Palace, p: Passport, topic: str, reason: str) -> dict[str, Any]:
    """An agent asks. Only the owner can answer."""
    P.gate.count(p, "writes")
    topic, reason = topic.strip()[:60], re.sub(r"\s+", " ", reason).strip()[:300]
    if not topic or not reason:
        raise invalid("Give the topic and the reason.", "use a topic from `locked` in a palace_recall reply")
    if topic in _live(P, p.agent) and _live(P, p.agent)[topic][0] not in _spent(P):
        return {"status": "approved", "topic": topic, "message": "Already open for you. Search again."}
    old = P.gate.rows("SELECT id FROM access WHERE agent=? AND topic=? AND status='waiting' AND ts>?", p.agent, topic, P.clock() - TTL)
    id_ = old[0][0] if old else ulid()
    if not old:
        P.gate.rows("INSERT INTO access(id,ts,agent,topic,reason,status,once) VALUES(?,?,?,?,?,'waiting',?)", id_, P.clock(), p.agent, topic, reason, int(topic in ASK_EACH_TIME))
    P.gate.audit(p.agent, "access_request", [])
    return {"status": "waiting", "topic": topic, "message": f"Only the owner can approve this: they type their 6-digit code at http://127.0.0.1:7710/approve/{id_} (24 hours at most). Give them this link and continue without it. Never ask for the code yourself."}


def decide(P: Palace, step: str | None, id_: str, approve: bool) -> dict[str, Any]:
    P.gate.require_stepup(step)
    if not P.gate.rows("SELECT 1 FROM access WHERE id=? AND status='waiting'", id_):
        raise not_found()
    P.gate.rows("UPDATE access SET status=?, until=? WHERE id=?", "approved" if approve else "refused", P.clock() + TTL if approve else 0, id_)
    P.gate.audit("owner", "access_approve" if approve else "access_refuse", [])
    return {"decided": id_}


def stop(P: Palace, step: str | None, id_: str) -> dict[str, Any]:
    P.gate.require_stepup(step)
    P.gate.rows("UPDATE access SET status='stopped', until=0 WHERE id=?", id_)
    P.gate.audit("owner", "access_stop", [])
    return {"stopped": id_}


def waiting(P: Palace, id_: str) -> dict[str, Any] | None:
    r = P.gate.rows("SELECT id,agent,topic,reason,once FROM access WHERE id=? AND status='waiting' AND ts>?", id_, P.clock() - TTL)
    return dict(zip(("id", "agent", "topic", "reason", "once"), r[0], strict=True)) if r else None


def view(P: Palace) -> dict[str, Any]:
    now = P.clock()
    keys = ("id", "ts", "agent", "topic", "reason", "until", "once")
    q = f"SELECT {','.join(keys)} FROM access WHERE "
    with P.pools.full().conn() as c:
        def titles(ids: str) -> list[dict[str, str]]:
            return [{"id": i, "title": (c.execute("SELECT title FROM items WHERE id=?", (i,)).fetchone() or ["(forgotten)"])[0]} for i in ids.split(",") if i]
        return {"waiting": [dict(zip(keys, r, strict=True)) for r in P.gate.rows(q + "status='waiting' AND ts>? ORDER BY ts", now - TTL)],
                "open": [dict(zip(keys, r, strict=True)) for r in P.gate.rows(q + "status='approved' AND until>? ORDER BY until", now)],
                "shares": [{"ts": t, "agent": a, "topic": tp, "records": titles(ids)} for t, a, tp, ids in P.gate.rows("SELECT ts,agent,topic,ids FROM shares ORDER BY ts DESC LIMIT 100")]}
