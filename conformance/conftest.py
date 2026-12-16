"""Black-box conformance core (R1-29). Talks to a running daemon over HTTP/MCP; uses the CLI only for owner actions on the stopped vault."""
import json
import os
import re
import socket
import subprocess
import sys
import time

import httpx
import pyotp
import pytest

CLI = [sys.executable, "-m", "palace.cli.main"]


def cli(home, *args, check=True):
    r = subprocess.run([*CLI, *args, "--home", str(home)], capture_output=True, text=True, env={**os.environ, "PALACE_HOME": str(home)})
    if check and r.returncode:
        raise AssertionError(f"palace {args}: {r.stderr}")
    return r


class Daemon:
    def __init__(self, home):
        self.home, self.proc = home, None
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]

    def start(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.tport = s.getsockname()[1]
        self.proc = subprocess.Popen([*CLI, "serve", "--home", str(self.home), "--port", str(self.port), "--tunnel-port", str(self.tport)], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        for _ in range(100):
            try:
                httpx.get(f"http://127.0.0.1:{self.port}/login", timeout=0.5)
                return
            except httpx.HTTPError:
                time.sleep(0.1)
        raise RuntimeError("daemon did not start")

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(10)
            self.proc = None

    @property
    def url(self):
        return f"http://127.0.0.1:{self.port}"


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    home = tmp_path_factory.mktemp("conf") / "home"
    cli(home, "init", "--json")
    secret = json.loads(cli(home, "init", "--json").stdout)["totp_secret"]
    toks = {n: json.loads(cli(home, "passport", "add", n, "--json").stdout)["token"] for n in ("cloud", "phone")}
    toks["observer"] = json.loads(cli(home, "passport", "add", "observer", "--write-only", "--json").stdout)["token"]
    for n in ("agent-a", "agent-b", "remote"):
        toks[n] = json.loads(cli(home, "passport", "add", n, "--json").stdout)["token"]
    code = pyotp.TOTP(secret).now()
    cli(home, "bus", "register", "agent-a", "agent-a", "--code", code)
    cli(home, "bus", "register", "agent-b", "agent-b", "--code", code, "--topic", "room:Conf")
    tcreds = json.loads(cli(home, "tunnel", "client-add", "acme", "remote", "--code", pyotp.TOTP(secret).now(), "--json").stdout)
    (home / "config.toml").write_text('forget_delay_seconds = 0\n[folders]\n"/work/proj" = "Builds/Proj"\n')
    d = Daemon(home)
    d.start()
    e = type("Env", (), {})()
    e.home, e.d, e.toks, e.secret, e.tcreds = home, d, toks, secret, tcreds
    e.h = lambda n: {"Authorization": f"Bearer {toks[n]}"}
    e.post = lambda n, path, body: httpx.post(d.url + path, json=body, headers=e.h(n), timeout=30)
    e.totp = lambda: pyotp.TOTP(secret).now()
    yield e
    d.stop()


def texts(reply):
    return json.dumps(reply)


UL = re.compile(r"[0-9A-Z]{26}")
