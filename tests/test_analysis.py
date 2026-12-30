"""Market analysis tests (M10): the hub order-book reads (volume-
weighted buy quotes, ask floors, history percentiles) and the
build-vs-buy verdict math over the miniature chain. Read goldens are
hand-computed against seeded books; the economics goldens derive from
the chain fixture's pinned demands (test_planner_chain's goldens) at
hand-seeded prices."""

from datetime import date, datetime, timedelta

import pytest

from app.analysis import chain_economics, chain_plan_economics, economics_at_hub
from app.markets import (
    BuyQuote,
    CostBasis,
    HubRow,
    apply_cost_basis,
    basis_slug,
    cost_basis_label,
    cost_basis_pairs,
    history_percentile_range,
    hub_ask_prices,
    hub_bid_prices,
    hub_buy_quotes,
    hub_order_book,
    parse_cost_basis,
    walk_buy_quotes,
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
    bracket's linear interpolation. The candles seed RELATIVE TO TODAY
    (#569, the time-bombed test): the read windows on
    `date.today() − 30`, and hard-coded dates fell out of the window
    when the wall clock passed them — every CI run failing on any
    branch."""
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
                (date.today() - timedelta(days=3),
                 date.today() - timedelta(days=2),
                 date.today() - timedelta(days=1),
                 date.today()),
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
        material_sources=["office:8000"],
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
    assert cpg_demand == 472  # per-job ceil (the #332 supersession): ceil(471.43)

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

    # The rolled-up readout: profit is exactly sell − TOTAL input −
    # install (the owner's 2026-12-04 direction — the from-zero bill,
    # never the stock-credited remaining), and every component is the
    # verdict-following sum.
    assert economics.target_ask == pytest.approx(240_000_000)
    assert economics.sell_value == pytest.approx(2_400_000_000)
    assert economics.input_missing_types == 0
    assert economics.install_missing_nodes == 0
    assert economics.input_total_cost == pytest.approx(
        economics.buy_verdict_cost
        + economics.raw_total_cost
        + economics.invention_cost
    )
    assert economics.input_cost <= economics.input_total_cost
    assert economics.profit == pytest.approx(
        economics.sell_value - economics.input_total_cost - economics.install_cost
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


async def test_hub_order_book_shapes_the_batch_read(chain_db):  # noqa: F811
    """The margin batch's one book read: per-type sell rows ascending
    (the walk's input, volume-0 rows dropped), the floor ask per type
    (spanning volume-0 rows — hub_ask_prices' min), and the top bid
    (hub_bid_prices' max). A structure read scopes to the location,
    never mixing a region's rows in."""
    chain_db.add_all(
        [
            _order(51, TRITANIUM, 2.7, 50_000_000),
            _order(52, TRITANIUM, 2.5, 10_000_000),
            _order(53, TRITANIUM, 2.5, 0),  # filled: dropped from walks
            _order(54, TRITANIUM, 2.2, 1_000_000, buy=True),
            _order(55, TRITANIUM, 2.4, 1_000_000, buy=True),
        ]
    )
    await chain_db.commit()

    sells, asks, bids = await hub_order_book(chain_db, FORGE)
    assert sells[TRITANIUM] == [(2.5, 10_000_000), (2.7, 50_000_000)]
    assert asks[TRITANIUM] == pytest.approx(2.5)  # the floor, volume-0 spanned
    assert bids[TRITANIUM] == pytest.approx(2.4)  # the ceiling
    # The shared walk over the shaped book equals hub_buy_quotes' read.
    walked = walk_buy_quotes(sells, {TRITANIUM: 12_000_000})
    direct = await hub_buy_quotes(chain_db, FORGE, {TRITANIUM: 12_000_000})
    assert walked[TRITANIUM].unit_price == direct[TRITANIUM].unit_price
    assert walked[TRITANIUM].short == direct[TRITANIUM].short

    # A player market's book: location-scoped, a region's rows never
    # leak in (the Amamake scoping rule).
    chain_db.add_all(
        [
            MarketOrder(
                order_id=56, region_id=None, type_id=TRITANIUM,
                system_id=None, location_id=9001, is_buy_order=False,
                price=2.6, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="station",
                issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()
    sells, asks, bids = await hub_order_book(chain_db, None, location_id=9001)
    assert sells[TRITANIUM] == [(2.6, 1_000_000)]
    assert asks[TRITANIUM] == pytest.approx(2.6)
    assert bids == {}  # the region's bid rows never match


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


# --- The cost-basis control (the M10 open item, M12 slice 0) --------------------


async def test_hub_bid_prices_read_the_ceiling(chain_db):  # noqa: F811 (fixture)
    """The split basis's bid side: the HIGHEST buy order per type at
    the hub — sell orders never count; absent types key nothing."""
    chain_db.add_all(
        [
            _order(41, TRITANIUM, 2.0, 1_000_000, buy=True),
            _order(42, TRITANIUM, 2.2, 1_000_000, buy=True),
            _order(43, TRITANIUM, 2.5, 10_000_000),
            _order(44, CPG, 80.0, 1_000, buy=True),
        ]
    )
    await chain_db.commit()
    bids = await hub_bid_prices(chain_db, FORGE, [TRITANIUM, CPG, 999])
    assert bids[TRITANIUM] == pytest.approx(2.2)
    assert bids[CPG] == pytest.approx(80.0)
    assert 999 not in bids


def test_apply_cost_basis_modes():
    """The pure basis application over walked quotes: the ask walk
    passes through unchanged; custom scales the walked unit by the
    percentage; split prices at the midpoint of the hub's top bid and
    floor ask — a type with no bid side keeps the walk (nothing to
    split against), and totals re-derive from the new unit."""
    quotes = {
        TRITANIUM: BuyQuote(
            unit_price=2.6, total=2_600_000.0,
            covered_volume=1_000_000, short=False,
        ),
        CPG: BuyQuote(
            unit_price=100.0, total=100_000.0, covered_volume=1_000, short=False,
        ),
    }
    asks = {TRITANIUM: 2.5, CPG: 100.0}
    bids = {TRITANIUM: 2.1}  # CPG has no bid side at the hub

    walked = apply_cost_basis(quotes, CostBasis(mode="ask"))
    assert walked[TRITANIUM].unit_price == pytest.approx(2.6)

    custom = apply_cost_basis(quotes, CostBasis(mode="custom", percent=90.0))
    assert custom[TRITANIUM].unit_price == pytest.approx(2.6 * 0.9)
    assert custom[TRITANIUM].total == pytest.approx(2.6 * 0.9 * 1_000_000)

    split = apply_cost_basis(quotes, CostBasis(mode="split"), asks=asks, bids=bids)
    assert split[TRITANIUM].unit_price == pytest.approx((2.1 + 2.5) / 2)
    assert split[TRITANIUM].total == pytest.approx((2.1 + 2.5) / 2 * 1_000_000)
    assert split[CPG].unit_price == pytest.approx(100.0)  # no bid: the walk stands


def test_apply_cost_basis_buy_order():
    """The buy-order basis (owner, 2026-12-02): a filed buy order
    prices at the top bid plus the required margin — what it takes to
    sit at the head of the queue — capped at the floor ask, never above
    the instant-fill price. A type with no bid side keeps its walk
    (nothing to outbid)."""
    quotes = {
        TRITANIUM: BuyQuote(
            unit_price=2.6, total=2_600_000.0,
            covered_volume=1_000_000, short=False,
        ),
        CPG: BuyQuote(
            unit_price=100.0, total=100_000.0, covered_volume=1_000, short=False,
        ),
    }
    asks = {TRITANIUM: 2.5, CPG: 100.0}
    bids = {TRITANIUM: 2.1}  # CPG has no bid side at the hub

    bid = apply_cost_basis(
        quotes, CostBasis(mode="bid", percent=5.0), asks=asks, bids=bids
    )
    assert bid[TRITANIUM].unit_price == pytest.approx(2.1 * 1.05)  # under the ask
    assert bid[TRITANIUM].total == pytest.approx(2.1 * 1.05 * 1_000_000)
    assert bid[CPG].unit_price == pytest.approx(100.0)  # no bid: the walk stands

    # The cap: a margin that would outbid the ask prices at the ask —
    # a filed order never pays above instant fill.
    steep = apply_cost_basis(
        quotes, CostBasis(mode="bid", percent=50.0), asks=asks, bids=bids
    )
    assert steep[TRITANIUM].unit_price == pytest.approx(2.5)


def test_parse_cost_basis_params():
    """`basis`/`pct` semantics: absent or unknown means the ask walk (a
    stale link re-resolves, never errors — the market_state rule);
    custom reads `pct` with the 90 default and bid with the 5 margin
    default, and an out-of-range or unparseable value resets to the
    mode's default — never a guessed basis."""
    assert parse_cost_basis({}) == CostBasis(mode="ask")
    assert parse_cost_basis({"basis": "ask"}) == CostBasis(mode="ask")
    assert parse_cost_basis({"basis": "split"}) == CostBasis(mode="split")
    assert parse_cost_basis({"basis": "nonsense"}) == CostBasis(mode="ask")
    assert parse_cost_basis({"basis": "custom"}) == CostBasis(
        mode="custom", percent=90.0
    )
    assert parse_cost_basis({"basis": "custom", "pct": "80"}) == CostBasis(
        mode="custom", percent=80.0
    )
    assert parse_cost_basis({"basis": "custom", "pct": "150"}) == CostBasis(
        mode="custom", percent=90.0
    )
    assert parse_cost_basis({"basis": "custom", "pct": "zero"}) == CostBasis(
        mode="custom", percent=90.0
    )
    assert parse_cost_basis({"basis": "bid"}) == CostBasis(
        mode="bid", percent=5.0
    )
    assert parse_cost_basis({"basis": "bid", "pct": "10"}) == CostBasis(
        mode="bid", percent=10.0
    )
    assert parse_cost_basis({"basis": "bid", "pct": "150"}) == CostBasis(
        mode="bid", percent=5.0
    )


def test_cost_basis_labels():
    assert cost_basis_label(CostBasis(mode="ask")) == "Ask walk"
    assert cost_basis_label(CostBasis(mode="split")) == "Bid/ask split"
    assert cost_basis_label(CostBasis(mode="custom", percent=90.0)) == (
        "90% of the ask walk"
    )
    assert cost_basis_label(CostBasis(mode="custom", percent=82.5)) == (
        "82.5% of the ask walk"
    )
    assert cost_basis_label(CostBasis(mode="bid", percent=5.0)) == (
        "Buy order (+5% over the top bid)"
    )


async def test_economics_at_hub_applies_the_basis(chain_db):  # noqa: F811 (fixture)
    """The threading: economics_at_hub prices every buy side — verdict
    comparisons, raw gaps — at the chosen basis, while the SELL side
    stays the hub's lowest ask (the patient-seller pin is its own
    decision). A type with no bid side keeps its walked quote (CPG
    here; the fixture's economics buys CPG, so its buy side walks)."""
    chain_db.add_all(
        [
            _order(501, TRITANIUM, 2.5, 10_000_000),
            _order(502, TRITANIUM, 2.7, 500_000_000),
            _order(503, CPG, 100.0, 10_000),
            _order(504, CARBIDE, 20.0, 1_000_000),
            _order(505, FUEL, 2.0, 1_000_000),
            _order(506, ICE, 0.5, 1_000_000),
            _order(507, TYPHOON, 240_000_000, 100),
            # The bid sides: Tritanium and the target split; CPG has
            # none (its buy side keeps the walk).
            _order(508, TRITANIUM, 2.0, 1_000_000, buy=True),
            _order(510, TYPHOON, 200_000_000, 10, buy=True),
        ]
    )
    await chain_db.commit()
    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
    )
    hub = HubRow(
        id=1, kind="region", name="The Forge", region_id=FORGE,
        location_id=None, enabled=True, is_seed=True, hub_system="Jita",
        system_name=None,
    )

    async def _at(basis: CostBasis):
        return await economics_at_hub(
            chain_db,
            plan.chain,
            overlays=plan.invention_overlays,
            on_hand={
                row.type_id: row.on_hand or 0 for row in plan.chain.raw_totals
            },
            hub=hub,
            raw_demand_qty={
                row.type_id: row.qty for row in plan.chain.raw_totals
            },
            basis=basis,
        )

    split = await _at(CostBasis(mode="split"))
    (trit_gap,) = [g for g in split.raw_gaps if g.type_id == TRITANIUM]
    assert trit_gap.unit_price == pytest.approx((2.0 + 2.5) / 2)
    assert split.target_ask == pytest.approx(240_000_000)  # sell side: the ask
    assert split.sell_value == pytest.approx(2_400_000_000)
    # The verdict rows follow the basis too (one acquisition
    # assumption): the target's buy side prices at its split, and a
    # type with no bid side (CPG) keeps its walked quote.
    target_verdict = next(v for v in split.verdicts if v.type_id == TYPHOON)
    assert target_verdict.buy_cost == pytest.approx(
        (200_000_000 + 240_000_000) / 2 * 10
    )
    cpg_verdict = next(v for v in split.verdicts if v.type_id == CPG)
    assert cpg_verdict.buy_cost == pytest.approx(100.0 * cpg_verdict.qty)

    custom = await _at(CostBasis(mode="custom", percent=90.0))
    demands = {node.type_id: node.qty for node in plan.chain.buildable_nodes}
    for row in plan.chain.raw_totals:
        demands[row.type_id] = row.qty
    walked = await hub_buy_quotes(chain_db, FORGE, demands)
    (trit_gap,) = [g for g in custom.raw_gaps if g.type_id == TRITANIUM]
    assert trit_gap.unit_price == pytest.approx(
        walked[TRITANIUM].unit_price * 0.9
    )

    # The buy-order basis: the Tritanium gap prices at its top bid
    # (2.0) plus 5% — under the 2.5 floor ask, so no cap — while the
    # sell side stays the ask pin.
    filed = await _at(CostBasis(mode="bid", percent=5.0))
    (trit_gap,) = [g for g in filed.raw_gaps if g.type_id == TRITANIUM]
    assert trit_gap.unit_price == pytest.approx(2.0 * 1.05)
    assert filed.target_ask == pytest.approx(240_000_000)


async def test_chain_economics_target_always_builds(chain_db):  # noqa: F811
    """The owner's 2026-12-02 direction (the Caracal review catch): the
    profit readout is BUILD ECONOMICS — inputs at the cost basis
    against the finished product's sell value. The target's own verdict
    (buying the finished product cheaper than building it) stays a
    displayed flag; the walk never spends the target's buy cost, so the
    readout can't degenerate into an end-product flip."""
    chain_db.add_all(
        [
            _order(601, TRITANIUM, 2.5, 1_000_000_000),
            _order(602, CPG, 100.0, 10_000),
            _order(603, CARBIDE, 20.0, 1_000_000),
            _order(604, FUEL, 2.0, 1_000_000),
            _order(605, ICE, 0.5, 1_000_000),
            # The Typhoon ask far below build cost: the target's own
            # verdict reads Buy.
            _order(606, TYPHOON, 10_000_000, 100),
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
        target_ask=10_000_000.0,
    )
    verdict_by_type = {v.type_id: v for v in economics.verdicts}

    # The flag still computes: buying 10 at the ask beats building.
    assert verdict_by_type[TYPHOON].verdict == "buy"
    assert verdict_by_type[TYPHOON].buy_cost == pytest.approx(100_000_000.0)

    # But the readout follows the BUILD path: the input cost is the
    # Tritanium gap plus the bought CPG (an intermediate's own verdict
    # — a real sourcing decision inside the plan), never the target's
    # buy cost.
    (trit_gap,) = [g for g in economics.raw_gaps if g.type_id == TRITANIUM]
    cpg = verdict_by_type[CPG]
    assert economics.input_cost == pytest.approx(
        trit_gap.unit_price * trit_gap.gap + cpg.buy_cost
    )
    assert economics.sell_value == pytest.approx(100_000_000.0)
    assert economics.input_total_cost == pytest.approx(
        trit_gap.unit_price * trit_gap.need + cpg.buy_cost
    )
    assert economics.profit == pytest.approx(
        economics.sell_value - economics.input_total_cost - economics.install_cost
    )
    # The flip number it must NOT be: sell minus the target's buy cost.
    assert economics.profit != pytest.approx(
        economics.sell_value - verdict_by_type[TYPHOON].buy_cost
    )


async def test_chain_plan_economics_prices_full_need(chain_db):  # noqa: F811
    """The draft-stage readout is FROM ZERO (owner direction
    2026-12-02): the calculated page's input cost prices every raw
    terminator's FULL walked need at the cost basis — pool stock shows
    in the acquisition table but never credits the market math. The
    rendered plan's running estimate keeps the stock-adjusted gaps
    (its own surface, `on_hand` from the materialized acquisition
    rows)."""
    chain_db.add_all(
        [
            _order(701, TRITANIUM, 2.5, 1_000_000_000),
            _order(702, CPG, 100.0, 10_000),
            _order(703, CARBIDE, 20.0, 1_000_000),
            _order(704, FUEL, 2.0, 1_000_000),
            _order(705, ICE, 0.5, 1_000_000),
            _order(706, TYPHOON, 240_000_000, 100),
        ]
    )
    await chain_db.commit()
    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
    )
    hub = HubRow(
        id=1, kind="region", name="The Forge", region_id=FORGE,
        location_id=None, enabled=True, is_seed=True, hub_system="Jita",
        system_name=None,
    )
    economics = await chain_plan_economics(chain_db, plan, hub)
    assert economics is not None
    # The fixture's office holds 2M Tritanium — from zero, the readout
    # prices the whole walked need anyway.
    (trit_gap,) = [g for g in economics.raw_gaps if g.type_id == TRITANIUM]
    assert trit_gap.on_hand == 0
    assert trit_gap.gap == trit_gap.need
    assert trit_gap.cost == pytest.approx(trit_gap.unit_price * trit_gap.need)
    assert economics.raw_gap_cost == pytest.approx(
        trit_gap.unit_price * trit_gap.need
    )


def test_apply_cost_basis_ore():
    """#188's fifth basis: MINERAL terminators price at the cheaper of
    the walked ask and the ore path (`ore_minerals`, mineral-ids
    keyed); a mineral with no ore side and every non-mineral keep
    their walk; totals re-derive from the winning unit."""
    quotes = {
        TRITANIUM: BuyQuote(
            unit_price=2.6, total=2_600_000.0,
            covered_volume=1_000_000, short=False,
        ),
        CPG: BuyQuote(
            unit_price=100.0, total=100_000.0, covered_volume=1_000, short=False,
        ),
    }
    basis = CostBasis(mode="ore")

    # The ore side undercuts the walk: the mineral re-prices to it.
    under = apply_cost_basis(quotes, basis, ore_minerals={TRITANIUM: 2.5})
    assert under[TRITANIUM].unit_price == pytest.approx(2.5)
    assert under[TRITANIUM].total == pytest.approx(2.5 * 1_000_000)
    # The non-mineral (no ore side by construction) keeps its walk.
    assert under[CPG].unit_price == pytest.approx(100.0)

    # The walk undercuts the ore side: the market wins, no change.
    over = apply_cost_basis(quotes, basis, ore_minerals={TRITANIUM: 3.0})
    assert over[TRITANIUM].unit_price == pytest.approx(2.6)

    # No ore side at all (empty catalog, hub without ore books): the
    # plain walk stands — the degrade convention, never a guess.
    plain = apply_cost_basis(quotes, basis, ore_minerals={})
    assert plain[TRITANIUM].unit_price == pytest.approx(2.6)


def test_ore_basis_param_surfaces():
    """The fifth basis's URL identity: parse, label, pairs, and slug —
    one param, no side values, absence-means-default either way."""
    basis = parse_cost_basis({"basis": "ore"})
    assert basis == CostBasis(mode="ore")
    assert cost_basis_label(basis) == "Ore: cheaper of market and refining"
    assert cost_basis_pairs(basis) == [("basis", "ore")]
    assert basis_slug(basis) == "ore"
