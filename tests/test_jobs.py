import asyncio
import logging

import httpx
import pytest
from langchain_core.messages import AIMessage

from scout.config import Settings
from scout.jobs import AdzunaSearch, ProviderError
from scout.models import Plan, Query
from scout.tools import JobsTool

SETTINGS = Settings(adzuna_app_id="test-id", adzuna_app_key="test-secret")
PLAN = Plan(
    titles=["C++ Engineer"], location="Chicago, IL", country="us", days=30, target=15
)
QUERY = Query(
    title=PLAN.titles[0], location=PLAN.location, country="us", days=30, page=1
)


class Model:
    def __init__(self, *messages):
        self.messages = iter(messages)
        self.prompts = []
        self.tools = []

    def bind_tools(self, tools):
        self.tools = tools
        return self

    async def ainvoke(self, prompt):
        self.prompts.append(prompt)
        return next(self.messages)


def _call(**updates):
    return {"name": "search_jobs", "args": QUERY.model_dump() | updates, "id": "tool-1"}


def test_corrected_selection_invokes_bound_tool_and_encodes_query():
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"results": [], "count": 0})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            model = Model(
                AIMessage(content=""), AIMessage(content="", tool_calls=[_call()])
            )
            tool = JobsTool(model, AdzunaSearch(client, SETTINGS))
            query = await tool.choose(PLAN, [])
            assert requests == []
            assert model.tools == [tool.tool]
            assert "previous response was invalid" in model.prompts[1]
            assert query == QUERY
            page = await tool.search(query)
            assert page.items == []
            assert page.provider_total == 0

    asyncio.run(run())
    (request,) = requests
    assert request.url.path == "/v1/api/jobs/us/search/1"
    assert request.url.params["what"] == "C++ Engineer"
    assert request.url.params["where"] == "Chicago, IL"
    assert request.url.params["max_days_old"] == "30"
    assert request.url.params["results_per_page"] == "15"
    assert request.extensions["timeout"]["connect"] == 3
    assert request.extensions["timeout"]["read"] == 8


@pytest.mark.parametrize(
    "calls",
    [
        [],
        [_call(), _call()],
        [_call(country="in")],
        [_call(location="Boston")],
        [_call(title="Designer")],
        [_call(days=60)],
        [_call(page=2)],
        [_call(page="1")],
        [_call() | {"name": "other_tool"}],
    ],
)
def test_invalid_selection_can_never_fetch(calls):
    def respond(_):
        pytest.fail("Rejected tool calls must never reach Adzuna")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            message = AIMessage(content="", tool_calls=calls)
            model = Model(message, message)
            tool = JobsTool(model, AdzunaSearch(client, SETTINGS))
            with pytest.raises(ProviderError, match="^tool_invalid$"):
                await tool.choose(PLAN, [])
            with pytest.raises(ProviderError, match="^tool_invalid$"):
                await tool.tool.ainvoke(QUERY.model_dump())
            assert len(model.prompts) == 2

    asyncio.run(run())


@pytest.mark.parametrize(
    ("status", "retry_after", "budget", "expected_calls", "code"),
    [
        (401, None, 6, 1, "auth"),
        (403, None, 6, 1, "auth"),
        (429, "0", 6, 2, "rate_limit"),
        (429, "10", 6, 1, "rate_limit"),
        (429, "0", 1, 1, "rate_limit"),
        (503, None, 6, 2, "provider_http_error"),
    ],
)
def test_http_errors_are_bounded_and_redacted(
    status, retry_after, budget, expected_calls, code, caplog
):
    caplog.set_level(logging.INFO, logger="httpx")
    count = 0

    def respond(_):
        nonlocal count
        count += 1
        headers = {"Retry-After": retry_after} if retry_after else {}
        return httpx.Response(
            status, headers=headers, text="sensitive provider payload"
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            provider = AdzunaSearch(client, SETTINGS, budget=budget)
            with pytest.raises(ProviderError, match=f"^{code}$") as exc:
                await provider.search(QUERY)
            assert exc.value.__cause__ is None
            assert provider.attempts == expected_calls

    asyncio.run(run())
    assert count == expected_calls
    assert "test-secret" not in caplog.text


def test_timeout_retry_spends_remaining_budget():
    count = 0

    def respond(request):
        nonlocal count
        count += 1
        if count == 1:
            raise httpx.ReadTimeout("sensitive URL", request=request)
        return httpx.Response(200, json={"results": []})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            provider = AdzunaSearch(client, SETTINGS, budget=2)
            assert (await provider.search(QUERY)).items == []
            with pytest.raises(ProviderError, match="^budget_exhausted$"):
                await provider.search(QUERY)

    asyncio.run(run())
    assert count == 2


@pytest.mark.parametrize(
    "payload", [[], {"results": "missing"}, {"results": [], "count": -1}]
)
def test_invalid_top_level_response_fails(payload):
    async def run():
        transport = httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(ProviderError, match="^bad_payload$"):
                await AdzunaSearch(client, SETTINGS).search(QUERY)

    asyncio.run(run())


def test_malformed_rows_are_counted_and_missing_pay_metadata_stays_unknown():
    payload = {
        "count": 4,
        "results": [
            None,
            {"id": "bad", "title": "Engineer"},
            {
                "id": "good",
                "title": "C++ Engineer",
                "location": {"area": ["US", "Illinois", "Chicago"]},
                "salary_min": 70000,
                "salary_is_predicted": "unspecified",
                "created": "2026-12-12T12:00:00-06:00",
            },
            {
                "id": "disclosed",
                "title": "Data Analyst",
                "location": {"area": ["US", "Illinois", "Chicago"]},
                "salary_min": 80000,
                "salary_max": 95000,
                "salary_is_predicted": "0",
            },
        ],
    }

    async def run():
        transport = httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
        async with httpx.AsyncClient(transport=transport) as client:
            page = await AdzunaSearch(client, SETTINGS).search(QUERY)
        posting, disclosed = page.items
        assert page.dropped == 2
        assert posting.place == "US, Illinois, Chicago"
        assert posting.low == 70000
        assert posting.predicted is None
        assert posting.currency == "USD"
        assert posting.period == "year"
        assert posting.created.isoformat() == "2026-12-12T18:00:00+00:00"
        assert disclosed.predicted is False
        assert disclosed.currency == "USD"
        assert disclosed.period == "year"

    asyncio.run(run())


def test_india_salary_defaults_and_string_predicted_flags():
    in_query = QUERY.model_copy(update={"country": "in", "location": "Bangalore"})
    payload = {
        "count": 2,
        "results": [
            {
                "id": "in-real",
                "title": "AI Engineer",
                "location": {"area": ["India", "Karnataka", "Bangalore"]},
                "salary_min": 1500000,
                "salary_max": 2200000,
                "salary_is_predicted": "0",
            },
            {
                "id": "in-pred",
                "title": "AI Engineer",
                "location": {"area": ["India", "Karnataka", "Bangalore"]},
                "salary_min": 1200000,
                "salary_max": 1200000,
                "salary_is_predicted": "1",
            },
        ],
    }

    async def run():
        transport = httpx.MockTransport(lambda _: httpx.Response(200, json=payload))
        async with httpx.AsyncClient(transport=transport) as client:
            page = await AdzunaSearch(client, SETTINGS).search(in_query)
        real_post, pred_post = page.items
        assert real_post.currency == "INR" and real_post.period == "year"
        assert real_post.predicted is False
        assert pred_post.currency == "INR" and pred_post.period == "year"
        assert pred_post.predicted is True

    asyncio.run(run())
