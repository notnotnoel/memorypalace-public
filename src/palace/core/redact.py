
class Redacted[T]:
    """Holds content so that repr/str/logging never print it (INV-15)."""

    __slots__ = ("_v",)

    def __init__(self, v: T) -> None:
        self._v = v

    def reveal(self) -> T:
        return self._v

    def __repr__(self) -> str:
        return "«redacted»"

    __str__ = __repr__
