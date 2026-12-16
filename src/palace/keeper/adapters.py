"""Harness adapters (R2-13): turn another harness's transcript into the same observe() events. Formats are best-effort from public
knowledge of each tool (none is installed on the build machine): tests use synthetic fixtures; unknown shapes are skipped, never fatal.
Fallback for any harness without files or hooks: the palace_checkpoint tool."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any


def _ts(s: Any) -> float | None:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _jl(path: Path) -> list[dict[str, Any]]:
    out = []
    for ln in path.read_text(errors="replace").splitlines():
        try:
            v = json.loads(ln)
        except ValueError:
            continue
        if isinstance(v, dict):
            out.append(v)
    return out


def codex(path: Path) -> tuple[str | None, str | None, list[dict[str, Any]]]:
    sid = cwd = None
    calls: dict[str, dict[str, Any]] = {}
    out: list[dict[str, Any]] = []
    last = ""
    for d in _jl(path):
        pl = d.get("payload")
        pl, t = (pl if isinstance(pl, dict) else {}), _ts(d.get("timestamp"))
        if d.get("type") == "session_meta":
            sid, cwd = pl.get("id", sid), pl.get("cwd", cwd)
        elif pl.get("type") == "message":
            text = "".join(c.get("text", "") for c in pl.get("content", []) if isinstance(c, dict))
            if pl.get("role") == "user" and text.strip():
                out.append({"hook_event_name": "UserPromptSubmit", "prompt": text, "t": t, "session_id": sid})
            elif pl.get("role") == "assistant" and text.strip():
                last = text.strip()
        elif pl.get("type") == "function_call":
            try:
                args = json.loads(pl.get("arguments") or "{}")
            except ValueError:
                args = {}
            cmd = args.get("command")
            calls[pl.get("call_id", "")] = {"hook_event_name": "PostToolUse", "tool_name": "Bash" if cmd else pl.get("name"), "tool_input": {"command": " ".join(cmd) if isinstance(cmd, list) else cmd} if cmd else args,
                                            "tool_use_id": pl.get("call_id"), "t": t, "session_id": sid}
        elif pl.get("type") == "function_call_output" and pl.get("call_id") in calls:
            u = calls.pop(pl["call_id"])
            u["tool_response"] = str(pl.get("output", ""))
            out.append(u)
    if out and last:
        out.append({"hook_event_name": "Stop", "summary": last[:1500], "t": out[-1].get("t"), "session_id": sid})
    return sid, cwd, out


def gemini(path: Path) -> tuple[str | None, str | None, list[dict[str, Any]]]:
    d = json.loads(path.read_text(errors="replace"))
    sid, out, last = d.get("sessionId"), [], ""
    for m in d.get("messages", []):
        t = _ts(m.get("timestamp"))
        if m.get("type") == "user":
            out.append({"hook_event_name": "UserPromptSubmit", "prompt": str(m.get("content", "")), "t": t, "session_id": sid})
        elif m.get("type") in ("gemini", "model"):
            last = str(m.get("content", "")).strip() or last
            for i, tc in enumerate(m.get("toolCalls", [])):
                name = tc.get("name", "")
                out.append({"hook_event_name": "PostToolUse", "tool_name": "Bash" if name in ("run_shell_command", "shell") else name, "tool_input": tc.get("args") or {},
                            "tool_response": json.dumps(tc.get("result", ""))[:4000], "tool_use_id": tc.get("id") or f"{sid}:{t}:{i}", "t": t, "session_id": sid})
    if out and last:
        out.append({"hook_event_name": "Stop", "summary": last[:1500], "t": out[-1].get("t"), "session_id": sid})
    return sid, d.get("cwd"), out


PARSERS = {"codex": codex, "gemini": gemini}
LOCATIONS = {"codex": "~/.codex/sessions/**/rollout-*.jsonl", "gemini": "~/.gemini/tmp/*/chats/session-*.json"}
NO_FILES = {"cursor": "Cursor keeps chats in a private database; use the palace_checkpoint tool (add it to your Cursor rules).",
            "opencode": "OpenCode: add the Palace MCP server and call palace_checkpoint at the end of a task, or run `palace observe --harness opencode --path <session json>`."}
