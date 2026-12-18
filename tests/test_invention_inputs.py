"""#411: the invention inputs bill the worst case — the upper-bound
requirement and the over-100% meters.

The bill's contract (the 2026-12-17 decisions on the issue): the
acquisition rows carry the loop's own ceiling (twice the
confidence-sized attempt purchase — approximately the 99% binomial
bound at the pinned probability) so the producer moves materials into
the home container once, while invention runs; the datacores and the
pinned decryptor (and a T3 relic) are market lines; the T2 source-BPC
runs stay out (the copy layer owns them — the analysis walk's own
rule). The loop's settle re-derives the bill to the actual consumed
attempts, and the marking amend recomputes it additively
(apply_sourcing_math). The meters read provisioned against the need
and surplus stock reads as an honest over-100%, never a clamped bar.

Fixture: the Trimark overlay pinned with Optimized Attainment
(×1.9 p, +2 runs → 3 runs per success) and a two-datacore fact set —
runs_needed 3 buys 1 success in 2 attempts at p 0.646 / 80%, the
ceiling is 4, so the datacores (2 per attempt each) bill 8 at export
and re-derive to 4 once batch 1 settles."""

import json
from dataclasses import asdict
from datetime import timedelta

import pytest

from app.db import utc_now
from app.invention import (
    DECRYPTORS,
    INVENTION_BUDGET_FACTOR,
    ChainMaterial,
    InventionFacts,
    invention_ceiling_bill,
    overlay_input_demands,
    plan_invention,
)
from app.invention_loop import (
    BlueprintLoop,
    invention_current_bill,
    invention_loop_pass,
)
from app.models import (
    BuildPlan,
    BuildPlanInventionBatch,
    BuildPlanInventionState,
    BuildPlanMaterial,
    IndustryJob,
)
from app.plans import material_groups
from tests.test_invention import (
    JACKDAW_RECIPE,
    TRIMARK_RECIPE,
    TRIMARK_T1_BP,
    TRIMARK_T2_BP,
)
from tests.test_planner_plan import MAIN, planner_db  # noqa: F401  (fixture)

DATACORE_A = 20171
DATACORE_B = 20416
DECRYPTOR_TYPE = DECRYPTORS["Optimized Attainment"].type_id

# The pinned arithmetic: 1 success in 2 attempts at p 0.646 / 80%.
ATTEMPTS = 2
CEILING = ATTEMPTS * INVENTION_BUDGET_FACTOR


def _facts() -> InventionFacts:
    return InventionFacts(
        materials=(
            ChainMaterial(type_id=DATACORE_A, quantity_per_run=2),
            ChainMaterial(type_id=DATACORE_B, quantity_per_run=2),
        ),
        skills=(),
        duration_seconds=3600,
    )


def _overlay():
    return plan_invention(
        TRIMARK_RECIPE,
        runs_needed=3,
        confidence=0.80,
        decryptor=DECRYPTORS["Optimized Attainment"],
        facts=_facts(),
    )


def _pin(overlay) -> str:
    return json.dumps({str(overlay.blueprint_type_id): asdict(overlay)})


# --- Pure: the demand functions ------------------------------------------------------


def test_overlay_input_demands_bills_the_per_attempt_inputs():
    """Datacores at their per-attempt quantity and the pinned decryptor
    one per attempt; the T2 source-BPC run stays out — the copy layer
    owns its provisioning (the analysis walk's own rule)."""
    demands = overlay_input_demands(_overlay(), ATTEMPTS)
    assert demands == {
        DATACORE_A: 4,
        DATACORE_B: 4,
        DECRYPTOR_TYPE: 2,
    }
    assert TRIMARK_T1_BP not in demands


def test_overlay_input_demands_t3_relic_one_per_attempt():
    """Relic grades bill the relic itself per attempt (no decryptor
    applies) — the T3 mirror of the demand rule."""
    overlay = plan_invention(JACKDAW_RECIPE, runs_needed=60, confidence=0.80)
    demands = overlay_input_demands(overlay, 3)
    assert TRIMARK_T1_BP not in demands  # the T2 fixture type never rides along
    source = overlay.source.source_type_id
    assert demands.get(source) == 3
    assert DECRYPTOR_TYPE not in demands


def test_overlay_input_demands_empty_without_facts_or_decryptor():
    """The degraded readout never bills what it cannot see: a
    facts-less overlay without a pinned decryptor demands nothing, and
    a non-positive basis demands nothing."""
    bare = plan_invention(TRIMARK_RECIPE, runs_needed=3, confidence=0.80)
    assert overlay_input_demands(bare, ATTEMPTS) == {}
    assert overlay_input_demands(_overlay(), 0) == {}


def test_invention_ceiling_bill_twices_the_purchase():
    """The haul target is the loop's own runaway brake: twice the
    confidence-sized attempt purchase per material."""
    bill = invention_ceiling_bill([_overlay()])
    assert bill == {
        DATACORE_A: 2 * CEILING,
        DATACORE_B: 2 * CEILING,
        DECRYPTOR_TYPE: CEILING,
    }


# --- The loop's basis: ceiling while open, consumed once closed ----------------------


def _loop(overlay, rows=(), halted=None) -> BlueprintLoop:
    state = None
    if halted is not None:
        state = BuildPlanInventionState(
            plan_id=1, blueprint_type_id=overlay.blueprint_type_id, halted=halted
        )
    return BlueprintLoop(
        blueprint_type_id=overlay.blueprint_type_id,
        overlay=overlay,
        rows=list(rows),
        state=state,
        jobs=[],
        assignment={},
        overflow=[],
    )


def _settled_row(overlay, *, attempts, successes) -> BuildPlanInventionBatch:
    return BuildPlanInventionBatch(
        plan_id=1,
        blueprint_type_id=overlay.blueprint_type_id,
        sequence=1,
        attempts=attempts,
        runs_per_success=overlay.runs_per_success,
        successes_target=overlay.successes_needed,
        status="settled",
        attempts_installed=attempts,
        successes=successes,
        settled_at=utc_now(),
    )


def test_current_bill_reads_the_ceiling_while_open():
    """An open loop bills the haul target — the loop never needs a
    second trip under its own worst case."""
    overlay = _overlay()
    bill = invention_current_bill({overlay.blueprint_type_id: _loop(overlay)})
    assert bill[DATACORE_A] == 2 * CEILING
    assert bill[DECRYPTOR_TYPE] == CEILING


def test_current_bill_reads_consumed_once_closed():
    """A settled loop that met its target re-derives to the consumed
    attempts — the meters then read provisioned against the need, and
    surplus stock reads over-100%."""
    overlay = _overlay()
    row = _settled_row(overlay, attempts=ATTEMPTS, successes=1)
    bill = invention_current_bill({overlay.blueprint_type_id: _loop(overlay, [row])})
    assert bill[DATACORE_A] == 2 * ATTEMPTS
    assert bill[DECRYPTOR_TYPE] == ATTEMPTS


def test_current_bill_reads_consumed_when_halted():
    """An owner halt closes the loop the same way — the bill reads the
    consumed attempts, and the stranded provision surfaces beside it."""
    overlay = _overlay()
    row = _settled_row(overlay, attempts=1, successes=0)
    bill = invention_current_bill(
        {overlay.blueprint_type_id: _loop(overlay, [row], halted="buy")}
    )
    assert bill[DATACORE_A] == 2  # one attempt consumed
    assert bill[DECRYPTOR_TYPE] == 1


# --- The amend and the meters ---------------------------------------------------------


@pytest.mark.usefixtures("planner_db")
async def test_the_bill_flips_to_consumed_at_settle(db_session):
    """The loop pass settles batch 1 and the bill follows: the
    acquisition rows — written at the ceiling by the export — re-derive
    to the consumed attempts through the marking amend's own walk."""
    overlay = _overlay()
    plan = BuildPlan(
        name="Ceiling bill fixture",
        target_type_id=TRIMARK_T2_BP,
        target_name="Large Trimark Armor Pump II",
        units=3,
        status="active",
        corporation_id=98000001,
        participants_json=json.dumps([{"character_id": MAIN, "name": "Test Pilot"}]),
        facilities_json=json.dumps({}),
        source_query="",
        cycles_json="[]",
        invention_json=_pin(overlay),
        activated_at=utc_now(),
    )
    db_session.add(plan)
    await db_session.flush()
    datacore = BuildPlanMaterial(
        plan_id=plan.id,
        type_id=DATACORE_A,
        name="Datacore",
        required_qty=2 * CEILING,
        available_qty=2 * CEILING,
    )
    decryptor_line = BuildPlanMaterial(
        plan_id=plan.id,
        type_id=DECRYPTOR_TYPE,
        name="Optimized Attainment",
        required_qty=CEILING,
        available_qty=CEILING,
    )
    db_session.add_all([datacore, decryptor_line])
    db_session.add(
        IndustryJob(
            owner_type="character",
            owner_id=MAIN,
            job_id=11,
            installer_id=MAIN,
            activity_id=8,
            blueprint_type_id=TRIMARK_T1_BP,
            runs=ATTEMPTS,
            successful_runs=1,
            status="delivered",
            start_date=plan.created_at + timedelta(minutes=5),
            end_date=None,
            station_id=None,
        )
    )
    await db_session.commit()

    await invention_loop_pass(db_session, plan=plan)
    await db_session.commit()

    # Batch 1 settled and met the target: the bill reads consumed.
    assert datacore.required_qty == 2 * ATTEMPTS
    assert decryptor_line.required_qty == ATTEMPTS
    # The meters read provisioned against the need — surplus stock
    # over-100%, never clamped (the hauled ceiling minus consumption).
    groups = material_groups([datacore, decryptor_line])
    pcts = {
        row["row"].type_id: row["pct"] for _, rows in groups for row in rows
    }
    assert pcts[DATACORE_A] == 200
    assert pcts[DECRYPTOR_TYPE] == 200


def test_material_groups_read_over_100():
    """The un-clamp is general: any row with surplus stock reads its
    true percentage, the meter class stays threshold-based."""
    row = BuildPlanMaterial(
        plan_id=1,
        type_id=DATACORE_A,
        name="Datacore",
        required_qty=6,
        available_qty=9,
    )
    ((label, entries),) = material_groups([row])
    entry = entries[0]
    assert entry["pct"] == 150
    assert entry["meter"] == "full"
    assert entry["gap"] == 0
