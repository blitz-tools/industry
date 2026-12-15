"""LP store offers sync tests (#358's first-party pair): the store
corporations read from the SDE mirror (npcCorporations.lpOfferTables),
each store's offers pulled from ESI's public loyalty route, parsed,
flattened, snapshot-replaced with an empty-aggregate guard, and the
weekly cadence. The route's response shape is the live-probed one
(2026-12-15: offers carry the game's REAL offer_id — the retired
fuzzwork CSVs numbered rows synthetically — with required_items
nested inline, and ak_cost riding along verbatim)."""

import respx
from sqlalchemy import func, select, text

from app.db import utc_now
from app.esi.world import KIND_LP_OFFERS, sync_lp_offers, world_sync_tick
from app.models import DataSync, LpOffer, LpOfferRequirement
from tests.conftest import TEST_SETTINGS
from tests.test_world_sync import _make_esi, _sync_row

# The tick's other families, mocked empty.
SYSTEMS_URL = "https://esi.test/latest/industry/systems/"
PRICES_URL = "https://esi.test/latest/markets/prices/"
CONTRACTS_URL = "https://esi.test/latest/contracts/public/10000002/"
ORDERS_URL = "https://esi.test/latest/markets/10000002/orders/"

# Live-probed store offers (corp 1000002, the CBD Corporation, at
# release 20261215T110706Z): one offer with required items, one
# without — the inline nesting is the requirements table's source.
STORE_OFFERS = [
    {
        "offer_id": 3587,
        "type_id": 27339,
        "quantity": 5000,
        "lp_cost": 5500,
        "ak_cost": 0,
        "isk_cost": 5_500_000,
        "required_items": [{"type_id": 2506, "quantity": 5000}],
    },
    {
        "offer_id": 3588,
        "type_id": 32312,
        "quantity": 10,
        "lp_cost": 200_000,
        "ak_cost": 0,
        "isk_cost": 200_000_000,
    },
]
OFFERS_URL = "https://esi.test/latest/loyalty/stores/1000002/offers/"


def _store_routes(offers=None) -> respx.Route:
    """The store-corp route; `offers=None` serves the fixture's, a
    list serves that, and a 404 is the vanished-store shape."""
    route = respx.get(OFFERS_URL)
    route.respond(json=STORE_OFFERS if offers is None else offers)
    return route


async def _seed_store_mirror(db, *rows: tuple[int, str]) -> None:
    """Create + seed the mirror's store-corporation slice. The SDE
    import owns the table in production; the sync only reads it, so
    the test builds exactly the slice the sync needs (the sde_mirror
    fixture pattern)."""
    await db.execute(
        text(
            "CREATE TABLE IF NOT EXISTS sde_npcCorporations"
            " (corporationID INTEGER, lpOfferTables TEXT)"
        )
    )
    await db.execute(text("DELETE FROM sde_npcCorporations"))
    await db.execute(
        text("INSERT INTO sde_npcCorporations VALUES (:corp, :tables)"),
        [{"corp": corp, "tables": tables} for corp, tables in rows],
    )
    await db.commit()


async def _other_tick_families() -> None:
    respx.get(SYSTEMS_URL).respond(json=[])
    respx.get(PRICES_URL).respond(json=[])
    respx.get(CONTRACTS_URL, params={"page": 1}).respond(
        json=[], headers={"X-Pages": "1"}
    )
    respx.get(ORDERS_URL, params={"page": 1}).respond(
        json=[], headers={"X-Pages": "1"}
    )


@respx.mock
async def test_cold_pull_parses_and_replaces(app, db_session):
    """The store list from the mirror (non-store corps never pull),
    each store's offers from ESI, the required items flattened from
    the inline nesting, everything snapshot-replaced."""
    await _seed_store_mirror(
        db_session, (1000002, "[6,9,58,62]"), (1000001, "[]")
    )
    route = _store_routes()

    outcome = await sync_lp_offers(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced" and outcome.item_count == 2
    assert route.call_count == 1  # the non-store corp never pulled
    rows = (
        (
            await db_session.execute(
                select(LpOffer).order_by(LpOffer.offer_id)
            )
        )
        .scalars()
        .all()
    )
    pack = rows[0]
    # The game's real offer id, verbatim fields.
    assert pack.offer_id == 3587 and pack.corporation_id == 1000002
    assert pack.type_id == 27339 and pack.quantity == 5000
    assert pack.lp_cost == 5_500 and pack.isk_cost == 5_500_000
    assert pack.ak_cost == 0
    reqs = (
        (await db_session.execute(select(LpOfferRequirement))).scalars().all()
    )
    # The store pair keys the rows — the shared offer id alone never
    # would (#358's live audit finding, pinned here).
    assert [
        (r.corporation_id, r.offer_id, r.type_id, r.quantity) for r in reqs
    ] == [(1000002, 3587, 2506, 5000)]
    sync = await _sync_row(db_session, KIND_LP_OFFERS)
    assert sync is not None and sync.status == "ok"

    # The next pull replaces wholesale: a vanished offer drops, and a
    # new required-items list follows the offers.
    route.respond(
        json=[
            {
                "offer_id": 3589,
                "type_id": 32312,
                "quantity": 1,
                "lp_cost": 100_000,
                "ak_cost": 0,
                "isk_cost": 20_000_000,
                "required_items": [
                    {"type_id": 93609, "quantity": 8},
                    {"type_id": 12066, "quantity": 1},
                ],
            }
        ]
    )
    outcome = await sync_lp_offers(db_session, _make_esi(app, db_session))
    assert outcome.status == "synced" and outcome.item_count == 1
    count = (
        await db_session.execute(select(func.count()).select_from(LpOffer))
    ).scalar_one()
    assert count == 1
    reqs = (
        (await db_session.execute(select(LpOfferRequirement))).scalars().all()
    )
    assert [
        (r.corporation_id, r.offer_id, r.type_id, r.quantity) for r in reqs
    ] == [
        (1000002, 3589, 93609, 8),
        (1000002, 3589, 12066, 1),
    ]


@respx.mock
async def test_empty_aggregate_never_replaces(app, db_session):
    """A truncated pull is a transient failure, not an empty store —
    the previous snapshot stands and the family records an error
    (the aggregate guard: every store empty, or the route failing)."""
    await _seed_store_mirror(db_session, (1000002, "[6,9,58,62]"))
    route = _store_routes()
    await sync_lp_offers(db_session, _make_esi(app, db_session))

    route.respond(json=[])
    outcome = await sync_lp_offers(db_session, _make_esi(app, db_session))

    assert outcome.status == "error"
    assert "empty" in (outcome.detail or "")
    count = (
        await db_session.execute(select(func.count()).select_from(LpOffer))
    ).scalar_one()
    assert count == 2  # the previous snapshot stands


@respx.mock
async def test_missing_mirror_fails_naming_the_bootstrap(app, db_session):
    """The SDE mirror is the family's bootstrap: a mirror with no
    store corporations (never imported, or the table absent) fails
    loudly naming the prerequisite — never a silent empty snapshot."""
    route = _store_routes()

    outcome = await sync_lp_offers(db_session, _make_esi(app, db_session))

    assert outcome.status == "error"
    assert "SDE import" in (outcome.detail or "")
    assert route.call_count == 0  # nothing to iterate


@respx.mock
async def test_weekly_cadence_skips_until_due(app, db_session):
    """The LP family rides the tick at a weekly cadence — a second tick
    skips it; force (Sync now) runs it; and a FAILED run retries at the
    short error cadence instead of parking for the full week (the LP
    family's first live mistake, 2026-12-01)."""
    await _seed_store_mirror(db_session, (1000002, "[6,9,58,62]"))
    route = _store_routes()
    await _other_tick_families()

    await world_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)
    assert route.call_count == 1

    # Inside the weekly window: skipped.
    await world_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)
    assert route.call_count == 1

    # Force (Sync now): the family runs regardless.
    await world_sync_tick(
        app.state.session_factory, app.state.http, TEST_SETTINGS, force=True
    )
    assert route.call_count == 2

    # A failed run (every store empty) records an error — and the
    # next plain tick retries the family at the short error cadence,
    # not weekly.
    route.respond(json=[])
    await world_sync_tick(
        app.state.session_factory, app.state.http, TEST_SETTINGS, force=True
    )
    assert route.call_count == 3
    # Age the error past the short retry window (in-window errors stay
    # parked — the retry cadence, not the weekly one, governs them).
    sync = await db_session.get(DataSync, ("lp-offers", "public", 0))
    assert sync is not None and sync.status == "error"
    sync.synced_at = utc_now().replace(year=2020)
    await db_session.commit()
    route.respond(json=STORE_OFFERS)
    await world_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)
    assert route.call_count == 4


@respx.mock
async def test_admin_observability_family_live(app, client, db_session):
    from tests.test_markets import _login

    await _login(client)
    await _seed_store_mirror(db_session, (1000002, "[6,9,58,62]"))
    _store_routes()
    await sync_lp_offers(db_session, _make_esi(app, db_session))

    response = await client.get("/admin/sync")
    assert response.status_code == 200
    # The family went live: its source line and live row count render
    # (the count cell is the synced table's live read).
    assert "ESI loyalty stores" in response.text
    assert '<td class="num">2</td>' in response.text


@respx.mock
async def test_world_tick_tails_the_wal_checkpoint(app, db_session, monkeypatch):
    """#226's hygiene net rides the tick tail: the checkpoint runs after
    every tick session has closed — the guaranteed reset window the
    2026-12-10 hunt added (the old single-session pass held a read
    mark across the families' ESI minutes and the log never reset).
    #309 adds the heavy-book discipline: the orders family (due in
    this pass) checkpoints before AND after itself, so its WAL
    residue never outlives the family — the tail net still fires
    last."""
    calls = []

    async def record(factory):
        calls.append(factory)

    monkeypatch.setattr("app.esi.world.checkpoint_wal", record)
    await _seed_store_mirror(db_session, (1000002, "[6,9,58,62]"))
    _store_routes()
    await _other_tick_families()
    await world_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)
    # pre-orders + post-orders + the tick tail.
    assert calls == [
        app.state.session_factory,
        app.state.session_factory,
        app.state.session_factory,
    ]
