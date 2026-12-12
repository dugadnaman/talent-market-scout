import pytest

from scout.cli import main
from scout.config import Settings


def test_help_lists_request(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--help"])

    assert exc.value.code == 0
    assert "--request" in capsys.readouterr().out


@pytest.mark.parametrize(
    "arguments",
    [[], ["--request", ""], ["--request", " 	 "], ["--request", "x" * 601]],
)
def test_invalid_request_exits_with_usage_error(arguments, capsys):
    with pytest.raises(SystemExit) as exc:
        main(arguments)

    assert exc.value.code == 2
    assert "error:" in capsys.readouterr().err


def test_valid_request_reports_unavailable(capsys, monkeypatch):
    monkeypatch.setattr("scout.cli.load_settings", Settings)
    assert main(["--request", "Data Analyst, Chicago, USA"]) == 1
    assert "unavailable" in capsys.readouterr().err.lower()
