"""Orders & history sync tests (M15's heaviest family): the streamed
snapshot-replace order book, the append-only batched history with its
marker scheduler, per-family cadence in the tick (and the admin
force flag), and the observability surfaces going live. ESI is
respx-mocked with the live-verified payload shapes (2026-12-01: the
order book is ~418 pages x 1,000 rows on the 12000/15m market-order
group; history is per region x type, no expires field on orders)."""

import re
from urllib.parse import parse_qs, urlparse

import pytest
import respx
from sqlalchemy import func, select

import app.esi.world as world
from app.db import utc_now
from app.esi.world import (
    KIND_ORDERS,
    sync_market_history,
    sync_market_orders,
    world_sync_tick,
)
from app.models import MarketHistory, MarketHistorySync, MarketOrder, SyncHub
from tests.conftest import TEST_SETTINGS, token_response
from tests.test_world_sync import _make_esi, _sync_row

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
FORGE = 10000002  # the seeded, enabled-alone hub
ORDERS_URL = f"https://esi.test/latest/markets/{FORGE}/orders/"
HISTORY_URL = f"https://esi.test/latest/markets/{FORGE}/history/"
SYSTEMS_URL = "https://esi.test/latest/industry/systems/"
PRICES_URL = "https://esi.test/latest/markets/prices/"
CONTRACTS_URL = f"https://esi.test/latest/contracts/public/{FORGE}/"

# Live-verified order shape (2026-12-01): no expires — duration + issued.
ORDERS_PAGE_ONE = [
    {
        "order_id": 7460618240,
        "type_id": 34,
        "system_id": 30000142,
        "location_id": 60003760,
        "is_buy_order": False,
        "price": 1000000.0,
        "volume_remain": 5,
        "volume_total": 5,
        "min_volume": 1,
        "range": "region",
        "issued": "2026-11-01T18:23:36Z",
        "duration": 90,
    },
    {
        "order_id": 7460618241,
        "type_id": 35,
        "system_id": 30000142,
        "location_id": 60003760,
        "is_buy_order": True,
        "price": 3.5,
        "volume_remain": 1000,
        "volume_total": 5000,
        "min_volume": 1,
        "range": "station",
        "issued": "2026-11-20T18:23:36Z",
        "duration": 30,
    },
]
ORDERS_PAGE_TWO = [
    {
        "order_id": 7460618242,
        "type_id": 34,
        "system_id": 30000148,
        "location_id": 60003761,
        "is_buy_order": False,
        "price": 3.9,
        "volume_remain": 2,
        "volume_total": 2,
        "min_volume": 1,
        "range": "4",
        "issued": "2026-11-25T18:23:36Z",
        "duration": 14,
    },
]

# Live-verified history shape (2026-12-01): daily candles, up to 14
# months; volume can exceed int32 (billions on high-volume types).
HISTORY_34 = [
    {
        "average": 3.88,
        "date": "2026-11-29",
        "highest": 3.94,
        "lowest": 3.84,
        "order_count": 2074,
        "volume": 6_411_851_200,
    },
    {
        "average": 3.95,
        "date": "2026-11-28",
        "highest": 3.97,
        "lowest": 3.93,
        "order_count": 1544,
        "volume": 3_209_392_030,
    },
]
HISTORY_35 = [
    {
        "average": 12.0,
        "date": "2026-11-29",
        "highest": 12.5,
        "lowest": 11.5,
        "order_count": 300,
        "volume": 900_000,
    },
]


def _orders_routes(pages: list[list[dict]]) -> list:
    """respx routes for the paginated order book, one per page."""
    return [
        respx.get(ORDERS_URL, params={"page": page}).respond(
            json=rows, headers={"X-Pages": str(len(pages))}
        )
        for page, rows in enumerate(pages, start=1)
    ]


def _history_route(type_id: int, body: list[dict]):
    return respx.get(HISTORY_URL, params={"type_id": type_id}).respond(json=body)


async def _order_rows(db) -> dict[int, MarketOrder]:
    return {
        row.order_id: row for row in (await db.execute(select(MarketOrder))).scalars()
    }


@respx.mock
async def test_orders_cold_pull_snapshots_verbatim(app, db_session):
    _orders_routes([ORDERS_PAGE_ONE, ORDERS_PAGE_TWO])

    outcome = await sync_market_orders(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced" and outcome.item_count == 3
    rows = await _order_rows(db_session)
    assert set(rows) == {7460618240, 7460618241, 7460618242}
    order = rows[7460618240]
    # Verbatim, including the quoted `range` keyword and the derived-
    # never-stored expiry inputs (duration + issued).
    assert order.region_id == FORGE and order.type_id == 34
    assert order.range == "region" and order.duration == 90
    assert order.issued.year == 2026 and not order.is_buy_order
    assert rows[7460618242].range == "4"  # jump-range enum value
    sync = await _sync_row(db_session, KIND_ORDERS)
    assert sync is not None and sync.status == "ok"


@respx.mock
async def test_orders_snapshot_replaces_per_region(app, db_session):
    routes = _orders_routes([ORDERS_PAGE_ONE, ORDERS_PAGE_TWO])
    await sync_market_orders(db_session, _make_esi(app, db_session))

    # The next sweep: order ...241 vanished, ...242 repriced (the book
    # shrank to one page).
    routes[0].respond(
        json=[ORDERS_PAGE_ONE[0], dict(ORDERS_PAGE_TWO[0], price=4.1)],
        headers={"X-Pages": "2"},
    )
    routes[1].respond(json=[], headers={"X-Pages": "2"})
    outcome = await sync_market_orders(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced" and outcome.item_count == 2
    rows = await _order_rows(db_session)
    assert set(rows) == {7460618240, 7460618242}  # snapshot replaced
    assert rows[7460618242].price == pytest.approx(4.1)


@respx.mock
async def test_orders_walk_tolerates_shrinking_book(app, db_session):
    """The live 2026-12-06 bug: ESI's pagination over the live book is
    not snapshot-consistent — the book SHRANK between page 1's X-Pages
    read and the page-2 fetch (orders expiring re-sort the list), and
    ESI answers the now-out-of-range page with 404 "Requested page
    does not exist!". The walk ends gracefully: the pages already
    yielded are the snapshot, the family records ok — never a dead
    pass (the live failure left enabled Heimatar at zero rows)."""
    respx.get(ORDERS_URL, params={"page": 1}).respond(
        json=ORDERS_PAGE_ONE, headers={"X-Pages": "2"}
    )
    respx.get(ORDERS_URL, params={"page": 2}).respond(
        json={"error": "Requested page does not exist!"}, status_code=404
    )

    outcome = await sync_market_orders(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced" and outcome.item_count == 2
    rows = await _order_rows(db_session)
    assert set(rows) == {7460618240, 7460618241}
    sync = await _sync_row(db_session, KIND_ORDERS)
    assert sync is not None and sync.status == "ok"


@respx.mock
async def test_orders_walk_dedupes_repeated_rows(app, db_session):
    """The live 2026-12-06 IntegrityError: a mid-walk re-sort can
    deliver the SAME order on two pages — one row per order id, never
    a UNIQUE-constraint crash (the walk's dict keys on order_id)."""
    _orders_routes(
        [
            ORDERS_PAGE_ONE,
            # ...241 repeated on page 2 (the re-sort), plus one new.
            [ORDERS_PAGE_ONE[1], ORDERS_PAGE_TWO[0]],
        ]
    )

    outcome = await sync_market_orders(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced" and outcome.item_count == 3  # deduped
    rows = await _order_rows(db_session)
    assert set(rows) == {7460618240, 7460618241, 7460618242}


@respx.mock
async def test_orders_tolerate_structure_source_overlap(app, db_session):
    """The latent cross-family case: ESI order ids are game-global, so
    a synced structure inside a synced region delivers the same order
    to both families. A region-NULL row the structure family wrote
    first survives the region pass (first writer wins — the insert is
    conflict-tolerant), and the region's own rows land untouched."""
    _orders_routes([ORDERS_PAGE_ONE, ORDERS_PAGE_TWO])
    db_session.add(
        MarketOrder(
            order_id=7460618240,  # also on the region book's page one
            region_id=None,
            type_id=34,
            system_id=None,
            location_id=1022167642188,
            is_buy_order=False,
            price=1000000.0,
            volume_remain=5,
            volume_total=5,
            min_volume=1,
            range="station",
            issued=utc_now(),
            duration=90,
        )
    )
    await db_session.commit()

    outcome = await sync_market_orders(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced"
    rows = await _order_rows(db_session)
    assert set(rows) == {7460618240, 7460618241, 7460618242}  # each once
    # First writer wins: the structure family's region-NULL row kept
    # its form; the region row for the same id skipped, never crashed.
    assert rows[7460618240].region_id is None


@respx.mock
async def test_orders_disabled_region_prunes(app, db_session):
    _orders_routes([ORDERS_PAGE_ONE, ORDERS_PAGE_TWO])
    await sync_market_orders(db_session, _make_esi(app, db_session))

    hub = (
        await db_session.execute(select(SyncHub).where(SyncHub.region_id == FORGE))
    ).scalar_one()
    hub.enabled = False
    await db_session.commit()

    outcome = await sync_market_orders(db_session, _make_esi(app, db_session))
    assert outcome.status == "synced" and outcome.item_count == 0
    assert await _order_rows(db_session) == {}


@respx.mock
async def test_history_appends_and_skips_fresh_types(app, db_session):
    _orders_routes([ORDERS_PAGE_ONE, ORDERS_PAGE_TWO])
    history_34 = _history_route(34, HISTORY_34)
    history_35 = _history_route(35, HISTORY_35)
    await sync_market_orders(db_session, _make_esi(app, db_session))

    outcome = await sync_market_history(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced" and outcome.item_count == 3
    assert history_34.called and history_35.called
    rows = (
        (
            await db_session.execute(
                select(MarketHistory)
                .where(MarketHistory.type_id == 34)
                .order_by(MarketHistory.date)
            )
        )
        .scalars()
        .all()
    )
    assert [row.date.isoformat() for row in rows] == [
        "2026-11-28",
        "2026-11-29",
    ]
    assert rows[0].volume == 3_209_392_030  # BigInteger, not int32
    assert rows[1].volume == 6_411_851_200
    markers = (await db_session.execute(select(MarketHistorySync))).scalars().all()
    assert {marker.type_id for marker in markers} == {34, 35}

    # Fresh markers (< 20h): the next pass fetches nothing.
    outcome = await sync_market_history(db_session, _make_esi(app, db_session))
    assert outcome.status == "synced" and outcome.item_count == 0
    assert history_34.call_count == 1 and history_35.call_count == 1


@respx.mock
async def test_history_never_rewrites_rows(app, db_session):
    """Append-only: a refetch of the same days inserts nothing new —
    the (region, type, date) key conflicts are ignored, never updated."""
    _orders_routes([ORDERS_PAGE_ONE, ORDERS_PAGE_TWO])
    _history_route(34, HISTORY_34)
    _history_route(35, HISTORY_35)
    await sync_market_orders(db_session, _make_esi(app, db_session))
    await sync_market_history(db_session, _make_esi(app, db_session))

    # Age every marker past the due window, then refetch.
    for marker in (await db_session.execute(select(MarketHistorySync))).scalars():
        marker.synced_at = marker.synced_at.replace(year=2020)
    await db_session.commit()
    outcome = await sync_market_history(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced" and outcome.item_count == 0
    count = (
        await db_session.execute(select(func.count()).select_from(MarketHistory))
    ).scalar_one()
    assert count == 3


@respx.mock
async def test_history_batch_is_bounded(app, db_session, monkeypatch):
    monkeypatch.setattr(world, "HISTORY_BATCH_TYPES", 2)
    _orders_routes([ORDERS_PAGE_ONE, ORDERS_PAGE_TWO])
    _history_route(34, HISTORY_34)
    _history_route(35, HISTORY_35)
    await sync_market_orders(db_session, _make_esi(app, db_session))

    outcome = await sync_market_history(db_session, _make_esi(app, db_session))

    # Three traded types, batch of two: one stays for the next pass.
    assert outcome.status == "synced"
    markers = (await db_session.execute(select(MarketHistorySync))).scalars().all()
    assert len(markers) == 2


@respx.mock
async def test_history_without_orders_is_noop(app, db_session):
    history = _history_route(34, HISTORY_34)
    outcome = await sync_market_history(db_session, _make_esi(app, db_session))
    assert outcome.status == "synced" and outcome.item_count == 0
    assert not history.called  # no traded set yet — nothing to walk


@respx.mock
async def test_history_tolerates_unpublished_types(app, db_session):
    """A traded type with no market history (live 2026-12-01: unpublished
    "Expired … Booster" items 404; published-but-excluded Alliance
    Tournament backgrounds 400 "Type not tradable on market!") is an
    answer, not an outage — no rows, the marker advances, and the batch
    keeps moving."""
    _orders_routes(
        [
            [
                dict(ORDERS_PAGE_ONE[0], order_id=1, type_id=34),
                dict(ORDERS_PAGE_ONE[0], order_id=2, type_id=96547),
                dict(ORDERS_PAGE_ONE[0], order_id=3, type_id=98522),
            ]
        ]
    )
    history_34 = _history_route(34, HISTORY_34)
    history_404 = _history_route(96547, [])
    history_404.respond(json={"error": "Type not found!"}, status_code=404)
    history_400 = _history_route(98522, [])
    history_400.respond(json={"error": "Type not tradable on market!"}, status_code=400)
    await sync_market_orders(db_session, _make_esi(app, db_session))

    outcome = await sync_market_history(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced" and outcome.item_count == 2
    assert history_34.called and history_404.called and history_400.called
    markers = {
        marker.type_id
        for marker in ((await db_session.execute(select(MarketHistorySync))).scalars())
    }
    assert markers == {34, 96547, 98522}  # both answers marked, not stuck
    rows = (
        await db_session.execute(select(func.count()).select_from(MarketHistory))
    ).scalar_one()
    assert rows == 2  # only the marketable type's candles landed


@respx.mock
async def test_tick_cadence_skips_orders_until_due(app, db_session):
    """The per-family cadence: orders (6h) skips a tick that follows a
    recent run, while the every-tick families revalidate; force (the
    admin Sync-now button) bypasses the check."""
    respx.get(SYSTEMS_URL).respond(json=[])
    respx.get(PRICES_URL).respond(json=[])
    respx.get(CONTRACTS_URL, params={"page": 1}).respond(
        json=[], headers={"X-Pages": "1"}
    )
    # History walks the orders snapshot's traded types each tick.
    _history_route(34, HISTORY_34)
    _history_route(35, HISTORY_35)
    orders = _orders_routes([[*ORDERS_PAGE_ONE, *ORDERS_PAGE_TWO]])

    # First tick: everything runs (nothing has ever synced).
    await world_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)
    assert orders[0].call_count == 1

    # Second tick: orders is inside its 6h cadence window — skipped.
    await world_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)
    assert orders[0].call_count == 1

    # Force (Sync now): the family runs regardless.
    await world_sync_tick(
        app.state.session_factory, app.state.http, TEST_SETTINGS, force=True
    )
    assert orders[0].call_count == 2


@respx.mock
async def test_admin_observability_market_data_column(app, client, db_session):
    await _login(client)
    _orders_routes([ORDERS_PAGE_ONE, ORDERS_PAGE_TWO])
    _history_route(34, HISTORY_34)
    _history_route(35, HISTORY_35)
    esi = _make_esi(app, db_session)
    await sync_market_orders(db_session, esi)
    await sync_market_history(db_session, esi)

    response = await client.get("/admin/sync")
    assert response.status_code == 200
    # The families went live; only the LP offers pending row remains.
    assert "/markets/{region_id}/orders/" in response.text
    assert "3 orders · 2 types history" in response.text


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


@respx.mock
async def test_admin_observability_staleness_windows(app, client, db_session):
    """The per-family staleness rule (the 2026-12-04 cadence retune):
    fresh = last successful sync within 2× the family's target
    cadence — orders 30 min, history 48 h, LP two weeks, the light
    families 2× the 5-minute tick. One missed tick or an in-flight
    error retry never reads stale; beyond the window the chip says
    so."""
    from datetime import timedelta

    from app.db import utc_now
    from app.esi.world import KIND_HISTORY, KIND_LP_OFFERS, KIND_ORDERS
    from app.models import DataSync

    await _login(client)

    def _seed(kind, age):
        db_session.add(
            DataSync(
                kind=kind,
                owner_type="public",
                owner_id=0,
                status="ok",
                synced_at=utc_now() - timedelta(minutes=age),
            )
        )

    # Orders: 20 minutes old is fresh (inside 2× the 15-min cadence);
    # 40 minutes reads stale.
    _seed(KIND_ORDERS, 20)
    # History: 30 hours is fresh (inside 48 h); the light families'
    # row seeds sit outside this test's scope.
    _seed(KIND_HISTORY, 30 * 60)
    _seed(KIND_LP_OFFERS, 9 * 24 * 60)
    await db_session.commit()

    response = await client.get("/admin/sync")

    assert response.status_code == 200
    text = response.text
    # Orders fresh at 20 min, history fresh at 30 h, LP fresh at 9 d.
    for label in ("Orders", "History", "LP store offers"):
        row = re.search(rf'<td class="type-name">{label}</td>.*?</tr>', text, re.S)
        assert row, f"no {label} row"
        assert '<span class="badge owned">fresh</span>' in row.group(0), label

    # Beyond the windows: orders at 40 min reads stale (the row is
    # unique per kind — amend it in place).
    orders_sync = await db_session.get(DataSync, (KIND_ORDERS, "public", 0))
    orders_sync.synced_at = utc_now() - timedelta(minutes=40)
    await db_session.commit()
    response = await client.get("/admin/sync")
    row = re.search(r'<td class="type-name">Orders</td>.*?</tr>', response.text, re.S)
    assert '<span class="badge missing">stale</span>' in row.group(0)
