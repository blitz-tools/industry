"""#330's slice 2 tests: the sync-now POSTs spawn their pass as a
tracked background task (the request returns immediately; the pass
outlives it — the survival contract), the churn overlay rides the
redirect's `syncing` param and polls the status endpoint, and the
most recent pass's outcome threads into the overlay's final reload
when the spawning surface carries it."""

import asyncio

import respx

from app.sync_now import spawn_sync, sync_running
from tests.test_assets_page import _login

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"


@respx.mock
async def test_status_endpoint_reports_running_and_outcome(app, client):
    await _login(client)

    # Idle: nothing in flight.
    response = await client.get("/sync/status")
    assert response.status_code == 200
    assert response.json() == {"running": False, "outcome": None, "carry_outcome": False}

    # A gated pass in flight: running reads True until the gate opens.
    gate = asyncio.Event()

    async def work():
        await gate.wait()
        return "ok"

    spawn_sync(app, work, carry_outcome=True)
    assert sync_running(app)
    response = await client.get("/sync/status")
    assert response.json()["running"] is True

    gate.set()
    await asyncio.gather(*app.state.sync_tasks)
    app.state.sync_tasks.clear()
    response = await client.get("/sync/status")
    assert response.json() == {"running": False, "outcome": "ok", "carry_outcome": True}


@respx.mock
async def test_status_endpoint_requires_auth(app, client):
    response = await client.get("/sync/status")
    assert response.status_code == 401


@respx.mock
async def test_spawned_pass_outlives_the_request(app, client):
    """The survival contract (#330's owner verification ask): a pass
    spawned by a request keeps running after the request completes —
    the tracked task is strong-referenced on app.state, never a
    request-scoped await."""
    gate = asyncio.Event()
    ran = False

    async def work():
        nonlocal ran
        await gate.wait()
        ran = True
        return None

    spawn_sync(app, work)
    assert not ran  # the request would have returned here
    gate.set()
    await asyncio.gather(*app.state.sync_tasks)
    app.state.sync_tasks.clear()
    assert ran
    assert not sync_running(app)


@respx.mock
async def test_churn_overlay_rides_the_param(app, client):
    await _login(client)

    shown = await client.get("/dashboard", params={"syncing": "1"})
    assert shown.status_code == 200
    assert "Syncing — the world is being refreshed" in shown.text
    assert "/sync/status" in shown.text  # the poller is wired

    plain = await client.get("/dashboard")
    assert "Syncing — the world is being refreshed" not in plain.text
