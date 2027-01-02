"""M9 9c's wave scheduler (slice 1): when the assigned jobs install.

The time-placement twin of app/assignment.py's allocation engine (who
runs what): the scheduler places 9b's pinned assignments onto a
calendar — serial phases in v1 (the pickup's settled decision;
pipelining stays open until a chain shows wave boundaries, not BPO
copy queues, gating the schedule), install batches (waves) at window
boundaries, the 6h login window a plan parameter. Waves are DERIVED
LIVE from the pinned assignments, never snapshotted (the 2026-12-04
settle decision; its computed-on-render wording superseded 2026-12-15
by #329, finding 1): `schedule_plan` caches its WaveSchedule
process-wide keyed (plan, generation) — the plans tick bumps the
generation after its per-plan materialization (`refresh_plans_tick`,
app/plans.py), and plan-mutating routes drop their plan's entry
eagerly, so every consumer within a tick-generation (the detail render
and the tick's lifecycle pass) shares one computation against the
world the tick just materialized. Bounded staleness — one tick's
cadence — is exactly the freshness the settle decision protected: the
synced inputs (skills, blueprints, slot budgets) drift no faster than
the tick that re-materializes them, and a Re-run re-derives everything,
assignments included.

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
- The COPY track is the recorded exception to the grid (2026-12-10,
  #266's Slice B): copies install at lock/slot-RELEASE instants,
  off-grid, each landing its own is_copy wave or joining a build wave
  that shares the instant — research work is not delivery-coupled, so
  builds alone carry the window discipline. The truncation fix the
  same day closed the other #266 edge: the track waits out its
  releases instead of stranding the queue at a blocked pass. Copy
  JOBS batch (2026-12-11, the corrected mechanic: a copy job is job
  runs × runs per copy producing multiple BPCs): one node's
  same-size BPCs emit one job per BPO and per the ~30-day job
  ceiling — the wave count no longer reads as the BPC count.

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
from types import SimpleNamespace

from sqlalchemy import bindparam, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .assignment import ACTIVITY_SLOT_POOLS, ACTIVITY_TIME_KEYS, ChainAllocation
from .copyplan import INVENTION_DEADLINE_PHASE, CopyNodeInput, provision_copy
from .facilities import lab_te_percent
from .industry import (
    active_skill_levels,
    character_slots,
    necessary_nodes,
    product_families,
    reactor_families,
    recipe_headers,
    type_names,
)
from .models import (
    Blueprint,
    BuildPlan,
    BuildPlanAssignment,
    BuildPlanNode,
    Character,
)
from .planner import (
    SDE_ACTIVITY_KEYS,
    copy_time_seconds,
    job_time_seconds,
    pinned_family_factors,
    pinned_lab_te_percent,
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
    `job_lock` caps the concurrent jobs sharing `lock_type_id` — the
    BLUEPRINT type, the physical BPO item (owner-verified live
    2026-12-18, plan 3's finding: the same BPO served a manufacturing
    node's copies, its direct builds, and the invention-source copies
    under three different lock domains, placing all three
    concurrently — in-game one BPO runs one job). `lock_type_id`
    defaults to `type_id` at the lock check (reactions lock by their
    formula type); copy jobs and direct builds set it to the source
    blueprint so every track drawing on one original merges its
    queue. BPC-backed builds never lock — a BPC is a consumed input,
    not a shared original."""

    character_id: int
    type_id: int
    phase: int
    activity_id: int
    runs: int
    hours: float
    name: str | None = None
    job_lock: int | None = None
    lock_type_id: int | None = None
    # The owning plan (#277's group scheduler): None on the pure
    # core's own constructions; the member inputs tag every dealt job
    # so the fit page's surfaces can read a member's slice of the
    # merged schedule. The placement never keys on it.
    plan_id: int | None = None
    # The phase whose start waits out this job (the copy track's
    # gate): None means `phase` itself. The invention-source copies
    # carry INVENTION_DEADLINE_PHASE as their queue ordering but gate
    # the phase that consumes the invented BPCs (#420) — a slow copy
    # queue pushes the consuming builds, never the reverse.
    gate_phase: int | None = None
    # The tile head's icon (the live review's missing-icon find): the
    # invention copies' type_id is a BLUEPRINT type, and the image
    # server's plain /icon endpoint 400s on those — the tile carries
    # its own icon type (the T2 BPC being invented) and kind, and
    # every other tile defaults to its own type at "icon".
    icon_type_id: int | None = None
    icon_kind: str = "icon"
    # The copy jobs' in-game field entry (the owner's wording call,
    # 2026-12-18): "Job Runs" (the copies the job produces) and
    # "Runs Per Copy" (the runs each BPC carries) — the game's own
    # vocabulary, so the tile reads straight into the install dialog.
    # None on non-copy jobs.
    job_runs: int | None = None
    runs_per_copy: int | None = None
    # The BPC-backed build's BPC size (the copy provision's delivery,
    # the live run's BPC-vs-BPO legibility find 2026-12-18): a hybrid
    # node splits its runs between copied BPCs and direct BPO builds,
    # and both shapes used to read as "the BPO" on the wave tile —
    # the BPC job carries no lock (a BPC is a consumed input, not a
    # shared original), so the lock alone can't tell the surfaces
    # which blueprint the job runs against. Set only by the BPC build
    # builder; None on direct builds, copies, and everything else.
    bpc_runs: int | None = None
    # The pool-backed build's BPC size (rule 0, the owner's plan-9
    # find 2026-12-23): the job runs against an OWNED copy from the
    # BPC pool — never a copy wave's delivery. `bpc_runs` names the
    # copied delivery; this names the owned stock; both are never set
    # on one job.
    pool_runs: int | None = None


@dataclass(frozen=True)
class InstallEntry:
    """One placed job: the wave it installed in (1-based, the wave
    pager's numbering) and both clock points in hours from chain
    start. `lock_type_id` mirrors SchedJob's — the BPO lock domain."""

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
    lock_type_id: int | None = None
    gate_phase: int | None = None
    # The owning plan (#277's group scheduler) — carried from the
    # SchedJob so the fit page's surfaces read a member's slice.
    plan_id: int | None = None
    icon_type_id: int | None = None
    icon_kind: str = "icon"
    job_runs: int | None = None
    runs_per_copy: int | None = None
    bpc_runs: int | None = None
    pool_runs: int | None = None


@dataclass(frozen=True)
class Wave:
    """One install batch: everything installed at one window boundary.
    `end_hours` is the latest end among the wave's jobs (the deliver-
    together readout). `is_copy` marks a copy-track wave (9d): copy
    installs ride the earliest waves beside the build phases, so the
    phase spans exclude them (the bar is the serial build timeline;
    copies read through the pager and the lead-time readout)."""

    index: int
    phase: int
    install_hours: float
    end_hours: float
    jobs: tuple[InstallEntry, ...]
    is_copy: bool = False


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
    batch), the jobs that could not be placed, and — when the copy
    layer provisioned anything (9d) — the per-node provisions (the
    verdicts and BPC splits the copy readout renders)."""

    window_hours: float
    phases: tuple[PhaseSpan, ...]
    waves: tuple[Wave, ...]
    install_lists: dict[int, tuple[InstallEntry, ...]]
    unscheduled: tuple[SchedJob, ...]
    end_hours: float
    copies: tuple = ()
    inventions: tuple = ()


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


def _node_busy(
    entries: Sequence[InstallEntry],
    tick: float,
    lock_type_id: int,
) -> int:
    """The lock domain's installed jobs still running at `tick` — the
    blueprint job-lock's occupancy over the PHYSICAL BPO type: copy
    jobs and direct builds of one original share the queue (one BPO
    runs one job, whichever activity — the live plan-3 finding that
    retired the old scope separation)."""
    return sum(
        1
        for entry in entries
        if entry.end_hours > tick + _EPSILON
        and (entry.lock_type_id or entry.type_id) == lock_type_id
    )


def _place_copy_track(
    copy_jobs: Sequence[SchedJob],
    ceilings: Mapping[int, Mapping[str, int]],
) -> tuple[list[InstallEntry], list[SchedJob]]:
    """The concurrent copy track (9d): copy jobs run beside the build
    phases from hour 0 — research slots never contend with
    manufacturing or reaction pools, so copies monetize the dead zones
    before their consuming phases instead of extending the serial
    walk. One copy job per BPO at a time (the job-lock, scope
    "copy"); earliest-consuming-phase first; per-character FIFO like
    the build track. Placement is RELEASE-GRANULAR at every window
    value (Slice B, 2026-12-10, #266): a copy installs the moment its
    node's lock or its character's research slot frees, wherever that
    lands between login boundaries — copies are not delivery-coupled
    the way build installs are (the serial model of record: builds
    land at the boundaries), and the windowed pacing once strung a
    one-copy-per-window ladder past every build (plan 5's 86h wall
    over a 37h build, the #266 original). Blocked heads WAIT OUT
    their release (the same day's truncation fix); only a head
    nothing can ever release (a zero research budget is the recorded
    case) surfaces as unschedulable, never dropped."""

    ordered = sorted(
        copy_jobs, key=lambda job: (job.phase, job.type_id, -job.runs)
    )
    queues: dict[int, deque[SchedJob]] = {}
    for job in ordered:
        queues.setdefault(job.character_id, deque()).append(job)
    placed: list[InstallEntry] = []
    tick = 0.0
    while queues:
        installed: list[InstallEntry] = []
        for character_id in sorted(queues):
            queue = queues[character_id]
            budget = ceilings.get(character_id, {}).get("research")
            while queue:
                head = queue[0]
                if budget is None or budget <= 0:
                    break  # no research budget: never installs
                if _pool_busy(placed, tick, character_id, "research") >= budget:
                    break
                if (
                    head.job_lock is not None
                    and _node_busy(
                        placed,
                        tick,
                        head.lock_type_id or head.type_id,
                    )
                    >= head.job_lock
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
                    wave=0,  # the merge assigns the real wave number
                    install_hours=tick,
                    end_hours=tick + job.hours,
                    lock_type_id=job.lock_type_id,
                    gate_phase=job.gate_phase,
                    icon_type_id=job.icon_type_id,
                    icon_kind=job.icon_kind,
                    job_runs=job.job_runs,
                    runs_per_copy=job.runs_per_copy,
                    bpc_runs=job.bpc_runs,
                    pool_runs=job.pool_runs,
                    plan_id=job.plan_id,
                )
                installed.append(entry)
                placed.append(entry)
            if not queue:
                del queues[character_id]
        # Release-granular placement (Slice B, 2026-12-10, #266 —
        # built on the same day's truncation fix): every block has a
        # running job behind it (a node lock or an occupied research
        # slot) and that job's end is the release point, so the track
        # always advances to the earliest release, window or no
        # window — tick moves to min(running ends) each pass. An
        # empty pass with nothing still running anywhere is honestly
        # stuck (zero research budget is the recorded case): those
        # heads surface on `unscheduled`, never drop. Neither branch
        # can livelock — the tick strictly advances to a release.
        later = [
            entry.end_hours
            for entry in placed
            if entry.end_hours > tick + _EPSILON
        ]
        if not later:
            break  # nothing can release a block: surface the queues
        tick = min(later)
    unscheduled = [job for queue in queues.values() for job in queue]
    return placed, unscheduled


def schedule_waves(
    jobs: Sequence[SchedJob],
    *,
    ceilings: Mapping[int, Mapping[str, int]],
    window_hours: float = WINDOW_HOURS,
    copies: tuple = (),
    inventions: tuple = (),
) -> WaveSchedule:
    """Place the jobs on the calendar: serial phases in ascending build
    order (v1), waves at window boundaries, per-character FIFO queues
    over the given slot budgets. `ceilings` maps character → slot pool
    → concurrent-job budget (app/industry.py's character_slots
    `available` — live occupancy subtracted). Jobs with no pool or no
    budget surface on `unscheduled`. Copy jobs (activity 5) ride the
    CONCURRENT copy track from hour 0 (9d) — research slots beside the
    build phases, one copy job per BPO — and each build phase's start
    waits out the copies its nodes provisioned."""

    # The copy track places first: the build walk gates phase starts
    # on its consumer deadlines.
    copy_jobs = [job for job in jobs if job.activity_id == 5]
    build_jobs = [job for job in jobs if job.activity_id != 5]
    copy_entries: list[InstallEntry] = []
    unscheduled: list[SchedJob] = []
    copy_end: dict[int, float] = {}
    if copy_jobs:
        copy_entries, copy_leftover = _place_copy_track(copy_jobs, ceilings)
        unscheduled.extend(copy_leftover)
        for entry in copy_entries:
            gate = entry.gate_phase or entry.phase
            copy_end[gate] = max(
                copy_end.get(gate, 0.0), entry.end_hours
            )

    # Split off the unschedulable first: they never join a queue, so
    # the placement loop always makes progress on what remains.
    queues_by_phase: dict[int, dict[tuple[int, str], deque[SchedJob]]] = {}
    for job in build_jobs:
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
        # The phase waits out its nodes' copy queues (the BPCs must
        # exist before the builds install) — the copy track's end for
        # this phase, never earlier than the serial clock.
        start = _snap_up(max(clock, copy_end.get(phase, 0.0)), window_hours)
        tick = start
        # Every placed entry, appended the moment it installs — the
        # occupancy counts read it live (a job occupies its slot and its
        # node's job-lock from the instant it goes in). Seeded with the
        # copy track's entries: a direct build drawing on the same BPO
        # a copy is still running on waits it out — one physical
        # original, one queue, whichever track (the live plan-3
        # finding). The phase's OWN entries ride beside it: the span
        # reads those alone, never the seeded copies.
        placed: list[InstallEntry] = list(copy_entries)
        phase_entries: list[InstallEntry] = []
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
                        and _node_busy(
                            placed,
                            tick,
                            head.lock_type_id or head.type_id,
                        )
                        >= head.job_lock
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
                        lock_type_id=job.lock_type_id,
                        gate_phase=job.gate_phase,
                        icon_type_id=job.icon_type_id,
                        icon_kind=job.icon_kind,
                        job_runs=job.job_runs,
                        runs_per_copy=job.runs_per_copy,
                        bpc_runs=job.bpc_runs,
                        pool_runs=job.pool_runs,
                        plan_id=job.plan_id,
                    )
                    installed.append(entry)
                    placed.append(entry)
                    phase_entries.append(entry)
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

        phase_end = max(
            (entry.end_hours for entry in phase_entries), default=start
        )
        phase_spans.append(
            PhaseSpan(
                phase=phase,
                start_hours=start,
                end_hours=phase_end,
                jobs=len(phase_entries),
                waves=tuple(phase_wave_indices),
                share=0.0,
            )
        )
        clock = phase_end

    # Merge the copy track's installs into the wave list: copies
    # sharing a build wave's install point join it (the recorded
    # vocabulary — wave 1 is fuel-block jobs AND the copy jobs for
    # later phases); copies at points no build wave uses become their
    # own waves, chronologically interleaved. Copy waves carry the
    # consuming phase for the pager's label but never join a phase
    # span (the bar is the serial build timeline).
    records: list[list] = [
        [wave.install_hours, wave.phase, list(wave.jobs), False]
        for wave in waves
    ]
    copy_by_tick: dict[float, list[InstallEntry]] = {}
    for entry in copy_entries:
        copy_by_tick.setdefault(entry.install_hours, []).append(entry)
    for tick_value, riders in copy_by_tick.items():
        host = next(
            (record for record in records if record[0] == tick_value), None
        )
        if host is not None:
            host[2].extend(riders)
        else:
            records.append([tick_value, riders[0].phase, list(riders), True])
    records.sort(key=lambda record: (record[0], record[3]))

    final_waves: list[Wave] = []
    for index, (tick_value, phase, entries, is_copy) in enumerate(
        records, start=1
    ):
        fixed = [replace(entry, wave=index) for entry in entries]
        final_waves.append(
            Wave(
                index=index,
                phase=phase,
                install_hours=tick_value,
                end_hours=max(entry.end_hours for entry in fixed),
                jobs=tuple(fixed),
                is_copy=is_copy,
            )
        )

    # The install lists rebuild from the final waves (the copies are
    # installs too — the install-next source counts them, in wave
    # order per character); the phase spans re-read the renumbered
    # build-wave indices (copy waves excluded).
    install_lists = {}
    for wave in final_waves:
        for entry in wave.jobs:
            install_lists.setdefault(entry.character_id, []).append(entry)
    span_waves: dict[int, list[int]] = {}
    for wave in final_waves:
        if not wave.is_copy:
            span_waves.setdefault(wave.phase, []).append(wave.index)
    spans = tuple(
        replace(span, waves=tuple(span_waves.get(span.phase, ())))
        for span in phase_spans
    )

    end = max((wave.end_hours for wave in final_waves), default=clock)
    spans = tuple(
        (
            replace(span, share=(span.end_hours - span.start_hours) / end)
            if end > 0
            else span
        )
        for span in spans
    )
    return WaveSchedule(
        window_hours=window_hours,
        phases=spans,
        waves=tuple(final_waves),
        install_lists={
            character_id: tuple(entries)
            for character_id, entries in install_lists.items()
        },
        unscheduled=tuple(unscheduled),
        end_hours=end,
        copies=copies,
        inventions=inventions,
    )


# --- The copy layer's job builders and the two-pass helper (9d) ------------------


# The in-game copy-job ceiling lives in copyplan (the copy-planning
# home); re-exported for the builders' tests.
from .copyplan import COPY_JOB_MAX_HOURS  # noqa: E402


def _split_members(members: list, parts: int) -> list[list]:
    """Even chunks of a runs-per-copy class, the remainder riding the
    earlier chunks (contiguous in provision order, so each chunk
    keeps its lead member's character association)."""
    parts = max(1, min(parts, len(members)))
    base, extra = divmod(len(members), parts)
    chunks: list[list] = []
    idx = 0
    for p in range(parts):
        count = base + (1 if p < extra else 0)
        chunks.append(members[idx : idx + count])
        idx += count
    return chunks


def _batched_copy_jobs(
    members: list[tuple[int, int, float]],
    job_fields,
) -> tuple[list[SchedJob], int, int]:
    """One node's same-size BPCs as BATCHED copy jobs — the corrected
    mechanic (owner-verified live, 2026-12-11): a copy job takes two
    inputs, job runs × runs per copy, and produces job_runs ÷
    runs_per_copy SEPARATE BPCs. The old model built one copy job
    per BPC; the game installs one batched job whose BPO time is the
    class's total runs (split-invariant, as ever). `members` are
    (character, runs, hours) per BPC in provision order; the class
    partitions across at most its BPOs (each job locks one BPO) and
    again at the ~30-day job ceiling, each chunk riding its lead
    member's character. Returns (jobs, cap_split_count,
    bpos_for_cap): the extra jobs the ceiling forced, and the
    minimum BPO count at which the whole class fits under the cap —
    the provision's more-BPOs call-out."""
    jobs: list[SchedJob] = []
    splits = 0
    class_hours = sum(member_hours for _, _, member_hours in members)
    bpos_for_cap = 0
    if class_hours > COPY_JOB_MAX_HOURS:
        bpos_for_cap = math.ceil(class_hours / COPY_JOB_MAX_HOURS)
    for chunk in _split_members(members, job_fields[0]):
        hours = sum(member_hours for _, _, member_hours in chunk)
        cap_splits = max(1, math.ceil(hours / COPY_JOB_MAX_HOURS))
        splits += cap_splits - 1
        for sub in _split_members(chunk, cap_splits):
            runs_per_copy = sub[0][1]
            jobs.append(
                SchedJob(
                    character_id=sub[0][0],
                    type_id=job_fields[1],
                    phase=job_fields[2],
                    activity_id=5,
                    runs=runs_per_copy * len(sub),
                    hours=sum(member_hours for _, _, member_hours in sub),
                    name=job_fields[3],
                    job_lock=job_fields[4],
                    lock_type_id=job_fields[5],
                    job_runs=len(sub),
                    runs_per_copy=runs_per_copy,
                )
            )
    return jobs, splits, bpos_for_cap


def _copy_sched_jobs(node, provision) -> tuple[list[SchedJob], object]:
    """The copy jobs a provision implies, and the provision carrying
    the job-cap account: the BPC set BATCHED into one job per
    runs-per-copy class, per BPO, and per the ~30-day job ceiling
    (the corrected mechanic — the old shape was one copy job per
    BPC, one wave each; a batched job produces all its BPCs at
    completion, and the consumer gates already wait for the whole
    queue, so nothing downstream changes). The BPC SHAPE stays one
    per dealt build job (the consuming parallelism); only the copy
    jobs collapse. Activity 5 on the research pool, locking the BPOs
    in the shared "copy" scope. Returns (jobs, provision) — the
    provision replaced with job_cap_splits / bpos_for_cap filled."""
    name = f"Copy — {node.name or f'#{node.type_id}'} (builds)"
    lock = node.bpos if node.bpos > 0 else None
    fields = (
        max(1, node.bpos),
        node.type_id,
        node.phase,
        name,
        lock,
        node.blueprint_type_id,
    )
    classes: dict[int, list[tuple[int, int, float]]] = {}
    for character, runs in provision.bpcs:
        classes.setdefault(runs, []).append(
            (character, runs, runs * node.copy_per_run.get(character, 0.0))
        )
    jobs: list[SchedJob] = []
    splits = 0
    bpos_for_cap = 0
    for _runs, members in classes.items():
        class_jobs, class_splits, class_bpos = _batched_copy_jobs(members, fields)
        jobs.extend(class_jobs)
        splits += class_splits
        bpos_for_cap = max(bpos_for_cap, class_bpos)
    if splits or bpos_for_cap:
        provision = replace(
            provision, job_cap_splits=splits, bpos_for_cap=bpos_for_cap
        )
    return jobs, provision


def _bpc_sched_jobs(node, provision) -> list[SchedJob]:
    """The BPC-backed build jobs: the dealt jobs inside the copy
    budget, activity 1, unlocked (each BPC is its own blueprint — the
    provision's BPC count IS the parallelism). Rule 0 adds the
    pool-backed twin: `pool_bpcs` run against OWNED copies — the
    same unlocked shape, `pool_runs` naming the provenance the tiles
    read (never a copy wave's delivery)."""
    jobs = [
        SchedJob(
            character_id=character,
            type_id=node.type_id,
            phase=node.phase,
            activity_id=1,
            runs=runs,
            hours=runs * node.build_per_run.get(character, 0.0),
            name=node.name,
            bpc_runs=runs,
        )
        for character, runs in provision.bpcs
    ]
    jobs.extend(
        SchedJob(
            character_id=character,
            type_id=node.type_id,
            phase=node.phase,
            activity_id=1,
            runs=runs,
            hours=runs * node.build_per_run.get(character, 0.0),
            name=node.name,
            pool_runs=runs,
        )
        for character, runs in provision.pool_bpcs
    )
    return jobs


def _direct_sched_jobs(node, provision) -> list[SchedJob]:
    """The direct-build jobs: the dealt jobs past the copy budget,
    activity 1, locking the BPOs (one direct job per BPO at a time —
    scope "direct", the hybrid rule's per-hour arithmetic).

    The dealt split assumed slot parallelism the BPO lock forbids:
    with one original, N dealt jobs serialize one per window (the
    35-wave tail the owner's 2026-12-08 review caught — the
    parallelism was never real). The direct runs MERGE to the BPO
    ceiling: at most min(dealt jobs, BPOs) jobs, never fewer than
    ceil(runs / max production limit) — the mpl is an in-game ceiling
    that genuinely forces splits — each job up to the mpl, on the
    fastest dealt characters first (distinct, round-robin). A
    single-BPO node reads as one job, one wave."""
    if not provision.direct:
        return []
    bpos = max(1, node.bpos)
    total = sum(runs for _character, runs in provision.direct)
    cap = node.mpl if node.mpl and node.mpl > 0 else total
    job_count = max(
        -(-total // cap),  # ceil(total / cap) — the mpl floor
        min(len(provision.direct), bpos),  # the BPO parallelism ceiling
    )
    characters = sorted(
        {character for character, _runs in provision.direct},
        key=lambda character: (
            node.build_per_run.get(character, float("inf")),
            character,
        ),
    )
    merged: list[tuple[int, int]] = []
    remaining = total
    base = total // job_count
    for index in range(job_count):
        # Even split with the remainder spread over the earlier jobs,
        # clamped at the mpl.
        share = base + (1 if index < total % job_count else 0)
        size = min(cap, remaining if index == job_count - 1 else share)
        if size <= 0:
            break
        merged.append((characters[index % len(characters)], size))
        remaining -= size
    return [
        SchedJob(
            character_id=character,
            type_id=node.type_id,
            phase=node.phase,
            activity_id=1,
            runs=runs,
            hours=runs * node.build_per_run.get(character, 0.0),
            name=node.name,
            job_lock=node.bpos if node.bpos > 0 else None,
            lock_type_id=node.blueprint_type_id,
        )
        for character, runs in merged
    ]


def _provisioned_jobs(
    copyable: Sequence,
    phase_starts: Mapping[int, float],
    pools: Mapping[int, tuple[int, ...]] | None = None,
) -> tuple[list, list]:
    """The two-pass helper's second half: provision every copyable
    node against the pass-one phase starts (the dead zones), and
    build its adjusted job list — copy jobs + BPC-backed builds +
    locked direct builds. Returns (provisions, jobs).

    `pools` is rule 0's input: the owned-BPC capacities per blueprint
    type, already netted of the invention overlays' claims (the
    shared-source case). The per-TYPE allocation walk lives here: a
    recurring type's nodes draw the ledger in PHASE order (the
    earliest phase builds first and consumes the copies first),
    each node's provision reporting `pool_leftover` as the ledger's
    remainder — whole BPCs are spent, partially consumed ones bank
    their residual. Deterministic: phase order, then type id."""

    ledger: dict[int, tuple[int, ...]] = dict(pools or {})
    provisions = []
    jobs: list[SchedJob] = []
    for node in sorted(
        copyable, key=lambda entry: (entry.phase, entry.blueprint_type_id)
    ):
        input = CopyNodeInput(
            type_id=node.type_id,
            blueprint_type_id=node.blueprint_type_id,
            phase=node.phase,
            name=node.name,
            runs=node.runs,
            max_production_limit=node.mpl,
            copy_mpl=getattr(node, "copy_mpl", None),
            bpos=node.bpos,
            dead_zone_hours=phase_starts.get(node.phase, 0.0),
            dealt=node.dealt,
            copy_per_run=node.copy_per_run,
            build_per_run=node.build_per_run,
            pool_capacities=ledger.get(node.blueprint_type_id, ()),
        )
        provision = provision_copy(input)
        ledger[node.blueprint_type_id] = provision.pool_leftover
        copy_jobs, provision = _copy_sched_jobs(node, provision)
        provisions.append(provision)
        jobs.extend(copy_jobs)
        jobs.extend(_bpc_sched_jobs(node, provision))
        jobs.extend(_direct_sched_jobs(node, provision))
    return provisions, jobs


async def _claimed_container_ids(
    db: AsyncSession,
    exclude_plan_id: int | None,
    exclude_plan_ids: set[int] | None = None,
) -> set[int]:
    """#212's exclusivity, extended to the BPC pools (the owner's
    2026-12-20 live find): the containers other LIVE plans claim —
    blueprints sitting in them read as not-this-plan's pool.
    `exclude_plan_ids` (#277's group scheduler) widens the exclusion
    to a set — the union read keeps the group's own claims visible to
    the group. Local import: plans imports this module (the
    established cycle-break, the _load_overlays pattern)."""
    from .plans import container_claims

    return set(
        (
            await container_claims(
                db,
                exclude_plan_id=exclude_plan_id,
                exclude_plan_ids=exclude_plan_ids,
            )
        ).keys()
    )


async def _original_counts(
    db: AsyncSession,
    blueprint_type_ids: Sequence[int],
    corporation_id: int | None,
    character_ids: Sequence[int],
    *,
    exclude_plan_id: int | None = None,
    exclude_plan_ids: set[int] | None = None,
) -> dict[int, int]:
    """Originals held per blueprint type (the copy sources — a BPC
    cannot copy), over the plan's corporation and participants (the
    suggest_allocation owner scope), minus another live plan's claimed
    containers (#212's exclusivity). `exclude_plan_ids` widens the
    exclusion to a set — #277's group scheduler keeps the group's own
    claims visible to the group."""
    if not blueprint_type_ids:
        return {}
    owners: list[tuple[str, int]] = []
    if corporation_id is not None:
        owners.append(("corporation", corporation_id))
    owners.extend(("character", cid) for cid in character_ids)
    conditions = [
        (Blueprint.owner_type == owner_type) & (Blueprint.owner_id == owner_id)
        for owner_type, owner_id in owners
    ]
    claimed = await _claimed_container_ids(
        db, exclude_plan_id, exclude_plan_ids
    )
    rows = (
        await db.execute(
            select(Blueprint.type_id, func.count())
            .where(
                Blueprint.type_id.in_(list(blueprint_type_ids)),
                Blueprint.runs == -1,
                or_(*conditions),
                *(
                    [Blueprint.location_id.not_in(claimed)]
                    if claimed
                    else []
                ),
            )
            .group_by(Blueprint.type_id)
        )
    ).all()
    return {type_id: count for type_id, count in rows}


async def _source_copy_facts(
    db: AsyncSession, source_type_ids: Sequence[int]
) -> dict[int, tuple[int | None, int | None]]:
    """Per source blueprint type: the SDE copy duration and the
    maxProductionLimit (how many runs one copy job can put on a BPC —
    the BPC merge's cap, #418), raw — the source is a blueprint type,
    not a buildable product, so recipe_headers cannot key it. Serves
    both the invention-source demands and the copyable nodes'
    provisions; a type with no copy activity keys nothing."""

    if not source_type_ids:
        return {}
    rows = (
        await db.execute(
            text(
                "SELECT a.typeID, a.time, b.maxProductionLimit"
                " FROM sde_industryActivity a"
                " LEFT JOIN sde_industryBlueprints b ON b.typeID = a.typeID"
                " WHERE a.activityID = 5 AND a.typeID IN :ids"
            ).bindparams(bindparam("ids", expanding=True)),
            {"ids": list(source_type_ids)},
        )
    ).all()
    return {type_id: (a5, mpl) for type_id, a5, mpl in rows}


async def _bpc_pool_runs(
    db: AsyncSession,
    blueprint_type_ids: Sequence[int],
    corporation_id: int | None,
    character_ids: Sequence[int],
    *,
    exclude_plan_id: int | None = None,
    exclude_plan_ids: set[int] | None = None,
) -> dict[int, int]:
    """Owned BPC RUNS per blueprint type (the invention sources'
    measured inventory — the Rage chain's 98-of-100 pool), over the
    plan's corporation and participants, minus another live plan's
    claimed containers (#212's exclusivity — the claim is the
    allocation). `exclude_plan_ids` widens the exclusion to a set
    (#277's group scheduler)."""

    if not blueprint_type_ids:
        return {}
    owners: list[tuple[str, int]] = []
    if corporation_id is not None:
        owners.append(("corporation", corporation_id))
    owners.extend(("character", cid) for cid in character_ids)
    conditions = [
        (Blueprint.owner_type == owner_type) & (Blueprint.owner_id == owner_id)
        for owner_type, owner_id in owners
    ]
    claimed = await _claimed_container_ids(
        db, exclude_plan_id, exclude_plan_ids
    )
    rows = (
        await db.execute(
            select(Blueprint.type_id, func.sum(Blueprint.runs))
            .where(
                Blueprint.type_id.in_(list(blueprint_type_ids)),
                Blueprint.runs >= 1,
                or_(*conditions),
                *(
                    [Blueprint.location_id.not_in(claimed)]
                    if claimed
                    else []
                ),
            )
            .group_by(Blueprint.type_id)
        )
    ).all()
    return {type_id: total or 0 for type_id, total in rows}


async def _bpc_pool_capacities(
    db: AsyncSession,
    blueprint_type_ids: Sequence[int],
    corporation_id: int | None,
    character_ids: Sequence[int],
    *,
    exclude_plan_id: int | None = None,
    exclude_plan_ids: set[int] | None = None,
) -> dict[int, tuple[int, ...]]:
    """The owned-BPC pool's SHAPES (rule 0's input, the manufacturing
    twin of `_bpc_pool_runs`): runs per owned copy per blueprint
    type, largest first — the same owner scope and #212 claim
    exclusivity the invention sources' run-sum read uses, kept as the
    physical list so the pool-backed build jobs can size against the
    copies that actually exist (a 10-run demand meets a 10-run BPC,
    never a sum of 1-run fragments). `exclude_plan_ids` widens the
    exclusion to a set (#277's group scheduler)."""

    if not blueprint_type_ids:
        return {}
    owners: list[tuple[str, int]] = []
    if corporation_id is not None:
        owners.append(("corporation", corporation_id))
    owners.extend(("character", cid) for cid in character_ids)
    conditions = [
        (Blueprint.owner_type == owner_type) & (Blueprint.owner_id == owner_id)
        for owner_type, owner_id in owners
    ]
    claimed = await _claimed_container_ids(
        db, exclude_plan_id, exclude_plan_ids
    )
    rows = (
        await db.execute(
            select(Blueprint.type_id, Blueprint.runs)
            .where(
                Blueprint.type_id.in_(list(blueprint_type_ids)),
                Blueprint.runs >= 1,
                or_(*conditions),
                *(
                    [Blueprint.location_id.not_in(claimed)]
                    if claimed
                    else []
                ),
            )
            .order_by(Blueprint.type_id, Blueprint.runs.desc())
        )
    ).all()
    capacities: dict[int, list[int]] = {}
    for type_id, runs in rows:
        capacities.setdefault(type_id, []).append(runs or 0)
    return {type_id: tuple(runs) for type_id, runs in capacities.items()}


def _pool_netted_of_invention(
    capacities: Mapping[int, tuple[int, ...]],
    demands: Sequence,
) -> dict[int, tuple[int, ...]]:
    """Rule 0's shared-type guard: the invention overlays' claims
    burn out of the manufacturing pool BEFORE the copy layer nets.
    A blueprint type can serve both destinations (the live plan-3
    shape: one BPO feeding a manufacturing node's copies AND an
    overlay's source copies), and both read the same owned-BPC pool
    — the invention program draws FIRST (its demands' own netting
    already claims the pool up to their attempt ceiling), so the
    manufacturing netting sees the remainder. The burn walks the
    capacities SMALLEST FIRST — an invention attempt consumes one
    run from any copy, so the 1-run BPCs are its natural fodder and
    the large copies stay whole for build jobs sized by capacity.
    Pure: the demands carry their own pool_runs and (ceiling) attempts."""

    if not demands:
        return dict(capacities)
    claims: dict[int, int] = {}
    for demand in demands:
        source = getattr(demand, "source_type_id", None)
        if source is None:
            continue
        draw = min(
            getattr(demand, "pool_runs", 0) or 0,
            getattr(demand, "attempts", 0) or 0,
        )
        if draw > 0:
            claims[source] = claims.get(source, 0) + draw
    netted: dict[int, tuple[int, ...]] = {}
    for type_id, shapes in capacities.items():
        claim = min(claims.get(type_id, 0), sum(shapes))
        if claim <= 0:
            netted[type_id] = tuple(shapes)
            continue
        remaining_claim = claim
        kept: list[int] = []
        for capacity in sorted(shapes):  # smallest first — invention fodder
            if remaining_claim <= 0:
                kept.append(capacity)
                continue
            burn = min(capacity, remaining_claim)
            remaining_claim -= burn
            if capacity - burn > 0:
                kept.append(capacity - burn)
        netted[type_id] = tuple(sorted(kept, reverse=True))
    return netted


def _invention_copy_jobs(
    demands: Sequence,
    *,
    facts: Mapping[int, tuple[int | None, int | None]],
    bpos: Mapping[int, int],
    copy_structure: str,
    levels: Mapping[int, Mapping[int, int]],
    ceilings: Mapping[int, Mapping[str, int]],
    names: Mapping[int, str],
    lab_rig_te_percent: float = 0.0,
) -> tuple[list[SchedJob], list]:
    """The invention copies as schedulable jobs: the demand's BPCs
    BATCHED into one job per runs-per-copy class, per BPO, and per
    the ~30-day job ceiling (the corrected mechanics — owner-verified
    live 2026-12-11: a copy job is job runs × runs per copy producing
    multiple BPCs; the old one-job-per-BPC shape strung the
    one-copy-per-window ladder of #266's original report), riding the
    CONCURRENT copy track ungated (the INVENTION_DEADLINE_PHASE
    sentinel sorts after every gated copy — deadline-first on a
    shared BPO), distributed round-robin over the participants with
    free research budgets at the JOB level (a batched job rides one
    copier; invention has no assignment to ride — the attempts are
    the owner's in-game installs), locking the source BPOs in the
    shared "copy" scope so a blueprint feeding both destinations
    merges its queue (the Panther case). #450: the copy facility's
    lab-family rig TE threads through to copy_time_seconds's rig
    term."""

    copiers = sorted(
        character
        for character, budgets in ceilings.items()
        if budgets.get("research", 0) > 0
    )
    if not copiers:
        return [], list(demands)
    jobs: list[SchedJob] = []
    cap_account: dict = {}
    for index, demand in enumerate(demands):
        if demand.copy_runs <= 0 or not demand.bpcs:
            continue
        # #450: only the SDE copy duration keys here — the licensed-keyed
        # model has no mpl term (the mpl stays the BPC-merge cap the
        # demand's sizing already applied).
        a5 = (facts.get(demand.source_type_id) or (None, None))[0]
        if not a5:
            continue  # no copy activity: the pool or purchases carry it
        source_name = names.get(demand.source_type_id) or demand.source_name
        lock = bpos.get(demand.source_type_id) or None
        classes: dict[int, list[int]] = {}
        for runs in demand.bpcs:
            classes.setdefault(runs, []).append(runs)
        emitted = 0
        demand_splits = 0
        demand_bpos_for_cap = 0
        for runs, members in sorted(classes.items()):
            class_hours = 0.0
            for sub in _split_members(members, max(1, lock or 1)):
                # One copier per batched job, round-robin at the job
                # level over the class's jobs.
                character = copiers[(index + emitted) % len(copiers)]
                multiplier = skill_time_multiplier(
                    "copying", levels.get(character, {})
                )
                chunk_hours = (
                    copy_time_seconds(
                        a5,
                        runs * len(sub),
                        structure_type=copy_structure,
                        skill_multiplier=multiplier,
                        lab_rig_te_percent=lab_rig_te_percent,
                    )
                    / 3600.0
                )
                class_hours += chunk_hours
                # The ~30-day job ceiling: bigger batches split, each
                # split riding the same copier and BPO queue.
                cap_parts = max(
                    1, math.ceil(chunk_hours / COPY_JOB_MAX_HOURS)
                )
                demand_splits += cap_parts - 1
                for final_sub in _split_members(sub, cap_parts):
                    emitted += 1
                    total_runs = runs * len(final_sub)
                    hours = (
                        copy_time_seconds(
                            a5,
                            total_runs,
                            structure_type=copy_structure,
                            skill_multiplier=multiplier,
                            lab_rig_te_percent=lab_rig_te_percent,
                        )
                        / 3600.0
                    )
                    jobs.append(
                        SchedJob(
                            character_id=character,
                            type_id=demand.source_type_id,
                            phase=INVENTION_DEADLINE_PHASE,
                            activity_id=5,
                            runs=total_runs,
                            hours=hours,
                            name=f"Copy — {source_name} (invention)",
                            job_lock=lock,
                            lock_type_id=demand.source_type_id,
                            gate_phase=demand.gate_phase,
                            icon_type_id=demand.blueprint_type_id,
                            icon_kind="bpc",
                            job_runs=len(final_sub),
                            runs_per_copy=runs,
                        )
                    )
            if class_hours > COPY_JOB_MAX_HOURS:
                demand_bpos_for_cap = max(
                    demand_bpos_for_cap,
                    math.ceil(class_hours / COPY_JOB_MAX_HOURS),
                )
        cap_account[demand.source_type_id] = (demand_splits, demand_bpos_for_cap)
    # The filled demands (the lead-time readout): each demand's total
    # copy seconds from the jobs it produced, with the job-cap
    # account (the more-BPOs call-out reads the same fields the
    # provisions carry).
    totals: dict[int, int] = {}
    for demand in demands:
        totals[demand.source_type_id] = 0
    for job in jobs:
        totals[job.type_id] = totals.get(job.type_id, 0) + int(
            job.hours * 3600
        )
    filled = []
    for demand in demands:
        splits, bpos_for_cap = cap_account.get(demand.source_type_id, (0, 0))
        filled.append(
            replace(
                demand,
                copy_seconds_total=totals.get(demand.source_type_id, 0),
                job_cap_splits=splits,
                bpos_for_cap=bpos_for_cap,
            )
        )
    return jobs, filled


async def _invention_demands(
    db: AsyncSession,
    overlays: Mapping[int, object],
    *,
    corporation_id: int | None,
    participant_ids: Sequence[int],
    ceilings: Mapping[int, Mapping[str, int]],
    consuming_phases: Mapping[int, int] | None = None,
    exclude_plan_id: int | None = None,
    exclude_plan_ids: set[int] | None = None,
) -> tuple[
    list,
    dict[int, tuple[int | None, int | None]],
    dict[int, int],
    dict[int, str],
]:
    """The invention-source demands for a plan's overlays: the netting
    read (owned BPC runs against each overlay's attempt budget), the
    M8 sizing (the slot pool = the participants' free research
    budgets), and the shared reads the job builder needs (source
    facts, BPO counts, type names). `consuming_phases` maps an
    invented blueprint type to the phase whose builds consume its
    BPCs — the copy jobs' gate (#420). `exclude_plan_id` scopes
    #212's exclusivity: another live plan's claimed containers hold
    nothing for this plan's pools."""

    from .copyplan import invention_copy_demand

    source_ids = sorted(
        {overlay.source.source_type_id for overlay in overlays.values()}
    )
    if not source_ids:
        return [], {}, {}, {}
    # Local import: the factor lives beside the loop that owns the
    # budget (the cycle break, the bpo_ladder pattern — #417's branch
    # moves it to the invention module; the re-export keeps this
    # import stable either way).
    from .invention_loop import INVENTION_BUDGET_FACTOR
    facts = await _source_copy_facts(db, source_ids)
    pool = await _bpc_pool_runs(
        db, source_ids, corporation_id, participant_ids,
        exclude_plan_id=exclude_plan_id,
        exclude_plan_ids=exclude_plan_ids,
    )
    bpos = await _original_counts(
        db, source_ids, corporation_id, participant_ids,
        exclude_plan_id=exclude_plan_id,
        exclude_plan_ids=exclude_plan_ids,
    )
    names = await type_names(db, source_ids + sorted(overlays))
    slot_pool = sum(
        budgets.get("research", 0) for budgets in ceilings.values()
    )
    demands = []
    for bp_type_id in sorted(overlays):
        overlay = overlays[bp_type_id]
        source = overlay.source.source_type_id
        _a5, mpl = facts.get(source, (None, None))
        # The copy demand sizes at the CEILING (#411's doctrine, the
        # BPC analog): the loop's own budget bounds every re-arm, and
        # the re-arm's attempts draw BPC-runs the batch-1 provisioning
        # never copied — the owner stalled copying manually mid-run
        # (the live plan-3 stress path). Provisioning the worst case
        # once costs one batched copy job; the surplus BPC runs bank
        # for the future, exactly like the unconsumed datacores.
        demands.append(
            invention_copy_demand(
                source_type_id=source,
                source_name=names.get(source, f"#{source}"),
                blueprint_type_id=bp_type_id,
                blueprint_name=names.get(bp_type_id, f"#{bp_type_id}"),
                attempts=overlay.attempts * INVENTION_BUDGET_FACTOR,
                pool_runs=pool.get(source, 0),
                slot_pool=slot_pool,
                max_production_limit=mpl,
                gate_phase=(consuming_phases or {}).get(
                    bp_type_id, INVENTION_DEADLINE_PHASE
                ),
            )
        )
    return demands, facts, bpos, names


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
    activity. Blueprint-bound splits (reactions, copy-bound
    manufacturing) carry their concurrency cap as the blueprint
    job-lock. Unassigned nodes surface on the allocation and
    never schedule here; a node without a time basis places at zero
    hours (visible in its wave, never silently dropped)."""

    jobs: list[SchedJob] = []
    for split in allocation.splits:
        if split.basis == "unassigned":
            continue
        per_run = per_run_seconds.get((split.type_id, split.phase), 0.0)
        # The blueprint job-lock: the split's own concurrency cap (the
        # distinct blueprints — copy-bound splits state it separately
        # from the job count, issue #219's shortfall remainder).
        lock = split.lock if split.basis == "blueprints" else None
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
    exclude_plan_id: int | None = None,
) -> WaveSchedule:
    """The calculated side's orchestrator: the resolved chain's node
    times (NodeCalculation.per_run_seconds — un-skilled at the node's
    facility), the participants' live skill multipliers, and their live
    slot budgets (occupancy subtracted), placed by the pure core. The
    copy layer (9d) provisions against the deal: manufacturing nodes
    with a held original run the copy-vs-direct rule two-pass — pass
    one places the build-only calendar (the dead zones), the provision
    reads it, pass two places build + copy jobs together.
    `exclude_plan_id` scopes #212's exclusivity for the pools (the
    fork's origin keeps its own claims visible — the same read
    chain_plan's pool filter uses)."""

    ids = [participant.character_id for participant in plan.participants]
    levels = await active_skill_levels(db, ids) if ids else {}
    keys = ("manufacturing", "reactions", "copying")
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

    # The copy layer: manufacturing nodes with a held original and a
    # copy duration, whose split carries a deal. Originals read from
    # the synced table over the main's corporation and the pool.
    # Rule 0 rides the same read pass: the owned-BPC pool nets each
    # candidate's copy demand (the invention-overlay rule generalized
    # to manufacturing — the owner's plan-9 find 2026-12-23).
    copyable = []
    pool_capacities: dict[int, tuple[int, ...]] = {}
    # #450: the copy facility's lab-family rig TE — the licensed-keyed
    # model's rig term, read once off the live registration and shared
    # by the copyable provisions and the invention-source copies.
    copy_te = (
        lab_te_percent(
            plan.copy_facility.rigs,
            plan.copy_facility.security_class,
            "copy",
        )
        if plan.copy_facility is not None
        else 0.0
    )
    candidates = [
        node
        for node in plan.chain.buildable_nodes
        if node.calc is not None
        and node.calc.has_original
        and node.activity_id == 1
    ]
    if candidates:
        main = (
            await db.execute(select(Character).where(Character.is_main))
        ).scalar_one_or_none()
        originals = await _original_counts(
            db,
            [node.blueprint_type_id for node in candidates],
            main.corporation_id if main is not None else None,
            ids,
            exclude_plan_id=exclude_plan_id,
        )
        pool_capacities = await _bpc_pool_capacities(
            db,
            sorted({node.blueprint_type_id for node in candidates}),
            main.corporation_id if main is not None else None,
            ids,
            exclude_plan_id=exclude_plan_id,
        )
        # recipe_headers keys by PRODUCT type id — the blueprint-id
        # read here returned an empty dict and silently dead-ended the
        # calculated side's copy track (every candidate skipped on the
        # None header; the persisted side reads node.type_id and
        # worked). The product key is the fix.
        headers = await recipe_headers(
            db, sorted({node.type_id for node in candidates})
        )
        split_by_key = {
            (split.type_id, split.phase): split for split in allocation.splits
        }
        copy_structure = (
            plan.copy_facility.structure_type
            if plan.copy_facility is not None
            else "station"
        )
        # The copy limits per SOURCE blueprint (how many runs one copy
        # job can put on a BPC) — the BPC merge's cap (#418).
        copy_limits = await _source_copy_facts(
            db, sorted({node.blueprint_type_id for node in candidates})
        )
        for node in candidates:
            split = split_by_key.get((node.type_id, node.phase))
            header = headers.get(node.type_id)
            if (
                split is None
                or split.basis == "unassigned"
                or not split.assignments
                or header is None
                or not header.copy_duration_seconds
            ):
                continue
            bpos = originals.get(node.blueprint_type_id, 0)
            if bpos <= 0:
                continue  # the original left the pool: the deal stands
            characters = {a.character_id for a in split.assignments}
            copyable.append(
                SimpleNamespace(
                    type_id=node.type_id,
                    blueprint_type_id=node.blueprint_type_id,
                    phase=node.phase,
                    name=node.name,
                    runs=node.runs or 0,
                    mpl=node.max_production_limit,
                    copy_mpl=(copy_limits.get(node.blueprint_type_id) or (None, None))[1],
                    bpos=bpos,
                    dealt=tuple(
                        (a.character_id, tuple(a.run_sizes))
                        for a in split.assignments
                    ),
                    copy_per_run={
                        character: copy_time_seconds(
                            header.copy_duration_seconds,
                            1,
                            structure_type=copy_structure,
                            skill_multiplier=multipliers.get(character, {}).get(
                                "copying", 1.0
                            ),
                            lab_rig_te_percent=copy_te,
                        )
                        / 3600.0
                        for character in characters
                    },
                    build_per_run={
                        character: per_run.get((node.type_id, node.phase), 0.0)
                        * multipliers.get(character, {}).get("manufacturing", 1.0)
                        / 3600.0
                        for character in characters
                    },
                )
            )

    # The invention-source copies (9d slice 2, M8's earmarks): each
    # overlay's attempt budget netted against the owned source-BPC
    # pool, ungated on the copy track (deadline-first behind every
    # gated copy), locking the shared BPOs on the blueprint's domain.
    # The copies gate the phase whose builds consume the invented
    # BPCs (#420): a slow copy queue pushes those builds, never the
    # reverse.
    inventions: tuple = ()
    if plan.invention_overlays:
        if not candidates:
            main = (
                await db.execute(select(Character).where(Character.is_main))
            ).scalar_one_or_none()
        consuming_phases: dict[int, int] = {}
        for node in plan.chain.buildable_nodes:
            bp = node.blueprint_type_id or 0
            if bp in plan.invention_overlays:
                consuming_phases[bp] = min(
                    consuming_phases.get(bp, node.phase), node.phase
                )
        demands, inv_facts, inv_bpos, inv_names = await _invention_demands(
            db,
            plan.invention_overlays,
            corporation_id=main.corporation_id if main is not None else None,
            participant_ids=ids,
            ceilings=ceilings,
            consuming_phases=consuming_phases,
            exclude_plan_id=exclude_plan_id,
        )
        copy_structure = (
            plan.copy_facility.structure_type
            if plan.copy_facility is not None
            else "station"
        )
        inv_jobs, filled = _invention_copy_jobs(
            demands,
            facts=inv_facts,
            bpos=inv_bpos,
            copy_structure=copy_structure,
            levels=levels,
            ceilings=ceilings,
            names=inv_names,
            lab_rig_te_percent=copy_te,
        )
        jobs.extend(inv_jobs)
        inventions = tuple(filled)

    if copyable:
        pass_one = schedule_waves(
            jobs, ceilings=ceilings, window_hours=window_hours
        )
        phase_starts = {
            span.phase: span.start_hours for span in pass_one.phases
        }
        # Rule 0's netting order: the invention program draws the
        # shared-source pool first, the manufacturing candidates see
        # the remainder.
        netted_pools = _pool_netted_of_invention(pool_capacities, inventions)
        provisions, provisioned = _provisioned_jobs(
            copyable, phase_starts, netted_pools
        )
        copyable_keys = {(node.type_id, node.phase) for node in copyable}
        jobs = [
            job
            for job in jobs
            if (job.type_id, job.phase) not in copyable_keys
        ] + provisioned
        return schedule_waves(
            jobs,
            ceilings=ceilings,
            window_hours=window_hours,
            copies=tuple(provisions),
            inventions=inventions,
        )
    return schedule_waves(
        jobs,
        ceilings=ceilings,
        window_hours=window_hours,
        inventions=inventions,
    )


# --- The persisted side: the rendered plan's pinned assignments -----------------


# The render cache (#329, finding 1): one WaveSchedule per plan per
# generation, process-wide. The plans tick bumps the generation after
# its per-plan materialization; plan-mutating routes drop their plan's
# entry after committing; every consumer within a generation shares one
# computation. What-if reads (an explicit `window_hours`) bypass the
# cache both ways: never served from it, never stored into it.
_schedule_cache: dict[tuple[int, int], WaveSchedule] = {}

# The group schedules' cache (#277's fit page): keyed (fit_plan_id,
# generation) like the per-plan cache, the entry carrying its member
# ids so a member's eager invalidation (any mutating route's
# invalidate_plan_schedule) drops the group without knowing it — the
# membership IS the reverse index.
_fit_schedule_cache: dict[
    tuple[int, int], tuple[tuple[int, ...], WaveSchedule]
] = {}
_schedule_generation = 0

# The per-plan derivation cache (#540's round-trip fix, #329's pattern
# generalized): heavy page reads that nothing on the page itself
# mutates — the hauling bill's demand walk, the pickups page's
# dominant cost — ride the same generation machinery. One entry per
# (kind, plan) per generation, fresh under the identical contract:
# the tick's bump clears wholesale, a mutating route's
# invalidate_plan_schedule drops the plan's every derivation (a
# marking changes the bill). The marking POST validates against the
# cached walk, so the round trip never re-pays it.
_derivation_cache: dict[tuple[str, int, int], object] = {}

# cached_derivation's absent marker — None is a storable value (a
# plan with no gaps caches its emptiness).
MISSING = object()


def cached_derivation(kind: str, plan_id: int):
    """One plan's cached derivation for this generation — MISSING when
    absent (the caller derives and stores)."""
    return _derivation_cache.get((kind, plan_id, _schedule_generation), MISSING)


def store_derivation(kind: str, plan_id: int, value) -> None:
    """Cache one plan's derivation for this generation — None stores
    (an honest empty result is a result)."""
    _derivation_cache[(kind, plan_id, _schedule_generation)] = value


def clear_derivations() -> None:
    """The jobs sync's claims pass (the consumed term's input): every
    plan's claims may have moved, so the cached derivations that read
    them die wholesale — the generation itself stands (the schedules
    read none of it; their own contract stays the materialization
    tick)."""
    _derivation_cache.clear()


def bump_schedule_generation() -> None:
    """The plans tick's materialization signal: the world the cache
    reads just moved, so a new generation begins and every plan
    re-derives on its next read. Old-generation entries die here —
    both caches are bounded by the plans one generation
    actually renders."""
    global _schedule_generation
    _schedule_generation += 1
    _schedule_cache.clear()
    _derivation_cache.clear()
    _fit_schedule_cache.clear()


def invalidate_plan_schedule(plan_id: int) -> None:
    """A plan-mutating route's eager drop (markings, activation,
    refresh, invention actions, abandon): the next render re-derives
    against the mutated plan, never the pre-mutation schedule — and
    never its cached derivations either (the hauling bill's demand
    walk rides the same drop: a marking changes the bill). A fit
    member's drop takes its GROUP schedule too (#277): the cached
    entry carries its member ids, so the mutation a route knows about
    (its own plan) invalidates the merged schedule that read it."""
    _schedule_cache.pop((plan_id, _schedule_generation), None)
    for key in [key for key in _derivation_cache if key[1] == plan_id]:
        del _derivation_cache[key]
    for key, (member_ids, _schedule) in list(_fit_schedule_cache.items()):
        if plan_id in member_ids:
            del _fit_schedule_cache[key]


def reset_schedule_cache() -> None:
    """Test isolation: each fresh test database restarts plan ids, so
    the conftest app fixture resets the cache beside the schema
    gate's."""
    global _schedule_generation
    _schedule_generation = 0
    _schedule_cache.clear()
    _derivation_cache.clear()
    _fit_schedule_cache.clear()


async def schedule_plan(
    db: AsyncSession,
    *,
    plan: BuildPlan,
    window_hours: float | None = None,
) -> WaveSchedule:
    """The rendered plan's waves, derived once per tick generation
    (#329, finding 1 — the module docstring's reconciliation of the
    settle decision): the pinned assignments and node snapshots plus
    the participants' CURRENT skills and slot budgets, cached
    process-wide keyed (plan, generation) — the tick's bump and the
    mutating routes' eager invalidation are the freshness contract.
    Per-run times re-derive from the SDE mirror and the export's
    pinned facility facts (registry edits never move a plan);
    purchased nodes drop out of the calendar — and so do dead ones
    (a later-phase purchase supplies their consumer, so their builds
    never schedule) — the plan page owns that state. The login window
    is the plan's own pinned parameter (migration 0026); the
    `window_hours` argument overrides it for what-if reads, which
    bypass the cache."""

    effective_window = (
        window_hours
        if window_hours is not None
        else (
            plan.window_hours
            if plan.window_hours is not None
            else WINDOW_HOURS
        )
    )
    if window_hours is None:
        cached = _schedule_cache.get((plan.id, _schedule_generation))
        if cached is not None:
            return cached
    schedule = await _derive_plan_schedule(
        db, plan=plan, effective_window=effective_window
    )
    if window_hours is None:
        _schedule_cache[(plan.id, _schedule_generation)] = schedule
    return schedule


async def schedule_fit_plan(
    db: AsyncSession,
    *,
    group,
    window_hours: float | None = None,
) -> WaveSchedule:
    """The fit page's merged waves (#277): ONE wave system for the sum
    of the group's member plans — the union of every member's dealt
    jobs, copy provisions, and invention programs placed against the
    SHARED slot ceilings and blueprint locks, phase-serial over the
    union's phase keys (each member's phases stay its own dependency
    distances; coupling is bounded to same-phase-number waits — #284
    the lever). The pool reads exclude every member at once, so the
    members' shared source-BPC/BPO pools net once, never
    double-claimed — the copy candidates of two members drawing one
    original serialize through the lock like one plan's would.

    Cached beside the per-plan cache, keyed (fit_plan_id, generation)
    with the member ids carried in the entry — a member's eager
    invalidation drops the group (invalidate_plan_schedule), and the
    tick's bump clears wholesale. Working-status members only: a
    finished member's jobs leave the calendar the way its own
    schedule would read nothing. `window_hours` overrides for what-if
    reads, bypassing the cache both ways."""

    members = (
        (
            await db.execute(
                select(BuildPlan)
                .where(
                    BuildPlan.fit_plan_id == group.id,
                    BuildPlan.status.in_(("draft", "approved", "active")),
                )
                .order_by(BuildPlan.id)
            )
        )
        .scalars()
        .all()
    )
    effective_window = (
        window_hours
        if window_hours is not None
        else next(
            (
                member.window_hours
                for member in members
                if member.window_hours is not None
            ),
            WINDOW_HOURS,
        )
    )
    if window_hours is None:
        cached = _fit_schedule_cache.get((group.id, _schedule_generation))
        if cached is not None:
            return cached[1]
    if not members:
        return WaveSchedule(
            phases=(),
            waves=(),
            installs=(),
            unscheduled=(),
            copies=(),
            inventions=(),
            end_hours=0.0,
        )
    assignments = (
        (
            await db.execute(
                select(BuildPlanAssignment).where(
                    BuildPlanAssignment.plan_id.in_([m.id for m in members])
                )
            )
        )
        .scalars()
        .all()
    )
    by_plan: dict[int, list[BuildPlanAssignment]] = {}
    for row in assignments:
        by_plan.setdefault(row.plan_id, []).append(row)
    character_ids = sorted({row.character_id for row in assignments})
    levels, multipliers, ceilings = await _skill_and_slot_reads(db, character_ids)
    member_ids = {member.id for member in members}
    jobs: list[SchedJob] = []
    copyable: list = []
    inventions: list = []
    pool_capacities: dict[int, tuple[int, ...]] = {}
    for member in members:
        inputs = await _member_schedule_inputs(
            db,
            member,
            by_plan.get(member.id, ()),
            levels=levels,
            multipliers=multipliers,
            ceilings=ceilings,
            exclude_plan_ids=member_ids,
        )
        jobs.extend(inputs.jobs)
        copyable.extend(inputs.copyable)
        inventions.extend(inputs.inventions)
        # The pool maps merge first-wins: the reads are identical for
        # equal exclusion sets and owner scopes, so a shared source
        # type reads once — the union never double-counts the pool.
        for type_id, capacity in inputs.pool_capacities.items():
            pool_capacities.setdefault(type_id, capacity)
    schedule = _place_union(
        jobs,
        copyable,
        tuple(inventions),
        pool_capacities,
        ceilings=ceilings,
        effective_window=effective_window,
    )
    if window_hours is None:
        _fit_schedule_cache[(group.id, _schedule_generation)] = (
            tuple(sorted(member_ids)),
            schedule,
        )
    return schedule


async def _skill_and_slot_reads(
    db: AsyncSession, character_ids: Sequence[int]
) -> tuple[dict, dict, dict]:
    """The synced-world reads both the per-plan and the group
    placements share: active skill levels, the per-activity time
    multipliers, and the slot ceilings (#277's group scheduler runs
    one read over the union's participants — the shared pools are the
    whole point of the sum)."""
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
    return levels, multipliers, ceilings


@dataclass
class _MemberScheduleInputs:
    """One plan's schedule inputs, extracted from the placement loop
    (#277's group scheduler shares the seam): the dealt jobs (tagged
    with their plan), the copyable candidates (two-pass rule 0's
    input), the invention-filled facts, and the plan's pool reads.
    The group run unions these across members — the pool maps merge
    first-wins (the reads are identical for equal exclusion sets and
    owner scopes), the jobs and candidates concatenate, and the
    two-pass placement runs once over the union."""

    jobs: list[SchedJob]
    copyable: list
    inventions: tuple
    pool_capacities: dict[int, tuple[int, ...]]
    participant_ids: list[int]


async def _member_schedule_inputs(
    db: AsyncSession,
    plan: BuildPlan,
    assignments: Sequence[BuildPlanAssignment],
    *,
    levels: Mapping,
    multipliers: Mapping,
    ceilings: Mapping,
    exclude_plan_ids: set[int],
) -> _MemberScheduleInputs:
    """The per-plan inputs: necessity-filtered nodes, the dealt jobs
    at their per-run facility times, the copyable candidates with
    their pool reads (the exclusion set keeps the owner's own claims
    visible — the single-plan path passes {plan.id}, the group every
    member), and the invention-source copies. Everything the final
    placement needs, nothing it doesn't."""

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
    # Dead nodes drop out of the calendar with purchased ones (the
    # owner's 2026-12-16 find: a purchase-marked consumer makes its
    # whole upstream unnecessary — scheduling that build is work the
    # plan will never need, gating on inputs that will never exist).
    # The necessity walk is the same one the sourcing math owns.
    needed = necessary_nodes(nodes)
    nodes = [node for node in nodes if node.id in needed]
    by_node = {node.id: node for node in nodes}

    # Per-run un-skilled facility time per node: the SDE duration at
    # the export's pinned facility, the node's pinned TE (#436: the
    # rig TE follows the node's product family for new-shape pins;
    # legacy pins keep the exported generic for every node).
    facilities = json.loads(plan.facilities_json or "{}")
    headers = await recipe_headers(db, [node.type_id for node in nodes]) if nodes else {}
    sched_mfg_families = (
        await product_families(db, sorted({node.type_id for node in nodes}))
        if nodes
        else {}
    )
    sched_rxn_families = (
        await reactor_families(db, sorted({node.type_id for node in nodes}))
        if nodes
        else {}
    )
    pinned_te: dict[str, tuple[dict[str, tuple[float, float]], tuple[float, float]]] = {}
    per_run: dict[tuple[int, int], float] = {}
    for node in nodes:
        header = headers.get(node.type_id)
        activity_key = SDE_ACTIVITY_KEYS.get(node.activity_id, "manufacturing")
        pin = facilities.get(activity_key)
        if activity_key not in pinned_te:
            pinned_te[activity_key] = pinned_family_factors(pin, activity_key)
        node_family = (
            sched_rxn_families if activity_key == "reactions" else sched_mfg_families
        ).get(node.type_id)
        family_map, default = pinned_te[activity_key]
        rig_te = (
            family_map.get(node_family, default)[1]
            if node_family is not None
            else default[1]
        )
        per_run[(node.type_id, node.phase)] = (
            job_time_seconds(
                header.duration_seconds,
                1,
                te_percent=node.te,
                structure_type=(pin or {}).get("structure_type") or "station",
                activity_key=activity_key,
                rig_te_percent=rig_te,
            )
            if header is not None and header.duration_seconds
            else 0.0
        )

    jobs: list[SchedJob] = []
    dealt_by_node: dict[int, list[tuple[int, tuple[int, ...]]]] = {}
    for row in assignments:
        node = by_node.get(row.node_id)
        if node is None:
            continue  # a purchased node's assignments don't install
        activity_key = SDE_ACTIVITY_KEYS.get(node.activity_id, "manufacturing")
        multiplier = multipliers.get(row.character_id, {}).get(activity_key, 1.0)
        runs_at = per_run.get((node.type_id, node.phase), 0.0)
        lock = node.jobs if node.activity_id == 11 else None
        sizes = tuple(json.loads(row.run_sizes_json))
        dealt_by_node.setdefault(node.id, []).append((row.character_id, sizes))
        for runs in sizes:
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
                    plan_id=plan.id,
                )
            )

    # The copy layer (9d): manufacturing nodes whose snapshot holds an
    # original, with a copy duration and a deal, run the copy-vs-direct
    # rule two-pass against the pinned copy facility. Originals read
    # live from the synced table (a mid-flight sale degrades the node
    # to its dealt jobs, never errors). Rule 0 rides the same read
    # pass: the owned-BPC pool nets each candidate's copy demand —
    # stock is the live shortcut, the from-zero shape the projection
    # (the invention-overlay rule generalized to manufacturing, the
    # owner's plan-9 find 2026-12-23).
    copyable = []
    # Rule 0's pool: the owned-copy capacities per blueprint type,
    # netted of the invention claims once the demands are computed.
    pool_capacities: dict[int, tuple[int, ...]] = {}
    # #450: the pinned copy facility's lab-family rig TE — the
    # frozen-at-export rig term, read once and shared by the copyable
    # provisions and the invention-source copies.
    copy_te = pinned_lab_te_percent(facilities.get("copying"), "copy")
    copy_candidates = [
        node
        for node in nodes
        if node.activity_id == 1
        and node.has_original
        and (headers.get(node.type_id) or None) is not None
        and (headers.get(node.type_id).copy_duration_seconds or None)
        and dealt_by_node.get(node.id)
    ]
    participant_ids = [row["character_id"] for row in json.loads(plan.participants_json)]
    if copy_candidates:
        originals = await _original_counts(
            db,
            [node.blueprint_type_id for node in copy_candidates],
            plan.corporation_id,
            participant_ids,
            exclude_plan_ids=exclude_plan_ids,
        )
        pool_capacities = await _bpc_pool_capacities(
            db,
            sorted({node.blueprint_type_id for node in copy_candidates}),
            plan.corporation_id,
            participant_ids,
            exclude_plan_ids=exclude_plan_ids,
        )
        copy_structure = (facilities.get("copying") or {}).get(
            "structure_type"
        ) or "station"
        copy_limits = await _source_copy_facts(
            db, sorted({node.blueprint_type_id for node in copy_candidates})
        )
        for node in copy_candidates:
            bpos = originals.get(node.blueprint_type_id, 0)
            if bpos <= 0:
                continue  # the original left the pool: the deal stands
            dealt = tuple(dealt_by_node[node.id])
            characters = {character for character, _sizes in dealt}
            header = headers[node.type_id]
            copyable.append(
                SimpleNamespace(
                    type_id=node.type_id,
                    blueprint_type_id=node.blueprint_type_id,
                    phase=node.phase,
                    name=node.name,
                    runs=node.runs,
                    mpl=node.max_production_limit,
                    copy_mpl=(copy_limits.get(node.blueprint_type_id) or (None, None))[1],
                    bpos=bpos,
                    dealt=dealt,
                    copy_per_run={
                        character: copy_time_seconds(
                            header.copy_duration_seconds,
                            1,
                            structure_type=copy_structure,
                            skill_multiplier=skill_time_multiplier(
                                "copying", levels.get(character, {})
                            ),
                            lab_rig_te_percent=copy_te,
                        )
                        / 3600.0
                        for character in characters
                    },
                    build_per_run={
                        character: per_run.get((node.type_id, node.phase), 0.0)
                        * multipliers.get(character, {}).get("manufacturing", 1.0)
                        / 3600.0
                        for character in characters
                    },
                )
            )

    # The invention-source copies (9d slice 2, M8's earmarks): each
    # pinned overlay's attempt budget netted against the owned
    # source-BPC pool, ungated on the copy track, locking the shared
    # BPOs in the copy scope. Local import: plans reads this module's
    # window constant (the cycle break, the bpo_ladder pattern).
    from .plans import _load_overlays

    overlays = _load_overlays(plan.invention_json)
    inventions: tuple = ()
    if overlays:
        # The invented BPCs' consuming phases (#420): the earliest
        # build phase drawing on each invented blueprint.
        consuming_phases: dict[int, int] = {}
        for node in nodes:
            bp = node.blueprint_type_id or 0
            if bp in overlays:
                consuming_phases[bp] = min(
                    consuming_phases.get(bp, node.phase), node.phase
                )
        demands, inv_facts, inv_bpos, inv_names = await _invention_demands(
            db,
            overlays,
            corporation_id=plan.corporation_id,
            participant_ids=participant_ids,
            ceilings=ceilings,
            consuming_phases=consuming_phases,
            exclude_plan_ids=exclude_plan_ids,
        )
        copy_structure = (
            (facilities.get("copying") or {}).get("structure_type")
            or "station"
        )
        inv_jobs, filled = _invention_copy_jobs(
            demands,
            facts=inv_facts,
            bpos=inv_bpos,
            copy_structure=copy_structure,
            levels=levels,
            ceilings=ceilings,
            names=inv_names,
            lab_rig_te_percent=copy_te,
        )
        jobs.extend(inv_jobs)
        inventions = tuple(filled)

    return _MemberScheduleInputs(
        jobs=jobs,
        copyable=copyable,
        inventions=inventions,
        pool_capacities=pool_capacities,
        participant_ids=participant_ids,
    )


def _place_union(
    jobs: list[SchedJob],
    copyable: list,
    inventions: tuple,
    pool_capacities: dict[int, tuple[int, ...]],
    *,
    ceilings: Mapping,
    effective_window: float,
) -> WaveSchedule:
    """The two-pass placement the per-plan and group schedules share:
    pass one over the full job set pins the phase starts the copy
    provisions gate against, then the provisions replace their
    candidates' dealt jobs and the final pass places everything —
    copies, inventions, and builds — against the shared ceilings and
    blueprint locks."""

    if not copyable:
        return schedule_waves(
            jobs,
            ceilings=ceilings,
            window_hours=effective_window,
            inventions=inventions,
        )
    pass_one = schedule_waves(
        jobs, ceilings=ceilings, window_hours=effective_window
    )
    phase_starts = {
        span.phase: span.start_hours for span in pass_one.phases
    }
    # Rule 0's netting order: the invention program draws the
    # shared-source pool first (its demands already claimed it up
    # to their attempt ceiling), the manufacturing candidates see
    # the remainder.
    netted_pools = _pool_netted_of_invention(pool_capacities, inventions)
    provisions, provisioned = _provisioned_jobs(
        copyable, phase_starts, netted_pools
    )
    copyable_keys = {(node.type_id, node.phase) for node in copyable}
    jobs = [
        job
        for job in jobs
        if (job.type_id, job.phase) not in copyable_keys
    ] + provisioned
    return schedule_waves(
        jobs,
        ceilings=ceilings,
        window_hours=effective_window,
        copies=tuple(provisions),
        inventions=inventions,
    )


async def _derive_plan_schedule(
    db: AsyncSession,
    *,
    plan: BuildPlan,
    effective_window: float,
) -> WaveSchedule:
    """schedule_plan's uncached body — the placement loop over the
    plan's pinned rows and the synced world (two-pass when copyable
    nodes provision), composed from the member-inputs seam the group
    scheduler shares."""

    assignments = (
        (
            await db.execute(
                select(BuildPlanAssignment).where(
                    BuildPlanAssignment.plan_id == plan.id
                )
            )
        )
        .scalars()
        .all()
    )
    character_ids = sorted({row.character_id for row in assignments})
    levels, multipliers, ceilings = await _skill_and_slot_reads(db, character_ids)
    inputs = await _member_schedule_inputs(
        db,
        plan,
        assignments,
        levels=levels,
        multipliers=multipliers,
        ceilings=ceilings,
        exclude_plan_ids={plan.id},
    )
    return _place_union(
        inputs.jobs,
        inputs.copyable,
        inputs.inventions,
        inputs.pool_capacities,
        ceilings=ceilings,
        effective_window=effective_window,
    )
