"""Read-only maintenance mode tests: the marker file gates every write
path while pages keep serving — the ESI layer serves stale from cache
(no HTTP, no telemetry), the background ticks skip, and mutating
requests answer 503 — with the banner explaining the state. The
marker toggles live (checked per call, no restart), which the tests
exercise by flipping it mid-session."""

from datetime import timedelta

import pytest
import respx
from sqlalchemy import select

from app.config import maintenance_mode
from app.db import utc_now
from app.esi.assets import sync_tick
from app.esi.client import PUBLIC_OWNER_ID, ESIClient, ESIError
from app.esi.etag import make_key
from app.esi.world import world_sync_tick
from app.models import Character, DataSync, EsiCache
from tests.conftest import TEST_SETTINGS, token_response
from tests.test_main_character import WALLET_URL
from tests.test_plans_routes import SSO_TOKEN_URL, _login


@pytest.fixture
def marker(tmp_path, monkeypatch):
    """The maintenance marker repointed at a temp path; returns a
    toggle. The helper reads the module global at call time, so the
    patch is live for the client, the ticks, and the templates."""
    path = tmp_path / ".db-maintenance"
    monkeypatch.setattr("app.config.MAINTENANCE_MARKER", path)

    def set_on(on: bool) -> None:
        if on:
            path.touch()
        else:
            path.unlink(missing_ok=True)

    return set_on


def test_marker_toggles_the_mode(marker):
    assert maintenance_mode() is False
    marker(True)
    assert maintenance_mode() is True
    marker(False)
    assert maintenance_mode() is False


@respx.mock
async def test_banner_renders_while_marked(client, marker):
    """The banner rides every page (base.html) and follows the marker
    live — same browser session, flag flipped between requests, no
    restart."""
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    respx.get(WALLET_URL).respond(json=4321.5)
    await _login(client)

    response = await client.get("/dashboard")
    assert response.status_code == 200
    assert "Database maintenance" not in response.text

    marker(True)
    response = await client.get("/dashboard")
    assert response.status_code == 200
    assert "Database maintenance" in response.text
    assert "read-only" in response.text

    marker(False)
    response = await client.get("/dashboard")
    assert "Database maintenance" not in response.text


@respx.mock
async def test_mutations_answer_503_while_marked(client, marker):
    """Every mutating request is gated at the middleware — reads pass,
    writes answer 503 with the explanatory page (the fetch-swap paths
    render the same message)."""
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    await _login(client)

    marker(True)
    response = await client.post("/plans", data={"target": 644, "qty": 10})
    assert response.status_code == 503
    assert "action was not performed" in response.text

    # Reads keep serving through the gate.
    response = await client.get("/plans")
    assert response.status_code == 200

    marker(False)
    # The gate passes writes through again (422: no SDE mirror in this
    # fixture — the point is the status is no longer the gate's 503).
    response = await client.post("/plans", data={})
    assert response.status_code != 503


@respx.mock
async def test_world_tick_skips_while_marked(app, db_session, marker):
    """A forced world tick (the Sync-now path) under the marker touches
    nothing: no family runs, no data_syncs rows appear, and the
    completely unmocked ESI transport proves no HTTP was attempted."""
    marker(True)
    await world_sync_tick(
        app.state.session_factory,
        app.state.http,
        TEST_SETTINGS,
        force=True,
    )
    rows = (await db_session.execute(select(DataSync))).scalars().all()
    assert rows == []


@respx.mock
async def test_character_tick_skips_while_marked(app, db_session, marker):
    """The character sync pass skips the same way — a rostered
    character would otherwise hit ESI (unmocked here) and record sync
    rows."""
    db_session.add(
        Character(
            character_id=1234,
            name="Test Pilot",
            owner_hash="owner-1",
            scopes="publicData",
            access_token="tok",
            access_token_expires_at=utc_now() + timedelta(minutes=30),
            refresh_token="R",
        )
    )
    await db_session.commit()
    marker(True)
    await sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)
    rows = (await db_session.execute(select(DataSync))).scalars().all()
    assert rows == []


@respx.mock
async def test_esi_serves_stale_while_marked(app, db_session, marker):
    """The ESI layer in maintenance: a cached entry serves even past
    its Expires window (expired data beats a locked database), with
    zero HTTP (the unmocked transport would raise) and zero writes; a
    cache miss degrades to the caller's no-data path (ESIError)."""
    marker(True)
    path = "/universe/systems/30002510/"
    db_session.add(
        EsiCache(
            key=make_key(PUBLIC_OWNER_ID, path, None),
            character_id=PUBLIC_OWNER_ID,
            path=path,
            params_json="{}",
            body='{"name": "Amamake"}',
            etag='"stale"',
            expires_at=utc_now() - timedelta(hours=1),
        )
    )
    await db_session.commit()

    esi = ESIClient(
        app.state.http,
        TEST_SETTINGS,
        db_session,
        clock=app.state.esi_clock,
        limiter=app.state.esi_limiter,
    )
    body = await esi.get_public(path)
    assert body == {"name": "Amamake"}

    with pytest.raises(ESIError):
        await esi.get_public("/universe/systems/99999999/")


@respx.mock
async def test_esi_fresh_serving_unaffected_without_marker(app, db_session, marker):
    """Without the marker nothing changes: a fresh-window hit serves
    from cache as always (the zero-HTTP compliance path), and the
    maintenance branch never engages."""
    marker(False)
    path = "/universe/systems/30002510/"
    db_session.add(
        EsiCache(
            key=make_key(PUBLIC_OWNER_ID, path, None),
            character_id=PUBLIC_OWNER_ID,
            path=path,
            params_json="{}",
            body='{"name": "Amamake"}',
            etag='"fresh"',
            expires_at=utc_now() + timedelta(hours=1),
        )
    )
    await db_session.commit()

    esi = ESIClient(
        app.state.http,
        TEST_SETTINGS,
        db_session,
        clock=app.state.esi_clock,
        limiter=app.state.esi_limiter,
    )
    body = await esi.get_public(path)
    assert body == {"name": "Amamake"}
