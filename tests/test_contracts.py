import json
from pathlib import Path

from palace.server import snapshot as S

SNAP = Path(__file__).parent.parent / "contracts" / "snapshot.json"


def test_no_published_name_removed_or_renamed():
    old, new = json.loads(SNAP.read_text()), S.snapshot()
    assert S.removed(old, new) == []                      # additions pass; removals/renames fail
    assert new["openapi_version"].startswith("3.1")
    assert len(new["mcp_tools"]) >= 11


def test_removed_detects_changes():
    old = {"a": {"x": ["p", "q"]}, "b": 1}
    assert S.removed(old, {"a": {"x": ["p", "q", "r"]}, "b": 1, "c": 2}) == []
    assert S.removed(old, {"a": {"x": ["p"]}}) == ["/a/x:q", "/b"]
