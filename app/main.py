"""Application factory."""

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import MissingGreenlet, StatementError
from starlette.middleware.sessions import SessionMiddleware

from .config import Settings, get_settings, maintenance_mode
from .db import make_engine, make_session_factory
from .esi.assets import asset_sync_loop, jobs_sync_loop
from .esi.world import world_sync_loop
from .markets import ensure_seed_hubs
from .plans import plans_refresh_loop
from .routes import (
    admin,
    assets,
    auth,
    capability,
    character,
    corp,
    fitplans,
    markets,
    planner,
    plans,
    structures,
    training,
    web,
)
from .schema_gate import GATE
from .sde import sde_check_loop
from .templates import app_version, dev_site_version, templates

_package_dir = Path(__file__).parent

logger = logging.getLogger(__name__)


def _wraps_greenlet(exc: BaseException) -> bool:
    """True when the exception's cause chain carries the class the #226
    guard exists for (the ORM loader wraps it in a StatementError, so
    the bare class rarely surfaces alone)."""
    seen: set[int] = set()
    cursor: BaseException | None = exc
    while cursor is not None and id(cursor) not in seen:
        if isinstance(cursor, MissingGreenlet):
            return True
        seen.add(id(cursor))
        cursor = cursor.__cause__
    return False

# While this marker exists, the dev version endpoint tells browsers to hold
# their reloads — mid-development reloads are disruptive to anyone watching.
# Pause: touch the file; resume: remove it (the next poll reloads).
DEV_PAUSE_MARKER = _package_dir.parent / ".dev-reload-paused"


async def seed_startup_state(session_factory) -> None:
    """The startup-time seed pass (#326's anomaly resolution, the
    owner's 2026-12-15 call): the market hub rows exist before any
    render, so `ensure_seed_hubs` stays a no-op select inside GETs and
    the render-purity convention holds without exception. Skipped in
    read-only maintenance mode (the held database must not see
    writes) — the next unheld startup or the first sync pass seeds.
    Never raises: a failed seed logs and the next sync seeds."""
    if maintenance_mode():
        return
    try:
        async with session_factory() as db:
            await ensure_seed_hubs(db)
    except Exception:
        logger.exception("startup hub seed failed — the next sync seeds")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    app.state.http = httpx.AsyncClient(timeout=10.0)
    engine = make_engine(settings.database_url)
    app.state.session_factory = make_session_factory(engine)
    # The schema gate (issue #192): never serve code ahead of — or
    # rolled back against — the database schema. Dev renders the lag
    # as a 503 banner naming the fix (the middleware below); production
    # refuses to start so deploy tooling sees a failed step.
    gate_state = await GATE.startup(app.state.session_factory)
    if not gate_state.ok:
        if settings.dev_auto_reload:
            logger.warning("schema gate: %s", gate_state.message)
        else:
            raise RuntimeError(f"schema gate: {gate_state.message}")
    await seed_startup_state(app.state.session_factory)
    # Background asset sync (single-process, like the refresh locks in
    # esi/client.py): one tick shortly after startup, then per interval.
    sync_task = asyncio.create_task(
        asset_sync_loop(app.state.session_factory, app.state.http, settings)
    )
    # Jobs fast-path sync (#338): the observation clock's 5-minute
    # loop beside the heavyweight 30-minute pass.
    jobs_task = asyncio.create_task(
        jobs_sync_loop(app.state.session_factory, app.state.http, settings)
    )
    # Background SDE check: the published dump MD5 at most once per
    # configured interval; a change drop-and-reimports the mirror.
    sde_task = asyncio.create_task(sde_check_loop(settings))
    # Background public world-state syncs (cost indices, market prices):
    # their own loop — the character-sync tick early-returns on an empty
    # roster, and public data must sync regardless.
    world_task = asyncio.create_task(
        world_sync_loop(app.state.session_factory, app.state.http, settings)
    )
    # Background build-plan progress refresh (M6): DB-only
    # materialization of availability, correlation, and delivery.
    # The shared httpx client rides along (M16): each tick's
    # notifications sweep to the configured webhooks post-commit.
    plans_task = asyncio.create_task(
        plans_refresh_loop(app.state.session_factory, settings, app.state.http)
    )
    yield
    sync_task.cancel()
    jobs_task.cancel()
    sde_task.cancel()
    world_task.cancel()
    plans_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await sync_task
        await jobs_task
        await sde_task
        await world_task
        await plans_task
    # Disposing the engine is critical under --reload, otherwise SQLite
    # connections outlive their event loop.
    await app.state.http.aclose()
    await engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    app = FastAPI(title="industry", lifespan=lifespan)
    app.state.settings = settings

    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        same_site="lax",
        # Only mark the session cookie secure when actually served over TLS.
        https_only=settings.base_url.startswith("https://"),
    )

    @app.middleware("http")
    async def gate_writes_in_maintenance(request: Request, call_next):
        """Read-only maintenance (the marker file): every mutating
        request — sync triggers, plan actions, toggles, exports —
        answers 503 instead of writing, so the database can be held
        exclusively for administrative work while pages keep serving.
        Reads pass untouched (WAL keeps them lock-free)."""
        if maintenance_mode() and request.method not in ("GET", "HEAD", "OPTIONS"):
            return templates.TemplateResponse(
                request,
                "error.html",
                {
                    "message": (
                        "Read-only during database maintenance — the action was"
                        " not performed. Remove the maintenance marker to"
                        " resume normal operation."
                    )
                },
                status_code=503,
            )
        return await call_next(request)

    # Registered last so it wraps OUTSIDE the maintenance gate — the
    # schema 503 preempts everything (the lag window must read as one
    # clear notice, never as maintenance/animation noise).
    @app.middleware("http")
    async def gate_schema_pending(request: Request, call_next):
        """The schema gate's dev surface (issue #192): while the
        database lags the code (or the code is rolled back against it),
        every request answers a 503 naming the exact fix — an explicit
        notice instead of the cascading tick errors the lag window used
        to produce. Static assets and the dev reload poll keep serving
        (browsers must see the recovered state), and /healthz reports
        the gate as JSON. The state re-checks at most every few
        seconds, so applying the migration heals the app with no
        restart."""
        # No session factory (a bare app built without its lifespan —
        # the flag-gating tests): nothing to check.
        session_factory = getattr(app.state, "session_factory", None)
        if session_factory is None:
            return await call_next(request)
        state = await GATE.current(session_factory)
        if (
            not state.ok
            and not request.url.path.startswith("/static")
            and request.url.path not in ("/__dev/version", "/healthz")
        ):
            return templates.TemplateResponse(
                request,
                "error.html",
                {"message": state.message},
                status_code=503,
            )
        return await call_next(request)

    # #226's self-diagnosing guard: an expired-instance attribute read
    # after a mid-flow rollback degrades to a plain 500 with the
    # offending attribute NAMED in the log — the next instance of the
    # hazard class diagnoses itself instead of 500ing anonymously. The
    # sweep's snapshots cover the known holders (the sync flows'
    # facts, the sync-triggering routes' ids and rows); this is the
    # class BACKSTOP the issue asked for, not a fixer — the failing
    # read fails honestly either way. Registered twice: the ORM
    # straight-attribute path raises sqlalchemy's MissingGreenlet
    # wrapped in a StatementError (the loader's statement machinery),
    # and Starlette's handler lookup walks the exception's own MRO —
    # never its __cause__ — so both classes route here; a
    # StatementError with some other cause re-raises (the generic
    # 500's path, without the sweep's log line).
    @app.exception_handler(MissingGreenlet)
    @app.exception_handler(StatementError)
    async def missing_greenlet_guard(request: Request, exc: Exception):
        if isinstance(exc, StatementError) and not _wraps_greenlet(exc):
            raise exc
        logger.error(
            "expired-ORM read on %s %s (a mid-flow rollback expired the"
            " instance — the fix is a snapshot or re-load at the caller,"
            " #226's sweep): %s",
            request.method,
            request.url.path,
            exc,
        )
        return PlainTextResponse("Internal Server Error", status_code=500)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> JSONResponse:
        """The liveness/readiness endpoint (HOSTING Phase 0.1): the app
        version, the schema gate's revisions, the maintenance flag, and
        a DB ping. 200 when healthy; 503 when the gate is pending or
        the database is unreachable — the shape uptime monitoring and
        the upgrade runbook's verify step want."""
        state = await GATE.current(app.state.session_factory)
        database = "up"
        try:
            async with app.state.session_factory() as session:
                await session.execute(text("SELECT 1"))
        except Exception:
            database = "down"
        healthy = state.ok and database == "up"
        return JSONResponse(
            {
                "status": "ok" if healthy else "error",
                "version": app_version(),
                "schema": {
                    "ok": state.ok,
                    "database": state.db_revision,
                    "code": state.code_revision,
                    **({"message": state.message} if state.message else {}),
                },
                "maintenance": maintenance_mode(),
                "database": database,
            },
            status_code=200 if healthy else 503,
        )

    app.include_router(auth.router)
    app.include_router(web.router)
    app.include_router(assets.router)
    app.include_router(character.router)
    app.include_router(corp.router)
    app.include_router(admin.router)
    app.include_router(structures.router)
    app.include_router(markets.router)
    app.include_router(capability.router)
    app.include_router(planner.router)
    app.include_router(fitplans.router)
    app.include_router(plans.router)
    app.include_router(training.router)
    if settings.dev_auto_reload:
        # Dev-only change token that open browsers poll to auto-refresh.
        # Registered only when enabled, so production never serves it.

        @app.get("/__dev/version", include_in_schema=False)
        async def dev_version() -> PlainTextResponse:
            if DEV_PAUSE_MARKER.exists():
                return PlainTextResponse("paused")
            return PlainTextResponse(dev_site_version())

    app.mount("/static", StaticFiles(directory=_package_dir / "static"), name="static")
    return app


app = create_app()
