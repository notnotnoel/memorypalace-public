"""OAuth tunnel (R3-04/06): a SEPARATE app for the internet-facing door (Tailscale Funnel / Cloudflare Tunnel point here, never at the daemon).
Open tier only, by construction: registered clients map to passports that must be cloud-backed with Open or no read clearance, no dashboard,
no observe, no owner routes. OAuth 2.1 client-credentials (short-lived opaque tokens)."""
from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any

from fastapi import Body, Depends, FastAPI, Request
from fastapi.responses import JSONResponse

from palace.core.errors import PalaceError, invalid
from palace.core.scope import Backing, Passport
from palace.keeper import ask as ask_mod
from palace.keeper.service import Palace
from palace.server import a2a, auth
from palace.server.app import BriefIn, OpenIn, RecallIn, RetainIn, scope_from

TTL = 3600
FILE = "secrets/oauth_clients.json"


def _h(x: str) -> str:
    return hashlib.sha256(x.encode()).hexdigest()


def _clients(P: Palace) -> dict[str, Any]:
    t = P.vault.read_text(FILE)
    return json.loads(t) if t else {}


def add_client(P: Palace, step: str | None, name: str, passport: str) -> dict[str, str]:
    """Owner action. The passport must be open-tier and not local-backed: nothing restricted can ever ride the tunnel."""
    P.gate.require_stepup(step)
    pp = P.gate.passport(passport)
    if pp is None:
        raise invalid("No such passport.")
    if pp.backing == Backing.LOCAL or pp.read.level == "restricted":
        raise PalaceError("BAD_PASSPORT", "Tunnel clients get open-tier passports only.", "use a cloud-backed passport with Open or no read clearance")
    secret = secrets.token_urlsafe(32)
    d = _clients(P)
    d[name] = {"secret_hash": _h(secret), "passport": passport}
    P.vault.write_atomic(FILE, json.dumps(d).encode())
    return {"client_id": name, "client_secret": secret}


def create_tunnel(P: Palace, public_base: str = "https://palace.example") -> FastAPI:
    app = FastAPI(title="MemoryPalace tunnel", docs_url=None, redoc_url=None, openapi_url=None)
    tokens: dict[str, tuple[str, float]] = {}

    @app.exception_handler(PalaceError)
    async def _pe(_: Request, e: PalaceError):
        return JSONResponse(e.as_dict(), status_code=auth.status_for(e))

    @app.get("/.well-known/oauth-authorization-server")
    def meta():
        return {"issuer": public_base, "token_endpoint": f"{public_base}/oauth/token", "grant_types_supported": ["client_credentials"],
                "token_endpoint_auth_methods_supported": ["client_secret_post"]}

    @app.post("/oauth/token")
    async def token(req: Request):
        raw = (await req.body()).decode()
        from urllib.parse import parse_qs
        f = {k: v[0] for k, v in parse_qs(raw).items()} if "=" in raw and not raw.startswith("{") else json.loads(raw or "{}")
        c = _clients(P).get(f.get("client_id", ""))
        if f.get("grant_type") != "client_credentials" or not c or not secrets.compare_digest(c["secret_hash"], _h(f.get("client_secret", ""))):
            return JSONResponse({"error": "invalid_client"}, status_code=401)
        t = secrets.token_urlsafe(32)
        tokens[_h(t)] = (c["passport"], P.clock() + TTL)
        return {"access_token": t, "token_type": "Bearer", "expires_in": TTL}

    def me(req: Request) -> Passport:
        tok = auth.bearer(req)
        ent = tokens.get(_h(tok or ""))
        if not ent or ent[1] < P.clock():
            raise PalaceError("UNAUTHENTICATED", "Missing, unknown or expired token.", "POST /oauth/token")
        p = P.gate.passport(ent[0])
        if p is None or p.backing == Backing.LOCAL or p.read.level == "restricted":  # checked on EVERY request, not just at registration
            raise PalaceError("UNAUTHENTICATED", "Client is not allowed on the tunnel.")
        return p

    @app.post("/v1/recall")
    def recall(b: RecallIn, p: Passport = Depends(me)):
        return P.recall(p, b.query, b.budget_tokens, b.session_id, b.types, b.room, b.cursor)

    @app.post("/v1/brief")
    def brief(b: BriefIn, p: Passport = Depends(me)):
        return P.brief(p, b.budget_tokens, None, b.session_id)

    @app.get("/v1/map")
    def map_(p: Passport = Depends(me)):
        return P.map(p)

    @app.post("/v1/open")
    def open_(b: OpenIn, p: Passport = Depends(me)):
        return P.open(p, b.ids, b.session_id)

    @app.post("/v1/retain")
    def retain(b: RetainIn, p: Passport = Depends(me)):
        return P.retain(p, b.text, b.room, scope_from(b.room, b.scope), b.type, b.idempotency_key, None)

    @app.post("/v1/ask")
    def ask(b: dict[str, Any] = Body(...), p: Passport = Depends(me)):
        return ask_mod.ask(P, p, str(b.get("question", "")), int(b.get("budget_tokens", 1500)))

    app.include_router(a2a.build(P, public_base, passport_dep=me))  # remote A2A agents: open tier; restricted messages are held, never delivered
    return app
