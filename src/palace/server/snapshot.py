"""Published-name snapshot (contracts/snapshot.json). CI fails if a published name is removed or renamed; additions pass."""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from typing import Any


def _props(schema: dict[str, Any] | None) -> list[str]:
    return sorted((schema or {}).get("properties", {}))


def snapshot() -> dict[str, Any]:
    import asyncio

    from palace.keeper.service import Palace
    from palace.server.app import create_app
    with tempfile.TemporaryDirectory() as d:
        P = Palace(Path(d) / "h", embed=False)
        app = create_app(P)
        spec = app.openapi()
        tools = asyncio.run(app.state.mcp.list_tools())
        snap = {
            "openapi_version": spec["openapi"],
            "http": {f"{m.upper()} {p}": {"operation_id": o.get("operationId")} for p, ms in spec["paths"].items() for m, o in ms.items()},
            "schemas": {k: _props(v) for k, v in spec["components"]["schemas"].items()},
            "mcp_tools": {t.name: {"in": _props(t.inputSchema), "out": _props(t.outputSchema), "read_only": bool(t.annotations and t.annotations.readOnlyHint)} for t in tools},
        }
        P.close()
        return snap


def removed(old: Any, new: Any, path: str = "") -> list[str]:
    """Names present in `old` but gone from `new`."""
    out = []
    if isinstance(old, dict):
        for k, v in old.items():
            if not isinstance(new, dict) or k not in new:
                out.append(f"{path}/{k}")
            else:
                out += removed(v, new[k], f"{path}/{k}")
    elif isinstance(old, list) and old and all(isinstance(x, str) for x in old):
        out += [f"{path}:{x}" for x in old if x not in (new if isinstance(new, list) else [])]
    return out


def openapi() -> dict[str, Any]:
    from palace.keeper.service import Palace
    from palace.server.app import create_app
    with tempfile.TemporaryDirectory() as d:
        P = Palace(Path(d) / "h", embed=False)
        spec = create_app(P).openapi()
        P.close()
        return spec


if __name__ == "__main__":
    f = Path(sys.argv[1] if len(sys.argv) > 1 else "contracts/snapshot.json")
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(snapshot(), indent=2, sort_keys=True))
    f.with_name("openapi.json").write_text(json.dumps(openapi(), indent=2, sort_keys=True))
    print(f"wrote {f}")
