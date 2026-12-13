import asyncio

import httpx
import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command

from scout.config import Settings
from scout.graph import build_graph
from scout.jobs import AdzunaSearch, ProviderError
from scout.models import Decision, Page, Posting, Query, Request, Scope
from scout.search import collect
from scout.tools import JobsTool

SCOPE = Scope(role="Data Analyst", location="Chicago, IL", country="us")


def _posting(identifier, **kwargs):
    return Posting.model_validate(
        {
            "id": str(identifier),
            "title": "Data Analyst",
            "place": "US, Illinois, Chicago",
        }
        | kwargs
    )


def _query(plan, page=1):
    return Query(
        title=plan.titles[0],
        location=plan.location,
        country=plan.country,
        days=plan.days,
        page=page,
    )


class Services:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.queries = []
        self.plans = []

    async def decide(self, text, qa, preference):
        if text == "Analyst" and not qa:
            return Decision(
                scope=Scope(), questions=["Which kind of analyst and where?"]
            )
        return Decision(scope=SCOPE)

    async def choose(self, plan, history):
        self.plans.append(plan)
        return _query(plan)

    async def search(self, query):
        self.queries.append(query)
        response = next(self.responses)
        if isinstance(response, ProviderError):
            raise response
        return response

    async def paginate(self, query, page_size):
        assert page_size == 30
        return await self.search(query)


def _graph(services):
    return build_graph(services, InMemorySaver(), InMemoryStore())


def _config(thread="test"):
    return {"configurable": {"thread_id": thread}, "recursion_limit": 64}


async def _run(services):
    return await _graph(services).ainvoke(
        {"request": Request(text="Data Analyst, Chicago, IL")}, _config()
    )


def test_thirty_unique_matches_stop_after_one_round_and_page():
    services = Services(Page(items=[_posting(index) for index in reversed(range(30))]))
    result = asyncio.run(_run(services))
    assert result["status"] == "complete"
    assert result["round_index"] == 0
    assert len(services.queries) == 1
    assert [posting.id for posting in result["postings"]] == sorted(map(str, range(30)))


@pytest.mark.parametrize("matches", [0, 1, 29])
def test_thin_search_broadens_twice_without_changing_geography(matches):
    first_page = Page(items=[_posting(index) for index in range(matches)])
    empty = Page(items=[])
    responses = [first_page, empty, empty, empty] if matches else [empty] * 3
    services = Services(*responses)
    result = asyncio.run(_run(services))
    assert result["status"] == ("partial" if matches else "insufficient")
    assert len(result["postings"]) == matches
    assert [plan.days for plan in result["plans"]] == [30, 60, 90]
    assert all(
        query.location == SCOPE.location and query.country == "us"
        for query in services.queries
    )
    assert len({query.model_dump_json() for query in services.queries}) == len(
        services.queries
    )


def test_duplicate_heavy_page_and_later_auth_failure_preserve_only_real_match():
    postings = [
        _posting(
            index if index != 0 else 1,
            employer="ACME INC" if index % 2 else "Acme, Inc.",
        )
        for index in range(30)
    ]
    services = Services(Page(items=postings), Page(items=[]), ProviderError("auth"))
    result = asyncio.run(_run(services))
    assert result["status"] == "partial"
    assert [attempt.added for attempt in result["attempts"]] == [1, 0, 0]
    assert result["attempts"][0].received == 30
    assert result["postings"] == [postings[0]]
    assert result["error"]["code"] == "auth"
    assert [plan.days for plan in result["plans"]] == [30, 60]


def test_auth_before_any_page_ends_failed():
    services = Services(ProviderError("auth"))
    result = asyncio.run(_run(services))
    assert result["status"] == "failed"
    assert len(services.queries) == 1


def test_repeated_model_selection_is_not_executed():
    class RepeatingServices(Services):
        async def choose(self, plan, history):
            return history[0].query if history else _query(plan)

    services = RepeatingServices(Page(items=[]))
    result = asyncio.run(_run(services))
    assert result["error"]["code"] == "tool_invalid"
    assert len(services.queries) == 1


def test_clarify_before_fetch_and_resume_into_search():
    async def run():
        services = Services(Page(items=[_posting(1)]))
        graph = _graph(services)
        config = _config("clarified")
        paused = await graph.ainvoke(
            {"request": Request(text="Analyst", target=1)}, config
        )
        assert paused["__interrupt__"]
        assert services.plans == services.queries == []
        result = await graph.ainvoke(
            Command(resume={"answers": ["Data Analyst in Chicago, IL"]}), config
        )
        assert result["status"] == "complete"
        assert len(result["qa"]) == len(services.queries) == 1

    asyncio.run(run())


def test_location_alias_title_variants_and_explicit_constraints():
    scope = Scope(
        role="Software Engineer",
        location="Bangalore",
        country="in",
        seniority="senior",
        mode="remote",
    )
    good = _posting(
        1,
        title="Sr. Software Developer",
        place="India, Karnataka, Bengaluru",
        snippet="Fully remote",
    )
    unknown = good.model_copy(update={"id": "2", "snippet": ""})
    contradiction = good.model_copy(update={"id": "3", "snippet": "On-site only"})
    wrong_city = good.model_copy(update={"id": "4", "place": "India, Mumbai"})
    junior = good.model_copy(update={"id": "5", "title": "Junior Software Developer"})
    matched = collect(
        [],
        Page(items=[good, unknown, contradiction, wrong_city, junior]),
        scope,
        aliases=["Software Developer"],
    )
    assert matched == [good]


@pytest.mark.parametrize("seniority", ["Any", "any seniority", "No preference"])
def test_unconstrained_seniority_labels_do_not_filter_postings(seniority):
    scope = Scope(
        role="AI Engineer",
        location="Bangalore",
        country="in",
        seniority=seniority,
    )
    posting = _posting(1, title="AI Engineer", place="India, Karnataka, Bangalore")
    assert collect([], Page(items=[posting]), scope) == [posting]


def test_fresher_seniority_maps_to_junior_and_entry_titles():
    scope = Scope(
        role="Software Engineer",
        location="Bangalore",
        country="in",
        seniority="fresher",
    )
    fresher = _posting(1, title="Fresher Software Engineer", place="India, Bangalore")
    junior = _posting(2, title="Junior Software Engineer", place="India, Bangalore")
    senior = _posting(3, title="Senior Software Engineer", place="India, Bangalore")
    assert collect([], Page(items=[fresher, junior, senior]), scope) == [
        fresher,
        junior,
    ]


def test_place_aliases_match_multiword_cities_and_indian_renames():
    nyc_scope = Scope(role="Data Analyst", location="NYC", country="us")
    nyc_post = _posting(1, title="Data Analyst", place="US, New York, New York City")
    assert collect([], Page(items=[nyc_post]), nyc_scope) == [nyc_post]

    gurgaon_scope = Scope(role="Data Analyst", location="Gurugram", country="in")
    gurgaon_post = _posting(2, title="Data Analyst", place="India, Haryana, Gurgaon")
    assert collect([], Page(items=[gurgaon_post]), gurgaon_scope) == [gurgaon_post]

    sf_scope = Scope(role="Data Analyst", location="SF, CA", country="us")
    sf_post = _posting(3, title="Data Analyst", place="US, California, San Francisco")
    assert collect([], Page(items=[sf_post]), sf_scope) == [sf_post]

    delhi_scope = Scope(role="Data Analyst", location="New Delhi", country="in")
    delhi_post = _posting(4, title="Data Analyst", place="India, Delhi")
    assert collect([], Page(items=[delhi_post]), delhi_scope) == [delhi_post]


def test_constraint_excluded_empty_search_reports_actionable_guidance():
    scope = Scope(
        role="AI Engineer",
        location="Bangalore",
        country="in",
        seniority="fresher",
        mode="hybrid",
    )

    class ConstrainedServices(Services):
        async def decide(self, text, qa, preference):
            return Decision(scope=scope)

    page = Page(
        items=[
            _posting(1, title="AI Engineer", place="India, Karnataka, Bangalore"),
        ]
    )
    result = asyncio.run(
        _graph(ConstrainedServices(page, page, page)).ainvoke(
            {"request": Request(text="AI Engineer, Bangalore fresher hybrid")},
            _config("constrained-empty"),
        )
    )
    assert result["status"] == "insufficient"
    assert result["error"]["code"] == "no_matches"
    assert "seniority or work mode" in result["error"]["message"]


def test_six_http_attempt_ceiling_counts_transport_retries():
    statuses = iter([429, 200, 200, 429, 200, 200])
    http_requests = []

    def respond(request):
        http_requests.append(request.url.params["max_days_old"])
        status = next(statuses)
        postings = (
            []
            if len(http_requests) == 3
            else [
                {
                    "id": str(len(http_requests)),
                    "title": "Data Analyst",
                    "location": {"display_name": "Chicago, IL"},
                }
            ]
        )
        return httpx.Response(status, json={"results": postings})

    class BoundModel:
        def bind_tools(self, tools):
            self.tool = tools[0]
            return self

        async def ainvoke(self, prompt):
            plan = services.plans[-1]
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": self.tool.name,
                        "args": _query(plan).model_dump(),
                        "id": "pick",
                    }
                ],
            )

    class ToolServices(Services):
        async def choose(self, plan, history):
            self.plans.append(plan)
            return await self.jobs.choose(plan, history)

        async def search(self, query):
            return await self.jobs.search(query)

        async def paginate(self, query, page_size):
            return await self.provider.search(query, page_size=page_size)

    services = ToolServices()

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            services.provider = AdzunaSearch(
                client, Settings(adzuna_app_id="test", adzuna_app_key="test")
            )
            services.jobs = JobsTool(BoundModel(), services.provider)
            return await _run(services)

    result = asyncio.run(run())
    assert result["status"] == "partial"
    assert result["error"]["code"] == "budget_exhausted"
    assert len(result["postings"]) == 3
    assert http_requests == ["30", "30", "30", "60", "60", "60"]
