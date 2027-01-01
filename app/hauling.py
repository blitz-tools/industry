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

import contextlib
import json
import logging
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from .industry import jump_distances, jump_distances_multi, type_names
from .markets import AUTO_KIND, HubRow, hub_ask_prices, hub_label
from .models import BuildPlan, BuildPlanMaterial, HaulingPickup, UniverseLocation
from .plans import (
    MINERAL_IDS,
    MOVE_ACQUIRE,
    ORE_MINERALS_ORE,
    ore_panel_view,
    pinned_ore_view,
    read_source_pin,
    resolve_pinned_market,
    unit_volumes,
)
from .presence import plan_sold_counts
from .sourcing import HubQuote, SourcedQuote, multi_hub_buy_quotes, sale_recommendation

logger = logging.getLogger(__name__)

# The session key under which the Overview remembers the market
# selection (the remember_homes pattern): explicit `mkt` params write
# it, absent params read it back — the owner's standing travel
# preference survives their own navigation, and a link carrying
# explicit params overrides (owner direction 2026-12-24).
SESSION_MARKETS_KEY = "hauling_markets"

# The anchor's session key (the same pattern): the picked sales-area
# hub the closest-market walk measures from. `anchor=<id>` writes it,
# `anchor=none` clears it (the home=none rule), absent reads it back.
SESSION_ANCHOR_KEY = "hauling_anchor"

# The seed hubs' systems (verified against the live mirror,
# 2026-12-24): the constants the distance walk keys on. Custom region
# hubs carry no single system (a region is not a place) and read
# unreachable for distance — never a guessed jump count.
SEED_HUB_SYSTEMS: dict[int, int] = {
    10000002: 30000142,  # The Forge — Jita
    10000043: 30002187,  # Domain — Amarr
    10000030: 30002510,  # Heimatar — Rens
    10000042: 30002053,  # Metropolis — Hek
    10000032: 30002659,  # Sinq Laison — Dodixie
}


def parse_anchor_choice(params) -> tuple[bool, int | None]:
    """`anchor` semantics: absent = the remembered default applies;
    `<hub id>` = the explicit pick (validated at the remember step);
    `none` = the explicit clear (the home=none rule). A malformed
    value reads as absent — the remembered anchor stands, never an
    error."""
    raw = str(params.get("anchor", "") or "").strip()
    if not raw:
        return False, None
    if raw == "none":
        return True, None
    return (True, int(raw)) if raw.isdigit() else (False, None)


def remember_anchor(
    request, present: bool, hub_id: int | None, registered_ids
) -> int | None:
    """The anchor across visits (the remember_markets twin): an
    explicit pick validates against the REGISTERED hubs — enabled or
    not, you sell somewhere you don't buy from — writes the session,
    and returns; the explicit clear empties it; absent params read
    the memory back, re-validated (a hub deleted since drops, never
    500s)."""
    if present:
        if hub_id is not None and hub_id in registered_ids:
            request.session[SESSION_ANCHOR_KEY] = hub_id
            return hub_id
        request.session.pop(SESSION_ANCHOR_KEY, None)
        return None
    remembered = request.session.get(SESSION_ANCHOR_KEY)
    if remembered is None:
        return None
    return remembered if remembered in registered_ids else None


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
            "href": "/plans/hauling?"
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
                "href": f"/plans/hauling?{pairs}" if pairs else "/plans/hauling?mkt=",
                "selected": hub.id in selected_set,
                "title": (
                    f"{'Drop' if hub.id in selected_set else 'Add'}"
                    f" {hub_label(hub)} from the walk — the trips re-group"
                    " over the markets left."
                ),
            }
        )
    return chips


def anchor_chip_links(registered: list[HubRow], anchor_id: int | None) -> list[dict]:
    """The Anchor chip row (#507): one chip per REGISTERED hub —
    enabled or not, you sell somewhere you don't buy from — each
    carrying the anchor param alone (the session holds the market
    selection; the two controls stay orthogonal), plus the explicit
    clear chip rendered only while an anchor is picked (the
    Exclusive-chips pattern)."""
    chips: list[dict] = []
    if anchor_id is not None:
        chips.append(
            {
                "label": "No anchor",
                "href": "/plans/hauling?anchor=none",
                "selected": False,
                "title": "Drop the anchor — the closest-market comparison "
                "hides until one is picked again.",
            }
        )
    for hub in registered:
        chips.append(
            {
                "label": hub_label(hub),
                "href": f"/plans/hauling?anchor={hub.id}",
                "selected": hub.id == anchor_id,
                "title": (
                    f"Measure from {hub_label(hub)} — the comparison walks "
                    "outward from here, each line at its closest market "
                    "whose book covers it."
                ),
            }
        )
    return chips


@dataclass(frozen=True)
class PlanShare:
    """One plan's contribution to a stacked line: the plan's id, its
    display label (the plan name — the link target renders beside it),
    its quantity — the attribution that survives the stacking (the
    100 / 200 / 300 split rendered beside the 600) — and the share's
    FINAL DESTINATIONS (#510's manifest ask, 2026-12-25): the
    structure labels its consuming facility kinds pin, one per kind —
    a type consumed at both manufacturing and reactions carries both
    (the split case), and ore-composed lines carry the refining
    facility."""

    plan_id: int
    label: str
    quantity: int
    destinations: tuple[str, ...] = ()


@dataclass(frozen=True)
class PlanDemand:
    """One active plan's buy demand as the bill composes it: the
    multibuy gaps plus the invention-input ceiling gaps, one quantity
    per type, and per type the FINAL DESTINATIONS — the structure
    labels of the consuming facility kinds (the plan detail's own
    staging routes, `type_facility_routes` + the invention overlay's,
    joined to the frozen facility pins). Already stock-netted per
    plan — the stack sums these as-is, never re-netting the shared
    pool."""

    plan_id: int
    label: str
    gaps: dict[int, int]
    destinations: dict[int, tuple[str, ...]] | None = None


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
    destinations: tuple[str, ...] = ()
    m3: float | None = None
    # #498's where-else: the OTHER covering hubs the walk priced, (hub
    # label, unit price) pairs, best-first — #490's data rendered
    # beside the choice. Covering candidates only (a non-covering
    # candidate is a depth warning, not a where-else choice).
    alternatives: tuple[tuple[str, float], ...] = ()
    # #498's overlap flag: two active plans count the same pinned
    # stock source against this type — the stack may double-count
    # availability. Flagged, never silently re-allocated.
    source_overlap: bool = False
    m3: float | None
    # The line's final destinations (#510's manifest ask): the union
    # of its shares' — the structures the picked-up quantity stages
    # at, one chip per kind; a type split across facilities carries
    # both (the reaction-vs-manufacturing case).
    destinations: tuple[str, ...] = ()
    # #540's picked-up count — the shopping state bridging the buy to
    # the sync's measurement. The line's cost/m³ carry the REMAINING
    # share (what you'll actually still buy); the need and the short
    # badge stay the full-line facts. Clamped to the need at shaping.
    picked: int = 0

    @property
    def remaining(self) -> int:
        """The need net of the picked-up count — the actionable
        remainder; zero reads struck-through on the bill."""
        return self.need - self.picked


@dataclass(frozen=True)
class HaulTrip:
    """The priced lines grouped by their chosen hub — one trip per
    source market: the lines to buy there, the walked ISK, the
    freight m³ (known volumes summed, the per-plan convention), and
    the plans the trip serves (each line's shares, deduped). Short
    lines count separately — a trip with shorts is a split-fill or a
    filed-order decision, never a one-stop haul. ``jumps`` is the
    anchored walk's context (#507): gate jumps from the anchor to
    this hub, None on the selected walk (no anchor measured) or when
    the hub reads unreachable."""

    hub: str
    lines: tuple[BillLine, ...]
    isk: float
    m3: float
    short_lines: int
    plans: tuple[PlanShare, ...]
    jumps: int | None = None
    # #498's trip destinations: the ordered union of the trip lines'
    # final destinations — the structures the freight lands at, where
    # a shared home means one trip serves several plans.
    destinations: tuple[str, ...] = ()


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
    consumed: Mapping[int, int] | None = None,
) -> dict[int, int]:
    """The multibuy composition as a type-keyed map: required −
    available per acquisition line, move lines excluded (#413:
    nothing buys a move — the move list owns them), gaps only. The
    same filter `multibuy_lines` applies, keyed by type id so the
    stack can sum across plans. `consumed` (#216 slice 4) nets the
    installed jobs' share out of both the filter and the quantity —
    what a job already consumed never re-enters the combined bill."""
    gaps: dict[int, int] = {}
    consumed_map = consumed or {}
    for row in materials:
        if row.acquire_via == MOVE_ACQUIRE:
            continue
        gap = (
            row.required_qty
            - consumed_map.get(row.type_id, 0)
            - row.available_qty
        )
        if gap > 0:
            gaps[row.type_id] = gaps.get(row.type_id, 0) + gap
    return gaps


async def hub_system_map(db: AsyncSession, hubs: list[HubRow]) -> dict[int, int | None]:
    """Each hub's system id for the distance walk: the seed constants
    for seeded region hubs, `universe_locations.system_id` for
    structure markets, None for custom region hubs (a region is not a
    place) — None reads unreachable downstream, never a guessed jump
    count."""
    structure_ids = {
        hub.location_id for hub in hubs if hub.kind == "structure" and hub.location_id
    }
    systems: dict[int, int | None] = {}
    if structure_ids:
        rows = (
            await db.execute(
                select(UniverseLocation.location_id, UniverseLocation.system_id).where(
                    UniverseLocation.location_id.in_(structure_ids)
                )
            )
        ).all()
        systems = {location_id: system_id for location_id, system_id in rows}
    resolved: dict[int, int | None] = {}
    for hub in hubs:
        if hub.kind == "region":
            resolved[hub.id] = (
                SEED_HUB_SYSTEMS.get(hub.region_id) if hub.is_seed else None
            )
        else:
            resolved[hub.id] = systems.get(hub.location_id)
    return resolved


def anchored_reselect(
    sourced: Mapping[int, SourcedQuote], jumps: Mapping[int, int | None]
) -> dict[int, SourcedQuote]:
    """The closest-to-anchor walk (#507, owner calls 2026-12-24): every
    line re-picked from the all-enabled walk's own candidates — the
    CLOSEST hub whose book COVERS the full stacked need (the
    coverage-required expansion: a thin book is not "available", the
    line expands outward until a market fills it), ties on distance
    breaking on walked price then hub id. When no candidate covers,
    the closest listing renders short — the expansion's honest stop.
    Unreachable hubs (no resolvable system) sort last. Pure over the
    walk's map."""
    reselected: dict[int, SourcedQuote] = {}

    def distance_key(candidate: HubQuote):
        distance = jumps.get(candidate.hub.id)
        return (
            distance is None,
            distance if distance is not None else 0,
            candidate.quote.unit_price,
            candidate.hub.id,
        )

    for type_id, quote in sourced.items():
        candidates = [quote.best, *quote.alternatives]
        covering = [cand for cand in candidates if not cand.quote.short]
        pool = covering or candidates
        chosen = min(pool, key=distance_key)
        reselected[type_id] = SourcedQuote(
            best=chosen,
            alternatives=(),
            short=chosen.quote.short,
            need=quote.need,
        )
    return reselected


async def ore_recomposed_gaps(
    db: AsyncSession,
    plan,
    materials: list[BuildPlanMaterial],
    consumed: Mapping[int, int] | None = None,
) -> tuple[dict[int, int], tuple[int, ...]] | None:
    """#503's recomposition for an ore-composed plan: the mineral gaps
    re-solved as the compressed-ore bill at the plan's PINNED context
    (the same `ore_panel_view` the Ore tab runs — auto-pin handling
    and honest degrades included), the covered minerals dropping and
    the bill's ore rows joining, the unmet minerals staying raw (the
    honest floor — the `plan_multibuy_lines` replacement mode, keyed
    by type for the stack). `consumed` (#216 slice 4) nets the
    installed jobs' share out of the raw rows first — and, since the
    #563 fix, out of the panel's own basis, so the ore rows solve for
    the REMAINING need and a fully-consumed plan recomposes to no
    bill at all (the panel reads None; the raw composition's zero
    gaps carry the demand). Returns the gap map and the ORE BILL'S
    TYPE IDS (the lines whose final destination is the refining
    facility, not a consuming kind). None when the panel cannot serve
    a bill — the raw composition stands, never a guessed ore line."""
    view = pinned_ore_view(plan)
    view = replace(view, ore_minerals=ORE_MINERALS_ORE)
    panel = await ore_panel_view(db, plan, materials, view, [], consumed=consumed)
    if not panel or not panel.get("export_replaces"):
        return None
    unmet = set(panel.get("unmet_type_ids") or ())
    consumed_map = consumed or {}
    gaps: dict[int, int] = {}
    for row in materials:
        if row.acquire_via == MOVE_ACQUIRE:
            continue
        gap = (
            row.required_qty
            - consumed_map.get(row.type_id, 0)
            - row.available_qty
        )
        if gap <= 0:
            continue
        if row.type_id in MINERAL_IDS and row.type_id not in unmet:
            continue  # the ore bill covers it
        gaps[row.type_id] = gaps.get(row.type_id, 0) + gap
    ore_types: tuple[int, ...] = ()
    for ore_row in panel.get("bill") or ():
        gaps[ore_row["type_id"]] = gaps.get(ore_row["type_id"], 0) + ore_row["units"]
        ore_types = (*ore_types, ore_row["type_id"])
    return gaps, ore_types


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
        destinations = demand.destinations or {}
        for type_id, quantity in demand.gaps.items():
            stack[type_id] = stack.get(type_id, 0) + quantity
            shares.setdefault(type_id, []).append(
                PlanShare(
                    demand.plan_id,
                    demand.label,
                    quantity,
                    destinations.get(type_id, ()),
                )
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
    hub_jumps: Mapping[str, int | None] | None = None,
    overlaps: Mapping[int, bool] | None = None,
    pickups: Mapping[int, int] | None = None,
) -> CombinedBill:
    """The pure shaping over the walk's outputs (the test surface —
    no DB in sight): every stacked type renders, priced where the
    walk chose a hub, unlisted otherwise — a need is never silently
    dropped. Trips group the priced lines by their chosen hub.
    ``hub_jumps`` (the anchored walk's context) keys hub label →
    gate jumps from the anchor, rendered on the trip headers; absent
    on the selected walk. ``overlaps`` (#498) marks the types whose
    plans' pinned stock sources collide — flagged, never
    re-allocated. ``pickups`` (#540) keys the picked-up counts: each
    line nets its cost/m³ to the REMAINING share and the totals
    follow — the actionable bill — while the need and the short
    badge stay the full-line facts. A fully-picked line (remaining
    zero) still renders, struck through: the marking is the bridge
    until the sync measures the arrivals."""
    order = sorted(stack, key=lambda t: (-stack[t], names.get(t, f"#{t}")))
    lines: list[BillLine] = []
    trips: dict[str, list[BillLine]] = {}
    trip_rows: dict[str, HubRow] = {}
    unlisted: list[BillLine] = []
    isk_total = 0.0
    m3_total = 0.0
    short_lines = 0

    def line_destinations(type_id: int) -> tuple[str, ...]:
        """The line's final destinations: the ordered union of its
        shares' — the structures the picked-up quantity stages at
        (#510's manifest ask)."""
        seen: list[str] = []
        for share in shares.get(type_id, ()):
            for dest in share.destinations:
                if dest not in seen:
                    seen.append(dest)
        return tuple(seen)

    for type_id in order:
        need = stack[type_id]
        quote = sourced.get(type_id)
        volume = volumes.get(type_id)
        picked = min((pickups or {}).get(type_id, 0), need)
        remaining = need - picked
        line_m3 = volume * remaining if volume is not None else None
        overlap_flag = (overlaps or {}).get(type_id, False)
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
                    destinations=line_destinations(type_id),
                    m3=line_m3,
                    source_overlap=overlap_flag,
                    picked=picked,
                )
            )
            continue
        # The netting (#540): an unmarked line keeps the walked total
        # (volume-weighted over the full need); a marked line reads
        # the remaining share at the walked unit price — what you'll
        # actually still buy.
        cost = (
            quote.best.quote.total
            if not picked
            else quote.best.quote.unit_price * remaining
        )
        isk_total += cost
        if line_m3 is not None:
            m3_total += line_m3
        short = quote.short
        if short and remaining > 0:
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
            destinations=line_destinations(type_id),
            m3=line_m3,
            # #498's where-else: the other COVERING hubs beside the
            # choice — the depth-warned candidates stay out.
            alternatives=tuple(
                (hub_label(candidate.hub), candidate.quote.unit_price)
                for candidate in quote.alternatives
                if not candidate.quote.short
            ),
            source_overlap=overlap_flag,
            picked=picked,
        )
        lines.append(line)
        trips.setdefault(line.hub, []).append(line)
        trip_rows.setdefault(line.hub, quote.best.hub)
    hauls: list[HaulTrip] = []
    for hub, trip_lines in trips.items():
        trip_plans: dict[int, PlanShare] = {}
        trip_dests: list[str] = []
        for trip_line in trip_lines:
            for share in trip_line.shares:
                trip_plans.setdefault(share.plan_id, share)
            for dest in trip_line.destinations:
                if dest not in trip_dests:
                    trip_dests.append(dest)
        hauls.append(
            HaulTrip(
                hub=hub,
                lines=tuple(trip_lines),
                isk=sum(line.cost or 0.0 for line in trip_lines),
                m3=sum(line.m3 or 0.0 for line in trip_lines),
                short_lines=sum(
                    1 for line in trip_lines if line.short and line.remaining > 0
                ),
                plans=tuple(
                    sorted(trip_plans.values(), key=lambda s: -s.quantity)
                ),
                jumps=(hub_jumps or {}).get(hub),
                destinations=tuple(trip_dests),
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


async def pickup_map(db: AsyncSession) -> dict[int, int]:
    """The picked-up counts keyed by type (#540, the double-buy
    bridge) — the shopping state the bill's lines net against."""
    rows = (await db.execute(select(HaulingPickup))).scalars().all()
    return {row.type_id: row.picked_qty for row in rows}


async def prune_pickups(db: AsyncSession, stack_types: set[int]) -> None:
    """The marking's own lifecycle: rows die when their type leaves
    the bill — the gap resolved (the sync measured the arrivals) or
    the plans moved on. One bounded DELETE; the marking is the
    bridge, never the record (the wallet's purchase tracking owns
    purchase history). Guarded like the seed-hub ensure: a failed
    prune must never break the render."""
    try:
        if stack_types:
            await db.execute(
                delete(HaulingPickup).where(
                    HaulingPickup.type_id.not_in(stack_types)
                )
            )
        else:
            await db.execute(delete(HaulingPickup))
        await db.commit()
    except Exception:
        logger.warning("pickup prune failed", exc_info=True)
        with contextlib.suppress(Exception):
            await db.rollback()


def source_overlap_types(
    demands: Iterable[PlanDemand], plans_by_id: Mapping[int, BuildPlan]
) -> dict[int, bool]:
    """#498's overlap flag, shared by the cross-plan bill and the fit
    page's group-scoped half: the types whose plans' pinned stock
    sources collide — two plans counting the same source against the
    same type may double-count availability. The stack is never
    re-allocated; the flagged line says so. ``read_source_pin`` hands
    back a LIST (or None, unpinned) — the intersection needs the set
    form of both sides, the pinned pair included (the 2026-12-27 live
    find: three pinned plans crashed on `list & list`)."""
    needs_refs = [
        (
            set(demand.gaps),
            set(read_source_pin(plans_by_id[demand.plan_id].sources_json)[0] or ()),
        )
        for demand in demands
    ]
    overlap_types: set[int] = set()
    for i, (a_types, a_refs) in enumerate(needs_refs):
        for b_types, b_refs in needs_refs[i + 1 :]:
            if a_refs and a_refs & b_refs:
                overlap_types |= a_types & b_types
    return {type_id: True for type_id in overlap_types}


async def combined_bill_view(
    db: AsyncSession,
    demands: list[PlanDemand],
    hubs: list[HubRow],
    overlaps: Mapping[int, bool] | None = None,
    pickups: Mapping[int, int] | None = None,
) -> CombinedBill | None:
    """The whole bill over the active plans' demands: one multi-hub
    walk over the stacked map (the engine's own reads — three
    filtered queries per hub in the caller's chosen subset — the
    travel-distance control narrows it, never anything else), names
    and unit volumes beside, then the pure shaping. ``pickups`` (#540)
    nets each line to its remaining share. None when nothing carries
    a gap — the page's empty state is a real state, never invented
    work."""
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
        overlaps=overlaps,
        pickups=pickups,
    )


async def anchored_bill_view(
    db: AsyncSession,
    demands: list[PlanDemand],
    all_enabled: list[HubRow],
    anchor: HubRow,
    overlaps: Mapping[int, bool] | None = None,
    pickups: Mapping[int, int] | None = None,
) -> CombinedBill | None:
    """The closest-to-anchor comparison (#507, the trip-worthiness
    question): the same all-enabled walk the selected view runs, every
    line re-picked by DISTANCE from the anchor — the closest hub whose
    book covers the stacked need, expanding outward per line until one
    does (the owner's coverage-required call). ``pickups`` (#540) nets
    the same way — the comparison prices what you'll actually still
    buy. None when the anchor carries no resolvable system (a custom
    region hub — the comparison's own honest state, never a guessed
    jump count) or the demands carry nothing."""
    if not demands or not all_enabled:
        return None
    stack, shares = stack_demands(demands)
    if not stack:
        return None
    systems = await hub_system_map(db, [*all_enabled, anchor])
    anchor_system = systems.get(anchor.id)
    if anchor_system is None:
        return None
    walk = await multi_hub_buy_quotes(db, all_enabled, stack)
    distances = await jump_distances(
        db, anchor_system, [sid for sid in systems.values() if sid is not None]
    )
    jumps_by_hub = {
        hub.id: distances.get(systems.get(hub.id)) for hub in all_enabled
    }
    anchored = anchored_reselect(walk, jumps_by_hub)
    names = await type_names(db, sorted(stack))
    volumes = await unit_volumes(db, set(stack))
    jumps_by_label = {
        hub_label(hub): jumps_by_hub.get(hub.id) for hub in all_enabled
    }
    return shape_bill(
        stack,
        shares,
        anchored,
        names,
        volumes,
        [demand.label for demand in demands],
        hub_count=len(all_enabled),
        hub_jumps=jumps_by_label,
        overlaps=overlaps,
        pickups=pickups,
    )


# --- The Route tab (#509's third tab, owner direction 2026-12-24) ------------------


@dataclass(frozen=True)
class DeliveryLeg:
    """One sales-position plan's finished-product leg: the plan's
    target and the units still to deliver (the target less the sold
    count — the sell-down's remainder; sold-out plans carry nothing),
    and the destination hub — the plan's PINNED sell market, an auto
    pin resolving to the best-ask enabled hub (the sale
    recommendation's pick; the owner's call 2026-12-24). Active plans
    never deliver — only the sales position joins the route (the
    owner's rule)."""

    plan_id: int
    plan_label: str
    type_id: int
    type_name: str
    units: int
    hub: HubRow
    # What the dropped units LIST against at the destination (the
    # hub's floor ask, the owner's "and listed" ask 2026-12-25) —
    # None when the book holds no ask: a listing there sets the
    # price, never a guessed number.
    floor_ask: float | None = None
    # The leg's freight volume (unit m³ × units, #310's sizing
    # number): None when the SDE mirror lacks the type — the peak
    # reads as a floor, never a guessed volume.
    m3: float | None = None


@dataclass(frozen=True)
class RouteStop:
    """One ordered stop: the market (label and system), what happens
    there — the pickup trip's lines, the delivery legs, or both when
    a hub serves the two halves — and the gate jumps from the
    PREVIOUS stop (None reads unreachable, never a guessed count).
    The cargo profile (#510's sizing ask, 2026-12-25) rides the
    ordering: ``delta_m3`` the stop's cargo change (pickups add,
    drop-offs shed), ``load_after_m3`` the running load once it's
    done."""

    kind: str
    label: str
    system_id: int | None
    jumps_from_prev: int | None
    pickup: HaulTrip | None = None
    deliveries: tuple[DeliveryLeg, ...] = ()
    delta_m3: float | None = None
    load_after_m3: float | None = None


@dataclass(frozen=True)
class HaulRoute:
    """The Route tab's view: the home base (the dominant
    manufacturing facility across the route's plans — where pickups
    land and the product originates, the owner's call), the
    nearest-first stop ordering over the pickup trips and the
    sales-position delivery legs, and the leg totals. The cargo
    profile rides the ordering: ``peak_m3`` the largest load
    anywhere on the route — the ship-size floor, the drops loading
    at home and the pickups accumulating along the way — with
    ``unknown_volume_lines`` flagging lines the mirror lacks a volume
    for (the peak then reads as a floor, never an exact number), and
    the ship counts (#310's recorded guidance: Prowlers ≈ 13,000 m³
    each, the 3-ship lowsec tier; a DST ≈ 60,000 m³, the highsec
    tier)."""

    home_label: str
    stops: tuple[RouteStop, ...]
    total_jumps: int | None
    return_jumps: int | None
    peak_m3: float | None = None
    # WHERE the peak rides: the stop after which the load is at its
    # largest ("home" when the initial drop load is the peak) — the
    # leg the ship sizing answers for.
    peak_after_label: str = ""
    unknown_volume_lines: int = 0
    prowlers: int = 0
    dsts: int = 0


# #310's sizing guidance of record (owner direction 2026-12-14): a
# group running 3× Prowlers ≈ 39k m³ through the short lowsec route
# beats a DST when the bill fits; a DST ≈ 60k m³ runs highsec;
# multiple DSTs when it doesn't fit one.
PROWLER_M3 = 13_000.0
DST_M3 = 60_000.0


def profile_route(
    ordered: tuple[RouteStop, ...],
) -> tuple[tuple[RouteStop, ...], float, int, str]:
    """The cargo timeline over the ordered stops: the drops LOAD at
    home (the finished goods originate at the build site), pickups
    accumulate, drop-offs shed — the load carried on each leg BETWEEN
    stops growing and shrinking with the manifest. Returns the
    profiled stops (each carrying its delta and the load carried
    onward), the PEAK load — the ship-size floor — , the count of
    lines/legs the mirror lacks a volume for (they read as zero for
    the arithmetic but flag the peak as a floor), and WHERE the peak
    rides (the stop after which the load is largest, "home" when the
    initial drop load is the peak). Pure."""
    unknown = sum(
        1 for stop in ordered for leg in stop.deliveries if leg.m3 is None
    )
    load = sum(
        (leg.m3 or 0.0) for stop in ordered for leg in stop.deliveries
    )
    peak = load
    peak_label = "home" if load > 0 else ""
    profiled: list[RouteStop] = []
    for stop in ordered:
        delta = 0.0
        if stop.pickup is not None:
            delta += stop.pickup.m3
            unknown += sum(1 for line in stop.pickup.lines if line.m3 is None)
        delta -= sum((leg.m3 or 0.0) for leg in stop.deliveries)
        load += delta
        if load > peak:
            peak = load
            peak_label = stop.label
        profiled.append(replace(stop, delta_m3=delta, load_after_m3=load))
    return tuple(profiled), peak, unknown, peak_label


def ship_counts(peak_m3: float) -> tuple[int, int]:
    """The ship sizing at the peak load (#310's tiers): the Prowler
    count (13,000 m³ each — the lowsec-short tier) and the DST count
    (60,000 m³ each — the highsec tier), both ceilings of the
    smallest fleet that clears the load. Zero peak carries nothing."""
    if peak_m3 <= 0:
        return 0, 0
    prowlers = max(1, math.ceil(peak_m3 / PROWLER_M3))
    dsts = max(1, math.ceil(peak_m3 / DST_M3))
    return prowlers, dsts


def manufacturing_home(plans) -> tuple[str, int] | None:
    """The route's home base (owner call 2026-12-24): the dominant
    manufacturing facility across the route's plans — each plan's
    frozen pin names its structure and system; the most common system
    wins, ties breaking on the first-seen label. None when no plan
    pins one — the route's own honest state."""
    counts: dict[int, int] = {}
    labels: dict[int, str] = {}
    for plan in plans:
        try:
            facilities = json.loads(plan.facilities_json or "{}")
        except ValueError:
            continue
        pin = facilities.get("manufacturing") or {}
        system_id = pin.get("system_id")
        if not isinstance(system_id, int):
            continue
        counts[system_id] = counts.get(system_id, 0) + 1
        labels.setdefault(
            system_id,
            pin.get("structure_name")
            or pin.get("system_name")
            or f"System #{system_id}",
        )
    if not counts:
        return None
    system_id = max(counts, key=lambda sid: (counts[sid], -sid))
    return labels[system_id], system_id


def order_route_stops(
    home_system_id: int | None,
    stops: list[RouteStop],
    pairwise: Mapping[int, Mapping[int, int | None]],
) -> tuple[RouteStop, ...]:
    """The greedy nearest-first ordering — the owner's "most efficient
    route" v1 (#509): from the home base, always the closest unvisited
    stop by gate jumps; ties break on the label so the render is
    deterministic across syncs. Unreachable stops sort last with their
    leg reading None — the honest floor. Pure over the pairwise map."""
    ordered: list[RouteStop] = []
    remaining = list(stops)
    current = home_system_id

    def leg_distance(stop: RouteStop) -> int | None:
        if current is None:
            return None
        return (pairwise.get(current) or {}).get(stop.system_id)

    while remaining:
        chosen = min(
            remaining,
            key=lambda stop: (
                leg_distance(stop) is None,
                leg_distance(stop) or 0,
                stop.label,
            ),
        )
        ordered.append(replace(chosen, jumps_from_prev=leg_distance(chosen)))
        remaining.remove(chosen)
        current = chosen.system_id
    return tuple(ordered)


async def route_view(
    db: AsyncSession,
    active_plans,
    sales_plans,
    bill: "CombinedBill | None",
    enabled: list[HubRow],
) -> HaulRoute | None:
    """The Route tab's whole view: the pickup trips from the same
    session-governed walk the Pickups tab runs (the stops follow the
    Pickups market selection), the sales-position delivery legs, both
    merged per hub (a market serving both halves is ONE stop — the
    route-efficiency point), ordered nearest-first from the home
    base. None when no home base resolves or the route carries no
    stops — the tab's own honest states, never a guessed leg."""
    home = manufacturing_home([*active_plans, *sales_plans])
    if home is None:
        return None
    home_label, home_system_id = home
    legs = await sales_delivery_legs(db, sales_plans, enabled)
    hub_by_label = {hub_label(hub): hub for hub in enabled}
    systems = await hub_system_map(db, enabled)
    stops: dict[int, dict] = {}
    if bill is not None:
        for trip in bill.trips:
            hub = hub_by_label.get(trip.hub)
            stops.setdefault(
                hub.id if hub else hash(trip.hub),
                {
                    "label": trip.hub,
                    "system_id": systems.get(hub.id) if hub else None,
                    "pickup": trip,
                    "deliveries": [],
                },
            )
    for leg in legs:
        stop = stops.setdefault(
            leg.hub.id,
            {
                "label": hub_label(leg.hub),
                "system_id": systems.get(leg.hub.id),
                "pickup": None,
                "deliveries": [],
            },
        )
        stop["deliveries"].append(leg)
    if not stops:
        return None
    built = [
        RouteStop(
            kind="deliver" if entry["deliveries"] and not entry["pickup"] else "pickup",
            label=entry["label"],
            system_id=entry["system_id"],
            jumps_from_prev=None,
            pickup=entry["pickup"],
            deliveries=tuple(entry["deliveries"]),
        )
        for entry in stops.values()
    ]
    stop_systems = [stop.system_id for stop in built]
    pairwise = await jump_distances_multi(
        db,
        [sid for sid in (home_system_id, *stop_systems) if sid is not None],
        [sid for sid in (home_system_id, *stop_systems) if sid is not None],
    )
    ordered = order_route_stops(home_system_id, built, pairwise)
    legs_out = [stop.jumps_from_prev for stop in ordered]
    total = None if any(leg is None for leg in legs_out) else sum(legs_out or [0])
    return_jumps = None
    if ordered and ordered[-1].system_id is not None:
        return_jumps = (pairwise.get(ordered[-1].system_id) or {}).get(home_system_id)
    profiled, peak, unknown, peak_label = profile_route(ordered)
    prowlers, dsts = ship_counts(peak)
    return HaulRoute(
        home_label=home_label,
        stops=profiled,
        total_jumps=total,
        return_jumps=return_jumps,
        peak_m3=peak,
        peak_after_label=peak_label,
        unknown_volume_lines=unknown,
        prowlers=prowlers,
        dsts=dsts,
    )


async def sales_delivery_legs(
    db: AsyncSession, sales_plans, enabled: list[HubRow]
) -> list[DeliveryLeg]:
    """The sales-position plans' delivery legs: each plan's target and
    its sell-down remainder, destined for the plan's pinned sell
    market (an auto pin resolving to the best-ask enabled hub).
    Sold-out plans and plans no market resolves for drop — the route
    carries only legs that exist and land somewhere."""
    if not sales_plans:
        return []
    sold = await plan_sold_counts(db, list(sales_plans))
    legs: list[DeliveryLeg] = []
    for plan in sales_plans:
        units = max(plan.units - sold.get(plan.id, 0), 0)
        if units <= 0:
            continue
        # The destination (owner call 2026-12-24): the plan's pinned
        # sell market. An AUTO pin — resolve_pinned_market answers
        # pinned-path consumers with the registry default, never the
        # sentinel — reads the pin itself and resolves to the
        # best-ask enabled hub (the sale recommendation's pick).
        hub = None
        if plan.market_json:
            try:
                pin = json.loads(plan.market_json)
            except ValueError:
                pin = None
            if isinstance(pin, dict) and pin.get("kind") == AUTO_KIND:
                recommendation = await sale_recommendation(
                    db, enabled, plan.target_type_id, units
                )
                hub = (
                    recommendation.recommended.hub
                    if recommendation.recommended
                    else None
                )
        if hub is None:
            hub = await resolve_pinned_market(db, plan.market_json)
        if hub is None:
            continue
        legs.append(
            DeliveryLeg(
                plan_id=plan.id,
                plan_label=plan.name,
                type_id=plan.target_type_id,
                type_name=plan.target_name,
                units=units,
                hub=hub,
            )
        )
    # The listing prices (the owner's "and listed" manifest ask): one
    # floor-ask read per DISTINCT destination hub over its leg types —
    # the manifest's drop rows carry what the units list against —
    # and one volume read for the freight sizing (#310's number on
    # the route).
    asks_by_hub: dict[int, dict[int, float]] = {}
    volumes_by_type: dict[int, float | None] = {}
    by_hub: dict[int, list[DeliveryLeg]] = {}
    for leg in legs:
        by_hub.setdefault(leg.hub.id, []).append(leg)
    for hub_id, hub_legs in by_hub.items():
        hub = hub_legs[0].hub
        asks = await hub_ask_prices(
            db, hub.region_id, [leg.type_id for leg in hub_legs],
            location_id=hub.location_id,
        )
        asks_by_hub[hub_id] = asks
    if legs:
        volumes_by_type = await unit_volumes(
            db, {leg.type_id for leg in legs}
        )
    return [
        replace(
            leg,
            floor_ask=asks_by_hub[leg.hub.id].get(leg.type_id),
            m3=(
                volumes_by_type[leg.type_id] * leg.units
                if volumes_by_type.get(leg.type_id) is not None
                else None
            ),
        )
        for leg in legs
    ]
