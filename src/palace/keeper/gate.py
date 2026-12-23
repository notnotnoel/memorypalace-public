"""Gatehouse (design §3.3-3.4): passports, token auth, step-up sessions, daily caps, audit (ids only)."""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pyotp
from pyotp.totp import TOTP

from palace.core.errors import PalaceError, forbidden
from palace.core.scope import Clearance, HttpToken, Passport, SocketPeer

WRONG_MAX, WRONG_WAIT = 10, 300  # wrong codes before a wait, and the wait in seconds
STEPUP_TTL = 15 * 60
OPS_SCHEMA = """
CREATE TABLE IF NOT EXISTS access(id TEXT PRIMARY KEY, ts REAL, agent TEXT, topic TEXT, reason TEXT, status TEXT, until REAL, once INT, ids TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS shares(ts REAL, agent TEXT, topic TEXT, access_id TEXT, ids TEXT);
CREATE TABLE IF NOT EXISTS searches(ts REAL, agent TEXT, op TEXT, room TEXT, session TEXT, query TEXT, state TEXT, match REAL, items INT, tokens INT, ms REAL, locked INT);
"""


def _h(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


class Gate:
    def __init__(self, home: Path, clock: Callable[[], float] = time.time, owner_uid: int | None = None):
        self.home, self.clock, self.owner_uid = Path(home), clock, owner_uid
        self.sec = self.home / "vault" / "secrets"
        self.sec.mkdir(parents=True, exist_ok=True)
        self._pf = self.sec / "passports.json"
        self._lock = threading.Lock()
        self._steps: dict[str, float] = {}
        self._wrong: list[float] = []
        self.ops = sqlite3.connect(self.home / "ops.db", check_same_thread=False, isolation_level=None)
        self.ops.executescript("CREATE TABLE IF NOT EXISTS audit(ts REAL, agent TEXT, op TEXT, ids TEXT);"
                               "CREATE TABLE IF NOT EXISTS caps(agent TEXT, day TEXT, kind TEXT, n INT, PRIMARY KEY(agent,day,kind));" + OPS_SCHEMA)

    # ---- passports
    def _load(self) -> dict[str, dict[str, Any]]:
        return json.loads(self._pf.read_text()) if self._pf.exists() else {}

    def _save(self, d: dict[str, Any]) -> None:
        tmp = self._pf.with_suffix(".tmp")
        tmp.write_text(json.dumps(d))
        tmp.chmod(0o600)
        tmp.rename(self._pf)

    def issue(self, p: Passport) -> str | None:
        """Owner action. Checks the passport invariants at issue time. HTTP passports get a token (shown once)."""
        p.check(self.owner_uid)
        with self._lock:
            d = self._load()
            tok = secrets.token_urlsafe(32) if isinstance(p.channel, HttpToken) else None
            d[p.agent] = {"token_hash": _h(tok) if tok else None, "passport": p.model_dump(mode="json")}
            self._save(d)
        return tok

    def change(self, step: str | None, agent: str, rooms: frozenset[str], read: bool) -> None:
        """New rooms and access for a connected agent. Its key stays the same, so the agent does not have to connect again."""
        self.require_stepup(step)
        with self._lock:
            d = self._load()
            if agent not in d:
                raise PalaceError("NOT_FOUND", "That agent is not connected.")
            p = Passport.model_validate(d[agent]["passport"])
            level = p.read if p.read.level == "restricted" else Clearance(level="open" if read else "none")
            p = p.model_copy(update={"rooms": rooms, "read": level})
            p.check(self.owner_uid)
            d[agent]["passport"] = p.model_dump(mode="json")
            self._save(d)
        self.audit("owner", "agent_change", [])

    def revoke(self, agent: str) -> None:
        with self._lock:
            d = self._load()
            d.pop(agent, None)
            self._save(d)

    def by_token(self, tok: str | None) -> Passport:
        if tok:
            for e in self._load().values():
                if e["token_hash"] and secrets.compare_digest(e["token_hash"], _h(tok)):
                    p = Passport.model_validate(e["passport"])
                    p.check(self.owner_uid)  # per-request invariant check
                    return p
        raise PalaceError("UNAUTHENTICATED", "Missing or unknown token.", "send Authorization: Bearer <token>")

    def by_peer(self, agent: str, uid: int | None) -> Passport:
        """Socket door: the OS-proven uid must match the passport's SocketPeer uid."""
        e = self._load().get(agent)
        if e:
            p = Passport.model_validate(e["passport"])
            if isinstance(p.channel, SocketPeer) and p.channel.uid == uid:
                p.check(self.owner_uid)
                return p
        raise PalaceError("UNAUTHENTICATED", "Unknown caller.")

    def agents(self) -> list[str]:
        return list(self._load())

    def passport(self, agent: str) -> Passport | None:
        e = self._load().get(agent)
        return Passport.model_validate(e["passport"]) if e else None

    # ---- step-up (TOTP; Touch ID is the [mac] upgrade)
    def totp_secret(self) -> str:
        f = self.sec / "totp"
        if not f.exists():
            f.write_text(pyotp.random_base32())
            f.chmod(0o600)
        return f.read_text()

    def stepup(self, code: str) -> str:
        now = self.clock()
        self._wrong = [t for t in self._wrong if t > now - WRONG_WAIT]
        if len(self._wrong) >= WRONG_MAX:  # a program on this Mac must not be able to try all codes
            raise PalaceError("CAP_EXCEEDED", "Too many wrong codes.", "wait 5 minutes")
        if not TOTP(self.totp_secret()).verify(code, valid_window=1):
            self._wrong.append(now)
            raise forbidden("Step-up code was not accepted.")
        sid = secrets.token_urlsafe(24)
        self._steps[sid] = self.clock() + STEPUP_TTL
        return sid

    def require_stepup(self, sid: str | None) -> None:
        if not sid or self._steps.get(sid, 0) < self.clock():
            raise PalaceError("STEPUP_REQUIRED", "Owner step-up is needed for this action.", "run: palace stepup")

    # ---- caps + audit (ids only; INV-15)
    def count(self, p: Passport, kind: str) -> None:
        day = time.strftime("%Y-%m-%d", time.gmtime(self.clock()))
        cap = getattr(p.caps, kind)
        with self._lock:
            self.ops.execute("INSERT INTO caps VALUES(?,?,?,1) ON CONFLICT(agent,day,kind) DO UPDATE SET n=n+1",
                             (p.agent, day, kind))
            n = self.ops.execute("SELECT n FROM caps WHERE agent=? AND day=? AND kind=?", (p.agent, day, kind)).fetchone()[0]
        if n > cap:
            raise PalaceError("CAP_EXCEEDED", "Daily limit reached for this agent.", "try again tomorrow")

    def rows(self, sql: str, *a: Any) -> list[tuple[Any, ...]]:
        with self._lock:
            return self.ops.execute(sql, a).fetchall()

    def audit(self, agent: str, op: str, ids: list[str]) -> None:
        with self._lock:
            self.ops.execute("INSERT INTO audit VALUES(?,?,?,?)", (self.clock(), agent, op, ",".join(ids[:50])))
