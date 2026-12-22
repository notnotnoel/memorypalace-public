"""Recall (design §8.1) and the single reply gate load_for (INV-10)."""
from __future__ import annotations

import array
import json
import math
import re
import secrets
import sqlite3
import time
from collections.abc import Callable
from typing import Any

from palace.core import attention
from palace.core.errors import not_found
from palace.core.scope import Passport, Restrictions
from palace.store.db import body_of as body_of
from palace.store.pools import ReadPool

TYPE_BOOST = {"belief": 1.2, "playbook": 1.15, "fact": 1.1, "experience": 1.05, "session_card": 0.9, "page": 0.9}
NON_RECALL = ("observation", "handoff", "bus_message", "bus_task", "you_model", "report", "sealed")
EXTERNAL = 0.7  # text from web pages and emails ranks below what you, a tool or an agent said
PARAMS = {"rrf_k": 20.0, "terms": 1.0, "copy": 0.8}  # rank rules, set on 277 questions from the stored notes and sessions; the nightly test may change one (keeper/nightly.py)
SHELF_NEVER = ("blank", "repeat", "test")  # shelf reasons that a search never falls back to
STOP = frozenset("a about all an and any are as at be been but by can did do does for from had has have how i if in into is it its latest me my no not of on or our "
                 "so that the their them then there these they this to up us was we were what when where which who why will with would you your".split())
MIN_COS = 0.35  # starting value; tune on the golden set once the real embedder is chosen (P0 S5)


HIDDEN = ("superseded", "held", "shelved", "disputed")


def restr(row: sqlite3.Row) -> Restrictions:
    f = frozenset(filter(None, row["flags"].split(",")))
    r = frozenset(filter(None, row["rooms"].split(",")))
    return Restrictions(flags=f, rooms=r)


OWNER_AUTHORS = ("obsidian-sync", "owner", "capture")


def wrap(row: sqlite3.Row, nonce: str, text: str | None = None) -> str:
    """Stored text is data, wrapped per reply with a fresh nonce and provenance (L9)."""
    a = f'id="{row["id"]}" kind="{row["kind"]}" author="{row["author"]}" scope="{row["flags"] or "open"}"'
    a += f' date="{time.strftime("%Y-%m-%d", time.gmtime(row["valid"] or row["recorded"]))}" basis="{basis_of(row)}"'
    return f'<memory-data nonce="{nonce}" {a}>{row["text"] if text is None else text}</memory-data nonce="{nonce}">'


def basis_of(row: sqlite3.Row) -> str:
    """Who stands behind this text: you wrote it, an agent reports that you said it, a tool proved it, an agent concluded it, or it came from outside."""
    b = json.loads(row["meta"]).get("basis")
    if b:
        return b
    return "owner" if row["author"] in OWNER_AUTHORS else "agent"


def band_of(c: sqlite3.Connection, id_: str, now: float) -> tuple[float, str]:
    a = c.execute("SELECT h,t_ref,pinned FROM attn WHERE id=?", (id_,)).fetchone()
    v = attention.value(a["h"], a["t_ref"], now, bool(a["pinned"])) if a else 1.0
    return v, attention.band(v)


def load_for(p: Passport, pool: ReadPool, ids: list[str], now: float, nonce: str | None = None,
             include_hidden_status: bool = False, hits: dict[str, int] | None = None, limit: int | None = None,
             query: str = "", grant: Callable[[sqlite3.Connection, sqlite3.Row], bool] | None = None) -> list[dict[str, Any]]:
    """Every visitor reply is built here. Invisible and missing are indistinguishable (they are dropped;
    callers needing an error raise not_found for any id not returned).
    With `limit`, a long text is given as the part that matched (`hits`: id -> part number), marked partial.
    `grant` is the owner's approval for private records (keeper/access.py); without one, only the passport counts."""
    nonce = nonce or secrets.token_hex(8)
    out = []
    with pool.conn() as c:
        for i in ids:
            row = c.execute("SELECT * FROM items WHERE id=?", (i,)).fetchone()
            if row is None or not (p.can_read(restr(row)) or (grant and grant(c, row))):
                continue
            if row["status"] in HIDDEN and not include_hidden_status:
                continue
            text, partial = row["text"], False
            if limit is not None:
                part = c.execute("SELECT text FROM parts WHERE item_id=? AND n=?", (i, (hits or {}).get(i, 0))).fetchone()
                short = part[0] if part else text
                text = excerpt(short, content_terms(query), limit)
                partial = len(text) < len(body_of(row["text"]))
            a, b = band_of(c, i, now)
            out.append({"id": row["id"], "kind": row["kind"], "room": row["room"], "status": row["status"],
                        "author": row["author"], "recorded": row["recorded"], "attention": round(a, 3),
                        "band": b, "text": wrap(row, nonce, text), "title": row["title"], "partial": partial,
                        **({"match": round(coverage(query, f"{row['title']} {row['text']}"), 2)} if query else {})})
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
               graph: bool = True, rerank: bool = True, hits: dict[str, int] | None = None, as_of: float | None = None,
               shelf: bool = False, private: bool = False) -> list[str]:
    ts = _terms(query)
    if not ts:
        return []
    lists: list[list[str]] = []
    best = hits if hits is not None else {}

    def first(rows: list[Any]) -> list[str]:
        """Rows of (id, part) in rank order -> ids once each, remembering the best part."""
        for r in rows:
            best.setdefault(r[0], r[1])
        return list(dict.fromkeys(r[0] for r in rows))[:limit]

    where, args = ["i.status IN ('active','stale')"], []
    if shelf:
        where = [f"i.status='shelved' AND COALESCE(json_extract(i.meta,'$.shelf'),'') NOT IN ({','.join('?' * len(SHELF_NEVER))})"]
        args += list(SHELF_NEVER)
    elif as_of is not None:  # what was true then: later facts out, facts replaced after that date back in
        where = ["COALESCE(i.valid,i.recorded)<=? AND (i.status IN ('active','stale') OR (i.status='superseded' AND json_extract(i.meta,'$.valid_to')>?))"]
        args += [as_of, as_of]
    if private:
        where.append("i.flags<>''")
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
        where.append("COALESCE(i.valid,i.recorded)>=?")
        args.append(since)
    if until is not None:
        where.append("COALESCE(i.valid,i.recorded)<=?")
        args.append(until)
    w = " AND ".join(where)
    with pool.conn() as c:
        m = " OR ".join(f'"{t}"' for t in ts)
        lists.append(first(c.execute(
            f"SELECT p.item_id, p.n FROM fts JOIN parts p ON p.rowid=fts.rowid JOIN items i ON i.id=p.item_id WHERE fts MATCH ? AND {w} "
            f"ORDER BY bm25(fts) LIMIT ?", [m, *args, limit * 4]).fetchall()))
        tri = [f'"{t}"' for t in ts if len(t) >= 3]
        if tri:
            lists.append(first(c.execute(
                f"SELECT p.item_id, p.n FROM tri JOIN parts p ON p.rowid=tri.rowid JOIN items i ON i.id=p.item_id WHERE tri MATCH ? AND {w} "
                f"ORDER BY bm25(tri) LIMIT ?", [" OR ".join(tri), *args, limit * 4]).fetchall()))
        if qvec is not None:
            qb = _vec_pack(qvec)
            rows = c.execute(f"SELECT v.id, v.n, v.v FROM vecs v JOIN items i ON i.id=v.id WHERE {w}", args).fetchall()
            sims = sorted(((_cos(qb, r[2]), r[0], r[1]) for r in rows), reverse=True)
            lists.append(first([(i, n) for cs, i, n in sims[:limit * 4] if cs >= MIN_COS]))  # no floor = every record is "similar" to every query
        if graph:  # entity graph: items linked to an entity the query names (open pool => open graph only, by construction)
            ents = ts + [f"{a} {b}" for a, b in zip(ts, ts[1:], strict=False)]
            gl = [r[0] for r in c.execute(f"SELECT DISTINCT e.item_id FROM ents e JOIN items i ON i.id=e.item_id WHERE e.ent IN ({','.join('?' * len(ents))}) AND {w} LIMIT ?", [*ents, *args, limit])]
            if gl:
                lists.append(gl)
        score: dict[str, float] = {}
        for lst in lists:
            for rank, id_ in enumerate(lst):
                score[id_] = score.get(id_, 0.0) + 1.0 / (PARAMS["rrf_k"] + rank + 1)
        for id_ in list(score):
            row = c.execute("SELECT kind, text, meta, title FROM items WHERE id=?", (id_,)).fetchone()
            av, _ = band_of(c, id_, now)
            score[id_] *= TYPE_BOOST.get(row[0], 1.0) * attention.multiplier(av, row[0]) * (EXTERNAL if json.loads(row[2]).get("basis") == "external" else 1.0)
            if rerank:  # local rules rerank: share of query terms the record actually contains
                score[id_] *= 1.0 + PARAMS["terms"] * coverage(query, f"{row[3]} {row[1]}")
    return sorted(score, key=lambda k: -score[k])


def words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


def content_terms(q: str) -> list[str]:
    return [t for t in dict.fromkeys(_terms(q)) if t not in STOP and len(t) > 1]


def coverage(query: str, text: str) -> float:
    """Share of the words that matter in the question which the text contains."""
    ts, low = content_terms(query), text.lower()
    return sum(t in low for t in ts) / len(ts) if ts else 0.0


def newest_versions(pool: ReadPool, ids: list[str], depth: int = 60) -> tuple[list[str], dict[str, list[str]]]:
    """Near-copies are versions of one record: the newest takes the best place, and links to the older ones."""
    kept: list[tuple[str, set[str], float]] = []
    older: dict[str, list[str]] = {}
    with pool.conn() as c:
        for i in ids[:depth]:
            r = c.execute("SELECT kind, text, COALESCE(valid,recorded) t FROM items WHERE id=?", (i,)).fetchone()
            if r is None:
                continue
            w = words(r["text"]) if r["kind"] in ("fact", "event", "experience") else set()
            for k, (j, x, t) in enumerate(kept):
                if w and x and len(w & x) / len(w | x) >= PARAMS["copy"]:
                    new, old = (i, j) if r["t"] > t else (j, i)
                    older[new] = [*older.pop(old, []), *older.get(new, []), old]
                    if new == i:
                        kept[k] = (i, w, r["t"])
                    break
            else:
                kept.append((i, w, r["t"]))
    return [k[0] for k in kept] + ids[depth:], older


def excerpt(text: str, terms: list[str], limit: int) -> str:
    """At most `limit` characters, from the lines that hold the most of the question's words."""
    if len(text) <= limit:
        return text
    terms = [t for t in terms if t in text.lower()] or [""]  # nothing to look for: begin at the beginning
    low, starts = text.lower(), [0, *(m.end() for m in re.finditer(r"\n+|(?<=[.;]) ", text))]
    best = max(starts, key=lambda s: (sum(t in low[s:s + limit] for t in terms), s if terms != [""] else -s))  # the latest start that still has them all: what follows a match explains it
    cut = text[best:best + limit]
    end = cut.rfind(" ")
    return ("… " if best else "") + (cut[:end] if end > limit // 2 and best + limit < len(text) else cut) + ("" if best + limit >= len(text) else " …")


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
