"""Owner-only read views for the dashboard: overview, classes, latest beliefs, clients. No writes, no content in counters."""
from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from palace.keeper.budget import tokens
from palace.store import db

if TYPE_CHECKING:
    from palace.keeper.service import Palace

DAY = 86400
# One line per class. Only classes that exist in the store are shown (see `classes`).
MEANING = {
    "fact": "A stated fact about you, a project or a tool.", "belief": "A conclusion the Keeper holds, with evidence. Can be replaced.",
    "entity": "A person, project, org or tool card.", "playbook": "A reusable way of doing something.",
    "event": "Something that happened, with a date.", "experience": "A lesson from past work.",
    "observation": "A raw note recorded from a session.", "session_card": "A summary of one agent session.",
    "handoff": "A note from one session to the next.", "page": "A Map page for a room.",
}
LATEST_KINDS = ("belief", "fact", "entity", "playbook", "experience", "event", "handoff", "page", "session_card", "observation")


def _rows(P: Palace, sql: str, *a: Any) -> list[Any]:
    with P.pools.full().conn() as c:
        return c.execute(sql, a).fetchall()


def overview(P: Palace) -> dict[str, Any]:
    now = P.clock()
    h = P.health()
    new7 = _rows(P, "SELECT COUNT(*) n FROM items WHERE recorded>? AND status IN ('active','stale')", now - 7 * DAY)[0]["n"]
    by_status = {r["status"]: r["n"] for r in _rows(P, "SELECT status, COUNT(*) n FROM items GROUP BY status")}
    tok = sum(tokens(r["text"]) for r in _rows(P, "SELECT text FROM items WHERE status IN ('active','stale')"))
    waiting = _rows(P, "SELECT COUNT(*) n FROM items WHERE status IN ('proposed','draft')")[0]["n"]
    last_job = _rows(P, "SELECT MAX(ts) t FROM audit")[0]["t"]
    drill = P.home / "reports" / "drill.json"
    d = json.loads(drill.read_text()) if drill.exists() else None
    man = json.loads(P.vault.read_text("manifest.json") or "{}")
    return {"last_backup": man.get("when"), "records": h["records"], "active": by_status.get("active", 0), "archived": by_status.get("archived", 0), "superseded": by_status.get("superseded", 0),
            "tokens": tok, "new7": new7, "waiting": waiting, "last_activity": last_job, "drill": d, "backup_set": bool(d)}


def classes(P: Palace) -> list[dict[str, Any]]:
    out = []
    for r in _rows(P, "SELECT kind, COUNT(*) n, MAX(recorded) newest FROM items WHERE status IN ('active','stale') GROUP BY kind ORDER BY n DESC"):
        tk = sum(tokens(x["text"]) for x in _rows(P, "SELECT text FROM items WHERE kind=? AND status IN ('active','stale')", r["kind"]))
        out.append({"kind": r["kind"], "count": r["n"], "tokens": tk, "newest": r["newest"], "meaning": MEANING.get(r["kind"], "")})
    return out


def latest(P: Palace, kind: str = "", room: str = "", limit: int = 40) -> list[dict[str, Any]]:
    cond, a = ["status IN ('active','superseded')"], []
    if kind:
        cond.append("kind=?")
        a.append(kind)
    elif room:  # a room shows all it holds, but not the raw notes
        cond.append("kind<>'observation'")
    else:
        cond.append(f"kind IN ({','.join('?' * 6)})")
        a += list(LATEST_KINDS[:6])
    if room:
        cond.append("room=?")
        a.append(room)
    rows = _rows(P, f"SELECT id,kind,room,status,title,flags,author,recorded,text FROM items WHERE {' AND '.join(cond)} ORDER BY recorded DESC LIMIT ?", *a, limit)
    return [{**{k: r[k] for k in r.keys() if k != "text"}, "title": db.name_of(r)} for r in rows]


def clients(P: Palace) -> list[dict[str, Any]]:
    """Each passport with rooms and access, plus calls in 7 days from the id-only audit log."""
    since = P.clock() - 7 * DAY
    calls = {r["agent"]: r["n"] for r in _rows(P, "SELECT agent, COUNT(*) n FROM audit WHERE ts>? GROUP BY agent", since)}
    seen = {r["agent"]: r["t"] for r in _rows(P, "SELECT agent, MAX(ts) t FROM audit GROUP BY agent")}
    out = []
    for name in P.gate.agents():
        p = P.gate.passport(name)
        if p is None:
            continue
        out.append({"agent": name, "rooms": sorted(p.rooms), "read": p.read.level, "built_in": p.channel.kind == "socket", "backing": p.backing.value,
                    "calls7": calls.get(name, 0), "last_seen": seen.get(name)})
    return out
