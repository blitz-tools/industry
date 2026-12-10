"""Engine-factory tests: the SQLite pragmas every connection carries
(WAL + busy_timeout — the 2026-12-04 "database is locked" hardening —
and foreign keys) plus the WAL checkpoint net (#226's transaction
hygiene). The app and the test fixtures share make_engine, so pinning
here pins both."""

import asyncio

import pytest_asyncio
from sqlalchemy import text

from app.db import checkpoint_wal, make_engine, make_session_factory


@pytest_asyncio.fixture
async def file_engine(tmp_path):
    """A file-backed engine (WAL is a no-op on :memory: — the pragma
    reads back "memory" there, so the pin needs a real file)."""
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'pin.db'}")
    yield engine
    await engine.dispose()


async def test_sqlite_connection_pragmas(file_engine):
    """Every connection from the factory carries the hardening pragmas:
    WAL (readers never block on the sync loop's snapshot replaces) and
    a 120s busy timeout (writers queue instead of raising "database is
    locked" — raised from 30s on 2026-12-09 after the export POST
    queued its full 30s against a bloated-WAL replace window and 500'd;
    a slow-but-succeeding write beats a 500 either way)."""
    factory = make_session_factory(file_engine)
    async with factory() as db:
        journal_mode = (
            await db.execute(text("PRAGMA journal_mode"))
        ).scalar_one()
        busy_timeout = (
            await db.execute(text("PRAGMA busy_timeout"))
        ).scalar_one()
        foreign_keys = (
            await db.execute(text("PRAGMA foreign_keys"))
        ).scalar_one()
    assert journal_mode == "wal"
    assert busy_timeout == 120000
    assert foreign_keys == 1


async def test_busy_timeout_queues_writers(tmp_path):
    """The lock collision the roster page hit: while one connection
    holds a write transaction, a second connection's write WAITS (the
    busy timeout) and succeeds once the holder commits — the 500
    becomes a slow request. The waiter runs as its own task (aiosqlite
    executes on a connection thread, so its busy-wait never blocks the
    loop from committing the holder)."""
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'collision.db'}")
    factory = make_session_factory(engine)
    async with factory() as holder:
        await holder.execute(
            text("CREATE TABLE pin (id INTEGER PRIMARY KEY, v TEXT)")
        )
        await holder.execute(text("INSERT INTO pin (v) VALUES ('held')"))
        await holder.flush()

        async def waiter_insert():
            async with factory() as waiter:
                await waiter.execute(
                    text("INSERT INTO pin (v) VALUES ('waited')")
                )
                await waiter.commit()

        wait_task = asyncio.create_task(waiter_insert())
        # Let the waiter reach (and block on) the write lock, then
        # release it — the queued write goes through, no raise.
        await asyncio.sleep(0.2)
        assert not wait_task.done()
        await holder.commit()
        await asyncio.wait_for(wait_task, timeout=5)
    async with factory() as db:
        rows = (await db.execute(text("SELECT v FROM pin"))).scalars().all()
    await engine.dispose()
    assert sorted(rows) == ["held", "waited"]


async def test_checkpoint_wal_resets_the_log(tmp_path):
    """The hygiene net (#226's 2026-12-10 hunt): frames accumulated by
    the writer survive the TRUNCATE checkpoint (data intact) while the
    sidecar file resets — the per-tick guarantee that keeps a pinned
    read mark from growing the log unboundedly (the 100MB WAL that
    stretched the orders replace past the busy timeout and 500'd
    exports)."""
    engine = make_engine(f"sqlite+aiosqlite:///{tmp_path / 'wal.db'}")
    factory = make_session_factory(engine)
    async with factory() as db:
        await db.execute(text("CREATE TABLE probe (x INTEGER)"))
        await db.execute(text("INSERT INTO probe VALUES (7)"))
        await db.commit()
    # The pooled connection stays open: the sidecar persists past the
    # write block exactly as the app's pool keeps it between requests.
    assert (tmp_path / "wal.db-wal").exists()

    await checkpoint_wal(factory)

    wal = tmp_path / "wal.db-wal"
    assert not wal.exists() or wal.stat().st_size == 0
    async with factory() as db:
        (value,) = (await db.execute(text("SELECT x FROM probe"))).fetchone()
    assert value == 7
    await engine.dispose()
