"""The plan's market presence (#365): the Market tab's listings and
burn-down block, composed from the two synced halves —

- the SOLD half, ``wallet_transactions`` — every sale carries the
  type, quantity, unit price, and date; the burn-down's ground truth
  ("20 built, 14 sold in the last 3 days" reads from quantity sums
  per type over time);
- the LISTED half, ``corp_market_orders`` — the corporation's own
  live orders (the sync kind), which the public book cannot attribute
  to us.

Association discipline (the issue's constraint): the block reads the
plan's OUTPUT identity — sales join on the pinned target type, so
sales of materials and incidental items never enter the curve. Sales
before the plan exported stay out too (the campaign window): an
earlier campaign of the same type is not this plan's burn-down.

The sell-rate readout is deliberately its own function — ``sell_rate``
— because it feeds beyond this block: #190's target-quantity
recommendations (the owner's worked example: 20 sold in 5 hours →
4/hour → a 3-day target is 24 × 3 × 4 = 288) and the aggregate
dashboard's sell-rate columns (#362).
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from markupsafe import Markup
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .charts import DE_EMPHASIS, SERIES_HUES, line_chart
from .db import utc_now
from .models import BuildPlan, CorpMarketOrder, UniverseLocation, WalletTransaction

OWNER_CORPORATION = "corporation"


@dataclass(frozen=True)
class SellRate:
    """One type's realized sell rate: what the corporation actually
    sold, over the span it sold in. `per_hour` divides the sold total
    by the observed selling span — first sale → last sale, floored at
    one hour (a single sale has no span to measure; the floor keeps
    the rate finite and conservative)."""

    type_id: int
    sold: int
    proceeds: float
    first_sale: datetime | None
    last_sale: datetime | None
    span_hours: float
    per_hour: float
    per_day: float
    # (date, quantity, unit_price) ascending — the curve's raw points.
    sales: list[tuple[datetime, int, float]]


async def sell_rate(
    db: AsyncSession,
    corporation_id: int | None,
    type_id: int,
    *,
    since: datetime | None = None,
) -> SellRate | None:
    """The corporation's realized sell rate for one type (#365's
    third slice, #190's input): the sell-side wallet transactions of
    the type summed into the burn-down facts. `since` bounds the
    campaign window (the plan block passes the plan's export date);
    None reads the whole synced history. None when nothing sold —
    absence of sales and absence of a rate render the same."""
    if corporation_id is None:
        return None
    conditions = [
        WalletTransaction.owner_type == OWNER_CORPORATION,
        WalletTransaction.owner_id == corporation_id,
        WalletTransaction.type_id == type_id,
        WalletTransaction.is_buy.is_(False),
    ]
    if since is not None:
        conditions.append(WalletTransaction.date >= since)
    rows = (
        await db.execute(
            select(
                WalletTransaction.date,
                WalletTransaction.quantity,
                WalletTransaction.unit_price,
            )
            .where(*conditions)
            .order_by(WalletTransaction.date, WalletTransaction.transaction_id)
        )
    ).all()
    if not rows:
        return None
    sold = 0
    proceeds = 0.0
    sales: list[tuple[datetime, int, float]] = []
    for date, quantity, unit_price in rows:
        sold += quantity
        proceeds += quantity * unit_price
        sales.append((date, quantity, unit_price))
    first_sale, last_sale = rows[0].date, rows[-1].date
    span_hours = max((last_sale - first_sale).total_seconds() / 3600.0, 1.0)
    per_hour = sold / span_hours
    return SellRate(
        type_id=type_id,
        sold=sold,
        proceeds=proceeds,
        first_sale=first_sale,
        last_sale=last_sale,
        span_hours=span_hours,
        per_hour=per_hour,
        per_day=per_hour * 24.0,
        sales=sales,
    )


async def _live_listings(
    db: AsyncSession, corporation_id: int | None, type_id: int
) -> list[dict]:
    """The corporation's live SELL orders for the type (#365's listed
    half), with location names and the derived expiry (issued +
    duration — never stored, the mirror philosophy). Buy orders stay
    out: the block tracks sell-side presence."""
    if corporation_id is None:
        return []
    rows = (
        await db.execute(
            select(CorpMarketOrder)
            .where(
                CorpMarketOrder.owner_type == OWNER_CORPORATION,
                CorpMarketOrder.owner_id == corporation_id,
                CorpMarketOrder.type_id == type_id,
                CorpMarketOrder.is_buy_order.is_(False),
            )
            .order_by(CorpMarketOrder.price)
        )
    ).scalars().all()
    if not rows:
        return []
    names = dict(
        (
            await db.execute(
                select(UniverseLocation.location_id, UniverseLocation.name).where(
                    UniverseLocation.location_id.in_(
                        {row.location_id for row in rows}
                    )
                )
            )
        ).all()
    )
    now = utc_now()
    return [
        {
            "order_id": row.order_id,
            "price": row.price,
            "volume_remain": row.volume_remain,
            "volume_total": row.volume_total,
            "issued": row.issued,
            "expires_at": row.issued + timedelta(days=row.duration),
            "expires_in_days": (row.issued + timedelta(days=row.duration) - now).days,
            "location_label": names.get(row.location_id, f"#{row.location_id}"),
        }
        for row in rows
    ]


def _burn_down_chart(rate: SellRate, units: int) -> str:
    """The burn-down curve as server-rendered SVG (the charts module's
    zero-dependency convention): cumulative sold over time against the
    plan's output count as the flat reference line — where the two
    meet, the campaign sold out."""
    cumulative = 0
    points: list[tuple[datetime, float]] = []
    for date, quantity, _unit_price in rate.sales:
        cumulative += quantity
        points.append((date, float(cumulative)))
    series = [
        {
            "name": "Sold (cumulative)",
            "hue": SERIES_HUES[0],
            "points": points,
        },
        {
            "name": f"Plan output ({units})",
            "hue": DE_EMPHASIS,
            "points": [(points[0][0], float(units)), (points[-1][0], float(units))],
        },
    ]
    return line_chart(series, value_format="{:g}", y_label="units sold")


async def market_presence_view(db: AsyncSession, plan: BuildPlan) -> dict | None:
    """The Market tab's listings + burn-down block (#365): everything
    the plan's output actually did on the market — sold, listed, the
    rate between them. None when neither half holds anything (a draft
    plan that has neither sold nor listed renders no block)."""
    rate = await sell_rate(
        db, plan.corporation_id, plan.target_type_id, since=plan.created_at
    )
    listings = await _live_listings(db, plan.corporation_id, plan.target_type_id)
    if rate is None and not listings:
        return None
    listed_qty = sum(row["volume_remain"] for row in listings)
    per_day = rate.per_day if rate is not None else None
    return {
        "type_id": plan.target_type_id,
        "type_name": plan.target_name,
        "units": plan.units,
        # The sold half.
        "sold": rate.sold if rate else 0,
        "proceeds": rate.proceeds if rate else 0.0,
        "first_sale": rate.first_sale if rate else None,
        "last_sale": rate.last_sale if rate else None,
        "span_hours": rate.span_hours if rate else None,
        "per_hour": rate.per_hour if rate else None,
        "per_day": per_day,
        # The listed half.
        "listings": listings,
        "listed_qty": listed_qty,
        "sold_out": rate is not None and listed_qty == 0,
        # Listed quantity against the realized rate: how long the
        # remaining listing takes to clear if the pattern holds. None
        # without a rate (never sold) or a listing (nothing to clear).
        "days_to_clear": (
            listed_qty / per_day if per_day and listed_qty else None
        ),
        "chart_svg": Markup(_burn_down_chart(rate, plan.units)) if rate else "",
        "now": utc_now(),
    }
