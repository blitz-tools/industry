"""M9 9b slice 2 tests: the user-editable assignment surface. The
calculated plan page renders the engine's suggestion with per-node
character chips and the mode control (native-link fallback); the
fragment route re-deals live for the fetch path; the export
snapshots the tuned assignments (mode + per-node splits) into
build_plan_assignments; the plan detail renders them pinned and
read-only. Flags compose slice 2's eligibility vocabulary — an
out-of-corp participant carries the distribution step on their chip,
never a gate."""

import re
from urllib.parse import parse_qs, urlparse

import respx
from sqlalchemy import select

from app.models import BuildPlan, BuildPlanAssignment, BuildPlanNode
from app.plans import parse_assignment_state
from tests.conftest import token_response
from tests.test_planner_chain import chain_db  # noqa: F401 (fixture)
from tests.test_planner_plan import planner_db  # noqa: F401 (fixture)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
MAIN = 1234
CORP_MEMBER = 5678
OUT_OF_CORP = 9999


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


def _cpg_deal_href(text: str) -> str:
    """The rendered chip href that excludes Corp Mate from the CPG node
    (the one mfg node both pool members gate onto — the Typhoon's
    level-3 stand-in gate excludes the mate) — discovered from the
    page so the test never pins phase numbering."""
    match = re.search(r'href="(/planner/plan\?[^"]*deal=20410\.\d+-5678[^"]*)"', text)
    assert match, "no CPG deal chip rendered"
    return match.group(1).replace("&amp;", "&")


# --- State parsing --------------------------------------------------------------------


def test_parse_assignment_state():
    """`mode` is a named value (absence/garbage = throughput); `deal`
    params are one exclusion each (`type_id.phase-character_id`),
    garbage dropping silently — the server stays authoritative over
    link construction."""

    class Params:
        def __init__(self, values):
            self.values = values

        def get(self, key, default=""):
            return self.values.get(key, default)

        def getlist(self, key):
            return self.values.get(key, [])

    mode, exclusions = parse_assignment_state(
        Params({"mode": "efficiency", "deal": ["644.4-5678", "20410.3-1234"]})
    )
    assert mode == "efficiency"
    assert exclusions == {(644, 4): {5678}, (20410, 3): {1234}}

    mode, exclusions = parse_assignment_state(
        Params({"mode": "nonsense", "deal": ["644.4-5678", "bogus", "644-5678"]})
    )
    assert mode == "throughput"
    assert exclusions == {(644, 4): {5678}}

    mode, exclusions = parse_assignment_state(Params({}))
    assert mode == "throughput"
    assert exclusions == {}


# --- The calculated page's section ----------------------------------------------------


@respx.mock
async def test_plan_page_renders_job_allocation(client, chain_db):  # noqa: F811
    await _login(client)
    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    text = response.text
    assert 'id="job-allocation"' in text
    assert "Job allocation" in text
    # The mode control: two chips, throughput selected by default.
    assert 'data-mode="throughput"' in text
    assert 'data-mode="efficiency"' in text
    # The pool's chips render per node (the default pool is the corp's
    # two members; the reaction node nobody gates onto surfaces
    # unassigned, never dropped).
    assert "Test Pilot" in text and "Corp Mate" in text
    assert "unassigned" in text
    # The Typhoon node: pool 2 (both mfg ceilings are base 1) sizes 10
    # mpl-capped runs into 2 jobs, one per builder.
    assert "2 jobs" in text


@respx.mock
async def test_exclusion_redeals_the_node(client, chain_db):  # noqa: F811
    """The chip's native-link fallback: following the rendered href
    excludes that character from the node — the jobs re-deal to the
    remaining builder, the state serializes (the export form gains the
    deal hidden input), and nothing else moves."""
    await _login(client)
    page = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    href = _cpg_deal_href(page.text)

    response = await client.get(href)

    assert response.status_code == 200
    # The exclusion serializes into the export form.
    assert re.search(
        r'<input type="hidden" name="deal" value="20410\.\d+-5678">', response.text
    )
    # The CPG row now names only Test Pilot (Corp Mate's chip renders
    # unselected, the assignment lines name the sole builder).
    section = response.text.split('id="job-allocation"', 1)[1]
    cpg = re.search(r"Capital Power Generator</td>.*?</tr>", section, re.S)
    assert cpg, "no CPG row in the allocation section"
    lines = re.findall(r'<div class="assignment-row">.*?</div>', cpg.group(0), re.S)
    assert lines, "no assignment lines on the CPG row"
    joined = "".join(lines)
    assert "Test Pilot" in joined
    assert "Corp Mate" not in joined


@respx.mock
async def test_mode_efficiency_serializes(client, chain_db):  # noqa: F811
    await _login(client)
    response = await client.get(
        "/planner/plan", params={"target": 644, "qty": 10, "mode": "efficiency"}
    )
    assert response.status_code == 200
    # The Efficiency chip renders selected; the export form carries it.
    assert (
        'class="chip-button mode-chip selected" data-mode="efficiency"' in response.text
    )
    assert '<input type="hidden" name="mode" value="efficiency">' in response.text


@respx.mock
async def test_out_of_corp_chip_flag(client, chain_db):  # noqa: F811
    """An out-of-corp participant's chip carries the distribution-step
    flag — a flag, never a gate (the never-silently-assigned rule)."""
    await _login(client)
    response = await client.get(
        "/planner/plan",
        params={"target": 644, "qty": 10, "p": [MAIN, OUT_OF_CORP]},
    )
    assert response.status_code == 200
    section = response.text.split('id="job-allocation"', 1)[1]
    assert "Outsider" in section
    assert "out-of-corp" in section


@respx.mock
async def test_allocation_fragment_redeals(client, chain_db):  # noqa: F811
    """The fetch path: the fragment route returns the re-dealt section
    as JSON (html + the page query string + the state pairs for the
    export form's hidden inputs)."""
    await _login(client)
    page = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    href = _cpg_deal_href(page.text)
    fragment_url = href.replace("/planner/plan", "/planner/allocation")

    response = await client.get(fragment_url, headers={"X-Requested-With": "fetch"})

    assert response.status_code == 200
    payload = response.json()
    assert 'id="job-allocation"' in payload["html"]
    assert "deal=20410" in payload["qs"]
    assert ["mode", "efficiency"] not in payload["pairs"]
    assert ["deal", re.search(r"deal=(20410\.\d+-5678)", payload["qs"]).group(1)] in (
        payload["pairs"]
    )
    cpg = re.search(r"Capital Power Generator</td>.*?</tr>", payload["html"], re.S)
    lines = re.findall(r'<div class="assignment-row">.*?</div>', cpg.group(0), re.S)
    joined = "".join(lines)
    assert "Test Pilot" in joined
    assert "Corp Mate" not in joined


# --- The export snapshot and the pinned detail ----------------------------------------


@respx.mock
async def test_export_persists_assignments(client, chain_db, db_session):  # noqa: F811
    await _login(client)
    page = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    deal = re.search(r"deal=(20410\.\d+-5678)", _cpg_deal_href(page.text)).group(1)
    response = await client.post(
        "/plans",
        data={
            "target": 644,
            "qty": 10,
            "mode": "efficiency",
            "deal": deal,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1])

    plan = await db_session.get(BuildPlan, plan_id)
    assert plan.assignment_mode == "efficiency"
    rows = (
        (
            await db_session.execute(
                select(BuildPlanAssignment).where(BuildPlanAssignment.plan_id == plan_id)
            )
        )
        .scalars()
        .all()
    )
    assert rows, "no assignment rows snapshotted"
    nodes = {
        node.id: node
        for node in (
            await db_session.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan_id)
            )
        ).scalars()
    }
    cpg_node = next(node for node in nodes.values() if node.type_id == 20410)
    cpg_rows = [row for row in rows if row.node_id == cpg_node.id]
    # The exclusion rode into the export: the CPG node's jobs all
    # pinned to Test Pilot.
    assert cpg_rows
    assert {row.character_id for row in cpg_rows} == {MAIN}
    assert sum(row.jobs for row in cpg_rows) == cpg_node.jobs
    # The exclusion is per-node: the other nodes still snapshot (the
    # fuel block and the Typhoon gate onto Test Pilot alone in this
    # fixture — the mate's only shareable node was the CPG).
    fuel_rows = [row for row in rows if nodes[row.node_id].type_id == 4100]
    assert fuel_rows and {row.character_id for row in fuel_rows} == {MAIN}


@respx.mock
async def test_plan_detail_renders_pinned_allocation(client, chain_db):  # noqa: F811
    """The detail renders the pinned assignments read-only — the same
    section shape, no chips, no fragment wiring."""
    await _login(client)
    response = await client.post(
        "/plans", data={"target": 644, "qty": 10}, follow_redirects=False
    )
    plan_id = int(response.headers["location"].rsplit("/", 1)[1])

    response = await client.get(f"/plans/{plan_id}")

    assert response.status_code == 200
    text = response.text
    assert "Job allocation" in text
    section = text.split("Job allocation", 1)[1]
    assert "assignment-row" in section
    assert "Test Pilot" in section
    # Read-only: no deal chips, no mode links, no fragment wiring.
    assert "deal-chip" not in section
    assert "mode-chip" not in section
    assert "assignment.js" not in section
    # The reaction node nobody gates onto stays visible, unassigned.
    assert "unassigned" in section
