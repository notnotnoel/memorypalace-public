"""Model router. The ONLY module that imports httpx (INV-9); base URLs must be loopback."""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ValidationError

if TYPE_CHECKING:
    from palace.keeper.typed import CloudOk, Prompt

from palace.core.errors import PalaceError

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class Provider(Protocol):
    name: str

    def chat(self, system: str, user: str, max_tokens: int = 800) -> str | None: ...
    def embed(self, texts: list[str]) -> list[list[float]] | None: ...


class RulesOnly:
    name = "rules-only"

    def chat(self, system: str, user: str, max_tokens: int = 800) -> str | None:
        return None

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        return None


class Omlx:
    name = "omlx"

    def __init__(self, base_url: str = "http://127.0.0.1:8000/v1", model: str | None = None,
                 embed_model: str | None = None, api_key: str | None = None, timeout: float = 60.0,
                 embed_timeout: float = 0.3):
        if urlparse(base_url).hostname not in LOOPBACK:
            raise PalaceError("BAD_CONFIG", "Model URLs must be loopback in R1.", "use 127.0.0.1")
        self.name = model or self.name  # answers name the model that wrote them
        self.base, self.model, self.embed_model = base_url.rstrip("/"), model, embed_model
        self.h = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.timeout, self.embed_timeout = timeout, embed_timeout

    def _model(self) -> str | None:
        if self.model:
            return self.model
        try:
            r = httpx.get(f"{self.base}/models", headers=self.h, timeout=3)
            self.model = r.json()["data"][0]["id"]
        except Exception:
            return None
        return self.model

    def models(self) -> list[str] | None:
        """The names this server offers now; None when it does not answer."""
        try:
            return [m["id"] for m in httpx.get(f"{self.base}/models", headers=self.h, timeout=1.5).raise_for_status().json()["data"]]
        except Exception:
            return None

    def ready(self) -> bool:
        names = self.models()
        return bool(names) and (not self.model or self.model in names)

    def chat(self, system: str, user: str, max_tokens: int = 800) -> str | None:
        m = self._model()
        if not m:
            return None
        try:
            r = httpx.post(f"{self.base}/chat/completions", headers=self.h, timeout=self.timeout, json={
                "model": m, "temperature": 0.1, "max_tokens": max_tokens,
                "chat_template_kwargs": {"enable_thinking": False},  # a form needs no reasoning; it would use up max_tokens
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
            return r.json()["choices"][0]["message"]["content"]
        except Exception:
            return None

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        if not self.embed_model:
            return None
        try:
            r = httpx.post(f"{self.base}/embeddings", headers=self.h, timeout=self.embed_timeout,
                           json={"model": self.embed_model, "input": texts})
            return [d["embedding"] for d in r.json()["data"]]
        except Exception:
            return None


# Model servers that run on a Mac: name, address, and the file in `secrets/` that can hold the key.
SERVERS = [("BaseRT", "http://127.0.0.1:8453/v1", "basert"), ("oMLX", "http://127.0.0.1:8000/v1", "omlx"),
           ("LM Studio", "http://127.0.0.1:1234/v1", "lmstudio"), ("Ollama", "http://127.0.0.1:11434/v1", "ollama")]


def servers() -> dict[str, str]:
    """Address -> name. The address from the environment is there too, also when it is not a usual one."""
    out = {url: name for name, url, _ in SERVERS}
    env = os.environ.get("PALACE_OMLX_URL", "").rstrip("/")
    return out if not env or env in out else {env: "Your model server", **out}


def provider(home: Path, url: str, model: str | None) -> Omlx:
    env = url == os.environ.get("PALACE_OMLX_URL", "").rstrip("/")
    f = home / "secrets" / f"{next((k for _, u, k in SERVERS if u == url), '-')}.env"
    key = re.search(r"^\s*(?:export\s+)?\w*API_KEY=['\"]?([^'\"\s]+)", f.read_text(), re.M) if f.exists() else None
    return Omlx(url, model, os.environ.get("PALACE_EMBED_MODEL") if env else None, (os.environ.get("OMLX_API_KEY") if env else None) or (key.group(1) if key else None))


def chosen(home: Path) -> Omlx | None:
    """The model the owner chose on the dashboard; without a choice, the one from the environment."""
    f = home / "model.json"
    if f.exists():
        d = json.loads(f.read_text())
        return provider(home, d["url"], d["model"])
    env = os.environ.get("PALACE_OMLX_URL", "").rstrip("/")
    return provider(home, env, os.environ.get("PALACE_MODEL")) if env else None


class Router:
    """Hands out structured results; validates with Pydantic; one repair retry, then gives up (job parks)."""

    def __init__(self, provider: Provider | None = None, max_concurrent: int = 2):
        self.p: Provider = provider or RulesOnly()
        import threading
        self._sem = threading.Semaphore(max_concurrent)

    @property
    def rules_only(self) -> bool:
        return isinstance(self.p, RulesOnly)

    def ready(self) -> bool:
        """True when the model can answer now."""
        return not self.rules_only and getattr(self.p, "ready", lambda: True)()

    def chat(self, system: str, user: str, max_tokens: int = 500) -> str | None:
        with self._sem:
            return self.p.chat(system, user, max_tokens)

    @property
    def embeds(self) -> bool:
        """False when no embedding model is set up: word search is then the normal way, not a fault."""
        return bool(getattr(self.p, "embed_model", True))

    def structured(self, system: str, user: str, schema: type[BaseModel], max_tokens: int = 800) -> BaseModel | None:
        sys_ = (f"{system}\nReply with one JSON object only. Fill in this form and keep these exact top-level keys:\n{json.dumps(form(schema))}\n"
                "Use [] when there is nothing to list.")
        with self._sem:
            for attempt in (0, 1):
                raw = self.p.chat(sys_, user if attempt == 0 else user + "\n\nYour last reply was not valid JSON. Reply with JSON only.", max_tokens)
                if raw is None:
                    raise PalaceError("MODEL_DOWN", "The local model is not answering.", "jobs wait; rules-only mode")
                try:
                    return schema.model_validate(_unwrap(json.loads(_json_slice(raw)), schema))
                except (ValidationError, ValueError):
                    continue
        return None

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        t0 = time.monotonic()
        out = self.p.embed(texts)
        return out if out is not None and time.monotonic() - t0 < 5 else None


def form(schema: type[BaseModel]) -> dict[str, Any]:
    """A form to fill in. Small models copy a JSON schema back instead of filling it, so they never see one."""
    s = schema.model_json_schema()
    defs = s.get("$defs", {})

    def blank(name: str, f: dict[str, Any]) -> Any:
        if "$ref" in f:
            f = defs[f["$ref"].rsplit("/", 1)[1]]
        if f.get("type") == "object" or "properties" in f:
            return {k: blank(k, v) for k, v in f.get("properties", {}).items()}
        if f.get("type") == "array":
            return [blank(f.get("description", name.rstrip("s")), f.get("items", {}))]
        return f"<{f.get('description', name)}>"

    return blank("", s)


def _unwrap(d: Any, schema: type[BaseModel]) -> Any:
    """Some models still nest the answer one level down, under a schema word."""
    if isinstance(d, dict) and not set(d) & set(schema.model_fields):
        inner = [v for v in d.values() if isinstance(v, dict)]
        return inner[0] if len(inner) == 1 else d
    return d


def _json_slice(raw: str) -> str:
    a, b = raw.find("{"), raw.rfind("}")
    return raw[a:b + 1] if a >= 0 <= b else raw


class Cloud:
    """Provider that reaches Anthropic/OpenAI ONLY through the local egress proxy (loopback). No API key here."""
    name = "cloud"

    def __init__(self, egress_url: str, secret: str, model: str = "claude-haiku-5-5", daily_cap: int = 200):
        if urlparse(egress_url).hostname not in LOOPBACK:
            raise PalaceError("BAD_CONFIG", "Egress URL must be loopback.", "use 127.0.0.1")
        self.url, self.secret, self.model, self.cap, self.used, self.day = egress_url.rstrip("/"), secret, model, daily_cap, 0, ""

    def chat(self, system: str, user: str, max_tokens: int = 800) -> str | None:
        day = time.strftime("%Y-%m-%d", time.gmtime())
        if day != self.day:
            self.day, self.used = day, 0
        if self.used >= self.cap:
            return None  # daily cloud cap: fall through to local, then rules-only
        self.used += 1
        try:
            r = httpx.post(f"{self.url}/forward", headers={"Authorization": f"Bearer {self.secret}"}, timeout=90, json={
                "host": "api.anthropic.com", "path": "/v1/messages", "json_body": {
                    "model": self.model, "max_tokens": max_tokens, "system": system, "messages": [{"role": "user", "content": user}]}})
            d = r.json()
            return json.loads(d["body"])["content"][0]["text"] if d["status"] == 200 else None
        except Exception:
            return None

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        return None


class HybridRouter(Router):
    """cloud (open-tier prompts only, under the daily cap) -> local -> rules-only."""

    def __init__(self, local: Provider | None, cloud: Cloud | None):
        super().__init__(local)
        self.cloud = cloud

    def cloud_only(self, prompt: "Prompt[CloudOk]") -> str | None:
        """The one door to the cloud: takes only Prompt[CloudOk]; also asserts at runtime (a type-check gap still fails closed)."""
        if prompt.restrictions.flags or prompt.restrictions.rooms or self.cloud is None:
            raise PalaceError("L1_VIOLATION", "A restricted prompt reached the cloud door.")
        return self.cloud.chat(prompt.system, prompt.user)

    def structured_typed(self, prompt: Any, schema: type[BaseModel], max_tokens: int = 800) -> BaseModel | None:
        from palace.keeper.typed import CloudOk, Prompt
        assert isinstance(prompt, Prompt)
        if self.cloud is not None and not prompt.restrictions.flags and not prompt.restrictions.rooms:  # runtime assertion: fail closed
            raw = self.cloud.chat(prompt.system + "\nReply with JSON only.", prompt.user, max_tokens)
            if raw:
                try:
                    return schema.model_validate_json(_json_slice(raw))
                except (ValidationError, ValueError):
                    pass
        _ = CloudOk
        try:
            return self.structured(prompt.system, prompt.user, schema, max_tokens)
        except PalaceError:  # local model down too: rules-only
            return None
