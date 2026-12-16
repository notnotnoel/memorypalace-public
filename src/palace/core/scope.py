"""Scope algebra (design §3.2) and passports (§3.3). Restrictions only ever add up (INV-5)."""
from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, Field, model_validator

from palace.core.errors import PalaceError

FLAGS = frozenset({"local_only", "private", "work", "sealed"})


class Restrictions(BaseModel, frozen=True):
    flags: frozenset[str] = frozenset()
    rooms: frozenset[str] = frozenset()

    @model_validator(mode="after")
    def _known(self) -> Restrictions:
        if not self.flags <= FLAGS:
            raise ValueError("unknown restriction flag")
        return self

    def union(self, *others: Restrictions) -> Restrictions:
        f, r = set(self.flags), set(self.rooms)
        for o in others:
            f |= o.flags
            r |= o.rooms
        return Restrictions(flags=frozenset(f), rooms=frozenset(r))

    @property
    def is_open(self) -> bool:
        return not self.flags

    def covers(self, other: Restrictions) -> bool:
        return other.flags <= self.flags and other.rooms <= self.rooms


OPEN = Restrictions()
PRIVATE = Restrictions(flags=frozenset({"local_only", "private"}))
WORK = Restrictions(flags=frozenset({"local_only", "work"}))


def effective_scope(*parts: Restrictions) -> Restrictions:
    """room default ∪ requested ∪ channel minimum ∪ writer's write floor (INV-5)."""
    return Restrictions().union(*parts)


class Backing(StrEnum):
    LOCAL = "local"
    CLOUD = "cloud"
    UNKNOWN = "unknown"  # treated as cloud


class HttpToken(BaseModel, frozen=True):
    kind: Literal["http"] = "http"


class SocketPeer(BaseModel, frozen=True):
    kind: Literal["socket"] = "socket"
    uid: int


class OwnerStepUp(BaseModel, frozen=True):
    kind: Literal["stepup"] = "stepup"


Channel = Annotated[HttpToken | SocketPeer | OwnerStepUp, Field(discriminator="kind")]


class Clearance(BaseModel, frozen=True):
    level: Literal["none", "open", "restricted"] = "open"
    flags: frozenset[str] = frozenset()  # restricted flags this passport may read

    @model_validator(mode="after")
    def _chk(self) -> Clearance:
        if self.level != "restricted" and self.flags:
            raise ValueError("flags only with restricted clearance")
        if self.level == "restricted" and not self.flags:
            raise ValueError("restricted clearance needs flags")
        return self


class DailyCaps(BaseModel, frozen=True):
    writes: int = 2000
    reads: int = 20000
    captures: int = 200_000  # session capture posts once per tool call, far more often than an agent saves a memory


class Passport(BaseModel, frozen=True):
    agent: str
    backing: Backing = Backing.UNKNOWN
    channel: Channel = HttpToken()
    rooms: frozenset[str] = frozenset()  # "*" = all rooms
    read: Clearance = Clearance()
    write_floor: Restrictions = OPEN
    caps: DailyCaps = DailyCaps()

    def check(self, owner_uid: int | None = None) -> None:
        """Invariants 1-5 of design §3.3; run at issue time and on every request."""
        if self.backing != Backing.LOCAL and self.read.level == "restricted":
            raise PalaceError("BAD_PASSPORT", "Cloud-backed passports are open tier only.")
        if self.read.level == "restricted":
            ch = self.channel
            if isinstance(ch, HttpToken):
                raise PalaceError("BAD_PASSPORT", "Restricted clearance needs an OS-proven caller.")
            if isinstance(ch, SocketPeer) and owner_uid is not None and ch.uid == owner_uid:
                raise PalaceError("BAD_PASSPORT", "Owner-user process cannot hold restricted clearance.")
            if not set(self.read.flags) <= self.write_floor.flags:
                raise PalaceError("BAD_PASSPORT", "No write-down: write floor must cover read flags.")

    def can_read(self, r: Restrictions) -> bool:
        if self.read.level == "none":
            return False
        if not r.flags <= self.read.flags:
            return False
        return "*" in self.rooms or r.rooms <= self.rooms

    @property
    def tier(self) -> Literal["open", "full"]:
        return "full" if self.read.level == "restricted" else "open"


def named_scope(name: str, room: str) -> Restrictions:
    """public | shared (readers need the room grant) | private | work."""
    if name == "public":
        return OPEN
    if name == "shared":
        return Restrictions(rooms=frozenset({room}))
    if name == "private":
        return PRIVATE.union(Restrictions(rooms=frozenset({room})))
    if name == "work":
        return WORK.union(Restrictions(rooms=frozenset({room})))
    raise ValueError("scope must be public, shared, private or work")
