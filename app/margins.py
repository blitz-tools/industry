"""The M12 margin slice: catalog-scale pricing for the Capability
surface's Est. margin ranking — the profitability function
(app/analysis.py's chain_economics, M10's per-target-reusable engine)
run over every buildable product at one hub and cost basis.

Definitions of record (settled with the owner 2026-12-03, pinned by
tests/test_margins.py):

- **Pricing basis — ONE RUN of the target's blueprint.** Every target
  prices at exactly one run of its own blueprint (units = the target's
  products per run), so the output count is explicit and honest for
  every product: a ship is 1 unit, a 3/run component is 3 units, a
  100/run ammo type is 100 units — all sold at the hub's lowest ask.
  The chain BELOW the target keeps the resolver's real per-blueprint
  run rounding (8 needed at 3/run → 3 runs, surplus and all — the
  residue bills honestly on the input side); no per-unit value
  multiplies into a count margin (runs round per blueprint, install
  amortizes per job, quotes walk the book's depth, verdicts flip with
  quantity — margin is not linear in the count).
- **Agreement with the M10 Market panel**: the margin is the
  calculated planner page's number at the same target, count, market,
  and basis — the chain resolves with chain_plan's exact default
  semantics (best owned blueprint's ME, decryptor-free invention
  overlays at the default confidence, the registry's default
  facilities, install at their system indices), from zero (pool stock
  never credits), through the same pure quote walk (walk_buy_quotes —
  hub_buy_quotes' extracted core, shared by both surfaces).
- **Degrade — the install-cost convention**: the margin is None with
  an unpriced count whenever any side is unpriceable (no ask for the
  target at the hub, a demand type with no book, a node whose install
  degrades) — never a guessed number. The history bracket stays off
  the ranking (the point estimate only; the bracket is the Market
  panel's story). A target whose mirror bill is empty or a ≤2-unit
  placeholder (special-edition and event hulls — CCP's 1× Tritanium
  stub) is a **sell-side-only stub**, flagged so it renders as what it
  is, never as a buildable return; a real tiny bill at a collector
  price (faction shuttles) is not a stub — the bill and the margin
  are real, only the BPC is rare.

The pass is pool-independent (the economics reads mirror chain_plan's
unscoped owned-blueprint read — agreement rules), runs inside the
capability snapshot's refresh, and lands its results as columns on the
snapshot rows (the compute-site decision: the snapshot keys on pool +
market + basis, so margins are always consistent with the match they
ride).
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from .analysis import _quote_demands, chain_economics, ore_path_unit_costs
from .facilities import default_facilities, family_factors
from .industry import (
    BlueprintRow,
    adjusted_prices,
    cost_index,
    owned_blueprints_for_types,
    product_families,
    reactor_families,
)
from .invention import (
    INVENTION_CONFIDENCE_DEFAULT,
    InventionPlan,
    choose_source,
    invented_blueprint,
    invention_facts,
    invention_recipes,
    plan_invention,
)
from .markets import (
    BASIS_ORE,
    CostBasis,
    HubRow,
    apply_cost_basis,
    hub_order_book,
    walk_buy_quotes,
)
from .planner import (
    SDE_ACTIVITY_KEYS,
    ChainAdjustments,
    ChainCatalog,
    InstallCost,
    bpc_pool_runs,
    build_chain_catalog,
    facility_material_multiplier,
    install_cost,
    resolve_chain,
    select_blueprint,
)

# The bind-parameter chunk for catalog-wide id lists (build_chain_
# catalog's rule: SQLite's bind-parameter limit is not a contract).
_CHUNK = 900


@dataclass(frozen=True)
class MarginOutcome:
    """One target's batch pricing result: the run's output count (the
    target's products per run — surfaced beside the margin so a 3/run
    component never reads as "3% on one unit"), the margin percent
    (profit ÷ sell value), the unpriced-component count behind a None
    (the degrade convention's counter, ask included), and the
    sell-side-only stub flag. #187's price companion adds the absolute
    halves — `sell_value` and `profit` in ISK over the run's output —
    so a chip renders the estimate, not just a percent. Both None with
    the margin (the same unpriced degrade)."""

    target_type_id: int
    output_count: int
    margin_percent: float | None
    unpriced: int
    stub: bool = False
    sell_value: float | None = None
    profit: float | None = None


# The mirror's placeholder-bill shape: a producer row whose entire
# material list is empty or totals at most two units (the 1×
# Tritanium stub is CCP's marker for special-edition and event hulls;
# the empty list marks drop-only items). No real blueprint's whole
# bill is that small, so the run prices the sell side alone — flagged
# so it renders as what it is, never as a buildable return. A real
# tiny bill at a collector price (the faction shuttles) is NOT this:
# the bill is real, the margin is real, only the BPC is rare.
_STUB_BILL_UNITS = 2


def _chunks(ids):
    ids = list(ids)
    for start in range(0, len(ids), _CHUNK):
        yield ids[start : start + _CHUNK]


async def _adjusted_prices_all(
    db: AsyncSession, type_ids
) -> dict[int, float | None]:
    """adjusted_prices over a catalog-wide id set, chunked — the whole
    catalog's material universe exceeds SQLite's bind-parameter budget
    in one IN list."""
    prices: dict[int, float | None] = {}
    for chunk in _chunks(type_ids):
        prices.update(await adjusted_prices(db, chunk))
    return prices


async def blueprint_price_chips(
    db: AsyncSession,
    rows: Sequence[BlueprintRow],
    hub: HubRow | None,
) -> None:
    """#187's price companion (the remainder, 2026-12-26): fills each
    row's plan chips with the estimated per-unit sell and the margin
    at the DEFAULT hub — batched through catalog_margins over the
    page's chip products in one pass (M12's engine: the same read
    the Est. margin ranking uses, one run of each product's
    blueprint). The per-unit divides the run's output; a None margin
    reads the unpriced degrade (the chip keeps its honest absence,
    never a guessed number), and stub bills carry their flag for the
    tooltip. The hub: the caller resolves the Opportunities default
    (the first enabled player structure, else the liquidity
    reference); None skips the companion entirely."""
    if hub is None or not rows:
        return
    products = sorted(
        {
            chip["product_id"]
            for row in rows
            for chip in row.plan_chips
        }
    )
    if not products:
        return
    catalog = await build_chain_catalog(db, products)
    if catalog is None:
        return
    outcomes = await catalog_margins(
        db, catalog=catalog, product_ids=products, hub=hub
    )
    for row in rows:
        for chip in row.plan_chips:
            outcome = outcomes.get(chip["product_id"])
            if outcome is None:
                continue
            chip["price_hub"] = hub.name
            chip["price_per"] = (
                outcome.sell_value / outcome.output_count
                if outcome.sell_value is not None and outcome.output_count
                else None
            )
            chip["price_margin"] = outcome.margin_percent
            chip["price_stub"] = outcome.stub


async def catalog_margins(
    db: AsyncSession,
    *,
    catalog: ChainCatalog,
    product_ids: list[int],
    hub: HubRow,
    basis: CostBasis | None = None,
    buy_hub: HubRow | None = None,
) -> dict[int, MarginOutcome]:
    """Price every catalog product at one hub and cost basis — one run
    of each target's blueprint, through chain_plan's default chain
    semantics, with the hub's book read ONCE and walked per chain in
    memory (the shared pure walk is what makes the margin and a plan
    panel agree bit-for-bit). `buy_hub` is the split buy side (issue
    #189): quote walks and the basis's bid/floor-ask reads price
    there while the target's ask stays at `hub`; None keeps the
    single-market behavior."""
    bp_type_ids = sorted(
        {header.blueprint_type_id for header in catalog.headers.values()}
    )

    # chain_plan's default enrichment, bulk-read once for the whole
    # catalog: the owned-blueprint selection (ME per type), invention
    # recipes and their source facts, the registry's default
    # facilities, and the adjusted prices install costs bill at.
    owned_map: dict[int, list] = {}
    for chunk in _chunks(bp_type_ids):
        owned_map.update(await owned_blueprints_for_types(db, chunk))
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
        {choose_source(recipe).source_type_id
         for recipe in invention_map.values()}
    )
    for chunk in _chunks(source_ids):
        facts_by_source.update(await invention_facts(db, chunk))

    facilities = await default_facilities(db)
    # Per-activity family factors (#436): the default facilities'
    # fitted rig sets, per product family — the same reads chain_plan
    # uses (station defaults when no registration exists).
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
        index_cache[activity_key] = await _cost_index_at(db, facility)
    mfg_families = await product_families(db, list(catalog.headers))
    rxn_families = await reactor_families(db, list(catalog.headers))

    demand_type_ids = sorted(
        {material.type_id for mats in catalog.materials.values()
         for material in mats}
        | set(catalog.headers)
    )
    prices = await _adjusted_prices_all(db, demand_type_ids)

    # The books, read once: the BUY hub's sell lists for the walks and
    # its bid/floor-ask sides (the split and filed-order bases), the
    # SELL hub's asks for every target's sell side. Unsplit, one read
    # serves both (the pre-split shape).
    if buy_hub is None or buy_hub.id == hub.id:
        if hub.kind == "structure":
            sells, asks, bids = await hub_order_book(
                db, None, location_id=hub.location_id
            )
        else:
            sells, asks, bids = await hub_order_book(db, hub.region_id)
        floor_asks = asks
    else:
        if buy_hub.kind == "structure":
            sells, _sell_asks, bids = await hub_order_book(
                db, None, location_id=buy_hub.location_id
            )
        else:
            sells, _sell_asks, bids = await hub_order_book(db, buy_hub.region_id)
        floor_asks = _sell_asks
        if hub.kind == "structure":
            _s, asks, _b = await hub_order_book(
                db, None, location_id=hub.location_id
            )
        else:
            _s, asks, _b = await hub_order_book(db, hub.region_id)

    # #188's fifth basis at ranking scale: the ore side is hub-global
    # — read ONCE here (the buy-hub asks over the compressed-ore
    # catalog at the default refiner context, analysis.
    # ore_path_unit_costs) and applied per product inside the loop.
    ore_costs = (
        await ore_path_unit_costs(db, buy_hub if buy_hub else hub)
        if basis is not None and basis.mode == BASIS_ORE
        else None
    )

    # The shared on-cycle set — planner's SCC pass, imported from its
    # private home (match_catalog's precedent; without it every
    # resolve_chain call recomputes the catalog-wide pass, which is
    # the difference between seconds and a minute at 5,000 targets).
    from .planner import _cyclic_types

    cyclic = _cyclic_types(catalog)
    adjustments = ChainAdjustments(
        me_percent=me_percent,
        material_factors=material_factors,
        product_families=mfg_families,
        reactor_families=rxn_families,
    )
    outcomes: dict[int, MarginOutcome] = {}
    for type_id in product_ids:
        header = catalog.headers.get(type_id)
        if header is None:
            continue
        # ONE RUN of the target's blueprint — the output count is the
        # target's own products per run.
        units = max(1, header.products_per_run)
        chain = resolve_chain(
            type_id, units, catalog, cyclic=cyclic, adjustments=adjustments
        )

        # The invention overlays, chain_plan's rule: per blueprint type
        # the chain builds from, when no original is owned and the BPC
        # pool cannot cover the runs.
        runs_by_bp: dict[int, int] = {}
        for node in chain.buildable_nodes:
            bp = catalog.headers[node.type_id].blueprint_type_id
            runs_by_bp[bp] = runs_by_bp.get(bp, 0) + (node.runs or 0)
        overlays: dict[int, InventionPlan] = {}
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

        # Install per node, chain_plan's call shape: the UN-adjusted
        # base quantities at the default facility's index and tax.
        installs: dict[tuple[int, int], InstallCost] = {}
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

        # The quote basis mirrors chain_plan_economics: every type the
        # walk may price at its walked quantity, raw terminators
        # included at their full need (from zero).
        demands = _quote_demands(chain, overlays)
        for row in chain.raw_totals:
            demands[row.type_id] = max(
                demands.get(row.type_id, 0), row.qty
            )
        quotes = walk_buy_quotes(sells, demands)
        if basis is not None and basis.mode != "ask":
            if basis.mode in ("split", "bid"):
                quotes = apply_cost_basis(
                    quotes, basis, asks=floor_asks, bids=bids
                )
            elif basis.mode == BASIS_ORE:
                # #188's fifth basis at ranking scale: the ore side is
                # hub-global, computed once outside the loop and
                # applied per product — mineral terminators at the
                # cheaper of the walk and the ore path.
                quotes = apply_cost_basis(
                    quotes, basis, ore_minerals=ore_costs
                )
            else:
                quotes = apply_cost_basis(quotes, basis)
        economics = chain_economics(
            chain,
            quotes=quotes,
            on_hand={},  # from zero — stock never credits the ranking
            overlays=overlays,
            target_ask=asks.get(type_id),
            sell_range=None,  # the bracket is the Market panel's story
            installs=installs,
        )
        margin = economics.margin_percent
        unpriced = 0
        if margin is None:
            unpriced = (
                economics.input_missing_types
                + economics.install_missing_nodes
                + (1 if economics.target_ask is None else 0)
            )
        # The no-real-bill stub: the mirror publishes an empty or
        # ≤2-unit placeholder bill for the target's blueprint — the
        # margin prices the sell side alone whatever the market pays.
        target_bill_units = sum(
            demand.base_qty for demand in chain.target_node.demands
        )
        outcomes[type_id] = MarginOutcome(
            target_type_id=type_id,
            output_count=units,
            margin_percent=margin,
            unpriced=unpriced,
            stub=target_bill_units <= _STUB_BILL_UNITS,
            sell_value=economics.sell_value,
            profit=economics.profit,
        )
    return outcomes


async def _cost_index_at(db: AsyncSession, facility) -> float | None:
    """The facility's system cost index for its activity — chain_plan's
    index read (None when the facility or its system is unknown: the
    install degrades, never crashes)."""
    if facility is None:
        return None
    return await cost_index(db, facility.system_id, facility.activity)


def basis_json(basis: CostBasis | None) -> str:
    """The basis as the snapshot header records it (the pricing
    identity beside the market id — what the margins were computed at,
    for the page's freshness story)."""
    if basis is None or basis.mode == "ask":
        return json.dumps({"mode": "ask"})
    return json.dumps({"mode": basis.mode, "percent": basis.percent})
