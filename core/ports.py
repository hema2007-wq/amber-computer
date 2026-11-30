"""What the core needs from the outside world. Adapters implement these."""

from typing import Literal, Protocol

from core.contracts import Kind, Strict


class Lookup(Strict):
    status: Literal["found", "absent", "unknown"]
    receipt: str | None = None


class ToolRejected(Exception):
    """The tool refused the request for a reason that retrying will not fix."""


class EffectTool(Protocol):
    kind: Kind
    supports_lookup: bool
    prevents_duplicates: bool
    absence_is_final: bool  # True only if "absent" also means it cannot arrive later

    def perform(self, key: str, payload: dict) -> str: ...

    def lookup(self, key: str) -> Lookup: ...

    def read_back(self, receipt: str) -> dict | None:
        """The record as the owning system holds it."""

    def live_conflict(self, payload: dict) -> str | None:
        """Why the outside system already rules this out. Raise if it cannot be read."""
