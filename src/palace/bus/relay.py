"""A2A relay transport. Allowed to import httpx (like router and egress): forwards a JSON-RPC SendMessage to a REGISTERED endpoint only."""
from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def is_loopback(url: str) -> bool:
    return urlparse(url).hostname in LOOPBACK


def forward(url: str, payload: dict[str, Any], token: str | None = None, timeout: float = 20.0) -> dict[str, Any]:
    h = {"Authorization": f"Bearer {token}"} if token else {}
    r = httpx.post(url, json=payload, headers=h, timeout=timeout)
    r.raise_for_status()
    return r.json()
