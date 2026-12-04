"""M9 9c's wave scheduler (slice 1): when the assigned jobs install.

The time-placement twin of app/assignment.py's allocation engine (who
runs what): the scheduler places 9b's pinned assignments onto a
calendar — serial phases in v1 (the pickup's settled decision;
pipelining stays open until a chain shows wave boundaries, not BPO
copy queues, gating the schedule), install batches (waves) at window
boundaries, the 6h login window a plan parameter. Waves are COMPUTED
ON RENDER from the pinned assignments (the 2026-12-04 settle decision
— never snapshotted), so they stay consistent with live skills,
blueprints, and slot budgets as the synced world drifts; a Re-run
re-derives everything, assignments included.

Model (reference/timeline_model.py's executable spec, re-derived at
live inputs):

- Phases run serially, deepest first (ascending build order), and a
  phase's installs happen at window boundaries — a phase ending
  mid-window leaves a dead zone to the next grid point, because the
  next login is when the deliveries land and the next installs go in.
  A ZERO window is the continuous mode (short builds, the owner's
  2026-12-04 direction): no grid, installs go in the moment slots
  free — the placement advances job-completion to job-completion, no
  dead zones, and the wall time collapses to the actual work.
- Within a phase, each character installs from their own FIFO queue
  (the assignment order) as slots free: at every grid point they take
  queued jobs while their per-pool budget allows and the head job's
  blueprint job-lock allows (a formula's concurrent jobs cap at its
  blueprints held — the engine deals jobs = blueprints, so the dealt
  count IS the lock; the cap keeps hand-amended inputs honest).
  Completions free slots at their exact end times, not at boundaries.
- A wave is one grid point's install batch, numbered chronologically
  across the whole chain (the wave pager's W1..Wn).

Inputs are the assignment layer's output plus time facts; eligibility
is upstream (9b's skills + roster-flag filter — the never-silently-
assigned rule). Jobs with no slot pool or no slot budget never enter a
wave: they surface on the schedule, never silently dropped, and never
hang the placement loop. Purchased nodes don't install — the persisted
side filters them before scheduling (the plan page owns that state).

Per-job hours are the linear product (per-run facility time × runs ×
the character's skill multiplier) — the wave math is hour-scale; the
per-job second-rounding contract stays with planner.job_time_seconds.
The manufacturing time decomposition flag (live per-run observations
not closing against a single rig tier) stands: the scheduler consumes
chain_plan's node times whatever basis produced them.
"""

import json
import math
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .assignment import ACTIVITY_SLOT_POOLS, ACTIVITY_TIME_KEYS, ChainAllocation
from .facilities import effective_rig_percent
from .industry import (
    active_skill_levels,
    character_slots,
    recipe_headers,
)
from .models import BuildPlan, BuildPlanAssignment, BuildPlanNode
from .planner import (
    SDE_ACTIVITY_KEYS,
    job_time_seconds,
    skill_time_multiplier,
)

# The login window (plan parameter; the proof-outs and the recorded
# settle decision both used 6h).
WINDOW_HOURS = 6.0

# Time-math tolerance: a job ending exactly on a grid point frees its
# slot for that point, and a phase ending exactly on the grid starts
# the next phase there — no phantom dead zone from float dust.
_EPSILON = 1e-9


# --- Input and output shapes (pure past this line until the orchestrators) -----


@dataclass(frozen=True)
class SchedJob:
    """One job to place: its owner (a 9b assignment's dealt job), its
    node identity, and its duration in hours at the owner's skills.
    `job_lock` caps the node's concurrent jobs across every character
    (the blueprint job-lock; None = uncapped)."""

    character_id: int
    type_id: int
    phase: int
    activity_id: int
    runs: int
    hours: float
    name: str | None = None
    job_lock: int | None = None


@dataclass(frozen=True)
class InstallEntry:
    """One placed job: the wave it installed in (1-based, the wave
    pager's numbering) and both clock points in hours from chain
    start."""

    character_id: int
    type_id: int
    phase: int
    activity_id: int
    runs: int
    hours: float
    name: str | None
    wave: int
    install_hours: float
    end_hours: float


@dataclass(frozen=True)
class Wave:
    """One install batch: everything installed at one window boundary.
    `end_hours` is the latest end among the wave's jobs (the deliver-
    together readout)."""

    index: int
    phase: int
    install_hours: float
    end_hours: float
    jobs: tuple[InstallEntry, ...]


@dataclass(frozen=True)
class PhaseSpan:
    """One phase's calendar span — the wave bar's segment: start, end,
    job count, the phase's wave indices, and the segment's share of
    the chain end (dead-zone time belongs to no segment)."""

    phase: int
    start_hours: float
    end_hours: float
    jobs: int
    waves: tuple[int, ...]
    share: float


@dataclass(frozen=True)
class WaveSchedule:
    """The scheduler's output: serial phase spans, the chronological
    waves, each character's install list in install order (the
    install-next source — the surface picks the first unfinished
    batch), and the jobs that could not be placed."""

    window_hours: float
    phases: tuple[PhaseSpan, ...]
    waves: tuple[Wave, ...]
    install_lists: dict[int, tuple[InstallEntry, ...]]
    unscheduled: tuple[SchedJob, ...]
    end_hours: float


def _snap_up(hours: float, window: float) -> float:
    """The first window boundary at or after `hours` (installs happen
    at logins; a phase can't start mid-window). A zero window is the
    continuous mode — no grid, so nothing snaps."""
    if window <= 0:
        return max(0.0, hours)
    steps = max(0, math.ceil(hours / window - _EPSILON))
    return steps * window


def _pool_of(activity_id: int) -> str | None:
    return ACTIVITY_SLOT_POOLS.get(activity_id)


def _pool_busy(
    entries: Sequence[InstallEntry], tick: float, character_id: int, pool: str
) -> int:
    """One character's installed jobs in one slot pool still running at
    `tick` (a job ending exactly on the boundary is free)."""
    return sum(
        1
        for entry in entries
        if entry.end_hours > tick + _EPSILON
        and entry.character_id == character_id
        and _pool_of(entry.activity_id) == pool
    )


def _node_busy(entries: Sequence[InstallEntry], tick: float, type_id: int) -> int:
    """One node's installed jobs still running at `tick` — the blueprint
    job-lock's occupancy."""
    return sum(
        1
        for entry in entries
        if entry.end_hours > tick + _EPSILON and entry.type_id == type_id
    )


def schedule_waves(
    jobs: Sequence[SchedJob],
    *,
    ceilings: Mapping[int, Mapping[str, int]],
    window_hours: float = WINDOW_HOURS,
) -> WaveSchedule:
    """Place the jobs on the calendar: serial phases in ascending build
    order (v1), waves at window boundaries, per-character FIFO queues
    over the given slot budgets. `ceilings` maps character → slot pool
    → concurrent-job budget (app/industry.py's character_slots
    `available` — live occupancy subtracted). Jobs with no pool or no
    budget surface on `unscheduled`."""

    # Split off the unschedulable first: they never join a queue, so
    # the placement loop always makes progress on what remains.
    unscheduled: list[SchedJob] = []
    queues_by_phase: dict[int, dict[tuple[int, str], deque[SchedJob]]] = {}
    for job in jobs:
        pool = _pool_of(job.activity_id)
        budget = ceilings.get(job.character_id, {}).get(pool) if pool else None
        if pool is None or not budget or budget <= 0:
            unscheduled.append(job)
            continue
        phase_queues = queues_by_phase.setdefault(job.phase, {})
        phase_queues.setdefault((job.character_id, pool), deque()).append(job)

    waves: list[Wave] = []
    install_lists: dict[int, list[InstallEntry]] = {}
    phase_spans: list[PhaseSpan] = []
    clock = 0.0

    for phase in sorted(queues_by_phase):
        queues = queues_by_phase[phase]
        start = _snap_up(clock, window_hours)
        tick = start
        # Every placed entry, appended the moment it installs — the
        # occupancy counts read it live (a job occupies its slot and its
        # node's job-lock from the instant it goes in).
        placed: list[InstallEntry] = []
        phase_wave_indices: list[int] = []

        while queues:
            installed: list[InstallEntry] = []
            # Deterministic order: character id, then pool name; jobs
            # install in the dealt order within each queue.
            for key in sorted(queues):
                character_id, pool = key
                queue = queues[key]
                budget = ceilings[character_id][pool]
                while queue:
                    head = queue[0]
                    if _pool_busy(placed, tick, character_id, pool) >= budget:
                        break
                    if (
                        head.job_lock is not None
                        and _node_busy(placed, tick, head.type_id) >= head.job_lock
                    ):
                        break
                    job = queue.popleft()
                    entry = InstallEntry(
                        character_id=job.character_id,
                        type_id=job.type_id,
                        phase=job.phase,
                        activity_id=job.activity_id,
                        runs=job.runs,
                        hours=job.hours,
                        name=job.name,
                        wave=len(waves) + 1,
                        install_hours=tick,
                        end_hours=tick + job.hours,
                    )
                    installed.append(entry)
                    placed.append(entry)
                    install_lists.setdefault(job.character_id, []).append(entry)
                if not queue:
                    del queues[key]
            if installed:
                wave = Wave(
                    index=len(waves) + 1,
                    phase=phase,
                    install_hours=tick,
                    end_hours=max(entry.end_hours for entry in installed),
                    jobs=tuple(installed),
                )
                waves.append(wave)
                phase_wave_indices.append(wave.index)
            queues = {key: queue for key, queue in queues.items() if queue}
            if queues:
                if window_hours > 0:
                    tick += window_hours
                else:
                    # The continuous mode (the owner's 2026-12-04
                    # zero-window direction): no login grid, installs
                    # go in the moment slots free — advance to the next
                    # completion event instead of a window boundary. A
                    # remaining queue is always blocked by a running
                    # job (its pool budget or its node's job-lock), so
                    # a strictly later end always exists.
                    later = [
                        entry.end_hours
                        for entry in placed
                        if entry.end_hours > tick + _EPSILON
                    ]
                    if not later:
                        break
                    tick = min(later)

        phase_end = max((entry.end_hours for entry in placed), default=start)
        phase_spans.append(
            PhaseSpan(
                phase=phase,
                start_hours=start,
                end_hours=phase_end,
                jobs=len(placed),
                waves=tuple(phase_wave_indices),
                share=0.0,
            )
        )
        clock = phase_end

    end = clock
    spans = tuple(
        (
            replace(span, share=(span.end_hours - span.start_hours) / end)
            if end > 0
            else span
        )
        for span in phase_spans
    )
    return WaveSchedule(
        window_hours=window_hours,
        phases=spans,
        waves=tuple(waves),
        install_lists={
            character_id: tuple(entries)
            for character_id, entries in install_lists.items()
        },
        unscheduled=tuple(unscheduled),
        end_hours=end,
    )


# --- The calculated side: ChainAllocation → jobs → waves ------------------------


def allocation_jobs(
    allocation: ChainAllocation,
    *,
    per_run_seconds: Mapping[tuple[int, int], float],
    multipliers: Mapping[int, Mapping[str, float]],
) -> list[SchedJob]:
    """The calculated side's job list: every dealt job of 9b's splits
    with its duration — the node's un-skilled per-run facility time ×
    the run size × the character's skill multiplier at the node's
    activity. Reaction splits carry their dealt job count as the
    blueprint job-lock. Unassigned nodes surface on the allocation and
    never schedule here; a node without a time basis places at zero
    hours (visible in its wave, never silently dropped)."""

    jobs: list[SchedJob] = []
    for split in allocation.splits:
        if split.basis == "unassigned":
            continue
        per_run = per_run_seconds.get((split.type_id, split.phase), 0.0)
        lock = split.jobs if split.basis == "blueprints" else None
        for assignment in split.assignments:
            key = ACTIVITY_TIME_KEYS.get(split.activity_id, "manufacturing")
            multiplier = multipliers.get(assignment.character_id, {}).get(key, 1.0)
            for runs in assignment.run_sizes:
                jobs.append(
                    SchedJob(
                        character_id=assignment.character_id,
                        type_id=split.type_id,
                        phase=split.phase,
                        activity_id=split.activity_id,
                        runs=runs,
                        hours=per_run * runs * multiplier / 3600.0,
                        name=split.name,
                        job_lock=lock,
                    )
                )
    return jobs


async def schedule_chain(
    db: AsyncSession,
    *,
    plan,
    allocation: ChainAllocation,
    window_hours: float = WINDOW_HOURS,
) -> WaveSchedule:
    """The calculated side's orchestrator: the resolved chain's node
    times (NodeCalculation.per_run_seconds — un-skilled at the node's
    facility), the participants' live skill multipliers, and their live
    slot budgets (occupancy subtracted), placed by the pure core."""

    ids = [participant.character_id for participant in plan.participants]
    levels = await active_skill_levels(db, ids) if ids else {}
    keys = ("manufacturing", "reactions")
    multipliers = {
        character_id: {key: skill_time_multiplier(key, sheet) for key in keys}
        for character_id, sheet in levels.items()
    }
    slots = await character_slots(db, ids) if ids else {}
    ceilings = {
        character_id: {pool: budget.available for pool, budget in budgets.items()}
        for character_id, budgets in slots.items()
    }
    per_run = {
        (node.type_id, node.phase): node.calc.per_run_seconds
        for node in plan.chain.buildable_nodes
        if node.calc is not None
    }
    jobs = allocation_jobs(allocation, per_run_seconds=per_run, multipliers=multipliers)
    return schedule_waves(jobs, ceilings=ceilings, window_hours=window_hours)


# --- The persisted side: the rendered plan's pinned assignments -----------------


async def schedule_plan(
    db: AsyncSession,
    *,
    plan: BuildPlan,
    window_hours: float | None = None,
) -> WaveSchedule:
    """The rendered plan's waves, computed on render (the settle
    decision): the pinned assignments and node snapshots plus the
    participants' CURRENT skills and slot budgets. Per-run times
    re-derive from the SDE mirror and the export's pinned facility
    facts (registry edits never move a plan); purchased nodes drop out
    of the calendar — the plan page owns that state. The login window
    is the plan's own pinned parameter (migration 0026); the
    `window_hours` argument overrides it for what-if reads."""

    effective_window = (
        window_hours
        if window_hours is not None
        else (
            plan.window_hours
            if plan.window_hours is not None
            else WINDOW_HOURS
        )
    )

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
    assignments = (
        (
            await db.execute(
                select(BuildPlanAssignment).where(BuildPlanAssignment.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )
    by_node = {node.id: node for node in nodes}
    character_ids = sorted({row.character_id for row in assignments})
    levels = await active_skill_levels(db, character_ids) if character_ids else {}
    keys = ("manufacturing", "reactions")
    multipliers = {
        character_id: {key: skill_time_multiplier(key, sheet) for key in keys}
        for character_id, sheet in levels.items()
    }
    slots = await character_slots(db, character_ids) if character_ids else {}
    ceilings = {
        character_id: {pool: budget.available for pool, budget in budgets.items()}
        for character_id, budgets in slots.items()
    }

    # Per-run un-skilled facility time per node: the SDE duration at
    # the export's pinned facility, the node's pinned TE.
    facilities = json.loads(plan.facilities_json or "{}")
    headers = await recipe_headers(db, [node.type_id for node in nodes]) if nodes else {}
    per_run: dict[tuple[int, int], float] = {}
    for node in nodes:
        header = headers.get(node.type_id)
        activity_key = SDE_ACTIVITY_KEYS.get(node.activity_id, "manufacturing")
        pin = facilities.get(activity_key) or {}
        rig_te = effective_rig_percent(
            activity_key,
            "te",
            pin.get("te_rig") or "none",
            pin.get("security_class") or "",
        )
        per_run[(node.type_id, node.phase)] = (
            job_time_seconds(
                header.duration_seconds,
                1,
                te_percent=node.te,
                structure_type=pin.get("structure_type") or "station",
                activity_key=activity_key,
                rig_te_percent=rig_te,
            )
            if header is not None and header.duration_seconds
            else 0.0
        )

    jobs: list[SchedJob] = []
    for row in assignments:
        node = by_node.get(row.node_id)
        if node is None:
            continue  # a purchased node's assignments don't install
        activity_key = SDE_ACTIVITY_KEYS.get(node.activity_id, "manufacturing")
        multiplier = multipliers.get(row.character_id, {}).get(activity_key, 1.0)
        runs_at = per_run.get((node.type_id, node.phase), 0.0)
        lock = node.jobs if node.activity_id == 11 else None
        for runs in json.loads(row.run_sizes_json):
            jobs.append(
                SchedJob(
                    character_id=row.character_id,
                    type_id=node.type_id,
                    phase=node.phase,
                    activity_id=node.activity_id,
                    runs=runs,
                    hours=runs_at * runs * multiplier / 3600.0,
                    name=node.name,
                    job_lock=lock,
                )
            )
    return schedule_waves(jobs, ceilings=ceilings, window_hours=effective_window)
