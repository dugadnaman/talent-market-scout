"""Typed graph for resolving a hiring request before search."""

from typing import Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import interrupt
from pydantic import BaseModel, ConfigDict

from scout.models import QA, NonBlank, Request, Scope
from scout.ports import Decide
from scout.state import State

MAX_CLARIFICATION_ROUNDS = 2


class ClarificationAnswers(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: list[NonBlank]


def _missing_scope_questions(scope: Scope) -> list[str]:
    questions = []
    if not scope.role:
        questions.append("What role are you hiring for?")
    if not scope.location:
        questions.append("Which location should the search cover?")
    if scope.country not in ("us", "in"):
        questions.append("Should the search cover the US or India?")
    return questions


def _route_intake(state: State) -> Literal["clarify", "finish"]:
    return "clarify" if state["status"] == "paused" else "finish"


def _clarify(state: State) -> State:
    payload = interrupt({"kind": "clarify", "questions": state["questions"]})
    reply = ClarificationAnswers.model_validate(payload)
    if len(reply.answers) != len(state["questions"]):
        raise ValueError("Provide one answer per clarification question.")

    qa = [
        QA(question=question, answer=answer)
        for question, answer in zip(state["questions"], reply.answers, strict=True)
    ]
    return {
        "qa": [*state["qa"], *qa],
        "clarification_rounds": state["clarification_rounds"] + 1,
        "status": "running",
    }


def _finish(state: State) -> State:
    return {"status": "complete"} if state["status"] == "running" else {}


def build_graph(
    services: Decide, saver: BaseCheckpointSaver, store: BaseStore
) -> CompiledStateGraph:
    async def intake(state: State) -> State:
        request = Request.model_validate(state["request"])
        qa = state.get("qa", [])
        rounds = state.get("clarification_rounds", 0)
        decision = await services(request.text, list(qa), None)
        questions = decision.questions or _missing_scope_questions(decision.scope)
        update: State = {
            "request": request,
            "scope": decision.scope,
            "aliases": decision.aliases,
            "questions": questions,
            "qa": qa,
            "clarification_rounds": rounds,
            "status": "running",
        }
        if questions and rounds >= MAX_CLARIFICATION_ROUNDS:
            update["status"] = "needs_input"
            update["error"] = {
                "code": "unresolved_scope",
                "message": "Start a new request with a specific role and a location in the US or India.",
            }
        elif questions:
            update["status"] = "paused"
        return update

    graph = StateGraph(State)
    graph.add_node("intake", intake)
    graph.add_node("clarify", _clarify)
    graph.add_node("finish", _finish)
    graph.add_edge(START, "intake")
    graph.add_conditional_edges("intake", _route_intake)
    graph.add_edge("clarify", "intake")
    graph.add_edge("finish", END)
    return graph.compile(checkpointer=saver, store=store)
