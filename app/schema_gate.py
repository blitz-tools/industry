"""The startup schema gate (issue #192, HOSTING Phase 0.2).

The app must never serve code that's ahead of — or rolled back
against — the database schema. The dev deployment's auto-reload swaps
code the moment a file is saved while ``industry.db`` migrates only on
the manual ``alembic upgrade head``; that window used to surface as
cascading ``no such column`` tick errors and, once, as wedged write
transactions that took the site down (2026-12-07). The gate renders
the window as an explicit state instead: dev answers every request
with a 503 naming the exact fix command (a banner, NEVER
auto-migration — auto-apply would execute mid-edit, unreviewed
migration files from the working tree); production exits non-zero at
startup so deploy tooling sees a failed step, not a sick app.

The state compares the database's ``alembic_version`` row against the
code's script head. A database with NO version row (a fresh
``create_all`` database — the test harness, a hand-built dev DB) is
treated as OK: no version row is not lag, and production containers
always migrate before serving so the row exists there.
"""

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

logger = logging.getLogger(__name__)

# The code's migrations live beside the package (/app/alembic in both
# the dev bind-mount and the production image).
_VERSIONS_DIR = Path(__file__).resolve().parents[1] / "alembic"

# Re-check at most this often — the 503 clears within seconds of the
# migration landing, without a query on every request.
_CHECK_TTL_SECONDS = 5.0

GATE_OK = "ok"
GATE_DB_BEHIND = "db_behind"
GATE_DB_AHEAD = "db_ahead"


@dataclass(frozen=True)
class GateState:
    """One schema-gate reading: the compared revisions, the verdict,
    and the operator-facing message (None when OK)."""

    status: str
    db_revision: str | None
    code_revision: str | None
    message: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == GATE_OK


# Cached per process: the code's scripts cannot change under a running
# process (auto-reload restarts it; production images are immutable).
@lru_cache(maxsize=1)
def code_revision() -> str | None:
    """The code's alembic head — the newest revision the carried
    scripts define."""
    script = ScriptDirectory(str(_VERSIONS_DIR))
    return script.get_current_head()


@lru_cache(maxsize=1)
def _known_revisions() -> frozenset[str]:
    """Every revision id the code's scripts define (the chain walk)."""
    script = ScriptDirectory(str(_VERSIONS_DIR))
    return frozenset(revision.revision for revision in script.walk_revisions())


async def db_revision(session_factory: Callable[[], Awaitable]) -> str | None:
    """The database's ``alembic_version`` row. None when the table is
    missing (a fresh ``create_all`` database — not lag) or unreadable."""
    try:
        async with session_factory() as session:
            row = (
                await session.execute(text("SELECT version_num FROM alembic_version"))
            ).scalar_one_or_none()
    except OperationalError:
        return None
    return row


def _compare(head: str | None, db_rev: str | None) -> GateState:
    if db_rev is None or head is None or db_rev == head:
        return GateState(GATE_OK, db_rev, head)
    if db_rev in _known_revisions():
        # Below the head on the code's own chain: the dev-lag shape.
        return GateState(
            GATE_DB_BEHIND,
            db_rev,
            head,
            message=(
                f"Database schema is behind the code (database at {db_rev},"
                f" code at {head}) — run alembic upgrade head (dev:"
                " podman exec industry_dev_1 /opt/venv/bin/alembic"
                " upgrade head). Until then every page answers this notice"
                " and the background syncs stay paused."
            ),
        )
    # Not on the code's chain at all: older code against a newer schema
    # — the rolled-back-deployment shape. Refuse to serve.
    return GateState(
        GATE_DB_AHEAD,
        db_rev,
        head,
        message=(
            f"Database schema is AHEAD of the code (database at {db_rev},"
            f" code at {head}) — this deployment is running older code"
            " against a newer schema. Restore the previous code or"
            " migrate forward; never serve this state."
        ),
    )


class SchemaGate:
    """The shared schema-lag state, computed at most every TTL so the
    503 self-heals within seconds of the migration landing (applying a
    migration changes no files, so no reload fires to recompute it).
    One instance is shared by the middleware, the loops, and /healthz
    (``GATE`` below) so they all read the same cache."""

    def __init__(self, ttl_seconds: float = _CHECK_TTL_SECONDS) -> None:
        self._ttl = ttl_seconds
        self._checked_at = 0.0
        self._state = GateState(GATE_OK, None, None)

    def reset(self) -> None:
        """Drop the cache (tests swap databases under the singleton)."""
        self._checked_at = 0.0
        self._state = GateState(GATE_OK, None, None)

    async def current(self, session_factory: Callable[[], Awaitable]) -> GateState:
        if time.monotonic() - self._checked_at < self._ttl:
            return self._state
        state = _compare(code_revision(), await db_revision(session_factory))
        self._checked_at = time.monotonic()
        self._state = state
        return state

    async def startup(self, session_factory: Callable[[], Awaitable]) -> GateState:
        """An uncached compute — the lifespan's startup check (and the
        tests' deliberate manipulations)."""
        self.reset()
        return await self.current(session_factory)


# The process-wide gate: main's middleware, /healthz, and the loops'
# tick-top checks all share one cache.
GATE = SchemaGate()


async def schema_pending(session_factory: Callable[[], Awaitable]) -> GateState | None:
    """The shared gate's state, or None when OK — the loops' tick-top
    check, one line beside the maintenance_mode() check."""
    state = await GATE.current(session_factory)
    return None if state.ok else state
