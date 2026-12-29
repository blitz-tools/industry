"""Plans route tests (M6 PR 5 + PR 8): the Plans section's list and
detail — auth gates, the nav link, the export form on the planner plan
page, the detail render (snapshot-faithful: phase tree with export-time
stage states, acquisition table with the gaps-only default), the
Re-run redirect, the Purchase⇄Build markings (chips, phase-bulk, the
fresh-gate lock), the multibuy export, and the on-demand refresh (the
soak workflow's one click)."""

import asyncio
import json
import re
from dataclasses import asdict
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest
import respx
from sqlalchemy import delete, select, text, update

from app.analysis import ore_path_unit_costs
from app.esi.assets import OWNER_CHARACTER
from app.industry import ChainMaterial
from app.invention import InventionFacts, plan_invention
from app.markets import HubRow
from app.models import (
    Asset,
    AssetName,
    Blueprint,
    BuildPlan,
    BuildPlanAssignment,
    BuildPlanMaterial,
    BuildPlanNode,
    MarketOrder,
    Skill,
    SkillQueue,
    Structure,
    StructureRegistration,
    StructureRig,
    StructureService,
    SyncHub,
    UniverseGroup,
    UniverseLocation,
    UniverseType,
)
from app.scheduler import invalidate_plan_schedule
from tests.conftest import make_access_token, token_response
from tests.test_invention import TRIMARK_RECIPE, TRIMARK_T1_BP, TRIMARK_T2_BP
from tests.test_planner_chain import (  # noqa: F401  (fixture)
    CARBIDE,
    CPG,
    FUEL,
    TYPHOON,
    chain_db,
)
from tests.test_planner_plan import (  # noqa: F401  (fixture)
    CORP_MEMBER,
    MAIN,
    OUT_OF_CORP,
    planner_db,
)

ICE = 4102
TRITANIUM = 34

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


async def _export(client, **extra) -> int:
    """POST the export form with the fixture's office pinned — issue
    #225's default measures nothing, and these surfaces assert
    measured stock. `extra` joins the form data (the ore-basis tests
    pin a buy market: #490 keeps the ore basis pinned-market-only)."""
    response = await client.post(
        "/plans",
        data={"target": 644, "qty": 10, "src": "office:8000", **extra},
        follow_redirects=False,
    )
    assert response.status_code == 303
    return int(response.headers["location"].rsplit("/", 1)[1].split("?")[0])


async def _forge_hub_id(db) -> int:
    """The Forge seed's hub id — the ore-basis tests pin the buy side
    there (#490: the ore basis needs a pinned buy market). The seed
    ensure is the reader-side one (market_state's), run here so the
    lookup works before any route read."""
    from app.markets import ensure_seed_hubs

    await ensure_seed_hubs(db)
    return (
        await db.execute(select(SyncHub.id).where(SyncHub.region_id == 10000002))
    ).scalar_one()


async def test_plans_requires_auth(client):
    response = await client.get("/plans", follow_redirects=False)
    assert response.status_code == 302


async def test_plan_detail_requires_auth(client):
    response = await client.get("/plans/1", follow_redirects=False)
    assert response.status_code == 302


@respx.mock
async def test_plan_detail_renders_buffer_hints(client, chain_db):  # noqa: F811
    """#413 on the plan detail: a pinned buffer renders the where-to-find
    hints beside the raw rows (the buffer line, italic, under the counted
    stock lines) and names itself in the pool badge — while the meters
    and the availability read the counted sources only."""
    await _login(client)
    response = await client.post(
        "/plans",
        data={
            "target": 644,
            "qty": 10,
            "src": "hangar:1234:60003743",
            "buf": "office:8000",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1].split("?")[0])
    detail = await client.get(f"/plans/{plan_id}")
    assert detail.status_code == 200
    # The badge names the staged buffer beside the counted set (a
    # personal hangar counted → the "Corp + personal" form).
    assert "Corp + personal · 1 buffer" in detail.text
    # The raw rows carry the office's hint (its path — the fixture's
    # office has no synced location name).
    assert "buffer: 2,000,000 8000" in detail.text
    assert "buffer-line" in detail.text
    # Never counted: the Tritanium meter reads the counted hangar only
    # (1,000,000 of the office's 2,000,000 staged beside it).
    assert "short 67,582,845" in detail.text


async def test_plan_rerun_requires_auth(client):
    response = await client.get("/plans/1/rerun", follow_redirects=False)
    assert response.status_code == 302


@respx.mock
async def test_plans_list_renders_the_plan(client, chain_db):  # noqa: F811
    await _login(client)
    plan_id = await _export(client)
    response = await client.get("/plans")
    assert response.status_code == 200
    # The nav link lands with the section (Industry → Plans).
    assert 'href="/plans" class="active"' in response.text
    # The row: name, count column, pool badge, status badge, snapshot
    # counts, link.
    assert "Typhoon ×10" in response.text
    assert ">Target</th>" in response.text
    assert "1 source" in response.text
    assert "Draft" in response.text
    assert f'href="/plans/{plan_id}"' in response.text
    # Stat tiles over the snapshot.
    assert "4" in response.text  # buildable nodes


@respx.mock
async def test_plans_list_empty_state(client, chain_db):  # noqa: F811
    await _login(client)
    response = await client.get("/plans")
    assert response.status_code == 200
    assert "No plans yet" in response.text


@respx.mock
async def test_the_readiness_flag_rides_the_gaps(client, chain_db, db_session):  # noqa: F811
    """#544 (the owner's backlog ask): the plans list's row carries the
    readiness read for the gathering and building states — every raw
    line measured-covered reads READY TO BUILD (the waves can
    schedule); the gaps count reads as the missing flag. The read is
    the hauling bill's own gap derivation, so the badge and the
    pickup bill can never disagree. Drafts carry neither badge —
    they aren't gathering yet."""
    await _login(client)
    plan_id = await _export(client)

    # A draft carries no badge (not gathering yet).
    page = (await client.get("/plans")).text
    assert "ready to build</span>" not in page
    assert " missing</span>" not in page

    # Approve: the export's raw gaps read as the missing flag.
    await client.post(f"/plans/{plan_id}/approve", follow_redirects=False)
    page = (await client.get("/plans")).text
    assert " missing</span>" in page
    assert "ready to build</span>" not in page

    # Cover the gap: the flag flips to ready.
    await chain_db.execute(
        update(BuildPlanMaterial)
        .where(
            BuildPlanMaterial.plan_id == plan_id,
            BuildPlanMaterial.required_qty
            > BuildPlanMaterial.available_qty,
        )
        .values(available_qty=BuildPlanMaterial.required_qty)
    )
    await chain_db.commit()
    # The materialization tick's contract: a direct write drops the
    # caches as its last act.
    invalidate_plan_schedule(plan_id)
    page = (await client.get("/plans")).text
    assert "ready to build</span>" in page
    assert " missing</span>" not in page


@respx.mock
async def test_plan_detail_renders_the_snapshot(client, chain_db):  # noqa: F811
    await _login(client)
    plan_id = await _export(client)
    response = await client.get(f"/plans/{plan_id}")
    assert response.status_code == 200
    # Header: name, draft badge, read-only pool, the Copy, Branch, and
    # Re-plan buttons (blue, yellow, and purple highlights).
    assert "Typhoon ×10" in response.text
    assert "Draft" in response.text
    assert "1 source" in response.text
    assert 'class="icon-button copy"' in response.text
    assert f'href="/plans/{plan_id}/copy"' in response.text
    assert 'class="icon-button branch"' in response.text
    assert f'href="/plans/{plan_id}/branch"' in response.text
    assert 'class="icon-button replan"' in response.text
    assert f'href="/plans/{plan_id}/rerun"' in response.text
    # The phase tree: export-time stage states and gating text.
    assert "Phase 4" in response.text and "Phase 1" in response.text
    assert "Ready to build" in response.text and "Missing inputs" in response.text
    assert "waiting on phase 3" in response.text
    assert "no skilled character in the pool" in response.text
    # Snapshot tiles: the golden install cost — compact in the tile
    # (K/M/B/T units, never wraps the evenly sized tiles), exact in the
    # tooltip.
    assert "10.69 M Ƶ" in response.text
    assert 'title="10,693,929.17 Ƶ"' in response.text
    # The draft-only sections: required blueprints and time.
    assert "Required blueprints" in response.text
    assert ">Runs short<" in response.text
    assert "short of the 158-run need by 147" in response.text
    assert "Test Pilot" in response.text
    # The acquisition table: gaps-only default, export-time
    # measurement — rendered as its own tab (the 2026-12-05 layout).
    assert f'href="/plans/{plan_id}?tab=materials"' in response.text
    assert "Tritanium" in response.text
    assert "short 66,582,845" in response.text
    assert "Test Ice Product" not in response.text
    assert "1 type fully covered — hidden in this view" in response.text
    # The counts render from the snapshot rows (not undefined-as-zero).
    assert "Show all 2 types" in response.text
    assert "2 raw types" in response.text


@respx.mock
async def test_plan_detail_blueprint_roster(client, chain_db):  # noqa: F811
    """The Blueprints tab's roster (the plan-display design session,
    2026-12-08): every build node — originals included, replacing the
    exceptions-only table — with live status, status groups in rank
    order, and the selected blueprint's full location path (the
    fixture's unnamed station degrades to its #id; the flag's division
    renders)."""
    await _login(client)
    plan_id = await _export(client)
    response = await client.get(
        f"/plans/{plan_id}", params={"tab": "blueprints"}
    )
    assert response.status_code == 200
    text = response.text
    # The originals group leads the roster; the runs-short CPG follows.
    assert "Originals in the pool" in text
    assert "Runs short" in text
    assert text.index("Originals in the pool") < text.index("Runs short")
    assert ">BPO<" in text
    # The covered count line carries the totals.
    assert "blueprints covered" in text
    # The live location path: the fixture seeds no universe row for
    # the station, so the terminal degrades to its #id with the
    # division segment beside it.
    assert "#60003743 · Div 2" in text


@respx.mock
async def test_service_gated_node_renders_distinct_not_dead_not_unassigned(
    client, chain_db  # noqa: F811
):
    """#443 on the plan detail: the service-gated node renders its
    distinct gating line with the class word (the skill gate's
    vocabulary), stays an ALIVE full row (the necessity walk never
    applies the dead-node collapse — a facility change revives it),
    never lists as unassigned (that line is the skill gate's story),
    and carries no assignment rows (the scheduler never places it)."""
    await _login(client)
    # Grant the level-5 reaction skill so the service gate is the
    # carbide's top gating reason, then strip the Tatara's reactor
    # services — the drift case the gate exists to catch.
    chain_db.add(
        Skill(
            owner_type=OWNER_CHARACTER,
            owner_id=CORP_MEMBER,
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

    plan_id = await _export(client)
    carbide = (
        await chain_db.execute(
            select(BuildPlanNode).where(
                BuildPlanNode.plan_id == plan_id,
                BuildPlanNode.type_id == CARBIDE,
            )
        )
    ).scalar_one()
    assert carbide.state == "missing"
    assert carbide.state_reason == "service-gated"
    # The export never dealt the gated node — no assignment rows exist
    # for the scheduler to place jobs from.
    assert (
        await chain_db.execute(
            select(BuildPlanAssignment).where(
                BuildPlanAssignment.plan_id == plan_id,
                BuildPlanAssignment.node_id == carbide.id,
            )
        )
    ).scalar_one_or_none() is None

    response = await client.get(f"/plans/{plan_id}")
    assert response.status_code == 200
    text = response.text
    # The distinct gating line, class word composed from the walk's
    # own classification.
    assert "no composite reactor service at the pinned facility" in text
    # Alive, never the dead-node collapse: the compact unnecessary
    # markup belongs to purchase-superseded nodes alone.
    assert "unnecessary — a later-phase purchase supplies its consumer" not in text
    # Never "unassigned": the wave-installs section's no-eligible-
    # builder line is the skill gate's story, and this node has none.
    section = text.split('id="wave-installs"', 1)[1]
    section = section.split('id="plan-tab-materials"', 1)[0]
    assert "unassigned" not in section
    assert "Tungsten Carbide" not in section


@respx.mock
async def test_service_gated_node_renders_on_calculated_page(
    client, chain_db  # noqa: F811
):
    """#443 on the calculated page: the fresh phase tree carries the
    service-gated line with the class word beside the state chip, the
    skill gate's vocabulary on the pre-export surface too."""
    await _login(client)
    chain_db.add(
        Skill(
            owner_type=OWNER_CHARACTER,
            owner_id=CORP_MEMBER,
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

    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    assert "no composite reactor service at the pinned facility" in response.text


@respx.mock
async def test_plan_detail_blueprint_roster_on_active_plan(client, chain_db):  # noqa: F811
    """The roster renders for active plans too — tracking blueprints to
    completion is exactly when it matters (the owner's 2026-12-08
    call); the Participants tab stays draft-only."""
    await _login(client)
    plan_id = await _export(client)
    await client.post(f"/plans/{plan_id}/activate", follow_redirects=False)
    response = await client.get(
        f"/plans/{plan_id}", params={"tab": "blueprints"}
    )
    assert response.status_code == 200
    assert "Originals in the pool" in response.text
    assert f'href="/plans/{plan_id}?tab=participants"' not in response.text


@respx.mock
async def test_plan_detail_all_toggle(client, chain_db):  # noqa: F811
    await _login(client)
    plan_id = await _export(client)
    everything = await client.get(f"/plans/{plan_id}", params={"all": "1"})
    assert everything.status_code == 200
    assert "Test Ice Product" in everything.text
    assert "100%" in everything.text
    assert "Gaps only" in everything.text


@respx.mock
async def test_plan_detail_unknown_plan_redirects_to_list(client, chain_db):  # noqa: F811
    await _login(client)
    response = await client.get("/plans/999", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/plans"


@respx.mock
async def test_rerun_redirects_to_the_planner_entry(client, chain_db):  # noqa: F811
    """Re-plan goes all the way back to the planner ENTRY (the target is
    a planning-phase input — the calculated chain is never edited in
    place), carrying the fork context so a save supersedes this plan."""
    await _login(client)
    plan_id = await _export(client)
    response = await client.get(
        f"/plans/{plan_id}/rerun", follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == (
        f"/planner?target=644&qty=10&src=office%3A8000&from_plan={plan_id}"
    )


@respx.mock
async def test_copy_redirects_to_the_calculated_page(client, chain_db):  # noqa: F811
    """Copy plan lands on the calculated page with the same context and
    NO fork context — the same build saved as a new, concurrent plan
    (the container-bucketing workflow); the source plan is untouched."""
    await _login(client)
    plan_id = await _export(client)
    response = await client.get(
        f"/plans/{plan_id}/copy", follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == (
        "/planner/plan?target=644&qty=10&src=office%3A8000"
    )


@respx.mock
async def test_branch_redirects_to_the_planner_entry(client, chain_db):  # noqa: F811
    """Branch plan lands on the planner ENTRY with the setup loaded and
    NO fork context — adjust anything, save as a new sibling; a branch
    diverges and keeps its origin (superseding is Re-plan's job)."""
    await _login(client)
    plan_id = await _export(client)
    response = await client.get(
        f"/plans/{plan_id}/branch", follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/planner?target=644&qty=10&src=office%3A8000"


@respx.mock
async def test_branch_unknown_plan_redirects_to_list(client, chain_db):  # noqa: F811
    await _login(client)
    response = await client.get("/plans/999/branch", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/plans"


@respx.mock
async def test_copy_unknown_plan_redirects_to_list(client, chain_db):  # noqa: F811
    await _login(client)
    response = await client.get("/plans/999/copy", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/plans"


@respx.mock
async def test_planner_entry_threads_fork_context_into_calculate(client, chain_db):  # noqa: F811
    """A Re-plan visit to the planner entry keeps its fork context
    through Calculate, so the eventual save supersedes the source plan
    (target changes included — the re-plan is still the re-plan)."""
    await _login(client)
    response = await client.get(
        "/planner", params={"target": 644, "qty": 10, "from_plan": 7}
    )
    assert response.status_code == 200
    assert 'href="/planner/plan?target=644&amp;qty=10&amp;from_plan=7"' in response.text
    # A plain visit carries no fork context.
    plain = await client.get("/planner", params={"target": 644, "qty": 10})
    assert "from_plan" not in plain.text


@respx.mock
async def test_rerun_unknown_plan_redirects_to_list(client, chain_db):  # noqa: F811
    await _login(client)
    response = await client.get("/plans/999/rerun", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/plans"


@respx.mock
async def test_plan_page_renders_the_export_form(client, chain_db):  # noqa: F811
    """The planner plan page's header grows the Save-plan form: the
    URL state as hidden fields, the prefilled default name, and the
    from_plan fork context when the visit came from Re-run."""
    await _login(client)
    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    assert 'method="post" action="/plans"' in response.text
    assert '<input type="hidden" name="target" value="644">' in response.text
    assert '<input type="hidden" name="qty" value="10">' in response.text
    assert 'value="Typhoon ×10"' in response.text
    assert 'title="Render plan' in response.text
    # No fork context on a direct visit.
    assert 'name="from_plan"' not in response.text

    # The Render bar (the owner's 2026-12-07 direction): the page ends
    # on a full button submitting the same header form — the workflow
    # reads top → bottom like the planner entry's Calculate, and the
    # header glyph stays as the shortcut.
    assert 'id="export-form"' in response.text
    bar = '<button type="submit" class="button primary" form="export-form"'
    assert bar in response.text
    assert response.text.index(bar) > response.text.index(
        'data-section="Market — build vs buy"'
    )

    forked = await client.get(
        "/planner/plan",
        params={"target": 644, "qty": 10, "from_plan": 7},
    )
    assert forked.status_code == 200
    assert '<input type="hidden" name="from_plan" value="7">' in forked.text


@respx.mock
@respx.mock
async def test_plan_detail_pool_badge_reads_the_sources(client, chain_db):  # noqa: F811
    """The pool badge derives from the snapshot's source set — the
    planner URL semantics carried onto the plan."""
    await _login(client)
    response = await client.post(
        "/plans",
        data={
            "target": 644,
            "qty": 10,
            "src": ["office:8000", "hangar:1234:60003743"],
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1].split("?")[0])
    detail = await client.get(f"/plans/{plan_id}")
    assert "Corp + personal" in detail.text
    listing = await client.get("/plans")
    assert "Corp + personal" in listing.text


# --- Purchase⇄Build markings + multibuy (M6 PR 8) -------------------------------


async def _reload_node(db, plan_id, type_id) -> BuildPlanNode:
    # populate_existing, not expiry + get: a cached identity-map row
    # refreshes through a sync path on async sessions (MissingGreenlet).
    return (
        await db.execute(
            select(BuildPlanNode)
            .where(
                BuildPlanNode.plan_id == plan_id,
                BuildPlanNode.type_id == type_id,
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def _reload_material(db, plan_id, type_id) -> BuildPlanMaterial | None:
    return (
        await db.execute(
            select(BuildPlanMaterial)
            .where(
                BuildPlanMaterial.plan_id == plan_id,
                BuildPlanMaterial.type_id == type_id,
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def test_sourcing_and_multibuy_require_auth(client):
    response = await client.post(
        "/plans/1/sourcing", data={"node": 1}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    response = await client.get("/plans/1/multibuy", follow_redirects=False)
    assert response.status_code == 302


@respx.mock
async def test_chip_post_marks_purchase_and_amends_raw_math(client, chain_db):  # noqa: F811
    """The chip POST flips a node's sourcing in place and amends the
    acquisition table BY RECOMPUTE: the node's raw demands leave the raw
    rows (ice — the fuel node is its only consumer — drops to zero), a
    purchase line appears for the node's own type, and the detail
    renders the purchased row with the phase split. Un-marking is
    symmetric."""
    await _login(client)
    plan_id = await _export(client)
    fuel = await _reload_node(chain_db, plan_id, FUEL)
    demands = {
        material["type_id"]: material["required_qty"]
        for material in json.loads(fuel.materials_json)
    }
    trit_before = (await _reload_material(
        chain_db, plan_id, TRITANIUM
    )).required_qty

    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": fuel.id, "sourcing": "purchase"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == (
        f"/plans/{plan_id}#phase-row-{fuel.phase}"
    )

    fuel = await _reload_node(chain_db, plan_id, FUEL)
    assert fuel.sourcing == "purchase"
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    assert trit.required_qty == trit_before - demands[TRITANIUM]
    assert (await _reload_material(
        chain_db, plan_id, ICE
    )).required_qty == 0
    line = await _reload_material(chain_db, plan_id, FUEL)
    assert line is not None and line.is_purchase_line
    assert line.required_qty == fuel.qty

    html = (await client.get(f"/plans/{plan_id}")).text
    assert 'class="node-row purchased"' in html
    assert "0 build · 1 purchased" in html
    assert "Purchase all" in html

    # Un-marking restores the pristine raw math and drops the line.
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": fuel.id, "sourcing": "build"},
        follow_redirects=False,
    )
    fuel = await _reload_node(chain_db, plan_id, FUEL)
    assert fuel.sourcing == "build"
    assert (await _reload_material(
        chain_db, plan_id, TRITANIUM
    )).required_qty == trit_before
    assert (await _reload_material(
        chain_db, plan_id, ICE
    )).required_qty == demands[ICE]
    assert await _reload_material(chain_db, plan_id, FUEL) is None


@respx.mock
async def test_phase_bulk_toggles_both_directions(client, chain_db):  # noqa: F811
    """The phase summary's bulk toggle: Purchase-all marks every node in
    the phase (the summary flips to the split line and the toggle reads
    Build all); Build-all marks them back."""
    await _login(client)
    plan_id = await _export(client)
    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"phase": 1, "sourcing": "purchase"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert (await _reload_node(chain_db, plan_id, FUEL)).sourcing == "purchase"
    html = (await client.get(f"/plans/{plan_id}")).text
    assert "Build all" in html  # the phase-1 toggle flipped

    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"phase": 1, "sourcing": "build"},
        follow_redirects=False,
    )
    assert (await _reload_node(chain_db, plan_id, FUEL)).sourcing == "build"
    html = (await client.get(f"/plans/{plan_id}")).text
    assert "Purchase all" in html
    # Every phase row renders expanded by default (the phases are the
    # page's content; the scripted marking swap remembers collapses).
    for phase in range(1, 5):
        assert f'id="phase-row-{phase}" open' in html


@respx.mock
async def test_move_marked_nodes_render_their_path_not_build(client, chain_db):  # noqa: F811
    """#413 on the detail (the owner's plan-7 find, 2026-12-21): a
    move-marked node renders its actual path — the 'moving from buffer'
    chip with the release toggle (never a Build chip, never the
    purchase lock), the gating line naming the move with its landed /
    short read, the phase header counting it as moved, and the
    release POST flipping it back to Build. The data was always right;
    the display said Build."""
    await _login(client)
    plan_id = await _export(client)
    fuel = await _reload_node(chain_db, plan_id, FUEL)

    # Move-mark the fuel node (the detail's own POST path — the amend
    # route accepts move).
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": fuel.id, "sourcing": "move"},
        follow_redirects=False,
    )
    fuel = await _reload_node(chain_db, plan_id, FUEL)
    assert fuel.sourcing == "move"

    detail = (await client.get(f"/plans/{plan_id}")).text
    # The chip reads the actual path — never the Build label a
    # move-marked row used to carry.
    assert "moving from buffer" in detail
    assert 'class="stage-chip move"' in detail
    # The gating line: the move's landed/short read with its meter
    # (the fixture's office covers the fuel node's 4-unit need — the
    # honest read is landed).
    assert "moving from buffer — landed" in detail
    # The phase header counts the path: build vs purchased vs moved.
    assert "1 moved" in detail
    # The acquired row mutes like the purchased row.
    assert 'node-row moving' in detail
    # The release toggle: the chip's form posts build, and the flip
    # returns the node.
    assert '<input type="hidden" name="sourcing" value="build">' in detail
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": fuel.id, "sourcing": "build"},
        follow_redirects=False,
    )
    fuel = await _reload_node(chain_db, plan_id, FUEL)
    assert fuel.sourcing == "build"
    detail = (await client.get(f"/plans/{plan_id}")).text
    assert "moving from buffer" not in detail

    # The lock exemption: a move-marked node never locks on the
    # missing blueprint — the buffer satisfies it, the blueprint never
    # matters. The CPG's pool BPCs leave the pool: a build CPG locks
    # (no blueprint — forced Purchase); a move CPG must not.
    from app.models import Blueprint as BpRow

    cpg = await _reload_node(chain_db, plan_id, CPG)
    for row in (
        await chain_db.execute(select(BpRow).where(BpRow.type_id == 20411))
    ).scalars():
        await chain_db.delete(row)
    await chain_db.commit()
    detail = (await client.get(f"/plans/{plan_id}")).text
    assert "🔒 Purchase" in detail  # the build CPG with no pool blueprint locks
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": cpg.id, "sourcing": "move"},
        follow_redirects=False,
    )
    detail = (await client.get(f"/plans/{plan_id}")).text
    # The move-marked CPG renders its path chip — never the lock.
    assert "moving from buffer" in detail
    phase3 = detail.split('id="phase-row-3"')[1].split("</details>")[0]
    assert "🔒 Purchase" not in phase3


@respx.mock
async def test_type_move_markings_on_the_detail(client, chain_db):  # noqa: F811
    """#413's type-keyed Move markings on the plan detail: the
    acquisition rows carry the working chip — offered when the pinned
    buffer covers the full requirement, the marked state releasing —
    and the POST flips the row's flavor in place: never a purchase
    line, never in the multibuy, the requirement recomputing through
    the marking amend so the marking SURVIVES every recompute (the
    node flips' own walk, the rebill's basis). The release restores
    the ordinary flavor exactly as the export pinned it."""
    await _login(client)
    # Export with the office staged as the buffer and nothing counted:
    # every line reads its full gap (the rows render), the ice line's
    # 10-unit requirement exactly covered by the buffer's 10.
    export = await client.post(
        "/plans",
        data={"target": 644, "qty": 10, "buf": "office:8000"},
        follow_redirects=False,
    )
    assert export.status_code == 303
    plan_id = int(export.headers["location"].rsplit("/", 1)[1].split("?")[0])

    detail = (await client.get(f"/plans/{plan_id}")).text
    # The ice row's chip offers (the buffer covers it); the Tritanium
    # row reads the where-to-find hint with no chip (2M of ~68.6M).
    assert 'name="material" value="4102"' in detail
    assert "buffer: 2,000,000" in detail
    assert 'name="material" value="34"' not in detail

    # Marking: the POST flips the row's flavor — the re-render carries
    # the release chip, and the multibuy drops the line (nothing buys
    # a move).
    marked = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"material": ICE, "sourcing": "move", "tab": "materials"},
        follow_redirects=False,
    )
    assert marked.status_code == 303
    row = await _reload_material(chain_db, plan_id, ICE)
    assert row is not None
    assert row.acquire_via == "Move from buffer"
    assert not row.is_purchase_line
    assert row.required_qty == 10  # a flavor, never a collapse
    detail = (await client.get(f"/plans/{plan_id}")).text
    assert "moving from buffer" in detail
    from app.plans import multibuy_body, plan_read

    read = await plan_read(chain_db, plan_id)
    assert "Test Ice Product" not in multibuy_body(list(read[2]))

    # The marking survives the recompute: move-marking the fuel NODE
    # (its own POST) runs the amend's full walk — the ice demand drops
    # to zero with the fuel build gone, and the move flavor STAYS (the
    # rebill read, rebill_invention_bill's own basis).
    fuel = await _reload_node(chain_db, plan_id, FUEL)
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": fuel.id, "sourcing": "move", "tab": "materials"},
        follow_redirects=False,
    )
    row = await _reload_material(chain_db, plan_id, ICE)
    assert row is not None
    assert row.acquire_via == "Move from buffer"
    assert row.required_qty == 0

    # Releasing the node revives the demand; releasing the line
    # restores the ordinary flavor exactly as the export pinned it.
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": fuel.id, "sourcing": "build", "tab": "materials"},
        follow_redirects=False,
    )
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"material": ICE, "sourcing": "build", "tab": "materials"},
        follow_redirects=False,
    )
    row = await _reload_material(chain_db, plan_id, ICE)
    assert row is not None
    assert row.acquire_via == "Ice mining / market"
    assert row.required_qty == 10


@respx.mock
async def test_marking_names_its_consequence(client, chain_db):  # noqa: F811
    """#314's named consequence: the marking action speaks. A Purchase
    flip that kills a subtree carries the count in the landing URL and
    renders the one-shot notice; a Build flip carries the revival; a
    flip that changes the necessity set not at all carries nothing;
    the fetch path renders the notice in place with the counts in the
    final URL; garbage params render nothing."""
    await _login(client)
    plan_id = await _export(client)
    carbide = await _reload_node(chain_db, plan_id, CARBIDE)

    # A no-consequence flip first: purchase-marking the fuel node
    # leaves every node necessary (the node itself is acquired, and
    # its suppliers are raw materials, not nodes).
    fuel = await _reload_node(chain_db, plan_id, FUEL)
    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": fuel.id, "sourcing": "purchase"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "killed=" not in response.headers["location"]
    assert "revived=" not in response.headers["location"]
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": fuel.id, "sourcing": "build"},
        follow_redirects=False,
    )

    # The subtree kill: purchase-marking the reaction kills its fuel
    # supplier — the count rides the landing URL and the notice
    # renders on the landing page.
    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": carbide.id, "sourcing": "purchase"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "killed=1" in response.headers["location"]
    landing = (await client.get(response.headers["location"])).text
    assert "The Purchase marking also makes 1 node unnecessary" in landing
    assert "The Build marking returns" not in landing

    # The revival: un-marking brings the supplier back.
    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": carbide.id, "sourcing": "build"},
        follow_redirects=False,
    )
    assert "revived=1" in response.headers["location"]
    landing = (await client.get(response.headers["location"])).text
    assert "The Build marking returns 1 node to the plan" in landing

    # The fetch path renders the notice in place with the counts in
    # the final URL (the history entry stays honest).
    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": carbide.id, "sourcing": "purchase"},
        headers={"X-Requested-With": "fetch"},
        follow_redirects=False,
    )
    assert response.status_code == 200
    assert "killed=1" in response.headers["X-Final-Url"]
    assert "makes 1 node unnecessary" in response.text

    # One-shot: a clean GET carries no notice, and garbage params
    # render nothing (a plan with dead nodes reads the tree's
    # "unnecessary" language, so the assertion keys on the notice's
    # fixed template).
    clean = (await client.get(f"/plans/{plan_id}")).text
    assert "node unnecessary" not in clean
    garbage = (
        await client.get(f"/plans/{plan_id}", params={"killed": "abc"})
    ).text
    assert "node unnecessary" not in garbage


@respx.mock
async def test_locked_chip_on_blueprint_missing(client, chain_db):  # noqa: F811
    """Missing blueprint forces Purchase: the chip consults the FRESH
    gate (pool blueprint existence, as the refresh computes it — never
    the export snapshot), renders a disabled Purchase chip, and the
    handler rejects Build markings for the locked node while Purchase
    markings still land (the Purchase-all workflow)."""
    await _login(client)
    plan_id = await _export(client)
    # The pool's CPG BPCs leave (both copies, by exact item id).
    for item_id in (3001, 3002):
        bp = (
            await chain_db.execute(
                select(Blueprint).where(Blueprint.item_id == item_id)
            )
        ).scalar_one()
        await chain_db.delete(bp)
    await chain_db.commit()

    html = (await client.get(f"/plans/{plan_id}")).text
    assert 'class="verdict-chip purchase locked" disabled' in html
    assert "Purchase is forced" in html
    # #314: the reason rides inline (the lock glyph + the unlock
    # path), not tooltip-only — a dead disabled chip read as broken in
    # the live run.
    assert "🔒 Purchase" in html
    assert "no blueprint in pool — move one in to unlock Build" in html

    cpg = await _reload_node(chain_db, plan_id, CPG)
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": cpg.id, "sourcing": "build"},
        follow_redirects=False,
    )
    assert (await _reload_node(chain_db, plan_id, CPG)).sourcing == "build"

    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": cpg.id, "sourcing": "purchase"},
        follow_redirects=False,
    )
    assert (await _reload_node(chain_db, plan_id, CPG)).sourcing == "purchase"


@respx.mock
async def test_locked_invention_node_reads_invented(client, chain_db):  # noqa: F811
    """A locked node whose blueprint the invention loop supplies reads
    "Invented", never "Purchase" (the live run's plan-3 find,
    2026-12-18): the plan's actual path is invention — the chip names
    the path in the loop's own tone, the note points at the Invention
    tab, and the 🔒 Purchase vocabulary stays with genuinely missing
    blueprints (this node's pool fills through the loop's successes,
    never a moved-in blueprint)."""
    overlay = plan_invention(TRIMARK_RECIPE, runs_needed=3, confidence=0.80)
    plan = BuildPlan(
        name="Invented lock fixture",
        target_type_id=TRIMARK_T2_BP,
        target_name="Large Trimark Armor Pump II",
        units=3,
        status="draft",
        corporation_id=98000001,
        participants_json=json.dumps(
            [
                {
                    "character_id": MAIN,
                    "name": "Test Pilot",
                    "multipliers": {"manufacturing": 1.0, "reactions": 1.0},
                    "nodes_gated": 0,
                    "gated_total_seconds": 0,
                    "holds_target_gate": True,
                    "missing_target_skills": [],
                }
            ]
        ),
        facilities_json=json.dumps({}),
        source_query="",
        sources_json=json.dumps(["office:8000"]),
        cycles_json="[]",
        invention_json=json.dumps({str(overlay.blueprint_type_id): asdict(overlay)}),
    )
    chain_db.add(plan)
    await chain_db.flush()
    # The snapshot's target node — keyed to the INVENTED blueprint (no
    # original, no pool): locked, and the lock's supply path is the
    # loop itself.
    chain_db.add(
        BuildPlanNode(
            plan_id=plan.id,
            phase=0,
            type_id=TRIMARK_T2_BP,
            name="Large Trimark Armor Pump II",
            group_name=None,
            qty=3,
            runs=3,
            jobs=1,
            activity_id=1,
            blueprint_type_id=TRIMARK_T2_BP,
            blueprint_name="Large Trimark Armor Pump II Blueprint",
            products_per_run=1,
            max_production_limit=None,
            is_target=True,
            me=0,
            te=0,
            has_original=False,
            bpc_pool_runs=None,
            blueprint_owner_name=None,
            blueprint_location_name=None,
            job_seconds=0,
            total_seconds=0,
            install_json=json.dumps(
                {
                    "total": None,
                    "base_value": None,
                    "system_index": None,
                    "priced_types": 0,
                    "missing_types": 0,
                }
            ),
            holds_gate=True,
            skills_json="[]",
            materials_json="[]",
            sourcing="build",
        )
    )
    await chain_db.commit()
    await _login(client)

    html = (await client.get(f"/plans/{plan.id}")).text
    # The chip names the actual path, in the loop's muted-orange.
    assert 'class="verdict-chip invented" disabled' in html
    assert "💡 Invented" in html
    assert (
        "the invention loop supplies the BPCs — the setup lives on the Invention tab"
        in html
    )
    # The forced-Purchase vocabulary stays with genuinely missing
    # blueprints — this node never reads it.
    assert "🔒 Purchase" not in html
    assert "no blueprint in pool — move one in to unlock Build" not in html


@respx.mock
async def test_multibuy_export_format(client, chain_db):  # noqa: F811
    """The multibuy export: the header's ↗ opens an on-page dialog whose
    fixed-width text box carries the shopping list (one line per short
    acquisition row `Item Name<TAB>Quantity` — raw gaps against the
    marking-amended requirement plus purchase lines — sorted by name,
    no header or footer); GET /plans/{id}/multibuy serves the same
    body as a text/plain attachment (the no-script fallback)."""
    await _login(client)
    plan_id = await _export(client)
    html = (await client.get(f"/plans/{plan_id}")).text
    assert f'href="/plans/{plan_id}/multibuy"' in html
    assert 'id="multibuy-dialog"' in html
    assert 'class="multibuy-text"' in html

    # Unmarked: the raw gap only (ice is covered by office stock).
    response = await client.get(f"/plans/{plan_id}/multibuy")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "attachment" in response.headers["content-disposition"]
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    assert response.text == (
        f"Tritanium\t{trit.required_qty - trit.available_qty}\n"
    )
    # The dialog's text box carries the same body as the page render.
    assert f"Tritanium\t{trit.required_qty - trit.available_qty}\n" in html

    # Fuel marked Purchase with its office stock gone: the purchase
    # line's gap joins the amended Tritanium gap; ice drops out (its
    # requirement went to zero with the marking).
    stock = (
        await chain_db.execute(select(Asset).where(Asset.item_id == 9102))
    ).scalar_one()
    await chain_db.delete(stock)
    await chain_db.commit()
    fuel = await _reload_node(chain_db, plan_id, FUEL)
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": fuel.id, "sourcing": "purchase"},
        follow_redirects=False,
    )
    fuel = await _reload_node(chain_db, plan_id, FUEL)
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    response = await client.get(f"/plans/{plan_id}/multibuy")
    assert response.text == (
        f"Test Fuel Block\t{fuel.qty}\n"
        f"Tritanium\t{trit.required_qty - trit.available_qty}\n"
    )
    # The re-rendered detail carries the amended list in its dialog.
    html = (await client.get(f"/plans/{plan_id}")).text
    assert f"Test Fuel Block\t{fuel.qty}\n" in html


@respx.mock
async def test_abandoned_plan_rejects_markings(client, chain_db):  # noqa: F811
    """Terminal plans reject markings: the POST is a no-op redirect and
    the node rows never move."""
    await _login(client)
    plan_id = await _export(client)
    await client.post(f"/plans/{plan_id}/abandon", follow_redirects=False)
    fuel = await _reload_node(chain_db, plan_id, FUEL)
    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": fuel.id, "sourcing": "purchase"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert (await _reload_node(chain_db, plan_id, FUEL)).sourcing == "build"


@respx.mock
async def test_sourcing_post_validates(client, chain_db):  # noqa: F811
    """Unknown plan, unknown node, unknown phase, and a bad target value
    are no-op redirects — the server never trusts form construction."""
    await _login(client)
    plan_id = await _export(client)
    response = await client.post(
        "/plans/999/sourcing",
        data={"node": 1, "sourcing": "purchase"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/plans"
    for data in (
        {"node": 999_999, "sourcing": "purchase"},
        {"phase": 99, "sourcing": "purchase"},
        {"node": 1, "sourcing": "smuggle"},
    ):
        response = await client.post(
            f"/plans/{plan_id}/sourcing", data=data, follow_redirects=False
        )
        assert response.status_code == 303
        assert response.headers["location"] == f"/plans/{plan_id}"
    assert (await _reload_node(chain_db, plan_id, FUEL)).sourcing == "build"


@respx.mock
async def test_purchasing_a_later_phase_greys_upstream(client, chain_db):  # noqa: F811
    """Purchasing a later-phase node turns everything only it consumed
    unnecessary: the fuel node (the carbide's only supplier) greys out
    in the tree and the chain strip, and ITS raw demands leave the
    acquisition table too — not just the purchased node's own. Shared
    suppliers (Tritanium, still demanded by the target and the CPG)
    keep their quantities. Un-marking restores all of it."""
    await _login(client)
    plan_id = await _export(client)
    fuel = await _reload_node(chain_db, plan_id, FUEL)
    fuel_demands = {
        material["type_id"]: material["required_qty"]
        for material in json.loads(fuel.materials_json)
    }
    trit_before = (await _reload_material(
        chain_db, plan_id, TRITANIUM
    )).required_qty

    carbide = await _reload_node(chain_db, plan_id, CARBIDE)
    carbide_demands = {
        material["type_id"]: material["required_qty"]
        for material in json.loads(carbide.materials_json)
    }
    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": carbide.id, "sourcing": "purchase"},
        follow_redirects=False,
    )
    assert response.status_code == 303

    # The fuel node stays build-marked but is dead: its demands (the
    # ice, and its Tritanium share) left with it, alongside the
    # purchased carbide's own direct Tritanium demand.
    fuel = await _reload_node(chain_db, plan_id, FUEL)
    assert fuel.sourcing == "build"
    assert (await _reload_material(
        chain_db, plan_id, ICE
    )).required_qty == 0
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    assert trit.required_qty == (
        trit_before - fuel_demands[TRITANIUM] - carbide_demands[TRITANIUM]
    )
    # No fuel purchase line: the fuel node is dead, not acquired.
    assert await _reload_material(chain_db, plan_id, FUEL) is None
    # The carbide purchase line is there instead.
    line = await _reload_material(chain_db, plan_id, CARBIDE)
    assert line is not None and line.is_purchase_line

    html = (await client.get(f"/plans/{plan_id}")).text
    assert 'class="node-row unnecessary"' in html
    assert "unnecessary — a later-phase purchase supplies its consumer" in html
    assert "1 node · 0 runs · unnecessary" in html  # the dead phase summary
    assert html.count("unnecessary") >= 3  # node, phase, chain strip
    # The dead row renders compact (owner direction 2026-12-16): its
    # run/job data and chip are gone — the name and the why remain,
    # the revival path riding the note's tooltip.
    dead_start = html.index('class="node-row unnecessary"')
    dead_row = html[dead_start : html.index("</div>", dead_start)]
    assert "node-runs" not in dead_row
    assert "stage-chip" not in dead_row and "verdict-chip" not in dead_row
    # Its blueprint left the roster: a plan that never builds the fuel
    # block does not require its formula.
    roster = html[html.index('id="plan-tab-blueprints"') : html.index(
        "</section>", html.index('id="plan-tab-blueprints"')
    )]
    assert "Test Fuel Block Blueprint" not in roster

    # Un-marking the carbide revives the whole upstream chain.
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": carbide.id, "sourcing": "build"},
        follow_redirects=False,
    )
    assert (await _reload_material(
        chain_db, plan_id, ICE
    )).required_qty == fuel_demands[ICE]
    assert (await _reload_material(
        chain_db, plan_id, TRITANIUM
    )).required_qty == trit_before
    html = (await client.get(f"/plans/{plan_id}")).text
    assert 'class="node-row unnecessary"' not in html


@respx.mock
async def test_purchasing_the_target_greys_the_chain(client, chain_db):  # noqa: F811
    """Purchasing the target makes the entire chain unnecessary: every
    other phase greys out, every raw requirement drops to zero (the
    gaps-only acquisition table empties), and the target itself becomes
    the one purchase line."""
    await _login(client)
    plan_id = await _export(client)
    target = await _reload_node(chain_db, plan_id, TYPHOON)
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": target.id, "sourcing": "purchase"},
        follow_redirects=False,
    )
    for type_id in (TRITANIUM, ICE):
        assert (await _reload_material(
            chain_db, plan_id, type_id
        )).required_qty == 0
    line = await _reload_material(chain_db, plan_id, TYPHOON)
    assert line is not None and line.is_purchase_line
    assert line.required_qty == target.qty

    html = (await client.get(f"/plans/{plan_id}")).text
    assert html.count('class="phase-row unnecessary"') == 3  # phases 1–3
    # Every raw row covered (required 0) — hidden in the gaps-only view.
    assert "types fully covered — hidden in this view" in html


# --- List-screen plan management (bulk activate / abandon / delete) --------------


async def _reload_plan(db, plan_id) -> BuildPlan | None:
    return (
        await db.execute(
            select(BuildPlan)
            .where(BuildPlan.id == plan_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def _plan_rows(db, plan_id, model):
    return (
        (
            await db.execute(
                select(model).where(model.plan_id == plan_id)
            )
        )
        .scalars()
        .all()
    )


async def test_plans_bulk_requires_auth(client):
    response = await client.post(
        "/plans/bulk",
        data={"plan_id": ["1"], "action": "delete"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"


@respx.mock
async def test_plans_list_renders_the_management_surfaces(client, chain_db):  # noqa: F811
    """The list page carries the selection column, the bulk action bar
    (Activate / Abandon / Delete), and the abandon/delete confirm
    dialogs; with no plans the bar stays out of the empty state."""
    await _login(client)
    empty = (await client.get("/plans")).text
    assert 'class="bulk-bar"' not in empty  # no plans: no action bar

    await _export(client)
    html = (await client.get("/plans")).text
    assert 'id="plans-bulk-form"' in html
    assert 'id="bulk-select-all"' in html
    assert 'name="plan_id"' in html
    assert 'value="activate"' in html
    assert 'value="deactivate"' in html
    assert 'value="abandon"' in html and 'data-confirm="abandon"' in html
    assert 'value="delete"' in html and 'data-confirm="delete"' in html
    assert 'id="bulk-abandon-dialog"' in html
    assert 'id="bulk-delete-dialog"' in html
    # The complete/archive lifecycle (owner direction 2026-12-15):
    # Complete confirms (terminal); Archive and Unarchive are
    # reversible and never confirm.
    assert 'value="complete"' in html and 'data-confirm="complete"' in html
    assert 'id="bulk-complete-dialog"' in html
    assert 'value="archive"' in html and 'data-confirm="archive"' not in html
    assert 'value="unarchive"' in html and 'data-confirm="unarchive"' not in html


@respx.mock
async def test_bulk_activate_and_abandon_apply_to_the_applicable_subset(
    client, chain_db  # noqa: F811
):
    """Activate forces the selected drafts active (one refresh so the
    meter lands materialized); Abandon applies to drafts and active
    plans only — terminal plans in the selection are untouched, and
    claims clear immediately."""
    await _login(client)
    first_id = await _export(client)
    second_id = await _export(client)

    response = await client.post(
        "/plans/bulk",
        data={
            "plan_id": [str(first_id), str(second_id)],
            "action": "activate",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/plans"
    for plan_id in (first_id, second_id):
        plan = await _reload_plan(chain_db, plan_id)
        assert plan.status == "active" and plan.activated_at is not None

    # Abandon: the active plan and a fresh draft flip; an already-
    # abandoned plan in the same selection is untouched.
    third_id = await _export(client)
    await client.post(
        f"/plans/{third_id}/abandon", follow_redirects=False
    )
    terminal_before = (await _reload_plan(chain_db, third_id)).abandoned_at
    await client.post(
        "/plans/bulk",
        data={
            "plan_id": [str(first_id), str(third_id), "999999"],
            "action": "abandon",
        },
        follow_redirects=False,
    )
    assert (await _reload_plan(chain_db, first_id)).status == "abandoned"
    third = await _reload_plan(chain_db, third_id)
    assert third.status == "abandoned" and third.abandoned_at == terminal_before
    # Activating a terminal plan changes nothing.
    await client.post(
        "/plans/bulk",
        data={"plan_id": [str(first_id)], "action": "activate"},
        follow_redirects=False,
    )
    assert (await _reload_plan(chain_db, first_id)).status == "abandoned"


@respx.mock
async def test_bulk_delete_removes_abandoned_plans_and_cascades(
    client, chain_db  # noqa: F811
):
    """Delete removes the selected ABANDONED plans permanently — the
    snapshot rows cascade away (the FK rules, enforced now that the
    engine enables SQLite foreign keys) — while drafts in the same
    selection survive. A superseded-by pointer to a deleted plan nulls
    out, never dangles."""
    await _login(client)
    keep_id = await _export(client)
    gone_id = await _export(client)
    assert (await _plan_rows(chain_db, gone_id, BuildPlanNode))
    assert (await _plan_rows(chain_db, gone_id, BuildPlanMaterial))
    await client.post(f"/plans/{gone_id}/abandon", follow_redirects=False)

    response = await client.post(
        "/plans/bulk",
        data={
            "plan_id": [str(gone_id), str(keep_id), "999999", "smuggle"],
            "action": "delete",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/plans"
    assert await _reload_plan(chain_db, gone_id) is None
    assert not (await _plan_rows(chain_db, gone_id, BuildPlanNode))
    assert not (await _plan_rows(chain_db, gone_id, BuildPlanMaterial))
    assert (await _reload_plan(chain_db, keep_id)).status == "draft"

    # The superseded-by pointer: a re-plan fork makes the source point
    # at its replacement; deleting the replacement nulls the pointer.
    source_id = await _export(client)
    fork = await client.post(
        "/plans",
        data={"target": 644, "qty": 10, "from_plan": source_id},
        follow_redirects=False,
    )
    fork_id = int(fork.headers["location"].rsplit("/", 1)[1].split("?")[0])
    source = await _reload_plan(chain_db, source_id)
    assert source.superseded_by_plan_id == fork_id
    await client.post(f"/plans/{fork_id}/abandon", follow_redirects=False)
    await client.post(
        "/plans/bulk",
        data={"plan_id": [str(fork_id)], "action": "delete"},
        follow_redirects=False,
    )
    source = await _reload_plan(chain_db, source.id)
    assert source is not None and source.superseded_by_plan_id is None


@respx.mock
async def test_bulk_delete_reaches_archived_but_never_finished(
    client, chain_db  # noqa: F811
):
    """#409 (owner decision 2026-12-25): delete joins the archived
    panel's actions — the retirement chain keeps exactly one
    destructive exit, finished passing through archive first. An
    archived record deletes with its snapshots cascading away; a
    finished plan in the same selection survives untouched."""
    await _login(client)
    gone_id = await _export(client)
    await client.post(f"/plans/{gone_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{gone_id}/complete", follow_redirects=False)
    plan = await _reload_plan(chain_db, gone_id)
    plan.status = "finished"
    plan.finished_at = plan.completed_at
    await chain_db.commit()
    await client.post(f"/plans/{gone_id}/archive", follow_redirects=False)
    assert (await _reload_plan(chain_db, gone_id)).status == "archived"
    assert (await _plan_rows(chain_db, gone_id, BuildPlanNode))
    # The gate's other side: a finished plan rides the same selection
    # and survives — its exit is archive, never delete.
    keep_id = await _export(client)
    keep = await _reload_plan(chain_db, keep_id)
    keep.status = "finished"
    keep.finished_at = keep.created_at
    await chain_db.commit()

    response = await client.post(
        "/plans/bulk",
        data={"plan_id": [str(gone_id), str(keep_id)], "action": "delete"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/plans"
    assert await _reload_plan(chain_db, gone_id) is None
    assert not (await _plan_rows(chain_db, gone_id, BuildPlanNode))
    assert not (await _plan_rows(chain_db, gone_id, BuildPlanMaterial))
    assert (await _reload_plan(chain_db, keep_id)).status == "finished"


@respx.mock
async def test_completion_drops_the_released_claim_views(client, chain_db):  # noqa: F811
    """Completion releases the container exclusivity, so the plan view
    never presents the claims as live associations (owner direction
    2026-12-15): the header's Home chips, the multibuy staging hint,
    and the chain meta-line's stage-per-facility clause all read
    home_views, which a terminal plan builds empty. The claims
    themselves stay on the row — the snapshot record."""
    from app.esi.assets import OWNER_CORPORATION

    # One named corp container in the office hangar (the #212 shape).
    chain_db.add_all(
        [
            UniverseGroup(group_id=649, name="Cargo Container"),
            UniverseType(type_id=24, name="Station Container", group_id=649),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9200,
                type_id=24,
                quantity=1,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=True,
            ),
            AssetName(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9200,
                name="__typhoon build",
            ),
        ]
    )
    await chain_db.commit()
    await _login(client)
    response = await client.post(
        "/plans",
        data={
            "target": "644",
            "qty": "10",
            "src": "container:9200",
            "home": "container:9200",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1].split("?")[0])

    # The draft presents its claims: chips, the staging hint, the
    # stage-per-facility clause.
    html = (await client.get(f"/plans/{plan_id}")).text
    assert "Home mfg: __typhoon build" in html
    assert "Stage the purchase per facility" in html
    assert "Materials stage per facility" in html

    # The complete action (active plans) releases the containers — the
    # claim-language surfaces go with them; the claims stay on the row.
    await client.post(f"/plans/{plan_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{plan_id}/complete", follow_redirects=False)
    html = (await client.get(f"/plans/{plan_id}")).text
    assert "Home mfg:" not in html
    assert "Stage the purchase per facility" not in html
    assert "Materials stage per facility" not in html
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.status == "sales"
    assert json.loads(plan.owned_containers_json)


@respx.mock
async def test_deactivate_returns_active_plans_to_draft(client, chain_db):  # noqa: F811
    """Deactivate is the false-positive escape hatch: active→draft with
    activated_at preserved (it is the tick's never-activated marker, so
    the plan stays draft while its jobs correlate), non-active plans are
    a no-op. The route stays the bulk bar's per-plan sibling; the
    DETAIL never offers it (owner direction 2026-12-16: the detail's
    one dynamic glyph is the preferred NEXT state, and higher-level
    state changes live in the plans list)."""
    await _login(client)
    plan_id = await _export(client)
    await client.post(f"/plans/{plan_id}/activate", follow_redirects=False)
    plan = await _reload_plan(chain_db, plan_id)
    activated_at = plan.activated_at
    assert plan.status == "active"

    # The detail shows the active plan's preferred next state (the ✓),
    # never the deactivate escape.
    html = (await client.get(f"/plans/{plan_id}")).text
    assert f'action="/plans/{plan_id}/deactivate"' not in html
    assert 'aria-label="Complete the build"' in html

    response = await client.post(
        f"/plans/{plan_id}/deactivate", follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/plans/{plan_id}"
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.status == "draft" and plan.activated_at == activated_at

    # A draft (or terminal) plan is a no-op.
    response = await client.post(
        f"/plans/{plan_id}/deactivate", follow_redirects=False
    )
    assert response.status_code == 303
    assert (await _reload_plan(chain_db, plan_id)).status == "draft"


@respx.mock
async def test_bulk_deactivate_applies_to_active_plans(client, chain_db):  # noqa: F811
    """The bulk bar's Deactivate flips the selected active plans back to
    draft; drafts in the same selection are untouched."""
    await _login(client)
    active_id = await _export(client)
    draft_id = await _export(client)
    await client.post(f"/plans/{active_id}/activate", follow_redirects=False)

    response = await client.post(
        "/plans/bulk",
        data={
            "plan_id": [str(active_id), str(draft_id)],
            "action": "deactivate",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert (await _reload_plan(chain_db, active_id)).status == "draft"
    assert (await _reload_plan(chain_db, draft_id)).status == "draft"


@respx.mock
async def test_approve_settles_the_plan_and_unapprove_returns(client, chain_db):  # noqa: F811
    """#538: Approve settles a draft — the demand's visibility signal
    without the clock (activated_at stays unstamped; the observation,
    the Gantt's calendar, and the auto-activation's sticky marker all
    wait for activation). Unapprove is the way back to draft, and each
    action no-ops outside its state."""
    await _login(client)
    plan_id = await _export(client)

    # The draft's action glyphs: Approve preferred (the green next
    # tone), Activate direct beside it — approval is never a gate.
    html = (await client.get(f"/plans/{plan_id}")).text
    assert f'action="/plans/{plan_id}/approve"' in html
    assert 'class="icon-button next" title="Approve' in html
    assert 'aria-label="Activate"' in html
    assert f'action="/plans/{plan_id}/unapprove"' not in html

    response = await client.post(f"/plans/{plan_id}/approve", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"/plans/{plan_id}"
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.status == "approved" and plan.activated_at is None

    # The approved glyphs: Activate preferred, Unapprove the way back;
    # the badge carries the approved tone.
    html = (await client.get(f"/plans/{plan_id}")).text
    assert 'aria-label="Approve"' not in html
    assert f'action="/plans/{plan_id}/unapprove"' in html
    assert 'class="badge plan-state approved"' in html
    assert "Approved" in html

    # The way back: nothing else moves — no stamp, and the plan can be
    # approved again.
    response = await client.post(f"/plans/{plan_id}/unapprove", follow_redirects=False)
    assert response.status_code == 303
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.status == "draft" and plan.activated_at is None

    # No-ops outside the state: the server never trusts form
    # construction.
    await client.post(f"/plans/{plan_id}/unapprove", follow_redirects=False)
    assert (await _reload_plan(chain_db, plan_id)).status == "draft"


@respx.mock
async def test_activate_stamps_the_clock_from_both_draft_and_approved(
    client, chain_db,  # noqa: F811
):
    """#538: activation works from approved AND directly from draft —
    approval is the preferred path, never a gate — and either way the
    clock stamps and the plan tracks."""
    await _login(client)
    direct_id = await _export(client)
    approved_id = await _export(client)
    await client.post(f"/plans/{approved_id}/approve", follow_redirects=False)

    for plan_id in (direct_id, approved_id):
        response = await client.post(
            f"/plans/{plan_id}/activate", follow_redirects=False
        )
        assert response.status_code == 303
        plan = await _reload_plan(chain_db, plan_id)
        assert plan.status == "active"
        assert plan.activated_at is not None


@respx.mock
async def test_approved_plans_stay_editable_like_drafts(client, chain_db):  # noqa: F811
    """#538: the working-status gates — an approved plan takes markings
    exactly as a draft does (the gathering state still amends the
    bill); the terminal freeze waits for the post-build states."""
    await _login(client)
    plan_id = await _export(client)
    await client.post(f"/plans/{plan_id}/approve", follow_redirects=False)
    fuel = await _reload_node(chain_db, plan_id, FUEL)

    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": fuel.id, "sourcing": "purchase"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert (await _reload_node(chain_db, plan_id, FUEL)).sourcing == "purchase"
    # The release back, proving the gate is the working-status set and
    # not a one-way door.
    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": fuel.id, "sourcing": "build"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert (await _reload_node(chain_db, plan_id, FUEL)).sourcing == "build"


@respx.mock
async def test_bulk_activate_lifts_approved_plans_with_drafts(client, chain_db):  # noqa: F811
    """The bulk bar's Activate works from both draft and approved (#538)
    — the mixed selection activates the applicable rows and leaves the
    terminal ones untouched."""
    await _login(client)
    draft_id = await _export(client)
    approved_id = await _export(client)
    sales_id = await _export(client)
    await client.post(f"/plans/{approved_id}/approve", follow_redirects=False)
    await client.post(f"/plans/{sales_id}/activate", follow_redirects=False)
    sales_plan = await _reload_plan(chain_db, sales_id)
    sales_plan.status = "sales"
    await chain_db.commit()

    response = await client.post(
        "/plans/bulk",
        data={
            "plan_id": [str(draft_id), str(approved_id), str(sales_id)],
            "action": "activate",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert (await _reload_plan(chain_db, draft_id)).status == "active"
    assert (await _reload_plan(chain_db, approved_id)).status == "active"
    assert (await _reload_plan(chain_db, sales_id)).status == "sales"


@respx.mock
async def test_bulk_approve_settles_the_selected_drafts(client, chain_db):  # noqa: F811
    """#538's owner ask: the Plans page's bulk bar carries Approve —
    multi-select drafts and settle them in one shot, the demand joining
    the pickup bill while the clock stays unstamped. Approved and
    active plans in the same selection are untouched (each action
    applies to its applicable subset), and the way back is the bulk
    Unapprove."""
    await _login(client)
    draft_a = await _export(client)
    draft_b = await _export(client)
    active_id = await _export(client)
    await client.post(f"/plans/{active_id}/activate", follow_redirects=False)

    response = await client.post(
        "/plans/bulk",
        data={
            "plan_id": [str(draft_a), str(draft_b), str(active_id)],
            "action": "approve",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/plans"
    for plan_id in (draft_a, draft_b):
        plan = await _reload_plan(chain_db, plan_id)
        assert plan.status == "approved" and plan.activated_at is None
    active_plan = await _reload_plan(chain_db, active_id)
    assert active_plan.status == "active" and active_plan.activated_at is not None

    # The plans list renders the bulk Approve chip, the approved
    # badge, and the workflow view's data wiring: every row's
    # checkbox carries its plan's status, every chip its source set.
    html = (await client.get("/plans")).text
    assert 'value="approve"' in html
    assert "Approve the selected drafts" in html
    assert "plan-state approved" in html
    assert 'data-sources="draft"' in html
    assert 'data-sources="draft approved"' in html
    # The rendered rows carry their plans' statuses — approved and
    # active at this point in the flow.
    assert 'data-status="approved"' in html and 'data-status="active"' in html

    # Re-approving an approved plan is the applicable-subset no-op.
    response = await client.post(
        "/plans/bulk",
        data={"plan_id": [str(draft_a)], "action": "approve"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert (await _reload_plan(chain_db, draft_a)).status == "approved"

    # The bulk Unapprove: the way back, drafts keep their unstamped
    # clocks.
    response = await client.post(
        "/plans/bulk",
        data={"plan_id": [str(draft_a), str(draft_b)], "action": "unapprove"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    for plan_id in (draft_a, draft_b):
        plan = await _reload_plan(chain_db, plan_id)
        assert plan.status == "draft" and plan.activated_at is None


@respx.mock
async def test_bulk_finish_closes_the_selected_sell_downs(client, chain_db):  # noqa: F811
    """#518's manual close-out gains its bulk twin (the workflow view's
    complete surface): sales plans finish with the sold-out transition
    running exactly — the finished_at stamp and the manual flag riding
    the notification — while other states in the selection are
    untouched."""
    from app.models import BuildPlanNotification

    await _login(client)
    sales_id = await _export(client)
    await client.post(f"/plans/{sales_id}/activate", follow_redirects=False)
    sales_plan = await _reload_plan(chain_db, sales_id)
    sales_plan.status = "sales"
    await chain_db.commit()

    response = await client.post(
        "/plans/bulk",
        data={"plan_id": [str(sales_id)], "action": "finish"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    sales_plan = await _reload_plan(chain_db, sales_id)
    assert sales_plan.status == "finished" and sales_plan.finished_at is not None
    # The manual flag rides the sold-out notification's payload, so
    # the record reads identically whichever path fired.
    notes = (
        await chain_db.execute(
            select(BuildPlanNotification).where(
                BuildPlanNotification.plan_id == sales_id,
                BuildPlanNotification.kind == "sold_out",
            )
        )
    ).scalars().all()
    assert notes and all(
        json.loads(note.payload_json).get("manual") for note in notes
    )


@respx.mock
async def test_plans_bulk_validates(client, chain_db):  # noqa: F811
    """A bad action, no selection, or non-numeric plan ids are no-op
    redirects — the server never trusts form construction."""
    await _login(client)
    plan_id = await _export(client)
    for data in (
        {"plan_id": [str(plan_id)], "action": "smuggle"},
        {"action": "delete"},
        {"plan_id": ["not-a-number"], "action": "delete"},
    ):
        response = await client.post(
            "/plans/bulk", data=data, follow_redirects=False
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/plans"
    assert (await _reload_plan(chain_db, plan_id)).status == "draft"


# --- The complete/archive lifecycle (owner direction 2026-12-15) -----------------


def _claim_job_ids(rows) -> list[int]:
    return sorted(row.job_id for row in rows)


@respx.mock
async def test_manual_complete_keeps_the_record(client, chain_db):  # noqa: F811
    """The complete action is the owner's close-out for work the
    observation missed: it moves the plan into sales (the sell-down
    tracking), stamps completed_at, and fires the same complete
    notification the tick would — and unlike Abandon the job claims
    SURVIVE (the fee→plan association is the ledger's automatic half;
    abandon deletes the rows). Plans past the build are a no-op."""
    from app.models import BuildPlanJob, BuildPlanNotification
    from app.plans import refresh_job_claims
    from tests.test_plans_correlation import _job

    await _login(client)
    plan_id = await _export(client)
    await client.post(f"/plans/{plan_id}/activate", follow_redirects=False)
    chain_db.add(_job())
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    claims_before = _claim_job_ids(await _plan_rows(chain_db, plan_id, BuildPlanJob))
    assert claims_before  # the plan claims its job

    html = (await client.get(f"/plans/{plan_id}")).text
    assert f'action="/plans/{plan_id}/complete"' in html
    assert 'id="complete-dialog"' in html
    # The owner's 2026-12-16 glyph call: the header trigger is the
    # green ✓ glyph (the dynamic workflow-next slot), not a text
    # label — pinned with its accessibility contract (the aria-label
    # carries the words the glyph cannot).
    assert 'id="complete-open" class="icon-button next"' in html
    assert 'aria-label="Complete the build"' in html
    assert ">✓</button>" in html

    response = await client.post(f"/plans/{plan_id}/complete", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"/plans/{plan_id}"
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.status == "sales" and plan.completed_at is not None

    # #395: the completion declaration — every build node reads
    # delivered at its qty with a complete stage, observed delivery or
    # not (the ESI lag means the pool may never see the product; the
    # record carries the declaration). Purchased nodes keep their pool
    # facts.
    nodes = await _plan_rows(chain_db, plan_id, BuildPlanNode)
    for node in nodes:
        if node.sourcing == "purchase":
            continue
        assert node.delivered_qty == node.qty
        assert node.state == "complete"
        assert node.running_qty == 0
    # The detail's job-completion surfaces read it: the Nodes delivered
    # tile reads complete, no frozen "In progress" stages remain.
    detail = (await client.get(f"/plans/{plan_id}")).text
    build_count = sum(1 for node in nodes if node.sourcing != "purchase")
    assert f"{build_count} / {build_count}</p>" in detail
    assert "In progress" not in detail
    assert "Stage complete" in detail

    # Abandon deletes the claims; the complete action keeps them.
    assert _claim_job_ids(
        await _plan_rows(chain_db, plan_id, BuildPlanJob)
    ) == claims_before

    notifications = (
        (
            await chain_db.execute(
                select(BuildPlanNotification).where(
                    BuildPlanNotification.plan_id == plan_id,
                    BuildPlanNotification.kind == "complete",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(notifications) == 1

    # Past the build: a second POST changes nothing (sales is a
    # resting state; the sold-out step is the tick's).
    completed_at = plan.completed_at
    await client.post(f"/plans/{plan_id}/complete", follow_redirects=False)
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.status == "sales" and plan.completed_at == completed_at

    # The sales detail's glyph is the manual finish (#518, the plan-7
    # find): sold out still finishes automatically, but the
    # attribution reads only market transactions — the escape hatch
    # is the preferred next action. Complete and archive are out of
    # reach from sales.
    html = (await client.get(f"/plans/{plan_id}")).text
    assert f'action="/plans/{plan_id}/complete"' not in html
    assert f'action="/plans/{plan_id}/archive"' not in html
    assert f'action="/plans/{plan_id}/finish"' in html
    assert 'id="finish-dialog"' in html
    assert 'aria-label="Finish the sell-down"' in html


@respx.mock
async def test_manual_finish_closes_the_sell_down(client, chain_db):  # noqa: F811
    """#518, the plan-7 find: the sell-down's manual close-out runs
    the tick's sold-out transition exactly — the finished_at stamp,
    the sold_out notification carrying the join's honest counts plus
    the manual flag — from a sales plan whose attribution cannot see
    the full sell-through. Other states are a no-op redirect; the
    finished detail's glyph moves on to archive."""
    import json as _json

    from app.models import BuildPlanNotification

    await _login(client)
    plan_id = await _export(client)
    await client.post(f"/plans/{plan_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{plan_id}/complete", follow_redirects=False)
    assert (await _reload_plan(chain_db, plan_id)).status == "sales"

    # The manual close-out: finished with the stamp and the
    # manual-flagged notification (nothing sold in the fixture — the
    # join reads zero, the honest count).
    response = await client.post(f"/plans/{plan_id}/finish", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == f"/plans/{plan_id}"
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.status == "finished" and plan.finished_at is not None
    notices = (
        (
            await chain_db.execute(
                select(BuildPlanNotification).where(
                    BuildPlanNotification.plan_id == plan_id,
                    BuildPlanNotification.kind == "sold_out",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(notices) == 1
    payload = _json.loads(notices[0].payload_json)
    assert payload["manual"] is True
    assert payload["sold"] == 0 and payload["units"] == 10

    # The finished detail renders the manual notification wording and
    # the archive glyph — the next step.
    detail = (await client.get(f"/plans/{plan_id}")).text
    assert "Finished by hand" in detail
    assert f'action="/plans/{plan_id}/archive"' in detail
    assert f'action="/plans/{plan_id}/finish"' not in detail

    # Past the sell-down: a second POST changes nothing (finished is
    # resting; the transition is one-way).
    finished_at = plan.finished_at
    await client.post(f"/plans/{plan_id}/finish", follow_redirects=False)
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.status == "finished" and plan.finished_at == finished_at

    # A draft never reaches the action: a no-op redirect.
    draft_id = await _export(client)
    await client.post(f"/plans/{draft_id}/finish", follow_redirects=False)
    assert (await _reload_plan(chain_db, draft_id)).status == "draft"


@respx.mock
async def test_archive_retires_the_finished_record(client, chain_db):  # noqa: F811
    """Archive is the ledger's retirement: finished-only (sold out; the
    complete action's sales state is not there yet — #387's manual-only
    step), the plan leaves the working list (the closed-by-default
    archived panel keeps it reachable) and the tag picker, the record
    stays readable, and Unarchive reverses it — a premature archive
    never dead-ends the final-tagging workflow."""
    from app.wallet import taggable_plans

    await _login(client)
    plan_id = await _export(client)
    await client.post(f"/plans/{plan_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{plan_id}/complete", follow_redirects=False)
    assert (await _reload_plan(chain_db, plan_id)).status == "sales"
    assert plan_id in [row[0] for row in await taggable_plans(chain_db)]

    # Archive from sales is a no-op — the sell-down has not sold out.
    await client.post(f"/plans/{plan_id}/archive", follow_redirects=False)
    assert (await _reload_plan(chain_db, plan_id)).status == "sales"

    # Sold out (the tick's step, exercised by the lifecycle tests):
    # finished is the archiveable state.
    plan = await _reload_plan(chain_db, plan_id)
    plan.status = "finished"
    plan.finished_at = plan.completed_at
    await chain_db.commit()

    response = await client.post(f"/plans/{plan_id}/archive", follow_redirects=False)
    assert response.status_code == 303
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.status == "archived" and plan.archived_at is not None

    # Hidden from the working list; the archived panel carries the
    # record beneath it (#387 slice 5 — the disclosure replaced the
    # show/hide toggle): closed by default, same row shape inside, and
    # the ?show=archived URL that died with the toggle renders the
    # same page.
    html = (await client.get("/plans")).text
    panel = re.search(
        r'<details class="plan-section archived-plans" '
        r'data-section="plans-archived"( open)?>',
        html,
    )
    assert panel is not None and panel.group(1) is None  # closed by default
    assert f'href="/plans/{plan_id}"' in html  # the record, inside the panel
    assert "Show archived" not in html
    assert "Hide archived" not in html
    # The working list is empty and says so; the panel counts its record.
    assert "No working plans — the archived records rest in the panel below." in html
    assert "Archived plans" in html
    assert "1 record" in html
    # The remembering script rides the page (the data-section rule).
    assert "plan-sections.js" in html
    # The dead toggle URL renders the identical page.
    stale = (await client.get("/plans", params={"show": "archived"})).text
    assert stale == html
    # Out of the tag picker.
    assert plan_id not in [row[0] for row in await taggable_plans(chain_db)]
    # The detail still renders the record — with no workflow glyph
    # (archived is the retirement; revival lives in the plans list,
    # owner direction 2026-12-16) — and offers no NEW tags (the
    # picker exclusion's twin on this surface; the escape hatch is
    # Unarchive).
    detail = (await client.get(f"/plans/{plan_id}")).text
    assert f'action="/plans/{plan_id}/unarchive"' not in detail
    assert 'class="icon-button next"' not in detail
    assert "Tag an entry against this plan" not in detail

    # Unarchive reverses: back to finished, archived_at cleared.
    await client.post(f"/plans/{plan_id}/unarchive", follow_redirects=False)
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.status == "finished" and plan.archived_at is None
    assert plan_id in [row[0] for row in await taggable_plans(chain_db)]

    # Archive is finished-only: a draft is a no-op.
    draft_id = await _export(client)
    await client.post(f"/plans/{draft_id}/archive", follow_redirects=False)
    assert (await _reload_plan(chain_db, draft_id)).status == "draft"


@respx.mock
async def test_plans_page_archived_panel_beneath_the_working_list(
    client, chain_db  # noqa: F811
):
    """#387 slice 5: the working list stays the plans page's default
    view and the archived records render BENEATH it — a closed-by-
    default disclosure replacing the show/hide toggle (the panel
    remembers its open/closed state through the plan-sections
    data-section rule, and keeps the working list's row shape so the
    record stays readable and selectable for Unarchive)."""
    await _login(client)
    archived_id = await _export(client)
    await client.post(f"/plans/{archived_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{archived_id}/complete", follow_redirects=False)
    plan = await _reload_plan(chain_db, archived_id)
    plan.status = "finished"
    plan.finished_at = plan.completed_at
    await chain_db.commit()
    await client.post(f"/plans/{archived_id}/archive", follow_redirects=False)
    assert (await _reload_plan(chain_db, archived_id)).status == "archived"
    # The working list's own row (plan 2's shape — the validation case
    # rests in sales; a draft reads the same here).
    working_id = await _export(client)

    html = (await client.get("/plans")).text

    # The panel: closed by default, keyed for the per-browser memory.
    panel = re.search(
        r'<details class="plan-section archived-plans" '
        r'data-section="plans-archived"( open)?>',
        html,
    )
    assert panel is not None and panel.group(1) is None
    assert "Archived plans" in html
    assert "1 record" in html
    assert "plan-sections.js" in html
    assert "Show archived" not in html

    # The working list stays the default view: its row renders in the
    # table ABOVE the panel, the archived record only inside it.
    panel_pos = html.index('data-section="plans-archived"')
    working_pos = html.index(f'href="/plans/{working_id}"')
    archived_pos = html.index(f'href="/plans/{archived_id}"')
    assert working_pos < panel_pos < archived_pos
    # The archived row keeps the working shape: the checkbox rides the
    # bulk form (Unarchive's path) and the record links out.
    assert f'name="plan_id" value="{archived_id}"' in html

    # Unarchive through the panel's own selection: the bulk action
    # still reaches the archived record.
    response = await client.post(
        "/plans/bulk",
        data={"plan_id": [str(archived_id)], "action": "unarchive"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert (await _reload_plan(chain_db, archived_id)).status == "finished"
    # Revived: back in the working list, the panel gone with its last
    # record.
    revived = (await client.get("/plans")).text
    assert 'data-section="plans-archived"' not in revived
    assert "No working plans" not in revived


@respx.mock
async def test_plans_list_sold_bar_for_post_build_rows(
    client, chain_db  # noqa: F811
):
    """#395 (owner direction 2026-12-17): the plans list's Progress
    column switches tracks with the lifecycle — post-build rows track
    the SELL-DOWN (units sold against the target, sold-out the 100%
    mark) on the same wallet-transactions join the Market tab's
    burn-down reads; tracking-era rows keep the build meter."""
    from datetime import timedelta as _td

    from app.db import utc_now
    from app.models import WalletTransaction

    await _login(client)
    selling_id = await _export(client)
    await client.post(f"/plans/{selling_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{selling_id}/complete", follow_redirects=False)
    assert (await _reload_plan(chain_db, selling_id)).status == "sales"
    # The campaign window: age the plan so the seeded sales fall
    # inside it (the burn-down's own rule).
    plan = await _reload_plan(chain_db, selling_id)
    plan.created_at = utc_now() - _td(days=1)
    await chain_db.commit()
    now = utc_now()
    chain_db.add_all(
        [
            WalletTransaction(
                owner_type="corporation",
                owner_id=98000001,
                division=1,
                transaction_id=7_500 + i,
                journal_ref_id=None,
                type_id=644,
                is_buy=False,
                quantity=2,
                unit_price=73_000_000.0,
                client_id=None,
                date=now - _td(hours=6 - i * 3),
            )
            for i in range(3)
        ]
    )
    await chain_db.commit()
    # The tracking-era row beside it.
    draft_id = await _export(client)

    html = (await client.get("/plans")).text

    # The selling row: the sold bar — 6 of 10 against the Typhoon ×10
    # target, the count beside it.
    assert ">6 / 10 sold</span>" in html
    # The draft row: the build meter — delivered against build nodes,
    # never the sold bar.
    assert ">0 / 4</span>" in html
    selling_pos = html.index(f'href="/plans/{selling_id}"')
    draft_pos = html.index(f'href="/plans/{draft_id}"')
    row_end = html.index("</tr>", selling_pos)
    assert "6 / 10 sold" in html[selling_pos:row_end]
    draft_end = html.index("</tr>", draft_pos)
    assert " sold</span>" not in html[draft_pos:draft_end]


@respx.mock
async def test_plans_list_sold_bar_counts_each_plans_own_campaign(
    client, chain_db  # noqa: F811
):
    """The plan-owned count (the 2026-12-17 fix): two archived
    campaigns of one type — a 50 exported after a 20 sold out — each
    read their OWN sales. The 20's window closes at the 50's export,
    so its bar reads 20 / 20, never the additive 70 / 20 the whole-
    type window produced; the 50's own window reads 50 / 50."""
    from datetime import timedelta as _td

    from app.db import utc_now
    from app.models import WalletTransaction

    await _login(client)

    async def _export_qty(qty: int) -> int:
        response = await client.post(
            "/plans",
            data={"target": 644, "qty": qty, "src": "office:8000"},
            follow_redirects=False,
        )
        assert response.status_code == 303
        return int(response.headers["location"].rsplit("/", 1)[1].split("?")[0])

    now = utc_now()

    def _sale(transaction_id: int, quantity: int, date) -> WalletTransaction:
        return WalletTransaction(
            owner_type="corporation",
            owner_id=98000001,
            division=1,
            transaction_id=transaction_id,
            journal_ref_id=None,
            type_id=644,
            is_buy=False,
            quantity=quantity,
            unit_price=73_000_000.0,
            client_id=None,
            date=date,
        )

    # The 20-target campaign: exported ten days back, its twenty sold
    # inside its own window, archived.
    twenty_id = await _export_qty(20)
    await client.post(f"/plans/{twenty_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{twenty_id}/complete", follow_redirects=False)
    twenty = await _reload_plan(chain_db, twenty_id)
    twenty.created_at = now - _td(days=10)
    twenty.completed_at = now - _td(days=9)
    twenty.finished_at = now - _td(days=2)
    twenty.status = "finished"
    await chain_db.commit()
    await client.post(f"/plans/{twenty_id}/archive", follow_redirects=False)
    assert (await _reload_plan(chain_db, twenty_id)).status == "archived"
    chain_db.add_all(
        [
            _sale(8_001, 4, now - _td(days=8, hours=12)),
            _sale(8_002, 6, now - _td(days=8, hours=6)),
            _sale(8_003, 10, now - _td(days=8)),
        ]
    )
    await chain_db.commit()

    # The 50-target campaign: exported five days back — after the 20's
    # sales — its fifty sold inside its own window, archived.
    fifty_id = await _export_qty(50)
    await client.post(f"/plans/{fifty_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{fifty_id}/complete", follow_redirects=False)
    fifty = await _reload_plan(chain_db, fifty_id)
    fifty.created_at = now - _td(days=5)
    fifty.completed_at = now - _td(days=4)
    fifty.finished_at = now - _td(days=1)
    fifty.status = "finished"
    await chain_db.commit()
    await client.post(f"/plans/{fifty_id}/archive", follow_redirects=False)
    assert (await _reload_plan(chain_db, fifty_id)).status == "archived"
    chain_db.add_all(
        [
            _sale(8_004, 20, now - _td(days=3)),
            _sale(8_005, 30, now - _td(days=1, hours=6)),
        ]
    )
    await chain_db.commit()

    html = (await client.get("/plans")).text

    # Each archived row reads its own campaign — the additive whole-
    # type total (70 / 20) renders nowhere.
    assert ">20 / 20 sold</span>" in html
    assert ">50 / 50 sold</span>" in html
    assert "70 / 20 sold" not in html
    # Row-scoped: the 20's row carries 20 / 20, the 50's row 50 / 50.
    twenty_pos = html.index(f'href="/plans/{twenty_id}"')
    fifty_pos = html.index(f'href="/plans/{fifty_id}"')
    assert "20 / 20 sold" in html[twenty_pos : html.index("</tr>", twenty_pos)]
    assert "50 / 50 sold" in html[fifty_pos : html.index("</tr>", fifty_pos)]


@respx.mock
async def test_abandon_from_sales_releases_the_ledger(client, chain_db):  # noqa: F811
    """#387's abandon-from-sales: the sell-down escape releases a
    POPULATED ledger — the tags free for re-tagging with the P&L
    totals pinned on the record, the job claims drop. Finished plans
    refuse the abandon entirely (once finished, only archive)."""
    from app.models import WalletEntryTag, WalletJournal
    from app.wallet import tag_entry

    await _login(client)
    plan_id = await _export(client)
    await client.post(f"/plans/{plan_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{plan_id}/complete", follow_redirects=False)
    assert (await _reload_plan(chain_db, plan_id)).status == "sales"

    entry = WalletJournal(
        owner_type="corporation",
        owner_id=98000001,
        division=1,
        entry_id=700_001,
        date=datetime(2026, 12, 16, 12, 0, 0),
        ref_type="contract_price_payment_corp",
        description="Contract",
        reason=None,
        amount=250_000_000.0,
        balance=0.0,
        context_id=None,
        first_party_id=98000001,
        second_party_id=None,
    )
    chain_db.add(entry)
    await chain_db.commit()
    await tag_entry(
        chain_db, 98000001, division=1, entry_id=entry.entry_id, plan_id=plan_id
    )
    await chain_db.commit()

    response = await client.post(f"/plans/{plan_id}/abandon", follow_redirects=False)
    assert response.status_code == 303
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.status == "abandoned"
    # The snapshot pinned; the tags released.
    assert plan.abandoned_pnl_json
    assert json.loads(plan.abandoned_pnl_json)["tagged_revenue_total"] == 250_000_000.0
    tags = (
        (
            await chain_db.execute(
                select(WalletEntryTag).where(WalletEntryTag.plan_id == plan_id)
            )
        )
        .scalars()
        .all()
    )
    assert tags == []

    # Finished refuses: the plan sold out; only archive remains.
    plan.status = "finished"
    await chain_db.commit()
    await client.post(f"/plans/{plan_id}/abandon", follow_redirects=False)
    assert (await _reload_plan(chain_db, plan_id)).status == "finished"


@respx.mock
def _section(html: str, section_id: str) -> str:
    """One tab panel's markup, sliced from the full page — the panels
    all stay in the DOM (the collapsible-sections rule), so tab-level
    assertions need their own slice."""
    start = html.index(f'id="{section_id}"')
    start = html.rindex("<section", 0, start)
    return html[start : html.index("</section>", start)]


@respx.mock
async def test_sales_plan_detail_reads_money_forward(client, chain_db):  # noqa: F811
    """#387 slices 2-3: a sales plan's detail leads with the money —
    the Market tab loads by default (first in the strip), the realized
    ledger and the sell-down presence render before the estimate story
    (which recedes behind a closed details), the tracking-era Wave
    installs tab is gone, the wave bar reads delivered (the green
    realized track), and the summary row carries the net realized
    beside the estimate."""
    from app.db import utc_now
    from app.models import CorpMarketOrder

    await _login(client)
    plan_id = await _export(client)
    await client.post(f"/plans/{plan_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{plan_id}/complete", follow_redirects=False)
    assert (await _reload_plan(chain_db, plan_id)).status == "sales"
    # A live listing so the presence block carries its listed half.
    chain_db.add(
        CorpMarketOrder(
            owner_type="corporation",
            owner_id=98000001,
            order_id=8_800,
            region_id=10000002,
            type_id=644,
            location_id=60003760,
            is_buy_order=False,
            price=73_900_000.0,
            volume_remain=10,
            volume_total=10,
            min_volume=1,
            escrow=None,
            range="station",
            issued=utc_now(),
            duration=90,
            issued_by=1234,
            wallet_division=1,
        )
    )
    await chain_db.commit()

    html = (await client.get(f"/plans/{plan_id}")).text

    # The loading default is the Market panel: visible, the chain
    # hidden behind it.
    market = _section(html, "plan-tab-market")
    assert 'id="plan-tab-market"' in market and "hidden" not in market.split("\n")[0]
    chain = _section(html, "plan-tab-chain")
    assert "hidden" in chain.split("\n")[0]
    # The strip: Market first, the chain link carries its explicit tab
    # param (it is no longer the default), no installs tab.
    strip_start = html.index('<nav class="plan-tabs"')
    strip = html[strip_start : html.index("</nav>", strip_start)]
    assert strip.index(">Market</a>") < strip.index(">Reverse chain</a>")
    assert f'href="/plans/{plan_id}?tab=chain"' in strip
    assert ">Wave installs</a>" not in strip
    # The money-forward order: ledger and presence lead, the estimate
    # story recedes behind a closed details after them.
    assert market.index('id="realized-ledger"') < market.index(
        'id="market-presence"'
    )
    assert market.index('id="market-presence"') < market.index(
        'class="plan-section estimate-story"'
    )
    # The uniform panel look (owner direction 2026-12-17): the phase
    # panels' card styling, white headers included.
    assert '<details class="plan-section estimate-story"' in market
    assert "Build-vs-buy verdicts" in market  # the estimate story stays readable
    # The tracking-era install surfaces never render.
    assert "wave-installs" not in html
    # The realized bar: the green whole-track read, no live chip.
    assert 'class="wave-bar realized"' in html
    assert "Wave progress — delivered" in html
    assert 'class="chip-button wave-live"' not in html
    # The summary row carries the realized P&L tile beside the
    # estimate.
    assert "Net realized" in html
    # The tracking-era chain gating recedes (no instruction line, no
    # gating spans on the frozen record).
    assert "Purchase⇄Build chips amend nodes in place" not in chain
    assert "node-gating" not in chain


@respx.mock
async def test_post_build_tab_state_survives_action_redirects(client, chain_db):  # noqa: F811
    """The per-plan loading default (#387 slice 3): the chain tab on a
    sales plan is an EXPLICIT view — a notification dismissed from it
    lands back on it, never on the Market default; dismissed from the
    default, the redirect carries no param (absence-means-default
    keeps working with a different default)."""
    from sqlalchemy import select as _select

    from app.models import BuildPlanNotification

    await _login(client)
    plan_id = await _export(client)
    await client.post(f"/plans/{plan_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{plan_id}/complete", follow_redirects=False)
    (notice,) = (
        (
            await chain_db.execute(
                _select(BuildPlanNotification).where(
                    BuildPlanNotification.plan_id == plan_id,
                    BuildPlanNotification.kind == "complete",
                )
            )
        )
        .scalars()
        .all()
    )
    # A second unread notice to dismiss from the default view.
    chain_db.add(
        BuildPlanNotification(
            plan_id=plan_id,
            kind="sold_out",
            wave_index=0,
            payload_json='{"target": "Typhoon", "units": 10, "sold": 10,'
            ' "proceeds": 700000000.0}',
        )
    )
    await chain_db.commit()
    (notice2,) = (
        (
            await chain_db.execute(
                _select(BuildPlanNotification).where(
                    BuildPlanNotification.plan_id == plan_id,
                    BuildPlanNotification.kind == "sold_out",
                )
            )
        )
        .scalars()
        .all()
    )

    # Dismissed while viewing the chain tab explicitly: back to chain.
    response = await client.post(
        f"/plans/{plan_id}/notifications/{notice.id}/read",
        data={"tab": "chain"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/plans/{plan_id}?tab=chain"

    # Dismissed from the default (the Market tab): the bare detail —
    # no param, the Market panel loads.
    response = await client.post(
        f"/plans/{plan_id}/notifications/{notice2.id}/read",
        data={"tab": "market"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/plans/{plan_id}"
    html = (await client.get(f"/plans/{plan_id}")).text
    assert "hidden" not in _section(html, "plan-tab-market").split("\n")[0]


@respx.mock
async def test_the_market_panel_names_the_break_even(client, chain_db):  # noqa: F811
    """#567 (the owner's definition, refining #565's tile): what the
    output can LIST FOR, at the station the campaign lists at, so the
    build pays for itself with zero profit or loss once the station's
    observed taxes are paid — the per-item floor sell rate. The basis
    is the LEDGER's (install + tagged/inferred expenses, the raw
    materials imputing at the ask walk); the taxes are the wallet's
    own observed record (the sale levy + the listing levy), never
    CCP's formulas."""
    from datetime import datetime as _dt
    from datetime import timedelta as _td

    from app.db import utc_now
    from app.models import SyncHub, WalletJournal
    from app.presence import plan_break_even_floor
    from app.templates import format_isk_compact
    from app.wallet import realized_ledger
    from tests.test_market_presence import _listing, _sale

    await _login(client)
    plan_id = await _export(client, bmkt=await _forge_hub_id(chain_db))
    chain_db.add_all(
        [
            MarketOrder(
                order_id=401, region_id=10000002, type_id=TRITANIUM,
                system_id=30000142, location_id=60003760,
                is_buy_order=False, price=2.5, volume_remain=10_000_000,
                volume_total=10_000_000, min_volume=1, range="region",
                issued=_dt(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=402, region_id=10000002, type_id=TRITANIUM,
                system_id=30000142, location_id=60003760,
                is_buy_order=False, price=2.7, volume_remain=500_000_000,
                volume_total=500_000_000, min_volume=1, range="region",
                issued=_dt(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=403, region_id=10000002, type_id=CPG,
                system_id=30000142, location_id=60003760,
                is_buy_order=False, price=100.0, volume_remain=10_000,
                volume_total=10_000, min_volume=1, range="region",
                issued=_dt(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=404, region_id=10000002, type_id=CARBIDE,
                system_id=30000142, location_id=60003760,
                is_buy_order=False, price=20.0, volume_remain=1_000_000,
                volume_total=1_000_000, min_volume=1, range="region",
                issued=_dt(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=405, region_id=10000002, type_id=FUEL,
                system_id=30000142, location_id=60003760,
                is_buy_order=False, price=2.0, volume_remain=1_000_000,
                volume_total=1_000_000, min_volume=1, range="region",
                issued=_dt(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=406, region_id=10000002, type_id=ICE,
                system_id=30000142, location_id=60003760,
                is_buy_order=False, price=0.5, volume_remain=1_000_000,
                volume_total=1_000_000, min_volume=1, range="region",
                issued=_dt(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=407, region_id=10000002, type_id=644,
                system_id=30000142, location_id=60003760,
                is_buy_order=False, price=240_000_000, volume_remain=100,
                volume_total=100, min_volume=1, range="region",
                issued=_dt(2026, 12, 1), duration=90,
            ),
        ]
    )
    # The listing station: a structure market with OBSERVED drag — a
    # located sale (10M proceeds) with its 5% tax pair, and an order
    # (11M value) with its 1% placement-fee pair.
    structure_id = 1022167642188
    hub = SyncHub(
        kind="structure",
        name="Test Structure Market",
        region_id=None,
        location_id=structure_id,
        enabled=True,
        is_seed=False,
    )
    chain_db.add(hub)
    await chain_db.flush()
    plan = await chain_db.get(BuildPlan, plan_id)
    plan.market_json = json.dumps({"id": hub.id, "kind": "structure"})
    sale_date = utc_now() - _td(days=1)
    issue_date = utc_now() - _td(days=2)
    sale = _sale(644, 10, 1_000_000.0, sale_date)
    sale.location_id = structure_id

    def _entry(entry_id, ref_type: str, amount: float, date):
        return WalletJournal(
            owner_type="corporation",
            owner_id=98000001,
            division=1,
            entry_id=entry_id,
            date=date,
            ref_type=ref_type,
            description="fee",
            reason=None,
            amount=amount,
            balance=0.0,
            context_id=None,
            first_party_id=98000001,
            second_party_id=None,
        )

    chain_db.add_all(
        [
            sale,
            _entry(710_001, "transaction_tax", -500_000.0, sale_date),
            _listing(
                7105,
                price=1_100_000.0,
                volume_remain=10,
                volume_total=10,
                location_id=structure_id,
                issued=issue_date,
            ),
            _entry(710_002, "brokers_fee", -77_000.0, issue_date),
            _entry(710_003, "market_provider_tax", -33_000.0, issue_date),
        ]
    )
    await chain_db.commit()

    page = await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    assert page.status_code == 200
    assert "Break-even per Typhoon at Test Structure Market" in page.text
    assert (
        "the station's observed drag 6% (sale 5% + listing 1%) included"
        in page.text
    )
    assert "selling below this loses, above earns" in page.text

    # The value: the ledger's basis — install (the pinned estimate;
    # nothing claimed yet) + expenses (the raw rows' ask-walk
    # imputation) — over the plan's units, grossed for the observed
    # drag. Read from the same composition the panel runs.
    nodes = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan_id)
            )
        )
        .scalars()
        .all()
    )
    ledger = await realized_ledger(chain_db, plan, list(nodes))
    floor = await plan_break_even_floor(chain_db, plan, ledger)
    assert floor["drag"] == pytest.approx(0.06)
    assert floor["install_basis"] == pytest.approx(ledger["install_estimated"])
    assert floor["expense_basis"] == pytest.approx(
        ledger["expense_total"]
    )
    assert floor["break_even_per"] == pytest.approx(
        (floor["install_basis"] + floor["expense_basis"])
        / plan.units
        / (1 - 0.06)
    )
    assert format_isk_compact(floor["break_even_per"]) in page.text

    # A region listing (no located observations) reads the NET floor,
    # the degrade named — never a guessed tax rate.
    plan.market_json = json.dumps(
        {"id": 1, "kind": "region", "name": "The Forge", "region_id": 10000002}
    )
    await chain_db.commit()
    page = await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    assert "before the station's taxes (none observed there yet)" in page.text


@respx.mock
async def test_sales_plan_renders_the_realization_projection(client, chain_db):  # noqa: F811
    """#387 slice 4 (owner direction 2026-12-17): the sell-down's
    forward readout — the potential realized gain at full
    sell-through, the wallet-basis cost recovery, and the rate-based
    break-even and full-realization timelines — renders on the Market
    tab (the loading default), and the summary row's P&L tile carries
    the potential. Finished plans render no projection: the net is
    the campaign's verdict."""
    from datetime import timedelta as _td

    from app.db import utc_now
    from app.models import WalletTransaction

    await _login(client)
    plan_id = await _export(client)
    await client.post(f"/plans/{plan_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{plan_id}/complete", follow_redirects=False)
    assert (await _reload_plan(chain_db, plan_id)).status == "sales"
    # The campaign window: sales only count from the plan's export —
    # age the plan a day so the seeded sales fall inside it.
    plan = await _reload_plan(chain_db, plan_id)
    plan.created_at = utc_now() - _td(days=1)
    await chain_db.commit()
    # Ten Typhoons sold for the 73M average — the campaign's own
    # price basis and rate.
    now = utc_now()
    chain_db.add_all(
        [
            WalletTransaction(
                owner_type="corporation",
                owner_id=98000001,
                division=1,
                transaction_id=7_400 + i,
                journal_ref_id=None,
                type_id=644,
                is_buy=False,
                quantity=5,
                unit_price=73_000_000.0,
                client_id=None,
                date=now - _td(hours=12 - i * 3),
            )
            for i in range(2)
        ]
    )
    # A tagged expense gives the recovery curve its cost-basis
    # reference (the second background).
    from app.models import WalletJournal
    from app.wallet import tag_entry

    expense = WalletJournal(
        owner_type="corporation",
        owner_id=98000001,
        division=1,
        entry_id=710_000,
        date=now - _td(hours=10),
        ref_type="contract_price_payment_corp",
        description="Contract",
        reason="Multibuy materials",
        amount=-10_000_000.0,
        balance=0.0,
        context_id=None,
        first_party_id=98000001,
        second_party_id=None,
    )
    chain_db.add(expense)
    await chain_db.flush()
    await tag_entry(
        chain_db, 98000001, division=1, entry_id=expense.entry_id, plan_id=plan_id
    )
    await chain_db.commit()

    html = (await client.get(f"/plans/{plan_id}")).text

    assert 'id="realization-projection"' in html
    assert "Realization projection" in html
    # The potential: the full sell-through at the realized average
    # minus the tagged cost basis.
    assert "Potential realized gain" in html
    assert "720.00 M" in html
    assert "Cost recovery" in html
    assert "Break even" in html
    assert "passed" in html  # the wallet's sales cover the basis
    assert "Fully realized" in html
    # The summary tile carries the potential beside the net.
    assert "of +720.00 M" in html
    # The projection names its basis (the tagging bridge).
    assert "TAGGED revenue" in html
    # The over-time backgrounds (#387 slice 4): the sold tile and the
    # cost-recovery tile carry the burn-down curves behind their
    # instantaneous values — solid history, the dashed projection,
    # the fixed 100% reference.
    assert html.count('class="stat stat-chart"') == 2
    assert html.count('class="stat-bg"') == 2
    assert html.count('preserveAspectRatio="none"') == 2

    # The likely-related marking: an offered entry whose transaction
    # sells the plan's target inside the window carries the badge.
    from app.models import WalletDivision, WalletJournal

    chain_db.add(
        WalletDivision(
            owner_type="corporation",
            owner_id=98000001,
            division=1,
            name=None,
            reconcile=True,
            baseline_at=None,
        )
    )
    chain_db.add(
        WalletJournal(
            owner_type="corporation",
            owner_id=98000001,
            division=1,
            entry_id=710_001,
            date=now - _td(hours=9),
            ref_type="market_transaction",
            description="Market transaction",
            reason=None,
            amount=5 * 73_000_000.0,
            balance=0.0,
            context_id=None,
            first_party_id=98000001,
            second_party_id=None,
        )
    )
    await chain_db.commit()
    html = (await client.get(f"/plans/{plan_id}")).text
    assert "1 likely this plan's sales" in html
    assert ">likely related</span>" in html
    assert 'class="likely"' in html

    # Finished: no projection — the net realized is the verdict.
    plan = await _reload_plan(chain_db, plan_id)
    plan.status = "finished"
    plan.finished_at = plan.completed_at
    await chain_db.commit()
    html = (await client.get(f"/plans/{plan_id}")).text
    assert 'id="realization-projection"' not in html
    assert "of +720.00 M" not in html


@respx.mock
async def test_the_detail_glyps_the_preferred_next_state(client, chain_db):  # noqa: F811
    """The owner's 2026-12-16 workflow redesign, #387's chain: the
    detail shows the current state (the badges) and ONE dynamic glyph
    for the preferred NEXT workflow action, changing in place down the
    state machine — ▶ activates a draft, ✓ completes an active plan
    (into sales), ✓ finishes a sales plan (#518: sold out stays
    automatic, the manual close-out is the escape hatch the
    attribution needs), ⇲ archives a finished one, archived shows none
    (revival lives in the plans list's bulk bar). The word buttons are
    gone from every state; the refresh glyph and the plan-shaping
    glyphs stay."""
    await _login(client)
    plan_id = await _export(client)

    # Draft: ▶ — the activate action, no words anywhere in the row.
    html = (await client.get(f"/plans/{plan_id}")).text
    assert f'action="/plans/{plan_id}/activate"' in html
    assert 'class="icon-button next"' in html
    assert ">▶</button>" in html
    assert 'aria-label="Activate"' in html
    for word in (">Activate<", ">Deactivate<", ">Refresh<", ">Abandon<",
                 ">Archive<", ">Unarchive<"):
        assert word not in html
    # The refresh glyph stays (the soak workflow's one click).
    assert 'aria-label="Refresh"' in html
    assert ">↻</button>" in html

    # Active: ✓ — the complete action, dialog-confirmed.
    await client.post(f"/plans/{plan_id}/activate", follow_redirects=False)
    html = (await client.get(f"/plans/{plan_id}")).text
    assert f'action="/plans/{plan_id}/complete"' in html
    assert ">✓</button>" in html
    assert f'action="/plans/{plan_id}/activate"' not in html

    # Sales: ✓ — the manual finish (#518, the plan-7 find): sold out
    # still finishes automatically, but the attribution reads only
    # market transactions, so the escape hatch is the preferred next
    # action.
    await client.post(f"/plans/{plan_id}/complete", follow_redirects=False)
    html = (await client.get(f"/plans/{plan_id}")).text
    assert f'action="/plans/{plan_id}/finish"' in html
    assert 'class="icon-button next"' in html
    assert ">✓</button>" in html
    assert 'aria-label="Finish the sell-down"' in html
    assert f'action="/plans/{plan_id}/archive"' not in html

    # Finished: ⇲ — the archive action, direct (reversible).
    plan = await _reload_plan(chain_db, plan_id)
    plan.status = "finished"
    plan.finished_at = plan.completed_at
    await chain_db.commit()
    html = (await client.get(f"/plans/{plan_id}")).text
    assert f'action="/plans/{plan_id}/archive"' in html
    assert ">⇲</button>" in html
    assert 'aria-label="Archive"' in html
    assert f'action="/plans/{plan_id}/complete"' not in html

    # Archived: no workflow glyph — the record renders, the list owns
    # the revival.
    await client.post(f"/plans/{plan_id}/archive", follow_redirects=False)
    html = (await client.get(f"/plans/{plan_id}")).text
    assert 'class="icon-button next"' not in html
    assert ">⇲</button>" not in html


@respx.mock
async def test_bulk_complete_archive_round_trip(client, chain_db):  # noqa: F811
    """The bulk bar's Complete applies to active plans only (the
    lifecycle pass included — the notification fires), Archive to the
    finished result, Unarchive back; every other state in the
    selection is untouched."""
    from app.models import BuildPlanNotification

    await _login(client)
    first_id = await _export(client)
    second_id = await _export(client)
    abandoned_id = await _export(client)
    sales_id = await _export(client)
    await client.post(f"/plans/{first_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{abandoned_id}/abandon", follow_redirects=False)
    await client.post(f"/plans/{sales_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{sales_id}/complete", follow_redirects=False)

    response = await client.post(
        "/plans/bulk",
        data={
            "plan_id": [
                str(first_id), str(abandoned_id), str(sales_id), "999999"
            ],
            "action": "complete",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert (await _reload_plan(chain_db, first_id)).status == "sales"
    assert (await _reload_plan(chain_db, abandoned_id)).status == "abandoned"
    assert (await _reload_plan(chain_db, sales_id)).status == "sales"
    assert (await _reload_plan(chain_db, second_id)).status == "draft"
    notifications = (
        (
            await chain_db.execute(
                select(BuildPlanNotification).where(
                    BuildPlanNotification.plan_id == first_id,
                    BuildPlanNotification.kind == "complete",
                )
            )
        )
        .scalars()
        .all()
    )
    assert len(notifications) == 1

    # Archive applies to the finished plans only — the sales plans in
    # the same selection are untouched.
    first = await _reload_plan(chain_db, first_id)
    first.status = "finished"
    first.finished_at = first.completed_at
    await chain_db.commit()
    await client.post(
        "/plans/bulk",
        data={"plan_id": [str(first_id), str(second_id), str(sales_id)],
              "action": "archive"},
        follow_redirects=False,
    )
    assert (await _reload_plan(chain_db, first_id)).status == "archived"
    assert (await _reload_plan(chain_db, second_id)).status == "draft"
    assert (await _reload_plan(chain_db, sales_id)).status == "sales"

    # Unarchive brings it back to finished.
    await client.post(
        "/plans/bulk",
        data={"plan_id": [str(first_id)], "action": "unarchive"},
        follow_redirects=False,
    )
    assert (await _reload_plan(chain_db, first_id)).status == "finished"


def test_format_isk_compact():
    """The stat-tile ISK form: exact below 10k, then K/M/B/T units —
    every compact render stays under the tiles' 130px minimum content
    width (measured: full format wraps from ~100k up)."""
    from app.templates import format_isk_compact

    assert format_isk_compact(None) == "—"
    assert format_isk_compact(9_876.54) == "9,876.54 Ƶ"
    assert format_isk_compact(9_999.99) == "9,999.99 Ƶ"
    assert format_isk_compact(10_000) == "10.00 K Ƶ"
    assert format_isk_compact(960_471.87) == "960.47 K Ƶ"
    assert format_isk_compact(10_000_000) == "10.00 M Ƶ"
    assert format_isk_compact(1_234_567_890) == "1.23 B Ƶ"
    assert format_isk_compact(1_234_567_890_123) == "1.23 T Ƶ"


@respx.mock
async def test_owned_container_claim_lifecycle(client, chain_db):  # noqa: F811
    """Issue #212 slice 2: the exclusive container claim end to end —
    pinned at export, displayed on the detail, greyed out (but shown)
    for future plans, excluded from their default measurement, guarded
    against double-claims, kept visible to the owning plan's Re-run,
    released on completion, and renamed in-game without breaking the
    association (the item id is the identity, the name display-only)."""
    from app.esi.assets import OWNER_CORPORATION

    # One named corp container holding Tritanium in the office hangar.
    chain_db.add_all(
        [
            UniverseGroup(group_id=649, name="Cargo Container"),
            UniverseType(type_id=24, name="Station Container", group_id=649),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9200,
                type_id=24,
                quantity=1,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=True,
            ),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9202,
                type_id=34,
                quantity=250_000,
                location_id=9200,
                location_flag="Unlocked",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=False,
            ),
            AssetName(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9200,
                name="__typhoon build",
            ),
        ]
    )
    await chain_db.commit()
    await _login(client)

    # Export with the claim: pinned, and the detail names the home.
    response = await client.post(
        "/plans",
        data={
            "target": "644", "qty": "10",
            "src": "container:9200", "home": "container:9200",
            "name": "Typhoon build",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1].split("?")[0])
    plan = (
        await chain_db.execute(select(BuildPlan).where(BuildPlan.id == plan_id))
    ).scalar_one()
    # The legacy single-ref claim snapshots as the plan-wide map
    # (issue #244): the id under every claim kind — invention's own
    # claim kind joined the set (#236), claimed here even though the
    # fixture registers no invention facility (an unpinned kind's
    # claim is inert, the #244 rule).
    assert json.loads(plan.owned_containers_json) == {
        "manufacturing": 9200,
        "reactions": 9200,
        "invention": 9200,
    }
    assert "home=container%3A9200" in plan.source_query  # Re-run carries it
    detail = await client.get(f"/plans/{plan_id}")
    assert detail.status_code == 200
    # The plan-wide claim renders one badge per pinned, claimed kind —
    # invention claims but pins no facility here, so no inv badge.
    assert "Home mfg: __typhoon build" in detail.text
    assert "Home rxn: __typhoon build" in detail.text
    assert "Home inv" not in detail.text
    # The multibuy dialog's staging note names each facility kind's
    # claimed container (issue #244: the plan-wide legacy claim homes
    # the pinned kinds, and both pins render — the fixture's Azbel and
    # Tatara defaults).
    assert (
        "Stage the purchase per facility: <b>__typhoon build</b>"
        " (mfg — Amamake - Test Azbel) · <b>__typhoon build</b>"
        " (rxn — Amamake - Test Tatara)" in detail.text
    )

    # A fresh planning session: the container is displayed but greyed
    # out and unselectable, annotated with the owning plan's name, and
    # no Exclusive chip renders (nothing unclaimed is in play). The
    # default measurement excludes it — the gap reads the office's
    # 2M, not the container's 250k.
    planner = await client.get("/planner", params={"target": 644, "qty": 10})
    assert planner.status_code == 200
    assert 'value="container:9200" disabled' in planner.text
    assert "owned by Typhoon build" in planner.text
    assert 'class="badge home"' not in planner.text  # no claim of this session's own
    plan_page = await client.get(
        "/planner/plan",
        params=[("target", 644), ("qty", 10), ("src", "office:8000")],
    )
    assert plan_page.status_code == 200
    # The office pinned (issue #225's default measures nothing): the
    # fixture's 2M is loose office stock and the container's 250k is
    # its own bucket — the office alone reads the loose 2M (measuring
    # the claimed container instead: 66,332,789).
    assert "short 66,582,845" in plan_page.text

    # A hand-crafted double-claim degrades to no claim, never pins.
    second = await client.post(
        "/plans",
        data={
            "target": "644", "qty": "10",
            "src": "container:9200", "home": "container:9200",
        },
        follow_redirects=False,
    )
    assert second.status_code == 303
    second_id = int(second.headers["location"].rsplit("/", 1)[1].split("?")[0])
    second_plan = (
        await chain_db.execute(select(BuildPlan).where(BuildPlan.id == second_id))
    ).scalar_one()
    assert second_plan.owned_containers_json is None

    # An unknown container ref degrades the same way.
    third = await client.post(
        "/plans",
        data={"target": "644", "qty": "10", "home": "container:999999"},
        follow_redirects=False,
    )
    assert third.status_code == 303
    third_id = int(third.headers["location"].rsplit("/", 1)[1].split("?")[0])
    third_plan = (
        await chain_db.execute(select(BuildPlan).where(BuildPlan.id == third_id))
    ).scalar_one()
    assert third_plan.owned_containers_json is None

    # The owning plan's Re-run keeps its own claim selectable and the
    # chip selected (the fork's origin is excluded from the claims).
    # The plan's own src rides the Re-run (source_query carries it).
    rerun = await client.get(
        "/planner",
        params=[
            ("target", 644), ("qty", 10),
            ("src", "container:9200"),
            ("home", "container:9200"), ("from_plan", plan_id),
        ],
    )
    assert rerun.status_code == 200
    assert 'value="container:9200" checked' in rerun.text
    assert 'value="container:9200" disabled' not in rerun.text
    assert '<a class="badge home"' in rerun.text

    # The rename workflow (while the claim is live): a new synced name
    # changes the label, never the association (the claim stays pinned
    # to the item id).
    name_row = (
        await chain_db.execute(select(AssetName).where(AssetName.item_id == 9200))
    ).scalar_one()
    name_row.name = "__renamed home"
    await chain_db.commit()
    renamed = await client.get(f"/plans/{plan_id}")
    assert renamed.status_code == 200
    assert "Home mfg: __renamed home" in renamed.text
    assert "Home rxn: __renamed home" in renamed.text

    # The complete action releases the claim: the container returns to
    # the pool (selectable, chip offering the claim to the next plan).
    plan.status = "sales"
    await chain_db.commit()
    released = await client.get("/planner", params={"target": 644, "qty": 10})
    assert released.status_code == 200
    # Selectable again (nothing pre-checked under issue #225's default —
    # selectability is the release, and the per-kind radios offer the
    # claim).
    assert 'value="container:9200" disabled' not in released.text
    assert (
        '<input type="radio" name="home-manufacturing" value="container:9200"'
        in released.text
    )
    assert (
        '<input type="radio" name="home-reactions" value="container:9200"'
        in released.text
    )
    # The sales plan's view drops the claim chips (owner direction
    # 2026-12-15: released containers never read as live associations).
    completed_detail = await client.get(f"/plans/{plan_id}")
    assert "Home mfg:" not in completed_detail.text
    assert "Stage the purchase per facility" not in completed_detail.text


@respx.mock
async def test_per_facility_home_claims(client, chain_db):  # noqa: F811
    """Issue #244 slice 1: the staging-home claims generalize per
    facility kind — repeatable `home=<kind>:container:<item id>` refs
    snapshot as the per-facility map, serialize back as per-kind params
    (only the plan-wide claim every kind agrees on stays the legacy
    single ref), grey out each claimed container for other plans, and
    degrade per entry (a taken or unknown container drops alone, the
    rest hold). The pre-per-facility surfaces read the single
    plan-wide home only — a split claim shows no Home badge."""
    from app.esi.assets import OWNER_CORPORATION

    # Three corp containers in the office hangar (the always-list rule
    # lists them empty), two named.
    chain_db.add_all(
        [
            UniverseGroup(group_id=649, name="Cargo Container"),
            UniverseType(type_id=24, name="Station Container", group_id=649),
            *(
                Asset(
                    owner_type=OWNER_CORPORATION,
                    owner_id=98000001,
                    item_id=item_id,
                    type_id=24,
                    quantity=1,
                    location_id=8000,
                    location_flag="CorpSAG1",
                    location_type="item",
                    parent_location_id=8000,
                    is_blueprint_copy=False,
                    is_singleton=True,
                )
                for item_id in (9200, 9201, 9202)
            ),
            AssetName(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9200,
                name="__mfg home",
            ),
            AssetName(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9201,
                name="__rxn home",
            ),
        ]
    )
    await chain_db.commit()
    await _login(client)

    # Export with a split claim: one container per facility kind. The
    # repeatable `home` fields go as explicit urlencoded content —
    # this httpx builds a sync stream for list-of-tuples `data` on an
    # async client.
    response = await client.post(
        "/plans",
        content=(
            "target=644&qty=10"
            "&home=manufacturing%3Acontainer%3A9200"
            "&home=reactions%3Acontainer%3A9201"
            "&name=Typhoon split"
        ),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1].split("?")[0])
    plan = (
        await chain_db.execute(select(BuildPlan).where(BuildPlan.id == plan_id))
    ).scalar_one()
    assert json.loads(plan.owned_containers_json) == {
        "manufacturing": 9200,
        "reactions": 9201,
    }
    # The split claim serializes as per-kind params (Re-run replays it).
    assert "home=manufacturing%3Acontainer%3A9200" in plan.source_query
    assert "home=reactions%3Acontainer%3A9201" in plan.source_query
    assert "home=container%3A" not in plan.source_query
    # Each facility kind carries its own badge (issue #244 slice 4)
    # and its own tracked-container naming (slice 3).
    detail = await client.get(f"/plans/{plan_id}")
    assert detail.status_code == 200
    assert "Home mfg: __mfg home" in detail.text
    assert "Home rxn: __rxn home" in detail.text
    assert (
        "Stage the purchase per facility: <b>__mfg home</b>"
        " (mfg — Amamake - Test Azbel) · <b>__rxn home</b>"
        " (rxn — Amamake - Test Tatara)" in detail.text
    )

    # Both containers grey out for the next plan, annotated with the
    # owning plan's name; the third stays selectable.
    planner = await client.get("/planner", params={"target": 644, "qty": 10})
    assert planner.status_code == 200
    assert "owned by Typhoon split" in planner.text
    assert 'value="container:9200" disabled' in planner.text
    assert 'value="container:9201" disabled' in planner.text
    assert 'value="container:9202" disabled' not in planner.text

    # Per-entry degradation: a claim mixing one taken container with
    # one free container keeps only the free entry — never a
    # double-claim, never a dropped plan.
    second = await client.post(
        "/plans",
        content=(
            "target=644&qty=10"
            "&home=manufacturing%3Acontainer%3A9200"
            "&home=reactions%3Acontainer%3A9202"
        ),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert second.status_code == 303
    second_id = int(second.headers["location"].rsplit("/", 1)[1].split("?")[0])
    second_plan = (
        await chain_db.execute(select(BuildPlan).where(BuildPlan.id == second_id))
    ).scalar_one()
    assert json.loads(second_plan.owned_containers_json) == {"reactions": 9202}
    # The surviving entry alone serializes.
    assert "home=reactions%3Acontainer%3A9202" in second_plan.source_query
    assert "home=manufacturing%3Acontainer%3A9200" not in second_plan.source_query


@respx.mock
async def test_invention_claims_its_own_home_kind(client, chain_db):  # noqa: F811
    """Issue #236: invention is its own home-claim kind. A
    `home=invention:container:<id>` ref snapshots as its own per-kind
    claim, the plan pins the invention facility (a Sotiyo registered
    for invention), and the detail renders the inv badge — the setup
    surfaces read the invention claim instead of riding
    manufacturing's home. Copying keeps riding manufacturing's (no
    copying claim ask exists)."""
    from app.esi.assets import OWNER_CORPORATION

    chain_db.add_all(
        [
            UniverseGroup(group_id=649, name="Cargo Container"),
            UniverseType(type_id=24, name="Station Container", group_id=649),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9300,
                type_id=24,
                quantity=1,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=True,
            ),
            AssetName(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9300,
                name="__inv home",
            ),
        ]
    )
    # The invention facility: a Sotiyo default registration, so the
    # plan's invention pin is real (#236's resolution chain reads it).
    sotiyo = Structure(
        name="Amamake - Test Sotiyo",
        structure_type="sotiyo",
        system_id=30002510,
        system_name="Amamake",
        security_class="low",
    )
    chain_db.add(sotiyo)
    await chain_db.flush()
    chain_db.add(
        StructureRegistration(
            structure_id=sotiyo.id,
            activity="invention",
            is_default=True,
        )
    )
    await chain_db.commit()
    await _login(client)

    response = await client.post(
        "/plans",
        content=(
            "target=644&qty=10"
            "&home=invention%3Acontainer%3A9300"
            "&name=Typhoon inv claim"
        ),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1].split("?")[0])
    plan = (
        await chain_db.execute(select(BuildPlan).where(BuildPlan.id == plan_id))
    ).scalar_one()
    # The invention claim snapshots alone (its own kind, #236) and the
    # invention facility pin lands in facilities_json with it.
    assert json.loads(plan.owned_containers_json) == {"invention": 9300}
    facilities = json.loads(plan.facilities_json)
    assert facilities["invention"]["structure_name"] == "Amamake - Test Sotiyo"
    assert "home=invention%3Acontainer%3A9300" in plan.source_query

    # The detail renders the inv badge and the staging line names the
    # invention claim's container at the Sotiyo.
    detail = await client.get(f"/plans/{plan_id}")
    assert detail.status_code == 200
    assert "Home inv: __inv home" in detail.text
    assert (
        "Stage the purchase per facility: <b>__inv home</b>"
        " (inv — Amamake - Test Sotiyo)" in detail.text
    )

    # The claimed container greys out for the next planning session.
    planner = await client.get("/planner", params={"target": 644, "qty": 10})
    assert planner.status_code == 200
    assert 'value="container:9300" disabled' in planner.text


@respx.mock
async def test_materials_tab_routes_per_facility(client, chain_db):  # noqa: F811
    """Issue #244 slice 3: the Raw materials tab routes — each
    acquisition row carries the pinned facilities its type stages at
    (Tritanium feeds BOTH the fuel-block manufacturing and the carbide
    reaction; the ice product feeds manufacturing only), and the intro
    plus the multibuy note name each facility's claimed home."""
    from app.esi.assets import OWNER_CORPORATION
    from app.plans import type_facility_routes

    # Two named containers, one per facility kind.
    chain_db.add_all(
        [
            UniverseGroup(group_id=649, name="Cargo Container"),
            UniverseType(type_id=24, name="Station Container", group_id=649),
            *(
                Asset(
                    owner_type=OWNER_CORPORATION,
                    owner_id=98000001,
                    item_id=item_id,
                    type_id=24,
                    quantity=1,
                    location_id=8000,
                    location_flag="CorpSAG1",
                    location_type="item",
                    parent_location_id=8000,
                    is_blueprint_copy=False,
                    is_singleton=True,
                )
                for item_id in (9200, 9201)
            ),
            AssetName(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9200,
                name="__mfg home",
            ),
            AssetName(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9201,
                name="__rxn home",
            ),
        ]
    )
    await chain_db.commit()
    await _login(client)

    # Export with a per-facility claim: the fixture pins manufacturing
    # at the Test Azbel and reactions at the Test Tatara (both kinds'
    # defaults). No src selection: everything reads short, so the
    # gaps-only default keeps every row visible.
    response = await client.post(
        "/plans",
        content=(
            "target=644&qty=10"
            "&home=manufacturing%3Acontainer%3A9200"
            "&home=reactions%3Acontainer%3A9201"
        ),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1].split("?")[0])

    # The routing derivation (render-time, from the snapshot's demands
    # and activities): Tritanium consumed at both activities; the ice
    # product only by the fuel block's manufacturing.
    nodes = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan_id)
            )
        )
        .scalars()
        .all()
    )
    routes = type_facility_routes(nodes)
    assert routes[34] == {"manufacturing", "reactions"}
    assert routes[4102] == {"manufacturing"}

    detail = await client.get(f"/plans/{plan_id}")
    assert detail.status_code == 200
    # The both-facilities row carries both structures' chips, in kind
    # order; the manufacturing-only row carries the Azbel alone. The
    # chips live in the row's Stages-at column (the placement directive,
    # owner direction 2026-12-14) — scoped to the whole row.
    i = detail.text.index('alt="">Tritanium')
    trit_row = detail.text[i : detail.text.index("</tr>", i)]
    assert "Amamake - Test Azbel" in trit_row
    assert "Amamake - Test Tatara" in trit_row
    i = detail.text.index('alt="">Test Ice Product')
    ice_row = detail.text[i : detail.text.index("</tr>", i)]
    assert "Amamake - Test Azbel" in ice_row
    assert "Amamake - Test Tatara" not in ice_row
    # The intro names each facility's tracked container; so does the
    # multibuy note.
    assert (
        "Materials stage per facility: mfg → <b>__mfg home</b>"
        " at Amamake - Test Azbel · rxn → <b>__rxn home</b>"
        " at Amamake - Test Tatara — each facility's materials track"
        " in its claimed container." in detail.text
    )
    assert (
        "Stage the purchase per facility: <b>__mfg home</b>"
        " (mfg — Amamake - Test Azbel) · <b>__rxn home</b>"
        " (rxn — Amamake - Test Tatara) — each facility's materials"
        " measure in its claimed container." in detail.text
    )


@respx.mock
async def test_setup_sheets_read_each_pools_home(client, chain_db):  # noqa: F811
    """Issue #244 slice 4, the setup sheets: each tile's input/output
    expectation reads ITS slot pool's claimed home — the fuel block's
    manufacturing tile expects the mfg home's full path, the carbide
    reaction tile the rxn home's — never one plan-wide container."""
    from app.esi.assets import OWNER_CORPORATION
    from app.models import BuildPlanAssignment

    # The where-from QOL test's named-station world, with one
    # container per hangar division so the walked paths disambiguate.
    chain_db.add_all(
        [
            UniverseLocation(location_id=8000, kind="station", name="Test Station"),
            UniverseGroup(group_id=649, name="Cargo Container"),
            UniverseType(type_id=24, name="Station Container", group_id=649),
            *(
                Asset(
                    owner_type=OWNER_CORPORATION,
                    owner_id=98000001,
                    item_id=item_id,
                    type_id=24,
                    quantity=1,
                    location_id=8000,
                    location_flag=flag,
                    location_type="item",
                    parent_location_id=8000,
                    is_blueprint_copy=False,
                    is_singleton=True,
                )
                for item_id, flag in ((9200, "CorpSAG1"), (9300, "CorpSAG2"))
            ),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9202,
                type_id=34,
                quantity=250_000,
                location_id=9200,
                location_flag="Unlocked",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=False,
            ),
            AssetName(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9200,
                name="__mfg home",
            ),
            AssetName(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9300,
                name="__rxn home",
            ),
        ]
    )
    await chain_db.commit()
    await _login(client)

    # The carbide reaction gates on level 5 (the gate the pool fails
    # by default) — the main holds it so the reaction node waves.
    from sqlalchemy import text as sql_text

    await chain_db.execute(
        sql_text(
            "UPDATE skills SET trained_skill_level = 5, active_skill_level = 5"
            " WHERE owner_type = 'character' AND owner_id = 1234"
            " AND skill_id = 22242"
        )
    )
    await chain_db.commit()

    # Export with a split claim: each facility kind homes its own
    # container, both counted as sources.
    response = await client.post(
        "/plans",
        content=(
            "target=644&qty=10"
            "&src=container%3A9200&src=container%3A9300"
            "&home=manufacturing%3Acontainer%3A9200"
            "&home=reactions%3Acontainer%3A9300"
        ),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1].split("?")[0])

    # One assignment per node so both pools' tiles wave.
    plan = (
        await chain_db.execute(select(BuildPlan).where(BuildPlan.id == plan_id))
    ).scalar_one()
    participant = json.loads(plan.participants_json)[0]["character_id"]
    for type_id in (FUEL, CARBIDE):
        node = await _reload_node(chain_db, plan_id, type_id)
        chain_db.add(
            BuildPlanAssignment(
                plan_id=plan_id,
                node_id=node.id,
                character_id=participant,
                jobs=1,
                runs=node.runs,
                run_sizes_json=json.dumps([node.runs]),
            )
        )
    await chain_db.commit()

    waves = await client.get(f"/plans/{plan_id}", params={"tab": "waves"})
    assert waves.status_code == 200
    text = waves.text
    assert 'class="slot-setup"' in text
    # Each pool's tiles read their own home's full path — the right
    # pairings render, the crossed pairings never. (The reaction tile
    # carries its home on both ends: reactions consume inputs.)
    assert (
        'class="setup-label">output</span>Test Station · Div 1 · __mfg home'
        in text
    )
    # The carbide reaction installs in a later wave than the pager's
    # current page (wave 1 of 6 holds the fuel block's tiles) — fetch
    # the next pages for the reaction tile's sheet.
    later_pages = []
    for number in (2, 3):
        later_pages.append(
            (
                await client.get(
                    f"/plans/{plan_id}", params={"tab": "waves", "wave": number}
                )
            ).text
        )
    later = "".join(later_pages)
    assert (
        'class="setup-label">output</span>Test Station · Div 2 · __rxn home'
        in later
    )
    assert (
        'class="setup-label">input</span>Test Station · Div 2 · __rxn home'
        in later
    )
    assert "output</span>Test Station · Div 2 · __mfg home" not in text
    assert "output</span>Test Station · Div 1 · __rxn home" not in text


# --- Plan refresh (the soak workflow's one click) --------------------------------------


CORP_ASSETS_URL = "https://esi.test/latest/corporations/98000001/assets/"
CORP_NAMES_URL = "https://esi.test/latest/corporations/98000001/assets/names/"
CORP_BLUEPRINTS_URL = "https://esi.test/latest/corporations/98000001/blueprints/"
CORP_JOBS_URL = "https://esi.test/latest/corporations/98000001/industry/jobs/"
ROLES_URL = "https://esi.test/latest/characters/1234/roles/"

# The corp-sync grant the refresh needs: the roles gate plus the
# assets kind (the narrowing means the other kinds' scopes never trip).
REFRESH_GRANT = [
    "publicData",
    "esi-characters.read_corporation_roles.v1",
    "esi-assets.read_corporation_assets.v1",
]


async def _login_with_corp_grant(client):
    """The plans-routes _login with the corporation grant in the token
    (the refresh's corp asset sync gates on it)."""
    respx.post(SSO_TOKEN_URL).respond(
        json=token_response(access_token=make_access_token(scopes=REFRESH_GRANT))
    )
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


def _corp_asset(item_id: int, type_id: int, quantity: int, flag: str) -> dict:
    """One ESI corp-asset row in the fixture's office shape: everything
    hangs off the item-typed office container id (8000) that is never
    an asset row — the marker (OfficeFolder) and the hangar contents
    (CorpSAG1) alike."""
    return {
        "item_id": item_id,
        "type_id": type_id,
        "quantity": quantity,
        "location_id": 8000,
        "location_type": "item",
        "location_flag": flag,
        "is_singleton": type_id == 27,
    }


@respx.mock
async def test_plan_refresh_requires_auth(client):
    response = await client.post("/plans/1/refresh", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


@respx.mock
async def test_plan_refresh_unknown_plan(client, chain_db):  # noqa: F811
    await _login(client)
    response = await client.post("/plans/999/refresh", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/plans"


@respx.mock
async def test_plan_refresh_syncs_assets_and_remeasures(app, client, chain_db):  # noqa: F811
    """The soak workflow's one click (issue #216's verification loop):
    POST refresh forces the corporation's ASSET sync — the assets kind
    ALONE, never the blueprints/jobs/wallets kinds — and re-measures
    the plan, so materials moved into a source in-game show up without
    waiting for the background tick. The viewed tab rides the form and
    the redirect (the land-where-you-acted rule)."""
    # The office's station pre-resolved so the sync's best-effort
    # location pass never needs HTTP.
    chain_db.add(
        UniverseLocation(location_id=8000, kind="station", name="Test Station")
    )
    await chain_db.commit()
    await _login_with_corp_grant(client)
    plan_id = await _export(client)

    # The button renders on the draft detail.
    detail = await client.get(f"/plans/{plan_id}")
    assert detail.status_code == 200
    assert f'action="/plans/{plan_id}/refresh"' in detail.text

    # The exported measurement: the fixture office's partial Tritanium.
    material = (
        await chain_db.execute(
            select(BuildPlanMaterial).where(
                BuildPlanMaterial.plan_id == plan_id,
                BuildPlanMaterial.type_id == TRITANIUM,
            )
        )
    ).scalar_one()
    assert material.available_qty == 2_000_000

    # The corp world moves in-game: the office now holds covering
    # Tritanium (the ETag-cached re-sync ESI's contract allows).
    roles = respx.get(ROLES_URL).respond(json={"roles": ["Director"]})
    assets = respx.get(CORP_ASSETS_URL).respond(
        json=[
            _corp_asset(9100, 27, 1, "OfficeFolder"),
            _corp_asset(9104, 34, 70_000_000, "CorpSAG1"),
        ],
        headers={"X-Pages": "1"},
    )
    respx.post(CORP_NAMES_URL).respond(json=[])
    blueprints = respx.get(CORP_BLUEPRINTS_URL).respond(
        json=[], headers={"X-Pages": "1"}
    )
    jobs = respx.get(CORP_JOBS_URL).respond(json=[], headers={"X-Pages": "1"})
    # Universe metadata for the payload's types (the names pass's
    # renamable classification).
    respx.get("https://esi.test/latest/universe/types/34/").respond(
        json={"name": "Tritanium", "volume": 0.01, "group_id": 18}
    )
    respx.get("https://esi.test/latest/universe/types/27/").respond(
        json={"name": "Office", "volume": None, "group_id": 25}
    )
    respx.get("https://esi.test/latest/universe/groups/18/").respond(
        json={"name": "Mineral", "category_id": 4}
    )
    respx.get("https://esi.test/latest/universe/groups/25/").respond(
        json={"name": "Station Offices", "category_id": 66}
    )
    respx.get("https://esi.test/latest/universe/categories/4/").respond(
        json={"name": "Material"}
    )
    respx.get("https://esi.test/latest/universe/categories/66/").respond(
        json={"name": "Station"}
    )

    response = await client.post(
        f"/plans/{plan_id}/refresh",
        data={"tab": "materials"},
        follow_redirects=False,
    )
    # #330's background contract: the redirect returns immediately
    # with the churn param — the sync had not run yet (the survival
    # proof) — and the overlay's final reload threads the outcome.
    assert response.status_code == 303
    assert response.headers["location"] == (
        f"/plans/{plan_id}?tab=materials&syncing=1"
    )
    assert roles.call_count == 0  # the request never touched ESI
    assert assets.call_count == 0

    await asyncio.gather(*app.state.sync_tasks)
    app.state.sync_tasks.clear()

    assert roles.call_count == 1
    assert assets.call_count == 1
    # The narrowing: the assets kind alone — blueprints, jobs, and
    # wallets stay on their own cadence.
    assert blueprints.call_count == 0
    assert jobs.call_count == 0

    # The overlay's final reload: the outcome rides app.state, carried
    # into the reload's query — the detail renders the one-shot
    # notice (the sync time and the ESI-lag caveat) exactly as the
    # inline contract did.
    assert app.state.sync_outcome == "ok"
    assert app.state.sync_outcome_carry is True
    followed = await client.get(
        f"/plans/{plan_id}?tab=materials&sync=ok&syncing=1"
    )
    assert followed.status_code == 200
    assert "Syncing — the world is being refreshed" in followed.text
    followed = await client.get(f"/plans/{plan_id}?tab=materials&sync=ok")
    assert "Corporation asset and blueprint sync ran" in followed.text
    assert "ESI's data can lag in-game moves" in followed.text
    # A clean sync leaves no persistent header issue.
    assert "corp assets:" not in followed.text

    # The re-measure read the synced world: Tritanium now covered.
    await chain_db.refresh(material)
    assert material.available_qty == 70_000_000


@respx.mock
async def test_plan_refresh_skips_abandoned(client, chain_db):  # noqa: F811
    """An abandoned plan has nothing left to measure — the refresh is a
    plain redirect and never touches ESI."""
    await _login(client)
    plan_id = await _export(client)
    await client.post(f"/plans/{plan_id}/abandon")
    assets = respx.get(CORP_ASSETS_URL).respond(json=[], headers={"X-Pages": "1"})

    response = await client.post(f"/plans/{plan_id}/refresh", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"] == f"/plans/{plan_id}"
    assert assets.call_count == 0


@respx.mock
async def test_plan_refresh_failure_notice(app, client, chain_db):  # noqa: F811
    """A sync that cannot run must never read the same as a successful
    one: the role gate failing becomes the pass's outcome, the
    overlay's final reload carries it, and the detail names the
    reason (the meters still re-measure the world as last synced)."""
    await _login_with_corp_grant(client)
    plan_id = await _export(client)
    respx.get(ROLES_URL).respond(json={"roles": []})  # not a Director
    assets = respx.get(CORP_ASSETS_URL).respond(json=[], headers={"X-Pages": "1"})

    response = await client.post(
        f"/plans/{plan_id}/refresh", data={"tab": "materials"}, follow_redirects=False
    )

    assert response.status_code == 303
    assert "syncing=1" in response.headers["location"]
    assert "sync=" not in response.headers["location"]
    await asyncio.gather(*app.state.sync_tasks)
    app.state.sync_tasks.clear()
    assert assets.call_count == 0  # the gate never reached the kind
    assert app.state.sync_outcome == "no-roles"
    followed = await client.get(
        f"/plans/{plan_id}?tab=materials&sync=no-roles"
    )
    assert followed.status_code == 200
    assert "Corporation asset and blueprint sync did not run" in followed.text
    assert "the main holds no Director/CEO role" in followed.text


@respx.mock
async def test_detail_marks_persistent_corp_sync_failure(client, chain_db):  # noqa: F811
    """A persistently-failed corporation sync shows on the header stamp
    (independent of any refresh click), and the one-shot notice ignores
    garbage `sync` values — stale or hand-built links render nothing."""
    from app.db import utc_now
    from app.models import AssetSync

    await _login(client)
    plan_id = await _export(client)
    chain_db.add(
        AssetSync(
            owner_type="corporation",
            owner_id=98000001,
            status="reauth",
            detail="refresh token dead",
            synced_at=utc_now(),
        )
    )
    await chain_db.commit()

    detail = await client.get(f"/plans/{plan_id}")
    assert detail.status_code == 200
    assert "corp assets: the main character needs re-authing" in detail.text
    assert "sync failed" not in detail.text  # no one-shot notice without a click

    stale = await client.get(f"/plans/{plan_id}", params={"sync": "garbage"})
    assert stale.status_code == 200
    assert "Corporation asset sync" not in stale.text


@respx.mock
async def test_abandon_releases_the_container_claim(client, chain_db):  # noqa: F811
    """Issue #212's release rule, the ABANDON path (the owner's
    2026-12-08 verification ask, against the plan-16 soak flow):
    abandoning a plan that holds the exclusive container claim frees
    the container back to the shared pool — selectable again,
    unannotated, and back in other plans' default measurement."""
    from app.esi.assets import OWNER_CORPORATION

    # The claim lifecycle test's container world: a named corp container
    # holding Tritanium in the office hangar.
    chain_db.add_all(
        [
            UniverseGroup(group_id=649, name="Cargo Container"),
            UniverseType(type_id=24, name="Station Container", group_id=649),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9200,
                type_id=24,
                quantity=1,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=True,
            ),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9202,
                type_id=34,
                quantity=250_000,
                location_id=9200,
                location_flag="Unlocked",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=False,
            ),
            AssetName(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9200,
                name="__release check",
            ),
        ]
    )
    await chain_db.commit()
    await _login(client)

    response = await client.post(
        "/plans",
        data={
            "target": "644", "qty": "10",
            "src": "container:9200", "home": "container:9200",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1].split("?")[0])

    # The claim holds: greyed out and annotated for other plans.
    planner = await client.get("/planner", params={"target": 644, "qty": 10})
    assert 'value="container:9200" disabled' in planner.text

    # Abandon (the real route) releases it.
    await client.post(f"/plans/{plan_id}/abandon")
    released = await client.get("/planner", params={"target": 644, "qty": 10})
    assert 'value="container:9200" disabled' not in released.text
    assert "owned by" not in released.text
    assert 'value="container:9200"' in released.text  # listed and selectable


@respx.mock
async def test_detail_shows_where_inputs_and_blueprints_come_from(
    client, chain_db  # noqa: F811
):
    """The where-from QOL (the owner's 2026-12-08 ask): the detail
    names the counted material sources — the materials intro, each
    material row's per-source stock, and the wave installs overview
    beside the output expectation — and the chain nodes' blueprint
    badges carry where the selected blueprint is stored."""
    from app.esi.assets import OWNER_CORPORATION
    from app.models import BuildPlanAssignment

    # The claim lifecycle test's container world, with the locations
    # named so the labels resolve (the blueprint station included —
    # the fixture's BPOs sit at 60003743).
    chain_db.add_all(
        [
            UniverseLocation(location_id=8000, kind="station", name="Test Station"),
            UniverseLocation(
                location_id=60003743, kind="station", name="Amamake Prime"
            ),
            UniverseGroup(group_id=649, name="Cargo Container"),
            UniverseType(type_id=24, name="Station Container", group_id=649),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9200,
                type_id=24,
                quantity=1,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=True,
            ),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9202,
                type_id=34,
                quantity=250_000,
                location_id=9200,
                location_flag="Unlocked",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=False,
            ),
            AssetName(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9200,
                name="__qol home",
            ),
        ]
    )
    await chain_db.commit()
    await _login(client)
    response = await client.post(
        "/plans",
        data={
            "target": "644", "qty": "10",
            "src": "container:9200", "home": "container:9200",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1].split("?")[0])

    # One assignment so the wave surfaces render (the fuel node's
    # build, on the first pinned participant).
    fuel = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(
                    BuildPlanNode.plan_id == plan_id, BuildPlanNode.type_id == FUEL
                )
            )
        )
        .scalar_one()
    )
    plan = (
        await chain_db.execute(select(BuildPlan).where(BuildPlan.id == plan_id))
    ).scalar_one()
    # #434 (the live run's stale-pin find), #436's per-family
    # extension: the materials intro names the modeled billing factors
    # — the registered pins the bills computed with, so a drifted rig
    # reads at a glance. The pin patches in place as a NEW-SHAPE pin
    # (the sotiyo with the owner's verified fit: the ship rig covers
    # the Typhoon, the Thukker covers the CPG — and the fuel block,
    # which classifies to no family, reads its no-covering-rig state
    # by name); the tatara's reactor rig bills composite reactions.
    facilities = json.loads(plan.facilities_json)
    security = {"high": 1.0, "low": 1.9, "null": 2.1}
    thukker_security = {"high": 0.1, "low": 1.9, "null": 0.1}
    facilities["manufacturing"] = {
        **{k: v for k, v in facilities.get("manufacturing", {}).items()
           if k != "rigs"},
        "structure_type": "sotiyo",
        "security_class": "low",
        "rigs": [
            {
                "type_id": 37180,
                "name": "Standup XL-Set Ship Manufacturing Efficiency I",
                "family": "ship", "size": "XL", "tier": "t1",
                "faction": False, "me_base": 2.0, "te_base": 20.0,
                "calibration": 100, "security": security,
            },
            {
                "type_id": 45548,
                "name": "Standup XL-Set Thukker Structure and Component"
                        " Manufacturing Efficiency",
                "family": "structure-component", "size": "XL", "tier": "t1",
                "faction": True, "me_base": 2.0, "te_base": 20.0,
                "calibration": 100, "security": thukker_security,
            },
        ],
    }
    facilities["reactions"] = {
        **{k: v for k, v in facilities.get("reactions", {}).items()
           if k != "rigs"},
        "structure_type": "tatara",
        "security_class": "low",
        "rigs": [
            {
                "type_id": 46496,
                "name": "Standup L-Set Reactor Efficiency I",
                "family": "reactor", "size": "L", "tier": "t1",
                "faction": False, "me_base": 2.0, "te_base": 20.0,
                "calibration": 100,
                "security": {"low": 1.0, "null": 1.1},
            }
        ],
    }
    plan.facilities_json = json.dumps(facilities)
    participant = json.loads(plan.participants_json)[0]["character_id"]
    chain_db.add(
        BuildPlanAssignment(
            plan_id=plan_id,
            node_id=fuel.id,
            character_id=participant,
            jobs=1,
            runs=fuel.runs,
            run_sizes_json=json.dumps([fuel.runs]),
        )
    )
    await chain_db.commit()

    detail = await client.get(f"/plans/{plan_id}")
    assert detail.status_code == 200
    text = detail.text

    # The materials intro names the counted source as a chip (kind tag
    # + label, the full path on hover); each material row carries its
    # per-source stock as a stacked path line.
    assert 'class="source-chip"' in text
    assert 'class="kind-tag container"' in text
    assert 'title="Test Station · Div 1 · __qol home — container:9200"' in text
    assert "__qol home · Test Station" in text
    assert "250,000 Test Station · Div 1 · __qol home" in text
    # #434/#436: the billing factors read beside the requirement —
    # the registered pins, frozen at export, PER FAMILY: the sotiyo's
    # ship rig (−3.8% lowsec) and the Thukker (mapped t1, the same
    # −3.8%) cover the chain's ships and capital components, the
    # fuel block classifies to no family and reads its no-rig state,
    # and the tatara's reactor rig bills the composite reactions at
    # ×1.0 lowsec.
    assert (
        "Bills assume mfg at sotiyo ×0.99 hull"
        " · capital components −3.8% (Standup XL-Set Thukker Structure and"
        " Component Manufacturing Efficiency, lowsec)"
        " · ships −3.8% (Standup XL-Set Ship Manufacturing Efficiency I,"
        " lowsec)"
        " · other nodes no rig"
        " · rxn at tatara ×1.00 hull"
        " · composite reactions −2.0% (Standup L-Set Reactor Efficiency I,"
        " lowsec)"
        " — the registered pins, frozen at export" in re.sub(r"\s+", " ", text)
    )
    # The wave installs overview names where the inputs stage from as
    # chips, beside the output expectation the cards carry.
    assert "Inputs stage from:" in text
    # The blueprint badges carry where the selected blueprint is
    # stored (the fuel BPO at the named station).
    assert "Amamake Prime" in text

    # The wave install tiles carry the setup sheet (the plan-display
    # design session): the selected blueprint's live location path and
    # the claimed home container as the input/output expectation.
    waves = await client.get(f"/plans/{plan_id}", params={"tab": "waves"})
    assert waves.status_code == 200
    wave_text = waves.text
    assert 'class="slot-setup"' in wave_text
    # The fuel BPO sits at Amamake Prime in division 2 (its row's flag).
    assert 'class="setup-label">stored at</span>Amamake Prime · Div 2' in wave_text
    # The claimed home container's full path is the input and output
    # expectation on every manufacturing tile.
    assert (
        'class="setup-label">input</span>Test Station · Div 1 · __qol home'
        in wave_text
    )
    assert (
        'class="setup-label">output</span>Test Station · Div 1 · __qol home'
        in wave_text
    )


# --- The Ore panel (#188's M3) -------------------------------------------------

# The Forge (the seeded, enabled hub — panels price at the plan's buy
# hub, which defaults to it).
ORE_REGION = 10000002

# The ore world over the planner slice — live-probed shapes, the route
# surface kept minimal: one Simple-family ore priced deep at The Forge
# and one Complex-family rival priced dear, so min_cost provably picks
# the Veldspar while the Complex family's chip still rates and counts.
ORE_WORLD = {
    "sde_invCategories": [(25, "Asteroid")],
    "sde_invGroups": [
        (462, "Veldspar", 25),
        (461, "Spodumain", 25),
    ],
    "sde_invTypes": [
        (62516, "Compressed Veldspar", 0.001, 0.001, 462, 1, None),
        (62572, "Compressed Spodumain", 0.16, 0.16, 461, 1, None),
        # The family chips name the skills (type_names resolves them);
        # the shared reprocessing skills and Science for the training
        # readout's names.
        (60377, "Simple Ore Processing", 0.01, 0.01, 269, 1, None),
        (60380, "Complex Ore Processing", 0.01, 0.01, 269, 1, None),
        (3385, "Reprocessing", 0.01, 0.01, 269, 1, None),
        (3389, "Reprocessing Efficiency", 0.01, 0.01, 269, 1, None),
        (3402, "Science", 0.01, 0.01, 269, 1, None),
    ],
    "sde_invTypeMaterials": [
        (62516, 34, 400),
        (62572, 34, 48000),
        (62572, 37, 1000),
    ],
    "sde_dgmTypeAttributes": [
        (62516, 790, None, 60377.0),  # Simple Ore Processing
        (62572, 790, None, 60380.0),  # Complex Ore Processing
        # The training readout's facts: Simple Ore Processing's rank
        # (skillTimeConstant 275) and the Complex family's prerequisite
        # slots (live dogma shapes: 182/277 the first required-skill
        # ref/level pair, 183/278 the second).
        (60377, 275, None, 5.0),
        (60380, 182, None, 3389.0),
        (60380, 277, None, 5.0),
        (60380, 183, None, 3402.0),
        (60380, 278, None, 4.0),
    ],
}


async def _seed_reprocessing_rig(db, structure_id: int, type_id: int = 46634):
    """The fitted reprocessing rig's SDE rows (#436's fold-in): the
    M-Set Asteroid Ore Grading Processor II (46634) by default —
    dogma 717 = 0.53 (the +3% t2 yield), calibration 150, the
    reprocessing security modifiers ×1.0/×1.06/×1.12. The rig ROW is
    the caller's (this seeds only what the decode reads)."""
    await db.execute(
        text(
            "INSERT OR REPLACE INTO sde_invTypes VALUES"
            " (:t, :n, 0.01, 0.01, 999, 1, NULL)"
        ),
        {"t": type_id, "n": "Standup M-Set Asteroid Ore Grading Processor II"},
    )
    rows = [
        (type_id, 717, None, 0.53),
        (type_id, 1153, 150, None),
        (type_id, 2355, 1, None),
        (type_id, 2356, None, 1.06),
        (type_id, 2357, None, 1.12),
    ]
    marks = ", ".join(f"(:t, :a{i}, :i{i}, :f{i})" for i in range(len(rows)))
    params = {"t": type_id}
    for i, (_t, attribute, value_int, value_float) in enumerate(rows):
        params[f"a{i}"] = attribute
        params[f"i{i}"] = value_int
        params[f"f{i}"] = value_float
    await db.execute(
        text(f"INSERT OR REPLACE INTO sde_dgmTypeAttributes VALUES {marks}"),
        params,
    )
    await db.flush()


async def _seed_ore_world(db):
    """The ore catalog slice plus the refining facts the bill needs:
    the reprocessing sheet on BOTH pinned participants (Reprocessing 5,
    Simple-family 4 — Reprocessing Efficiency deliberately absent, so
    the default NPC context rates exactly 0.5 × 1.15 × 1.08 = 62.10%
    whoever the default refiner is; the roster's own order picks the
    first), and two sell books at The Forge."""
    for table, rows in ORE_WORLD.items():
        marks = ", ".join(f":c{i}" for i in range(len(rows[0])))
        await db.execute(
            text(f"INSERT INTO {table} VALUES ({marks})"),
            [{f"c{i}": value for i, value in enumerate(row)} for row in rows],
        )
    levels = [
        (3385, 5, 5000),
        (60377, 4, 4000),
    ]
    db.add_all(
        [
            skill
            for owner_id in (MAIN, CORP_MEMBER)
            for skill in (
                Skill(
                    owner_type=OWNER_CHARACTER,
                    owner_id=owner_id,
                    skill_id=skill_id,
                    trained_skill_level=level,
                    active_skill_level=level,
                    skillpoints_in_skill=points,
                )
                for skill_id, level, points in levels
            )
        ]
    )
    db.add_all(
        [
            MarketOrder(
                order_id=900001,
                region_id=ORE_REGION,
                type_id=62516,
                location_id=60003760,
                is_buy_order=False,
                price=10.0,
                volume_remain=40_000_000,
                volume_total=42_000_000,
                min_volume=1,
                range="region",
                issued=datetime(2026, 1, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=900002,
                region_id=ORE_REGION,
                type_id=62572,
                location_id=60003760,
                is_buy_order=False,
                price=2000.0,
                volume_remain=500_000,
                volume_total=600_000,
                min_volume=1,
                range="region",
                issued=datetime(2026, 1, 1),
                duration=90,
            ),
        ]
    )
    await db.commit()


@respx.mock
async def test_ore_panel_solves_and_exports(client, chain_db):  # noqa: F811
    """The Ore panel renders against a real ore catalogue and book:
    the family TABLE carrying the refiner's live levels and each
    family's rated yield (informational rows, the Refine checkbox the
    toggles — the 2026-12-09 review call retired the chip row), the
    needs table, the min_cost bill (the cheaper-per-Tritanium Veldspar,
    with its hub book beside the ask — plentiful before efficient is
    consequential in the pick), and — composed-by-default since the
    2026-12-10 follow-up — the ↗ plan export carrying the ore bill in
    place of the minerals, the standalone ⚒ hidden; the raw mode
    opt-in keeps the ⚒ as the OVERLAY ALONE (owner direction
    2026-12-09: a button, a dialog textarea, never a file — no route
    behind it), agreeing with the render."""
    await _login(client)
    await _seed_ore_world(chain_db)
    plan_id = await _export(client)
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    gap = trit.required_qty - trit.available_qty
    # The default context (NPC station, no rig/implant) at
    # Reprocessing 5 + Simple family 4 rates 0.5 × 1.15 × 1.08 = 62.1%
    # → 248 Tritanium per 100-unit batch.
    per_batch = 248
    batches = -(-gap // per_batch)
    units = batches * 100
    body = f"Compressed Veldspar\t{units}\n"

    html = (await client.get(f"/plans/{plan_id}", params={"tab": "ore"})).text
    assert 'id="plan-tab-ore"' in html
    # The tab href is the absence-means-default view — no ore params.
    assert f'href="/plans/{plan_id}?tab=ore"' in html
    # Composed mode is the DEFAULT (the 2026-12-10 follow-up): the ↗
    # carries the ore bill, the standalone ⚒ and its dialog hide, and
    # the export link serializes no orem (absence means composed).
    assert 'id="export-ore"' not in html
    assert 'id="ore-multibuy-dialog"' not in html
    assert "compressed-ore bill replacing its minerals" in html
    assert f'data-post-url="/plans/{plan_id}/ore"' in html
    assert f'href="/plans/{plan_id}/multibuy"' in html
    assert "Minerals in the buy export" in html  # the field label
    assert ">As compressed ore ▾</button>" in html
    assert "NPC station (50% base)" in html
    # The family table: informational rows with levels and rated
    # yields, the Refine checkbox as the include idiom — and no chip
    # row, no manual Rig selector (registry fact since the same
    # review round).
    assert "Simple Ore Processing" in html
    assert "Complex Ore Processing" in html
    assert "62.10%" in html
    assert 'class="fam-option" data-id="60377" data-href="/plans/' in html
    assert 'class="fam-option" data-id="60380"' in html
    assert '<td class="num">4</td>' in html
    assert '<th class="num">Effective yield</th>' in html
    assert 'data-activity="orer"' not in html
    # The Tritanium need resolves through the Veldspar bill.
    assert body in html
    assert "10.00" in html  # the Veldspar ask
    assert "40,000,000" in html  # the hub book's depth
    assert f"{units * 10.0:,.2f}" in html  # the line cost
    assert body in html  # the composed multibuy dialog, same as the bill

    # Raw mode is the opt-in: the ⚒ is the OVERLAY ALONE (owner
    # direction 2026-12-09) — a button, never a link, the ore dialog's
    # textarea carries the bill beside the plan export's raw list, and
    # there is no download route at all — 404, not a text/plain file.
    raw = (
        await client.get(f"/plans/{plan_id}", params={"tab": "ore", "orem": "raw"})
    ).text
    assert '<button type="button" class="icon-button export" id="export-ore"' in raw
    assert 'id="ore-multibuy-dialog"' in raw
    assert f'href="/plans/{plan_id}/multibuy?orem=raw"' in raw
    assert body in raw  # the ore dialog's textarea, same as the bill
    assert (await client.get(f"/plans/{plan_id}/ore/multibuy")).status_code == 404


@respx.mock
async def test_ore_panel_demotes_a_thin_book_pick(client, chain_db):  # noqa: F811
    """The tracked depth floor, end-to-end (the 2026-12-10 upgrade of
    plentiful-before-efficient from visible to consequential): the
    cheaper-per-Tritanium Veldspar draws a book the pick overdraws
    (1,000 listed) and demotes below the dearer Spodumain the hub can
    actually fill — the same 27600-per-batch successor the family
    exclusion hands the need to (`orex=1`: the class is excluded by
    default, and the Spod successor is a class member), the Spod
    line's hub column still telling the fill truth."""
    await _login(client)
    await _seed_ore_world(chain_db)
    await chain_db.execute(
        text(
            "UPDATE market_orders SET volume_remain = 1000,"
            " volume_total = 1200 WHERE order_id = 900001"
        )
    )
    await chain_db.commit()
    plan_id = await _export(client)
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    gap = trit.required_qty - trit.available_qty
    # Spodumain at the default context: Complex family untrained →
    # 0.5 × 1.15 = 57.50% → 27600 Tritanium per batch.
    units = -(-gap // 27600) * 100
    html = (
        await client.get(
            f"/plans/{plan_id}", params={"tab": "ore", "orex": "1"}
        )
    ).text
    assert f"Compressed Spodumain\t{units}\n" in html
    assert "Compressed Veldspar\t" not in html
    assert "500,000" in html  # the winning line's hub book depth


@respx.mock
async def test_ore_panel_refinery_context_rerates(client, chain_db):  # noqa: F811
    """A registry refinery pick re-rates the bill through the structure
    context — rig INCLUDED as a registry fact (the 2026-12-09 review
    round: registered refineries know their own rig; the manual Rig
    selector is gone): the Athanor (lowsec, curated T2 rig) reads
    (0.5+0.03) × 1.06 × 1.02 × 1.15 × 1.08 = 71.17% — the rig-gated
    security factor and hull bonus both in the chain, no rig param
    anywhere."""
    await _login(client)
    await _seed_ore_world(chain_db)
    athanor = Structure(
        name="Amamake - Test Athanor",
        structure_type="athanor",
        system_id=30002510,
        system_name="Amamake",
        security_class="low",
    )
    chain_db.add(athanor)
    await chain_db.flush()
    # #436's fold-in: the Athanor's T2 reprocessing rig is a FITTED
    # slot item (the M-Set Asteroid Ore Grading Processor II) — the
    # ore context derives its tier from the fit.
    await _seed_reprocessing_rig(chain_db, athanor.id)
    chain_db.add(
        StructureRig(
            structure_id=athanor.id, rig_type_id=46634, position=0
        )
    )
    # The Reprocessing Facility service module — without it the
    # structure is not a reprocessing facility at all (#436's
    # conservative gate) and drops out of the refinery list.
    chain_db.add(
        StructureService(
            structure_id=athanor.id, service_type_id=35899, position=0
        )
    )
    await chain_db.flush()
    plan_id = await _export(client)
    html = (
        await client.get(
            f"/plans/{plan_id}",
            params={"tab": "ore", "oref": athanor.id},
        )
    ).text
    assert "Amamake - Test Athanor" in html
    # The pick's label and the meta line carry the rig as fact.
    assert "(lowsec, T2 rig)" in html
    assert "t2 rig (base +3%)" in html
    assert "71.17%" in html
    # No manual Rig selector anywhere in the panel.
    assert 'data-activity="orer"' not in html


@respx.mock
async def test_ore_panel_family_checkbox_excludes(client, chain_db):  # noqa: F811
    """Excluding the Simple family reshapes the bill, not empties it:
    the still-allowed (untrained, dear) Complex family takes over the
    Tritanium need — the family table's Refine checkboxes steer the
    mix toward what the roster actually trains, and a still-included
    family's toggle URL carries only its own exclusion. The rare class
    is allowed explicitly (`orex=1`): the Spodumain successor is a
    class member, and the class is excluded by default since the
    2026-12-10 follow-up."""
    await _login(client)
    await _seed_ore_world(chain_db)
    plan_id = await _export(client)
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    gap = trit.required_qty - trit.available_qty
    # Spodumain at the same station context rates 0.5 × 1.15 × 1.00
    # (Complex family untrained) = 57.50% → 27600 Tritanium per batch.
    batches = -(-gap // 27600)
    units = batches * 100
    html = (
        await client.get(
            f"/plans/{plan_id}",
            params={"tab": "ore", "orexf": "60377", "orex": "1"},
        )
    ).text
    # The excluded row reads unchecked with its exclusion tagged; the
    # excluded Simple checkbox's restore target carries no exclusion
    # but keeps the rare-allowing state (toggling back clears orexf,
    # never orex), the still-included Complex checkbox's toggle adds
    # its own id beside the active one (urlencode splits the list:
    # 60377%2C60380).
    assert "— excluded" in html
    assert f"Compressed Spodumain\t{units}\n" in html
    assert "orexf=60377%2C60380" in html
    assert 'data-href="/plans/1?tab=ore&amp;orex=1"' in html
    # The export overlay follows the same view state (the dialog's
    # textarea is the bill at this context — the html assert above).


@respx.mock
async def test_ore_panel_unknown_params_degrade_to_defaults(client, chain_db):  # noqa: F811
    """Unknown or stale ore params read as the defaults — the
    parse_cost_basis rule: a stale `orer` (the retired rig param —
    registry rigs since the 2026-12-09 round), out-of-roster
    participants, unknown strategies, and non-numeric exclusions never
    error, they re-render the default context."""
    await _login(client)
    await _seed_ore_world(chain_db)
    plan_id = await _export(client)
    response = await client.get(
        f"/plans/{plan_id}",
        params={
            "tab": "ore",
            "orer": "bogus",
            "orep": "999999",
            "ores": "bogus",
            "orexf": "abc",
        },
    )
    assert response.status_code == 200
    assert "NPC station (50% base)" in response.text
    assert "Cheapest mix" in response.text
    assert "62.10%" in response.text


@respx.mock
async def test_ore_panel_default_refiner_is_most_trained(client, chain_db):  # noqa: F811
    """The 2026-12-10 owner direction: the default refiner is the
    roster's MOST-TRAINED REPROCESSOR — the character with the skills
    and the implant refines — not the first pinned participant. Test
    Pilot's Reprocessing Efficiency V breaks the seeded (5, absent)
    tie Corp Mate (the name-ordered pool's head, the previous default)
    holds, so the default render (no orep) names Test Pilot and rates
    at their sheet: 0.5 × 1.15 × 1.10 × 1.08 = 68.31%, 273 Tritanium
    per Veldspar batch. The refiner drop's default-id rides the same
    pick, so family-chip links serialize no orep —
    absence-means-default, and the default is whoever the ranking
    picks."""
    await _login(client)
    await _seed_ore_world(chain_db)
    chain_db.add(
        Skill(
            owner_type=OWNER_CHARACTER,
            owner_id=MAIN,
            skill_id=3389,
            trained_skill_level=5,
            active_skill_level=5,
            skillpoints_in_skill=5000,
        )
    )
    await chain_db.commit()
    plan_id = await _export(client)
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    gap = trit.required_qty - trit.available_qty
    per_batch = 273  # 400 × 68.31% floored
    units = -(-gap // per_batch) * 100

    html = (await client.get(f"/plans/{plan_id}", params={"tab": "ore"})).text
    assert "refining by <b>Test Pilot</b>" in html
    assert "refining by <b>Corp Mate</b>" not in html
    assert "68.31%" in html
    assert 'data-activity="orep" data-default-id="1234"' in html
    assert f"orep={MAIN}" not in html
    # The bill follows the default refiner's rated yields.
    assert f"Compressed Veldspar\t{units}\n" in html


@respx.mock
async def test_ore_panel_training_readout_beside_the_yield(client, chain_db):  # noqa: F811
    """The M13 pairing (the 2026-12-10 design call): the refining
    skills' next training steps render as a sub-table beside the
    family table's yield readout — every family's Processing skill
    plus the two shared reprocessing skills, at the chosen refiner's
    live sheet and SYNCED QUEUE. The fixture's default refiner (Corp
    Mate, the name-broken 5/0 tie) holds Reprocessing 5 / Simple 4:
    the Simple row reads its own yield pair (62.10% → 63.25%) with
    the queued step (level 5, 2026-12-20) and the rank-5 baseline
    time (~24.4 d); the untrained Complex family reads its 0 → 1 walk
    gated by the unheld shared-skill prerequisites; the shared
    Reprocessing Efficiency row reads the RELATIVE lift (+2.00% —
    multiplicative, exact for every family, never a sampled percent);
    maxed rows read held."""
    await _login(client)
    await _seed_ore_world(chain_db)
    # Corp Mate's queue already walks the Simple family to 5.
    chain_db.add(
        SkillQueue(
            character_id=CORP_MEMBER,
            skill_id=60377,
            finished_level=5,
            queue_position=0,
            start_date=None,
            finish_date=datetime(2026, 12, 20),
            level_start_sp=None,
            level_end_sp=None,
        )
    )
    await chain_db.commit()
    plan_id = await _export(client)

    html = (await client.get(f"/plans/{plan_id}", params={"tab": "ore"})).text
    # The sub-table names the refiner its queue read rides.
    assert (
        "Training — the refining skills' next steps for"
        " <b>Corp Mate</b>" in html
    )
    # The family rows, at their own Processing levels.
    assert '<td class="num">4 → 5</td>' in html
    assert "62.10% → 63.25%" in html
    assert "queued to 5 · 2026-12-20 · ~24.4 d" in html
    assert '<td class="num">0 → 1</td>' in html
    assert "57.50% → 58.65%" in html
    assert "requires Reprocessing Efficiency V · Science IV · ~0.0 d" in html
    # The shared skills: the exact relative lift, and the maxed read.
    assert "+2.00% · every family" in html
    assert '<td class="num">5 — max</td>' in html
    assert ">held</td>" in html


@respx.mock
async def test_ore_panel_default_refiner_falls_back_when_untrained(client, chain_db):  # noqa: F811
    """A roster where nobody trains reprocessing keeps the previous
    default: the FIRST PINNED participant — Corp Mate, the
    name-ordered pool's head — rating the honest 50.00% NPC-station
    base over their live (all-zero) sheet; a leftover trained sheet
    would rate 57.50%+, so the base itself proves the gate empty."""
    await _login(client)
    await _seed_ore_world(chain_db)
    await chain_db.execute(
        delete(Skill).where(Skill.skill_id.in_([3385, 60377]))
    )
    await chain_db.commit()
    plan_id = await _export(client)
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    gap = trit.required_qty - trit.available_qty
    per_batch = 200  # 400 × 50.00% — no skill term lifts the base
    units = -(-gap // per_batch) * 100

    html = (await client.get(f"/plans/{plan_id}", params={"tab": "ore"})).text
    assert "refining by <b>Corp Mate</b>" in html
    assert "57.50%" not in html
    assert "50.00%" in html
    assert f"Compressed Veldspar\t{units}\n" in html


@respx.mock
async def test_ore_panel_hides_when_no_mineral_gap(client, chain_db):  # noqa: F811
    """No mineral shortfall means no Ore anything: the tab hides (the
    conditional-panels rule), the ⚒ stays off the header, and the
    export downloads an empty body — honest, never guessed."""
    await _login(client)
    await _seed_ore_world(chain_db)
    plan_id = await _export(client)
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    trit.available_qty = trit.required_qty
    await chain_db.commit()
    html = (await client.get(f"/plans/{plan_id}")).text
    assert 'id="plan-tab-ore"' not in html
    assert 'id="export-ore"' not in html
    # And no route behind it — a hidden panel generates nothing.


@respx.mock
async def test_out_of_plan_refiner_refines_without_scheduling(client, chain_db):  # noqa: F811
    """Issue #260: the refiner pool is the FULL synced roster, not the
    plan's pinned participants. The fixture's out-of-corp Outsider —
    a better refiner than any in-plan picker — selects through `orep`
    and re-rates the bill at their live sheet, while the plan's pinned
    roster (the scheduling surface) never gains them."""
    await _login(client)
    await _seed_ore_world(chain_db)
    # The Outsider's sheet beats the in-plan default: Reprocessing 5 +
    # Simple family 5 rates 0.5 × 1.15 × 1.10 = 63.25% at the station
    # context, i.e. 253 Tritanium per 100-unit batch.
    chain_db.add_all(
        [
            Skill(
                owner_type=OWNER_CHARACTER,
                owner_id=OUT_OF_CORP,
                skill_id=3385,
                trained_skill_level=5,
                active_skill_level=5,
                skillpoints_in_skill=5000,
            ),
            Skill(
                owner_type=OWNER_CHARACTER,
                owner_id=OUT_OF_CORP,
                skill_id=60377,
                trained_skill_level=5,
                active_skill_level=5,
                skillpoints_in_skill=5000,
            ),
        ]
    )
    await chain_db.commit()
    plan_id = await _export(client)
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    gap = trit.required_qty - trit.available_qty
    units = -(-gap // 253) * 100

    html = (
        await client.get(
            f"/plans/{plan_id}", params={"tab": "ore", "orep": OUT_OF_CORP}
        )
    ).text
    # The chip and the options list both read honestly: the chosen
    # name, the refining-only marker, and the re-rated families.
    assert (
        "refining by <b>Outsider</b> (refining only — not scheduled"
        " on this plan)" in html
    )
    assert "Outsider (refining only)" in html
    assert "63.25%" in html
    assert f"Compressed Veldspar\t{units}\n" in html
    # The export overlay follows the same view state — the dialog's
    # textarea (the html assert above) is the bill at this refiner.
    # Scheduling stays with the pinned participants — the roster pin
    # never gains the outsider.
    pinned = (
        await chain_db.execute(
            select(BuildPlan.participants_json).where(BuildPlan.id == plan_id)
        )
    ).scalar_one()
    assert str(OUT_OF_CORP) not in pinned


@respx.mock
async def test_market_panel_prices_minerals_at_the_ore_basis(client, chain_db):  # noqa: F811
    """#188's fifth basis, end-to-end on the Market panel: the
    Tritanium raw gap reads the CHEAPER OF the hub's walked ask
    (5.00) and the ore path — the Veldspar batch at 10/unit costs
    1000 per batch over 248 Tritanium per batch (Reprocessing 5 /
    Simple family 4, the station context) = 4.03/unit — while the
    default render keeps the plain walk and the panel names the
    basis honestly."""
    await _login(client)
    await _seed_ore_world(chain_db)
    chain_db.add(
        MarketOrder(
            order_id=900003,
            region_id=ORE_REGION,
            type_id=TRITANIUM,
            location_id=60003760,
            is_buy_order=False,
            price=5.0,
            volume_remain=10_000_000,
            volume_total=10_000_000,
            min_volume=1,
            range="region",
            issued=datetime(2026, 1, 1),
            duration=90,
        )
    )
    await chain_db.commit()
    plan_id = await _export(client, bmkt=await _forge_hub_id(chain_db))

    html = (
        await client.get(
            f"/plans/{plan_id}", params={"tab": "market", "basis": "ore"}
        )
    ).text
    # The chip names the basis; the ore option exists beside the others.
    assert "Ore: cheaper of market and refining" in html
    assert 'data-id="ore"' in html
    # The raw Tritanium row reads the ore side; the walked 5.00 does
    # not price the buy any more.
    assert "(4.03 Ƶ each)" in html
    assert "(5.00 Ƶ each)" not in html

    default = (
        await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    ).text
    assert "(5.00 Ƶ each)" in default
    assert "4.03" not in default


@respx.mock
async def test_market_panel_ore_basis_composes_at_the_plan_ore_context(client, chain_db):  # noqa: F811
    """The per-plan refiner context (the #264 live finding's landing):
    at the fifth basis the ore side composes at the SAME context the
    Ore tab carries — one URL, one truth. With the curated T2 Athanor
    (lowsec) picked and the RX-804 set, Tritanium's ore unit reads
    the rigged context ((0.5+0.03) × 1.06 × 1.02 × 1.15 × 1.08 × 1.04
    = 74.02% → 296/batch → 3.38/unit), well below the conservative
    default's 4.03 (248/batch at 62.10%) and the 5.00 walk; excluding
    the Veldspar family hands Tritanium to the dear Spodumain side
    (5.63, the rare class allowed with orex=1 — its default exclusion
    would drop the ore side entirely) and the walk honestly wins."""
    await _login(client)
    await _seed_ore_world(chain_db)
    athanor = Structure(
        name="Amamake - Test Athanor",
        structure_type="athanor",
        system_id=30002510,
        system_name="Amamake",
        security_class="low",
    )
    chain_db.add(athanor)
    await chain_db.flush()
    # #436's fold-in: the Athanor's T2 reprocessing rig is a FITTED
    # slot item (the M-Set Asteroid Ore Grading Processor II) — the
    # ore context derives its tier from the fit.
    await _seed_reprocessing_rig(chain_db, athanor.id)
    chain_db.add(
        StructureRig(
            structure_id=athanor.id, rig_type_id=46634, position=0
        )
    )
    # The Reprocessing Facility service module — without it the
    # structure is not a reprocessing facility at all (#436's
    # conservative gate) and drops out of the refinery list.
    chain_db.add(
        StructureService(
            structure_id=athanor.id, service_type_id=35899, position=0
        )
    )
    chain_db.add(
        MarketOrder(
            order_id=900003,
            region_id=ORE_REGION,
            type_id=TRITANIUM,
            location_id=60003760,
            is_buy_order=False,
            price=5.0,
            volume_remain=10_000_000,
            volume_total=10_000_000,
            min_volume=1,
            range="region",
            issued=datetime(2026, 1, 1),
            duration=90,
        )
    )
    await chain_db.flush()
    plan_id = await _export(client, bmkt=await _forge_hub_id(chain_db))

    contexted = (
        await client.get(
            f"/plans/{plan_id}",
            params={"tab": "market", "basis": "ore", "oref": athanor.id, "orei": "rx804"},
        )
    ).text
    assert "(3.38 Ƶ each)" in contexted
    assert "(5.00 Ƶ each)" not in contexted

    # Without the Ore context, the default refiner at the station
    # context: the conservative 4.03 still beats the 5.00 walk.
    default = (
        await client.get(f"/plans/{plan_id}", params={"tab": "market", "basis": "ore"})
    ).text
    assert "(4.03 Ƶ each)" in default

    # Excluding the Veldspar family turns the ore side over to the
    # dear Spodumain (5.63 — allowed with `orex=1`, the class's
    # default exclusion otherwise) — the walk honestly wins; the
    # family exclusions the panel carries price the basis too.
    excluded = (
        await client.get(
            f"/plans/{plan_id}",
            params={
                "tab": "market", "basis": "ore", "oref": athanor.id,
                "orei": "rx804", "orexf": "60377", "orex": "1",
            },
        )
    ).text
    assert "(5.00 Ƶ each)" in excluded
    assert "(3.38 Ƶ each)" not in excluded


@respx.mock
async def test_ore_basis_fallback_reads_the_most_trained_refiner(client, chain_db):  # noqa: F811
    """The no-context fallback (the margins path and the calculated
    page — analysis.ore_path_unit_costs without prepared candidates)
    reads the SAME default refiner as the Ore tab (the 2026-12-10
    direction, one roster one de-facto refiner): Corp Mate's
    Reprocessing Efficiency V prices Tritanium's ore side at
    1000 / 273 ≈ 3.66 (the Veldspar batch at 10/unit over 273), not
    the first-pinned sheet's 1000 / 248 ≈ 4.03. The rare class stays
    out of the fallback too (the same day's consistency follow-up):
    the fixture's only Isogen source is the rare Spodumain, so Isogen
    carries NO ore side at all here — hard-to-get ore never reads as
    a priced path, and there is no orex opt-in on a view-less path."""
    await _seed_ore_world(chain_db)
    chain_db.add(
        Skill(
            owner_type=OWNER_CHARACTER,
            owner_id=CORP_MEMBER,
            skill_id=3389,
            trained_skill_level=5,
            active_skill_level=5,
            skillpoints_in_skill=5000,
        )
    )
    await chain_db.commit()
    hub = HubRow(
        id=1, kind="region", name="The Forge", region_id=ORE_REGION,
        location_id=60003760, enabled=True, is_seed=True, hub_system="Jita",
        system_name=None,
    )
    costs = await ore_path_unit_costs(chain_db, hub)
    assert set(costs) == {TRITANIUM}
    assert costs[TRITANIUM] == pytest.approx(1000 / 273)
    # Isogen's only source is the rare Spodumain — excluded, gone.
    assert 37 not in costs


@respx.mock
async def test_multibuy_export_replaces_minerals_with_ore(client, chain_db):  # noqa: F811
    """The buy export's ore-minerals composition (the 2026-12-10 owner
    direction: the minerals OR the compressed ore listed, never both —
    composed BY DEFAULT since the same day's follow-up). The default
    ↗ dialog and the /multibuy route drop every mineral the Ore tab's
    bill covers and join its ore rows at the page's own context; the
    standalone ore ⚒ hides (its lines are already in the plan export —
    pasting both would double the buy); `orem=raw` restores today's
    list with the ⚒ beside it. A purchase line composes through
    (non-mineral rows never move), and minerals NO allowed ore yields
    stay raw (the honest floor — both families excluded leaves the
    need honestly unbought, never silently dropped)."""
    await _login(client)
    await _seed_ore_world(chain_db)
    plan_id = await _export(client, bmkt=await _forge_hub_id(chain_db))
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    gap = trit.required_qty - trit.available_qty
    # The fixture's tied default-refiner sheet (Reprocessing 5 / Simple
    # 4) at the station context: 62.10% → 248 Tritanium per batch.
    units = -(-gap // 248) * 100

    html = (await client.get(f"/plans/{plan_id}", params={"tab": "ore"})).text
    # The composed body replaces the mineral lines with the ore bill —
    # the default, so the export link serializes no orem.
    assert f"Compressed Veldspar\t{units}\n" in html
    assert f"Tritanium\t{gap}\n" not in html
    assert "compressed-ore bill replacing its minerals" in html
    assert f'data-post-url="/plans/{plan_id}/ore"' in html
    assert "Minerals in the buy export" in html  # the field label
    assert ">As compressed ore ▾</button>" in html
    assert f'href="/plans/{plan_id}/multibuy"' in html
    # The standalone ore ⚒ and its dialog hide — the ↗ carries the ore.
    assert 'id="export-ore"' not in html
    assert 'id="ore-multibuy-dialog"' not in html

    # Raw mode (`orem=raw`, the opt-in) keeps today's list and the ⚒
    # beside it, the export link riding the mode.
    raw = (
        await client.get(
            f"/plans/{plan_id}", params={"tab": "ore", "orem": "raw"}
        )
    ).text
    assert f"Tritanium\t{gap}\n" in raw
    assert 'id="export-ore"' in raw
    assert 'id="ore-multibuy-dialog"' in raw
    assert f'href="/plans/{plan_id}/multibuy?orem=raw"' in raw

    # The no-script route composes the same body as the dialog (the
    # bare visit is the composed default now); raw opts back out.
    body = (await client.get(f"/plans/{plan_id}/multibuy")).text
    assert body == f"Compressed Veldspar\t{units}\n"
    assert (
        await client.get(f"/plans/{plan_id}/multibuy", params={"orem": "raw"})
    ).text == (f"Tritanium\t{gap}\n")

    # A purchase line composes through: marking the fuel Purchase adds
    # its line while the ore keeps replacing the minerals.
    stock = (
        await chain_db.execute(select(Asset).where(Asset.item_id == 9102))
    ).scalar_one()
    await chain_db.delete(stock)
    await chain_db.commit()
    fuel = await _reload_node(chain_db, plan_id, FUEL)
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": fuel.id, "sourcing": "purchase"},
        follow_redirects=False,
    )
    fuel = await _reload_node(chain_db, plan_id, FUEL)
    # The marking amends the Tritanium gap (the purchase line's raw
    # demands) — the ore bill re-solves at the amended requirement.
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    amended_gap = trit.required_qty - trit.available_qty
    amended_units = -(-amended_gap // 248) * 100
    body = (await client.get(f"/plans/{plan_id}/multibuy")).text
    assert body == (
        f"Compressed Veldspar\t{amended_units}\nTest Fuel Block\t{fuel.qty}\n"
    )

    # The honest floor: with every ore family excluded no candidate
    # yields Tritanium, so the mineral stays raw (an exclusion never
    # leaves a need silently unbought).
    body = (
        await client.get(
            f"/plans/{plan_id}/multibuy",
            params={"orexf": "60377,60380"},
        )
    ).text
    assert body == (
        f"Test Fuel Block\t{fuel.qty}\nTritanium\t{amended_gap}\n"
    )

    # #413 (the owner's plan-6 find): a MOVE line never composes into
    # the buy export in either mode — nothing buys a move. Flipping the
    # fuel to Move drops its line (and its raw demands) from the
    # composed ore body.
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": fuel.id, "sourcing": "move"},
        follow_redirects=False,
    )
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    moved_gap = trit.required_qty - trit.available_qty
    moved_units = -(-moved_gap // 248) * 100 if moved_gap > 0 else 0
    body = (await client.get(f"/plans/{plan_id}/multibuy")).text
    assert "Test Fuel Block" not in body
    assert body == f"Compressed Veldspar\t{moved_units}\n"
    # And the raw mode agrees: the move line stays out there too.
    raw_body = (
        await client.get(f"/plans/{plan_id}/multibuy", params={"orem": "raw"})
    ).text
    assert "Test Fuel Block" not in raw_body


@respx.mock
async def test_the_ore_bill_nets_the_consumed_term(client, chain_db):  # noqa: F811
    """#563 (the plan-18 find): the ore composition nets the installed
    jobs' share — the compressed-ore bill solves for the REMAINING
    mineral need, never the share already sitting in jobs, and a
    fully-consumed plan reads no ore at all (the panel hides with its
    tab; the composed export carries the raw mode's netting —
    nothing)."""
    from app.plans import plan_consumed, refresh_job_claims
    from tests.test_plans_correlation import _job

    await _login(client)
    await _seed_ore_world(chain_db)
    plan_id = await _export(client, bmkt=await _forge_hub_id(chain_db))
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    pre_units = -(-(trit.required_qty - trit.available_qty) // 248) * 100

    # Partial: the fuel's one run claims (delivered) — its Tritanium
    # bill consumes, and the ore bill re-solves for the remainder.
    fuel = await _reload_node(chain_db, plan_id, FUEL)
    chain_db.add(
        _job(runs=fuel.runs, successful_runs=fuel.runs, status="delivered")
    )
    await refresh_job_claims(chain_db)
    await chain_db.commit()

    consumed = await plan_consumed(chain_db, plan_id)
    remaining = (
        trit.required_qty
        - consumed.by_type.get(TRITANIUM, 0)
        - trit.available_qty
    )
    units = -(-remaining // 248) * 100
    body = (await client.get(f"/plans/{plan_id}/multibuy")).text
    assert f"Compressed Veldspar\t{units}\n" in body
    assert units < pre_units

    # Full: the target and the carbide claim too — every Tritanium
    # terminator consumed, the ore panel reads no mineral gap (the
    # tab hides), and the composed export carries nothing.
    target = await _reload_node(chain_db, plan_id, TYPHOON)
    carbide = await _reload_node(chain_db, plan_id, CARBIDE)
    chain_db.add_all(
        [
            _job(
                runs=target.runs,
                successful_runs=target.runs,
                status="delivered",
                blueprint_type_id=998,  # the fixture's Typhoon Blueprint
            ),
            _job(
                runs=carbide.runs,
                successful_runs=carbide.runs,
                status="delivered",
                blueprint_type_id=46207,  # the carbide formula (ESI activity 9)
                activity_id=9,
            ),
        ]
    )
    await refresh_job_claims(chain_db)
    await chain_db.commit()

    body = (await client.get(f"/plans/{plan_id}/multibuy")).text
    assert body == ""
    page = (await client.get(f"/plans/{plan_id}")).text
    assert "Compressed Veldspar" not in page
    assert ">Ore</a>" not in page  # the tab hides: no mineral gap remains


@respx.mock
async def test_ore_panel_rare_class_exclusion(client, chain_db):  # noqa: F811
    """The rare low-market-volume class (the 2026-12-10 owner direction,
    curated after Triff.tools' compressed-ore planner — EXCLUDED BY
    DEFAULT since the same day's follow-up, Triff.tools' own default):
    the fixture's Spodumain is a class member, so excluding the Simple
    family hands the Tritanium need to a RARE row the moment the class
    is allowed explicitly (`orex=1`) — the bill reads the class tag,
    and the default (absence) drops the class from the mix AND the
    fifth basis's ore side (one page URL, one truth). The honest
    floors hold: a mineral nothing else yields stays unmet/short in
    the panel and raw in the composed buy export. A stale orex value
    degrades to excluding — the parse rule."""
    await _login(client)
    await _seed_ore_world(chain_db)
    # The walked Tritanium ask prices at 6.50, so the curated-context
    # Spodumain side (6.08 — 68.535% at the Athanor/rx804 context →
    # 2000 × 100 over 32,896 per batch) is the WINNER while the class
    # is allowed — the flip the orex comparison needs: the default
    # exclusion drops the ore side and the 6.50 walk honestly wins.
    chain_db.add(
        MarketOrder(
            order_id=900003,
            region_id=ORE_REGION,
            type_id=TRITANIUM,
            location_id=60003760,
            is_buy_order=False,
            price=6.5,
            volume_remain=10_000_000,
            volume_total=10_000_000,
            min_volume=1,
            range="region",
            issued=datetime(2026, 1, 1),
            duration=90,
        )
    )
    athanor = Structure(
        name="Amamake - Test Athanor",
        structure_type="athanor",
        system_id=30002510,
        system_name="Amamake",
        security_class="low",
    )
    chain_db.add(athanor)
    await chain_db.flush()
    # #436's fold-in: the Athanor's T2 reprocessing rig is a FITTED
    # slot item (the M-Set Asteroid Ore Grading Processor II) — the
    # ore context derives its tier from the fit.
    await _seed_reprocessing_rig(chain_db, athanor.id)
    chain_db.add(
        StructureRig(
            structure_id=athanor.id, rig_type_id=46634, position=0
        )
    )
    # The Reprocessing Facility service module — without it the
    # structure is not a reprocessing facility at all (#436's
    # conservative gate) and drops out of the refinery list.
    chain_db.add(
        StructureService(
            structure_id=athanor.id, service_type_id=35899, position=0
        )
    )
    await chain_db.flush()
    plan_id = await _export(client, bmkt=await _forge_hub_id(chain_db))
    trit = await _reload_material(chain_db, plan_id, TRITANIUM)
    gap = trit.required_qty - trit.available_qty
    contexted = {"oref": athanor.id, "orei": "rx804"}

    # Allowing (`orex=1`, the opt-in): the rare row wins the
    # excluded-Simple need and reads its class tag beside the name,
    # the chip state riding every serialized href.
    html = (
        await client.get(
            f"/plans/{plan_id}",
            params={"tab": "ore", "orexf": "60377", "orex": "1"},
        )
    ).text
    assert "rare — low market volume" in html
    assert 'data-activity="orex" data-default-id="0"' in html
    assert "Rare ores (low market volume)" in html  # the field label
    assert ">Allowing ▾</button>" in html
    assert "orex=1" in html  # the family chips' hrefs ride the state
    # The basis agrees while the class is allowed: at the curated
    # context the Spodumain side (6.08) beats the 6.50 walk.
    basis = (
        await client.get(
            f"/plans/{plan_id}",
            params={
                "tab": "market", "basis": "ore", "orexf": "60377",
                "orex": "1", **contexted,
            },
        )
    ).text
    assert "(6.08 Ƶ each)" in basis
    assert "(6.50 Ƶ each)" not in basis

    # Excluding the class (the default — the param's absence): the
    # same view has no candidate left — the need reads unmet (never
    # silently dropped), the chip carries the exclusion with nothing
    # serialized, and the fifth basis loses its ore side (the 6.50
    # walk honestly wins — _rare_allowed composes both surfaces).
    html = (
        await client.get(
            f"/plans/{plan_id}", params={"tab": "ore", "orexf": "60377"}
        )
    ).text
    assert "Rare ores (low market volume)" in html  # the field label
    assert ">Excluding ▾</button>" in html
    assert "orex=" not in html  # exclusion is the default: no serialization
    assert "No allowed ore yields Tritanium" in html
    assert "Compressed Spodumain" not in html
    basis = (
        await client.get(
            f"/plans/{plan_id}",
            params={
                "tab": "market", "basis": "ore", "orexf": "60377",
                **contexted,
            },
        )
    ).text
    assert "(6.50 Ƶ each)" in basis
    assert "(6.08 Ƶ each)" not in basis

    # The composed buy export keeps the floor: with the class excluded
    # (the default) and nothing else yielding Tritanium, the mineral
    # stays RAW.
    body = (
        await client.get(
            f"/plans/{plan_id}/multibuy",
            params={"orexf": "60377"},
        )
    ).text
    assert body == f"Tritanium\t{gap}\n"

    # A stale value degrades to excluding (the default) — the parse rule.
    html = (
        await client.get(
            f"/plans/{plan_id}",
            params={"tab": "ore", "orexf": "60377", "orex": "bogus"},
        )
    ).text
    assert "Rare ores (low market volume)" in html  # the field label
    assert ">Excluding ▾</button>" in html
    assert "No allowed ore yields Tritanium" in html


@respx.mock
async def test_ore_panel_defaults_to_the_registry_refinery(client, chain_db):  # noqa: F811
    """The registry's DEFAULT REFINING FACILITY (the 2026-12-10 owner
    direction): the refining registration's Default flag — set on the
    Structures page — becomes the Ore tab's default refinery pick, so
    the drop never needs the click. The flagged T2-rigged lowsec
    Athanor rates the families at 71.17% (the refinery_context_rerates
    context); `oref=0` pins the NPC-station branch EXPLICITLY (62.10%);
    the family chips carry no oref at the default; the composed fifth
    basis follows the same default (Tritanium's ore side 1000 / 284 =
    3.52 — the station context's 4.03 read is gone); and the export
    link's href keeps an explicit station pick as oref=0 so the
    no-script fallback composes at the URL's own context."""
    await _login(client)
    await _seed_ore_world(chain_db)
    athanor = Structure(
        name="Amamake - Test Athanor",
        structure_type="athanor",
        system_id=30002510,
        system_name="Amamake",
        security_class="low",
    )
    chain_db.add(athanor)
    await chain_db.flush()
    # #436's fold-in: the Athanor's T2 reprocessing rig is a FITTED
    # slot item (the M-Set Asteroid Ore Grading Processor II) — the
    # ore context derives its tier from the fit.
    await _seed_reprocessing_rig(chain_db, athanor.id)
    chain_db.add(
        StructureRig(
            structure_id=athanor.id, rig_type_id=46634, position=0
        )
    )
    # The Reprocessing Facility service module — without it the
    # structure is not a reprocessing facility at all (#436's
    # conservative gate) and drops out of the refinery list.
    chain_db.add(
        StructureService(
            structure_id=athanor.id, service_type_id=35899, position=0
        )
    )
    await chain_db.flush()
    chain_db.add(
        StructureRegistration(
            structure_id=athanor.id, activity="refining", is_default=True
        )
    )
    # The walked Tritanium ask, for the basis comparison.
    chain_db.add(
        MarketOrder(
            order_id=900003,
            region_id=ORE_REGION,
            type_id=TRITANIUM,
            location_id=60003760,
            is_buy_order=False,
            price=5.0,
            volume_remain=10_000_000,
            volume_total=10_000_000,
            min_volume=1,
            range="region",
            issued=datetime(2026, 1, 1),
            duration=90,
        )
    )
    await chain_db.flush()
    plan_id = await _export(client, bmkt=await _forge_hub_id(chain_db))

    # The default render resolves to the flagged refinery: no oref
    # anywhere, the Athanor's context on every family row.
    html = (await client.get(f"/plans/{plan_id}", params={"tab": "ore"})).text
    assert "Amamake - Test Athanor" in html
    assert "71.17%" in html
    assert f'data-activity="oref" data-default-id="{athanor.id}"' in html
    assert "oref=" not in html
    # The composed basis follows the same default: the rig-gated
    # context rates Tritanium's ore side at 1000 / 284 (400 × 71.17%
    # floored) = 3.52, beating the 5.00 walk.
    basis = (
        await client.get(
            f"/plans/{plan_id}", params={"tab": "market", "basis": "ore"}
        )
    ).text
    assert "(3.52 Ƶ each)" in basis
    assert "(4.03 Ƶ each)" not in basis

    # The explicit station pin: oref=0 returns to the 62.10% branch,
    # and the export link serializes the pin (the registry default
    # would otherwise shadow it in the no-script fallback).
    html = (
        await client.get(f"/plans/{plan_id}", params={"tab": "ore", "oref": "0"})
    ).text
    assert "NPC station (50% base)" in html
    assert "62.10%" in html
    assert f'href="/plans/{plan_id}/multibuy?oref=0"' in html


@respx.mock
async def test_invention_inputs_export_surfaces(client, chain_db):  # noqa: F811
    """The invention-inputs export (the owner's 2026-12-11 Ore-setup
    ask): the overlay's datacore bill carries on the Invention tab as
    acquisition rows — expected at the bought attempts, measured at
    the plan's material sources, the net gap to acquire. The default
    (the recorded carve-out) serves it through the standalone ⚗
    overlay alone; `inve=1` joins it into the ↗ list and the
    no-script download — one selection, one composition, the export
    href carrying the param so the fallback agrees with the dialog."""
    from app.esi.assets import OWNER_CORPORATION

    # The Trimark overlay's pinned arithmetic at a facts-carrying
    # recipe: 3 successes at 80% buys 12 attempts, each consuming 3 of
    # both datacores — 36 of each, measured against office stock.
    overlay = plan_invention(
        TRIMARK_RECIPE,
        runs_needed=3,
        confidence=0.80,
        facts=InventionFacts(
            materials=(
                ChainMaterial(type_id=20416, quantity_per_run=3),
                ChainMaterial(type_id=20171, quantity_per_run=3),
            ),
            skills=(),
            duration_seconds=23400,
        ),
    )
    assert overlay.attempts == 12
    assert overlay.expected_materials == ((20416, 36), (20171, 36))
    chain_db.add_all(
        [
            UniverseType(
                type_id=20416,
                name="Datacore - Nanite Engineering",
                group_id=711,
            ),
            UniverseType(
                type_id=20171,
                name="Datacore - Hydromagnetic Physics",
                group_id=711,
            ),
            # Loose office stock: 10 of one datacore held, none of the
            # other — the net-of-stock line reads 26 and 36.
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9400,
                type_id=20416,
                quantity=10,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=False,
            ),
        ]
    )
    plan = BuildPlan(
        name="Invention inputs fixture",
        target_type_id=TRIMARK_T2_BP,
        target_name="Large Trimark Armor Pump II",
        units=3,
        status="draft",
        corporation_id=98000001,
        participants_json=json.dumps(
            [
                {
                    "character_id": MAIN,
                    "name": "Test Pilot",
                    "multipliers": {"manufacturing": 1.0, "reactions": 1.0},
                    "nodes_gated": 0,
                    "gated_total_seconds": 0,
                    "holds_target_gate": True,
                    "missing_target_skills": [],
                }
            ]
        ),
        facilities_json=json.dumps({}),
        source_query="",
        sources_json=json.dumps(["office:8000"]),
        cycles_json="[]",
        invention_json=json.dumps({str(overlay.blueprint_type_id): asdict(overlay)}),
    )
    chain_db.add(plan)
    await chain_db.flush()
    # The snapshot's target node — the economics walk reads a chain
    # with a target, so the synthetic plan carries the minimal one
    # (the Trimark T2 blueprint itself, no demands).
    chain_db.add(
        BuildPlanNode(
            plan_id=plan.id,
            phase=0,
            type_id=TRIMARK_T2_BP,
            name="Large Trimark Armor Pump II",
            group_name=None,
            qty=3,
            runs=3,
            jobs=1,
            activity_id=1,
            blueprint_type_id=TRIMARK_T1_BP,
            blueprint_name="Large Trimark Armor Pump I Blueprint",
            products_per_run=1,
            max_production_limit=None,
            is_target=True,
            me=0,
            te=0,
            has_original=False,
            bpc_pool_runs=None,
            blueprint_owner_name=None,
            blueprint_location_name=None,
            job_seconds=0,
            total_seconds=0,
            install_json=json.dumps(
                {
                    "total": None,
                    "base_value": None,
                    "system_index": None,
                    "priced_types": 0,
                    "missing_types": 0,
                }
            ),
            holds_gate=True,
            skills_json="[]",
            materials_json="[]",
            sourcing="build",
        )
    )
    await chain_db.commit()
    await _login(client)

    # Default — the recorded carve-out: the tab carries the selector
    # (not included), the acquisition rows, the ⚗ overlay dialog, and
    # the buy export stays without the inputs.
    detail = (await client.get(f"/plans/{plan.id}")).text
    assert "Invention inputs in the buy export: not included" in detail
    assert 'id="export-invention"' in detail
    assert 'id="inv-multibuy-dialog"' in detail
    assert "Datacore - Nanite Engineering" in detail
    assert "36" in detail and "26" in detail
    assert "covered at the selected sources" not in detail
    # The default's buy export stays without the inputs — the
    # composition pin lives on the download route (the no-script
    # composition is the dialog's twin), and the export href carries
    # no selection param.
    assert "multibuy?inve=1" not in detail
    # The standalone overlay's body: gaps only, name-sorted.
    assert (
        "Datacore - Hydromagnetic Physics\t36\n"
        "Datacore - Nanite Engineering\t26\n"
    ) in detail

    # Selected — one basket: the rows join the ↗ dialog and the
    # no-script download, the ⚗ hides (its lines are already in the
    # plan export), and the href carries the param.
    included = (await client.get(f"/plans/{plan.id}", params={"inve": "1"})).text
    assert "Invention inputs in the buy export: included" in included
    assert 'id="export-invention"' not in included
    assert 'id="inv-multibuy-dialog"' not in included
    assert (
        "Datacore - Hydromagnetic Physics\t36\n"
        "Datacore - Nanite Engineering\t26\n"
    ) in included
    assert "The invention inputs (datacores; T3 relics) join" in included
    assert f'href="/plans/{plan.id}/multibuy?inve=1"' in included
    download = (
        await client.get(f"/plans/{plan.id}/multibuy")
    ).text
    assert "Datacore" not in download
    download_included = (
        await client.get(f"/plans/{plan.id}/multibuy", params={"inve": "1"})
    ).text
    assert (
        "Datacore - Hydromagnetic Physics\t36\n"
        "Datacore - Nanite Engineering\t26\n"
    ) in download_included


# --- #316: the claims' session autosave and the surfaced save -----------------------


async def _seed_named_container(db) -> None:
    """The lifecycle fixture's claimable container: __test build (9200)
    holding Tritanium inside the office hangar, its type resolvable."""
    from app.esi.assets import OWNER_CORPORATION

    db.add_all(
        [
            UniverseGroup(group_id=649, name="Cargo Container"),
            UniverseType(type_id=24, name="Station Container", group_id=649),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9200,
                type_id=24,
                quantity=1,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=True,
            ),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9202,
                type_id=34,
                quantity=250_000,
                location_id=9200,
                location_flag="Unlocked",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=False,
            ),
            AssetName(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9200,
                name="__test build",
            ),
        ]
    )
    await db.commit()


@respx.mock
async def test_export_saves_remembered_claims_from_a_wiped_form(client, chain_db):  # noqa: F811
    """#316's autosave, the live-run loss end to end: the build-out
    carried the claims in the URL (the session remembered them), and
    the save's form arrives wiped — the home params dropped by a
    link-carry, plan 1's exact shape — so the export persists the
    remembered claims instead of silently saving none. The redirect
    surfaces the count."""
    await _login(client)
    await _seed_named_container(chain_db)

    page = await client.get(
        "/planner/plan",
        params=[
            ("target", 644),
            ("qty", 10),
            ("src", "office:8000"),
            ("home", "container:9200"),
        ],
    )
    assert page.status_code == 200

    # The wiped save: the export form carries no home fields.
    response = await client.post(
        "/plans",
        data={"target": 644, "qty": 10, "src": "office:8000"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "claims=3" in response.headers["location"]
    plan_id = int(response.headers["location"].rsplit("/", 1)[1].split("?")[0])
    plan = await chain_db.get(BuildPlan, plan_id)
    homes = json.loads(plan.owned_containers_json)
    assert len(homes) == 3 and set(homes.values()) == {9200}
    # The notice renders: the save says what it did.
    detail = await client.get(response.headers["location"])
    assert "claims saved" in detail.text
    assert "3 staging-home claims persisted" in detail.text


@respx.mock
async def test_home_none_release_clears_the_remembered_claims(client, chain_db):  # noqa: F811
    """The release chips' empty remainder serializes `home=none` — the
    explicit release clears the session's memory rather than the next
    wiped request refilling it."""
    await _login(client)
    await _seed_named_container(chain_db)

    remembered = await client.get(
        "/planner/plan",
        params=[
            ("target", 644),
            ("qty", 10),
            ("src", "office:8000"),
            ("home", "container:9200"),
        ],
    )
    assert remembered.status_code == 200
    released = await client.get(
        "/planner/plan",
        params=[("target", 644), ("qty", 10), ("src", "office:8000"), ("home", "none")],
    )
    assert released.status_code == 200

    response = await client.post(
        "/plans",
        data={"target": 644, "qty": 10, "src": "office:8000"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "claims" not in response.headers["location"]
    plan_id = int(response.headers["location"].rsplit("/", 1)[1].split("?")[0])
    plan = await chain_db.get(BuildPlan, plan_id)
    assert plan.owned_containers_json is None


@respx.mock
async def test_export_surfaces_dropped_claims(client, chain_db):  # noqa: F811
    """#316's second half: a guard degradation is a visible result,
    never silent. A claim held by another live plan rides the redirect
    as a drop param and the detail's one-shot notice names it."""
    await _login(client)
    await _seed_named_container(chain_db)

    first = await client.post(
        "/plans",
        data={
            "target": 644,
            "qty": 10,
            "src": "container:9200",
            "home": "container:9200",
        },
        follow_redirects=False,
    )
    assert first.status_code == 303

    second = await client.post(
        "/plans",
        data={
            "target": 644,
            "qty": 10,
            "src": "office:8000",
            "home": "container:9200",
        },
        follow_redirects=False,
    )
    assert second.status_code == 303
    location = second.headers["location"]
    assert "claims_drop=manufacturing%3Aowned" in location
    detail = await client.get(location)
    assert "claim dropped" in detail.text
    assert "held by another plan" in detail.text
    second_id = int(location.rsplit("/", 1)[1].split("?")[0])
    second_plan = await chain_db.get(BuildPlan, second_id)
    assert second_plan.owned_containers_json is None


@respx.mock
async def test_plans_list_carries_the_ladder_flag(client, chain_db):  # noqa: F811
    """#203: the list flags a plan whose chain has a days-saved rung —
    the badge beside the name carries the top rung's days at the
    plan's own count and links the capability report. A NULL flag (no
    rung saves anything) renders nothing."""
    await _login(client)
    plan_id = await _export(client)
    response = await client.get("/plans")
    assert response.status_code == 200
    # The chain_db golden: the CPG rung tops the ladder at ×10 —
    # 2.556 days reads as 2.6 d.
    assert re.search(r'class="badge ladder"[^>]*>▲ 2\.6 d</a>', response.text)
    assert f'href="/capability/report/{TYPHOON}"' in response.text
    assert "saves ~2.6 days of wall time" in response.text

    # A NULL flag renders nothing (the plan stays listed, no badge).
    from app.models import BuildPlan

    row = await chain_db.get(BuildPlan, plan_id)
    row.ladder_days_saved = None
    row.ladder_blueprint_type_id = None
    await chain_db.commit()
    response = await client.get("/plans")
    assert 'class="badge ladder"' not in response.text
    assert f'href="/plans/{plan_id}"' in response.text


@respx.mock
async def test_raw_move_chip_anchor_and_bulk(client, chain_db):  # noqa: F811
    """The 2026-12-26 owner finds on the raw-materials tab: the
    type-keyed Move chip lands at the ROW it acted on (the #317
    scroll-reset pattern — never the tab's entrance), the show-all
    toggle rides back with the view, and the bulk "Move all from
    buffer" chip sets every offerable line in one shot — partial
    buffers keep their hints and purchase lines never flip."""
    from app.plans import MOVE_ACQUIRE

    await _login(client)
    plan_id = await _export(client, buf="office:8000")

    # The single chip: marking the ice line (the office stages exactly
    # its 10) lands at the row's own anchor, carrying the tab and the
    # show-all toggle.
    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={
            "material": ICE,
            "sourcing": "move",
            "tab": "materials",
            "all": "1",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == (
        f"/plans/{plan_id}?tab=materials&all=1#mat-{ICE}"
    )
    assert (
        await _reload_material(chain_db, plan_id, ICE)
    ).acquire_via == MOVE_ACQUIRE

    # Release back to the market for the bulk pass.
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"material": ICE, "sourcing": "build", "tab": "materials"},
        follow_redirects=False,
    )
    assert (await _reload_material(
        chain_db, plan_id, ICE
    )).acquire_via != MOVE_ACQUIRE

    # The bulk chip renders with the offerable count: the ice line
    # (10 of 10 staged) is the one line the buffer fully covers —
    # Tritanium's 2,000,000 against the ~68.6M need keeps its hint.
    html = (
        await client.get(
            f"/plans/{plan_id}", params={"tab": "materials", "all": "1"}
        )
    ).text
    assert "Move all from buffer (1)" in html

    # One shot: every offerable line flips, the partial lines stay,
    # and the landing is the materials panel's own anchor.
    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"sourcing": "move", "scope": "all", "tab": "materials"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == (
        f"/plans/{plan_id}?tab=materials#plan-tab-materials"
    )
    assert (
        await _reload_material(chain_db, plan_id, ICE)
    ).acquire_via == MOVE_ACQUIRE
    assert (await _reload_material(
        chain_db, plan_id, TRITANIUM
    )).acquire_via != MOVE_ACQUIRE
    # The chip reads its count from the live state: nothing left to
    # offer, the bulk chip is gone.
    html = (
        await client.get(
            f"/plans/{plan_id}", params={"tab": "materials", "all": "1"}
        )
    ).text
    assert "Move all from buffer" not in html


@respx.mock
async def test_contract_association_route(client, chain_db):  # noqa: F811
    """#480 (owner direction 2026-12-22): the associate action — the
    corp's live item_exchange contracts whose included contents carry
    the target type are the candidates; the units snapshot at
    association (the listing prunes, the count outlives the row); a
    non-candidate is a no-op; clear empties; terminal plans refuse
    (the retirement gate)."""
    from datetime import datetime

    from app.models import Contract, ContractItem
    from tests.test_planner_chain import TYPHOON

    await _login(client)
    plan_id = await _export(client)
    now = datetime(2026, 12, 26, tzinfo=UTC)
    chain_db.add_all(
        [
            Contract(
                contract_id=501,
                region_id=10000042,
                type="item_exchange",
                volume=1.0,
                price=7_500_000.0,
                issuer_id=98000001,
                date_issued=now,
                date_expired=datetime(2027, 1, 25, tzinfo=UTC),
                items_fetched=True,
            ),
            ContractItem(
                record_id=5011,
                contract_id=501,
                type_id=TYPHOON,
                quantity=12,
                is_blueprint_copy=False,
                is_included=True,
            ),
            # Another issuer's contract: never a candidate.
            Contract(
                contract_id=502,
                region_id=10000042,
                type="item_exchange",
                volume=1.0,
                price=5_000_000.0,
                issuer_id=111111,
                date_issued=now,
                date_expired=datetime(2027, 1, 25, tzinfo=UTC),
                items_fetched=True,
            ),
            ContractItem(
                record_id=5021,
                contract_id=502,
                type_id=TYPHOON,
                quantity=5,
                is_blueprint_copy=False,
                is_included=True,
            ),
        ]
    )
    await chain_db.commit()

    # The picker: the corp's candidate alone.
    html = (
        await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    ).text
    assert "Associate a contract (1 candidate)" in html
    assert "#501" in html
    assert "#502" not in html

    # Associate: the plan carries the contract and the units snapshot.
    response = await client.post(
        f"/plans/{plan_id}/contract",
        data={"contract": "501", "tab": "market"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith(
        f"/plans/{plan_id}?tab=market#contract-association"
    )
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.contract_id == 501 and plan.contract_units == 12

    # The surface reads the association.
    html = (
        await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    ).text
    assert "Sells through <b>contract 501</b>" in html
    assert "12 units of Typhoon" in html
    assert "Clear association" in html

    # A non-candidate is a no-op — the association stands.
    await client.post(
        f"/plans/{plan_id}/contract",
        data={"contract": "502"},
        follow_redirects=False,
    )
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.contract_id == 501

    # Clear empties both halves.
    await client.post(
        f"/plans/{plan_id}/contract",
        data={"contract": ""},
        follow_redirects=False,
    )
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.contract_id is None and plan.contract_units is None

    # Terminal plans refuse the action (the retirement gate).
    plan.status = "archived"
    await chain_db.commit()
    await client.post(
        f"/plans/{plan_id}/contract",
        data={"contract": "501"},
        follow_redirects=False,
    )
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.contract_id is None


@respx.mock
async def test_a_missing_blueprint_names_its_destination(client, chain_db):  # noqa: F811
    """#545 (the owner's plan-16 find): a blueprint missing from the
    pool NAMES WHERE IT BELONGS — the facility the job installs from —
    instead of a bare dash. The roster's location column carries the
    degrade; the pool read is honest (missing reads Missing), and the
    guidance is the pinned structure, never a guessed container."""
    from app.models import Blueprint
    from tests.test_plans_correlation import FUEL_BP

    await _login(client)
    plan_id = await _export(client)
    # The fixture's pool holds the fuel block's original — take it
    # away, and the roster's fuel row reads Missing. The blueprint
    # TYPE is the recipe's (4101), not the product's.
    await chain_db.execute(delete(Blueprint).where(Blueprint.type_id == FUEL_BP))
    await chain_db.commit()
    # The pool read is live (not cached per tick): the render sees it.
    page = (
        await client.get(f"/plans/{plan_id}", params={"tab": "blueprints"})
    ).text
    assert ">Missing</span>" in page
    assert (
        "not in the pool — stage it at Amamake - Test Azbel" in page
    )


@respx.mock
async def test_plan_refresh_syncs_blueprints_beside_assets(
    app, client, chain_db, monkeypatch  # noqa: F811
):
    """#545 (the owner's plan-16 find): the plan detail's Refresh syncs
    BLUEPRINTS beside the assets — the plan page's live reads (the
    fresh-blueprint gate, the roster, the setup sheets) all read the
    pool, so a freshly-moved blueprint surfaces on the button that
    says "re-read this plan's world", never waits for the blueprints
    sync's own tick. The main character's blueprints ride the char
    pass (the pool reads both owner types)."""
    from types import SimpleNamespace

    from app.routes import plans as plans_routes

    await _login(client)
    plan_id = await _export(client)
    plan = await _reload_plan(chain_db, plan_id)
    plan.status = "active"
    await chain_db.commit()

    calls: dict[str, tuple] = {}

    async def fake_corp(db, esi, *, resolver, kinds):
        calls["corp"] = tuple(sorted(kinds or ()))
        return [SimpleNamespace(status="synced")]

    async def fake_chars(db, esi, characters, *, resolver, kinds):
        calls["chars"] = (len(characters), tuple(sorted(kinds or ())))

    monkeypatch.setattr(plans_routes, "sync_corporation", fake_corp)
    monkeypatch.setattr(plans_routes, "sync_all_characters", fake_chars)

    response = await client.post(f"/plans/{plan_id}/refresh", follow_redirects=False)
    assert response.status_code == 303
    await asyncio.gather(*app.state.sync_tasks)
    app.state.sync_tasks.clear()
    assert calls["corp"] == ("corp-assets", "corp-blueprints")
    assert calls["chars"] == (1, ("char-blueprints",))
