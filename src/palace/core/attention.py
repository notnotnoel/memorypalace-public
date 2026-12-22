"""Attention math (design §8A): decay with a half-life, reset by real use. Times are unix seconds, h in days."""
import math

DAY = 86400.0
H0 = {"event": 7, "experience": 14, "fact": 30, "entity": 60, "belief": 90, "playbook": 90,
      "session_card": 14, "observation": 14, "handoff": 14, "page": 60}
H_MAX = 730.0
WEIGHTS = {"used": 1.0, "edited": 0.7, "open": 0.5, "ask_citation": 0.5, "evidence": 0.3, "surfaced": 0.0}  # being shown is not use: only an opened, cited or helpful record gains


def h0(kind: str) -> float:
    return float(H0.get(kind, 30))


def value(h: float, t_ref: float, now: float, pinned: bool = False) -> float:
    if pinned:
        return 1.0
    return 2.0 ** (-max(0.0, now - t_ref) / DAY / h)


def use(h: float, t_ref: float, now: float, w: float) -> tuple[float, float]:
    a0 = value(h, t_ref, now)
    a1 = a0 + w * (1 - a0)
    h1 = min(H_MAX, h * (1 + w * (1 - a0)))
    return h1, now - h1 * math.log2(1 / a1) * DAY if a1 > 0 else t_ref


def reject(h: float) -> float:
    return max(1.0, 0.7 * h)


def band(a: float) -> str:
    return "active" if a >= 0.5 else "fading" if a >= 0.1 else "dormant"


FADES = frozenset({"session_card", "observation"})  # only session logs lose rank with age; a fact or note never does


def multiplier(a: float, kind: str = "session_card") -> float:
    return 0.5 + 0.5 * a if kind in FADES else 1.0
