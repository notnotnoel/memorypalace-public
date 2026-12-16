"""The vault: files are the truth (INV-1). Event log = metadata only; bodies/records immutable."""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from palace.core.errors import StartupError

SCHEMA = 1
DIRS = ("events", "events/bulk", "bodies", "records", "blobs", "charters", "attention",
        "sessions/raw", "keeper/prompts", "imports", "secrets")


def full_fsync(fd: int) -> None:
    """F_FULLFSYNC on macOS (plain fsync does not reach the platter); fsync elsewhere."""
    if sys.platform == "darwin":
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)
    else:
        os.fsync(fd)


def _sync_dir(p: Path) -> None:
    fd = os.open(p, os.O_RDONLY)
    try:
        full_fsync(fd)
    finally:
        os.close(fd)


class Vault:
    def __init__(self, root: Path):
        self.root = Path(root)
        for d in DIRS:
            (self.root / d).mkdir(parents=True, exist_ok=True)
        self.root.chmod(0o700)
        (self.root / "secrets").chmod(0o700)
        if not (self.root / "manifest.json").exists():
            self.write_atomic("manifest.json", json.dumps({"schema": SCHEMA}).encode())
        key = self.root / "secrets" / "forget.key"
        if not key.exists():
            fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            os.write(fd, os.urandom(32))
            os.close(fd)
        self._key = key.read_bytes()
        self._forgotten: set[str] | None = None

    # ---- paths
    def p(self, rel: str) -> Path:
        return self.root / rel

    @property
    def index_dir(self) -> Path:
        d = self.root.parent / "index"  # disposable, outside the precious vault
        d.mkdir(exist_ok=True)
        return d

    # ---- durable writes
    def write_batch(self, files: dict[str, bytes]) -> None:
        """Group commit helper: cheap fsync per file, one directory sync per folder. The caller's F_FULLFSYNC of the
        event-log append (next step) flushes the drive cache for all of it, so one real flush covers the whole batch."""
        dirs: set[Path] = set()
        for rel, data in files.items():
            dst = self.p(rel)
            dst.parent.mkdir(parents=True, exist_ok=True)
            tmp = dst.with_name(dst.name + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, data)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.rename(tmp, dst)
            dirs.add(dst.parent)
        for d in dirs:
            fd = os.open(d, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def write_atomic(self, rel: str, data: bytes) -> None:
        dst = self.p(rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_name(dst.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, data)
            full_fsync(fd)
        finally:
            os.close(fd)
        os.rename(tmp, dst)
        _sync_dir(dst.parent)

    def append_lines(self, rel: str, lines: list[str]) -> None:
        dst = self.p(rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, "".join(line + "\n" for line in lines).encode())
            full_fsync(fd)
        finally:
            os.close(fd)

    def append_bytes(self, rel: str, data: bytes, sync: bool = True) -> None:
        dst = self.p(rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, data)
            if sync:
                full_fsync(fd)
        finally:
            os.close(fd)

    def fsync_path(self, rel: str) -> None:
        f = self.p(rel)
        if f.exists():
            fd = os.open(f, os.O_RDONLY)
            try:
                full_fsync(fd)
            finally:
                os.close(fd)

    def body_path(self, ulid: str) -> str:
        return f"bodies/{ulid}"

    def record_path(self, rtype: str, ulid: str) -> str:
        return f"records/{rtype}/{ulid}.md"

    def read_text(self, rel: str) -> str | None:
        p = self.p(rel)
        return p.read_text() if p.exists() else None

    # ---- event log
    def _event_files(self) -> list[Path]:
        ev = self.root / "events"
        return sorted(ev.glob("*.jsonl")) + sorted((ev / "bulk").glob("*.jsonl"))

    def repair_torn_tail(self) -> bool:
        """Only the last line of the newest live file may be partial: truncate it (design §5.2)."""
        files = sorted((self.root / "events").glob("*.jsonl"))
        if not files:
            return False
        f = files[-1]
        data = f.read_bytes()
        body = data[:-1] if data.endswith(b"\n") else data
        cut = body.rfind(b"\n") + 1
        try:
            if body:
                json.loads(body[cut:])
            if data.endswith(b"\n") or not body:
                return False
            with open(f, "ab") as fh:  # complete line, only the newline was lost
                fh.write(b"\n")
                full_fsync(fh.fileno())
            return True
        except ValueError:
            pass
        with open(f, "r+b") as fh:
            fh.truncate(cut)
            full_fsync(fh.fileno())
        return True

    def events(self, after: int = 0) -> Iterator[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for f in self._event_files():
            for i, line in enumerate(f.read_text().splitlines()):
                if not line.strip():
                    continue
                try:
                    ev = json.loads(line)
                except ValueError as e:
                    raise StartupError(f"malformed event line {f.name}:{i + 1}") from e
                if ev["seq"] > after:
                    rows.append(ev)
        rows.sort(key=lambda e: e["seq"])
        yield from rows

    def max_seq(self) -> int:
        return max((e["seq"] for e in self.events()), default=0)

    # ---- forget ledger (HMAC keyed; never deleted; applied first on every replay)
    def hmac(self, ident: str) -> str:
        return hmac.new(self._key, ident.encode(), hashlib.sha256).hexdigest()

    def forgotten_set(self) -> set[str]:
        if self._forgotten is None:
            t = self.read_text("forget.ledger") or ""
            self._forgotten = {ln.split("\t")[0] for ln in t.splitlines() if ln}
        return self._forgotten

    def is_forgotten(self, *ids: str | None) -> bool:
        s = self.forgotten_set()
        return any(i and self.hmac(i) in s for i in ids)

    def ledger_add(self, ident: str, source_id: str | None, date: str) -> None:
        hs = [self.hmac(ident)] + ([self.hmac(source_id)] if source_id else [])
        self.append_lines("forget.ledger", [f"{h}\t{date}" for h in hs])
        self.forgotten_set().update(hs)

    def delete_files_for(self, ident: str) -> None:
        """Remove a forgotten id's body and record files (all versions)."""
        b = self.p(self.body_path(ident))
        if b.exists():
            b.unlink()
        for f in (self.root / "records").glob(f"*/{ident}.md"):
            f.unlink()

    def sweep_forgotten(self) -> None:
        """Crash between ledger and file deletion: finish the job at start-up."""
        for ev in self.events():
            if ev["type"] in ("retain", "record_written") and self.is_forgotten(ev["ulid"], ev.get("source_id")):
                self.delete_files_for(ev["ulid"])

    # ---- front matter: `key: <json>` per line (valid YAML, parseable with stdlib alone)
    @staticmethod
    def dump_record(meta: dict[str, Any], body: str) -> bytes:
        fm = "".join(f"{k}: {json.dumps(v, sort_keys=True)}\n" for k, v in sorted(meta.items()))
        return f"---\n{fm}---\n{body}".encode()

    @staticmethod
    def load_record(text: str) -> tuple[dict[str, Any], str]:
        _, fm, body = text.split("---\n", 2)
        meta = {}
        for ln in fm.splitlines():
            k, v = ln.split(": ", 1)
            meta[k] = json.loads(v)
        return meta, body
