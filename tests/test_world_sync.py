"""Public world-state sync tests (the M15 framework slice): cold pulls,
ETag revalidation, error preservation, the never-raising tick, and the
admin status surface. ESI is respx-mocked; the ETag mechanics reuse the
hardening suite's Past/Future-Expires pattern."""

from datetime import datetime
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from sqlalchemy import func, select

from app.esi.client import ESIClient
from app.esi.world import (
    KIND_COST_INDICES,
    KIND_FW_SYSTEMS,
    KIND_MARKET_PRICES,
    KIND_ORDERS,
    PUBLIC_OWNER_ID,
    PUBLIC_OWNER_TYPE,
    sync_cost_indices,
    sync_fw_systems,
    sync_market_orders,
    sync_market_prices,
    world_sync_tick,
)
from app.models import CostIndex, DataSync, FwSystem, MarketOrder, MarketPrice
from tests.conftest import TEST_SETTINGS, token_response

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
SYSTEMS_URL = "https://esi.test/latest/industry/systems/"
PRICES_URL = "https://esi.test/latest/markets/prices/"
FW_URL = "https://esi.test/latest/fw/systems/"
ORDERS_URL = "https://esi.test/latest/markets/10000002/orders/"
FORGE = 10000002  # the one enabled seed hub

PAST_EXPIRES = "Thu, 01 Jan 2026 00:00:00 GMT"
FUTURE_EXPIRES = "Wed, 01 Jan 2031 00:00:00 GMT"

SYSTEMS_BODY = [
    {
        "solar_system_id": 30002510,
        "cost_indices": [
            # ESI's own activity strings, stored verbatim (the enum pin).
            {"activity": "manufacturing", "cost_index": 0.0046},
            {"activity": "reaction", "cost_index": 0.0017},
        ],
    },
    {
        "solar_system_id": 30002670,
        "cost_indices": [
            {"activity": "manufacturing", "cost_index": 0.0014},
        ],
    },
]

PRICES_BODY = [
    {"type_id": 34, "adjusted_price": 2.7, "average_price": 2.6},
    # average_price absent — the column is nullable, consumers degrade.
    {"type_id": 9836, "adjusted_price": 1213.0},
]

# The pinned live shape (2026-12-10): `solar_system_id` the key, the
# contested enum as ESI spells it, owner/occupier the warring ids.
FW_BODY = [
    {
        "contested": "uncontested",
        "occupier_faction_id": 500002,
        "owner_faction_id": 500002,
        "solar_system_id": 30002537,
        "victory_points": 0,
        "victory_points_threshold": 75000,
    },
    {
        "contested": "contested",
        "occupier_faction_id": 500001,
        "owner_faction_id": 500002,
        "solar_system_id": 30002097,
        "victory_points": 33817,
        "victory_points_threshold": 75000,
    },
]


def _make_esi(app, db_session) -> ESIClient:
    return ESIClient(
        app.state.http,
        TEST_SETTINGS,
        db_session,
        clock=app.state.esi_clock,
        limiter=app.state.esi_limiter,
        jitter=lambda: 0.0,
    )


async def _sync_row(db_session, kind: str) -> DataSync | None:
    return await db_session.get(DataSync, (kind, PUBLIC_OWNER_TYPE, PUBLIC_OWNER_ID))


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


@respx.mock
async def test_cold_pull_populates_tables_and_records_ok(app, db_session):
    respx.get(SYSTEMS_URL).respond(json=SYSTEMS_BODY)
    respx.get(PRICES_URL).respond(json=PRICES_BODY)

    indices = await sync_cost_indices(db_session, _make_esi(app, db_session))
    prices = await sync_market_prices(db_session, _make_esi(app, db_session))

    assert indices.status == "synced" and indices.item_count == 3
    assert prices.status == "synced" and prices.item_count == 2

    rows = (
        await db_session.execute(
            select(
                CostIndex.system_id, CostIndex.activity, CostIndex.cost_index
            ).order_by(CostIndex.system_id, CostIndex.activity)
        )
    ).all()
    # Verbatim activity strings from ESI's enum, values untouched.
    assert rows == [
        (30002510, "manufacturing", pytest.approx(0.0046)),
        (30002510, "reaction", pytest.approx(0.0017)),
        (30002670, "manufacturing", pytest.approx(0.0014)),
    ]
    price = await db_session.get(MarketPrice, 9836)
    assert price is not None
    assert price.adjusted_price == pytest.approx(1213.0)
    assert price.average_price is None  # absent in the payload, not zero

    for kind in (KIND_COST_INDICES, KIND_MARKET_PRICES):
        sync = await _sync_row(db_session, kind)
        assert sync is not None and sync.status == "ok"


@respx.mock
async def test_fw_systems_snapshot_replaces_membership(app, db_session):
    """The FW family (the 2026-12-10 job-cost pin): cold pull lands the
    war list verbatim, and the snapshot REPLACE means a system leaving
    the war DISAPPEARS — absence is the fact, so the −30% job-cost
    bonus drops on the next sync with no curation step."""
    respx.get(FW_URL).mock(
        side_effect=[httpx.Response(200, json=FW_BODY), httpx.Response(200, json=[])]
    )

    first = await sync_fw_systems(db_session, _make_esi(app, db_session))
    assert first.status == "synced" and first.item_count == 2
    amamake = await db_session.get(FwSystem, 30002537)
    assert amamake is not None
    assert amamake.owner_faction_id == 500002
    assert amamake.contested == "uncontested"  # ESI's enum, verbatim
    sync = await _sync_row(db_session, KIND_FW_SYSTEMS)
    assert sync is not None and sync.status == "ok"

    # The war ends: an empty list replaces the snapshot entirely.
    second = await sync_fw_systems(db_session, _make_esi(app, db_session))
    assert second.status == "synced" and second.item_count == 0
    rows = (
        await db_session.execute(select(func.count()).select_from(FwSystem))
    ).scalar_one()
    assert rows == 0


@respx.mock
async def test_etag_revalidation_preserves_rows(app, db_session):
    systems = respx.get(SYSTEMS_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                json=SYSTEMS_BODY,
                headers={"ETag": '"sys-v1"', "Expires": PAST_EXPIRES},
            ),
            httpx.Response(304, headers={"ETag": '"sys-v1"', "Expires": FUTURE_EXPIRES}),
        ]
    )
    respx.get(PRICES_URL).respond(json=[])

    first = await sync_cost_indices(db_session, _make_esi(app, db_session))
    second = await sync_cost_indices(db_session, _make_esi(app, db_session))
    assert first.status == second.status == "synced"
    assert systems.call_count == 2  # the second pass revalidated, not refetched
    assert systems.calls.last.request.headers["If-None-Match"] == '"sys-v1"'

    count = (
        await db_session.execute(select(func.count()).select_from(CostIndex))
    ).scalar_one()
    assert count == 3  # the cached snapshot re-landed intact
    sync = await _sync_row(db_session, KIND_COST_INDICES)
    assert sync is not None and sync.status == "ok"


@respx.mock
async def test_esi_error_records_error_and_preserves_snapshot(app, db_session):
    respx.get(SYSTEMS_URL).mock(
        side_effect=[
            httpx.Response(200, json=SYSTEMS_BODY),
            # 500 is not retryable: raises straight through.
            httpx.Response(500, json={"error": "boom"}),
        ]
    )
    respx.get(PRICES_URL).respond(json=[])

    first = await sync_cost_indices(db_session, _make_esi(app, db_session))
    assert first.status == "synced"
    second = await sync_cost_indices(db_session, _make_esi(app, db_session))
    assert second.status == "error"
    assert "500" in (second.detail or "")

    # The previous snapshot survived the failed pull.
    count = (
        await db_session.execute(select(func.count()).select_from(CostIndex))
    ).scalar_one()
    assert count == 3
    sync = await _sync_row(db_session, KIND_COST_INDICES)
    assert sync is not None and sync.status == "error"
    assert sync.detail is not None


@respx.mock
async def test_world_sync_tick_never_raises(app):
    # ESI entirely unreachable: the tick records errors internally and
    # returns normally — the loop must survive outages.
    respx.get(SYSTEMS_URL).mock(side_effect=httpx.ConnectError("down"))
    respx.get(PRICES_URL).mock(side_effect=httpx.ConnectError("down"))
    await world_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)


@respx.mock
async def test_admin_sync_page_lists_families(app, client, db_session):
    await _login(client)
    respx.get(SYSTEMS_URL).respond(json=SYSTEMS_BODY)
    respx.get(PRICES_URL).respond(json=PRICES_BODY)
    esi = _make_esi(app, db_session)
    await sync_cost_indices(db_session, esi)
    await sync_market_prices(db_session, esi)

    response = await client.get("/admin/sync")
    assert response.status_code == 200
    assert "Cost indices" in response.text and "Market prices" in response.text
    assert "3" in response.text and "2" in response.text  # row counts

    run = await client.post("/admin/sync/run", follow_redirects=False)
    assert run.status_code == 303
    assert run.headers["location"] == "/admin/sync"


def test_family_cadence_targets():
    """The 2026-12-04 cadence retune (the owner's ESI cache-timer
    findings): the world tick runs at the orders cache timer's scale
    (5 min — the ETag layer makes slow-cache families' extra ticks
    zero-HTTP or 304 passes), regional orders sync at 15 min (7% of
    one rate window sustained; 5 min would be 21% plus a full rewrite
    every pass), history holds its explicit hourly batching cadence
    (the daily type cycle unchanged at the faster tick), and the light
    families revalidate every tick."""
    from app.config import Settings
    from app.esi.world import (
        FAMILY_CADENCE_MINUTES,
        KIND_COST_INDICES,
        KIND_FW_SYSTEMS,
        KIND_HISTORY,
        KIND_LP_OFFERS,
        KIND_MARKET_PRICES,
        KIND_ORDERS,
        KIND_PUBLIC_CONTRACTS,
        ORDERS_CADENCE_MINUTES,
    )

    assert Settings().world_sync_interval_minutes == 5
    assert ORDERS_CADENCE_MINUTES == 15
    assert FAMILY_CADENCE_MINUTES[KIND_ORDERS] == 15
    assert FAMILY_CADENCE_MINUTES[KIND_HISTORY] == 60
    assert FAMILY_CADENCE_MINUTES[KIND_LP_OFFERS] == 10_080
    for light in (
        KIND_COST_INDICES,
        KIND_FW_SYSTEMS,
        KIND_MARKET_PRICES,
        KIND_PUBLIC_CONTRACTS,
    ):
        assert FAMILY_CADENCE_MINUTES[light] is None


# --- #309: the chunked orders replace and its checkpoint discipline ----------------


def _order_body(order_id: int, price: float) -> dict:
    """One ESI orders row: the /markets/{region}/orders/ payload."""
    return {
        "order_id": order_id,
        "type_id": 34,
        "system_id": 30000142,
        "location_id": 60003743,
        "is_buy_order": False,
        "price": price,
        "volume_remain": 5,
        "volume_total": 5,
        "min_volume": 1,
        "range": "region",
        "issued": "2026-12-14T12:00:00Z",
        "duration": 90,
    }


async def _seed_order(db_session, order_id: int, price: float) -> None:
    db_session.add(
        MarketOrder(
            order_id=order_id,
            region_id=FORGE,
            type_id=34,
            system_id=30000142,
            location_id=60003743,
            is_buy_order=False,
            price=price,
            volume_remain=5,
            volume_total=5,
            min_volume=1,
            range="region",
            issued=datetime(2026, 12, 14, 12, 0),
            duration=90,
        )
    )
    await db_session.commit()


async def _price(db_session, order_id: int) -> float | None:
    row = await db_session.get(MarketOrder, order_id)
    return row.price if row is not None else None


@respx.mock
async def test_orders_replace_flips_chunks_and_sweeps_vanished(
    app, db_session, monkeypatch
):
    """#309's chunked replace: every chunk flips its orders in place —
    delete the stale rows, insert the fresh ones, COMMIT per chunk —
    and the vanish sweep removes orders that left the book. The end
    state matches the old whole-region replace; the holds are the
    per-chunk seconds (ORDERS_REPLACE_CHUNK pinned to 1 forces a
    commit per row)."""
    from app.esi import world

    monkeypatch.setattr(world, "ORDERS_REPLACE_CHUNK", 1)
    await _seed_order(db_session, 1, 10.0)  # will update
    await _seed_order(db_session, 2, 20.0)  # will vanish

    respx.get(ORDERS_URL).mock(
        side_effect=[
            httpx.Response(
                200, json=[_order_body(1, 11.0)], headers={"X-Pages": "2"}
            ),
            httpx.Response(
                200, json=[_order_body(3, 30.0)], headers={"X-Pages": "2"}
            ),
        ]
    )

    outcome = await sync_market_orders(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced"
    assert outcome.item_count == 2
    assert await _price(db_session, 1) == 11.0  # flipped in place
    assert await _price(db_session, 2) is None  # the vanish sweep
    assert await _price(db_session, 3) == 30.0  # the new order


@respx.mock
async def test_orders_replace_partial_book_on_mid_region_failure(
    app, db_session, monkeypatch
):
    """The settled trade (the issue's design call, 2026-12-14): a
    mid-replace failure leaves the committed chunks flipped and the
    failing chunk rolled back WHOLE — a partially-updated book until
    the next cadence, never a half-flipped chunk. The previous
    intact-book rule dropped by design."""
    from app.esi import world

    monkeypatch.setattr(world, "ORDERS_REPLACE_CHUNK", 1)
    await _seed_order(db_session, 1, 10.0)
    await _seed_order(db_session, 2, 20.0)

    fresh = [
        {"order_id": 1, "region_id": FORGE, "type_id": 34, "system_id": 30000142,
         "location_id": 60003743, "is_buy_order": False, "price": 11.0,
         "volume_remain": 5, "volume_total": 5, "min_volume": 1,
         "range": "region", "issued": datetime(2026, 12, 14, 12, 0), "duration": 90},
        # The malformed second chunk: an unknown column breaks its
        # insert after its delete already ran — the chunk rolls back.
        {"order_id": 2, "region_id": FORGE, "type_id": 34, "system_id": 30000142,
         "location_id": 60003743, "is_buy_order": False, "price": 21.0,
         "volume_remain": 5, "volume_total": 5, "min_volume": 1,
         "range": "region", "issued": datetime(2026, 12, 14, 12, 0),
         "duration": 90, "bogus": 1},
    ]
    with pytest.raises(Exception):  # noqa: B017 — SQLAlchemy wraps the compile
        await world._replace_region_book(db_session, FORGE, fresh)
    await db_session.rollback()

    # The committed chunk stands; the failing chunk's delete rolled
    # back with its transaction.
    assert await _price(db_session, 1) == 11.0
    assert await _price(db_session, 2) == 20.0


@respx.mock
async def test_world_tick_checkpoints_around_the_orders_family(
    app, monkeypatch
):
    """The #309 checkpoint discipline: the heavyweight book family
    starts against a clean log and its WAL residue never outlives it
    — checkpoint_wal fires before AND after the orders family, beside
    the tick-tail net. The other families add none."""
    from app.esi import world

    calls = []

    async def counted_checkpoint(session_factory, **kwargs):
        calls.append("checkpoint")

    async def orders_stub(db, esi):
        return world.SyncOutcome(PUBLIC_OWNER_ID, "public", "synced")

    async def structures_stub(db, esi, force=False):
        return []

    async def due_only_orders(db, kind):
        return kind == KIND_ORDERS

    monkeypatch.setattr(world, "checkpoint_wal", counted_checkpoint)
    monkeypatch.setattr(world, "_family_due", due_only_orders)
    monkeypatch.setattr(world, "sync_structure_markets", structures_stub)
    world._TICK_SYNC[KIND_ORDERS] = orders_stub
    try:
        await world_sync_tick(
            app.state.session_factory, app.state.http, TEST_SETTINGS
        )
    finally:
        world._TICK_SYNC[KIND_ORDERS] = sync_market_orders

    # pre-family + post-family + the tick tail.
    assert calls.count("checkpoint") == 3
