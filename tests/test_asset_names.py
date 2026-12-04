"""Asset custom-name sync tests (M9 9a slice 3): the best-effort
names POST riding each asset snapshot replace — candidate filtering
(the container families only; ships and stacked items are never asked),
the wholesale-404 per-item fallback with its retry cap and never-named
memo, prune-vs-keep semantics against the fresh snapshot, and the
authenticated ESIClient.post underneath (token, path formatting,
telemetry — the never-ride-limits requirement covers POSTs too)."""

import json
from datetime import timedelta

import httpx
import pytest
import respx
from sqlalchemy import select

from app.db import utc_now
from app.esi.assets import sync_all_characters, sync_corporation
from app.esi.client import ESIClient, ESIStatusError
from app.esi.universe import UniverseResolver
from app.models import AssetName, Character, RateLimitObservation
from tests.conftest import TEST_SETTINGS

CHARACTER_ID = 1234
CORP_ID = 98000001
STATION_ID = 60003743

ASSETS_URL = f"https://esi.test/latest/characters/{CHARACTER_ID}/assets/"
NAMES_URL = f"https://esi.test/latest/characters/{CHARACTER_ID}/assets/names/"
CORP_ASSETS_URL = f"https://esi.test/latest/corporations/{CORP_ID}/assets/"
CORP_NAMES_URL = f"https://esi.test/latest/corporations/{CORP_ID}/assets/names/"
ROLES_URL = f"https://esi.test/latest/characters/{CHARACTER_ID}/roles/"

STATION_URL = "https://esi.test/latest/universe/stations/60003743/"
SYSTEM_URL = "https://esi.test/latest/universe/systems/30000142/"
CONSTELLATION_URL = "https://esi.test/latest/universe/constellations/20000020/"
REGION_URL = "https://esi.test/latest/universe/regions/10000016/"
TYPE_CONTAINER_URL = "https://esi.test/latest/universe/types/17366/"
TYPE_FREIGHT_URL = "https://esi.test/latest/universe/types/33005/"
TYPE_SHIP_URL = "https://esi.test/latest/universe/types/1231/"
GROUP_448_URL = "https://esi.test/latest/universe/groups/448/"
GROUP_649_URL = "https://esi.test/latest/universe/groups/649/"
GROUP_26_URL = "https://esi.test/latest/universe/groups/26/"
CATEGORY_22_URL = "https://esi.test/latest/universe/categories/22/"
CATEGORY_6_URL = "https://esi.test/latest/universe/categories/6/"

# Singleton item ids used across the candidate tests.
NAMED_CONTAINER = 101  # Station Container, custom-named
UNNAMED_CONTAINER = 102  # Station Container, never named (the 404 case)
STACKED_CONTAINER = 103  # Station Container, stacked: names need singleton
SINGLETON_SHIP = 104  # Iteron Mark V: renamable in-game, out of scope here
NAMED_FREIGHT = 105  # Huge Freight Container, custom-named "None" verbatim

WITH_ASSETS = "publicData esi-assets.read_assets.v1"
FULL_GRANT = (
    "publicData esi-characters.read_corporation_roles.v1 "
    "esi-assets.read_corporation_assets.v1"
)


@pytest.fixture(autouse=True)
def _clear_never_named():
    """The never-named memo is process state; tests start clean so each
    one controls exactly which ids have been learned."""
    from app.esi import assets as assets_module

    assets_module._never_named_ids.clear()
    yield
    assets_module._never_named_ids.clear()


def _make_esi(app, db_session) -> ESIClient:
    return ESIClient(
        app.state.http,
        TEST_SETTINGS,
        db_session,
        clock=app.state.esi_clock,
        limiter=app.state.esi_limiter,
        jitter=lambda: 0.0,
    )


def _make_resolver(db_session, esi) -> UniverseResolver:
    return UniverseResolver(db_session, esi, settings=TEST_SETTINGS)


async def _seed_character(
    db_session,
    *,
    character_id: int = CHARACTER_ID,
    scopes: str = WITH_ASSETS,
    is_main: bool = False,
    corporation_id: int | None = None,
) -> Character:
    character = Character(
        character_id=character_id,
        name="Test Pilot",
        owner_hash=f"owner-{character_id}",
        scopes=scopes,
        access_token=f"tok-{character_id}",
        access_token_expires_at=utc_now() + timedelta(minutes=30),
        refresh_token=f"R-{character_id}",
        is_main=is_main,
        corporation_id=corporation_id,
    )
    db_session.add(character)
    await db_session.commit()
    return character


def _item(item_id: int, type_id: int, *, singleton: bool = True) -> dict:
    return {
        "item_id": item_id,
        "type_id": type_id,
        "quantity": 1,
        "location_id": STATION_ID,
        "location_flag": "Hangar",
        "location_type": "station",
        "is_singleton": singleton,
    }


def _mock_universe() -> None:
    respx.get(STATION_URL).respond(
        json={
            "name": "Jita IV - Moon 4 - Caldari Navy Assembly Plant",
            "system_id": 30000142,
        }
    )
    respx.get(SYSTEM_URL).respond(json={"name": "Jita", "constellation_id": 20000020})
    respx.get(CONSTELLATION_URL).respond(json={"region_id": 10000016})
    respx.get(REGION_URL).respond(json={"name": "The Forge"})
    # The container families: Station Container sits in the Audit Log
    # Secure Container group (the SDE's 2026 release folded the station
    # container types in); the freight family is its own group.
    respx.get(TYPE_CONTAINER_URL).respond(
        json={"name": "Station Container", "volume": 1000.0, "group_id": 448}
    )
    respx.get(TYPE_FREIGHT_URL).respond(
        json={"name": "Huge Freight Container", "volume": 250000.0, "group_id": 649}
    )
    respx.get(TYPE_SHIP_URL).respond(
        json={"name": "Iteron Mark V", "volume": 24500.0, "group_id": 26}
    )
    respx.get(GROUP_448_URL).respond(
        json={"name": "Audit Log Secure Container", "category_id": 22}
    )
    respx.get(GROUP_649_URL).respond(
        json={"name": "Freight Container", "category_id": 22}
    )
    respx.get(GROUP_26_URL).respond(json={"name": "Industrial", "category_id": 6})
    respx.get(CATEGORY_22_URL).respond(json={"name": "Celestial"})
    respx.get(CATEGORY_6_URL).respond(json={"name": "Ship"})


def _mock_assets(pages: list[list[dict]], **extra_headers):
    return respx.get(ASSETS_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                json=page,
                headers={"X-Pages": str(len(pages)), **extra_headers},
            )
            for page in pages
        ]
    )


def _bodies(route) -> list[list[int]]:
    """The item-id request bodies a names route saw, decoded."""
    return [json.loads(call.request.content) for call in route.calls]


async def _names(db_session, owner_type: str, owner_id: int) -> dict[int, str]:
    return {
        row.item_id: row.name
        for row in (
            await db_session.execute(
                select(AssetName).where(
                    AssetName.owner_type == owner_type,
                    AssetName.owner_id == owner_id,
                )
            )
        ).scalars()
    }


# --- The authenticated client POST -----------------------------------------------------


@respx.mock
async def test_post_is_authenticated_and_records_telemetry(app, db_session):
    """post() is post_public's authenticated twin: the token rides along,
    {character_id} formats, and the limiter + rate-limit telemetry apply
    (the never-ride-limits standing requirement covers every request
    shape). Non-2xx raises ESIStatusError; callers degrade."""
    character = await _seed_character(db_session)
    route = respx.post(NAMES_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                json=[{"item_id": NAMED_CONTAINER, "name": "Reaction Inputs"}],
                headers={
                    "X-Ratelimit-Group": "assets",
                    "X-Ratelimit-Limit": "150/15m",
                    "X-Ratelimit-Remaining": "148",
                    "X-Ratelimit-Used": "2",
                },
            ),
            httpx.Response(500, json={"error": "boom"}),
        ]
    )
    client_ = _make_esi(app, db_session)

    body = await client_.post(
        character, "/characters/{character_id}/assets/names/", json_body=[NAMED_CONTAINER]
    )

    assert body[0]["name"] == "Reaction Inputs"
    request = route.calls.last.request
    assert request.url.path.endswith(f"/characters/{CHARACTER_ID}/assets/names/")
    assert request.headers["Authorization"] == f"Bearer tok-{CHARACTER_ID}"
    observation = (
        await db_session.execute(
            select(RateLimitObservation).where(
                RateLimitObservation.path == f"/characters/{CHARACTER_ID}/assets/names/"
            )
        )
    ).scalar_one()
    assert observation.group == "assets"
    assert observation.owner_id == CHARACTER_ID
    with pytest.raises(ESIStatusError):
        await client_.post(
            character,
            "/characters/{character_id}/assets/names/",
            json_body=[NAMED_CONTAINER],
        )


# --- The names pass riding the character snapshot -------------------------------------


@respx.mock
async def test_names_sync_filters_candidates_and_persists(app, db_session):
    """Only singleton container-family items are asked about; ships and
    stacked containers never hit the endpoint. Names are free text and
    persist verbatim (one live container is literally named "None")."""
    character = await _seed_character(db_session)
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    _mock_assets(
        [
            [
                _item(NAMED_CONTAINER, 17366),
                _item(UNNAMED_CONTAINER, 17366),
                _item(STACKED_CONTAINER, 17366, singleton=False),
                _item(SINGLETON_SHIP, 1231),
                _item(NAMED_FREIGHT, 33005),
            ]
        ]
    )
    _mock_universe()
    route = respx.post(NAMES_URL).respond(
        json=[
            {"item_id": NAMED_CONTAINER, "name": "Reaction Inputs"},
            {"item_id": NAMED_FREIGHT, "name": "None"},
        ]
    )

    outcomes = await sync_all_characters(db_session, esi, [character], resolver=resolver)

    assert outcomes[0].status == "synced"
    # The batch asked about exactly the singleton containers, sorted.
    assert _bodies(route) == [[NAMED_CONTAINER, UNNAMED_CONTAINER, NAMED_FREIGHT]]
    assert await _names(db_session, "character", CHARACTER_ID) == {
        NAMED_CONTAINER: "Reaction Inputs",
        NAMED_FREIGHT: "None",
    }


@respx.mock
async def test_unresolved_type_is_not_asked(app, db_session):
    """A candidate whose type never resolved (universe fetch failed) has
    no group to match, so it is skipped — the next pass catches it once
    the resolver lands the type."""
    character = await _seed_character(db_session)
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    _mock_assets([[_item(NAMED_CONTAINER, 17366), _item(999901, 999999)]])
    _mock_universe()
    respx.get("https://esi.test/latest/universe/types/999999/").respond(
        status_code=404, json={"error": "keep out"}
    )
    route = respx.post(NAMES_URL).respond(
        json=[{"item_id": NAMED_CONTAINER, "name": "Reaction Inputs"}]
    )

    await sync_all_characters(db_session, esi, [character], resolver=resolver)

    assert _bodies(route) == [[NAMED_CONTAINER]]


@respx.mock
async def test_wholesale_404_falls_back_per_item_and_memoizes(app, db_session):
    """A batch containing any never-named id fails wholesale with 404
    ("Invalid IDs in the request" — the PR #52 investigation); the pass
    falls back per item, persists what resolves, and memoizes the
    never-named id so the next pass's batch excludes it."""
    from app.esi import assets as assets_module

    character = await _seed_character(db_session)
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    # Unlimited pages: this test syncs twice (the memo's second pass).
    respx.get(ASSETS_URL).respond(
        json=[
            _item(NAMED_CONTAINER, 17366),
            _item(UNNAMED_CONTAINER, 17366),
            _item(NAMED_FREIGHT, 33005),
        ],
        headers={"X-Pages": "1"},
    )
    _mock_universe()
    route = respx.post(NAMES_URL).mock(
        side_effect=[
            # The full batch: UNNAMED_CONTAINER poisons it wholesale.
            httpx.Response(404, json={"error": "Invalid IDs in the request"}),
            # Per-item fallback: two names, one 404.
            httpx.Response(
                200, json=[{"item_id": NAMED_CONTAINER, "name": "Reaction Inputs"}]
            ),
            httpx.Response(404, json={"error": "Invalid IDs in the request"}),
            httpx.Response(200, json=[{"item_id": NAMED_FREIGHT, "name": "None"}]),
            # Second sync's batch: the memoized id is gone, so it lands.
            httpx.Response(
                200,
                json=[
                    {"item_id": NAMED_CONTAINER, "name": "Reaction Inputs"},
                    {"item_id": NAMED_FREIGHT, "name": "None"},
                ],
            ),
        ]
    )

    await sync_all_characters(db_session, esi, [character], resolver=resolver)

    assert await _names(db_session, "character", CHARACTER_ID) == {
        NAMED_CONTAINER: "Reaction Inputs",
        NAMED_FREIGHT: "None",
    }
    assert assets_module._never_named_ids == {UNNAMED_CONTAINER}

    await sync_all_characters(db_session, esi, [character], resolver=resolver)

    bodies = _bodies(route)
    assert bodies[4] == [NAMED_CONTAINER, NAMED_FREIGHT]  # memoized id excluded
    assert len(route.calls) == 5  # no third round of fallback requests


@respx.mock
async def test_fallback_cap_stops_the_pass(app, db_session, monkeypatch):
    """The per-item fallback is capped (the error-budget discipline: each
    404 counts against ESI's error limit). Hitting the cap leaves the
    pass incomplete but never broken — resolved names persist, the rest
    retry next pass."""
    from app.esi import assets as assets_module

    monkeypatch.setattr(assets_module, "MAX_NAME_ITEM_REQUESTS", 1)
    character = await _seed_character(db_session)
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    _mock_assets(
        [
            [
                _item(NAMED_CONTAINER, 17366),
                _item(UNNAMED_CONTAINER, 17366),
                _item(NAMED_FREIGHT, 33005),
            ]
        ]
    )
    _mock_universe()
    route = respx.post(NAMES_URL).mock(
        side_effect=[
            httpx.Response(404, json={"error": "Invalid IDs in the request"}),
            # The one permitted fallback request.
            httpx.Response(
                200, json=[{"item_id": NAMED_CONTAINER, "name": "Reaction Inputs"}]
            ),
        ]
    )

    outcomes = await sync_all_characters(db_session, esi, [character], resolver=resolver)

    assert outcomes[0].status == "synced"  # the cap never breaks the sync
    assert len(route.calls) == 2  # batch + one fallback, then the cap
    assert await _names(db_session, "character", CHARACTER_ID) == {
        NAMED_CONTAINER: "Reaction Inputs"
    }


@respx.mock
async def test_failed_fetch_keeps_names_prunes_gone_items(app, db_session):
    """The names pass persists independently of the snapshot: a failed
    fetch keeps every name for items still held, while names for items
    the fresh snapshot no longer contains are pruned (they can never
    join anything)."""
    character = await _seed_character(db_session)
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    _mock_assets([[_item(NAMED_CONTAINER, 17366)]])
    _mock_universe()
    db_session.add(
        AssetName(
            owner_type="character",
            owner_id=CHARACTER_ID,
            item_id=NAMED_CONTAINER,
            name="Old Name",
        )
    )
    db_session.add(
        AssetName(
            owner_type="character",
            owner_id=CHARACTER_ID,
            item_id=999999,
            name="Trashed Container",
        )
    )
    await db_session.commit()
    respx.post(NAMES_URL).respond(status_code=500, json={"error": "boom"})

    await sync_all_characters(db_session, esi, [character], resolver=resolver)

    assert await _names(db_session, "character", CHARACTER_ID) == {
        NAMED_CONTAINER: "Old Name"
    }


@respx.mock
async def test_no_candidates_makes_no_calls(app, db_session):
    """A character holding nothing nameable never touches the names
    endpoint — and the pass still prunes names orphaned by the snapshot."""
    character = await _seed_character(db_session)
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    _mock_assets([[_item(SINGLETON_SHIP, 1231)]])
    _mock_universe()
    db_session.add(
        AssetName(
            owner_type="character",
            owner_id=CHARACTER_ID,
            item_id=NAMED_CONTAINER,
            name="Reaction Inputs",
        )
    )
    await db_session.commit()
    route = respx.post(NAMES_URL)

    await sync_all_characters(db_session, esi, [character], resolver=resolver)

    assert route.call_count == 0
    assert await _names(db_session, "character", CHARACTER_ID) == {}


# --- The corporation variant -----------------------------------------------------------


@respx.mock
async def test_corp_names_sync_uses_main_token(app, db_session):
    """The corporation names pass keys its rows to the corporation and
    stands the main's token in for the call, like every corp kind."""
    main = await _seed_character(
        db_session, scopes=FULL_GRANT, is_main=True, corporation_id=CORP_ID
    )
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    respx.get(ROLES_URL).respond(json={"roles": ["Director"]})
    respx.get(CORP_ASSETS_URL).respond(json=[_item(201, 17366)], headers={"X-Pages": "1"})
    _mock_universe()
    route = respx.post(CORP_NAMES_URL).respond(
        json=[{"item_id": 201, "name": "Corp Hangar Alpha"}]
    )

    outcomes = await sync_corporation(db_session, esi, resolver=resolver)

    assert outcomes[0].status == "synced"
    request = route.calls.last.request
    assert request.headers["Authorization"] == f"Bearer tok-{main.character_id}"
    assert await _names(db_session, "corporation", CORP_ID) == {201: "Corp Hangar Alpha"}
