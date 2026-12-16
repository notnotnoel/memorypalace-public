import pytest
from hypothesis import given
from hypothesis import strategies as st

from palace.core import attention
from palace.core.errors import PalaceError
from palace.core.scope import PRIVATE, Backing, Clearance, HttpToken, OwnerStepUp, Passport, Restrictions, SocketPeer, effective_scope

flags = st.frozensets(st.sampled_from(["local_only", "private", "work"]))
rooms = st.frozensets(st.sampled_from(["a", "b", "c"]))
restr = st.builds(Restrictions, flags=flags, rooms=rooms)


@given(restr, restr, restr)
def test_union_only_adds(a, b, c):
    u = effective_scope(a, b, c)
    assert u.covers(a) and u.covers(b) and u.covers(c)       # INV-5: nothing ever drops
    assert effective_scope(u, a) == u                         # idempotent


@given(restr, restr)
def test_open_iff_no_flags(a, b):
    assert a.union(b).is_open == (a.is_open and b.is_open)


def test_cloud_cannot_hold_restricted():
    p = Passport(agent="x", backing=Backing.CLOUD, channel=SocketPeer(uid=600),
                 read=Clearance(level="restricted", flags=frozenset({"private"})), write_floor=PRIVATE)
    with pytest.raises(PalaceError):
        p.check(501)
    with pytest.raises(PalaceError):  # unknown backing is cloud
        Passport(agent="x", read=Clearance(level="restricted", flags=frozenset({"private"})),
                 channel=SocketPeer(uid=600), write_floor=PRIVATE).check(501)


def test_restricted_needs_non_owner_peer_or_stepup():
    kw = dict(agent="l", backing=Backing.LOCAL, read=Clearance(level="restricted", flags=frozenset({"private"})),
              write_floor=Restrictions(flags=frozenset({"private"})))
    with pytest.raises(PalaceError):
        Passport(channel=HttpToken(), **kw).check(501)            # a token an owner process can read
    with pytest.raises(PalaceError):
        Passport(channel=SocketPeer(uid=501), **kw).check(501)    # owner-user process
    Passport(channel=SocketPeer(uid=600), **kw).check(501)
    Passport(channel=OwnerStepUp(), **kw).check(501)


def test_no_write_down():
    p = Passport(agent="l", backing=Backing.LOCAL, channel=SocketPeer(uid=600),
                 read=Clearance(level="restricted", flags=frozenset({"private"})), write_floor=Restrictions())
    with pytest.raises(PalaceError):
        p.check(501)


@given(st.floats(0.0, 1.0), st.floats(1, 200), st.floats(0, 400))
def test_attention_bounds(w, h, days):
    t0 = 1e9
    now = t0 + days * 86400
    h1, t1 = attention.use(h, t0, now, w)
    assert h <= h1 <= attention.H_MAX or h > attention.H_MAX
    a = attention.value(h1, t1, now)
    assert 0 <= a <= 1.0000001
    assert a >= attention.value(h, t0, now) - 1e-9      # use never lowers attention


def test_attention_halves_and_rejects():
    assert abs(attention.value(30, 0, 30 * 86400) - 0.5) < 1e-9
    assert attention.reject(1.0) == 1.0 and attention.reject(10) == 7
    assert attention.band(0.6) == "active" and attention.band(0.3) == "fading" and attention.band(0.05) == "dormant"
    assert attention.value(7, 0, 1e9, pinned=True) == 1.0
