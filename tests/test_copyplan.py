"""M9 9d slice 1 tests: the copy-vs-direct engine — the pure
provisioning (the rule of record's three verdicts, the BPC split
riding the deal, the hybrid boundary cutting mid-job), rule 0's
owned-BPC pool netting (the invention-overlay rule generalized to
manufacturing, the owner's plan-9 find: a covering pool copies
nothing, the partial case covers first, the shares partition the
demand, the shared-source invention claims burn smallest-first), the
scheduler's
concurrent copy track (research slots from hour 0, one copy job per
BPO, phases waiting out their copy queues, wave merging per the
recorded vocabulary — wave 1 is fuel-block jobs AND the copy jobs),
the lock scopes (copies and direct builds of one type never contend),
the lifecycle guard (copy runs never count as delivered build runs),
and the two-pass orchestration on the persisted side (the detail's
schedule provisioning copies for nodes with a held original — or
backing them from the pool, never copying what stock already
covers)."""

import json

import pytest
import respx
from sqlalchemy import select, text

from app.copyplan import (
    COPY,
    DIRECT,
    HYBRID,
    INVENTION_DEADLINE_PHASE,
    POOL,
    CopyNodeInput,
    CopyProvision,
    InventionCopyDemand,
    invention_copy_demand,
    provision_copy,
)
from app.lifecycle import cumulative_runs
from app.models import Blueprint, BuildPlan, BuildPlanAssignment, BuildPlanNode
from app.scheduler import (
    COPY_JOB_MAX_HOURS,
    SchedJob,
    _copy_sched_jobs,
    _invention_copy_jobs,
    schedule_plan,
    schedule_waves,
)
from tests.test_invention_loop import _overlay, _pin
from tests.test_planner_chain import chain_db  # noqa: F401  (fixture)
from tests.test_planner_plan import MAIN, planner_db  # noqa: F401  (fixture)
from tests.test_wave_surface import _login, _manual_plan

CEILINGS = {MAIN: {"manufacturing": 1, "research": 1, "reaction": 1}}


def _node(
    *,
    runs=6,
    bpos=1,
    dead_zone=0.0,
    t_c=1.0,
    t_b=0.5,
    mpl=200,
    copy_mpl=None,
    blueprint_type_id=1010,
    dealt=((MAIN, (3, 3)),),
    pool_capacities=(),
):
    """A copyable node's pure inputs with hand-derivable times: t_c
    and t_b in hours per run, uniform across characters."""
    characters = {character for character, _sizes in dealt}
    return CopyNodeInput(
        type_id=101,
        phase=2,
        name="Test Node",
        runs=runs,
        max_production_limit=mpl,
        bpos=bpos,
        dead_zone_hours=dead_zone,
        dealt=dealt,
        copy_per_run={character: t_c for character in characters},
        build_per_run={character: t_b for character in characters},
        blueprint_type_id=blueprint_type_id,
        copy_mpl=copy_mpl,
        pool_capacities=pool_capacities,
    )


# --- The pure rule of record --------------------------------------------------------


def test_queue_fits_the_dead_zone_copies_everything():
    """Rule 1: 6 runs at 1h copy each on 1 BPO = 6h queue inside a
    12h dead zone — copy everything. The BPC merge (#418): no copy
    limit known → one BPC carrying the whole budget, never
    one-per-dealt-job."""
    provision = provision_copy(_node(runs=6, dead_zone=12.0))
    assert provision.verdict == COPY
    assert provision.copy_runs == 6
    assert provision.direct_runs == 0
    assert provision.bpcs == ((MAIN, 6),)
    assert provision.direct == ()
    assert provision.copy_hours == pytest.approx(6.0)


def test_the_bpc_merge_splits_only_at_the_copy_limit():
    """The BPC merge (#418): BPC count = ceil(copy_runs / the source's
    maxProductionLimit) — the largest BPCs the copy job can make, the
    install-economy shape (the live plan-3 finding: a pool-fill deal's
    20×1 met a one-BPO supply and read as a dozen 1-run BPCs)."""
    provision = provision_copy(
        _node(runs=6, dead_zone=12.0, copy_mpl=4)
    )
    assert provision.bpcs == ((MAIN, 3), (MAIN, 3))
    provision = provision_copy(
        _node(runs=6, dead_zone=12.0, copy_mpl=10)
    )
    assert provision.bpcs == ((MAIN, 6),)


def test_overflow_with_faster_builds_goes_hybrid():
    """Rule 2: 6 runs at 1h copy on 1 BPO overflow a 3.5h dead zone,
    and building (0.5h/run) beats copying per run — copy until T_in
    (3 runs), direct for the remainder; the boundary cuts mid-job
    (the dealt 3-run job's uncovered tail builds direct)."""
    provision = provision_copy(
        _node(runs=6, dead_zone=3.5, t_c=1.0, t_b=0.5, dealt=((MAIN, (3, 3)),))
    )
    assert provision.verdict == HYBRID
    assert provision.copy_runs == 3
    assert provision.direct_runs == 3
    assert provision.bpcs == ((MAIN, 3),)
    assert provision.direct == ((MAIN, 3),)


def test_slower_builds_never_switch():
    """Rule 3: copying is per-hour better (t_b ≥ t_c), so the node
    copies everything even past the dead zone — the phase waits."""
    provision = provision_copy(_node(runs=6, dead_zone=1.0, t_c=1.0, t_b=2.0))
    assert provision.verdict == COPY
    assert provision.copy_runs == 6
    assert provision.direct_runs == 0


def test_zero_dead_zone_with_faster_builds_goes_direct():
    """The phase-1 shape: no dead zone to monetize and building beats
    copying — nothing copies, every dealt job builds direct under the
    BPO lock."""
    provision = provision_copy(_node(runs=6, dead_zone=0.0, t_c=1.0, t_b=0.5))
    assert provision.verdict == DIRECT
    assert provision.copy_runs == 0
    assert provision.direct_runs == 6
    assert provision.direct == ((MAIN, 3), (MAIN, 3))


def test_more_bpos_widen_the_dead_zone_capacity():
    """Two BPOs copy two jobs at once: the same queue halves, so a
    6-run node fits a 3.5h dead zone on 2 BPOs where 1 BPO would
    overflow into hybrid."""
    provision = provision_copy(
        _node(runs=6, bpos=2, dead_zone=3.5, t_c=1.0, t_b=0.5)
    )
    assert provision.verdict == COPY
    assert provision.copy_hours == pytest.approx(3.0)


# --- Rule 0: the owned-BPC pool nets the copy demand --------------------------------


def test_pool_covers_the_demand_copies_nothing():
    """Rule 0 (the owner's plan-9 find, 2026-12-23): an owned pool
    that covers the demand backs the builds directly — no copy jobs,
    no direct builds, the verdict reads POOL. Stock is the live
    shortcut; copying stock that already exists is pure waste,
    whatever the dead zone says (rule 1 would have copied all 6 into
    a 12h dead zone; the pool answers first)."""
    provision = provision_copy(
        _node(runs=6, dead_zone=12.0, t_c=1.0, t_b=0.5, pool_capacities=(10, 4))
    )
    assert provision.verdict == POOL
    assert provision.copy_runs == 0
    assert provision.direct_runs == 0
    assert provision.pool_runs == 6
    assert provision.bpcs == ()
    assert provision.direct == ()
    assert provision.copy_hours == 0.0
    # One 6-run job against the 10-run BPC (the fewest touched);
    # the BPC banks its residual and the 4-run copy stays whole —
    # the per-type allocation ledger's remainder.
    assert provision.pool_bpcs == ((MAIN, 6),)
    assert provision.pool_leftover == (4, 4)


def test_pool_backed_sizes_clamp_at_the_build_limit():
    """A pool-backed job's runs cap at the product's build
    maxProductionLimit even when the BPC carries more (the game's own
    install cap) — a 20-run BPC backs a 10-run job at mpl 10, the
    residual banking for the next job of the type."""
    provision = provision_copy(
        _node(
            runs=15,
            dead_zone=0.0,
            t_c=1.0,
            t_b=0.5,
            mpl=10,
            pool_capacities=(20, 5),
        )
    )
    assert provision.verdict == POOL
    assert provision.pool_runs == 15
    assert sorted(
        (runs for _character, runs in provision.pool_bpcs), reverse=True
    ) == [10, 5]
    assert provision.pool_leftover == (10,)


def test_partial_pool_covers_first_the_remainder_runs_the_rule():
    """A partial pool covers first; only the REMAINDER runs the
    copy-vs-direct arithmetic — the 4 covered runs never enter the
    copy queue, and the three shares partition the demand."""
    provision = provision_copy(
        _node(runs=6, dead_zone=12.0, t_c=1.0, t_b=0.5, pool_capacities=(4,))
    )
    assert provision.verdict == COPY
    assert provision.pool_runs == 4
    assert provision.copy_runs == 2
    assert provision.direct_runs == 0
    assert provision.pool_runs + provision.copy_runs + provision.direct_runs == 6
    assert provision.pool_bpcs == ((MAIN, 4),)
    assert provision.bpcs == ((MAIN, 2),)


def test_pool_hybrid_direct_shares_partition_the_demand():
    """The three-way split: pool covers 3, the 7-run remainder
    overflows the 3h dead zone with faster builds → copy 3, direct 4
    — the boundary cuts mid-dealt-job exactly as the two-way rule
    does, the pool's coverage riding the same walk."""
    provision = provision_copy(
        _node(
            runs=10,
            dead_zone=3.0,
            t_c=1.0,
            t_b=0.5,
            dealt=((MAIN, (5, 5)),),
            pool_capacities=(3,),
        )
    )
    assert provision.verdict == HYBRID
    assert provision.pool_runs == 3
    assert provision.copy_runs == 3
    assert provision.direct_runs == 4
    assert provision.pool_runs + provision.copy_runs + provision.direct_runs == 10
    assert provision.direct == ((MAIN, 4),)


def test_pool_with_no_usable_runs_leaves_the_rule_untouched():
    """Empty or zero-run capacities are no pool: rules 1–3 answer
    exactly as before rule 0 existed (the regression guard for every
    pre-existing shape)."""
    for capacities in ((), (0, 0)):
        provision = provision_copy(
            _node(runs=6, dead_zone=12.0, t_c=1.0, t_b=0.5, pool_capacities=capacities)
        )
        assert provision.verdict == COPY
        assert provision.copy_runs == 6
        assert provision.pool_runs == 0
        assert provision.pool_bpcs == ()


# --- The scheduler's copy track -----------------------------------------------------

# A second character for ceiling-absence cases (no key in `ceilings`).
NO_BUDGET = 2261


def _copy_job(phase=3, runs=1, hours=3.0, character=MAIN, lock=1, lock_type=644):
    return SchedJob(
        character_id=character,
        type_id=644,
        phase=phase,
        activity_id=5,
        runs=runs,
        hours=hours,
        name="Copy — Typhoon",
        job_lock=lock,
        lock_type_id=lock_type,
    )


def _build_job(phase=1, runs=1, hours=0.2, character=MAIN, type_id=101):
    return SchedJob(
        character_id=character,
        type_id=type_id,
        phase=phase,
        activity_id=1,
        runs=runs,
        hours=hours,
        name="Test Node",
    )


def test_copy_track_rides_early_waves_and_gates_its_phase():
    """Copies install from hour 0 on the research pool (wave 1, merged
    with the phase-1 builds per the recorded vocabulary) and the
    consuming phase waits out the copy queue: a 15h copy for phase 3
    pushes phase 3 past its natural start."""
    schedule = schedule_waves(
        [_build_job(), _build_job(phase=3), _copy_job(hours=15.0)],
        ceilings=CEILINGS,
        window_hours=6,
    )
    # Wave 1 carries the build AND the copy (same install point).
    wave_one = schedule.waves[0]
    assert [entry.activity_id for entry in wave_one.jobs] == [1, 5]
    # Phase 1 runs 0-0.2h; phase 3 would snap to hour 6, but the copy
    # queue ends at 15 — the phase waits, snapping to 18.
    phase_three = next(span for span in schedule.phases if span.phase == 3)
    assert phase_three.start_hours == pytest.approx(18.0)
    assert schedule.end_hours == pytest.approx(18.2)
    # The build waves join their phase spans; the merged copy rides
    # wave 1 (no wave of its own to exclude).
    span_waves = {index for span in schedule.phases for index in span.waves}
    assert span_waves == {1, 2}


def test_copy_track_locks_one_job_per_bpo():
    """Two BPOs, three copy jobs of one type: two install at hour 0,
    the third waits for a BPO to free — the blueprint job-lock on the
    copy scope."""
    schedule = schedule_waves(
        [
            _copy_job(runs=1, hours=6.0, lock=2),
            _copy_job(runs=1, hours=6.0, lock=2),
            _copy_job(runs=1, hours=6.0, lock=2),
        ],
        ceilings={MAIN: {"research": 3}},
        window_hours=6,
    )
    by_wave = {wave.index: wave for wave in schedule.waves}
    assert len(by_wave[1].jobs) == 2  # both BPOs copy at hour 0
    assert len(by_wave[2].jobs) == 1  # the third waits for a BPO


def test_copy_and_direct_contend_on_one_bpo():
    """The unified lock domain (#419): a direct build of the same
    BLUEPRINT waits out a running copy — one physical BPO, one queue,
    whichever track. The old scope separation placed both at hour 0,
    which the game cannot do (the live plan-3 finding,
    owner-verified)."""
    direct = SchedJob(
        character_id=MAIN,
        type_id=644,
        phase=1,
        activity_id=1,
        runs=1,
        hours=2.0,
        name="Typhoon",
        job_lock=1,
        lock_type_id=644,
    )
    schedule = schedule_waves(
        [_copy_job(hours=6.0), direct],
        ceilings={MAIN: {"manufacturing": 1, "research": 1}},
        window_hours=6,
    )
    by_wave = {wave.index: wave for wave in schedule.waves}
    copy_entry = next(
        entry for entry in by_wave[1].jobs if entry.activity_id == 5
    )
    direct_entry = next(
        entry for entry in by_wave[2].jobs if entry.activity_id == 1
    )
    # The copy owns the BPO from hour 0; the direct build waits it out.
    assert copy_entry.install_hours == pytest.approx(0.0)
    assert direct_entry.install_hours == pytest.approx(6.0)


def test_two_demands_copies_serialize_on_the_shared_bpo():
    """The live plan-3 case (#419): a manufacturing node's copy jobs
    and the invention-source copies draw on ONE original — different
    product types, same blueprint — and serialize in one queue."""
    invention_copy = _copy_job(
        phase=10**9, runs=4, hours=4.0, lock=1, lock_type=644
    )
    node_copy = _copy_job(phase=4, runs=3, hours=3.0, lock=1, lock_type=644)
    schedule = schedule_waves(
        [node_copy, invention_copy],
        ceilings={MAIN: {"research": 2}},
        window_hours=3,
    )
    by_wave = {wave.index: wave for wave in schedule.waves}
    first = by_wave[1].jobs[0]
    second = by_wave[2].jobs[0]
    # The gated copy (phase 4) wins the BPO first; the invention copy
    # waits — deadline-first ordering preserved within one queue.
    assert first.phase == 4 and first.install_hours == pytest.approx(0.0)
    assert second.phase == 10**9 and second.install_hours == pytest.approx(3.0)


def test_invention_copies_gate_the_consuming_phase():
    """#420: the invention-source copies gate the phase whose builds
    consume the invented BPCs — a slow copy queue pushes those builds,
    never the reverse. The copy keeps its deadline-sentinel phase for
    the copy track's ordering; the gate reads `gate_phase`."""
    build = SchedJob(
        character_id=MAIN,
        type_id=900,
        phase=5,
        activity_id=1,
        runs=1,
        hours=1.0,
        name="T2 Build",
    )
    copy = SchedJob(
        character_id=MAIN,
        type_id=901,
        phase=10**9,
        activity_id=5,
        runs=4,
        hours=50.0,
        name="Copy — Source Blueprint (invention)",
        job_lock=1,
        lock_type_id=901,
        gate_phase=5,
    )
    schedule = schedule_waves(
        [build, copy],
        ceilings={MAIN: {"manufacturing": 1, "research": 1}},
        window_hours=0,
    )
    copy_entry = next(
        entry for entry in schedule.waves[0].jobs if entry.activity_id == 5
    )
    build_entry = next(
        entry for entry in schedule.waves[-1].jobs if entry.activity_id == 1
    )
    # The copy owns hour 0; the consuming build waits its release —
    # continuous mode, no window grid to snap past it.
    assert copy_entry.install_hours == pytest.approx(0.0)
    assert build_entry.install_hours == pytest.approx(50.0)


def test_copy_jobs_without_research_budget_surface():
    """A character with no research budget never installs their
    copies — surfaced on unscheduled, never silently dropped."""
    schedule = schedule_waves(
        [_copy_job()], ceilings={MAIN: {"manufacturing": 1}}, window_hours=6
    )
    assert schedule.unscheduled == (
        SchedJob(
            character_id=MAIN,
            type_id=644,
            phase=3,
            activity_id=5,
            runs=1,
            hours=3.0,
            name="Copy — Typhoon",
            job_lock=1,
            lock_type_id=644,
        ),
    )


def test_copy_track_waits_out_locks_past_the_window():
    """The truncation regression (2026-12-10, #266), pinned at the
    pair's END-STATE: copies longer than the window serialize on one
    BPO, and the track waits out each RELEASE at lock-freeing
    granularity regardless of the build's grid (Slice B, same day) —
    the old placement exited at the first fully-blocked pass and
    stranded the whole remaining queue (the Fenrir's 63-copy pile).
    Passing a window grid here proves the track ignores it."""
    schedule = schedule_waves(
        [
            _copy_job(runs=1, hours=10.0, lock=1),
            _copy_job(runs=1, hours=10.0, lock=1),
            _copy_job(runs=1, hours=10.0, lock=1),
        ],
        ceilings={MAIN: {"research": 3}},
        window_hours=6,
    )
    installs = [
        entry
        for wave in schedule.waves
        for entry in wave.jobs
        if entry.activity_id == 5
    ]
    # The BPO frees at 10 and again at 20 — no boundary snapping.
    assert [entry.install_hours for entry in installs] == [0.0, 10.0, 20.0]
    assert schedule.unscheduled == ()


def test_copy_track_waits_out_locks_continuous():
    """The same release-granular placement with no window at all —
    identical to the gridded run above: the grid never touches the
    research track."""
    schedule = schedule_waves(
        [
            _copy_job(runs=1, hours=10.0, lock=1),
            _copy_job(runs=1, hours=10.0, lock=1),
            _copy_job(runs=1, hours=10.0, lock=1),
        ],
        ceilings={MAIN: {"research": 3}},
        window_hours=0,
    )
    installs = [
        entry
        for wave in schedule.waves
        for entry in wave.jobs
        if entry.activity_id == 5
    ]
    assert [entry.install_hours for entry in installs] == [0.0, 10.0, 20.0]
    assert schedule.unscheduled == ()


def test_zero_budget_surfaces_once_others_finish():
    """A zero-budget character's queue does not hang the wait-out: it
    rides out the budgeted characters' releases, then — with nothing
    running to release anything — surfaces intact."""
    schedule = schedule_waves(
        [
            _copy_job(runs=1, hours=6.0, lock=1, character=MAIN),
            _copy_job(runs=1, hours=6.0, lock=1, character=NO_BUDGET),
        ],
        ceilings={MAIN: {"research": 1}},
        window_hours=6,
    )
    assert [entry.character_id for entry in schedule.waves[0].jobs] == [MAIN]
    assert len(schedule.unscheduled) == 1
    assert schedule.unscheduled[0].character_id == NO_BUDGET


# --- The batched copy jobs (the corrected mechanic, 2026-12-11) -------------------


def _copy_node_fixture(bpos=1, per_run=2.0):
    return CopyNodeInput(
        type_id=100,
        phase=2,
        name="Widget",
        runs=9,
        max_production_limit=None,
        bpos=bpos,
        dead_zone_hours=50.0,
        dealt=((MAIN, (1, 1, 1, 1, 1, 1, 1, 1, 1)),),
        copy_per_run={MAIN: per_run},
        build_per_run={MAIN: 1.0},
        blueprint_type_id=1010,
    )


def _provision_fixture(bpcs):
    return CopyProvision(
        type_id=100,
        phase=2,
        name="Widget",
        verdict=COPY,
        copy_runs=sum(runs for _, runs in bpcs),
        direct_runs=0,
        bpcs=tuple(bpcs),
        direct=(),
        copy_hours=sum(runs * 2.0 for _, runs in bpcs),
        copy_seconds_total=int(sum(runs * 2.0 for _, runs in bpcs) * 3600),
        dead_zone_hours=50.0,
    )


def test_copy_jobs_batch_one_per_class():
    """One node's same-size BPCs become ONE batched copy job (the
    corrected mechanic — job runs × runs per copy): nine 1-run BPCs
    read as a single 9-job-run install, not nine jobs."""
    node = _copy_node_fixture(bpos=1)
    provision = _provision_fixture([(MAIN, 1)] * 9)
    jobs, provision = _copy_sched_jobs(node, provision)
    assert provision.job_cap_splits == 0 and provision.bpos_for_cap == 0
    assert len(jobs) == 1
    assert jobs[0].runs == 9  # total job runs
    assert jobs[0].hours == pytest.approx(18.0)  # nine per-run hours
    assert jobs[0].job_lock == 1 and jobs[0].lock_type_id == 1010


def test_copy_jobs_split_across_bpos_and_sizes():
    """Two BPOs halve a class into two batched jobs (each locks one
    print), and each runs-per-copy size is its own class — a hybrid
    node's 8×13 + 12 + 5 shape reads as three jobs total."""
    node = _copy_node_fixture(bpos=2)
    provision = _provision_fixture(
        [(MAIN, 13)] * 8 + [(MAIN, 12), (MAIN, 5)]
    )
    jobs, provision = _copy_sched_jobs(node, provision)
    assert provision.job_cap_splits == 0 and provision.bpos_for_cap == 0
    assert sorted(job.runs for job in jobs) == [5, 12, 52, 52]
    assert all(job.hours <= 8 * 26.0 for job in jobs)


def test_copy_jobs_split_at_the_job_ceiling():
    """A batch exceeding the ~30-day copy-job ceiling splits — the
    split divides the BPC count, so each job's volume stays legal."""
    node = _copy_node_fixture(bpos=1, per_run=100.0)
    provision = _provision_fixture([(MAIN, 1)] * 9)
    jobs, provision = _copy_sched_jobs(node, provision)
    # 900 job-hours on one BPO: one ceiling split, and two BPOs would
    # carry the class under the cap — the more-BPOs call-out's slots.
    assert provision.job_cap_splits == 1 and provision.bpos_for_cap == 2
    assert len(jobs) == 2  # 900 job-hours over the 720h ceiling
    assert sum(job.hours for job in jobs) == pytest.approx(900.0)
    assert all(job.hours <= COPY_JOB_MAX_HOURS for job in jobs)


def _invention_demand_fixture(bpcs):
    return InventionCopyDemand(
        source_type_id=500,
        source_name="Source Blueprint",
        blueprint_type_id=600,
        blueprint_name="Widget II",
        attempts=len(bpcs),
        pool_runs=0,
        copy_runs=len(bpcs),
        bpcs=tuple(bpcs),
    )


def test_invention_copy_jobs_batch_per_class():
    """The invention source BPCs batch the same way: twenty-two 1-run
    BPCs are one 22-job-run copy, riding one copier round-robin."""
    demand = _invention_demand_fixture((1,) * 22)
    jobs, filled = _invention_copy_jobs(
        [demand],
        facts={500: (10800, None)},  # 2.25h per run (× 0.75, no rig)
        bpos={500: 1},
        copy_structure="station",
        levels={},
        ceilings={MAIN: {"research": 1}},
        names={},
    )
    assert len(jobs) == 1
    assert jobs[0].runs == 22
    assert jobs[0].hours == pytest.approx(49.5)
    assert jobs[0].job_lock == 1
    assert filled[0].copy_seconds_total == pytest.approx(49.5 * 3600)


def test_invention_copy_jobs_split_at_the_job_ceiling():
    """A source program over the job ceiling splits across copiers,
    each job under the cap."""
    demand = _invention_demand_fixture((1,) * 40)
    jobs, _filled = _invention_copy_jobs(
        [demand],
        facts={500: (108_000, None)},  # 22.5h per run → 900h on one BPO
        bpos={500: 1},
        copy_structure="station",
        levels={},
        ceilings={MAIN: {"research": 1}},
        names={},
    )
    assert len(jobs) == 2  # ceil(900 / 720)
    assert sum(job.hours for job in jobs) == pytest.approx(900.0)
    assert all(job.hours <= COPY_JOB_MAX_HOURS for job in jobs)


def test_copy_runs_never_count_as_build_runs():
    """The lifecycle guard: cumulative_runs counts BUILD runs only —
    a copy job's runs are a BPC coming into existence, not a
    delivery."""
    schedule = schedule_waves(
        [_build_job(runs=2), _copy_job(runs=5)],
        ceilings=CEILINGS,
        window_hours=6,
    )
    assert cumulative_runs(schedule)[1] == {(101, 1): 2}


# --- The two-pass orchestration (the persisted side) --------------------------------


@pytest.mark.usefixtures("planner_db", "chain_db")
async def test_schedule_plan_provisions_copies(db_session):
    """The full loop on a rendered plan: a phase-3 manufacturing node
    with a held original and a copy duration provisions its BPC in the
    dead zone (copy verdict — the queue fits), the copy job rides
    wave 1 on the research slot, and the schedule carries the
    provision for the copy readout."""

    plan_id = await _manual_plan(db_session)
    target = (
        await db_session.execute(
            select(BuildPlanNode).where(
                BuildPlanNode.plan_id == plan_id,
                BuildPlanNode.is_target.is_(True),
            )
        )
    ).scalar_one()
    # The target's blueprint (998) carries activity 5 (14,400s, the
    # planner_db seed) and a maxProductionLimit of 10; hold an
    # original in the plan's corporation and deal the node one job.
    target.max_production_limit = 10
    db_session.add(
        Blueprint(
            owner_type="corporation",
            owner_id=98000001,
            item_id=990001,
            type_id=target.blueprint_type_id,
            location_id=1,
            location_flag="CorpSAG1",
            quantity=1,
            material_efficiency=0,
            time_efficiency=0,
            runs=-1,
        )
    )
    db_session.add(
        BuildPlanAssignment(
            plan_id=plan_id,
            node_id=target.id,
            character_id=MAIN,
            jobs=1,
            runs=1,
            run_sizes_json=json.dumps([1]),
        )
    )
    await db_session.commit()

    schedule = await schedule_plan(
        db_session, plan=await db_session.get(BuildPlan, plan_id)
    )
    # The provision: the phase-3 node copies (its queue fits the
    # dead zone before phase 3) — one BPC of one run.
    (provision,) = schedule.copies
    assert provision.verdict == COPY
    assert provision.bpcs == ((MAIN, 1),)
    assert provision.direct == ()
    # The copy job rides wave 1 beside the fuel builds (the recorded
    # vocabulary), and its runs never count as build runs — the
    # target's build run lands in its own later wave.
    wave_one = schedule.waves[0]
    assert any(entry.activity_id == 5 for entry in wave_one.jobs)
    assert cumulative_runs(schedule)[1] == {(4100, 1): 1}
    last = cumulative_runs(schedule)[schedule.waves[-1].index]
    assert last.get((644, 3)) == 1


@pytest.mark.usefixtures("planner_db", "chain_db")
async def test_schedule_plan_direct_verdict_locks_the_bpo(db_session):
    """The phase-1 shape: no dead zone and building beats copying, so
    the node goes DIRECT — and its dealt jobs MERGE onto the single
    BPO as one job (the owner's 2026-12-08 review call: the dealing's
    slot parallelism was never real past the BPO lock — one original
    runs one job at a time, so N dealt jobs serialized one per window
    into N waves). No copy job exists."""

    plan_id = await _manual_plan(db_session)
    fuel = (
        await db_session.execute(
            select(BuildPlanNode).where(
                BuildPlanNode.plan_id == plan_id,
                BuildPlanNode.type_id == 4100,
            )
        )
    ).scalar_one()
    # Fuel's blueprint (4101) gains a copy duration — 6 h per run at
    # the licensed-keyed base (× 0.75 × the copying skill), far slower
    # than the ~14-min skilled build, so the node still goes direct;
    # it holds ONE original — the two dealt 1-run jobs merge onto it.
    await db_session.execute(
        text("INSERT INTO sde_industryActivity VALUES (4101, 5, 21600)")
    )
    fuel.max_production_limit = 200
    db_session.add(
        Blueprint(
            owner_type="corporation",
            owner_id=98000001,
            item_id=990002,
            type_id=fuel.blueprint_type_id,
            location_id=1,
            location_flag="CorpSAG1",
            quantity=1,
            material_efficiency=0,
            time_efficiency=0,
            runs=-1,
        )
    )
    await db_session.commit()

    schedule = await schedule_plan(
        db_session, plan=await db_session.get(BuildPlan, plan_id)
    )
    (provision,) = schedule.copies
    assert provision.verdict == DIRECT
    assert provision.copy_runs == 0
    # The two dealt fuel jobs merge into ONE 2-run job on the BPO —
    # one wave, never serialized across windows.
    fuel_jobs = [
        entry
        for wave in schedule.waves
        for entry in wave.jobs
        if entry.type_id == 4100
    ]
    assert len(fuel_jobs) == 1
    assert fuel_jobs[0].runs == 2
    fuel_waves = [
        wave.index
        for wave in schedule.waves
        if any(entry.type_id == 4100 for entry in wave.jobs)
    ]
    assert len(fuel_waves) == 1


@respx.mock
@pytest.mark.usefixtures("planner_db", "chain_db")
async def test_detail_renders_the_copy_surfaces(client, db_session):
    """The surfaces: the copy job renders as an install tile (Science
    slots, the Copy — name), and the copy-plan table carries the
    verdict, the BPC split, and the lead time."""
    plan_id = await _manual_plan(db_session)
    target = (
        await db_session.execute(
            select(BuildPlanNode).where(
                BuildPlanNode.plan_id == plan_id,
                BuildPlanNode.is_target.is_(True),
            )
        )
    ).scalar_one()
    target.max_production_limit = 10
    db_session.add(
        Blueprint(
            owner_type="corporation",
            owner_id=98000001,
            item_id=990003,
            type_id=target.blueprint_type_id,
            location_id=1,
            location_flag="CorpSAG1",
            quantity=1,
            material_efficiency=0,
            time_efficiency=0,
            runs=-1,
        )
    )
    db_session.add(
        BuildPlanAssignment(
            plan_id=plan_id,
            node_id=target.id,
            character_id=MAIN,
            jobs=1,
            runs=1,
            run_sizes_json=json.dumps([1]),
        )
    )
    await db_session.commit()

    await _login(client)
    response = await client.get(f"/plans/{plan_id}?tab=installs")
    assert response.status_code == 200
    body = response.text
    assert "Copy — Typhoon" in body
    assert "Science slots" in body
    assert "node provisioned" in body
    assert "copy</span>" in body


@pytest.mark.usefixtures("planner_db", "chain_db")
async def test_original_counts_are_per_type(db_session):
    """The regression the live review caught: originals count PER TYPE
    (a missing group_by handed one arbitrary type the total and every
    other type zero, so exactly one node provisioned with a wrong BPO
    count). Two candidate types with different holdings must read
    their own counts."""
    from app.scheduler import _original_counts

    for item_id, type_id in ((990010, 987001), (990011, 987001), (990012, 987002)):
        db_session.add(
            Blueprint(
                owner_type="corporation",
                owner_id=98000001,
                item_id=item_id,
                type_id=type_id,
                location_id=1,
                location_flag="CorpSAG1",
                quantity=1,
                material_efficiency=0,
                time_efficiency=0,
                runs=-1,
            )
        )
    await db_session.commit()
    counts = await _original_counts(
        db_session, [987001, 987002], 98000001, []
    )
    assert counts == {987001: 2, 987002: 1}


# --- Rule 0 on the persisted side (the owner's plan-9 find) ------------------------


def test_pool_netted_of_invention_burns_smallest_first():
    """The shared-source guard: a blueprint type feeding BOTH a
    manufacturing copyable node and an invention overlay draws the
    invention program's claim out of the manufacturing pool first —
    smallest first (one run per attempt, the 1-run BPCs are its
    natural fodder), the large copies staying whole for build jobs
    sized by capacity."""
    from types import SimpleNamespace

    from app.scheduler import _pool_netted_of_invention

    demand = SimpleNamespace(source_type_id=500, pool_runs=30, attempts=12)
    netted = _pool_netted_of_invention(
        {500: (10, 10, 8, 1, 1), 600: (5, 5)}, [demand]
    )
    # Claim 12: both 1-run copies and the 8 burn, then 2 runs off a
    # 10-run copy — the other stays whole, type 600 untouched.
    assert netted == {500: (10, 8), 600: (5, 5)}
    # No demands: the capacities pass through untouched.
    assert _pool_netted_of_invention({500: (3, 2)}, []) == {500: (3, 2)}
    # A claim beyond the pool burns it to nothing: every run feeds
    # the attempts, nothing backs a build.
    greedy = SimpleNamespace(source_type_id=500, pool_runs=3, attempts=9)
    assert _pool_netted_of_invention({500: (2, 1)}, [greedy]) == {500: ()}


@pytest.mark.usefixtures("planner_db", "chain_db")
async def test_schedule_plan_pool_covers_the_copy_demand(db_session):
    """Rule 0 on the rendered plan (the owner's plan-9 find,
    2026-12-23): an original-held node whose owned-BPC pool covers
    its demand provisions NOTHING — no copy job exists, the build
    installs against the owned copy (pool_runs on the entry, never
    bpc_runs' copied delivery), and the chain end is the build
    alone."""

    plan_id = await _manual_plan(db_session)
    target = (
        await db_session.execute(
            select(BuildPlanNode).where(
                BuildPlanNode.plan_id == plan_id,
                BuildPlanNode.is_target.is_(True),
            )
        )
    ).scalar_one()
    # The original (the copy source) AND a covering copy in the
    # plan's corporation — the plan-9 shape: BPOs in one division,
    # the BPCs sitting beside them in the pool.
    for item_id, runs in ((990031, -1), (990032, 1)):
        db_session.add(
            Blueprint(
                owner_type="corporation",
                owner_id=98000001,
                item_id=item_id,
                type_id=target.blueprint_type_id,
                location_id=1,
                location_flag="CorpSAG1",
                quantity=1,
                material_efficiency=0,
                time_efficiency=0,
                runs=runs,
            )
        )
    target.max_production_limit = 10
    db_session.add(
        BuildPlanAssignment(
            plan_id=plan_id,
            node_id=target.id,
            character_id=MAIN,
            jobs=1,
            runs=1,
            run_sizes_json=json.dumps([1]),
        )
    )
    await db_session.commit()

    schedule = await schedule_plan(
        db_session, plan=await db_session.get(BuildPlan, plan_id)
    )
    (provision,) = schedule.copies
    assert provision.verdict == POOL
    assert provision.pool_runs == 1
    assert provision.copy_runs == 0
    assert provision.direct_runs == 0
    # No copy job anywhere; the build carries the owned-stock
    # provenance.
    entries = [entry for wave in schedule.waves for entry in wave.jobs]
    assert all(entry.activity_id != 5 for entry in entries)
    build = next(entry for entry in entries if entry.type_id == target.type_id)
    assert build.pool_runs == 1
    assert build.bpc_runs is None
    # The build run still counts — the pool-backed job delivers.
    last = cumulative_runs(schedule)[schedule.waves[-1].index]
    assert last.get((target.type_id, target.phase)) == 1


@pytest.mark.usefixtures("planner_db", "chain_db")
async def test_schedule_plan_partial_pool_copies_the_shortfall(db_session):
    """A partial pool covers first and the shortfall copies: the
    covered run backs a pool build, the remainder provisions per the
    rule — the same node can carry both provenances at once."""

    plan_id = await _manual_plan(db_session)
    target = (
        await db_session.execute(
            select(BuildPlanNode).where(
                BuildPlanNode.plan_id == plan_id,
                BuildPlanNode.is_target.is_(True),
            )
        )
    ).scalar_one()
    for item_id, runs in ((990033, -1), (990034, 1)):
        db_session.add(
            Blueprint(
                owner_type="corporation",
                owner_id=98000001,
                item_id=item_id,
                type_id=target.blueprint_type_id,
                location_id=1,
                location_flag="CorpSAG1",
                quantity=1,
                material_efficiency=0,
                time_efficiency=0,
                runs=runs,
            )
        )
    target.max_production_limit = 10
    target.runs = 2
    target.qty = 2
    db_session.add(
        BuildPlanAssignment(
            plan_id=plan_id,
            node_id=target.id,
            character_id=MAIN,
            jobs=2,
            runs=2,
            run_sizes_json=json.dumps([1, 1]),
        )
    )
    await db_session.commit()

    schedule = await schedule_plan(
        db_session, plan=await db_session.get(BuildPlan, plan_id)
    )
    (provision,) = schedule.copies
    assert provision.verdict == COPY  # the 1-run remainder fits the dead zone
    assert provision.pool_runs == 1
    assert provision.copy_runs == 1
    assert provision.pool_runs + provision.copy_runs == 2
    entries = [entry for wave in schedule.waves for entry in wave.jobs]
    copy_entry = next(entry for entry in entries if entry.activity_id == 5)
    builds = [
        entry
        for entry in entries
        if entry.type_id == target.type_id and entry.activity_id == 1
    ]
    assert copy_entry.runs == 1
    # The node's two builds carry both provenances at once: one
    # against the owned copy, one against the copied delivery.
    assert sorted(
        1 if entry.pool_runs else 0 for entry in builds
    ) == [0, 1]
    assert sorted(
        1 if entry.bpc_runs else 0 for entry in builds
    ) == [0, 1]


@respx.mock
@pytest.mark.usefixtures("planner_db", "chain_db")
async def test_detail_renders_the_pool_backed_surfaces(client, db_session):
    """The surfaces (the owner's plan-9 ask — the sourced BPC
    identified): the copy-plan table's pool verdict and Pool runs
    column, the tile's owned-stock provenance, the node badge's
    pool-backed read with the sourced copy's live path, and the
    roster's BPC-at line beside the BPO status."""

    plan_id = await _manual_plan(db_session)
    target = (
        await db_session.execute(
            select(BuildPlanNode).where(
                BuildPlanNode.plan_id == plan_id,
                BuildPlanNode.is_target.is_(True),
            )
        )
    ).scalar_one()
    for item_id, runs in ((990035, -1), (990036, 1)):
        db_session.add(
            Blueprint(
                owner_type="corporation",
                owner_id=98000001,
                item_id=item_id,
                type_id=target.blueprint_type_id,
                location_id=1,
                location_flag="CorpSAG1",
                quantity=1,
                material_efficiency=0,
                time_efficiency=0,
                runs=runs,
            )
        )
    target.max_production_limit = 10
    db_session.add(
        BuildPlanAssignment(
            plan_id=plan_id,
            node_id=target.id,
            character_id=MAIN,
            jobs=1,
            runs=1,
            run_sizes_json=json.dumps([1]),
        )
    )
    await db_session.commit()

    await _login(client)
    # The pool-backed build tile rides the target's wave — a later
    # page than the pager's default. The schedule names it.
    schedule = await schedule_plan(
        db_session, plan=await db_session.get(BuildPlan, plan_id)
    )
    build_wave = next(
        wave.index
        for wave in schedule.waves
        for entry in wave.jobs
        if entry.pool_runs
    )
    response = await client.get(
        f"/plans/{plan_id}?tab=installs&wave={build_wave}"
    )
    assert response.status_code == 200
    body = response.text
    # The tile's provenance: an owned BPC with its storage path,
    # never a copy delivery — no copy wave exists.
    assert "owned stock" in body
    assert "Copy — Typhoon" not in body
    # The node badge: the sourced-BPC read beside the BPO.
    assert "pool-backed" in body
    # The whole-page reads (every panel stays in the DOM): the
    # copy-plan table's pool verdict and Pool runs column, the
    # roster's copies-runs beside the BPO status and the sourced
    # copy's path beneath the selected original's.
    assert "pool</span>" in body
    assert "Pool runs" in body
    assert "BPC runs" in body
    assert "BPC at" in body


# --- The invention-source demand (9d slice 2: M8's copy earmarks) ------------------


def test_invention_demand_nets_the_owned_pool():
    """The Rage chain's 98-of-100 shape: a pool that covers the
    attempt budget copies nothing — measured inventory, never
    assumed away."""
    demand = invention_copy_demand(
        source_type_id=25895,
        source_name="Large Trimark Armor Pump I Blueprint",
        blueprint_type_id=26303,
        blueprint_name="Large Trimark Armor Pump II Blueprint",
        attempts=12,
        pool_runs=14,
        slot_pool=3,
        max_production_limit=40,
    )
    assert demand.copy_runs == 0
    assert demand.bpcs == ()


def test_invention_demand_sizes_per_the_m8_rule():
    """The M8 sizing: the remaining attempts split across at most the
    invention slot pool's worth of BPCs (more would idle — invention
    concurrency is the slot pool), runs per BPC the even split."""
    demand = invention_copy_demand(
        source_type_id=25895,
        source_name="T1 BP",
        blueprint_type_id=26303,
        blueprint_name="T2 BP",
        attempts=12,
        pool_runs=2,
        slot_pool=3,
        max_production_limit=40,
    )
    assert demand.copy_runs == 10
    assert demand.bpcs == (4, 3, 3)  # 10 runs over 3 BPCs, largest first


def test_invention_demand_caps_runs_per_bpc_at_the_limit():
    """A blueprint limit below the even split binds instead: no BPC
    exceeds its max production limit, so the count rises past the
    slot-pool minimum (10 runs, 3 slots, limit 2 → 5 BPCs of 2)."""
    demand = invention_copy_demand(
        source_type_id=25895,
        source_name="T1 BP",
        blueprint_type_id=26303,
        blueprint_name="T2 BP",
        attempts=10,
        pool_runs=0,
        slot_pool=3,
        max_production_limit=2,
    )
    assert demand.copy_runs == 10
    assert demand.bpcs == (2, 2, 2, 2, 2)


def test_copy_track_orders_invention_behind_gated_copies():
    """Deadline-first on a shared BPO (the Panther case): the
    manufacturing copies — gated by their phase — install before the
    ungated invention copies of the SAME blueprint type, so the
    ungated destination can never starve a gated one on the lock."""
    gated = SchedJob(
        character_id=MAIN,
        type_id=998,
        phase=3,
        activity_id=5,
        runs=1,
        hours=2.0,
        name="Copy — Typhoon",
        job_lock=1,
        lock_type_id=998,
    )
    invention = SchedJob(
        character_id=MAIN,
        type_id=998,
        phase=INVENTION_DEADLINE_PHASE,
        activity_id=5,
        runs=1,
        hours=2.0,
        name="Copy — Typhoon Blueprint (invention)",
        job_lock=1,
        lock_type_id=998,
    )
    schedule = schedule_waves(
        [gated, invention],
        ceilings={MAIN: {"research": 2}},
        window_hours=6,
    )
    # One BPO: the jobs serialize; the gated copy wins hour 0, the
    # invention copy waits for the BPO — never the reverse.
    wave_one_names = [entry.name for entry in schedule.waves[0].jobs]
    assert "Copy — Typhoon" in wave_one_names
    assert "Copy — Typhoon Blueprint (invention)" not in wave_one_names


@pytest.mark.usefixtures("planner_db", "chain_db")
async def test_schedule_plan_provisions_invention_sources(db_session):
    """The full earmark loop on a rendered plan with an invention
    overlay: the attempt budget netted against the owned source-BPC
    pool (a partial pool copies the shortfall), the copy jobs ride
    the track ungated, and the surfaces carry the demand — the
    copy-plan table's invention row and the Invention tab's source
    provision."""

    plan_id = await _manual_plan(db_session)
    plan = await db_session.get(BuildPlan, plan_id)
    plan.invention_json = _pin(_overlay())
    await db_session.execute(
        text("INSERT INTO sde_industryActivity VALUES (25895, 5, 3600)")
    )
    # The source pool: five 2-run T1 BPCs (10 runs) against 12 bought
    # attempts — the shortfall of 2 runs copies from the original.
    for item_id in range(990020, 990025):
        db_session.add(
            Blueprint(
                owner_type="corporation",
                owner_id=98000001,
                item_id=item_id,
                type_id=25895,
                location_id=1,
                location_flag="CorpSAG1",
                quantity=1,
                material_efficiency=0,
                time_efficiency=0,
                runs=2,
            )
        )
    db_session.add(
        Blueprint(
            owner_type="corporation",
            owner_id=98000001,
            item_id=990025,
            type_id=25895,
            location_id=1,
            location_flag="CorpSAG1",
            quantity=1,
            material_efficiency=0,
            time_efficiency=0,
            runs=-1,
        )
    )
    await db_session.commit()

    schedule = await schedule_plan(db_session, plan=plan)
    (demand,) = schedule.inventions
    # The ceiling basis (#411's doctrine, the BPC analog): the copy
    # demand sizes at twice the batch-1 attempts — every re-arm within
    # the budget draws BPC-runs the batch-1 provisioning never copied
    # (the live plan-3 stress finding), netted against the owned pool.
    assert demand.attempts == 24
    assert demand.pool_runs == 10
    assert demand.copy_runs == 14
    assert demand.bpcs == (14,)
    assert demand.copy_seconds_total > 0
    # The copy jobs ride the track ungated (an invention wave exists),
    # locking the source BPO on the blueprint's domain.
    invention_entries = [
        entry
        for wave in schedule.waves
        for entry in wave.jobs
        if entry.activity_id == 5
    ]
    assert len(invention_entries) == 1
    assert invention_entries[0].runs == 14
    # The lifecycle guard: invention copy runs never count as builds.
    assert all(
        (entry.type_id, entry.phase) != (25895, INVENTION_DEADLINE_PHASE)
        or entry.activity_id == 5
        for wave in schedule.waves
        for entry in wave.jobs
    )


@respx.mock
@pytest.mark.usefixtures("planner_db", "chain_db")
async def test_detail_renders_the_invention_copy_surfaces(client, db_session):
    """The surfaces: the copy-plan table carries the invention-
    destination row (pool netting, BPCs, lead), and the Invention
    tab's facts line reads the source provision."""

    plan_id = await _manual_plan(db_session)
    plan = await db_session.get(BuildPlan, plan_id)
    plan.invention_json = _pin(_overlay())
    await db_session.execute(
        text("INSERT INTO sde_industryActivity VALUES (25895, 5, 3600)")
    )
    await db_session.commit()

    await _login(client)
    response = await client.get(f"/plans/{plan_id}?tab=installs")
    assert response.status_code == 200
    body = response.text
    assert "Copy — Large Trimark Armor Pump I Blueprint (invention)" in body
    assert "invention</span>" in body
    assert "Large Trimark Armor Pump II Blueprint</td>" in body
    # The Invention tab's provision clause.
    response = await client.get(f"/plans/{plan_id}?tab=invention")
    assert response.status_code == 200
    assert "source pool" in response.text
    assert "lead" in response.text
