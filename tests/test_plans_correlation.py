"""Industry-job correlation tests (M6 PR 6): the heuristic matcher
that attaches synced industry jobs to plan nodes — blueprint type plus
the ESI→SDE activity reconciliation as the keys, the pinned facility's
sighting location as a filter (only when the structure has one), plan
creation as the recency floor, and the global one-claim rule across
concurrent plans. The matcher itself is pure; these tests drive it
through the DB pass (refresh_job_claims) over the miniature golden
chain so the pinned facilities and node rows are real exports, plus
one hand-built-refs test for the within-plan phase preference."""

import json
from datetime import timedelta

from sqlalchemy import select

from app.db import utc_now
from app.models import (
    AssetName,
    Blueprint,
    BuildPlan,
    BuildPlanAssignment,
    BuildPlanJob,
    BuildPlanMaterial,
    BuildPlanNode,
    IndustryJob,
    Structure,
)
from app.planner import chain_plan
from app.plans import (
    PlanNodeRef,
    PlanRef,
    activate_claimed_drafts,
    cancelled_node_runs,
    consumed_by_type,
    correlate_jobs,
    material_groups,
    multibuy_lines,
    node_consumed_demands,
    plan_consumed,
    plan_job_views,
    refresh_job_claims,
    refresh_plan,
    snapshot_plan,
    stock_gap_meters,
)
from tests.test_planner_chain import (  # noqa: F401  (fixture)
    CARBIDE,
    CPG,
    FUEL,
    TYPHOON,
    _facilities,
    chain_db,
)
from tests.test_planner_plan import MAIN, planner_db  # noqa: F401  (fixture)

CORP = 98000001
FUEL_BP = 4101  # the fuel block's manufacturing blueprint
REACTION_BP = 46207  # the carbide formula (SDE activity 11)
TARGET_BP = 998  # the Typhoon Blueprint (the fixture's catalog id)
CPG_BP = 20411  # the Capital Power Generator's BPC

# Unique job ids per call — the industry_jobs key is owner × job_id.
_job_seq = iter(range(1, 100_000))


def _job(**fields):
    """A synced corp industry job one hour from now by default — every
    matcher key overridable."""
    defaults = dict(
        owner_type="corporation",
        owner_id=CORP,
        job_id=next(_job_seq),
        installer_id=MAIN,
        activity_id=1,
        blueprint_type_id=FUEL_BP,
        runs=1,
        successful_runs=None,
        status="active",
        start_date=utc_now() + timedelta(hours=1),
        end_date=None,
        completed_date=None,
        station_id=None,
    )
    defaults.update(fields)
    return IndustryJob(**defaults)


async def _export(db, units=10, sources=None) -> BuildPlan:
    """A real exported plan over the golden chain — the route handler's
    chain_plan + snapshot_plan pair, minus the HTTP layer. `sources`
    pins the material-source selection (None = the default set)."""
    facilities = await _facilities(db)
    resolved = await chain_plan(
        db,
        target_type_id=TYPHOON,
        units=units,
        facilities=facilities,
        material_sources=sources,
    )
    plan = await snapshot_plan(
        db,
        resolved=resolved,
        facilities=facilities,
        name=f"Correlation ×{units}",
        source_query="",
        sources=sources,
    )
    await db.commit()
    return plan


async def _node(db, plan_id, type_id) -> BuildPlanNode:
    row = (
        await db.execute(
            select(BuildPlanNode).where(
                BuildPlanNode.plan_id == plan_id,
                BuildPlanNode.type_id == type_id,
            )
        )
    ).scalar_one()
    return row


async def _claim_rows(db) -> list[BuildPlanJob]:
    return (
        (
            await db.execute(
                select(BuildPlanJob).order_by(
                    BuildPlanJob.plan_id, BuildPlanJob.node_id, BuildPlanJob.job_id
                )
            )
        )
        .scalars()
        .all()
    )


async def test_blueprint_and_activity_claim_the_node(chain_db):  # noqa: F811
    """A job whose blueprint and (reconciled) activity equal a node's
    claims it — the strongest-key happy path."""
    plan = await _export(chain_db)
    job = _job()
    chain_db.add(job)

    claims = await refresh_job_claims(chain_db)
    await chain_db.commit()

    fuel = await _node(chain_db, plan.id, FUEL)
    assert [(c.plan_id, c.node_id, c.job_id) for c in claims] == [
        (plan.id, fuel.id, job.job_id)
    ]
    rows = await _claim_rows(chain_db)
    assert len(rows) == 1
    assert rows[0].owner_type == "corporation"
    assert rows[0].owner_id == CORP
    assert rows[0].job_id == job.job_id


async def test_reaction_activity_nine_reconciles_to_eleven(chain_db):  # noqa: F811
    """ESI reports reaction jobs under activity 9 while the SDE (and so
    the plan nodes) carry 11 — both report spellings claim the reaction
    node; a manufacturing-activity job on the same formula does not."""
    plan = await _export(chain_db)
    esi_reaction = _job(activity_id=9, blueprint_type_id=REACTION_BP)
    sde_spelling = _job(activity_id=11, blueprint_type_id=REACTION_BP)
    wrong_activity = _job(activity_id=1, blueprint_type_id=REACTION_BP)
    chain_db.add_all([esi_reaction, sde_spelling, wrong_activity])

    await refresh_job_claims(chain_db)
    await chain_db.commit()

    carbide = await _node(chain_db, plan.id, CARBIDE)
    rows = await _claim_rows(chain_db)
    assert {row.job_id for row in rows} == {esi_reaction.job_id, sde_spelling.job_id}
    assert all(row.node_id == carbide.id for row in rows)


async def test_location_filters_only_with_a_known_location(chain_db):  # noqa: F811
    """The location filter applies only when the node's pinned facility
    resolved to a sighting location: jobs elsewhere on that node miss,
    while a hand-entered facility (no location) matches loosely — the
    documented failure mode."""
    plan = await _export(chain_db)
    azbel = (
        await chain_db.execute(
            select(Structure).where(Structure.structure_type == "azbel")
        )
    ).scalar_one()
    azbel.location_id = 4_000_000_001
    at_facility = _job(station_id=4_000_000_001)
    elsewhere = _job(station_id=4_000_000_002)
    # The reaction facility (Tatara) is hand-entered: any location.
    loose = _job(
        activity_id=9, blueprint_type_id=REACTION_BP, station_id=999_999
    )
    chain_db.add_all([at_facility, elsewhere, loose])

    await refresh_job_claims(chain_db)
    await chain_db.commit()

    fuel = await _node(chain_db, plan.id, FUEL)
    carbide = await _node(chain_db, plan.id, CARBIDE)
    rows = await _claim_rows(chain_db)
    assert {(row.node_id, row.job_id) for row in rows} == {
        (fuel.id, at_facility.job_id),
        (carbide.id, loose.job_id),
    }


async def test_pre_export_installs_never_claim(chain_db):  # noqa: F811
    """Recency floor: a job started before the plan was exported belongs
    to a previous effort; one started at the exact creation moment
    claims (the floor is inclusive)."""
    plan = await _export(chain_db)
    before = _job(start_date=plan.created_at - timedelta(seconds=1))
    at_floor = _job(start_date=plan.created_at)
    chain_db.add_all([before, at_floor])

    await refresh_job_claims(chain_db)
    await chain_db.commit()

    rows = await _claim_rows(chain_db)
    assert [row.job_id for row in rows] == [at_floor.job_id]


async def test_terminal_job_statuses_never_claim(chain_db):  # noqa: F811
    """cancelled/reverted jobs are excluded; the live spellings
    (active, paused, ready, delivered) all carry claims."""
    await _export(chain_db)
    jobs = {
        status: _job(status=status)
        for status in (
            "active", "paused", "ready", "delivered", "cancelled", "reverted",
        )
    }
    chain_db.add_all(jobs.values())

    await refresh_job_claims(chain_db)
    await chain_db.commit()

    live = {
        jobs[status].job_id for status in ("active", "paused", "ready", "delivered")
    }
    rows = await _claim_rows(chain_db)
    assert {row.job_id for row in rows} == live


async def test_one_claim_per_job_oldest_plan_wins(chain_db):  # noqa: F811
    """The global one-claim rule: a job matching nodes in two concurrent
    plans claims into the older one only — the concurrent-plan
    false-positive guard."""
    first = await _export(chain_db)
    second = await _export(chain_db)
    # Make the ordering explicit (a same-instant pair would fall to ids).
    first.created_at = first.created_at - timedelta(days=1)
    job = _job()
    chain_db.add(job)

    await refresh_job_claims(chain_db)
    await chain_db.commit()

    rows = await _claim_rows(chain_db)
    assert len(rows) == 1
    assert rows[0].plan_id == first.id != second.id
    assert rows[0].job_id == job.job_id


async def test_terminal_plans_do_not_claim(chain_db):  # noqa: F811
    """Abandoned (and complete) plans leave the matching pool — their
    nodes' claims are not written, so a live sibling takes the job."""
    abandoned = await _export(chain_db)
    live = await _export(chain_db)
    abandoned.status = "abandoned"
    job = _job()
    chain_db.add(job)

    await refresh_job_claims(chain_db)
    await chain_db.commit()

    rows = await _claim_rows(chain_db)
    assert len(rows) == 1
    assert rows[0].plan_id == live.id


async def test_claims_rewrite_wholesale(chain_db):  # noqa: F811
    """The write path replaces build_plan_jobs wholesale: stale rows
    from a previous pass (a job that no longer matches, a claim whose
    job went terminal) are gone after the refresh."""
    plan = await _export(chain_db)
    fuel = await _node(chain_db, plan.id, FUEL)
    cancelled = _job(status="cancelled")
    live = _job()
    chain_db.add_all([cancelled, live])
    chain_db.add_all(
        [
            # A claim whose job went terminal since the last pass…
            BuildPlanJob(
                plan_id=plan.id,
                node_id=fuel.id,
                owner_type="corporation",
                owner_id=CORP,
                job_id=cancelled.job_id,
            ),
            # …and one whose job key no longer matches anything.
            BuildPlanJob(
                plan_id=plan.id,
                node_id=fuel.id,
                owner_type="corporation",
                owner_id=CORP,
                job_id=987_654,
            ),
        ]
    )

    await refresh_job_claims(chain_db)
    await chain_db.commit()

    rows = await _claim_rows(chain_db)
    assert [row.job_id for row in rows] == [live.job_id]


def test_within_plan_a_job_claims_the_earliest_phase():
    """Recurring-commodity shape (the Charon chain's rule): the same
    blueprint at two phases of one plan — the earlier phase claims
    first (build order), the later occurrence waits for its own jobs.
    Pure: hand-built refs, no DB."""
    plan = PlanRef(
        plan_id=1,
        created_at=utc_now(),
        nodes=(
            PlanNodeRef(
                node_id=11, phase=0, blueprint_type_id=500,
                activity_id=1, facility_location_id=None,
            ),
            PlanNodeRef(
                node_id=12, phase=2, blueprint_type_id=500,
                activity_id=1, facility_location_id=None,
            ),
        ),
    )
    job = _job(blueprint_type_id=500)
    claims = correlate_jobs([plan], [job])
    assert [(claim.node_id, claim.job_id) for claim in claims] == [
        (11, job.job_id)
    ]


async def test_output_alignment_flags_only_real_mismatches(chain_db):  # noqa: F811
    """Issue #216 slice 3 → #244: the delivery-alignment read, per
    node. A claimed home adds the output expectation (the synced
    container label) to every correlated node's view — each node
    reading ITS OWN facility kind's claim — and a job whose synced
    output_location_id is not null and differs from ITS home flags its
    node, while null (unknown, never a mismatch) and a matching
    location do not. A plan without a claim reads neither."""
    plan = await _export(chain_db)
    # A split claim: the manufacturing home differs from the
    # reaction home, so carbide's expectation can't drift in from the
    # fuel node's.
    plan.owned_containers_json = json.dumps(
        {"manufacturing": 9200, "reactions": 9300}
    )
    chain_db.add_all(
        [
            AssetName(
                owner_type="corporation",
                owner_id=CORP,
                item_id=9200,
                name="__typhoon build",
            ),
            AssetName(
                owner_type="corporation",
                owner_id=CORP,
                item_id=9300,
                name="__typhoon rxn home",
            ),
        ]
    )
    # Fuel node: one job with a null output location (an older job or
    # an edge install — unknown, not a mismatch), one pointed at ITS
    # home. Carbide node: one job pointed elsewhere.
    unknown = _job()
    aligned = _job(output_location_id=9200)
    elsewhere = _job(
        activity_id=9, blueprint_type_id=REACTION_BP, output_location_id=9201
    )
    chain_db.add_all([unknown, aligned, elsewhere])

    await refresh_job_claims(chain_db)
    await chain_db.commit()

    fuel = await _node(chain_db, plan.id, FUEL)
    carbide = await _node(chain_db, plan.id, CARBIDE)
    views = await plan_job_views(
        chain_db,
        plan.id,
        home_item_ids={fuel.id: 9200, carbide.id: 9300},
    )
    assert views[fuel.id]["output_home"] == "__typhoon build"
    assert views[fuel.id]["output_mismatch"] is False
    assert views[carbide.id]["output_home"] == "__typhoon rxn home"
    assert views[carbide.id]["output_mismatch"] is True

    # No claim held: no expectation, and a differing output reads as
    # nothing — there is no home to differ from.
    plan.owned_containers_json = None
    await chain_db.commit()
    views = await plan_job_views(chain_db, plan.id)
    assert views[fuel.id]["output_home"] is None
    assert all(not view["output_mismatch"] for view in views.values())


async def test_job_split_shape_never_changes_material_requirements(chain_db):  # noqa: F811
    """Issue #219's verification ask: raw input requirements derive from
    RUNS, never from the dealt job split — the same chain over a
    two-copy pool and a one-copy pool deals different job shapes (and
    locks different concurrency) but materializes identical acquisition
    rows and identical node runs."""
    from sqlalchemy import delete

    plan_a = await _export(chain_db)

    async def _facts(db, plan_id):
        cpg = (
            (
                await db.execute(
                    select(BuildPlanNode).where(
                        BuildPlanNode.plan_id == plan_id,
                        BuildPlanNode.type_id == CPG,
                    )
                )
            )
            .scalar_one()
        )
        dealt = (
            (
                await db.execute(
                    select(BuildPlanAssignment).where(
                        BuildPlanAssignment.node_id == cpg.id
                    )
                )
            )
            .scalars()
            .all()
        )
        materials = {
            row.type_id: row.required_qty
            for row in (
                await db.execute(
                    select(BuildPlanMaterial).where(
                        BuildPlanMaterial.plan_id == plan_id
                    )
                )
            ).scalars()
        }
        return cpg, dealt, materials

    cpg_a, dealt_a, materials_a = await _facts(chain_db, plan_a.id)

    # The fixture pool: two copies (5 + 6 runs). The deal caps at the
    # copies and carries the 147-run shortfall as a remainder job.
    assert cpg_a.runs == 158
    assert sum(row.jobs for row in dealt_a) == 3  # 5 + 6 + the remainder

    # One 11-run copy instead: a different deal — one copy-clamped job
    # plus the remainder — over the same target.
    await chain_db.execute(
        delete(Blueprint).where(Blueprint.type_id == 20411)
    )
    chain_db.add(
        Blueprint(
            owner_type="corporation",
            owner_id=CORP,
            item_id=3009,
            type_id=20411,
            location_id=60003743,
            location_flag="CorpSAG2",
            quantity=1,
            runs=11,
            material_efficiency=0,
            time_efficiency=0,
        )
    )
    await chain_db.commit()
    plan_b = await _export(chain_db)
    cpg_b, dealt_b, materials_b = await _facts(chain_db, plan_b.id)

    # Different job shapes over the identical target…
    assert cpg_b.runs == cpg_a.runs
    assert sum(row.jobs for row in dealt_b) == 2  # 11 + the remainder
    # …identical raw input requirements: the split never touches the
    # materials arithmetic (runs × per-run, ME from the same selection).
    assert materials_b == materials_a


async def test_runs_short_gates_the_copy_pool(chain_db):  # noqa: F811
    """Issue #219's availability check: a copy-backed node whose pool
    cannot cover its runs reads runs-short — the blueprint-missing
    family (acquisition resolves it, the chain building never does) —
    and the gating text names the pool against the need, regardless of
    blueprint count."""
    from app.plans import gating_text

    plan = await _export(chain_db)
    cpg = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(
                    BuildPlanNode.plan_id == plan.id,
                    BuildPlanNode.type_id == CPG,
                )
            )
        )
        .scalar_one()
    )
    assert cpg.state_reason == "runs-short"
    assert cpg.bpc_pool_runs == 11
    assert gating_text(cpg, set()) == "pool BPCs hold 11 of 158 runs"


# --- #216 slice 4: the consumed term --------------------------------------------


def _shell_node(node_id: int, runs: int, demands) -> BuildPlanNode:
    """A detached BuildPlanNode for the pure derivation tests — a real
    ORM instance (never added to a session), only the fields
    node_consumed_demands and stock_gap_meters read."""
    node = BuildPlanNode(
        id=node_id,
        plan_id=1,
        phase=0,
        type_id=9000 + node_id,
        name=f"Node {node_id}",
        qty=runs,
        runs=runs,
        jobs=0,
        activity_id=1,
        blueprint_type_id=9000 + node_id,
        products_per_run=1,
        me=0,
        te=0,
        materials_json=json.dumps(demands),
        available_qty=0,
    )
    node.state_reason = "stock-gap"
    return node


def test_consumed_demands_are_runs_proportional():
    """The consumed term's shape (#216 slice 4, the approved design):
    a claimed job consumes its runs-proportional share of its node's
    input bill — exact at integer boundaries, the bill being
    runs-linear by construction — every demand type keyed per node,
    aggregated per type across nodes."""
    node = _shell_node(
        11,
        runs=10,
        demands=[
            {"type_id": 34, "required_qty": 1000},
            {"type_id": 35, "required_qty": 500},
        ],
    )
    jobs = [_job(runs=4), _job(runs=1)]
    consumed = node_consumed_demands([node], {11: jobs})
    # 5 of 10 runs claimed → half the bill.
    assert consumed == {11: {34: 500, 35: 250}}
    assert consumed_by_type(consumed) == {34: 500, 35: 250}


def test_consumed_demands_cap_at_the_bill_and_drop_unclaimable():
    """Claimed runs beyond the node's never consume more than the
    bill, and only CLAIMABLE_STATUSES jobs count — a cancelled job in
    the join reads as nothing (its claim drops on the next correlation
    pass, so its consumption drops with it: under the no-return
    assumption, owner direction 2026-12-25, its materials genuinely
    re-enter the missing set)."""
    node = _shell_node(12, runs=5, demands=[{"type_id": 34, "required_qty": 500}])
    cancelled = _job(runs=5, status="cancelled")
    over = _job(runs=99, status="delivered")
    assert node_consumed_demands([node], {12: [cancelled, over]}) == {
        12: {34: 500}
    }
    # No claims, no consumption.
    assert node_consumed_demands([node], {}) == {}


def test_multibuy_lines_net_the_consumed_term():
    """The buy list never offers a quantity installed jobs already
    consumed — the filter and the quantity both net the term, in
    either mode's arithmetic (#216 slice 4)."""
    row = BuildPlanMaterial(
        plan_id=1,
        type_id=3,
        name="Robotics",
        required_qty=100,
        available_qty=0,
        acquire_via="Market",
    )
    assert multibuy_lines([row], {3: 100}) == []
    assert multibuy_lines([row], {3: 50}) == [("Robotics", 50)]
    assert multibuy_lines([row]) == [("Robotics", 100)]


def test_stock_gap_meters_count_consumed_as_progress():
    """The gating meter's coverage counts the consumed share as
    progress and lets stock cover only the remaining need — a
    partially-delivered node that re-gates reads its pending share's
    honest coverage, never a meter that ignores the work already
    done (#216 slice 4)."""
    node = _shell_node(21, runs=10, demands=[{"type_id": 34, "required_qty": 1000}])
    material = BuildPlanMaterial(
        plan_id=1,
        type_id=34,
        name="Tritanium",
        required_qty=1000,
        available_qty=300,
    )
    # 400 consumed, 300 on hand → 700 of 1000.
    assert stock_gap_meters([node], [material], {21: {34: 400}}) == {21: 70}
    # Stock beyond the pending need caps at the requirement.
    material.available_qty = 999
    assert stock_gap_meters([node], [material], {21: {34: 400}}) == {21: 100}


def test_the_floor_consumes_the_frontier_waves_unclaimed_share():
    """The installed-wave floor (#559): a node whose wave installed
    consumes its inputs even when no job ever claimed it — the claims
    are one observation of the install, the wave model's obligation
    through the frontier is the other. The floor caps at the node's
    runs, lifts a claimed node to the bigger of the two reads, and
    claims beyond the frontier (an early-started future wave) keep
    their own consumption."""
    node = _shell_node(31, runs=12, demands=[{"type_id": 34, "required_qty": 1200}])
    key = (9031, 0)

    # No claims at all: the floor alone consumes the wave's
    # obligation — the plan-17 shape, where the matcher never saw a
    # job but the wave installed around the credited work.
    assert node_consumed_demands([node], {}, frontier_runs={key: 12}) == {
        31: {34: 1200}
    }

    # A partial claim under a partial floor: the bigger read wins
    # (4 claimed runs of 12; the wave obligated 6).
    jobs = [_job(runs=4, status="delivered")]
    assert node_consumed_demands(
        [node], {31: jobs}, frontier_runs={key: 6}
    ) == {31: {34: 600}}

    # A floor past the node's own runs caps at the node's — an
    # over-dealt model never consumes more than the bill.
    assert node_consumed_demands(
        [node], {31: jobs}, frontier_runs={key: 99}
    ) == {31: {34: 1200}}

    # Claims beyond the floor keep their consumption: an
    # early-started future wave is real work, floor or no floor.
    early = [_job(runs=12, status="delivered")]
    assert node_consumed_demands(
        [node], {31: early}, frontier_runs={key: 6}
    ) == {31: {34: 1200}}

    # A key the floor never reached stays claims-only.
    assert node_consumed_demands(
        [node], {31: jobs}, frontier_runs={(9999, 0): 12}
    ) == {31: {34: 400}}


def test_cancelled_node_runs_carve_the_floor_per_the_matchers_gates():
    """The carve-out (#559, holding #216's cancel-return rule): a
    cancelled job's runs subtract from the floor — its materials
    genuinely re-enter the missing set, because the plan must
    re-acquire them to redo the work. The match mirrors the claims
    walk (blueprint, reconciled activity, the export-date floor,
    first match phase-ascending) minus the claimable-status filter;
    pre-export cancels belong to a previous effort, and purchase-marked
    nodes never match."""
    node = _shell_node(41, runs=10, demands=[{"type_id": 34, "required_qty": 500}])
    node.activity_id = 1
    node.blueprint_type_id = 4101
    node.sourcing = "build"
    purchased = _shell_node(42, runs=10, demands=[{"type_id": 34, "required_qty": 50}])
    purchased.activity_id = 1
    purchased.blueprint_type_id = 4101
    purchased.sourcing = "purchase"
    other = _shell_node(43, runs=10, demands=[{"type_id": 34, "required_qty": 50}])
    other.activity_id = 1
    other.blueprint_type_id = 4101
    other.sourcing = "build"
    exported = utc_now()

    def cancelled_job(**fields):
        defaults = dict(
            runs=1,
            status="cancelled",
            blueprint_type_id=4101,
            activity_id=1,
            start_date=exported + timedelta(hours=1),
        )
        defaults.update(fields)
        return _job(**defaults)

    # A post-export cancel on the node's blueprint carves its runs.
    assert cancelled_node_runs([node], [cancelled_job(runs=4)], exported) == {
        (9041, 0): 4
    }
    # Pre-export cancels belong to a previous effort — no carve.
    assert (
        cancelled_node_runs(
            [node],
            [cancelled_job(runs=4, start_date=exported - timedelta(hours=1))],
            exported,
        )
        == {}
    )
    # A mismatched activity never carves (9 reconciles to reactions).
    assert (
        cancelled_node_runs(
            [node], [cancelled_job(runs=4, activity_id=9)], exported
        )
        == {}
    )
    # Purchase-marked nodes left the calendar — they never match.
    assert cancelled_node_runs([purchased], [cancelled_job(runs=4)], exported) == {}
    # Sums across jobs, first matching node phase-ascending.
    assert cancelled_node_runs(
        [other, node], [cancelled_job(runs=4), cancelled_job(runs=3)], exported
    ) == {(9041, 0): 7}



async def test_the_consumed_term_nets_installed_jobs_out_of_the_gap(chain_db):  # noqa: F811
    """The owner's mid-execution find (#216 slice 4): once jobs
    install, their consumed inputs must stop reading as missing. A
    claimed job at the node's full run count retires the node's whole
    input bill from every gap surface — the acquisition table's gap
    and meter, and the multibuy's offers."""
    plan = await _export(chain_db, units=10)
    fuel = await _node(chain_db, plan.id, FUEL)
    chain_db.add(_job(runs=fuel.runs))
    await refresh_job_claims(chain_db)
    await chain_db.commit()

    consumed = await plan_consumed(chain_db, plan.id)
    demands = json.loads(fuel.materials_json)
    # The fuel node's bill, fully consumed at matching runs.
    assert consumed.node_demands[fuel.id] == {
        demand["type_id"]: demand["required_qty"] for demand in demands
    }

    materials = (
        (
            await chain_db.execute(
                select(BuildPlanMaterial).where(
                    BuildPlanMaterial.plan_id == plan.id
                )
            )
        )
        .scalars()
        .all()
    )
    groups = material_groups(materials, consumed=consumed.by_type)
    seen = 0
    for _label, rows in groups:
        for row in rows:
            used = min(
                consumed.by_type.get(row["row"].type_id, 0),
                row["row"].required_qty,
            )
            assert row["consumed"] == used
            assert row["gap"] == max(
                0, row["row"].required_qty - used - row["row"].available_qty
            )
            seen += 1
    assert seen == len(materials)

    # The multibuy agrees with the table: same net quantities.
    expected = sorted(
        multibuy_lines(materials, consumed.by_type),
    )
    offered = sorted(
        (
            row["row"].name,
            row["gap"],
        )
        for _label, rows in groups
        for row in rows
        if row["gap"] > 0 and row["row"].acquire_via != "Move from buffer"
    )
    assert offered == expected


def _bill(node: BuildPlanNode) -> dict[int, int]:
    """The node's own input bill as the consumed term's shape reads
    it — the test's expectation basis, never a hard-coded number."""
    return {
        demand["type_id"]: demand["required_qty"]
        for demand in json.loads(node.materials_json)
    }


async def test_the_installed_wave_floor_nets_installed_waves_out_of_the_gap(
    chain_db,  # noqa: F811
):
    """The plan-17 find (#559, owner direction 2026-12-28): on an
    ACTIVE plan with identified jobs, every wave at or below the
    frontier — the highest wave the credited work reaches — consumes
    its inputs, whether or not the claims cover them. One claimed run
    on the TARGET (the chain's last wave) means every schedulable
    wave installed before it: the unclaimed FUEL and CPG bills read
    fully consumed, the CPG's own share lifts from the single claimed
    run's to the wave's obligation, and the unschedulable carbide
    (the fixture's skill gate — no wave, no claims) stays tracked."""
    plan = await _export(chain_db, units=10)
    fuel = await _node(chain_db, plan.id, FUEL)
    carbide = await _node(chain_db, plan.id, CARBIDE)
    cpg = await _node(chain_db, plan.id, CPG)
    target = await _node(chain_db, plan.id, TYPHOON)

    # One run of the target's ten claims — an under-covering install
    # on the chain's last wave (the copy rider in wave 1 never counts:
    # a copied run consumes nothing). A DELIVERED job: the find's own
    # shape — the work ran — and a delivered job holds no slot, so the
    # deal the schedule reads stays the export's own.
    chain_db.add(
        _job(runs=1, status="delivered", blueprint_type_id=TARGET_BP)
    )
    await refresh_job_claims(chain_db)
    await activate_claimed_drafts(chain_db)
    await chain_db.commit()
    assert plan.status == "active"

    consumed = await plan_consumed(chain_db, plan.id)
    # The unclaimed fuel and CPG nodes consume their whole bills —
    # their waves installed around the credited target work.
    assert consumed.node_demands[fuel.id] == _bill(fuel)
    assert consumed.node_demands[cpg.id] == _bill(cpg)
    # The target's own share lifts to its wave's obligation — all ten
    # runs — never the single claimed run's.
    assert consumed.node_demands[target.id] == _bill(target)
    # The carbide never scheduled (the fixture's reaction gate) and
    # never claimed: nothing consumes, its redo stays the tracker's.
    assert carbide.id not in consumed.node_demands


async def test_the_floor_never_reaches_past_the_frontier_wave(chain_db):  # noqa: F811
    """A mid-chain claim floors only the waves it opens: one claimed
    run on the CPG (its first wave obligates 11 of 158 runs) consumes
    the unclaimed fuel bill and the CPG's eleven-run share, while the
    CPG's wave-3 remainder and the target's whole bill stay tracked —
    the floor is the installed work's boundary, never the model's
    clock."""
    plan = await _export(chain_db, units=10)
    fuel = await _node(chain_db, plan.id, FUEL)
    cpg = await _node(chain_db, plan.id, CPG)
    target = await _node(chain_db, plan.id, TYPHOON)

    chain_db.add(_job(runs=1, status="delivered", blueprint_type_id=CPG_BP))
    await refresh_job_claims(chain_db)
    await activate_claimed_drafts(chain_db)
    await chain_db.commit()

    consumed = await plan_consumed(chain_db, plan.id)
    # The fuel's wave installed (it precedes the CPG's): full bill.
    assert consumed.node_demands[fuel.id] == _bill(fuel)
    # The CPG consumes its first wave's obligation only — 11 of 158
    # runs — the claims' single run lifted to the wave's share.
    assert consumed.node_demands[cpg.id] == {
        type_id: required * 11 // 158
        for type_id, required in _bill(cpg).items()
    }
    # The target's wave never opened: nothing of it consumes.
    assert target.id not in consumed.node_demands


async def test_a_cancelled_job_carves_the_floor_so_the_redo_tracks(
    chain_db,  # noqa: F811
):
    """#216's cancel-return rule holds beneath the #559 floor: a
    cancelled job's materials genuinely re-enter the missing set —
    the plan must re-acquire them to redo the work — so its runs
    subtract from the floor while the waves around it stay consumed
    (the cancelled work is not installed work, whatever wave the
    model places it in)."""
    plan = await _export(chain_db, units=10)
    fuel = await _node(chain_db, plan.id, FUEL)
    target = await _node(chain_db, plan.id, TYPHOON)
    exported = utc_now()

    chain_db.add_all(
        [
            _job(runs=1, status="delivered", blueprint_type_id=TARGET_BP),
            _job(
                runs=10,
                status="cancelled",
                blueprint_type_id=TARGET_BP,
                start_date=exported + timedelta(hours=1),
            ),
        ]
    )
    await refresh_job_claims(chain_db)
    await activate_claimed_drafts(chain_db)
    await chain_db.commit()

    consumed = await plan_consumed(chain_db, plan.id)
    # The target's floor carved back to the one claimed run: a tenth
    # of its bill — the redo's materials, not a missing share of
    # finished work.
    assert consumed.node_demands[target.id] == {
        type_id: required * 1 // 10
        for type_id, required in _bill(target).items()
    }
    # The fuel's own consumption is untouched by the target's cancel
    # — its wave installed and delivered.
    assert consumed.node_demands[fuel.id] == _bill(fuel)


async def test_the_floor_never_applies_off_active(chain_db):  # noqa: F811
    """The floor is the ACTIVE plan's execution read (the owner's
    scope: plans with identified running work). A draft with claims —
    the pre-activation window the observation clock closes in seconds
    — keeps the claims-only term: nothing wave-shaped has executed."""
    plan = await _export(chain_db, units=10)
    fuel = await _node(chain_db, plan.id, FUEL)
    target = await _node(chain_db, plan.id, TYPHOON)

    chain_db.add(_job(runs=1, status="delivered", blueprint_type_id=TARGET_BP))
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    assert plan.status == "draft"  # never activated: the claims stand

    consumed = await plan_consumed(chain_db, plan.id)
    # Claims-only: the single claimed run's share on the target, and
    # the unclaimed fuel node consumes nothing.
    assert consumed.node_demands[target.id] == {
        type_id: required * 1 // 10
        for type_id, required in _bill(target).items()
    }
    assert fuel.id not in consumed.node_demands




async def _reload_active_plan(db, plan_id):
    return (
        await db.execute(
            select(BuildPlan)
            .where(BuildPlan.id == plan_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def test_activate_claimed_drafts_holds_the_sticky_rule(chain_db):  # noqa: F811
    """The activation half pulled forward onto the observation clock
    (the plan-12 find, 2026-12-26): a never-activated draft with
    claims flips to active the moment the correlation lands; the
    sticky rule holds exactly — an owner-deactivated plan (its
    activated_at stamp) is never overridden by the tick."""
    plan = await _export(chain_db)

    # No claims yet: nothing flips.
    assert await activate_claimed_drafts(chain_db) == []

    # A claimed job: the draft activates on the spot.
    chain_db.add(_job())
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    assert await activate_claimed_drafts(chain_db) == [plan.id]
    plan = await _reload_active_plan(chain_db, plan.id)
    assert plan.status == "active" and plan.activated_at is not None

    # Already active: the idempotent no-op.
    await chain_db.commit()
    assert await activate_claimed_drafts(chain_db) == []

    # The sticky rule: the owner deactivates (back to draft, the
    # activation stamp stays) — the claim still exists, but the
    # observation never overrides the owner's control.
    plan.status = "draft"
    await chain_db.commit()
    assert await activate_claimed_drafts(chain_db) == []
    plan = await _reload_active_plan(chain_db, plan.id)
    assert plan.status == "draft"


async def test_activate_claimed_drafts_flips_approved_plans(chain_db):  # noqa: F811
    """#538: the sticky rule's set widens to the approved state — a
    never-activated approved plan with claims flips to active exactly
    as a draft does (an in-game install means the materials arrived),
    and the clock stamps at the flip."""
    plan = await _export(chain_db)
    plan.status = "approved"
    await chain_db.commit()

    chain_db.add(_job())
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    assert await activate_claimed_drafts(chain_db) == [plan.id]
    plan = await _reload_active_plan(chain_db, plan.id)
    assert plan.status == "active" and plan.activated_at is not None


async def test_a_pinned_claim_carries_the_pre_export_work(chain_db):  # noqa: F811
    """#561 (the plan-17 find): a job starting before the plan's export
    never clears the date gate — by design. Linked by hand (the pinned
    claim), it flows everywhere a claim flows: the node's delivered
    count and stage re-derive through the refresh, and the correlation
    pass's own rewrite preserves the pin (the matcher never re-decides
    the job while it stands)."""
    plan = await _export(chain_db, units=10)
    target = await _node(chain_db, plan.id, TYPHOON)

    # The claimed half: one post-export delivered job — 6 of the
    # target's 10 runs.
    chain_db.add(
        _job(
            runs=6,
            successful_runs=6,
            status="delivered",
            blueprint_type_id=TARGET_BP,
        )
    )
    await refresh_job_claims(chain_db)
    await activate_claimed_drafts(chain_db)
    await chain_db.commit()
    await refresh_plan(chain_db, plan)
    await chain_db.commit()
    target = await _node(chain_db, plan.id, TYPHOON)
    assert target.delivered_qty == 6 and target.state != "complete"

    # The pre-export job: started before the export, delivered
    # in-game — the date gate rejects it, the pin claims it.
    pre_export = _job(
        runs=4,
        successful_runs=4,
        status="delivered",
        blueprint_type_id=TARGET_BP,
        start_date=plan.created_at - timedelta(minutes=1),
    )
    chain_db.add(pre_export)
    chain_db.add(
        BuildPlanJob(
            plan_id=plan.id,
            node_id=target.id,
            owner_type="corporation",
            owner_id=CORP,
            job_id=pre_export.job_id,
            pinned=True,
        )
    )
    claims = await refresh_job_claims(chain_db)
    await refresh_plan(chain_db, plan)
    await chain_db.commit()

    # The pass's return carries the pin as a claim; the rewrite kept
    # it (and dropped nothing of the matcher's).
    assert (plan.id, target.id, pre_export.job_id) in {
        (claim.plan_id, claim.node_id, claim.job_id) for claim in claims
    }
    target = await _node(chain_db, plan.id, TYPHOON)
    assert target.delivered_qty == target.qty == 10
    assert target.state == "complete"

    # The next pass keeps the pin standing.
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    pinned = (
        await chain_db.execute(
            select(BuildPlanJob).where(BuildPlanJob.job_id == pre_export.job_id)
        )
    ).scalar_one()
    assert pinned.pinned and pinned.plan_id == plan.id
