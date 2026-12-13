"""Token refresh tests: rotation persistence, fast path, invalid_grant."""

from datetime import timedelta

import respx
from sqlalchemy import select

from app.db import utc_now
from app.esi.universe import UniverseResolver
from app.models import Character
from tests.conftest import TEST_SETTINGS, mock_roster_metadata, token_response

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
WALLET_URL = "https://esi.test/latest/characters/1234/wallet/"


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    from urllib.parse import parse_qs, urlparse

    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


async def _run_sync(app, db_session) -> None:
    """The roster kinds' sync pass — the vehicle that now exercises an
    auth'd ESI request (the roster/dashboard renders went DB-pure,
    2026-12-12, so token refresh happens here and at the auth seed, no
    longer at page render). seed_roster_facts runs exactly the
    wallet/location/queue kinds; a per-kind failure never aborts the
    rest."""
    from app.esi.assets import seed_roster_facts
    from app.esi.client import ESIClient

    esi = ESIClient(app.state.http, TEST_SETTINGS, db_session)
    resolver = UniverseResolver(db_session, esi, settings=TEST_SETTINGS)
    characters = (await db_session.execute(select(Character))).scalars().all()
    for character in characters:
        await seed_roster_facts(db_session, esi, resolver, character)


async def _seed_expired_character(db_session) -> Character:
    character = await db_session.get(Character, 1234)
    character.access_token = "stale-token"
    character.access_token_expires_at = utc_now() - timedelta(minutes=5)
    await db_session.commit()
    return character


@respx.mock
async def test_expired_token_triggers_rotation_and_persists(client, app, db_session):
    await _login(client)
    await _seed_expired_character(db_session)

    wallet = respx.get(WALLET_URL).respond(json=4321.5)
    respx.post(SSO_TOKEN_URL).respond(
        json={
            "access_token": "A2",
            "refresh_token": "R2",
            "expires_in": 1199,
        }
    )
    # The wallet kind resolves the public sheet (membership + names)
    # before the auth'd fetch — the routes it needs.
    respx.get("https://esi.test/latest/characters/1234/").respond(
        json={"corporation_id": 98000001}
    )
    respx.get("https://esi.test/latest/corporations/98000001/").respond(
        json={"name": "Federal Freight"}
    )

    # The sync pass is where an auth'd wallet fetch happens now (renders
    # are DB-pure) — it must refresh the stale token in flight.
    await _run_sync(app, db_session)

    # The wallet call used the refreshed token…
    assert wallet.calls.last.request.headers["Authorization"] == "Bearer A2"
    # …and rotation was persisted. expire_all() drops the assertion session's
    # cached instance so we read what the app actually committed.
    db_session.expire_all()
    character = await db_session.get(Character, 1234)
    assert character.refresh_token == "R2"
    assert character.access_token == "A2"
    # The synced balance renders from the database.
    response = await client.get("/dashboard")
    assert response.status_code == 200
    assert "4,321.50" in response.text


@respx.mock
async def test_fresh_token_skips_refresh_endpoint(client, app, db_session):
    await _login(client)

    # Any call to the token endpoint during the sync proves a needless
    # refresh. Snapshot the count first: the login exchange above
    # legitimately hit this route, and a route without a response would make
    # an actual refresh fail loudly anyway.
    token_route = respx.post(SSO_TOKEN_URL)
    calls_before = len(token_route.calls)
    respx.get(WALLET_URL).respond(json=99.0)
    # The wallet kind's public-sheet routes (see the expired test).
    respx.get("https://esi.test/latest/characters/1234/").respond(
        json={"corporation_id": 98000001}
    )
    respx.get("https://esi.test/latest/corporations/98000001/").respond(
        json={"name": "Federal Freight"}
    )

    await _run_sync(app, db_session)

    response = await client.get("/dashboard")
    assert response.status_code == 200
    assert "99.00" in response.text
    assert len(token_route.calls) == calls_before


@respx.mock
async def test_invalid_grant_renders_reauth_not_failure(client, app, db_session):
    await _login(client)
    await _seed_expired_character(db_session)

    respx.post(SSO_TOKEN_URL).respond(status_code=400, json={"error": "invalid_grant"})
    mock_roster_metadata()  # corporation/alliance are public and still render

    # The rejected refresh lands in the char-wallet sync record (the
    # tick's discovery path — renders no longer probe the grant).
    await _run_sync(app, db_session)

    # The re-auth notice and button live on the roster grid; the Dashboard
    # instead shows an "unavailable" footnote. Both must render, not fail.
    characters = await client.get("/characters")
    assert characters.status_code == 200
    assert "Needs re-authorization" in characters.text
    assert 'class="roster-row has-issue"' in characters.text  # error-severity issue
    assert 'aria-label="Re-Auth"' in characters.text
    assert "Federal Freight" in characters.text  # public data outlives the grant
    dashboard = await client.get("/dashboard")
    assert dashboard.status_code == 200
    assert "unavailable" in dashboard.text
    # Row is kept so the user can re-authorize the same character.
    assert await db_session.get(Character, 1234) is not None


@respx.mock
async def test_reauth_keeps_previous_wallet_and_public_facts(client, app, db_session):
    """The char-wallet kind's failure-leaves-previous: a dead grant keeps
    the last synced balance and names standing (the render reads them)
    while the kind's public-sheet resolution still runs — corporation
    and alliance are public data and outlive the grant. The status
    record is the roster's needs-reauthorization signal."""
    await _login(client)
    respx.get(WALLET_URL).respond(json=10.0)
    respx.get("https://esi.test/latest/characters/1234/").respond(
        json={"corporation_id": 98000001, "alliance_id": 99000001}
    )
    respx.get("https://esi.test/latest/corporations/98000001/").respond(
        json={"name": "Federal Freight"}
    )
    respx.get("https://esi.test/latest/alliances/99000001/").respond(
        json={"name": "Eve University"}
    )
    await _run_sync(app, db_session)

    db_session.expire_all()
    character = await db_session.get(Character, 1234)
    assert character.wallet_balance == 10.0
    assert character.alliance_name == "Eve University"
    assert character.corporation_id == 98000001

    # The grant dies: a fresh wallet sync records reauth, keeps the
    # synced balance, and still accepts a changed public fact.
    await _seed_expired_character(db_session)
    respx.post(SSO_TOKEN_URL).respond(status_code=400, json={"error": "invalid_grant"})
    respx.get("https://esi.test/latest/characters/1234/").respond(
        json={"corporation_id": 98000002, "alliance_id": None}
    )
    respx.get("https://esi.test/latest/corporations/98000002/").respond(
        json={"name": "Oblivion Watch"}
    )
    await _run_sync(app, db_session)

    db_session.expire_all()
    character = await db_session.get(Character, 1234)
    assert character.wallet_balance == 10.0  # previous stands
    assert character.corporation_id == 98000002  # public moved on
    assert character.alliance_name is None  # left the alliance

    # The roster reads the reauth record, not a live probe.
    characters = await client.get("/characters")
    assert "Needs re-authorization" in characters.text
