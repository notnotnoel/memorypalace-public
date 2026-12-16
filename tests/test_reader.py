import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pyotp

from palace.core.scope import Restrictions
from palace.keeper import owner, sessions
from tests.conftest import mk

READER = Path(__file__).parent.parent / "contracts" / "vault" / "reader.py"
spec = importlib.util.spec_from_file_location("spec_reader", READER)
R = importlib.util.module_from_spec(spec)
spec.loader.exec_module(R)


def test_reader_matches_the_index_for_every_event_type(P, local, clock):
    cloud = mk("c")
    a = P.retain(cloud, "Open fact one. Open fact two.", room="R")
    b = P.retain(local, "Private thing", room="R")
    c = P.retain(cloud, "Will be forgotten", room="R")
    P.tick()
    P.outcome(cloud, [a["event_id"]], "used")
    sid = P.gate.stepup(pyotp.TOTP(P.gate.totp_secret()).now())
    owner.declassify(P, sid, b["event_id"], Restrictions())
    owner.forget_request(P, sid, [c["event_id"]])
    clock.advance(700)
    P.tick()
    obs = mk("o", read=type(cloud.read)(level="none"))
    (P.home / "config.toml").write_text('[folders]\n"/w" = "R"\n')
    sessions.observe(P, obs, "s1", "h", "/w", [{"hook_event_name": "UserPromptSubmit", "prompt": "x", "t": 1.0}, {"hook_event_name": "Stop", "t": 2.0}])
    sessions.handoff(P, cloud, to="any", room="R", goal="g", session="s1")
    P.vault.append_lines("events/2099-01.jsonl", [json.dumps({"seq": P.writer.seq + 1, "schema": 9, "ulid": "X", "type": "future_thing", "scope": {"flags": [], "rooms": []}})])
    warns = []
    items = R.read_vault(P.vault.root, warn=warns.append)
    assert any("future_thing" in w for w in warns)                         # unknown minor types kept and skipped
    with P.pools.full().conn() as cn:
        idx = {r["id"]: (r["kind"], r["text"], sorted(f for f in r["flags"].split(",") if f), r["status"]) for r in cn.execute("SELECT * FROM items")}
    got = {i["id"]: (i["kind"], i["text"], i["flags"], i["status"]) for i in items}
    assert got == idx
    assert c["event_id"] not in got and len(got) >= 6


def test_reader_imports_nothing_from_palace_and_runs_standalone(P):
    P.retain(mk("c"), "hello vault", room="R")
    src = READER.read_text()
    assert "import palace" not in src and "from palace" not in src
    out = subprocess.run([sys.executable, "-I", str(READER), str(P.vault.root)], capture_output=True, text=True)
    assert json.loads(out.stdout) == {"items": 1, "open": 1}
