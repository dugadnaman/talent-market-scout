"""In-memory run registry and lifecycle for a single async API worker."""

import asyncio
import logging
from collections import deque
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from dataclasses import dataclass, field
from hashlib import sha256
from secrets import compare_digest, token_urlsafe
from time import monotonic
from typing import Literal, Protocol, cast
from uuid import uuid4

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.memory import InMemoryStore
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict

from scout.graph import build_graph
from scout.jobs import ProviderError
from scout.models import Plan, Request
from scout.ports import AnalysisServices
from scout.render import markdown
from scout.report import Brief
from scout.runtime import MAX_ACTIVE_SECONDS, RunBudget

IDLE_SECONDS = 30 * 60
START_WINDOW = 60 * 60
START_LIMIT = 30
logger = logging.getLogger(__name__)

RunStatus = Literal[
    "running", "paused", "complete", "partial", "needs_input", "insufficient", "failed"
]


class RunServices(AnalysisServices, Protocol):
    budget: RunBudget


type ResourceFactory = Callable[[], AbstractAsyncContextManager[RunServices]]


class Pause(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pause_id: str
    kind: Literal["clarify", "approve"]
    questions: list[str] | None = None
    plan: Plan | None = None


class RunRejected(Exception):
    def __init__(
        self, status_code: int, message: str, retry_after: int | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


@dataclass
class Session:
    run_id: str
    token_digest: bytes
    last_seen: float
    status: RunStatus = "running"
    stage: str = "intake"
    pause: Pause | None = None
    brief: Brief | None = None
    error: dict[str, str] | None = None
    task: asyncio.Task[None] | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    resources: AsyncExitStack = field(default_factory=AsyncExitStack)
    services: RunServices | None = None
    graph: CompiledStateGraph | None = None

    def snapshot(self) -> dict:
        value = {"run_id": self.run_id, "status": self.status, "stage": self.stage}
        if self.pause is not None:
            value["pause"] = self.pause.model_dump(mode="json", exclude_none=True)
        if self.brief is not None:
            value["brief"] = self.brief.model_dump(mode="json")
            value["markdown"] = markdown(self.brief)
        if self.error is not None:
            value["error"] = self.error
        return value


class Registry:
    def __init__(
        self,
        factory: ResourceFactory,
        *,
        clock: Callable[[], float] = monotonic,
        idle_seconds: float = IDLE_SECONDS,
        active_seconds: float = MAX_ACTIVE_SECONDS,
    ) -> None:
        self.factory = factory
        self.clock = clock
        self.idle_seconds = idle_seconds
        self.active_seconds = min(active_seconds, MAX_ACTIVE_SECONDS)
        self.sessions: dict[str, Session] = {}
        self.active: Session | None = None
        self.starts: deque[float] = deque()
        self.closing = False
        allowed = [
            *(
                ("scout.models", name)
                for name in (
                    "Request",
                    "Scope",
                    "QA",
                    "Plan",
                    "Query",
                    "Attempt",
                    "Posting",
                    "Batch",
                )
            ),
            *(("scout.report", name) for name in ("BatchResult", "Stats", "Brief")),
        ]
        self.saver = InMemorySaver(
            serde=JsonPlusSerializer(allowed_msgpack_modules=allowed)
        )
        self.store = InMemoryStore()

    def _require_slot(self) -> None:
        if self.closing:
            raise RunRejected(503, "The run service is shutting down.")
        if self.active is not None:
            raise RunRejected(
                429, "Another run is active. Try again shortly.", retry_after=2
            )

    def _schedule(self, session: Session, payload: dict | Command) -> None:
        self.active = session
        session.status = "running"
        session.pause = None
        session.last_seen = self.clock()
        session.task = asyncio.create_task(self._advance(session, payload))

    def start(self, request: Request) -> tuple[Session, str]:
        self._require_slot()
        now = self.clock()
        while self.starts and self.starts[0] <= now - START_WINDOW:
            self.starts.popleft()
        if len(self.starts) >= START_LIMIT:
            retry_after = max(1, int(self.starts[0] + START_WINDOW - now + 1))
            raise RunRejected(429, "Hourly run limit reached.", retry_after)
        token = token_urlsafe(32)
        session = Session(str(uuid4()), sha256(token.encode()).digest(), now)
        self.sessions[session.run_id] = session
        self.starts.append(now)
        self._schedule(session, {"request": request})
        return session, token

    def authorized(self, run_id: str, authorization: str | None) -> Session:
        session = self.sessions.get(run_id)
        scheme, _, token = (authorization or "").partition(" ")
        if (
            session is None
            or scheme.lower() != "bearer"
            or not token
            or not compare_digest(sha256(token.encode()).digest(), session.token_digest)
            or (
                self.active is not session
                and self.clock() - session.last_seen >= self.idle_seconds
            )
        ):
            raise RunRejected(404, "Run not found.")
        return session

    async def resume(self, session: Session, pause_id: str, payload: dict) -> dict:
        async with session.lock:
            if self.sessions.get(session.run_id) is not session:
                raise RunRejected(404, "Run not found.")
            pause = session.pause
            if (
                session.status != "paused"
                or pause is None
                or pause.pause_id != pause_id
            ):
                raise RunRejected(
                    409, "This pause has already been answered or is no longer current."
                )
            if pause.kind == "clarify":
                answers = payload.get("answers")
                if answers is None or len(answers) != len(pause.questions or []):
                    raise RunRejected(422, "Provide one nonblank answer per question.")
            elif payload.get("approved") is not True:
                raise RunRejected(422, "This pause requires a search plan approval.")
            self._require_slot()
            self._schedule(session, Command(resume=payload))
            return session.snapshot()

    async def _advance(self, session: Session, payload: dict | Command) -> None:
        config = {
            "configurable": {"thread_id": session.run_id},
            "recursion_limit": 64,
            "max_concurrency": 2,
        }
        started = self.clock()
        try:
            pause = None
            state = {}
            async with asyncio.timeout(self.active_seconds) as timeout:
                if session.services is None:
                    session.services = await session.resources.enter_async_context(
                        self.factory()
                    )
                    session.graph = build_graph(
                        session.services, self.saver, self.store
                    )
                assert session.graph is not None
                budget = session.services.budget
                remaining = max(0, self.active_seconds - budget.elapsed)
                deadline = timeout.when()
                assert deadline is not None
                timeout.reschedule(
                    min(deadline, asyncio.get_running_loop().time() + remaining)
                )
                with budget.active():
                    async for mode, update in session.graph.astream(
                        payload, config, stream_mode=["updates", "values"]
                    ):
                        if mode == "values":
                            state = update
                        elif interrupts := update.get("__interrupt__"):
                            item = interrupts[0]
                            pause = Pause.model_validate(
                                {"pause_id": item.id, **item.value}
                            )
                            session.stage = pause.kind
                        else:
                            session.stage = next(iter(update), session.stage)
            if pause is not None:
                session.status, session.pause = "paused", pause
            else:
                session.status = cast(RunStatus, state["status"])
                session.brief = state.get("brief")
                session.error = state.get("error")
        except TimeoutError:
            self._failed(
                session,
                "timeout",
                "The run exceeded its active time limit. Start a new run.",
            )
        except ProviderError as exc:
            self._failed(
                session,
                exc.code,
                "Check provider configuration and free quota before trying again.",
            )
        except asyncio.CancelledError:
            self._failed(
                session, "cancelled", "The run service stopped. Start a new run."
            )
            raise
        except Exception as exc:  # noqa: BLE001 - isolate the background task without exposing provider details
            logger.error(
                "Run %s failed in %s (%s)",
                session.run_id[:8],
                session.stage,
                type(exc).__name__,
            )
            self._failed(
                session, "internal", "The run could not finish. Start a new run."
            )
        finally:
            if session.status != "paused":
                await self._close(session)
            session.last_seen = self.clock()
            if self.active is session:
                self.active = None
            logger.info(
                "Run %s stage=%s status=%s elapsed=%.2f",
                session.run_id[:8],
                session.stage,
                session.status,
                self.clock() - started,
            )

    @staticmethod
    def _failed(session: Session, code: str, message: str) -> None:
        session.status = "failed"
        session.error = {"code": code, "message": message}

    @staticmethod
    async def _close(session: Session) -> None:
        try:
            await session.resources.aclose()
        except Exception as exc:  # noqa: BLE001 - release the active slot even if a provider close fails
            logger.warning(
                "Run %s cleanup failed (%s)", session.run_id[:8], type(exc).__name__
            )
        finally:
            session.services = None
            session.graph = None

    async def expire(self) -> None:
        for session in list(self.sessions.values()):
            async with session.lock:
                if (
                    self.sessions.get(session.run_id) is not session
                    or self.active is session
                    or self.clock() - session.last_seen < self.idle_seconds
                ):
                    continue
                await self._close(session)
                await self.saver.adelete_thread(session.run_id)
                self.sessions.pop(session.run_id)

    async def reap(self) -> None:
        while True:
            await asyncio.sleep(60)
            await self.expire()

    async def shutdown(self) -> None:
        self.closing = True
        tasks = [
            session.task
            for session in self.sessions.values()
            if session.task and not session.task.done()
        ]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        for session in self.sessions.values():
            await self._close(session)
            await self.saver.adelete_thread(session.run_id)
        self.sessions.clear()
        self.active = None
