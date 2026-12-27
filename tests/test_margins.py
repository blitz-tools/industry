"""Margin batch tests (M12 slice 5): the catalog-scale pricing behind
the Capability surface's Est. margin ranking.

The definitions of record (settled with the owner 2026-12-03):

- **One run of the target's blueprint** — every target prices at
  exactly one run of its own blueprint (units = its products per run),
  the output count explicit; the chain below keeps the resolver's real
  per-blueprint run rounding (the 8-needed-at-3/run component runs 3
  times, surplus and all — never a blanket 1-PPR assumption).
- **Agreement with the M10 Market panel** — the acceptance anchor: the
  batch's margin for a target equals chain_plan_economics at the same
  target, count (units = ppr), market, and basis, because both flow
  through the same chain semantics and the same pure quote walk. That
  equality is also the run-count validation: the numbers can only
  match if every node's runs, adjusted demands, and install match the
  planner's own resolution.
- **Degrade** — None with an unpriced count (the install-cost
  convention): a target with no ask at the hub, a demand type with no
  book, or a degraded install never shows a guessed margin.
"""

from datetime import datetime

import pytest

from app.analysis import chain_plan_economics
from app.facilities import default_facilities
from app.margins import catalog_margins
from app.markets import CostBasis, HubRow
from app.models import MarketOrder
from app.planner import build_chain_catalog, chain_plan
from tests.test_planner_chain import (  # noqa: F401  (fixtures/helpers)
    CARBIDE,
    CPG,
    FUEL,
    ICE,
    TRITANIUM,
    TYPHOON,
    chain_db,
)
from tests.test_planner_plan import planner_db  # noqa: F401  (fixture)

FORGE = 10000002  # The Forge — the enabled seed hub


def _hub() -> HubRow:
    """The Forge as the page's market state shapes it."""
    return HubRow(
        id=1,
        kind="region",
        name="The Forge",
        region_id=FORGE,
        location_id=None,
        enabled=True,
        is_seed=True,
        hub_system="Jita",
        system_name=None,
    )


def _order(order_id, type_id, price, volume, buy=False):
    return MarketOrder(
        order_id=order_id,
        region_id=FORGE,
        type_id=type_id,
        system_id=30000142,
        location_id=60003760,
        is_buy_order=buy,
        price=price,
        volume_remain=volume,
        volume_total=volume,
        min_volume=1,
        range="region",
        issued=datetime(2026, 12, 1, 12, 0),
        duration=90,
    )


def _seed_book(db, *, cpg_book=True):
    """A Forge book covering the miniature chain's every priced side:
    the raws (Tritanium, ice), the buildables (CPG, carbide, fuel),
    and the targets' asks — plus a bid side for the basis modes.
    `cpg_book=False` leaves CPG with no ask, so its verdict cannot buy
    and the verdict-following walk prices the deep chain (carbide →
    fuel → ice) instead of cutting the subtree."""
    orders = [
        _order(101, TRITANIUM, 2.5, 1_000_000_000),
        _order(102, TRITANIUM, 2.7, 500_000_000),
        _order(104, CARBIDE, 20.0, 1_000_000),
        _order(105, FUEL, 2.0, 1_000_000),
        _order(106, ICE, 0.5, 1_000_000),
        _order(107, TYPHOON, 240_000_000, 100),
        # The bid side (the split and filed-order bases).
        _order(108, TRITANIUM, 2.2, 1_000_000, buy=True),
        _order(109, CPG, 80.0, 1_000, buy=True),
    ]
    if cpg_book:
        orders.append(_order(103, CPG, 100.0, 10_000))
    db.add_all(orders)


async def _margins(db, product_ids, *, basis=None):
    catalog = await build_chain_catalog(db, product_ids)
    assert catalog is not None
    return await catalog_margins(
        db,
        catalog=catalog,
        product_ids=product_ids,
        hub=_hub(),
        basis=basis,
    )


# --- The acceptance anchor: the two surfaces agree ------------------------------


async def test_margin_agrees_with_the_plan_panel(chain_db):  # noqa: F811 (fixture)
    """THE anchor: the batch's Typhoon margin (one run — ppr 1) equals
    chain_plan_economics for the calculated page at units=1, the same
    hub and the ask basis. The equality is only reachable when every
    node's runs, ME-adjusted demands, install, and walked quotes match
    the planner's own resolution — it validates the whole pipeline."""
    _seed_book(chain_db)
    await chain_db.commit()
    margins = await _margins(chain_db, [TYPHOON])
    assert TYPHOON in margins

    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=1,  # one run of the target — its products per run
        facilities=await default_facilities(chain_db),
    )
    assert plan is not None
    economics = await chain_plan_economics(chain_db, plan, _hub())
    assert economics is not None
    assert economics.margin_percent is not None

    outcome = margins[TYPHOON]
    assert outcome.output_count == 1  # the Typhoon's products per run
    assert outcome.unpriced == 0
    assert outcome.margin_percent == pytest.approx(economics.margin_percent)


async def test_margin_output_count_is_the_targets_ppr(chain_db):  # noqa: F811 (fixture)
    """A 3/run component as the TARGET prices one run of its own
    blueprint — the output count reads 3 and the margin equals the
    plan panel at units=3 (never a 1-unit understatement)."""
    _seed_book(chain_db)
    await chain_db.commit()
    margins = await _margins(chain_db, [CPG])
    outcome = margins[CPG]
    assert outcome.output_count == 3  # the CPG blueprint's 3/run

    plan = await chain_plan(
        chain_db,
        target_type_id=CPG,
        units=3,
        facilities=await default_facilities(chain_db),
    )
    economics = await chain_plan_economics(chain_db, plan, _hub())
    assert economics is not None
    assert outcome.margin_percent == pytest.approx(economics.margin_percent)


async def test_margin_run_counts_round_per_blueprint(chain_db):  # noqa: F811 (fixture)
    """The owner's validation direction: the chain the margin prices
    carries accurate per-blueprint run counts — every buildable node's
    runs are exactly ⌈its demanded units ÷ its own products per run⌉
    (the 8-at-3/run residue shape), never a blanket 1-PPR assumption.
    Asserted on the plan chain the margin equals (the agreement
    test pins the equality), at one run of the Typhoon."""
    _seed_book(chain_db)
    await chain_db.commit()
    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=1,
        facilities=await default_facilities(chain_db),
    )
    chain = plan.chain
    assert chain.target_node.runs == 1  # one run of the target

    headers = await build_chain_catalog(chain_db, [TYPHOON])
    ppr = {
        type_id: header.products_per_run
        for type_id, header in headers.headers.items()
    }
    import math

    for node in chain.buildable_nodes:
        assert node.runs == math.ceil(node.qty / ppr[node.type_id]), (
            f"node {node.type_id}: {node.runs} runs for qty {node.qty}"
            f" at {ppr[node.type_id]}/run"
        )
        # The residue is real but minimal: the runs cover the need,
        # one fewer run would not.
        assert node.runs * ppr[node.type_id] >= node.qty
        assert (node.runs - 1) * ppr[node.type_id] < node.qty


async def test_margin_agrees_at_the_split_basis(chain_db):  # noqa: F811 (fixture)
    """The basis threads through the batch exactly as through the
    panel: the split basis re-prices every buy side at the midpoint of
    the hub's top bid and floor ask, and the two surfaces still
    agree."""
    _seed_book(chain_db)
    await chain_db.commit()
    basis = CostBasis(mode="split")
    margins = await _margins(chain_db, [TYPHOON], basis=basis)

    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=1,
        facilities=await default_facilities(chain_db),
    )
    economics = await chain_plan_economics(chain_db, plan, _hub(), basis=basis)
    assert economics is not None
    assert margins[TYPHOON].margin_percent == pytest.approx(
        economics.margin_percent
    )
    # The split actually re-priced: cheaper inputs than the ask walk.
    ask_margins = await _margins(chain_db, [TYPHOON])
    assert margins[TYPHOON].margin_percent > ask_margins[TYPHOON].margin_percent


async def test_sell_side_only_stub_flag(chain_db):  # noqa: F811 (fixture)
    """The special-edition shape (owner review 2026-12-03): a blueprint
    whose mirror bill is empty or a 1-unit placeholder prices a
    sell-side-only margin — flagged as a stub so it renders as what it
    is (not realistically buildable), never as a buildable return. A
    real tiny bill at a collector price (the faction-shuttle shape) is
    NOT a stub — the bill and the margin are real — and neither is a
    normal target."""
    from sqlalchemy import text

    _seed_book(chain_db)
    # An event hull with NO bill at all, one with the 1-Tritanium
    # placeholder bill (the Gnosis shape), and a faction shuttle with
    # a real small bill at a collector price — all with Forge asks.
    specs = [
        (31041, "Pad Event Hull", None),  # no bill
        (31042, "Pad Placeholder Hull", 1),  # the 1× Tritanium stub
        (31043, "Pad Faction Shuttle", 2778),  # a real shuttle bill
    ]
    for index, (type_id, name, trit_qty) in enumerate(specs):
        bp_id = 52000 + index
        await chain_db.execute(
            text(f"INSERT INTO sde_invTypes (typeID, typeName, volume,"
                 f" packagedVolume, groupID, published) VALUES"
                 f" ({type_id}, '{name}', 1.0, 1.0, 26, 1)")
        )
        await chain_db.execute(
            text(f"INSERT INTO sde_industryBlueprints VALUES ({bp_id}, 10)")
        )
        await chain_db.execute(
            text(f"INSERT INTO sde_industryActivity VALUES ({bp_id}, 1, 600)")
        )
        await chain_db.execute(
            text(f"INSERT INTO sde_industryActivityProducts VALUES"
                 f" ({bp_id}, 1, {type_id}, 1)")
        )
        if trit_qty:
            await chain_db.execute(
                text(f"INSERT INTO sde_industryActivityMaterials VALUES"
                     f" ({bp_id}, 1, 34, {trit_qty})")
            )
    chain_db.add_all(
        [
            _order(301, 31041, 1_000_000.0, 10),
            _order(302, 31042, 1_000_000.0, 10),
            # The collector price: a real 2,778-Tritanium bill against
            # a 7M ask reads ~+99.9% — real arithmetic, not a stub.
            _order(303, 31043, 7_000_000.0, 10),
        ]
    )
    await chain_db.commit()

    margins = await _margins(chain_db, [TYPHOON, 31041, 31042, 31043])
    for stub_id in (31041, 31042):
        assert margins[stub_id].stub is True
        # The sell side alone: ~100% (the placeholder hull carries the
        # 1-Tritanium bill's few ISK, so just under, never over).
        assert margins[stub_id].margin_percent > 99.9
    # The faction shuttle: a real bill at a collector price — high but
    # honest, and never flagged.
    assert margins[31043].stub is False
    assert margins[31043].margin_percent > 99.0
    # A real-bill target never flags.
    assert margins[TYPHOON].stub is False


# --- The degrade convention ------------------------------------------------------


async def test_margin_degrades_without_target_ask(chain_db):  # noqa: F811 (fixture)
    """No ask for the target at the hub: the margin is None with the
    unpriced count — never a guessed number (a sell side missing is
    the whole readout missing)."""
    # The book covers every INPUT side but not the Typhoon's ask.
    chain_db.add_all(
        [
            _order(201, TRITANIUM, 2.5, 1_000_000_000),
            _order(202, CPG, 100.0, 10_000),
            _order(203, CARBIDE, 20.0, 1_000_000),
            _order(204, FUEL, 2.0, 1_000_000),
            _order(205, ICE, 0.5, 1_000_000),
        ]
    )
    await chain_db.commit()
    margins = await _margins(chain_db, [TYPHOON])
    outcome = margins[TYPHOON]
    assert outcome.margin_percent is None
    assert outcome.unpriced >= 1


async def test_margin_degrades_without_input_book(chain_db):  # noqa: F811 (fixture)
    """A demand type with no book at the hub degrades the margin with
    its count — the input side never guesses. CPG carries no ask so its
    verdict cannot buy: the walk prices the deep chain the ice feeds."""
    _seed_book(chain_db, cpg_book=False)
    # Ice has no book either: the fuel node's input side is unpriceable.
    from sqlalchemy import delete

    await chain_db.execute(
        delete(MarketOrder).where(MarketOrder.type_id == ICE)
    )
    await chain_db.commit()
    margins = await _margins(chain_db, [TYPHOON])
    outcome = margins[TYPHOON]
    assert outcome.margin_percent is None
    assert outcome.unpriced >= 1


async def test_margin_degrades_without_install_prices(chain_db):  # noqa: F811 (fixture)
    """A node whose install inputs carry no synced adjusted price
    degrades the margin (the install-cost convention) — the count
    surfaces it. The deep chain prices (no CPG book to buy), so the
    fuel node's install is on the walk."""
    _seed_book(chain_db, cpg_book=False)
    from app.models import MarketPrice

    await chain_db.execute(
        MarketPrice.__table__.delete().where(MarketPrice.type_id == ICE)
    )
    await chain_db.commit()
    margins = await _margins(chain_db, [TYPHOON])
    outcome = margins[TYPHOON]
    assert outcome.margin_percent is None
    assert outcome.unpriced >= 1


async def test_margin_agrees_at_the_split_buy_market(chain_db):  # noqa: F811 (fixture)
    """Issue #189's agreement anchor: with a buy hub beside the sell
    hub, the batch's margin equals the calculated page's at the same
    split — inputs walked at the buy book, the target's ask at the
    sell book — and a genuinely cheaper buy book lifts the margin
    above the single-market walk."""
    _seed_book(chain_db)
    # Delve's book: every priced demand type of the miniature chain,
    # each cheaper than The Forge's — and no Typhoon ask, pinning that
    # the sell side stays at the sell hub. The HubRow is a detached
    # value object here (the batch and the panel both read books by
    # region id — the registry is never consulted), with an id distinct
    # from _hub()'s fictional 1 so the batch's split branch engages.
    delve_region = 10000016

    def _delve(order_id, type_id, price, volume):
        return MarketOrder(
            order_id=order_id, region_id=delve_region, type_id=type_id,
            system_id=30000030, location_id=60012595, is_buy_order=False,
            price=price, volume_remain=volume, volume_total=volume,
            min_volume=1, range="region",
            issued=datetime(2026, 12, 1, 12, 0), duration=90,
        )

    chain_db.add_all(
        [
            _delve(65001, TRITANIUM, 1.0, 1_000_000_000),
            _delve(65002, CARBIDE, 10.0, 1_000_000),
            _delve(65003, FUEL, 1.0, 1_000_000),
            _delve(65004, ICE, 0.25, 1_000_000),
            _delve(65005, CPG, 50.0, 10_000),
        ]
    )
    await chain_db.commit()
    buy_hub = HubRow(
        id=2,
        kind="region",
        name="Delve",
        region_id=delve_region,
        location_id=None,
        enabled=True,
        is_seed=False,
        hub_system=None,
        system_name=None,
    )
    catalog = await build_chain_catalog(chain_db, [TYPHOON])
    assert catalog is not None
    margins = await catalog_margins(
        db=chain_db,
        catalog=catalog,
        product_ids=[TYPHOON],
        hub=_hub(),
        buy_hub=buy_hub,
    )

    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=1,
        facilities=await default_facilities(chain_db),
    )
    economics = await chain_plan_economics(
        chain_db, plan, _hub(), buy_hub=buy_hub
    )
    assert economics is not None
    assert margins[TYPHOON].margin_percent == pytest.approx(
        economics.margin_percent
    )
    # The cheaper buy book lifted the margin over the single-market
    # walk (the sell side is shared).
    single = await _margins(chain_db, [TYPHOON])
    assert margins[TYPHOON].margin_percent > single[TYPHOON].margin_percent


async def test_blueprint_price_chips(chain_db):  # noqa: F811
    """#187's price companion (the remainder, 2026-12-26): the plan
    chips carry the default hub's estimated per-unit sell and the
    margin against the cheapest-ask input walk — batched in one
    catalog_margins pass over the page's chip products. The per-unit
    divides the run's output; the unpriced degrade keeps the honest
    absence; a hub of None skips the read entirely."""
    from app.industry import BlueprintRow, blueprint_plan_chips
    from app.margins import blueprint_price_chips

    _seed_book(chain_db)
    await chain_db.commit()
    row = BlueprintRow(
        item_id=1,
        type_id=4101,
        type_name="Test Fuel Block Blueprint",
        icon_kind="bp",
        material_efficiency=0,
        time_efficiency=0,
        runs=-1,
        location_name="A Station",
        location_flag="Hangar",
        owner_name="Test Pilot",
    )
    await blueprint_plan_chips(chain_db, [row])
    assert row.plan_chips
    await blueprint_price_chips(chain_db, [row], _hub())
    chip = row.plan_chips[0]
    assert chip["product_id"] == FUEL
    assert chip["price_hub"] == "The Forge"
    # The run's output: 40 fuel blocks per run at the 2.0 ask — the
    # per-unit is the ask itself.
    assert chip["price_per"] == 2.0
    assert chip["price_margin"] is not None  # this book's bill is deep
    assert chip["price_stub"] is False
    # The margin equals the batch's own outcome — the same read the
    # Est. margin ranking uses.
    outcomes = await _margins(chain_db, [FUEL])
    assert chip["price_margin"] == outcomes[FUEL].margin_percent

    # No hub: the companion skips, the chips keep their honest absence.
    other = BlueprintRow(
        item_id=2,
        type_id=4101,
        type_name="Test Fuel Block Blueprint",
        icon_kind="bp",
        material_efficiency=0,
        time_efficiency=0,
        runs=-1,
        location_name="A Station",
        location_flag="Hangar",
        owner_name="Test Pilot",
    )
    await blueprint_plan_chips(chain_db, [other])
    await blueprint_price_chips(chain_db, [other], None)
    assert "price_per" not in other.plan_chips[0]
