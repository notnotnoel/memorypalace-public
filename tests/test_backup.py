import pyotp

from palace.keeper import backup, owner
from palace.keeper.service import Palace
from tests.conftest import Fake, mk


def test_drill_passes_and_forget_survives_old_archive(P, clock, tmp_path):
    P.retain(mk("x"), "Keep this durable fact about backups.", room="R")
    b = P.retain(mk("x"), "Erase this later please.", room="R")
    P.tick()
    dest = tmp_path / "bk"
    rep = backup.drill(P, dest, tmp_path / "scratch")
    assert rep["ok"], rep                                                       # R1-23: restore drill passes on a scratch path
    sid = P.gate.stepup(pyotp.TOTP(P.gate.totp_secret()).now())
    owner.forget_request(P, sid, [b["event_id"]])
    clock.advance(700)
    P.tick()
    backup.push_ledger(P, dest)                                                 # the old archive still holds the record...
    vault = backup.restore(dest, tmp_path / "restored")
    Q = Palace(vault.parent, provider=Fake(), clock=clock, embed=False)
    owner.rebuild(Q)
    assert Q.recall(mk("y"), "Erase later")["items"] == [] and owner.verify(Q) == []     # ...but the ledger is applied first
    assert not list(Q.vault.root.glob("bodies/" + b["event_id"]))
    assert len(Q.recall(mk("y"), "durable backups")["items"]) >= 1
    Q.close()
