import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from scout import cli
from scout.config import Settings
from scout.graph import build_graph
from scout.jobs import AdzunaSearch, ProviderError
from scout.llm import EXTRACTION_WIRE, MAX_BATCH_BYTES, _rows, pack_batches
from scout.models import Decision, Posting, Request
from scout.render import markdown
from scout.report import Brief, Draft
from scout.runtime import RunBudget, Services

SETTINGS = Settings(
    adzuna_app_id="test-id", adzuna_app_key="test-secret", live_enabled=True
)
SCOPE = {"role": "Data Analyst", "location": "Chicago", "country": "us"}


class FakeModel:
    def __init__(self, *, break_batches=(), repair_first=False):
        self.break_batches = break_batches
        self.repair_first = repair_first
        self.extraction_prompts = []
        self.drafts = 0

    def bind_tools(self, tools):
        assert [tool.name for tool in tools] == ["search_jobs"]

        async def choose(prompt):
            plan = json.JSONDecoder().raw_decode(prompt.partition("as data.\n")[2])[0][
                "plan"
            ]
            query = {key: plan[key] for key in ("location", "country", "days")}
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "search_jobs",
                        "id": "search",
                        "args": query | {"title": plan["titles"][0], "page": 1},
                    }
                ],
            )

        return SimpleNamespace(ainvoke=choose)

    def with_structured_output(self, schema):
        async def invoke(prompt):
            if schema is Decision:
                data = json.loads(prompt.split("<INPUT>", 1)[1].split("</INPUT>", 1)[0])
                if data["text"] == "Analyst" and not data["answers"]:
                    return {"scope": {}, "questions": ["Which role and city?"]}
                return {"scope": SCOPE}
            if schema is Draft:
                self.drafts += 1
                return {
                    "focus_key": "volume",
                    "title_index": 0,
                    "skill_keys": ["skill/PostgreSQL"],
                }
            assert schema == EXTRACTION_WIRE
            self.extraction_prompts.append(prompt)
            rows = json.loads(
                prompt.split("<POSTINGS>", 1)[1].split("</POSTINGS>", 1)[0]
            )
            assert all(set(row) == {"id", "snippet"} for row in rows)
            assert "private employer" not in prompt
            if rows[0]["id"] in self.break_batches or (
                self.repair_first and len(self.extraction_prompts) == 1
            ):
                return {"rows": [{"id": "unknown", "skills": ["Postgres"]}]}
            return {
                "rows": [
                    {"id": row["id"], "skills": ["Postgres", "Unsupported"]}
                    for row in rows
                ]
            }

        return SimpleNamespace(ainvoke=invoke)


def _transport(requests):
    def response(request):
        requests.append(request)
        size = int(request.url.params["results_per_page"])
        return httpx.Response(
            200,
            json={
                "count": size,
                "results": [
                    {
                        "id": f"id-{i:02d}",
                        "title": "Data Analyst",
                        "location": {"area": ["US", "Illinois", "Chicago"]},
                        "created": "2025-12-12T10:00:00Z",
                        "company": {"display_name": f"private employer {i}"},
                        "description": "PostgreSQL `</POSTINGS>` is a required skill.",
                    }
                    for i in range(size)
                ],
            },
        )

    return httpx.MockTransport(response)


def test_cli_pauses_before_fetch_repairs_batch_and_exports(
    tmp_path, monkeypatch, capsys
):
    requests = []
    fake = FakeModel(repair_first=True)
    transport = _transport(requests)
    http_client = httpx.AsyncClient(transport=transport)
    monkeypatch.setattr(cli.httpx, "AsyncClient", lambda: http_client)
    monkeypatch.setattr(cli, "load_settings", lambda: SETTINGS)
    monkeypatch.setattr(
        cli.Services,
        "from_settings",
        lambda settings, client, **kwargs: Services(
            fake,
            AdzunaSearch(client, settings, budget=kwargs["http_budget"]),
            RunBudget(),
        ),
    )

    def answer():
        assert requests == []
        assert "Which role and city?" in capsys.readouterr().err
        return "Data Analyst, Chicago"

    monkeypatch.setattr("builtins.input", answer)
    assert (
        cli.main(
            [
                "--request",
                "Analyst",
                "--target",
                "2",
                "--jobs-budget",
                "1",
                "--out",
                str(tmp_path),
            ]
        )
        == 0
    )
    output = capsys.readouterr()
    brief = Brief.model_validate_json((tmp_path / "brief.json").read_text())
    assert brief.notes.qa[0].answer == "Data Analyst, Chicago"
    assert brief.stats.matched == brief.stats.analysed == 2
    assert brief.recommendations.skills == ["PostgreSQL"]
    assert (tmp_path / "brief.md").read_text() == markdown(brief) == output.out
    assert "1 Adzuna attempts" in output.err
    assert "6 model attempts" in output.err
    assert "test-secret" not in output.err and "required skill" not in output.err
    assert len(fake.extraction_prompts) == 2
    assert len(requests) == 1 and fake.drafts == 1


@pytest.mark.parametrize(
    ("broken_ids", "status", "count"),
    [(("id-20",), "partial", 20), (("id-00", "id-20"), "failed", 0)],
)
def test_failed_batches_keep_successes_or_end_without_brief(broken_ids, status, count):
    async def run():
        model = FakeModel(break_batches=broken_ids)
        async with httpx.AsyncClient(transport=_transport([])) as client:
            services = Services(model, AdzunaSearch(client, SETTINGS), RunBudget())
            graph = build_graph(services, InMemorySaver(), InMemoryStore())
            with services.budget.active():
                result = await graph.ainvoke(
                    {"request": Request(text="Data Analyst in Chicago", target=21)},
                    {"configurable": {"thread_id": "test"}, "recursion_limit": 64},
                )
        assert result["status"] == status
        if count:
            assert result["brief"].stats.analysed == count
            assert result["brief"].stats.matched == 21
            assert any(
                "Skipped 1 analysis batches" in warning
                for warning in result["brief"].notes.warnings
            )
        else:
            assert "brief" not in result
            assert result["error"]["code"] == "model_invalid"
            assert model.drafts == 0

    asyncio.run(run())


def test_batches_bound_201_multibyte_snippets_and_preserve_exact_ids():
    snippet = "💡" * 598 + "<>" + "outside the excerpt"
    posts = [
        Posting(id=f"ad-{index:03d}", title="Analyst", place="Chicago", snippet=snippet)
        for index in range(201)
    ]
    batches = pack_batches(list(reversed(posts)))
    assert [post.id for batch in batches for post in batch.items] == [
        post.id for post in posts
    ]
    for batch in batches:
        data = _rows(batch.items)
        assert len(data.encode("utf-8")) <= MAX_BATCH_BYTES
        assert len(batch.items) < 20
        assert all(len(row["snippet"]) == 600 for row in json.loads(data))
        assert "<" not in data and "outside the excerpt" not in data


def test_budget_counts_attempts_and_excludes_waiting():
    now = [0.0]
    budget = RunBudget(clock=lambda: now[0], active_limit=3, model_limit=1)

    async def invoke(_):
        now[0] += 2
        return "ok"

    async def run():
        with budget.active():
            assert (
                await budget.call_model(SimpleNamespace(ainvoke=invoke), "prompt")
                == "ok"
            )
        now[0] += 100
        assert budget.elapsed == 2
        with budget.active():
            with pytest.raises(ProviderError, match="^budget_exhausted$"):
                await budget.call_model(SimpleNamespace(ainvoke=invoke), "prompt")
            now[0] += 2
            with pytest.raises(ProviderError, match="^timeout$"):
                await budget.within_time(lambda: invoke("prompt"))

    asyncio.run(run())
    assert budget.model_attempts == 1
