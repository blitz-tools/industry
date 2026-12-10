"""M13's training analysis: per-character skill plans toward a target
build.

The gap report (M12) names the pool-level skill surface — one row per
required skill at the max level any chain node demands, with the pool's
best holder. This module splits that surface per character: the gap
between one character's synced skills and the chain's requirements,
read beside their synced skill queue (a queued step that reaches a
requirement is "training" with a finish date, not a gap — the
queue-awareness the skill-queue sync family exists for). The
efficiency half (skills ranked by impact on the target's overall
efficiency, beyond eligibility) is the milestone's second slice; this
module owns the eligibility half.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .capability import CapabilityMatch
from .db import utc_now
from .esi.assets import KIND_CHAR_SKILL_QUEUE, OWNER_CHARACTER
from .industry import (
    active_skill_levels,
    activity_skills,
    skill_prerequisites,
    skill_queue_steps,
    skill_ranks,
    type_names,
)
from .models import Character, DataSync
from .planner import (
    ACTIVITY_SKILL_MAPPING,
    SDE_ACTIVITY_KEYS,
    ChainPlan,
    skill_time_multiplier,
)
from .refinery import (
    SKILL_REPROCESSING,
    SKILL_REPROCESSING_EFFICIENCY,
    refine_rate,
)

# The row states, in render order (the actionable set first). Static
# scaffolding vocabulary — the surface renders these, never composes
# sentences about them.
STATE_GAP = "gap"
STATE_TRAINING = "training"
STATE_TRAINING_SHORT = "training-short"
STATE_HELD = "held"

_STATE_ORDER = {
    STATE_GAP: 0,
    STATE_TRAINING_SHORT: 1,
    STATE_TRAINING: 2,
    STATE_HELD: 3,
}


@dataclass(frozen=True)
class QueueStep:
    """One synced queue entry relevant to a row: the level it trains to
    and when it lands (None = paused — an Omega-lapsed queue holds
    entries with no finish date)."""

    skill_id: int
    finished_level: int
    queue_position: int
    finish_date: datetime | None


@dataclass(frozen=True)
class TrainingRow:
    """One required skill against one character: the level demanded by
    the chain, the level they hold, and where their queue stands
    against it. `state` is the four-way read above; `queued_to` /
    `queue_finishes` carry the queue position when one exists."""

    skill_id: int
    name: str
    required_level: int
    node_names: tuple[str, ...]
    held_level: int
    queued_to: int | None
    queue_finishes: datetime | None
    state: str


@dataclass(frozen=True)
class CharacterTraining:
    """One character's plan toward the target: their queue's current
    head (what is training right now, name included), the per-skill
    rows, and the held count (the requirement surface's satisfied
    share). `queue_synced` False means no recorded queue sync — an
    unknown queue, never an empty one."""

    character_id: int
    name: str
    queue_synced: bool
    now_training_name: str | None
    now_training_step: QueueStep | None
    now_training_paused: bool
    rows: list[TrainingRow]
    held_count: int


def _queue_reach(
    steps: list, held: int, required: int
) -> tuple[int | None, datetime | None]:
    """(queued_to, finish_date) for one skill's queue steps against one
    requirement: the EARLIEST step that reaches the requirement when
    one exists (the requirement is met when that step lands), else the
    furthest step past what is held (the training-short read). None
    when the queue holds nothing for the skill beyond the held level."""
    ahead = [
        step for step in steps if step.finished_level > held
    ]
    if not ahead:
        return None, None
    reaching = [step for step in ahead if step.finished_level >= required]
    if reaching:
        step = min(reaching, key=lambda s: s.queue_position)
        return step.finished_level, step.finish_date
    step = max(ahead, key=lambda s: s.queue_position)
    return step.finished_level, step.finish_date


async def _queue_synced(db: AsyncSession, character_ids: list[int]) -> set[int]:
    """Character ids with a recorded successful queue sync — the
    honesty read that separates an empty queue from an unknown one."""
    if not character_ids:
        return set()
    rows = (
        await db.execute(
            select(DataSync.owner_id).where(
                DataSync.kind == KIND_CHAR_SKILL_QUEUE,
                DataSync.owner_type == OWNER_CHARACTER,
                DataSync.owner_id.in_(character_ids),
                DataSync.status == "ok",
            )
        )
    ).scalars()
    return set(rows)


def _current_step(steps: list) -> QueueStep | None:
    """The queue's head: the first step with a future finish date (the
    skill in progress, or the next up when paused), else the first
    entry — mirroring the dashboard's live read's rule against the
    synced table."""
    now = utc_now()
    with_dates = sorted(
        (step for step in steps if step.finish_date is not None),
        key=lambda s: s.queue_position,
    )
    for step in with_dates:
        if step.finish_date > now:
            return _step_view(step)
    if with_dates:
        return None  # every dated step already landed
    steps = sorted(steps, key=lambda s: s.queue_position)
    return _step_view(steps[0]) if steps else None


def _step_view(step) -> QueueStep:
    return QueueStep(
        skill_id=step.skill_id,
        finished_level=step.finished_level,
        queue_position=step.queue_position,
        finish_date=step.finish_date,
    )


async def character_training(
    db: AsyncSession,
    match: CapabilityMatch,
    characters: list[Character],
) -> list[CharacterTraining]:
    """The per-character plans for one target's match: each pool
    character's required-skill surface (the match's skill_states — max
    level per skill, node names attached) against their active levels
    and synced queue. Rows sort by state (gaps first) then name; held
    rows stay in the list for the count, and the render shows the
    non-held set."""
    character_ids = [character.character_id for character in characters]
    levels = await active_skill_levels(db, character_ids)
    steps = await skill_queue_steps(db, character_ids)
    synced = await _queue_synced(db, character_ids)

    # Queue steps may name skills the requirement surface doesn't (the
    # head of the queue is usually unrelated to this target) — one
    # names read covers them.
    required_names = {state.skill_id: state.name for state in match.skill_states}
    unnamed = {
        step.skill_id
        for queue in steps.values()
        for step in queue
        if step.skill_id not in required_names
    }
    extra_names = await type_names(db, sorted(unnamed)) if unnamed else {}

    views: list[CharacterTraining] = []
    for character in characters:
        cid = character.character_id
        sheet = levels.get(cid, {})
        queue = steps.get(cid, [])
        by_skill: dict[int, list] = {}
        for step in queue:
            by_skill.setdefault(step.skill_id, []).append(step)

        rows: list[TrainingRow] = []
        for state in match.skill_states:
            held = sheet.get(state.skill_id, 0)
            queued_to, finishes = _queue_reach(
                by_skill.get(state.skill_id, []), held, state.required_level
            )
            if held >= state.required_level:
                row_state = STATE_HELD
            elif queued_to is not None and queued_to >= state.required_level:
                row_state = STATE_TRAINING
            elif queued_to is not None:
                row_state = STATE_TRAINING_SHORT
            else:
                row_state = STATE_GAP
            rows.append(
                TrainingRow(
                    skill_id=state.skill_id,
                    name=state.name,
                    required_level=state.required_level,
                    node_names=state.node_names,
                    held_level=held,
                    queued_to=queued_to,
                    queue_finishes=finishes,
                    state=row_state,
                )
            )
        rows.sort(
            key=lambda row: (
                _STATE_ORDER[row.state],
                row.name,
            )
        )

        head = _current_step(queue) if queue else None
        head_name = None
        head_paused = False
        if head is not None:
            head_name = required_names.get(
                head.skill_id
            ) or extra_names.get(head.skill_id)
            head_paused = head.finish_date is None
        views.append(
            CharacterTraining(
                character_id=cid,
                name=character.name,
                queue_synced=cid in synced,
                now_training_name=head_name,
                now_training_step=head,
                now_training_paused=head_paused,
                rows=rows,
                held_count=sum(
                    1 for row in rows if row.state == STATE_HELD
                ),
            )
        )
    return views


# --- The efficiency half (slice 2) ----------------------------------------------


@dataclass(frozen=True)
class GainRow:
    """One (character, skill) training step's measured worth: the days
    it cuts from the chain's serial total at the visited count. The
    skill→efficiency mapping resolves empirically here — whatever the
    chain math models shows up in the ranking by construction. Today
    that is time-only (material quantities carry no skill term), the
    answer the attempt itself gives; a future material path lands in
    this same read without a redesign."""

    skill_id: int
    skill_name: str
    character_id: int
    character_name: str
    from_level: int
    to_level: int
    days_saved: float
    node_count: int
    activity_key: str


async def efficiency_gains(
    db: AsyncSession,
    plan: ChainPlan,
    characters: list[Character],
) -> list[GainRow]:
    """Rank the pool's training steps by impact on the target's
    overall efficiency: for every chain node, the time rides the best
    multiplier among the node's gate-holding participants (chain_plan's
    own rule), so one character's +1 level saves time exactly where
    they hold the gate AND their bumped multiplier would head the
    field — new_best = min(current best, bumped). The delta is
    analytic (total_seconds × the multiplier ratio), an approximation
    of a full recompute at second-level rounding; at day precision it
    reads the same. Non-holders gain nothing until they close their
    gaps — that is the eligibility half, and the reason the two halves
    render beside each other."""
    ids = [character.character_id for character in characters]
    nodes = [
        node
        for node in plan.chain.buildable_nodes
        if node.calc is not None
        and node.calc.total_seconds > 0
        and node.activity_id
        and node.blueprint_type_id
    ]
    if not nodes or not ids:
        return []
    required_by = await activity_skills(
        db, sorted({node.blueprint_type_id for node in nodes})
    )
    levels = await active_skill_levels(db, ids)
    names = await type_names(
        db, sorted({sid for mapped in ACTIVITY_SKILL_MAPPING.values() for sid in mapped})
    )

    saved: dict[tuple[int, int], float] = {}
    node_counts: dict[tuple[int, int], int] = {}
    for node in nodes:
        activity_key = SDE_ACTIVITY_KEYS.get(node.activity_id, "manufacturing")
        mapped = ACTIVITY_SKILL_MAPPING.get(activity_key)
        if not mapped:
            continue
        required = required_by.get(
            (node.blueprint_type_id, node.activity_id), []
        )
        holders = [
            cid
            for cid in ids
            if all(
                levels.get(cid, {}).get(skill.skill_id, 0) >= skill.level
                for skill in required
            )
        ]
        if not holders:
            continue
        multipliers = {
            cid: skill_time_multiplier(activity_key, levels.get(cid, {}))
            for cid in holders
        }
        best = min(multipliers.values())
        if best <= 0:
            continue
        for cid in holders:
            for skill_id, per_level in mapped.items():
                level = levels.get(cid, {}).get(skill_id, 0)
                if level >= 5:
                    continue
                bumped = multipliers[cid] * (
                    (1 - per_level * (level + 1)) / (1 - per_level * level)
                )
                new_best = min(best, bumped)
                if new_best >= best:
                    continue  # someone else already builds this node faster
                key = (cid, skill_id)
                saved[key] = (
                    saved.get(key, 0.0)
                    + node.calc.total_seconds * (1 - new_best / best)
                )
                node_counts[key] = node_counts.get(key, 0) + 1

    by_id = {character.character_id: character.name for character in characters}
    rows = [
        GainRow(
            skill_id=skill_id,
            skill_name=names.get(skill_id, f"#{skill_id}"),
            character_id=cid,
            character_name=by_id.get(cid, f"Character #{cid}"),
            from_level=levels.get(cid, {}).get(skill_id, 0),
            to_level=levels.get(cid, {}).get(skill_id, 0) + 1,
            days_saved=seconds / 86400,
            node_count=node_counts[(cid, skill_id)],
            activity_key=next(
                key
                for key, mapped in ACTIVITY_SKILL_MAPPING.items()
                if skill_id in mapped
            ),
        )
        for (cid, skill_id), seconds in saved.items()
        if seconds > 0
    ]
    rows.sort(key=lambda row: (-row.days_saved, row.character_name, row.skill_name))
    return rows


# --- The distribution model (2026-12-06 review round) ---------------------------


# The plan models. Flat: every character trains toward every
# requirement they personally lack (full personal eligibility).
# Distributed: the pool needs one holder per gate, so each pool-gap
# skill gets ONE suggested trainer — the work-distribution idea applied
# to skills, closing every gate with a fraction of the total training.
MODEL_FLAT = "flat"
MODEL_DISTRIBUTED = "distributed"

# The assignment bases, static scaffolding vocabulary.
BASIS_TRAINING = "training"  # their queue already reaches the requirement
BASIS_QUEUED = "queued"  # the queue progresses partway toward it
BASIS_CLOSEST = "closest"  # nobody is training it; they hold the most


@dataclass(frozen=True)
class SkillAssignment:
    """One pool-gap skill's suggested trainer under the distributed
    model: the character who can satisfy the requirement soonest —
    already training it first (the queue's ETA is the soonest
    satisfaction there is), then the queue progressing partway, then
    the closest holder. Ties break by name for determinism."""

    skill_id: int
    skill_name: str
    character_id: int
    character_name: str
    held_level: int
    required_level: int
    basis: str


def distribute_skills(views: list[CharacterTraining]) -> dict[int, SkillAssignment]:
    """One assignment per POOL-gap skill (a skill no pool character
    holds at the required level), keyed by skill id. Skills the pool
    already covers assign nobody — the flat model's personal-eligibility
    rows are the only place those read as gaps."""
    if not views:
        return {}
    # The row surface is identical across views (the match's
    # skill_states); the first view's rows name the skill set.
    assignments: dict[int, SkillAssignment] = {}
    for row in views[0].rows:
        candidates = [
            (view, view_row)
            for view in views
            for view_row in view.rows
            if view_row.skill_id == row.skill_id
        ]
        if any(view_row.state == STATE_HELD for _, view_row in candidates):
            continue  # the pool holds this gate already
        basis_by_state = {
            STATE_TRAINING: BASIS_TRAINING,
            STATE_TRAINING_SHORT: BASIS_QUEUED,
        }

        def score(candidate):
            view, view_row = candidate
            state_rank = {
                STATE_TRAINING: 0,
                STATE_TRAINING_SHORT: 1,
                STATE_GAP: 2,
            }[view_row.state]
            return (state_rank, -view_row.held_level, view.name)

        view, view_row = min(candidates, key=score)
        assignments[row.skill_id] = SkillAssignment(
            skill_id=row.skill_id,
            skill_name=row.name,
            character_id=view.character_id,
            character_name=view.name,
            held_level=view_row.held_level,
            required_level=view_row.required_level,
            basis=basis_by_state.get(view_row.state, BASIS_CLOSEST),
        )
    return assignments


# --- The prerequisite train order (2026-12-06 review round) ----------------------

# The training-time estimate's stated baseline: base attributes
# 20/20 (no remap), no implants or boosters — SP rate = primary +
# secondary/2 = 30 SP/min. Every surface rendering a training time
# states the baseline beside it; per-character attributes are future
# precision (the /characters/{id}/attributes/ endpoint reads under the
# already-registered skills scope).
BASE_SP_PER_MINUTE = 30.0

# SP to reach a level for a rank-1 skill (from untrained):
# 250 × sqrt(32)^(level−1) — ESI's dogma formula text for
# skillTimeConstant: 250, 1414, 8000, 45255, 256000 across the five
# levels.


def training_seconds(
    rank: float, from_level: int, to_level: int
) -> float:
    """Seconds to train one skill from a level to a higher one at the
    stated baseline: the SP delta over 30 SP/min. from_level 0 reads
    as untrained (level 1's 250 is the floor)."""
    if to_level <= from_level:
        return 0.0
    to_sp = 250 * rank * 32 ** ((to_level - 1) / 2)
    from_sp = (
        250 * rank * 32 ** ((from_level - 1) / 2) if from_level >= 1 else 0.0
    )
    return (to_sp - from_sp) / BASE_SP_PER_MINUTE * 60


@dataclass(frozen=True)
class TrainStep:
    """One step of a character's ordered training path: the skill, the
    level to reach, what it unlocks (another step's skill for a
    prerequisite, None for a chain requirement itself), and the
    baseline training-time estimate. The order is prerequisite-first
    (a valid training sequence), name-broken for determinism."""

    skill_id: int
    name: str
    held_level: int
    to_level: int
    unlocks_id: int | None
    unlocks_name: str | None
    train_seconds: float


async def train_orders(
    db: AsyncSession,
    views: list[CharacterTraining],
    assignments: dict[int, SkillAssignment] | None = None,
) -> dict[int, list[TrainStep]]:
    """The per-character ordered training paths: each non-held
    requirement expanded through its UNHELD prerequisite closure (a
    prerequisite held at level reads as satisfied and drops out),
    topologically ordered so prerequisites train first. Under the
    distributed model (`assignments` keyed by skill id) only the
    character's assigned skills expand — the path to their piece of
    the split, not the whole chain."""
    if not views:
        return {}
    levels = await active_skill_levels(
        db, [view.character_id for view in views]
    )

    # The shared prerequisite graph, expanded to a fixpoint over every
    # skill any character's path could touch.
    graph: dict[int, tuple] = {}
    frontier = sorted(
        {row.skill_id for view in views for row in view.rows}
    )
    while frontier:
        found = await skill_prerequisites(db, frontier)
        graph.update(found)
        frontier = sorted(
            {
                prereq.skill_id
                for row in found.values()
                for prereq in row
            }
            - set(graph)
        )
    # Ranks for every skill the orders could name (targets and
    # prerequisites alike) — the training-time estimates' input.
    ranks = await skill_ranks(db, sorted(graph))

    orders: dict[int, list[TrainStep]] = {}
    for view in views:
        held = levels.get(view.character_id, {})
        # Targets: the non-held rows (assigned ones only under the
        # distributed model — a skill assigned elsewhere is someone
        # else's path).
        targets: dict[int, int] = {}
        for row in view.rows:
            if row.state == STATE_HELD:
                continue
            if assignments is not None and row.skill_id not in assignments:
                continue
            targets[row.skill_id] = row.required_level
        if not targets:
            orders[view.character_id] = []
            continue

        # The unheld-prerequisite closure with max levels. A prereq
        # held at the level this edge demands is satisfied and drops
        # out (its own prereqs with it); one needed deeper by another
        # edge expands through that edge.
        needed: dict[int, int] = {}
        expanded: set[int] = set()
        stack = sorted(targets)
        while stack:
            skill_id = stack.pop()
            if skill_id in expanded:
                continue
            expanded.add(skill_id)
            for prereq in graph.get(skill_id, ()):
                held_level = held.get(prereq.skill_id, 0)
                if held_level >= prereq.level:
                    continue
                if prereq.level > needed.get(prereq.skill_id, 0):
                    needed[prereq.skill_id] = prereq.level
                stack.append(prereq.skill_id)
        # A target can also be another target's prerequisite — merge.
        steps_map: dict[int, int] = dict(needed)
        for skill_id, level in targets.items():
            if level > steps_map.get(skill_id, 0):
                steps_map[skill_id] = level

        # Topological order: prerequisites first, name-broken. `deps`
        # maps each step to its prerequisites still in the path (the
        # readiness gate); `requirers` carries the reverse edge for the
        # steps' provenance line.
        deps: dict[int, set[int]] = {}
        requirers: dict[int, set[int]] = {}
        for skill_id in steps_map:
            in_path = {
                prereq.skill_id
                for prereq in graph.get(skill_id, ())
                if prereq.skill_id in steps_map
            }
            deps[skill_id] = in_path
            for dep in in_path:
                requirers.setdefault(dep, set()).add(skill_id)
        names = await type_names(db, sorted(steps_map))
        ordered: list[int] = []
        placed: set[int] = set()
        pending = sorted(steps_map, key=lambda sid: names.get(sid, f"#{sid}"))
        while pending:
            ready = [
                sid for sid in pending if deps[sid] <= placed
            ]
            if not ready:  # a prereq cycle: emit by name, never hang
                ready = pending[:1]
            for sid in ready:
                ordered.append(sid)
                placed.add(sid)
            pending = [sid for sid in pending if sid not in placed]

        orders[view.character_id] = [
            TrainStep(
                skill_id=sid,
                name=names.get(sid, f"#{sid}"),
                held_level=held.get(sid, 0),
                to_level=steps_map[sid],
                unlocks_id=(
                    min(requirers.get(sid, set())) if requirers.get(sid) else None
                ),
                unlocks_name=(
                    names.get(min(requirers[sid])) if requirers.get(sid) else None
                ),
                train_seconds=training_seconds(
                    ranks.get(sid, 1.0), held.get(sid, 0), steps_map[sid]
                ),
            )
            for sid in ordered
        ]
    return orders


# --- The refining training readout (#188's Ore panel, the M13 pairing) ----------


# The shared skills the refining context rates beside the family
# Processing skills — every family's yield rides them.
SHARED_REFINING_SKILLS = (SKILL_REPROCESSING, SKILL_REPROCESSING_EFFICIENCY)


@dataclass(frozen=True)
class RefiningStepRow:
    """One refining skill's next training step, beside the Ore panel's
    yield readout (the M13 pairing): the step (held level → next, None
    at the 5 cap), the context yield now and after it (family rows, at
    their own Processing level — the engine's own rule; shared-skill
    rows read `relative_lift` instead, the multiplicative factor exact
    for every family), the step's baseline training time, what the
    refiner's synced queue already trains toward, and the unheld
    prerequisites gating a skill not yet trainable (a family at 0
    usually waits on the shared-skill walk — the dearer families need
    Reprocessing Efficiency V first). The yield delta is the signal:
    re-solving the mix per step mostly reads no ISK change (per-batch
    floors absorb small rate bumps), so the readout stays on the
    always-computable percent."""

    skill_id: int
    name: str
    held_level: int
    to_level: int | None
    rate: Decimal | None
    rate_next: Decimal | None
    relative_lift: Decimal | None
    train_seconds_at_step: float
    queued_to: int | None
    queue_finishes: datetime | None
    prereqs: tuple[tuple[str, int], ...]


async def refining_training_rows(
    db: AsyncSession,
    *,
    character_id: int | None,
    levels: Mapping[int, int],
    family_skill_ids: Sequence[int],
    rig: str,
    implant: str,
    security: str,
    structure_type: str,
) -> list[RefiningStepRow]:
    """The Ore panel's training readout: one row per skill the refining
    context rates — every family's Processing skill (the catalog's own
    order, the family table's shape) then the two shared reprocessing
    skills (the 2026-12-10 design's full-readout call). `levels` is the
    chosen refiner's live sheet; the yields ride the same registry
    context the bill composes at. Family rows read the yield pair at
    their own Processing level (the pp the step moves that family);
    the shared skills read the RELATIVE lift instead — multiplicative
    terms apply the same factor to every family, so a sampled percent
    would be ambiguous where "+N%, every family" is exact.
    Queue-aware against the refiner's synced queue (M13's rule:
    furthest queued level past what's held, its finish date). A mirror
    without rank rows degrades to rank 1.0 (skill_ranks' own default —
    the read never blocks a render)."""

    ids = list(dict.fromkeys([*family_skill_ids, *SHARED_REFINING_SKILLS]))
    names = await type_names(db, sorted(ids))
    ranks = await skill_ranks(db, sorted(ids))
    prereq_map = await skill_prerequisites(db, sorted(ids))
    queue: list = []
    if character_id is not None:
        queue = (await skill_queue_steps(db, [character_id])).get(
            character_id, []
        )

    def _rate(*, reprocessing: int, efficiency: int, ore_skill: int) -> Decimal:
        return refine_rate(
            reprocessing=reprocessing,
            efficiency=efficiency,
            ore_skill=ore_skill,
            rig=rig,
            implant=implant,
            security=security,
            structure_type=structure_type,
        )

    reprocessing_held = levels.get(SKILL_REPROCESSING, 0)
    efficiency_held = levels.get(SKILL_REPROCESSING_EFFICIENCY, 0)

    rows: list[RefiningStepRow] = []
    for skill_id in ids:
        held = levels.get(skill_id, 0)
        to_level = held + 1 if held < 5 else None
        shared = skill_id in SHARED_REFINING_SKILLS
        rate: Decimal | None = None
        rate_next: Decimal | None = None
        relative: Decimal | None = None
        if shared:
            # The multiplicative lift: exact for every family, so the
            # relative factor reads alone (a sampled percent would be
            # ambiguous — every family reads a different one).
            now = _rate(
                reprocessing=reprocessing_held,
                efficiency=efficiency_held,
                ore_skill=0,
            )
            if to_level is None:
                relative = Decimal("1")
            elif skill_id == SKILL_REPROCESSING:
                after = _rate(
                    reprocessing=to_level,
                    efficiency=efficiency_held,
                    ore_skill=0,
                )
                relative = after / now if now > 0 else Decimal("1")
            else:
                after = _rate(
                    reprocessing=reprocessing_held,
                    efficiency=to_level,
                    ore_skill=0,
                )
                relative = after / now if now > 0 else Decimal("1")
        else:
            rate = _rate(
                reprocessing=reprocessing_held,
                efficiency=efficiency_held,
                ore_skill=held,
            )
            rate_next = (
                _rate(
                    reprocessing=reprocessing_held,
                    efficiency=efficiency_held,
                    ore_skill=to_level,
                )
                if to_level is not None
                else rate
            )

        ahead = [s for s in queue if s.skill_id == skill_id and s.finished_level > held]
        queued_to = max(s.finished_level for s in ahead) if ahead else None
        finishes = (
            next(s.finish_date for s in ahead if s.finished_level == queued_to)
            if queued_to is not None
            else None
        )
        # A skill already trainable needs no walk — its prerequisites
        # gate the FIRST level only, so the column reads at held 0.
        unheld = (
            tuple(
                (prereq.name, prereq.level)
                for prereq in prereq_map.get(skill_id, ())
                if levels.get(prereq.skill_id, 0) < prereq.level
            )
            if held == 0
            else ()
        )
        rows.append(
            RefiningStepRow(
                skill_id=skill_id,
                name=names.get(skill_id, f"#{skill_id}"),
                held_level=held,
                to_level=to_level,
                rate=rate,
                rate_next=rate_next,
                relative_lift=relative,
                train_seconds_at_step=(
                    training_seconds(ranks.get(skill_id, 1.0), held, to_level)
                    if to_level is not None
                    else 0.0
                ),
                queued_to=queued_to,
                queue_finishes=finishes,
                prereqs=unheld,
            )
        )
    return rows
