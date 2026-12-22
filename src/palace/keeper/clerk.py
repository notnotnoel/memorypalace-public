"""Clerk (facts from notes) and the embedding queue. Keeper reads never count as use (INV-16)."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field, field_validator

from palace.core.errors import PalaceError
from palace.core.ids import derived_ulid, sha256
from palace.keeper.recall import basis_of, restr, vec_pack
from palace.store import db
from palace.store.vault import Vault
from palace.store.writer import Op, Writer

if TYPE_CHECKING:
    from palace.keeper.service import Palace

PROMPT = (Path(__file__).parent / "prompts" / "clerk.md").read_text()
PROMPT_VERSION = "1.1.0"
READ, MAX_READS = 6000, 6  # characters the model reads at a time, and reads per note


class Fact(BaseModel):
    text: str = Field(min_length=3, max_length=500, description="one full sentence that states a fact")
    entities: list[str] = Field([], description="name of a person, project, tool or place in it")


class ClerkOut(BaseModel):
    facts: list[Fact] = Field(max_length=8)
    suggest_room: str | None = None

    @field_validator("facts", mode="before")
    @classmethod
    def _usable(cls, v: Any) -> Any:
        """One long or empty fact must not lose the others."""
        if not isinstance(v, list):
            return v
        v = [{"text": x} if isinstance(x, str) else x for x in v]
        return [x for x in v if isinstance(x, dict) and 3 <= len(str(x.get("text", ""))) <= 500 and not str(x["text"]).startswith("<")][:8]


def run_clerk(P: Palace, n: int = 5) -> int:
    """Process up to n queued jobs. Rules-only / model down: jobs wait."""
    if P.router.rules_only:
        return 0
    done = 0
    with P.pools.full().conn() as c:
        jobs = c.execute("SELECT * FROM jobs WHERE kind='clerk' AND status='queued' ORDER BY id LIMIT ?", (n,)).fetchall()
    for j in jobs:
        with P.pools.full().conn() as c:
            it = c.execute("SELECT * FROM items WHERE id=?", (j["item_id"],)).fetchone()
        if it is None or it["kind"] != "event":
            _finish(P, j["item_id"], "skipped")
            continue
        try:
            from palace.keeper import evalgate
            outs = [P.router.structured(evalgate.active_prompt(P, "clerk", PROMPT), (f"Note: {it['title']}\n\n{t}" if it["source_id"] else t), ClerkOut) for t in db.split(it["text"], READ)[:MAX_READS]]
        except PalaceError:
            return done  # model down: stop, jobs wait
        good = [o for o in outs if isinstance(o, ClerkOut)]
        if not good:
            _finish(P, j["item_id"], "parked", "invalid model output after one repair retry")
            continue
        out = ClerkOut.model_construct(facts=list({f.text: f for o in good for f in o.facts}.values()))
        _commit_facts(P, it, out)
        done += 1
    return done


def _finish(P: Palace, item_id: str, status: str, reason: str = "") -> None:
    def build(w: Writer):
        w.full.execute("UPDATE jobs SET status=?, reason=? WHERE kind='clerk' AND item_id=?", (status, reason, item_id))
        return [], {}, {}
    P.writer.submit(Op(build, lane="background")).result(timeout=30)


def _commit_facts(P: Palace, it, out: ClerkOut) -> None:
    scope = restr(it)  # derived data takes the union of its sources' restrictions (INV-7); models never set scope
    ver = (it["id"], it["version"], it["scope_version"])

    def build(w: Writer):
        cur = w.full.execute("SELECT version, scope_version FROM items WHERE id=?", (ver[0],)).fetchone()
        if cur is None or (cur[0], cur[1]) != (ver[1], ver[2]):  # forgotten / superseded / re-scoped: discard
            w.full.execute("UPDATE jobs SET status='discarded' WHERE kind='clerk' AND item_id=?", (ver[0],))
            return [], {}, {"discarded": True}
        evs, files = [], {}
        ms = int(it["recorded"] * 1000)
        for f in out.facts:
            rid = derived_ulid(ms, "clerk", PROMPT_VERSION, P.router.p.name, it["id"], str(it["version"]), f.text)
            if w.full.execute("SELECT 1 FROM items WHERE id=?", (rid,)).fetchone():
                continue
            meta = {"id": rid, "rtype": "fact", "sources": [it["id"]], "author": "clerk", "entities": f.entities,
                    "prompt_version": PROMPT_VERSION, "meta": {"entities": f.entities, "basis": basis_of(it)}}
            files[w.vault.record_path("fact", rid)] = Vault.dump_record(meta, f.text)
            evs.append(w.new_event("record_written", ulid=rid, rtype="fact", room=it["room"], author="clerk",
                                   scope={"flags": sorted(scope.flags), "rooms": sorted(scope.rooms)},
                                   sources=[it["id"]], body_hash=sha256(files[w.vault.record_path("fact", rid)]),
                                   seed_ts=it["valid"] or it["recorded"]))
        w.full.execute("UPDATE jobs SET status='done' WHERE kind='clerk' AND item_id=?", (ver[0],))
        return evs, files, {"facts": len(evs)}

    P.writer.submit(Op(build, lane="background")).result(timeout=30)


def embed_pending(P: Palace, n: int = 20) -> int:
    if P.router.rules_only or not P.router.p.embed(["ping"]):
        return 0
    with P.pools.full().conn() as c:
        rows = c.execute("SELECT i.id, p.n, i.title, p.text FROM parts p JOIN items i ON i.id=p.item_id LEFT JOIN vecs v ON v.id=i.id AND v.n=p.n "
                         "WHERE v.id IS NULL AND i.status IN ('active','stale') AND i.kind NOT IN ('observation','handoff') LIMIT ?", (n,)).fetchall()
    if not rows:
        return 0
    cache = P.home / "cache" / "embeddings"
    cache.mkdir(parents=True, exist_ok=True)
    texts = [f"{r['title']}\n{r['text']}"[:2000] for r in rows]
    vecs: list[bytes | None] = []
    todo = []
    for i, t in enumerate(texts):
        f = cache / sha256(t)
        vecs.append(f.read_bytes() if f.exists() else None)
        if vecs[-1] is None:
            todo.append(i)
    if todo:
        got = P.router.embed([texts[i] for i in todo])
        if got is None:
            return 0
        for i, v in zip(todo, got, strict=True):
            vecs[i] = vec_pack(v)
            (cache / sha256(texts[i])).write_bytes(vecs[i])  # type: ignore[arg-type]

    def build(w: Writer):
        ids = set()
        with db.txn(w.full):
            for r, v in zip(rows, vecs, strict=True):
                if w.full.execute("SELECT 1 FROM items WHERE id=?", (r["id"],)).fetchone():
                    w.full.execute("INSERT OR REPLACE INTO vecs VALUES(?,?,?,?,?)", (r["id"], r["n"], "default", len(v or b""), v))
                    ids.add(r["id"])
        w.reproject(ids)
        return [], {}, {}

    P.writer.submit(Op(build, lane="background")).result(timeout=30)
    return len(rows)

