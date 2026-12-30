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
earlier campaign of the same type is not this plan's burn-down — and
the window CLOSES at the next campaign's export (once that plan went
on to sell) or this plan's own sold-out, whichever comes first: a
later campaign is not this plan's burn-down either, so every sold
count is plan-owned, never the type's additive total across plans.
The ledger's tags outrank the window (owner direction 2026-12-22,
the plan-7 case: a successor drafted while the predecessor still
sells opens an overlapping window the type-only heuristic cannot
split — "association matters"): a sale whose journal entry carries a
tagged revenue claim belongs to that plan and to no other, whatever
the windows read. The window heuristic attributes only the untagged
residue (_sale_counts_for_plan is the one rule, shared by the plans
list's sold bar, this block, and the sold-out pass).

The sell-rate readout is deliberately its own function — ``sell_rate``
— because it feeds beyond this block: #190's target-quantity
recommendations (the owner's worked example: 20 sold in 5 hours →
4/hour → a 3-day target is 24 × 3 × 4 = 288) and the aggregate
dashboard's sell-rate columns (#362). ``sell_through_view`` is that
composition: the realized rate beside the market's own velocity (the
M15 history candles, with the book's saturation context), shaped as
the planner entry's suggestion against the target-count stepper.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from markupsafe import Markup
from sqlalchemy import bindparam, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .charts import DE_EMPHASIS, SERIES_HUES, line_chart
from .db import utc_now
from .markets import (
    AUTO_KIND,
    HubRow,
    history_percentile_range,
    hub_ask_prices,
    hub_ask_volumes,
    hub_label,
    hub_rows,
    hub_velocity,
    market_state,
)
from .models import (
    BuildPlan,
    BuildPlanMarketReading,
    BuildPlanNode,
    CorpMarketOrder,
    UniverseLocation,
    WalletJournal,
    WalletTransaction,
)
from .plans import resolve_pinned_market
from .sourcing import sale_recommendation
from .wallet import observed_market_rates, realized_ledger, tagged_transaction_plans

OWNER_CORPORATION = "corporation"

# The plan statuses past the build (#387's state machine): sales,
# finished, archived. The complete action moved the plan into sales —
# the relist suggestion and the markets-to-target comparison read from
# there onward.
POST_BUILD_STATUSES = ("sales", "finished", "archived")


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
    until: datetime | None = None,
) -> SellRate | None:
    """The corporation's realized sell rate for one type (#365's
    third slice, #190's input): the sell-side wallet transactions of
    the type summed into the burn-down facts. `since` bounds the
    campaign window's open end (the plan block passes the plan's
    export date) and `until` its close (the campaign-window rule: the
    next campaign's export or the plan's own sold-out); None on
    either side reads that direction unbounded — the whole synced
    history, or to the synced present. None when nothing sold —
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
    if until is not None:
        conditions.append(WalletTransaction.date <= until)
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
    return _aggregate_rate(
        type_id,
        [(row.date, row.quantity, row.unit_price) for row in rows],
    )


def break_even_composition(
    *,
    units: int,
    basis_total: float | None,
    sale_rate: float | None,
    listing_rate: float | None,
    floor_ask: float | None,
    range_low: float | None,
    range_high: float | None,
    realized_average: float | None,
    book_qty: float | None,
    market_per_day: float | None,
) -> dict:
    """The break-even & sell-likely composition (owner direction
    2026-12-23): what the plan's output must LIST FOR at its pinned
    market to cover the realized basis after the observed drag, the
    price likely to sell there, and the honest verdict when the market
    cannot support a positive price.

    - **drag** — the observed rates' sum; either rate unknown leaves
      the break-even unread (never a guessed number) while the known
      half still shows.
    - **break_even** — the basis per unit over (1 − drag): the list
      price whose full sell-through nets the basis exactly.
    - **target** — the market's own clearing signal bounded below by
      break-even: the 30-day band's middle where candles exist, the
      campaign's realized average (or the floor ask) where they
      don't. When break-even sits above the signal's ceiling
      (range_high, or the signal itself at a structure) the market
      cannot clear a positive price — `feasible` reads False and
      target stays None, the verdict for the readout to state
      plainly.
    - **days_to_clear** — the book over the market's (or the
      campaign's own) pace, where either holds a number.
    """
    drag = (
        sale_rate + listing_rate
        if sale_rate is not None and listing_rate is not None
        else None
    )
    basis_per_unit = basis_total / units if basis_total is not None and units else None
    break_even = (
        basis_per_unit / (1 - drag)
        if basis_per_unit is not None and drag is not None and drag < 1
        else None
    )
    # The market's own clearing signal: the candle band's middle at a
    # region market, the campaign's realized average (then the floor
    # ask) at a structure — where candles cannot exist.
    if range_low is not None and range_high is not None:
        signal = (range_low + range_high) / 2
        signal_label = "band"
        signal_top = range_high
    elif realized_average is not None:
        signal = realized_average
        signal_label = "realized"
        signal_top = realized_average
    elif floor_ask is not None:
        signal = floor_ask
        signal_label = "floor"
        signal_top = floor_ask
    else:
        signal = signal_label = signal_top = None
    if break_even is None:
        # The drag or the basis is unread — the market's signal still
        # shows, its positive-ness unverifiable.
        feasible = None
        target = signal
    elif signal_top is None:
        # No market signal at all — the break-even floor stands alone;
        # whether it clears is unknown.
        feasible = None
        target = break_even
    else:
        feasible = break_even <= signal_top
        target = max(break_even, signal) if feasible else None
    net_at_target = (
        target * (1 - drag) - basis_per_unit
        if target is not None and drag is not None and basis_per_unit is not None
        else None
    )
    floor_net = (
        floor_ask * (1 - drag) - basis_per_unit
        if floor_ask is not None and drag is not None and basis_per_unit is not None
        else None
    )
    return {
        "sale_rate": sale_rate,
        "listing_rate": listing_rate,
        "drag": drag,
        "basis_total": basis_total,
        "basis_per_unit": basis_per_unit,
        "break_even": break_even,
        "signal": signal,
        "signal_label": signal_label,
        "target": target,
        "feasible": feasible,
        "net_at_target": net_at_target,
        "floor_net": floor_net,
        "days_to_clear": (
            book_qty / market_per_day if book_qty and market_per_day else None
        ),
    }


def _aggregate_rate(
    type_id: int, rows: list[tuple[datetime, int, float]]
) -> SellRate | None:
    """The SellRate aggregation over (date, quantity, unit_price)
    ascending — the shared tail of the type-level rate and the
    plan-owned one."""
    if not rows:
        return None
    sold = 0
    proceeds = 0.0
    sales: list[tuple[datetime, int, float]] = []
    for date, quantity, unit_price in rows:
        sold += quantity
        proceeds += quantity * unit_price
        sales.append((date, quantity, unit_price))
    first_sale, last_sale = rows[0][0], rows[-1][0]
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


def _sale_counts_for_plan(
    row,
    plan: BuildPlan,
    tx_plans: dict[int, int],
    heuristic_end: datetime | None,
) -> bool:
    """The tag-first attribution rule (owner direction 2026-12-22, the
    live plan-7 case) — one sale row against one plan, the single
    rule the plans list's sold bar, the Market tab's burn-down, and
    the sold-out pass all read:

    - tagged to ANOTHER plan: never counts — the ledger's revenue
      claim is the owner's explicit association, and two overlapping
      campaigns of one type never read each other's tagged sales;
    - tagged to THIS plan: counts within the plan's OWN bounds —
      export on the open end, its sold-out stamp on the close. The
      tag overrides the successor-export heuristic (explicit
      association beats the time window) but not the plan's own
      sold-out freeze (the 2026-12-17 recorded rule: late stragglers
      belong to the ledger's tagging, never the bar);
    - untagged: the campaign-window heuristic, unchanged — bounded at
      the next campaign's export or this plan's sold-out, whichever
      comes first.
    """
    owner = tx_plans.get(row.transaction_id)
    if owner is not None and owner != plan.id:
        return False
    if row.date < plan.created_at:
        return False
    end = plan.finished_at if owner == plan.id else heuristic_end
    return end is None or row.date <= end


async def plan_sell_rate(db: AsyncSession, plan: BuildPlan) -> SellRate | None:
    """The plan-OWNED sell rate: sell_rate's facts over the tag-first
    attribution — the burn-down's sold half belongs to the plan's
    campaign (never the type's additive total, never another
    campaign's tagged sales). The Market tab's block, the plans
    list's sold bar, and the sold-out pass read this same rule, so
    the surfaces never disagree. None when nothing sold (the same
    honest absence sell_rate reads).

    #480: the contract half joins here — the associated contract's
    completion payment (the corp journal's positive
    contract_price_payment entries, context_id naming the contract,
    inside the plan's own bounds — the sold-out freeze holds, late
    stragglers belong to the ledger's tagging, never the bar)
    composes as one synthetic sale row: the snapshotted units at the
    payment's realized average. Every sold surface reads it beside
    the market sales by construction."""
    if plan.corporation_id is None:
        return None
    window_end = (await campaign_window_ends(db, [plan])).get(plan.id)
    tx_plans = await tagged_transaction_plans(
        db, OWNER_CORPORATION, plan.corporation_id
    )
    rows = (
        await db.execute(
            select(
                WalletTransaction.date,
                WalletTransaction.quantity,
                WalletTransaction.unit_price,
                WalletTransaction.transaction_id,
            )
            .where(
                WalletTransaction.owner_type == OWNER_CORPORATION,
                WalletTransaction.owner_id == plan.corporation_id,
                WalletTransaction.type_id == plan.target_type_id,
                WalletTransaction.is_buy.is_(False),
                WalletTransaction.date >= plan.created_at,
            )
            .order_by(WalletTransaction.date, WalletTransaction.transaction_id)
        )
    ).all()
    sales = [
        (row.date, row.quantity, row.unit_price)
        for row in rows
        if _sale_counts_for_plan(row, plan, tx_plans, window_end)
    ]
    # #480: the contract half — the associated contract's completion
    # payment joins as one synthetic sale (the snapshotted units at
    # the payment's realized average), so the burn-down's curve, the
    # sold count, and the sold-out pass all read it identically.
    if plan.contract_id is not None and plan.contract_units:
        contract_rows = (
            await db.execute(
                select(
                    WalletJournal.date,
                    WalletJournal.amount,
                    WalletJournal.entry_id,
                )
                .where(
                    WalletJournal.owner_type == OWNER_CORPORATION,
                    WalletJournal.owner_id == plan.corporation_id,
                    WalletJournal.context_id == plan.contract_id,
                    WalletJournal.ref_type == "contract_price_payment_corp",
                    WalletJournal.amount > 0,
                    WalletJournal.date >= plan.created_at,
                )
                .order_by(WalletJournal.date, WalletJournal.entry_id)
            )
        ).all()
        in_bounds = [
            row
            for row in contract_rows
            if plan.finished_at is None or row.date <= plan.finished_at
        ]
        if in_bounds:
            proceeds = sum(row.amount for row in in_bounds)
            sales.append(
                (
                    in_bounds[-1].date,
                    plan.contract_units,
                    proceeds / plan.contract_units,
                )
            )
            sales.sort(key=lambda sale: sale[0])
    return _aggregate_rate(plan.target_type_id, sales)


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


async def campaign_window_ends(
    db: AsyncSession, plans: list[BuildPlan]
) -> dict[int, datetime | None]:
    """The close of each plan's campaign window: where its own sales
    stop counting (the plan-owned rule — the sold count belongs to
    the plan, never to the type's additive total). The earliest of
    two bounds wins:

    - the NEXT campaign's export — a later plan of the same
      (corporation, target type) that went on to sell (its
      completion stamp, whatever its status since: an
      abandoned-from-sales plan still started a campaign). A draft or
      active export never closes the window — that plan hasn't sold
      anything yet, so the predecessor's sales are still its own.
    - the plan's own sold-out stamp (finished/archived): the late
      stragglers belong to the ledger's tagging, and a retired
      record's bar never reads the market again.

    None: the window is open — a selling plan with no successor
    campaign yet."""
    if not plans:
        return {}
    keys = {
        (plan.corporation_id, plan.target_type_id)
        for plan in plans
        if plan.corporation_id is not None
    }
    ends: dict[int, datetime | None] = {plan.id: plan.finished_at for plan in plans}
    if not keys:
        return ends
    # The campaigns of the page's keys — export-ordered, every plan
    # that started selling regardless of current status. The cross of
    # the corporation and type filters is wider than the exact keys,
    # so the membership check keeps them honest.
    rows = (
        await db.execute(
            select(
                BuildPlan.corporation_id,
                BuildPlan.target_type_id,
                BuildPlan.created_at,
            ).where(
                BuildPlan.corporation_id.in_(
                    {corporation_id for corporation_id, _type_id in keys}
                ),
                BuildPlan.target_type_id.in_({type_id for _c, type_id in keys}),
                BuildPlan.completed_at.is_not(None),
            )
        )
    ).all()
    exports_by_key: dict[tuple[int, int], list[datetime]] = {}
    for corporation_id, type_id, created_at in rows:
        if (corporation_id, type_id) in keys:
            exports_by_key.setdefault((corporation_id, type_id), []).append(created_at)
    for exports in exports_by_key.values():
        exports.sort()
    for plan in plans:
        if plan.corporation_id is None:
            continue
        successor = next(
            (
                export
                for export in exports_by_key.get(
                    (plan.corporation_id, plan.target_type_id), []
                )
                if export > plan.created_at
            ),
            None,
        )
        end = ends[plan.id]
        if successor is not None and (end is None or successor < end):
            ends[plan.id] = successor
    return ends


async def plan_sold_counts(db: AsyncSession, plans: list[BuildPlan]) -> dict[int, int]:
    """The plans list's sold bar (#395, owner direction 2026-12-17):
    the sell-down count per plan, batched over the post-build rows —
    the same wallet-transactions join the Market tab's burn-down reads
    (the corporation's sell-side transactions of the target type),
    each plan attributed by the tag-first rule (_sale_counts_for_plan:
    the ledger's revenue tags own their sales, the campaign window
    keeps the untagged residue). The list's bar and the detail's
    burn-down never disagree, and two campaigns of one type never
    read each other's sales — the count is plan-owned, never the
    type's additive total."""
    if not plans:
        return {}
    corporation_ids = {
        plan.corporation_id for plan in plans if plan.corporation_id is not None
    }
    type_ids = {plan.target_type_id for plan in plans}
    earliest = min(plan.created_at for plan in plans)
    ends = await campaign_window_ends(db, plans)
    ownership = {
        corporation_id: await tagged_transaction_plans(
            db, OWNER_CORPORATION, corporation_id
        )
        for corporation_id in corporation_ids
    }
    rows = (
        await db.execute(
            select(
                WalletTransaction.owner_id,
                WalletTransaction.type_id,
                WalletTransaction.date,
                WalletTransaction.quantity,
                WalletTransaction.transaction_id,
            )
            .where(
                WalletTransaction.owner_type == OWNER_CORPORATION,
                WalletTransaction.owner_id.in_(corporation_ids),
                WalletTransaction.type_id.in_(type_ids),
                WalletTransaction.is_buy.is_(False),
                WalletTransaction.date >= earliest,
            )
            .order_by(WalletTransaction.date, WalletTransaction.transaction_id)
        )
    ).all()
    by_key: dict[tuple[int, int], list] = {}
    for row in rows:
        by_key.setdefault((row.owner_id, row.type_id), []).append(row)
    return {
        plan.id: (
            sum(
                row.quantity
                for row in by_key.get(
                    (plan.corporation_id, plan.target_type_id), []
                )
                if _sale_counts_for_plan(
                    row,
                    plan,
                    ownership.get(plan.corporation_id, {}),
                    ends[plan.id],
                )
            )
            if plan.corporation_id is not None
            else 0
        )
        for plan in plans
    }


async def listing_hub(db: AsyncSession, plan: BuildPlan) -> "HubRow | None":
    """The station the campaign lists at (#567, extracted from the
    relist flow's own resolution): the pinned sell market — an AUTO
    pin (or an unpinned plan) has no single book, so it resolves to
    the RECOMMENDED sale location, the same walk the Market tab's
    sale block renders, and falls back to the default region hub when
    nothing lists the target. None when nothing resolves."""
    hub = await resolve_pinned_market(db, plan.market_json)
    if hub is not None and hub.kind == AUTO_KIND:
        # #490: an auto pin (or the auto default for an unpinned
        # plan) has no single book — the pricing facts read at the
        # RECOMMENDED sale location, the same walk the Market
        # tab's sale block renders.
        hubs = [row for row in await hub_rows(db) if row.enabled]
        rec = await sale_recommendation(
            db, hubs, plan.target_type_id, plan.units or 1
        )
        if rec.recommended is not None:
            hub = rec.recommended.hub
        else:
            # No enabled hub lists the target — the pricing facts
            # read at the default region hub (the liquidity
            # reference), rendering their absence as the pinned
            # path always did.
            _rows, chosen, _default = await market_state(
                db, {}, auto_default=False
            )
            hub = chosen
    return hub


async def plan_break_even_floor(
    db: AsyncSession, plan: BuildPlan, ledger: dict
) -> dict | None:
    """#567 (the owner's definition, refining #565's tile): what the
    plan's output can LIST FOR — at the station the campaign lists
    at, that station's observed taxes included — so the build pays
    for itself with zero profit or loss: the per-item floor sell
    rate.

    - **The basis** is the ledger's own accounting: install (the
      captured fees, the pinned estimate before any land) + expenses
      (tagged + inferred — #565's raw-material rule, the realized
      overriding the estimate per type). A pre-build plan composes
      from its estimate halves; a finished one from what the tags,
      the imputation, and the captured fees say it cost.
    - **The taxes** are the station's OBSERVED rates — the wallet's
      own record (the sale levy + the listing levy, never CCP's
      formulas) — read where the listing hub is a structure with
      located sales/orders of the target type. A region hub, or an
      unobserved book, reads the NET floor (before taxes) with the
      degrade named: never a guessed rate.
    - **The floor** is basis ÷ units over (1 − drag) — the ask whose
      full sell-through nets the basis exactly.

    None when nothing composes (no units, no basis, no hub)."""
    if not plan.units or plan.corporation_id is None:
        return None
    install = ledger["install_actual"] or ledger["install_estimated"]
    expenses = ledger["expense_total"]
    basis = install + expenses
    if not basis:
        return None
    hub = await listing_hub(db, plan)
    if hub is None:
        return None
    sale_rate = None
    listing_rate = None
    if hub.kind == "structure":
        rates = await observed_market_rates(
            db, plan.corporation_id, hub.location_id, plan.target_type_id
        )
        if rates.sale_rate is not None and rates.listing_rate is not None:
            sale_rate = rates.sale_rate
            listing_rate = rates.listing_rate
    drag = (
        sale_rate + listing_rate
        if sale_rate is not None and listing_rate is not None
        else None
    )
    gross = drag is not None and drag < 1
    per_unit = basis / plan.units
    return {
        "hub_label": hub_label(hub),
        "install_basis": install,
        "expense_basis": expenses,
        "basis_total": basis,
        "sale_rate": sale_rate,
        "listing_rate": listing_rate,
        "drag": drag if gross else None,
        "break_even_per": per_unit / (1 - drag) if gross else per_unit,
        "break_even_total": basis / (1 - drag) if gross else basis,
        "gross": gross,
    }


async def market_presence_view(db: AsyncSession, plan: BuildPlan) -> dict | None:
    """The Market tab's burn-down block (#365, the 2026-12-23 rework):
    what the plan's own campaign did on the market — sold, proceeds,
    the realized rate. The listed half MOVED to the analytics surfaces
    (owner direction 2026-12-23: the corp's live orders are the
    market's state, not one plan's — the same type's orders can belong
    to another campaign, and the plan tab never shows another plan's
    state); the book context the break-even needs reads the hub's ask
    book instead. None when nothing renders: a pre-build plan that has
    not sold, and a post-build plan with neither sales nor a pinned
    market.

    For a plan past the build — sales, finished, or archived — the
    block also carries the **relist suggestion** (#362's market-facing
    expansion, owner direction 2026-12-15: "suggest sell prices for
    our commodities after they are marked as completed") and the
    **break-even readout** (owner direction 2026-12-23): the pricing
    facts at the plan's pinned market — the current floor ask, the
    30-day 5th–95th percentile range, the realized average per unit,
    the observed drag, and the break-even list price — fixed-template
    slots, the price stays the owner's. A freshly completed plan
    renders the readout before its first sale."""
    # The plan-owned sold half (the tag-first rule,
    # _sale_counts_for_plan): the same rule the plans list's sold bar
    # and the sold-out pass read, so the surfaces never disagree.
    rate = await plan_sell_rate(db, plan)
    relist = None
    if plan.status in POST_BUILD_STATUSES:
        # The listing station (#567's extraction): the pinned sell
        # market, the Auto pin resolving to the recommended sale
        # location, the default region hub as the fallback.
        hub = await listing_hub(db, plan)
        if hub is not None:
            if hub.kind == "structure":
                floor_ask = (
                    await hub_ask_prices(
                        db, None, [plan.target_type_id], location_id=hub.location_id
                    )
                ).get(plan.target_type_id)
                low = high = None  # history is region-keyed
            else:
                floor_ask = (
                    await hub_ask_prices(db, hub.region_id, [plan.target_type_id])
                ).get(plan.target_type_id)
                bracket = await history_percentile_range(
                    db, hub.region_id, plan.target_type_id
                )
                low, high = bracket if bracket else (None, None)
            realized_average = (
                rate.proceeds / rate.sold if rate is not None and rate.sold else None
            )
            relist = {
                "hub_label": hub_label(hub),
                "floor_ask": floor_ask,
                "range_low": low,
                "range_high": high,
                "realized_average": realized_average,
            }
            # The break-even readout (owner direction 2026-12-23): the
            # observed drag at the pinned market, the realized basis,
            # the break-even list price, the sell-likely target, and
            # the honest verdict when the market cannot clear a
            # positive price. Observed rates are LOCATED — a structure
            # market's location keys them; region hubs degrade (the
            # candles carry no per-station drag).
            rates = None
            book_qty = None
            market_per_day = None
            if hub.kind == "structure":
                rates = await observed_market_rates(
                    db, plan.corporation_id, hub.location_id, plan.target_type_id
                )
                book_qty = (
                    await hub_ask_volumes(
                        db, None, [plan.target_type_id], location_id=hub.location_id
                    )
                ).get(plan.target_type_id)
            else:
                market_per_day, _candle_days = await _candle_velocity(
                    db, hub.region_id, plan.target_type_id, window_days=30
                )
                book_qty = (
                    await hub_ask_volumes(db, hub.region_id, [plan.target_type_id])
                ).get(plan.target_type_id)
            nodes = (
                (
                    await db.execute(
                        select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
                    )
                )
                .scalars()
                .all()
            )
            ledger = await realized_ledger(db, plan, list(nodes))
            relist["break_even"] = break_even_composition(
                units=plan.units,
                basis_total=(
                    # #565: the break-even basis carries the
                    # raw-material accounting — tagged plus imputed —
                    # beside the install actual.
                    ledger["expense_total"]
                    + (ledger["install_actual"] or ledger["install_estimated"])
                ),
                sale_rate=rates.sale_rate if rates else None,
                listing_rate=rates.listing_rate if rates else None,
                floor_ask=floor_ask,
                range_low=low,
                range_high=high,
                realized_average=realized_average,
                book_qty=book_qty,
                market_per_day=market_per_day
                or (rate.per_day if rate is not None else None),
            )
    if rate is None and relist is None:
        return None
    # The cumulative series the panel backgrounds draw (#387 slice 4,
    # owner direction 2026-12-17): sold units and proceeds over the
    # campaign, from the rate's own sales points — the over-time graph
    # behind the instantaneous tile values.
    cumulative_units: list[tuple[datetime, float]] = []
    cumulative_proceeds: list[tuple[datetime, float]] = []
    if rate is not None:
        units_seen = 0
        money_seen = 0.0
        for date, quantity, unit_price in rate.sales:
            units_seen += quantity
            money_seen += quantity * unit_price
            cumulative_units.append((date, float(units_seen)))
            cumulative_proceeds.append((date, money_seen))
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
        "per_day": rate.per_day if rate else None,
        "relist": relist,
        "chart_svg": Markup(_burn_down_chart(rate, plan.units)) if rate else "",
        "cumulative_units": cumulative_units,
        "cumulative_proceeds": cumulative_proceeds,
        "now": utc_now(),
    }


async def expected_returns_view(
    db: AsyncSession, plans: list[BuildPlan]
) -> dict[int, dict | None]:
    """The campaign table's Expected column (owner direction
    2026-12-23): what the campaign was expected to return — the
    at-calculation pin, frozen at export (the sell side, the total
    input bill, install — the same walk the Market panel runs),
    refined by the one piece the estimate could not know: the
    market's OBSERVED drag (sales tax, SCC surcharge, broker fees)
    at the plan's pinned market. expected_net = pin.profit −
    pin.sell_value × drag; without an observed drag the frozen
    estimate stands, labeled gross; without a pin (a reading that
    never resolved) the column reads nothing — never a guessed
    number. The pin IS the stored original estimate — no new record
    — and realized − expected becomes the estimate-accuracy read the
    refinement wanted."""
    if not plans:
        return {}
    pins = {
        row.plan_id: row
        for row in (
            await db.execute(
                select(BuildPlanMarketReading).where(
                    BuildPlanMarketReading.kind == "calculation",
                    BuildPlanMarketReading.plan_id.in_([p.id for p in plans]),
                )
            )
        ).scalars()
    }
    out: dict[int, dict | None] = {}
    for plan in plans:
        pin = pins.get(plan.id)
        if pin is None or pin.profit is None:
            out[plan.id] = None
            continue
        drag = None
        hub = await resolve_pinned_market(db, plan.market_json)
        if (
            hub is not None
            and hub.kind == "structure"
            and plan.corporation_id is not None
        ):
            rates = await observed_market_rates(
                db, plan.corporation_id, hub.location_id, plan.target_type_id
            )
            if rates.sale_rate is not None and rates.listing_rate is not None:
                drag = rates.sale_rate + rates.listing_rate
        out[plan.id] = {
            "sell_per": pin.sell_per,
            "sell_value": pin.sell_value,
            # The frozen estimate, gross of drag.
            "profit": pin.profit,
            "drag": drag,
            "expected_net": (
                pin.profit - (pin.sell_value or 0.0) * drag
                if drag is not None
                else pin.profit
            ),
        }
    return out


def sales_projection(
    *,
    units: int,
    sold: int,
    proceeds: float,
    per_day: float | None,
    costs: float,
    fallback_price: float | None = None,
    now: datetime | None = None,
) -> dict | None:
    """The sell-down's realization projection (#387 slice 4, owner
    direction 2026-12-17): where the campaign's money stands against
    where it lands — the potential realized gain at full sell-through,
    the status toward it (the wallet's sales covering the cost basis),
    and the rate-based timeline to break even and to full realization.

    The composition (each half the surface it belongs to):

    - **Costs** are the realized LEDGER's basis — install actual +
      tagged expenses. The ledger's net (its tile) counts only TAGGED
      revenue, so during the sell-down it reads the untagged gap; the
      wallet's transactions (the presence block's own ground truth)
      are the money that actually arrived. The recovery slot reads
      the wallet's basis and says so — the bridging note is the
      point ("tag the sales to carry them into the net").
    - **Price** is the campaign's realized average per unit
      (proceeds ÷ sold — this campaign, not the book); nothing sold
      yet falls back to the pinned market's floor ask. No basis at
      all reads None — never a guessed number (the degrade
      convention).
    - **Timeline** divides the remaining units by the realized sell
      rate — the burn-down's own "if the pattern holds" pace. No
      rate leaves the date slots None.

    The never-reaches case (the owner's plan/1 shape): break even
    needs `costs / price` units of OUTPUT — when that exceeds the
    plan's own count, the full sell-through still projects a net
    LOSS, and `breakeven_reachable` reads False for the readout to
    state plainly. `sold` past the target reads zero remaining —
    the tick's sold-out pass takes it from there."""

    price = proceeds / sold if sold else fallback_price
    if not price:
        return None
    now = now or utc_now()
    remaining_units = max(0, units - sold)
    # The full sell-through at the campaign's own pace.
    potential_net = units * price - costs
    # Break even as OUTPUT: the units whose sales cover the costs.
    breakeven_units = costs / price
    breakeven_reachable = breakeven_units <= units
    # From here: the revenue still needed over the price, in units
    # and then days at the realized rate. Negative need reads as
    # passed (the wallet's sales already cover the basis).
    breakeven_gap = costs - proceeds
    breakeven_remaining_units = (
        max(0.0, breakeven_gap) / price if breakeven_gap > 0 else 0.0
    )
    breakeven_passed = breakeven_gap <= 0
    breakeven_in_days = (
        breakeven_remaining_units / per_day
        if per_day and not breakeven_passed
        else None
    )
    full_in_days = remaining_units / per_day if per_day and remaining_units else None
    return {
        "price": price,
        "costs": costs,
        "proceeds": proceeds,
        # The wallet-basis status toward the potential: the sales
        # money covering the cost basis. None with no costs to
        # recover (nothing tagged — the ledger reads empty).
        "recovery": (
            min(proceeds / costs * 100.0, 999.0) if costs > 0 else None
        ),
        "potential_net": potential_net,
        "breakeven_units": breakeven_units,
        "breakeven_reachable": breakeven_reachable,
        "breakeven_passed": breakeven_passed,
        "breakeven_remaining_units": breakeven_remaining_units,
        "breakeven_in_days": breakeven_in_days,
        "breakeven_at": (
            now + timedelta(days=breakeven_in_days)
            if breakeven_in_days is not None
            else None
        ),
        "remaining_units": remaining_units,
        "full_in_days": full_in_days,
        "full_at": (
            now + timedelta(days=full_in_days) if full_in_days is not None else None
        ),
    }


async def current_orders_view(
    db: AsyncSession, corporation_id: int | None
) -> list[dict]:
    """The corporation's live orders (#362's order tracking, riding
    #365's sync): buy and sell side by side — what's on the books right
    now, with type names, location names, and the derived expiry.
    Sells first (the burn-down's listed half), then buys, each by type
    and price. Empty when the sync hasn't landed rows (the honest
    absence, rendered as such)."""
    if corporation_id is None:
        return []
    rows = (
        await db.execute(
            select(CorpMarketOrder)
            .where(
                CorpMarketOrder.owner_type == OWNER_CORPORATION,
                CorpMarketOrder.owner_id == corporation_id,
            )
            .order_by(
                CorpMarketOrder.is_buy_order,
                CorpMarketOrder.type_id,
                CorpMarketOrder.price,
            )
        )
    ).scalars().all()
    if not rows:
        return []
    names = dict(
        (
            await db.execute(
                text(
                    "SELECT typeID, typeName FROM sde_invTypes"
                    " WHERE typeID IN :ids"
                ).bindparams(
                    bindparam(
                        "ids", sorted({row.type_id for row in rows}), expanding=True
                    )
                )
            )
        ).all()
    )
    locations = dict(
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
            "type_id": row.type_id,
            "type_name": names.get(row.type_id, f"#{row.type_id}"),
            "is_buy": row.is_buy_order,
            "price": row.price,
            "volume_remain": row.volume_remain,
            "volume_total": row.volume_total,
            "issued": row.issued,
            "expires_in_days": (row.issued + timedelta(days=row.duration) - now).days,
            "location_label": locations.get(
                row.location_id, f"#{row.location_id}"
            ),
            "wallet_division": row.wallet_division,
        }
        for row in rows
    ]


async def _candle_velocity(
    db: AsyncSession, region_id: int, type_id: int, *, window_days: int
) -> tuple[float | None, int]:
    """The type's daily traded volume at a region: the window's total
    volume over the window width in calendar days (a no-trade day has
    no row and still counts its zero — the in-game 30-day read's
    average; the trading-day count rides as sparseness context,
    never the divisor). (None, 0) when the window holds nothing. The
    shared velocity read behind #190's sell-through suggestion and
    #362's markets-to-target comparison — hub_velocity's
    single-type shape."""
    velocity = await hub_velocity(
        db, region_id, [type_id], window_days=window_days
    )
    return velocity.get(type_id, (None, 0))


async def sell_through_view(
    db: AsyncSession,
    corporation_id: int | None,
    hub: HubRow | None,
    type_id: int,
    *,
    horizon_days: int = 3,
    window_days: int = 30,
) -> dict | None:
    """The target-count suggestion (#190): the realized sell rate
    (#365) composed with the market's own velocity (the M15 history
    candles) and the book's saturation context — surfaced beside the
    planner's target-count stepper, advisory only (the count stays the
    owner's input, never auto-applied).

    The suggestion follows the owner's worked example exactly: 20 sold
    in 5 hours → 4/hour → a 3-day target is 24 × 3 × 4 = 288 — the
    realized rate when the corporation has sales history, the market's
    window-averaged pace when it doesn't (a rate the reader can
    discount, never a fabricated middle). None when neither signal
    holds anything (no sales, no candles, no book at an unchosen
    market)."""
    # The realized half: the corporation's own sales of the type over
    # the recent window (a year-old burst is not the current pace).
    realized = await sell_rate(
        db,
        corporation_id,
        type_id,
        since=utc_now() - timedelta(days=window_days),
    )
    # The market half: the type's daily traded volume at the selected
    # hub over the window width in calendar days (a no-trade day has
    # no row and still counts its zero — the in-game 30-day read's
    # average), plus the sell book's outstanding volume as the
    # saturation context. History is region-keyed: a player market's
    # book reads, its candles can't.
    market_per_day = None
    market_days = 0
    book_qty = None
    if hub is not None:
        if hub.kind == "structure":
            book_qty = (
                await hub_ask_volumes(db, None, [type_id], location_id=hub.location_id)
            ).get(type_id)
        else:
            market_per_day, market_days = await _candle_velocity(
                db, hub.region_id, type_id, window_days=window_days
            )
            book_qty = (
                await hub_ask_volumes(db, hub.region_id, [type_id])
            ).get(type_id)
    if realized is None and market_per_day is None and not book_qty:
        return None
    per_day = realized.per_day if realized is not None else None
    # The saturation read: how long the current book takes to clear at
    # the market's pace — a full book lengthens the sell horizon.
    book_days = (
        book_qty / market_per_day if book_qty and market_per_day else None
    )
    suggested = None
    if per_day is not None:
        suggested = int(round(per_day * horizon_days))
    elif market_per_day is not None:
        suggested = int(round(market_per_day * horizon_days))
    return {
        "realized": realized,
        "per_day": per_day,
        "suggested": suggested,
        # Which signal drove the suggestion: the corporation's own
        # pace, or the market's full-pace ceiling (no sales history).
        "at_market_pace": realized is None,
        "market_per_day": market_per_day,
        "market_days": market_days,
        "book_qty": book_qty,
        "book_days": book_days,
        "horizon_days": horizon_days,
        "window_days": window_days,
    }


# --- #362's named remainder: the markets-to-target comparison ------------------


async def markets_to_target_view(
    db: AsyncSession,
    type_id: int,
    *,
    window_days: int = 30,
) -> list[dict]:
    """One type compared across every enabled hub (#362's last named
    remainder, owner direction 2026-12-15: "markets to target for
    sale"): where it PAYS best (the floor ask you'd list against),
    where it MOVES (the 30-day traded volume), and how fast the book
    clears (the outstanding sell volume against that pace — a full
    book lengthens the horizon even where the ask is high). Best
    paying first; hubs with no ask on the book read after (you'd set
    the price there). Structure hubs read their books but not their
    candles — history is region-keyed, so their velocity and range
    degrade honestly (the #190 precedent). The sort IS the suggestion
    — computed states, never editorial prose."""
    rows: list[dict] = []
    for hub in await hub_rows(db):
        if not hub.enabled:
            continue
        if hub.kind == "structure":
            asks = await hub_ask_prices(
                db, None, [type_id], location_id=hub.location_id
            )
            volumes = await hub_ask_volumes(
                db, None, [type_id], location_id=hub.location_id
            )
            per_day = None
            candle_days = 0
            low = high = None
        else:
            asks = await hub_ask_prices(db, hub.region_id, [type_id])
            volumes = await hub_ask_volumes(db, hub.region_id, [type_id])
            per_day, candle_days = await _candle_velocity(
                db, hub.region_id, type_id, window_days=window_days
            )
            bracket = await history_percentile_range(db, hub.region_id, type_id)
            low, high = bracket if bracket else (None, None)
        book_qty = volumes.get(type_id)
        rows.append(
            {
                "hub_label": hub_label(hub),
                "floor_ask": asks.get(type_id),
                "book_qty": book_qty,
                "market_per_day": per_day,
                "market_days": candle_days,
                "book_days": (
                    book_qty / per_day if book_qty and per_day else None
                ),
                "range_low": low,
                "range_high": high,
                "is_structure": hub.kind == "structure",
            }
        )
    # Best paying first; unpriced books (no ask) last, name-ordered.
    rows.sort(
        key=lambda row: (
            row["floor_ask"] is None,
            -(row["floor_ask"] or 0.0),
            row["hub_label"],
        )
    )
    return rows


async def markets_to_target_types(
    db: AsyncSession, corporation_id: int | None
) -> list[dict]:
    """The commodities the corporation is positioned to sell — the
    deliveries type list: the types with live sell orders
    (relistable stock on the books), the plans delivered in the LAST
    30 DAYS (the built stock, owner direction 2026-12-17: the
    section answers "what did we just build and what's listed now" —
    older completions drop off, and their live listings keep the type
    present through the listed half, so both the entries and their
    context chips stay bounded), and the ACTIVE campaigns still
    building (the expanded scope, owner direction 2026-12-24: the
    Hauling screen's Deliveries tab answers what's COMING too, the
    finished-product legs before they exist), deduped. Each entry
    carries the display facts (name, the listing badge, the
    delivered-campaign count linking to the filtered per-plan view,
    the building-campaign count) and the per-hub comparison rows.
    Empty when no source holds a type — the section renders nothing,
    the honest absence."""
    if corporation_id is None:
        return []
    listed = (
        await db.execute(
            select(
                CorpMarketOrder.type_id,
                func.sum(CorpMarketOrder.volume_remain),
                func.count(CorpMarketOrder.order_id),
            )
            .where(
                CorpMarketOrder.owner_type == OWNER_CORPORATION,
                CorpMarketOrder.owner_id == corporation_id,
                CorpMarketOrder.is_buy_order.is_(False),
            )
            .group_by(CorpMarketOrder.type_id)
        )
    ).all()
    plan_columns = (
        BuildPlan.target_type_id,
        BuildPlan.target_name,
        BuildPlan.name,
        BuildPlan.units,
        BuildPlan.status,
    )
    plans = (
        await db.execute(
            select(*plan_columns)
            .where(
                BuildPlan.status.in_(POST_BUILD_STATUSES),
                BuildPlan.target_type_id.is_not(None),
                BuildPlan.completed_at.is_not(None),
                BuildPlan.completed_at
                >= utc_now() - timedelta(days=30),
            )
            .order_by(BuildPlan.completed_at.desc().nulls_last(), BuildPlan.id)
        )
    ).all()
    building = (
        await db.execute(
            select(*plan_columns)
            .where(
                BuildPlan.status == "active",
                BuildPlan.target_type_id.is_not(None),
            )
            .order_by(BuildPlan.id)
        )
    ).all()
    type_ids = {row.type_id for row in listed} | {
        row.target_type_id for row in plans
    } | {row.target_type_id for row in building}
    if not type_ids:
        return []
    names = dict(
        (
            await db.execute(
                text(
                    "SELECT typeID, typeName FROM sde_invTypes"
                    " WHERE typeID IN :ids"
                ).bindparams(
                    bindparam("ids", sorted(type_ids), expanding=True)
                )
            )
        ).all()
    )
    listed_by_type = {row.type_id: row for row in listed}
    plans_by_type: dict[int, list] = {}
    for row in plans:
        plans_by_type.setdefault(row.target_type_id, []).append(row)
    building_by_type: dict[int, list] = {}
    for row in building:
        building_by_type.setdefault(row.target_type_id, []).append(row)
    entries = []
    for type_id in sorted(type_ids, key=lambda t: names.get(t, f"#{t}")):
        entry = {
            "type_id": type_id,
            "name": names.get(type_id, f"#{type_id}"),
            "listed_qty": None,
            "listed_orders": 0,
            # The bounded campaign context (owner direction
            # 2026-12-17): one linked count, never per-plan chips —
            # the drill-down (?target=) carries the campaigns.
            "plan_count": 0,
            "plan_units": 0,
            # The expanded scope (owner direction 2026-12-24): what's
            # still building — the deliveries that don't exist yet.
            "active_count": 0,
            "active_units": 0,
            "rows": await markets_to_target_view(db, type_id),
        }
        listing = listed_by_type.get(type_id)
        if listing is not None:
            entry["listed_qty"] = int(listing[1] or 0)
            entry["listed_orders"] = int(listing[2] or 0)
        recent = plans_by_type.get(type_id, [])
        entry["plan_count"] = len(recent)
        entry["plan_units"] = sum(plan.units for plan in recent)
        upcoming = building_by_type.get(type_id, [])
        entry["active_count"] = len(upcoming)
        entry["active_units"] = sum(plan.units for plan in upcoming)
        entries.append(entry)
    return entries
