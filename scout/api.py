"""Same-origin HTTP API for Talent Market Scout runs."""

import asyncio
import os
from collections.abc import Callable
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from secrets import compare_digest
from time import monotonic
from typing import Annotated

import httpx
from fastapi import FastAPI, Header, Response
from fastapi import Request as HTTPRequest
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from scout.config import Settings, load_settings
from scout.graph import PlanApproval, apply_plan_edits
from scout.models import NonBlank, Request
from scout.preferences import Profiles, current_profile, profile_hash
from scout.runtime import MAX_ACTIVE_SECONDS, Services
from scout.sessions import IDLE_SECONDS, Registry, ResourceFactory, RunRejected

STATIC_EXPORT = Path(__file__).resolve().parents[1] / "web" / "out"

Answer = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)
]


class ClarificationResume(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pause_id: NonBlank
    answers: list[Answer] = Field(min_length=1, max_length=3)


class ApprovalResume(PlanApproval):
    pause_id: NonBlank


@asynccontextmanager
async def _live_services(settings: Settings):
    async with httpx.AsyncClient() as client:
        services = Services.from_settings(settings, client)
        gemini_client = services.gemini.model.client
        try:
            yield services
        finally:
            if gemini_client is not None:
                try:
                    await gemini_client.aio.aclose()
                finally:
                    gemini_client.close()


def create_app(
    settings: Settings | None = None,
    *,
    factory: ResourceFactory | None = None,
    hosted: bool | None = None,
    clock: Callable[[], float] = monotonic,
    idle_seconds: float = IDLE_SECONDS,
    active_seconds: float = MAX_ACTIVE_SECONDS,
) -> FastAPI:
    settings = settings if settings is not None else load_settings()
    if hosted is None:
        hosted = any(
            os.getenv(name, "").lower() == "true" for name in ("RENDER", "SCOUT_HOSTED")
        )
    providers_configured = factory is not None or bool(
        settings.gemini_api_key and settings.adzuna_app_id and settings.adzuna_app_key
    )
    registry = Registry(
        factory or (lambda: _live_services(settings)),
        clock=clock,
        idle_seconds=idle_seconds,
        active_seconds=active_seconds,
    )

    profiles = Profiles(registry.store)

    def require_profile(token: str | None) -> str:
        try:
            return profile_hash(token)
        except ValueError as exc:
            raise RunRejected(422, str(exc)) from None

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        reaper = asyncio.create_task(registry.reap())
        try:
            yield
        finally:
            reaper.cancel()
            with suppress(asyncio.CancelledError):
                await reaper
            await registry.shutdown()

    app = FastAPI(title="Talent Market Scout", lifespan=lifespan)
    app.state.registry = registry

    @app.middleware("http")
    async def no_run_cache(request, call_next):
        response = await call_next(request)
        if (
            request.url.path.startswith("/api/runs")
            or request.url.path == "/api/preferences"
        ):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RunRejected)
    async def rejected(_: HTTPRequest, error: RunRejected) -> JSONResponse:
        headers = (
            {"Retry-After": str(error.retry_after)}
            if error.retry_after is not None
            else None
        )
        return JSONResponse(
            {"detail": str(error)}, status_code=error.status_code, headers=headers
        )

    @app.exception_handler(RequestValidationError)
    async def invalid_request(
        _: HTTPRequest, error: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse({"detail": "Invalid request payload."}, status_code=422)

    @app.get("/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/runs", status_code=202)
    async def start(
        request: Request,
        x_demo_code: Annotated[str | None, Header()] = None,
        x_profile_token: Annotated[str | None, Header()] = None,
    ) -> dict:
        demo_code = settings.demo_code
        if (
            not settings.live_enabled
            or not providers_configured
            or (hosted and not demo_code)
        ):
            raise RunRejected(
                503, "Live runs are unavailable. Check provider and demo configuration."
            )
        if demo_code is not None and (
            not x_demo_code
            or not compare_digest(
                x_demo_code.encode(), demo_code.get_secret_value().encode()
            )
        ):
            raise RunRejected(403, "Invalid demo code.")
        profile = (
            profiles.open(require_profile(x_profile_token))
            if request.remember
            else None
        )
        marker = current_profile.set(profile)
        try:
            session, token = registry.start(request)
        finally:
            current_profile.reset(marker)
        return {"run_id": session.run_id, "token": token, "status": "running"}

    @app.delete("/api/preferences", status_code=204)
    async def clear_preference(
        x_profile_token: Annotated[str | None, Header()] = None,
    ) -> Response:
        profiles.clear(require_profile(x_profile_token))
        return Response(status_code=204)

    @app.get("/api/runs/{run_id}")
    async def get_run(
        run_id: str, authorization: Annotated[str | None, Header()] = None
    ) -> dict:
        session = registry.authorized(run_id, authorization)
        session.last_seen = registry.clock()
        return session.snapshot()

    @app.post("/api/runs/{run_id}/resume", status_code=202)
    async def resume(
        run_id: str,
        body: ClarificationResume | ApprovalResume,
        authorization: Annotated[str | None, Header()] = None,
    ) -> dict:
        session = registry.authorized(run_id, authorization)
        pause = session.pause
        if (
            isinstance(body, ApprovalResume)
            and pause is not None
            and pause.pause_id == body.pause_id
            and pause.kind == "approve"
        ):
            assert pause.plan is not None
            try:
                apply_plan_edits(pause.plan, body.edits)
            except ValueError as exc:
                raise RunRejected(422, str(exc)) from None
        payload = body.model_dump(mode="json", exclude={"pause_id"}, exclude_none=True)
        return await registry.resume(session, body.pause_id, payload)

    # The catch-all mount comes after health and API routes.
    if (STATIC_EXPORT / "index.html").is_file():
        app.mount("/", StaticFiles(directory=STATIC_EXPORT, html=True), name="frontend")

    return app


app = create_app()
