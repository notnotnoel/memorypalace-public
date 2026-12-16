import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

from palace.keeper import owner
from palace.keeper.service import Palace

TRIALS = int(os.environ.get("CRASH_TRIALS", "25"))


def test_kill9_loses_no_acked_write(tmp_path):
    home, acked = tmp_path / "h", []
    for t in range(TRIALS):
        pr = subprocess.Popen([sys.executable, str(Path(__file__).parent / "crash_worker.py"), str(home)],
                              stdout=subprocess.PIPE, text=True)
        time.sleep(random.uniform(0.6, 1.4))
        pr.send_signal(signal.SIGKILL)
        out, _ = pr.communicate()
        acked += out.split()
        P = Palace(home, embed=False)            # start-up recovery: torn tail, replay, orphan cleanup
        with P.pools.full().conn() as c:
            have = {r[0] for r in c.execute("SELECT id FROM items")}
        missing = set(acked) - have
        assert not missing, f"trial {t}: {len(missing)} acked writes lost"
        assert owner.verify(P) == [], f"trial {t}"
        P.close()
    assert len(acked) > TRIALS * 5
