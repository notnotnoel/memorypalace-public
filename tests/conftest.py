import json

import pytest

from palace.core.scope import PRIVATE, Backing, Clearance, Passport, SocketPeer
from palace.keeper.service import Palace


class Fake:
    """Deterministic stand-in for oMLX: Clerk returns each sentence as a fact; embed = bag-of-chars."""
    name = "fake"

    def __init__(self, down=False):
        self.down, self.calls = down, 0

    def chat(self, system, user, max_tokens=800):
        self.calls += 1
        if self.down:
            return None
        facts = [{"text": s.strip() + ".", "entities": []} for s in user.replace("\n", " ").split(".") if len(s.strip()) > 8][:8]
        return json.dumps({"facts": facts, "suggest_room": None})

    def embed(self, texts):
        if self.down:
            return None
        import re
        out = []
        for t in texts:
            v = [0.0] * 64
            for w in re.findall(r"\w+", t.lower()):
                v[sum(map(ord, w)) % 64] += 1.0   # bag of hashed words: unrelated texts are near-orthogonal
            out.append(v)
        return out


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, secs):
        self.t += secs


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def P(tmp_path, clock):
    p = Palace(tmp_path / "home", provider=Fake(), clock=clock, owner_uid=501)
    yield p
    p.close()


def mk(agent="claude-code", **kw):
    d = dict(agent=agent, backing=Backing.CLOUD, rooms=frozenset({"*"}))
    d.update(kw)
    return Passport(**d)


@pytest.fixture
def cloud():
    return mk()


@pytest.fixture
def local():
    # local agent, its own macOS user (uid 600 != owner 501), may read private
    return mk("local-agent", backing=Backing.LOCAL, channel=SocketPeer(uid=600),
              read=Clearance(level="restricted", flags=frozenset({"local_only", "private"})), write_floor=PRIVATE)


@pytest.fixture
def writer_only():
    return mk("obsidian-sync", read=Clearance(level="none"))
