"""`palace install-harness claude-code` (--dry-run, --revert): hooks in ~/.claude/settings.json, marker-tagged."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

EVENTS = ["SessionStart", "UserPromptSubmit", "PostToolUse", "PreCompact", "Stop", "SubagentStop", "SessionEnd"]
MARK = "palace-hook.sh"


def _strip(hooks: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for ev, groups in hooks.items():
        keep = [g for g in groups if not any(MARK in h.get("command", "") for h in g.get("hooks", []))]
        if keep:
            out[ev] = keep
    return out


def plan(settings: dict[str, Any], script: Path, revert: bool) -> dict[str, Any]:
    new = json.loads(json.dumps(settings))
    hooks = _strip(new.get("hooks", {}))
    if not revert:
        for ev in EVENTS:
            hooks.setdefault(ev, []).append({"matcher": "*" if ev in ("PostToolUse",) else "", "hooks": [{"type": "command", "command": f"{script} {ev}"}]})
    if hooks:
        new["hooks"] = hooks
    else:
        new.pop("hooks", None)
    return new


def install(settings_path: Path, script: Path, dry_run: bool = False, revert: bool = False) -> str:
    cur = json.loads(settings_path.read_text()) if settings_path.exists() else {}
    new = plan(cur, script, revert)
    if cur == new:
        return "no change"
    diff = json.dumps(new.get("hooks", {}), indent=2)
    if dry_run:
        return f"Would write {settings_path} with hooks:\n{diff}" if not revert else f"Would remove Palace hooks from {settings_path}"
    bak = settings_path.with_suffix(".json.palace-backup")
    if settings_path.exists() and not bak.exists():
        bak.write_text(settings_path.read_text())
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(new, indent=2))
    return "removed Palace hooks" if revert else f"installed hooks for {len(EVENTS)} events (backup: {bak.name})"
