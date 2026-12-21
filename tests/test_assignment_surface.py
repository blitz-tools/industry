"""M9 9b slice 2 tests: the user-editable assignment surface. The
calculated plan page renders the engine's suggestion FOLDED into the
Reverse chain's node rows (the owner's 2026-12-04 direction): per-node
character chips and assignment lines on each row's second line, the
distribution mode in the chain's tools strip — every chip a plain
native link riding planner.js's in-main swap, so a re-deal re-renders
the whole page state. The export snapshots the tuned assignments
(mode + per-node splits) into build_plan_assignments; the plan detail
renders the pinned facts read-only in its Wave installs section.
Flags compose slice 2's eligibility vocabulary — an out-of-corp
participant carries the distribution step on their chip, never a
gate."""

import re
from urllib.parse import parse_qs, urlparse

import respx
from sqlalchemy import select

from app.esi.assets import OWNER_CHARACTER
from app.models import BuildPlan, BuildPlanAssignment, BuildPlanNode, Skill
from app.plans import parse_assignment_state, parse_sourcing_state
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

    # #378's three positions: the balanced middle is a real mode now.
    mode, _ = parse_assignment_state(Params({"mode": "balanced"}))
    assert mode == "balanced"

    mode, exclusions = parse_assignment_state(
        Params({"mode": "nonsense", "deal": ["644.4-5678", "bogus", "644-5678"]})
    )
    assert mode == "throughput"
    assert exclusions == {(644, 4): {5678}}

    mode, exclusions = parse_assignment_state(Params({}))
    assert mode == "throughput"
    assert exclusions == {}


def test_parse_sourcing_state():
    """The pre-render purchase markings (#211): each `buy` param is one
    node, `type_id.phase` — the deal param's shape, keyed by the node
    unit; garbage drops silently; absence means Build everywhere."""

    class Params:
        def __init__(self, values):
            self.values = values

        def get(self, key, default=""):
            return self.values.get(key, default)

        def getlist(self, key):
            return self.values.get(key, [])

    sourcing = parse_sourcing_state(
        Params({"buy": ["16672.2", "20410.3"]})
    )
    assert sourcing == {(16672, 2): "purchase", (20410, 3): "purchase"}

    sourcing = parse_sourcing_state(
        Params({"buy": ["bogus", "644", ".2", "20410.3"]})
    )
    assert sourcing == {(20410, 3): "purchase"}

    assert parse_sourcing_state(Params({})) == {}


def test_sourcing_state_serializes_into_links():
    """The markings serialize as one `buy` param per purchase-marked
    node — the state both the page links and the export form carry
    (the deal-param round trip)."""
    from app.plans import state_pairs

    sourcing = {(20410, 3): "purchase", (16672, 2): "purchase"}
    pairs = state_pairs(
        644, 10, None, {}, None, sourcing=sourcing
    )
    buy_pairs = [value for key, value in pairs if key == "buy"]
    assert buy_pairs == ["16672.2", "20410.3"]  # sorted, stable

    # Build-marked keys (the only other state) never serialize —
    # absence means Build.
    pairs = state_pairs(
        644, 10, None, {}, None, sourcing={(644, 4): "build"}
    )
    assert not [key for key, _ in pairs if key == "buy"]


def test_buffer_state_round_trips():
    """#413's `buf` state: the parse (absent = no buffer — no empty
    sentinel needed, staging nothing IS the empty state) and the
    link/form serialization (one `buf` per staged ref, carried beside
    `src` through every state_qs link and the export form)."""
    from app.plans import parse_buffer_sources, state_pairs

    class Params:
        def __init__(self, params):
            self._params = params

        def getlist(self, key):
            return self._params.get(key, [])

    assert parse_buffer_sources(Params({})) == []
    assert parse_buffer_sources(Params({"buf": ["office:8000"]})) == [
        "office:8000"
    ]
    # Blank values drop — a hand-built link degrades, never 500s.
    assert parse_buffer_sources(Params({"buf": ["", "office:8000"]})) == [
        "office:8000"
    ]
    pairs = state_pairs(
        644,
        10,
        None,
        {},
        None,
        buffer_sources=["office:8000", "division:8000:1"],
    )
    assert [value for key, value in pairs if key == "buf"] == [
        "office:8000",
        "division:8000:1",
    ]
    # No staged buffer serializes nothing — absence means none.
    pairs = state_pairs(644, 10, None, {}, None)
    assert not [key for key, _ in pairs if key == "buf"]


def test_move_state_round_trips():
    """#413's Move verdict state: the `mv` params parse beside `buy`
    (purchase at the market, move from the staged buffer — the same
    (type_id, phase) node keys) and serialize into every state_qs
    link and the export form."""
    from app.plans import parse_sourcing_state, state_pairs

    class Params:
        def __init__(self, params):
            self._params = params

        def getlist(self, key):
            return self._params.get(key, [])

    sourcing = parse_sourcing_state(
        Params({"buy": ["16672.2"], "mv": ["20410.3"]})
    )
    assert sourcing == {(16672, 2): "purchase", (20410, 3): "move"}
    # Malformed values drop; absence means Build.
    assert parse_sourcing_state(Params({"mv": ["bogus", "4100.1"]})) == {
        (4100, 1): "move"
    }
    assert parse_sourcing_state(Params({})) == {}
    # The serialization: one mv param per move-marked node, sorted.
    pairs = state_pairs(
        644,
        10,
        None,
        {},
        None,
        sourcing={(20410, 3): "move", (16672, 2): "move", (644, 4): "purchase"},
    )
    assert [value for key, value in pairs if key == "mv"] == [
        "16672.2",
        "20410.3",
    ]
    assert [value for key, value in pairs if key == "buy"] == ["644.4"]


def test_type_move_state_round_trips():
    """#413's type-keyed Move state: the DOTLESS `mv` params parse as
    the raw-line and invention-input markings (one type id each, never
    a (type, phase) node key — the recorded design call) beside the
    dotted node markings, and serialize into every state_qs link and
    the export form beside them."""
    from app.plans import parse_sourcing_state, parse_type_moves, state_pairs

    class Params:
        def __init__(self, params):
            self._params = params

        def getlist(self, key):
            return self._params.get(key, [])

    params = Params({"mv": ["4102", "16672.2", "bogus", "20410"]})
    # The dotless half keys by type; the dotted half stays the node
    # markings' own parse; malformed values drop silently.
    assert parse_type_moves(params) == {4102, 20410}
    assert parse_sourcing_state(params) == {(16672, 2): "move"}
    assert parse_type_moves(Params({})) == set()
    # The serialization: one dotless mv per move-marked type, sorted,
    # riding beside the node markings' dotted forms.
    pairs = state_pairs(
        644,
        10,
        None,
        {},
        None,
        sourcing={(16672, 2): "move"},
        raw_moves={20410, 4102},
    )
    assert [value for key, value in pairs if key == "mv"] == [
        "16672.2",
        "4102",
        "20410",
    ]


# --- The calculated page's section ----------------------------------------------------


@respx.mock
async def test_plan_page_renders_job_allocation(client, chain_db):  # noqa: F811
    """The deal folds into the chain's node rows: no standalone
    section, the mode chips in the tools strip, the per-node chips and
    assignment lines on each row's second line, and the wall-time
    readout beside the controls."""
    await _login(client)
    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    text = response.text
    assert "Job allocation" not in text
    assert 'class="node-deal"' in text
    # The mode control rides the chain's tools strip, throughput
    # selected by default; the wall-time readout sits beside it.
    assert 'data-mode="throughput"' in text
    assert 'data-mode="efficiency"' in text
    assert "wall time" in text
    # The pool's chips render per node (the default pool is the corp's
    # two members; the reaction node nobody gates onto surfaces
    # unassigned on its row, never dropped).
    chain_section = text.split('data-section="Reverse chain"', 1)[1]
    assert "Test Pilot" in chain_section and "Corp Mate" in chain_section
    assert "unassigned" in chain_section
    # The shared node (the CPG) deals across both builders, copy-bound
    # (issue #219): the pool's two copies clamp the job sizes (5 and 6
    # runs) and the 146-run shortfall rides a remainder job — Test
    # Pilot one job, Corp Mate the other two.
    assert re.search(r"assignment-row\">Test Pilot — 1 job", chain_section)
    assert re.search(r"assignment-row\">Corp Mate — 2 jobs", chain_section)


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
    # The CPG node's deal now names only Test Pilot (Corp Mate's chip
    # renders unselected, the assignment lines name the sole builder).
    cpg = re.search(
        r"Capital Power Generator.*?node-deal.*?</div>\s*</div>", response.text, re.S
    )
    assert cpg, "no CPG deal line in the chain"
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
    # The Profit chip (the efficiency end under its slider name) renders
    # selected; the export form carries the engine's mode value.
    assert (
        'class="chip-button mode-chip selected" data-mode="efficiency"' in response.text
    )
    assert '<input type="hidden" name="mode" value="efficiency">' in response.text


@respx.mock
async def test_slider_renders_three_positions(client, chain_db):  # noqa: F811
    """The profit-vs-throughput control (M9 9e; the balanced middle went
    real with #378's computable threshold): three positions in the tools
    strip — Profit / Balanced / Throughput in that order, every position
    a working native link (the chip picks the profit-loss threshold the
    shape calculator enforces per node; the export form carries the
    engine's mode value)."""
    await _login(client)
    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    text = response.text
    # The order: Profit, then Balanced, then Throughput (selected by
    # default).
    profit = text.index('data-mode="efficiency"')
    balanced = text.index('data-mode="balanced"')
    throughput = text.index('data-mode="throughput"')
    assert profit < balanced < throughput
    # Every position is a working link carrying the posture's semantics.
    for key in ("efficiency", "balanced", "throughput"):
        chip = re.search(
            rf'<a class="chip-button mode-chip[^"]*" data-mode="{key}"[^>]*>.*?</a>',
            text,
            re.S,
        )
        assert chip, f"no {key} chip rendered"
        assert "href=" in chip.group(0)
        assert 'aria-disabled' not in chip.group(0)
    assert "free parallelism" in text  # the Profit posture's title
    assert "5% of the plan" in text  # the Balanced posture's title
    assert "maximum parallelism" in text.lower()  # Throughput's title
    # The export form serializes the selected mode (absence means
    # throughput — the state-pairs rule).
    assert '<input type="hidden" name="mode"' not in text


@respx.mock
async def test_slider_ends_move_the_same_nodes_work(client, chain_db, db_session):  # noqa: F811
    """M9's validation criterion of record: the slider's two ends
    demonstrably move the same node's work — the efficiency end
    concentrates a single-job node on the more-skilled builder, the
    throughput end deals the same job to the round-robin's next
    character. The in-corp pool's identical live profiles can't show
    this; the seeded sheet is the pin. Setup: Corp Mate gains the
    Typhoon's level-3 stand-in gate (two registered characters of
    DIFFERING skills — Test Pilot holds Industry 5 + Advanced Industry
    5, Corp Mate Industry 5 only). The mode difference shows on the
    CPG's copy-bound deal (issue #219: the pool's two copies clamp the
    job sizes, the shortfall rides a remainder — three jobs): at qty 1
    throughput spreads them round-robin (Test Pilot one, Corp Mate
    two) while efficiency concentrates on the heavier builder (Test
    Pilot two, Corp Mate one) — the same node's work, moved by the
    control alone. The Typhoon's single job lands on Test Pilot either
    way (the cursor arrives even: the fuel block's one job plus the
    CPG's three)."""
    db_session.add(
        Skill(
            owner_type=OWNER_CHARACTER,
            owner_id=CORP_MEMBER,
            skill_id=22242,
            trained_skill_level=3,
            active_skill_level=3,
            skillpoints_in_skill=3000,
        )
    )
    await db_session.commit()
    await _login(client)

    def deal_lines(text: str, name: str) -> str:
        match = re.search(
            rf"{name}</span>.*?node-deal.*?</div>\s*</div>", text, re.S
        )
        assert match, f"no {name} deal line in the chain"
        return "".join(
            re.findall(r'<div class="assignment-row">.*?</div>', match.group(0), re.S)
        )

    # The throughput end: the CPG's three jobs spread round-robin.
    throughput = await client.get("/planner/plan", params={"target": 644, "qty": 1})
    assert throughput.status_code == 200
    cpg = deal_lines(throughput.text, "Capital Power Generator")
    assert "Test Pilot — 1 job" in cpg
    assert "Corp Mate — 2 jobs" in cpg
    assert "Test Pilot — 1 job" in deal_lines(throughput.text, "Typhoon")

    # The efficiency end: the same node's work concentrates on the
    # more-skilled builder — Test Pilot's weight (1 ÷ 0.68) takes the
    # larger share of the jobs.
    profit = await client.get(
        "/planner/plan", params={"target": 644, "qty": 1, "mode": "efficiency"}
    )
    assert profit.status_code == 200
    cpg = deal_lines(profit.text, "Capital Power Generator")
    assert "Test Pilot — 2 jobs" in cpg
    assert "Corp Mate — 1 job" in cpg
    assert "Corp Mate" not in deal_lines(profit.text, "Typhoon")


def test_assignment_flag_precedence():
    """The chip-flag vocabulary's precedence, pinned at the unit (the
    route fixtures hold no out-of-corp character who passes a node
    gate, so the flag itself never renders there): out-of-corp leads —
    the distribution step matters before any reach verdict — then the
    pool's remote reach, same-system reading as no flag at all."""
    from types import SimpleNamespace

    from app.routes.planner import _assignment_flag

    out_of_corp = SimpleNamespace(
        in_corp=False, remote={"manufacturing": SimpleNamespace(verdict="same-system")}
    )
    assert _assignment_flag(out_of_corp, "manufacturing") == "out-of-corp"

    reach = SimpleNamespace(
        in_corp=True, remote={"manufacturing": SimpleNamespace(verdict="out-of-range")}
    )
    assert _assignment_flag(reach, "manufacturing") == "out-of-range"

    local = SimpleNamespace(
        in_corp=True, remote={"manufacturing": SimpleNamespace(verdict="same-system")}
    )
    assert _assignment_flag(local, "manufacturing") is None


@respx.mock
async def test_large_pool_collapses_unassigned_chips(client, chain_db):  # noqa: F811
    """The scale guard (the owner's 2026-12-04 direction): the chips
    that ARE the deal stay inline, but past the inline threshold the
    participants NOT in a node's split collapse behind a "+N more"
    disclosure — a large roster never wraps every node row into walls
    of chips. Small pools render flat, exactly as before."""
    from datetime import timedelta

    from app.db import utc_now
    from app.models import Character

    # Four more corp members with no skill sheets — ineligible for
    # every node, so the fuel node (gated onto Test Pilot alone)
    # carries four not-assigned chips past the threshold of three.
    tokens = dict(
        owner_hash="owner-scale",
        scopes="publicData",
        access_token="tok",
        access_token_expires_at=utc_now() + timedelta(minutes=30),
        refresh_token="R",
    )
    chain_db.add_all(
        [
            Character(
                character_id=9100 + index,
                name=f"Scale Member {index}",
                corporation_id=98000001,
                **tokens,
            )
            for index in range(1, 5)
        ]
    )
    await chain_db.commit()

    await _login(client)
    response = await client.get(
        "/planner/plan",
        params={"target": 644, "qty": 10, "p": [MAIN, 9101, 9102, 9103, 9104]},
    )
    assert response.status_code == 200
    text = response.text
    assert '<details class="deal-more">' in text
    assert "+4 more" in text
    # The assigned chip and its assignment line stay inline outside
    # the disclosure.
    fuel = re.search(r"Test Fuel Block.*?node-deal.*?</div>\s*</div>", text, re.S)
    assert fuel, "no fuel node deal line"
    assert "assignment-row\">Test Pilot" in fuel.group(0)
    assert "Scale Member" not in fuel.group(0).split('<details class="deal-more">')[0]

    # Small pools stay flat: a two-member pool carries no disclosure
    # at all (the bare default pool would now include the scale
    # members — correctly, they ARE corp members).
    plain = await client.get(
        "/planner/plan",
        params={"target": 644, "qty": 10, "p": [MAIN, CORP_MEMBER]},
    )
    assert "deal-more" not in plain.text


@respx.mock
async def test_deal_chip_flags(client, chain_db):  # noqa: F811
    """The folded deal chips carry the eligibility flag vocabulary — a
    flag, never a gate (the never-silently-assigned rule): an
    unlocated participant's chip shows the remote verdict beside
    their name (this fixture's honest state), and a participant who
    fails a node's gate renders an inert chip with the gap count in
    its hover."""
    await _login(client)
    response = await client.get(
        "/planner/plan",
        params={"target": 644, "qty": 10, "p": [MAIN, OUT_OF_CORP]},
    )
    assert response.status_code == 200
    section = response.text.split('data-section="Reverse chain"', 1)[1]
    assert "Outsider" in section
    assert "location-unknown" in section
    assert 'deal-chip ineligible' in section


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
    # pinned to Test Pilot. The dealt count is the COPY-BOUND deal
    # (issues #219, #333): every copy installs one clamped job (6 and
    # 5) and the true shortfall rides one trailing job (157 − 11 =
    # 146 — the old even-split sizing consumed only the first copy and
    # hid the 5-run one behind a bigger remainder). #378's convergence
    # bills the dealt shape, so the node's jobs column now EQUALS the
    # dealt count (the old test read one mpl-arithmetic job + 2 — the
    # bill and the deal agree by construction now).
    assert cpg_rows
    assert {row.character_id for row in cpg_rows} == {MAIN}
    assert sum(row.jobs for row in cpg_rows) == cpg_node.jobs == 3
    # The exclusion is per-node: the other nodes still snapshot (the
    # fuel block and the Typhoon gate onto Test Pilot alone in this
    # fixture — the mate's only shareable node was the CPG).
    fuel_rows = [row for row in rows if nodes[row.node_id].type_id == 4100]
    assert fuel_rows and {row.character_id for row in fuel_rows} == {MAIN}


@respx.mock
async def test_plan_detail_renders_pinned_allocation(client, chain_db):  # noqa: F811
    """The detail renders the pinned assignment facts in the Wave
    installs section (the owner's 2026-12-04 review call: the detail's
    Job allocation section dropped — the phase tree and install cards
    carry the who-builds-what) — the distribution mode reads in the
    section meta, the assigned work shows as install cards, and the
    reaction node nobody gates onto surfaces unassigned. No chips, no
    mode links, no fragment wiring."""
    await _login(client)
    response = await client.post(
        "/plans", data={"target": 644, "qty": 10}, follow_redirects=False
    )
    plan_id = int(response.headers["location"].rsplit("/", 1)[1])

    response = await client.get(f"/plans/{plan_id}")

    assert response.status_code == 200
    text = response.text
    assert "Job allocation" not in text
    assert 'id="wave-installs"' in text
    section = text.split('id="wave-installs"', 1)[1]
    section = section.split('id="plan-tab-materials"', 1)[0]
    assert "Pinned at export under the Throughput distribution" in section
    assert "Test Pilot" in section  # the install cards carry the split
    # Read-only: no deal chips, no mode links, no fragment wiring.
    assert "deal-chip" not in section
    assert "mode-chip" not in section
    assert "assignment.js" not in section
    # The reaction node nobody gates onto stays visible, unassigned.
    assert "unassigned" in section
