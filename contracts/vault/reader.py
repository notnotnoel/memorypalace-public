"""Spec-only vault reader. Standard library only; imports nothing from `palace` (R0-4). Run: python reader.py <vault>"""
import json
import sys
from pathlib import Path

RESTRICTED = {"local_only", "private", "work", "sealed"}
KNOWN = {"retain", "record_written", "status_changed", "scope_added", "declassified", "moved", "outcome", "forgotten", "observed_batch"}


def _front(text):
    _, fm, body = text.split("---\n", 2)
    return {k: json.loads(v) for k, v in (ln.split(": ", 1) for ln in fm.splitlines())}, body


def read_vault(root, warn=print):
    root = Path(root)
    lines = []
    for f in sorted((root / "events").glob("*.jsonl")) + sorted((root / "events" / "bulk").glob("*.jsonl")):
        for n, ln in enumerate(f.read_text().splitlines(), 1):
            if ln.strip():
                try:
                    lines.append(json.loads(ln))
                except ValueError:
                    raise SystemExit(f"malformed event line {f.name}:{n}")
    lines.sort(key=lambda e: e["seq"])
    items = {}
    for ev in lines:
        t = ev["type"]
        if t == "retain":
            p = root / "bodies" / ev["ulid"]
            if p.exists():
                items[ev["ulid"]] = dict(id=ev["ulid"], kind=ev.get("rtype", "event"), room=ev.get("room", ""), text=p.read_text(),
                                         flags=sorted(ev["scope"]["flags"]), rooms=sorted(ev["scope"]["rooms"]), status="active", sources=[])
        elif t == "record_written":
            p = root / "records" / ev["rtype"] / f"{ev['ulid']}.md"
            if p.exists():
                m, body = _front(p.read_text())
                items[ev["ulid"]] = dict(id=ev["ulid"], kind=ev["rtype"], room=ev.get("room", ""), text=body, flags=sorted(ev["scope"]["flags"]),
                                         rooms=sorted(ev["scope"]["rooms"]), status=m.get("status", "active"), sources=ev.get("sources", []))
        elif t == "status_changed" and ev["target"] in items:
            items[ev["target"]]["status"] = ev["status"]
        elif t == "moved" and ev["target"] in items:
            items[ev["target"]]["room"] = ev["room"]
        elif t == "scope_added" and ev["target"] in items:
            i = items[ev["target"]]
            i["flags"] = sorted(set(i["flags"]) | set(ev["add"]["flags"]))
            i["rooms"] = sorted(set(i["rooms"]) | set(ev["add"]["rooms"]))
        elif t == "declassified" and ev["target"] in items:
            items[ev["target"]]["flags"] = sorted(ev["new_scope"]["flags"])
            items[ev["target"]]["rooms"] = sorted(ev["new_scope"]["rooms"])
        elif t == "forgotten":
            for i in ev["targets"]:
                items.pop(i, None)
        elif t not in KNOWN:
            warn(f"skipping unknown event type {t!r} at seq {ev['seq']}")
    return list(items.values())


def open_tier(items):
    return [i for i in items if not set(i["flags"]) & RESTRICTED]


if __name__ == "__main__":
    its = read_vault(sys.argv[1])
    print(json.dumps({"items": len(its), "open": len(open_tier(its))}))
