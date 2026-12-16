"""palace egress (R2-02): the ONLY process with internet. Authenticated allowlist proxy with its own daily caps and a kill switch.
API keys live here and nowhere else."""
from __future__ import annotations

import hmac
import json
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

ALLOW = {"api.anthropic.com", "api.openai.com", "api.telegram.org"}


class Forward(BaseModel):
    host: str
    path: str
    method: str = "POST"
    json_body: dict[str, Any] | None = None


def create_egress(secret: str, keys: dict[str, str], state_dir: Path, allow: set[str] | None = None, daily_calls: int = 500,
                  transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    allow = allow or ALLOW
    kill = state_dir / "KILL"
    counts = state_dir / "egress-counts.json"
    state_dir.mkdir(parents=True, exist_ok=True)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def bump() -> int:
        day = time.strftime("%Y-%m-%d", time.gmtime())
        d = json.loads(counts.read_text()) if counts.exists() else {}
        d = {day: d.get(day, 0) + 1}
        counts.write_text(json.dumps(d))
        return d[day]

    @app.post("/forward")
    async def forward(f: Forward, authorization: str = Header("")):
        if not hmac.compare_digest(authorization.removeprefix("Bearer "), secret):
            raise HTTPException(401, "bad egress secret")
        if kill.exists():
            raise HTTPException(503, "egress kill switch is on")
        if f.host not in allow or not f.path.startswith("/") or "//" in f.path or ".." in f.path:
            raise HTTPException(403, "host or path not allowed")
        if bump() > daily_calls:
            raise HTTPException(429, "daily egress call cap reached")
        h: dict[str, str] = {}
        key = keys.get(f.host, "")
        path = f.path
        if f.host == "api.anthropic.com":
            h = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        elif f.host == "api.openai.com":
            h = {"Authorization": f"Bearer {key}"}
        elif f.host == "api.telegram.org":
            path = f"/bot{key}{f.path}"
        async with httpx.AsyncClient(transport=transport, timeout=60) as c:
            r = await c.request(f.method, f"https://{f.host}{path}", headers=h, json=f.json_body)
        return {"status": r.status_code, "body": r.text[:200_000]}  # never logged

    return app
