"""The opportunities scan (#495): the buildable items that will sell
at a markup, ranked per target market.

The screen's question — "what should we build and sell here?" —
composes the planner's three established engines:

- **Buildability** (M12): ``match_catalog`` over the liquidity
  pre-filtered candidates — producible now by default, with the
  skill/blueprint-only near-misses behind the owner's toggle (a
  partial with a great markup is a training decision, not a
  tonight-opportunity; it renders flagged, never silently mixed in).
- **Input pricing** (#490): every enabled hub's book walked per
  demand line at its cheapest covering source — the auto walk, the
  same engine the planner's default prices at.
- **Sell-through** (M17/#190): the target region's 30-day candles
  (history is region-keyed — a structure target reads its region's
  flow, labeled as such) plus the target's own book — the turnover,
  the velocity, and the days-of-supply saturation.

The markup is **cost-up** — profit over the input bill — never the
M12 margin's sell-down; the two never share a denominator. The sell
side prices at the target's floor ask, falling back to the 30-day
average when the book is empty (an empty book with flowing demand is
a listing gap, not a missing market — the basis is marked per row).
The BPC run shortfall reads at the Plan chip's own count (the owner's
ask, 2026-12-25): every copy-backed blueprint's pool against its
needed runs — the plan-time runs-short vocabulary, at scan time —
with the achievable count the pools still cover: the now-vs-ideal
planning fork. Prices degrade, never guess: an unpriced input, a
missing ask, or an absent candle reads as absence, and the row keeps
its honest partial columns.
"""

from dataclasses import dataclass, field, replace
from datetime import timedelta
from time import monotonic

from sqlalchemy import bindparam, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .analysis import _quote_demands, chain_economics
from .capability import (
    BLOCKED,
    GAP_BLUEPRINT,
    GAP_FACILITY,
    GAP_LP,
    GAP_SKILL,
    PRODUCIBLE,
    match_catalog,
)
from .db import utc_now
from .facilities import default_facilities, family_factors
from .industry import (
    adjusted_prices,
    catalog_product_ids,
    cost_index,
    owned_blueprints_for_types,
    product_families,
    reactor_families,
)
from .invention import (
    INVENTION_CONFIDENCE_DEFAULT,
    choose_source,
    invented_blueprint,
    invention_facts,
    invention_recipes,
    plan_invention,
)
from .markets import (
    KIND_REGION,
    BuyQuote,
    HubRow,
    hub_order_book,
    walk_buy_quotes,
)
from .models import BuildPlan, BuildPlanNode
from .planner import (
    SDE_ACTIVITY_KEYS,
    ChainAdjustments,
    ChainCatalog,
    ChainResult,
    _cyclic_types,
    bpc_pool_runs,
    facility_material_multiplier,
    install_cost,
    resolve_chain,
    select_blueprint,
)
from .sourcing import chosen_quotes, merge_hub_quotes

# The bind-parameter chunk (the margins batch's rule: SQLite's limit
# is not a contract).
_CHUNK = 900

# CCP's stub-bill marker (the margins batch's rule): a whole material
# bill that is empty or ≤2 units prices the sell side alone — the row
# renders flagged, never as a buildable return.
_STUB_BILL_UNITS = 2


@dataclass(frozen=True)
class TradedFact:
    """One type's 30-day shape at the target region: the traded units,
    their ISK value (Σ daily average × daily volume — the honest
    turnover, not avg × count), the average price (the empty-book
    fallback's sell basis), and the trading-day count (a no-trade day
    has no row — the per-day pace divides the window width, never the
    candle count; the in-game 30-day read averages the same zeros)."""

    units: int
    isk: float
    avg_price: float | None
    days: int
    window_days: int = 30

    @property
    def per_day(self) -> float | None:
        if not self.days:
            return None
        return self.units / self.window_days


@dataclass(frozen=True)
class RunsShort:
    """The BPC run shortfall at the ideal plan quantity (the owner's
    ask, 2026-12-25): the binding blueprint's pool vs needed runs at
    the Plan chip's own count — the plan-time runs-short gate's
    vocabulary, read at scan time — how many blueprint types run
    short, and the achievable target count the pools still cover
    (what is actually possible right now; 0 when they cover
    nothing)."""

    binding_name: str
    pool: int
    needed: int
    short_count: int
    qty_now: int


@dataclass(frozen=True)
class OpportunityRow:
    """One candidate's composed opportunity: the build side (the auto
    walk's per-unit input bill, install included), the sell side (the
    target's floor ask, else the 30-day average — `sell_basis` marks
    which), and the liquidity facts (turnover, velocity, the book's
    saturation). None reads mean absence — the degrade convention."""

    type_id: int
    name: str
    products_per_run: int
    near_miss: bool
    skill_gaps: int
    blueprint_gaps: int
    build_cost_per: float | None
    ask: float | None
    avg_price: float | None
    sell_price: float | None
    sell_basis: str  # "ask" | "avg" | "none"
    profit_per: float | None
    markup: float | None
    volume_units: int
    volume_isk: float
    per_day: float | None
    book_qty: int | None
    days_of_supply: float | None
    plan_qty: int | None
    unpriced: int
    stub: bool
    runs_short: RunsShort | None


@dataclass(frozen=True)
class OpportunityScan:
    """The scan's whole read: the rows (the route sorts), the target it
    priced at, the region its candles read (a structure target names
    its region — history is region-keyed), the enabled hubs the buy
    walk covered, and the near-miss count hidden behind the toggle.
    `computed_at` is the monotonic clock the cache ages against."""

    rows: list[OpportunityRow]
    target: HubRow
    target_region_id: int | None
    buy_hubs: list[HubRow]
    near_misses_hidden: int
    computed_at: float = field(default_factory=monotonic)


# The scan cache (owner direction 2026-12-24, the dev-deployment
# stability call): the scan is a seconds-scale, event-loop-blocking
# compute — re-running it for a sort click or a markup floor wedges a
# busy app (stacked scans pool up behind the block). One scan per
# (target, near-miss toggle) per window, in-process: the view-side
# controls (sort, floor, near) re-render over the cached rows in
# milliseconds, and a target change — or a stale window — re-scans.
# Two concurrent first-misses both scan (last wins, benign); prices
# stay live reads in the sense that every window re-walks the books.
_SCAN_CACHE: dict[tuple[int, bool], OpportunityScan] = {}
_SCAN_CACHE_TTL_SECONDS = 300.0


async def claimed_blueprint_runs(db: AsyncSession) -> dict[int, int]:
    """#552 (the owner's rule): the ACTIVE/APPROVED campaigns'
    spoken-for BPC runs — each in-flight plan's NECESSARY build
    nodes' blueprint demand, summed per blueprint type (the roster's
    own need rule: bp_demand_runs, else the node's runs). Drafts
    haven't committed; post-build plans' builds are done; purchased
    and dead nodes never claim. BPOs never claim by construction —
    the netting helper's own rule (an original always builds more).
    The invention-source claims (a plan's attempts consuming a
    source BPC) are the one-claim rule's own machinery and stay the
    named follow-on."""
    from .plans import necessary_nodes  # noqa: PLC0415 (the cycle break)

    plans = (
        (
            await db.execute(
                select(BuildPlan).where(
                    BuildPlan.status.in_(("approved", "active"))
                )
            )
        )
        .scalars()
        .all()
    )
    if not plans:
        return {}
    claims: dict[int, int] = {}
    for plan in plans:
        nodes = (
            (
                await db.execute(
                    select(BuildPlanNode).where(
                        BuildPlanNode.plan_id == plan.id,
                        BuildPlanNode.sourcing == "build",
                    )
                )
            )
            .scalars()
            .all()
        )
        needed = necessary_nodes(nodes)
        for node in nodes:
            if node.id not in needed:
                continue
            need = (
                node.bp_demand_runs
                if node.bp_demand_runs is not None
                else node.runs
            )
            claims[node.blueprint_type_id] = (
                claims.get(node.blueprint_type_id, 0) + need
            )
    return claims


async def opportunity_scan_cached(
    db: AsyncSession,
    *,
    target: HubRow,
    buy_hubs: list[HubRow],
    include_near_misses: bool = False,
    window_days: int = 30,
    horizon_days: int = 3,
) -> OpportunityScan | None:
    """opportunity_scan behind the per-target cache — the route's read.
    The age in seconds rides the result's `computed_at` for the
    freshness story."""
    key = (target.id, include_near_misses)
    cached = _SCAN_CACHE.get(key)
    now = monotonic()
    if cached is not None and now - cached.computed_at < _SCAN_CACHE_TTL_SECONDS:
        return cached
    scan = await opportunity_scan(
        db,
        target=target,
        buy_hubs=buy_hubs,
        include_near_misses=include_near_misses,
        window_days=window_days,
        horizon_days=horizon_days,
    )
    if scan is not None:
        _SCAN_CACHE[key] = scan
    return scan


def scan_cache_age_seconds(scan: OpportunityScan) -> float:
    """How old a (possibly cached) scan reads — the summary's
    freshness story."""
    return max(0.0, monotonic() - scan.computed_at)


async def _hub_region_id(db: AsyncSession, hub: HubRow) -> int | None:
    """The hub's history region: a region hub IS its region; a
    structure's region resolves through its sighting's system
    (universe_locations → sde_mapSolarSystems.regionID). None when the
    chain breaks — the velocity columns read absence, never a guess."""
    if hub.kind == KIND_REGION:
        return hub.region_id
    if hub.location_id is None:
        return None
    system_id = (
        await db.execute(
            text(
                "SELECT system_id FROM universe_locations"
                " WHERE location_id = :location_id"
            ),
            {"location_id": hub.location_id},
        )
    ).scalar_one_or_none()
    if system_id is None:
        return None
    return (
        await db.execute(
            text(
                "SELECT regionID FROM sde_mapSolarSystems"
                " WHERE solarSystemID = :system_id"
            ),
            {"system_id": system_id},
        )
    ).scalar_one_or_none()


async def _traded_facts(
    db: AsyncSession,
    region_id: int,
    type_ids: list[int],
    *,
    window_days: int = 30,
) -> dict[int, TradedFact]:
    """The 30-day traded shape per type at a region, chunked over the
    candidate set (one grouped read per chunk). Types with no candles
    key nothing — the liquidity pre-filter's membership rule."""
    cutoff = (utc_now() - timedelta(days=window_days)).date()
    facts: dict[int, TradedFact] = {}
    for start in range(0, len(type_ids), _CHUNK):
        chunk = type_ids[start : start + _CHUNK]
        rows = (
            await db.execute(
                text(
                    "SELECT type_id,"
                    " CAST(SUM(volume) AS INTEGER),"
                    " SUM(average * volume),"
                    " AVG(average),"
                    " COUNT(date)"
                    " FROM market_history"
                    " WHERE region_id = :region_id"
                    " AND date > :cutoff"
                    " AND type_id IN :type_ids"
                    " GROUP BY type_id"
                ).bindparams(bindparam("type_ids", expanding=True)),
                {
                    "region_id": region_id,
                    "cutoff": cutoff,
                    "type_ids": chunk,
                },
            )
        ).all()
        for type_id, units, isk, avg, days in rows:
            facts[type_id] = TradedFact(
                units=int(units or 0),
                isk=float(isk or 0.0),
                avg_price=float(avg) if avg is not None else None,
                days=int(days or 0),
                window_days=window_days,
            )
    return facts


def _merged_walk_quotes(
    books: list[tuple[HubRow, dict[int, list[tuple[float, int]]]]],
    demands: dict[int, int],
) -> dict[int, BuyQuote]:
    """The per-line cheapest-covering walk across the hub books (the
    auto merge at each line's own need — merge_hub_quotes' rule, the
    sides left empty: the scan prices the ask basis only)."""
    per_hub = []
    for hub, sells in books:
        quotes = walk_buy_quotes(sells, demands)
        if quotes:
            per_hub.append((hub, quotes, {}, {}))
    if not per_hub:
        return {}
    return chosen_quotes(merge_hub_quotes(demands, per_hub))


def _needed_runs(chain: ChainResult, catalog: ChainCatalog) -> dict[int, int]:
    """The blueprint-type → needed-runs aggregate over a resolved
    chain (bp_demand_runs' semantics: a recurring commodity is several
    nodes drawing one pool — the sum, never one node's share)."""
    needed: dict[int, int] = {}
    for node in chain.buildable_nodes:
        bp_id = catalog.headers[node.type_id].blueprint_type_id
        needed[bp_id] = needed.get(bp_id, 0) + (node.runs or 0)
    return needed


def _short_pools(
    needed: dict[int, int],
    owned_map: dict[int, list],
    overlays: dict[int, object],
) -> dict[int, tuple[int, int]]:
    """The copy-backed blueprint types whose pool cannot cover the
    needed runs — bp → (pool, needed). An original's runs are
    unlimited (fresh_node_state's rule); a blueprint the invention
    overlay already covers is skipped (the plan-time gate reads it
    pending-invention, a planned state, never a gap)."""
    short: dict[int, tuple[int, int]] = {}
    for bp_id, runs_needed in needed.items():
        if bp_id in overlays:
            continue
        owned = owned_map.get(bp_id, [])
        if any(row.is_original for row in owned):
            continue
        pool = bpc_pool_runs(owned)
        if pool < runs_needed:
            short[bp_id] = (pool, runs_needed)
    return short


def _runs_short_facts(
    type_id: int,
    plan_qty: int,
    units: int,
    *,
    catalog: ChainCatalog,
    cyclic: set[int],
    adjustments: ChainAdjustments,
    owned_map: dict[int, list],
    bp_names: dict[int, str],
    overlays: dict[int, object],
) -> RunsShort | None:
    """The BPC run shortfall at the ideal plan quantity (the owner's
    ask, 2026-12-25): the chain re-resolved at the Plan chip's own
    count — the same runs math the planner does at plan time — every
    copy-backed blueprint's pool against its needed runs. The
    achievable count (`qty_now`) is a target count the pools still
    cover: runs are ceil-linear in the target count, so
    the proportional bound (pool × k_ideal ÷ needed) is exact for a
    single-node pool and the target's own blueprint, then VERIFIED
    against the walk — a pool backing several nodes carries per-node
    ceil slack the bound cannot see, and the now-plan chip never
    promises more than the pool holds (degrade to zero, never guess).
    None when the pools cover the ideal or every chain blueprint is
    an original. Only well-posed when the pool holds every chain
    blueprint — the caller gates on the match's blueprint gaps (a
    missing blueprint is the missing slice's story; the run question
    is moot)."""
    k_ideal = -(-plan_qty // units)
    plan_chain = resolve_chain(
        type_id, plan_qty, catalog, cyclic=cyclic, adjustments=adjustments
    )
    short = _short_pools(_needed_runs(plan_chain, catalog), owned_map, overlays)
    if not short:
        return None
    k_now = min(pool * k_ideal // needed for pool, needed in short.values())
    for _ in range(3):
        if k_now <= 0:
            break
        remaining = _short_pools(
            _needed_runs(
                resolve_chain(
                    type_id,
                    k_now * units,
                    catalog,
                    cyclic=cyclic,
                    adjustments=adjustments,
                ),
                catalog,
            ),
            owned_map,
            overlays,
        )
        if not remaining:
            break
        k_now = min(
            pool * k_now // needed for pool, needed in remaining.values()
        )
    else:
        # Unconverged — a pool backs too many nodes for the bound to
        # settle inside three passes; degrade honestly rather than
        # promise a count the walk contradicts.
        k_now = 0
    # The binding constraint: the short pool with the least achievable
    # count (the target's own blueprint wins ties — the most intuitive
    # name); the badge reads its pool-vs-needed AT THE IDEAL.
    target_bp = catalog.headers[type_id].blueprint_type_id

    def _cap(item: tuple[int, tuple[int, int]]) -> tuple[int, bool, int]:
        bp_id, (pool, needed) = item
        return (pool * k_ideal // needed, bp_id != target_bp, bp_id)

    binding_bp, (pool, needed) = min(short.items(), key=_cap)
    return RunsShort(
        binding_name=bp_names.get(binding_bp, f"#{binding_bp}"),
        pool=pool,
        needed=needed,
        short_count=len(short),
        qty_now=k_now * units,
    )


async def opportunity_scan(
    db: AsyncSession,
    *,
    target: HubRow,
    buy_hubs: list[HubRow],
    participants: list[int] | None = None,
    include_near_misses: bool = False,
    window_days: int = 30,
    horizon_days: int = 3,
) -> OpportunityScan | None:
    """Run the scan: the liquidity pre-filter, the buildability match,
    the multi-hub economics, and the liquidity columns — composed per
    candidate into OpportunityRows (the route sorts; the scan is the
    one truth). None when the catalog is empty or nothing traded at
    the target region in the window (the page renders its empty
    state)."""

    product_ids = await catalog_product_ids(db)
    if not product_ids or not buy_hubs:
        return None
    region_id = await _hub_region_id(db, target)
    traded = (
        await _traded_facts(
            db, region_id, product_ids, window_days=window_days
        )
        if region_id is not None
        else {}
    )
    if not traded:
        return OpportunityScan(
            rows=[],
            target=target,
            target_region_id=region_id,
            buy_hubs=buy_hubs,
            near_misses_hidden=0,
        )
    candidates = sorted(traded)

    # #552 (the owner's rule): the ACTIVE/APPROVED campaigns' claims
    # net off the pool BEFORE the match — a fully-claimed BPC set is
    # not a new-build opportunity (the campaigns in flight are
    # building it), and an original always survives. The claims read
    # runs once per scan; the 5-minute cache window is the claims'
    # own freshness bound.
    claims = await claimed_blueprint_runs(db)
    # The buildability match over the traded subset (seconds scale —
    # the full census is the capability snapshot's own pass).
    batch = await match_catalog(
        db,
        participants=participants,
        product_ids=candidates,
        claimed_runs=claims,
    )
    if batch is None:
        return None
    matches = {match.target_type_id: match for match in batch.matches}

    # The candidate classes: producible now, plus the skill/blueprint-
    # only near-misses behind the toggle (LP and facility gaps are
    # structural, not a tonight-opportunity — those partials stay off
    # the screen entirely).
    rows_targets: list[int] = []
    near_misses_hidden = 0
    for type_id in candidates:
        match = matches.get(type_id)
        if match is None:
            continue
        if match.buildability == PRODUCIBLE:
            rows_targets.append(type_id)
        elif (
            match.buildability != BLOCKED
            and not match.gap_counts.get(GAP_LP)
            and not match.gap_counts.get(GAP_FACILITY)
        ):
            if include_near_misses:
                rows_targets.append(type_id)
            else:
                near_misses_hidden += 1
    if not rows_targets:
        return OpportunityScan(
            rows=[],
            target=target,
            target_region_id=region_id,
            buy_hubs=buy_hubs,
            near_misses_hidden=near_misses_hidden,
        )

    catalog = batch.catalog

    # The books, read once: the target's (its asks and depth ARE the
    # sell side; its sells join the buy walk), then every other
    # enabled hub's.
    target_sells, target_asks, _target_bids = await hub_order_book(
        db, target.region_id, location_id=target.location_id
    )
    books: list[tuple[HubRow, dict[int, list[tuple[float, int]]]]] = []
    for hub in buy_hubs:
        if hub.id == target.id and hub.kind == target.kind:
            books.append((target, target_sells))
        elif hub.kind == KIND_REGION:
            sells, _asks, _bids = await hub_order_book(db, hub.region_id)
            books.append((hub, sells))
        else:
            sells, _asks, _bids = await hub_order_book(
                db, None, location_id=hub.location_id
            )
            books.append((hub, sells))

    # The margins batch's enrichment reads, bulk over the candidate
    # set: the owned-blueprint ME, the invention recipes, the default
    # facilities with their rig factors and indices, the adjusted
    # prices install costs bill at.
    bp_type_ids = sorted(
        {header.blueprint_type_id for header in catalog.headers.values()}
    )
    owned_map: dict[int, list] = {}
    for start in range(0, len(bp_type_ids), _CHUNK):
        owned_map.update(
            await owned_blueprints_for_types(
                db, bp_type_ids[start : start + _CHUNK]
            )
        )
    # #552: the same netting over the row-level pool — the BPC runs
    # the campaigns have spoken for leave the opportunity reads (the
    # runs-short chip's pool, the selected ME), originals untouched.
    if claims:
        for type_id, rows in list(owned_map.items()):
            if any(row.is_original for row in rows):
                continue  # an original always stays
            spoken = claims.get(type_id, 0)
            if spoken <= 0:
                continue
            remaining: list = []
            pool_runs = sum(row.runs or 0 for row in rows)
            surplus = pool_runs - spoken
            for row in sorted(
                rows, key=lambda row: -(row.runs or 0)
            ):
                if surplus > 0 and (row.runs or 0) <= surplus:
                    remaining.append(row)  # the copy survives whole
                    surplus -= row.runs or 0
                elif surplus > 0:
                    remaining.append(
                        replace(row, runs=surplus)
                    )  # the largest copy carries the remainder
                    surplus = 0
            owned_map[type_id] = remaining
    selected_by_type = {
        type_id: select_blueprint(owned_map.get(header.blueprint_type_id, []))
        for type_id, header in catalog.headers.items()
    }
    me_percent = {
        type_id: selected.material_efficiency if selected is not None else 0
        for type_id, selected in selected_by_type.items()
    }
    invention_map = await invention_recipes(db, bp_type_ids)
    for type_id, header in catalog.headers.items():
        if selected_by_type[type_id] is not None:
            continue  # an owned blueprint's synced ME wins
        recipe = invention_map.get(header.blueprint_type_id)
        if recipe is not None and len(recipe.sources) == 1:
            me_percent[type_id] = invented_blueprint(
                recipe.sources[0].runs_per_success, None
            ).me
    facts_by_source: dict[int, object] = {}
    source_ids = sorted(
        {choose_source(recipe).source_type_id for recipe in invention_map.values()}
    )
    for start in range(0, len(source_ids), _CHUNK):
        facts_by_source.update(
            await invention_facts(db, source_ids[start : start + _CHUNK])
        )

    facilities = await default_facilities(db)
    material_factors: dict[str, tuple[float, dict[str, float]]] = {}
    index_cache: dict[str, float | None] = {}
    structure_by_activity: dict[str, object | None] = {}
    for activity_key in ("manufacturing", "reactions"):
        facility = facilities.get(activity_key)
        structure_by_activity[activity_key] = facility
        material_factors[activity_key] = (
            facility_material_multiplier(
                facility.structure_type if facility else "station"
            ),
            {
                family: me
                for family, (me, _te) in family_factors(
                    facility.rigs if facility is not None else [],
                    facility.security_class if facility is not None else None,
                ).items()
            },
        )
        index_cache[activity_key] = await cost_index(
            db, facility.system_id if facility else None, activity_key
        )
    mfg_families = await product_families(db, list(catalog.headers))
    rxn_families = await reactor_families(db, list(catalog.headers))

    price_ids = sorted(
        {
            material.type_id
            for mats in catalog.materials.values()
            for material in mats
        }
        | set(catalog.headers)
    )
    prices: dict[int, float | None] = {}
    for start in range(0, len(price_ids), _CHUNK):
        prices.update(
            await adjusted_prices(db, price_ids[start : start + _CHUNK])
        )

    cyclic = _cyclic_types(catalog)
    adjustments = ChainAdjustments(
        me_percent=me_percent,
        material_factors=material_factors,
        product_families=mfg_families,
        reactor_families=rxn_families,
    )
    # The blueprint-name map for the runs-short badge (names cover
    # products and terminators, never the blueprint types themselves).
    bp_names = {
        header.blueprint_type_id: header.blueprint_name
        for header in catalog.headers.values()
    }

    rows: list[OpportunityRow] = []
    for type_id in rows_targets:
        header = catalog.headers.get(type_id)
        if header is None:
            continue
        match = matches[type_id]
        units = max(1, header.products_per_run)
        chain = resolve_chain(
            type_id, units, catalog, cyclic=cyclic, adjustments=adjustments
        )

        # The invention overlays (the margins batch's rule): per
        # blueprint the chain builds from, when no original is owned
        # and the BPC pool cannot cover the runs.
        runs_by_bp: dict[int, int] = {}
        for node in chain.buildable_nodes:
            bp = catalog.headers[node.type_id].blueprint_type_id
            runs_by_bp[bp] = runs_by_bp.get(bp, 0) + (node.runs or 0)
        overlays = {}
        for bp_type_id, runs_needed in sorted(runs_by_bp.items()):
            recipe = invention_map.get(bp_type_id)
            if recipe is None:
                continue
            owned = owned_map.get(bp_type_id, [])
            if any(row.is_original for row in owned):
                continue
            pool = bpc_pool_runs(owned)
            if pool >= runs_needed:
                continue
            source = choose_source(recipe)
            overlays[bp_type_id] = plan_invention(
                recipe,
                runs_needed=runs_needed,
                owned_pool_runs=pool,
                decryptor=None,
                confidence=INVENTION_CONFIDENCE_DEFAULT,
                facts=facts_by_source.get(source.source_type_id),
            )

        installs = {}
        for node in chain.buildable_nodes:
            node_header = catalog.headers[node.type_id]
            activity_key = SDE_ACTIVITY_KEYS.get(
                node_header.activity_id, "manufacturing"
            )
            facility = structure_by_activity.get(activity_key)
            base_quantities = {
                demand.type_id: demand.base_qty * node.runs
                for demand in node.demands
            }
            installs[(node.type_id, node.phase)] = install_cost(
                base_quantities,
                prices,
                system_index=index_cache.get(activity_key),
                structure_type=facility.structure_type if facility else "station",
                tax_rate=facility.tax_rate if facility else None,
                fw_space=facility.fw_space if facility else False,
            )

        demands = _quote_demands(chain, overlays)
        for row in chain.raw_totals:
            demands[row.type_id] = max(demands.get(row.type_id, 0), row.qty)
        quotes = _merged_walk_quotes(books, demands)

        ask = target_asks.get(type_id)
        fact = traded.get(type_id)
        avg_price = fact.avg_price if fact is not None else None
        if ask is not None:
            sell_price, sell_basis = ask, "ask"
        elif avg_price is not None:
            sell_price, sell_basis = avg_price, "avg"
        else:
            sell_price, sell_basis = None, "none"

        economics = chain_economics(
            chain,
            quotes=quotes,
            on_hand={},  # from zero — the scan asks what a build costs
            overlays=overlays,
            target_ask=sell_price,
            sell_range=None,  # the bracket is the Market panel's story
            installs=installs,
        )
        input_total = economics.input_total_cost
        install_total = economics.install_cost
        build_cost_per = None
        if input_total is not None and install_total is not None:
            build_cost_per = (input_total + install_total) / units
        profit_per = (
            sell_price - build_cost_per
            if sell_price is not None and build_cost_per is not None
            else None
        )
        markup = (
            profit_per / build_cost_per * 100
            if profit_per is not None and build_cost_per
            else None
        )
        unpriced = economics.input_missing_types + economics.install_missing_nodes
        if sell_price is None:
            unpriced += 1
        book_qty = 0
        for _price, volume in target_sells.get(type_id) or ():
            book_qty += volume
        per_day = fact.per_day if fact is not None else None
        days_of_supply = (
            book_qty / per_day if book_qty is not None and per_day else None
        )
        plan_qty = (
            max(1, round(per_day * horizon_days)) if per_day is not None else None
        )
        # The BPC run shortfall at the Plan chip's own count (the
        # owner's ask, 2026-12-25): what is actually possible right
        # now vs the ideal. Well-posed only when the pool holds every
        # chain blueprint — a missing blueprint is the missing slice's
        # story, and the run question is moot behind it.
        runs_short = None
        if plan_qty is not None and not match.blueprint_gaps:
            runs_short = _runs_short_facts(
                type_id,
                plan_qty,
                units,
                catalog=catalog,
                cyclic=cyclic,
                adjustments=adjustments,
                owned_map=owned_map,
                bp_names=bp_names,
                overlays=overlays,
            )
        target_bill_units = sum(
            demand.base_qty for demand in chain.target_node.demands
        )
        rows.append(
            OpportunityRow(
                type_id=type_id,
                name=match.target_name,
                products_per_run=header.products_per_run,
                near_miss=match.buildability != PRODUCIBLE,
                skill_gaps=match.gap_counts.get(GAP_SKILL, 0),
                blueprint_gaps=match.gap_counts.get(GAP_BLUEPRINT, 0),
                build_cost_per=build_cost_per,
                ask=ask,
                avg_price=avg_price,
                sell_price=sell_price,
                sell_basis=sell_basis,
                profit_per=profit_per,
                markup=markup,
                volume_units=fact.units if fact is not None else 0,
                volume_isk=fact.isk if fact is not None else 0.0,
                per_day=per_day,
                book_qty=book_qty,
                days_of_supply=days_of_supply,
                plan_qty=plan_qty,
                unpriced=unpriced,
                stub=target_bill_units <= _STUB_BILL_UNITS,
                runs_short=runs_short,
            )
        )
    return OpportunityScan(
        rows=rows,
        target=target,
        target_region_id=region_id,
        buy_hubs=buy_hubs,
        near_misses_hidden=near_misses_hidden,
    )
