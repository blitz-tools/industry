"""The plan-of-plans overview (#498): the combined bill — every ACTIVE
plan's buy demand stacked per type, resolved by ONE sourced walk over
the stacked totals, and grouped into haul trips by hub.

The stacking scenario of record (owner direction 2026-12-24): the same
input needed by three plans — 100 for plan 1, 200 for plan 2, 300 for
plan 3 — is ONE demand line at 600. The depth math walks the stacked
total (a hub covering any single plan's share may not cover 600 —
#303's Graviton-physics lesson at operation scale), and the per-plan
split renders beside the total so attribution survives the stacking.

Stack-and-flag, never re-allocate (the owner's scope call): each
plan's own stock-netted lines sum unchanged. Where two plans count
the same hangar against the same type the line will carry a conflict
flag — the overlap detection lands with the trip polish; the split
rendering keeps the stack honest in the meantime by naming every
plan's share on the line.

Scope of record (owner calls, 2026-12-24): ACTIVE plans only — drafts
join on activation; one overview page — this bill is the buy-side
section, and #198's waves-and-phases Gantt joins at the top when it
lands. The demand composition per plan is the multibuy one (required
− available, move lines excluded — #413's nothing-buys-a-move rule)
plus the invention-input ceiling gaps (#411's haul target, moved
lines excluded the same way).
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from sqlalchemy.ext.asyncio import AsyncSession

from .industry import type_names
from .markets import HubRow, hub_label
from .models import BuildPlanMaterial
from .plans import (
    MINERAL_IDS,
    MOVE_ACQUIRE,
    ORE_MINERALS_ORE,
    ore_panel_view,
    pinned_ore_view,
    unit_volumes,
)
from .sourcing import SourcedQuote, multi_hub_buy_quotes

# The session key under which the Overview remembers the market
# selection (the remember_homes pattern): explicit `mkt` params write
# it, absent params read it back — the owner's standing travel
# preference survives their own navigation, and a link carrying
# explicit params overrides (owner direction 2026-12-24).
SESSION_MARKETS_KEY = "overview_markets"


def parse_market_selection(params) -> list[int] | None:
    """`mkt` semantics (the Overview's market subset): repeatable hub
    ids narrowing the walk to the markets worth the travel; absent =
    the remembered-or-all default; a bare `mkt=` is the
    present-even-empty sentinel (the `src` rule) — every hub
    deselected is a real state, rendered as such. Unknown ids drop at
    the remember step (the server stays authoritative over link
    construction)."""
    if "mkt" not in params:
        return None
    return [
        int(value) for value in params.getlist("mkt") if value.strip().isdigit()
    ]


def remember_markets(
    request, selected: list[int] | None, enabled_ids: frozenset[int] | set[int]
) -> list[int] | None:
    """The `mkt` selection across visits: explicit params validate
    against the enabled set and WRITE the session; absent params read
    it back (re-validated — a hub disabled since still drops, never
    500s). The full-enabled selection serializes to nothing and CLEARS
    the session (the absence-means-default rule: the all-markets state
    is the default, and a link to it stays honest). None means all —
    the caller walks every enabled hub; the empty list is the
    explicit none-selected state."""
    if selected is None:
        remembered = request.session.get(SESSION_MARKETS_KEY)
        if remembered is None:
            return None
        return [hub_id for hub_id in remembered if hub_id in enabled_ids]
    chosen = [hub_id for hub_id in selected if hub_id in enabled_ids]
    if set(chosen) == set(enabled_ids):
        request.session.pop(SESSION_MARKETS_KEY, None)
        return None
    request.session[SESSION_MARKETS_KEY] = chosen
    return chosen


def market_chip_links(
    enabled: list[HubRow], chosen_ids: list[int] | None
) -> list[dict]:
    """The Buy-from chip row's links, each serializing the RESULTING
    selection explicitly (the toggle is its own link): All carries
    every enabled id (which the remember step collapses to the
    all-default and clears the session), a hub's toggle drops or adds
    its id, and the empty remainder is the bare `mkt=` sentinel — the
    empty state, never a silent walk of everything."""
    current = [hub.id for hub in enabled] if chosen_ids is None else chosen_ids
    chips: list[dict] = [
        {
            "label": "All markets",
            "href": "/plans/overview?"
            + "&".join(f"mkt={hub.id}" for hub in enabled),
            "selected": chosen_ids is None,
            "title": "Walk every enabled market — the default, the "
            "cheapest covering source regardless of distance.",
        }
    ]
    selected_set = set(current)
    for hub in enabled:
        if chosen_ids is None:
            ids = [other.id for other in enabled if other.id != hub.id]
        elif hub.id in selected_set:
            ids = [hub_id for hub_id in current if hub_id != hub.id]
        else:
            ids = [*current, hub.id]
        pairs = "&".join(f"mkt={hub_id}" for hub_id in sorted(ids))
        chips.append(
            {
                "label": hub_label(hub),
                "href": f"/plans/overview?{pairs}" if pairs else "/plans/overview?mkt=",
                "selected": hub.id in selected_set,
                "title": (
                    f"{'Drop' if hub.id in selected_set else 'Add'}"
                    f" {hub_label(hub)} from the walk — the trips re-group"
                    " over the markets left."
                ),
            }
        )
    return chips


@dataclass(frozen=True)
class PlanShare:
    """One plan's contribution to a stacked line: the plan's id, its
    display label (the plan name — the link target renders beside it),
    and its quantity — the attribution that survives the stacking (the
    100 / 200 / 300 split rendered beside the 600)."""

    plan_id: int
    label: str
    quantity: int


@dataclass(frozen=True)
class PlanDemand:
    """One active plan's buy demand as the bill composes it: the
    multibuy gaps plus the invention-input ceiling gaps, one quantity
    per type. Already stock-netted per plan — the stack sums these
    as-is, never re-netting the shared pool."""

    plan_id: int
    label: str
    gaps: dict[int, int]


@dataclass(frozen=True)
class BillLine:
    """One stacked demand line: the total need across plans, the
    per-plan split, and the sourced walk's resolution — the chosen
    hub's label, the volume-weighted unit price there, the walked
    cost, and whether that book covers the stacked need (short lines
    carry the shortfall). A type no enabled market lists renders
    unpriced (hub None) — the honest floor, never a guess. ``m3`` is
    the line's freight volume from the SDE mirror; None when the
    mirror lacks the type."""

    type_id: int
    name: str
    need: int
    shares: tuple[PlanShare, ...]
    hub: str | None
    unit_price: float | None
    cost: float | None
    short: bool
    short_qty: int | None
    m3: float | None


@dataclass(frozen=True)
class HaulTrip:
    """The priced lines grouped by their chosen hub — one trip per
    source market: the lines to buy there, the walked ISK, the
    freight m³ (known volumes summed, the per-plan convention), and
    the plans the trip serves (each line's shares, deduped). Short
    lines count separately — a trip with shorts is a split-fill or a
    filed-order decision, never a one-stop haul."""

    hub: str
    lines: tuple[BillLine, ...]
    isk: float
    m3: float
    short_lines: int
    plans: tuple[PlanShare, ...]


@dataclass(frozen=True)
class CombinedBill:
    """The whole stacked bill over every active plan: the lines
    (need-desc, name for ties — the biggest freight first), the haul
    trips grouped by chosen hub (lines-desc, hub label for ties), the
    lines no enabled market lists (their own bucket, never dropped),
    and the totals. ``hub_count`` carries the enabled-market count so
    the page renders the no-markets state distinctly from unlisted
    types."""

    plans: tuple[str, ...]
    hub_count: int
    lines: tuple[BillLine, ...]
    trips: tuple[HaulTrip, ...]
    unlisted: tuple[BillLine, ...]
    isk_total: float
    m3_total: float
    short_lines: int


def material_buy_gaps(
    materials: Iterable[BuildPlanMaterial],
) -> dict[int, int]:
    """The multibuy composition as a type-keyed map: required −
    available per acquisition line, move lines excluded (#413:
    nothing buys a move — the move list owns them), gaps only. The
    same filter `multibuy_lines` applies, keyed by type id so the
    stack can sum across plans."""
    gaps: dict[int, int] = {}
    for row in materials:
        if row.acquire_via == MOVE_ACQUIRE:
            continue
        gap = row.required_qty - row.available_qty
        if gap > 0:
            gaps[row.type_id] = gaps.get(row.type_id, 0) + gap
    return gaps


async def ore_recomposed_gaps(
    db: AsyncSession,
    plan,
    materials: list[BuildPlanMaterial],
) -> dict[int, int] | None:
    """#503's recomposition for an ore-composed plan: the mineral gaps
    re-solved as the compressed-ore bill at the plan's PINNED context
    (the same `ore_panel_view` the Ore tab runs — auto-pin handling
    and honest degrades included), the covered minerals dropping and
    the bill's ore rows joining, the unmet minerals staying raw (the
    honest floor — the `plan_multibuy_lines` replacement mode, keyed
    by type for the stack). None when the panel cannot serve a bill —
    the raw composition stands, never a guessed ore line."""
    view = pinned_ore_view(plan)
    view = replace(view, ore_minerals=ORE_MINERALS_ORE)
    panel = await ore_panel_view(db, plan, materials, view, [])
    if not panel or not panel.get("export_replaces"):
        return None
    unmet = set(panel.get("unmet_type_ids") or ())
    gaps: dict[int, int] = {}
    for row in materials:
        if row.acquire_via == MOVE_ACQUIRE:
            continue
        gap = row.required_qty - row.available_qty
        if gap <= 0:
            continue
        if row.type_id in MINERAL_IDS and row.type_id not in unmet:
            continue  # the ore bill covers it
        gaps[row.type_id] = gaps.get(row.type_id, 0) + gap
    for ore_row in panel.get("bill") or ():
        gaps[ore_row["type_id"]] = gaps.get(ore_row["type_id"], 0) + ore_row["units"]
    return gaps


def stack_demands(
    demands: Iterable[PlanDemand],
) -> tuple[dict[int, int], dict[int, tuple[PlanShare, ...]]]:
    """Sum the per-plan gap maps into the walk's demand set and the
    per-type attribution — the stacking of record (100 + 200 + 300 =
    600). Shares sort quantity-desc, plan id for ties, so the split
    renders deterministically across syncs."""
    stack: dict[int, int] = {}
    shares: dict[int, list[PlanShare]] = {}
    for demand in demands:
        for type_id, quantity in demand.gaps.items():
            stack[type_id] = stack.get(type_id, 0) + quantity
            shares.setdefault(type_id, []).append(
                PlanShare(demand.plan_id, demand.label, quantity)
            )
    ordered = {
        type_id: tuple(sorted(rows, key=lambda s: (-s.quantity, s.plan_id)))
        for type_id, rows in shares.items()
    }
    return stack, ordered


def shape_bill(
    stack: Mapping[int, int],
    shares: Mapping[int, tuple[PlanShare, ...]],
    sourced: Mapping[int, SourcedQuote],
    names: Mapping[int, str],
    volumes: Mapping[int, float | None],
    plan_labels: Iterable[str],
    hub_count: int,
) -> CombinedBill:
    """The pure shaping over the walk's outputs (the test surface —
    no DB in sight): every stacked type renders, priced where the
    walk chose a hub, unlisted otherwise — a need is never silently
    dropped. Trips group the priced lines by their chosen hub."""
    order = sorted(stack, key=lambda t: (-stack[t], names.get(t, f"#{t}")))
    lines: list[BillLine] = []
    trips: dict[str, list[BillLine]] = {}
    trip_rows: dict[str, HubRow] = {}
    unlisted: list[BillLine] = []
    isk_total = 0.0
    m3_total = 0.0
    short_lines = 0
    for type_id in order:
        need = stack[type_id]
        quote = sourced.get(type_id)
        volume = volumes.get(type_id)
        line_m3 = volume * need if volume is not None else None
        if quote is None:
            unlisted.append(
                BillLine(
                    type_id=type_id,
                    name=names.get(type_id, f"#{type_id}"),
                    need=need,
                    shares=shares.get(type_id, ()),
                    hub=None,
                    unit_price=None,
                    cost=None,
                    short=False,
                    short_qty=None,
                    m3=line_m3,
                )
            )
            continue
        cost = quote.best.quote.total
        isk_total += cost
        if line_m3 is not None:
            m3_total += line_m3
        short = quote.short
        if short:
            short_lines += 1
        line = BillLine(
            type_id=type_id,
            name=names.get(type_id, f"#{type_id}"),
            need=need,
            shares=shares.get(type_id, ()),
            hub=hub_label(quote.best.hub),
            unit_price=quote.best.quote.unit_price,
            cost=cost,
            short=short,
            short_qty=(need - quote.best.quote.covered_volume) if short else None,
            m3=line_m3,
        )
        lines.append(line)
        trips.setdefault(line.hub, []).append(line)
        trip_rows.setdefault(line.hub, quote.best.hub)
    hauls: list[HaulTrip] = []
    for hub, trip_lines in trips.items():
        trip_plans: dict[int, PlanShare] = {}
        for trip_line in trip_lines:
            for share in trip_line.shares:
                trip_plans.setdefault(share.plan_id, share)
        hauls.append(
            HaulTrip(
                hub=hub,
                lines=tuple(trip_lines),
                isk=sum(line.cost or 0.0 for line in trip_lines),
                m3=sum(line.m3 or 0.0 for line in trip_lines),
                short_lines=sum(1 for line in trip_lines if line.short),
                plans=tuple(
                    sorted(trip_plans.values(), key=lambda s: -s.quantity)
                ),
            )
        )
    hauls.sort(key=lambda trip: (-len(trip.lines), trip.hub))
    return CombinedBill(
        plans=tuple(plan_labels),
        hub_count=hub_count,
        lines=tuple(lines),
        trips=tuple(hauls),
        unlisted=tuple(unlisted),
        isk_total=isk_total,
        m3_total=m3_total,
        short_lines=short_lines,
    )


async def combined_bill_view(
    db: AsyncSession,
    demands: list[PlanDemand],
    hubs: list[HubRow],
) -> CombinedBill | None:
    """The whole bill over the active plans' demands: one multi-hub
    walk over the stacked map (the engine's own reads — three
    filtered queries per hub in the caller's chosen subset — the
    travel-distance control narrows it, never anything else), names
    and unit volumes beside, then the pure shaping. None when nothing
    carries a gap — the page's empty state is a real state, never
    invented work."""
    if not demands:
        return None
    stack, shares = stack_demands(demands)
    if not stack:
        return None
    sourced = await multi_hub_buy_quotes(db, hubs, stack)
    names = await type_names(db, sorted(stack))
    volumes = await unit_volumes(db, set(stack))
    return shape_bill(
        stack,
        shares,
        sourced,
        names,
        volumes,
        [demand.label for demand in demands],
        hub_count=len(hubs),
    )
