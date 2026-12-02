"""Market analysis tests (M10): the hub order-book reads (volume-
weighted buy quotes, ask floors, history percentiles) and the
build-vs-buy verdict math over the miniature chain. Read goldens are
hand-computed against seeded books; the economics goldens derive from
the chain fixture's pinned demands (test_planner_chain's goldens) at
hand-seeded prices."""

from datetime import date, datetime

import pytest

from app.analysis import chain_economics
from app.markets import (
    history_percentile_range,
    hub_ask_prices,
    hub_buy_quotes,
)
from app.models import MarketHistory, MarketOrder
from app.planner import chain_plan
from tests.test_planner_chain import (  # noqa: F401  (fixtures/helpers)
    CARBIDE,
    CPG,
    FUEL,
    ICE,
    TRITANIUM,
    TYPHOON,
    _facilities,
    _node,
    chain_db,
)
from tests.test_planner_plan import planner_db  # noqa: F401  (fixture)

FORGE = 10000002  # The Forge — the enabled seed hub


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


# --- The order-book reads -------------------------------------------------------


async def test_hub_buy_quotes_walk_the_book_to_the_need(chain_db):  # noqa: F811 (fixture)
    """The 2026-12-02 pin: a need is priced by walking the sell orders
    ascending until covered — a 12M Tritanium need pays 2.5 on the
    first 10M and 2.7 on the rest; a need inside the first order reads
    the floor; a need beyond the book's depth weights everything and
    flags short. Buy orders never count."""
    chain_db.add_all(
        [
            _order(1, TRITANIUM, 2.5, 10_000_000),
            _order(2, TRITANIUM, 2.7, 50_000_000),
            _order(3, TRITANIUM, 1.0, 50_000_000, buy=True),
            _order(4, CPG, 100.0, 1_000),
        ]
    )
    await chain_db.commit()

    quotes = await hub_buy_quotes(
        chain_db, FORGE, {TRITANIUM: 12_000_000, CPG: 5, 999: 1}
    )
    trit = quotes[TRITANIUM]
    assert trit.unit_price == pytest.approx(
        (2.5 * 10_000_000 + 2.7 * 2_000_000) / 12_000_000
    )
    assert trit.total == pytest.approx(2.5 * 10_000_000 + 2.7 * 2_000_000)
    assert trit.covered_volume == 12_000_000
    assert not trit.short

    small = await hub_buy_quotes(chain_db, FORGE, {TRITANIUM: 5_000_000})
    assert small[TRITANIUM].unit_price == pytest.approx(2.5)

    deep = await hub_buy_quotes(chain_db, FORGE, {CPG: 5_000})
    assert deep[CPG].short
    assert deep[CPG].covered_volume == 1_000
    assert deep[CPG].unit_price == pytest.approx(100.0)

    assert 999 not in quotes  # no book at the hub: absent, never guessed


async def test_hub_ask_prices_read_the_floor(chain_db):  # noqa: F811 (fixture)
    chain_db.add_all(
        [
            _order(11, TRITANIUM, 2.5, 10_000_000),
            _order(12, TRITANIUM, 2.7, 50_000_000),
            _order(13, TRITANIUM, 1.0, 50_000_000, buy=True),
        ]
    )
    await chain_db.commit()
    asks = await hub_ask_prices(chain_db, FORGE, [TRITANIUM, 999])
    assert asks[TRITANIUM] == pytest.approx(2.5)
    assert 999 not in asks


async def test_history_percentile_range_interpolates(chain_db):  # noqa: F811 (fixture)
    """Four daily candles (10, 20, 30, 40): the 5th percentile lands
    at position 0.15 (11.5) and the 95th at 2.85 (38.5) — the profit
    bracket's linear interpolation."""
    chain_db.add_all(
        [
            MarketHistory(
                region_id=FORGE,
                type_id=TYPHOON,
                date=day,
                average=value,
                highest=value + 1,
                lowest=value - 1,
                order_count=10,
                volume=100,
            )
            for day, value in zip(
                (date(2026, 11, 29), date(2026, 11, 30),
                 date(2026, 12, 1), date(2026, 12, 2)),
                (10.0, 20.0, 30.0, 40.0),
                strict=True,
            )
        ]
    )
    await chain_db.commit()
    assert await history_percentile_range(chain_db, FORGE, TYPHOON) == (
        pytest.approx(11.5),
        pytest.approx(38.5),
    )
    # Outside the window: nothing — the readout degrades to the point
    # estimate alone.
    assert await history_percentile_range(chain_db, FORGE, CPG) is None


# --- The verdict math ----------------------------------------------------------


async def test_chain_economics_verdicts_and_profit(chain_db):  # noqa: F811 (fixture)
    """The miniature at Typhoon ×10 against a seeded Forge book: the
    per-node verdicts compare adjusted build costs against buys, the
    input cost follows the verdicts with raw gaps measured against
    pool stock, and the profit reads the target's ask."""
    chain_db.add_all(
        [
            _order(101, TRITANIUM, 2.5, 10_000_000),
            _order(102, TRITANIUM, 2.7, 500_000_000),
            _order(103, CPG, 100.0, 10_000),
            _order(104, CARBIDE, 20.0, 1_000_000),
            _order(105, FUEL, 2.0, 1_000_000),
            _order(106, ICE, 0.5, 1_000_000),
            _order(107, TYPHOON, 240_000_000, 100),
        ]
    )
    await chain_db.commit()

    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
    )
    assert plan is not None
    # The fixture's pinned demands (test_planner_chain's goldens) —
    # the economics derives from these at the seeded prices.
    typhoon = _node(plan.chain, TYPHOON)
    trit_demand = next(
        d.required_qty for d in typhoon.demands if d.type_id == TRITANIUM
    )
    cpg_demand = next(d.required_qty for d in typhoon.demands if d.type_id == CPG)
    assert trit_demand == 68_571_360  # 8M × 10 × ME 10 × Azbel factors
    assert cpg_demand == 471

    demands = {node.type_id: node.qty for node in plan.chain.buildable_nodes}
    for row in plan.chain.raw_totals:
        demands[row.type_id] = row.qty
    quotes = await hub_buy_quotes(chain_db, FORGE, demands)
    (target_ask,) = (await hub_ask_prices(chain_db, FORGE, [TYPHOON])).values()
    on_hand = {row.type_id: row.on_hand or 0 for row in plan.chain.raw_totals}

    economics = chain_economics(
        plan.chain,
        quotes=quotes,
        on_hand=on_hand,
        target_ask=target_ask,
    )
    verdict_by_type = {v.type_id: v for v in economics.verdicts}

    # The target's verdict: building the Typhoon from minerals and CPG
    # against buying 10 at the ask.
    target = verdict_by_type[TYPHOON]
    assert target.buy_cost == pytest.approx(2_400_000_000)
    expected_build = (
        quotes[TRITANIUM].unit_price * trit_demand
        + quotes[CPG].unit_price * cpg_demand
        + typhoon.calc.install.total
    )
    assert target.build_cost == pytest.approx(expected_build)
    assert target.verdict == "build"  # ~186M against 2.4B
    assert target.savings_percent == pytest.approx(
        (expected_build - 2_400_000_000) / 2_400_000_000 * 100
    )

    # The raw gaps: Tritanium's chain need measured against the corp
    # pool's 2M (the fixture's stock), the gap priced at the weighted
    # unit — the walk's full-chain basis.
    (trit_gap,) = [g for g in economics.raw_gaps if g.type_id == TRITANIUM]
    assert trit_gap.on_hand == 2_000_000
    assert trit_gap.gap == trit_gap.need - 2_000_000
    assert trit_gap.unit_price == pytest.approx(quotes[TRITANIUM].unit_price)

    # The rolled-up readout: profit is exactly sell − input − install,
    # and every component is the verdict-following sum.
    assert economics.target_ask == pytest.approx(240_000_000)
    assert economics.sell_value == pytest.approx(2_400_000_000)
    assert economics.input_missing_types == 0
    assert economics.install_missing_nodes == 0
    assert economics.profit == pytest.approx(
        economics.sell_value - economics.input_cost - economics.install_cost
    )
    assert economics.margin_percent == pytest.approx(
        economics.profit / economics.sell_value * 100
    )
    # No history seeded: the bracket degrades to the point estimate.
    assert economics.profit_low is None and economics.profit_high is None


async def test_chain_economics_buy_verdict_cuts_the_subtree(chain_db):  # noqa: F811 (fixture)
    """A verdict-following input cost: with CPG priced cheap on the
    book (buy verdict), its reaction subtree never prices — the input
    cost counts the CPG buy and the Typhoon's own remaining demands,
    never the carbide/fuel/ice beneath a bought node."""
    chain_db.add_all(
        [
            _order(201, TRITANIUM, 2.5, 1_000_000_000),
            _order(202, CPG, 1.0, 10_000),  # cheap: buying wins
            _order(203, CARBIDE, 20.0, 1_000_000),
            _order(204, FUEL, 2.0, 1_000_000),
            _order(205, ICE, 0.5, 1_000_000),
            _order(206, TYPHOON, 240_000_000, 100),
        ]
    )
    await chain_db.commit()
    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
    )
    demands = {node.type_id: node.qty for node in plan.chain.buildable_nodes}
    for row in plan.chain.raw_totals:
        demands[row.type_id] = row.qty
    quotes = await hub_buy_quotes(chain_db, FORGE, demands)
    (target_ask,) = (await hub_ask_prices(chain_db, FORGE, [TYPHOON])).values()

    economics = chain_economics(
        plan.chain,
        quotes=quotes,
        on_hand={row.type_id: row.on_hand or 0 for row in plan.chain.raw_totals},
        target_ask=target_ask,
    )
    verdict_by_type = {v.type_id: v for v in economics.verdicts}
    assert verdict_by_type[CPG].verdict == "buy"

    # The bought CPG's inputs never enter the tally: Tritanium's
    # verdict-following need is the Typhoon node's own demand only,
    # and no carbide/fuel/ice raw gaps exist at all.
    typhoon = _node(plan.chain, TYPHOON)
    trit_demand = next(
        d.required_qty for d in typhoon.demands if d.type_id == TRITANIUM
    )
    (trit_gap,) = [g for g in economics.raw_gaps if g.type_id == TRITANIUM]
    assert trit_gap.need == trit_demand
    assert {g.type_id for g in economics.raw_gaps} == {TRITANIUM}

    # The input cost: the Tritanium gap (2M stock) + the bought CPG
    # quantity at its unit price.
    cpg_verdict = verdict_by_type[CPG]
    assert economics.input_cost == pytest.approx(
        2.5 * trit_gap.gap + cpg_verdict.buy_cost
    )


async def test_chain_economics_degrades_on_missing_prices(chain_db):  # noqa: F811 (fixture)
    """A type with no book at the hub: its verdict side reads None and
    the plan's input cost degrades with a counter — never a guessed
    number (the install-cost convention)."""
    chain_db.add_all(
        [
            _order(301, TRITANIUM, 2.5, 1_000_000_000),
            # CPG has NO order at the hub.
            _order(302, TYPHOON, 240_000_000, 100),
        ]
    )
    await chain_db.commit()
    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
    )
    demands = {node.type_id: node.qty for node in plan.chain.buildable_nodes}
    for row in plan.chain.raw_totals:
        demands[row.type_id] = row.qty
    quotes = await hub_buy_quotes(chain_db, FORGE, demands)
    economics = chain_economics(
        plan.chain,
        quotes=quotes,
        on_hand={row.type_id: row.on_hand or 0 for row in plan.chain.raw_totals},
        target_ask=240_000_000.0,
    )
    verdict_by_type = {v.type_id: v for v in economics.verdicts}
    assert verdict_by_type[CPG].build_cost is None  # unpriced input
    assert verdict_by_type[CPG].verdict is None
    assert economics.input_cost is None
    assert economics.input_missing_types > 0
    assert economics.profit is None


async def test_structure_market_quotes_read_the_location_book(chain_db):  # noqa: F811
    """A player market's book: rows with region NULL scoped to the
    structure's location — the Amamake crash regression (the `and`
    between SQLAlchemy expressions raised on the structure branch;
    the region path never evaluated it)."""
    chain_db.add_all(
        [
            # A regional order at the same type — never matches a
            # structure read.
            _order(21, TRITANIUM, 3.0, 10_000_000),
            # The structure's book, plus a different structure's rows
            # that must stay excluded.
            MarketOrder(
                order_id=22, region_id=None, type_id=TRITANIUM, system_id=None,
                location_id=9001, is_buy_order=False, price=2.6,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="station", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=23, region_id=None, type_id=TRITANIUM, system_id=None,
                location_id=9002, is_buy_order=False, price=9.9,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="station", issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()
    quotes = await hub_buy_quotes(
        chain_db, None, {TRITANIUM: 500_000}, location_id=9001
    )
    assert quotes[TRITANIUM].unit_price == pytest.approx(2.6)
    assert not quotes[TRITANIUM].short
    asks = await hub_ask_prices(chain_db, None, [TRITANIUM], location_id=9001)
    assert asks[TRITANIUM] == pytest.approx(2.6)
