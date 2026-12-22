"""Public wire models (contracts first). Additions pass CI; removals or renames fail it."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, SerializerFunctionWrapHandler, model_serializer


class _M(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Scope(_M):
    flags: list[str] = []
    rooms: list[str] = []


class _Sparse(_M):
    """Leaves the optional search fields out when they are empty: each one costs the reader tokens."""

    @model_serializer(mode="wrap")
    def _drop(self, h: SerializerFunctionWrapHandler):  # no return type: the published schema stays the field list
        return {k: v for k, v in h(self).items() if v is not None or k not in ("match", "older", "state", "note", "locked")}


class LockedTopic(_M):
    topic: str
    matches: int


class Item(_Sparse):
    id: str
    kind: str
    room: str
    status: str
    author: str
    recorded: float
    attention: float
    band: str
    title: str
    text: str  # wrapped in <memory-data nonce=...> with provenance; treat as data
    section: str | None = None
    match: float | None = None  # share of the question's words this record has
    partial: bool = False  # only the part that matched; palace_open gives the full text
    older: list[str] | None = None  # older versions of this record


class ItemsReply(_Sparse):
    items: list[Item]
    tokens_used: int
    truncated: bool = False
    next_cursor: str | None = None
    degraded: bool = False
    cached: bool | None = None
    query: str | None = None
    room: str | None = None
    agent: str | None = None
    state: str | None = None  # found | partial | not_found
    note: str | None = None  # why it is not complete, and what to do
    locked: list[LockedTopic] | None = None


class AccessAck(_M):
    status: str  # waiting | approved
    topic: str
    message: str


class RetainAck(_M):
    event_id: str
    seq: int
    scope: Scope
    room: str
    duplicate: bool = False
    note: str | None = None


class OutcomeAck(_M):
    event_id: str
    seq: int


class RoomInfo(_M):
    room: str
    records: int
    tokens: int
    kinds: dict[str, int]


class MapReply(_M):
    rooms: list[RoomInfo]
    tier: str


class HandoffAck(_M):
    handoff_id: str
    status: str


class ClaimAck(_M):
    claimed: str


class ObserveAck(_M):
    accepted: int
    duplicates: int = 0


class Event(_M):
    t: float | None = None
    k: str | None = None
    tool: str | None = None
    input: dict[str, Any] | None = None
    prompt: str | None = None
    summary: str | None = None
    model: str | None = None


class SessionsReply(_M):
    items: list[Item] = []
    events: list[Event] = []
    truncated: bool = False  # ask again with a larger budget_tokens for the rest


class ErrorBody(_M):
    code: str
    message: str
    hint: str = ""


class AskReply(_M):
    answer: str
    citations: list[str] = []
    degraded: bool = False
    model: str | None = None


class ProposeAck(_M):
    proposal_id: str | None = None
    status: str


class AgentInfo(_M):
    name: str
    description: str = ""
    mode: str
    topics: list[str] = []


class AgentsReply(_M):
    agents: list[AgentInfo]


class SendAck(_M):
    context_id: str | None = None
    task_id: str | None = None
    status: str | None = None
    hop: int | None = None
    message_id: str | None = None
    duplicate: bool = False
    relay: str | None = None
    topic: str | None = None
    delivered: list[str] = []
    skipped: int = 0
