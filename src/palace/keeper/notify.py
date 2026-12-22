"""Telegram notify (R2-20): counts and a link only, never content. Chat-id allowlist. Goes out through the egress proxy."""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from palace.keeper.service import Palace


def pending_count(P: Palace) -> int:
    from palace.keeper import review
    n = review.needs_you(P)
    return len(n["access"]) + len(n["proposals"]) + len(n["drafts"]) + len(n["held"]) + len(n["dead"]) + len(n["alerts"])


def notify(P: Palace, post: Callable[[str, dict[str, Any], str | None], dict[str, Any]], base_url: str = "http://127.0.0.1:7710") -> int:
    """Send at most one message a day, and only if the count changed. Returns messages sent."""
    cfg = P.config().get("telegram", {})
    chats, egress = [str(c) for c in cfg.get("chat_ids", [])], cfg.get("egress_url")
    if not chats or not egress:
        return 0
    n = pending_count(P)
    day = __import__("time").strftime("%Y-%m-%d", __import__("time").gmtime(P.clock()))
    key = f"{day}:{n}"
    if n == 0 or (P.home / "notify.state").exists() and (P.home / "notify.state").read_text() == key:
        return 0
    secret = (P.home / "vault" / "secrets" / "egress.secret").read_text().strip() if (P.home / "vault" / "secrets" / "egress.secret").exists() else None
    sent = 0
    for chat in chats:  # allowlist: only configured chat ids ever receive anything
        post(f"{egress}/forward", {"host": "api.telegram.org", "path": "/sendMessage",
                                   "json_body": {"chat_id": chat, "text": f"{n} item{'s' if n != 1 else ''} need you. {base_url}/review"}}, secret)
        sent += 1
    (P.home / "notify.state").write_text(key)
    return sent
