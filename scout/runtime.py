"""Run-local clients, provider call budget, and active time accounting."""

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from time import monotonic

import httpx
from google.genai.errors import APIError
from langchain_core.exceptions import OutputParserException
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_google_genai.chat_models import ChatGoogleGenerativeAIError
from langsmith import tracing_context

from scout.config import Settings
from scout.jobs import MAX_HTTP_ATTEMPTS, AdzunaSearch, ProviderError
from scout.llm import Gemini
from scout.models import QA, Attempt, Batch, Decision, Page, Plan, Query
from scout.report import BatchResult, Draft, Stats
from scout.tools import JobsTool

MAX_ACTIVE_SECONDS = 180
MAX_MODEL_ATTEMPTS = 24
MAX_MODEL_CONCURRENCY = 2
MODEL_TIMEOUT = 25


class RunBudget:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = monotonic,
        active_limit: float = MAX_ACTIVE_SECONDS,
        model_limit: int = MAX_MODEL_ATTEMPTS,
        model_concurrency: int = MAX_MODEL_CONCURRENCY,
    ) -> None:
        self.clock = clock
        self.active_limit = min(active_limit, MAX_ACTIVE_SECONDS)
        self.model_limit = min(model_limit, MAX_MODEL_ATTEMPTS)
        self.model_attempts = 0
        self._slots = asyncio.Semaphore(
            max(1, min(model_concurrency, MAX_MODEL_CONCURRENCY))
        )
        self._blocked_code: str | None = None
        self._elapsed = 0.0
        self._started: float | None = None

    @property
    def elapsed(self) -> float:
        return self._elapsed + (
            self.clock() - self._started if self._started is not None else 0
        )

    @contextmanager
    def active(self) -> Iterator[None]:
        if self._started is not None:
            raise RuntimeError("This run already has an active invocation.")
        self._started = self.clock()
        try:
            yield
        finally:
            self._elapsed = self.elapsed
            self._started = None

    async def within_time[T](
        self,
        operation: Callable[[], Awaitable[T]],
        *,
        limit: float = MAX_ACTIVE_SECONDS,
    ) -> T:
        remaining = self.active_limit - self.elapsed
        if remaining <= 0:
            raise ProviderError("timeout")
        try:
            async with asyncio.timeout(min(remaining, limit)):
                return await operation()
        except TimeoutError:
            raise ProviderError("timeout") from None

    async def call_model(self, runnable, prompt: str):
        async def use_slot():
            async with self._slots:
                return await self._call_model_attempt(runnable, prompt)

        return await self.within_time(use_slot)

    async def _call_model_attempt(self, runnable, prompt: str):
        async def invoke():
            if self._blocked_code is not None:
                raise ProviderError(self._blocked_code)
            # Check and reserve synchronously on the run's event loop.
            if self.model_attempts >= self.model_limit:
                raise ProviderError("budget_exhausted")
            self.model_attempts += 1
            with tracing_context(enabled=False):
                return await runnable.ainvoke(prompt)

        try:
            return await self.within_time(invoke, limit=MODEL_TIMEOUT)
        except OutputParserException:
            raise ProviderError("model_invalid") from None
        except (APIError, ChatGoogleGenerativeAIError) as exc:
            api_error = exc if isinstance(exc, APIError) else exc.__cause__
            code = api_error.code if isinstance(api_error, APIError) else None
            safe = {
                400: "model_invalid",
                401: "auth",
                403: "auth",
                429: "rate_limit",
            }.get(code, "model_error")
            if safe in {"auth", "rate_limit"} and self._blocked_code is None:
                self._blocked_code = safe
            raise ProviderError(safe) from None
        except httpx.HTTPError:
            raise ProviderError("model_error") from None


class Services:
    def __init__(
        self,
        model: ChatGoogleGenerativeAI,
        provider: AdzunaSearch,
        budget: RunBudget,
    ) -> None:
        self.budget = budget
        self.provider = provider
        self.gemini = Gemini(model, budget.call_model)
        self.jobs = JobsTool(self.gemini, provider)

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        client: httpx.AsyncClient,
        *,
        http_budget: int = MAX_HTTP_ATTEMPTS,
    ) -> "Services":
        if not (
            settings.gemini_api_key
            and settings.adzuna_app_id
            and settings.adzuna_app_key
        ):
            raise ProviderError("config_missing")
        model = ChatGoogleGenerativeAI(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            vertexai=False,
            retries=0,
            request_timeout=MODEL_TIMEOUT,
            temperature=0,
            max_tokens=4096,
        )
        return cls(
            model, AdzunaSearch(client, settings, budget=http_budget), RunBudget()
        )

    async def decide(
        self, text: str, qa: list[QA], preference: str | None, /
    ) -> Decision:
        return await self.gemini.decide(text, qa, preference)

    async def choose(self, plan: Plan, history: list[Attempt], /) -> Query:
        if self.provider.attempts >= self.provider.budget:
            raise ProviderError("budget_exhausted")
        return await self.jobs.choose(plan, history)

    async def search(self, query: Query, /) -> Page:
        return await self.budget.within_time(lambda: self.jobs.search(query))

    async def paginate(self, query: Query, page_size: int, /) -> Page:
        return await self.budget.within_time(
            lambda: self.provider.search(query, page_size=page_size)
        )

    async def extract(self, batch: Batch, /) -> BatchResult:
        return await self.gemini.extract(batch)

    async def draft(self, stats: Stats, plan: Plan, /) -> Draft:
        return await self.gemini.draft(stats, plan)
