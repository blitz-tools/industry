"""Database engine, session factory, and shared declarative base."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import DateTime, event, func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

logger = logging.getLogger(__name__)

# Naive UTC everywhere: timezone-aware datetimes are unreliable on SQLite.
# All expiry math goes through utc_now() so nothing else constructs datetimes.


def utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(), default=utc_now, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(), default=utc_now, onupdate=utc_now, nullable=False
    )


def make_engine(database_url: str, **engine_kwargs) -> AsyncEngine:
    """The one engine factory (the app and the test fixtures share it,
    so behavior like the SQLite pragmas below can never drift between
    them). Extra kwargs pass straight through to create_async_engine."""
    engine = create_async_engine(database_url, echo=False, **engine_kwargs)
    if database_url.startswith("sqlite"):
        # SQLite does not enforce foreign keys unless told to — without
        # this, every ON DELETE rule in the models (the plan snapshots'
        # CASCADE, the superseded-by pointer's SET NULL) is dead DDL and
        # deleting a parent row orphans its children.
        #
        # WAL + busy_timeout: the concurrency hardening (2026-12-04,
        # after the "database is locked" 500s on the roster page;
        # raised 2026-12-09 after the export POST 500'd despite it).
        # The world sync's snapshot replaces (the orders book's
        # ~100k-row delete+insert pass) hold the write lock for
        # seconds at a stretch — LONGER when the WAL has grown (a
        # pinned read mark keeps checkpoints from resetting it, and a
        # 100MB WAL makes every replace slower); in rollback-journal
        # mode a hot journal blocks READS too, and writers past the
        # sqlite3 default 5s timeout fail outright — page renders and
        # the roster's per-card ESI-cache writes collided with every
        # big sync pass. WAL lets readers through during writes;
        # busy_timeout makes writers queue instead of 500ing — 120s
        # covers a replace running against a months-bloated WAL, so a
        # slow-but-succeeding export beats a 500 either way.
        # In-memory databases (the test fixtures) read WAL as "memory"
        # and carry on unaffected.
        @event.listens_for(engine.sync_engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=120000")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    return engine


def make_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def checkpoint_wal(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    attempts: int = 3,
) -> None:
    """Reset the WAL file (#226's transaction-hygiene net): a
    TRUNCATE checkpoint run on the syncs' own schedule, all tick
    sessions closed around it. Failing to reset means a connection
    still holds an old read mark (the pin the 2026-12-09 hunt found:
    a read transaction held across ESI awaits keeps autocheckpoint
    from ever resetting the log, and a months-grown WAL stretched the
    orders replace past the busy timeout and 500'd exports) — retried
    a few times for the transient page-render marks, logged when the
    pin persistently holds. Never raises: the tick must survive its
    own hygiene."""
    for attempt in range(attempts):
        try:
            async with session_factory() as db:
                busy, _log, _checkpointed = (
                    await db.execute(text("PRAGMA wal_checkpoint(TRUNCATE)"))
                ).fetchone()
        except SQLAlchemyError:
            logger.warning("wal checkpoint failed on attempt %d", attempt + 1)
            return
        if not busy:
            return  # the log is reset
        await asyncio.sleep(2)
    logger.warning(
        "wal checkpoint could not reset the log after %d attempts — "
        "a connection holds an old read mark",
        attempts,
    )


# The retry flavor WAL + busy_timeout cannot cover: a read-then-write
# session whose snapshot went stale while another connection committed
# (SQLite raises BUSY immediately — waiting cannot fix a stale
# snapshot). The ESI read path is read-then-write by design (cache
# read → telemetry/cache write), so page renders during a background
# tick's write window can hit it; the rollback discards the stale
# snapshot and the fresh attempt queues on busy_timeout like any
# other writer.
SQLITE_LOCKED = "database is locked"


async def commit_retrying_locked(
    db: AsyncSession,
    write: Callable[[], Awaitable[None]],
    *,
    attempts: int = 3,
    backoff_seconds: float = 0.5,
) -> bool:
    """Run `write` and commit, retrying on SQLite's 'database is
    locked'. True on success; False when the lock outlives the
    retries (or a different error surfaces — the caller's never-raise
    contract decides what that means). The write must be safe to
    re-run: a locked statement raises BEFORE committing, so nothing
    landed. Never raises."""
    for attempt in range(attempts):
        try:
            await write()
            await db.commit()
            return True
        except SQLAlchemyError as exc:
            if SQLITE_LOCKED not in str(exc):
                return False
            # The failed transaction is unusable either way — ending
            # it is mandatory (it also discards the stale snapshot the
            # retry needs gone).
            with contextlib.suppress(Exception):
                await db.rollback()
            if attempt == attempts - 1:
                return False
            await asyncio.sleep(backoff_seconds * (attempt + 1))
    return False


async def session_dependency(
    session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[AsyncSession]:
    """Yield a DB session, rolling back on error."""
    async with session_factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise


async def sqlite_stats(db: AsyncSession, database_url: str) -> dict:
    """Read-time SQLite health facts for the Observability page (M15):
    storage usage (page stats plus the on-disk files, WAL included) and
    per-table row counts. Read-only — renders stay side-effect-free.
    File sizes are None on a non-file database (the test suite's
    in-memory engine); page stats and counts always read.

    Best-practice context for the numbers (recorded in TODO.md's
    observability item): freelist pages are reclaimable space (a large
    fraction = a VACUUM candidate), a persistent -wal file means
    journal_mode=WAL with un-checkpointed frames, and query response
    times are the missing headroom signal — future work on the engine's
    event hooks, not readable here."""
    conn = await db.connection()

    async def pragma(name: str) -> int | str:
        return (await conn.exec_driver_sql(f"PRAGMA {name}")).scalar()

    page_size = await pragma("page_size")
    page_count = await pragma("page_count")
    freelist_count = await pragma("freelist_count")
    journal_mode = await pragma("journal_mode")
    used_bytes = page_size * page_count
    free_bytes = page_size * freelist_count

    file_bytes: int | None = None
    wal_bytes: int | None = None
    prefix = "sqlite+aiosqlite://"
    if database_url.startswith(prefix):
        rest = database_url[len(prefix) :].strip("/")
        if rest:  # a file-backed database; empty means :memory:
            path = Path(rest[1:]) if rest.startswith("/") else Path(rest)
            if path.exists():
                file_bytes = path.stat().st_size
                wal = path.with_name(path.name + "-wal")
                wal_bytes = wal.stat().st_size if wal.exists() else 0

    tables = []
    total_rows = 0
    for table in Base.metadata.sorted_tables:
        count = (
            await db.execute(select(func.count()).select_from(table))
        ).scalar_one()
        tables.append({"name": table.name, "rows": count})
        total_rows += count
    tables.sort(key=lambda table: (-table["rows"], table["name"]))
    return {
        "used_bytes": used_bytes,
        "free_bytes": free_bytes,
        "file_bytes": file_bytes,
        "wal_bytes": wal_bytes,
        "journal_mode": journal_mode,
        "total_rows": total_rows,
        "tables": tables,
    }
