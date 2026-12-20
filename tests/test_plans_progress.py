"""Build-plan progress tests (M6 PR 7): the refresh tick's
materialization — availability re-measured against the pinned source
set, delivery from correlated jobs' successful runs, the running/
deliver/complete stage states, the gating and stock-gap rungs
recomputed against fresh world state, the draft→active→complete state
machine, and the never-raises guarantee — plus the Activate/Abandon
routes and the surfaces they light up (stage chips, matched-jobs
summary, progress meters)."""

from datetime import timedelta

import pytest
import respx
from sqlalchemy import select

from app.bpo_ladder import bpo_ladder_for_target
from app.db import utc_now
from app.models import (
    Asset,
    Blueprint,
    BuildPlan,
    BuildPlanAssignment,
    BuildPlanMaterial,
    BuildPlanNode,
    IndustryJob,
    Skill,
    Structure,
    StructureService,
)
from app.plans import (
    apply_sourcing_math,
    phase_views,
    refresh_job_claims,
    refresh_plan,
    refresh_plans_tick,
)
from tests.conftest import token_response
from tests.test_planner_chain import (  # noqa: F401  (fixture)
    CARBIDE,
    CPG,
    FUEL,
    TYPHOON,
    chain_db,
)
from tests.test_planner_plan import MAIN, planner_db  # noqa: F401  (fixture)
from tests.test_plans_correlation import (  # noqa: F401  (helpers)
    CORP,
    FUEL_BP,
    REACTION_BP,
    _export,
    _job,
)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
TRITANIUM = 34

# The golden chain's node blueprints at ×10: type → (blueprint, ESI
# activity, products per run) — one generous delivered job per node
# completes the plan.
NODE_BLUEPRINTS = {
    TYPHOON: (998, 1, 1),
    CPG: (20411, 1, 3),
    CARBIDE: (46207, 9, 200),
    FUEL: (4101, 1, 40),
}


async def _refresh(db, plan):
    """One synchronous materialization pass — the tick's body for a
    single plan (claims, then the plan)."""
    await refresh_job_claims(db)
    await refresh_plan(db, plan)
    await db.commit()


async def _reload(db, plan_id) -> BuildPlan:
    # populate_existing, not expire_all + get: an expired identity-map
    # instance refreshes through a sync path on async sessions
    # (MissingGreenlet) — a fresh select with populate_existing
    # refreshes the cached row properly.
    return (
        await db.execute(
            select(BuildPlan)
            .where(BuildPlan.id == plan_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def _node(db, plan_id, type_id) -> BuildPlanNode:
    return (
        await db.execute(
            select(BuildPlanNode).where(
                BuildPlanNode.plan_id == plan_id,
                BuildPlanNode.type_id == type_id,
            )
        )
    ).scalar_one()


async def _material(db, plan_id, type_id) -> BuildPlanMaterial:
    return (
        await db.execute(
            select(BuildPlanMaterial).where(
                BuildPlanMaterial.plan_id == plan_id,
                BuildPlanMaterial.type_id == type_id,
            )
        )
    ).scalar_one()


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    from urllib.parse import parse_qs, urlparse

    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


async def test_availability_measures_the_pinned_source_set(chain_db):  # noqa: F811
    """Both source modes re-measure on refresh: the default measures
    NOTHING (issue #225 — the full requirement reads as the gap); pinned
    refs count exactly the selected sources — the same selection
    semantics the planner page ran at export."""
    default_plan = await _export(chain_db)
    scoped_plan = await _export(
        chain_db, sources=["office:8000", f"hangar:{MAIN}:60003743"]
    )

    await _refresh(chain_db, default_plan)
    await _refresh(chain_db, scoped_plan)

    # Nothing measured under the default; the pinned set reads the
    # office's 2M plus the main's personal 1M.
    assert (await _material(chain_db, default_plan.id, TRITANIUM)).available_qty \
        == 0
    assert (await _material(chain_db, scoped_plan.id, TRITANIUM)).available_qty \
        == 3_000_000


async def test_delivered_sums_successful_runs_and_caps_at_qty(chain_db):  # noqa: F811
    """Delivery is Σ successful_runs × products_per_run over correlated
    delivered jobs, capped at the node's requirement — over-delivery
    banks as inventory, never as node progress. The CPG node carries
    the headroom for the uncapped sum (471 required at 3/run)."""
    plan = await _export(chain_db)
    cpg = await _node(chain_db, plan.id, CPG)
    assert cpg.qty > 3 * 8  # the sums below stay under the requirement
    chain_db.add_all(
        [
            _job(
                blueprint_type_id=20411, status="delivered",
                runs=5, successful_runs=5,
            ),
            _job(
                blueprint_type_id=20411, status="delivered",
                runs=3, successful_runs=3,
            ),
        ]
    )
    await _refresh(chain_db, plan)

    cpg = await _node(chain_db, plan.id, CPG)
    assert cpg.delivered_qty == 8 * cpg.products_per_run
    assert cpg.state != "complete"

    # A generous job caps at the requirement and completes the node.
    chain_db.add(
        _job(
            blueprint_type_id=20411, status="delivered",
            runs=1, successful_runs=100_000,
        )
    )
    await _refresh(chain_db, plan)
    cpg = await _node(chain_db, plan.id, CPG)
    assert cpg.delivered_qty == cpg.qty
    assert cpg.state == "complete" and cpg.state_reason is None


async def test_running_and_deliver_states(chain_db):  # noqa: F811
    """Correlated active jobs put the node In progress (running_qty =
    their runs); a ready job puts it Ready to deliver."""
    plan = await _export(chain_db)
    chain_db.add_all(
        [
            _job(runs=4, end_date=utc_now() + timedelta(hours=2)),
            _job(
                blueprint_type_id=20411, runs=157, status="ready",
                end_date=utc_now() - timedelta(hours=1),
            ),
        ]
    )
    await _refresh(chain_db, plan)

    fuel = await _node(chain_db, plan.id, FUEL)
    assert fuel.state == "running" and fuel.running_qty == 4
    assert fuel.delivered_qty == 0
    cpg = await _node(chain_db, plan.id, CPG)
    assert cpg.state == "deliver"
    # The plan left draft: its first job correlated.
    assert (await _reload(chain_db, plan.id)).status == "active"


async def test_stock_gap_recomputed_against_fresh_availability(chain_db):  # noqa: F811
    """The fallback ladder re-derives from live stock: removing the
    office's ice flips the fuel node to stock-gap; restoring it flips
    the node back to ready — no re-export needed."""
    plan = await _export(chain_db, sources=["office:8000"])
    fuel = await _node(chain_db, plan.id, FUEL)
    assert fuel.state == "ready" and fuel.state_reason is None

    ice = (
        await chain_db.execute(select(Asset).where(Asset.item_id == 9101))
    ).scalar_one()
    await chain_db.delete(ice)
    await chain_db.commit()

    await _refresh(chain_db, plan)
    fuel = await _node(chain_db, plan.id, FUEL)
    assert fuel.state == "missing" and fuel.state_reason == "stock-gap"
    assert (await _material(chain_db, plan.id, 4102)).available_qty == 0

    chain_db.add(
        Asset(
            owner_type="corporation", owner_id=CORP, item_id=9101,
            type_id=4102, quantity=10, location_id=8000,
            location_flag="CorpSAG1", location_type="item",
            parent_location_id=8000, is_blueprint_copy=False,
            is_singleton=False,
        )
    )
    await chain_db.commit()
    await _refresh(chain_db, plan)
    fuel = await _node(chain_db, plan.id, FUEL)
    assert fuel.state == "ready" and fuel.state_reason is None


async def test_skill_gate_refreshes_from_fresh_levels(chain_db):  # noqa: F811
    """Gating is a measured readiness fact, not a planning input (the
    owner's 2026-11-25 call): the reaction node's level-5 gate clears
    when a pinned participant trains it — no re-plan needed, and the
    node falls through the ladder to ready (its inputs are stocked)."""
    plan = await _export(chain_db, sources=["office:8000"])
    carbide = await _node(chain_db, plan.id, CARBIDE)
    assert carbide.state == "missing" and carbide.state_reason == "skill-gated"

    # Still gated on refresh — nobody in the pool holds level 5.
    await _refresh(chain_db, plan)
    carbide = await _node(chain_db, plan.id, CARBIDE)
    assert carbide.state_reason == "skill-gated"

    chain_db.add(
        Skill(
            owner_type="character",
            owner_id=5678,  # CORP_MEMBER, a pinned participant
            skill_id=22242,
            trained_skill_level=5,
            active_skill_level=5,
            skillpoints_in_skill=500_000,
        )
    )
    await chain_db.commit()
    await _refresh(chain_db, plan)
    carbide = await _node(chain_db, plan.id, CARBIDE)
    assert carbide.state == "ready" and carbide.state_reason is None


async def test_service_gate_refreshes_from_fresh_services(chain_db):  # noqa: F811
    """#443's gate follows the skill gate's fresh-read rule: the pinned
    reactions facility's CURRENT fitted services decide the rung — an
    unserviced class gates at export and on every refresh (the drift
    answer), and a later-fitted service module un-gates without a
    re-plan, exactly like a trained skill."""
    # Grant the level-5 reaction skill so the service gate is the
    # carbide's only gating fact, then strip the Tatara's services.
    chain_db.add(
        Skill(
            owner_type="character",
            owner_id=5678,  # CORP_MEMBER, a pinned participant
            skill_id=22242,
            trained_skill_level=5,
            active_skill_level=5,
            skillpoints_in_skill=500_000,
        )
    )
    tatara_id = (
        await chain_db.execute(
            select(Structure.id).where(Structure.name == "Amamake - Test Tatara")
        )
    ).scalar_one()
    for row in (
        await chain_db.execute(
            select(StructureService).where(
                StructureService.structure_id == tatara_id
            )
        )
    ).scalars():
        await chain_db.delete(row)
    await chain_db.commit()

    plan = await _export(chain_db, sources=["office:8000"])
    carbide = await _node(chain_db, plan.id, CARBIDE)
    assert carbide.state == "missing" and carbide.state_reason == "service-gated"
    # The export never dealt the gated node: no assignment rows exist
    # to place jobs from.
    assert (
        await chain_db.execute(
            select(BuildPlanAssignment).where(
                BuildPlanAssignment.plan_id == plan.id,
                BuildPlanAssignment.node_id == carbide.id,
            )
        )
    ).scalar_one_or_none() is None

    # Still gated on refresh — the drift answer stands until the fit
    # changes.
    await _refresh(chain_db, plan)
    carbide = await _node(chain_db, plan.id, CARBIDE)
    assert carbide.state_reason == "service-gated"

    # Refit: the composite service module lands in the registry —
    # refresh alone un-gates, the ladder falls through to ready (the
    # fuel blocks and Tritanium sit stocked in the pinned office).
    chain_db.add(
        StructureService(
            structure_id=tatara_id, service_type_id=45537, position=0
        )
    )
    await chain_db.commit()
    await _refresh(chain_db, plan)
    carbide = await _node(chain_db, plan.id, CARBIDE)
    assert carbide.state == "ready" and carbide.state_reason is None


async def test_blueprint_gate_refreshes_from_fresh_pool(chain_db):  # noqa: F811
    """Same rule for blueprints: the gate re-derives from the pool's
    current contents — the BPCs leaving flips the node to
    blueprint-missing, one returning un-gates it and the ladder falls
    through to the next rung (its carbide input is not in stock). The
    calc snapshot never moves."""
    plan = await _export(chain_db)
    cpg = await _node(chain_db, plan.id, CPG)
    assert cpg.state_reason != "blueprint-missing"  # BPCs owned at export

    # The pool's CPG BPCs leave (both copies, by exact item id).
    for item_id in (3001, 3002):
        bp = (
            await chain_db.execute(
                select(Blueprint).where(Blueprint.item_id == item_id)
            )
        ).scalar_one()
        await chain_db.delete(bp)
    await chain_db.commit()
    await _refresh(chain_db, plan)
    cpg = await _node(chain_db, plan.id, CPG)
    assert cpg.state == "missing" and cpg.state_reason == "blueprint-missing"

    # One copy returns: the gate clears, and the ladder falls to the
    # runs-short rung (issue #219) — the returning 5-run copy cannot
    # cover the node's 157 runs, an acquisition fact the chain building
    # never resolves (the old fall-through to waiting-upstream
    # understated it).
    chain_db.add(
        Blueprint(
            owner_type="corporation", owner_id=CORP, item_id=3001,
            type_id=20411, location_id=60003743, location_flag="CorpSAG2",
            quantity=1, runs=5, material_efficiency=0, time_efficiency=0,
        )
    )
    await chain_db.commit()
    await _refresh(chain_db, plan)
    cpg = await _node(chain_db, plan.id, CPG)
    assert cpg.state == "missing" and cpg.state_reason == "runs-short"


async def test_state_machine_completes_and_delivery_is_sticky(chain_db):  # noqa: F811
    """Every node delivered → the complete action moves the plan to
    SALES (completed_at set). Delivery is sticky: jobs going terminal
    afterwards never lower a node's delivered_qty, so a sales plan
    stays there even though the wholesale claim rewrite drops its rows
    (the PR 6 discovery)."""
    plan = await _export(chain_db)
    for _type_id, (blueprint, activity, _ppr) in NODE_BLUEPRINTS.items():
        chain_db.add(
            _job(
                blueprint_type_id=blueprint, activity_id=activity,
                status="delivered", runs=1, successful_runs=100_000,
            )
        )
    await _refresh(chain_db, plan)

    plan = await _reload(chain_db, plan.id)
    assert plan.status == "sales" and plan.completed_at is not None
    for type_id in NODE_BLUEPRINTS:
        node = await _node(chain_db, plan.id, type_id)
        assert node.state == "complete"

    # Every job reverts to cancelled: claims wipe, delivery holds.
    jobs = (await chain_db.execute(select(IndustryJob))).scalars().all()
    for job in jobs:
        job.status = "cancelled"
    await chain_db.commit()
    await _refresh(chain_db, plan)

    plan = await _reload(chain_db, plan.id)
    assert plan.status == "sales"
    fuel = await _node(chain_db, plan.id, FUEL)
    assert fuel.state == "complete" and fuel.delivered_qty == fuel.qty


async def test_complete_action_reads_expired_timers(chain_db):  # noqa: F811
    """#387's complete-action basis: an active plan moves to SALES when
    every still-needed build node's claimed jobs cover its planned runs
    and every claim's timer has expired — status ready (the job
    finished, the in-game delivery still pending) or delivered — even
    though nothing has landed in the pool. A still-running timer holds
    the plan active; a node whose runs never fully installed holds it
    active too, timers notwithstanding."""
    plan = await _export(chain_db)
    # Every build node fully claimed, timers running: active.
    for node in await _plan_nodes(chain_db, plan.id):
        blueprint, activity = NODE_BLUEPRINTS[node.type_id][:2]
        chain_db.add(
            _job(
                blueprint_type_id=blueprint, activity_id=activity,
                runs=node.runs, status="active",
                end_date=utc_now() + timedelta(hours=1),
            )
        )
    await _refresh(chain_db, plan)
    assert (await _reload(chain_db, plan.id)).status == "active"

    # Every timer expires — ready, nothing delivered to the pool: the
    # complete action fires on the timers alone.
    jobs = (await chain_db.execute(select(IndustryJob))).scalars().all()
    for job in jobs:
        job.status = "ready"
    await chain_db.commit()
    await _refresh(chain_db, plan)
    plan = await _reload(chain_db, plan.id)
    assert plan.status == "sales" and plan.completed_at is not None

    # The under-installed sibling: the completed plan's jobs cancel
    # (claims wipe — cancelled jobs never claim), then one CPG run of
    # the node's 158-run demand lands with its timer expired — the
    # plan stays active (a run never installed never completes).
    other = await _export(chain_db)
    cpg = await _node(chain_db, other.id, CPG)
    for job in jobs:
        job.status = "cancelled"
    chain_db.add(
        _job(
            blueprint_type_id=20411, activity_id=1, runs=1, status="ready",
            end_date=utc_now() - timedelta(hours=1),
        )
    )
    assert cpg.runs > 1  # the golden chain's CPG demand at ×10
    await _refresh(chain_db, other)
    assert (await _reload(chain_db, other.id)).status == "active"


async def test_refresh_tick_never_raises(app, chain_db):  # noqa: F811
    """The tick survives a plan it cannot refresh: the failing plan
    records refresh_error, the healthy plan still materializes, and
    nothing raises (the world_sync_tick guarantee)."""
    healthy = await _export(chain_db)
    corrupt = await _export(chain_db)
    corrupt.sources_json = "not json"
    await chain_db.commit()

    await refresh_plans_tick(app.state.session_factory)

    corrupt = await _reload(chain_db, corrupt.id)
    healthy = await _reload(chain_db, healthy.id)
    assert corrupt.refresh_error is not None
    assert healthy.refresh_error is None
    assert healthy.refreshed_at is not None


async def test_refresh_tick_freezes_plans_past_the_build(app, chain_db):  # noqa: F811
    """A plan past the build (sales, #387) has its materialization
    frozen at completion (owner direction 2026-12-15, carried into the
    sales state): the tick passes over it — the record never
    re-measures against the live pool, which drifts as products move
    out of the staging containers. A draft beside it still refreshes."""
    finished = await _export(chain_db)
    finished.status = "sales"
    finished.completed_at = utc_now()
    draft = await _export(chain_db)
    await chain_db.commit()

    await refresh_plans_tick(app.state.session_factory)

    finished = await _reload(chain_db, finished.id)
    draft = await _reload(chain_db, draft.id)
    assert finished.refreshed_at is None  # never re-measured
    assert draft.refreshed_at is not None


@respx.mock
async def test_activate_and_abandon_routes(client, chain_db):  # noqa: F811
    """Activate forces draft→active (the counterweight to heuristic
    misses); Abandon is terminal. Neither re-activates a terminal plan,
    and both are auth-gated."""
    plan = await _export(chain_db)
    plan_id = plan.id

    response = await client.post(
        f"/plans/{plan_id}/activate", follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"

    await _login(client)
    response = await client.post(
        f"/plans/{plan_id}/activate", follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/plans/{plan_id}"
    plan = await _reload(chain_db, plan_id)
    assert plan.status == "active" and plan.activated_at is not None

    # Re-activating an active plan changes nothing.
    await client.post(f"/plans/{plan_id}/activate", follow_redirects=False)
    assert (await _reload(chain_db, plan_id)).status == "active"

    html = (await client.get(f"/plans/{plan_id}")).text
    assert "plan-state active" in html and ">Active<" in html

    response = await client.post(
        f"/plans/{plan_id}/abandon", follow_redirects=False
    )
    assert response.status_code == 303
    plan = await _reload(chain_db, plan_id)
    assert plan.status == "abandoned" and plan.abandoned_at is not None

    # Terminal: Activate no longer applies.
    await client.post(f"/plans/{plan_id}/activate", follow_redirects=False)
    assert (await _reload(chain_db, plan_id)).status == "abandoned"
    html = (await client.get(f"/plans/{plan_id}")).text
    assert ">Abandoned<" in html


@respx.mock
async def test_export_lands_materialized(client, chain_db):  # noqa: F811
    """The export POST runs one synchronous refresh: the redirect lands
    on a materialized plan (refreshed_at set, states recomputed)."""
    await _login(client)
    response = await client.post(
        "/plans", data={"target": TYPHOON, "qty": 10}, follow_redirects=False
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1])
    plan = await _reload(chain_db, plan_id)
    assert plan.refreshed_at is not None
    assert plan.refresh_error is None


@respx.mock
async def test_detail_renders_progress_surfaces(client, chain_db):  # noqa: F811
    """The active surface: In-progress chips with time-to-delivery, the
    matched-jobs summary (installer, runs), the refreshed/assets-synced/
    jobs-correlated meta line, and the list page's Progress column."""
    await _login(client)
    plan = await _export(chain_db)
    chain_db.add(
        _job(runs=4, end_date=utc_now() + timedelta(hours=2))
    )
    await _refresh(chain_db, plan)

    html = (await client.get(f"/plans/{plan.id}")).text
    assert "In progress" in html
    assert "Test Pilot" in html  # the installer, in the gating slot
    assert "delivers in 2 h" in html  # time-to-delivery from end_date
    assert "1 job correlated" in html  # the meta line
    assert "Nodes delivered" in html  # the active stat tile

    list_html = (await client.get("/plans")).text
    assert "Progress" in list_html


async def _plan_nodes(db, plan_id) -> list[BuildPlanNode]:
    return (
        (
            await db.execute(
                select(BuildPlanNode)
                .where(BuildPlanNode.plan_id == plan_id)
                .order_by(BuildPlanNode.phase, BuildPlanNode.id)
            )
        )
        .scalars()
        .all()
    )


async def _plan_materials(db, plan_id) -> list[BuildPlanMaterial]:
    return (
        (
            await db.execute(
                select(BuildPlanMaterial).where(
                    BuildPlanMaterial.plan_id == plan_id
                )
            )
        )
        .scalars()
        .all()
    )


async def test_purchased_nodes_complete_on_availability(chain_db):  # noqa: F811
    """Purchased nodes measure the pool, not delivery: the plan
    completes when every build node is delivered AND every purchased
    node's commodity actually sits in the plan's sources (available ≥
    qty) — and a fully-purchased phase drops out of the rollup (the
    split line renders instead of a stage state)."""
    plan = await _export(chain_db, sources=["office:8000"])
    fuel = await _node(chain_db, plan.id, FUEL)
    fuel.sourcing = "purchase"
    await apply_sourcing_math(
        chain_db, await _plan_nodes(chain_db, plan.id),
        await _plan_materials(chain_db, plan.id),
    )
    await chain_db.commit()
    # The office's fuel stock leaves, so the purchase starts short.
    stock = (
        await chain_db.execute(select(Asset).where(Asset.item_id == 9102))
    ).scalar_one()
    await chain_db.delete(stock)
    await chain_db.commit()

    # Every build node delivered by a generous job; the purchased fuel
    # sits nowhere in the pool, so the plan stays active.
    for type_id, (blueprint, activity, _ppr) in NODE_BLUEPRINTS.items():
        if type_id == FUEL:
            continue
        chain_db.add(
            _job(
                blueprint_type_id=blueprint, activity_id=activity,
                status="delivered", runs=1, successful_runs=100_000,
            )
        )
    await _refresh(chain_db, plan)
    assert (await _reload(chain_db, plan.id)).status == "active"

    # The pool tops up to the requirement: the plan completes.
    chain_db.add(
        Asset(
            owner_type="corporation", owner_id=CORP, item_id=9200,
            type_id=FUEL, quantity=fuel.qty, location_id=8000,
            location_flag="CorpSAG1", location_type="item",
            parent_location_id=8000, is_blueprint_copy=False,
            is_singleton=False,
        )
    )
    await chain_db.commit()
    await _refresh(chain_db, plan)
    plan = await _reload(chain_db, plan.id)
    assert plan.status == "sales" and plan.completed_at is not None

    # The rollup: the fuel node's phase has no build child — its
    # summary is the purchased split, not a stage state.
    view = next(
        view
        for view in phase_views(await _plan_nodes(chain_db, plan.id))
        if view["phase"] == fuel.phase
    )
    assert view["state"] is None
    assert view["build_count"] == 0 and view["purchased_count"] == 1


async def test_deactivated_plans_stay_draft_under_the_tick(chain_db):  # noqa: F811
    """Owner activation control is sticky: the tick's draft→active flip
    fires only for NEVER-activated plans, so a deactivated plan stays
    draft while its jobs still correlate (the false-positive escape
    hatch) — while a never-activated draft with the same job activates
    on its own."""
    deactivated = await _export(chain_db)
    never_activated = await _export(chain_db)
    for plan in (deactivated, never_activated):
        plan.status = "active"
        plan.activated_at = utc_now()
    deactivated.status = "draft"  # the owner's Deactivate
    await chain_db.commit()

    chain_db.add(
        _job(runs=4, end_date=utc_now() + timedelta(hours=2))
    )
    await _refresh(chain_db, deactivated)
    await _refresh(chain_db, never_activated)

    assert (await _reload(chain_db, deactivated.id)).status == "draft"
    assert (await _reload(chain_db, never_activated.id)).status == "active"


async def test_purchased_target_completes_on_availability(chain_db):  # noqa: F811
    """Purchasing the target makes the whole chain unnecessary: the
    plan tracks only the target's pool availability — every other node
    is dead, so nothing else (not even an undelivered fuel job) blocks
    completion."""
    plan = await _export(chain_db, sources=["office:8000"])
    target = await _node(chain_db, plan.id, TYPHOON)
    target.sourcing = "purchase"
    await apply_sourcing_math(
        chain_db, await _plan_nodes(chain_db, plan.id),
        await _plan_materials(chain_db, plan.id),
    )
    await chain_db.commit()
    # Every raw requirement dropped: only the target is acquired.
    for row in await _plan_materials(chain_db, plan.id):
        if row.type_id != TYPHOON:
            assert row.required_qty == 0
    line = await _material(chain_db, plan.id, TYPHOON)
    assert line.is_purchase_line and line.required_qty == target.qty

    # A correlated job flips the draft active; the target absent from
    # the pool keeps it active (the dead fuel job delivers nothing that
    # matters).
    chain_db.add(_job(status="delivered", runs=1, successful_runs=1))
    await _refresh(chain_db, plan)
    assert (await _reload(chain_db, plan.id)).status == "active"

    # The target lands in the pool: the plan moves to sales.
    chain_db.add(
        Asset(
            owner_type="corporation", owner_id=CORP, item_id=9201,
            type_id=TYPHOON, quantity=target.qty, location_id=8000,
            location_flag="CorpSAG1", location_type="item",
            parent_location_id=8000, is_blueprint_copy=False,
            is_singleton=False,
        )
    )
    await chain_db.commit()
    await _refresh(chain_db, plan)
    plan = await _reload(chain_db, plan.id)
    assert plan.status == "sales" and plan.completed_at is not None


@respx.mock
async def test_refresh_maintains_the_ladder_flag(chain_db):  # noqa: F811
    """#203: the refresh stamps the plan's own count's max-days-saved
    rung on the row — the plans list's proactive flag, maintained at
    the tick's cadence so the pool's drift (a BPO bought, skills
    trained) keeps it honest."""
    import json as _json

    plan = await _export(chain_db)
    # The correlation helper skips the export route's synchronous
    # refresh, so the flag starts NULL — the refresh's stamp is what
    # the tick maintains.
    assert plan.ladder_days_saved is None
    await _refresh(chain_db, plan)

    # The chain_db golden: the CPG rung tops the ladder at ×10 (its
    # 2400s copy duration rides this fixture's slice; the pure
    # planner_db world's Typhoon golden is the ladder suite's own).
    assert plan.ladder_blueprint_type_id == 20411
    assert plan.ladder_days_saved == pytest.approx(2 + 5 / 9, abs=1e-3)

    # The same rung the priced report ranks, pricing-free (the flag
    # never reads the books).
    participants = [
        row["character_id"] for row in _json.loads(plan.participants_json)
    ]
    ladder = await bpo_ladder_for_target(
        chain_db,
        TYPHOON,
        count=plan.units,
        participants=participants,
        pricing=False,
    )
    top = ladder.rungs[0]
    assert plan.ladder_blueprint_type_id == top.blueprint_type_id
    assert plan.ladder_days_saved == pytest.approx(top.days_saved, abs=1e-9)


@respx.mock
async def test_refresh_ladder_flag_degrades_to_null(chain_db):  # noqa: F811
    """A target outside the catalog (a raw material pinned as a plan's
    target by hand, the pre-catalog shape) reads NULL — the flag
    renders nowhere, never errors the refresh."""
    plan = await _export(chain_db)
    plan.target_type_id = TRITANIUM
    await chain_db.commit()

    await _refresh(chain_db, plan)

    assert plan.ladder_days_saved is None
    assert plan.ladder_blueprint_type_id is None
