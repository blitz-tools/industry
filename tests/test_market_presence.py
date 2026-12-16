"""The plan's market presence (#365): the Market tab's listings +
burn-down block — the sold half (wallet transactions, the ground
truth), the listed half (the corp-orders sync kind), and the realized
sell rate that feeds #190's target-quantity recommendations and #362's
dashboard columns.

The owner's worked example is the validation shape: 20 sold in 5 hours
→ 4/hour → a 3-day target is 24 × 3 × 4 = 288.
"""

from datetime import timedelta

import respx

from app.db import utc_now
from app.models import (
    BuildPlan,
    CorpMarketOrder,
    UniverseLocation,
    WalletTransaction,
)
from app.presence import market_presence_view, sell_rate
from tests.test_planner_chain import (  # noqa: F401  (fixtures)
    CARBIDE,
    TYPHOON,
    chain_db,
)
from tests.test_planner_plan import planner_db  # noqa: F401  (fixture)
from tests.test_plans_correlation import CORP, _export
from tests.test_wallet_tagging import (  # noqa: F401
    _login_director,
    _mock_director,
)

STATION = 60005686

# Transaction ids unique across the file.
_tx_seq = iter(range(700_000, 800_000))


def _sale(
    type_id: int,
    quantity: int,
    unit_price: float,
    date,
    *,
    is_buy: bool = False,
    division: int = 1,
) -> WalletTransaction:
    return WalletTransaction(
        owner_type="corporation",
        owner_id=CORP,
        division=division,
        transaction_id=next(_tx_seq),
        journal_ref_id=None,
        type_id=type_id,
        is_buy=is_buy,
        quantity=quantity,
        unit_price=unit_price,
        client_id=9000001,
        date=date,
    )


def _listing(
    order_id: int,
    *,
    type_id: int = TYPHOON,
    volume_remain: int = 24,
    volume_total: int = 25,
    price: float = 73_900_000.0,
    location_id: int = STATION,
    issued=None,
    duration: int = 90,
    is_buy_order: bool = False,
) -> CorpMarketOrder:
    return CorpMarketOrder(
        owner_type="corporation",
        owner_id=CORP,
        order_id=order_id,
        region_id=10000002,
        type_id=type_id,
        location_id=location_id,
        is_buy_order=is_buy_order,
        price=price,
        volume_remain=volume_remain,
        volume_total=volume_total,
        min_volume=None if is_buy_order else 1,
        escrow=None,
        range="station",
        issued=issued or utc_now() - timedelta(days=2),
        duration=duration,
        issued_by=1234,
        wallet_division=1,
    )


async def _aged_plan(db, units: int = 20) -> BuildPlan:
    """An exported plan whose campaign started three days back — the
    burn-down's `since` bound reads its export date."""
    plan = await _export(db, units=units)
    plan.created_at = utc_now() - timedelta(days=3)
    await db.commit()
    return plan


async def test_sell_rate_reads_the_sold_half(chain_db):  # noqa: F811
    """The owner's worked example: 20 sold across a 5-hour span reads
    4/hour (and 96/day for the target math)."""
    await _aged_plan(chain_db)
    now = utc_now()
    chain_db.add_all(
        [
            _sale(TYPHOON, 8, 73_900_000.0, now - timedelta(hours=24)),
            _sale(TYPHOON, 7, 73_900_000.0, now - timedelta(hours=22)),
            _sale(TYPHOON, 5, 73_100_000.0, now - timedelta(hours=19)),
        ]
    )
    await chain_db.commit()

    rate = await sell_rate(chain_db, CORP, TYPHOON)

    assert rate is not None
    assert rate.sold == 20
    assert rate.proceeds == 8 * 73_900_000.0 + 7 * 73_900_000.0 + 5 * 73_100_000.0
    assert rate.span_hours == 5.0
    assert rate.per_hour == 4.0
    assert rate.per_day == 96.0
    assert len(rate.sales) == 3


async def test_sell_rate_excludes_noise(chain_db):  # noqa: F811
    """The association discipline: buys, other types' sales, and sales
    before the plan exported never enter the burn-down."""
    plan = await _aged_plan(chain_db)
    now = utc_now()
    chain_db.add_all(
        [
            _sale(TYPHOON, 10, 73_900_000.0, now - timedelta(hours=2)),
            # A material buy, a material sale, and a pre-plan campaign
            # sale — all out of the curve.
            _sale(TYPHOON, 5, 70_000_000.0, now - timedelta(days=10)),
            _sale(CARBIDE, 500, 400.0, now - timedelta(hours=1)),
            _sale(TYPHOON, 3, 70_000_000.0, now - timedelta(hours=1), is_buy=True),
        ]
    )
    await chain_db.commit()

    rate = await sell_rate(
        chain_db, CORP, TYPHOON, since=plan.created_at
    )

    assert rate is not None
    assert rate.sold == 10


async def test_sell_rate_never_sold(chain_db):  # noqa: F811
    """Nothing sold: the honest None, never a fabricated rate."""
    await _aged_plan(chain_db)

    assert await sell_rate(chain_db, CORP, TYPHOON) is None
    # A corporation the plan doesn't carry reads nothing too.
    assert await sell_rate(chain_db, None, TYPHOON) is None


async def test_market_presence_composes_both_halves(chain_db):  # noqa: F811
    """The block: sold + listed + the rate between them, with the
    burn-down curve and the listings' derived expiry."""
    plan = await _aged_plan(chain_db)
    now = utc_now()
    chain_db.add_all(
        [
            _sale(TYPHOON, 8, 73_900_000.0, now - timedelta(hours=24)),
            _sale(TYPHOON, 7, 73_900_000.0, now - timedelta(hours=22)),
            _sale(TYPHOON, 5, 73_100_000.0, now - timedelta(hours=19)),
            _listing(
                7001,
                issued=now - timedelta(days=2, hours=3),
                volume_remain=24,
                volume_total=25,
            ),
            _listing(
                7002,
                price=74_100_000.0,
                volume_remain=6,
                volume_total=30,
                duration=3,
                issued=now - timedelta(days=2),
            ),
            # A buy order for the type is not sell-side presence.
            _listing(7003, is_buy_order=True, volume_remain=100),
            # Another type's listing stays out.
            _listing(7004, type_id=CARBIDE),
            UniverseLocation(
                location_id=STATION, kind="station", name="Jita IV - Moon 4"
            ),
        ]
    )
    await chain_db.commit()

    view = await market_presence_view(chain_db, plan)

    assert view is not None
    assert view["sold"] == 20
    assert view["per_hour"] == 4.0
    assert view["listed_qty"] == 30  # 24 + 6 across the two sell orders
    # At 96/day, 30 listed clears in 0.3125 days.
    assert abs(view["days_to_clear"] - 30 / 96.0) < 1e-9
    assert len(view["listings"]) == 2
    labels = {row["location_label"] for row in view["listings"]}
    assert labels == {"Jita IV - Moon 4"}
    by_order = {row["order_id"]: row for row in view["listings"]}
    # Expiry is the derived issued + duration, never stored.
    assert by_order[7002]["expires_at"] == by_order[7002]["issued"] + timedelta(
        days=3
    )
    # The burn-down curve renders as SVG with both series.
    assert "Sold (cumulative)" in str(view["chart_svg"])
    assert f"Plan output ({plan.units})" in str(view["chart_svg"])


async def test_market_presence_sold_only_and_empty(chain_db):  # noqa: F811
    """Sold-only works before the orders sync landed (the issue's
    slicing); nothing sold and nothing listed renders no block."""
    plan = await _aged_plan(chain_db)
    now = utc_now()
    chain_db.add(_sale(TYPHOON, 20, 73_900_000.0, now - timedelta(hours=5)))
    await chain_db.commit()

    sold_only = await market_presence_view(chain_db, plan)

    assert sold_only is not None
    assert sold_only["sold"] == 20
    assert sold_only["listed_qty"] == 0
    assert sold_only["sold_out"] is True
    assert sold_only["days_to_clear"] is None
    assert sold_only["listings"] == []

    # A fresh plan with neither half renders nothing.
    fresh = await _export(chain_db)
    assert await market_presence_view(chain_db, fresh) is None


@respx.mock
async def test_plan_market_tab_renders_the_block(client, chain_db):  # noqa: F811
    """The Market tab carries the block beside the realized ledger:
    the tiles (sold, listed, rate, clears-in), the listings table, and
    the burn-down curve. Sold-only renders before any listing exists."""
    await _login_director(client)
    _mock_director()
    plan = await _aged_plan(chain_db)
    now = utc_now()
    chain_db.add_all(
        [
            _sale(TYPHOON, 8, 73_900_000.0, now - timedelta(hours=24)),
            _sale(TYPHOON, 7, 73_900_000.0, now - timedelta(hours=22)),
            _sale(TYPHOON, 5, 73_100_000.0, now - timedelta(hours=19)),
            _listing(7001, volume_remain=24, volume_total=25),
            UniverseLocation(
                location_id=STATION, kind="station", name="Jita IV - Moon 4"
            ),
        ]
    )
    await chain_db.commit()

    page = await client.get(f"/plans/{plan.id}", params={"tab": "market"})

    assert page.status_code == 200
    assert "Listings &amp; burn-down" in page.text
    assert "Realized sell rate" in page.text
    # 20 of 20 sold, the rate tile, the listed count.
    assert '>20 <span class="muted">of 20</span>' in page.text
    assert "4.0/h" in page.text
    assert ">24</p>" in page.text
    # The curve's series and the listings table.
    assert "Sold (cumulative)" in page.text
    assert "Jita IV - Moon 4" in page.text
    assert "Expires" in page.text
