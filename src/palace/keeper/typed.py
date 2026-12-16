"""Typed cloud prompts (design §3.6, L1). Only records read through ReadPool[open] can enter a Prompt[CloudOk];
a restricted record has no constructor path into one. Runtime assertions fail closed if a type-check gap exists."""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Final, final

from palace.core.errors import PalaceError
from palace.core.scope import Restrictions
from palace.store.db import is_open_flags
from palace.store.pools import ReadPool

_TOKEN: Final = object()


class CloudOk: ...


class LocalOnly: ...


@final
class Prompt[R: (CloudOk, LocalOnly)]:
    """Built only by build_cloud / build_local in this module."""
    __slots__ = ("system", "user", "ids", "restrictions")

    def __init__(self, token: object, system: str, user: str, ids: tuple[str, ...], restrictions: Restrictions):
        if token is not _TOKEN:
            raise PalaceError("BAD_PROMPT", "Prompts are built by build_cloud / build_local only.")
        self.system, self.user, self.ids, self.restrictions = system, user, ids, restrictions


@dataclass(frozen=True)
class OpenRecord:
    id: str
    text: str


def open_records(pool: ReadPool, ids: list[str]) -> list[OpenRecord]:
    """The only source of cloud-bound text. Refuses any pool but ReadPool[open], and re-checks every row."""
    if pool.tier != "open":
        raise PalaceError("BAD_POOL", "Cloud prompts read only from open.db.")
    out: list[OpenRecord] = []
    with pool.conn() as c:
        for i in ids:
            r: sqlite3.Row | None = c.execute("SELECT id, text, flags FROM items WHERE id=?", (i,)).fetchone()
            if r is not None and is_open_flags(r["flags"]):
                out.append(OpenRecord(r["id"], r["text"]))
    return out


def build_cloud(system: str, records: list[OpenRecord], question: str = "") -> Prompt[CloudOk]:
    body = "\n\n".join(f"[{r.id}] {r.text}" for r in records) + (f"\n\nQuestion: {question}" if question else "")
    return Prompt[CloudOk](_TOKEN, system, body, tuple(r.id for r in records), Restrictions())


def build_local(system: str, user: str, restrictions: Restrictions, ids: tuple[str, ...] = ()) -> Prompt[LocalOnly]:
    return Prompt[LocalOnly](_TOKEN, system, user, ids, restrictions)
