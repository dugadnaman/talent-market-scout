"""Checkpointable graph data."""

from datetime import datetime
from typing import Annotated, Literal, TypedDict

from scout.models import QA, Attempt, Batch, Plan, Posting, Query, Request, Scope
from scout.report import BatchResult, Brief, Stats


def merge_by_index(
    previous: dict[int, BatchResult], update: dict[int, BatchResult]
) -> dict[int, BatchResult]:
    for index, result in update.items():
        if index != result.index:
            raise ValueError("Result index must match its batch key.")
        if index in previous and previous[index] != result:
            raise ValueError("Conflicting results for the same batch index.")
    return previous | update


class BatchInput(TypedDict):
    batch: Batch


class RunError(TypedDict):
    code: str
    message: str


class State(TypedDict, total=False):
    request: Request
    scope: Scope
    aliases: list[str]
    questions: list[str]
    qa: list[QA]
    clarification_rounds: int
    as_of: datetime
    plan: Plan
    plans: list[Plan]
    round_index: int
    query: Query | None
    attempts: list[Attempt]
    postings: list[Posting]
    warnings: list[str]
    batches: list[Batch]
    results: Annotated[dict[int, BatchResult], merge_by_index]
    stats: Stats
    brief: Brief
    status: Literal[
        "running",
        "paused",
        "complete",
        "partial",
        "needs_input",
        "insufficient",
        "failed",
    ]
    error: RunError
