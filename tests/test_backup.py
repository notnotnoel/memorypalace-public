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


def test_encrypted_backup_opens_only_with_its_key(P, tmp_path):
    import pytest

    from palace.core.errors import PalaceError
    from palace.keeper import sealed
    P.retain(mk("x"), "The zebra crossing opens in May.", room="R")
    rcpt = sealed.keygen(tmp_path / "own", "backup")
    key = (tmp_path / "own/backup-identity.txt").read_text()
    dest = tmp_path / "bk"
    (P.home / "config.toml").write_text('backup_recipient = "age1wrong"\n')
    with pytest.raises(PalaceError):
        backup.backup(P, dest)
    assert not list(dest.glob("*.tar.gz*"))                                      # a bad key never gives a plain backup
    (P.home / "config.toml").write_text(f'backup_recipient = "{rcpt}"\n')
    assert backup.backup(P, dest)["kind"] == "tar, encrypted"
    (arc,) = dest.glob("*.tar.gz*")
    assert arc.read_bytes().startswith(b"age-encryption.org") and arc.stat().st_mode & 0o777 == 0o600 and not list(P.home.glob(".backup-*"))
    other = (tmp_path / "o2", sealed.keygen(tmp_path / "o2", "backup"))[0] / "backup-identity.txt"
    for n, bad in enumerate((None, other.read_text(), "nonsense")):
        with pytest.raises(PalaceError):
            backup.restore(dest, tmp_path / f"no{n}", bad)
    v = backup.restore(dest, tmp_path / "yes", key)
    Q = Palace(v.parent, provider=Fake(), embed=False)
    owner.rebuild(Q)
    assert Q.recall(mk("y"), "zebra crossing")["items"] and owner.verify(Q) == [] and Q.config()["backup_recipient"] == rcpt
    Q.close()
    assert backup.drill(P, dest, tmp_path / "scratch")["ok"]                     # the drill works without the owner's key
