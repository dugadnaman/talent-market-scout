import asyncio
from contextlib import asynccontextmanager

import httpx
from test_agent import SETTINGS, FakeModel, _transport
from test_api import _access, _client, _poll

from scout.api import create_app
from scout.cli import _review_plan
from scout.jobs import AdzunaSearch
from scout.models import Plan
from scout.runtime import RunBudget, Services


def _app(transport):
    @asynccontextmanager
    async def factory():
        async with httpx.AsyncClient(transport=transport) as client:
            yield Services(FakeModel(), AdzunaSearch(client, SETTINGS), RunBudget())

    return create_app(SETTINGS, factory=factory, hosted=False)


def test_no_review_by_default_and_approval_edits_reach_the_jobs_tool():
    async def run():
        requests = []
        async with _client(_app(_transport(requests))) as client:
            direct = await client.post(
                "/api/runs", json={"text": "Data Analyst, Chicago", "target": 1}
            )
            result = await _poll(
                client, *_access(direct.json()), {"complete", "failed"}
            )
            assert result["status"] == "complete"
            assert len(requests) == 1

            started = await client.post(
                "/api/runs", json={"text": "Analyst", "review": True}
            )
            url, headers = _access(started.json())
            clarified = await _poll(client, url, headers, {"paused", "failed"})
            first_pause = clarified["pause"]
            assert first_pause["kind"] == "clarify"
            assert len(requests) == 1
            response = await client.post(
                f"{url}/resume",
                headers=headers,
                json={
                    "pause_id": first_pause["pause_id"],
                    "answers": ["Data Analyst, Chicago"],
                },
            )
            assert response.status_code == 202
            reviewed = await _poll(client, url, headers, {"paused", "failed"})
            pause = reviewed["pause"]
            assert pause["kind"] == "approve"
            assert pause["pause_id"] != first_pause["pause_id"]
            assert pause["plan"] == {
                "titles": ["Data Analyst"],
                "location": "Chicago",
                "country": "us",
                "days": 30,
                "target": 30,
            }
            assert len(requests) == 1

            reply = {"pause_id": pause["pause_id"], "approved": True}
            for edits in (
                {"days": 0},
                {"target": 241},
                {"location": "Boston"},
                {"titles": ["   "]},
                {"titles": ["Accountant"]},
                {"titles": ["Data Analyst", "data analyst"]},
            ):
                response = await client.post(
                    f"{url}/resume", headers=headers, json=reply | {"edits": edits}
                )
                assert response.status_code == 422
                assert (await client.get(url, headers=headers)).json()["pause"] == pause
                assert len(requests) == 1
            stale = await client.post(
                f"{url}/resume",
                headers=headers,
                json=reply | {"pause_id": first_pause["pause_id"]},
            )
            assert stale.status_code == 409

            edits = {"titles": ["Senior Data Analyst"], "days": 14, "target": 2}
            response = await client.post(
                f"{url}/resume", headers=headers, json=reply | {"edits": edits}
            )
            assert response.status_code == 202
            finished = await _poll(
                client, url, headers, {"complete", "failed", "partial"}
            )
            assert finished["status"] == "complete"
            assert len(requests) == 2
            assert requests[-1].url.params["what"] == "Senior Data Analyst"
            assert requests[-1].url.params["where"] == "Chicago"
            assert requests[-1].url.params["max_days_old"] == "14"
            assert requests[-1].url.params["results_per_page"] == "2"
            notes = finished["brief"]["notes"]
            assert notes["plans"] == [pause["plan"], pause["plan"] | edits]
            assert notes["matched"] == 2
            assert len(notes["qa"]) == 1
            replay = await client.post(f"{url}/resume", headers=headers, json=reply)
            assert replay.status_code == 409

    asyncio.run(run())


def test_approval_unchanged_only_pauses_once_before_all_search_rounds():
    attempts = []

    def empty(request):
        attempts.append(int(request.url.params["max_days_old"]))
        return httpx.Response(200, json={"results": [], "count": 0})

    async def run():
        async with _client(_app(httpx.MockTransport(empty))) as client:
            started = await client.post(
                "/api/runs", json={"text": "Data Analyst, Chicago", "review": True}
            )
            url, headers = _access(started.json())
            paused = await _poll(client, url, headers, {"paused", "failed"})
            assert attempts == []
            reply = {"pause_id": paused["pause"]["pause_id"], "approved": True}
            assert (
                await client.post(f"{url}/resume", headers=headers, json=reply)
            ).status_code == 202
            final = await _poll(
                client, url, headers, {"insufficient", "paused", "failed"}
            )
            assert final["status"] == "insufficient"
            assert attempts == [30, 60, 90]

    asyncio.run(run())


def test_cli_review_reprompts_for_unrelated_title_and_accepts_edits(
    monkeypatch, capsys
):
    plan = Plan(
        titles=["Data Analyst"], location="Chicago", country="us", days=30, target=30
    )
    answers = iter(
        ["e", "Accountant", "14", "5", "e", "Senior Data Analyst", "14", "5"]
    )
    monkeypatch.setattr("builtins.input", lambda: next(answers))
    assert _review_plan(plan) == {
        "approved": True,
        "edits": {"titles": ["Senior Data Analyst"], "days": 14, "target": 5},
    }
    prompt = capsys.readouterr().err
    assert "Locked geography" in prompt and "at most 90 days" in prompt
    assert "original title's role terms" in prompt
    monkeypatch.setattr("builtins.input", lambda: "")
    assert _review_plan(plan) == {"approved": True}
