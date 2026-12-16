"""Palace Passport export/import (R3-02): the whole vault per the spec, portable, plus adapters to other memory products.
Adapter formats are best-effort from public docs (none of those products is installed here): each importer tolerates missing fields."""
from __future__ import annotations

import hashlib
import json
import time
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from palace.core.errors import invalid
from palace.core.scope import PRIVATE, Passport, Restrictions

if TYPE_CHECKING:
    from palace.keeper.service import Palace

INCLUDE = ("manifest.json", "events", "bodies", "records", "attention", "charters", "imports", "forget.ledger", "you-card.md", "keeper", "bus")


def export_passport(P: Palace, step: str | None, dest: Path) -> dict[str, Any]:
    """Step-up. Writes ONE zip with the whole vault (not the disposable indexes, not session spools, not tokens/TOTP). Plaintext: warn."""
    P.gate.require_stepup(step)
    P.attn.flush(wait=True)
    dest = Path(dest)
    if str(dest.resolve()).startswith(str(P.vault.root.resolve())):
        raise invalid("Export path must be outside the vault.")
    sums: dict[str, str] = {}
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        for top in INCLUDE:
            base = P.vault.root / top
            files = [base] if base.is_file() else sorted(base.rglob("*")) if base.exists() else []
            for f in files:
                if f.is_file() and not f.name.endswith(".tmp"):
                    rel = str(f.relative_to(P.vault.root))
                    z.write(f, rel)
                    sums[rel] = hashlib.sha256(f.read_bytes()).hexdigest()
        z.write(P.vault.root / "secrets" / "forget.key", "secrets/forget.key")  # the ledger is only meaningful with its key
        meta = {"format": "palace-passport", "spec": "contracts/vault/SPEC.md", "schema": 1, "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(P.clock())),
                "seq": P.writer.seq, "files": len(sums), "sha256": sums}
        z.writestr("PASSPORT.json", json.dumps(meta, indent=1))
    return {"path": str(dest), "files": len(sums), "seq": meta["seq"], "warning": "Plaintext, including your private memories and the forget key. Delete it when done."}


def import_passport(src: Path, home: Path) -> Path:
    """Unpack into an EMPTY home, verifying every checksum. Start the Palace on it, then `palace rebuild`."""
    home = Path(home)
    if home.exists() and any(home.iterdir()):
        raise invalid("Target must be empty.")
    with zipfile.ZipFile(src) as z:
        meta = json.loads(z.read("PASSPORT.json"))
        if meta.get("format") != "palace-passport":
            raise invalid("Not a Palace passport file.")
        for rel, sha in meta["sha256"].items():
            if hashlib.sha256(z.read(rel)).hexdigest() != sha:
                raise invalid(f"Checksum mismatch: {rel}")
        (home / "vault").mkdir(parents=True)
        for n in z.namelist():
            if n != "PASSPORT.json" and not n.endswith("/") and ".." not in n and not n.startswith("/"):
                out = home / "vault" / n
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(z.read(n))
    (home / "vault" / "secrets").chmod(0o700)
    return home


# ------------------------------------------------------------------ adapters: other memory products <-> Palace
def _items(P: Palace) -> list[dict[str, Any]]:
    with P.pools.full().conn() as c:
        return [dict(r) for r in c.execute("SELECT id,kind,room,text,recorded,flags FROM items WHERE kind IN ('event','fact','experience','belief','playbook') AND status='active' ORDER BY recorded")]


def export_adapter(P: Palace, step: str | None, name: str, dest: Path) -> dict[str, Any]:
    P.gate.require_stepup(step)
    rows = _items(P)
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
    if name == "mem0":
        data: Any = [{"id": r["id"], "memory": r["text"], "metadata": {"room": r["room"], "kind": r["kind"]}, "created_at": iso(r["recorded"])} for r in rows]
    elif name == "zep":
        data = [{"uuid": r["id"], "fact": r["text"], "created_at": iso(r["recorded"]), "valid_at": iso(r["recorded"])} for r in rows]
    elif name == "hindsight":
        data = {"memories": [{"id": r["id"], "content": r["text"], "type": r["kind"], "created_at": iso(r["recorded"]), "tags": [r["room"]]} for r in rows]}
    elif name == "letta":
        data = {"memory_blocks": [{"label": r["room"] or "memory", "value": r["text"], "id": r["id"]} for r in rows]}
    else:
        raise invalid("Unknown adapter.", "mem0 | zep | hindsight | letta")
    Path(dest).write_text(json.dumps(data, indent=1))
    return {"adapter": name, "records": len(rows), "path": str(dest), "warning": "Plaintext export."}


def _norm(name: str, data: Any) -> list[tuple[str, str, str]]:
    """-> [(external id, text, room)]"""
    out: list[tuple[str, str, str]] = []
    if name == "mem0":
        out = [(str(d.get("id")), d.get("memory", ""), (d.get("metadata") or {}).get("room", "Imported/mem0")) for d in (data if isinstance(data, list) else data.get("results", data.get("memories", [])))]
    elif name == "zep":
        out = [(str(d.get("uuid")), d.get("fact", ""), "Imported/zep") for d in (data if isinstance(data, list) else data.get("facts", []))]
    elif name == "hindsight":
        out = [(str(d.get("id")), d.get("content", ""), (d.get("tags") or ["Imported/hindsight"])[0]) for d in data.get("memories", [])]
    elif name == "letta":
        out = [(str(d.get("id") or hashlib.sha256(d.get("value", "").encode()).hexdigest()[:16]), d.get("value", ""), d.get("label", "Imported/letta")) for d in data.get("memory_blocks", [])]
    elif name == "chatgpt":  # a list of memory strings, or {"memories":[{"content":..}]}
        items = data if isinstance(data, list) else data.get("memories", [])
        out = [(hashlib.sha256(str(x).encode()).hexdigest()[:16], x if isinstance(x, str) else x.get("content", x.get("text", "")), "Imported/chatgpt") for x in items]
    elif name == "claude":  # markdown bullets or {"memories":[...]}
        items = [ln[2:].strip() for ln in data.splitlines() if ln.startswith("- ")] if isinstance(data, str) else [x if isinstance(x, str) else x.get("text", "") for x in data.get("memories", [])]
        out = [(hashlib.sha256(x.encode()).hexdigest()[:16], x, "Imported/claude") for x in items]
    else:
        raise invalid("Unknown adapter.", "mem0 | zep | hindsight | letta | chatgpt | claude")
    return [(i, t, r) for i, t, r in out if t.strip()]


def import_adapter(P: Palace, p: Passport, name: str, src: Path, scope: Restrictions = PRIVATE) -> dict[str, int]:
    """Imported memories are PRIVATE unless the owner says otherwise: foreign data is unreviewed."""
    raw = Path(src).read_text()
    data: Any = raw if name == "claude" and not raw.lstrip().startswith(("{", "[")) else json.loads(raw)
    n = 0
    for ext, text, room in _norm(name, data):
        P.retain(p, text, room=room, scope=scope, idem=f"import:{name}:{ext}", source_id=f"{name}:{ext}")
        n += 1
    return {"imported": n}
