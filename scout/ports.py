"""Dependency contracts for graph nodes."""

from typing import Protocol

from scout.models import QA, Decision


class Decide(Protocol):
    async def __call__(
        self, text: str, qa: list[QA], preference: str | None, /
    ) -> Decision: ...
