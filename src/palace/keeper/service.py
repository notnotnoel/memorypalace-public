"""The Palace façade: everything the doors (MCP, HTTP, CLI) call. Doors never touch SQLite (layer rule)."""
from __future__ import annotations

import fcntl
import json
import os
import threading
import time
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from palace.core.errors import PalaceError, forbidden, invalid
from palace.core.scope import PRIVATE, Passport, Restrictions, effective_scope
from palace.keeper import recall as R
from palace.keeper.attn import Attention
from palace.keeper.budget import pack, tokens
from palace.keeper.gate import Gate
from palace.keeper.router import Provider, Router
from palace.store.pools import Pools
from palace.store.vault import Vault
from palace.store.writer import Op, Writer, body_file

UNSORTED = "Unsorted"
MAX_OPEN = 20
CHANNEL_MIN = {"capture": PRIVATE}  # phone capture is private by default


def _sc(r: Restrictions) -> dict[str, list[str]]:
    return {"flags": sorted(r.flags), "rooms": sorted(r.rooms)}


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
        self.writer = Writer(self.vault, clock)
        self.pools = Pools(self.vault.index_dir)
        self.attn = Attention(self)
        self.secret = (self.vault.root / "secrets" / "forget.key").read_bytes()
        self.seen: dict[tuple[str, str], set[str]] = {}
        self.brief_cache: dict[Any, tuple[int, dict[str, Any]]] = {}
        self._bg: threading.Thread | None = None
        self._stop = threading.Event()
        self.embed_on = embed
        self.degraded_ms = 300
        self.pending_file = "forget.pending.json"
        self.dirty_raw: set[str] = set()
        self.model_queue: set[str] = set()
        self._last_curate = -1
        self._last_drill = -1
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
            raise forbidden("This passport has no access to that room.")

    def scope_for_write(self, p: Passport, room: str, requested: Restrictions, channel_min: Restrictions) -> Restrictions:
        base, _ = self.charter(room)
        return effective_scope(base, requested, channel_min, p.write_floor, Restrictions(rooms=base.rooms))

    # ------------------------------------------------------------ retain
    def retain(self, p: Passport, text: str, room: str | None = None, scope: Restrictions | None = None,
               rtype: str = "event", idem: str | None = None, session: str | None = None,
               channel: str = "api", source_id: str | None = None, seed_ts: float | None = None,
               bulk: str | None = None) -> dict[str, Any]:
        if not text.strip():
            raise invalid("Nothing to retain.")
        if rtype not in ("event", "fact", "experience"):
            raise invalid("Unknown type.", "event | fact | experience")
        body, h = body_file(text)
        self.gate.count(p, "writes")
        if room is None and scope is None:
            room, req = UNSORTED, PRIVATE  # no room and no scope files as private
        else:
            room, req = room or UNSORTED, scope or Restrictions()
        self.room_ok(p, room)
        eff = self.scope_for_write(p, room, req, CHANNEL_MIN.get(channel, Restrictions()))
        key = idem or None

        def build(w: Writer):
            ev = w.new_event("retain", scope=_sc(eff), room=room, valid=self.clock(), author=p.agent, idem=key,
                             body_hash=h, rtype=rtype, source_id=source_id, session=session,
                             **({"seed_ts": seed_ts} if seed_ts else {}))
            return [ev], {w.vault.body_path(ev["ulid"]): body}, {"event_id": ev["ulid"], "seq": ev["seq"],
                                                                  "scope": _sc(eff), "room": room}

        ack = self.writer.submit(Op(build, idem=(p.agent, key) if key else None)).result(timeout=30)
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
               since: float | None = None, until: float | None = None) -> dict[str, Any]:
        self.gate.count(p, "reads")
        if budget_tokens < 100:
            raise invalid("Budget too small.", "use at least 100 tokens")
        offset = 0
        if cursor:
            c = R.read_cursor(self.secret, p.agent, cursor)
            query, offset, types, room = c["q"], c["o"], c.get("t"), c.get("r")
        pool = self.pools.for_passport(p)
        qvec = self._qvec(query)
        now = self.clock()
        ids = R.candidates(pool, p, query, qvec, types, room, now, since=since, until=until)
        key = (p.agent, session or "")
        if session:
            seen = self.seen.setdefault(key, set())
            ids = [i for i in ids if i not in seen]  # a repeat returns only new items
        recs = R.load_for(p, pool, ids, now)[offset:]
        frame = {"query": query, "degraded": qvec is None}
        reply = pack(recs, budget_tokens, frame)
        got = [i["id"] for i in reply["items"]]
        if reply["truncated"]:
            reply["next_cursor"] = R.sign_cursor(self.secret, p.agent, {"q": query, "o": offset + len(got), "t": types, "r": room})
        if session:
            self.seen[key].update(got)
        self.attn.use(got, "surfaced", session or "")
        self.gate.audit(p.agent, "recall", got)
        return reply

    # ------------------------------------------------------------ open / outcome
    def open(self, p: Passport, ids: list[str], session: str = "") -> dict[str, Any]:
        self.gate.count(p, "reads")
        if not ids or len(ids) > MAX_OPEN:
            raise invalid(f"Open 1 to {MAX_OPEN} ids at a time.")
        recs = R.load_for(p, self.pools.for_passport(p), ids, self.clock())
        R.require_all(recs, ids)
        self.attn.use(ids, "open", session)
        self.gate.audit(p.agent, "open", ids)
        return {"items": recs, "tokens_used": tokens(recs)}

    def outcome(self, p: Passport, ids: list[str], result: str, session: str | None = None, note: str = "") -> dict[str, Any]:
        if result not in ("used", "helped", "rejected"):
            raise invalid("result must be used, helped or rejected.")
        recs = R.load_for(p, self.pools.for_passport(p), ids, self.clock())
        R.require_all(recs, ids)
        self.gate.count(p, "writes")
        eff = effective_scope(p.write_floor)

        def build(w: Writer):
            ev = w.new_event("outcome", targets=ids, result=result, session=session, author=p.agent, scope=_sc(eff))
            return [ev], {}, {"event_id": ev["ulid"], "seq": ev["seq"]}

        ack = self.writer.submit(Op(build)).result(timeout=30)
        if result == "rejected":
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
        """Librarian (rules): open hand-offs, last session cards, then beliefs/playbooks/facts by attention."""
        self.gate.count(p, "reads")
        room = self.room_for_folder(folder) if folder else None
        seq = self.writer.seq
        ck = (p.agent, p.tier, room, budget_tokens, tuple(sorted(p.rooms)))
        hit = self.brief_cache.get(ck)
        if hit and hit[0] == seq:
            return {**hit[1], "cached": True}
        pool, now = self.pools.for_passport(p), self.clock()
        sections: list[tuple[str, list[str]]] = []
        with pool.conn() as c:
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
            sections.append(("recent_sessions", pick(("session_card",), 3, room)))
            sections.append(("beliefs_playbooks", pick(("belief", "playbook"), 6, room)))
            sections.append(("facts", pick(("fact", "experience", "event"), 8, room)))
        items: list[dict[str, Any]] = []
        for name, ids in sections:
            for rec in R.load_for(p, pool, ids, now):
                items.append({"section": name, **rec})
        reply = pack(items, budget_tokens, {"room": room, "agent": p.agent})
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
        """Housekeeping, safe to call any time: attention flush, due forgets, expiry, Keeper queue."""
        from palace.keeper import clerk, owner, sessions
        self.attn.flush()
        for rel in list(self.dirty_raw):
            self.dirty_raw.discard(rel)
            self.vault.fsync_path(rel)
        owner.run_due_forgets(self)
        sessions.expire_handoffs(self)
        from palace.keeper import bus as _bus
        _bus.expire(self)
        if self.embed_on:
            clerk.embed_pending(self, 20)
        clerk.run_clerk(self, 5)
        sessions.run_model_queue(self, 2)
        from palace.keeper import review
        if int(self.clock()) // 86400 != self._last_drill:  # daily
            self._last_drill = int(self.clock()) // 86400
            from palace.keeper import backup as _b
            _b.auto_drill(self)
            if self.notify_post:
                from palace.keeper import notify as _n
                _n.notify(self, self.notify_post)
        if int(self.clock()) // 3600 != self._last_curate:  # hourly
            self._last_curate = int(self.clock()) // 3600
            review.dream(self)
            review.curate(self)

    def start_background(self, every: float = 5.0) -> None:
        def loop() -> None:
            while not self._stop.wait(every):
                try:
                    self.tick()
                except Exception:  # keep the daemon alive; the writer reports its own failures
                    if self.writer.failed:
                        return
        self._bg = threading.Thread(target=loop, name="palace-tick", daemon=True)
        self._bg.start()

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
