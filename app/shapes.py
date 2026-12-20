"""#378's shape-selection calculator: the posture-governed job shape a
node's deal takes, and the bill that follows it.

The owner's direction of record (2026-12-16, two rounds on the issue):
the three-position slider (Profit / Balanced / Throughput) picks a
profit-loss threshold and the calculator enforces it per node. Per
slot-bound manufacturing node (an original held — reactions are
BPO-bound and copy-pool nodes are physics-bound, neither has shape
freedom), enumerate the candidate job shapes from the fewest jobs the
blueprint's max production limit allows to the pool-fill parallelism
the throughput deal takes, and compute each candidate's —

- **Δinput costs**: the per-job rounding deltas (Σ per-job ceil − the
  fewest-jobs bill, priced at the plan's buy-side market — the same
  quote basis the profit readout walked);
- **Δcopy costs**: the BPCs the shape needs beyond the owned pool, at
  copy install cost (the blueprint's adjusted price as the EIV basis ×
  the copy runs at the pinned copy facility's index/tax — the same
  composition the 2026-12-10 Algos hand-check pins, a modeled figure
  pending a live copy-job panel check); the BPO's copy-time tie-up
  reads in Δwall, not in ISK;
- **Δwall time**: the node-local span — the build span at realized
  concurrency plus the copy lead the new BPCs queue at BPO
  parallelism. A readout, deliberately conservative: the schedule's
  own wall time (which nets the copy lead against upstream phases and
  lets the copy-vs-direct engine cut the queue) renders beside it and
  stays authoritative.

The **profit-loss metric**: the shape's extra upfront costs (Δinputs +
Δcopies, measured against the fewest-jobs baseline) ÷ the plan's
profit. A shape is **free** when it needs no extra inputs (every
material's per-job sum at or below the baseline's) and no new copies
beyond the baseline's — free shapes are taken under any posture.

- **Profit** (the efficiency mode): threshold 0% — free parallelism
  only.
- **Balanced**: threshold ≤ 5% profit loss (settings-tunable,
  `balanced_profit_loss`; the rationale: comfortably above typical
  sync-to-sync market drift so it doesn't chase noise, still a small
  slice of margin).
- **Throughput**: unconstrained — the pool-fill parallelism always,
  the current sizing rule unchanged.

Unmeasurable costs (an unpriced material, a missing copy context on a
shape that needs new BPCs) and an unmeasurable denominator (no
profit, or a plan that doesn't profit) degrade to the Profit posture's
rule — the calculator never spends profit it cannot see. The
fewest-jobs baseline always stands: it is the shape the mpl physics
allows, never something the threshold accepts or rejects.

The distribution half of the deal is untouched: the calculator picks
the SIZE multiset, the engine deals it (round-robin under throughput
and balanced, efficiency-weighted under Profit — the 9e vocabulary).
Whatever shape wins, the acquire-at-export convergence re-resolves the
chain billing THAT shape (planner.job_splits), so the acquisition
rows, wave install sheets, stock meters, and multibuy all bill it.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from .assignment import ChainAllocation, job_sizes, sized_jobs
from .config import get_settings
from .facilities import family_factors, lab_te_percent
from .industry import adjusted_prices, cost_index, product_families, recipe_headers
from .planner import (
    SDE_ACTIVITY_KEYS,
    ChainResult,
    adjusted_material_quantity,
    copy_time_seconds,
    facility_material_multiplier,
    install_cost,
    job_count,
)

# The deal re-dealt over the re-resolved chain until the shapes stop
# moving (#378's bounded circularity: the split depends on the runs,
# the runs on the upstream rounding, the rounding on the split —
# ± a few units → ± 1 run). The drift is ± 1 unit, so two passes
# converge in practice; the cap bounds the pathological ladder and the
# final pass keeps the last shapes as pinned (the bill and the deal
# still agree — the cap only freezes a shape the next re-deal might
# have moved a run).
CONVERGE_MAX_PASSES = 4


def mode_threshold(mode: str) -> float | None:
    """One distribution mode's profit-loss threshold (the posture the
    slider chip picks): None is unconstrained (Throughput — maximum
    parallelism always), 0.0 is free parallelism only (Profit), and
    Balanced reads the settings-tunable constant."""
    if mode == "throughput":
        return None
    if mode == "balanced":
        return get_settings().balanced_profit_loss
    return 0.0


@dataclass(frozen=True)
class ShapeMaterial:
    """One billed input's identity: the type (pricing key) and the SDE
    per-run base quantity."""

    type_id: int
    base_qty: int


@dataclass(frozen=True)
class CopyFacts:
    """The copy side of a shape's cost: what a new BPC costs to install
    and how long the BPO queue ties up. `per_run_seconds` is the
    UN-SKILLED copy time at the plan's pinned copy facility (the
    conservative read — the schedule applies each character's own
    copying multiplier at placement); `adjusted_price` is the
    blueprint's EIV basis; the rest is the facility context the
    install composition reads."""

    blueprint_type_id: int
    per_run_seconds: int  # 0: no copy duration known
    adjusted_price: float | None
    system_index: float | None
    structure_type: str
    tax_rate: float | None
    fw_space: bool


@dataclass(frozen=True)
class ShapeInput:
    """One slot-bound node's stable shape-selection facts: the bill
    inputs (per-material bases, the node's ME and the facility's
    hull/rig factors), the originals held (the free-copy bound), the
    copy context, and the build-side per-run time for the wall
    readout. The per-pass facts (runs, the eligible pool, the best
    multiplier) ride the deal's own node, not this record — the
    convergence loop re-deals over re-resolved chains and the facts
    stay pinned."""

    type_id: int
    phase: int
    max_production_limit: int | None
    materials: tuple[ShapeMaterial, ...]
    me_percent: int
    hull_material: float
    rig_me_percent: float
    originals: int
    per_run_seconds: float
    copy: CopyFacts | None
    unit_prices: Mapping[int, float]


@dataclass(frozen=True)
class ShapeChoice:
    """The calculator's pick for one node: the chosen sizes and the
    record of the trade the posture accepted. `delta_input_qty` keys
    only materials whose quantity moved (the per-material rounding
    deltas); `profit_loss` is the extra upfront cost as a fraction of
    the plan's profit (None: unmeasurable — free-only under a
    threshold posture); `free` marks the no-extra-cost shapes any
    posture takes."""

    type_id: int
    phase: int
    jobs: int
    sizes: tuple[int, ...]
    baseline_sizes: tuple[int, ...]
    delta_input_qty: dict[int, int]
    delta_input_cost: float | None
    new_copies: int
    delta_copy_cost: float | None
    profit_loss: float | None
    free: bool
    wall_hours: float
    baseline_wall_hours: float
    threshold: float | None


def _bill(
    facts: ShapeInput, sizes: Sequence[int], runs: int
) -> dict[int, int]:
    """The per-material bill at one job shape — the game's per-job rule
    over exactly the dealt sizes."""
    return {
        material.type_id: adjusted_material_quantity(
            material.base_qty,
            runs,
            me_percent=facts.me_percent,
            hull_material=facts.hull_material,
            rig_me_percent=facts.rig_me_percent,
            job_sizes=sizes,
        )
        for material in facts.materials
    }


def _new_copies(facts: ShapeInput, jobs: int) -> int:
    """BPCs the shape needs beyond the owned originals: one blueprint
    per concurrent job, originals first."""
    return max(0, jobs - facts.originals)


def _wall_hours(
    facts: ShapeInput,
    sizes: Sequence[int],
    jobs: int,
    pool: int,
    best_multiplier: float,
) -> float:
    """The shape's node-local span: the build spread over the realized
    concurrency (the pool, the job count), plus the copy lead the
    shape's new BPCs queue at BPO parallelism (the BPO tie-up — the
    copies gate the node's start; the schedule nets this against
    upstream phases, this read does not)."""
    if jobs <= 0 or pool <= 0:
        return 0.0
    runs = sum(sizes)
    if runs <= 0:
        return 0.0
    rounds = math.ceil(jobs / min(pool, jobs))
    build = rounds * (runs / jobs) * facts.per_run_seconds * best_multiplier
    build /= 3600.0
    new_copies = _new_copies(facts, jobs)
    lead = 0.0
    if new_copies > 0 and facts.copy is not None:
        # The smallest jobs copy (the least copy runs); the queue
        # serializes at the BPO count.
        copy_runs = sum(sorted(sizes)[:new_copies])
        bpos = max(1, facts.originals)
        lead = (
            copy_runs * facts.copy.per_run_seconds / bpos / 3600.0
        )
    return lead + build


def _copy_install_cost(facts: ShapeInput, copy_runs: int) -> float | None:
    """The new BPCs' install cost at the pinned copy facility: the
    blueprint's adjusted price as the EIV basis (the modeled figure —
    the same gross+taxes composition the manufacturing pin carries),
    None when the context cannot price it."""
    copy = facts.copy
    if copy is None or copy_runs <= 0 or copy.adjusted_price is None:
        return None
    return install_cost(
        {copy.blueprint_type_id: copy_runs},
        {copy.blueprint_type_id: copy.adjusted_price},
        system_index=copy.system_index,
        structure_type=copy.structure_type,
        tax_rate=copy.tax_rate,
        fw_space=copy.fw_space,
    ).total


def _candidate(
    facts: ShapeInput,
    *,
    runs: int,
    jobs: int,
    pool: int,
    best_multiplier: float,
    baseline_bill: Mapping[int, int],
    baseline_sizes: Sequence[int],
    baseline_jobs: int,
    threshold: float | None,
    profit: float | None,
) -> ShapeChoice:
    """One candidate shape's full record, measured against the
    fewest-jobs baseline and priced at the plan's profit."""
    sizes = tuple(job_sizes(runs, jobs))
    bill = _bill(facts, sizes, runs)
    delta_qty = {
        type_id: bill[type_id] - baseline_bill[type_id]
        for type_id in bill
        if bill[type_id] != baseline_bill[type_id]
    }
    delta_input_cost = 0.0
    priced = True
    for type_id, qty in delta_qty.items():
        price = facts.unit_prices.get(type_id)
        if price is None:
            priced = False
            continue
        delta_input_cost += qty * price
    if not priced:
        delta_input_cost = None

    new_copies = _new_copies(facts, jobs)
    baseline_copies = _new_copies(facts, baseline_jobs)
    marginal_copies = max(0, new_copies - baseline_copies)
    marginal_copy_runs = 0
    if marginal_copies > 0 and runs > 0:
        # The smallest jobs copy; the marginal runs read at the shape's
        # average size when the baseline already queues copies.
        marginal_copy_runs = int(marginal_copies * runs / jobs)
    if marginal_copies == 0:
        # No new BPCs: nothing to price — a measurable zero, never the
        # unmeasurable None (a shape that copies nothing never needs
        # the copy context).
        delta_copy_cost = 0.0
    else:
        delta_copy_cost = _copy_install_cost(facts, marginal_copy_runs)

    profit_loss: float | None = None
    if not (
        all(qty <= 0 for qty in delta_qty.values())
        and marginal_copies == 0
    ):
        if delta_input_cost is not None and delta_copy_cost is not None:
            extra = delta_input_cost + delta_copy_cost
            if profit is not None and profit > 0:
                profit_loss = extra / profit
    return ShapeChoice(
        type_id=facts.type_id,
        phase=facts.phase,
        jobs=jobs,
        sizes=sizes,
        baseline_sizes=tuple(baseline_sizes),
        delta_input_qty=delta_qty,
        delta_input_cost=delta_input_cost,
        new_copies=new_copies,
        delta_copy_cost=delta_copy_cost,
        profit_loss=profit_loss,
        free=(
            all(qty <= 0 for qty in delta_qty.values())
            and marginal_copies == 0
        ),
        wall_hours=_wall_hours(facts, sizes, jobs, pool, best_multiplier),
        baseline_wall_hours=_wall_hours(
            facts, baseline_sizes, baseline_jobs, pool, best_multiplier
        ),
        threshold=threshold,
    )


def select_shape(
    facts: ShapeInput,
    *,
    runs: int,
    pool: int,
    threshold: float | None,
    profit: float | None,
    best_multiplier: float = 1.0,
) -> ShapeChoice:
    """The calculator's pick for one node: the most parallel candidate
    shape the posture's threshold accepts. `threshold` None is
    unconstrained (Throughput — the pool-fill sizing, byte-identical to
    the pre-#378 deal); 0.0 accepts free shapes only; a fraction
    accepts shapes whose extra upfront cost stays within it of
    `profit`. Unmeasurable costs or denominators degrade to
    free-only, never to a guess."""
    baseline_jobs = job_count(runs, facts.max_production_limit)
    baseline_sizes = tuple(job_sizes(runs, baseline_jobs)) if runs > 0 else ()
    if runs <= 0 or pool <= 0 or baseline_jobs <= 0:
        # No runs to shape or nobody eligible: nothing to choose — the
        # engine's unassigned path owns the node.
        return ShapeChoice(
            type_id=facts.type_id,
            phase=facts.phase,
            jobs=0,
            sizes=(),
            baseline_sizes=baseline_sizes,
            delta_input_qty={},
            delta_input_cost=0.0,
            new_copies=0,
            delta_copy_cost=0.0,
            profit_loss=None,
            free=True,
            wall_hours=0.0,
            baseline_wall_hours=0.0,
            threshold=threshold,
        )

    baseline_bill = _bill(facts, baseline_sizes, runs)
    # The baseline always stands (the mpl physics floor); candidates
    # above it ascend by parallelism — the last accepted wins.
    best = ShapeChoice(
        type_id=facts.type_id,
        phase=facts.phase,
        jobs=baseline_jobs,
        sizes=baseline_sizes,
        baseline_sizes=baseline_sizes,
        delta_input_qty={},
        delta_input_cost=0.0,
        new_copies=_new_copies(facts, baseline_jobs),
        delta_copy_cost=0.0,
        profit_loss=0.0,
        free=True,
        wall_hours=_wall_hours(
            facts, baseline_sizes, baseline_jobs, pool, best_multiplier
        ),
        baseline_wall_hours=_wall_hours(
            facts, baseline_sizes, baseline_jobs, pool, best_multiplier
        ),
        threshold=threshold,
    )
    top_jobs = sized_jobs(runs, facts.max_production_limit, pool)
    for jobs in range(baseline_jobs + 1, top_jobs + 1):
        choice = _candidate(
            facts,
            runs=runs,
            jobs=jobs,
            pool=pool,
            best_multiplier=best_multiplier,
            baseline_bill=baseline_bill,
            baseline_sizes=baseline_sizes,
            baseline_jobs=baseline_jobs,
            threshold=threshold,
            profit=profit,
        )
        # The acceptance rule: Throughput takes everything; a free
        # shape (integer test — no extra inputs AND no new copies) is
        # taken under any posture; a threshold posture otherwise prices
        # the shape's extra upfront cost against the profit. Profit's
        # 0% threshold is categorical by that free test — a shape that
        # needs new BPCs is never free even when its measured install
        # cost reads zero (the owner's round-1 BPC caveat: the copy is
        # not priced in ISK alone — the BPO's tie-up is real).
        accepted = (
            threshold is None
            or choice.free
            or (
                threshold is not None
                and threshold > 0
                and choice.profit_loss is not None
                and choice.profit_loss <= threshold
            )
        )
        if accepted:
            best = choice
    return best


def allocation_shapes(
    allocation: ChainAllocation,
) -> dict[tuple[int, int], tuple[int, ...]]:
    """The deal's per-node run-size multisets, keyed the surfaces' node
    unit — the converge-at-export loop's job-split source. Unassigned
    and purchase-marked nodes key nothing (their bill keeps the even
    split; they never install)."""
    shapes: dict[tuple[int, int], tuple[int, ...]] = {}
    for split in allocation.splits:
        sizes = tuple(
            sorted(
                (
                    size
                    for assignment in split.assignments
                    for size in assignment.run_sizes
                ),
                reverse=True,
            )
        )
        if sizes:
            shapes[(split.type_id, split.phase)] = sizes
    return shapes


def billed_shapes_match(
    chain: ChainResult,
    dealt: Mapping[tuple[int, int], Sequence[int]],
) -> bool:
    """Whether the chain's per-node billed job shapes already equal the
    deal's — the converge-at-export loop's stop test (#378). A node
    carrying an override bills that shape; otherwise its billed shape
    is the even max-production-limit split. Nodes with nothing dealt
    (unassigned, purchased) match by staying on the even split — a
    stale override from an earlier pass is the one mismatch that
    forces another resolve. Equal bills mean the re-resolve would
    reproduce the chain byte for byte (same shapes → same per-job
    roundings → same cascade), so the loop can stop without another
    pass."""
    for node in chain.buildable_nodes:
        key = (node.type_id, node.phase)
        dealt_sizes = dealt.get(key)
        if node.job_sizes is not None:
            current: tuple[int, ...] | None = node.job_sizes
        elif dealt_sizes is None:
            continue  # nothing dealt, no override: the even split stands
        elif node.runs:
            current = tuple(job_sizes(node.runs, node.jobs))
        else:
            current = None
        if dealt_sizes is None or tuple(dealt_sizes) != current:
            return False
    return True


async def build_shape_inputs(
    db: AsyncSession,
    *,
    chain: ChainResult,
    facilities: Mapping[str, object],
    unit_prices: Mapping[int, float],
    corporation_id: int | None,
    participant_ids: Sequence[int],
) -> dict[tuple[int, int], ShapeInput]:
    """The shape facts for every slot-bound manufacturing node of a
    resolved chain: the originals held (the free-copy bound, read over
    the plan's corporation and participants — the suggest_allocation
    owner scope), the copy context at the plan's pinned copy facility,
    and the bill inputs off the chain's own enrichment. `unit_prices`
    is the economics walk's buy-side quote basis (the same prices the
    profit readout used — the threshold must price deltas exactly as
    the profit priced the bill)."""

    from .scheduler import _original_counts  # the cycle break

    candidates = [
        node
        for node in chain.buildable_nodes
        if node.activity_id == 1
        and node.calc is not None
        and node.calc.has_original
        and node.calc.bpc_capacities is None
        and node.calc.materials
    ]
    if not candidates:
        return {}

    originals = await _original_counts(
        db,
        [node.blueprint_type_id for node in candidates if node.blueprint_type_id],
        corporation_id,
        participant_ids,
    )
    # recipe_headers keys by PRODUCT type id (the CTE matches
    # productTypeID) — passing blueprint ids returns an empty dict, the
    # read pattern that silently dead-ends the calculated side's copy
    # track (the persisted side reads node.type_id; fixed here with
    # the copy-facts read).
    headers = await recipe_headers(
        db, sorted({node.type_id for node in candidates})
    )
    copy_registration = facilities.get("copying")
    copy_structure = (
        copy_registration.structure_type if copy_registration else "station"
    )
    # #450: the copy facility's lab-family rig TE — the licensed-keyed
    # model's rig term (base 0.75 × the rig), read live off the
    # registration like the copy index and tax context beside it.
    copy_te = (
        lab_te_percent(
            copy_registration.rigs,
            copy_registration.security_class,
            "copy",
        )
        if copy_registration is not None
        else 0.0
    )
    copy_index = (
        await cost_index(
            db,
            copy_registration.system_id if copy_registration else None,
            "copying",
        )
        if copy_registration is not None
        else None
    )
    bp_prices = await adjusted_prices(
        db,
        sorted(
            {
                node.blueprint_type_id
                for node in candidates
                if node.blueprint_type_id
            }
        ),
    )
    # #436: the manufacturing candidates' per-family rig read (the
    # same classification the walk used — candidates are
    # activity 1, manufacturing, so one facility and one family map).
    mfg_families = await product_families(
        db, sorted({node.type_id for node in candidates})
    )
    mfg_registration = facilities.get("manufacturing")
    mfg_factors = family_factors(
        mfg_registration.rigs if mfg_registration is not None else [],
        mfg_registration.security_class if mfg_registration is not None else None,
    )

    inputs: dict[tuple[int, int], ShapeInput] = {}
    for node in candidates:
        calc = node.calc
        assert calc is not None
        # The node's own activity facility carries the material
        # factors (the same reads chain_plan used).
        activity_key = SDE_ACTIVITY_KEYS.get(node.activity_id, "manufacturing")
        registration = facilities.get(activity_key)
        structure_type = (
            registration.structure_type if registration else "station"
        )
        hull = facility_material_multiplier(structure_type)
        node_family = mfg_families.get(node.type_id)
        rig_me = mfg_factors.get(node_family, (0.0, 0.0))[0] if node_family else 0.0
        # The product-keyed lookup (see the headers read above).
        header = headers.get(node.type_id)
        copy_facts: CopyFacts | None = None
        if node.blueprint_type_id and header is not None:
            copy_per_run = (
                copy_time_seconds(
                    header.copy_duration_seconds,
                    1,
                    structure_type=copy_structure,
                    lab_rig_te_percent=copy_te,
                )
                if header.copy_duration_seconds
                else 0
            )
            copy_facts = CopyFacts(
                blueprint_type_id=node.blueprint_type_id,
                per_run_seconds=copy_per_run,
                adjusted_price=bp_prices.get(node.blueprint_type_id),
                system_index=copy_index,
                structure_type=copy_structure,
                tax_rate=copy_registration.tax_rate if copy_registration else None,
                fw_space=copy_registration.fw_space if copy_registration else False,
            )
        inputs[(node.type_id, node.phase)] = ShapeInput(
            type_id=node.type_id,
            phase=node.phase,
            max_production_limit=node.max_production_limit,
            materials=tuple(
                ShapeMaterial(type_id=m.type_id, base_qty=m.base_qty)
                for m in calc.materials
            ),
            me_percent=calc.me,
            hull_material=hull,
            rig_me_percent=rig_me,
            originals=originals.get(node.blueprint_type_id or 0, 0),
            per_run_seconds=calc.per_run_seconds,
            copy=copy_facts,
            unit_prices=unit_prices,
        )
    return inputs
