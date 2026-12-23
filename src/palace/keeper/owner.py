"""Owner-only actions (INV-11: never reachable over MCP/A2A): forget, declassify, export, verify, rebuild."""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from palace.core import attention
from palace.core.errors import PalaceError, forbidden, invalid, not_found
from palace.core.ids import sha256
from palace.core.scope import Clearance, Restrictions, named_scope
from palace.keeper import attn, router, sessions
from palace.store import db
from palace.store.vault import Vault
from palace.store.writer import Op, Writer

if TYPE_CHECKING:
    from palace.keeper.service import Palace

UNERASABLE = ["the original Obsidian note", "your other backups", "plaintext exports you made",
              "off-site backups (they age out within 35 days)"]
PENDING_SECS = 600


def _rows(P: Palace, ids: list[str]):
    with P.pools.full().conn() as c:
        return [c.execute("SELECT * FROM items WHERE id=?", (i,)).fetchone() for i in ids]


# ------------------------------------------------------------------ forget
def _pending(P: Palace) -> list[dict[str, Any]]:
    t = P.vault.read_text(P.pending_file)
    return json.loads(t) if t else []


def _save_pending(P: Palace, d: list[dict[str, Any]]) -> None:
    P.vault.write_atomic(P.pending_file, json.dumps(d).encode())


def forget_request(P: Palace, step: str | None, ids: list[str]) -> dict[str, Any]:
    P.gate.require_stepup(step)
    rows = _rows(P, ids)
    if not ids or any(r is None for r in rows):
        raise not_found()
    due = P.clock() + float(P.config().get("forget_delay_seconds", PENDING_SECS))
    d = _pending(P) + [{"ids": ids, "due": due, "titles": [r["title"] for r in rows]}]
    _save_pending(P, d)
    return {"pending_until": due, "titles": [r["title"] for r in rows], "cannot_erase": UNERASABLE}


def forget_pending(P: Palace) -> list[dict[str, Any]]:
    return _pending(P)


def forget_undo(P: Palace, step: str | None, id_: str) -> bool:
    P.gate.require_stepup(step)
    d = _pending(P)
    keep = [e for e in d if id_ not in e["ids"]]
    _save_pending(P, keep)
    return len(keep) != len(d)


def run_due_forgets(P: Palace) -> int:
    d, now, n = _pending(P), P.clock(), 0
    keep = []
    for e in d:
        if e["due"] <= now:
            forget_now(P, e["ids"])
            n += 1
        else:
            keep.append(e)
    if n:
        _save_pending(P, keep)
    return n


def _scrub_attention_logs(P: Palace, ids: set[str]) -> None:
    for f in (P.vault.root / "attention").glob("*.jsonl"):
        lines = [ln for ln in f.read_text().splitlines() if ln and json.loads(ln)["id"] not in ids]
        P.vault.write_atomic(f"attention/{f.name}", ("\n".join(lines) + ("\n" if lines else "")).encode())
    for f in (P.vault.root / "attention").glob("snapshot-*.json"):
        d = {k: v for k, v in json.loads(f.read_text()).items() if k not in ids}
        P.vault.write_atomic(f"attention/{f.name}", json.dumps(d).encode())


def forget_now(P: Palace, ids: list[str]) -> list[str]:
    """Ledger -> event -> index rows -> files, in the writer. Cascades to derived records."""
    P.attn.flush(wait=True)
    todo: list[str] = []
    traces: list[tuple[str, str | None, str]] = []

    def build(w: Writer):
        gone: set[str] = set()
        stack = list(ids)
        rederive: list[str] = []
        while stack:
            i = stack.pop()
            if i in gone:
                continue
            gone.add(i)
            me = w.full.execute("SELECT * FROM items WHERE id=?", (i,)).fetchone()
            if me is not None:  # older versions say the same thing: of the note, of the value, of the session's card
                stack += [r[0] for r in w.full.execute("SELECT id FROM items WHERE (source_id IS NOT NULL AND source_id=?) OR json_extract(meta,'$.replaced_by')=?", (me["source_id"], i))]
                if me["kind"] == "session_card" and me["session"]:
                    stack += [r[0] for r in w.full.execute("SELECT id FROM items WHERE session=? AND author='observer'", (me["session"],))]
            for r in w.full.execute("SELECT id, sources FROM items WHERE sources LIKE ?", (f"%{i}%",)):
                srcs = json.loads(r["sources"])
                if i in srcs:
                    if all(s in gone or s == i for s in srcs):
                        stack.append(r["id"])
                    else:
                        rederive.append(r["id"])
        rows = {i: w.full.execute("SELECT * FROM items WHERE id=?", (i,)).fetchone() for i in gone}
        date = time.strftime("%Y-%m-%d", time.gmtime(P.clock()))
        for i, r in rows.items():  # 1. ledger first (fsynced) so a crash can only finish the job
            w.vault.ledger_add(i, r["source_id"] if r else None, date)
            if r and r["source_id"]:
                w.vault.append_lines("imports/ledger.jsonl", [json.dumps({"source": r["source_id"], "suppressed": True})])
        ev = w.new_event("forgotten", targets=sorted(gone), author="owner", scope={"flags": [], "rooms": []})
        evs = [ev] + [w.new_event("status_changed", target=i, status="needs_rederive", author="palace",
                                  scope={"flags": [], "rooms": []}) for i in rederive if i not in gone]
        for i, r in rows.items():  # 2. files, caches, session spool
            w.vault.delete_files_for(i)
            if r:
                for part in db.split(r["text"]):
                    (Path(P.home / "cache" / "embeddings") / sha256(f"{r['title']}\n{part}"[:2000])).unlink(missing_ok=True)
                traces.append((i, r["source_id"], f"{r['title']} {r['text']}"))
                if r["session"] and r["kind"] == "session_card":
                    sessions.forget_session(P, r["session"])
        todo.extend(gone)
        return evs, {}, {"forgotten": sorted(gone)}

    ack = P.writer.submit(Op(build)).result(timeout=60)
    _scrub_attention_logs(P, set(todo))  # 3. attention state
    from palace.keeper import nightly
    nightly.forget_traces(P, traces)
    from palace.keeper import backup
    backup.push_ledger(P)  # 4. ledger to the backup disk (retried by the next backup if the disk is away)
    P.brief_cache.clear()
    for k in list(P.seen):
        P.seen[k] -= set(todo)
    return ack["forgotten"]


# ------------------------------------------------------------------ declassify
def declassify(P: Palace, step: str | None, id_: str, new_scope: Restrictions) -> dict[str, Any]:
    P.gate.require_stepup(step)
    (row,) = _rows(P, [id_])
    if row is None:
        raise not_found()
    old = Restrictions(flags=frozenset(f for f in row["flags"].split(",") if f), rooms=frozenset(r for r in row["rooms"].split(",") if r))
    if new_scope.covers(old) and old.covers(new_scope):
        raise invalid("That is already the scope.")
    if "sealed" in old.flags:
        raise forbidden("Sealed records cannot be declassified here.")

    def build(w: Writer):
        ev = w.new_event("declassified", target=id_, author="owner", scope={"flags": sorted(new_scope.flags), "rooms": sorted(new_scope.rooms)},
                         new_scope={"flags": sorted(new_scope.flags), "rooms": sorted(new_scope.rooms)},
                         from_scope={"flags": sorted(old.flags), "rooms": sorted(old.rooms)})
        return [ev], {}, {"event_id": ev["ulid"], "seq": ev["seq"]}

    ack = P.writer.submit(Op(build)).result(timeout=30)
    P.brief_cache.clear()
    P.gate.audit("owner", "declassify", [id_])
    return ack


# ------------------------------------------------------------------ export
def export_plaintext(P: Palace, step: str | None, dest: Path, since: float = 0.0, exclude_authors: tuple[str, ...] = ()) -> dict[str, Any]:
    P.gate.require_stepup(step)
    dest = Path(dest).resolve()
    if str(dest).startswith(str(P.vault.root.resolve())):
        raise invalid("Export path must be outside the vault.")
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    with P.pools.full().conn() as c:
        for r in c.execute("SELECT * FROM items WHERE recorded>=? ORDER BY recorded", (since,)):
            if r["author"] in exclude_authors or r["status"] == "superseded":
                continue
            meta = {k: r[k] for k in ("id", "kind", "room", "flags", "rooms", "status", "author", "recorded")}
            (dest / f"{r['id']}.md").write_bytes(Vault.dump_record(meta, r["text"]))
            n += 1
    return {"exported": n, "path": str(dest),
            "warning": "Plaintext. Any agent running as your user can read this folder. Delete it when done."}


# ------------------------------------------------------------------ verify / rebuild
def verify(P: Palace) -> list[str]:
    v, bad = P.vault, []
    prev = 0
    for ev in v.events():
        if ev["seq"] != prev + 1:
            bad.append(f"seq gap before {ev['seq']}")
        prev = ev["seq"]
        if ev["type"] == "retain" and not v.is_forgotten(ev["ulid"], ev.get("source_id")):
            b = v.read_text(v.body_path(ev["ulid"]))
            if b is None:
                bad.append(f"missing body {ev['ulid']}")
            elif sha256(b.encode()) != ev["body_hash"]:
                bad.append(f"body hash mismatch {ev['ulid']}")
    with P.pools.full().conn() as f, P.pools.open.conn() as o:
        if int(db.get_meta(f, "applied_seq")) != prev:
            bad.append("full.db applied_seq behind log")
        for r in o.execute("SELECT id, flags FROM items"):
            if not db.is_open_flags(r["flags"]):
                bad.append(f"INV-8: restricted record in open.db {r['id']}")
            if f.execute("SELECT 1 FROM items WHERE id=?", (r["id"],)).fetchone() is None:
                bad.append(f"open.db row not in full.db {r['id']}")
        for r in f.execute("SELECT id FROM items"):
            if v.is_forgotten(r["id"]):
                bad.append(f"ledger not applied: {r['id']}")
    return bad


def rebuild(P: Palace) -> None:
    """Delete both indexes and rebuild from the vault; attention is replayed from its logs."""
    P.attn.flush(wait=True)
    P.writer.close()
    state = db.carry(P.vault.index_dir / "full.db")
    for f in P.vault.index_dir.glob("*.db*"):
        f.unlink()
    P.writer = Writer(P.vault, P.clock)
    restore_state(P, state)


def restore_state(P: Palace, state: dict[str, list[dict[str, Any]]]) -> None:
    w = P.writer
    with db.txn(w.full):
        attn.replay(w.full, P.vault)
        db.restore_ops(w.full, state)
    with db.txn(w.open):
        for r in w.full.execute("SELECT id FROM items"):
            db.copy_item(w.full, w.open, r["id"])
    P.brief_cache.clear()


def attention_state(P: Palace) -> dict[str, tuple[float, str]]:
    now = P.clock()
    with P.pools.full().conn() as c:
        return {r["id"]: (round(attention.value(r["h"], r["t_ref"], now), 6), round(r["h"], 6)) for r in c.execute("SELECT * FROM attn")}  # type: ignore[misc]


# ------------------------------------------------------------------ owner views (dashboard reads; full tier, step-up gated by the door)
def owner_passport():
    from palace.core.scope import Backing, Clearance, OwnerStepUp, Passport, Restrictions
    fl = frozenset({"local_only", "private", "work"})
    return Passport(agent="owner", backing=Backing.LOCAL, channel=OwnerStepUp(), rooms=frozenset({"*"}),
                    read=Clearance(level="restricted", flags=fl), write_floor=Restrictions(flags=fl))


# ------------------------------------------------------------------ rooms, and memories that the owner writes
WHO = {"room": "shared", "all": "public", "private": "private"}  # the owner's words -> scope names
ROOM_NAME = re.compile(r"[\w&][\w &-]*(/[\w&][\w &-]*)?")  # no dots and one slash at most: the name is also a file path


def _who(r: Restrictions) -> str:
    return "private" if r.flags else "room" if r.rooms else "all"


def rooms(P: Palace) -> list[dict[str, Any]]:
    """Every room with its number of memories and who reads new ones; also rooms that are still empty."""
    with P.pools.full().conn() as c:
        n = {r["room"]: r["n"] for r in c.execute("SELECT room, COUNT(*) n FROM items WHERE status IN ('active','stale') GROUP BY room")}
    for f in (P.vault.root / "charters").glob("**/*.md"):
        try:
            n.setdefault(Vault.load_record(f.read_text())[0]["room"], 0)
        except (ValueError, KeyError):  # not a rule file: P.charter skips it too
            continue
    return [{"room": r, "records": k, "who": _who(P.charter(r)[0])} for r, k in sorted(n.items()) if r]


def make_room(P: Palace, step: str | None, name: str, who: str) -> str:
    """A room is its rule file: without one, each connected agent can read what is saved there."""
    P.gate.require_stepup(step)
    name = re.sub(r"\s+", " ", name).strip()
    if len(name) > 60 or not ROOM_NAME.fullmatch(name):
        raise invalid("Use letters, numbers, spaces and - in a room name, with one / at most. Example: Projects/Website.")
    if who not in WHO:
        raise invalid("Choose who can read the room.")
    if name.casefold() in {r["room"].casefold() for r in rooms(P)}:  # macOS file names ignore case
        raise invalid(f"The room “{name}” is already there.")
    sc = named_scope(WHO[who], name)
    P.vault.write_atomic(f"charters/{name}.md", Vault.dump_record({"room": name, "scope": {"flags": sorted(sc.flags), "rooms": sorted(sc.rooms)}}, "Made by the owner on the dashboard.\n"))
    P.gate.audit("owner", "make_room", [])
    return name


def remember(P: Palace, step: str | None, text: str, room: str, who: str) -> dict[str, Any]:
    """The owner saves a memory. The room's own rule still applies and can only make it more closed."""
    P.gate.require_stepup(step)
    if who not in WHO:
        raise invalid("Choose who can read this memory.")
    if room not in {"Unsorted", *(r["room"] for r in rooms(P))}:
        raise invalid("That room does not exist.")
    p = owner_passport().model_copy(update={"read": Clearance(), "write_floor": Restrictions()})  # the owner chooses the scope
    return P.retain(p, text, room=room, scope=named_scope(WHO[who], room), rtype="fact", basis="owner")


def list_records(P: Palace, q: str = "", limit: int = 50) -> list[dict[str, Any]]:
    with P.pools.full().conn() as c:
        if q.strip():
            terms = [t for t in __import__("re").findall(r"\w+", q)]
            ids = list(dict.fromkeys(r[0] for r in c.execute("SELECT p.item_id FROM fts JOIN parts p ON p.rowid=fts.rowid WHERE fts MATCH ? ORDER BY bm25(fts) LIMIT ?",
                                           (" OR ".join(f'"{t}"' for t in terms) or '""', limit * 3))))[:limit] if terms else []
            rows = [c.execute("SELECT * FROM items WHERE id=?", (i,)).fetchone() for i in ids]
        else:
            rows = c.execute("SELECT * FROM items WHERE kind NOT IN ('observation') ORDER BY recorded DESC LIMIT ?", (limit,)).fetchall()
        return [{**{k: r[k] for k in ("id", "kind", "room", "status", "flags", "author", "recorded")}, "title": db.name_of(r)} for r in rows if r]


def _plain(r: Any) -> str:
    """A hand-off as text with headings, not as JSON."""
    if r["kind"] != "handoff" or not r["text"].startswith("{"):
        return r["text"]
    d = json.loads(r["text"])
    parts = [("Goal", [d.get("goal")]), ("Done", d.get("done")), ("Still to do", d.get("remaining")), ("Decisions", d.get("decisions")),
             ("Open questions", d.get("open_questions")), ("Files", d.get("artifacts")), ("Limits", d.get("constraints"))]
    return "\n\n".join(f"{h}\n" + "\n".join(f"- {x}" for x in v) for h, v in parts if v)


def record_view(P: Palace, id_: str) -> dict[str, Any]:
    with P.pools.full().conn() as c:
        r = c.execute("SELECT * FROM items WHERE id=?", (id_,)).fetchone()
        if r is None:
            raise not_found()
        srcs = [dict(id=s, title=(c.execute("SELECT title FROM items WHERE id=?", (s,)).fetchone() or ["(forgotten or missing)"])[0]) for s in json.loads(r["sources"])]
        derived = [dict(id=x["id"], title=x["title"]) for x in c.execute("SELECT id,title FROM items WHERE sources LIKE ?", (f"%{id_}%",))]
        outs = c.execute("SELECT result, COUNT(*) n FROM outcomes WHERE target=? GROUP BY result", (id_,)).fetchall()
        from palace.keeper.recall import band_of
        a, band = band_of(c, id_, P.clock())
        return {**{k: r[k] for k in r.keys() if k != "rowid"}, "title": db.name_of(r), "text": _plain(r), "sources_v": srcs, "derived": derived, "outcomes": {o["result"]: o["n"] for o in outs},
                "attention": round(a, 2), "band": band, "scope_words": "Private" if not db.is_open_flags(r["flags"]) else f"Agents in {r['rooms'].replace(',', ', ')}" if r["rooms"] else "All agents"}


def sessions_view(P: Palace) -> dict[str, Any]:
    with P.pools.full().conn() as c:
        cards = c.execute("SELECT id,title,room,recorded,status FROM items WHERE kind='session_card' AND status='active' ORDER BY recorded DESC LIMIT 30").fetchall()
        hand = c.execute("SELECT id,kind,text,title,room,recorded,status,meta FROM items WHERE kind='handoff' ORDER BY recorded DESC LIMIT 50").fetchall()
        return {"cards": [dict(x) for x in cards], "handoffs": [{**dict(x), "title": db.name_of(x), "meta": json.loads(x["meta"])} for x in hand]}


def import_report(P: Palace) -> dict[str, Any]:
    t = P.vault.read_text("imports/ledger.jsonl") or ""
    rows: dict[str, dict[str, Any]] = {}
    for ln in t.splitlines():
        d = json.loads(ln)
        rows.setdefault(d["source"], {}).update(d)
    return {"sources": len(rows), "suppressed": sum(1 for v in rows.values() if v.get("suppressed")),
            "recent": [{"source": k, **{x: v.get(x) for x in ("ulid", "suppressed")}} for k, v in list(rows.items())[-30:]]}


def helpers(P: Palace) -> list[dict[str, Any]]:
    """The model servers on this Mac and what each one offers now; `models` is None when a server is off."""
    now = getattr(P.router.p, "base", None), getattr(P.router.p, "model", None)
    return [{"name": name, "url": url, "models": router.provider(P.home, url, None).models(), "now": now[1] if url == now[0] else None} for url, name in router.servers().items()]


def set_helper(P: Palace, step: str | None, url: str, model: str) -> None:
    """Use another local model from now on. It must answer first, so a bad choice changes nothing."""
    P.gate.require_stepup(step)
    if url not in router.servers():
        raise invalid("Choose a model from the list.")
    p = router.provider(P.home, url, model)
    if model not in (p.models() or []):
        raise invalid("That model is not available now.")
    if not p.chat("You are a test.", "Reply with the word OK.", 20):
        raise PalaceError("MODEL_DOWN", "That model did not answer, so nothing changed. It can be too large, or not a chat model.")
    f = P.home / "model.json"
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps({"url": url, "model": model}))
    tmp.replace(f)
    P.router.p = p
    P.gate.audit("owner", "model", [])
