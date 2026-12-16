"""Token budgets (design §8.2): pack the reply as serialised, 3.0 chars/token, fill to 90%."""
import json
from typing import Any

CHARS_PER_TOKEN = 3.0
FILL = 0.9
CURSOR_RESERVE = 45  # room for next_cursor, added by the caller


def tokens(obj: Any) -> int:
    s = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    return int(len(s) / CHARS_PER_TOKEN) + 1


def pack(items: list[dict[str, Any]], budget_tokens: int, frame: dict[str, Any]) -> dict[str, Any]:
    """Add whole items while the full serialised reply stays within budget; fill to 90% (never into the cursor reserve)."""
    cap = min(int(budget_tokens * FILL), budget_tokens - CURSOR_RESERVE)
    tail = {"truncated": True, "next_offset": 99999, "tokens_used": 99999}
    out: list[dict[str, Any]] = []
    for it in items:
        if tokens({**frame, "items": out + [it], **tail}) > cap:
            break
        out.append(it)
    reply = {**frame, "items": out, "truncated": len(out) < len(items), "next_offset": len(out) if len(out) < len(items) else None}
    reply["tokens_used"] = tokens({**reply, "tokens_used": 99999})
    return reply
