"""M9's lifecycle variant, slice 2 tests: the invention retry loop —
the batch re-arm counted from synced jobs. The pure arithmetic (the
memoryless re-arm at the remaining need, the budget ceiling, the
escalation candidate, residue both directions), the batch attribution
(boundary rule, frozen settled history, overflow opening owner-
installed batches), the tick's pass (the status ladder, the all-
terminal settle decision, the re-arm and its quiet rules, exhaustion
at the ceiling with the owner decision, oldest-plan attribution), the
owner's actions (cancel, extend, buy, descope, resume), and the
surfaces (the Invention tab, the Wave installs tab's batch cards,
the notification boxes).

Golden values: the Trimark recipe at p 0.34, confidence 0.80 — 3
successes buy 12 attempts (P(≥3) 83%); the remaining-need re-arms are
4 attempts for 1 success and 8 for 2; the ×2 budget ceiling is 24.
Re-arms follow the plan's pinned decryptor (owner direction
2026-12-17): a pinned Optimized Attainment (×1.9, +2 runs) re-arms at
p 0.646 banking 3 runs per success."""

import json
from dataclasses import asdict
from datetime import timedelta

import pytest
import respx
from sqlalchemy import select

from app.db import utc_now
from app.invention import (
    DECRYPTORS,
    ChainMaterial,
    InventionFacts,
    overlay_input_demands,
    plan_invention,
)
from app.invention_loop import (
    DECISIONS,
    BlueprintLoop,
    assign_invention_batches,
    budget_ceiling,
    cancel_pending_rearm,
    decide_loop,
    invention_consumed_demands,
    invention_loop_pass,
    invention_loop_view,
    rearm_proposal,
    stranded_materials,
)
from app.models import (
    BuildPlan,
    BuildPlanInventionBatch,
    BuildPlanInventionState,
    BuildPlanNotification,
    IndustryJob,
)
from tests.test_invention import (
    TRIMARK_RECIPE,
    TRIMARK_T1_BP,
    TRIMARK_T2_BP,
)
from tests.test_planner_chain import chain_db  # noqa: F401  (fixture)
from tests.test_planner_plan import MAIN, planner_db  # noqa: F401  (fixture)
from tests.test_wave_surface import _login, _manual_plan

# The Trimark overlay's pinned arithmetic (p 0.34, confidence 0.80).
ATTEMPTS_3 = 12  # P(≥3) = 83%
ATTEMPTS_1 = 4  # the remaining-1 re-arm, P(≥1) = 81%
ATTEMPTS_2 = 8  # the remaining-2 re-arm


def _overlay(runs_needed: int = 3):
    return plan_invention(TRIMARK_RECIPE, runs_needed=runs_needed, confidence=0.80)


def _pin(overlay) -> str:
    return json.dumps({str(overlay.blueprint_type_id): asdict(overlay)})


async def _plan(db, *, status: str = "active", runs_needed: int = 3) -> BuildPlan:
    """A plan carrying one Trimark invention overlay — the loop reads
    the plan row and the synced jobs, nothing else."""
    overlay = _overlay(runs_needed)
    plan = BuildPlan(
        name="Invention loop fixture",
        target_type_id=TRIMARK_T2_BP,
        target_name="Large Trimark Armor Pump II",
        units=runs_needed,
        status=status,
        corporation_id=98000001,
        participants_json=json.dumps([{"character_id": MAIN, "name": "Test Pilot"}]),
        facilities_json=json.dumps({}),
        source_query="",
        cycles_json="[]",
        invention_json=_pin(overlay),
        activated_at=utc_now() if status == "active" else None,
    )
    db.add(plan)
    await db.flush()
    return plan


def _job(
    plan: BuildPlan,
    job_id: int,
    *,
    runs: int,
    status: str = "delivered",
    successes: int | None = None,
    start=None,
    installer: int = MAIN,
) -> IndustryJob:
    return IndustryJob(
        owner_type="character",
        owner_id=installer,
        job_id=job_id,
        installer_id=installer,
        activity_id=8,
        blueprint_type_id=TRIMARK_T1_BP,
        runs=runs,
        successful_runs=(
            successes
            if successes is not None
            else (runs if status == "delivered" else None)
        ),
        status=status,
        start_date=start or plan.created_at + timedelta(minutes=5),
        end_date=None,
        station_id=None,
    )


async def _batches(db, plan_id: int) -> list[BuildPlanInventionBatch]:
    return (
        (
            await db.execute(
                select(BuildPlanInventionBatch)
                .where(BuildPlanInventionBatch.plan_id == plan_id)
                .order_by(BuildPlanInventionBatch.sequence)
            )
        )
        .scalars()
        .all()
    )


async def _notifications(db, plan_id: int) -> list[BuildPlanNotification]:
    return (
        (
            await db.execute(
                select(BuildPlanNotification).where(
                    BuildPlanNotification.plan_id == plan_id
                )
            )
        )
        .scalars()
        .all()
    )


# --- Pure: the loop's arithmetic ----------------------------------------------------


def test_rearm_proposal_is_memoryless():
    """The re-arm is the SAME binomial the export purchase used: the
    remaining need at the confidence target, never an escalation —
    1 remaining success buys 4 attempts at p 0.34 / 80%, 2 buys 8."""
    overlay = _overlay()
    for remaining, attempts in ((1, ATTEMPTS_1), (2, ATTEMPTS_2)):
        proposal = rearm_proposal(overlay, remaining_runs=remaining)
        assert proposal.attempts == attempts
        assert proposal.successes_target == remaining
        assert proposal.probability == pytest.approx(0.34)
        assert proposal.runs_per_success == 1
        assert proposal.decryptor is None


def test_rearm_proposal_follows_the_pinned_decryptor():
    """The re-arm runs at the plan's PINNED decryptor, never a
    different one (owner direction 2026-12-17 — one decryptor for the
    plan's life): a pinned Optimized Attainment (×1.9, +2 runs) re-arms
    at p 0.646 banking 3 runs per success — 3 remaining runs need 1
    success in 2 attempts, the same binomial the export purchase
    used."""
    overlay = plan_invention(
        TRIMARK_RECIPE,
        runs_needed=3,
        confidence=0.80,
        decryptor=DECRYPTORS["Optimized Attainment"],
    )
    proposal = rearm_proposal(overlay, remaining_runs=3)
    assert proposal.decryptor is not None
    assert proposal.decryptor.name == "Optimized Attainment"
    assert proposal.probability == pytest.approx(0.646)
    assert proposal.runs_per_success == 3
    assert proposal.successes_target == 1
    assert proposal.attempts == 2


def test_budget_ceiling_is_twice_the_purchase():
    """The settle decision of record: the ceiling is twice the
    export-time attempt purchase — one full re-arm fits, deeper
    under-delivery surfaces the decision."""
    assert budget_ceiling(_overlay()) == ATTEMPTS_3 * 2


def test_escalate_decision_is_gone():
    """The escalate option no longer exists (owner direction
    2026-12-17: re-arms follow the plan's pinned decryptor, and the
    exhaustion prompt never offers a different one) — decide_loop
    reads it as unknown and refuses."""
    assert "escalate" not in DECISIONS


def test_stranded_materials_track_unconsumed_provision():
    """Residue when the loop halts short: the provisioned inputs minus
    what the consumed attempts used — half the attempts consumed
    strands half the datacores; everything consumed strands nothing."""
    overlay = plan_invention(
        TRIMARK_RECIPE,
        runs_needed=3,
        confidence=0.80,
        facts=InventionFacts(
            materials=(
                ChainMaterial(type_id=20171, quantity_per_run=2),
                ChainMaterial(type_id=20416, quantity_per_run=2),
            ),
            skills=(),
            duration_seconds=3600,
        ),
    )
    assert overlay.expected_materials == ((20171, 24), (20416, 24))
    assert stranded_materials(overlay, ATTEMPTS_3) == []
    assert stranded_materials(overlay, ATTEMPTS_3 // 2) == [
        (20171, 12),
        (20416, 12),
    ]


def test_assign_invention_batches_boundary_frozen_overflow():
    """The attribution rule: a job belongs to the open row with the
    latest boundary at or before its start; a settled row's frozen job
    set is history (its jobs re-count for nothing); installs past a
    closed row are overflow — the pass's owner-installed cue."""

    base = utc_now()
    rows = [
        BuildPlanInventionBatch(
            id=1,
            plan_id=1,
            blueprint_type_id=TRIMARK_T2_BP,
            sequence=1,
            attempts=ATTEMPTS_3,
            runs_per_success=1,
            successes_target=3,
            status="settled",
            attempts_installed=ATTEMPTS_3,
            successes=2,
            job_keys_json=json.dumps(["character:1:11"]),
            armed_at=base - timedelta(hours=2),
            settled_at=base - timedelta(hours=1),
        ),
        BuildPlanInventionBatch(
            id=2,
            plan_id=1,
            blueprint_type_id=TRIMARK_T2_BP,
            sequence=2,
            attempts=ATTEMPTS_1,
            runs_per_success=1,
            successes_target=1,
            status="pending",
            armed_at=base - timedelta(hours=1),
        ),
    ]
    frozen_job = IndustryJob(
        owner_type="character", owner_id=1, job_id=11, installer_id=1,
        activity_id=8, blueprint_type_id=TRIMARK_T1_BP, runs=6,
        successful_runs=2, status="delivered",
        start_date=base - timedelta(hours=2), end_date=None, station_id=None,
    )
    rearm_job = IndustryJob(
        owner_type="character", owner_id=1, job_id=12, installer_id=1,
        activity_id=8, blueprint_type_id=TRIMARK_T1_BP, runs=ATTEMPTS_1,
        successful_runs=None, status="active",
        start_date=base - timedelta(minutes=30), end_date=None, station_id=None,
    )
    straggler = IndustryJob(
        owner_type="character", owner_id=1, job_id=13, installer_id=1,
        activity_id=8, blueprint_type_id=TRIMARK_T1_BP, runs=2,
        successful_runs=1, status="delivered",
        start_date=base - timedelta(hours=1, minutes=30), end_date=None,
        station_id=None,
    )
    assignment, overflow = assign_invention_batches(
        [frozen_job, rearm_job, straggler], rows
    )
    # The frozen job counts for nothing (its facts are materialized);
    # the re-arm's install joins its pending row; the straggler started
    # after the settled boundary but is not in its frozen set —
    # overflow, never a reopening of history.
    assert assignment == {1: [], 2: [rearm_job]}
    assert overflow == [straggler]


# --- The pass -----------------------------------------------------------------------


@pytest.mark.usefixtures("planner_db")
async def test_pass_creates_the_purchase_and_waits(db_session):
    """The export purchase materializes lazily at the first ACTIVE
    pass (drafts never execute): sequence 1, pending, the overlay's
    bought attempts — and no re-arm before anything installs."""
    plan = await _plan(db_session)
    written = await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    assert written == []
    rows = await _batches(db_session, plan.id)
    assert [(row.sequence, row.status, row.attempts) for row in rows] == [
        (1, "pending", ATTEMPTS_3)
    ]


@pytest.mark.usefixtures("planner_db")
async def test_pass_settles_and_rearms_with_cause(db_session):
    """The loop's whole point: a settled batch that under-delivered
    (2 of 3 successes) re-arms the memoryless remainder (1 success, 4
    attempts) with the settle cause on the row and the nudge in the
    notification; a second pass changes nothing (the pending row IS
    the quiet rule)."""
    plan = await _plan(db_session)
    db_session.add_all(
        [
            _job(plan, 11, runs=6, successes=1),
            _job(plan, 12, runs=6, successes=1),
        ]
    )
    await db_session.commit()
    written = await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    rows = await _batches(db_session, plan.id)
    assert [(row.sequence, row.status, row.successes) for row in rows] == [
        (1, "settled", 2),
        (2, "pending", None),
    ]
    rearm = rows[1]
    assert rearm.attempts == ATTEMPTS_1
    assert rearm.successes_target == 1
    assert rearm.cause == "batch 1 settled 2 of 3 successes"
    assert rearm.runs_per_success == 1
    assert [row.kind for row in written] == ["invention_rearm"]
    payload = json.loads(written[0].payload_json)
    assert payload["blueprint_id"] == TRIMARK_T2_BP
    assert payload["blueprint"] == "Large Trimark Armor Pump II Blueprint"
    assert payload["batch"] == 2
    assert payload["attempts"] == ATTEMPTS_1
    assert payload["cause"] == rearm.cause

    # The idempotence pass: no new rows, no new notifications.
    written_again = await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    assert written_again == []
    assert len(await _batches(db_session, plan.id)) == 2
    assert len(await _notifications(db_session, plan.id)) == 1


@pytest.mark.usefixtures("planner_db")
async def test_pass_blocks_rearm_while_attempts_fly(db_session):
    """The memoryless checkpoint: nothing re-arms while attempts are
    still in flight — re-arming mid-batch double-spends."""
    plan = await _plan(db_session)
    db_session.add_all(
        [
            _job(plan, 11, runs=6, successes=2),
            _job(plan, 12, runs=6, status="active"),
        ]
    )
    await db_session.commit()
    written = await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    assert written == []
    rows = await _batches(db_session, plan.id)
    assert [(row.sequence, row.status) for row in rows] == [(1, "installed")]
    assert rows[0].attempts_installed == ATTEMPTS_3


@pytest.mark.usefixtures("planner_db")
async def test_pass_cancelled_jobs_settle_at_zero(db_session):
    """A cancelled attempt counts zero successes but never blocks: the
    batch settles all-terminal, and the shortfall re-arms."""
    plan = await _plan(db_session)
    db_session.add(
        _job(plan, 11, runs=ATTEMPTS_3, successes=1, status="cancelled")
    )
    await db_session.commit()
    await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    rows = await _batches(db_session, plan.id)
    assert [(row.sequence, row.status, row.successes) for row in rows] == [
        (1, "settled", 0),
        (2, "pending", None),
    ]
    assert rows[1].attempts == ATTEMPTS_3  # 3 successes still needed


@pytest.mark.usefixtures("planner_db")
async def test_pass_skips_draft_and_sales(db_session):
    """Drafts never execute; plans past the build (sales, #387) are
    done building — neither materializes a ledger."""
    for status in ("draft", "sales"):
        plan = await _plan(db_session, status=status)
        written = await invention_loop_pass(db_session, plan=plan)
        await db_session.commit()
        assert written == []
        assert await _batches(db_session, plan.id) == []


@pytest.mark.usefixtures("planner_db")
async def test_pass_exhausts_at_the_ceiling(db_session):
    """The budget ceiling: cumulative attempts plus the proposal past
    twice the purchase stops the loop and surfaces the owner decision
    — one notification, the quiet rule; no armed row, ever, past the
    ceiling by the loop's own hand."""
    plan = await _plan(db_session)
    # Batch 1: 12 attempts, zero successes — the re-arm (12 more)
    # lands exactly ON the ceiling (24 ≤ 24): the boundary arms.
    db_session.add(_job(plan, 11, runs=ATTEMPTS_3, successes=0))
    await db_session.commit()
    await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    rows = await _batches(db_session, plan.id)
    assert [(row.sequence, row.status) for row in rows] == [
        (1, "settled"),
        (2, "pending"),
    ]
    assert rows[1].attempts == ATTEMPTS_3

    # Batch 2 installs and delivers nothing: 24 spent, the next
    # proposal (12) would pass the ceiling — exhaustion.
    db_session.add(
        _job(
            plan,
            12,
            runs=ATTEMPTS_3,
            successes=0,
            start=rows[1].armed_at + timedelta(minutes=5),
        )
    )
    await db_session.commit()
    written = await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    assert [row.kind for row in written] == ["invention_decision"]
    payload = json.loads(written[0].payload_json)
    assert payload["spent"] == ATTEMPTS_3 * 2
    assert payload["ceiling"] == ATTEMPTS_3 * 2
    assert payload["remaining_successes"] == 3
    assert payload["needed_attempts"] == ATTEMPTS_3
    rows = await _batches(db_session, plan.id)
    assert len(rows) == 2  # nothing armed past the ceiling
    assert rows[1].status == "settled"

    # The second pass does not re-notify (the unique constraint IS the
    # quiet rule): the re-arm nudge from the first pass and the
    # decision nudge stand, nothing more.
    written_again = await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    assert written_again == []
    notes = await _notifications(db_session, plan.id)
    assert sorted(row.kind for row in notes) == [
        "invention_decision",
        "invention_rearm",
    ]


@pytest.mark.usefixtures("planner_db")
async def test_pass_attributes_jobs_oldest_plan_first(db_session):
    """The one-claim rule's invention half: an older non-terminal plan
    with the same invention source owns the attempts — the younger
    plan's loop sees nothing install."""
    older = await _plan(db_session)
    db_session.add(_job(older, 11, runs=ATTEMPTS_3, successes=3))
    await db_session.commit()
    await invention_loop_pass(db_session, plan=older)
    await db_session.commit()

    younger = await _plan(db_session)
    db_session.add(
        _job(
            younger,
            21,
            runs=4,
            successes=1,
            start=younger.created_at + timedelta(minutes=5),
        )
    )
    await db_session.commit()
    await invention_loop_pass(db_session, plan=younger)
    await db_session.commit()
    rows = await _batches(db_session, younger.id)
    # The purchase row exists (pending) but no jobs joined it, and no
    # settle or re-arm fired — the attempts are the older plan's.
    assert [(row.sequence, row.status, row.attempts_installed) for row in rows] == [
        (1, "pending", None)
    ]


@pytest.mark.usefixtures("planner_db")
async def test_pass_opens_owner_installed_batches(db_session):
    """Installs outside any open proposal (after a cancelled re-arm)
    open their own batch — reality is the ledger, proposals are
    advisory."""
    plan = await _plan(db_session)
    db_session.add(_job(plan, 11, runs=ATTEMPTS_3, successes=2))
    await db_session.commit()
    await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    await cancel_pending_rearm(db_session, plan, TRIMARK_T2_BP)
    await db_session.commit()

    halted = _job(
        plan, 12, runs=2, successes=2, start=utc_now() + timedelta(minutes=1)
    )
    db_session.add(halted)
    await db_session.commit()
    await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    rows = await _batches(db_session, plan.id)
    assert [(row.sequence, row.status) for row in rows] == [
        (1, "settled"),
        (2, "cancelled"),
        (3, "settled"),
    ]
    assert rows[2].attempts == 2
    assert rows[2].successes == 2
    assert rows[2].cause is None  # owner-installed — no proposal to name


@pytest.mark.usefixtures("planner_db")
async def test_pass_withdraws_a_rearm_whose_target_was_met(db_session):
    """A pending re-arm whose remaining need was covered another way
    (a straggler success the arm's tick never saw) withdraws — the
    card does not linger past the loop's purpose."""
    plan = await _plan(db_session)
    db_session.add(_job(plan, 11, runs=ATTEMPTS_3, successes=2))
    await db_session.commit()
    await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    rows = await _batches(db_session, plan.id)
    assert rows[1].status == "pending"

    # A straggler that STARTED before the re-arm armed (sync lag) with
    # the covering success: overflow by the frozen rule, its own
    # batch, and the target met. Its start sits between the plan's
    # export (the join's floor) and the re-arm's arm time.
    straggler_start = plan.created_at + (rows[1].armed_at - plan.created_at) / 2
    db_session.add(
        _job(
            plan,
            12,
            runs=1,
            successes=1,
            start=straggler_start,
        )
    )
    await db_session.commit()
    await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    rows = await _batches(db_session, plan.id)
    assert [(row.sequence, row.status) for row in rows] == [
        (1, "settled"),
        (2, "cancelled"),
        (3, "settled"),
    ]
    assert "withdrawn" in rows[1].cause


# --- The owner's actions ------------------------------------------------------------


@pytest.mark.usefixtures("planner_db")
async def test_cancel_halts_and_resume_rearms(db_session):
    """The ✕ declines the proposal and halts the loop; resume
    re-engages it — the quick cancel is recoverable, unlike the
    decisions of record."""
    plan = await _plan(db_session)
    db_session.add(_job(plan, 11, runs=ATTEMPTS_3, successes=2))
    await db_session.commit()
    await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()

    assert await cancel_pending_rearm(db_session, plan, TRIMARK_T2_BP) is True
    await db_session.commit()
    state = (
        await db_session.execute(
            select(BuildPlanInventionState).where(
                BuildPlanInventionState.plan_id == plan.id
            )
        )
    ).scalar_one()
    assert state.halted == "cancelled"
    rows = await _batches(db_session, plan.id)
    assert rows[1].status == "cancelled"

    # A halted loop never auto-arms, even with everything settled.
    await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    assert len(await _batches(db_session, plan.id)) == 2

    assert await decide_loop(db_session, plan, TRIMARK_T2_BP, "resume") is True
    await db_session.commit()
    rows = await _batches(db_session, plan.id)
    assert [(row.sequence, row.status) for row in rows] == [
        (1, "settled"),
        (2, "cancelled"),
        (3, "pending"),
    ]
    assert rows[2].attempts == ATTEMPTS_1
    await db_session.refresh(state)
    assert state.halted is None


@pytest.mark.usefixtures("planner_db")
async def test_extend_arms_past_the_ceiling(db_session):
    """Extend is the only way past the ceiling: it arms the blocked
    proposal (the armed row IS the extension's record), and a further
    shortfall is a new decision — the loop re-blocks, never
    auto-escalates."""
    plan = await _plan(db_session)
    db_session.add(_job(plan, 11, runs=ATTEMPTS_3, successes=0))
    await db_session.commit()
    await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    db_session.add(
        _job(
            plan,
            12,
            runs=ATTEMPTS_3,
            successes=0,
            start=(await _batches(db_session, plan.id))[1].armed_at
            + timedelta(minutes=5),
        )
    )
    await db_session.commit()
    await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    assert len(await _batches(db_session, plan.id)) == 2  # blocked

    assert await decide_loop(db_session, plan, TRIMARK_T2_BP, "extend") is True
    await db_session.commit()
    rows = await _batches(db_session, plan.id)
    assert len(rows) == 3
    assert rows[2].status == "pending"
    assert rows[2].attempts == ATTEMPTS_3
    assert rows[2].cause.startswith("budget extended — batch 2 settled")

    # The extension's batch delivers nothing again: the loop stops at
    # the ceiling once more (a NEW decision, not a silent one).
    db_session.add(
        _job(
            plan,
            13,
            runs=ATTEMPTS_3,
            successes=0,
            start=rows[2].armed_at + timedelta(minutes=5),
        )
    )
    await db_session.commit()
    await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    assert len(await _batches(db_session, plan.id)) == 3


@pytest.mark.usefixtures("planner_db")
async def test_buy_and_descope_are_decisions_of_record(db_session):
    """Buy and descope halt the loop terminally — resume does not
    reverse a decision of record (a Re-run fork is that path), and the
    remaining need stays derivable on the surface."""
    plan = await _plan(db_session)
    db_session.add(_job(plan, 11, runs=ATTEMPTS_3, successes=1))
    await db_session.commit()
    await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()

    assert await decide_loop(db_session, plan, TRIMARK_T2_BP, "descope") is True
    await db_session.commit()
    await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()
    state = (
        await db_session.execute(
            select(BuildPlanInventionState).where(
                BuildPlanInventionState.plan_id == plan.id
            )
        )
    ).scalar_one()
    assert state.halted == "descope"

    # Resume refuses: the decision stands.
    assert await decide_loop(db_session, plan, TRIMARK_T2_BP, "resume") is True
    await db_session.commit()
    await db_session.refresh(state)
    assert state.halted == "descope"

    # The view still reads the halt with the remaining need.
    view = await invention_loop_view(db_session, plan=plan)
    entry = view["blueprints"][0]
    assert entry["halted"] == "descope"
    assert entry["totals"]["remaining_runs"] == 2
    assert entry["totals"]["banked_runs"] == 1


@pytest.mark.usefixtures("planner_db")
async def test_loop_view_carries_the_setup_sheet(db_session):
    """The plan-display setup sheet on the batch cards: the run-in
    structure (whatever the caller resolves — the detail route's
    chain reads its own invention pin first, #236), the decryptor's
    yield line, the source BPC's pool path, and the claimed home
    container's input/output expectation."""
    from app.invention import DECRYPTORS

    overlay = plan_invention(
        TRIMARK_RECIPE, runs_needed=3, confidence=0.80,
        decryptor=DECRYPTORS["Attainment"],
    )
    plan = BuildPlan(
        name="Invention setup fixture",
        target_type_id=TRIMARK_T2_BP,
        target_name="Large Trimark Armor Pump II",
        units=3,
        status="active",
        corporation_id=98000001,
        participants_json=json.dumps([{"character_id": MAIN, "name": "Test Pilot"}]),
        facilities_json=json.dumps({}),
        source_query="",
        cycles_json="[]",
        invention_json=json.dumps({str(overlay.blueprint_type_id): asdict(overlay)}),
        activated_at=utc_now(),
    )
    db_session.add(plan)
    await db_session.flush()
    view = await invention_loop_view(
        db_session,
        plan=plan,
        structure_name="Test Azbel",
        home_path="Test Station · Div 3 · __001",
        bp_paths={TRIMARK_T1_BP: "Amamake Prime · Div 5"},
    )
    entry = view["blueprints"][0]
    setup = entry["batches"][0]["setup"]
    assert setup["structure"] == "Test Azbel"
    assert setup["bp_path"] == "Amamake Prime · Div 5"
    assert setup["in_path"] == "Test Station · Div 3 · __001"
    assert setup["out_path"] == "Test Station · Div 3 · __001"
    # The decryptor's yield line: the overlay's pinned decryptor with
    # its modifiers.
    decryptor = DECRYPTORS["Attainment"]
    assert setup["decryptor_line"] == (
        f"{decryptor.name} — ×{decryptor.probability_multiplier:g} p"
        f" · ME {decryptor.me_modifier:+d}"
        f" · TE {decryptor.te_modifier:+d}"
        f" · runs {decryptor.runs_modifier:+d}"
    )


@pytest.mark.usefixtures("planner_db")
async def test_unknown_blueprint_and_decision_are_no_ops(db_session):
    """The server never trusts form construction: a blueprint the
    plan's overlays do not carry, or a decision outside the recorded
    set, changes nothing."""
    plan = await _plan(db_session)
    assert await cancel_pending_rearm(db_session, plan, 999) is False
    assert await decide_loop(db_session, plan, 999, "extend") is False
    assert await decide_loop(db_session, plan, TRIMARK_T2_BP, "gamble") is False
    await db_session.commit()
    assert await _batches(db_session, plan.id) == []


# --- The surfaces -------------------------------------------------------------------


async def _active_invention_plan(db, *, successes: int) -> BuildPlan:
    """The wave-surface manual plan carrying a Trimark overlay and one
    settled batch of the bought attempts (`successes` of 3) — the
    detail render's substrate (nodes and assignments from
    _manual_plan, the loop state from the pass)."""
    plan_id = await _manual_plan(db)
    plan = await db.get(BuildPlan, plan_id)
    plan.invention_json = _pin(_overlay())
    plan.status = "active"
    plan.activated_at = utc_now() - timedelta(hours=2)
    db.add(
        IndustryJob(
            owner_type="character",
            owner_id=MAIN,
            job_id=31,
            installer_id=MAIN,
            activity_id=8,
            blueprint_type_id=TRIMARK_T1_BP,
            runs=ATTEMPTS_3,
            successful_runs=successes,
            status="delivered",
            start_date=plan.created_at + timedelta(minutes=5),
            end_date=None,
            station_id=None,
        )
    )
    await db.commit()
    await invention_loop_pass(db, plan=plan)
    await db.commit()
    return plan


@respx.mock
async def test_detail_renders_the_invention_surfaces(client, chain_db):  # noqa: F811
    """The plan detail carries the loop: the Invention tab (the facts
    line with the p breakdown, the batch ledger, the budget), the
    Wave installs tab's batch cards with the cancellable re-arm, and
    the notification boxes for the re-arm nudge."""
    plan = await _active_invention_plan(chain_db, successes=2)

    await _login(client)
    response = await client.get(f"/plans/{plan.id}")
    assert response.status_code == 200
    body = response.text
    # The tab strip and the Invention panel.
    assert f'href="/plans/{plan.id}?tab=invention"' in body
    assert "Large Trimark Armor Pump II Blueprint" in body
    assert "p 0.34 → 0.34" in body
    assert f"budget {ATTEMPTS_3} of {ATTEMPTS_3 * 2} attempts" in body
    assert "batch 1 settled 2 of 3 successes" in body
    # The invention panel lives on the Invention tab alone (owner
    # direction 2026-12-18: the Waves tab carries the job schedule
    # only) — the re-arm's cancel rides the tab's pending row.
    assert f'action="/plans/{plan.id}/invention/{TRIMARK_T2_BP}/cancel"' in body
    assert 'aria-label="Cancel re-arm"' in body
    # The re-arm nudge's notification box.
    assert "Invention re-armed — Large Trimark Armor Pump II Blueprint batch 2" in body


@respx.mock
async def test_detail_invention_window_reads_the_pinned_facility(client, chain_db):  # noqa: F811
    """#442's window on the detail: the Invention tab's per-attempt
    label reads the invention facility pin's hull × the pool's best
    invention skill × the fitted lab rig — never raw SDE a8. The pin
    reproduces the live Sotiyo fit (the six synced invention jobs'
    constants of record): 96,000 × 0.70 × 0.85 × 0.62 = 35,414s →
    9.8 h, where the raw-SDE display read 26.7 h (~2.7× reality)."""
    plan_id = await _manual_plan(chain_db)
    plan = await chain_db.get(BuildPlan, plan_id)
    plan.invention_json = _pin(
        plan_invention(
            TRIMARK_RECIPE,
            runs_needed=3,
            confidence=0.80,
            # The Algos blueprint's a8 — the synced-job pin of record.
            facts=InventionFacts(
                materials=(),
                skills=(),
                duration_seconds=96_000,
            ),
        )
    )
    # The XL-Set Laboratory Optimization I as a #436-shape pin: the
    # decoded facts an export freezes (te base −20, standard security
    # ×1.9 at lowsec → −38%).
    plan.facilities_json = json.dumps(
        {
            "invention": {
                "structure_name": "Amamake - Test Sotiyo",
                "structure_type": "sotiyo",
                "security_class": "low",
                "rigs": [
                    {
                        "type_id": 37179,
                        "name": "Standup XL-Set Laboratory Optimization I",
                        "family": "lab",
                        "size": "XL",
                        "tier": "t1",
                        "faction": False,
                        "me_base": 0.0,
                        "te_base": 20.0,
                        "calibration": 100,
                        "security": {"high": 1.0, "low": 1.9, "null": 2.1},
                        "refine_base": 0.0,
                    }
                ],
            }
        }
    )
    plan.status = "active"
    plan.activated_at = utc_now() - timedelta(hours=2)
    await chain_db.commit()
    await invention_loop_pass(chain_db, plan=plan)
    await chain_db.commit()

    await _login(client)
    response = await client.get(f"/plans/{plan.id}?tab=invention")
    assert response.status_code == 200
    assert "9.8 h per attempt" in response.text
    # The raw-SDE read is gone.
    assert "26.7 h per attempt" not in response.text


@respx.mock
async def test_detail_renders_the_decision_row_when_exhausted(client, chain_db):  # noqa: F811
    """The exhaustion prompt renders in the Invention section with the
    three recorded choices — escalate never renders (owner direction
    2026-12-17: re-arms follow the plan's pinned decryptor) — and the
    decision POST route acts."""
    plan = await _active_invention_plan(chain_db, successes=0)
    # The boundary re-arm (12 more, exactly on the 24 ceiling) also
    # delivers nothing: 24 spent, the next proposal passes the
    # ceiling — the decision row.
    rows = await _batches(chain_db, plan.id)
    chain_db.add(
        IndustryJob(
            owner_type="character",
            owner_id=MAIN,
            job_id=32,
            installer_id=MAIN,
            activity_id=8,
            blueprint_type_id=TRIMARK_T1_BP,
            runs=ATTEMPTS_3,
            successful_runs=0,
            status="delivered",
            start_date=rows[1].armed_at + timedelta(minutes=5),
            end_date=None,
            station_id=None,
        )
    )
    await chain_db.commit()
    await invention_loop_pass(chain_db, plan=plan)
    await chain_db.commit()

    await _login(client)
    response = await client.get(f"/plans/{plan.id}?tab=invention")
    assert response.status_code == 200
    body = response.text
    assert "Invention budget exhausted" in body
    assert f"{ATTEMPTS_3 * 2} attempts spent" in body
    assert 'value="extend"' in body
    assert 'value="escalate"' not in body
    assert 'value="buy"' in body
    assert 'value="descope"' in body
    # The exhaustion nudge rides the notification boxes.
    assert "Invention budget exhausted — Large Trimark Armor Pump II Blueprint" in body

    # The decision POST acts on the loop.
    response = await client.post(
        f"/plans/{plan.id}/invention/{TRIMARK_T2_BP}/decision",
        data={"decision": "extend", "tab": "invention"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    rows = await _batches(chain_db, plan.id)
    assert len(rows) == 3
    assert rows[2].status == "pending"


@respx.mock
async def test_cancel_route_declines_the_rearm(client, chain_db):  # noqa: F811
    """The installs tab's ✕ POSTs the cancel: the proposal is
    cancelled, the loop halted, and the redirect lands on the tab the
    viewer acted from."""
    plan = await _active_invention_plan(chain_db, successes=2)

    await _login(client)
    response = await client.post(
        f"/plans/{plan.id}/invention/{TRIMARK_T2_BP}/cancel",
        data={"tab": "installs"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "tab=installs" in response.headers["location"]
    rows = await _batches(chain_db, plan.id)
    assert rows[1].status == "cancelled"
    state = (
        await chain_db.execute(
            select(BuildPlanInventionState).where(
                BuildPlanInventionState.plan_id == plan.id
            )
        )
    ).scalar_one()
    assert state.halted == "cancelled"


# --- #216 slice 4: the invention-input consumed term -----------------------------


def test_invention_consumed_demands_bill_installed_attempts():
    """The invention-input consumed term (#216 slice 4): the batch
    ledger's installed attempts billed at their per-attempt inputs —
    the same overlay_input_demands basis the ceiling bill reads — so
    a mid-flight loop's remaining bill reads honest (the bought
    ceiling stays the haul target; the installed share retires from
    the gap). A loop with nothing installed contributes nothing."""
    overlay = _overlay(runs_needed=3)
    batch = BuildPlanInventionBatch(
        plan_id=1,
        blueprint_type_id=overlay.blueprint_type_id,
        sequence=1,
        attempts=overlay.attempts,
        runs_per_success=overlay.runs_per_success,
        successes_target=overlay.successes_needed,
        status="installed",
        attempts_installed=ATTEMPTS_3,
        armed_at=utc_now(),
    )
    loop = BlueprintLoop(
        blueprint_type_id=overlay.blueprint_type_id,
        overlay=overlay,
        rows=[batch],
        state=None,
        jobs=[],
        assignment={},
        overflow=[],
    )
    assert invention_consumed_demands({overlay.blueprint_type_id: loop}) == (
        overlay_input_demands(overlay, ATTEMPTS_3)
    )
    # Nothing installed: nothing consumed.
    batch.attempts_installed = 0
    assert invention_consumed_demands({overlay.blueprint_type_id: loop}) == {}
