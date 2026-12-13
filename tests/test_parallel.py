import asyncio
from collections import Counter
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from google.genai.errors import ClientError
from langgraph.graph import END, START, StateGraph

from scout.graph import _add_analysis, _finish
from scout.jobs import ProviderError
from scout.llm import pack_batches
from scout.metrics import aggregate
from scout.models import Plan, Posting, Scope
from scout.report import BatchResult, Draft, Extraction
from scout.runtime import RunBudget
from scout.state import State, merge_by_index

NOW = datetime(2026, 12, 13, tzinfo=UTC)
PLAN = Plan(titles=["Analyst"], location="Chicago", country="us", days=30, target=201)
SCOPE = Scope(role="Analyst", location="Chicago", country="us")


def _rows(batch):
    return [Extraction(id=post.id, skills=["SQL"]) for post in batch.items]


class FakeAnalysis:
    def __init__(self, *, reverse=False, failed=None):
        self.reverse = reverse
        self.failed = failed
        self.second_done = asyncio.Event()
        self.seen = Counter()
        self.finished = []
        self.active = 0
        self.peak = 0
        self.drafts = 0

    async def extract(self, batch):
        self.active += 1
        self.peak = max(self.peak, self.active)
        self.seen.update(post.id for post in batch.items)
        try:
            if self.reverse and batch.index == 0:
                await asyncio.wait_for(self.second_done.wait(), timeout=2)
            if batch.index == self.failed:
                raise ProviderError("model_invalid")
            return BatchResult(index=batch.index, rows=_rows(batch))
        finally:
            self.finished.append(batch.index)
            self.active -= 1
            if batch.index == 1:
                self.second_done.set()

    async def draft(self, stats, plan):
        self.drafts += 1
        return Draft(focus_key="volume", title_index=0, skill_keys=["skill/SQL"])


def _posts(count):
    return [
        Posting(
            id=f"ad-{index:03}",
            title="Analyst",
            place="Chicago",
            snippet="SQL",
            employer=f"Employer {index % 12}",
            created=NOW,
            predicted=False,
            low=50_000 + index,
            high=60_000 + index,
            currency="USD",
            period="year",
        )
        for index in range(count)
    ]


async def _analyse(posts, services, concurrency):
    graph = StateGraph(State)
    graph.add_node("finish", _finish)
    graph.add_edge(START, "dispatch")
    graph.add_edge("finish", END)
    _add_analysis(graph, services)
    state = {
        "postings": posts,
        "scope": SCOPE,
        "plan": PLAN,
        "plans": [PLAN],
        "status": "running",
        "as_of": NOW,
        "qa": [],
        "attempts": [],
        "warnings": [],
    }
    updates = Counter()
    async for mode, value in graph.compile().astream(
        state, {"max_concurrency": concurrency}, stream_mode=["updates", "values"]
    ):
        if mode == "updates":
            updates.update(value.keys())
        else:
            state = value
    return state, updates


@pytest.mark.parametrize("concurrency", [1, 2])
def test_201_postings_merge_once_and_match_sequential_metrics(concurrency):
    async def run():
        posts = _posts(201)
        services = FakeAnalysis(reverse=concurrency == 2)
        seeded_sequential = {
            batch.index: BatchResult(index=batch.index, rows=_rows(batch))
            for batch in pack_batches(posts)
        }
        state, updates = await _analyse(list(reversed(posts)), services, concurrency)
        assert state["status"] == "complete"
        assert updates["extract"] == 11
        assert updates["merge"] == updates["compose"] == services.drafts == 1
        assert services.peak == concurrency
        if concurrency == 2:
            assert services.finished.index(1) < services.finished.index(0)
        else:
            assert services.finished == list(range(11))
        assert services.seen == {post.id: 1 for post in posts}
        assert state["brief"].stats == aggregate(posts, seeded_sequential, NOW, "USD")
        assert state["brief"].stats.analysed == 201

    asyncio.run(run())


def test_failed_batch_keeps_only_successful_skill_evidence():
    async def run():
        state, updates = await _analyse(
            _posts(41), FakeAnalysis(reverse=True, failed=1), 2
        )
        assert updates["merge"] == updates["compose"] == 1
        assert state["status"] == "partial"
        stats = state["brief"].stats
        assert (stats.matched, stats.analysed) == (41, 21)
        metric = next(metric for metric in stats.metrics if metric.key == "skill/SQL")
        assert metric.ids == [f"ad-{index:03}" for index in [*range(20), 40]]
        assert (
            "Skipped 1 analysis batches (model_invalid)."
            in state["brief"].notes.warnings
        )

    asyncio.run(run())


def test_zero_batches_finish_without_workers_or_brief():
    async def run():
        services = FakeAnalysis()
        state, updates = await _analyse([], services, 2)
        assert state["status"] == "insufficient"
        assert state["error"]["code"] == "no_matches"
        assert updates["extract"] == updates["merge"] == updates["compose"] == 0
        assert "brief" not in state and services.drafts == 0

    asyncio.run(run())


def test_reducer_ignores_identical_replay_and_rejects_conflicts():
    result = BatchResult(index=0, rows=[Extraction(id="a", skills=[])])
    assert merge_by_index({0: result}, {0: result.model_copy(deep=True)}) == {0: result}
    with pytest.raises(ValueError, match="Conflicting results"):
        merge_by_index({0: result}, {0: BatchResult(index=0, rows=[], error="timeout")})
    with pytest.raises(ValueError, match="Result index"):
        merge_by_index({}, {1: result})


def test_parallel_model_calls_share_slots_and_attempt_budget():
    async def run():
        budget = RunBudget(model_limit=3)
        two_started = asyncio.Event()
        release = asyncio.Event()
        active = peak = 0

        async def invoke(prompt):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            if active == 2:
                two_started.set()
            try:
                await release.wait()
                return prompt
            finally:
                active -= 1

        with budget.active():
            runnable = SimpleNamespace(ainvoke=invoke)
            tasks = [
                asyncio.create_task(budget.call_model(runnable, str(i)))
                for i in range(8)
            ]
            try:
                await asyncio.wait_for(two_started.wait(), timeout=2)
            finally:
                release.set()
            results = await asyncio.gather(*tasks, return_exceptions=True)
        assert peak == 2
        assert budget.model_attempts == 3
        assert sum(isinstance(result, str) for result in results) == 3
        assert [
            str(result) for result in results if isinstance(result, ProviderError)
        ] == ["budget_exhausted"] * 5

    asyncio.run(run())


def test_serial_model_slot_blocks_queued_attempts_after_rate_limit():
    async def run():
        budget = RunBudget(model_concurrency=1)
        calls = []

        async def invoke(prompt):
            calls.append(prompt)
            raise ClientError(429, {"message": "synthetic quota failure"})

        with budget.active():
            runnable = SimpleNamespace(ainvoke=invoke)
            results = await asyncio.gather(
                *(budget.call_model(runnable, str(i)) for i in range(4)),
                return_exceptions=True,
            )
        assert calls == ["0"]
        assert budget.model_attempts == 1
        assert [str(result) for result in results] == ["rate_limit"] * 4

    asyncio.run(run())
