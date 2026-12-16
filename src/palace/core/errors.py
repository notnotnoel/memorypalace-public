"""Stable error codes: {code, message, hint}. `message` never carries stored content (INV-15)."""


class PalaceError(Exception):
    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code, self.message, self.hint = code, message, hint

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "message": self.message, "hint": self.hint}


def not_found() -> PalaceError:
    # Used for both "missing" and "not allowed": a caller cannot tell them apart (INV-10).
    return PalaceError("NOT_FOUND", "No such record.", "check the id")


def forbidden(msg: str = "Not permitted for this passport.", hint: str = "") -> PalaceError:
    return PalaceError("FORBIDDEN", msg, hint)


def invalid(msg: str, hint: str = "") -> PalaceError:
    return PalaceError("INVALID", msg, hint)


class StartupError(Exception):
    """The vault is not in a state the daemon may serve from."""
