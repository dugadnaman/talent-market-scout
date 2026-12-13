"""One-shot checks for the configured providers. Results contain metadata only."""

import argparse
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import httpx
from langchain_core.tools import tool
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel, ConfigDict

from scout.config import Settings, load_settings


@dataclass(frozen=True)
class Result:
    ok: bool
    detail: str


class ProbeReply(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    ready: bool


@tool
def echo_probe(marker: str) -> str:
    """Echo a synthetic marker without making network requests."""
    return marker


def _guard(check: Callable[[], Result]) -> Result:
    # Provider errors and SDK logs can contain credential-bearing URLs.
    previous = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        return check()
    except httpx.HTTPStatusError as exc:
        return Result(False, f"HTTP {exc.response.status_code}")
    except httpx.TimeoutException:
        return Result(False, "request timed out")
    except httpx.RequestError:
        return Result(False, "network request failed")
    except Exception:  # noqa: BLE001 - never emit an unsanitized provider traceback
        return Result(False, "provider or response validation error")
    finally:
        logging.disable(previous)


def _gemini(settings: Settings) -> ChatGoogleGenerativeAI:
    return ChatGoogleGenerativeAI(
        api_key=settings.gemini_api_key,
        model=settings.gemini_model,
        vertexai=False,
        retries=0,
        request_timeout=15,
        max_tokens=128,
    )


def _schema(model: ChatGoogleGenerativeAI) -> Result:
    reply = model.with_structured_output(ProbeReply).invoke(
        "Return structured output with ready set to true."
    )
    return Result(isinstance(reply, ProbeReply) and reply.ready, "expected ready=true")


def _tool_selection(model: ChatGoogleGenerativeAI) -> Result:
    message = model.bind_tools([echo_probe], tool_choice="echo_probe").invoke(
        'Call echo_probe with marker "scout-check".'
    )
    calls = message.tool_calls
    valid = (
        not message.invalid_tool_calls
        and len(calls) == 1
        and calls[0]["name"] == echo_probe.name
        and calls[0]["args"] == {"marker": "scout-check"}
    )
    return Result(valid, "expected one echo_probe call with the synthetic marker")


def _jobs(client: httpx.Client, settings: Settings, country: str, city: str) -> Result:
    assert settings.adzuna_app_id is not None and settings.adzuna_app_key is not None
    response = client.get(
        f"https://api.adzuna.com/v1/api/jobs/{country}/search/1",
        params={
            "app_id": settings.adzuna_app_id.get_secret_value(),
            "app_key": settings.adzuna_app_key.get_secret_value(),
            "results_per_page": 1,
            "what": "data analyst",
            "where": city,
        },
        headers={"Accept": "application/json"},
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        return Result(False, "invalid search response")
    rows = payload.get("results")
    count = payload.get("count")
    if (
        not isinstance(rows, list)
        or len(rows) > 1
        or type(count) is not int
        or count < len(rows)
    ):
        return Result(False, "invalid search response")
    if not rows:
        return Result(False, f"returned=0 total={count}; coverage unverified")

    row = rows[0]
    if not isinstance(row, dict) or not all(
        row.get(key) for key in ("id", "title", "location")
    ):
        return Result(False, "invalid posting")
    fields = (
        "id",
        "title",
        "location",
        "created",
        "company",
        "description",
        "salary_min",
        "salary_max",
        "salary_is_predicted",
        "salary_period",
        "salary_currency",
    )
    flag = row.get("salary_is_predicted")
    predicted = (
        str(int(flag))
        if (type(flag) in (bool, int) and flag in (0, 1))
        else (flag if flag in ("0", "1") else "unknown")
    )
    period = row.get("salary_period")
    currency = row.get("salary_currency")
    period_label = (
        period if period in ("hour", "week", "month", "year") else "unverified"
    )
    currency_label = currency if currency in ("USD", "INR") else "unverified"
    return Result(
        True,
        f"returned=1 total={count} fields={','.join(key for key in fields if key in row)} "
        f"prediction_flag={predicted} period={period_label} currency={currency_label}",
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live", action="store_true", help="Enable live provider probes"
    )
    parser.add_argument(
        "--confirm-free-quota",
        action="store_true",
        help="Confirm configured accounts are unbilled and have free quota remaining",
    )
    args = parser.parse_args(argv)
    if not args.live:
        parser.error("pass --live to run provider probes")
    if not args.confirm_free_quota:
        parser.error(
            "verify billing and remaining free quota, then pass --confirm-free-quota"
        )

    settings = load_settings()
    if settings.gemini_api_key:
        schema = _guard(lambda: _schema(_gemini(settings)))
        selection = _guard(lambda: _tool_selection(_gemini(settings)))
    else:
        schema = selection = Result(False, "GEMINI_API_KEY missing")

    if settings.adzuna_app_id and settings.adzuna_app_key:
        with httpx.Client(timeout=10, follow_redirects=False) as client:
            us = _guard(lambda: _jobs(client, settings, "us", "Chicago"))
            india = _guard(lambda: _jobs(client, settings, "in", "Bangalore"))
    else:
        us = india = Result(False, "ADZUNA_APP_ID or ADZUNA_APP_KEY missing")

    for label, result in (
        ("Gemini structured output", schema),
        ("Gemini tool selection", selection),
        ("Adzuna US Chicago", us),
        ("Adzuna IN Bangalore", india),
    ):
        print(f"{label} {'PASS' if result.ok else 'FAIL'} ({result.detail})")
    return 0 if schema.ok and selection.ok and (us.ok or india.ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
