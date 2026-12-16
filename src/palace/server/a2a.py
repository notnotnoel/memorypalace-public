"""A2A door (R2-14/15): the Palace's own Agent Card, a registry, and per-agent relay/mailbox endpoints. JSON-RPC 1.0 (SendMessage, GetTask, CancelTask)
built on the official a2a-sdk types so the wire format is the standard one."""
from __future__ import annotations

from typing import Any

from a2a.types import AgentCard, Message, Task
from fastapi import APIRouter, Body, Depends, Request
from fastapi.responses import JSONResponse
from google.protobuf import json_format

from palace.bus import relay as bus_relay
from palace.core.errors import PalaceError
from palace.core.scope import Passport
from palace.keeper import ask as ask_mod
from palace.keeper import bus
from palace.keeper.service import Palace
from palace.server import auth

STATE = {"submitted": "TASK_STATE_SUBMITTED", "working": "TASK_STATE_WORKING", "completed": "TASK_STATE_COMPLETED", "failed": "TASK_STATE_FAILED",
         "canceled": "TASK_STATE_CANCELED", "input_required": "TASK_STATE_INPUT_REQUIRED", "held": "TASK_STATE_SUBMITTED", "dead": "TASK_STATE_FAILED",
         "expired": "TASK_STATE_FAILED"}


def card(base: str) -> dict[str, Any]:
    d = {"name": "MemoryPalace", "description": "One memory for all agents. Ask a question and get a cited answer, or send a message to another registered agent through the Palace.",
         "version": "1.0.0", "capabilities": {"streaming": False, "pushNotifications": False}, "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain"],
         "supportedInterfaces": [{"url": f"{base}/a2a", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}],
         "skills": [{"id": "ask", "name": "Ask memory", "description": "Cited answer from the caller's own clearance.", "tags": ["memory"]},
                    {"id": "relay", "name": "Relay", "description": "POST /a2a/agents/{name} to reach a registered agent.", "tags": ["bus"]}]}
    json_format.ParseDict(d, AgentCard())  # validates against the SDK type
    return d


def task_json(task_id: str, ctx: str, state: str, text: str = "", extra: dict[str, Any] | None = None) -> dict[str, Any]:
    d: dict[str, Any] = {"id": task_id, "contextId": ctx, "status": {"state": STATE.get(state, "TASK_STATE_SUBMITTED")}}
    if text:
        d["artifacts"] = [{"artifactId": "answer", "name": "answer", "parts": [{"text": text}]}]
    out = json_format.MessageToDict(json_format.ParseDict(d, Task()))
    if extra:
        out["metadata"] = extra
    return out


def _err(id_: Any, code: int, msg: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": msg}}


def build(P: Palace, base: str = "http://127.0.0.1:7710", passport_dep: Any = None) -> APIRouter:
    r = APIRouter()

    def me(req: Request) -> Passport:
        return auth.passport_for(P, req)

    me_dep = passport_dep or me

    @r.get("/.well-known/agent-card.json", include_in_schema=False)
    def agent_card():
        return card(base)

    @r.get("/a2a/agents")
    def list_agents(p: Passport = Depends(me_dep)):
        return {"agents": bus.visible_agents(P, p)}

    def _text(params: dict[str, Any]) -> tuple[Message, str]:
        m = json_format.ParseDict(params.get("message") or {}, Message())
        return m, "\n".join(pt.text for pt in m.parts if pt.text)

    def dispatch(req: dict[str, Any], p: Passport, to: str | None) -> dict[str, Any]:
        rid, method, params = req.get("id"), req.get("method", ""), req.get("params") or {}
        try:
            if method in ("SendMessage", "message/send"):
                m, text = _text(params)
                if not text.strip():
                    return _err(rid, -32602, "message has no text part")
                if to is None:  # the Palace's own agent: a cited answer at the caller's clearance
                    a = ask_mod.ask(P, p, text, 1500, m.context_id or None)
                    tid = m.task_id or "palace-" + (m.message_id or "q")
                    body = a["answer"] + ("\n\nSources: " + ", ".join(a["citations"]) if a["citations"] else "")
                    return {"jsonrpc": "2.0", "id": rid, "result": {"task": task_json(tid, m.context_id or "ctx", "completed", body)}}
                out = bus.send(P, p, to, text, context_id=m.context_id or None, task_id=m.task_id or None, message_id=m.message_id or None,
                               attach=list(params.get("metadata", {}).get("attach", [])), relay=lambda u, pl: bus_relay.forward(u, pl))
                return {"jsonrpc": "2.0", "id": rid, "result": {"task": task_json(out["task_id"], out["context_id"], out["status"], extra={"held": out["status"] == "held", "hop": out["hop"]})}}
            if method in ("GetTask", "tasks/get"):
                t = bus.tasks_get(P, p, params.get("id", ""))
                return {"jsonrpc": "2.0", "id": rid, "result": task_json(t["id"], t["context_id"], t["state"], "\n".join(m["title"] for m in t["messages"]))}
            if method in ("CancelTask", "tasks/cancel"):
                bus.set_state(P, params.get("id", ""), "canceled")  # noqa: SLF001
                return {"jsonrpc": "2.0", "id": rid, "result": task_json(params.get("id", ""), "", "canceled")}
            return _err(rid, -32601, f"method not supported: {method}")
        except PalaceError as e:
            return _err(rid, -32000, f"{e.code}: {e.message}")

    @r.post("/a2a")
    def palace_agent(body: dict[str, Any] = Body(...), p: Passport = Depends(me_dep)):
        return JSONResponse(dispatch(body, p, None))

    @r.post("/a2a/agents/{name}")
    def relay_agent(name: str, body: dict[str, Any] = Body(...), p: Passport = Depends(me_dep)):
        return JSONResponse(dispatch(body, p, name))

    return r
