"""Checkpointable graph data."""

from datetime import datetime
from typing import Literal, TypedDict

from scout.models import QA, Attempt, Plan, Posting, Query, Request, Scope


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
