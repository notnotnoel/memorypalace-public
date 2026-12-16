"""Door-level checks: bearer token -> passport, Origin/Host allowlists (DNS-rebinding guard)."""
from __future__ import annotations

from fastapi import Request

from palace.core.errors import PalaceError
from palace.core.scope import Passport
from palace.keeper.service import Palace

LOCAL_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}


def host_ok(host: str | None, allowed: set[str]) -> bool:
    if not host:
        return False
    name = host.split("]")[0].strip("[") if host.startswith("[") else host.rsplit(":", 1)[0] if ":" in host else host
    return name in {h.strip("[]") for h in allowed}


def origin_ok(origin: str | None, allowed: set[str]) -> bool:
    if not origin:
        return True  # non-browser clients send none
    from urllib.parse import urlparse
    return (urlparse(origin).hostname or "") in {h.strip("[]") for h in allowed}


def bearer(req: Request) -> str | None:
    h = req.headers.get("authorization", "")
    return h[7:] if h.lower().startswith("bearer ") else None


def passport_for(P: Palace, req: Request) -> Passport:
    peer = req.scope.get("palace_peer_uid")
    agent = req.headers.get("x-palace-agent")
    if peer is not None and agent:  # unix-socket door: the OS-proven uid selects the passport
        return P.gate.by_peer(agent, peer)
    return P.gate.by_token(bearer(req))


def status_for(e: PalaceError) -> int:
    return {"NOT_FOUND": 404, "UNAUTHENTICATED": 401, "FORBIDDEN": 403, "STEPUP_REQUIRED": 401, "CAP_EXCEEDED": 429,
            "TOO_LARGE": 413, "WRITER_STOPPED": 503, "MODEL_DOWN": 503}.get(e.code, 400)
