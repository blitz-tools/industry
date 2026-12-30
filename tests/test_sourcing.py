"""The market-opportunities engine (#490): the multi-hub ask walks —
the cheapest covering hub, depth, the all-short shortfall, ties — the
merged maps the economics and cost bases consume, and the sale
recommendation (best ask, context shown). The merge is pure (fixture
HubRows, no DB); the reads ride the M10 consumer surfaces over seeded
order books and history candles."""

from datetime import timedelta

import pytest

from app.db import utc_now
from app.markets import BuyQuote, HubRow, hub_velocity
from app.models import MarketHistory, MarketOrder
from app.sourcing import (
    HubQuote,
    best_hub_quote,
    chosen_quotes,
    chosen_sides,
    merge_hub_quotes,
    multi_hub_buy_quotes,
    sale_recommendation,
)

FORGE = 10000002
HEIMATAR = 10000030
TYPE = 34  # Tritanium — the walk's classic
STATION = 60003760
STRUCTURE = 1_022_167_642_188


def hub(hub_id, *, kind="region", name=None, region_id=None, location_id=None):
    """A HubRow for the pure tests and the read tests alike — the
    registry row's denormalized display facts."""
    return HubRow(
        id=hub_id,
        kind=kind,
        name=name or f"Hub {hub_id}",
        region_id=region_id,
        location_id=location_id,
        enabled=True,
        is_seed=False,
        hub_system=None,
        system_name=None,
    )


def hq(hub_id, unit, *, covered, short=False, ask=None, bid=None, region_id=None):
    """One candidate HubQuote: a walked BuyQuote at a fixture hub,
    with that hub's floor ask / top bid for the type."""
    return HubQuote(
        hub=hub(hub_id, region_id=region_id),
        quote=BuyQuote(
            unit_price=unit,
            total=unit * covered,
            covered_volume=covered,
            short=short,
        ),
        floor_ask=ask,
        top_bid=bid,
    )


def order(
    order_id,
    *,
    type_id=TYPE,
    price,
    volume,
    region_id=FORGE,
    location_id=STATION,
    buy=False,
):
    return MarketOrder(
        order_id=order_id,
        region_id=region_id,
        type_id=type_id,
        location_id=location_id,
        is_buy_order=buy,
        price=price,
        volume_remain=volume,
        volume_total=volume,
        min_volume=1,
        range="region",
        issued=utc_now() - timedelta(days=1),
        duration=90,
    )


def candle(type_id, day, volume, *, region_id=FORGE):
    return MarketHistory(
        region_id=region_id,
        type_id=type_id,
        date=day,
        average=1.0,
        highest=1.0,
        lowest=1.0,
        order_count=10,
        volume=volume,
    )


# --- The pure merge --------------------------------------------------------------


def test_cheapest_covering_hub_wins_over_cheaper_short():
    """The decision of record: one market per line, the cheapest hub
    whose book COVERS the need — a cheaper book that can't fill the
    line is an alternative, never the choice."""
    cheap_short = hq(1, 100.0, covered=5, short=True)
    dear_covering = hq(2, 120.0, covered=50)
    sourced = best_hub_quote([cheap_short, dear_covering], need=50)
    assert sourced.best.hub.id == 2
    assert sourced.short is False
    assert sourced.need == 50
    assert sourced.alternatives == (cheap_short,)


def test_all_short_flags_the_cheapest_with_the_shortfall():
    """No hub covers the need: the cheapest hub renders short, the
    whole-book weighting its price (BuyQuote's rule)."""
    a = hq(1, 100.0, covered=5, short=True)
    b = hq(2, 90.0, covered=8, short=True)
    sourced = best_hub_quote([a, b], need=50)
    assert sourced.best.hub.id == 2
    assert sourced.short is True
    assert sourced.best.quote.covered_volume == 8


def test_ties_break_on_hub_id():
    """Equal unit prices resolve to the lower hub id — the render is
    deterministic across syncs."""
    a = hq(30, 100.0, covered=50)
    b = hq(20, 100.0, covered=50)
    sourced = best_hub_quote([a, b], need=10)
    assert sourced.best.hub.id == 20


def test_merge_resolves_per_line_and_absent_keys_nothing():
    """Lines resolve against their own candidates; a line no enabled
    hub lists keys nothing — the consumer degrades, never guesses."""
    per_hub = [
        (
            hub(1, region_id=FORGE),
            {TYPE: BuyQuote(2.5, 250.0, 100, False)},
            {TYPE: 2.5},
            {TYPE: 2.2},
        ),
        (
            hub(2, region_id=HEIMATAR),
            {TYPE: BuyQuote(3.0, 300.0, 100, False)},
            {TYPE: 3.0},
            {},
        ),
    ]
    sourced = merge_hub_quotes({TYPE: 100, 987_654: 10}, per_hub)
    assert set(sourced) == {TYPE}
    assert sourced[TYPE].best.hub.id == 1
    assert sourced[TYPE].alternatives[0].hub.id == 2


def test_chosen_quotes_and_sides_read_the_chosen_hub():
    """The economics' quote map and the split/bid bases' sides come
    from each line's CHOSEN hub — the per-line composition, never one
    pinned book."""
    per_hub = [
        (
            hub(1, region_id=FORGE),
            {TYPE: BuyQuote(2.5, 250.0, 100, False)},
            {TYPE: 2.5},
            {TYPE: 2.2},
        ),
        (
            hub(2, region_id=HEIMATAR),
            {TYPE: BuyQuote(2.5, 250.0, 100, False)},
            {TYPE: 2.6},
            {TYPE: 2.4},
        ),
    ]
    sourced = merge_hub_quotes({TYPE: 100}, per_hub)
    # The tie resolves to hub 1, so ITS sides compose the bases.
    quotes = chosen_quotes(sourced)
    asks, bids = chosen_sides(sourced)
    assert quotes[TYPE].unit_price == 2.5
    assert asks[TYPE] == 2.5
    assert bids[TYPE] == 2.2


# --- The reads (the M10 consumer surfaces) ---------------------------------------


async def test_multi_hub_buy_quotes_walks_each_enabled_hub(db_session):
    """The cheapest ask walk across enabled markets: the line resolves
    to the cheap deep hub, the dearer hub renders as the alternative,
    and the chosen hub's bid side rides along for the bases."""
    db_session.add_all(
        [
            order(1, price=2.5, volume=1_000_000, region_id=FORGE),
            order(2, price=3.0, volume=500_000, region_id=HEIMATAR),
            order(3, price=2.2, volume=1_000_000, region_id=FORGE, buy=True),
        ]
    )
    await db_session.commit()
    hubs = [
        hub(1, name="The Forge", region_id=FORGE),
        hub(2, name="Heimatar", region_id=HEIMATAR),
    ]
    sourced = await multi_hub_buy_quotes(db_session, hubs, {TYPE: 500})
    assert sourced[TYPE].best.hub.id == 1
    assert sourced[TYPE].best.quote.unit_price == pytest.approx(2.5)
    assert sourced[TYPE].best.floor_ask == 2.5
    assert sourced[TYPE].best.top_bid == 2.2
    assert [alt.hub.id for alt in sourced[TYPE].alternatives] == [2]


async def test_multi_hub_buy_quotes_prefers_covering_depth(db_session):
    """Depth decides: the cheap thin book loses to the dearer book
    that covers the line — the #303 seed case (7 sell units vs the
    need) resolved as data."""
    db_session.add_all(
        [
            order(1, price=100.0, volume=7, region_id=FORGE),
            order(2, price=145.0, volume=1_403, region_id=HEIMATAR),
        ]
    )
    await db_session.commit()
    hubs = [
        hub(1, name="The Forge", region_id=FORGE),
        hub(2, name="Heimatar", region_id=HEIMATAR),
    ]
    sourced = await multi_hub_buy_quotes(db_session, hubs, {TYPE: 50})
    assert sourced[TYPE].best.hub.id == 2
    assert sourced[TYPE].short is False


async def test_multi_hub_buy_quotes_reads_structure_books(db_session):
    """A player market's book is its own context (region NULL, the
    location's rows) — the same walk, never mixed into a region's."""
    db_session.add_all(
        [
            order(
                1,
                price=2.0,
                volume=1_000,
                region_id=None,
                location_id=STRUCTURE,
            ),
        ]
    )
    await db_session.commit()
    hubs = [hub(3, kind="structure", name="Amamake market", location_id=STRUCTURE)]
    sourced = await multi_hub_buy_quotes(db_session, hubs, {TYPE: 100})
    assert sourced[TYPE].best.hub.id == 3
    assert sourced[TYPE].best.quote.unit_price == pytest.approx(2.0)


async def test_multi_hub_buy_quotes_all_short_flags_the_shortfall(db_session):
    """No enabled hub covers the line: the cheapest hub renders short
    — the honest shortfall, never a guessed fill."""
    db_session.add_all([order(1, price=100.0, volume=7, region_id=FORGE)])
    await db_session.commit()
    hubs = [hub(1, name="The Forge", region_id=FORGE)]
    sourced = await multi_hub_buy_quotes(db_session, hubs, {TYPE: 50})
    assert sourced[TYPE].short is True
    assert sourced[TYPE].best.quote.covered_volume == 7


# --- The sale recommendation ------------------------------------------------------


async def test_sale_recommendation_picks_the_best_ask_with_context(db_session):
    """Best ask, context shown: the recommendation is the highest
    floor ask; every enabled hub renders its depth against the
    quantity and its 30-day velocity (regions only — a structure
    market's velocity reads None, never a guess)."""
    today = utc_now().date()
    db_session.add_all(
        [
            order(1, price=35.0, volume=100, region_id=FORGE),
            order(2, price=37.0, volume=5, region_id=HEIMATAR),
            *[candle(TYPE, today - timedelta(days=i), 30) for i in range(3)],
        ]
    )
    await db_session.commit()
    hubs = [
        hub(1, name="The Forge", region_id=FORGE),
        hub(2, name="Heimatar", region_id=HEIMATAR),
        hub(3, kind="structure", name="Amamake market", location_id=STRUCTURE),
    ]
    rec = await sale_recommendation(db_session, hubs, TYPE, quantity=10)
    assert rec.recommended.hub.id == 2  # the highest ask, depth shown beside
    assert rec.rows[0].hub.id == 2
    assert rec.rows[0].ask == 37.0
    assert rec.rows[0].covers is False  # 5 units of depth against 10
    forge = next(row for row in rec.rows if row.hub.id == 1)
    assert forge.ask == 35.0
    assert forge.covers is True
    assert forge.per_day == pytest.approx(3.0)  # 90 units over the 30-day window
    assert forge.velocity_days == 3  # the trading-day context, never the divisor
    structure = next(row for row in rec.rows if row.hub.id == 3)
    assert structure.ask is None
    assert structure.per_day is None


async def test_sale_recommendation_reads_absence(db_session):
    """No enabled hub lists the type: no recommendation, every hub
    rendering its absence — the degrade convention."""
    hubs = [hub(1, name="The Forge", region_id=FORGE)]
    rec = await sale_recommendation(db_session, hubs, TYPE, quantity=5)
    assert rec.recommended is None
    assert rec.rows[0].ask is None
    assert rec.rows[0].covers is None


# --- The shared velocity read ------------------------------------------------------


async def test_hub_velocity_averages_the_window_not_the_candles(db_session):
    """The velocity divides the window's total volume by the WINDOW
    WIDTH in calendar days — a no-trade day has no row and still
    counts its zero (the in-game 30-day read's average; a 1-trade
    month reads 1/30, never 1/day); the type set keys (None, 0)
    where the window holds nothing, and the trading-day count rides
    as context."""
    today = utc_now().date()
    db_session.add_all(
        [
            candle(TYPE, today - timedelta(days=1), 30),
            candle(TYPE, today - timedelta(days=2), 30),
            candle(TYPE, today - timedelta(days=3), 30),
            # Outside the window: never counted.
            candle(TYPE, today - timedelta(days=90), 1_000_000),
        ]
    )
    await db_session.commit()
    velocity = await hub_velocity(db_session, FORGE, [TYPE, 987_654], window_days=30)
    per_day, days = velocity[TYPE]
    assert per_day == pytest.approx(3.0)  # 90 units over 30 calendar days
    assert days == 3
    assert velocity[987_654] == (None, 0)
