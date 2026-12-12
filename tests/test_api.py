import asyncio
from contextlib import asynccontextmanager
from uuid import UUID

import httpx

from scout.api import create_app
from scout.config import Settings
from scout.models import Decision, Page, Posting, Query, Scope
from scout.report import BatchResult, Draft, Extraction
from scout.runtime import RunBudget

START = "/api/runs"
SCOPE = Scope(role="Software Engineer", location="Texas", country="us")


class FakeServices:
    def __init__(self, factory):
        self.factory = factory
        self.budget = RunBudget()

    async def decide(self, text, qa, preference):
        if self.factory.gate is not None:
            await self.factory.gate.wait()
        if text == "Engineer, Texas" and not qa:
            return Decision(
                scope=Scope(),
                questions=["Which kind of engineer?", "Which part of Texas?"],
            )
        return Decision(scope=SCOPE)

    async def choose(self, plan, history):
        return Query(
            title=plan.titles[0],
            location=plan.location,
            country=plan.country,
            days=plan.days,
            page=1,
        )

    async def search(self, query):
        self.factory.fetches += 1
        return Page(
            items=[
                Posting(
                    id="r1",
                    title="Software Engineer",
                    place="US, Texas, Austin",
                    snippet="Python",
                ),
            ]
        )

    async def paginate(self, query, page_size):
        raise AssertionError("A one-posting target must skip pagination.")

    async def extract(self, batch):
        return BatchResult(
            index=batch.index, rows=[Extraction(id="r1", skills=["Python"])]
        )

    async def draft(self, stats, plan):
        return Draft(focus_key="volume", title_index=0, skill_keys=["skill/Python"])


class FakeFactory:
    def __init__(self, gate=None):
        self.gate = gate
        self.fetches = 0
        self.opened = 0
        self.closed = 0

    @asynccontextmanager
    async def __call__(self):
        self.opened += 1
        try:
            yield FakeServices(self)
        finally:
            self.closed += 1


@asynccontextmanager
async def _client(app):
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        yield client


def _access(started):
    return f"{START}/{started['run_id']}", {
        "Authorization": f"Bearer {started['token']}"
    }


async def _poll(client, url, headers, expected):
    async with asyncio.timeout(2):
        while True:
            response = await client.get(url, headers=headers)
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-store"
            if response.json()["status"] in expected:
                return response.json()
            await asyncio.sleep(0.005)


def test_pause_exposes_exact_id_and_resumes_once():
    async def run():
        factory = FakeFactory()
        app = create_app(Settings(live_enabled=True), factory=factory)
        async with _client(app) as client:
            response = await client.post(
                START, json={"text": "Engineer, Texas", "target": 1}
            )
            assert response.status_code == 202
            assert response.headers["cache-control"] == "no-store"
            started = response.json()
            assert UUID(started["run_id"]).version == 4
            assert len(started["token"]) >= 43
            url, headers = _access(started)
            paused = await _poll(client, url, headers, {"paused", "failed"})
            assert paused["status"] == "paused"
            assert paused["stage"] == "clarify"
            assert "token" not in paused and factory.fetches == 0
            assert factory.opened == 1 and factory.closed == 0
            pause = paused["pause"]
            session = app.state.registry.sessions[started["run_id"]]
            checkpoint = await session.graph.aget_state(
                {"configurable": {"thread_id": started["run_id"]}}
            )
            assert pause["pause_id"] == checkpoint.interrupts[0].id
            assert len(pause["questions"]) == 2
            rejection = await client.get(url, headers={"Authorization": "Bearer wrong"})
            assert rejection.status_code == 404
            assert rejection.headers["cache-control"] == "no-store"
            assert (await client.get(url)).status_code == 404
            valid = {
                "pause_id": pause["pause_id"],
                "answers": ["Software Engineer", "Statewide"],
            }
            for invalid in (
                valid | {"answers": ["Software Engineer"]},
                valid | {"answers": ["Software Engineer", "  "]},
                {"pause_id": pause["pause_id"], "approved": True},
            ):
                rejected = await client.post(
                    f"{url}/resume", headers=headers, json=invalid
                )
                assert rejected.status_code == 422
            stale = await client.post(
                f"{url}/resume", headers=headers, json=valid | {"pause_id": "old"}
            )
            assert stale.status_code == 409
            results = await asyncio.gather(
                *[
                    client.post(f"{url}/resume", headers=headers, json=valid)
                    for _ in range(2)
                ]
            )
            assert sorted(result.status_code for result in results) == [202, 409]
            accepted = next(
                result.json() for result in results if result.status_code == 202
            )
            assert "pause" not in accepted and "token" not in accepted
            done = await _poll(client, url, headers, {"complete", "failed"})
            assert done["status"] == "complete"
            assert done["brief"]["stats"]["matched"] == 1
            assert done["brief"]["notes"]["qa"][1]["answer"] == "Statewide"
            assert "Talent market brief" in done["markdown"]
            assert factory.fetches == factory.opened == factory.closed == 1

    asyncio.run(run())


def test_start_is_nonblocking_and_busy_returns_retry_after():
    async def run():
        factory = FakeFactory(asyncio.Event())
        app = create_app(Settings(live_enabled=True), factory=factory)
        async with _client(app) as client:
            first = await asyncio.wait_for(
                client.post(START, json={"text": "Software Engineer", "target": 1}), 0.5
            )
            assert first.status_code == 202
            busy = await client.post(START, json={"text": "Another request"})
            assert busy.status_code == 429 and "retry-after" in busy.headers
            factory.gate.set()
            await _poll(client, *_access(first.json()), {"complete"})

    asyncio.run(run())


def test_pause_releases_slot_and_expiry_deletes_checkpoint_without_extending_it_for_wrong_tokens():
    async def run():
        now = [0.0]
        factory = FakeFactory()
        app = create_app(
            Settings(live_enabled=True), factory=factory, clock=lambda: now[0]
        )
        async with _client(app) as client:
            first = (
                await client.post(START, json={"text": "Engineer, Texas", "target": 1})
            ).json()
            url, headers = _access(first)
            await _poll(client, url, headers, {"paused"})
            second = await client.post(
                START, json={"text": "Software Engineer", "target": 1}
            )
            assert second.status_code == 202
            await _poll(client, *_access(second.json()), {"complete"})
            registry = app.state.registry
            config = {"configurable": {"thread_id": first["run_id"]}}
            assert await registry.saver.aget_tuple(config) is not None
            now[0] = 1799
            assert (
                await client.get(url, headers={"Authorization": "Bearer wrong"})
            ).status_code == 404
            now[0] = 1800
            await registry.expire()
            assert (await client.get(url, headers=headers)).status_code == 404
            assert await registry.saver.aget_tuple(config) is None
            assert factory.opened == factory.closed == 2

    asyncio.run(run())


def test_active_timeout_cancels_provider_wait_and_closes_resources():
    async def run():
        factory = FakeFactory(asyncio.Event())
        app = create_app(
            Settings(live_enabled=True), factory=factory, active_seconds=0.03
        )
        async with _client(app) as client:
            started = (
                await client.post(START, json={"text": "Software Engineer"})
            ).json()
            result = await _poll(client, *_access(started), {"failed"})
            assert result["error"]["code"] == "timeout"
            assert factory.opened == factory.closed == 1
            assert app.state.registry.active is None

    asyncio.run(run())


def test_start_quota_is_six_per_rolling_hour_even_with_paused_runs():
    async def run():
        now = [0.0]
        factory = FakeFactory()
        app = create_app(
            Settings(live_enabled=True), factory=factory, clock=lambda: now[0]
        )
        async with _client(app) as client:
            for _ in range(6):
                response = await client.post(START, json={"text": "Engineer, Texas"})
                assert response.status_code == 202
                await _poll(client, *_access(response.json()), {"paused"})
            assert (
                await client.post(START, json={"text": "Engineer, Texas"})
            ).status_code == 429
            now[0] = 3600
            assert (
                await client.post(START, json={"text": "Engineer, Texas"})
            ).status_code == 202
        assert factory.opened == factory.closed

    asyncio.run(run())


def test_hosted_live_gate_and_health():
    async def run():
        factory = FakeFactory()
        for settings, hosted in (
            (Settings(), False),
            (Settings(live_enabled=True), True),
        ):
            async with _client(
                create_app(settings, hosted=hosted, factory=factory)
            ) as client:
                assert (await client.get("/health")).json() == {"ok": True}
                assert (
                    await client.post(START, json={"text": "Engineer, Texas"})
                ).status_code == 503
        settings = Settings(live_enabled=True, demo_code="demo-secret")
        async with _client(
            create_app(settings, hosted=True, factory=factory)
        ) as client:
            bad = await client.post(
                START,
                json={"text": "Engineer, Texas"},
                headers={"X-Demo-Code": "wrong"},
            )
            assert bad.status_code == 403
            invalid = await client.post(
                START, json={"text": "  "}, headers={"X-Demo-Code": "demo-secret"}
            )
            assert invalid.status_code == 422
            response = await client.post(
                START,
                json={"text": "Engineer, Texas"},
                headers={"X-Demo-Code": "demo-secret"},
            )
            assert response.status_code == 202

    asyncio.run(run())
