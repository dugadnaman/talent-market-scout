import logging
from types import SimpleNamespace

import httpx
import pytest

from scout import config, probe


def test_load_settings_reads_dotenv_but_prefers_environment(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=dotenv-key\nLIVE_ENABLED=true\n")
    monkeypatch.setattr(config, "ENV_FILE", env_file)
    monkeypatch.setenv("GEMINI_API_KEY", "environment-key")
    monkeypatch.delenv("LIVE_ENABLED", raising=False)

    settings = config.load_settings()

    assert settings.gemini_api_key.get_secret_value() == "environment-key"
    assert "environment-key" not in repr(settings)
    assert settings.live_enabled


def test_confirmation_required_before_config_or_network(monkeypatch, capsys):
    monkeypatch.setattr(probe, "load_settings", lambda: pytest.fail("read config"))
    with pytest.raises(SystemExit) as exc:
        probe.main(["--live"])
    assert exc.value.code == 2
    assert "--confirm-free-quota" in capsys.readouterr().err


def test_missing_credentials_are_reported_separately(monkeypatch, capsys):
    monkeypatch.setattr(probe, "load_settings", config.Settings)
    monkeypatch.setattr(probe, "_gemini", lambda _: pytest.fail("called Gemini"))
    monkeypatch.setattr(probe.httpx, "Client", lambda **_: pytest.fail("opened client"))

    assert probe.main(["--live", "--confirm-free-quota"]) == 1
    output = capsys.readouterr().out
    assert "Gemini structured output FAIL" in output
    assert "Gemini tool selection FAIL" in output
    assert "Adzuna US Chicago FAIL" in output
    assert "Adzuna IN Bangalore FAIL" in output


def test_provider_error_hides_url_and_payload(caplog):
    def fail():
        url = "https://api.adzuna.com/?app_key=private-key"
        logging.getLogger("probe-test").warning(url)
        httpx.Response(401, request=httpx.Request("GET", url)).raise_for_status()

    result = probe._guard(fail)
    assert result == probe.Result(False, "HTTP 401")
    assert "private-key" not in caplog.text


def test_jobs_probe_reports_only_allowed_metadata():
    def respond(request):
        assert request.url.path == "/v1/api/jobs/us/search/1"
        assert request.url.params["results_per_page"] == "1"
        assert request.url.params["where"] == "Chicago"
        return httpx.Response(
            200,
            json={
                "count": 4,
                "results": [
                    {
                        "id": "private-id",
                        "title": "private-title",
                        "location": {"area": ["US"]},
                        "description": "private-snippet",
                        "salary_period": "private-value",
                        "salary_is_predicted": 0,
                    }
                ],
            },
        )

    settings = config.Settings(adzuna_app_id="private-id", adzuna_app_key="private-key")
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        result = probe._jobs(client, settings, "us", "Chicago")

    assert result.ok
    assert "returned=1 total=4" in result.detail
    assert "prediction_flag=0 period=unverified" in result.detail
    assert "private-" not in result.detail


def test_gemini_schema_and_tools_use_separate_bindings():
    class FakeModel:
        def with_structured_output(self, schema):
            assert schema is probe.ProbeReply
            return SimpleNamespace(invoke=lambda _: schema(ready=True))

        def bind_tools(self, tools, *, tool_choice):
            assert tools == [probe.echo_probe]
            assert tool_choice == "echo_probe"
            return SimpleNamespace(
                invoke=lambda _: SimpleNamespace(
                    invalid_tool_calls=[],
                    tool_calls=[
                        {"name": "echo_probe", "args": {"marker": "scout-check"}}
                    ],
                )
            )

    model = FakeModel()
    assert probe._schema(model).ok
    assert probe._tool_selection(model).ok
