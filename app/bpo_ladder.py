"""The M12 BPO obtainment ladder (slice 4): "this BPO buys N days."

The closed-form recommendation engine graduated from
reference/timeline_model.py's print_bpo (the executable spec
TYPHOON-CHAIN.md's ladder section records). Per copyable manufacturing
blueprint in a resolved chain, at a chosen target count:

- **Minimum useful BPOs** = ⌈copy-queue rate ÷ input-ready rate⌉ — the
  count that fits the commodity's copy queue into the dead zone before
  its inputs exist. Scale-invariant in the count (both rates are per
  target unit, fitted linearly from schedules at N and 2N), so the
  golden values are stable. Two small-count guards (2026-12-03 review
  directions): the copy stream is ⌈runs ÷ BPOs⌉ per BPO (a single run
  never splits — at counts where runs ≤ BPOs, extra BPOs buy nothing),
  min useful caps at the occurrence's run count (more BPOs than runs
  idle), and a SATURATED input line (the deeper phase pinned on its
  job-lock — rate 0, fixed positive, common at small counts) reads
  against the constant instead of dividing by a zero rate.
- **The target-count trigger** — the largest count one BPO serves
  before the queue overflows the dead zone (None when it never does),
  floored at the largest count demanding a single run
  (⌊per-run yield ÷ per-unit demand⌋) — below it parallelism does not
  exist, so one BPO is trivially all that's useful.
- **The slot-saturation ceiling** = ⌈pool slots × copy time ÷ run
  time⌉ — BPOs past it produce BPCs faster than the slots build.
- **Days-saved** — the full-schedule chain-end delta from one more BPO
  at the chosen count (the serial-phase timeline re-run with the
  commodity's copy stream divided across its BPO count). NOT
  scale-invariant (a chain-end difference scales with N); the count is
  the report card's chosen input.

Definitions of record (settled 2026-12-03 with the owner):

- **Cost basis**: the synced market's lowest sell order for the
  blueprint type (the report's existing market path), degrading to the
  SDE mirror's invTypes.basePrice when the books carry nothing, then to
  None. Contract BPO prices do NOT factor in — the acquisition panel
  already shows per-type contract listings; the ladder's cost column is
  the BPO-original path.
- **The invention tree** (settled 2026-12-03): invention-path
  blueprints render as indented children under their source BPO's
  row — the per-attempt datacore bill at the cost basis, the base
  (decryptor-free — the choice is plan-time, M8's rule) probability ×
  runs per success, and the cost per EXPECTED invented-BPC run
  (datacore bill ÷ probability × runs). A source the chain never
  touches (the T2-ammo shape: the T1 BPC is consumed by invention,
  not built from) gets its own source_only row — priced, no
  dead-zone claims, visually distinct from a chain input's rung.
  Relic sources (T3 — the relic item carries activity 8, no source
  blueprint) don't tree; their path is the relic market.
- **Baseline BPO count**: max(1, the pool's owned ORIGINALS) per type —
  the copying floor. Days-saved is the value of the BPO AFTER the
  baseline (for an unowned type, the second BPO — the first is the
  min-useful acquisition itself); rungs to acquire = min useful − owned
  originals. Reactions never rung (formulas cannot be copied — no SDE
  copy activity); blueprints whose recorded acquisition path is
  INVENTION or the LP STORE never rung either — their BPO market,
  where it exists at all, is collector pricing (a player-listed Sabre
  BPO at 50B Ƶ is a real book read and a nonsense recommendation), so
  the ladder only ranks types the BPO market actually acquires.
- **Time basis** (the reference model's, faithfully): manufacturing run
  time × the pool's best manufacturing skill multiplier, reaction run
  time × the pool's best Reactions multiplier (per character from
  synced skills, never a global constant; the Reactions correction
  landed 2026-12-04 — dogma 2660, ×0.80 live, closing 1.368h/run on the
  Tatara); copy times UNADJUSTED — the reference's remaining flagged-open
  dogma question (whether copying also takes the Advanced Industry
  reduction pins in 9d), kept aligned here so the chain docs' golden
  values reproduce.

The model's simplifications, inherited from the reference and kept so
the numbers check against it: one shared manufacturing slot pool
reused sequentially across phases (participants × 10, max-skills —
M9's scheduler owns the real mapping); reaction concurrency = one BPO
per formula per participant; copy streams run parallel per (type,
phase) occurrence from chain start regardless of the BPO count they
share; mixed-activity phases schedule on the manufacturing branch.
"""

import math
from dataclasses import dataclass, replace

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from .capability import Pool, resolve_pool, type_sell_summary
from .industry import (
    active_skill_levels,
    owned_original_counts,
    type_base_prices,
    type_names,
)
from .invention import (
    InventionRecipe,
    choose_source,
    invention_facts,
    invention_recipes,
)
from .planner import (
    ChainCatalog,
    ChainResult,
    build_chain_catalog,
    resolve_chain,
    skill_time_multiplier,
)
from .plans import lp_offer_types

# The reference model's slot assumption: max skills, one pool per
# activity. M9's dogma-verified scheduler supersedes this.
SLOTS_PER_CHARACTER = 10

# The ladder's count default when the target has no exported plan.
DEFAULT_COUNT = 10

PRIORITY_HIGH = "high"
PRIORITY_MEDIUM = "medium"
PRIORITY_LOW = "low"


# --- Results --------------------------------------------------------------------


@dataclass(frozen=True)
class InventionChild:
    """One invention-path blueprint rendered under its source BPO's row
    (the 2026-12-03 tree direction): the invented type, its per-attempt
    datacore bill at the settled cost basis, and the closed-form cost
    per EXPECTED invented-BPC run — the datacore bill ÷ (base
    probability × runs per success), count-independent. The base
    probability renders decryptor-free (the decryptor choice stays
    plan-time, M8's rule); None when any datacore is unpriced."""

    blueprint_type_id: int
    name: str
    probability: float
    runs_per_success: int
    # (type id, name, quantity per attempt, unit price) per datacore.
    datacores: tuple[tuple[int, str, int, float | None], ...]
    cost_per_run: float | None


@dataclass(frozen=True)
class LadderRung:
    """One copyable manufacturing blueprint's recommendation row. The
    rung's acquisition = `to_acquire` BPOs (min useful − owned
    originals); `days_saved` is the chain-end delta of ONE additional
    BPO beyond the baseline at the chosen count — the second BPO's value
    for an unowned type, since the baseline is the copying floor of one.
    `min_useful`/`one_bpo_max_units` None = lead-only (the deepest
    buildable phase — no input dead zone to fit). `source_only` marks
    the invention-source rows the tree adds for BPOs the chain itself
    never touches (the T2-ammo shape: the T1 BPC is consumed by
    invention, not built from) — no dead-zone claims, just the copy
    source and its `inventions` children."""

    blueprint_type_id: int
    name: str
    owned_originals: int
    min_useful: int | None
    to_acquire: int
    one_bpo_max_units: float | None  # None: one BPO serves every count
    slot_ceiling: int
    days_saved: float
    unit_cost: float | None  # lowest sell order, else basePrice, else None
    priority: str = PRIORITY_LOW  # high / medium / low
    source_only: bool = False
    inventions: tuple[InventionChild, ...] = ()


@dataclass(frozen=True)
class BpoLadder:
    """The ladder for one target at one count: the baseline chain end
    (the serial-phase timeline at the pool's owned-original counts) and
    the per-blueprint rungs, priority-ordered."""

    target_type_id: int
    target_name: str
    units: int
    chain_end_days: float
    rungs: list[LadderRung]

    @property
    def total_cost(self) -> float | None:
        """The priced rungs' acquisition total (unit cost × BPOs to
        acquire) — a partial sum whenever a rung lacks a synced price,
        like the chain's install_total; `priced_rungs` beside it keeps
        the partial honest."""
        priced = [
            rung for rung in self.rungs if rung.unit_cost is not None
        ]
        if not priced:
            return None
        return sum(
            rung.unit_cost * rung.to_acquire
            for rung in priced
            if rung.to_acquire > 0
        )

    @property
    def priced_rungs(self) -> int:
        return sum(1 for rung in self.rungs if rung.unit_cost is not None)


# --- The pure engine (hermetic — no DB) ------------------------------------------


@dataclass(frozen=True)
class _Item:
    """One (type, phase) occurrence's schedule facts — the reference
    model's items. `t_copy_hours` None marks an uncopyable blueprint
    (reactions, invented types). `qty`/`products_per_run` carry the
    per-unit demand the small-count rung math reads."""

    type_id: int
    blueprint_type_id: int
    blueprint_name: str
    phase: int
    qty: int
    runs: int
    products_per_run: int
    is_rxn: bool
    t_run_hours: float  # skilled: manufacturing and reaction multipliers
    t_copy_hours: float | None
    max_runs: int | None


@dataclass(frozen=True)
class _Phase:
    num: int
    items: list[_Item]

    @property
    def is_rxn(self) -> bool:
        return bool(self.items) and all(item.is_rxn for item in self.items)


def _phase_items(
    chain: ChainResult,
    catalog: ChainCatalog,
    mfg_multiplier: float,
    rxn_multiplier: float,
) -> list[_Phase]:
    """The chain's buildable nodes as the schedule's phase items
    (terminal-only phases drop out — they contribute no time)."""
    phases: list[_Phase] = []
    for phase in chain.phases:
        items = []
        for node in phase.nodes:
            if not node.buildable or node.cycle:
                continue
            header = catalog.headers[node.type_id]
            is_rxn = header.activity_id == 11
            t_run = (header.duration_seconds or 0) / 3600.0
            t_run *= rxn_multiplier if is_rxn else mfg_multiplier
            items.append(
                _Item(
                    type_id=node.type_id,
                    blueprint_type_id=node.blueprint_type_id,
                    blueprint_name=header.blueprint_name,
                    phase=phase.phase,
                    qty=node.qty,
                    runs=node.runs,
                    products_per_run=header.products_per_run,
                    is_rxn=is_rxn,
                    t_run_hours=t_run,
                    t_copy_hours=(
                        header.copy_duration_seconds / 3600.0
                        if header.copy_duration_seconds
                        else None
                    ),
                    max_runs=node.max_production_limit,
                )
            )
        if items:
            phases.append(_Phase(num=phase.phase, items=items))
    return phases


def _job_spread(item: _Item, pool_slots: int, rxn_concurrency: int) -> int:
    """The job count the item's runs split into: reactions cap at one
    BPO per formula per participant (the blueprint job-lock);
    manufacturing splits across the shared slot pool, each job bounded
    by maxProductionLimit."""
    if item.is_rxn:
        return max(1, min(rxn_concurrency, item.runs))
    limit = item.max_runs if item.max_runs and item.max_runs > 0 else item.runs
    per_job = min(limit, max(1, math.ceil(item.runs / pool_slots)))
    return max(1, math.ceil(item.runs / per_job))


def _schedule(
    phases: list[_Phase],
    bpos: dict[int, int],
    pool_slots: int,
    rxn_concurrency: int,
) -> tuple[float, dict[int, tuple[float, float]]]:
    """The serial-phase timeline in days (the reference model's
    schedule): deepest phase first, each phase starting when its inputs
    exist AND its BPCs are copied (the copy stream divides across the
    type's BPO count). Returns the chain end plus per-phase
    (start, end) — the input-ready lines the fit reads."""
    prev_end = 0.0
    phase_ends: dict[int, tuple[float, float]] = {}
    for phase in phases:  # ascending build order — deepest first
        if phase.is_rxn:
            dur = max(
                math.ceil(item.runs / _job_spread(item, pool_slots,
                                                  rxn_concurrency))
                * item.t_run_hours
                for item in phase.items
            ) / 24
            phase_ends[phase.num] = (prev_end, prev_end + dur)
            prev_end += dur
            continue
        copies = [
            item for item in phase.items if item.t_copy_hours is not None
        ]
        # The copy stream divides across the type's BPOs, but a single
        # run never splits: each BPO copies ⌈runs ÷ BPOs⌉ runs, so at
        # small counts (runs ≤ BPOs) extra BPOs buy nothing (the
        # count-1 direction, 2026-12-03).
        copy_ends = [
            math.ceil(item.runs / bpos.get(item.blueprint_type_id, 1))
            * item.t_copy_hours
            / 24
            for item in copies
        ]
        start = max([prev_end] + copy_ends)
        slot_hours = sum(item.runs * item.t_run_hours for item in phase.items)
        max_dur = max(
            math.ceil(item.runs / _job_spread(item, pool_slots,
                                              rxn_concurrency))
            * item.t_run_hours
            for item in phase.items
        )
        dur = max(max_dur, slot_hours / pool_slots) / 24
        phase_ends[phase.num] = (start, start + dur)
        prev_end = start + dur
    return prev_end, phase_ends


def _prioritize(rungs: list[LadderRung]) -> list[LadderRung]:
    """Rank by days-saved per cost (the mockup's computed priority
    badge) and tier in thirds: top third high, middle medium, rest low.
    Rungs that save nothing — or carry no price to divide by — cannot
    rank on value and stay low whatever their position."""
    ranked = sorted(
        (
            (rung.days_saved / rung.unit_cost, -rung.days_saved, rung)
            for rung in rungs
            if rung.days_saved > 0 and rung.unit_cost
        ),
        key=lambda entry: (-entry[0], entry[1], entry[2].name),
    )
    priorities: dict[int, str] = {}
    for index, (_value, _saving, rung) in enumerate(ranked):
        priorities[id(rung)] = (
            PRIORITY_HIGH
            if index < len(ranked) / 3
            else PRIORITY_MEDIUM
            if index < 2 * len(ranked) / 3
            else PRIORITY_LOW
        )
    return [
        replace(rung, priority=priorities[id(rung)])
        if id(rung) in priorities
        else rung
        for rung in rungs
    ]


def bpo_ladder(
    chain: ChainResult,
    chain_double: ChainResult,
    catalog: ChainCatalog,
    *,
    owned_originals: dict[int, int],
    pool_slots: int,
    rxn_concurrency: int,
    mfg_multiplier: float,
    unit_costs: dict[int, float | None],
    rxn_multiplier: float = 1.0,
    excluded_blueprint_types: set[int] = frozenset(),
    inventions: dict[int, tuple[InventionChild, ...]] | None = None,
    source_rungs: list[LadderRung] | None = None,
) -> BpoLadder:
    """The pure ladder: two resolved chains (the chosen count and its
    double — the fit's pair), the pool's owned originals per blueprint
    type, and the per-type unit costs. One rung per copyable
    manufacturing blueprint in the chain whose recorded acquisition
    path is the BPO market — `excluded_blueprint_types` carries the
    types whose path is invention or the LP store (their BPO market,
    where it exists at all, is collector pricing, never the
    recommendation). `inventions` attaches the invention-path tree's
    children to their source BPO's rung; `source_rungs` carries the
    out-of-chain source rows the tree adds. Priority-ordered."""
    units = chain.units
    inventions = inventions or {}
    source_rungs = source_rungs or []
    phases_n = _phase_items(chain, catalog, mfg_multiplier, rxn_multiplier)
    phases_2n = _phase_items(chain_double, catalog, mfg_multiplier, rxn_multiplier)

    # The copyable manufacturing types, with every (type, phase)
    # occurrence they own — recurring commodities copy per occurrence.
    copyable: dict[int, list[_Item]] = {}
    for phase in phases_n:
        for item in phase.items:
            if (
                item.t_copy_hours is not None
                and item.blueprint_type_id not in excluded_blueprint_types
            ):
                copyable.setdefault(item.blueprint_type_id, []).append(item)

    baseline = {
        blueprint_type_id: max(1, owned_originals.get(blueprint_type_id, 0))
        for blueprint_type_id in copyable
    }
    end_base, ends_n = _schedule(
        phases_n, baseline, pool_slots, rxn_concurrency
    )
    _, ends_2n = _schedule(phases_2n, baseline, pool_slots, rxn_concurrency)

    # The input-ready line per phase, fitted linearly from the two
    # schedules (rates per target unit — scale-invariant). Three shapes:
    # a growing line (rate > 0 — the deeper phase scales with the
    # count); a SATURATED constant line (rate ≈ 0, fixed > 0 — the
    # deeper phase sits on its job-lock or a fixed duration, common at
    # small counts); and (0, 0) — lead-only, copying starts at chain
    # start. The saturated shape is the count-1 crash's root: the rate
    # division degenerates, so its min-useful and trigger read against
    # the constant instead.
    t_in: dict[int, tuple[float, float]] = {}  # phase → (rate, fixed days)
    for phase in phases_n:
        deeper = phase.num - 1
        if deeper in ends_n and deeper in ends_2n:
            rate = (ends_2n[deeper][1] - ends_n[deeper][1]) / units
            t_in[phase.num] = (rate, ends_n[deeper][1] - rate * units)
        else:
            t_in[phase.num] = (0.0, 0.0)

    rungs: list[LadderRung] = []
    for blueprint_type_id, occurrences in sorted(copyable.items()):
        # Per-occurrence dead-zone constraints merge to the binding ones:
        # the worst minimum-useful count, the earliest one-BPO trigger.
        # Two small-count guards (the 2026-12-03 review directions):
        # min useful caps at the occurrence's run count (more BPOs than
        # runs idle — a single copy run never splits), and the trigger
        # floors at the largest count demanding one run (⌊per-run yield
        # ÷ per-unit demand⌋), where parallelism does not exist yet.
        min_useful: int | None = None
        trigger: float | None = None
        lead_only = True
        for item in occurrences:
            rate, fixed = t_in.get(item.phase, (0.0, 0.0))
            if rate <= 1e-9 and fixed <= 1e-9:
                continue  # lead-only occurrence — no dead-zone constraint
            lead_only = False
            queue_days = item.runs * (item.t_copy_hours or 0) / 24
            queue_rate = queue_days / units
            if rate > 1e-9:
                useful = max(1, math.ceil(queue_rate / rate))
                if queue_rate > rate:
                    one_bpo = fixed / (queue_rate - rate)
                else:
                    one_bpo = None  # the queue fits at every count
            else:
                # Saturated constant line: fit the whole queue into the
                # constant; one BPO serves until the queue crosses it.
                useful = max(1, math.ceil(queue_days / fixed))
                one_bpo = fixed / queue_rate if queue_rate > 0 else None
            useful = min(useful, max(1, item.runs))
            if one_bpo is not None:
                per_unit_demand = item.qty / units if units else 0.0
                if per_unit_demand > 0:
                    one_bpo = max(
                        one_bpo,
                        math.floor(item.products_per_run / per_unit_demand),
                    )
                if trigger is None or one_bpo < trigger:
                    trigger = one_bpo
            if min_useful is None or useful > min_useful:
                min_useful = useful
        if min_useful is None:
            min_useful = 1  # every occurrence lead-only — the floor
        owned = owned_originals.get(blueprint_type_id, 0)
        sample = occurrences[0]
        plus_one = dict(baseline)
        plus_one[blueprint_type_id] = baseline[blueprint_type_id] + 1
        end_plus, _ = _schedule(
            phases_n, plus_one, pool_slots, rxn_concurrency
        )
        ceiling = (
            math.ceil(pool_slots * sample.t_copy_hours / sample.t_run_hours)
            if sample.t_copy_hours and sample.t_run_hours > 0
            else 0
        )
        rungs.append(
            LadderRung(
                blueprint_type_id=blueprint_type_id,
                name=sample.blueprint_name,
                owned_originals=owned,
                min_useful=None if lead_only else min_useful,
                to_acquire=max(0, min_useful - owned),
                one_bpo_max_units=trigger,
                slot_ceiling=ceiling,
                days_saved=max(0.0, end_base - end_plus),
                unit_cost=unit_costs.get(blueprint_type_id),
                inventions=inventions.get(blueprint_type_id, ()),
            )
        )

    # The tree's out-of-chain source rows (built by the orchestrator —
    # the T2-ammo shape, where the chain never touches the source BPO)
    # join the ranking; their zero days-saved sorts them with the
    # other non-rungs.
    rungs.extend(source_rungs)
    rungs.sort(key=lambda rung: (-rung.days_saved, rung.name))
    return BpoLadder(
        target_type_id=chain.target_type_id,
        target_name=catalog.names.get(
            chain.target_type_id, f"#{chain.target_type_id}"
        ),
        units=units,
        chain_end_days=end_base,
        rungs=_prioritize(rungs),
    )


# --- The orchestrator (bulk reads → the pure engine) ------------------------------


async def default_target_count(
    db: AsyncSession, target_type_id: int
) -> tuple[int, bool]:
    """The ladder's count default (settled at pickup): the target's
    LAST plan quantity — the most recent exported plan for the type,
    any status — else 10. Returns (count, from_plan)."""
    from sqlalchemy import select

    from .models import BuildPlan

    units = (
        await db.execute(
            select(BuildPlan.units)
            .where(BuildPlan.target_type_id == target_type_id)
            .order_by(BuildPlan.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if units is not None and units >= 1:
        return units, True
    return DEFAULT_COUNT, False


async def _pool_time_basis(
    db: AsyncSession, pool: Pool
) -> tuple[int, int, float, float]:
    """(manufacturing slots, reaction concurrency, the pool's best
    manufacturing and reaction skill multipliers) — the reference
    model's pool facts, computed from the synced roster."""
    levels = await active_skill_levels(db, pool.ids) if pool.ids else {}
    best = {
        activity: min(
            (
                skill_time_multiplier(activity, levels.get(cid, {}))
                for cid in pool.ids
            ),
            default=1.0,
        )
        for activity in ("manufacturing", "reactions")
    }
    return (
        len(pool.ids) * SLOTS_PER_CHARACTER,
        len(pool.ids),
        best["manufacturing"],
        best["reactions"],
    )


async def _unit_costs(
    db: AsyncSession, blueprint_type_ids: list[int]
) -> dict[int, float | None]:
    """Per type: the synced market's lowest sell order, degrading to
    the SDE mirror's basePrice, then None — the settled cost basis
    (contracts deliberately out: the acquisition panel owns them)."""
    costs: dict[int, float | None] = {}
    for blueprint_type_id in blueprint_type_ids:
        sell = await type_sell_summary(db, blueprint_type_id)
        costs[blueprint_type_id] = sell.lowest_price
    unpriced = [
        blueprint_type_id
        for blueprint_type_id, cost in costs.items()
        if cost is None
    ]
    if unpriced:
        costs.update(await type_base_prices(db, unpriced))
    return costs


async def _invention_tree(
    db: AsyncSession,
    recipes: dict[int, "InventionRecipe"],
    chain_blueprint_types: set[int],
    *,
    corporation_id: int | None,
    participant_ids: list[int],
) -> tuple[dict[int, tuple[InventionChild, ...]], list[LadderRung]]:
    """The invention-path tree (the 2026-12-03 direction): children per
    invented type keyed by their SOURCE BPO, plus synthetic source rows
    for BPOs the chain never touches (the T2-ammo shape — the T1 BPC
    is consumed by invention, not built from; those rows read
    `source_only`, the copy source distinction the owner asked for).
    Relic sources (T3 — the relic item itself carries activity 8, no
    source blueprint exists) don't tree: their path is the relic
    market. Estimates use BASE values — decryptor-free probability,
    datacores at the settled cost basis."""
    if not recipes:
        return {}, []
    sources = {
        choose_source(recipe).source_type_id
        for recipe in recipes.values()
    }
    # A blueprint source produces something (activity 1); a relic
    # doesn't — the T3 shape.
    producing = set(
        (
            await db.execute(
                text(
                    "SELECT DISTINCT typeID FROM"
                    " sde_industryActivityProducts"
                    " WHERE typeID IN :source_ids AND activityID = 1"
                ).bindparams(bindparam("source_ids", expanding=True)),
                {"source_ids": sorted(sources)},
            )
        ).scalars()
    )
    blueprint_sources = sources & producing
    if not blueprint_sources:
        return {}, []
    facts = await invention_facts(db, sorted(blueprint_sources))
    datacore_ids = sorted(
        {
            material.type_id
            for fact in facts.values()
            for material in fact.materials
        }
    )
    datacore_names = await type_names(db, datacore_ids)
    datacore_costs = await _unit_costs(db, datacore_ids)
    invented_names = await type_names(db, list(recipes))

    children: dict[int, list[InventionChild]] = {}
    for invented_bp, recipe in sorted(recipes.items()):
        source = choose_source(recipe)
        if source.source_type_id not in blueprint_sources:
            continue  # relic grade — no source BPO to tree under
        fact = facts.get(source.source_type_id)
        if fact is None:
            continue  # no activity-8 row — nothing to price
        datacores = tuple(
            (
                material.type_id,
                datacore_names.get(material.type_id,
                                   f"#{material.type_id}"),
                material.quantity_per_run,
                datacore_costs.get(material.type_id),
            )
            for material in fact.materials
        )
        per_attempt = sum(
            quantity * (price or 0)
            for (_id, _name, quantity, price) in datacores
        )
        priced = all(price is not None for (_id, _n, _q, price) in datacores)
        expected = source.probability * source.runs_per_success
        children.setdefault(source.source_type_id, []).append(
            InventionChild(
                blueprint_type_id=invented_bp,
                name=invented_names.get(invented_bp, f"#{invented_bp}"),
                probability=source.probability,
                runs_per_success=source.runs_per_success,
                datacores=datacores,
                cost_per_run=(
                    per_attempt / expected
                    if priced and expected > 0
                    else None
                ),
            )
        )

    # Sources the chain never touches get their own row — a real BPO
    # acquisition (the copy source), without dead-zone claims.
    out_of_chain = sorted(
        source for source in children if source not in chain_blueprint_types
    )
    source_rungs: list[LadderRung] = []
    if out_of_chain:
        names = await type_names(db, out_of_chain)
        owned = await owned_original_counts(
            db,
            out_of_chain,
            corporation_id=corporation_id,
            participant_ids=participant_ids,
        )
        costs = await _unit_costs(db, out_of_chain)
        source_rungs = [
            LadderRung(
                blueprint_type_id=source,
                name=names.get(source, f"#{source}"),
                owned_originals=owned.get(source, 0),
                min_useful=None,
                to_acquire=0,
                one_bpo_max_units=None,
                slot_ceiling=0,
                days_saved=0.0,
                unit_cost=costs.get(source),
                source_only=True,
                inventions=tuple(children.get(source, ())),
            )
            for source in out_of_chain
        ]
    tree = {
        source: tuple(kids) for source, kids in children.items()
    }
    return tree, source_rungs


async def bpo_ladder_for_target(
    db: AsyncSession,
    target_type_id: int,
    *,
    count: int,
    participants: list[int] | None = None,
    catalog: ChainCatalog | None = None,
    pricing: bool = True,
) -> BpoLadder | None:
    """Resolve one target's chain at the chosen count and compute its
    ladder against the pool — the gap report's card. `catalog` lets the
    route share the catalog its live re-match already built. `pricing`
    (the plans list's flag, #203) skips the per-type market reads and
    the invention tree: the rungs keep their days-saved order (prices
    only feed the priority badge and the cost column), so the
    summary's max rung is the same rung the priced report ranks.
    None when the type is not a catalog product."""
    if catalog is None:
        catalog = await build_chain_catalog(db, [target_type_id])
    if catalog is None or target_type_id not in catalog.headers:
        return None
    count = max(1, count)
    chain = resolve_chain(target_type_id, count, catalog)
    chain_double = resolve_chain(target_type_id, count * 2, catalog)
    pool = await resolve_pool(db, participants)
    pool_slots, rxn_concurrency, mfg_multiplier, rxn_multiplier = (
        await _pool_time_basis(db, pool)
    )
    blueprint_type_ids = sorted(
        {
            node.blueprint_type_id
            for node in chain.buildable_nodes
            if node.blueprint_type_id
        }
    )
    owned = await owned_original_counts(
        db,
        blueprint_type_ids,
        corporation_id=pool.corporation_id,
        participant_ids=pool.ids,
    )
    # The types whose recorded acquisition path is NOT the BPO market:
    # invention recipes (T2/T3 — the BPO book, where it exists, is
    # collector pricing) and LP-store offers (faction BPCs). The
    # acquisition panel owns their paths; the ladder never prices them
    # as BPO purchases — but invention-path types tree under their
    # source BPO instead of vanishing.
    recipes = await invention_recipes(db, blueprint_type_ids)
    excluded = set(recipes) | await lp_offer_types(db, blueprint_type_ids)
    inventions: dict[int, tuple[InventionChild, ...]] = {}
    source_rungs: list[LadderRung] = []
    if pricing:
        inventions, source_rungs = await _invention_tree(
            db,
            recipes,
            set(blueprint_type_ids),
            corporation_id=pool.corporation_id,
            participant_ids=pool.ids,
        )
    unit_costs = (
        await _unit_costs(db, blueprint_type_ids) if pricing else {}
    )
    return bpo_ladder(
        chain,
        chain_double,
        catalog,
        owned_originals=owned,
        pool_slots=pool_slots,
        rxn_concurrency=rxn_concurrency,
        mfg_multiplier=mfg_multiplier,
        unit_costs=unit_costs,
        rxn_multiplier=rxn_multiplier,
        excluded_blueprint_types=excluded,
        inventions=inventions,
        source_rungs=source_rungs,
    )


async def ladder_summary(
    db: AsyncSession,
    target_type_id: int,
    *,
    count: int,
    participants: list[int] | None = None,
) -> tuple[float, int] | None:
    """The plans list's ladder flag (#203): (days saved, blueprint
    type) of the chain's MAX-days-saved rung at the plan's own count —
    pricing-free (days-saved needs no market; the settled groundwork's
    compute discipline, the margin pass's shape), so the per-plan
    refresh can maintain it at the tick's cadence without the
    per-type book reads. None when the target is not a catalog
    product or no rung saves anything — the flag's degrade
    convention."""
    ladder = await bpo_ladder_for_target(
        db,
        target_type_id,
        count=count,
        participants=participants,
        pricing=False,
    )
    if ladder is None or not ladder.rungs:
        return None
    top = ladder.rungs[0]  # days-saved-descending; prices never reorder
    if top.days_saved <= 0:
        return None
    return top.days_saved, top.blueprint_type_id
