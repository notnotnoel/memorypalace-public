"""NFR benchmarks (brief §10.2). usage: uv run python bench/bench.py [N_records=20000]. Results -> bench/results.json"""
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from palace.core.scope import Backing, Passport
from palace.keeper import owner
from palace.keeper.service import Palace
from palace.store.writer import Op, body_file

N = int(sys.argv[1]) if len(sys.argv) > 1 else 20000
P_ = Passport(agent="bench", backing=Backing.CLOUD, rooms=frozenset({"*"}))
WORDS = "alpha beta gamma delta epsilon zeta theta iota kappa lambda mu nu xi omicron pi rho sigma tau upsilon phi chi psi omega".split()


def pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * p))]


def text(i):
    return f"record {i} " + " ".join(WORDS[(i * k) % len(WORDS)] + str(i % 97 * k) for k in range(1, 14))


def main():
    out = {"records": N}
    home = Path(tempfile.mkdtemp()) / "h"
    P = Palace(home, embed=False)
    # retain ack latency (durable, F_FULLFSYNC), sequential single client
    lat = []
    for i in range(300):
        t = time.perf_counter()
        P.retain(P_, text(i), room="Bench", scope=None, idem=f"s{i}")
        lat.append((time.perf_counter() - t) * 1000)
    out["retain_ack_ms"] = {"p50": round(statistics.median(lat), 1), "p99": round(pct(lat, .99), 1), "target": "p50<20 p99<150"}
    # bulk load to N through the writer (group commit), like an import
    t0 = time.perf_counter()
    def pump(lo, hi):
        futs = []
        for i in range(lo, hi):
            def build(w, i=i):
                b, h = body_file(text(i))
                ev = w.new_event("retain", scope={"flags": [], "rooms": []}, room="Bench", valid=0, author="bench", idem=None, body_hash=h, rtype="event", source_id=None, session=None)
                return [ev], {w.vault.body_path(ev["ulid"]): b}, {}
            futs.append(P.writer.submit(Op(build, lane="background")))
        for f in futs:
            f.result(timeout=600)
    ths = [threading.Thread(target=pump, args=(300 + k * (N - 300) // 8, 300 + (k + 1) * (N - 300) // 8)) for k in range(8)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    out["load_seconds"] = round(time.perf_counter() - t0, 1)
    P.attn.flush(wait=True)
    # recall p95
    qs = [f"{WORDS[i % 23]}{(i * 7) % 97} {WORDS[(i * 3) % 23]}" for i in range(60)]
    lat = []
    for q in qs:
        t = time.perf_counter()
        P.recall(P_, q, budget_tokens=1500)
        lat.append((time.perf_counter() - t) * 1000)
    out["recall_ms_keyword"] = {"p50": round(statistics.median(lat), 1), "p95": round(pct(lat, .95), 1), "target": "p95<150 at 100k"}
    # brief cache hit
    P.brief(P_)
    lat = []
    for _ in range(200):
        t = time.perf_counter()
        P.brief(P_)
        lat.append((time.perf_counter() - t) * 1000)
    out["brief_cache_hit_ms"] = {"p95": round(pct(lat, .95), 2), "target": "p95<20, 0 model calls"}
    # index rebuild
    t = time.perf_counter()
    owner.rebuild(P)
    out["rebuild_seconds"] = round(time.perf_counter() - t, 1)
    P.close()
    # daemon idle RSS + stdio shim latency
    d = Path(tempfile.mkdtemp()) / "d"
    pr = subprocess.Popen([sys.executable, "-m", "palace.cli.main", "serve", "--home", str(d), "--port", "7791"], stderr=subprocess.DEVNULL)
    time.sleep(3.0)
    rss = int(subprocess.run(["ps", "-o", "rss=", "-p", str(pr.pid)], capture_output=True, text=True).stdout.strip() or 0) / 1024
    out["daemon_idle_rss_mb"] = {"value": round(rss, 1), "target": "<150"}
    pr.terminate()
    t = time.perf_counter()
    r = subprocess.run([sys.executable, "-m", "palace.cli.main", "mcp", "--agent", "x", "--url", "http://127.0.0.1:1/mcp"], input='{"jsonrpc":"2.0","id":1,"method":"ping"}\n', capture_output=True, text=True, env={**os.environ})
    out["stdio_shim_first_reply_ms"] = {"value": round((time.perf_counter() - t) * 1000), "target": "<300", "reply": bool(r.stdout)}
    Path(__file__).with_name("results.json").write_text(json.dumps(out, indent=2))
    print(json.dumps(out, indent=2))


main()
