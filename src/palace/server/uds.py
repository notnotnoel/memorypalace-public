"""Unix-socket door: the OS proves the caller's uid (design §3.4, spike S8). macOS LOCAL_PEERCRED / Linux SO_PEERCRED."""
from __future__ import annotations

import socket
import struct
import sys
from typing import Any

import uvicorn
from uvicorn.protocols.http.h11_impl import H11Protocol


def peer_uid(sock: socket.socket) -> int | None:
    try:
        if sys.platform == "darwin":
            # struct xucred { u_int cr_version; uid_t cr_uid; short cr_ngroups; gid_t cr_groups[16]; } ; LOCAL_PEERCRED=1, SOL_LOCAL=0
            b = sock.getsockopt(0, 1, 76)
            return struct.unpack("=II", b[:8])[1]
        b = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))  # type: ignore[attr-defined]
        return struct.unpack("3i", b)[1]
    except OSError:
        return None


class PeerProtocol(H11Protocol):
    """Stamps every request's ASGI scope with the connection's OS-proven uid. Clients cannot forge it."""

    def connection_made(self, transport: Any) -> None:
        super().connection_made(transport)
        s = transport.get_extra_info("socket")
        uid = peer_uid(s) if s is not None else None
        inner = self.app

        async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
            scope["palace_peer_uid"] = uid
            await inner(scope, receive, send)

        self.app = app


def serve_uds(app: Any, path: str, mode: int = 0o770) -> uvicorn.Server:
    import os
    cfg = uvicorn.Config(app, uds=path, http=PeerProtocol, log_level="warning", lifespan="off")  # the MCP session manager runs once, in the TCP server
    srv = uvicorn.Server(cfg)
    srv.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    _ = (os, mode)
    return srv
