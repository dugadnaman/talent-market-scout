import asyncio

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command
from pydantic import ValidationError

from scout.graph import build_graph
from scout.models import QA, Decision, Request, Scope

CLEAR = "Data Analyst, Chicago, USA"
AMBIGUOUS = "Engineer, Texas"
ENGINEERING_QUESTION = "Which kind of engineer?"
LOCATION_QUESTION = "Which part of Texas?"
QUESTIONS = [ENGINEERING_QUESTION, LOCATION_QUESTION]


def _config(thread_id):
    return {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": 64,
        "max_concurrency": 2,
    }


def _scripted_graph(*decisions):
    calls = []
    replies = iter(decisions)

    async def decide(text, qa, preference):
        calls.append((text, list(qa), preference))
        return next(replies)

    return build_graph(decide, InMemorySaver(), InMemoryStore()), calls


def _unclear():
    return Decision(scope=Scope(location="Texas", country="us"), questions=QUESTIONS)


def test_clear_request_skips_interrupt():
    async def run():
        scope = Scope(role="Data Analyst", location="Chicago", country="us")
        graph, calls = _scripted_graph(
            Decision(scope=scope, aliases=["Analytics Analyst"])
        )
        result = await graph.ainvoke({"request": Request(text=CLEAR)}, _config("clear"))

        assert "__interrupt__" not in result
        assert result["status"] == "complete"
        assert result["scope"] == scope
        assert result["aliases"] == ["Analytics Analyst"]
        assert calls == [(CLEAR, [], None)]

    asyncio.run(run())


def test_same_thread_resume_preserves_original_request_and_corrected_scope():
    async def run():
        scope = Scope(role="Electrical Engineer", location="Austin", country="us")
        graph, calls = _scripted_graph(_unclear(), Decision(scope=scope))
        config = _config("correction")
        paused = await graph.ainvoke({"request": Request(text=AMBIGUOUS)}, config)

        assert paused["__interrupt__"][0].value == {
            "kind": "clarify",
            "questions": QUESTIONS,
        }
        assert paused["clarification_rounds"] == 0
        assert paused["qa"] == []
        assert calls == [(AMBIGUOUS, [], None)]

        answers = ["I meant Electrical Engineer", " Austin "]
        result = await graph.ainvoke(Command(resume={"answers": answers}), config)
        qa = [
            QA(question=ENGINEERING_QUESTION, answer=answers[0]),
            QA(question=LOCATION_QUESTION, answer="Austin"),
        ]
        assert result["request"].text == AMBIGUOUS
        assert result["scope"] == scope
        assert result["qa"] == qa
        assert result["clarification_rounds"] == 1
        assert result["status"] == "complete"
        assert "__interrupt__" not in result
        assert calls == [(AMBIGUOUS, [], None), (AMBIGUOUS, qa, None)]

    asyncio.run(run())


def test_two_vague_answers_end_with_restart_guidance():
    async def run():
        graph, calls = _scripted_graph(_unclear(), _unclear(), _unclear())
        config = _config("vague")
        await graph.ainvoke({"request": Request(text=AMBIGUOUS)}, config)
        answer = Command(resume={"answers": ["any", "anywhere"]})
        second_pause = await graph.ainvoke(answer, config)
        assert second_pause["clarification_rounds"] == 1
        assert second_pause["__interrupt__"][0].value["questions"] == QUESTIONS

        result = await graph.ainvoke(answer, config)
        assert result["status"] == "needs_input"
        assert "Start a new request" in result["error"]["message"]
        assert result["clarification_rounds"] == 2
        assert "__interrupt__" not in result
        assert [len(qa) for _, qa, _ in calls] == [0, 2, 4]
        assert [text for text, _, _ in calls] == [AMBIGUOUS] * 3

    asyncio.run(run())


def test_checkpoint_threads_are_isolated():
    async def run():
        scope = Scope(role="Data Analyst", location="Chicago", country="us")
        graph, calls = _scripted_graph(_unclear(), Decision(scope=scope))
        first, second = _config("first"), _config("second")
        await graph.ainvoke({"request": Request(text=AMBIGUOUS)}, first)
        result = await graph.ainvoke({"request": Request(text=CLEAR)}, second)
        first_state = await graph.aget_state(first)

        assert result["status"] == "complete"
        assert result["qa"] == []
        assert first_state.next == ("clarify",)
        assert first_state.values["request"].text == AMBIGUOUS
        assert calls == [(AMBIGUOUS, [], None), (CLEAR, [], None)]

    asyncio.run(run())


@pytest.mark.parametrize(
    ("scope", "word"),
    [
        (Scope(role=" ", location="Chicago", country="us"), "role"),
        (Scope(role="Analyst", location=" ", country="us"), "location"),
        (Scope(role="Analyst", location="Toronto"), "US or India"),
    ],
)
def test_incomplete_scope_cannot_skip_clarification(scope, word):
    async def run():
        graph, _ = _scripted_graph(Decision(scope=scope))
        result = await graph.ainvoke(
            {"request": Request(text="Search")}, _config("invalid")
        )

        assert word in result["__interrupt__"][0].value["questions"][0]

    asyncio.run(run())


def test_whitespace_request_rejected_before_decision():
    async def run():
        graph, calls = _scripted_graph()
        with pytest.raises(ValidationError):
            await graph.ainvoke({"request": {"text": "  "}}, _config("blank"))
        assert calls == []

    asyncio.run(run())


def test_malformed_reply_does_not_record_answers_or_spend_a_round():
    async def run():
        graph, calls = _scripted_graph(_unclear())
        config = _config("malformed")
        await graph.ainvoke({"request": Request(text=AMBIGUOUS)}, config)
        with pytest.raises(ValueError, match="one answer per clarification question"):
            await graph.ainvoke(
                Command(resume={"answers": ["Software Engineer"]}), config
            )
        snapshot = await graph.aget_state(config)
        assert snapshot.values["qa"] == []
        assert snapshot.values["clarification_rounds"] == 0
        assert calls == [(AMBIGUOUS, [], None)]

    asyncio.run(run())
