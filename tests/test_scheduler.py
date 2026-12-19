"""M9 9c scheduler tests (slice 1): the pure wave core — install batches
at window boundaries, serial phases snapped to the grid, per-character
slot budgets, the blueprint job-lock — plus the calculated-side job
builder over 9b's ChainAllocation, the Typhoon ×100 golden waves
re-derived at live inputs (the 428h / 17.8d reaction phases the pickup
hand-previewed), and the two orchestrators (the calculated chain and
the rendered plan's pinned assignments)."""

import json

import pytest

from app.assignment import (
    Assignee,
    AssignmentNode,
    allocate,
)
from app.models import (
    BuildPlan,
    BuildPlanAssignment,
    BuildPlanNode,
)
from app.scheduler import (
    WINDOW_HOURS,
    InstallEntry,
    SchedJob,
    allocation_jobs,
    schedule_chain,
    schedule_plan,
    schedule_waves,
)
from tests.test_planner_chain import (  # noqa: F401  (fixture)
    CARBIDE,
    CPG,
    FUEL,
    TYPHOON,
    chain_db,
)
from tests.test_planner_plan import (  # noqa: F401  (fixture)
    MAIN,
    planner_db,
)

CHAR_A = 1
CHAR_B = 2
CHAR_C = 3

# The live pool profile: 10/10/10 ceilings, manufacturing 0.68,
# reactions 0.80 (Reactions 5 — the 2026-12-04 correction).
CEILINGS_10 = {
    CHAR_A: {"manufacturing": 10, "research": 10, "reaction": 10},
    CHAR_B: {"manufacturing": 10, "research": 10, "reaction": 10},
    CHAR_C: {"manufacturing": 10, "research": 10, "reaction": 10},
}


def _job(
    character_id: int,
    type_id: int,
    phase: int,
    runs: int,
    hours: float,
    *,
    activity_id: int = 1,
    name: str | None = None,
    job_lock: int | None = None,
) -> SchedJob:
    return SchedJob(
        character_id=character_id,
        type_id=type_id,
        phase=phase,
        activity_id=activity_id,
        runs=runs,
        hours=hours,
        name=name,
        job_lock=job_lock,
    )


# --- The pure core ----------------------------------------------------------------------


def test_jobs_within_the_ceiling_form_one_wave():
    """A phase whose jobs fit everyone's budgets installs in a single
    wave at the chain start; the phase ends when its longest job ends."""
    jobs = [_job(CHAR_A, 10, 1, 1, 2.0) for _ in range(3)]
    jobs += [_job(CHAR_B, 10, 1, 1, 1.0)]
    result = schedule_waves(jobs, ceilings=CEILINGS_10)

    assert len(result.waves) == 1
    wave = result.waves[0]
    assert wave.index == 1 and wave.phase == 1
    assert wave.install_hours == 0.0
    assert wave.end_hours == pytest.approx(2.0)
    assert len(wave.jobs) == 4
    assert result.phases[0].start_hours == 0.0
    assert result.phases[0].end_hours == pytest.approx(2.0)
    assert result.end_hours == pytest.approx(2.0)


def test_jobs_beyond_the_ceiling_spill_to_later_waves():
    """Jobs past a character's slot budget wait for the next window
    boundary: ceiling 2, five 1h jobs, 6h window → waves at 0/6/12
    holding 2/2/1, the phase ending with the last install."""
    ceilings = {CHAR_A: {"manufacturing": 2, "research": 2, "reaction": 2}}
    jobs = [_job(CHAR_A, 10, 1, 1, 1.0) for _ in range(5)]
    result = schedule_waves(jobs, ceilings=ceilings)

    assert [wave.install_hours for wave in result.waves] == [0.0, 6.0, 12.0]
    assert [len(wave.jobs) for wave in result.waves] == [2, 2, 1]
    assert result.phases[0].end_hours == pytest.approx(13.0)
    assert result.end_hours == pytest.approx(13.0)
    # The install list is the whole queue, in install order.
    assert [entry.install_hours for entry in result.install_lists[CHAR_A]] == [
        0.0,
        0.0,
        6.0,
        6.0,
        12.0,
    ]


def test_long_jobs_hold_their_slots_past_the_window():
    """A job running past the window boundary keeps its slot: the third
    job waits until the two 10h jobs actually finish, not merely until
    the next boundary — completions free slots at their exact end
    times."""
    ceilings = {CHAR_A: {"manufacturing": 2, "research": 2, "reaction": 2}}
    jobs = [
        _job(CHAR_A, 10, 1, 1, 10.0),
        _job(CHAR_A, 10, 1, 1, 10.0),
        _job(CHAR_A, 10, 1, 1, 1.0),
    ]
    result = schedule_waves(jobs, ceilings=ceilings)

    # Nothing installs at t=6 (both slots busy until t=10).
    assert [wave.install_hours for wave in result.waves] == [0.0, 12.0]
    assert [len(wave.jobs) for wave in result.waves] == [2, 1]
    assert result.end_hours == pytest.approx(13.0)


def test_blueprint_job_lock_serializes_a_node():
    """The blueprint job-lock: a node's concurrent jobs cap at its
    blueprints held however free the slots are — the third job of a
    2-original formula waits for the first to deliver."""
    jobs = [
        _job(CHAR_A, 10, 1, 313, 1.0, activity_id=11, job_lock=2),
        _job(CHAR_B, 10, 1, 312, 1.0, activity_id=11, job_lock=2),
        _job(CHAR_C, 10, 1, 100, 1.0, activity_id=11, job_lock=2),
    ]
    result = schedule_waves(jobs, ceilings=CEILINGS_10)

    assert [len(wave.jobs) for wave in result.waves] == [2, 1]
    assert {entry.character_id for entry in result.waves[0].jobs} == {CHAR_A, CHAR_B}
    assert result.waves[1].jobs[0].character_id == CHAR_C
    assert result.waves[1].install_hours == pytest.approx(6.0)


def test_serial_phases_snap_to_the_window_grid():
    """Phases run serially (the v1 pin) and a phase's installs happen at
    window boundaries: a phase ending mid-window leaves a dead zone to
    the next grid point before the next phase's wave."""
    jobs = [_job(CHAR_A, 10, 1, 1, 4.0), _job(CHAR_A, 11, 2, 1, 1.0)]
    result = schedule_waves(jobs, ceilings=CEILINGS_10)

    assert [(p.phase, p.start_hours, p.end_hours) for p in result.phases] == [
        (1, pytest.approx(0.0), pytest.approx(4.0)),
        (2, pytest.approx(6.0), pytest.approx(7.0)),
    ]
    assert result.end_hours == pytest.approx(7.0)
    # The wave-bar decomposition: segment shares of the chain end
    # (dead-zone time belongs to no segment, so they sum under 1).
    assert result.phases[0].share == pytest.approx(4.0 / 7.0)
    assert result.phases[1].share == pytest.approx(1.0 / 7.0)
    assert [len(wave.jobs) for wave in result.waves] == [1, 1]


def test_deep_phase_snaps_after_long_reaction_span():
    """A 428h reaction phase lands the next phase on the next grid
    point, not at the raw end: 6 + 428.184 ends at 434.184, so the
    next phase starts at 438."""
    jobs = [
        _job(CHAR_A, 10, 1, 3, 4.0),
        _job(CHAR_A, 11, 2, 313, 428.184, activity_id=11),
        _job(CHAR_A, 12, 3, 4, 1.0),
    ]
    result = schedule_waves(jobs, ceilings=CEILINGS_10)

    assert result.phases[1].start_hours == pytest.approx(6.0)
    assert result.phases[1].end_hours == pytest.approx(434.184)
    assert result.phases[2].start_hours == pytest.approx(438.0)


def test_install_lists_are_per_character():
    """Each capsuleer's list carries only their jobs, in install order,
    every entry stamped with its wave and both clock points."""
    jobs = [
        _job(CHAR_A, 10, 1, 1, 1.0),
        _job(CHAR_B, 10, 1, 1, 1.0),
        _job(CHAR_A, 11, 2, 1, 1.0),
    ]
    result = schedule_waves(jobs, ceilings=CEILINGS_10)

    assert set(result.install_lists) == {CHAR_A, CHAR_B}
    for entry in result.install_lists[CHAR_A] + result.install_lists[CHAR_B]:
        assert isinstance(entry, InstallEntry)
        assert entry.end_hours == pytest.approx(entry.install_hours + entry.hours)
        assert result.waves[entry.wave - 1].install_hours == entry.install_hours
    assert [entry.type_id for entry in result.install_lists[CHAR_A]] == [10, 11]
    assert [entry.type_id for entry in result.install_lists[CHAR_B]] == [10]


def test_unschedulable_jobs_surface():
    """Jobs with no slot pool (unknown activity) or no slot budget (the
    character absent from the ceilings, or at zero) never enter a wave —
    they surface on the schedule instead, and never hang the loop."""
    ceilings = {CHAR_A: {"manufacturing": 0, "research": 0, "reaction": 0}}
    jobs = [
        _job(CHAR_A, 10, 1, 1, 1.0),
        _job(CHAR_B, 10, 1, 1, 1.0),  # no ceilings entry
        _job(CHAR_C, 10, 1, 1, 1.0, activity_id=99),  # no slot pool
    ]
    result = schedule_waves(jobs, ceilings=ceilings)

    assert result.waves == ()
    assert {job.character_id for job in result.unscheduled} == {CHAR_A, CHAR_B, CHAR_C}
    assert result.end_hours == 0.0


# --- The calculated-side job builder ----------------------------------------------------


def _assignee(character_id: int, levels: dict | None = None) -> Assignee:
    sheet = {
        # The live pool profile: slot families 5/4 (ceilings 10), time
        # skills 5/5 (mfg 0.68), Reactions 5 (0.80).
        3387: 5,
        24625: 4,
        3406: 5,
        24624: 4,
        45748: 5,
        45749: 4,
        3380: 5,
        3388: 5,
        45746: 5,
        **(levels or {}),
    }
    return Assignee(
        character_id=character_id,
        ceilings={"manufacturing": 10, "research": 10, "reaction": 10},
        levels=sheet,
        assignment_available=True,
    )


def _node(
    type_id: int,
    phase: int,
    activity_id: int,
    runs: int,
    *,
    mpl: int | None = None,
    blueprint_count: int | None = None,
    name: str | None = None,
) -> AssignmentNode:
    return AssignmentNode(
        type_id=type_id,
        phase=phase,
        activity_id=activity_id,
        runs=runs,
        max_production_limit=mpl,
        blueprint_type_id=type_id,
        blueprint_count=blueprint_count,
        name=name,
    )


def test_allocation_jobs_sized_and_locked():
    """The builder turns 9b's splits into placed-jobs input: hours =
    per-run facility time × runs × the character's skill multiplier at
    the node's activity, and reaction splits carry their dealt job
    count as the blueprint job-lock (the engine sized jobs = blueprints
    held, so the dealt count IS the lock)."""
    nodes = [
        _node(10, 1, 1, 30, mpl=200, name="Widget"),
        _node(11, 2, 11, 625, blueprint_count=2, name="Formula"),
    ]
    allocation = allocate(nodes, [_assignee(CHAR_A), _assignee(CHAR_B)])
    per_run = {(10, 1): 600.0, (11, 2): 6156.0}
    multipliers = {
        CHAR_A: {"manufacturing": 0.68, "reactions": 0.80},
        CHAR_B: {"manufacturing": 0.68, "reactions": 0.80},
    }

    jobs = allocation_jobs(allocation, per_run_seconds=per_run, multipliers=multipliers)

    by_key: dict[tuple[int, int], list[SchedJob]] = {}
    for job in jobs:
        by_key.setdefault((job.type_id, job.character_id), []).append(job)
    # Mfg: 30 runs over a 20-slot pool → k=2, 15 jobs of 2 runs each;
    # A takes 8 (the round-robin remainder), B 7.
    widget_a = by_key[(10, CHAR_A)]
    assert len(widget_a) == 8
    assert all(job.runs == 2 for job in widget_a)
    assert widget_a[0].hours == pytest.approx(2 * 600 * 0.68 / 3600)
    assert widget_a[0].job_lock is None
    # The reaction: two jobs 313 + 312 on different characters; the
    # 313-run job runs 313 × 6156 × 0.80 / 3600 = 428.184h — the
    # live-closed 1.368h/run.
    formula_jobs = by_key[(11, CHAR_A)] + by_key[(11, CHAR_B)]
    assert sorted(job.runs for job in formula_jobs) == [312, 313]
    assert {job.character_id for job in formula_jobs} == {CHAR_A, CHAR_B}
    assert all(job.job_lock == 2 for job in formula_jobs)
    longest = max(formula_jobs, key=lambda job: job.runs)
    assert longest.hours == pytest.approx(313 * 6156 * 0.80 / 3600)
    assert longest.hours == pytest.approx(428.184)
    # Unassigned nodes never schedule (the engine surfaces them).
    unassigned = allocate([_node(12, 1, 99, 10)], [_assignee(CHAR_A)])
    assert allocation_jobs(unassigned, per_run_seconds={}, multipliers=multipliers) == []


# --- The Typhoon ×100 golden waves ------------------------------------------------------


def test_golden_typhoon_x100_waves():
    """The reference anchor re-derived through the scheduler at live
    inputs: the 9b golden spread (10/10/10 ceilings, 2 originals per
    formula, 1 Oxy-Organic Solvents) placed on the calendar at the 6h
    window — the pickup's hand-preview checks: the 625-run formulas at
    2-BPO concurrency run 313 × 1.368h = 428.2h ≈ 17.8d per reaction
    phase, fuel blocks and components spread over 3 waves each, the
    hull lands in one."""
    nodes = [
        # Phase 1 — fuel blocks (manufacturing).
        _node(101, 1, 1, 32, mpl=200, name="Nitrogen Fuel Block"),
        _node(102, 1, 1, 79, mpl=200, name="Hydrogen Fuel Block"),
        _node(103, 1, 1, 32, mpl=200, name="Helium Fuel Block"),
        _node(104, 1, 1, 90, mpl=200, name="Oxygen Fuel Block"),
        # Phase 2 — reactions (BPO-bound).
        _node(201, 2, 11, 250, blueprint_count=2, name="Carbon Polymers"),
        _node(202, 2, 11, 250, blueprint_count=2, name="Sulfuric Acid"),
        _node(203, 2, 11, 625, blueprint_count=2, name="Carbon Fiber"),
        _node(204, 2, 11, 88, blueprint_count=1, name="Oxy-Organic Solvents"),
        _node(205, 2, 11, 625, blueprint_count=2, name="Thermosetting Polymer"),
        # Phase 3 — reactions.
        _node(206, 3, 11, 250, blueprint_count=2, name="Pressurized Oxidizers"),
        _node(207, 3, 11, 625, blueprint_count=2, name="Reinforced Carbon Fiber"),
        # Phase 4 — components (manufacturing).
        _node(301, 4, 1, 5000, mpl=200, name="Auto-Integrity Preservation Seal"),
        _node(302, 4, 1, 100, mpl=40, name="Core Temperature Regulator"),
        _node(303, 4, 1, 2500, mpl=200, name="Life Support Backup Unit"),
        # Phase 5 — the hull.
        _node(401, 5, 1, 100, mpl=10, name="Typhoon"),
    ]
    pool = [_assignee(CHAR_A), _assignee(CHAR_B), _assignee(CHAR_C)]
    allocation = allocate(nodes, pool)
    # Live time bases: reactions 3.0h × 0.75 Tatara × 0.76 T2 rig =
    # 1.71h/run unskilled (×0.80 Reactions 5 → the 1.368h/run close);
    # manufacturing 600s/run stand-in × 0.68.
    per_run = {
        **{(node.type_id, node.phase): 600.0 for node in nodes if node.activity_id == 1},
        **{
            (node.type_id, node.phase): 6156.0 for node in nodes if node.activity_id == 11
        },
    }
    multipliers = {
        character.character_id: {"manufacturing": 0.68, "reactions": 0.80}
        for character in pool
    }
    jobs = allocation_jobs(allocation, per_run_seconds=per_run, multipliers=multipliers)
    result = schedule_waves(jobs, ceilings=CEILINGS_10)

    # Phase shape: 5 phases, serial, wave counts 3/1/1/3/1 (the v1
    # slot-spread model's 4/5/2/3/1 re-derived under 9b's one-wave
    # sizing — a phase's waves are now the per-character spill).
    assert [p.phase for p in result.phases] == [1, 2, 3, 4, 5]
    assert [len(p.waves) for p in result.phases] == [3, 1, 1, 3, 1]
    assert len(result.waves) == 9
    for earlier, later in zip(result.phases, result.phases[1:], strict=False):
        assert later.start_hours >= earlier.end_hours

    # Phase 1: 89 fuel-block jobs over 30 slots → three waves at
    # 0/6/12; the last 3-run job ends 12.34h in.
    phase1 = result.phases[0]
    assert phase1.jobs == 89
    assert phase1.end_hours == pytest.approx(12 + 3 * 600 * 0.68 / 3600)

    # The reaction phases: one install wave each (13 and 4 jobs, all
    # under every ceiling), each spanning the longest 625-run formula —
    # 313 runs × 1.368h = 428.184h = 17.84d (the hand-preview).
    phase2, phase3 = result.phases[1], result.phases[2]
    assert phase2.jobs == 9 and phase3.jobs == 4
    assert phase2.start_hours == pytest.approx(18.0)
    assert phase2.end_hours - phase2.start_hours == pytest.approx(428.184)
    assert phase3.end_hours - phase3.start_hours == pytest.approx(428.184)
    longest = max(
        entry.hours for wave in result.waves for entry in wave.jobs if entry.phase == 2
    )
    assert longest == pytest.approx(428.184)
    assert longest / 24 == pytest.approx(17.84, abs=0.01)

    # Components: 85 jobs → three waves, but not on the plain grid —
    # the first wave's 18.93h AIPS jobs (167 runs × 408s) hold their
    # slots past 888 and 894, so waves 2-3 install at 906/912 once
    # they deliver at 900.93. The hull: 25 jobs of 4 runs, one wave,
    # starting at the next grid point after 921.52.
    assert result.phases[3].jobs == 85
    assert result.phases[4].jobs == 25
    assert [result.waves[i - 1].install_hours for i in result.phases[3].waves] == [
        pytest.approx(882.0),
        pytest.approx(906.0),
        pytest.approx(912.0),
    ]
    assert result.phases[3].end_hours == pytest.approx(912.0 + 84 * 600 * 0.68 / 3600)
    assert result.phases[4].start_hours == pytest.approx(924.0)
    assert result.end_hours == pytest.approx(924.0 + 4 * 600 * 0.68 / 3600)

    # Every dealt job placed exactly once, per character — the 9b
    # golden loads (mfg 67/67/65, reaction 4/4/5).
    assert {
        character_id: len(entries)
        for character_id, entries in result.install_lists.items()
    } == {CHAR_A: 71, CHAR_B: 71, CHAR_C: 70}
    assert result.unscheduled == ()


# --- The orchestrators ------------------------------------------------------------------


async def test_schedule_chain_over_the_calculated_plan(chain_db):  # noqa: F811
    """The calculated side end-to-end: chain_plan resolves the miniature
    Typhoon chain, the assignment engine splits it, and the scheduler
    places the splits — serial phases off the resolved node times, the
    participants' live multipliers and slot budgets. The fixture's
    reaction gate (a level-5 stand-in nobody holds) leaves the carbide
    unassigned: it surfaces on the allocation, never in a wave."""
    from app.assignment import chain_assignment_nodes, suggest_allocation
    from app.planner import chain_plan
    from tests.test_planner_chain import _facilities

    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
    )
    nodes = await chain_assignment_nodes(chain_db, plan.chain)
    allocation = await suggest_allocation(
        chain_db,
        nodes=nodes,
        character_ids=[MAIN],
    )
    result = await schedule_chain(chain_db, plan=plan, allocation=allocation)

    assert result.window_hours == WINDOW_HOURS
    assert [p.phase for p in result.phases] == sorted(p.phase for p in result.phases)
    for earlier, later in zip(result.phases, result.phases[1:], strict=False):
        assert later.start_hours >= earlier.end_hours
    # The carbide node is unassigned (the gate) — nothing of it waves.
    assert all(entry.type_id != CARBIDE for wave in result.waves for entry in wave.jobs)
    # Every placed job belongs to MAIN and ends when it says it does.
    assert set(result.install_lists) == {MAIN}
    for entry in result.install_lists[MAIN]:
        assert entry.end_hours == pytest.approx(entry.install_hours + entry.hours)
    # The duration basis: the fuel node's per-run time is un-skilled
    # at the facility (1,200s SDE × Azbel 0.80 hull — #436: the fuel
    # block classifies to no family, so the fit's TE rig never reaches
    # it: 960s), and MAIN's placed job runs it at their live 0.68
    # manufacturing multiplier.
    fuel_calc = next(
        node for node in plan.chain.buildable_nodes if node.type_id == FUEL
    ).calc
    assert fuel_calc.per_run_seconds == 960
    fuel_entries = [
        entry for entry in result.install_lists[MAIN] if entry.type_id == FUEL
    ]
    assert len(fuel_entries) == 1
    assert fuel_entries[0].runs == 1
    assert fuel_entries[0].hours == pytest.approx(960 * 0.68 / 3600)


async def test_schedule_plan_over_pinned_assignments(chain_db):  # noqa: F811
    """The persisted side: the rendered plan's waves computed on render
    from the pinned assignments — per-run times re-derived from the SDE
    mirror and the export's pinned facility facts, durations scaled by
    the participants' CURRENT skills, budgets from live slot math. A
    purchased node's assignments never wave."""
    facilities = {
        "manufacturing": {
            "structure_type": "azbel",
            "te_rig": "none",
            "security_class": "low",
        },
        "reactions": {
            "structure_type": "tatara",
            "te_rig": "none",
            "security_class": "low",
        },
    }
    plan = BuildPlan(
        name="Scheduler fixture",
        target_type_id=TYPHOON,
        target_name="Typhoon",
        units=10,
        status="draft",
        corporation_id=98000001,
        participants_json=json.dumps([]),
        facilities_json=json.dumps(facilities),
        sources_json=None,
        source_query="",
        copy_seconds_per_run=None,
        copy_total_seconds=None,
        copy_facility_json=None,
        cycles_json="[]",
    )
    chain_db.add(plan)
    await chain_db.flush()

    def node(type_id, phase, activity_id, runs, jobs, name):
        row = BuildPlanNode(
            plan_id=plan.id,
            phase=phase,
            type_id=type_id,
            name=name,
            group_name=None,
            qty=runs,
            runs=runs,
            jobs=jobs,
            activity_id=activity_id,
            blueprint_type_id=type_id,
            blueprint_name=f"{name} Blueprint",
            products_per_run=1,
            max_production_limit=None,
            is_target=False,
            me=0,
            te=0,
            has_original=True,
            bpc_pool_runs=None,
            blueprint_owner_name=None,
            blueprint_location_name=None,
            job_seconds=0,
            total_seconds=0,
            install_json="{}",
            holds_gate=True,
            skills_json="[]",
            materials_json="[]",
            sourcing="build",
        )
        chain_db.add(row)
        return row

    fuel = node(FUEL, 1, 1, 2, 2, "Test Fuel Block")
    carbide = node(CARBIDE, 2, 11, 4, 2, "Tungsten Carbide")
    purchased = node(999, 1, 1, 5, 1, "Purchased Thing")
    purchased.sourcing = "purchase"
    await chain_db.flush()

    def assignment(row, character_id, runs, sizes):
        chain_db.add(
            BuildPlanAssignment(
                plan_id=plan.id,
                node_id=row.id,
                character_id=character_id,
                jobs=len(sizes),
                runs=runs,
                run_sizes_json=json.dumps(sizes),
            )
        )

    assignment(fuel, MAIN, 2, [1, 1])
    assignment(carbide, MAIN, 4, [2, 2])
    assignment(purchased, MAIN, 5, [5])
    await chain_db.commit()

    result = await schedule_plan(chain_db, plan=plan)

    # Two schedulable phases; the purchased node never waves.
    assert [p.phase for p in result.phases] == [1, 2]
    assert all(entry.type_id != 999 for wave in result.waves for entry in wave.jobs)
    # The fuel job's hours: 1,200s SDE × Azbel 0.80 hull × MAIN's live
    # 0.68 manufacturing multiplier.
    fuel_entries = [
        entry for wave in result.waves for entry in wave.jobs if entry.type_id == FUEL
    ]
    assert len(fuel_entries) == 2
    for entry in fuel_entries:
        assert entry.hours == pytest.approx(1200 * 0.80 * 0.68 / 3600)
    # The carbide: 1,800s × Tatara 0.75 reaction hull, no Reactions
    # skill on the fixture sheet (multiplier 1.0), 2 runs per job.
    carbide_entries = [
        entry for wave in result.waves for entry in wave.jobs if entry.type_id == CARBIDE
    ]
    assert len(carbide_entries) == 2
    for entry in carbide_entries:
        assert entry.hours == pytest.approx(2 * 1800 * 0.75 / 3600)
    # MAIN holds no slot skills in the fixture: budget 1 per pool, so
    # each phase's two jobs land in two waves.
    assert [len(wave.jobs) for wave in result.waves] == [1, 1, 1, 1]
    assert result.install_lists[MAIN] and all(
        isinstance(entry, InstallEntry) for entry in result.install_lists[MAIN]
    )


async def test_schedule_plan_drops_dead_upstream(chain_db):  # noqa: F811
    """A purchase-marked consumer kills its whole upstream from the
    calendar (owner direction 2026-12-16, the plan-2 find): the
    necessity walk the sourcing math owns gates the scheduler — a
    dead node's build is work the plan will never need, gating on
    inputs that will never exist. The still-needed build nodes
    schedule as before."""
    facilities = {
        "manufacturing": {
            "structure_type": "azbel",
            "te_rig": "none",
            "security_class": "low",
        },
        "reactions": {
            "structure_type": "tatara",
            "te_rig": "none",
            "security_class": "low",
        },
    }
    plan = BuildPlan(
        name="Dead upstream fixture",
        target_type_id=TYPHOON,
        target_name="Typhoon",
        units=10,
        status="draft",
        corporation_id=98000001,
        participants_json=json.dumps([]),
        facilities_json=json.dumps(facilities),
        sources_json=None,
        source_query="",
        copy_seconds_per_run=None,
        copy_total_seconds=None,
        copy_facility_json=None,
        cycles_json="[]",
    )
    chain_db.add(plan)
    await chain_db.flush()

    def node(type_id, phase, activity_id, runs, jobs, name, demands):
        row = BuildPlanNode(
            plan_id=plan.id,
            phase=phase,
            type_id=type_id,
            name=name,
            group_name=None,
            qty=runs,
            runs=runs,
            jobs=jobs,
            activity_id=activity_id,
            blueprint_type_id=type_id,
            blueprint_name=f"{name} Blueprint",
            products_per_run=1,
            max_production_limit=None,
            is_target=False,
            me=0,
            te=0,
            has_original=True,
            bpc_pool_runs=None,
            blueprint_owner_name=None,
            blueprint_location_name=None,
            job_seconds=0,
            total_seconds=0,
            install_json="{}",
            holds_gate=True,
            skills_json="[]",
            materials_json=json.dumps(demands),
            sourcing="build",
        )
        chain_db.add(row)
        return row

    def demand(type_id, qty):
        return {
            "type_id": type_id,
            "name": "fixture",
            "base_qty": qty,
            "required_qty": qty,
            "buildable": True,
            "category_name": None,
            "group_name": None,
        }

    # target → CPG (buildable edge); CPG → carbide; carbide → fuel.
    target = node(
        TYPHOON, 3, 1, 10, 5, "Typhoon", [demand(CPG, 1)]
    )
    target.is_target = True
    cpg = node(CPG, 2, 1, 1, 1, "Capital Power Generator", [demand(CARBIDE, 100)])
    carbide = node(CARBIDE, 1, 11, 2, 2, "Tungsten Carbide", [demand(FUEL, 2)])
    fuel = node(FUEL, 0, 11, 2, 2, "Test Fuel Block", [])
    # The purchase that kills the upstream: the CPG is acquired, so
    # the carbide and fuel builds (still build-marked!) are dead.
    cpg.sourcing = "purchase"
    await chain_db.flush()

    def assignment(row, character_id, runs, sizes):
        chain_db.add(
            BuildPlanAssignment(
                plan_id=plan.id,
                node_id=row.id,
                character_id=character_id,
                jobs=len(sizes),
                runs=runs,
                run_sizes_json=json.dumps(sizes),
            )
        )

    assignment(target, MAIN, 10, [2, 2, 2, 2, 2])
    assignment(cpg, MAIN, 1, [1])
    assignment(carbide, MAIN, 2, [1, 1])
    assignment(fuel, MAIN, 2, [1, 1])
    await chain_db.commit()

    result = await schedule_plan(chain_db, plan=plan)

    scheduled = [entry.type_id for wave in result.waves for entry in wave.jobs]
    # The target still builds; the purchased CPG and its dead upstream
    # (carbide, fuel — still build-marked) never schedule.
    assert TYPHOON in scheduled
    assert CPG not in scheduled
    assert CARBIDE not in scheduled
    assert FUEL not in scheduled
    # And the phases: the dead upstream phases left the calendar.
    assert [p.phase for p in result.phases] == [3]
