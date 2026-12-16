"""Backups (design §11). restic when installed (encrypted, hourly/nightly, --keep-within 35d); otherwise a tar fallback.
The fallback is NOT encrypted: keep it on an encrypted disk. Manifest records the seq cut; the forget ledger is pushed on every forget."""
from __future__ import annotations

import json
import shutil
import subprocess
import tarfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from palace.core.errors import PalaceError, invalid

if TYPE_CHECKING:
    from palace.keeper.service import Palace


def _has_restic() -> bool:
    return shutil.which("restic") is not None


def backup(P: Palace, dest: Path, keep_days: int = 35) -> dict[str, Any]:
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    P.attn.flush(wait=True)
    seq = P.writer.seq
    man = {"seq": seq, "when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(P.clock())), "records": P.health()["records"]}
    P.vault.write_atomic("manifest.json", json.dumps({"schema": 1, **man}).encode())
    if _has_restic():
        r = subprocess.run(["restic", "-r", str(dest), "backup", str(P.vault.root), "--tag", f"seq{seq}"], capture_output=True, text=True)
        if r.returncode:
            raise PalaceError("BACKUP_FAILED", "restic backup failed.", "check the repository and RESTIC_PASSWORD")
        subprocess.run(["restic", "-r", str(dest), "forget", "--keep-within", f"{keep_days}d", "--prune"], capture_output=True)
        kind = "restic"
    else:
        name = dest / f"vault-seq{seq}.tar.gz"
        with tarfile.open(name, "w:gz") as t:
            t.add(P.vault.root, arcname="vault")
        name.chmod(0o600)
        kind = "tar (unencrypted fallback)"
    push_ledger(P, dest)
    (dest / "manifest.json").write_text(json.dumps(man))
    return {"kind": kind, **man}


def push_ledger(P: Palace, dest: Path | None = None) -> None:
    """Forget ledger goes to the backup disk on every forget so an old archive can never resurrect forgotten data."""
    d = dest or (Path(P.config()["backup_dest"]) if P.config().get("backup_dest") else None)
    f = P.vault.p("forget.ledger")
    if d and f.exists():
        Path(d).mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, Path(d) / "forget.ledger")


def restore(src: Path, to: Path) -> Path:
    src, to = Path(src), Path(to)
    if to.exists() and any(to.iterdir()):
        raise invalid("Restore target must be empty.")
    to.mkdir(parents=True, exist_ok=True)
    arc = sorted(src.glob("vault-seq*.tar.gz"), key=lambda p: int(p.stem.split("seq")[1].split(".")[0]))
    if arc:
        with tarfile.open(arc[-1]) as t:
            t.extractall(to, filter="data")
    elif _has_restic():
        subprocess.run(["restic", "-r", str(src), "restore", "latest", "--target", str(to)], check=True, capture_output=True)
        found = list(to.rglob("manifest.json"))
        if found and found[0].parent.name != "vault":
            (to / "vault").mkdir(exist_ok=True)
            for x in found[0].parent.iterdir():
                shutil.move(str(x), to / "vault" / x.name)
    else:
        raise PalaceError("NO_BACKUP", "No backup found there.")
    ledger = src / "forget.ledger"  # pushed ledger may be newer than the archive: merge it before anything is rebuilt
    if ledger.exists():
        mine = to / "vault" / "forget.ledger"
        have = set(mine.read_text().splitlines()) if mine.exists() else set()
        new = [ln for ln in ledger.read_text().splitlines() if ln and ln not in have]
        if new:
            with open(mine, "a") as fh:
                fh.write("\n".join(new) + "\n")
    return to / "vault"


def drill(P: Palace, dest: Path, scratch: Path) -> dict[str, Any]:
    """Backup -> restore to scratch -> ledger applied -> rebuild -> verify -> report (shown on the dashboard)."""
    from palace.keeper import owner
    from palace.keeper.service import Palace as Pal
    m = backup(P, dest)
    vault = restore(dest, scratch)
    Q = Pal(vault.parent, clock=P.clock, embed=False)
    try:
        owner.rebuild(Q)
        bad = owner.verify(Q)
        n = Q.health()["records"]
        ok = not bad and n == m["records"]
        rep = {"ok": ok, "when": m["when"], "detail": f"{n} of {m['records']} records restored at seq {m['seq']}; {len(bad)} problem(s)."}
    finally:
        Q.close()
    out = P.home / "reports"
    out.mkdir(exist_ok=True)
    (out / "drill.json").write_text(json.dumps(rep))
    return rep


def auto_drill(P: Palace, every_days: int = 30) -> dict[str, Any] | None:
    """R2-19: monthly automated drill when a backup destination is configured. A failure becomes a 'Needs you' alert (service.alerts)."""
    dest = P.config().get("backup_dest")
    if not dest:
        return None
    f = P.home / "reports" / "drill.json"
    if f.exists() and time.time() - f.stat().st_mtime < every_days * 86400:
        return None
    import tempfile
    scratch = Path(tempfile.mkdtemp(prefix="palace-drill-")) / "restore"
    try:
        return drill(P, Path(dest), scratch)
    except Exception as e:  # a crashed drill is a failed drill
        rep = {"ok": False, "when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "detail": f"drill crashed: {type(e).__name__}"}
        (P.home / "reports").mkdir(exist_ok=True)
        f.write_text(json.dumps(rep))
        return rep
