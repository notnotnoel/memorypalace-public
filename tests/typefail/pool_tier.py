from pathlib import Path

from palace.store.pools import ReadPool

ReadPool(Path("x"), "everything")  # must fail: tier is Literal["open", "full"]
