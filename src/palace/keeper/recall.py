"""Recall (design §8.1) and the single reply gate load_for (INV-10)."""
from __future__ import annotations

import array
import json
import math
import re
import secrets
import sqlite3
from typing import Any

from palace.core import attention
from palace.core.errors import not_found
from palace.core.scope import Passport, Restrictions
from palace.store.pools import ReadPool

TYPE_BOOST = {"belief": 1.2, "playbook": 1.15, "fact": 1.1, "experience": 1.05}
NON_RECALL = ("session_card", "observation", "handoff", "bus_message", "bus_task", "you_model", "report", "sealed")
RRF_K = 60
MIN_COS = 0.35  # starting value; tune on the golden set once the real embedder is chosen (P0 S5)


def restr(row: sqlite3.Row) -> Restrictions:
    f = frozenset(filter(None, row["flags"].split(",")))
    r = frozenset(filter(None, row["rooms"].split(",")))
    return Restrictions(flags=f, rooms=r)


def wrap(row: sqlite3.Row, nonce: str) -> str:
    """Stored text is data, wrapped per reply with a fresh nonce and provenance (L9)."""
    a = f'id="{row["id"]}" kind="{row["kind"]}" author="{row["author"]}" scope="{row["flags"] or "open"}"'
    return f'<memory-data nonce="{nonce}" {a}>{row["text"]}</memory-data nonce="{nonce}">'


def band_of(c: sqlite3.Connection, id_: str, now: float) -> tuple[float, str]:
    a = c.execute("SELECT h,t_ref,pinned FROM attn WHERE id=?", (id_,)).fetchone()
    v = attention.value(a["h"], a["t_ref"], now, bool(a["pinned"])) if a else 1.0
    return v, attention.band(v)


def load_for(p: Passport, pool: ReadPool, ids: list[str], now: float, nonce: str | None = None,
             include_hidden_status: bool = False) -> list[dict[str, Any]]:
    """Every visitor reply is built here. Invisible and missing are indistinguishable (they are dropped;
    callers needing an error raise not_found for any id not returned)."""
    nonce = nonce or secrets.token_hex(8)
    out = []
    with pool.conn() as c:
        for i in ids:
            row = c.execute("SELECT * FROM items WHERE id=?", (i,)).fetchone()
            if row is None or not p.can_read(restr(row)):
                continue
            if row["status"] in ("superseded", "held") and not include_hidden_status:
                continue
            a, b = band_of(c, i, now)
            out.append({"id": row["id"], "kind": row["kind"], "room": row["room"], "status": row["status"],
                        "author": row["author"], "recorded": row["recorded"], "attention": round(a, 3),
                        "band": b, "text": wrap(row, nonce), "title": row["title"]})
    return out


def require_all(found: list[dict[str, Any]], ids: list[str]) -> None:
    if len(found) != len(set(ids)):
        raise not_found()


def _terms(q: str) -> list[str]:
    return [t for t in re.findall(r"\w+", q.lower()) if t]


def _vec_pack(v: list[float]) -> bytes:
    m = max((abs(x) for x in v), default=1.0) or 1.0
    return array.array("b", [max(-127, min(127, round(x / m * 127))) for x in v]).tobytes()


def vec_pack(v: list[float]) -> bytes:
    return _vec_pack(v)


def _cos(a: bytes, b: bytes) -> float:
    x, y = array.array("b", a), array.array("b", b)
    d = sum(i * j for i, j in zip(x, y, strict=True))
    n = math.sqrt(sum(i * i for i in x)) * math.sqrt(sum(j * j for j in y))
    return d / n if n else 0.0


def candidates(pool: ReadPool, p: Passport, query: str, qvec: list[float] | None, types: list[str] | None,
               room: str | None, now: float, limit: int = 60, since: float | None = None, until: float | None = None,
               graph: bool = True, rerank: bool = True) -> list[str]:
    ts = _terms(query)
    if not ts:
        return []
    lists: list[list[str]] = []
    where, args = ["i.status IN ('active','stale')"], []
    if types:
        where.append(f"i.kind IN ({','.join('?' * len(types))})")
        args += types
    else:
        where.append(f"i.kind NOT IN ({','.join('?' * len(NON_RECALL))})")
        args += list(NON_RECALL)
    if room:
        where.append("i.room=?")
        args.append(room)
    if since is not None:
        where.append("i.recorded>=?")
        args.append(since)
    if until is not None:
        where.append("i.recorded<=?")
        args.append(until)
    w = " AND ".join(where)
    with pool.conn() as c:
        m = " OR ".join(f'"{t}"' for t in ts)
        lists.append([r[0] for r in c.execute(
            f"SELECT i.id FROM fts JOIN items i ON i.rowid=fts.rowid WHERE fts MATCH ? AND {w} "
            f"ORDER BY bm25(fts) LIMIT ?", [m, *args, limit])])
        tri = [f'"{t}"' for t in ts if len(t) >= 3]
        if tri:
            lists.append([r[0] for r in c.execute(
                f"SELECT i.id FROM tri JOIN items i ON i.rowid=tri.rowid WHERE tri MATCH ? AND {w} "
                f"ORDER BY bm25(tri) LIMIT ?", [" OR ".join(tri), *args, limit])])
        if qvec is not None:
            qb = _vec_pack(qvec)
            rows = c.execute(f"SELECT v.id, v.v FROM vecs v JOIN items i ON i.id=v.id WHERE {w}", args).fetchall()
            sims = sorted(((_cos(qb, r[1]), r[0]) for r in rows), reverse=True)
            lists.append([i for cs, i in sims[:limit] if cs >= MIN_COS])  # no floor = every record is "similar" to every query
        if graph:  # entity graph: items linked to an entity the query names (open pool => open graph only, by construction)
            ents = ts + [f"{a} {b}" for a, b in zip(ts, ts[1:], strict=False)]
            gl = [r[0] for r in c.execute(f"SELECT DISTINCT e.item_id FROM ents e JOIN items i ON i.id=e.item_id WHERE e.ent IN ({','.join('?' * len(ents))}) AND {w} LIMIT ?", [*ents, *args, limit])]
            if gl:
                lists.append(gl)
        score: dict[str, float] = {}
        for lst in lists:
            for rank, id_ in enumerate(lst):
                score[id_] = score.get(id_, 0.0) + 1.0 / (RRF_K + rank + 1)
        for id_ in list(score):
            row = c.execute("SELECT kind FROM items WHERE id=?", (id_,)).fetchone()
            av, _ = band_of(c, id_, now)
            score[id_] *= TYPE_BOOST.get(row[0], 1.0) * attention.multiplier(av)
            if rerank:  # local rules rerank: share of query terms the record actually contains
                txt = (c.execute("SELECT text FROM items WHERE id=?", (id_,)).fetchone()[0] or "").lower()
                score[id_] *= 1.0 + 0.25 * (sum(t in txt for t in ts) / len(ts))
    return sorted(score, key=lambda k: -score[k])


def sign_cursor(secret: bytes, agent: str, payload: dict[str, Any]) -> str:
    import base64
    import hashlib
    import hmac
    body = base64.urlsafe_b64encode(json.dumps({**payload, "a": agent}).encode()).decode()
    return body + "." + hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()[:24]


def read_cursor(secret: bytes, agent: str, cur: str) -> dict[str, Any]:
    import base64
    import hashlib
    import hmac

    from palace.core.errors import invalid
    try:
        body, sig = cur.rsplit(".", 1)
        ok = hmac.compare_digest(sig, hmac.new(secret, body.encode(), hashlib.sha256).hexdigest()[:24])
        d = json.loads(base64.urlsafe_b64decode(body))
    except Exception:
        raise invalid("Bad cursor.") from None
    if not ok or d.get("a") != agent:  # cursors are bound to the passport
        raise invalid("Bad cursor.")
    return d
