"""#333's re-derivation half: the deal follows the BPC supply.

The pass's contract (the 2026-12-17 decisions of record on the issue):
a consistency check over an ACTIVE plan's invention-sourced copy-bound
nodes with zero credited claims — the SIZE multiset (the legacy
slot-split heal) and the BACKING facts (`bpc_pool_runs`, the pool's
total runs behind the deal, whose shortfall flags the unbacked
trailing job the wave's gate reads) re-derive against the live pool,
the same characters keep the node, the bill follows the deal per
#378's per-job rounding, and the acquisition rows recompute through
the marking amend's own walk. Idempotent: a quiet pass costs the
reads and writes nothing.

Fixture: the Trimark overlay pinned with Optimized Attainment
(×1.9 p, +2 runs → 3 runs per success), a 6-run manufacturing node at
maxPL 10 — the projection is 2 × 3-run BPCs, minimal jobs [3, 3]. The
bill golden (base 31, ME 2, station, no rig): the stale six 1-run
jobs bill 6 × ceil(31 × 0.98) = 186; the healed [3, 3] bills
2 × ceil(93 × 0.98) = 184 — the shape moves the bill, so the re-bill
is proven, not assumed."""

import json
from dataclasses import asdict

import pytest
from sqlalchemy import select

from app.db import utc_now
from app.invention import DECRYPTORS, plan_invention
from app.models import (
    Blueprint,
    BuildPlan,
    BuildPlanAssignment,
    BuildPlanJob,
    BuildPlanMaterial,
    BuildPlanNode,
    BuildPlanNotification,
)
from app.planner import adjusted_material_quantity
from app.redeal import DEAL_REDEALT, redeal_pass
from tests.test_invention import TRIMARK_RECIPE, TRIMARK_T2_BP
from tests.test_planner_plan import MAIN, planner_db  # noqa: F401  (fixture)

CHAR_B = 92000002  # the second assignee
MATERIAL_TYPE = 98731

# The bill goldens (base 31, ME 2, station: factor 0.98).
BILL_STALE = 6 * 31  # six 1-run jobs: 6 × max(1, ceil(31 × 0.98)) = 186
BILL_HEALED = 2 * 92  # two 3-run jobs: 2 × max(3, ceil(93 × 0.98)) = 184


def _overlay():
    """6 runs needed, pinned Optimized Attainment: 3 runs per success,
    2 successes projected, p 0.646 — the plan's inputs for its whole
    life (the decryptor pin)."""
    return plan_invention(
        TRIMARK_RECIPE,
        runs_needed=6,
        confidence=0.80,
        decryptor=DECRYPTORS["Optimized Attainment"],
    )


def _pin(overlay) -> str:
    return json.dumps({str(overlay.blueprint_type_id): asdict(overlay)})


async def _plan(db, *, status: str = "active", overlays: bool = True) -> BuildPlan:
    plan = BuildPlan(
        name="Re-deal fixture",
        target_type_id=TRIMARK_T2_BP,
        target_name="Large Trimark Armor Pump II",
        units=6,
        status=status,
        corporation_id=98000001,
        participants_json=json.dumps([{"character_id": MAIN, "name": "Test Pilot"}]),
        facilities_json=json.dumps({}),
        source_query="",
        cycles_json="[]",
        invention_json=(_pin(_overlay()) if overlays else None),
        activated_at=utc_now() if status == "active" else None,
    )
    db.add(plan)
    await db.flush()
    return plan


def _node(plan: BuildPlan, *, jobs: int = 2, pool_runs: int = 0, me: int = 2):
    return BuildPlanNode(
        plan_id=plan.id,
        phase=0,
        type_id=TRIMARK_T2_BP,
        name="Large Trimark Armor Pump II",
        qty=6,
        runs=6,
        jobs=jobs,
        activity_id=1,
        blueprint_type_id=TRIMARK_T2_BP,
        products_per_run=1,
        max_production_limit=10,
        me=me,
        te=4,
        has_original=False,
        bpc_pool_runs=pool_runs,
        job_seconds=60,
        total_seconds=120,
        install_json="{}",
        skills_json="[]",
        materials_json=json.dumps(
            [
                {
                    "type_id": MATERIAL_TYPE,
                    "name": "Test Material",
                    "base_qty": 31,
                    "required_qty": BILL_STALE,
                    "buildable": False,
                    "category_name": None,
                    "group_name": None,
                }
            ]
        ),
        sourcing="build",
        available_qty=0,
        delivered_qty=0,
        running_qty=0,
        state="missing",
    )


def _assignment(plan: BuildPlan, node: BuildPlanNode, character_id: int, sizes):
    return BuildPlanAssignment(
        plan_id=plan.id,
        node_id=node.id,
        character_id=character_id,
        jobs=len(sizes),
        runs=sum(sizes),
        run_sizes_json=json.dumps(sorted(sizes, reverse=True)),
    )


def _bpc(item_id: int, runs: int, *, owner: int = MAIN):
    return Blueprint(
        owner_type="character",
        owner_id=owner,
        item_id=item_id,
        type_id=TRIMARK_T2_BP,
        location_id=60003743,
        location_flag="Hangar",
        quantity=1,
        runs=runs,
        material_efficiency=2,
        time_efficiency=4,
    )


def _material(plan: BuildPlan, required_qty: int = BILL_STALE):
    return BuildPlanMaterial(
        plan_id=plan.id,
        type_id=MATERIAL_TYPE,
        name="Test Material",
        required_qty=required_qty,
        available_qty=0,
    )


async def _assignments(db, plan_id: int) -> dict[int, list[int]]:
    rows = (
        (
            await db.execute(
                select(BuildPlanAssignment).where(
                    BuildPlanAssignment.plan_id == plan_id
                )
            )
        )
        .scalars()
        .all()
    )
    return {
        row.character_id: json.loads(row.run_sizes_json)
        for row in sorted(rows, key=lambda row: row.character_id)
    }


async def _notices(db, plan_id: int) -> list[BuildPlanNotification]:
    return (
        (
            await db.execute(
                select(BuildPlanNotification).where(
                    BuildPlanNotification.plan_id == plan_id,
                    BuildPlanNotification.kind == DEAL_REDEALT,
                )
            )
        )
        .scalars()
        .all()
    )


# --- The size axis: the legacy slot-split heal ---------------------------------------


@pytest.mark.usefixtures("planner_db")
async def test_heals_a_stale_slot_split(db_session):
    """The live plan-1 class: a slot-split deal pinned pre-invention
    (six 1-run jobs against a projected 2 × 3 pool) heals to the
    minimal-jobs shape — the same characters keep the node, the bill
    follows the deal, the node's facts agree, and the notification
    carries the change. The second pass is a no-op."""
    plan = await _plan(db_session)
    node = _node(plan, jobs=6, pool_runs=0)
    db_session.add(node)
    await db_session.flush()
    db_session.add_all(
        [
            _assignment(plan, node, MAIN, [1, 1, 1]),
            _assignment(plan, node, CHAR_B, [1, 1, 1]),
        ]
    )
    material = _material(plan)
    db_session.add(material)
    db_session.add(_bpc(7001, 3))
    db_session.add(_bpc(7002, 3))
    await db_session.commit()

    written = await redeal_pass(db_session, plan=plan)
    await db_session.commit()

    assert await _assignments(db_session, plan.id) == {MAIN: [3], CHAR_B: [3]}
    assert node.jobs == 2
    assert node.bpc_pool_runs == 6
    # The bill follows the deal — and equals the resolver's own rule
    # at the healed shape (the function is the spec).
    demands = json.loads(node.materials_json)
    assert demands[0]["required_qty"] == BILL_HEALED
    assert demands[0]["required_qty"] == adjusted_material_quantity(
        31, 6, me_percent=2, hull_material=1.0, rig_me_percent=0.0,
        max_production_limit=10, job_sizes=[3, 3],
    )
    assert material.required_qty == BILL_HEALED
    # One notification, shape named.
    assert len(written) == 1
    payload = json.loads(written[0].payload_json)
    assert payload["shape_changed"] is True
    assert payload["was"] == "6×1"
    assert payload["now"] == "2×3"
    assert payload["pool_runs"] == 6
    assert payload["shortfall"] == 0

    # Idempotent: the deal now follows the pool.
    assert await redeal_pass(db_session, plan=plan) == []
    await db_session.commit()
    assert len(await _notices(db_session, plan.id)) == 1


@pytest.mark.usefixtures("planner_db")
async def test_a_character_whose_share_empties_loses_the_row(db_session):
    """Three assignees, two healed jobs: the third character's share
    empties and the row goes — the export deal's own rule."""
    plan = await _plan(db_session)
    node = _node(plan, jobs=6, pool_runs=0)
    db_session.add(node)
    await db_session.flush()
    db_session.add_all(
        [
            _assignment(plan, node, MAIN, [1, 1]),
            _assignment(plan, node, CHAR_B, [1, 1]),
            _assignment(plan, node, 92000003, [1, 1]),
        ]
    )
    db_session.add(_bpc(7001, 3))
    db_session.add(_bpc(7002, 3))
    await db_session.commit()

    await redeal_pass(db_session, plan=plan)
    await db_session.commit()

    # Round-robin largest-first over two jobs: the first two
    # characters take one each, the third's row is gone.
    assert await _assignments(db_session, plan.id) == {MAIN: [3], CHAR_B: [3]}


# --- The backing axis: the shortfall and its restoration -----------------------------


@pytest.mark.usefixtures("planner_db")
async def test_backing_follows_the_pool_and_the_shortfall_flags(db_session):
    """The scenario-design finding: with a pinned uniform decryptor the
    SIZE multiset is pool-invariant — a one-copy settle keeps [3, 3] —
    but the backing re-derives: the pool fact updates, the shortfall
    flags the unbacked trailing job (the wave's gate reads it), and the
    re-arm's delivery restores the backing. One notification row across
    both revisions, re-surfaced (read_at clears)."""
    plan = await _plan(db_session)
    node = _node(plan, jobs=2, pool_runs=0)
    db_session.add(node)
    await db_session.flush()
    db_session.add_all(
        [
            _assignment(plan, node, MAIN, [3]),
            _assignment(plan, node, CHAR_B, [3]),
        ]
    )
    db_session.add(_bpc(7001, 3))
    await db_session.commit()

    written = await redeal_pass(db_session, plan=plan)
    await db_session.commit()

    assert len(written) == 1
    payload = json.loads(written[0].payload_json)
    assert payload["shape_changed"] is False  # sizes hold — the invariance
    assert payload["shortfall"] == 3  # the unbacked trailing job
    assert node.bpc_pool_runs == 3
    assert await _assignments(db_session, plan.id) == {MAIN: [3], CHAR_B: [3]}
    # The bill never moved (the shape did not).
    assert json.loads(node.materials_json)[0]["required_qty"] == BILL_STALE

    # The notice is read, then the re-arm delivers a second copy.
    written[0].read_at = utc_now()
    await db_session.commit()
    db_session.add(_bpc(7002, 3))
    await db_session.commit()

    revisions = await redeal_pass(db_session, plan=plan)
    await db_session.commit()
    assert len(revisions) == 1
    assert json.loads(revisions[0].payload_json)["shortfall"] == 0
    assert node.bpc_pool_runs == 6
    # Upserted on the constraint: one row, re-surfaced.
    notices = await _notices(db_session, plan.id)
    assert len(notices) == 1
    assert notices[0].read_at is None


@pytest.mark.usefixtures("planner_db")
async def test_surplus_banks_untouched(db_session):
    """Minimal-jobs holds under surplus: four copies never spread the
    deal — the shape stays [3, 3], the pool fact updates, the extra
    copies bank."""
    plan = await _plan(db_session)
    node = _node(plan, jobs=2, pool_runs=6)
    db_session.add(node)
    await db_session.flush()
    db_session.add_all(
        [
            _assignment(plan, node, MAIN, [3]),
            _assignment(plan, node, CHAR_B, [3]),
        ]
    )
    for item_id in (7001, 7002, 7003, 7004):
        db_session.add(_bpc(item_id, 3))
    await db_session.commit()

    written = await redeal_pass(db_session, plan=plan)
    await db_session.commit()

    assert len(written) == 1
    payload = json.loads(written[0].payload_json)
    assert payload["shape_changed"] is False
    assert payload["pool_runs"] == 12
    assert node.jobs == 2
    assert await _assignments(db_session, plan.id) == {MAIN: [3], CHAR_B: [3]}


@pytest.mark.usefixtures("planner_db")
async def test_empty_pool_projection_holds(db_session):
    """Pre-settle: nothing owned, the overlay's projection stands in —
    the projected shape IS the pinned shape and the pool reads 0, so
    the pass is a no-op."""
    plan = await _plan(db_session)
    node = _node(plan, jobs=2, pool_runs=0)
    db_session.add(node)
    await db_session.flush()
    db_session.add_all(
        [
            _assignment(plan, node, MAIN, [3]),
            _assignment(plan, node, CHAR_B, [3]),
        ]
    )
    await db_session.commit()

    assert await redeal_pass(db_session, plan=plan) == []
    await db_session.commit()
    assert node.bpc_pool_runs == 0


# --- The guards -----------------------------------------------------------------------


@pytest.mark.usefixtures("planner_db")
async def test_claimed_nodes_never_re_deal(db_session):
    """The zero-claims guard: a node something installed against is
    load-bearing history — #325's obligation grid never moves under
    credited work, so even a wildly wrong pinned shape stays."""
    plan = await _plan(db_session)
    node = _node(plan, jobs=6, pool_runs=0)
    db_session.add(node)
    await db_session.flush()
    db_session.add_all(
        [
            _assignment(plan, node, MAIN, [1, 1, 1]),
            _assignment(plan, node, CHAR_B, [1, 1, 1]),
        ]
    )
    db_session.add(
        BuildPlanJob(
            plan_id=plan.id,
            node_id=node.id,
            owner_type="character",
            owner_id=MAIN,
            job_id=9001,
        )
    )
    db_session.add(_bpc(7001, 3))
    db_session.add(_bpc(7002, 3))
    await db_session.commit()

    assert await redeal_pass(db_session, plan=plan) == []
    await db_session.commit()
    assert node.jobs == 6
    assert await _assignments(db_session, plan.id) == {
        MAIN: [1, 1, 1],
        CHAR_B: [1, 1, 1],
    }


@pytest.mark.usefixtures("planner_db")
async def test_drafts_and_terminal_plans_skip(db_session):
    """The pass mirrors the loop's own scope: nothing executes before
    activation, and terminal plans are done."""
    for status in ("draft", "sales"):
        plan = await _plan(db_session, status=status)
        node = _node(plan, jobs=6, pool_runs=0)
        db_session.add(node)
        await db_session.flush()
        db_session.add(_assignment(plan, node, MAIN, [1, 1, 1, 1, 1, 1]))
        await db_session.commit()
        assert await redeal_pass(db_session, plan=plan) == []


@pytest.mark.usefixtures("planner_db")
async def test_original_held_and_overlayless_nodes_skip(db_session):
    """An original held is the copy track's parallelism (never
    re-dealt); a plan without overlays has nothing invention-sourced
    to follow."""
    original_plan = await _plan(db_session)
    node = _node(original_plan, jobs=6, pool_runs=None)
    node.has_original = True
    db_session.add(node)
    await db_session.flush()
    db_session.add(_assignment(original_plan, node, MAIN, [1, 1, 1, 1, 1, 1]))
    await db_session.commit()

    plain_plan = await _plan(db_session, overlays=False)
    plain_node = _node(plain_plan, jobs=6, pool_runs=0)
    db_session.add(plain_node)
    await db_session.flush()
    db_session.add(_assignment(plain_plan, plain_node, MAIN, [1] * 6))
    await db_session.commit()

    assert await redeal_pass(db_session, plan=original_plan) == []
    assert await redeal_pass(db_session, plan=plain_plan) == []
    assert plain_node.jobs == 6


@pytest.mark.usefixtures("planner_db")
async def test_unassigned_nodes_skip(db_session):
    """No pinned rows — the missing-builder surface owns the node; the
    pass never invents a deal."""
    plan = await _plan(db_session)
    db_session.add(_node(plan, jobs=2, pool_runs=0))
    await db_session.commit()
    assert await redeal_pass(db_session, plan=plan) == []
