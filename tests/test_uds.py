import os
import threading
import time

import httpx

from palace.core.scope import PRIVATE, Backing, Clearance, Passport, SocketPeer
from palace.server.app import create_app
from palace.server.uds import serve_uds


def test_socket_peer_uid_selects_passport(P, tmp_path):
    import tempfile
    sock = tempfile.mktemp(prefix="pl", suffix=".sock", dir="/tmp")  # AF_UNIX paths are short
    uid = os.getuid()
    # a local agent whose registered uid equals the connecting process; owner uid is something else (999)
    P.gate.owner_uid = 999
    P.gate.issue(Passport(agent="local-agent", backing=Backing.LOCAL, channel=SocketPeer(uid=uid), rooms=frozenset({"*"}),
                          read=Clearance(level="restricted", flags=frozenset({"local_only", "private"})), write_floor=PRIVATE))
    P.gate.issue(Passport(agent="imposter", backing=Backing.LOCAL, channel=SocketPeer(uid=uid + 1), rooms=frozenset({"*"}),
                          read=Clearance(level="restricted", flags=frozenset({"private"})), write_floor=PRIVATE))
    srv = serve_uds(create_app(P, {"palace"}), sock)
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if os.path.exists(sock):
            break
        time.sleep(0.05)
    c = httpx.Client(transport=httpx.HTTPTransport(uds=sock), base_url="http://palace")
    r = c.post("/v1/retain", json={"text": "private thing from a local agent"}, headers={"X-Palace-Agent": "local-agent"})
    assert r.status_code == 200 and r.json()["scope"]["flags"] == ["local_only", "private"]
    ok = c.post("/v1/recall", json={"query": "private thing"}, headers={"X-Palace-Agent": "local-agent"}).json()
    assert len(ok["items"]) == 1
    bad = c.post("/v1/recall", json={"query": "private thing"}, headers={"X-Palace-Agent": "imposter"})   # uid mismatch
    assert bad.status_code == 401
    assert c.post("/v1/recall", json={"query": "x"}).status_code == 401                              # no token, no agent
    srv.should_exit = True
    t.join(5)
