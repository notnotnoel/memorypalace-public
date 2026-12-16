"""Sole writer (INV-2): one thread, group commit <=5 ms, ack only after fsync. Any flush error stops it."""
from __future__ import annotations

import json
import queue
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future
from datetime import UTC, datetime
from typing import Any

from palace.core.errors import PalaceError, StartupError
from palace.core.ids import sha256, ulid
from palace.store import db
from palace.store.vault import Vault

EVENT_SCHEMA = 1
MAX_BODY = 256 * 1024


class Op:
    """A write request. `build(w)` runs on the writer thread and returns (events, files, ack)."""

    def __init__(self, build: Callable[[Writer], tuple[list[dict[str, Any]], dict[str, bytes], dict[str, Any]]],
                 lane: str = "interactive", idem: tuple[str, str] | None = None):
        self.build, self.lane, self.idem = build, lane, idem
        self.fut: Future[dict[str, Any]] = Future()


class Writer:
    def __init__(self, vault: Vault, clock: Callable[[], float] = time.time, window: float = 0.005):
        self.vault, self.clock, self.window = vault, clock, window
        self.failed: Exception | None = None
        self.q_i: queue.Queue[Op | None] = queue.Queue()
        self.q_b: queue.Queue[Op] = queue.Queue()
        self._since_bg = 0
        self.full = db.open_db(vault.index_dir / "full.db")
        self.open = db.open_db(vault.index_dir / "open.db")
        self.on_commit: list[Callable[[list[dict[str, Any]]], None]] = []
        self._recover()
        self.seq = max(int(db.get_meta(self.full, "applied_seq")), self.vault.max_seq())
        self.t = threading.Thread(target=self._run, name="palace-writer", daemon=True)
        self._wake = threading.Event()
        self.t.start()

    # ---- startup recovery (design §5.2)
    def _recover(self) -> None:
        v = self.vault
        v.repair_torn_tail()
        v.sweep_forgotten()
        applied = int(db.get_meta(self.full, "applied_seq"))
        last = v.max_seq()
        prev = 0
        for ev in v.events():
            if ev["seq"] != prev + 1:
                raise StartupError(f"event log gap at seq {prev + 1}")
            prev = ev["seq"]
        for ev in v.events(after=applied):
            with db.txn(self.full):
                db.apply_event(self.full, v, ev)
                db.set_meta(self.full, "applied_seq", ev["seq"])
        self._project_since(int(db.get_meta(self.open, "applied_seq")), last)
        referenced = {e["ulid"] for e in v.events() if e["type"] == "retain"}
        for f in (v.root / "bodies").iterdir():  # orphan bodies (no event) are removed
            if f.name not in referenced and not f.name.endswith(".tmp"):
                f.unlink()
            elif f.name.endswith(".tmp"):
                f.unlink()

    def _project_since(self, open_applied: int, upto: int) -> None:
        ids: set[Any] = set()
        for ev in self.vault.events(after=open_applied):
            ids |= {ev.get("ulid")} | set(ev.get("targets", [])) | ({ev["target"]} if ev.get("target") else set())
        ids.discard(None)
        with db.txn(self.open):
            for i in ids:
                db.copy_item(self.full, self.open, i)  # type: ignore[arg-type]
            db.set_meta(self.open, "applied_seq", upto)

    def reproject(self, ids: set[str]) -> None:
        """Re-copy specific ids into open.db (used by the attention flush and keeper vec writes)."""
        with db.txn(self.open):
            for i in ids:
                db.copy_item(self.full, self.open, i)

    # ---- public API
    def submit(self, op: Op) -> Future[dict[str, Any]]:
        if self.failed:
            op.fut.set_exception(PalaceError("WRITER_STOPPED", "The store has stopped after a write error."))
            return op.fut
        (self.q_i if op.lane == "interactive" else self.q_b).put(op)
        self._wake.set()
        return op.fut

    def new_event(self, type_: str, **kw: Any) -> dict[str, Any]:
        self.seq += 1
        ev = {"seq": self.seq, "schema": EVENT_SCHEMA, "ulid": kw.pop("ulid", None) or ulid(), "type": type_,
              "recorded": self.clock()}
        ev.update(kw)
        return ev

    def close(self) -> None:
        self.q_i.put(None)
        self._wake.set()
        self.t.join(timeout=10)

    # ---- the loop
    def _next_batch(self) -> list[Op] | None:
        while True:
            self._wake.wait(0.2)
            self._wake.clear()
            batch: list[Op] = []
            try:
                first = self.q_i.get_nowait()
                if first is None:
                    return None
                batch.append(first)
            except queue.Empty:
                pass
            if batch:
                time.sleep(self.window)
                while len(batch) < 64:
                    try:
                        o = self.q_i.get_nowait()
                    except queue.Empty:
                        break
                    if o is None:
                        self.q_i.put(None)
                        break
                    batch.append(o)
                self._since_bg += 1
                return batch
            if not self.q_b.empty() or self._since_bg:
                n = 0
                while n < 50:  # <=50-row background batches
                    try:
                        batch.append(self.q_b.get_nowait())
                    except queue.Empty:
                        break
                    n += 1
                self._since_bg = 0
                if batch:
                    return batch

    def _run(self) -> None:
        while True:
            batch = self._next_batch()
            if batch is None:
                return
            try:
                self._commit(batch)
            except Exception as e:  # flush error: stop, never retry-and-continue
                self.failed = e
                for o in batch:
                    if not o.fut.done():
                        o.fut.set_exception(PalaceError("WRITER_STOPPED", "The store has stopped after a write error."))
                while True:
                    try:
                        o = self.q_i.get_nowait()
                    except queue.Empty:
                        break
                    if o:
                        o.fut.set_exception(PalaceError("WRITER_STOPPED", "The store has stopped."))
                return

    def _commit(self, batch: list[Op]) -> None:
        v = self.vault
        events: list[dict[str, Any]] = []
        files: dict[str, bytes] = {}
        acks: list[tuple[Op, dict[str, Any]]] = []
        idem_rows: list[tuple[str, str, str]] = []
        for op in batch:
            try:
                if op.idem:
                    row = self.full.execute("SELECT ack FROM idem WHERE passport=? AND k=?", op.idem).fetchone()
                    prior = row[0] if row else next((r[2] for r in idem_rows if r[:2] == op.idem), None)
                    if prior:
                        acks.append((op, {**json.loads(prior), "duplicate": True}))
                        continue
                ev, fl, ack = op.build(self)
            except PalaceError as e:
                op.fut.set_exception(e)
                continue
            events += ev
            files.update(fl)
            acks.append((op, ack))
            if op.idem:
                idem_rows.append((*op.idem, json.dumps(ack)))
        if not events:
            for op, ack in acks:
                op.fut.set_result(ack)
            return
        v.write_batch(files)  # a. bodies/records first (the F_FULLFSYNC in step b makes them durable)
        month = datetime.fromtimestamp(self.clock(), UTC).strftime("%Y-%m")
        v.append_lines(f"events/{month}.jsonl", [json.dumps(e, sort_keys=True) for e in events])  # b.
        touched: set[str] = set()
        with db.txn(self.full):  # c.
            for e in events:
                touched |= db.apply_event(self.full, v, e)
            for r in idem_rows:
                self.full.execute("INSERT OR IGNORE INTO idem VALUES(?,?,?)", r)
            db.set_meta(self.full, "applied_seq", events[-1]["seq"])
        with db.txn(self.open):  # projector runs before the ack: read-your-writes (decisions.md D-2)
            for i in touched:
                db.copy_item(self.full, self.open, i)
            db.set_meta(self.open, "applied_seq", events[-1]["seq"])
        for op, ack in acks:  # ack only after fsync (INV-2) and projection
            op.fut.set_result(ack)
        for cb in self.on_commit:
            cb(events)


def body_file(text: str) -> tuple[bytes, str]:
    if len(text.encode()) > MAX_BODY:
        raise PalaceError("TOO_LARGE", "That text is too long to store in one go.", f"max {MAX_BODY} bytes")
    b = text.encode()
    return b, sha256(b)
