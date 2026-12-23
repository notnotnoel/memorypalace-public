"""Backups (design §11). restic when installed (encrypted, hourly/nightly, --keep-within 35d); otherwise a tar.
The tar is encrypted when config.toml has `backup_recipient` (the public half of the backup key; the private half is not needed here and must not stay
on this machine). Without it the tar is NOT encrypted: keep it on an encrypted disk. Manifest records the seq cut; the forget ledger is pushed on every forget."""
from __future__ import annotations

import json
import shutil
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pyrage

from palace.core.errors import PalaceError, invalid

if TYPE_CHECKING:
    from palace.keeper.service import Palace

_age: Any = pyrage  # pyrage ships no type stubs for its submodules
EXTRAS = ("config.toml", "scope-map.toml", "scope-map.sig")  # settings outside the vault; not the agent tokens, which are made again


def _has_restic() -> bool:
    return shutil.which("restic") is not None


def backup(P: Palace, dest: Path, keep_days: int = 35, also_for: str | None = None) -> dict[str, Any]:
    """also_for: one more public key that can open this backup (the drill proves an encrypted backup with a key that it throws away)."""
    rcpt = P.config().get("backup_recipient")
    try:
        keys = [_age.x25519.Recipient.from_str(k) for k in (rcpt, also_for) if k] if rcpt else []
    except _age.RecipientError:  # never fall back to a plain backup because of a typing error
        raise invalid("backup_recipient in config.toml is not a valid public key.") from None
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    P.attn.flush(wait=True)
    seq = P.writer.seq
    man = {"seq": seq, "when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(P.clock())), "records": P.health()["records"]}
    P.vault.write_atomic("manifest.json", json.dumps({"schema": 1, **man}).encode())
    if _has_restic() and not keys:
        r = subprocess.run(["restic", "-r", str(dest), "backup", str(P.vault.root), "--tag", f"seq{seq}"], capture_output=True, text=True)
        if r.returncode:
            raise PalaceError("BACKUP_FAILED", "restic backup failed.", "check the repository and RESTIC_PASSWORD")
        subprocess.run(["restic", "-r", str(dest), "forget", "--keep-within", f"{keep_days}d", "--prune"], capture_output=True)
        kind = "restic"
    else:
        name = dest / f"vault-seq{seq}.tar.gz{'.age' if keys else ''}"
        with tempfile.TemporaryDirectory(dir=P.home, prefix=".backup-") as tmp:  # the plain tar never touches dest, which can be a synced folder
            tar = Path(tmp) / "vault.tar.gz"
            with tarfile.open(tar, "w:gz") as t:
                t.add(P.vault.root, arcname="vault")
                for x in EXTRAS:
                    if (P.home / x).exists():
                        t.add(P.home / x, arcname=x)
            if keys:
                _age.encrypt_file(str(tar), str(tar) + ".age", keys)
                tar = Path(str(tar) + ".age")
            tar.chmod(0o600)
            part = name.with_name(name.name + ".part")
            shutil.copy2(tar, part)
            part.replace(name)
        kind = "tar, encrypted" if keys else "tar (unencrypted fallback)"
    push_ledger(P, dest)
    (dest / "manifest.json").write_text(json.dumps(man))
    return {"kind": kind, **man}


def folder(P: Palace) -> Path | None:
    """Where the owner's backups go: the set folder, else iCloud Drive, but there only if they are encrypted."""
    if P.config().get("backup_dest"):
        return Path(P.config()["backup_dest"]).expanduser()
    cloud = Path.home() / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
    return cloud / "MemoryPalace Backup" if P.config().get("backup_recipient") and cloud.is_dir() else None


def by_owner(P: Palace, step: str | None, check: bool = False) -> dict[str, Any]:
    """The dashboard buttons: back up now, or back up and prove that the copy can be restored."""
    P.gate.require_stepup(step)
    dest = folder(P)
    if dest is None:
        raise invalid("No backup folder is set, and backups are not encrypted yet.")
    if not check:
        return backup(P, dest)
    with tempfile.TemporaryDirectory(prefix="palace-check-") as tmp:  # the restored copy is readable text: never leave it
        return drill(P, dest, Path(tmp) / "restore")


def push_ledger(P: Palace, dest: Path | None = None) -> None:
    """Forget ledger goes to the backup disk on every forget so an old archive can never resurrect forgotten data."""
    d = dest or (Path(P.config()["backup_dest"]) if P.config().get("backup_dest") else None)
    f = P.vault.p("forget.ledger")
    if d and f.exists():
        Path(d).mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, Path(d) / "forget.ledger")


def restore(src: Path, to: Path, key: str | None = None) -> Path:
    src, to = Path(src), Path(to)
    if to.exists() and any(to.iterdir()):
        raise invalid("Restore target must be empty.")
    arc = sorted([*src.glob("vault-seq*.tar.gz"), *src.glob("vault-seq*.tar.gz.age")], key=lambda p: int(p.stem.split("seq")[1].split(".")[0]))
    locked = bool(arc) and arc[-1].suffix == ".age"
    if locked and not key:
        raise invalid("This backup is encrypted. Give the backup key (it starts with AGE-SECRET-KEY).")
    to.mkdir(parents=True, exist_ok=True)
    if arc:
        with tempfile.TemporaryDirectory(dir=to, prefix=".restore-") as tmp:
            tar = arc[-1]
            if locked:
                tar = Path(tmp) / "vault.tar.gz"
                try:
                    _age.decrypt_file(str(arc[-1]), str(tar), [_age.x25519.Identity.from_str(str(key).strip())])
                except (_age.IdentityError, _age.DecryptError):
                    raise invalid("That key does not open this backup.") from None
            with tarfile.open(tar) as t:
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
    once = _age.x25519.Identity.generate()
    m = backup(P, dest, also_for=str(once.to_public()))
    vault = restore(dest, scratch, str(once))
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
    scratch = Path(tempfile.mkdtemp(prefix="palace-drill-")) / "restore"
    try:
        return drill(P, Path(dest), scratch)
    except Exception as e:  # a crashed drill is a failed drill
        rep = {"ok": False, "when": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "detail": f"drill crashed: {type(e).__name__}"}
        (P.home / "reports").mkdir(exist_ok=True)
        f.write_text(json.dumps(rep))
        return rep
