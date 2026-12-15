"""LP store offers sync tests (M15's last family, the one non-ESI
source): the fuzzwork lpstore CSVs fetched at absolute URLs through
the shared ETag-cached client, parsed verbatim, snapshot-replaced with
an empty-dump guard, and the weekly cadence. The CSV shapes are the
live-verified ones (2026-12-01: lpOffers carries offerID, corporationID,
typeID, quantity, lpCost, akCost, iskCost; the TFI variants match the
recorded pin exactly)."""

import respx
from sqlalchemy import func, select

from app.db import utc_now
from app.esi.world import KIND_LP_OFFERS, sync_lp_offers, world_sync_tick
from app.models import DataSync, LpOffer, LpOfferRequirement
from tests.conftest import TEST_SETTINGS
from tests.test_world_sync import _make_esi, _sync_row

OFFERS_URL = "https://www.fuzzwork.co.uk/lpstore/data/lpOffers.csv"
REQUIREMENTS_URL = (
    "https://www.fuzzwork.co.uk/lpstore/data/lpOfferRequirements.csv"
)
# The tick's other families, mocked empty.
SYSTEMS_URL = "https://esi.test/latest/industry/systems/"
PRICES_URL = "https://esi.test/latest/markets/prices/"
CONTRACTS_URL = "https://esi.test/latest/contracts/public/10000002/"
ORDERS_URL = "https://esi.test/latest/markets/10000002/orders/"

# Live-verified shape: the TFI store's variants (the recorded pin).
OFFERS_CSV = (
    "offerID,corporationID,typeID,quantity,lpCost,akCost,iskCost\n"
    "19787,1000182,32312,10,200000,0,200000000\n"
    "19926,1000182,32312,1,100000,0,20000000\n"
)
REQUIREMENTS_CSV = "offerID,typeID,quantity\n19787,93609,8\n"


def _dataset_routes(
    offers: str = OFFERS_CSV, requirements: str = REQUIREMENTS_CSV
) -> tuple:
    return (
        respx.get(OFFERS_URL).respond(text=offers),
        respx.get(REQUIREMENTS_URL).respond(text=requirements),
    )


def _redataset(
    routes: tuple, offers: str, requirements: str
) -> None:
    """Replace the held routes' responses in place (re-registering a
    route for the same URL would leave both matching)."""
    routes[0].respond(text=offers)
    routes[1].respond(text=requirements)


@respx.mock
async def test_cold_pull_parses_and_replaces(app, db_session):
    dataset = _dataset_routes()
    offers = dataset[0]

    outcome = await sync_lp_offers(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced" and outcome.item_count == 2
    assert offers.called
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
    # Verbatim mirror: the dataset's columns land untouched.
    assert pack.offer_id == 19787 and pack.corporation_id == 1000182
    assert pack.type_id == 32312 and pack.quantity == 10
    assert pack.lp_cost == 200_000 and pack.isk_cost == 200_000_000
    assert pack.ak_cost == 0
    reqs = (
        (await db_session.execute(select(LpOfferRequirement))).scalars().all()
    )
    assert [(r.offer_id, r.type_id, r.quantity) for r in reqs] == [
        (19787, 93609, 8)
    ]
    sync = await _sync_row(db_session, KIND_LP_OFFERS)
    assert sync is not None and sync.status == "ok"

    # The next pull replaces wholesale: a vanished offer drops.
    _redataset(
        dataset,
        offers="offerID,corporationID,typeID,quantity,lpCost,akCost,iskCost\n"
        "19926,1000182,32312,1,100000,0,20000000\n",
        requirements="offerID,typeID,quantity\n",
    )
    outcome = await sync_lp_offers(db_session, _make_esi(app, db_session))
    assert outcome.status == "synced" and outcome.item_count == 1
    count = (
        await db_session.execute(select(func.count()).select_from(LpOffer))
    ).scalar_one()
    assert count == 1
    count = (
        await db_session.execute(
            select(func.count()).select_from(LpOfferRequirement)
        )
    ).scalar_one()
    assert count == 0


@respx.mock
async def test_empty_dump_never_replaces(app, db_session):
    """A truncated fetch is a transient failure, not an empty store —
    the previous snapshot stands and the family records an error."""
    dataset = _dataset_routes()
    await sync_lp_offers(db_session, _make_esi(app, db_session))

    _redataset(dataset, offers="", requirements="")
    outcome = await sync_lp_offers(db_session, _make_esi(app, db_session))

    assert outcome.status == "error"
    assert "empty" in (outcome.detail or "")
    count = (
        await db_session.execute(select(func.count()).select_from(LpOffer))
    ).scalar_one()
    assert count == 2  # the previous snapshot stands


@respx.mock
async def test_weekly_cadence_skips_until_due(app, db_session):
    """The LP family rides the tick at a weekly cadence — a second tick
    skips it; force (Sync now) runs it; and a FAILED run retries at the
    short error cadence instead of parking for the full week (the LP
    family's first live mistake, 2026-12-01)."""
    dataset = _dataset_routes()
    offers = dataset[0]
    respx.get(SYSTEMS_URL).respond(json=[])
    respx.get(PRICES_URL).respond(json=[])
    respx.get(CONTRACTS_URL, params={"page": 1}).respond(
        json=[], headers={"X-Pages": "1"}
    )
    respx.get(ORDERS_URL, params={"page": 1}).respond(
        json=[], headers={"X-Pages": "1"}
    )

    await world_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)
    assert offers.call_count == 1

    # Inside the weekly window: skipped.
    await world_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)
    assert offers.call_count == 1

    # Force (Sync now): the family runs regardless.
    await world_sync_tick(
        app.state.session_factory, app.state.http, TEST_SETTINGS, force=True
    )
    assert offers.call_count == 2

    # A failed run (empty dump) records an error — and the next plain
    # tick retries the family at the short error cadence, not weekly.
    _redataset(dataset, offers="", requirements="")
    await world_sync_tick(
        app.state.session_factory, app.state.http, TEST_SETTINGS, force=True
    )
    assert offers.call_count == 3
    # Age the error past the short retry window (in-window errors stay
    # parked — the retry cadence, not the weekly one, governs them).
    sync = await db_session.get(DataSync, ("lp-offers", "public", 0))
    assert sync is not None and sync.status == "error"
    sync.synced_at = utc_now().replace(year=2020)
    await db_session.commit()
    _redataset(dataset, offers=OFFERS_CSV, requirements=REQUIREMENTS_CSV)
    await world_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)
    assert offers.call_count == 4


@respx.mock
async def test_admin_observability_family_live(app, client, db_session):
    from tests.test_markets import _login

    await _login(client)
    _dataset_routes()
    await sync_lp_offers(db_session, _make_esi(app, db_session))

    response = await client.get("/admin/sync")
    assert response.status_code == 200
    # The family went live: its source line and live row count render
    # (the count cell is the synced table's live read).
    assert "fuzzwork lpstore" in response.text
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
    _dataset_routes()
    respx.get(SYSTEMS_URL).respond(json=[])
    respx.get(PRICES_URL).respond(json=[])
    respx.get(CONTRACTS_URL, params={"page": 1}).respond(
        json=[], headers={"X-Pages": "1"}
    )
    respx.get(ORDERS_URL, params={"page": 1}).respond(
        json=[], headers={"X-Pages": "1"}
    )
    await world_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)
    # pre-orders + post-orders + the tick tail.
    assert calls == [
        app.state.session_factory,
        app.state.session_factory,
        app.state.session_factory,
    ]
