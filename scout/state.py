"""Checkpointable data for the intake portion of the graph."""

from typing import Literal, TypedDict

from scout.models import QA, Request, Scope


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
    status: Literal["running", "paused", "complete", "needs_input"]
    error: RunError
