"""The opportunities scan (#495): the liquidity pre-filter, the
buildability classes (producible plus the skill/blueprint near-misses
behind the toggle), the multi-hub markup (cost-up over the auto walk's
input bill), the ask-else-average sell basis, the days-of-supply
saturation, the BPC run shortfall at the pace (pool vs needed, the
achievable now count), the T2 invention source as a chain requirement
(source held → owned; not → a blueprint gap on the source), and the
route's controls — the structure-first default target, the near-miss
toggle, the markup floor, the blueprint slice, the sort, the
now/ideal Plan chips, and the skill-only near-misses' training
deep-link."""

import re
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
import respx
from sqlalchemy import delete, select

from app.db import utc_now
from app.esi.assets import OWNER_CHARACTER, OWNER_CORPORATION
from app.markets import hub_rows
from app.models import (
    Blueprint,
    BuildPlanNode,
    MarketHistory,
    MarketOrder,
    Skill,
    SyncHub,
    UniverseLocation,
)
from app.opportunities import opportunity_scan
from tests.conftest import token_response
from tests.test_planner_chain import (  # noqa: F401 (fixture, helper)
    chain_db,
    seed_panther_sde,
)
from tests.test_planner_plan import (  # noqa: F401 (fixture)
    CORP_MEMBER,
    MAIN,
    planner_db,
)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"

TYPHOON = 644
CPG = 20410
CARBIDE = 16672
CHARON = 20185
TRITANIUM = 34
FUEL = 4100
FUEL_BP = 4101
ICE = 4102
PANTHER = 22440
PANTHER_BP = 22441
TYPHOON_BP = 998
# The fixture's map: system 30002510 sits in region 10000030 — the
# structure target's history region.
REGION = 10000030
FORGE = 10000002
STATION = 60003760
STRUCTURE = 1_022_167_642_188


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


def order(order_id, *, type_id, price, volume, region_id=FORGE, location_id=STATION):
    return MarketOrder(
        order_id=order_id,
        region_id=region_id,
        type_id=type_id,
        location_id=location_id,
        is_buy_order=False,
        price=price,
        volume_remain=volume,
        volume_total=volume,
        min_volume=1,
        range="region",
        issued=utc_now() - timedelta(days=1),
        duration=90,
    )


def candle(type_id, day, volume, *, average, region_id=REGION):
    return MarketHistory(
        region_id=region_id,
        type_id=type_id,
        date=day,
        average=average,
        highest=average,
        lowest=average,
        order_count=10,
        volume=volume,
    )


async def seed_world(db, *, typhoon_ask=True, grant_reaction=True):
    """The opportunities fixture: the Amamake structure target (in the
    fixture's region 10000030), The Forge's cheap deep book as the buy
    side, three candles of Typhoon flow, and the reaction gate granted
    so the Typhoon reads producible (the Charon keeps its blueprint
    gap — the near-miss). `grant_reaction=False` leaves the gate
    unheld — the Typhoon reads as a skill-only near-miss (every chain
    blueprint held), the training chip's case. Clears the scan cache —
    it is module-global and must not leak between tests."""
    from app.opportunities import _SCAN_CACHE

    _SCAN_CACHE.clear()
    today = utc_now().date()
    rows = [
        SyncHub(
            kind="structure",
            name="Amamake - Test Market",
            location_id=STRUCTURE,
            enabled=True,
            is_seed=False,
        ),
        UniverseLocation(
            location_id=STRUCTURE,
            kind="structure",
            name="Amamake - Test Market",
            system_id=30002510,
        ),
        # The Forge's deep cheap inputs: Tritanium and the fuel
        # leg the chain walks.
        order(901, type_id=TRITANIUM, price=2.5, volume=1_000_000_000),
        order(902, type_id=FUEL, price=2.0, volume=1_000_000),
        order(903, type_id=ICE, price=0.5, volume=1_000_000),
        # The Typhoon's flow at the target's region: a candle every
        # day of the window's 30 days — 50/day at 240M — the
        # liquidity, the average, and the pace the Plan chip sizes
        # from.
        *[
            candle(TYPHOON, today - timedelta(days=i), 50, average=240_000_000)
            for i in range(30)
        ],
        # The Forge region trades the Typhoon too (its own candle)
        # — a region target scans its own flow, never the
        # structure's.
        candle(
            TYPHOON,
            today,
            100,
            average=230_000_000,
            region_id=FORGE,
        ),
        # The Charon trades too — but its blueprint gap keeps it a
        # near-miss, never a producible row.
        candle(CHARON, today, 2, average=2_000_000_000),
    ]
    # The reaction gate (the fixture deliberately fails it — grant it
    # to the corp mate, who holds no 22242 row, so the Typhoon reads
    # producible).
    if grant_reaction:
        rows.append(
            Skill(
                owner_type=OWNER_CHARACTER,
                owner_id=CORP_MEMBER,
                skill_id=22242,
                trained_skill_level=5,
                active_skill_level=5,
                skillpoints_in_skill=500_000,
            )
        )
    db.add_all(rows)
    if typhoon_ask:
        db.add(
            order(
                904,
                type_id=TYPHOON,
                price=250_000_000,
                volume=10,
                region_id=None,
                location_id=STRUCTURE,
            )
        )
    await db.commit()
    return [
        row
        for row in await hub_rows(db)
        if row.enabled  # The Forge seed + the structure above
    ]


async def _fuel_bpo_for_copies(db):
    """The runs-short scenario's fixture swap: the fuel block's BPO
    becomes a spent copy plus a single 1-run copy, and the fuel block
    itself trades 400/day at the target (a candle every day of the
    window) — a clean single-node chain where the arithmetic is exact
    (1 of the 30 runs ×1,200 needs; 40 — the pool's runs × products
    per run — achievable right now). The 1-run pool also shorts the
    Typhoon's deeper chain (2 fuel runs needed there) beside CPG —
    the two-short-blueprint-types case."""
    await db.execute(delete(Blueprint).where(Blueprint.type_id == FUEL_BP))
    db.add_all(
        [
            Blueprint(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=3101,
                type_id=FUEL_BP,
                location_id=60003743,
                location_flag="CorpSAG2",
                quantity=1,
                runs=1,
                material_efficiency=0,
                time_efficiency=0,
            ),
            Blueprint(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=3102,
                type_id=FUEL_BP,
                location_id=60003743,
                location_flag="CorpSAG2",
                quantity=1,
                runs=0,  # exhausted — sums nothing into the pool
                material_efficiency=0,
                time_efficiency=0,
            ),
            *[
                candle(FUEL, utc_now().date() - timedelta(days=i), 400, average=200.0)
                for i in range(30)
            ],
        ]
    )
    await db.commit()


async def test_scan_prices_the_markup_and_liquidity(chain_db):  # noqa: F811
    """The core composition: the producible Typhoon prices its inputs
    at the cheapest walk (The Forge's 2.5 Tritanium), sells at the
    structure's floor ask, and carries the turnover, the pace, the
    saturation, and the 3-day Plan sizing — markup cost-up over the
    input bill."""
    hubs = await seed_world(chain_db)
    target = next(row for row in hubs if row.kind == "structure")
    scan = await opportunity_scan(db=chain_db, target=target, buy_hubs=hubs)
    assert scan is not None
    typhoon = next(row for row in scan.rows if row.type_id == TYPHOON)
    assert typhoon.near_miss is False
    assert typhoon.stub is False
    assert typhoon.unpriced == 0
    # The sell side: the structure's floor ask.
    assert typhoon.sell_basis == "ask"
    assert typhoon.sell_price == 250_000_000
    assert typhoon.ask == 250_000_000
    # The build side: the cheapest walk's input bill plus install
    # (Tritanium at The Forge's 2.5 — ME 10 on the owned BPO), well
    # under the ask, so the cost-up markup is real and positive.
    assert typhoon.build_cost_per is not None
    assert typhoon.build_cost_per < 100_000_000
    assert typhoon.profit_per == typhoon.sell_price - typhoon.build_cost_per
    assert typhoon.markup == pytest.approx(
        typhoon.profit_per / typhoon.build_cost_per * 100
    )
    assert typhoon.markup > 100
    # The liquidity columns: 30 candles × 50 units at 240M average.
    assert typhoon.volume_units == 1500
    assert typhoon.volume_isk == pytest.approx(1500 * 240_000_000)
    assert typhoon.avg_price == pytest.approx(240_000_000)
    assert typhoon.per_day == pytest.approx(50.0)
    # The saturation: 10 units of book depth over the 50/day pace.
    assert typhoon.book_qty == 10
    assert typhoon.days_of_supply == pytest.approx(0.2, rel=1e-6)
    # The Plan chip's sizing: the 3-day pace (50/day × 3).
    assert typhoon.plan_qty == 150
    # The Charon never renders: its blueprint gap keeps it behind the
    # toggle (a near-miss, counted).
    assert not any(row.type_id == CHARON for row in scan.rows)
    assert scan.near_misses_hidden >= 1


async def test_scan_avg_basis_when_the_book_is_empty(chain_db):  # noqa: F811
    """No ask at the target: the 30-day average prices the sell side
    (an empty book with flowing demand is a listing gap, the basis
    marked), and the saturation reads zero — nothing listed."""
    hubs = await seed_world(chain_db, typhoon_ask=False)
    target = next(row for row in hubs if row.kind == "structure")
    scan = await opportunity_scan(db=chain_db, target=target, buy_hubs=hubs)
    typhoon = next(row for row in scan.rows if row.type_id == TYPHOON)
    assert typhoon.sell_basis == "avg"
    assert typhoon.sell_price == pytest.approx(240_000_000)
    assert typhoon.ask is None
    assert typhoon.book_qty == 0
    assert typhoon.days_of_supply == 0.0
    assert typhoon.markup > 100  # the average still clears the inputs


async def test_scan_near_misses_behind_the_toggle(chain_db):  # noqa: F811
    """The toggle's rows: the Charon (a blueprint-only gap) renders
    flagged with its gap counts, priced exactly like the producible
    set — a training decision made visible, never silently mixed."""
    hubs = await seed_world(chain_db)
    target = next(row for row in hubs if row.kind == "structure")
    scan = await opportunity_scan(
        db=chain_db, target=target, buy_hubs=hubs, include_near_misses=True
    )
    assert scan.near_misses_hidden == 0
    charon = next(row for row in scan.rows if row.type_id == CHARON)
    assert charon.near_miss is True
    assert charon.blueprint_gaps >= 1
    assert charon.skill_gaps == 0
    # The Charon's bill is the fixture's placeholder (no materials
    # rows) — the stub flag, never a buildable return.
    assert charon.stub is True
    # The producible set still leads without the flag.
    typhoon = next(row for row in scan.rows if row.type_id == TYPHOON)
    assert typhoon.near_miss is False


async def test_scan_flags_the_bpc_run_shortfall(chain_db):  # noqa: F811
    """The run shortfall at the Plan chip's own count (the owner's ask,
    2026-12-25): the Typhoon's CPG pool — 11 copy runs — cannot cover
    the runs ×150 needs, so the row carries the plan-time runs-short
    vocabulary (the binding blueprint named, pool vs needed) with
    nothing achievable now (the pool covers no whole pace). The
    Charon's missing blueprint keeps its row out of the story — the
    run question is moot behind a gap."""
    hubs = await seed_world(chain_db)
    target = next(row for row in hubs if row.kind == "structure")
    scan = await opportunity_scan(db=chain_db, target=target, buy_hubs=hubs)
    typhoon = next(row for row in scan.rows if row.type_id == TYPHOON)
    assert typhoon.runs_short is not None
    assert typhoon.runs_short.binding_name == "Capital Power Generator Blueprint"
    assert typhoon.runs_short.pool == 11  # 5 + 6 — the BPC-only pool
    # At least one CPG run per Typhoon run (3 per run, ≥45 demanded
    # after ME and rigs) — the need dwarfs the pool.
    assert typhoon.runs_short.needed >= 1500
    assert typhoon.runs_short.short_count == 1
    assert typhoon.runs_short.qty_now == 0
    # The blueprint-gap near-miss never carries the run story.
    near = await opportunity_scan(
        db=chain_db, target=target, buy_hubs=hubs, include_near_misses=True
    )
    charon = next(row for row in near.rows if row.type_id == CHARON)
    assert charon.runs_short is None


async def test_scan_computes_the_achievable_now_count(chain_db):  # noqa: F811
    """The now-vs-ideal fork (the owner's ask): on a clean single-node
    chain the achievable count is exactly the pool's runs × products
    per run — #187's max-target arithmetic — verified against the walk;
    and the Typhoon's deeper chain, drawing the same 1-run fuel pool,
    runs short on two blueprint types at once (CPG and the fuel it
    builds), the min across pools binding at zero with CPG named."""
    hubs = await seed_world(chain_db)
    await _fuel_bpo_for_copies(chain_db)
    target = next(row for row in hubs if row.kind == "structure")
    scan = await opportunity_scan(db=chain_db, target=target, buy_hubs=hubs)
    fuel = next(row for row in scan.rows if row.type_id == FUEL)
    assert fuel.plan_qty == 1200  # 400/day over the 3-day horizon
    assert fuel.runs_short is not None
    assert fuel.runs_short.binding_name == "Test Fuel Block Blueprint"
    assert fuel.runs_short.pool == 1  # the spent copy sums nothing
    assert fuel.runs_short.needed == 30  # ceil(1,200 ÷ 40 per run)
    assert fuel.runs_short.short_count == 1
    assert fuel.runs_short.qty_now == 40  # 1 run × 40 per run
    # The Typhoon draws the same fuel pool — its chain needs 2 fuel
    # runs (2 per carbide run, 24 carbide runs) beside CPG's 11 of
    # 2,360 — two short blueprint types, nothing achievable now, the
    # CPG binding (its achievable count is zero).
    typhoon = next(row for row in scan.rows if row.type_id == TYPHOON)
    assert typhoon.runs_short is not None
    assert typhoon.runs_short.short_count == 2
    assert typhoon.runs_short.binding_name == "Capital Power Generator Blueprint"
    assert typhoon.runs_short.qty_now == 0


async def test_scan_skips_the_untraded(chain_db):  # noqa: F811
    """The liquidity pre-filter is the screen's point: nothing traded
    at the target region in the window, nothing scanned — an empty
    result is a real state, never an error."""
    hubs = await seed_world(chain_db)
    target = next(row for row in hubs if row.kind == "structure")
    # Burn the candles: nothing traded at the region in the window.
    await chain_db.execute(
        delete(MarketHistory).where(MarketHistory.region_id == REGION)
    )
    await chain_db.commit()
    scan = await opportunity_scan(db=chain_db, target=target, buy_hubs=hubs)
    assert scan is not None
    assert scan.rows == []
    assert scan.near_misses_hidden == 0


async def test_scan_cache_reuses_within_the_window(chain_db):  # noqa: F811
    """The cached scan (owner direction 2026-12-24): one scan per
    (target, near toggle) per window — the view-side clicks reuse the
    result object instead of re-walking the books, and a different
    target key scans fresh."""
    from app import opportunities

    hubs = await seed_world(chain_db)
    target = next(row for row in hubs if row.kind == "structure")
    first = await opportunities.opportunity_scan_cached(
        db=chain_db, target=target, buy_hubs=hubs
    )
    second = await opportunities.opportunity_scan_cached(
        db=chain_db, target=target, buy_hubs=hubs
    )
    assert second is first  # the cached read, not a re-scan
    # The near-miss toggle is its own cache key.
    near = await opportunities.opportunity_scan_cached(
        db=chain_db, target=target, buy_hubs=hubs, include_near_misses=True
    )
    assert near is not first
    # A different target scans fresh.
    forge = next(row for row in hubs if row.region_id == FORGE)
    third = await opportunities.opportunity_scan_cached(
        db=chain_db, target=forge, buy_hubs=hubs
    )
    assert third is not first
    # The age reads against the compute clock.
    assert opportunities.scan_cache_age_seconds(first) >= 0


@respx.mock
async def test_opportunities_page_renders_the_scan_and_controls(client, chain_db):  # noqa: F811
    """The route: the structure-first default target, the table with
    its sortable headers (markup desc the opening read), the Plan
    chip's deep link at the 3-day pace, and the controls — the near
    toggle, the markup floor, the target chips — each carrying the
    others' state."""
    await _login(client)
    await seed_world(chain_db)
    response = await client.get("/markets/opportunities")
    assert response.status_code == 200
    page = response.text
    # The nav owns the page; the structure target is the default.
    assert 'href="/markets/opportunities"' in page
    assert "Amamake - Test Market" in page
    assert "Typhoon" in page
    # The default sort: markup desc, the arrow on the header.
    assert 'aria-sort="descending"' in page
    assert "sort=profit" in page  # the headers carry their sort links
    # The Plan chip deep-links at the market's 3-day pace (150).
    assert 'href="/planner?target=644&amp;qty=150"' in page
    # The rendering standard (#495): the scan region opts into the
    # in-place swap (the overlay + locked inputs ride every control
    # click), and the Plan chip navigates for real — the planner
    # binds its own scripts.
    assert 'data-swap-nav id="opportunities-scan"' in page
    assert 'data-no-swap href="/planner?target=644' in page
    # The cache's freshness story rides the summary.
    assert "scanned" in page
    assert "cached per target" in page
    # The row's columns: the ask basis and the saturation read.
    assert "250,000,000.00" in page
    assert "0.2" in page  # 10 units of depth at 50/day
    # The near-miss toggle counts the Charon behind its link.
    assert "Hidden" in page
    assert "near=1" in page
    # The markup floor chips.
    assert "≥ 25%" in page
    assert "floor=25" in page
    # The blueprint slice chips (any / owned / missing).
    assert ">owned</a>" in page
    assert "bp=missing" in page

    # The near toggle's page: the Charon renders flagged.
    near_page = (
        await client.get("/markets/opportunities", params={"near": "1"})
    ).text
    assert "Charon" in near_page
    assert "near-miss" in near_page
    # The floor filters: at ≥1000% nothing clears but the top rows...
    # at an absurd floor, the Typhoon drops and the empty state reads.
    floored = (
        await client.get(
            "/markets/opportunities", params={"floor": "100000"}
        )
    ).text
    assert "No candidates clear the current filters" in floored

    # A region target re-scans: the Forge prices the sell side at its
    # own book (no Typhoon ask seeded there — the average basis).
    forge = next(
        row for row in await hub_rows(chain_db) if row.region_id == FORGE
    )
    region_page = (
        await client.get(
            "/markets/opportunities", params={"mkt": str(forge.id)}
        )
    ).text
    assert "(avg)" in region_page


@respx.mock
async def test_opportunities_blueprint_slice_filters_the_rows(client, chain_db):  # noqa: F811
    """The blueprint slice (the owner's filter ask, 2026-12-25):
    `missing` keeps the Charon — the blueprint-gap near-miss — and
    drops the Typhoon, the near-miss rows implied (no separate toggle
    click; the toggle reads Shown); `owned` keeps the Typhoon and drops
    the Charon; garbage drops silently (the floor's rule); and the
    chips carry the other controls' state — the floor rides the slice's
    links, the slice rides the floor's, and the toggle's off link
    clears the slice with it (its rows are the near-misses)."""
    await _login(client)
    await seed_world(chain_db)
    # bp=missing alone: the slice implies the near-miss rows — the
    # Charon renders flagged, the Typhoon drops, the toggle reads
    # Shown, and its off link strips the slice (keeping it would
    # render an empty table: a no-op click).
    missing = (
        await client.get("/markets/opportunities", params={"bp": "missing"})
    ).text
    assert "Charon" in missing
    assert "Typhoon" not in missing
    assert "near-miss" in missing
    toggle = re.search(r'href="([^"]+)"[^>]*>Shown</a>', missing)
    assert toggle is not None
    assert "bp=" not in toggle.group(1)
    # bp=owned: the Typhoon renders and the Charon drops — the slice,
    # not the toggle, deciding; the toggle still reads Shown.
    owned = (
        await client.get("/markets/opportunities", params={"bp": "owned"})
    ).text
    assert "Typhoon" in owned
    assert "Charon" not in owned
    assert ">Shown</a>" in owned
    # Garbage drops silently: the default producible-only view.
    garbage = (
        await client.get("/markets/opportunities", params={"bp": "banana"})
    ).text
    assert "Typhoon" in garbage
    assert "Charon" not in garbage
    # The chips carry the other controls' state: the floor rides the
    # owned chip's link, and the slice rides the floor's chips.
    floored = (
        await client.get(
            "/markets/opportunities", params={"bp": "missing", "floor": "25"}
        )
    ).text
    owned_chip = re.search(r'href="([^"]+)"[^>]*>owned</a>', floored)
    assert owned_chip is not None
    assert "floor=25" in owned_chip.group(1)
    floor_chip = re.search(
        r'href="([^"]*floor=25[^"]*)"[^>]*>≥ 25%</a>', floored
    )
    assert floor_chip is not None
    assert "bp=missing" in floor_chip.group(1)
    # The any chip clears the slice without implying the near-miss
    # rows: its link drops bp, and the default view returns.
    any_chip = re.search(r'href="([^"]+)"[^>]*>any</a>', missing)
    assert any_chip is not None
    cleared = (await client.get(any_chip.group(1))).text
    assert "Typhoon" in cleared
    assert "Charon" not in cleared
    # An explicit near=1 rides the any chip (the toggle the user set
    # survives clearing the slice).
    near_sliced = (
        await client.get(
            "/markets/opportunities", params={"near": "1", "bp": "owned"}
        )
    ).text
    any_keeps_near = re.search(r'href="([^"]+)"[^>]*>any</a>', near_sliced)
    assert any_keeps_near is not None
    assert "near=1" in any_keeps_near.group(1)


@respx.mock
async def test_opportunities_plan_chips_now_and_ideal(client, chain_db):  # noqa: F811
    """The Plan cell's fork (the owner's ask, 2026-12-25): the
    run-short row carries the achievable count's chip first — Plan
    ×40 now, what the pool's BPC runs actually cover — beside the
    pace's — Plan ×1,200 ideal, the acquisition story covering the
    rest — and the Product cell badges the binding pool-vs-needed in
    the plan-time runs-short vocabulary (the Typhoon's two-type
    shortfall named in its badge)."""
    await _login(client)
    await seed_world(chain_db)
    await _fuel_bpo_for_copies(chain_db)
    page = (await client.get("/markets/opportunities")).text
    # The now chip loads the planner at the achievable count.
    assert 'href="/planner?target=4100&amp;qty=40"' in page
    assert "Plan ×40 now" in page
    # The ideal chip keeps the pace and names its posture.
    assert 'href="/planner?target=4100&amp;qty=1200"' in page
    assert "Plan ×1,200 ideal" in page
    # The badge: the binding pool vs needed, the plan-time wording —
    # the fuel row's own chain, and the Typhoon's two-type shortfall.
    assert "1/30 runs" in page
    assert "2 blueprint types run short" in page
    # The now chip precedes the ideal chip (the actionable read first).
    assert page.index("Plan ×40 now") < page.index("Plan ×1,200 ideal")
    # The Typhoon row: short with nothing achievable — the pace chip
    # alone, unmarked, the badge carrying the story.
    assert 'href="/planner?target=644&amp;qty=150"' in page
    assert 'href="/planner?target=644&amp;qty=' not in page.replace(
        'href="/planner?target=644&amp;qty=150"', ""
    )


@respx.mock
async def test_opportunities_train_chip_on_skill_only_near_misses(client, chain_db):  # noqa: F811
    """The training chip (the owner's ask, 2026-12-25): the skill-only
    near-miss — every chain blueprint held, the gap training alone —
    carries M13's deep-link beside the Plan chip; the blueprint-gap
    near-miss never does (training alone does not unblock it)."""
    await _login(client)
    await seed_world(chain_db, grant_reaction=False)
    page = (
        await client.get("/markets/opportunities", params={"near": "1"})
    ).text
    # The Typhoon: skill-capped only — the chip deep-links the planner.
    assert 'href="/training?target=644"' in page
    assert page.count("Train →") == 1  # the Charon (blueprint gap) carries none
    # The Plan chip still loads the pace beside it.
    assert 'href="/planner?target=644&amp;qty=150"' in page


@respx.mock
async def test_opportunities_t2_owned_requires_the_invention_source(client, chain_db):  # noqa: F811
    """The invention source in the owned slice (the owner's ask,
    2026-12-25): the Panther — invented from the Typhoon Blueprint —
    reads owned while the source BPO is held: a skill-only near-miss
    (the science skills gate, the Train chip the remediation) that the
    owned slice keeps and the missing slice drops."""
    await _login(client)
    await seed_world(chain_db)
    await seed_panther_sde(chain_db)
    chain_db.add_all(
        [
            candle(PANTHER, utc_now().date() - timedelta(days=i), 5, average=90_000_000)
            for i in range(3)
        ]
    )
    await chain_db.commit()
    page = (
        await client.get("/markets/opportunities", params={"near": "1"})
    ).text
    assert "Panther" in page
    # The skill-only near-miss: the three invention science-skill gaps,
    # no blueprint gap, the Train chip beside the pace.
    assert "3 skill gaps and 0 blueprint gaps" in page
    assert 'href="/training?target=22440"' in page
    assert page.count("Train →") == 1
    # The owned slice keeps the T2 item — its source is held.
    owned = (
        await client.get("/markets/opportunities", params={"bp": "owned"})
    ).text
    assert "Panther" in owned
    missing = (
        await client.get("/markets/opportunities", params={"bp": "missing"})
    ).text
    assert "Panther" not in missing


@respx.mock
async def test_opportunities_t2_missing_source_is_a_blueprint_gap(client, chain_db):  # noqa: F811
    """The source gate (the owner's ask, 2026-12-25): the Typhoon BPO
    deleted, the Panther's invention has nothing to consume — the
    SOURCE itself reads as the blueprint gap (one MERGED row: it
    blocks both the Typhoon node and the invention), the item lands in
    the missing slice, and the Train chip never renders (training
    alone does not unlock it)."""
    await _login(client)
    await seed_world(chain_db)
    await seed_panther_sde(chain_db)
    chain_db.add_all(
        [
            candle(PANTHER, utc_now().date() - timedelta(days=i), 5, average=90_000_000)
            for i in range(3)
        ]
    )
    await chain_db.execute(
        delete(Blueprint).where(Blueprint.type_id == TYPHOON_BP)
    )
    await chain_db.commit()
    # Engine: the merged single gap on the source, the science skills
    # still gating, the run question moot behind the gap.
    hubs = [row for row in await hub_rows(chain_db) if row.enabled]
    target = next(row for row in hubs if row.kind == "structure")
    scan = await opportunity_scan(
        db=chain_db, target=target, buy_hubs=hubs, include_near_misses=True
    )
    panther = next(row for row in scan.rows if row.type_id == PANTHER)
    assert panther.near_miss is True
    assert panther.skill_gaps == 3  # the invention science skills
    assert panther.blueprint_gaps == 1  # the merged source row, never two
    assert panther.runs_short is None  # moot behind the gap
    # Route: the missing slice keeps the Panther, the owned drops it,
    # and no Train chip renders anywhere.
    missing = (
        await client.get("/markets/opportunities", params={"bp": "missing"})
    ).text
    assert "Panther" in missing
    assert "3 skill gaps and 1 blueprint gap" in missing
    assert "Train →" not in missing
    owned = (
        await client.get("/markets/opportunities", params={"bp": "owned"})
    ).text
    assert "Panther" not in owned


@respx.mock
async def test_opportunities_page_requires_auth(client):  # noqa: F811
    response = await client.get("/markets/opportunities", follow_redirects=False)
    assert response.status_code == 302


def test_net_claimed_runs_keeps_originals_and_surplus():
    """#552's pure netting: an original always survives (never claimed);
    a BPC type survives its surplus (runs beyond the spoken-for count);
    a fully-claimed set reads unusable — the campaigns in flight are
    building it, not a new-build opportunity. No claims reads the raw
    set."""
    from app.industry import net_claimed_runs

    runs = {100: -1, 200: 30, 300: 5, 400: 0}
    claims = {200: 30, 300: 6}
    # Original 100 survives; 200 fully claimed drops; 300 short drops;
    # 400 unclaimed but zero-run stays out (the caller's own filter).
    assert net_claimed_runs(runs, claims) == {100}
    # Partially claimed survives.
    assert 200 in net_claimed_runs(runs, {200: 29})
    # No claims: the raw set (originals and all).
    assert net_claimed_runs(runs, None) == set(runs)


@respx.mock
async def test_claimed_blueprints_leave_the_opportunity_pool(chain_db):  # noqa: F811
    """#552 (the owner's rule): the ACTIVE/APPROVED campaigns'
    spoken-for BPC runs net off the opportunity pool — a fully-claimed
    BPC set flips its candidate to a blueprint-gap near-miss (hidden
    behind the toggle by default, the missing slice's own), while a
    BPO-backed type stays producible (an original always builds
    more). The claim releases the moment the plan leaves the working
    statuses."""
    from tests.test_plans_correlation import _export as _export_plan

    hubs = await seed_world(chain_db)
    target = next(row for row in hubs if row.kind == "structure")
    # A campaign in flight over the golden chain: its export claims
    # the fuel blueprint's whole demand.
    plan = await _export_plan(chain_db)
    plan.status = "active"
    await chain_db.commit()
    fuel_node = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(
                    BuildPlanNode.plan_id == plan.id,
                    BuildPlanNode.type_id == FUEL,
                )
            )
        )
        .scalars()
        .one()
    )
    demand = fuel_node.bp_demand_runs or fuel_node.runs
    # The fuel blueprint's pool: a BPC with EXACTLY the demanded runs
    # (the BPO spent — the runs-short fixture's own swap shape).
    await chain_db.execute(delete(Blueprint).where(Blueprint.type_id == FUEL_BP))
    chain_db.add_all(
        [
            Blueprint(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=3101,
                type_id=FUEL_BP,
                location_id=60003743,
                location_flag="CorpSAG2",
                quantity=1,
                runs=demand,
                material_efficiency=0,
                time_efficiency=0,
            ),
        ]
    )
    await chain_db.commit()

    from app.opportunities import claimed_blueprint_runs

    claims = await claimed_blueprint_runs(chain_db)
    assert claims.get(FUEL_BP) == demand  # the campaign's whole demand

    # The scan: the Typhoon reads a blueprint gap — hidden behind the
    # toggle by default.
    scan = await opportunity_scan(db=chain_db, target=target, buy_hubs=hubs)
    assert not [row for row in scan.rows if row.type_id == TYPHOON]
    assert scan.near_misses_hidden >= 1
    near = await opportunity_scan(
        db=chain_db, target=target, buy_hubs=hubs, include_near_misses=True
    )
    typhoon = next(row for row in near.rows if row.type_id == TYPHOON)
    assert typhoon.near_miss is True
    assert typhoon.blueprint_gaps >= 1

    # The plan leaves the working statuses: the claim releases, and
    # the opportunity returns.
    plan.status = "sales"
    await chain_db.commit()
    back = await opportunity_scan(db=chain_db, target=target, buy_hubs=hubs)
    typhoon_back = next(row for row in back.rows if row.type_id == TYPHOON)
    assert typhoon_back.near_miss is False
