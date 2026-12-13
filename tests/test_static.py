import asyncio

from test_api import FakeFactory, _access, _client, _poll

from scout import api
from scout.config import Settings


def test_static_mount_serves_assets_after_api_routes(tmp_path, monkeypatch):
    export = tmp_path / "out"
    export.mkdir()
    (export / "index.html").write_text("<h1>Talent Market Scout</h1>")
    (export / "_next").mkdir()
    (export / "_next" / "app.js").write_text("/* exported asset */")
    (export / "health").write_text("Static health shadow")
    (export / "api").mkdir()
    (export / "api" / "runs").write_text("Static runs shadow")
    monkeypatch.setattr(api, "STATIC_EXPORT", export)

    async def run():
        async with _client(api.create_app(Settings(), hosted=True)) as client:
            page = await client.get("/")
            assert page.status_code == 200
            assert "text/html" in page.headers["content-type"]
            assert "Talent Market Scout" in page.text
            asset = await client.get("/_next/app.js")
            assert asset.status_code == 200
            assert asset.text == "/* exported asset */"
            assert (await client.get("/health")).json() == {"ok": True}
            disabled = await client.post("/api/runs", json={"text": "Engineer, Texas"})
            assert disabled.status_code == 503
            assert disabled.headers["cache-control"] == "no-store"

    asyncio.run(run())


def test_incomplete_export_keeps_api_only_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "STATIC_EXPORT", tmp_path)

    async def run():
        async with _client(api.create_app(Settings())) as client:
            assert (await client.get("/")).status_code == 404
            assert (await client.get("/health")).json() == {"ok": True}

    asyncio.run(run())


def test_hosted_demo_rejects_incorrect_code_and_restart_expires_run(
    tmp_path, monkeypatch
):
    (tmp_path / "index.html").write_text("<h1>Talent Market Scout</h1>")
    monkeypatch.setattr(api, "STATIC_EXPORT", tmp_path)
    settings = Settings(live_enabled=True, demo_code="isolated-test-code")

    def app():
        return api.create_app(settings, hosted=True, factory=FakeFactory())

    async def run():
        async with _client(app()) as client:
            request = {"text": "Engineer, Texas", "target": 1}
            denied = await client.post(
                "/api/runs", json=request, headers={"X-Demo-Code": "wrong"}
            )
            assert denied.status_code == 403
            started = await client.post(
                "/api/runs",
                json=request,
                headers={"X-Demo-Code": "isolated-test-code"},
            )
            assert started.status_code == 202
            url, headers = _access(started.json())
            assert (await _poll(client, url, headers, {"paused"}))["pause"][
                "kind"
            ] == "clarify"

        async with _client(app()) as restarted:
            assert (await restarted.get("/")).status_code == 200
            assert (await restarted.get("/health")).json() == {"ok": True}
            assert (await restarted.get(url, headers=headers)).status_code == 404

    asyncio.run(run())
