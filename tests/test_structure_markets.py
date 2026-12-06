"""Structure-markets sync tests (M15's one character-scoped source):
the per-structure owner rows, scope-holder rotation with 403 passover,
the parked-retry cadence, the prune semantics against region orders,
and the observability surfaces. ESI is respx-mocked with the regional
order payload shape (the structures route returns the same fields)."""

from datetime import timedelta

import respx
from sqlalchemy import func, select

from app.db import utc_now
from app.esi.world import (
    KIND_STRUCTURE_MARKETS,
    OWNER_STRUCTURE,
    sync_structure_markets,
    world_sync_tick,
)
from app.markets import MARKETS_SCOPE
from app.models import Character, DataSync, MarketOrder, SyncHub
from tests.conftest import TEST_SETTINGS
from tests.test_world_sync import _make_esi

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
SYSTEMS_URL = "https://esi.test/latest/industry/systems/"
PRICES_URL = "https://esi.test/latest/markets/prices/"
CONTRACTS_URL = "https://esi.test/latest/contracts/public/10000002/"

STRUCTURE = 1_000_000_000_001
STRUCTURE_URL = f"https://esi.test/latest/markets/structures/{STRUCTURE}/"

# The structures route returns the regional order shape minus region
# and system_id (live-verified from the ETag-cached Keepstar pages,
# 2026-12-01).
STRUCTURE_ORDERS = [
    {
        "order_id": 101,
        "type_id": 34,
        "location_id": STRUCTURE,
        "is_buy_order": False,
        "price": 3.5,
        "volume_remain": 500,
        "volume_total": 500,
        "min_volume": 1,
        "range": "station",
        "issued": "2026-11-25T18:23:36Z",
        "duration": 30,
    },
    {
        "order_id": 102,
        "type_id": 35,
        "location_id": STRUCTURE,
        "is_buy_order": True,
        "price": 3.0,
        "volume_remain": 1000,
        "volume_total": 2000,
        "min_volume": 1,
        "range": "region",
        "issued": "2026-11-26T18:23:36Z",
        "duration": 30,
    },
]


def _holder(character_id: int, *, name: str, main: bool = False) -> Character:
    return Character(
        character_id=character_id,
        name=name,
        owner_hash=f"owner-{character_id}",
        scopes=f"publicData {MARKETS_SCOPE}",
        access_token=f"tok-{character_id}",
        access_token_expires_at=utc_now() + timedelta(minutes=30),
        refresh_token="R",
        is_main=main,
    )


async def _structure_hub(db) -> SyncHub:
    hub = SyncHub(
        kind="structure",
        name="Amamake - Test Keepstar",
        region_id=None,
        location_id=STRUCTURE,
        enabled=True,
        is_seed=False,
    )
    db.add(hub)
    await db.commit()
    return hub


def _structure_route(**kwargs):
    return respx.get(STRUCTURE_URL, params={"page": 1}).respond(
        json=kwargs.pop("json", STRUCTURE_ORDERS),
        headers={"X-Pages": "1"},
        **kwargs,
    )


async def _sync_row(db) -> DataSync | None:
    return await db.get(DataSync, (KIND_STRUCTURE_MARKETS, OWNER_STRUCTURE, STRUCTURE))


@respx.mock
async def test_cold_pull_lands_structure_orders(app, db_session):
    await _structure_hub(db_session)
    db_session.add(_holder(1234, name="Test Pilot", main=True))
    await db_session.commit()
    route = _structure_route()

    outcomes = await sync_structure_markets(db_session, _make_esi(app, db_session))

    assert len(outcomes) == 1
    assert outcomes[0].status == "synced" and outcomes[0].item_count == 2
    assert outcomes[0].name == "Amamake - Test Keepstar"
    assert route.called
    rows = {
        row.order_id: row
        for row in (await db_session.execute(select(MarketOrder))).scalars()
    }
    assert set(rows) == {101, 102}
    # Structure rows: region and system NULL (the structures route
    # carries neither), keyed on the structure's location.
    assert rows[101].region_id is None
    assert rows[101].system_id is None
    assert rows[101].location_id == STRUCTURE
    assert rows[101].range == "station"
    assert rows[101].duration == 30
    sync = await _sync_row(db_session)
    assert sync is not None and sync.status == "ok"


@respx.mock
async def test_region_orders_at_the_same_location_survive(app, db_session):
    """The structure replace deletes region-NULL rows only — a regional
    order sitting at the same location id (defensive: station ids and
    structure ids never collide) is the region family's row."""
    await _structure_hub(db_session)
    db_session.add(_holder(1234, name="Test Pilot", main=True))
    db_session.add(
        MarketOrder(
            order_id=999,
            region_id=10000002,
            type_id=34,
            system_id=30000142,
            location_id=STRUCTURE,
            is_buy_order=False,
            price=4.0,
            volume_remain=1,
            volume_total=1,
            min_volume=1,
            range="region",
            issued=utc_now(),
            duration=90,
        )
    )
    await db_session.commit()
    _structure_route()

    await sync_structure_markets(db_session, _make_esi(app, db_session))

    count = (
        await db_session.execute(
            select(func.count()).select_from(MarketOrder)
        )
    ).scalar_one()
    assert count == 3  # two structure rows plus the regional row


@respx.mock
async def test_structure_walk_tolerates_shrinking_book(app, db_session):
    """The authenticated twin of the orders family's live race
    (2026-12-06): the structure's book shrank between page 1's
    X-Pages read and the page-2 fetch, ESI 404s the out-of-range
    page, and the walk ends gracefully — the pages already fetched
    are the snapshot, the structure records ok."""
    await _structure_hub(db_session)
    db_session.add(_holder(1234, name="Test Pilot", main=True))
    await db_session.commit()
    respx.get(STRUCTURE_URL, params={"page": 1}).respond(
        json=STRUCTURE_ORDERS, headers={"X-Pages": "2"}
    )
    respx.get(STRUCTURE_URL, params={"page": 2}).respond(
        json={"error": "Requested page does not exist!"}, status_code=404
    )

    outcomes = await sync_structure_markets(db_session, _make_esi(app, db_session))

    assert outcomes[0].status == "synced" and outcomes[0].item_count == 2
    rows = {
        row.order_id: row
        for row in (await db_session.execute(select(MarketOrder))).scalars()
    }
    assert set(rows) == {101, 102}
    sync = await _sync_row(db_session)
    assert sync is not None and sync.status == "ok"


@respx.mock
async def test_structure_orders_skip_region_written_ids(app, db_session):
    """The cross-family overlap (ESI order ids are game-global): the
    region book already wrote one of the structure's orders — the
    structure pass skips it (conflict-tolerant insert, first writer
    wins) instead of crashing on the shared primary key. Fires live
    the moment a synced structure's region joins the enabled set (the
    Amamake Keepstar sits in Metropolis)."""
    await _structure_hub(db_session)
    db_session.add(_holder(1234, name="Test Pilot", main=True))
    db_session.add(
        MarketOrder(
            order_id=101,  # also in the structure book
            region_id=10000030,  # Metropolis — the structure's region
            type_id=34,
            system_id=30002537,
            location_id=STRUCTURE,
            is_buy_order=False,
            price=3.5,
            volume_remain=500,
            volume_total=500,
            min_volume=1,
            range="region",
            issued=utc_now(),
            duration=30,
        )
    )
    await db_session.commit()
    _structure_route()

    outcomes = await sync_structure_markets(db_session, _make_esi(app, db_session))

    assert outcomes[0].status == "synced" and outcomes[0].item_count == 2
    rows = {
        row.order_id: row
        for row in (await db_session.execute(select(MarketOrder))).scalars()
    }
    assert set(rows) == {101, 102}  # each once, never a constraint crash
    # First writer wins: the region family's row kept its form.
    assert rows[101].region_id == 10000030


@respx.mock
async def test_403_rotates_holders_then_parks(app, db_session):
    await _structure_hub(db_session)
    db_session.add(_holder(1234, name="Main", main=True))
    db_session.add(_holder(5678, name="Alt"))
    await db_session.commit()
    route = respx.get(STRUCTURE_URL, params={"page": 1}).mock(
        side_effect=[
            respx.MockResponse(json={"error": "forbidden"}, status_code=403),
            respx.MockResponse(json=STRUCTURE_ORDERS, headers={"X-Pages": "1"}),
        ]
    )

    outcomes = await sync_structure_markets(db_session, _make_esi(app, db_session))

    # The main's 403 passed to the alt, which fetched the book.
    assert outcomes[0].status == "synced" and route.call_count == 2


@respx.mock
async def test_all_refused_records_error_and_parks(app, db_session):
    await _structure_hub(db_session)
    db_session.add(_holder(1234, name="Main", main=True))
    await db_session.commit()
    route = _structure_route(json={"error": "forbidden"}, status_code=403)

    outcomes = await sync_structure_markets(db_session, _make_esi(app, db_session))
    assert outcomes[0].status == "error"
    assert "can access" in (outcomes[0].detail or "")
    sync = await _sync_row(db_session)
    assert sync is not None and sync.status == "error"
    assert route.call_count == 1

    # Parked: the next pass (not forced) retries slowly, not hourly.
    await sync_structure_markets(db_session, _make_esi(app, db_session))
    assert route.call_count == 1

    # Force (the admin Sync-now button) retries regardless.
    await sync_structure_markets(
        db_session, _make_esi(app, db_session), force=True
    )
    assert route.call_count == 2


@respx.mock
async def test_404_records_error(app, db_session):
    await _structure_hub(db_session)
    db_session.add(_holder(1234, name="Test Pilot", main=True))
    await db_session.commit()
    _structure_route(json={"error": "not found"}, status_code=404)

    outcomes = await sync_structure_markets(db_session, _make_esi(app, db_session))
    assert outcomes[0].status == "error"
    assert "404" in (outcomes[0].detail or "")


@respx.mock
async def test_payload_shape_bug_records_structures_error(app, db_session):
    """A row-conversion failure (live 2026-12-01: the structures route
    omits system_id, KeyError) records as this structure's error —
    never a dead tick."""
    await _structure_hub(db_session)
    db_session.add(_holder(1234, name="Test Pilot", main=True))
    await db_session.commit()
    _structure_route(json=[{"order_id": 101}])  # no location_id

    outcomes = await sync_structure_markets(db_session, _make_esi(app, db_session))

    assert outcomes[0].status == "error"
    assert "KeyError" in (outcomes[0].detail or "")
    sync = await _sync_row(db_session)
    assert sync is not None and sync.status == "error"


@respx.mock
async def test_no_scope_holders_records_no_scope(app, db_session):
    await _structure_hub(db_session)
    db_session.add(
        Character(
            character_id=1234,
            name="Scopeless",
            owner_hash="owner-1",
            scopes="publicData",
            access_token="tok",
            access_token_expires_at=utc_now() + timedelta(minutes=30),
            refresh_token="R",
        )
    )
    await db_session.commit()
    route = _structure_route()

    outcomes = await sync_structure_markets(db_session, _make_esi(app, db_session))

    # No HTTP without the scope (the scope-gate discipline).
    assert outcomes[0].status == "no-scope"
    assert MARKETS_SCOPE in (outcomes[0].detail or "")
    assert not route.called
    sync = await _sync_row(db_session)
    assert sync is not None and sync.status == "no-scope"


@respx.mock
async def test_disabled_structure_hub_prunes(app, db_session):
    hub = await _structure_hub(db_session)
    db_session.add(_holder(1234, name="Test Pilot", main=True))
    await db_session.commit()
    _structure_route()
    await sync_structure_markets(db_session, _make_esi(app, db_session))
    assert (
        await db_session.execute(select(func.count()).select_from(MarketOrder))
    ).scalar_one() == 2

    hub.enabled = False
    await db_session.commit()
    outcomes = await sync_structure_markets(db_session, _make_esi(app, db_session))
    assert outcomes == []
    assert (
        await db_session.execute(select(func.count()).select_from(MarketOrder))
    ).scalar_one() == 0  # the disabled hub's rows dropped entirely


@respx.mock
async def test_world_tick_runs_the_scoped_source(app, db_session, client):
    await _structure_hub(db_session)
    db_session.add(_holder(1234, name="Test Pilot", main=True))
    await db_session.commit()
    respx.get(SYSTEMS_URL).respond(json=[])
    respx.get(PRICES_URL).respond(json=[])
    respx.get(CONTRACTS_URL, params={"page": 1}).respond(
        json=[], headers={"X-Pages": "1"}
    )
    _structure_route()

    await world_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)

    count = (
        await db_session.execute(
            select(func.count()).select_from(MarketOrder)
        )
    ).scalar_one()
    assert count == 2  # the tick carried the scoped family too


@respx.mock
async def test_admin_observability_structure_section(app, client, db_session):
    from tests.test_markets import _login

    await _login(client)
    await _structure_hub(db_session)
    # A different id from the logged-in session character (1234).
    db_session.add(_holder(2468, name="Scope Holder", main=True))
    await db_session.commit()
    _structure_route()
    await sync_structure_markets(db_session, _make_esi(app, db_session))

    response = await client.get("/admin/sync")
    assert response.status_code == 200
    # The per-structure owner group and the hubs panel's market-data
    # column for the structure hub.
    assert "Structure markets" in response.text
    assert "Amamake - Test Keepstar" in response.text
    assert "/markets/structures/{id}/" in response.text
    assert "2 orders" in response.text
