"""SQLite indexes (disposable, rebuilt from the vault). One apply function serves full.db, recovery and rebuild."""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from palace.core import attention
from palace.core.errors import StartupError
from palace.core.scope import FLAGS
from palace.store.vault import Vault

SCHEMA_VERSION = 2  # 2: long texts are indexed in parts; a reply can show the part that matched
PART = 1200
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS items(
  rowid INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, room TEXT NOT NULL DEFAULT '',
  flags TEXT NOT NULL DEFAULT '', rooms TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'active',
  author TEXT NOT NULL DEFAULT '', recorded REAL NOT NULL, valid REAL, title TEXT NOT NULL DEFAULT '',
  text TEXT NOT NULL DEFAULT '', source_id TEXT, seq INTEGER NOT NULL, version INTEGER NOT NULL DEFAULT 1,
  scope_version INTEGER NOT NULL DEFAULT 1, frozen INTEGER NOT NULL DEFAULT 0, sources TEXT NOT NULL DEFAULT '[]',
  meta TEXT NOT NULL DEFAULT '{}', session TEXT);
CREATE INDEX IF NOT EXISTS items_kind ON items(kind, room, status);
CREATE INDEX IF NOT EXISTS items_session ON items(session);
CREATE TABLE IF NOT EXISTS parts(rowid INTEGER PRIMARY KEY, item_id TEXT NOT NULL, n INTEGER NOT NULL, text TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS parts_item ON parts(item_id);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(title, text, tokenize='unicode61 remove_diacritics 2');
CREATE VIRTUAL TABLE IF NOT EXISTS tri USING fts5(title, text, tokenize='trigram');
CREATE TABLE IF NOT EXISTS vecs(id TEXT, n INTEGER, model TEXT, dim INTEGER, v BLOB, PRIMARY KEY(id, n));
CREATE TABLE IF NOT EXISTS attn(id TEXT PRIMARY KEY, h REAL NOT NULL, t_ref REAL NOT NULL, pinned INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS ents(item_id TEXT, ent TEXT);
CREATE INDEX IF NOT EXISTS ents_ent ON ents(ent);
CREATE INDEX IF NOT EXISTS ents_item ON ents(item_id);
CREATE TABLE IF NOT EXISTS outcomes(ulid TEXT PRIMARY KEY, target TEXT, result TEXT, session TEXT, recorded REAL);
CREATE TABLE IF NOT EXISTS idem(passport TEXT, k TEXT, ack TEXT, PRIMARY KEY(passport,k));
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, kind TEXT, item_id TEXT, status TEXT DEFAULT 'queued',
  attempts INTEGER DEFAULT 0, lease REAL DEFAULT 0, reason TEXT DEFAULT '', created REAL, UNIQUE(kind, item_id));
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, ts REAL, agent TEXT, op TEXT, ids TEXT);
CREATE TABLE IF NOT EXISTS caps(agent TEXT, day TEXT, kind TEXT, n INTEGER, PRIMARY KEY(agent,day,kind));
"""


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    uri = f"file:{path}?mode={'ro' if readonly else 'rwc'}"
    c = sqlite3.connect(uri, uri=True, check_same_thread=False, isolation_level=None)
    c.row_factory = sqlite3.Row
    if not readonly:
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")  # indexes are disposable; the fsynced event log is the commit point
        c.execute("PRAGMA secure_delete=ON")  # forgotten text must not linger in free pages
    return c


def open_db(path: Path) -> sqlite3.Connection:
    c = connect(path)
    c.executescript(SCHEMA)
    row = c.execute("SELECT v FROM meta WHERE k='schema'").fetchone()
    if row is None:
        c.execute("INSERT INTO meta VALUES('schema',?)", (str(SCHEMA_VERSION),))
        c.execute("INSERT INTO meta VALUES('applied_seq','0')")
    elif int(row[0]) != SCHEMA_VERSION:
        c.close()
        raise StartupError("index schema mismatch: rebuild")
    return c


OPS_TABLES = ("jobs", "idem")  # working state that the event log does not hold


def stale_schema(index_dir: Path) -> bool:
    f = index_dir / "full.db"
    if not f.exists():
        return False
    c = connect(f, readonly=True)
    try:
        return c.execute("SELECT v FROM meta WHERE k='schema'").fetchone()[0] != str(SCHEMA_VERSION)
    except (sqlite3.Error, TypeError):
        return False  # empty or unreadable: open_db decides
    finally:
        c.close()


def carry(path: Path) -> dict[str, list[dict[str, Any]]]:
    """Working state to keep across a rebuild. Without it, every note would go through the model again."""
    c = connect(path, readonly=True)
    try:
        return {t: [dict(r) for r in c.execute(f"SELECT * FROM {t}")] for t in OPS_TABLES}
    finally:
        c.close()


def restore_ops(c: sqlite3.Connection, state: dict[str, list[dict[str, Any]]]) -> None:
    for j in state.get("jobs", []):
        c.execute("UPDATE jobs SET status=?, attempts=?, reason=? WHERE kind=? AND item_id=?", (j["status"], j["attempts"], j["reason"], j["kind"], j["item_id"]))
    for r in state.get("idem", []):
        c.execute("INSERT OR IGNORE INTO idem VALUES(?,?,?)", (r["passport"], r["k"], r["ack"]))


def get_meta(c: sqlite3.Connection, k: str) -> str:
    return c.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()[0]


def set_meta(c: sqlite3.Connection, k: str, v: Any) -> None:
    c.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", (k, str(v)))


@contextmanager
def txn(c: sqlite3.Connection):
    c.execute("BEGIN IMMEDIATE")
    try:
        yield c
    except BaseException:
        c.execute("ROLLBACK")
        raise
    else:
        c.execute("COMMIT")


_FRONT = re.compile(r"\A---\n.*?\n---(?:\n|\Z)", re.S)


def body_of(text: str) -> str:
    """The text without its properties block. A text that is only properties stays as it is."""
    b = _FRONT.sub("", text, count=1)
    return b if b.strip() else text


def name_of(row: Any) -> str:
    """The title for a person. A hand-off is stored as JSON: its goal is its title."""
    if row["kind"] == "handoff" and row["text"].startswith("{"):
        return str(json.loads(row["text"]).get("goal") or row["title"])
    return row["title"]


def title_of(text: str, source_id: str | None = None) -> str:
    """A note is called what its file is called; anything else by its first line."""
    m = re.search(r"([^/]+)\.md(?:#\d+)?$", source_id or "")
    if m:
        return m.group(1)[:80]
    return next((ln.strip() for ln in body_of(text).splitlines() if ln.strip()), "")[:80]


def split(text: str, limit: int = PART) -> list[str]:
    """Parts of about `limit` characters, cut at headings and paragraphs where possible."""
    text = body_of(text)
    if len(text) <= limit:
        return [text]
    out, cur = [], ""
    for para in re.split(r"\n(?=#{1,4} )|\n\n", text):
        while len(para) > limit:  # one long paragraph: cut at the last space
            if cur:
                out.append(cur)
                cur = ""
            at = para.rfind(" ", limit // 2, limit)
            at = at if at > 0 else limit
            out.append(para[:at])
            para = para[at:].lstrip()
        if cur and len(cur) + len(para) + 2 > limit:
            out.append(cur)
            cur = ""
        cur = f"{cur}\n\n{para}" if cur else para
    return [p for p in [*out, cur] if p.strip()] or [text[:limit]]


def is_open_flags(flags: str) -> bool:
    return not (set(filter(None, flags.split(","))) & FLAGS)


def _csv(x: Any) -> str:
    return ",".join(sorted(x))


def upsert_item(c: sqlite3.Connection, r: dict[str, Any]) -> None:
    old = c.execute("SELECT rowid FROM items WHERE id=?", (r["id"],)).fetchone()
    if old:
        delete_item(c, r["id"], keep_vec=True)
    c.execute(
        "INSERT INTO items(id,kind,room,flags,rooms,status,author,recorded,valid,title,text,source_id,seq,version,"
        "scope_version,frozen,sources,meta,session) VALUES(:id,:kind,:room,:flags,:rooms,:status,:author,:recorded,"
        ":valid,:title,:text,:source_id,:seq,:version,:scope_version,:frozen,:sources,:meta,:session)", r)
    for n, part in enumerate(split(r["text"])):
        rid = c.execute("INSERT INTO parts(item_id,n,text) VALUES(?,?,?)", (r["id"], n, part)).lastrowid
        c.execute("INSERT INTO fts(rowid,title,text) VALUES(?,?,?)", (rid, r["title"], part))
        c.execute("INSERT INTO tri(rowid,title,text) VALUES(?,?,?)", (rid, r["title"], part))
    c.execute("DELETE FROM ents WHERE item_id=?", (r["id"],))
    for e in json.loads(r["meta"]).get("entities", []):
        c.execute("INSERT INTO ents VALUES(?,?)", (r["id"], str(e).lower()))


def delete_item(c: sqlite3.Connection, id_: str, keep_vec: bool = False) -> None:
    for row in c.execute("SELECT rowid FROM parts WHERE item_id=?", (id_,)).fetchall():
        c.execute("DELETE FROM fts WHERE rowid=?", (row[0],))
        c.execute("DELETE FROM tri WHERE rowid=?", (row[0],))
    c.execute("DELETE FROM parts WHERE item_id=?", (id_,))
    c.execute("DELETE FROM items WHERE id=?", (id_,))
    c.execute("DELETE FROM ents WHERE item_id=?", (id_,)) if not keep_vec else None
    if not keep_vec:
        c.execute("DELETE FROM vecs WHERE id=?", (id_,))
        c.execute("DELETE FROM attn WHERE id=?", (id_,))
        c.execute("DELETE FROM jobs WHERE item_id=?", (id_,))


def _new_item(ev: dict[str, Any], id_: str, text: str, kind: str, extra: dict[str, Any]) -> dict[str, Any]:
    sc = ev["scope"]
    title = title_of(text, ev.get("source_id"))
    if kind == "session_card" and (g := re.search(r"^Goal: (.+)$", text, re.M)):  # a session is called what it was for
        title = g.group(1)[:80]
    return dict(id=id_, kind=kind, room=ev.get("room", ""), flags=_csv(sc["flags"]), rooms=_csv(sc["rooms"]),
                status=extra.get("status", "active"), author=ev.get("author", ""), recorded=ev["recorded"],
                valid=ev.get("seed_ts") or ev.get("valid"), title=title, text=text, source_id=ev.get("source_id"),
                seq=ev["seq"], version=1, scope_version=1, frozen=0, sources=json.dumps(ev.get("sources", [])),
                meta=json.dumps(extra.get("meta", {})), session=ev.get("session"))


def apply_event(c: sqlite3.Connection, vault: Vault, ev: dict[str, Any]) -> set[str]:
    """Apply one event to an index. Idempotent. Returns ids of items touched."""
    t, touched = ev["type"], set()
    tgt = ev.get("target")
    if t in ("retain", "record_written"):
        id_ = ev["ulid"]
        if vault.is_forgotten(id_, ev.get("source_id")):
            return set()
        if t == "retain":
            text, extra, kind = vault.read_text(vault.body_path(id_)), {"meta": ev.get("meta") or {}}, ev.get("rtype", "event")
        else:
            raw = vault.read_text(vault.record_path(ev["rtype"], id_))
            extra, text, kind = {}, None, ev["rtype"]
            if raw is not None:
                m, text = Vault.load_record(raw)
                extra = {"meta": m.get("meta", {}), "status": m.get("status", "active")}
        if text is None:
            raise StartupError(f"missing file for event seq={ev['seq']}")  # not in the ledger -> stop
        if kind == "sealed":
            text = ""  # R2-04: the index holds id and date only; the daemon never sees sealed content
        upsert_item(c, _new_item(ev, id_, text, kind, extra))
        c.execute("INSERT OR IGNORE INTO attn VALUES(?,?,?,0)",
                  (id_, attention.h0(kind), ev.get("seed_ts") or ev["recorded"]))
        if (kind == "event" or t == "retain") and kind != "sealed":
            c.execute("INSERT OR IGNORE INTO jobs(kind,item_id,created) VALUES('clerk',?,?)", (id_, ev["recorded"]))
        touched.add(id_)
    elif t == "status_changed":
        meta = ev.get("meta") or {}
        row = c.execute("SELECT meta FROM items WHERE id=?", (tgt,)).fetchone()
        if row:
            m = json.loads(row[0])
            m.update(meta)
            c.execute("UPDATE items SET status=?, meta=?, version=version+1 WHERE id=?", (ev["status"], json.dumps(m), tgt))
            touched.add(tgt)
    elif t in ("declassified", "scope_added"):
        row = c.execute("SELECT flags, rooms FROM items WHERE id=?", (tgt,)).fetchone()
        if row:
            if t == "declassified":
                nf, nr, frozen = ev["new_scope"]["flags"], ev["new_scope"]["rooms"], 1
            else:  # automatic changes only ever add restrictions (INV-5)
                nf = set(filter(None, row[0].split(","))) | set(ev["add"]["flags"])
                nr = set(filter(None, row[1].split(","))) | set(ev["add"]["rooms"])
                frozen = 0
            c.execute("UPDATE items SET flags=?, rooms=?, scope_version=scope_version+1, version=version+1,"
                      " frozen=MAX(frozen,?) WHERE id=?", (_csv(nf), _csv(nr), frozen, tgt))
            touched.add(tgt)
    elif t == "moved":  # another room; the restrictions stay as they are
        if c.execute("UPDATE items SET room=?, version=version+1 WHERE id=?", (ev["room"], tgt)).rowcount:
            touched.add(tgt)
    elif t == "outcome":
        for i in ev["targets"]:
            c.execute("INSERT OR IGNORE INTO outcomes VALUES(?,?,?,?,?)",
                      (f"{ev['ulid']}:{i}", i, ev["result"], ev.get("session"), ev["recorded"]))
    elif t == "forgotten":
        for i in ev["targets"]:
            delete_item(c, i)
            touched.add(i)
    # observed_batch, handoff_*, unknown minor types: nothing to index (kept in the log, skipped)
    return touched


def copy_item(src: sqlite3.Connection, dst: sqlite3.Connection, id_: str) -> None:
    """Projector: make `dst` hold exactly what `src` holds for this id, but only if it is open tier."""
    row = src.execute("SELECT * FROM items WHERE id=?", (id_,)).fetchone()
    if row is None or not is_open_flags(row["flags"]):
        delete_item(dst, id_)
        return
    r = {k: row[k] for k in row.keys() if k != "rowid"}
    upsert_item(dst, r)
    dst.execute("DELETE FROM ents WHERE item_id=?", (id_,))
    for x in src.execute("SELECT * FROM ents WHERE item_id=?", (id_,)).fetchall():
        dst.execute("INSERT INTO ents VALUES(?,?)", tuple(x))
    for tbl in ("vecs", "attn"):
        dst.execute(f"DELETE FROM {tbl} WHERE id=?", (id_,))
        for x in src.execute(f"SELECT * FROM {tbl} WHERE id=?", (id_,)).fetchall():
            dst.execute(f"INSERT INTO {tbl} VALUES({','.join('?' * len(x))})", tuple(x))
