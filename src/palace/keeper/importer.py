"""Obsidian importer with a signed scope map (R0-5, R0-6). Unmapped = private. Identity by source id (relative path)."""
from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from palace.core.errors import PalaceError
from palace.core.ids import sha256
from palace.core.scope import PRIVATE, WORK, Passport, Restrictions
from palace.store.writer import Op

if TYPE_CHECKING:
    from palace.keeper.service import Palace

SCOPES = {"open": Restrictions(), "shared": Restrictions(), "private": PRIVATE, "work": WORK}
SKIP = "skip"  # scope = "skip": never imported
SKIP_DIRS = {".obsidian", ".trash", ".git"}
TAG = re.compile(r"(?:^|\s)#([A-Za-z][\w/\-]*)")


def load_map(path: Path) -> list[dict[str, str]]:
    rules = tomllib.loads(path.read_text()).get("rule", [])
    for r in rules:
        if (r.get("scope", "private") not in SCOPES and r.get("scope") != SKIP) or "room" not in r:
            raise PalaceError("BAD_MAP", f"Bad scope-map rule: {r}", "scope: open|shared|private|work; room required")
    return rules


def _tags(text: str) -> set[str]:
    fm = re.match(r"---\n(.*?)\n---\n", text, re.S)
    tags = set(TAG.findall(text))
    if fm:
        m = re.search(r"^tags:\s*(.*)$", fm.group(1), re.M)
        if m:
            tags |= {t.strip(" #[]\"'") for t in re.split(r"[,\s]+", m.group(1)) if t.strip(" #[]\"'")}
        for t in re.findall(r"^\s*-\s*#?([\w/\-]+)\s*$", fm.group(1), re.M):
            tags.add(t)
    return tags


def classify(rules: list[dict[str, str]], rel: str, text: str) -> tuple[str, Restrictions | None]:
    tags = _tags(text)
    for r in rules:
        if ("path" in r and rel.startswith(r["path"])) or ("tag" in r and r["tag"].lstrip("#") in tags):
            return r["room"], (SCOPES[r["scope"]] if r.get("scope") != SKIP else None)  # type: ignore[return-value]
    return "Unsorted", PRIVATE  # unmapped = private


def _notes(root: Path):
    for f in sorted(root.rglob("*.md")):
        rel = f.relative_to(root)
        if not any(part in SKIP_DIRS for part in rel.parts):
            yield str(rel), f


def check(vault_dir: Path, map_path: Path) -> dict[str, Any]:
    rules, rooms, open_n, tot = load_map(map_path), {}, 0, 0
    for rel, f in _notes(vault_dir):
        room, sc = classify(rules, rel, f.read_text(errors="replace"))
        if sc is None:
            continue
        k = f"{room} [{'open' if sc.is_open else 'restricted'}]"
        rooms[k] = rooms.get(k, 0) + 1
        tot += 1
        open_n += sc.is_open
    return {"notes": tot, "open": open_n, "open_share": round(open_n / tot, 3) if tot else 0.0, "by_room": rooms}


def sign(map_path: Path) -> str:
    sig = sha256(map_path.read_bytes())
    map_path.with_suffix(".sig").write_text(sig)
    return sig


def chunk(text: str, limit: int = 200_000) -> list[str]:
    """Split on line boundaries so every part fits the 256 KB body limit."""
    if len(text.encode()) <= limit:
        return [text]
    out, cur, size = [], [], 0
    for ln in text.splitlines(keepends=True):
        b = len(ln.encode())
        if size + b > limit and cur:
            out.append("".join(cur))
            cur, size = [], 0
        cur.append(ln[: limit // 2])  # a single monster line is cut, never dropped silently
        size += min(b, limit // 2)
    return out + ["".join(cur)]


def _ledger(P: Palace) -> dict[str, dict[str, Any]]:
    t = P.vault.read_text("imports/ledger.jsonl") or ""
    out: dict[str, dict[str, Any]] = {}
    for ln in t.splitlines():
        d = json.loads(ln)
        out.setdefault(d["source"], {}).update(d)
    return out


def import_notes(P: Palace, p: Passport, vault_dir: Path, map_path: Path) -> dict[str, int]:
    """Re-running creates 0 new records for unchanged notes; changed notes supersede their old version."""
    if not map_path.with_suffix(".sig").exists() or map_path.with_suffix(".sig").read_text() != sha256(map_path.read_bytes()):
        raise PalaceError("MAP_NOT_SIGNED", "The scope map is not signed (or changed since signing).", "run: palace import map --sign")
    rules, led, stat = load_map(map_path), _ledger(P), {"new": 0, "updated": 0, "unchanged": 0, "suppressed": 0}
    for rel0, f in _notes(vault_dir):
        full = f.read_text(errors="replace")
        if not full.strip():
            continue
        parts = chunk(full)
        for n, text in enumerate(parts):
            rel = rel0 if len(parts) == 1 else f"{rel0}#{n + 1}"
            h, prev = sha256(text), led.get(rel, {})
            if prev.get("suppressed") or P.vault.is_forgotten(rel):
                stat["suppressed"] += 1
                continue
            if prev.get("hash") == h:
                stat["unchanged"] += 1
                continue
            room, sc = classify(rules, rel0, full)
            if sc is None:
                stat["suppressed"] += 1
                continue
            from palace.keeper.scrub import redact_secrets
            ack = P.retain(p, redact_secrets(text), room=room, scope=sc, source_id=rel, seed_ts=f.stat().st_mtime, idem=f"import:{rel}:{h[:16]}")
            P.vault.append_lines("imports/ledger.jsonl", [json.dumps({"source": rel, "ulid": ack["event_id"], "hash": h})])
            if prev.get("ulid"):
                old = prev["ulid"]
                P.writer.submit(Op(lambda w, old=old, ack=ack: ([w.new_event("status_changed", target=old, status="superseded", author=p.agent,
                                                                             scope=ack["scope"])], {}, {}))).result(timeout=30)
                stat["updated"] += 1
            else:
                stat["new"] += 1
    return stat

