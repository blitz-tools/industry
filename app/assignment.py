"""M9's assignment layer: who can install what, from where (slice 2's
eligibility), and the 9b allocation engine — the suggested split of a
chain's jobs across participating capsuleers.

The vocabulary of record (MILESTONES.md M9): eligibility is skills
first (required levels from the SDE activity-skills mirror or a plan
node's snapshotted gates), then slots, then the roster's
available-for-assignment flag (the opt-out — today every rostered
character is offered). Corporation membership and remote-install
reach never gate eligibility: an out-of-corp participant carries the
distribution step, and a character outside remote range of the
facility is FLAGGED with where they would need to be — never
silently assigned, never silently dropped.

The allocation engine (9b slice 1, pure — no DB past the
`suggest_allocation` orchestrator): job sizing per the v2 reference
model, then one of two distribution modes. **Sizing** — slot-bound
activities fill the eligible pool in one wave (run cap
k = min(maxProductionLimit, ⌈runs/pool⌉), jobs = ⌈runs/k⌉); the
reaction pool is BPO-bound (formulas don't copy): jobs =
min(blueprints held, runs), blueprint counts read from the synced
table, never assumed per-character. Manufacturing is slot-bound while
an ORIGINAL is held (the copy layer, 9d, provisions BPCs against the
suggestion — parallelism is extendable); a copy-POOL-backed node is
copy-bound instead (issue #219): jobs cap at the distinct copies,
sizes clamp per copy, and the split locks at the copy count — the
slot pool never parallelizes past physics. **Modes** — `throughput`
(the baseline:
even-split round-robin, one dealing order through the chain so
remainders spread) and `efficiency` (weight = 1 ÷ skill time
multiplier per node, jobs apportioned by largest remainder, sized
jobs chunk-taken in weight order). Suggestions are user-editable
before export (slice 2's surface); reaction weights read the corrected
Reactions multiplier since the 2026-12-04 pin (uniform on the live
roster — every pool member holds Reactions 5).
"""

import math
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .industry import (
    ACTIVITY_SLOT_POOLS,
    SLOT_POOLS,
    SlotBudget,
    active_skill_levels,
    activity_skills,
    character_slots,
    jump_distances,
    remote_range_jumps,
    slot_ceilings,
    system_names,
)
from .models import Blueprint, Character
from .planner import fresh_node_state, skill_time_multiplier


@dataclass(frozen=True)
class SkillGap:
    """One unmet skill requirement: the level required against the
    level actually held (0 when not trained at all) — the
    underleveled-holder state, distinct from no-holder."""

    skill_id: int
    required: int
    held: int


@dataclass(frozen=True)
class RemoteReach:
    """One character's remote-install position against one facility
    system: where they are, how many gates away that is, and the range
    their family's remote skill grants (0 = same-system only)."""

    facility_system_id: int
    facility_system_name: str | None
    system_id: int | None  # synced current system; None = never synced
    system_name: str | None
    jumps: int | None  # None: location unknown or no gate path
    range_jumps: int

    @property
    def verdict(self) -> str:
        """same-system | in-range | out-of-range | location-unknown |
        unreachable — the flag vocabulary (static scaffolding; the
        surface renders these, never composes sentences)."""
        if self.system_id is None:
            return "location-unknown"
        if self.jumps is None:
            return "unreachable"
        if self.jumps == 0:
            return "same-system"
        return "in-range" if self.jumps <= self.range_jumps else "out-of-range"

    @property
    def installable(self) -> bool:
        """Whether a job installs without travel: same system always
        works, anything within range works, everything else is the
        flag (travel to within range, or install from where they are
        is impossible)."""
        return self.verdict in ("same-system", "in-range")


@dataclass(frozen=True)
class AssignmentEligibility:
    """One character's position against an install context: the skill
    gates in question, their per-pool slot budgets, the roster flag,
    corp membership against the plan's corporation, and the remote
    reach per facility system in scope (keyed by slot-pool family)."""

    character_id: int
    skill_gaps: tuple[SkillGap, ...]
    slots: dict[str, SlotBudget]
    assignment_available: bool
    in_corp: bool | None  # None: no plan corporation to compare against
    remote: dict[str, RemoteReach]

    @property
    def skills_hold(self) -> bool:
        return not self.skill_gaps

    def qualifies(self, pool: str | None = None) -> bool:
        """The per-node eligibility the 9b suggestions filter on:
        skills held and the roster flag on, plus a free slot in the
        named pool when the node's activity is known. Corp membership
        and remote reach stay flags, never gates."""
        if self.skill_gaps or not self.assignment_available:
            return False
        if pool is not None:
            return self.slots[pool].available > 0
        return True


def skill_gaps(
    levels: Mapping[int, int], requirements: list[dict]
) -> tuple[SkillGap, ...]:
    """The unmet requirements from a skills_json-shaped gate list
    ({skill_id, level} rows — plan nodes' snapshots and the mirror's
    recipe reads both produce it) against one character's active
    levels. An empty tuple: every gate holds."""
    gaps = [
        SkillGap(
            skill_id=requirement["skill_id"],
            required=requirement["level"],
            held=levels.get(requirement["skill_id"], 0),
        )
        for requirement in requirements
        if levels.get(requirement["skill_id"], 0) < requirement["level"]
    ]
    return tuple(sorted(gaps, key=lambda gap: gap.skill_id))


async def assignment_eligibility(
    db: AsyncSession,
    character_ids: list[int],
    requirements: list[dict],
    *,
    plan_corporation_id: int | None = None,
    facility_systems: Mapping[str, int] | None = None,
) -> dict[int, AssignmentEligibility]:
    """The M9 eligibility read for a roster slice against one install
    context: the skill gates (requirements), the plan's corporation
    (out-of-corp participants carry the distribution step), and the
    facility systems in scope keyed by slot-pool family (each gains a
    RemoteReach verdict from the character's synced location and
    family remote skill). Characters with no synced sheet read base
    slots and every gate unheld — surfaced, never assumed eligible."""
    if not character_ids:
        return {}
    levels = await active_skill_levels(db, character_ids)
    slots = await character_slots(db, character_ids)
    characters = (
        (
            await db.execute(
                select(Character).where(Character.character_id.in_(character_ids))
            )
        )
        .scalars()
        .all()
    )
    by_id = {character.character_id: character for character in characters}

    facilities = dict(facility_systems or {})
    # One BFS per distinct facility system covers every character's
    # location; names resolve in one read for facilities and locations.
    distances: dict[int, dict[int, int | None]] = {}
    location_ids = [
        character.current_system_id
        for character in characters
        if character.current_system_id is not None
    ]
    for system_id in set(facilities.values()):
        distances[system_id] = await jump_distances(db, system_id, location_ids)
    names = await system_names(
        db,
        list(set(facilities.values()))
        + [character.current_system_id for character in characters],
    )

    views: dict[int, AssignmentEligibility] = {}
    for character_id in character_ids:
        character = by_id.get(character_id)
        sheet = levels.get(character_id, {})
        remote: dict[str, RemoteReach] = {}
        for pool_key, facility_system_id in facilities.items():
            if pool_key not in SLOT_POOLS:
                continue
            location = character.current_system_id if character else None
            jumps = (
                distances[facility_system_id].get(location)
                if location is not None
                else None
            )
            remote[pool_key] = RemoteReach(
                facility_system_id=facility_system_id,
                facility_system_name=names.get(facility_system_id),
                system_id=location,
                system_name=names.get(location) if location else None,
                jumps=jumps,
                range_jumps=remote_range_jumps(pool_key, sheet),
            )
        views[character_id] = AssignmentEligibility(
            character_id=character_id,
            skill_gaps=skill_gaps(sheet, requirements),
            slots=slots[character_id],
            assignment_available=(
                character.available_for_assignment if character else False
            ),
            in_corp=(
                None
                if plan_corporation_id is None or character is None
                else character.corporation_id == plan_corporation_id
            ),
            remote=remote,
        )
    return views


# --- 9b: the allocation engine (pure past this line until the orchestrator) ---


# SDE activity id → the planner's activity key (the skill-multiplier
# domain; every ramActivities id covered, mirroring
# ACTIVITY_SLOT_POOLS). Unmapped keys read multiplier 1.0 — no skill
# reduces them in the M4 table (reactions map to the Reactions skill,
# corrected 2026-12-04).
ACTIVITY_TIME_KEYS: dict[int, str] = {
    1: "manufacturing",
    2: "research",
    3: "research",
    4: "copying",
    5: "research",
    7: "research",
    8: "invention",
    9: "reactions",
    11: "reactions",
}

# The distribution modes (the three-position slider's positions, M9 9e
# + #378): "throughput" (even-split round-robin, unconstrained
# parallelism), "balanced" (the same round-robin dealing under a
# profit-loss threshold — the settings-tunable 5% constant), and
# "efficiency" (the Profit position: per-node skill weighting under
# the free-parallelism-only threshold). The threshold the calculator
# enforces per node lives in app/shapes.py (mode_threshold); the
# distribution half stays mode-specific here.
ASSIGNMENT_MODES = ("throughput", "balanced", "efficiency")

# The slider vocabulary the surfaces render for those modes (M9 9e):
# the profit position IS the efficiency weighting, the ends keep their
# engine names at the pin (the assignment_mode precedent), and the
# balanced middle became real with #378's computable threshold (M14's
# capsuleer bidding stays its own follow-on).
MODE_LABELS = {
    "throughput": "Throughput",
    "balanced": "Balanced",
    "efficiency": "Profit",
}


def mode_label(mode: str | None) -> str | None:
    """One pinned distribution mode as its slider-position name (None
    passes through — the pre-9b no-assignment state renders nothing,
    never a labeled mode)."""
    return MODE_LABELS.get(mode) if mode else None


@dataclass(frozen=True)
class AssignmentNode:
    """One buildable node up for assignment: identity, runs, and the
    sizing inputs. `blueprint_count` is the job-lock concurrency cap
    for BPO-bound activities (None → the orchestrator reads it from
    the synced blueprints table); `requirements` is the skills_json
    gate shape the orchestrator filters candidates against."""

    type_id: int
    phase: int
    activity_id: int
    runs: int
    max_production_limit: int | None = None
    blueprint_type_id: int | None = None
    blueprint_count: int | None = None
    # The pool's per-copy run counts, largest first (issue #219): a
    # copy-backed manufacturing node's concurrency basis — jobs cap at
    # the distinct copies and run sizes clamp per copy. None: an
    # original is held (the copy track owns extendable parallelism
    # there) or the activity isn't manufacturing.
    bpc_capacities: tuple[int, ...] | None = None
    name: str | None = None
    requirements: tuple[dict, ...] = ()


@dataclass(frozen=True)
class Assignee:
    """One participant's pure inputs: slot ceilings per pool, active
    skill levels (the weight and gate basis), and the roster flag."""

    character_id: int
    ceilings: Mapping[str, int]
    levels: Mapping[int, int]
    assignment_available: bool = True


@dataclass(frozen=True)
class NodeAssignment:
    """One character's share of one node: their jobs, total runs, and
    the run-size mix (the n×r BPC notation)."""

    character_id: int
    jobs: int
    runs: int
    run_sizes: tuple[int, ...]


@dataclass(frozen=True)
class NodeSplit:
    """One node's suggested split. `basis` names the concurrency
    basis — "slots" (pool-fill) or "blueprints" (the BPO-bound
    reaction pool) — or "unassigned" when no eligible candidate (or no
    slot pool) exists; unassigned rows surface, never silently drop.
    `shape` carries the calculator's record (#378) when the slot-bound
    deal ran one — the chosen sizes' cost trade, for the surfaces'
    readout; None on the physics-bound bases and the legacy path."""

    type_id: int
    phase: int
    activity_id: int
    name: str | None
    runs: int
    jobs: int
    basis: str
    assignments: tuple[NodeAssignment, ...]
    # The concurrency cap the scheduler locks for "blueprints" splits:
    # the distinct blueprints usable at once. Usually jobs; the BPC
    # shortfall shape can carry a remainder job past the copies (the
    # runs-short gating flags it), so the lock states the physical cap
    # separately (issue #219).
    lock: int | None = None
    # The shape-selection calculator's record (app/shapes.ShapeChoice)
    # — the posture-governed choice and its profit-loss trade. A
    # string-annotated field: assignment cannot import shapes at module
    # level (shapes reads this module's sizing rules).
    shape: "object | None" = None


@dataclass(frozen=True)
class CharacterLoad:
    """One character's rolled-up share of one slot pool."""

    jobs: int = 0
    runs: int = 0


@dataclass(frozen=True)
class ChainAllocation:
    """The engine's output: per-node splits in phase order (input
    order within a phase) and per-character rollups per slot pool —
    every assignee keys an entry, zeros included, so surfaces render
    flagged-off characters instead of dropping them."""

    mode: str
    splits: tuple[NodeSplit, ...]
    per_character: dict[int, dict[str, CharacterLoad]]


def sized_jobs(runs: int, max_production_limit: int | None, pool: int) -> int:
    """Slot-bound job count (the v2 sizing rule): enough jobs to fill
    the eligible pool in one wave — run cap k = min(limit,
    ⌈runs/pool⌉), jobs = ⌈runs/k⌉. A blueprint limit below the
    pool-fill cap binds instead (more, smaller jobs); no limit row
    means a single job; an empty pool assigns nothing."""
    if runs <= 0 or pool <= 0:
        return 0
    cap = runs if max_production_limit is None else max_production_limit
    if cap <= 0:
        cap = runs
    k = min(cap, max(1, math.ceil(runs / pool)))
    return math.ceil(runs / k)


def bpo_bound_jobs(runs: int, blueprint_count: int) -> int:
    """BPO-bound job count (the blueprint job-lock): reactions can't
    be copied, so a formula's concurrency is the blueprints held —
    never the slots alone. Zero held assigns nothing (the missing-
    blueprint surface owns that state)."""
    if runs <= 0:
        return 0
    return max(0, min(blueprint_count, runs))


def job_sizes(runs: int, jobs: int) -> list[int]:
    """Even-split run counts: the remainder rides the first jobs, so
    sizes come back descending — end-together within one run."""
    if jobs <= 0:
        return []
    base, extra = divmod(runs, jobs)
    return [base + 1] * extra + [base] * (jobs - extra)


def copy_bound_sizes(
    runs: int,
    capacities: Sequence[int],
    max_production_limit: int | None,
) -> list[int]:
    """Run sizes for a copy-bound split (issues #219, #333): minimal
    jobs first — each job is one copy's install, sized at the
    blueprint's max production limit and clamped to that copy's runs,
    mapping onto the largest copies in order so the fewest copies are
    touched (the untouched remainder banks as residue). Copies (or the
    limit) below the per-job size force more jobs — the #219 provision
    shape; a pool-wide shortfall rides trailing jobs AT THE LIMIT
    (never one oversized job — a job's runs cap at the blueprint's
    max production limit and at its BPC's licensed runs, and an
    over-limit job both mis-bills the per-job rounding and cannot
    install; the owner's 2026-12-20 find: a 20-run trailing job
    against 10-run copies billed 30+30+59 instead of 4×30), each a
    full-limit install the runs-short gate flags as unbacked — the
    target never silently shrinks — and the split's lock keeps
    concurrency at the physical copy count while the remainder
    serializes behind a freed copy."""
    if runs <= 0 or not capacities:
        return []
    limit = runs if max_production_limit is None else max_production_limit
    if limit <= 0:
        limit = runs
    sizes: list[int] = []
    remaining = runs
    for capacity in sorted(
        (c for c in capacities if c > 0), reverse=True
    ):
        if remaining <= 0:
            break
        size = min(limit, capacity, remaining)
        sizes.append(size)
        remaining -= size
    while remaining > 0:
        sizes.append(min(limit, remaining))
        remaining -= min(limit, remaining)
    return sizes


def size_mix(sizes: Sequence[int]) -> str:
    """A dealt run-size tuple as the n×r BPC notation: (167, 167, 166)
    → '2×167 · 1×166', largest first — the surfaces' display form."""
    counts: dict[int, int] = {}
    for size in sizes:
        counts[size] = counts.get(size, 0) + 1
    return " · ".join(
        f"{count}×{size}" for size, count in sorted(counts.items(), reverse=True)
    )


def _apportion(total: int, weights: dict[int, float]) -> dict[int, int]:
    """Largest-remainder (Hamilton) apportionment of `total` over the
    weights, keyed by the weight's owner. Deterministic: ties break by
    character id."""
    if not weights or total <= 0:
        return {cid: 0 for cid in weights}
    total_weight = sum(weights.values())
    quotas = {cid: total * weight / total_weight for cid, weight in weights.items()}
    counts = {cid: math.floor(quota) for cid, quota in quotas.items()}
    remainder = total - sum(counts.values())
    by_fraction = sorted(weights, key=lambda cid: (-(quotas[cid] - counts[cid]), cid))
    for cid in by_fraction[:remainder]:
        counts[cid] += 1
    return counts


def _node_weight(node: AssignmentNode, levels: Mapping[int, int]) -> float:
    """One character's efficiency weight for one node: the inverse of
    their skill time multiplier at the node's activity (faster builds
    earn a heavier share)."""
    key = ACTIVITY_TIME_KEYS.get(node.activity_id, "manufacturing")
    return 1.0 / skill_time_multiplier(key, dict(levels))


def _split_node(
    node: AssignmentNode,
    eligible: Sequence[Assignee],
    *,
    mode: str,
    cursor: int,
    shape_inputs: Mapping[tuple[int, int], object] | None = None,
    profit: float | None = None,
) -> tuple[NodeSplit, int]:
    """Split one node over its eligible candidates; returns the split
    and the advanced dealing cursor (throughput mode's round-robin
    position, carried across nodes so remainders spread). Slot-bound
    nodes with shape facts run the posture calculator (#378): the
    threshold the mode picks governs how parallel the shape gets, and
    the dealt sizes are the calculator's choice — the bill follows
    them out of the deal."""
    pool_key = ACTIVITY_SLOT_POOLS.get(node.activity_id)
    if pool_key is None or not eligible or node.runs <= 0:
        return (
            NodeSplit(
                type_id=node.type_id,
                phase=node.phase,
                activity_id=node.activity_id,
                name=node.name,
                runs=node.runs,
                jobs=0,
                basis="unassigned",
                assignments=(),
            ),
            cursor,
        )

    shape_record = None
    lock = None
    if pool_key == "reaction":
        # BPO-bound: formulas don't copy — concurrency is blueprints.
        jobs = bpo_bound_jobs(node.runs, node.blueprint_count or 0)
        basis = "blueprints"
        lock = jobs
        sizes = job_sizes(node.runs, jobs)
    elif node.bpc_capacities is not None:
        # Copy-bound manufacturing (issues #219, #333): minimal jobs
        # first — each job one copy's install, sized at the max
        # production limit and clamped to its copy's runs. The slot
        # pool never sizes this deal (10 slots must not read as 10
        # two-run jobs against 7 copies); the split locks at the
        # physical copy count.
        sizes = copy_bound_sizes(
            node.runs, node.bpc_capacities, node.max_production_limit
        )
        jobs = len(sizes)
        basis = "blueprints"
        lock = len(node.bpc_capacities)
    else:
        # Slot-bound (an original is held — the copy track, 9d, owns
        # extendable parallelism there; capping at held blueprints would
        # regress it).
        pool = sum(assignee.ceilings.get(pool_key, 0) for assignee in eligible)
        facts = (shape_inputs or {}).get((node.type_id, node.phase))
        if facts is not None:
            # The posture-governed shape (#378): the calculator
            # enumerates the candidates (fewest jobs the mpl allows →
            # the pool-fill parallelism) and the mode's threshold
            # picks. Throughput's None threshold returns the pool-fill
            # shape byte-identical to the legacy sizing rule.
            from .shapes import mode_threshold, select_shape

            time_key = ACTIVITY_TIME_KEYS.get(node.activity_id, "manufacturing")
            best_multiplier = min(
                (
                    skill_time_multiplier(time_key, dict(assignee.levels))
                    for assignee in eligible
                ),
                default=1.0,
            )
            choice = select_shape(
                facts,
                runs=node.runs,
                pool=pool,
                threshold=mode_threshold(mode),
                profit=profit,
                best_multiplier=best_multiplier,
            )
            jobs = choice.jobs
            sizes = list(choice.sizes)
            shape_record = choice if jobs > 0 else None
        else:
            jobs = sized_jobs(node.runs, node.max_production_limit, pool)
            sizes = job_sizes(node.runs, jobs)
        basis = "slots"
    if jobs <= 0:
        return (
            NodeSplit(
                type_id=node.type_id,
                phase=node.phase,
                activity_id=node.activity_id,
                name=node.name,
                runs=node.runs,
                jobs=0,
                basis=basis,
                assignments=(),
            ),
            cursor,
        )
    dealt: dict[int, list[int]] = {assignee.character_id: [] for assignee in eligible}
    if mode == "efficiency":
        weights = {
            assignee.character_id: _node_weight(node, assignee.levels)
            for assignee in eligible
        }
        counts = _apportion(jobs, weights)
        remaining = list(sizes)
        # Chunk-take in weight order: the fastest builder takes the
        # largest jobs (the profit position concentrates work).
        for assignee in sorted(
            eligible,
            key=lambda a: (-weights[a.character_id], a.character_id),
        ):
            take = counts[assignee.character_id]
            dealt[assignee.character_id] = remaining[:take]
            remaining = remaining[take:]
    else:
        order = sorted(eligible, key=lambda a: a.character_id)
        for size in sizes:
            dealt[order[cursor % len(order)].character_id].append(size)
            cursor += 1

    assignments = tuple(
        NodeAssignment(
            character_id=character_id,
            jobs=len(sizes),
            runs=sum(sizes),
            run_sizes=tuple(sizes),
        )
        for character_id, sizes in sorted(dealt.items())
        if sizes
    )
    return (
        NodeSplit(
            type_id=node.type_id,
            phase=node.phase,
            activity_id=node.activity_id,
            name=node.name,
            runs=node.runs,
            jobs=jobs,
            basis=basis,
            assignments=assignments,
            lock=lock,
            shape=shape_record,
        ),
        cursor,
    )


def allocate(
    nodes: Sequence[AssignmentNode],
    assignees: Sequence[Assignee],
    *,
    mode: str = "throughput",
    exclusions: Mapping[tuple[int, int], AbstractSet[int]] | None = None,
    shape_inputs: Mapping[tuple[int, int], object] | None = None,
    profit: float | None = None,
) -> ChainAllocation:
    """The pure engine: size and split every node over the assignees
    it gates onto. Nodes sort stably by phase (input order within a
    phase); the throughput dealing cursor runs through the whole
    chain. Per-node eligibility is skills + the roster flag — corp
    membership and remote reach stay flags the surface renders
    (slice 2's never-silently-assigned rule). `exclusions` keys by
    (type_id, phase) — the surface's per-node character toggles; an
    excluded character leaves that node's dealing pool and the jobs
    re-deal among the rest. `shape_inputs` (app/shapes.build_shape_inputs)
    + `profit` (the economics walk's profit readout) arm the posture
    calculator on the slot-bound nodes (#378): the mode's threshold
    governs how parallel each shape gets; without them the legacy
    pool-fill sizing stands."""
    if mode not in ASSIGNMENT_MODES:
        raise ValueError(f"unknown assignment mode: {mode}")

    splits: list[NodeSplit] = []
    cursor = 0
    for node in sorted(nodes, key=lambda n: n.phase):
        excluded = (exclusions or {}).get((node.type_id, node.phase), frozenset())
        eligible = [
            assignee
            for assignee in assignees
            if assignee.assignment_available
            and assignee.character_id not in excluded
            and not skill_gaps(assignee.levels, list(node.requirements))
        ]
        split, cursor = _split_node(
            node,
            eligible,
            mode=mode,
            cursor=cursor,
            shape_inputs=shape_inputs,
            profit=profit,
        )
        splits.append(split)

    per_character: dict[int, dict[str, CharacterLoad]] = {
        assignee.character_id: {key: CharacterLoad() for key in SLOT_POOLS}
        for assignee in assignees
    }
    for split in splits:
        pool_key = ACTIVITY_SLOT_POOLS.get(split.activity_id)
        if pool_key is None:
            continue
        for assignment in split.assignments:
            load = per_character[assignment.character_id][pool_key]
            per_character[assignment.character_id][pool_key] = CharacterLoad(
                load.jobs + assignment.jobs, load.runs + assignment.runs
            )
    return ChainAllocation(mode=mode, splits=tuple(splits), per_character=per_character)


async def suggest_allocation(
    db: AsyncSession,
    *,
    nodes: Sequence[AssignmentNode],
    character_ids: list[int],
    mode: str = "throughput",
    corporation_id: int | None = None,
    exclusions: Mapping[tuple[int, int], AbstractSet[int]] | None = None,
    shape_inputs: Mapping[tuple[int, int], object] | None = None,
    profit: float | None = None,
) -> ChainAllocation:
    """The orchestrator: read everything the pure engine needs from
    the synced tables — active skill levels (weights and gates), slot
    ceilings (the pool), the roster flag — and the blueprint counts
    for BPO-bound nodes (the plan corporation's and the participants'
    holdings; explicit counts on a node are honored as overrides).
    `exclusions` threads the surface's per-node toggles straight
    through to the engine. `shape_inputs` + `profit` arm the posture
    calculator (#378) exactly as `allocate` documents."""
    if mode not in ASSIGNMENT_MODES:
        raise ValueError(f"unknown assignment mode: {mode}")
    if not character_ids:
        return allocate(nodes, [], mode=mode, exclusions=exclusions)

    levels = await active_skill_levels(db, character_ids)
    characters = (
        (
            await db.execute(
                select(Character).where(Character.character_id.in_(character_ids))
            )
        )
        .scalars()
        .all()
    )
    by_id = {character.character_id: character for character in characters}
    assignees = [
        Assignee(
            character_id=character_id,
            ceilings=slot_ceilings(levels.get(character_id, {})),
            levels=levels.get(character_id, {}),
            assignment_available=(
                by_id[character_id].available_for_assignment
                if character_id in by_id
                else False
            ),
        )
        for character_id in character_ids
    ]

    # Blueprint counts for the BPO-bound nodes that don't carry one:
    # every row is one concurrent job (an original or a copy).
    wanted = {
        node.blueprint_type_id
        for node in nodes
        if node.blueprint_type_id is not None
        and ACTIVITY_SLOT_POOLS.get(node.activity_id) == "reaction"
        and node.blueprint_count is None
    }
    counts: dict[int, int] = {}
    if wanted:
        owners: list[tuple[str, int]] = []
        if corporation_id is not None:
            owners.append(("corporation", corporation_id))
        owners.extend(("character", cid) for cid in character_ids)
        rows = (
            await db.execute(
                select(Blueprint.type_id, func.count())
                .where(
                    Blueprint.type_id.in_(wanted),
                    or_(
                        *(
                            (Blueprint.owner_type == owner_type)
                            & (Blueprint.owner_id == owner_id)
                            for owner_type, owner_id in owners
                        )
                    ),
                )
                .group_by(Blueprint.type_id)
            )
        ).all()
        counts = {type_id: count for type_id, count in rows}

    resolved = [
        node
        if node.blueprint_count is not None
        or ACTIVITY_SLOT_POOLS.get(node.activity_id) != "reaction"
        or node.blueprint_type_id is None
        else replace(node, blueprint_count=counts.get(node.blueprint_type_id, 0))
        for node in nodes
    ]
    return allocate(
        resolved,
        assignees,
        mode=mode,
        exclusions=exclusions,
        shape_inputs=shape_inputs,
        profit=profit,
    )


async def chain_assignment_nodes(db: AsyncSession, chain) -> list[AssignmentNode]:
    """Build the engine's node list from a resolved ChainResult: every
    buildable node's identity, runs, and sizing inputs, with the skill
    gates read from the activity-skills mirror (the same
    skills_by_bp read chain_plan uses). The calculated page and the
    export both feed the engine through this.

    #443's walk-side service gate drops a node whose top gating reason
    is service-gated: the pinned reactions facility cannot install its
    class, so no assignment exists to suggest — the node's story is the
    tree's gating line (change the facility, or purchase the output),
    never an "unassigned" badge. Skill-gated nodes stay (the engine
    deals them zero jobs over an empty eligible pool) — their
    remediation story is the deal's own."""
    buildable = [
        node
        for node in chain.buildable_nodes
        if node.buildable and fresh_node_state(node)[1] != "service-gated"
    ]
    bp_types = list(
        {node.blueprint_type_id for node in buildable if node.blueprint_type_id}
    )
    skills_by_bp = await activity_skills(db, bp_types) if bp_types else {}
    return [
        AssignmentNode(
            type_id=node.type_id,
            phase=node.phase,
            activity_id=node.activity_id or 0,
            runs=node.runs or 0,
            max_production_limit=node.max_production_limit,
            blueprint_type_id=node.blueprint_type_id,
            # The copy-pool capacities (issue #219): the concurrency
            # basis for copy-backed manufacturing nodes, threaded from
            # the chain's enrichment (None when an original is held).
            bpc_capacities=(
                node.calc.bpc_capacities if node.calc is not None else None
            ),
            name=node.name,
            requirements=tuple(
                ({"skill_id": skill.skill_id, "level": skill.level})
                for skill in skills_by_bp.get(
                    (node.blueprint_type_id, node.activity_id), []
                )
            ),
        )
        for node in buildable
    ]
