import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256

from test_api import FakeFactory, FakeServices, _access, _client, _poll

from scout.api import create_app
from scout.config import Settings
from scout.models import QA
from scout.preferences import supplied_currency

FIRST = "b77b15ec-2332-4b47-a7da-eb9b4d1bdd0a"
SECOND = "594f8ff1-b29a-49ad-9dbc-b77bab9d4d4e"
START = "/api/runs"
ROLE = "Software Engineer, Texas"


class Model(FakeServices):
    async def decide(self, text, qa, preference):
        self.factory.values.append(preference)
        return await super().decide(text, qa, preference)


class Factory(FakeFactory):
    def __init__(self):
        super().__init__()
        self.values = []

    @asynccontextmanager
    async def __call__(self):
        yield Model(self)


def _app():
    factory = Factory()
    return create_app(Settings(live_enabled=True), factory=factory), factory


def _headers(profile):
    return {"X-Profile-Token": profile}


async def _run(client, text=ROLE, profile=FIRST, *, remember=True):
    response = await client.post(
        START,
        json={"text": text, "target": 1, "remember": remember},
        headers=_headers(profile),
    )
    assert response.status_code == 202
    state = await _poll(
        client, *_access(response.json()), {"complete", "failed", "partial"}
    )
    assert state["status"] == "complete"
    assert profile not in str(state)
    return state["run_id"], state["brief"]


def test_preference_recall_explicit_override_isolation_and_clear():
    async def run():
        app, factory = _app()
        async with _client(app) as client:
            first_id, first = await _run(client, ROLE + " in EUR")
            assert first["stats"]["currency"] == "EUR"
            namespace = ("preferences", sha256(FIRST.encode()).hexdigest())
            store = app.state.registry.store
            assert store.get(namespace, "currency").value == {"currency": "EUR"}

            second_id, second = await _run(client)
            assert first_id != second_id
            assert second["stats"]["currency"] == "EUR"
            assert (
                "Applied saved currency preference EUR."
                in second["notes"]["assumptions"]
            )

            _, isolated = await _run(client, profile=SECOND)
            assert isolated["stats"]["currency"] == "USD"
            _, override = await _run(client, ROLE + " with pay in pounds sterling")
            assert override["stats"]["currency"] == "GBP"
            assert store.get(namespace, "currency").value == {"currency": "GBP"}
            assert not any(
                "saved currency" in note for note in override["notes"]["assumptions"]
            )

            cleared = await client.delete("/api/preferences", headers=_headers(FIRST))
            assert cleared.status_code == 204
            assert cleared.headers["cache-control"] == "no-store"
            assert store.get(namespace, "currency") is None
            _, after = await _run(client)
            assert after["stats"]["currency"] == "USD"
            assert store.get(namespace, "currency") is None
        assert factory.values == [None, "EUR", None, "EUR", None]

    asyncio.run(run())


def test_opt_out_never_accesses_store_and_bad_tokens_fail_before_start(monkeypatch):
    async def run():
        app, factory = _app()
        store = app.state.registry.store

        def unexpected(*args, **kwargs):
            raise AssertionError(
                "An opted-out request must not access the preference store."
            )

        monkeypatch.setattr(type(store), "get", unexpected)
        monkeypatch.setattr(type(store), "put", unexpected)
        async with _client(app) as client:
            invalid = await client.post(START, json={"text": ROLE, "remember": True})
            assert invalid.status_code == 422
            invalid = await client.post(
                START,
                json={"text": ROLE, "remember": True},
                headers=_headers("bad"),
            )
            assert invalid.status_code == 422
            invalid_delete = await client.delete(
                "/api/preferences", headers=_headers("bad")
            )
            assert invalid_delete.status_code == 422
            _, brief = await _run(
                client, ROLE + " with currency INR", "ignored", remember=False
            )
            assert brief["stats"]["currency"] == "INR"
        assert factory.values == [None]

    asyncio.run(run())


def test_clear_revokes_save_from_a_previously_paused_run():
    async def run():
        app, _ = _app()
        async with _client(app) as client:
            await _run(client, ROLE + " in EUR")
            response = await client.post(
                START,
                json={"text": "Engineer, Texas", "remember": True, "target": 1},
                headers=_headers(FIRST),
            )
            url, headers = _access(response.json())
            paused = await _poll(client, url, headers, {"paused"})
            assert (
                await client.delete("/api/preferences", headers=_headers(FIRST))
            ).status_code == 204
            result = await client.post(
                f"{url}/resume",
                headers=headers,
                json={
                    "pause_id": paused["pause"]["pause_id"],
                    "answers": ["Software Engineer", "Statewide, use GBP"],
                },
            )
            assert result.status_code == 202
            finished = await _poll(client, url, headers, {"complete"})
            assert finished["brief"]["stats"]["currency"] == "GBP"
            _, third = await _run(client)
            assert third["stats"]["currency"] == "USD"

    asyncio.run(run())


def test_explicit_answer_overrides_request_and_symbols_can_prefix_amounts():
    assert (
        supplied_currency(
            ROLE + " in EUR", [QA(question="Currency?", answer="Use INR")], None
        )
        == "INR"
    )
    assert supplied_currency("Pay ₹500 per hour", [], None) == "INR"
    assert supplied_currency("Software skills include SQL", [], None) is None

    assert supplied_currency("CAD Technician, Texas", [], "CAD") is None
