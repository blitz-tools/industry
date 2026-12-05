"""M9 9d slice 1 tests: the copy-vs-direct engine — the pure
provisioning (the rule of record's three verdicts, the BPC split
riding the deal, the hybrid boundary cutting mid-job), the scheduler's
concurrent copy track (research slots from hour 0, one copy job per
BPO, phases waiting out their copy queues, wave merging per the
recorded vocabulary — wave 1 is fuel-block jobs AND the copy jobs),
the lock scopes (copies and direct builds of one type never contend),
the lifecycle guard (copy runs never count as delivered build runs),
and the two-pass orchestration on the persisted side (the detail's
schedule provisioning copies for nodes with a held original)."""

import json

import pytest
import respx
from sqlalchemy import select, text

from app.copyplan import COPY, DIRECT, HYBRID, CopyNodeInput, provision_copy
from app.lifecycle import cumulative_runs
from app.models import Blueprint, BuildPlan, BuildPlanAssignment, BuildPlanNode
from app.scheduler import SchedJob, schedule_plan, schedule_waves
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
    dealt=((MAIN, (3, 3)),),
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
    )


# --- The pure rule of record --------------------------------------------------------


def test_queue_fits_the_dead_zone_copies_everything():
    """Rule 1: 6 runs at 1h copy each on 1 BPO = 6h queue inside a
    12h dead zone — copy everything, BPCs matching the dealt jobs."""
    provision = provision_copy(_node(runs=6, dead_zone=12.0))
    assert provision.verdict == COPY
    assert provision.copy_runs == 6
    assert provision.direct_runs == 0
    assert provision.bpcs == ((MAIN, 3), (MAIN, 3))
    assert provision.direct == ()
    assert provision.copy_hours == pytest.approx(6.0)


def test_overflow_with_faster_builds_goes_hybrid():
    """Rule 2: 6 runs at 1h copy on 1 BPO overflow a 3.5h dead zone,
    and building (0.5h/run) beats copying per run — copy until T_in
    (3 runs), direct for the remainder; the boundary cuts mid-job (a
    dealt 3-run job splits into a partial BPC)."""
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


# --- The scheduler's copy track -----------------------------------------------------


def _copy_job(phase=3, runs=1, hours=3.0, character=MAIN, lock=1):
    return SchedJob(
        character_id=character,
        type_id=644,
        phase=phase,
        activity_id=5,
        runs=runs,
        hours=hours,
        name="Copy — Typhoon",
        job_lock=lock,
        lock_scope="copy",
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


def test_copy_and_direct_never_contend():
    """Lock scopes: a direct build of the same type (scope "direct")
    installs beside a running copy (scope "copy") — one BPO each in
    its own domain, the hybrid rule's arithmetic."""
    direct = SchedJob(
        character_id=MAIN,
        type_id=644,
        phase=1,
        activity_id=1,
        runs=1,
        hours=2.0,
        name="Typhoon",
        job_lock=1,
        lock_scope="direct",
    )
    schedule = schedule_waves(
        [_copy_job(hours=6.0), direct],
        ceilings={MAIN: {"manufacturing": 1, "research": 1}},
        window_hours=6,
    )
    # Both installed at hour 0 — no contention across scopes.
    assert len(schedule.waves[0].jobs) == 2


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
            lock_scope="copy",
        ),
    )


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
    the node goes DIRECT — its dealt jobs lock the single BPO and
    serialize (the blueprint job-lock, now modeled for direct builds),
    and no copy job exists."""

    plan_id = await _manual_plan(db_session)
    fuel = (
        await db_session.execute(
            select(BuildPlanNode).where(
                BuildPlanNode.plan_id == plan_id,
                BuildPlanNode.type_id == 4100,
            )
        )
    ).scalar_one()
    # Fuel's blueprint (4101) gains a copy duration; the node holds
    # ONE original — the two dealt 1-run jobs must serialize on it.
    await db_session.execute(
        text("INSERT INTO sde_industryActivity VALUES (4101, 5, 720)")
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
    # The two fuel jobs serialize on the BPO: separate waves, never
    # both at hour 0.
    fuel_waves = [
        wave.index
        for wave in schedule.waves
        if any(entry.type_id == 4100 for entry in wave.jobs)
    ]
    assert len(fuel_waves) == 2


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
