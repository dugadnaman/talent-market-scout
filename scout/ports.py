"""Dependency contracts for graph nodes."""

from typing import Protocol, runtime_checkable

from scout.models import QA, Attempt, Decision, Page, Plan, Query


class Decide(Protocol):
    async def __call__(
        self, text: str, qa: list[QA], preference: str | None, /
    ) -> Decision: ...


@runtime_checkable
class SearchServices(Protocol):
    async def decide(
        self, text: str, qa: list[QA], preference: str | None, /
    ) -> Decision: ...

    async def choose(self, plan: Plan, history: list[Attempt], /) -> Query: ...

    async def search(self, query: Query, /) -> Page: ...

    async def paginate(self, query: Query, page_size: int, /) -> Page: ...
