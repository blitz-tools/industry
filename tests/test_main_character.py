"""Main character tests: the is_main flag and its roster action, and the
Corporation overview's role gating (no-main / no-scope / insufficient /
ok) plus the gated sub-pages.

Corp-overview states that need no ESI are asserted ESI-free (respx
raises on unmatched calls); the roles endpoint must never be called
without the scope — that's the error-budget rule the gate exists for.
"""

from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import respx
from sqlalchemy import select

from app.db import utc_now
from app.models import Character, UniverseCorporation
from tests.conftest import make_access_token, mock_roster_metadata, token_response

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
WALLET_URL = "https://esi.test/latest/characters/1234/wallet/"
ROLES_URL = "https://esi.test/latest/characters/1234/roles/"

ALPHA = 1234  # created via the SSO login flow
BRAVO = 5678

CORP_ID = 98000001
CORP_URL = f"https://esi.test/latest/corporations/{CORP_ID}/"
PUBLIC_CHAR_URL = "https://esi.test/latest/characters/1234/"

# A grant that covers the roles scope (the default test set predates it).
ROLES_GRANT = ["publicData", "esi-characters.read_corporation_roles.v1"]


async def _login(client, scopes=None):
    """Create character ALPHA through the real SSO flow; `scopes` overrides
    the grant's scope set (the roles scope predates the default set)."""
    access_token = make_access_token(scopes=scopes) if scopes is not None else None
    respx.post(SSO_TOKEN_URL).respond(
        json=token_response(access_token=access_token)
    )
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


async def _seed_bravo(db_session, *, is_main=False) -> Character:
    bravo = Character(
        character_id=BRAVO,
        name="Bravo Pilot",
        owner_hash="owner-bravo",
        scopes="publicData esi-assets.read_assets.v1",
        access_token="tok-bravo",
        access_token_expires_at=utc_now() + timedelta(minutes=30),
        refresh_token="R-bravo",
        is_main=is_main,
    )
    db_session.add(bravo)
    await db_session.commit()
    return bravo


async def _set_main(client, character_id: int):
    return await client.post(
        f"/characters/{character_id}/main", follow_redirects=False
    )


@respx.mock
async def test_set_main_and_switch(client, db_session):
    await _login(client)
    await _seed_bravo(db_session)

    response = await _set_main(client, BRAVO)
    assert response.status_code == 303
    assert response.headers["location"] == "/characters"
    # Column tuples, not ORM objects: bravo lives in this session's
    # identity map from seeding, and the app's session changed the flag.
    flags = dict(
        (
            await db_session.execute(
                select(Character.character_id, Character.is_main)
            )
        ).all()
    )
    assert flags == {ALPHA: False, BRAVO: True}

    # Switching mains demotes the previous one — exactly one main.
    await _set_main(client, ALPHA)
    flags = dict(
        (
            await db_session.execute(
                select(Character.character_id, Character.is_main)
            )
        ).all()
    )
    assert flags == {ALPHA: True, BRAVO: False}


@respx.mock
async def test_set_main_requires_auth(client, db_session):
    await _seed_bravo(db_session)

    response = await client.post("/characters/5678/main", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    bravo = await db_session.get(Character, BRAVO)
    assert bravo.is_main is False


@respx.mock
async def test_set_main_unknown_character(client):
    await _login(client)
    response = await _set_main(client, 999999)
    assert response.status_code == 303


# --- Available-for-assignment (M9's roster opt-out) --------------------------


async def _toggle_assignment(client, character_id: int):
    return await client.post(
        f"/characters/{character_id}/assignment", follow_redirects=False
    )


@respx.mock
async def test_toggle_assignment_round_trip(client, db_session):
    """The flag defaults on (today every rostered character is offered);
    the toggle is the opt-out and its inverse. Column tuples, not ORM
    objects — the app's session changes the flag (the set-main rule)."""
    await _login(client)

    async def _flag() -> bool:
        (flag,) = (
            await db_session.execute(
                select(Character.available_for_assignment).where(
                    Character.character_id == ALPHA
                )
            )
        ).one()
        return flag

    assert await _flag() is True

    response = await _toggle_assignment(client, ALPHA)
    assert response.status_code == 303
    assert response.headers["location"] == "/characters"
    assert await _flag() is False

    response = await _toggle_assignment(client, ALPHA)
    assert response.status_code == 303
    assert await _flag() is True


@respx.mock
async def test_toggle_assignment_requires_auth(client, db_session):
    await _seed_bravo(db_session)

    response = await client.post(
        "/characters/5678/assignment", follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    (flag,) = (
        await db_session.execute(
            select(Character.available_for_assignment).where(
                Character.character_id == BRAVO
            )
        )
    ).one()
    assert flag is True


@respx.mock
async def test_toggle_assignment_fetch_returns_json(client, db_session):
    """The in-place path (roster.js): X-Requested-With gets JSON with the
    new state, no redirect — the roster never re-renders on a toggle."""
    await _login(client)

    response = await client.post(
        "/characters/1234/assignment",
        headers={"X-Requested-With": "fetch"},
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert response.json() == {"character_id": 1234, "available": False}

    response = await client.post(
        "/characters/1234/assignment",
        headers={"X-Requested-With": "fetch"},
        follow_redirects=False,
    )
    assert response.json() == {"character_id": 1234, "available": True}


@respx.mock
async def test_toggle_assignment_fetch_unknown_character(client):
    await _login(client)
    response = await client.post(
        "/characters/999999/assignment",
        headers={"X-Requested-With": "fetch"},
        follow_redirects=False,
    )
    assert response.status_code == 404


@respx.mock
async def test_roster_shows_main_badge(client):
    await _login(client)
    await _set_main(client, ALPHA)
    respx.get(WALLET_URL).respond(json=4321.5)
    mock_roster_metadata()

    response = await client.get("/characters")
    assert response.status_code == 200
    assert "main-badge" in response.text
    assert 'aria-label="Set as main"' not in response.text


@respx.mock
async def test_roster_shows_set_as_main_button(client):
    await _login(client)
    respx.get(WALLET_URL).respond(json=4321.5)
    mock_roster_metadata()

    response = await client.get("/characters")
    assert response.status_code == 200
    assert 'aria-label="Set as main"' in response.text
    assert "main-badge" not in response.text


@respx.mock
async def test_roster_corp_filter_selects_and_remembers(client, db_session):
    """#202's filter behavior: `corp` params filter the groups (other
    corporations' panels and cards leave the page), multi-select keeps
    both, the session remembers the choice across a bare visit (the
    roster's POST actions redirect bare — the filter survives them),
    `?corp=` clears, and unknown ids self-heal to All."""
    await _login(client)
    # Three corporations: ALPHA's (the login flow's), a second seeded
    # corp, and an uncorped character sharing the unknown-name panel.
    alpha = await db_session.get(Character, ALPHA)
    alpha.corporation_id = 98000001
    db_session.add(
        UniverseCorporation(corporation_id=98000001, name="Federal Freight")
    )
    await _seed_with_corp(
        db_session, BRAVO, corporation_id=98777777, name="Bravo Pilot"
    )
    db_session.add(
        UniverseCorporation(corporation_id=98777777, name="Dark Tribe Test")
    )
    await _seed_with_corp(
        db_session, 91001, corporation_id=None, name="Charly NoCorp"
    )
    await db_session.commit()

    # Unfiltered: every panel, the All chip selected, one chip per
    # named corp with its member count.
    bare = await client.get("/characters")
    assert bare.status_code == 200
    assert "Charly NoCorp" in bare.text
    assert "Federal Freight · 1" in bare.text
    assert "Dark Tribe Test · 1" in bare.text
    assert 'class="chip-button selected" href="/characters?corp="' in bare.text

    # One corporation: the other panels and cards leave (the chip row
    # keeps every label — the selector stays switchable), exactly the
    # one chip selected, and its href releases to All (releasing the
    # only selection).
    filtered = await client.get("/characters", params={"corp": 98777777})
    assert filtered.status_code == 200
    assert "Bravo Pilot" in filtered.text
    assert "Charly NoCorp" not in filtered.text
    assert "Test Pilot" not in filtered.text  # ALPHA's card
    assert '<span class="corp-name">Federal Freight</span>' not in filtered.text
    assert filtered.text.count('class="chip-button selected"') == 1

    # Multi-select keeps both corporations; the unknown panel still
    # hides (no chip keys it).
    both = await client.get(
        "/characters", params=[("corp", 98000001), ("corp", 98777777)]
    )
    assert both.status_code == 200
    assert "Test Pilot" in both.text
    assert "Bravo Pilot" in both.text
    assert "Charly NoCorp" not in both.text

    # The session remembers: a bare visit keeps the filter (the POST
    # actions' own landing).
    remembered = await client.get("/characters")
    assert "Bravo Pilot" in remembered.text
    assert "Charly NoCorp" not in remembered.text

    # `?corp=` is the explicit clear.
    cleared = await client.get("/characters", params={"corp": ""})
    assert "Charly NoCorp" in cleared.text
    assert "Test Pilot" in cleared.text

    # Unknown ids self-heal to All (a stale link, a deleted corp).
    stale = await client.get("/characters", params={"corp": 999})
    assert "Charly NoCorp" in stale.text


async def _seed_with_corp(
    db_session, character_id, *, corporation_id, name
) -> Character:
    row = Character(
        character_id=character_id,
        name=name,
        owner_hash=f"owner-{character_id}",
        scopes="publicData",
        access_token=f"tok-{character_id}",
        access_token_expires_at=utc_now() + timedelta(minutes=30),
        refresh_token=f"R-{character_id}",
        corporation_id=corporation_id,
    )
    db_session.add(row)
    return row


@respx.mock
async def test_corp_overview_no_main(client):
    await _login(client)

    response = await client.get("/corp")
    assert response.status_code == 200
    assert "No main character selected" in response.text


@respx.mock
async def test_corp_overview_no_scope(client, db_session):
    """A main whose grant predates the roles scope gets an explanatory
    state — and neither the roles endpoint nor the corporation
    resolution is called: the render is DB-pure (#330's slice), so a
    pre-sync main renders the no-corporation degrade instead of
    blocking on live ESI; the sync resolves and persists."""
    await _login(client)
    await _set_main(client, ALPHA)
    char_route = respx.get(PUBLIC_CHAR_URL).respond(
        json={"corporation_id": CORP_ID}
    )
    corp_route = respx.get(CORP_URL).respond(json={"name": "Blitz Holdings"})
    roles_route = respx.get(ROLES_URL).respond(json={"roles": ["Director"]})

    response = await client.get("/corp")
    assert response.status_code == 200
    assert "missing the roles scope" in response.text
    assert "Re-Auth" in response.text
    assert roles_route.call_count == 0
    # The DB-pure render: no live corporation resolution at all.
    assert char_route.call_count == 0
    assert corp_route.call_count == 0
    # Nothing persisted at render — the sync owns the resolution.
    alpha = await db_session.get(Character, ALPHA)
    assert alpha.corporation_id is None


@respx.mock
async def test_corp_overview_director_ok(client, db_session):
    await _login(client, scopes=ROLES_GRANT)
    await _set_main(client, ALPHA)
    # Stored corporation membership plus the synced name cache: the
    # render is DB-pure (#330's slice) — the universe_corporations row
    # the sync upserts is the name the page serves.
    alpha = await db_session.get(Character, ALPHA)
    alpha.corporation_id = CORP_ID
    db_session.add(UniverseCorporation(corporation_id=CORP_ID, name="Blitz Holdings"))
    await db_session.commit()
    corp_route = respx.get(CORP_URL).respond(json={"name": "Blitz Holdings"})
    respx.get(ROLES_URL).respond(json={"roles": ["Director", "Personnel_Manager"]})

    response = await client.get("/corp")
    assert response.status_code == 200
    assert "Blitz Holdings" in response.text
    assert "Director" in response.text
    assert "role confirmed" in response.text
    assert corp_route.call_count == 0


@respx.mock
async def test_corp_overview_ceo_ok(client, db_session):
    await _login(client, scopes=ROLES_GRANT)
    await _set_main(client, ALPHA)
    alpha = await db_session.get(Character, ALPHA)
    alpha.corporation_id = CORP_ID
    db_session.add(UniverseCorporation(corporation_id=CORP_ID, name="Blitz Holdings"))
    await db_session.commit()
    respx.get(CORP_URL).respond(json={"name": "Blitz Holdings"})
    respx.get(ROLES_URL).respond(json={"roles": ["CEO"]})

    response = await client.get("/corp")
    assert response.status_code == 200
    assert "role confirmed" in response.text


@respx.mock
async def test_corp_overview_insufficient_roles(client, db_session):
    await _login(client, scopes=ROLES_GRANT)
    await _set_main(client, ALPHA)
    alpha = await db_session.get(Character, ALPHA)
    alpha.corporation_id = CORP_ID
    await db_session.commit()
    respx.get(CORP_URL).respond(json={"name": "Blitz Holdings"})
    respx.get(ROLES_URL).respond(json={"roles": ["Personnel_Manager"]})

    response = await client.get("/corp")
    assert response.status_code == 200
    assert "no Director or CEO role" in response.text


@respx.mock
async def test_corp_subpages_gated(client, db_session):
    """Sub-pages redirect to the overview until the role gate passes,
    then render their real content."""
    await _login(client, scopes=ROLES_GRANT)
    await _set_main(client, ALPHA)

    # No roles: redirected to the overview even with the right scope.
    roles_route = respx.get(ROLES_URL).respond(json={"roles": []})
    response = await client.get("/corp/assets", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/corp"

    # Re-respond on the same route (a second respx.get would never match:
    # routes are checked in registration order).
    roles_route.respond(json={"roles": ["Director"]})
    # /corp/assets is the real corporation browser now; its corporation
    # comes from stored membership (no ESI beyond the roles gate).
    alpha = await db_session.get(Character, ALPHA)
    alpha.corporation_id = CORP_ID
    await db_session.commit()
    response = await client.get("/corp/assets")
    assert response.status_code == 200
    assert "Corporation Assets" in response.text

    # The remaining sub-pages: jobs and wallets are real now.
    response = await client.get("/corp/jobs")
    assert response.status_code == 200
    assert "Corporation Jobs" in response.text

    response = await client.get("/corp/wallets")
    assert response.status_code == 200
    assert "Corporation Wallets" in response.text

    # Unknown corp page stays a 404 either way.
    response = await client.get("/corp/nonsense")
    assert response.status_code == 404
