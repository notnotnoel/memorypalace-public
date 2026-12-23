"""Sealed records (R2-04): age-encrypted in the CLI to the owner's recipient; title included. The daemon holds no identity,
the index holds id and date only (db.apply_event blanks sealed text), and there are no Keeper jobs for them."""
from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pyrage

from palace.core.errors import PalaceError, not_found
from palace.core.scope import Restrictions
from palace.store.vault import Vault
from palace.store.writer import Op, Writer

if TYPE_CHECKING:
    from palace.keeper.service import Palace

_age: Any = pyrage  # pyrage ships no type stubs for its submodules
OWNER_DIR = Path.home() / ".palace-owner"  # NOT inside the vault or the daemon's reach in production (owner device)
SEALED = Restrictions(flags=frozenset({"sealed", "private", "local_only"}))


def keygen(dir_: Path = OWNER_DIR, name: str = "age") -> str:
    dir_.mkdir(parents=True, exist_ok=True, mode=0o700)
    idf = dir_ / f"{name}-identity.txt"
    if not idf.exists():
        ident = _age.x25519.Identity.generate()
        idf.write_text(str(ident))
        idf.chmod(0o600)
        (dir_ / f"{name}-recipient.txt").write_text(str(ident.to_public()))
    return (dir_ / f"{name}-recipient.txt").read_text().strip()


def encrypt(title: str, text: str, recipient: str) -> str:
    """Runs in the CLI. Returns base64 ciphertext of {"title","text"}."""
    ct = _age.encrypt(json.dumps({"title": title, "text": text}).encode(), [_age.x25519.Recipient.from_str(recipient)])
    return base64.b64encode(ct).decode()


def store(P: Palace, step: str | None, ciphertext_b64: str, room: str) -> dict[str, Any]:
    P.gate.require_stepup(step)
    if len(ciphertext_b64) > 512_000:
        raise PalaceError("TOO_LARGE", "Sealed item is too large.")

    def build(w: Writer):
        ev = w.new_event("record_written", rtype="sealed", room=room, author="owner", scope={"flags": sorted(SEALED.flags), "rooms": []}, sources=[])
        path = w.vault.record_path("sealed", ev["ulid"])
        data = Vault.dump_record({"id": ev["ulid"], "rtype": "sealed", "author": "owner", "sources": [], "meta": {}}, ciphertext_b64)
        from palace.core.ids import sha256
        ev["body_hash"] = sha256(data)
        return [ev], {path: data}, {"sealed_id": ev["ulid"]}

    return P.writer.submit(Op(build)).result(timeout=30)


def decrypt(P: Palace, id_: str, identity_file: Path | None = None) -> dict[str, str]:
    """Owner device only: needs the age identity, which the daemon never has."""
    raw = P.vault.read_text(P.vault.record_path("sealed", id_))
    if raw is None:
        raise not_found()
    _, body = Vault.load_record(raw)
    ident = _age.x25519.Identity.from_str((identity_file or OWNER_DIR / "age-identity.txt").read_text().strip())
    return json.loads(_age.decrypt(base64.b64decode(body.strip()), [ident]))
