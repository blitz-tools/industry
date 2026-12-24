"""Build-plan export tests (M6 PR 5): POST /plans snapshots the resolved
chain into build_plans / build_plan_nodes / build_plan_materials — the
plan of record. Snapshot fidelity asserts against the miniature golden
chain (the chain_db fixture's Typhoon slice), so every planner-page
golden carries onto the persisted rows; the fork rules pin the
Re-run semantics (auto-abandon only on the explicit from_plan path)."""

import json
from urllib.parse import parse_qs, urlparse

import pytest
import respx
from sqlalchemy import select

from app.models import (
    BuildPlan,
    BuildPlanAssignment,
    BuildPlanMaterial,
    BuildPlanNode,
    Skill,
    Structure,
    StructureRegistration,
)
from app.plans import invention_structure_name, pool_badge
from tests.conftest import token_response
from tests.test_planner_chain import chain_db  # noqa: F401  (fixture)
from tests.test_planner_plan import MAIN, planner_db  # noqa: F401  (fixture)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"

TYPHOON = 644
CPG = 20410
CARBIDE = 16672
FUEL = 4100
ICE = 4102
TRITANIUM = 34
CORP_MEMBER = 5678
MASS_PRODUCTION = 3387
ADV_MASS_PRODUCTION = 24625
ADVANCED_INDUSTRY_SKILL = 22242


async def _grant_full_pool(db_session):
    """Make both in-corp participants full manufacturers: the Typhoon's
    Advanced Industry 3 gate for Corp Mate, and the slot families
    (base 1 + Mass Production 5 + Advanced Mass Production 4 = 10
    manufacturing ceilings each) for both — so a ×100 Typhoon's
    pool-fill sizing has twenty slots to fill."""
    rows = []
    for owner in (MAIN, CORP_MEMBER):
        for skill_id, level in ((MASS_PRODUCTION, 5), (ADV_MASS_PRODUCTION, 4)):
            rows.append(
                Skill(
                    owner_type="character",
                    owner_id=owner,
                    skill_id=skill_id,
                    trained_skill_level=level,
                    active_skill_level=level,
                    skillpoints_in_skill=1000 * level,
                )
            )
    rows.append(
        Skill(
            owner_type="character",
            owner_id=CORP_MEMBER,
            skill_id=ADVANCED_INDUSTRY_SKILL,
            trained_skill_level=3,
            active_skill_level=3,
            skillpoints_in_skill=3000,
        )
    )
    db_session.add_all(rows)
    await db_session.commit()


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


async def _export(client, **fields):
    """POST the export form (the planner page's hidden fields) and return
    the created plan's id via the redirect target."""
    response = await client.post("/plans", data=fields, follow_redirects=False)
    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("/plans/")
    return int(location.rsplit("/", 1)[1])


async def _plan_row(db, plan_id) -> BuildPlan:
    plan = await db.get(BuildPlan, plan_id)
    assert plan is not None
    return plan


async def _nodes(db, plan_id) -> dict[int, BuildPlanNode]:
    rows = (
        (
            await db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan_id)
            )
        )
        .scalars()
        .all()
    )
    return {row.type_id: row for row in rows}


async def _materials(db, plan_id) -> dict[int, BuildPlanMaterial]:
    rows = (
        (
            await db.execute(
                select(BuildPlanMaterial).where(BuildPlanMaterial.plan_id == plan_id)
            )
        )
        .scalars()
        .all()
    )
    return {row.type_id: row for row in rows}


@respx.mock
async def test_export_requires_auth(client, chain_db):  # noqa: F811
    response = await client.post(
        "/plans", data={"target": TYPHOON, "qty": 10}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"


@respx.mock
async def test_export_pins_the_buffer_refs(client, chain_db):  # noqa: F811
    """#413's export pin: a staged buffer rides sources_json beside the
    counted selection (the dict shape); a buffer-less export keeps the
    legacy plain-list shape; the detail's readers accept both, and the
    Re-run query round-trips the buffer refs."""
    await _login(client)
    # The legacy shape: counted only, nothing staged.
    plan_id = await _export(client, target=TYPHOON, qty=10, src="office:8000")
    plan = await _plan_row(chain_db, plan_id)
    assert json.loads(plan.sources_json) == ["office:8000"]
    assert pool_badge(plan) == "1 source"
    # The dict shape: a buffer staged beside the counted selection.
    plan_id = await _export(
        client,
        target=TYPHOON,
        qty=10,
        src="office:8000",
        buf="division:8000:1",
    )
    plan = await _plan_row(chain_db, plan_id)
    assert json.loads(plan.sources_json) == {
        "counted": ["office:8000"],
        "buffer": ["division:8000:1"],
    }
    assert pool_badge(plan) == "1 source · 1 buffer"
    assert "buf=division%3A8000%3A1" in plan.source_query
    # A buffer with NOTHING counted is a real state (hints only).
    plan_id = await _export(client, target=TYPHOON, qty=10, buf="office:8000")
    plan = await _plan_row(chain_db, plan_id)
    assert json.loads(plan.sources_json) == {
        "counted": None,
        "buffer": ["office:8000"],
    }
    assert pool_badge(plan) == "1 buffer"


@respx.mock
async def test_export_snapshots_the_golden_chain(client, chain_db):  # noqa: F811
    """The plan of record: every planner-page golden carries onto the
    persisted rows — node identity and calc snapshot, materials, pinned
    facilities and participants, the copy readout, and the export-time
    stage states and availability (the office pinned — issue #225's
    default measures nothing, and the stage states need coverage)."""
    await _login(client)
    plan_id = await _export(client, target=TYPHOON, qty=10, src="office:8000")

    plan = await _plan_row(chain_db, plan_id)
    assert plan.status == "draft"
    assert plan.name == "Typhoon ×10"  # the default name
    assert plan.target_type_id == TYPHOON and plan.target_name == "Typhoon"
    assert plan.units == 10
    assert plan.corporation_id == 98000001  # the main's corp, the pool key
    assert plan.source_query == "?target=644&qty=10&src=office%3A8000"
    assert plan.superseded_by_plan_id is None
    assert plan.activated_at is None and plan.abandoned_at is None

    # Participants pinned as the RESOLVED pool (ids + the time readouts).
    participants = json.loads(plan.participants_json)
    by_id = {row["character_id"]: row for row in participants}
    assert set(by_id) == {MAIN, 5678}
    assert by_id[MAIN]["name"] == "Test Pilot"
    assert by_id[MAIN]["holds_target_gate"] is True
    assert by_id[5678]["missing_target_skills"] == ["Advanced Industry 3"]

    # Facilities pinned per activity (registry defaults included); the
    # copy readout rides beside them.
    facilities = json.loads(plan.facilities_json)
    assert set(facilities) == {
        "manufacturing", "copying", "invention", "reactions"
    }
    assert facilities["manufacturing"]["structure_name"] == "Amamake - Test Azbel"
    # #436's pin shape: the fitted rig set frozen as decoded facts
    # (identity + bases + the rig's own security modifiers — an SDE
    # re-balance never moves an exported plan).
    pinned_rigs = facilities["manufacturing"]["rigs"]
    assert [rig["type_id"] for rig in pinned_rigs] == [37166, 43718]
    assert pinned_rigs[0]["family"] == "ship-large"
    assert pinned_rigs[0]["me_base"] == 2.0
    assert pinned_rigs[0]["security"] == {"high": 1.0, "low": 1.9, "null": 2.1}
    assert pinned_rigs[1]["family"] == "component-capital"
    assert "me_rig" not in facilities["manufacturing"]
    assert facilities["manufacturing"]["tax_rate"] == 0.005
    assert facilities["reactions"]["structure_name"] == "Amamake - Test Tatara"
    assert facilities["copying"] is None and facilities["invention"] is None
    assert plan.copy_facility_json is None
    assert plan.copy_seconds_per_run == 9_180
    assert plan.copy_total_seconds == 91_800
    assert json.loads(plan.cycles_json) == []

    # The pinned src snapshotted verbatim (issue #225: the default
    # measures nothing — the null sentinel — and this export pins the
    # office for the stage-state goldens).
    assert json.loads(plan.sources_json) == ["office:8000"]

    # The four buildable nodes of the miniature chain.
    nodes = await _nodes(chain_db, plan_id)
    assert set(nodes) == {TYPHOON, CPG, CARBIDE, FUEL}

    target = nodes[TYPHOON]
    assert target.is_target and target.phase == 4
    assert target.qty == 10 and target.runs == 10 and target.jobs == 1
    assert target.me == 10 and target.te == 20  # the corp BPO
    assert target.has_original and target.bpc_pool_runs is None
    assert target.blueprint_name == "Typhoon Blueprint"
    assert json.loads(target.install_json)["total"] == pytest.approx(
        10_676_573.88, rel=1e-9
    )
    # The skills read orders level-descending.
    assert json.loads(target.skills_json) == [
        {"skill_id": 22242, "name": "Advanced Industry", "level": 3},
        {"skill_id": 3380, "name": "Industry", "level": 1},
    ]
    # The M4 golden demand, snapshotted as the node's material list.
    demands = {m["type_id"]: m for m in json.loads(target.materials_json)}
    assert demands[TRITANIUM]["required_qty"] == 68_571_360
    assert demands[TRITANIUM]["buildable"] is False
    assert demands[CPG]["required_qty"] == 472
    assert demands[CPG]["buildable"] is True

    cpg = nodes[CPG]
    assert cpg.phase == 3 and cpg.runs == 158
    assert not cpg.has_original and cpg.bpc_pool_runs == 11
    # #378: the snapshot bills the DEALT copy-bound shape (two clamped
    # copy jobs of 6 and 5 plus the 147-run shortfall remainder — three
    # per-job roundings against the even split's one), and the jobs
    # column equals the dealt count. Carbide (base 100, ME 0, the
    # Azbel's ×0.99 hull × ×0.962 T1-rig-lowsec — factor 0.95238): the
    # even split's one 158-run job (mpl 600 covers it) bills
    # ceil(15,047.62) = 15,048; the dealt shape bills ceil(571.43) +
    # ceil(476.19) + ceil(13,999.99) = 572 + 477 + 14,000 = 15,049 —
    # one unit of per-job rounding drift the game bills at install,
    # now covered.
    assert cpg.jobs == 3
    cpg_demands = {m["type_id"]: m for m in json.loads(cpg.materials_json)}
    assert cpg_demands[CARBIDE]["required_qty"] == 15_049

    # Export-time stage states and availability (the same values the
    # planner page showed; the refresh tick owns them from here on).
    assert nodes[FUEL].state == "ready" and nodes[FUEL].state_reason is None
    assert nodes[FUEL].available_qty == 40  # office stock measured at export
    assert nodes[CARBIDE].state == "missing"
    assert nodes[CARBIDE].state_reason == "skill-gated"
    assert not nodes[CARBIDE].holds_gate
    assert target.state == "missing"
    assert target.state_reason == "waiting-upstream"

    # The acquisition table: chain terminators summed across phases,
    # measured against the default source set.
    materials = await _materials(chain_db, plan_id)
    assert set(materials) == {TRITANIUM, ICE}
    assert materials[TRITANIUM].required_qty == 68_582_845
    assert materials[TRITANIUM].available_qty == 2_000_000
    assert materials[TRITANIUM].acquire_via == "Mining / reprocessing / market"
    assert materials[TRITANIUM].is_purchase_line is False
    assert materials[ICE].required_qty == 10
    assert materials[ICE].available_qty == 10


@respx.mock
async def test_export_bills_the_dealt_job_shapes(client, chain_db, db_session):  # noqa: F811
    """#378's acceptance bar, at the ×100 chain: the plan of record
    bills the DEALT job shapes — every node's snapshot materials are
    the game's per-job sum over exactly the sizes its assignment rows
    deal, so the acquisition table, the stock meters, and the multibuy
    all cover the shape the wave install sheets name. Setup: Corp Mate
    gains the Typhoon's Advanced Industry 3 gate, so the ×100 Typhoon
    (runs 100, mpl 10) pool-fills to twenty 5-run jobs against the
    even split's ten 10-run jobs. The slot-bound trit bill happens to
    be drift-free here (8M × 0.9 × 0.99 × 0.962 lands on whole
    numbers at both shapes); the copy-bound CPG node carries the
    drift: its dealt [1563, 6, 5] bills two more Carbide than the
    even split's one 1574-run job."""
    await _grant_full_pool(db_session)
    await _login(client)
    plan_id = await _export(client, target=TYPHOON, qty=100, src="office:8000")

    nodes = await _nodes(chain_db, plan_id)
    target = nodes[TYPHOON]
    assert target.runs == 100 and target.jobs == 20

    # The deal: twenty 5-run jobs split round-robin over the pool.
    assignments = (
        (
            await db_session.execute(
                select(BuildPlanAssignment).where(
                    BuildPlanAssignment.plan_id == plan_id
                )
            )
        )
        .scalars()
        .all()
    )
    target_rows = [
        row for row in assignments if row.node_id == target.id
    ]
    assert sum(row.jobs for row in target_rows) == 20
    dealt = sorted(
        (size for row in target_rows for size in json.loads(row.run_sizes_json)),
        reverse=True,
    )
    assert dealt == [5] * 20
    demands = {m["type_id"]: m for m in json.loads(target.materials_json)}
    assert demands[TRITANIUM]["required_qty"] == 685_713_600
    assert demands[CPG]["required_qty"] == 4_720  # 20 × ceil(5 × 55 × 0.857142)

    # The copy-bound CPG node's drift, covered: runs 1,574 against a
    # 6+5 BPC pool deals [600, 600, 363, 6, 5] — the two held copies
    # plus the shortfall as trailing jobs AT THE LIMIT (never one
    # oversized job: a 1,563-run trailing job exceeds the 600 maxPL
    # and cannot install — the #419-class clamp, the owner's
    # 2026-12-20 find). Carbide (base 100 × 0.95238) bills 57,143 +
    # 57,143 + 34,572 + 572 + 477 = 149,907 — two above the even
    # split's ceil(149,904.61) = 149,905.
    cpg = nodes[CPG]
    assert cpg.jobs == 5
    cpg_rows = [row for row in assignments if row.node_id == cpg.id]
    cpg_sizes = sorted(
        (size for row in cpg_rows for size in json.loads(row.run_sizes_json)),
        reverse=True,
    )
    assert cpg_sizes == [600, 600, 363, 6, 5]
    cpg_demands = {m["type_id"]: m for m in json.loads(cpg.materials_json)}
    assert cpg_demands[CARBIDE]["required_qty"] == 149_907

    # The acquisition rows total the same dealt-billed chain:
    # Tritanium = the Typhoon's bill + the fuel block's (1 run,
    # ceil(1500 × 0.99) = 1,485 — #436: the fuel block classifies to
    # no family, so the fit never discounts it) + the reaction's
    # (15 runs × 5,000 at factor 1 — the Tatara carries no material
    # bonus).
    materials = await _materials(chain_db, plan_id)
    assert materials[TRITANIUM].required_qty == (
        685_713_600 + 1_485 + 75_000
    )
    assert materials[ICE].required_qty == 10


@respx.mock
async def test_profit_posture_deals_the_free_shapes(client, chain_db, db_session):  # noqa: F811
    """The Profit posture (threshold 0%): free parallelism only. The
    same ×100 Typhoon keeps the even ten-job split — every
    more-parallel shape needs copies beyond the single held BPO (the
    owner's round-1 BPC caveat), and a threshold posture never accepts
    an unmeasurable copy cost blind. Throughput takes the twenty."""
    await _grant_full_pool(db_session)
    await _login(client)
    plan_id = await _export(
        client, target=TYPHOON, qty=100, src="office:8000", mode="efficiency"
    )

    nodes = await _nodes(chain_db, plan_id)
    target = nodes[TYPHOON]
    assert target.jobs == 10
    demands = {m["type_id"]: m for m in json.loads(target.materials_json)}
    assert demands[TRITANIUM]["required_qty"] == 685_713_600
    assignments = (
        (
            await db_session.execute(
                select(BuildPlanAssignment).where(
                    BuildPlanAssignment.plan_id == plan_id
                )
            )
        )
        .scalars()
        .all()
    )
    target_rows = [row for row in assignments if row.node_id == target.id]
    assert sum(row.jobs for row in target_rows) == 10
    sizes = [size for row in target_rows for size in json.loads(row.run_sizes_json)]
    assert sizes == [10] * 10


@respx.mock
async def test_balanced_posture_pins_and_degrades_to_free(client, chain_db, db_session):  # noqa: F811
    """The Balanced posture pins as the plan's assignment_mode and —
    with no market context to measure profit against (this fixture
    carries no hub) — degrades to the Profit posture's free-parallelism
    rule, never spending an unmeasurable margin. The threshold
    arithmetic itself is pinned at the unit (tests/test_shapes.py)."""
    await _grant_full_pool(db_session)
    await _login(client)
    plan_id = await _export(
        client, target=TYPHOON, qty=100, src="office:8000", mode="balanced"
    )
    plan = await _plan_row(chain_db, plan_id)
    assert plan.assignment_mode == "balanced"
    nodes = await _nodes(chain_db, plan_id)
    assert nodes[TYPHOON].jobs == 10  # the free shape, like Profit


@respx.mock
async def test_export_honors_explicit_name(client, chain_db):  # noqa: F811
    await _login(client)
    plan_id = await _export(
        client, target=TYPHOON, qty=10, name="Jackdaw run — November"
    )
    plan = await _plan_row(chain_db, plan_id)
    assert plan.name == "Jackdaw run — November"


@respx.mock
async def test_export_blank_name_falls_back_to_default(client, chain_db):  # noqa: F811
    await _login(client)
    plan_id = await _export(client, target=TYPHOON, qty=10, name="   ")
    assert (await _plan_row(chain_db, plan_id)).name == "Typhoon ×10"


@respx.mock
async def test_export_invalid_target_redirects_to_planner(client, chain_db):  # noqa: F811
    await _login(client)
    response = await client.post(
        "/plans", data={"target": TRITANIUM}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/planner"


@respx.mock
async def test_export_pins_explicit_participants(client, chain_db):  # noqa: F811
    """An explicit `p` pool pins exactly those participants, and the
    source_query round-trips the param so Re-run re-resolves honestly."""
    await _login(client)
    plan_id = await _export(client, target=TYPHOON, qty=10, p=MAIN)
    plan = await _plan_row(chain_db, plan_id)
    participants = json.loads(plan.participants_json)
    assert [row["character_id"] for row in participants] == [MAIN]
    assert plan.source_query == "?target=644&qty=10&p=1234"


@respx.mock
async def test_export_pins_the_source_set(client, chain_db):  # noqa: F811
    """`src` refs snapshot verbatim (the present-even-empty sentinel
    included) and the export-time measurement follows the selection."""
    await _login(client)
    plan_id = await _export(
        client,
        target=TYPHOON,
        qty=10,
        src=["office:8000", f"hangar:{MAIN}:60003743"],
    )
    plan = await _plan_row(chain_db, plan_id)
    assert json.loads(plan.sources_json) == [
        "office:8000",
        f"hangar:{MAIN}:60003743",
    ]
    materials = await _materials(chain_db, plan_id)
    # Office 2M + the main's personal 1M.
    assert materials[TRITANIUM].available_qty == 3_000_000

    empty_id = await _export(client, target=TYPHOON, qty=10, src=[""])
    empty_plan = await _plan_row(chain_db, empty_id)
    assert json.loads(empty_plan.sources_json) == []
    empty_materials = await _materials(chain_db, empty_id)
    assert empty_materials[TRITANIUM].available_qty == 0


@respx.mock
async def test_fresh_export_never_touches_sibling_plans(client, chain_db):  # noqa: F811
    """The fork rule: a fresh same-target export leaves the sibling alone
    — concurrent plans stay possible (container bucketing's point)."""
    await _login(client)
    first = await _export(client, target=TYPHOON, qty=10)
    second = await _export(client, target=TYPHOON, qty=10)

    first_row = await _plan_row(chain_db, first)
    second_row = await _plan_row(chain_db, second)
    assert first_row.status == "draft"
    assert first_row.superseded_by_plan_id is None
    assert first_row.abandoned_at is None
    assert second_row.superseded_by_plan_id is None


@respx.mock
async def test_rerun_fork_abandons_the_source_plan(client, chain_db):  # noqa: F811
    """Auto-abandon applies only to the explicit Re-run path: exporting
    with from_plan marks that one plan abandoned and superseded."""
    await _login(client)
    source_id = await _export(client, target=TYPHOON, qty=10)
    forked_id = await _export(
        client, target=TYPHOON, qty=20, from_plan=source_id
    )

    source = await _plan_row(chain_db, source_id)
    forked = await _plan_row(chain_db, forked_id)
    assert source.status == "abandoned"
    assert source.superseded_by_plan_id == forked_id
    assert source.abandoned_at is not None
    # The fork never touches the source's snapshot — name, target, and
    # units stay the original values (the list must never show the new
    # target number on the abandoned plan).
    assert source.name == "Typhoon ×10"
    assert source.units == 10 and source.target_name == "Typhoon"
    assert forked.status == "draft"
    assert forked.superseded_by_plan_id is None
    assert forked.units == 20
    assert forked.name == "Typhoon ×20"

    # Forking an unknown plan id degrades to a fresh export.
    orphan_id = await _export(client, target=TYPHOON, qty=5, from_plan=9999)
    orphan = await _plan_row(chain_db, orphan_id)
    assert orphan.status == "draft"
    assert orphan.superseded_by_plan_id is None


@respx.mock
async def test_export_serializes_facility_overrides(client, chain_db):  # noqa: F811
    """A facility override (non-default registration id) round-trips
    through the form into both the pinned facilities and source_query."""
    from sqlalchemy import text

    await _login(client)
    # A second structure with a manufacturing registration to override
    # with (one registration per structure × activity).
    rig = Structure(
        name="Amamake - Test Raitaru",
        structure_type="raitaru",
        system_id=30002510,
        system_name="Amamake",
        security_class="low",
    )
    chain_db.add(rig)
    await chain_db.flush()
    chain_db.add(
        StructureRegistration(
            structure_id=rig.id, activity="manufacturing",
        )
    )
    await chain_db.commit()
    registration_id = (
        await chain_db.execute(
            text(
                "SELECT id FROM structure_registrations"
                " WHERE activity = 'manufacturing' AND is_default = 0"
            )
        )
    ).scalar_one()

    plan_id = await _export(
        client, target=TYPHOON, qty=10, manufacturing=registration_id
    )
    plan = await _plan_row(chain_db, plan_id)
    facilities = json.loads(plan.facilities_json)
    assert facilities["manufacturing"]["registration_id"] == registration_id
    # An unfitted structure pins an empty rig set — a valid new-shape
    # pin (not the legacy tier strings).
    assert facilities["manufacturing"]["rigs"] == []
    assert "me_rig" not in facilities["manufacturing"]
    assert plan.source_query == (
        f"?target=644&qty=10&manufacturing={registration_id}"
    )


def test_invention_structure_reads_the_invention_pin_first():
    """#236's resolution chain, pinned at the unit: the invention
    facility pin is the setup sheet's structure — it has ridden
    facilities_json since export began; the copying pin is the
    null-row fallback, manufacturing the last resort (the pre-#233
    stopgap read copying first, so an invention-pinned plan rendered
    the wrong structure)."""
    mfg = {"structure_name": "Amamake - Test Azbel"}
    cop = {"structure_name": "Amamake - Test Raitaru"}
    inv = {"structure_name": "Amamake - Test Sotiyo"}
    assert (
        invention_structure_name(
            {"manufacturing": mfg, "copying": cop, "invention": inv}, cop
        )
        == "Amamake - Test Sotiyo"
    )
    assert (
        invention_structure_name(
            {"manufacturing": mfg, "copying": cop, "invention": None}, cop
        )
        == "Amamake - Test Raitaru"
    )
    assert (
        invention_structure_name(
            {"manufacturing": mfg, "copying": None, "invention": None}, None
        )
        == "Amamake - Test Azbel"
    )
    assert invention_structure_name({}, None) is None


@respx.mock
async def test_export_serializes_market_override(client, chain_db):  # noqa: F811
    """The sell-side market override round-trips through the form into
    source_query, so a Re-run visit re-resolves with the same market
    (the snapshot itself gains its market pin with M10's panel)."""
    from app.models import SyncHub

    await _login(client)
    hub = SyncHub(
        kind="region", name="Delve", region_id=10000016,
        enabled=True, is_seed=False,
    )
    chain_db.add(hub)
    await chain_db.commit()

    plan_id = await _export(client, target=TYPHOON, qty=10, mkt=hub.id)
    plan = await _plan_row(chain_db, plan_id)
    assert plan.source_query == f"?target=644&qty=10&mkt={hub.id}"


@respx.mock
async def test_export_pins_and_serializes_the_buy_market(client, chain_db):  # noqa: F811
    """The split selections (issue #189): a bmkt override pins
    buy_market_json beside market_json AND rides source_query (a
    Re-run restores both sides); buy == sell pins the sell hub and
    serializes nothing — the pre-split shape."""
    from app.models import SyncHub

    await _login(client)
    hub = SyncHub(
        kind="region", name="Delve", region_id=10000016,
        enabled=True, is_seed=False,
    )
    chain_db.add(hub)
    await chain_db.commit()

    # The split (#490: the sell side defaults to Auto — the export
    # carried no mkt, so the sell pin is the auto sentinel): buy
    # overrides to Delve.
    plan_id = await _export(client, target=TYPHOON, qty=10, bmkt=hub.id)
    plan = await _plan_row(chain_db, plan_id)
    assert plan.source_query == f"?target=644&qty=10&bmkt={hub.id}"
    sell = json.loads(plan.market_json)
    buy = json.loads(plan.buy_market_json)
    # The auto pin: kind marks it; the walk reads the enabled set live.
    assert sell["kind"] == "auto" and sell["id"] == 0
    assert buy["id"] == hub.id and buy["kind"] == "region"

    # Unsplit: both sides Auto, nothing serialized — the pre-split
    # shape under the auto default.
    plan_id = await _export(client, target=TYPHOON, qty=10)
    plan = await _plan_row(chain_db, plan_id)
    assert plan.source_query == "?target=644&qty=10"
    assert "bmkt" not in plan.source_query
    assert json.loads(plan.buy_market_json)["kind"] == "auto"
    assert json.loads(plan.market_json)["kind"] == "auto"


@respx.mock
async def test_export_pins_pre_render_purchase_markings(client, chain_db):  # noqa: F811
    """#211: the calculated page's `buy` params persist into the
    snapshot exactly as the page rendered them — the marked node pins
    sourcing=Purchase, its requirement joins the acquisition rows as
    a purchase line (its raw demands dropped), and the deal never
    assigns it (purchased nodes never install). The detail owns the
    chips from here."""
    from app.models import BuildPlanAssignment

    await _login(client)
    plan_id = await _export(
        client,
        target=TYPHOON,
        qty=10,
        buy=[f"{CARBIDE}.2"],
    )

    nodes = await _nodes(chain_db, plan_id)
    assert nodes[CARBIDE].sourcing == "purchase"
    assert nodes[TYPHOON].sourcing == "build"  # the target never flips
    # The purchase line: the carbide's requirement joined the
    # acquisition rows as a purchase line, named by the node.
    materials = await _materials(chain_db, plan_id)
    carbide_rows = [
        row
        for row in materials.values()
        if row.type_id == CARBIDE
    ]
    assert any(row.is_purchase_line for row in carbide_rows)
    # The deal excludes the purchased node: no assignment rows for it.
    assignments = (
        (
            await chain_db.execute(
                select(BuildPlanAssignment).where(
                    BuildPlanAssignment.plan_id == plan_id
                )
            )
        )
        .scalars()
        .all()
    )
    assigned_nodes = {
        (await chain_db.get(BuildPlanNode, row.node_id)).type_id
        for row in assignments
    }
    assert CARBIDE not in assigned_nodes
    assert TYPHOON in assigned_nodes  # the rest of the deal survives


@respx.mock
async def test_export_pins_pre_render_move_markings(client, chain_db):  # noqa: F811
    """#413's Move verdict, the export half: the `mv` params persist
    exactly as the page rendered them — the marked node pins
    sourcing=Move, its requirement joins the acquisition rows as a MOVE
    line (never a purchase line, nothing buys it), its raw demands
    dropped, the deal never assigns it, and the multibuy EXCLUDES the
    move line (the move list owns it, not the shopping list)."""
    from app.models import BuildPlanAssignment

    await _login(client)
    plan_id = await _export(
        client,
        target=TYPHOON,
        qty=10,
        mv=[f"{CARBIDE}.2"],
    )

    nodes = await _nodes(chain_db, plan_id)
    assert nodes[CARBIDE].sourcing == "move"
    assert nodes[TYPHOON].sourcing == "build"  # the target never flips
    # The move line: the carbide's requirement joined the acquisition
    # rows under its own flavor — never a purchase line, never in the
    # multibuy.
    materials = await _materials(chain_db, plan_id)
    carbide_rows = [row for row in materials.values() if row.type_id == CARBIDE]
    assert len(carbide_rows) == 1
    move_row = carbide_rows[0]
    assert move_row.acquire_via == "Move from buffer"
    assert not move_row.is_purchase_line
    # The deal excludes the moved node: no assignment rows for it.
    assignments = (
        (
            await chain_db.execute(
                select(BuildPlanAssignment).where(
                    BuildPlanAssignment.plan_id == plan_id
                )
            )
        )
        .scalars()
        .all()
    )
    assigned_nodes = {
        (await chain_db.get(BuildPlanNode, row.node_id)).type_id
        for row in assignments
    }
    assert CARBIDE not in assigned_nodes
    assert TYPHOON in assigned_nodes
    # The multibuy excludes the move line — nothing buys a move.
    from app.plans import multibuy_body

    assert "Tungsten Carbide" not in multibuy_body(list(materials.values()))


@respx.mock
async def test_export_pins_type_move_markings(client, chain_db):  # noqa: F811
    """#413's type-keyed Move markings, the export half: a dotless `mv`
    pins the raw terminator's row under the MOVE flavor — never a
    purchase line, never in the multibuy — while its requirement and
    every other row stay exactly what the resolver computed (a FLAVOR,
    never a collapse). The node markings ride beside it undisturbed."""
    from app.plans import multibuy_body

    await _login(client)
    plan_id = await _export(
        client,
        target=TYPHOON,
        qty=10,
        src="office:8000",
        mv=[str(ICE)],
    )

    # The flavor flip: the ice row carries the move identity, its
    # requirement unchanged (10 per fuel-block run × 1 run).
    materials = await _materials(chain_db, plan_id)
    ice_row = materials[ICE]
    assert ice_row.acquire_via == "Move from buffer"
    assert not ice_row.is_purchase_line
    assert ice_row.required_qty == 10
    # Nothing structural moved: no node changed sourcing and no OTHER
    # row changed flavor (a raw marking, never a collapse).
    nodes = await _nodes(chain_db, plan_id)
    assert all(node.sourcing == "build" for node in nodes.values())
    assert materials[TRITANIUM].acquire_via != "Move from buffer"
    # The multibuy excludes the moved line — nothing buys a move.
    assert "Test Ice Product" not in multibuy_body(list(materials.values()))
    # ...while the unmoved gaps stay in the shopping list.
    body = multibuy_body(list(materials.values()))
    assert "Tritanium" in body
