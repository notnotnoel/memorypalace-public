import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from palace.server.app import create_app

ROOT = Path(__file__).parent.parent


@pytest.fixture
def live(P, cloud):
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    tok = P.gate.issue(cloud)
    srv = uvicorn.Server(uvicorn.Config(create_app(P, {f"127.0.0.1:{port}"}), host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True); t.start(); time.sleep(0.8)
    yield f"http://127.0.0.1:{port}", tok
    srv.should_exit = True; t.join(5)


def test_python_sdk_against_a_running_daemon(live):
    import sys
    sys.path.insert(0, str(ROOT / "sdk" / "python"))
    from palace_sdk import Palace, PalaceError
    c = Palace(live[0], live[1])
    a = c.retain(text="SDK wrote this fact about kites.", room="Sky", scope="public")
    assert a["seq"] >= 1
    assert c.recall(query="kites")["items"][0]["id"] == a["event_id"]
    assert c.brief()["items"] and c.map()["rooms"] and c.ask(question="what about kites?")["citations"]
    assert c.agents()["agents"] == []
    with pytest.raises(PalaceError) as e:
        c.open(ids=["01AAAAAAAAAAAAAAAAAAAAAAAA"])
    assert e.value.status == 404 and e.value.body["code"] == "NOT_FOUND"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_typescript_sdk_runs_under_node(live, tmp_path):
    js = tmp_path / "t.ts"
    js.write_text(f"""import {{ Palace }} from '{ROOT}/sdk/typescript/palace.ts';
const c = new Palace('{live[0]}', '{live[1]}');
const a = await c.retain({{ text: 'TS SDK fact about owls.', room: 'Sky', scope: 'public' }});
const r = await c.recall({{ query: 'owls' }});
if (r.items[0].id !== a.event_id) throw new Error('recall mismatch');
let code = 0; try {{ await c.open({{ ids: ['01AAAAAAAAAAAAAAAAAAAAAAAA'] }}); }} catch (e: any) {{ code = e.status; }}
if (code !== 404) throw new Error('expected 404');
console.log('ts-ok');""")
    r = subprocess.run(["node", str(js)], capture_output=True, text=True, timeout=60)
    assert "ts-ok" in r.stdout, r.stderr[-400:]
