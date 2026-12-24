"""Market analysis (M10): the build-vs-buy verdict math and target
profitability over a resolved chain — the per-target-reusable function
M12's catalog ranking calls (catalog-scale lazy resolution stays M12's
own performance slice, per the recorded acceptance criteria).

Pins (decisions of record — MILESTONES.md M10, settled at pickup
2026-12-02):

- The estimated sell price is the selected hub's LOWEST ASK — the
  side a patient seller lists against; the profit bracket spans the
  5th–95th percentile of the synced 30-day history.
- Buy-side prices are VOLUME-WEIGHTED: the hub's sell orders walk
  ascending until the need is covered (a bulk need at the floor
  order's volume is fiction); quotes arrive pre-weighted from
  app/markets.py's reads.
- Verdicts are isolated per commodity: chain-adjusted build cost —
  the node's adjusted input demands at market, its install cost, and
  its invention inputs when the blueprint is invention-sourced —
  against buying the node's quantity at the same market. They are
  recommendations; the Purchase⇄Build chips stay authoritative (the
  2026-11-22 record — a verdict never flips a chip).
- The plan's input cost follows the recommended strategy recursively:
  a buy verdict spends its buy cost and cuts its subtree; a build
  verdict spends its inputs and its install. The TARGET is the
  one exception (the owner's 2026-12-02 direction): it always builds
  — its buy verdict is a cheaper-to-buy FLAG, never spend
  in the walk, so the readout is build economics rather than an
  end-product flip. STOCK splits by surface (the same direction): the
  calculated page prices raw terminators at their FULL walked need —
  from zero, answering "at what rates can we build this within a
  profit" — while the rendered plan's running estimate counts only
  the GAP over materialized stock (the plan of record acquiring
  against its own rows; true reconciliation is M16's ledger).
  Quotes weight at
  full-chain quantities (the read's basis) — a documented v1
  simplification when verdicts shrink a raw's actual need below the
  walked total.
- Missing prices degrade (None with counters, the install-cost
  convention) — never a guessed number. Cycle-cut demands price as
  acquired raws (the walk treats them as terminal).
- The COST BASIS (the M10 open item) re-prices every buy side —
  verdict comparisons, raw gaps, invention inputs — at the hub's
  bid/ask split, a custom percentage of the walk, or a filed buy
  order (the top bid plus the margin it takes to head the queue,
  capped at the floor ask); the sell side
  stays the lowest-ask pin regardless. A view state on both plan
  surfaces, never pinned at export.

Everything here is pure: the chain arrives resolved and enriched
(chain_plan's ChainResult), prices arrive as quotes, stock arrives
measured. The route layer owns the reads and the rendering.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .industry import active_skill_levels, compressed_ore_catalog
from .invention import InventionPlan
from .markets import (
    AUTO_KIND,
    BASIS_ORE,
    BuyQuote,
    CostBasis,
    HubRow,
    apply_cost_basis,
    history_percentile_range,
    hub_ask_prices,
    hub_bid_prices,
    hub_buy_quotes,
)
from .models import Character
from .planner import ChainPlan, ChainResult, InstallCost
from .refinery import (
    SKILL_REPROCESSING,
    SKILL_REPROCESSING_EFFICIENCY,
    OreCandidate,
    build_candidates,
    default_refiner,
    mineral_unit_costs,
    rare_excluded,
)
from .sourcing import (
    SaleRecommendation,
    SourcedQuote,
    chosen_quotes,
    chosen_sides,
    multi_hub_buy_quotes,
    sale_recommendation,
)


@dataclass(frozen=True)
class NodeVerdict:
    """One buildable node's isolated comparison: building it against
    buying its quantity at the same market. `savings_percent` reads
    like the mockup's chips — (build − buy) ÷ buy, so Build −30% means
    building costs 30% less; None marks an unpriceable side (the
    verdict degrades, never guesses)."""

    type_id: int
    phase: int
    qty: int
    build_cost: float | None
    buy_cost: float | None
    verdict: str | None  # "build" | "buy" | None
    savings_percent: float | None


@dataclass(frozen=True)
class RawGapCost:
    """One raw terminator's verdict-following acquisition cost: the
    walked need, the pool stock covering it from the bottom, and the
    gap priced at the hub (None when the type has no book there)."""

    type_id: int
    need: int
    on_hand: int
    gap: int
    unit_price: float | None
    cost: float | None


@dataclass(frozen=True)
class ChainEconomics:
    """The plan's economics: per-node verdicts, the raw gap costs, and
    the rolled-up totals the Market panel renders. `input_cost` and
    `install_cost` are the verdict-following spends; each is None with
    its counter whenever a component lacks a price (the install-cost
    degrade convention). The input-cost components
    (`buy_verdict_cost`, `raw_gap_cost`, `invention_cost`) sum to it —
    partial sums when the total degrades, for the tile's breakdown
    clause. `profit_low`/`profit_high` bracket the sell side only —
    inputs stay at their point estimates."""

    verdicts: tuple[NodeVerdict, ...]
    raw_gaps: tuple[RawGapCost, ...]
    input_cost: float | None
    input_total_cost: float | None
    input_missing_types: int
    install_cost: float | None
    install_missing_nodes: int
    buy_verdict_cost: float
    raw_gap_cost: float
    raw_total_cost: float
    invention_cost: float
    target_ask: float | None
    sell_value: float | None
    profit: float | None
    margin_percent: float | None
    profit_low: float | None
    profit_high: float | None
    # The walk's final buy-side quote basis (#378): type id → unit
    # price, AFTER any cost-basis re-pricing — the same prices the
    # profit readout priced the bill at, so the shape calculator's
    # rounding deltas price consistently with the profit they divide.
    # Empty when nothing priced.
    unit_prices: dict[int, float] = field(default_factory=dict)
    # The auto-sourcing display halves (#490), None on the pinned path:
    # `sourced` keys each demand line's multi-hub resolution (the
    # chosen hub, its walked quote, the alternatives), `sale` carries
    # the sell-side recommendation (every enabled hub's ask, depth,
    # velocity). The economics numbers above already price at these —
    # the fields exist so the where-to-buy and where-to-sell surfaces
    # read from the same walk.
    sourced: dict[int, SourcedQuote] | None = None
    sale: SaleRecommendation | None = None


def chain_economics(
    chain: ChainResult,
    *,
    quotes: dict[int, BuyQuote],
    on_hand: dict[int, int],
    overlays: dict[int, InventionPlan] | None = None,
    target_ask: float | None = None,
    sell_range: tuple[float, float] | None = None,
    sourcing: dict[tuple[int, int], str] | None = None,
    installs: dict[tuple[int, int], InstallCost] | None = None,
) -> ChainEconomics:
    """Compute a resolved chain's build-vs-buy verdicts and
    profitability. `quotes` keys every type the walk may price (node
    types, demand types, invention inputs, the target); `on_hand` is
    the pool stock measurement (raw types); `overlays` are chain_plan's
    invention overlays (invention inputs join the build side);
    `target_ask` is the selected hub's lowest ask for the target;
    `sell_range` is the history percentile bracket. `sourcing` — the
    rendered plan's Purchase⇄Build chip states, keyed (type, phase) —
    OVERRIDES the price verdicts in the walk (the chips are
    authoritative, the 2026-11-22 record): a purchase-marked node
    spends its buy cost and cuts its subtree regardless of what the
    prices say; the verdict rows still show the comparison.
    `installs` — keyed (type, phase) — supplies each node's install
    cost when the chain arrives WITHOUT chain_plan's enrichment (calc
    None, the catalog-scale margin batch's shape); a node missing from
    both degrades by the install convention, never a guessed number."""
    overlays = overlays or {}

    def _install(node) -> InstallCost | None:
        if node.calc is not None:
            return node.calc.install
        return (installs or {}).get((node.type_id, node.phase))

    def _unit(type_id: int) -> float | None:
        quote = quotes.get(type_id)
        return quote.unit_price if quote is not None else None

    def _invention_cost(node) -> tuple[float | None, bool]:
        """(cost, priced): the expected invention inputs for a node
        whose blueprint the chain invents — datacores and decryptors
        at the attempts bought, plus the relic itself per attempt for
        T3 grades (the T2 source-BPC runs are stock or copy-layer
        costs, not market buys). None when any input is unpriced."""
        overlay = overlays.get(node.blueprint_type_id or 0)
        if overlay is None:
            return 0.0, True
        cost = 0.0
        for type_id, quantity in overlay.expected_materials:
            unit = _unit(type_id)
            if unit is None:
                return None, False
            cost += unit * quantity
        if overlay.decryptor is not None:
            unit = _unit(overlay.decryptor.type_id)
            if unit is None:
                return None, False
            cost += unit * overlay.attempts
        if len(overlay.recipe.sources) > 1:
            unit = _unit(overlay.source.source_type_id)
            if unit is None:
                return None, False
            cost += unit * overlay.attempts
        return cost, True

    # Isolated verdicts, one per buildable node.
    verdicts: list[NodeVerdict] = []
    verdict_by_key: dict[tuple[int, int], NodeVerdict] = {}
    for node in chain.buildable_nodes:
        build_cost: float | None = None
        buy_cost: float | None = None
        verdict = None
        savings: float | None = None
        install = _install(node)
        if install is not None:
            priced = True
            build_cost = 0.0
            for demand in node.demands:
                unit = _unit(demand.type_id)
                if unit is None:
                    priced = False
                else:
                    build_cost += unit * demand.required_qty
            invention_cost, invention_priced = _invention_cost(node)
            if invention_cost is not None:
                build_cost += invention_cost
            priced = priced and invention_priced
            if install.total is None:
                build_cost = None  # no guessed install — degrade the side
            elif priced:
                build_cost += install.total
            else:
                build_cost = None
        buy_unit = _unit(node.type_id)
        if buy_unit is not None:
            buy_cost = buy_unit * node.qty
        if build_cost is not None and buy_cost is not None and buy_cost > 0:
            savings = (build_cost - buy_cost) / buy_cost * 100
            verdict = "build" if build_cost < buy_cost else "buy"
        node_verdict = NodeVerdict(
            type_id=node.type_id,
            phase=node.phase,
            qty=node.qty,
            build_cost=build_cost,
            buy_cost=buy_cost,
            verdict=verdict,
            savings_percent=savings,
        )
        verdicts.append(node_verdict)
        verdict_by_key[(node.type_id, node.phase)] = node_verdict

    # The verdict-following walk from the target: buy verdicts spend
    # their buy cost and cut their subtree; build verdicts spend their
    # inputs, their invention inputs, and their install; raw demands
    # tally per type and price only their gap over pool stock. The
    # TARGET always builds (the owner's 2026-12-02 direction, the
    # Caracal review catch): the readout is build economics — inputs
    # at the cost basis against the finished product's sell value — so
    # the target's own buy verdict stays a displayed flag (buying the
    # finished product cheaper than building it), never an
    # end-product flip in the math. Intermediates keep the full
    # semantics: buying a component instead of building it is a real
    # sourcing decision inside the plan.
    node_by_key = {(n.type_id, n.phase): n for n in chain.buildable_nodes}
    raw_tally: dict[int, int] = {}
    buy_verdict_cost = 0.0
    raw_gap_cost = 0.0
    raw_total_cost = 0.0
    invention_cost_total = 0.0
    input_missing = 0
    install_total = 0.0
    install_missing = 0
    visited: set[tuple[int, int]] = set()

    def _walk(node) -> None:
        nonlocal buy_verdict_cost, raw_gap_cost, invention_cost_total
        nonlocal input_missing, install_total, install_missing
        key = (node.type_id, node.phase)
        if key in visited:
            return
        visited.add(key)
        decision = (sourcing or {}).get(key) or verdict_by_key[key].verdict
        if decision == "move":
            # #413's Move verdict: acquired from the staged buffer —
            # no build side (its inputs never bill), no market verdict
            # (the chip is authoritative), and the cost flows through
            # the move line's raw-gap row below (as-if-purchased at
            # the hub, the ledger rule).
            return
        if not node.is_target and decision in ("buy", "purchase"):
            buy_cost = verdict_by_key[key].buy_cost
            if buy_cost is None:
                # A purchase-marked node with no book at the hub: the
                # chip is authoritative but unpriceable — degrade.
                input_missing += 1
            else:
                buy_verdict_cost += buy_cost
            return
        calc = _install(node)
        if calc is None or calc.total is None:
            install_missing += 1
        else:
            install_total += calc.total
        for demand in node.demands:
            # A demand's node sits exactly one phase below its
            # consumer (the walk's level structure); a miss means a
            # terminator — a raw, or a cycle cut priced as acquired.
            child = node_by_key.get((demand.type_id, node.phase - 1))
            if child is not None:
                _walk(child)
            else:
                raw_tally[demand.type_id] = (
                    raw_tally.get(demand.type_id, 0) + demand.required_qty
                )
        invention_cost, invention_priced = _invention_cost(node)
        if invention_cost is not None:
            invention_cost_total += invention_cost
        if not invention_priced:
            input_missing += 1

    _walk(chain.target_node)

    raw_gaps: list[RawGapCost] = []
    for type_id in sorted(raw_tally):
        need = raw_tally[type_id]
        stock = on_hand.get(type_id, 0)
        gap = max(0, need - stock)
        unit = _unit(type_id)
        if unit is None:
            input_missing += 1
            cost = None
        else:
            cost = unit * gap
            raw_gap_cost += cost
            raw_total_cost += unit * need
        raw_gaps.append(
            RawGapCost(
                type_id=type_id,
                need=need,
                on_hand=stock,
                gap=gap,
                unit_price=unit,
                cost=cost,
            )
        )
    input_cost = buy_verdict_cost + raw_gap_cost + invention_cost_total
    input_total_cost = buy_verdict_cost + raw_total_cost + invention_cost_total

    sell_value = target_ask * chain.units if target_ask is not None else None
    profit = margin = None
    if (
        sell_value is not None
        and input_missing == 0
        and install_missing == 0
    ):
        # The profit counts the TOTAL bill (the owner's 2026-12-04
        # direction): sell − total inputs − install. The remaining
        # spend stays a separate readout — not counting held
        # materials inflated the estimate.
        profit = sell_value - input_total_cost - install_total
        margin = (profit / sell_value * 100) if sell_value else None
    profit_low = profit_high = None
    if sell_range is not None and input_missing == 0 and install_missing == 0:
        profit_low = sell_range[0] * chain.units - input_total_cost - install_total
        profit_high = sell_range[1] * chain.units - input_total_cost - install_total
    return ChainEconomics(
        verdicts=tuple(verdicts),
        raw_gaps=tuple(raw_gaps),
        input_cost=input_cost if input_missing == 0 else None,
        input_total_cost=input_total_cost if input_missing == 0 else None,
        input_missing_types=input_missing,
        install_cost=install_total if install_missing == 0 else None,
        install_missing_nodes=install_missing,
        buy_verdict_cost=buy_verdict_cost,
        raw_gap_cost=raw_gap_cost,
        raw_total_cost=raw_total_cost,
        invention_cost=invention_cost_total,
        target_ask=target_ask,
        sell_value=sell_value,
        profit=profit,
        margin_percent=margin,
        profit_low=profit_low,
        profit_high=profit_high,
        unit_prices={
            type_id: quote.unit_price
            for type_id, quote in quotes.items()
        },
    )


# --- The plan glue (reads; DB below this line) ----------------------------------


def _quote_demands(
    chain: ChainResult, overlays: dict[int, InventionPlan]
) -> dict[int, int]:
    """Every type the walk may price, at its walked quantity: node
    types, raw totals, and the invention inputs at their expected
    counts (datacores, decryptors, T3 relics)."""
    demands: dict[int, int] = {
        node.type_id: node.qty for node in chain.buildable_nodes
    }
    for overlay in overlays.values():
        for type_id, quantity in overlay.expected_materials:
            demands[type_id] = demands.get(type_id, 0) + quantity
        if overlay.decryptor is not None:
            demands[overlay.decryptor.type_id] = (
                demands.get(overlay.decryptor.type_id, 0) + overlay.attempts
            )
        if len(overlay.recipe.sources) > 1:  # T3: one relic per attempt
            source = overlay.source.source_type_id
            demands[source] = demands.get(source, 0) + overlay.attempts
    return demands


async def ore_path_unit_costs(
    db: AsyncSession,
    buy_hub: HubRow,
    *,
    prepared: Sequence[OreCandidate] | None = None,
) -> dict[int, float]:
    """The ore basis's ore side (#188's fifth basis): per-mineral unit
    costs over the priced candidates. `prepared` (the plan surfaces'
    per-context path — the Ore tab's own refiner/refinery/implant/
    family state, plans.ore_basis_candidates) wins when given; the
    default context — one roster, one de-facto refiner, the same
    default the Ore tab carries (the 2026-12-10 owner direction) — is
    the roster's MOST-TRAINED REPROCESSOR's live skills at the
    NPC-station default (no rig, security, or hull claims: a
    deliberately conservative yield, so the ore side wins only when
    it truly wins). The rare low-market-volume class stays OUT here
    too — the default curation every ore surface shares (the
    2026-12-10 follow-up: this path carries no view, so there is no
    orex opt-in, and hard-to-get ore never reads as a priced path).
    Empty when the mirror carries no catalog or the hub lists no ore
    — the basis degrades to the plain walk, never a guessed number."""
    if prepared is not None:
        return {
            mineral: float(cost)
            for mineral, cost in mineral_unit_costs(prepared).items()
        }
    roster = (
        (
            await db.execute(
                select(Character.character_id, Character.name).order_by(
                    Character.name
                )
            )
        )
        .all()
    )
    levels_by_char: dict[int, dict[int, int]] = (
        (
            await active_skill_levels(db, [character_id for character_id, _ in roster])
        )
        if roster
        else {}
    )
    best = default_refiner(roster, levels_by_char)
    levels = levels_by_char.get(best, {}) if best is not None else {}
    ores = await compressed_ore_catalog(db)
    if not ores:
        return {}
    ores = rare_excluded(ores)
    asks = await hub_ask_prices(
        db,
        buy_hub.region_id,
        [ore.type_id for ore in ores],
        location_id=buy_hub.location_id,
    )
    if not asks:
        return {}
    candidates = build_candidates(
        ores,
        reprocessing=levels.get(SKILL_REPROCESSING, 0),
        efficiency=levels.get(SKILL_REPROCESSING_EFFICIENCY, 0),
        rig="none",
        implant="none",
        security="high",
        structure_type="station",
        skill_levels=levels,
        unit_costs=asks,
    )
    return {
        mineral: float(cost) for mineral, cost in mineral_unit_costs(candidates).items()
    }


async def economics_at_hub(
    db: AsyncSession,
    chain: ChainResult,
    *,
    overlays: dict[int, InventionPlan],
    on_hand: dict[int, int],
    hub: HubRow | None,
    raw_demand_qty: dict[int, int] | None = None,
    sourcing: dict[tuple[int, int], str] | None = None,
    basis: CostBasis | None = None,
    buy_hub: HubRow | None = None,
    ore_candidates: Sequence[OreCandidate] | None = None,
    hubs: list[HubRow] | None = None,
) -> ChainEconomics | None:
    """A chain's economics at one market hub: reads the hub's book (a
    region hub's rows, or a player market's location-scoped book with
    no history bracket) and runs the verdict engine. `raw_demand_qty`
    carries the raw terminators' walked quantities into the quote
    basis (the calculated page's raw totals; the rendered plan's
    acquisition rows); `sourcing` is the rendered plan's chip states;
    `basis` re-prices the buy side (the M10 open item — the sell side
    stays the lowest ask). `buy_hub` splits the sides (issue #189):
    the buy side (quote walks, the basis's bid/floor-ask reads) reads
    the buy hub while the sell side (the target's ask, the history
    bracket) stays at `hub`; None (or equal to `hub`) keeps the
    single-market behavior. None when no hub is given: the panel
    renders its no-market state.

    Either side may instead be the AUTO sentinel (#490's decision of
    record): the buy side walks every enabled hub (`hubs`, the
    registry's enabled rows) and quotes at each line's cheapest
    covering source; the sell side reads the sale recommendation —
    the best ask's hub prices the readout and its region keys the
    bracket. The where-to-buy and where-to-sell halves ride the
    result (`sourced`, `sale`) so the surfaces read from the same
    walk; they stay None on the pinned path. The split/bid bases
    compose per line at each line's chosen hub; the ore basis stays a
    pinned-market read — under an auto buy side the walk stands (the
    selector disables the mode with the why)."""
    if hub is None:
        return None
    buy = buy_hub if buy_hub is not None else hub
    auto_buy = buy.kind == AUTO_KIND
    auto_sell = hub.kind == AUTO_KIND
    enabled = hubs or []

    target_type_id = chain.target_type_id
    demands = _quote_demands(chain, overlays)
    for type_id, quantity in (raw_demand_qty or {}).items():
        demands[type_id] = max(demands.get(type_id, 0), quantity)

    # The buy side: one hub's walk, or the multi-hub cheapest (#490).
    sourced: dict[int, SourcedQuote] | None = None
    if auto_buy:
        sourced = await multi_hub_buy_quotes(db, enabled, demands)
        quotes = chosen_quotes(sourced)
    else:
        if buy.kind == "structure":
            quotes = await hub_buy_quotes(
                db, None, demands, location_id=buy.location_id
            )
        else:
            quotes = await hub_buy_quotes(db, buy.region_id, demands)

    # The sell side: the pinned hub's ask, or the recommendation's.
    sale: SaleRecommendation | None = None
    sell_range: tuple[float, float] | None = None
    if auto_sell:
        sale = await sale_recommendation(
            db, enabled, target_type_id, chain.units
        )
        recommended = sale.recommended
        asks = (
            {target_type_id: recommended.ask} if recommended is not None else {}
        )
        if (
            recommended is not None
            and recommended.hub.kind == "region"
            and recommended.hub.region_id is not None
        ):
            sell_range = await history_percentile_range(
                db, recommended.hub.region_id, target_type_id
            )
    elif hub.kind == "structure":
        asks = await hub_ask_prices(
            db, None, [target_type_id], location_id=hub.location_id
        )
        # History is region-keyed — a player market's book has no
        # bracket.
    else:
        asks = await hub_ask_prices(db, hub.region_id, [target_type_id])
        sell_range = await history_percentile_range(
            db, hub.region_id, target_type_id
        )
    if basis is not None and basis.mode != "ask":
        # The split and the filed-buy-order bases need the BUY hub's
        # bid and floor-ask sides over every priced type, not just the
        # target; the custom percentage is a pure rescale of the walk.
        if basis.mode in ("split", "bid"):
            if auto_buy:
                # #490: the sides read at each line's CHOSEN hub — the
                # per-line composition, never one pinned book.
                floor_asks, bids = chosen_sides(sourced)
            elif buy.kind == "structure":
                bids = await hub_bid_prices(
                    db, None, list(demands), location_id=buy.location_id
                )
                floor_asks = await hub_ask_prices(
                    db, None, list(demands), location_id=buy.location_id
                )
            else:
                bids = await hub_bid_prices(db, buy.region_id, list(demands))
                floor_asks = await hub_ask_prices(
                    db, buy.region_id, list(demands)
                )
            quotes = apply_cost_basis(quotes, basis, asks=floor_asks, bids=bids)
        elif basis.mode == BASIS_ORE:
            # #188's fifth basis: the catalog-driven ore side over the
            # plain walk — mineral terminators at the cheaper of the
            # two, everything else untouched. Pinned-market only: an
            # auto buy side keeps the walk (the route disables the
            # mode with the why).
            if not auto_buy:
                ore_costs = await ore_path_unit_costs(
                    db, buy, prepared=ore_candidates
                )
                quotes = apply_cost_basis(quotes, basis, ore_minerals=ore_costs)
        else:
            quotes = apply_cost_basis(quotes, basis)
    economics = chain_economics(
        chain,
        quotes=quotes,
        on_hand=on_hand,
        overlays=overlays,
        target_ask=asks.get(target_type_id),
        sell_range=sell_range,
        sourcing=sourcing,
    )
    if sourced is None and sale is None:
        return economics
    return replace(economics, sourced=sourced, sale=sale)


async def chain_plan_economics(
    db: AsyncSession,
    plan: ChainPlan,
    hub: HubRow | None,
    basis: CostBasis | None = None,
    buy_hub: HubRow | None = None,
    sourcing: dict[tuple[int, int], str] | None = None,
    hubs: list[HubRow] | None = None,
) -> ChainEconomics | None:
    """A calculated plan's economics at one market hub — FROM ZERO (the
    owner's 2026-12-02 direction): the draft stage answers "at what
    rates can we build this within a profit," so every raw
    terminator's full walked need prices at the cost basis and pool
    stock never credits the math (the acquisition table still SHOWS
    the stock; the rendered plan's running estimate is the surface
    that counts materialized stock, until M16's ledger can reconcile
    materials against the books). `buy_hub` is the split buy side
    (issue #189); None keeps the single-market behavior. `hubs` is the
    enabled-registry set the AUTO sentinel (#490) walks — pass it
    whenever either side may resolve to auto. `sourcing`
    is the calculated page's pre-render purchase markings (#211):
    keyed (type, phase) like the detail's chip states, OVERRIDING the
    price verdicts in the walk — a marked node spends its buy cost
    and cuts its subtree regardless of what the prices say (the
    chips are authoritative; the verdict rows still show the
    comparison). Purchase lines never join `raw_demand_qty`: their
    cost flows through the verdict walk's buy side, exactly the
    detail's split. None when no hub is chosen (nothing enabled): the
    panel renders its no-market state."""
    if hub is None:
        return None
    return await economics_at_hub(
        db,
        plan.chain,
        overlays=plan.invention_overlays,
        on_hand={},  # from zero — stock shows elsewhere, never credits
        hub=hub,
        raw_demand_qty={
            row.type_id: row.qty
            for row in plan.chain.raw_totals
            if not row.purchase
        },
        sourcing=sourcing,
        basis=basis,
        buy_hub=buy_hub,
        hubs=hubs,
    )
