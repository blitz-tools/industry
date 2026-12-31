"""Functional proof of the fit plan's decomposition read against a
live SDE mirror (#277's standing case — the [NVY] Arty Thrasher fit
from the issue).

Gated on ``SDE_PROOF_DB`` pointing at a SQLite database holding a
loaded mirror (plus the app tables the name-resolution join reads;
created only when missing, so pointing at the dev deployment's
industry.db never issues DDL). Without the variable the module skips,
keeping plain ``pytest`` runs hermetic — the same gate as the catalog
proof beside it.

The classification split is pinned from the mirror the verification
run read (2026-11-20 release): **Nanite Repair Paste and Republic
Fleet Depleted Uranium S carry producing blueprints** — the paste's
blueprint is a catalog product, the faction ammo's the LP-store BPC
path — while the RF EMP/Fusion siblings have no product row and stay
market-only, alongside the meta modules. A changed split means
the SDE moved and the read needs a look, not a silent re-pin — the
dump-state canary discipline the catalog proof uses.

The Republic Fleet direction (owner review, 2026-12-30): the
BPC-from-an-LP-store path is buildable and already honored — but six
of eight RF ammo variants (EMP, Fusion included) carry no blueprint
type anywhere, and the synced LP-offer catalog sells the finished
ammo directly (5,000-round lots; zero ammo-BPC offers). Their
acquisition path therefore pins "LP store" on the market-only rows,
the meta modules pin "Market" — the offer-catalog read is live data
(M15's sync family, not SDE), so a database without the synced store
set degrades the read honestly to "Market" and the LP-pin test skips
(the classification itself stays unconditional — the SDE facts it
rests on are the streamed mirror's own).
"""

import os
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.db import Base
from app.eft import decompose_fit, parse_eft
from app.models import Blueprint  # noqa: F401  (register models)
from tests.test_eft import STANDING_FIT

PROOF_DB = os.environ.get("SDE_PROOF_DB")

pytestmark = pytest.mark.skipif(
    not PROOF_DB or not Path(PROOF_DB).is_file(),
    reason="SDE_PROOF_DB not set to a database holding a loaded mirror",
)

# The pinned split (name -> per-fit quantity), verified against the
# live mirror's answer for the standing case.
BUILDABLE = {
    "Thrasher": 1,
    "280mm Howitzer Artillery II": 7,
    "Damage Control II": 1,
    "Gyrostabilizer II": 1,
    "Nanite Repair Paste": 25,
    "Quake S": 1500,
    "Republic Fleet Depleted Uranium S": 1000,
    "Scan Resolution Script": 1,
    "Small Ancillary Current Router I": 1,
    "Small Transverse Bulkhead I": 2,
    "Tremor S": 1500,
}
# (name, per-fit quantity, acquisition path) — the LP-store pins come
# from the synced offer catalog (21 TLF-store corporations each).
MARKET_ONLY = [
    ("5MN Quad LiF Restrained Microwarpdrive", 1, "Market"),
    ("Alumel-Wired Enduring Sensor Booster", 1, "Market"),
    ("Fleeting Compact Stasis Webifier", 2, "Market"),
    ("Initiated Compact Warp Disruptor", 1, "Market"),
    ("Republic Fleet EMP S", 1000, "LP store"),
    ("Republic Fleet Fusion S", 1000, "LP store"),
]


@pytest_asyncio.fixture
async def db():
    """Async session over the proof database. The decomposition's
    name resolution LEFT JOINs the app's universe_types, so app tables
    are created when missing (a fresh mirror-only database) — against
    a deployment database they already exist and no DDL runs."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{PROOF_DB}")
    async with engine.connect() as conn:
        if not await conn.run_sync(
            lambda sync_conn: inspect(sync_conn).has_table("universe_types")
        ):
            await conn.run_sync(Base.metadata.create_all)
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        yield session
    await engine.dispose()


async def test_standing_case_classification(db):
    """The [NVY] Arty Thrasher fit splits exactly as the mirror
    says: eleven buildable targets (ship first), six market-only
    rows, and every exported name resolving — the parse's
    name-fidelity proof against live data. The acquisition paths
    ride their own test (the LP read is synced data, not SDE)."""
    dec = await decompose_fit(db, parse_eft(STANDING_FIT), fit_count=1)
    assert dec.ship is not None
    assert dec.ship.name == "Thrasher"
    assert dec.ship.is_ship
    assert dec.ship.blueprint_name == "Thrasher Blueprint"
    assert {t.name: t.per_fit_qty for t in dec.targets} == BUILDABLE
    assert all(t.acquire_via is None for t in dec.targets)
    assert [
        (t.name, t.per_fit_qty) for t in dec.market_only
    ] == [(name, qty) for name, qty, _acquire_via in MARKET_ONLY]
    assert dec.unknown == []


async def test_standing_case_acquisition_paths(db):
    """The market-only rows' acquisition paths: the RF ammo pair
    reads LP store (21 TLF-store corporations each in the synced
    catalog), the meta modules Market. Skips when the database
    carries no synced offers — a fresh SDE mirror (the catalog-proof
    environment) holds no lp_offers rows, and the read degrades
    honestly to Market there; the dev deployment's synced set
    exercises the pins."""
    offers = (
        await db.execute(text("SELECT count(*) FROM lp_offers"))
    ).scalar_one()
    if not offers:
        pytest.skip(
            "lp_offers is empty — the LP-offer sync hasn't populated this database"
        )
    dec = await decompose_fit(db, parse_eft(STANDING_FIT), fit_count=1)
    assert [
        (t.name, t.per_fit_qty, t.acquire_via) for t in dec.market_only
    ] == MARKET_ONLY


async def test_standing_case_counts_scale_with_fit_count(db):
    """Counts are per-fit × N: 10 fits of the standing case need 70
    guns and 15,000 Quake S."""
    dec = await decompose_fit(db, parse_eft(STANDING_FIT), fit_count=10)
    guns = next(t for t in dec.targets if t.name == "280mm Howitzer Artillery II")
    quake = next(t for t in dec.targets if t.name == "Quake S")
    assert (guns.per_fit_qty, guns.count) == (7, 70)
    assert (quake.per_fit_qty, quake.count) == (1500, 15000)
    webs = next(
        t for t in dec.market_only if t.name == "Fleeting Compact Stasis Webifier"
    )
    assert webs.count == 20


async def test_standing_case_skip_ship(db):
    """Skip-ship drops the hull entirely — the owner's scope call: no
    Thrasher row in any list."""
    dec = await decompose_fit(db, parse_eft(STANDING_FIT), fit_count=3, skip_ship=True)
    assert dec.ship is None
    assert all(t.name != "Thrasher" for t in dec.targets)
    assert all(t.name != "Thrasher" for t in dec.market_only)
    assert len(dec.targets) == len(BUILDABLE) - 1
