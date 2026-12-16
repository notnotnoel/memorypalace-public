"""Golden-set tooling (R1-28): {"query","relevant":["source/path.md" or "text snippet"],"split":"dev|held"} per line.
Reports recall@10 per passport class and the share of queries answerable at open-tier clearance (Gate A floor >= 60%)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from palace.core.scope import Passport
from palace.keeper import owner

if TYPE_CHECKING:
    from palace.keeper.service import Palace


def _hits(P: Palace, p: Passport, q: str, k: int = 10) -> list[dict[str, Any]]:
    r = P.recall(p, q, budget_tokens=6000)
    return r["items"][:k]


def _matches(P: Palace, item_id: str, rel: list[str]) -> bool:
    with P.pools.full().conn() as c:
        row = c.execute("SELECT text, source_id FROM items WHERE id=?", (item_id,)).fetchone()
        if row is None:
            return False
        srcs = [row["source_id"] or ""]
        for s in json.loads(c.execute("SELECT sources FROM items WHERE id=?", (item_id,)).fetchone()[0]):
            r2 = c.execute("SELECT source_id FROM items WHERE id=?", (s,)).fetchone()
            srcs.append((r2[0] if r2 else "") or "")
    return any(x and (x in srcs or x.lower() in row["text"].lower()) for x in rel)


def report(P: Palace, cases_path: Path, open_p: Passport, full_p: Passport | None = None) -> dict[str, Any]:
    cases = [json.loads(x) for x in cases_path.read_text().splitlines() if x.strip()]
    full_p = full_p or owner.owner_passport()
    out: dict[str, Any] = {"queries": len(cases)}
    for split in ("dev", "held", "all"):
        sub = [c for c in cases if split == "all" or c.get("split", "dev") == split]
        if not sub:
            continue
        row: dict[str, Any] = {"n": len(sub)}
        for name, p in (("open", open_p), ("full", full_p)):
            ok = sum(any(_matches(P, h["id"], c["relevant"]) for h in _hits(P, p, c["query"])) for c in sub)
            row[f"{name}_recall@10"] = round(ok / len(sub), 3)
        row["answerable_at_open_tier"] = row["open_recall@10"]
        row["clearance_loss_pts"] = round((row["full_recall@10"] - row["open_recall@10"]) * 100, 1)
        out[split] = row
    return out
