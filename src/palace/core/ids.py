"""ULIDs (Crockford base32, 48-bit ms time + 80-bit random) and small id helpers."""
import hashlib
import os
import time

_A = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


def _enc(n: int, length: int) -> str:
    out = []
    for _ in range(length):
        out.append(_A[n & 31])
        n >>= 5
    return "".join(reversed(out))


def ulid(ms: int | None = None, rand: bytes | None = None) -> str:
    ms = int(time.time() * 1000) if ms is None else ms
    r = int.from_bytes(rand if rand is not None else os.urandom(10), "big")
    return _enc(ms, 10) + _enc(r, 16)


def derived_ulid(ms: int, *parts: str) -> str:
    """Deterministic id: same inputs -> same id (Keeper replays are idempotent)."""
    h = hashlib.sha256("\x1f".join(parts).encode()).digest()[:10]
    return ulid(ms, h)


def sha256(data: bytes | str) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()
