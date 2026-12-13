"""Bounded Adzuna HTTP transport and response normalization."""

import asyncio
import logging
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from email.utils import parsedate_to_datetime

import httpx

from scout.config import Settings
from scout.models import Page, Posting, Query

ADZUNA_ENDPOINT = "https://api.adzuna.com/v1/api/jobs"
HTTP_TIMEOUT = httpx.Timeout(8, connect=3)
MAX_HTTP_ATTEMPTS = 6


class ProviderError(Exception):
    """A provider failure with a code safe to expose in run notes."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _AdzunaURLFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # HTTPX logs request URLs at INFO. Adzuna requires credentials in the query.
        return ADZUNA_ENDPOINT not in record.getMessage()


_ADZUNA_FILTER = _AdzunaURLFilter()


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _money(value: object) -> Decimal | None:
    if not isinstance(value, (str, int, float, Decimal)) or isinstance(value, bool):
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


def _date(value: object) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(_text(value))
    except ValueError:
        return None
    return parsed.astimezone(UTC) if parsed.tzinfo else None


_COUNTRY_CURRENCY = {"us": "USD", "in": "INR"}


def _predicted(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    if type(value) is int and value in (0, 1):
        return bool(value)
    if value in ("0", "1"):
        return value == "1"
    return None


def _posting(row: object, country: str | None = None) -> Posting | None:
    if not isinstance(row, dict):
        return None
    identifier, title = _text(row.get("id")), _text(row.get("title"))
    location, company = row.get("location"), row.get("company")
    if not identifier or not title or not isinstance(location, dict):
        return None
    area = location.get("area")
    place = ", ".join(filter(None, map(_text, area))) if isinstance(area, list) else ""
    place = place or _text(location.get("display_name"))
    if not place:
        return None
    low, high = _money(row.get("salary_min")), _money(row.get("salary_max"))
    period = row.get("salary_period")
    currency = _text(row.get("salary_currency"))
    has_amount = low is not None or high is not None
    # Adzuna /jobs/{country}/search omits salary_period and salary_currency while
    # returning annualized bounds in the endpoint country's local currency.
    resolved_period = (
        period
        if period in ("hour", "week", "month", "year")
        else ("year" if has_amount and country in _COUNTRY_CURRENCY else None)
    )
    resolved_currency = (
        currency.upper()
        if currency.isascii() and currency.isalpha() and len(currency) == 3
        else (
            _COUNTRY_CURRENCY[country]
            if has_amount and country in _COUNTRY_CURRENCY
            else None
        )
    )
    return Posting(
        id=identifier,
        title=title,
        place=place,
        url=_text(row.get("redirect_url")) or None,
        employer=(_text(company.get("display_name")) or None)
        if isinstance(company, dict)
        else None,
        created=_date(row.get("created")),
        snippet=_text(row.get("description")),
        low=low,
        high=high,
        period=resolved_period,
        currency=resolved_currency,
        predicted=_predicted(row.get("salary_is_predicted")),
    )


def _page(response: httpx.Response, country: str | None = None) -> Page:
    try:
        payload = response.json()
    except ValueError:
        raise ProviderError("bad_payload") from None
    if not isinstance(payload, dict) or not isinstance(
        rows := payload.get("results"), list
    ):
        raise ProviderError("bad_payload")
    total = payload.get("count")
    if total is not None and (type(total) is not int or total < len(rows)):
        raise ProviderError("bad_payload")
    items = [posting for row in rows if (posting := _posting(row, country)) is not None]
    return Page(items=items, provider_total=total, dropped=len(rows) - len(items))


def _retry_delay(header: str | None) -> float:
    if header is None:
        return 0
    if header.isascii() and header.isdecimal():
        return float(header) if len(header.lstrip("0")) < 3 else float("inf")
    try:
        retry_at = parsedate_to_datetime(header)
        return max(0, (retry_at - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return 0


class AdzunaSearch:
    def __init__(
        self, client: httpx.AsyncClient, settings: Settings, *, budget: int = 6
    ) -> None:
        self.client = client
        self.settings = settings
        self.budget = max(0, min(budget, MAX_HTTP_ATTEMPTS))
        self.attempts = 0
        logging.getLogger("httpx").addFilter(_ADZUNA_FILTER)

    async def search(self, query: Query, *, page_size: int = 30) -> Page:
        app_id, app_key = self.settings.adzuna_app_id, self.settings.adzuna_app_key
        if not app_id or not app_key:
            raise ProviderError("config_missing")
        url = f"{ADZUNA_ENDPOINT}/{query.country}/search/{query.page}"
        params = {
            "app_id": app_id.get_secret_value(),
            "app_key": app_key.get_secret_value(),
            "what": query.title,
            "where": query.location,
            "max_days_old": query.days,
            "results_per_page": max(1, min(30, page_size)),
        }
        for attempt in range(2):
            if self.attempts >= self.budget:
                raise ProviderError("budget_exhausted")
            self.attempts += 1
            delay = 0.0
            try:
                response = await self.client.get(
                    url, params=params, timeout=HTTP_TIMEOUT, follow_redirects=False
                )
            except httpx.TimeoutException:
                code = "timeout"
            except httpx.HTTPError:
                raise ProviderError("network_error") from None
            else:
                status = response.status_code
                if response.is_success:
                    return _page(response, query.country)
                if status in (401, 403):
                    raise ProviderError("auth")
                if status != 429 and not 500 <= status < 600:
                    raise ProviderError("provider_http_error")
                code = "rate_limit" if status == 429 else "provider_http_error"
                delay = _retry_delay(response.headers.get("Retry-After"))
                if status >= 500 and not delay:
                    delay = 0.5
            if attempt or delay > 5 or self.attempts >= self.budget:
                raise ProviderError(code)
            if delay:
                await asyncio.sleep(delay)
        raise AssertionError("Retry loop must return or raise")
