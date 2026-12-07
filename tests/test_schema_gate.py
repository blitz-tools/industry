"""The startup schema gate (issue #192): the database's
alembic_version against the code's script head. Dev renders the lag as
a 503 naming the fix command (never auto-migration); production
refuses to start; the background ticks skip while pending; the state
re-checks on a short TTL so applying the migration heals the app
without a restart. The harness stamps every test database at the
code's head (conftest), so the whole suite runs through a real,
passing gate — these tests manipulate the stamp."""

import pytest
import respx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.esi.world import world_sync_tick
from app.main import create_app
from app.schema_gate import GATE, GateState, code_revision, db_revision
from tests.conftest import TEST_SETTINGS


async def _stamp(db_session, revision: str) -> None:
    """Set the test database's alembic_version row (the table holds
    exactly one row) and drop the gate's TTL cache — the next request
    or tick re-checks against the new state."""
    await db_session.execute(
        text("UPDATE alembic_version SET version_num = :rev"), {"rev": revision}
    )
    await db_session.commit()
    GATE.reset()


def test_code_revision_is_the_script_head():
    """The code's revision is the alembic head — non-empty and stable
    within a process."""
    assert code_revision() is not None
    assert code_revision() == code_revision()


async def test_stamped_at_head_serves(app, db_session, client):
    """The harness's stamp: the gate reads OK and /healthz serves —
    the whole suite's implicit contract, pinned once explicitly."""
    assert await db_revision(app.state.session_factory) == code_revision()
    response = await client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["schema"]["ok"] is True
    assert body["schema"]["database"] == code_revision()
    assert body["version"]


async def test_db_behind_answers_503_with_the_fix(db_session, client):
    """The dev-lag shape: a database stamped below the code's head —
    every page answers 503 naming the exact fix command; static assets
    and /healthz keep serving; recovery follows the stamp live (the
    TTL cache reset), no restart."""
    head = code_revision()
    behind = "0001"  # the chain's first revision, always known
    await _stamp(db_session, behind)

    response = await client.get("/")
    assert response.status_code == 503
    assert "behind the code" in response.text
    assert f"database at {behind}" in response.text
    assert f"code at {head}" in response.text
    assert "alembic upgrade head" in response.text

    # The excluded paths keep serving (browsers must see recovery);
    # /healthz reports the gate as JSON.
    assert (await client.get("/static/style.css")).status_code == 200
    health = await client.get("/healthz")
    assert health.status_code == 503
    assert health.json()["schema"]["ok"] is False

    # Recovery: stamp back to the head — the next request serves.
    await _stamp(db_session, head)
    assert (await client.get("/")).status_code == 200


async def test_db_ahead_answers_503_with_the_rollback_warning(db_session, client):
    """The rolled-back-deployment shape: a database revision the code's
    scripts don't know — also gated, with the rollback warning."""
    await _stamp(db_session, "9999_future")
    response = await client.get("/")
    assert response.status_code == 503
    assert "AHEAD of the code" in response.text
    assert "never serve this state" in response.text


@respx.mock
async def test_ticks_skip_while_pending(db_session, app):
    """The background loops refuse to tick while the gate is pending —
    the fix for the wedged-transaction cascade: a forced world tick
    under a lagging stamp writes nothing and attempts no HTTP (the
    transport is unmocked and would raise)."""
    await _stamp(db_session, "0001")
    await world_sync_tick(
        app.state.session_factory, app.state.http, TEST_SETTINGS, force=True
    )
    rows = (await db_session.execute(text("SELECT * FROM data_syncs"))).all()
    assert rows == []


async def test_production_startup_refuses_to_serve(tmp_path):
    """The production path: with DEV_AUTO_RELOAD off, a lagging
    database fails the lifespan startup (uvicorn exits non-zero) —
    deploy tooling sees a failed step, not a sick app."""
    # A file database stamped behind; the lifespan builds its own
    # engine from settings.database_url, so point it here.
    db_path = tmp_path / "gate.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "CREATE TABLE alembic_version"
                " (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
            )
        )
        await conn.execute(
            text("INSERT INTO alembic_version (version_num) VALUES ('0001')")
        )
    await engine.dispose()

    settings = TEST_SETTINGS.model_copy(
        update={
            "dev_auto_reload": False,
            "database_url": f"sqlite+aiosqlite:///{db_path}",
        }
    )
    application = create_app(settings)
    with pytest.raises(RuntimeError, match="behind the code"):
        async with application.router.lifespan_context(application):
            pass


def test_gate_state_dataclass():
    """The state's ok property follows the status."""
    assert GateState("ok", "x", "x").ok is True
    assert GateState("db_behind", "x", "y", "message").ok is False
