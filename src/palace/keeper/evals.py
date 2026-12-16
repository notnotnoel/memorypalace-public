"""Clerk eval (R1-06 gate: precision >= 0.85 on the 50-event set). Dev check: `palace eval-clerk cases.jsonl` with {"note","facts":[...]} lines."""
from __future__ import annotations

import json
import re
from pathlib import Path

from palace.keeper.clerk import PROMPT, ClerkOut
from palace.keeper.router import Router

_STOP = {"the", "a", "an", "i", "to", "of", "and", "is", "it", "my", "for", "in", "on", "that", "with", "we", "ve", "m", "s", "has", "have", "been"}


def _w(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if w not in _STOP}


def supported(fact: str, gold: list[str], thr: float = 0.5) -> bool:
    f = _w(fact)
    return any(f and g and len(f & g) / len(f | g) >= thr for g in map(_w, gold))


def clerk_precision(router: Router, cases: list[dict[str, object]], prompt: str | None = None) -> dict[str, float]:
    ok = tot = parked = 0
    for c in cases:
        out = router.structured(prompt or PROMPT, str(c["note"]), ClerkOut)
        if not isinstance(out, ClerkOut):
            parked += 1
            continue
        for f in out.facts:
            tot += 1
            ok += supported(f.text, [str(x) for x in c["facts"]])  # type: ignore[union-attr]
    return {"precision": round(ok / tot, 3) if tot else 0.0, "facts": tot, "parked": parked, "cases": len(cases)}


def load(path: Path) -> list[dict[str, object]]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
