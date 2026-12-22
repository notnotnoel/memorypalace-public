"""The Palace façade: everything the doors (MCP, HTTP, CLI) call. Doors never touch SQLite (layer rule)."""
from __future__ import annotations

import fcntl
import json
import os
import re
import threading
import time
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from palace.core.errors import PalaceError, invalid
from palace.core.scope import PRIVATE, Passport, Restrictions, effective_scope
from palace.keeper import access
from palace.keeper import recall as R
from palace.keeper.attn import Attention
from palace.keeper.budget import pack, tokens
from palace.keeper.gate import Gate
from palace.keeper.router import Provider, Router
from palace.store import db
from palace.store.pools import Pools
from palace.store.vault import Vault
from palace.store.writer import Op, Writer, body_file

UNSORTED = "Unsorted"
PROFILE = "Owner/Profile"  # facts about the owner: every brief starts with these
EXCERPT = 600  # characters of one record in a search reply; palace_open gives all of it
BASES = ("owner", "tool", "agent", "external")  # who stands behind a saved text
MAX_OPEN = 20
CHANNEL_MIN = {"capture": PRIVATE}  # phone capture is private by default


def _sc(r: Restrictions) -> dict[str, list[str]]:
    return {"flags": sorted(r.flags), "rooms": sorted(r.rooms)}


def _basis(p: Passport, basis: str | None) -> str | None:
    """An agent can only report that the owner said something; the owner's own channels prove it."""
    return "reported" if basis == "owner" and p.agent not in R.OWNER_AUTHORS else basis


def _same_key(w: Writer, key: str, room: str, eff: Restrictions, meta: dict[str, Any]) -> list[str]:
    """Current values of this key with the same readers. Outside text never ends a value that you, a tool or an agent gave."""
    rows = w.full.execute("SELECT * FROM items WHERE room=? AND status IN ('active','stale') AND json_extract(meta,'$.key')=?", (room, key)).fetchall()
    return [r["id"] for r in rows if R.restr(r) == eff and (meta.get("basis") != "external" or R.basis_of(r) == "external")]


def _state(query: str, recs: list[dict[str, Any]], locked: list[dict[str, Any]]) -> tuple[str, str | None]:
    """Say honestly how much of the question memory can answer. It compares words, so it can miss other wording."""
    best = max((r["match"] for r in recs), default=0.0)
    state = "found" if best >= 0.6 else "partial" if best >= 0.3 else "not_found"
    have = " ".join(f"{r['title']} {r['text']}" for r in recs).lower()
    missing = [t for t in R.content_terms(query) if t not in have] if best < 1 else []
    out = []
    if missing:
        out.append("No match for: " + ", ".join(missing[:8]) + ". Try other words.")
    if locked:
        out.append("Private records match. Ask with palace_request_access (topic, reason); the owner decides.")
    return state, " ".join(out) or None


class Palace:
    def __init__(self, home: Path, provider: Provider | None = None, clock: Callable[[], float] = time.time,
                 owner_uid: int | None = None, embed: bool = True):
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self._lock = open(self.home / "palace.lock", "w")  # one writer process per vault (INV-2), across processes too
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise PalaceError("LOCKED", "Another Palace process is running on this folder.", "use the dashboard, or stop the daemon first") from None
        self.clock = clock
        self.vault = Vault(self.home / "vault")
        self.gate = Gate(self.home, clock, owner_uid if owner_uid is not None else os.getuid())
        self.router = Router(provider)
        old = db.carry(self.vault.index_dir / "full.db") if db.stale_schema(self.vault.index_dir) else None
        if old is not None:  # a new index layout: the vault has everything, so build the indexes again
            for f in self.vault.index_dir.glob("*.db*"):
                f.unlink()
        self.writer = Writer(self.vault, clock)
        self.pools = Pools(self.vault.index_dir)
        self.attn = Attention(self)
        self.secret = (self.vault.root / "secrets" / "forget.key").read_bytes()
        self.seen: dict[tuple[str, str], set[str]] = {}
        self.brief_cache: dict[Any, tuple[int, dict[str, Any]]] = {}
        self._stop = threading.Event()
        self.embed_on = embed
        self.degraded_ms = 300
        self.pending_file = "forget.pending.json"
        self.dirty_raw: set[str] = set()
        self.model_queue: set[str] = set()
        self._last_curate = -1
        self._last_drill = -1
        from palace.keeper import nightly, owner, quality
        if old is not None:
            owner.restore_state(self, old)
        nightly.load_params(self)
        quality.queue_summaries(self)  # summaries that waited when the daemon stopped
        self.notify_post: Callable[[str, dict[str, Any], str | None], dict[str, Any]] | None = None  # set by `palace serve` (egress transport)

    # ------------------------------------------------------------ config
    def config(self) -> dict[str, Any]:
        f = self.home / "config.toml"
        return tomllib.loads(f.read_text()) if f.exists() else {}

    def room_for_folder(self, cwd: str | None) -> str:
        best, room = -1, UNSORTED
        for pre, r in self.config().get("folders", {}).items():
            pre = os.path.expanduser(pre)
            if cwd and (cwd == pre or cwd.startswith(pre.rstrip("/") + "/")) and len(pre) > best:
                best, room = len(pre), r
        return room

    def charter(self, room: str) -> tuple[Restrictions, str | None]:
        """Room default scope from charters/<wing>/<room>.md (front matter `scope: {...}`)."""
        for f in (self.vault.root / "charters").glob("**/*.md"):
            try:
                meta, body = Vault.load_record(f.read_text())
            except Exception:
                continue
            if meta.get("room") == room:
                sc = meta.get("scope", {})
                return Restrictions(flags=frozenset(sc.get("flags", [])), rooms=frozenset(sc.get("rooms", []))), body
        return Restrictions(), None

    # ------------------------------------------------------------ gates
    def room_ok(self, p: Passport, room: str) -> None:
        if "*" not in p.rooms and room not in p.rooms:
            raise PalaceError("FORBIDDEN", "This passport has no access to that room.", f"your rooms: {', '.join(sorted(p.rooms)) or 'none'}")

    def scope_for_write(self, p: Passport, room: str, requested: Restrictions, channel_min: Restrictions) -> Restrictions:
        base, _ = self.charter(room)
        return effective_scope(base, requested, channel_min, p.write_floor, Restrictions(rooms=base.rooms))

    # ------------------------------------------------------------ retain
    def retain(self, p: Passport, text: str, room: str | None = None, scope: Restrictions | None = None,
               rtype: str = "event", idem: str | None = None, session: str | None = None,
               channel: str = "api", source_id: str | None = None, seed_ts: float | None = None,
               bulk: str | None = None, basis: str | None = None, key: str | None = None) -> dict[str, Any]:
        """`basis`: owner (the owner said it), tool (a tool or test proved it), agent (concluded), external (web, email).
        `key`: a name for one changing fact, such as "myapp.version". A new value ends the older one; both stay in the history."""
        if not text.strip():
            raise invalid("Nothing to retain.")
        if rtype not in ("event", "fact", "experience"):
            raise invalid("Unknown type.", "event | fact | experience")
        if basis is not None and basis not in BASES:
            raise invalid("Unknown basis.", " | ".join(BASES))
        key = re.sub(r"\s+", "-", key.strip().lower())[:80] if key and key.strip() else None
        body, h = body_file(text)
        self.gate.count(p, "writes")
        room = self.config().get("room_alias", {}).get(room, room)
        note, req = None, scope or Restrictions()
        if room is None and session:  # the session already has a room: save there, as closed as the session is
            from palace.keeper import sessions
            sm = sessions.read_meta(self, session) if sessions.valid_id(session) else None
            if sm and sm["room"] != UNSORTED and ("*" in p.rooms or sm["room"] in p.rooms):
                room, req = sm["room"], req.union(Restrictions(flags=frozenset(sm["scope"]["flags"]), rooms=frozenset(sm["scope"]["rooms"])))
        if room is None:  # the private inbox takes a save from every agent, and cloud agents cannot read it
            room, req = UNSORTED, req.union(PRIVATE)
            note = f"Saved to the owner's private inbox. Cloud agents cannot read it. To share it, save with a room: {', '.join(sorted(p.rooms - {'*'})) or 'see palace_map'}."
        else:
            self.room_ok(p, room)
        eff = self.scope_for_write(p, room, req, CHANNEL_MIN.get(channel, Restrictions()))
        meta = {k: v for k, v in (("basis", _basis(p, basis)), ("key", key)) if v}

        def build(w: Writer):
            ev = w.new_event("retain", scope=_sc(eff), room=room, valid=self.clock(), author=p.agent, idem=idem,
                             body_hash=h, rtype=rtype, source_id=source_id, session=session,
                             **({"seed_ts": seed_ts} if seed_ts else {}), **({"meta": meta} if meta else {}))
            old = _same_key(w, key, room, eff, meta) if key else []
            ends = [w.new_event("status_changed", target=o, status="superseded", author=p.agent, scope=_sc(eff),
                                meta={"valid_to": self.clock(), "replaced_by": ev["ulid"]}) for o in old]
            return [ev, *ends], {w.vault.body_path(ev["ulid"]): body}, {"event_id": ev["ulid"], "seq": ev["seq"],
                                                                  "scope": _sc(eff), "room": room, "note": note}

        ack = self.writer.submit(Op(build, idem=(p.agent, idem) if idem else None)).result(timeout=30)
        self.gate.audit(p.agent, "retain", [ack["event_id"]])
        return ack

    # ------------------------------------------------------------ recall
    def _qvec(self, query: str) -> list[float] | None:
        if not self.embed_on or self.router.rules_only:
            return None
        t0 = time.monotonic()
        v = self.router.embed([query])
        return v[0] if v and (time.monotonic() - t0) * 1000 <= self.degraded_ms else None

    def recall(self, p: Passport, query: str, budget_tokens: int = 1500, session: str | None = None,
               types: list[str] | None = None, room: str | None = None, cursor: str | None = None,
               since: float | None = None, until: float | None = None, as_of: float | None = None) -> dict[str, Any]:
        t0 = time.monotonic()
        self.gate.count(p, "reads")
        if budget_tokens < 100:
            raise invalid("Budget too small.", "use at least 100 tokens")
        offset = 0
        if cursor:
            c = R.read_cursor(self.secret, p.agent, cursor)
            query, offset, types, room, as_of = c["q"], c["o"], c.get("t"), c.get("r"), c.get("v")
        pool = self.pools.for_passport(p)
        qvec = self._qvec(query)
        now = self.clock()
        hits: dict[str, int] = {}
        limit = min(EXCERPT, max(150, int(budget_tokens * 1.2)))  # the best match always fits, also in a small budget
        ids, older = R.newest_versions(pool, R.candidates(pool, p, query, qvec, types, room, now, since=since, until=until, hits=hits, as_of=as_of))
        key = (p.agent, session or "")
        if session:
            seen = self.seen.setdefault(key, set())
            ids = [i for i in ids if i not in seen]  # a repeat returns only new items
        recs = R.load_for(p, pool, ids, now, hits=hits, limit=limit, query=query, include_hidden_status=as_of is not None)
        shown = {r["id"] for r in recs}
        for r in recs:
            if r["id"] in older:
                r["older"] = [i for i in older[r["id"]] if self._readable(p, pool, i)][:5] or None
        opened, locked = access.look(self, p, query, qvec, types, room, limit, 10, max((r["match"] for r in recs), default=0.0))
        opened = [r for r in opened if r["id"] not in shown and r["id"] not in self.seen.get(key, ())]
        recs = sorted([*recs, *opened], key=lambda r: -r["match"]) if opened else recs
        state, note = _state(query, recs[:20], locked)
        if state == "not_found" and not offset:  # last look: shelved records, marked as such
            sid = R.candidates(pool, p, query, qvec, types, room, now, limit=3, hits=hits, shelf=True)
            recs = [r for r in R.load_for(p, pool, sid, now, hits=hits, limit=limit, query=query, include_hidden_status=True) if r["match"] >= 0.6] + recs
        recs = recs[offset:]
        frame = {"query": query, "degraded": qvec is None and self.router.embeds, "state": state, "note": note, "locked": locked or None}
        reply = pack(recs, budget_tokens, frame)
        got = [i["id"] for i in reply["items"]]
        if opened:
            access.used(self, p, [i for i in got if i not in shown])
        if reply["truncated"]:
            reply["next_cursor"] = R.sign_cursor(self.secret, p.agent, {"q": query, "o": offset + len(got), "t": types, "r": room, "v": as_of})
        if session:
            self.seen[key].update(got)
        self.attn.use(got, "surfaced", session or "")
        self.gate.audit(p.agent, "recall", got)
        self.log_search(p, "recall", query, room, session, reply, t0)
        return reply

    def _readable(self, p: Passport, pool: Any, id_: str) -> bool:
        with pool.conn() as c:
            r = c.execute("SELECT * FROM items WHERE id=?", (id_,)).fetchone()
            return r is not None and p.can_read(R.restr(r))

    def log_search(self, p: Passport, op: str, query: str, room: str | None, session: str | None, reply: dict[str, Any], t0: float) -> None:
        """What was asked and how well memory answered. It stays on this machine for 30 days (keeper/nightly.py)."""
        from palace.keeper.scrub import scrub
        its = reply["items"]
        self.gate.rows("INSERT INTO searches VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", self.clock(), p.agent, op, room or "", session or "", scrub(query)[:300],
                       reply.get("state") or ("found" if its else "not_found"), max((i.get("match") or 0 for i in its), default=0), len(its), reply["tokens_used"],
                       round((time.monotonic() - t0) * 1000, 1), sum(x["matches"] for x in reply.get("locked") or []))

    # ------------------------------------------------------------ open / outcome
    def open(self, p: Passport, ids: list[str], session: str = "") -> dict[str, Any]:
        self.gate.count(p, "reads")
        if not ids or len(ids) > MAX_OPEN:
            raise invalid(f"Open 1 to {MAX_OPEN} ids at a time.")
        recs = R.load_for(p, self.pools.for_passport(p), ids, self.clock(), include_hidden_status=True)
        rest = [i for i in ids if i not in {r["id"] for r in recs}]
        if rest and p.tier == "open":  # records the owner opened for this agent
            more = R.load_for(p, self.pools.full(), rest, self.clock(), include_hidden_status=True, grant=access.opener(self, p))
            recs += more
            access.used(self, p, [r["id"] for r in more])
        recs = [r for r in recs if r["status"] != "held"]
        R.require_all(recs, ids)
        self.attn.use(ids, "open", session)
        self.gate.audit(p.agent, "open", ids)
        return {"items": recs, "tokens_used": tokens(recs)}

    def outcome(self, p: Passport, ids: list[str], result: str, session: str | None = None, note: str = "") -> dict[str, Any]:
        """used | helped: real use, ranks higher in the brief. rejected: not what I needed. wrong: false now, hidden at once until the owner decides."""
        if result not in ("used", "helped", "rejected", "wrong"):
            raise invalid("result must be used, helped, rejected or wrong.")
        recs = R.load_for(p, self.pools.for_passport(p), ids, self.clock())
        R.require_all(recs, ids)
        self.gate.count(p, "writes")
        eff = effective_scope(p.write_floor)

        def build(w: Writer):
            ev = w.new_event("outcome", targets=ids, result=result, session=session, author=p.agent, scope=_sc(eff))
            return [ev], {}, {"event_id": ev["ulid"], "seq": ev["seq"]}

        ack = self.writer.submit(Op(build)).result(timeout=30)
        if result == "wrong":
            from palace.keeper import review
            review.dispute(self, p, ids, note)
        if result in ("rejected", "wrong"):
            self.attn.reject(ids)
        else:
            self.attn.use(ids, "used", session or "")
        self.gate.audit(p.agent, "outcome", ids)
        return ack

    # ------------------------------------------------------------ map / brief
    def map(self, p: Passport) -> dict[str, Any]:
        """Cartographer (rules): rooms with counts and token cost, built from the passport's own pool."""
        self.gate.count(p, "reads")
        rooms: dict[str, dict[str, Any]] = {}
        with self.pools.for_passport(p).conn() as c:
            for r in c.execute("SELECT * FROM items WHERE status IN ('active','stale')"):
                if not p.can_read(R.restr(r)):
                    continue
                d = rooms.setdefault(r["room"], {"room": r["room"], "records": 0, "tokens": 0, "kinds": {}})
                d["records"] += 1
                d["tokens"] += tokens(r["text"])
                d["kinds"][r["kind"]] = d["kinds"].get(r["kind"], 0) + 1
        return {"rooms": sorted(rooms.values(), key=lambda d: d["room"]),
                "tier": p.tier}

    def brief(self, p: Passport, budget_tokens: int = 1200, folder: str | None = None, session: str | None = None) -> dict[str, Any]:
        """Librarian (rules): open hand-offs, last session cards, the project page, the owner's profile, then beliefs/playbooks/facts by attention."""
        t0 = time.monotonic()
        self.gate.count(p, "reads")
        room = self.room_for_folder(folder) if folder else None
        seq = self.writer.seq
        ck = (p.agent, p.tier, room, budget_tokens, tuple(sorted(p.rooms)))
        hit = self.brief_cache.get(ck)
        if hit and hit[0] == seq:
            return {**hit[1], "cached": True}
        pool, now = self.pools.for_passport(p), self.clock()
        sections: list[tuple[str, list[str]]] = []
        note = None
        with pool.conn() as c:
            if room and not any(p.can_read(R.restr(r)) for r in c.execute("SELECT * FROM items WHERE room=? AND status IN ('active','stale')", (room,))):
                note = f"Nothing readable in {room} yet: this brief covers your other rooms."  # never an empty start
                room = None
            def pick(kinds: tuple[str, ...], n: int, rm: str | None, extra: str = "") -> list[str]:
                cond = extra or "status IN ('active','stale')"
                q = f"SELECT id FROM items WHERE kind IN ({','.join('?' * len(kinds))}) AND {cond}"
                a: list[Any] = list(kinds)
                if rm:
                    q += " AND room=?"
                    a.append(rm)
                rows = [r[0] for r in c.execute(q, a)]
                return sorted(rows, key=lambda i: -R.band_of(c, i, now)[0])[:n]
            hand = pick(("handoff",), 5, room, "status='open'")
            hand = [i for i in hand if self.handoff_for(c, i, p)]
            sections.append(("open_handoffs", hand))
            sections.append(("project_page", pick(("page",), 1 if room else 2, room)))
            sections.append(("owner_profile", pick(("fact",), 2, PROFILE)))
            sections.append(("recent_sessions", pick(("session_card",), 3, room)))
            sections.append(("beliefs_playbooks", pick(("belief", "playbook"), 6, room)))
            sections.append(("facts", pick(("fact", "experience", "event"), 8, room)))
        items: list[dict[str, Any]] = []
        for name, ids in sections:
            for rec in R.load_for(p, pool, [i for i in ids if i not in {x["id"] for x in items}], now, limit=max(200, budget_tokens * (3 if name == "project_page" and room else 1) // 3)):
                items.append({"section": name, **rec})
        reply = pack(items, budget_tokens, {"room": room, "agent": p.agent, "note": note})
        self.log_search(p, "brief", "", room, session, reply, t0)
        self.brief_cache[ck] = (seq, reply)
        self.attn.use([i["id"] for i in reply["items"]], "surfaced", session or "")
        self.gate.audit(p.agent, "brief", [i["id"] for i in reply["items"]])
        return {**reply, "cached": False}

    def handoff_for(self, c, id_: str, p: Passport) -> bool:
        row = c.execute("SELECT meta FROM items WHERE id=?", (id_,)).fetchone()
        to = json.loads(row[0]).get("to", "any")
        return to in ("any", p.agent) or to in json.loads(row[0]).get("roles", [])

    # ------------------------------------------------------------ background
    def tick(self) -> None:
        """Housekeeping and one round of model work, safe to call any time."""
        self.housekeeping()
        self.model_work(5)

    def housekeeping(self) -> None:
        """Quick work with a promise on time: attention flush, spool fsync, due forgets, expiry. It never waits for a model."""
        from palace.keeper import owner, sessions
        self.attn.flush()
        for rel in list(self.dirty_raw):
            self.dirty_raw.discard(rel)
            self.vault.fsync_path(rel)
        owner.run_due_forgets(self)
        sessions.expire_handoffs(self)
        from palace.keeper import bus as _bus
        _bus.expire(self)
        if int(self.clock()) // 86400 != self._last_drill:  # daily
            self._last_drill = int(self.clock()) // 86400
            from palace.keeper import backup as _b
            _b.auto_drill(self)
            if self.notify_post:
                from palace.keeper import notify as _n
                _n.notify(self, self.notify_post)

    def model_work(self, notes: int = 1) -> None:
        """Slow work: embeddings, facts from notes, session summaries, test questions, the nightly run."""
        from palace.keeper import clerk, nightly, review, sessions
        if self.embed_on:
            clerk.embed_pending(self, 20)
        clerk.run_clerk(self, notes)
        sessions.run_model_queue(self, 2)
        if int(self.clock()) // 3600 != self._last_curate:  # hourly
            self._last_curate = int(self.clock()) // 3600
            review.curate(self)
        nightly.make_questions(self, 1)
        if nightly.due(self):
            nightly.run(self)

    def start_background(self, every: float = 5.0) -> None:
        def loop(work: Callable[[], None]) -> None:
            while not self._stop.wait(every):
                try:
                    work()
                except Exception:  # keep the daemon alive; the writer reports its own failures
                    if self.writer.failed:
                        return
        for name, work in (("palace-tick", self.housekeeping), ("palace-models", self.model_work)):  # a slow model must not delay a forget or an fsync
            threading.Thread(target=loop, args=(work,), name=name, daemon=True).start()

    def close(self) -> None:
        self._stop.set()
        try:
            self.attn.flush(wait=True)
            for rel in list(self.dirty_raw):
                self.vault.fsync_path(rel)
        finally:
            self.writer.close()
            self._lock.close()

    def alerts(self) -> list[str]:
        """Plain-words items for the owner's 'Needs you' page (failed drills, writer errors, unsent ledger)."""
        out = []
        d = self.home / "reports" / "drill.json"
        if d.exists() and not json.loads(d.read_text()).get("ok", True):
            out.append("The last restore drill FAILED. Run it again and check the backup.")
        if self.writer.failed:
            out.append("The store stopped after a write error. Restart the Palace and run verify.")
        return out

    def health(self) -> dict[str, Any]:
        with self.pools.full().conn() as c:
            n = c.execute("SELECT COUNT(*) FROM items").fetchone()[0]
            q = c.execute("SELECT COUNT(*) FROM jobs WHERE status='queued'").fetchone()[0]
            old = c.execute("SELECT MIN(created) FROM jobs WHERE status='queued'").fetchone()[0]
        return {"ok": self.writer.failed is None, "seq": self.writer.seq, "records": n, "queued_jobs": q,
                "oldest_job_age_s": round(self.clock() - old) if old else 0,
                "model": self.router.p.name, "writer_error": bool(self.writer.failed)}
