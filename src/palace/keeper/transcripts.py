"""Claude Code transcript fallback (R1-13): same event identity as hooks (tool_use_id), so nothing is captured twice."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any


def _ts(s: str | None) -> float | None:
    try:
        return datetime.fromisoformat((s or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def transcript_events(path: Path) -> tuple[str | None, str | None, list[dict[str, Any]]]:
    sid = cwd = None
    uses: dict[str, dict[str, Any]] = {}
    out: list[dict[str, Any]] = []
    last_text, last_t = "", None
    for ln in path.read_text(errors="replace").splitlines():
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        sid, cwd = d.get("sessionId", sid), d.get("cwd", cwd)
        t = _ts(d.get("timestamp"))
        msg = d.get("message") or {}
        content = msg.get("content")
        asked = isinstance(content, str) or any(isinstance(b, dict) and b.get("type") == "text" for b in content or [])
        if d.get("type") == "user" and asked and last_text:  # a new request: the words before it closed the last one. Without this only the newest reply of a long session is kept
            out.append({"hook_event_name": "Stop", "summary": last_text[:1500], "t": last_t, "session_id": sid})
            last_text = ""
        if d.get("type") == "user" and isinstance(content, str):
            out.append({"hook_event_name": "UserPromptSubmit", "prompt": content, "t": t, "session_id": sid})
        for blk in content if isinstance(content, list) else []:
            if blk.get("type") == "text" and d.get("type") == "assistant" and blk.get("text", "").strip():
                last_text, last_t = blk["text"].strip(), t
            if blk.get("type") == "tool_use":
                uses[blk["id"]] = {"hook_event_name": "PostToolUse", "tool_name": blk["name"], "tool_input": blk.get("input", {}),
                                   "tool_use_id": blk["id"], "t": t, "session_id": sid, "model": msg.get("model")}
            elif blk.get("type") == "tool_result" and blk.get("tool_use_id") in uses:
                u = uses.pop(blk["tool_use_id"])
                c = blk.get("content")
                u["tool_response"] = c if isinstance(c, str) else json.dumps(c)
                out.append(u)
    if out and last_text:  # the session's closing words become the card's "Checkpoint" line
        out.append({"hook_event_name": "Stop", "summary": last_text[:1500], "t": last_t, "session_id": sid})
    return sid, cwd, out
