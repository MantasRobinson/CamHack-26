from __future__ import annotations


class CuError(RuntimeError):
    """A control-unit error with a contract error code (see docs/interfaces/control_unit.md)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
