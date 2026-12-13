"""Typed routing for hiring intake, clarification, and job search."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import Send, interrupt
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from scout.brief import compose
from scout.jobs import MAX_HTTP_ATTEMPTS, ProviderError
from scout.llm import pack_batches
from scout.metrics import aggregate
from scout.models import QA, Attempt, NonBlank, Plan, Request, Scope
from scout.ports import AnalysisServices, Decide, SearchServices
from scout.preferences import ASSUMPTION_PREFIX, current_profile, supplied_currency
from scout.report import BatchResult, Notes
from scout.search import (
    _tokens,
    allowed_query,
    collect,
    excluded_by_constraints,
    make_plan,
)
from scout.state import BatchInput, State

MAX_CLARIFICATION_ROUNDS = 2


class ClarificationAnswers(BaseModel):
    model_config = ConfigDict(extra="forbid")

    answers: list[NonBlank]


APPROVAL_POLICY = (
    "If evidence is thin, search can broaden up to two times, widening the date window to at most "
    "90 days or trying another approved title or page. Geography stays fixed."
)

ReviewTitle = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)
]


class PlanEdits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    titles: list[ReviewTitle] | None = Field(default=None, min_length=1, max_length=3)
    days: int | None = Field(default=None, ge=1, le=90, strict=True)
    target: int | None = Field(default=None, ge=1, le=240, strict=True)


class PlanApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approved: Literal[True]
    edits: PlanEdits | None = None


def apply_plan_edits(plan: Plan, edits: PlanEdits | None) -> Plan:
    if edits is None:
        return plan
    if edits.titles is not None:
        original = [set(_tokens(title)) for title in plan.titles]
        proposed = [frozenset(_tokens(title)) for title in edits.titles]
        if any(
            not title or not any(base and base <= title for base in original)
            for title in proposed
        ):
            raise ValueError(
                "Each edited title must contain an original title's role terms."
            )
        if len(set(proposed)) != len(proposed):
            raise ValueError("Use distinct search titles.")
    return Plan.model_validate(plan.model_dump() | edits.model_dump(exclude_none=True))


def _missing_scope_questions(scope: Scope) -> list[str]:
    questions = []
    if not scope.role:
        questions.append("What role are you hiring for?")
    if not scope.location:
        questions.append("Which location should the search cover?")
    if scope.country not in ("us", "in"):
        questions.append("Should the search cover the US or India?")
    return questions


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
    result: State = {}
    if "postings" in state:
        result["postings"] = sorted(state["postings"], key=lambda posting: posting.id)
    if state["status"] == "running":
        result["status"] = "complete"
    return result


def _plan(state: State) -> State:
    plan = make_plan(
        state["scope"], state["request"].target, 0, aliases=state["aliases"]
    )
    return {
        "as_of": datetime.now(UTC),
        "plan": plan,
        "plans": [plan],
        "round_index": 0,
        "attempts": [],
        "postings": [],
        "warnings": state.get("warnings", []),
    }


def _approve(state: State) -> State:
    reply = interrupt(
        {"kind": "approve", "plan": state["plan"].model_dump(mode="json")}
    )
    approval = PlanApproval.model_validate(reply)
    original = state["plan"]
    plan = apply_plan_edits(original, approval.edits)
    return {
        "plan": plan,
        "plans": state["plans"] if plan == original else [*state["plans"], plan],
        "status": "running",
    }


def _broaden(state: State) -> State:
    next_round = state["round_index"] + 1
    previous = state["plan"]
    plan = previous.model_copy(
        update={"days": min(90, max(previous.days + 30, (30, 60, 90)[next_round]))}
    )
    return {"round_index": next_round, "plan": plan, "plans": [*state["plans"], plan]}


def _search_error(state: State, error: ProviderError) -> State:
    guidance = {
        "auth": "Check the Gemini and Adzuna application credentials.",
        "config_missing": "Configure the Adzuna application credentials.",
        "budget_exhausted": "The request budget was reached.",
        "tool_invalid": "Try a more specific role and location.",
    }.get(error.code, "Try again after checking provider availability and quota.")
    return {
        "error": {"code": error.code, "message": guidance},
        "warnings": [*state["warnings"], f"Search stopped ({error.code}). {guidance}"],
    }


def _no_matches(state: State) -> State:
    excluded = any(
        warning.startswith("Excluded ") for warning in state.get("warnings", [])
    )
    message = (
        "Matching postings were found in the target market, but none stated your requested seniority or work mode in the available title or snippet. Try removing the seniority or work-mode constraint."
        if excluded
        else "No relevant postings found. Try a broader role or another location."
    )
    return {
        "status": "insufficient",
        "error": {
            "code": "no_matches",
            "message": message,
        },
    }


def _assess(state: State) -> State:
    count = len(state["postings"])
    if "error" in state:
        if count:
            return {"status": "partial"}
        success = any(attempt.error is None for attempt in state["attempts"])
        return {"status": "insufficient" if success else "failed"}
    if count >= min(30, state["plan"].target) or state["round_index"] < 2:
        return {}
    if not count:
        return _no_matches(state)
    return {
        "status": "partial",
        "warnings": [
            *state["warnings"],
            f"Only {count} unique relevant postings after three rounds.",
        ],
    }


def _route_assess(state: State) -> Literal["broaden", "finish"]:
    if state["status"] != "running" or len(state["postings"]) >= min(
        30, state["plan"].target
    ):
        return "finish"
    return "broaden"


def build_graph(
    services: Decide | SearchServices, saver: BaseCheckpointSaver, store: BaseStore
) -> CompiledStateGraph:
    search_services = services if isinstance(services, SearchServices) else None
    decide = search_services.decide if search_services is not None else services
    # Captured once when the per-run graph is built. Resumes need no profile header.
    profile = current_profile.get()

    def finish(state: State) -> State:
        if (
            profile is not None
            and state["request"].remember
            and state["status"] == "complete"
            and state.get("brief")
        ):
            currency = supplied_currency(
                state["request"].text, state["qa"], state["scope"].currency
            )
            if currency is not None:
                profile.save(store, currency)
        return _finish(state)

    def route_intake(state: State) -> Literal["clarify", "plan", "finish"]:
        if state["status"] == "paused":
            return "clarify"
        if state["status"] == "running" and search_services is not None:
            return "plan"
        return "finish"

    async def intake(state: State) -> State:
        request = Request.model_validate(state["request"])
        qa = state.get("qa", [])
        rounds = state.get("clarification_rounds", 0)
        remembered = (
            profile.read(store) if profile is not None and request.remember else None
        )
        try:
            decision = await decide(request.text, list(qa), remembered)
        except ProviderError as exc:
            return {
                "request": request,
                "status": "failed",
                "error": {
                    "code": exc.code,
                    "message": "Intake could not complete. Check Gemini access and quota, then try again.",
                },
            }
        scope = decision.scope
        supplied = supplied_currency(request.text, qa, scope.currency)
        assumptions = []
        if supplied is not None:
            scope = scope.model_copy(update={"currency": supplied})
        elif remembered is not None:
            scope = scope.model_copy(update={"currency": remembered})
            assumptions.append(f"{ASSUMPTION_PREFIX} {remembered}.")
        questions = decision.questions or _missing_scope_questions(scope)
        update: State = {
            "request": request,
            "scope": scope,
            "warnings": assumptions,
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
    graph.add_node("finish", finish)
    graph.add_edge(START, "intake")
    graph.add_conditional_edges(
        "intake",
        route_intake,
        ["clarify", "plan", "finish"] if search_services else ["clarify", "finish"],
    )
    if search_services is not None:
        analysis = (
            search_services if isinstance(search_services, AnalysisServices) else None
        )
        _add_search(graph, search_services, dispatch=analysis is not None)
        if analysis is not None:
            _add_analysis(graph, analysis)
    graph.add_edge("clarify", "intake")
    graph.add_edge("finish", END)
    return graph.compile(checkpointer=saver, store=store)


def _add_search(graph: StateGraph, services: SearchServices, *, dispatch: bool) -> None:
    def route_assess(state: State) -> Literal["broaden", "dispatch", "finish"]:
        route = _route_assess(state)
        if route == "finish" and dispatch and state["postings"]:
            return "dispatch"
        return route

    async def select(state: State) -> State:
        try:
            query = await services.choose(state["plan"], list(state["attempts"]))
            if not allowed_query(query, state["plan"], state["attempts"]):
                raise ProviderError("tool_invalid")
        except ProviderError as exc:
            return {"query": None, **_search_error(state, exc)}
        return {"query": query}

    async def fetch(state: State) -> State:
        query = state["query"]
        if query is None:
            return {}
        plan = state["plan"]
        postings = list(state["postings"])
        attempts = list(state["attempts"])
        warnings = list(state["warnings"])
        page_size = min(30, plan.target)
        for page_index in range(2):
            try:
                if len(attempts) >= MAX_HTTP_ATTEMPTS:
                    raise ProviderError("budget_exhausted")
                if page_index == 0:
                    page = await services.search(query)
                else:
                    page = await services.paginate(query, page_size)
            except ProviderError as exc:
                attempts.append(
                    Attempt(query=query, received=0, added=0, error=exc.code)
                )
                return {
                    "postings": postings,
                    "attempts": attempts,
                    **_search_error({**state, "warnings": warnings}, exc),
                }
            received = len(page.items) + page.dropped
            if page.dropped:
                warnings.append(f"Dropped {page.dropped} malformed postings.")
            excluded = excluded_by_constraints(page, state["scope"], plan.titles)
            if excluded:
                warnings.append(
                    f"Excluded {excluded} postings with unmatched or unknown work mode or seniority."
                )
            after = collect(postings, page, state["scope"], aliases=plan.titles)[
                : plan.target
            ]
            added = len(after) - len(postings)
            attempts.append(Attempt(query=query, received=received, added=added))
            postings = after
            if not added or len(postings) >= plan.target:
                break
            # Adzuna uses page-number offsets, so a query keeps one page size.
            query = query.model_copy(update={"page": query.page + 1})
            if not allowed_query(query, plan, attempts):
                break
        return {"postings": postings, "attempts": attempts, "warnings": warnings}

    graph.add_node("plan", _plan)
    graph.add_node("select", select)
    graph.add_node("fetch", fetch)
    graph.add_node("assess", _assess)
    graph.add_node("broaden", _broaden)
    graph.add_node("approve", _approve)
    graph.add_conditional_edges(
        "plan",
        lambda state: "approve" if state["request"].review else "select",
        ["approve", "select"],
    )
    graph.add_edge("approve", "select")
    graph.add_edge("select", "fetch")
    graph.add_edge("fetch", "assess")
    graph.add_conditional_edges(
        "assess",
        route_assess,
        ["broaden", "finish", "dispatch"] if dispatch else ["broaden", "finish"],
    )
    graph.add_edge("broaden", "select")


def _dispatch(state: State) -> State:
    if not state["postings"]:
        return {"batches": [], **_no_matches(state)}
    try:
        return {"batches": pack_batches(state["postings"])}
    except ProviderError as exc:
        return {
            "status": "failed",
            "error": {
                "code": exc.code,
                "message": "The matched postings could not be batched safely.",
            },
        }


def _route_dispatch(state: State) -> Literal["finish"] | list[Send]:
    return [
        Send("extract", {"batch": batch}) for batch in state.get("batches", [])
    ] or "finish"


def _merge(state: State) -> State:
    results = dict(sorted(state["results"].items()))
    scope = state["scope"]
    currency = scope.currency or ("INR" if scope.country == "in" else "USD")
    stats = aggregate(
        state["postings"],
        results,
        state["as_of"],
        currency,
        partial=state["status"] == "partial",
    )
    failures = [result for result in results.values() if result.error is not None]
    if not stats.analysed:
        code = failures[0].error if failures else "model_invalid"
        return {
            "status": "failed",
            "error": {
                "code": code or "model_invalid",
                "message": "No posting analyses succeeded. Check Gemini quota and try again.",
            },
        }
    warnings = list(state["warnings"])
    if failures:
        codes = ", ".join(
            sorted({result.error for result in failures if result.error is not None})
        )
        warnings.append(f"Skipped {len(failures)} analysis batches ({codes}).")
    return {
        "stats": stats,
        "status": "partial" if failures or state["status"] == "partial" else "running",
        "warnings": warnings,
    }


def _add_analysis(graph: StateGraph, services: AnalysisServices) -> None:
    async def extract(state: BatchInput) -> State:
        batch = state["batch"]
        try:
            result = await services.extract(batch)
        except ProviderError as exc:
            result = BatchResult(index=batch.index, rows=[], error=exc.code)
        return {"results": {batch.index: result}}

    async def compose_brief(state: State) -> State:
        stats = state["stats"]
        assumptions = [
            note for note in state["warnings"] if note.startswith(ASSUMPTION_PREFIX)
        ]
        warnings = [
            note for note in state["warnings"] if not note.startswith(ASSUMPTION_PREFIX)
        ]
        partial = state["status"] == "partial"
        try:
            draft = await services.draft(stats, state["plan"])
        except ProviderError as exc:
            draft = None
            warnings.append(f"Used the default brief choices ({exc.code}).")
            partial = partial or exc.code != "model_invalid"
        notes = Notes(
            as_of=state["as_of"],
            scope=state["scope"],
            qa=state["qa"],
            plans=state["plans"],
            attempts=state["attempts"],
            fetched=sum(attempt.received for attempt in state["attempts"]),
            matched=stats.matched,
            analysed=stats.analysed,
            warnings=warnings,
            assumptions=assumptions,
        )
        brief = compose(stats, draft, notes, partial=partial)
        return {"brief": brief, "status": "partial" if partial else "complete"}

    graph.add_node("dispatch", _dispatch)
    graph.add_node("extract", extract)
    graph.add_node("merge", _merge)
    graph.add_node("compose", compose_brief)
    graph.add_conditional_edges("dispatch", _route_dispatch, ["extract", "finish"])
    graph.add_edge("extract", "merge")
    graph.add_conditional_edges(
        "merge",
        lambda state: "finish" if state["status"] == "failed" else "compose",
        ["finish", "compose"],
    )
    graph.add_edge("compose", "finish")
