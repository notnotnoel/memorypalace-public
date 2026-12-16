"""Attention service (design §8A): use log (ids + weights only), state in `attn`, snapshots bound replay (INV-16)."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from palace.core import attention
from palace.store.writer import Op

if TYPE_CHECKING:
    from palace.keeper.service import Palace

DAY_CAP = 2.0       # max total weight one record can gain per day
SESSION_CAP = 1.0   # ... and per session


def apply_line(c: sqlite3.Connection, ln: dict[str, Any]) -> bool:
    row = c.execute("SELECT h,t_ref,pinned FROM attn WHERE id=?", (ln["id"],)).fetchone()
    if row is None or row["pinned"]:
        return False
    if ln.get("r"):
        h, t = attention.reject(row["h"]), row["t_ref"]
    else:
        h, t = attention.use(row["h"], row["t_ref"], ln["t"], ln["w"])
    c.execute("UPDATE attn SET h=?, t_ref=? WHERE id=?", (h, t, ln["id"]))
    return True


def month(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m")


class Attention:
    def __init__(self, P: Palace):
        self.P, self.buf, self.lock = P, [], threading.Lock()
        self.day: dict[tuple[str, str], float] = {}
        self.sess: dict[tuple[str, str], float] = {}
        self.surfaced: set[tuple[str, str]] = set()

    def use(self, ids: list[str], kind: str, session: str = "") -> None:
        """Real use only. Keeper code must never call this (INV-16)."""
        w0, now = attention.WEIGHTS[kind], self.P.clock()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        with self.lock:
            for i in dict.fromkeys(ids):
                if kind == "surfaced":
                    if (i, session) in self.surfaced:
                        continue
                    self.surfaced.add((i, session))
                w = min(w0, DAY_CAP - self.day.get((i, day), 0.0), SESSION_CAP - self.sess.get((i, session), 0.0))
                if w <= 0:
                    continue
                self.day[(i, day)] = self.day.get((i, day), 0.0) + w
                self.sess[(i, session)] = self.sess.get((i, session), 0.0) + w
                self.buf.append({"t": now, "id": i, "w": round(w, 4)})

    def reject(self, ids: list[str]) -> None:
        with self.lock:
            self.buf += [{"t": self.P.clock(), "id": i, "r": 1} for i in dict.fromkeys(ids)]

    def flush(self, wait: bool = False) -> None:
        with self.lock:
            lines, self.buf = self.buf, []
        if not lines:
            return
        P = self.P

        def build(w):
            by_month: dict[str, list[str]] = {}
            for ln in lines:
                by_month.setdefault(month(ln["t"]), []).append(json.dumps(ln, sort_keys=True))
            for m, ls in by_month.items():
                P.vault.append_lines(f"attention/{m}.jsonl", ls)
            ids = set()
            from palace.store import db
            with db.txn(w.full):
                for ln in lines:
                    if apply_line(w.full, ln):
                        ids.add(ln["id"])
            w.reproject(ids)
            return [], {}, {}

        f = P.writer.submit(Op(build, lane="background"))
        if wait:
            f.result(timeout=30)

    def snapshot(self, m: str) -> None:
        P = self.P
        with P.pools.full().conn() as c:
            rows = {r["id"]: [r["h"], r["t_ref"]] for r in c.execute("SELECT id,h,t_ref FROM attn")}
        P.vault.write_atomic(f"attention/snapshot-{m}.json", json.dumps(rows).encode())


def replay(c: sqlite3.Connection, vault) -> None:
    """Rebuild attention state: newest snapshot, then every later log (INV-1 equivalence)."""
    snaps = sorted((vault.root / "attention").glob("snapshot-*.json"))
    after = ""
    if snaps:
        after = snaps[-1].stem.removeprefix("snapshot-")
        for id_, (h, t) in json.loads(snaps[-1].read_text()).items():
            c.execute("UPDATE attn SET h=?, t_ref=? WHERE id=?", (h, t, id_))
    for f in sorted((vault.root / "attention").glob("[0-9]*.jsonl")):
        if f.stem > after:
            for ln in f.read_text().splitlines():
                if ln.strip():
                    apply_line(c, json.loads(ln))
