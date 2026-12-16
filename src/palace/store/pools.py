"""Typed read pools (design §3.5). Open pool never receives full.db's path (INV-3, INV-8)."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Literal

from palace.core.scope import Passport
from palace.store.db import connect


class ReadPool:
    def __init__(self, path: Path, tier: Literal["open", "full"]):
        self._path, self.tier = path, tier

    @contextmanager
    def conn(self):
        c = connect(self._path, readonly=True)
        try:
            yield c
        finally:
            c.close()


class Pools:
    def __init__(self, index_dir: Path):
        self.open = ReadPool(index_dir / "open.db", "open")
        self._full = ReadPool(index_dir / "full.db", "full")

    def for_passport(self, p: Passport) -> ReadPool:
        return self._full if p.tier == "full" else self.open

    def full(self) -> ReadPool:
        """Owner/Keeper code only; visitor code never calls this."""
        return self._full
