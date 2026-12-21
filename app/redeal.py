"""#333's re-derivation half: the deal follows the BPC supply.

The semantics of record (the 2026-12-17 planning session, on the
issue): the pinned export deal is the pre-settlement suggestion; the
pass re-derives it against the live pool whenever that pool changes,
so the wave surfaces jobs that are physically possible, never a stale
pre-invention slot split. One dynamic variable drives an invention
build — the success count — and this pass is the only thing that
follows it.

The consistency-check form (not a pure settle hook): for every ACTIVE
plan's invention-sourced copy-bound nodes with ZERO credited claims,
recompute `copy_bound_sizes` against the live pool
(`bpc_capacities_for` — owned copies, else the pinned overlay's
projection) and re-deal only when the facts disagree. Idempotent — a
quiet tick costs the reads — so it heals pre-sizing-fix exports on
first deploy and absorbs the blueprints-sync lag (a batch settling
and its BPCs syncing are different ticks; whichever moved last, the
next pass catches).

The disagreement has two axes (the scenario-design finding, on the
issue): the SIZE multiset — the legacy 10×2-class heal (a fresh
export's minimal-jobs shape is pool-invariant under a pinned
decryptor, so sizes rarely move) — and the BACKING facts —
`bpc_pool_runs`, the pool's total runs behind the deal: the
projection reads 0 pre-settle, the settled pool reads its copies, and
a shortfall (pool runs below the node's target) is the unbacked
trailing job the wave's gate reads.

What rides the re-deal: the same characters keep the node (deal
exclusions persist by construction — the 2026-12-17 decision); the
sizes deal round-robin over the pinned rows' characters, largest
first; `BuildPlanNode.jobs` agrees with the rows; and the BILL
follows the deal — the node's materials_json re-bills per #378's
per-job rounding over the new sizes (the same factor chain the
resolver billed at export: pinned ME × hull × rig at the pinned
facility), then the acquisition rows recompute through
apply_sourcing_math — the marking amend's own recompute, so the
amend stays lossless and symmetric.

One notification per node, upserted on its unique constraint (kind
`deal_redealt`, wave_index the node id): the wave visibly changed
shape, and a later revision re-surfaces — read_at clears with the
payload.

Never re-deals: a node with credited claims (nothing installed
against it is the guard — #325's obligation grid must not move under
credited work), purchased nodes, original-held nodes (the copy track
owns parallelism), and anything not invention-sourced. Claims are
node-level — the correlation matches blueprint/activity/facility,
never assignment rows — so a re-deal can't orphan claims or #394's
durably captured fees.
"""

import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .assignment import copy_bound_sizes, size_mix
from .industry import product_families
from .invention_loop import invention_current_bill, read_loops
from .models import (
    BuildPlan,
    BuildPlanAssignment,
    BuildPlanJob,
    BuildPlanMaterial,
    BuildPlanNode,
    BuildPlanNotification,
)
from .planner import (
    SDE_ACTIVITY_KEYS,
    adjusted_material_quantity,
    bpc_capacities_for,
    bpc_pool_runs,
    facility_material_multiplier,
    pinned_family_factors,
)
from .plans import _load_overlays, apply_sourcing_math, pool_blueprints_for_types

# The re-deal's notification kind (plan_detail's notice chain renders
# it; the unique constraint is one row per node, upserted).
DEAL_REDEALT = "deal_redealt"


def _rebill_node(
    node: BuildPlanNode, hull: float, rig_me: float, sizes: list[int]
) -> None:
    """The bill follows the deal: every material row re-bills per
    #378's per-job rounding over the re-dealt sizes — the same factor
    chain the resolver billed at export (pinned ME × the pinned
    facility's hull and per-family rig), so the acquisition covers the
    shape the install sheets name. Base quantities and the buildable
    flags never move; only required_qty does. `hull` and `rig_me` are
    the pinned manufacturing facility's material multiplier and the
    node's resolved family ME percent (pinned_family_factors + the
    node's classification), resolved by the caller — new-shape pins
    bill per family, legacy pins keep their exported generic
    verbatim."""
    materials = json.loads(node.materials_json)
    for material in materials:
        material["required_qty"] = adjusted_material_quantity(
            material["base_qty"],
            node.runs,
            me_percent=node.me,
            hull_material=hull,
            rig_me_percent=rig_me,
            max_production_limit=node.max_production_limit,
            job_sizes=sizes,
        )
    node.materials_json = json.dumps(materials)


async def _upsert_notification(
    db: AsyncSession,
    plan: BuildPlan,
    node: BuildPlanNode,
    payload: dict,
) -> BuildPlanNotification:
    """The re-deal's notice, upserted on the constraint: one row per
    node for the plan's life, its payload carrying the latest
    revision and read_at clearing so a later pass re-surfaces it
    (backing restored after a shortfall read is news, not noise)."""
    existing = (
        await db.execute(
            select(BuildPlanNotification).where(
                BuildPlanNotification.plan_id == plan.id,
                BuildPlanNotification.kind == DEAL_REDEALT,
                BuildPlanNotification.wave_index == node.id,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        existing.payload_json = json.dumps(payload)
        existing.read_at = None
        return existing
    row = BuildPlanNotification(
        plan_id=plan.id,
        kind=DEAL_REDEALT,
        wave_index=node.id,
        payload_json=json.dumps(payload),
    )
    db.add(row)
    return row


async def redeal_pass(
    db: AsyncSession, *, plan: BuildPlan
) -> list[BuildPlanNotification]:
    """One re-deal pass over an ACTIVE plan (the tick's step after
    invention_loop_pass, same transaction — a settle and the deal that
    reads its BPCs commit together). Drafts skip (nothing executes);
    terminal plans are done. The caller commits."""

    if plan.status != "active":
        return []
    overlays = _load_overlays(plan.invention_json)
    if not overlays:
        return []
    nodes = (
        (
            await db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )
    candidates = [
        node
        for node in nodes
        if node.sourcing == "build"
        and node.has_original is False
        and SDE_ACTIVITY_KEYS.get(node.activity_id) == "manufacturing"
        and node.blueprint_type_id in overlays
    ]
    if not candidates:
        return []
    # The zero-claims guard: a node something installed against is
    # load-bearing history — #325's obligation grid never moves under
    # credited work.
    claimed = set(
        (
            await db.execute(
                select(BuildPlanJob.node_id).where(
                    BuildPlanJob.plan_id == plan.id
                )
            )
        )
        .scalars()
        .all()
    )
    rows = (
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
    by_node: dict[int, list[BuildPlanAssignment]] = {}
    for row in rows:
        by_node.setdefault(row.node_id, []).append(row)
    owned_by_type = await pool_blueprints_for_types(
        db,
        sorted({node.blueprint_type_id for node in candidates}),
        exclude_plan_id=plan.id,
    )
    facilities = json.loads(plan.facilities_json or "{}")
    # The pinned manufacturing facility's factors (#436): per-family
    # for new-shape pins, the exported generic as the default for
    # legacy pins — plus the candidates' family classification so each
    # node re-bills with exactly the factors it exported with.
    mfg_pin = facilities.get("manufacturing") or {}
    mfg_hull = facility_material_multiplier(
        mfg_pin.get("structure_type") or "station"
    )
    mfg_factors, mfg_default = pinned_family_factors(
        facilities.get("manufacturing"), "manufacturing"
    )
    redeal_families = await product_families(
        db, sorted({node.type_id for node in candidates})
    )
    written: list[BuildPlanNotification] = []
    redealt = False
    for node in candidates:
        if node.id in claimed:
            continue
        rows_for_node = sorted(
            by_node.get(node.id, []), key=lambda row: row.character_id
        )
        if not rows_for_node:
            continue  # unassigned — the missing-builder surface owns it
        owned = owned_by_type.get(node.blueprint_type_id, [])
        capacities = bpc_capacities_for(
            False, owned, overlays[node.blueprint_type_id]
        )
        if capacities is None:
            continue  # nothing held, no projection — the missing-blueprint surface
        sizes = sorted(
            copy_bound_sizes(node.runs, capacities, node.max_production_limit),
            reverse=True,
        )
        pool = bpc_pool_runs(owned)
        pinned_sizes = sorted(
            (
                size
                for row in rows_for_node
                for size in json.loads(row.run_sizes_json)
            ),
            reverse=True,
        )
        if sizes == pinned_sizes and node.bpc_pool_runs == pool:
            continue  # the deal already follows the pool — idempotent
        redealt = True
        shape_changed = sizes != pinned_sizes
        # Same characters, new shape: the sizes deal round-robin over
        # the pinned rows' characters, largest first (the rows' order
        # is stable; a character whose share empties loses the row —
        # the export deal's own rule).
        dealt: dict[int, list[int]] = {row.id: [] for row in rows_for_node}
        for index, size in enumerate(sizes):
            dealt[rows_for_node[index % len(rows_for_node)].id].append(size)
        for row in rows_for_node:
            row_sizes = sorted(dealt[row.id], reverse=True)
            if row_sizes:
                row.jobs = len(row_sizes)
                row.runs = sum(row_sizes)
                row.run_sizes_json = json.dumps(row_sizes)
            else:
                await db.delete(row)
        node.jobs = len(sizes)
        node.bpc_pool_runs = pool
        if shape_changed:
            node_family = redeal_families.get(node.type_id)
            _rebill_node(
                node,
                mfg_hull,
                mfg_factors.get(node_family, mfg_default)[0]
                if node_family is not None
                else mfg_default[0],
                sizes,
            )
        written.append(
            await _upsert_notification(
                db,
                plan,
                node,
                {
                    "node": node.name,
                    "was": size_mix(pinned_sizes),
                    "now": size_mix(sizes),
                    "shape_changed": shape_changed,
                    "pool_runs": pool,
                    "shortfall": max(0, node.runs - pool),
                    "jobs": node.jobs,
                },
            )
        )
    if redealt:
        # The acquisition rows recompute through the marking amend's
        # own walk — the same lossless recompute a marking click runs,
        # over the re-billed demands, the invention inputs at their
        # current basis (#411).
        loops = await read_loops(db, plan)
        materials = (
            (
                await db.execute(
                    select(BuildPlanMaterial).where(
                        BuildPlanMaterial.plan_id == plan.id
                    )
                )
            )
            .scalars()
            .all()
        )
        await apply_sourcing_math(
            db,
            list(nodes),
            list(materials),
            invention_demands=invention_current_bill(loops),
        )
    return written
