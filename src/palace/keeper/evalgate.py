"""Eval gate (R2-09): a model or prompt change goes live only if its score does not drop. Rollback restores the previous one."""
from __future__ import annotations

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from palace.core.errors import PalaceError

if TYPE_CHECKING:
    from palace.keeper.service import Palace

FILE = "keeper/active.json"


def _load(P: Palace) -> dict[str, Any]:
    t = P.vault.read_text(FILE)
    return json.loads(t) if t else {}


def active_prompt(P: Palace, role: str, default: str) -> str:
    a = _load(P).get(role)
    if a:
        t = P.vault.read_text(f"keeper/prompts/{role}/{a['version']}.md")
        if t:
            return t
    return default


def promote(P: Palace, role: str, version: str, prompt: str, score: Callable[[str], float], tolerance: float = 0.0) -> dict[str, Any]:
    """score(prompt) -> float on the role's eval set. Refused if it drops below the active score minus tolerance."""
    cur = _load(P)
    old = cur.get(role)
    new_score = float(score(prompt))
    if old and new_score < old["score"] - tolerance:
        raise PalaceError("EVAL_FAILED", f"{role} {version} scores {new_score:.3f}, below the active {old['score']:.3f}. Not promoted.",
                          "improve the prompt or model, then try again")
    P.vault.write_atomic(f"keeper/prompts/{role}/{version}.md", prompt.encode())
    hist = (old or {}).get("history", []) + ([{"version": old["version"], "score": old["score"]}] if old else [])
    cur[role] = {"version": version, "score": new_score, "history": hist}
    P.vault.write_atomic(FILE, json.dumps(cur, indent=1).encode())
    return cur[role]


def rollback(P: Palace, role: str) -> dict[str, Any]:
    cur = _load(P)
    a = cur.get(role)
    if not a or not a["history"]:
        raise PalaceError("NOTHING_TO_ROLL_BACK", "There is no earlier version.")
    prev = a["history"].pop()
    cur[role] = {"version": prev["version"], "score": prev["score"], "history": a["history"]}
    P.vault.write_atomic(FILE, json.dumps(cur, indent=1).encode())
    return cur[role]
