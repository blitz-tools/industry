"""Planner route tests (M4): auth gates, the search JSON feed, the
planner page's URL-state semantics (target validity, qty clamping,
participants, facility defaults), and the calculated plan page. The
planner_db fixture (tests/test_planner_plan.py) seeds the world these
render against; SSO login drives the same callback the other route
suites use."""

import re
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse

import respx
from sqlalchemy import delete, select, text

from app.db import utc_now
from app.esi.assets import OWNER_CORPORATION
from app.models import (
    Asset,
    AssetName,
    Blueprint,
    BuildPlan,
    BuildPlanNode,
    MarketHistory,
    MarketOrder,
    SyncHub,
    UniverseGroup,
    UniverseType,
)
from app.plans import GATE_CHIP_BUDGET, gate_chip
from tests.conftest import token_response
from tests.test_planner_chain import (  # noqa: F401  (fixtures)
    PANTHER,
    chain_db,
    invention_chain_db,
)
from tests.test_planner_plan import (  # noqa: F401  (fixture)
    CORP_MEMBER,
    MAIN,
    planner_db,
)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


async def test_planner_requires_auth(client):
    response = await client.get("/planner", follow_redirects=False)
    assert response.status_code == 302


async def test_planner_search_requires_auth(client):
    response = await client.get("/planner/search", params={"q": "typh"})
    assert response.status_code == 403
    assert (response.json())["entries"] == []


async def test_plan_page_requires_auth(client):
    response = await client.get("/planner/plan", follow_redirects=False)
    assert response.status_code == 302


@respx.mock
async def test_planner_bare_page_is_search_only(client, planner_db):  # noqa: F811
    await _login(client)
    response = await client.get("/planner")
    assert response.status_code == 200
    assert "Find a target" in response.text
    assert "Target build" not in response.text  # sections appear on selection
    assert "5,014" not in response.text  # the live count, never a constant
    # The planning-journey position bar: position 1 current, the three
    # steps named, one line of readout.
    assert "workflow-bar" in response.text
    assert "Plan of record" in response.text
    assert "1 of 3 —" in response.text
    pattern = (
        r'workflow-step current"[^>]*>\s*<span class="workflow-dot">'
        r"</span>\s*<span class=\"workflow-label\">Planner</span>"
    )
    assert re.search(pattern, response.text)


@respx.mock
async def test_planner_search_feed(client, planner_db):  # noqa: F811
    await _login(client)
    response = await client.get("/planner/search", params={"q": "typh"})
    assert response.status_code == 200
    entries = (response.json())["entries"]
    assert [entry["type_name"] for entry in entries] == [
        "Typhoon",
        "Typhoon Fleet Issue",
    ]
    typhoon = entries[0]
    assert typhoon["type_id"] == 644
    assert typhoon["blueprint_name"] == "Typhoon Blueprint"
    assert typhoon["owned_originals"] == 1
    # The truncation flag the dropdown's footer reads (2026-12-06
    # review direction: every match returns, the box scrolls, a capped
    # result set states itself).
    assert (response.json())["capped"] is False

    # Match From Inventory filters to owned products.
    response = await client.get(
        "/planner/search", params={"q": "typh", "owned": "1"}
    )
    assert [entry["type_name"] for entry in (response.json())["entries"]] == [
        "Typhoon"
    ]


@respx.mock
async def test_planner_with_target_renders_tiers(client, planner_db):  # noqa: F811
    await _login(client)
    response = await client.get("/planner", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    assert "Target build" in response.text
    # The workflow-review order (the owner's 2026-12-04 story): find →
    # target → REQUIREMENTS (the feasibility read) → plan setup →
    # Calculate — the feasibility tiers lead the setup controls.
    text = response.text
    assert text.index("1 · Find a target") < text.index("2 · Target build")
    assert text.index("2 · Target build") < text.index("3 · Requirements")
    assert text.index("3 · Requirements") < text.index("4 · Plan setup")
    assert text.index("4 · Plan setup") < text.index('id="calculate-link"')
    # The depth-1 tiers: the producer blueprint, the buildable input,
    # the raw input with its adjusted quantity (the golden chain).
    assert "Typhoon Blueprint" in response.text
    assert "Capital Power Generator" in response.text
    assert "68,571,360" in response.text
    assert "Tritanium" in response.text
    # The owned-copies overlay and the Calculate bar.
    assert "Owned copies of Typhoon Blueprint" in response.text
    assert "Calculate" in response.text
    # Participants: the default pool (corp members) with the main.
    assert "Test Pilot" in response.text and "Corp Mate" in response.text

    # #413: the staged buffer refs ride Calculate (the owner's live
    # find — the entry page's ticks dropped at the hop because this
    # link's state_qs passed the sources positionally; the buffer now
    # threads beside them).
    buffered = await client.get(
        "/planner",
        params=[("target", 644), ("qty", 10), ("buf", "office:8000")],
    )
    assert buffered.status_code == 200
    assert "buf=office%3A8000" in buffered.text


@respx.mock
async def test_planner_owned_copies_plan_chips(client, planner_db):  # noqa: F811
    """#187's overlay chips: the owned-copies rows deep-link into the
    planner at the same target — a BPO at 1 (unlimited runs, the count
    is the owner's to step up), a BPC at its max target (remaining
    runs × products-per-run). The one-vocabulary rule: the blueprints
    pages' twin."""
    from app.esi.assets import OWNER_CORPORATION
    from app.models import Blueprint

    await _login(client)
    # A 10-run BPC joins the pool's Typhoon original.
    planner_db.add(
        Blueprint(
            owner_type=OWNER_CORPORATION,
            owner_id=98000001,
            item_id=1002,
            type_id=998,
            location_id=60003743,
            location_flag="CorpSAG2",
            quantity=-2,
            runs=10,
            material_efficiency=0,
            time_efficiency=0,
        )
    )
    await planner_db.commit()

    response = await client.get("/planner", params={"target": 644})
    assert response.status_code == 200
    # The original loads at 1 — the planner's default count, no qty.
    assert 'href="/planner?target=644"' in response.text
    assert "Plan ×1" in response.text
    # The copy loads at its max target: 10 runs × 1 per run.
    assert "href=\"/planner?target=644&amp;qty=10\"" in response.text
    assert "Plan ×10" in response.text


@respx.mock
async def test_planner_invalid_target_redirects(client, planner_db):  # noqa: F811
    await _login(client)
    response = await client.get("/planner", params={"target": 34}, follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/planner"


@respx.mock
async def test_planner_clamps_qty(client, planner_db):  # noqa: F811
    await _login(client)
    response = await client.get("/planner", params={"target": 644, "qty": 0})
    assert response.status_code == 200
    assert "×1" in response.text  # qty floor is 1


@respx.mock
async def test_planner_participants_param(client, planner_db):  # noqa: F811
    await _login(client)
    # An explicit empty pool: the `?p=` sentinel means nobody.
    response = await client.get("/planner", params={"target": 644, "p": ""})
    assert response.status_code == 200
    # No gate-holding participant remains for the time readout.
    response = await client.get("/planner/plan", params={"target": 644, "p": ""})
    assert response.status_code == 200
    assert "No participants in the pool" in response.text

    # An explicit single-participant pool narrows the time table.
    response = await client.get("/planner/plan", params={"target": 644, "p": MAIN})
    assert response.status_code == 200
    assert "Corp Mate" not in response.text


@respx.mock
async def test_plan_page_renders_calculation(client, planner_db):  # noqa: F811
    await _login(client)
    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    assert "Build Plan — Typhoon ×10" in response.text
    assert "Draft" in response.text
    # The golden values from the plan suite: adjusted materials, the
    # install cost (the EIV composition — gross + the EIV-read
    # taxes), and the per-participant time table.
    assert "68,571,360" in response.text
    assert "10,676,573.88" in response.text
    assert "48,568" in response.text or "13.5 h" in response.text
    assert "Test Pilot" in response.text


@respx.mock
async def test_plan_page_without_target_redirects(client, planner_db):  # noqa: F811
    await _login(client)
    response = await client.get("/planner/plan", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/planner"


def test_gate_chip_bounds_the_missing_list():
    """The Target gate chip's bound: whole skill names up to the
    character budget — always the first, so the chip never renders
    empty — with the rest counted behind the "…X more" link. The
    badge is nowrap, so this bound is what keeps a long missing list
    from stretching the participants table past its card."""
    # Short lists render whole — no collapse, no link.
    assert gate_chip([]) == ([], 0)
    assert gate_chip(["Advanced Industry 3"]) == (["Advanced Industry 3"], 0)
    inline, hidden = gate_chip(["Industry 1", "Jury Rigging 5"])
    assert len(", ".join(inline)) <= GATE_CHIP_BUDGET
    assert hidden == 0
    # A fresh alt's five-skill gate collapses: whole names up to the
    # budget, the rest counted — never a mid-word cut.
    missing = [
        "Amarr Encryption Methods 5",
        "High Energy Physics 4",
        "Minmatar Starship Engineering 4",
        "Advanced Industry 3",
        "Industry 1",
    ]
    assert gate_chip(missing) == (["Amarr Encryption Methods 5"], 4)
    # The first name always renders, even past the budget alone.
    long_name = "Advanced Medium Ship Construction 4"
    assert gate_chip([long_name, "Industry 1"]) == ([long_name], 1)


@respx.mock
async def test_plan_page_participants_gate_chip_collapses(client, chain_db):  # noqa: F811
    """The participants table's Target gate chip bounds its missing
    list: whole names up to the budget inline, the rest behind the
    "…X more" link to that character's training card — and the
    exported plan of record renders the same chip (the two surfaces
    agree). Without the bound the nowrap badge stretches the whole
    table past its card."""
    await _login(client)
    # A fresh alt's gate: the Typhoon's blueprint also demands three
    # long-named skills nobody in the pool holds — the pool's members
    # now miss several skills, far past the chip budget.
    await chain_db.execute(
        text(
            "INSERT INTO sde_industryActivitySkills VALUES"
            " (998, 1, 23087, 5), (998, 1, 11433, 4), (998, 1, 11445, 4)"
        )
    )
    await chain_db.commit()

    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    page = response.text
    # The bounded chip: the first name inline, then immediately the
    # "…X more" link — a second name never renders inline, which is
    # what keeps the nowrap badge from stretching the table.
    assert re.search(
        r"missing Amarr Encryption Methods 5 <a class=\"gate-more\"", page
    )
    assert "…3 more</a>" in page
    assert 'href="/training?target=644&amp;char=5678"' in page
    # The badge's tooltip carries the full list (the hover read), the
    # training link the actionable one.
    assert (
        "Missing for the target gate: Amarr Encryption Methods 5,"
        " High Energy Physics 4" in page
    )

    # The exported plan of record renders the same bounded chip.
    export = await client.post(
        "/plans", data={"target": 644, "qty": 10}, follow_redirects=False
    )
    assert export.status_code == 303
    plan_id = export.headers["location"].rsplit("/", 1)[1]
    detail = await client.get(f"/plans/{plan_id}")
    assert detail.status_code == 200
    assert re.search(
        r"missing Amarr Encryption Methods 5 <a class=\"gate-more\"",
        detail.text,
    )
    assert "…3 more</a>" in detail.text
    assert 'href="/training?target=644&amp;char=5678"' in detail.text


@respx.mock
async def test_planner_facility_override_and_default(client, planner_db):  # noqa: F811
    """A facility param overrides the registry default; an invalid id
    falls back to it (the server never trusts link construction)."""
    from sqlalchemy import text

    await _login(client)
    base = await client.get("/planner", params={"target": 644})
    assert base.status_code == 200

    # An invalid registration id: ignored, default resolution stands.
    bogus = await client.get(
        "/planner", params={"target": 644, "manufacturing": 99999}
    )
    assert bogus.status_code == 200

    # The seeded registration's id resolves as an explicit override.
    registration_id = (
        await planner_db.execute(
            text(
                "SELECT id FROM structure_registrations"
                " WHERE activity = 'manufacturing'"
            )
        )
    ).scalar_one()
    overridden = await client.get(
        "/planner", params={"target": 644, "manufacturing": registration_id}
    )
    assert overridden.status_code == 200


@respx.mock
async def test_plan_page_renders_chain_surfaces(client, chain_db):  # noqa: F811
    """The M5 chain surfaces: the flow strip, the phase tree with
    computed stage states, the chain-wide blueprint overlay with its
    exceptions, and the acquisition table's gaps-only default (the
    office pinned — issue #225's default measures nothing)."""
    await _login(client)
    response = await client.get(
        "/planner/plan",
        params=[("target", 644), ("qty", 10), ("src", "office:8000")],
    )
    assert response.status_code == 200

    # The flow strip: one card per buildable phase, target at Phase 4.
    assert "Phase 1" in response.text and "Phase 4" in response.text
    # The phase tree: computed stage states and gating reasons.
    assert "Ready to build" in response.text and "Missing inputs" in response.text
    assert "waiting on phase 3" in response.text
    assert "no skilled character in the pool" in response.text
    # The chain-wide blueprint overlay: all four types owned, the
    # BPC-only CPG as the exception with its run-coverage shortfall.
    assert "4 / 4 blueprints owned" in response.text
    assert "Owned · BPC only" in response.text
    assert "short of the 158-run need by 147" in response.text
    # The acquisition table: Tritanium's gap shows by default (offices
    # only — the participants' personal stock stays out of the
    # breakdown entirely: unselected sources are noise there, the
    # owner's 2026-12-07 call).
    assert "Raw materials — acquisition" in response.text
    assert "Tritanium" in response.text
    assert "short 66,582,845" in response.text
    # The counted office stock still renders under the material name
    # (the raw location id — no named location in this fixture); the
    # office whole's path IS the structure.
    assert "2,000,000 8000" in response.text
    # The breakdown's not-counted parenthetical is gone (the panel
    # intro's "personal hangars not counted" selection note stays).
    assert "— not counted)" not in response.text


@respx.mock
async def test_plan_page_acquisition_toggle(client, chain_db):  # noqa: F811
    """The gaps-only default hides covered terminators; `all=1` shows
    them, and the toggle link flips the param (absence-means-default).
    The office is pinned — issue #225's default measures nothing, and
    coverage needs a selection."""
    await _login(client)
    gaps = await client.get(
        "/planner/plan",
        params=[("target", 644), ("qty", 10), ("src", "office:8000")],
    )
    assert gaps.status_code == 200
    # The covered ice product hides from the ACQUISITION table; the
    # footer counts it. (The Market panel legitimately names it — its
    # raw rows price the full walked need from zero, names joined from
    # the chain's terminators.)
    acquisition = gaps.text.split("Raw materials — acquisition", 1)[1]
    acquisition = acquisition.split("Market — build vs buy", 1)[0]
    assert "Test Ice Product" not in acquisition
    assert "1 type fully covered — hidden in this view" in gaps.text
    assert "Show all 2 types" in gaps.text

    everything = await client.get(
        "/planner/plan",
        params=[("target", 644), ("qty", 10), ("src", "office:8000"), ("all", "1")],
    )
    assert everything.status_code == 200
    assert "Test Ice Product" in everything.text
    assert "100%" in everything.text
    assert "Gaps only" in everything.text
    # The toggle link back drops the param entirely.
    assert "all=1" not in everything.text.split("Gaps only")[0][-600:]


@respx.mock
async def test_planner_renders_deepened_tiers(client, chain_db):  # noqa: F811
    """The requirement overview deepened to the full chain: every
    buildable node's blueprint, intermediates grouped by phase into
    category rows (the Raw materials tier's shape — counts and the
    largest requirement, no runs or per-node quantities until
    Calculate), and the full-chain terminators by category."""
    await _login(client)
    response = await client.get("/planner", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    # Tier 1: chain-wide blueprints (4 buildable nodes).
    assert "4 types" in response.text
    assert "4 / 4 owned" in response.text
    assert "Test Fuel Block Blueprint" in response.text
    # Tier 2: intermediates — phase group rows titled by the modal
    # invGroups name, category rows beneath (the owner's 2026-12-02
    # call: the Raw materials shape, numbers-free until Calculate).
    assert "Phase 1 — Fuel Block" in response.text
    assert "Phase 4 — Battleship" in response.text
    assert "Phase 3 — Capital Construction Components" in response.text
    # ceil(55 × 10 × 0.9 × 0.99 × 0.962) per job (the 2026-12-16
    # supersession of #332's per-run rounding)
    assert "Capital Power Generator 472" in response.text
    # No runs column (the per-node quantity lists went with it).
    assert "<th>Runs</th>" not in response.text
    # Tier 3: full-chain terminators by category.
    assert "Minerals" in response.text and "Ice products" in response.text
    assert "68,582,845" in response.text


@respx.mock
async def test_planner_tier_states_the_invention_source(client, invention_chain_db):  # noqa: F811
    """The Blueprints tier's invention-sources group (the owner's ask,
    2026-12-25): the T2 target's source blueprint reads its owned
    status up front — the summary carrying an invention-sources count
    beside the chain's, the source row badged Owned · BPO while the
    Typhoon BPO is held, and Missing once it is not — never a fact
    that lands only with the full render's copy plan."""
    await _login(client)
    page = (await client.get("/planner", params={"target": PANTHER, "qty": 5})).text
    assert "Invention — the source blueprint" in page
    assert "1 / 1 invention source" in page
    assert "Owned · BPO" in page
    assert "the copy plan invents from copies of it (Panther Blueprint)" in page
    # The chain row for the invented blueprint itself reads Invented.
    assert "not owned — BPC via invention" in page
    assert "Invented" in page
    # The source gone: the same tier states the acquisition up front.
    await invention_chain_db.execute(
        delete(Blueprint).where(Blueprint.type_id == 998)
    )
    await invention_chain_db.commit()
    gone = (
        await client.get("/planner", params={"target": PANTHER, "qty": 5})
    ).text
    assert "0 / 1 invention source" in gone
    assert "not held — Panther Blueprint invents from its BPC runs" in gone
    assert "acquire the original (ideally) or copies first" in gone


@respx.mock
async def test_blueprints_tab_invention_source(client, invention_chain_db):  # noqa: F811
    """#513 — the saved plan's Blueprints tab carries the invention
    source: the same live-status readout the entry tier and the
    calculated plan state (one shared implementation behind all
    three), never a fact left to the copy-plan surfaces. The roster's
    own convention holds — status reads the pool at render, so the
    source gone mid-flight reads Missing with the acquire-first
    wording."""
    await _login(client)
    export = await client.post(
        "/plans", data={"target": PANTHER, "qty": 5}, follow_redirects=False
    )
    plan_id = int(export.headers["location"].rsplit("/", 1)[1])
    page = (
        await client.get(f"/plans/{plan_id}", params={"tab": "blueprints"})
    ).text
    assert "Invention sources — 1 / 1 held" in page
    assert "Owned · BPO" in page
    assert "original — the copy plan invents from its copies" in page
    assert "Panther Blueprint" in page
    # The source gone: the tab states the acquisition up front.
    await invention_chain_db.execute(
        delete(Blueprint).where(Blueprint.type_id == 998)
    )
    await invention_chain_db.commit()
    gone = (
        await client.get(f"/plans/{plan_id}", params={"tab": "blueprints"})
    ).text
    assert "Invention sources — 0 / 1 held" in gone
    assert (
        "no usable path — acquire the original (ideally) or copies"
        " before the attempts" in gone
    )


@respx.mock
async def test_material_sources_selector_and_breakdown(client, chain_db):  # noqa: F811
    """The Material sources selector (`src` URL param): issue #225's
    shape — the default measures nothing (nothing pre-checked), the
    groups are per structure with the office row, the hangar divisions,
    containers nested, and the personal hangars; `src` narrows or
    widens the coverage measurement on both pages."""
    await _login(client)
    # The planner's section: the multi-select dropdown, the
    # measure-nothing box checked by default, no source pre-checked —
    # one structure group (the fixture's unnamed office renders its raw
    # id) holding the office row, the division, and the personal
    # hangars.
    planner = await client.get("/planner", params={"target": 644, "qty": 10})
    assert planner.status_code == 200
    assert 'id="material-source-select"' in planner.text
    assert 'id="src-none-box" checked' in planner.text
    assert planner.text.count('class="src-option"') >= 3
    assert 'value="office:8000"' in planner.text
    assert 'value="division:8000:1"' in planner.text
    assert 'value="office:8000" checked' not in planner.text
    assert 'value="division:8000:1" checked' not in planner.text
    assert 'value="hangar:1234:60003743"' in planner.text
    assert 'value="hangar:1234:60003743" checked' not in planner.text

    # The plan page defaults to measuring nothing — the full
    # requirement reads as the gap.
    default = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert default.status_code == 200
    assert "measured against nothing" in default.text
    assert "short 68,582,845" in default.text
    assert "— not counted)" not in default.text

    # The office pinned: the covered stock renders, the gap shrinks.
    office = await client.get(
        "/planner/plan",
        params=[("target", 644), ("qty", 10), ("src", "office:8000")],
    )
    assert office.status_code == 200
    assert "measured against 1 selected source" in office.text
    assert "short 66,582,845" in office.text

    # Opting a personal hangar in beside the office: the gap shrinks
    # by exactly it.
    main_in = await client.get(
        "/planner/plan",
        params=[
            ("target", 644), ("qty", 10),
            ("src", "office:8000"), ("src", "hangar:1234:60003743"),
        ],
    )
    assert main_in.status_code == 200
    assert "measured against 2 selected sources" in main_in.text
    assert "short 65,582,845" in main_in.text

    # The selection serializes into the planner's state (Calculate
    # carries it), and the empty sentinel still measures nothing.
    narrowed = await client.get(
        "/planner",
        params=[("target", 644), ("qty", 10), ("src", "office:8000")],
    )
    assert narrowed.status_code == 200
    assert "src=office%3A8000" in narrowed.text
    empty = await client.get(
        "/planner/plan",
        params=[("target", 644), ("qty", 10), ("src", "")],
    )
    assert empty.status_code == 200
    assert "measured against nothing" in empty.text


@respx.mock
async def test_container_sources_label_by_custom_name(client, chain_db):  # noqa: F811
    """Issue #212 slice 1: a container source labels by its synced
    custom item name (the plan-home identifier) with the type name as
    fallback — multiple containers in one hangar stay tellable apart in
    the selector and the acquisition breakdown — and containers ALWAYS
    list (empty ones included: a plan's home container is placed before
    it holds anything), while offices keep the measured-type relevance
    filter."""
    # Two corp containers in the office hangar (one named, one not) and
    # one EMPTY container, plus the universe rows that make the
    # container family detectable without contents. Committed — the
    # request session's exit rolls back the shared connection's
    # transaction (the market-selector seeding rule).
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
                item_id=9201,
                type_id=24,
                quantity=1,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=True,
            ),
            # The empty one: no contents rows, family-detected only.
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9204,
                type_id=24,
                quantity=1,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=True,
            ),
            # The named container holds Tritanium; the unnamed one ice.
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
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9203,
                type_id=4102,
                quantity=4,
                location_id=9201,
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

    # The multi-select carries all three containers nested under their
    # hangar in the structure group — including the empty one (the
    # plan-home rule) — the named one by its custom name, the unnamed
    # ones by the type-name fallback (the universe row names type 24;
    # the SDE fixture lacks it).
    planner = await client.get("/planner", params={"target": 644, "qty": 10})
    assert planner.status_code == 200
    assert "Containers in corp hangars" not in planner.text
    assert 'value="container:9200"' in planner.text
    assert "__typhoon build · 8000" in planner.text
    assert 'value="container:9201"' in planner.text
    assert 'value="container:9204"' in planner.text
    assert "Station Container · 8000" in planner.text
    assert 'class="ms-option ms-nested"' in planner.text

    # Measuring against the named container alone: the acquisition
    # breakdown's counted line names it (and the Tritanium gap reads
    # against its 250k, not the office's loose stock).
    response = await client.get(
        "/planner/plan",
        params=[("target", 644), ("qty", 10), ("src", "container:9200")],
    )
    assert response.status_code == 200
    assert "measured against 1 selected source" in response.text
    assert "250,000 #8000 · Div 1 · __typhoon build" in response.text
    assert "short 68,332,845" in response.text  # 68,582,845 − 250,000


@respx.mock
async def test_selector_nests_containers_under_their_own_division(
    client, chain_db  # noqa: F811
):
    """The selector's container nesting (the owner's slice-2 review
    find): a container renders directly beneath the division row its
    OWN flag names — the kind-ordered sort put every container after
    every division, so a Div 1 container indented right under the last
    division row (Div 7) and misread as its child, while the Raw
    materials screen showed the true division."""
    # Three containers across three hangars: Div 1, Div 3, Div 7.
    chain_db.add_all(
        [
            UniverseGroup(group_id=649, name="Cargo Container"),
            UniverseType(type_id=24, name="Station Container", group_id=649),
            *(
                Asset(
                    owner_type=OWNER_CORPORATION,
                    owner_id=98000001,
                    item_id=9200 + division,
                    type_id=24,
                    quantity=1,
                    location_id=8000,
                    location_flag=f"CorpSAG{division}",
                    location_type="item",
                    parent_location_id=8000,
                    is_blueprint_copy=False,
                    is_singleton=True,
                )
                for division in (1, 3, 7)
            ),
        ]
    )
    await chain_db.commit()
    await _login(client)

    planner = await client.get("/planner", params={"target": 644, "qty": 10})
    assert planner.status_code == 200
    # The checkboxes' rendered order (the home radios repeat the
    # container values, so the class anchors the match), from the
    # office row: each division row immediately followed by its own
    # container. (The fixture's second structure group — a personal
    # hangar at #5678 — sorts before this one by label.)
    order = re.findall(r'class="src-option" value="([^"]+)"', planner.text)
    start = order.index("office:8000")
    expected = [
        "office:8000",
        "division:8000:1",
        "container:9201",  # CorpSAG1
        "division:8000:2",
        "division:8000:3",
        "container:9203",  # CorpSAG3
        "division:8000:4",
        "division:8000:5",
        "division:8000:6",
        "division:8000:7",
        "container:9207",  # CorpSAG7 — the previously-misplaced case
    ]
    assert order[start : start + len(expected)] == expected


@respx.mock
async def test_exclusive_radio_and_chip_surfaces(client, chain_db):  # noqa: F811
    """Issues #212/#244: the exclusive-container selection — one radio
    group per pinned facility kind, a kind-tagged radio per unclaimed
    container inside the Material sources panel (any number of
    containers disambiguates; one home per facility) plus a "No
    exclusive home" clearer per kind, both Apply-deferred with the
    checkboxes; the mini chips beside the box are the status read and
    the per-kind quick release, never naming the container (stable
    size)."""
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
            # A second container: the radio set disambiguates (the
            # chip never had to).
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9201,
                type_id=24,
                quantity=1,
                location_id=8000,
                location_flag="CorpSAG2",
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
        ]
    )
    await chain_db.commit()
    await _login(client)

    # Unclaimed: one radio per container per pinned facility kind
    # (the fixture registers manufacturing and reactions), none
    # picked, the clear row's kind clearers checked, and no chip
    # (nothing to report outside the panel).
    planner = await client.get("/planner", params={"target": 644, "qty": 10})
    assert planner.status_code == 200
    assert (
        '<input type="radio" name="home-manufacturing" value="container:9200"'
        in planner.text
    )
    assert (
        '<input type="radio" name="home-reactions" value="container:9201"'
        in planner.text
    )
    assert (
        '<input type="radio" name="home-manufacturing" value="" '
        'class="home-radio" checked>' in planner.text
    )
    assert "No exclusive home" in planner.text
    assert 'class="badge home"' not in planner.text

    # Claimed (the legacy plan-wide ref: both kinds claim 9200): the
    # container's radios read checked in both groups, the clear row
    # unchecked, and one chip per claimed kind beside the box — each
    # releasing its kind alone (the href keeps the other kind's ref).
    claimed = await client.get(
        "/planner",
        params={"target": 644, "qty": 10, "home": "container:9200"},
    )
    assert claimed.status_code == 200
    radio_checked = (
        'name="home-manufacturing" value="container:9200" '
        'class="home-radio" checked'
    )
    assert radio_checked in claimed.text
    assert (
        'name="home-reactions" value="container:9200" class="home-radio" checked'
        in claimed.text
    )
    assert (
        '<input type="radio" name="home-manufacturing" value="" '
        'class="home-radio" checked>' not in claimed.text
    )
    # Releasing one kind keeps the other two claims' refs — invention
    # joined the claim kinds (#236), so each release href carries two
    # per-kind refs (sorted: invention first).
    mfg_chip = (
        '<a class="badge home" data-keep-scroll '
        'href="/planner?target=644&amp;qty=10&amp;'
        'home=invention%3Acontainer%3A9200&amp;'
        'home=reactions%3Acontainer%3A9200"'
    )
    rxn_chip = (
        '<a class="badge home" data-keep-scroll '
        'href="/planner?target=644&amp;qty=10&amp;'
        'home=invention%3Acontainer%3A9200&amp;'
        'home=manufacturing%3Acontainer%3A9200"'
    )
    assert mfg_chip in claimed.text
    assert rxn_chip in claimed.text
    assert ">Exclusive mfg</a>" in claimed.text
    assert ">Exclusive rxn</a>" in claimed.text
    # The invention chip renders for its claim even though the
    # fixture pins no invention facility — the release control is per
    # claimed kind, never per pinned one (a hidden chip would strand
    # the claim).
    assert ">Exclusive inv</a>" in claimed.text
    assert "home=container%3A9200" in claimed.text  # Calculate's href

    # The calculated page carries the same radio set and chips, and
    # the export form's hidden home field (Render pins the claim —
    # the plan-wide claim serializes as the legacy single ref).
    plan_page = await client.get(
        "/planner/plan",
        params={"target": 644, "qty": 10, "home": "container:9200"},
    )
    assert plan_page.status_code == 200
    assert radio_checked in plan_page.text
    assert mfg_chip.replace("/planner?", "/planner/plan?") in plan_page.text
    assert rxn_chip.replace("/planner?", "/planner/plan?") in plan_page.text
    assert '<input type="hidden" name="home" value="container:9200">' in plan_page.text

    # A split claim (issue #244: one container per kind) checks each
    # group's own container — 9200 homes manufacturing, 9201 reactions
    # — and each chip's release leaves the other kind's ref standing.
    split = await client.get(
        "/planner",
        params=[
            ("target", 644),
            ("qty", 10),
            ("home", "manufacturing:container:9200"),
            ("home", "reactions:container:9201"),
        ],
    )
    assert split.status_code == 200
    assert radio_checked in split.text
    assert (
        'name="home-reactions" value="container:9201" '
        'class="home-radio" checked' in split.text
    )
    assert (
        'name="home-reactions" value="container:9200" '
        'class="home-radio" checked' not in split.text
    )
    assert (
        '<a class="badge home" data-keep-scroll '
        'href="/planner?target=644&amp;qty=10&amp;'
        'home=reactions%3Acontainer%3A9201"'
    ) in split.text
    assert (
        '<a class="badge home" data-keep-scroll '
        'href="/planner?target=644&amp;qty=10&amp;'
        'home=manufacturing%3Acontainer%3A9200"'
    ) in split.text


@respx.mock
async def test_planner_market_selector(client, planner_db):  # noqa: F811
    """The market selectors under #490's auto-first default: both sides
    read Auto — the multi-hub walk — with absence-means-default (no
    mkt/bmkt serializes); an override rides every link and the
    calculated page's market line; an unknown id falls back to the
    default."""
    await _login(client)
    response = await client.get("/planner", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    assert "Markets" in response.text
    assert "Sell at: Auto — best return across enabled markets ▾" in response.text
    assert "Buy at: Auto — cheapest across enabled markets ▾" in response.text
    assert 'data-id="0">Auto — cheapest across enabled markets</button>' in (
        response.text
    )
    assert 'data-id="0">Auto — best return across enabled markets</button>' in (
        response.text
    )
    assert "mkt=" not in response.text  # the auto default serializes nothing
    assert "bmkt=" not in response.text

    # A second enabled hub to override with (committed — the request
    # session's exit rolls back the shared connection's transaction, so
    # an uncommitted seed would vanish between requests).
    hub = SyncHub(
        kind="region", name="Delve", region_id=10000016,
        enabled=True, is_seed=False,
    )
    planner_db.add(hub)
    await planner_db.commit()

    response = await client.get(
        "/planner", params={"target": 644, "qty": 10, "mkt": hub.id}
    )
    assert response.status_code == 200
    assert f"mkt={hub.id}" in response.text  # Calculate carries the override

    response = await client.get(
        "/planner/plan", params={"target": 644, "qty": 10, "mkt": hub.id}
    )
    assert response.status_code == 200
    assert "verdicts at <b>Delve</b>" in response.text  # the panel's market
    assert f"mkt={hub.id}" in response.text  # round-trips through the links

    # An id that isn't an enabled hub falls back to the default (Auto).
    fallback = await client.get(
        "/planner/plan", params={"target": 644, "qty": 10, "mkt": 999999}
    )
    assert fallback.status_code == 200
    assert "verdicts at <b>Auto — best return across enabled markets</b>" in (
        fallback.text
    )
    assert "mkt=" not in fallback.text

    # The buy side (issue #189 under #490): pinned sell + absent buy
    # means Auto — the chip says so and nothing serializes (Auto is
    # the absence-means-default state, never an explicit bmkt=0); an
    # explicit bmkt pins a hub.
    response = await client.get(
        "/planner", params={"target": 644, "qty": 10, "mkt": hub.id}
    )
    assert response.status_code == 200
    assert "Buy at: Auto — cheapest across enabled markets ▾" in response.text
    assert "bmkt=" not in response.text  # the auto default serializes nothing

    response = await client.get(
        "/planner", params={"target": 644, "qty": 10, "bmkt": hub.id}
    )
    assert response.status_code == 200
    assert "Buy at: Delve ▾" in response.text
    assert f"bmkt={hub.id}" in response.text  # Calculate carries the override


# --- The invention plan surface (M8) --------------------------------------------
#
# The T2/T3 miniature from tests/test_planner_chain.py: the Panther
# over its invention-sourced blueprint, the Jackdaw relic-sourced.


@respx.mock
async def test_plan_page_renders_buffer_hints(client, chain_db):  # noqa: F811
    """#413 on the calculated page: a staged buffer renders the
    where-to-find hints per raw line ('buffer: N <path>') while the
    coverage meters and the gaps read the counted sources only — the
    hints never count, and the selector's chip names the staged set."""
    await _login(client)
    response = await client.get(
        "/planner/plan",
        params={"target": 644, "qty": 10, "buf": "office:8000"},
    )
    assert response.status_code == 200
    # The chip names the staged buffer.
    assert "· 1 buffered" in response.text
    # The hint line renders under the raw material's name — the office
    # holds 2,000,000 Tritanium, staged, never counted; the office
    # subsumes its divisions (one hint line, never the division's
    # beside the whole).
    assert "buffer: 2,000,000 8000" in response.text
    assert response.text.count("buffer: 2,000,000") == 1
    # Never counted: the meters read the measure-nothing default — the
    # full requirement stays the gap.
    assert "short 68,582,845" in response.text
    # The selector's buffer tick rides the row.
    assert 'class="buf-option"' in response.text


@respx.mock
async def test_plan_page_renders_move_chips(client, chain_db):  # noqa: F811
    """#413's Move verdict on the Reverse chain: the staged buffer's
    availability renders per node row — full coverage offers the Move
    chip, the partial case reads the held count without one — and
    marking flips the node to the moving state: the move line joins
    the acquisition table under the move badge (its raw demands
    dropped — the ice requirement vanishes), never a purchase."""
    await _login(client)
    base = {"target": 644, "qty": 10, "buf": "office:8000"}

    # Full coverage by the fixture's own staging: the office's 40 fuel
    # blocks cover the fuel node's 4-unit build — the chip offers at a
    # static width, the staged count riding the tooltip.
    offered = await client.get("/planner/plan", params=base)
    assert offered.status_code == 200
    assert "Move from buffer" in offered.text
    assert "Move from buffer ·" not in offered.text  # the count never widens the chip
    assert "The buffer holds 40" in offered.text  # the tooltip carries it
    assert "Test Ice Product" in offered.text  # the fuel node still builds

    # The bulk sweep: the tools strip carries the one-click chip over
    # every covered node (never the target), and following its href
    # marks the set in one pass.
    assert "Move all from buffer (1)" in offered.text
    bulk_href = offered.text.split("Move all from buffer (1)</a>")[0]
    bulk_href = bulk_href[bulk_href.rfind('href="') + 6 :].split('"', 1)[0]
    bulk = await client.get(bulk_href.replace("&amp;", "&"))
    assert bulk.status_code == 200
    assert "moving from buffer" in bulk.text
    # The bulk flips to the release; following it clears the set.
    assert "Release moves (1)" in bulk.text
    release_href = bulk.text.split("Release moves (1)</a>")[0]
    release_href = release_href[release_href.rfind('href="') + 6 :].split('"', 1)[0]
    released = await client.get(release_href.replace("&amp;", "&"))
    assert released.status_code == 200
    assert "moving from buffer" not in released.text
    assert "Move all from buffer (1)" in released.text

    # The partial case: the office's fuel falls to 2 — the readout
    # renders, no chip. The node chip's absence is the `mv=4100.1`
    # href's absence (the raw-line chips — the ice line the office
    # fully covers — carry dotless `mv` params and stay offered).

    fuel_row = (
        await chain_db.execute(
            select(Asset).where(Asset.item_id == 9102)
        )
    ).scalar_one()
    fuel_row.quantity = 2
    await chain_db.commit()
    partial = await client.get("/planner/plan", params=base)
    assert partial.status_code == 200
    assert "buffer holds 2" in partial.text
    assert "mv=4100.1" not in partial.text  # the node's chip, gone

    # Restore the stock for the marked case.
    fuel_row.quantity = 40
    await chain_db.commit()
    marked = await client.get(
        "/planner/plan",
        params=[("target", 644), ("qty", 10), ("buf", "office:8000"),
                ("mv", "4100.1")],
    )
    assert marked.status_code == 200
    assert "moving from buffer" in marked.text
    # The chip alone carries the move state (the 2026-12-26 owner
    # review): the verbose badge text is gone — the node's stage chip
    # reads it, the columns never reshape.
    assert ">move</span> from the staged buffer" not in marked.text
    # The fuel node's inputs never bill: the ice requirement drops to
    # zero and its row leaves the gaps-only table.
    assert "Test Ice Product" not in marked.text


@respx.mock
async def test_plan_page_renders_raw_move_chips(client, chain_db):  # noqa: F811
    """#413's Move verdict on the raw terminators (the type-keyed half):
    the acquisition table's lines carry the working-native Move chip —
    offered when the staged buffer covers the FULL requirement (the
    node-level rule), the partial case reading the where-to-find hint
    with no chip — and marking flips the line to its move flavor: the
    release chip, the Market panel's raw row reading the buffer path
    (never "buy this" for a line nothing buys), and the export form
    round-tripping the dotless `mv` beside the node markings. The
    requirement and the meters never move — a flavor, never a
    collapse."""
    await _login(client)
    base = {"target": 644, "qty": 10, "buf": "office:8000"}

    offered = await client.get("/planner/plan", params=base)
    assert offered.status_code == 200
    # The ice line: the office holds exactly the 10 the chain needs —
    # the chip offers, its href the dotless mv param (the node
    # markings' own shape carries the phase).
    assert "mv=4102" in offered.text
    # The Tritanium line: 2,000,000 staged against the ~68.6M need —
    # partial, so the hint renders and no chip offers for it.
    assert "buffer: 2,000,000" in offered.text
    assert "mv=34" not in offered.text

    # The raw-line bulk twin (the 2026-12-26 owner find, #524's
    # review): the calculated page carries the one-shot equal — the
    # ice line is the one offerable raw line, so the chip offers at
    # count 1 with its mv in the href.
    assert "Move all from buffer (1)" in offered.text
    assert "mv=4102" in offered.text  # the per-line chip's own state
    bulk = await client.get(
        "/planner/plan",
        params=[("target", 644), ("qty", 10), ("buf", "office:8000"),
                ("mv", "4102")],
    )
    assert bulk.status_code == 200
    # Marked: the chip flips to the release, the ice line reads its
    # move flavor, and the requirement never moved.
    assert "Release raw moves (1)" in bulk.text
    assert "moving from buffer" in bulk.text
    assert "short 68,582,845" in bulk.text
    # The chip alone carries the move state (the 2026-12-26 owner
    # review: the verbose badge text reshaped the columns) — no bare
    # "from the staged buffer" text anywhere the tooltips don't say.
    assert ">move</span> from the staged buffer" not in bulk.text
    # The Market panel's raw row never says "buy this" for a move line.
    assert 'class="verdict-chip move"' in bulk.text
    # The marking rides the export form (the snapshot pins it) and the
    # node chips' state survives beside it.
    assert 'name="mv" value="4102"' in bulk.text
    assert "mv=4100.1" in bulk.text  # the fuel node's chip still offers
    # Never counted, never collapsed: the requirement stays the gap the
    # counted sources read.
    assert "short 68,582,845" in bulk.text


@respx.mock
async def test_pool_respects_other_plans_claims(client, chain_db):  # noqa: F811
    """#212's exclusivity, extended to the BPC pool (the owner's live
    find, plan 4 vs plan 3): a blueprint sitting in a container another
    LIVE plan exclusively claims reads as not-this-plan's — the claim
    IS the allocation. The phantom pool must not feed the coverage, the
    ME/TE selection, or the deal's copy capacities; an abandoned claim
    releases the container and the pool recovers on the next read."""
    await _login(client)
    # Another live plan claims container 9900 as its manufacturing
    # home; a CPG BPC sits inside it.
    chain_db.add(
        BuildPlan(
            name="The other plan",
            target_type_id=644,
            target_name="Typhoon",
            units=10,
            status="active",
            corporation_id=98000001,
            participants_json="[]",
            facilities_json="{}",
            source_query="",
            cycles_json="[]",
            owned_containers_json='{"manufacturing": 9900}',
        )
    )
    chain_db.add(
        Blueprint(
            owner_type="corporation",
            owner_id=98000001,
            item_id=9901,
            type_id=20411,
            location_id=9900,
            location_flag="CorpSAG3",
            quantity=1,
            runs=10,
            material_efficiency=0,
            time_efficiency=0,
        )
    )
    await chain_db.commit()

    # The fixture's CPG pool holds 5 + 6 runs at the station; the
    # claimed container's 10-run BPC stays invisible — the coverage
    # reads 11, never 21.
    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    assert "BPC ×11 runs" in response.text
    assert "BPC ×21 runs" not in response.text

    # The claim releases on abandon — the pool recovers.
    other = (
        await chain_db.execute(
            select(BuildPlan).where(BuildPlan.name == "The other plan")
        )
    ).scalar_one()
    other.status = "abandoned"
    await chain_db.commit()
    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    assert "BPC ×21 runs" in response.text


@respx.mock
async def test_plan_page_t2_invention_section(client, invention_chain_db):  # noqa: F811
    await _login(client)
    response = await client.get("/planner/plan", params={"target": 22440})
    assert response.status_code == 200
    assert "Invention plan" in response.text
    # The from-zero overlay: 7 attempts at the 80% default, expected
    # datacores, and the achieved confidence read.
    assert "P(≥1) 82%" in response.text
    assert "224× Datacore - Minmatar Starship Engineering" in response.text
    assert "224× Datacore - Nanite Engineering" in response.text
    # The walk's demand at the projected base through the registry
    # default Azbel (100,000 × ME 2 × hull 0.99 × rig 0.962 =
    # 93,333.24 → 93,334, per-job ceil).
    assert "93,334" in response.text
    # Node gating and the invented badge; the Invented blueprint group.
    assert "BPCs pending invention" in response.text
    assert "BPCs · invented · 1 run each" in response.text
    assert "Invented — acquisition via the invention plan" in response.text
    # The invention-sources group (the owner's ask, 2026-12-25): the
    # source blueprint's owned status stated beside the invented row,
    # never left to the full render's copy plan.
    assert "Invention sources — the blueprints the attempts consume" in response.text
    assert "Owned · BPO" in response.text
    assert "original — the copy plan invents from its copies" in response.text
    assert "feeds Panther Blueprint" in response.text
    # The chip rows: the decryptor set and the confidence targets.
    assert "No decryptor" in response.text
    assert "decryptor=Attainment" in response.text
    assert "conf=0.9" in response.text
    # #442's window: the attempt window at the manufacturing-fallback
    # facility (the fixture's registry pins no invention row) — a8
    # 192,000 × Azbel hull 0.80 × the pool's best AI-5 0.85, no lab
    # rig fitted → 130,560s = 36.3 h, never the raw SDE 53.3 h.
    assert '<td class="num">36.3 h</td>' in response.text


@respx.mock
async def test_plan_page_decryptor_param_shifts_the_bill(client, invention_chain_db):  # noqa: F811
    await _login(client)
    response = await client.get(
        "/planner/plan", params={"target": 22440, "decryptor": "Attainment"}
    )
    assert response.status_code == 200
    assert "94,286" in response.text  # 100,000 × ME 1 × hull 0.99 × rig 0.962
    assert "p 0.22 → 0.40" in response.text
    assert "BPC ME 1 / TE 8 / 5 runs" in response.text
    assert "P(≥1) 87%" in response.text  # 4 attempts at p_eff 0.396
    # The selection serializes into the page's links and export form.
    assert 'name="decryptor" value="Attainment"' in response.text
    assert "decryptor=Attainment" in response.text


@respx.mock
async def test_plan_page_conf_param_resizes_attempts(client, invention_chain_db):  # noqa: F811
    await _login(client)
    response = await client.get(
        "/planner/plan", params={"target": 22440, "conf": 0.95}
    )
    assert response.status_code == 200
    assert "P(≥1) 96%" in response.text  # 13 attempts: 1 − 0.78¹³


@respx.mock
async def test_plan_page_invalid_invention_params_degrade(client, invention_chain_db):  # noqa: F811
    # A stale or hand-built link re-resolves at the defaults, never 500s.
    await _login(client)
    response = await client.get(
        "/planner/plan",
        params={"target": 22440, "decryptor": "Bogus", "conf": 1.5},
    )
    assert response.status_code == 200
    assert "93,334" in response.text  # the projected-base default again
    assert "P(≥1) 82%" in response.text


@respx.mock
async def test_plan_page_t3_grade_flavor(client, invention_chain_db):  # noqa: F811
    await _login(client)
    response = await client.get("/planner/plan", params={"target": 34828})
    assert response.status_code == 200
    assert "Invention plan" in response.text
    assert "Small Intact Hull Section" in response.text
    assert "runs per success (best grade)" in response.text
    assert "18× Datacore - Plasma Physics" in response.text  # 6 attempts × 3
    # No decryptor slot on relic grades — the chip row stays hidden.
    assert "Decryptor (T2" not in response.text


@respx.mock
async def test_plan_page_t1_chain_has_no_invention_section(client, chain_db):  # noqa: F811
    await _login(client)
    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    assert "Invention plan" not in response.text


@respx.mock
async def test_plan_page_decryptor_chips_carry_tooltips(client, invention_chain_db):  # noqa: F811
    """The chip hover: the applied probability and the projected BPC's
    ME/TE/runs — the simple overview of what the decryptor does."""
    await _login(client)
    response = await client.get("/planner/plan", params={"target": 22440})
    assert response.status_code == 200
    assert 'title="p 0.22 · BPC ME 2 / TE 4 / 1 runs"' in response.text
    assert (
        'title="p 0.22 → 0.40 · BPC ME 1 / TE 8 / 5 runs · 4 attempts"'
        in response.text
    )


@respx.mock
async def test_plan_page_decryptor_stock_highlight(client, invention_chain_db):  # noqa: F811
    """Five owned Attainment decryptors at the corp office cover the
    chip's own attempt count (4 at p_eff 0.396, 80%): the chip reads
    green with the owned count beside the label."""
    await _login(client)
    invention_chain_db.add_all(
        [
            # The corp office (chain_db's pattern), so the decryptors
            # sit in a counted source.
            Asset(
                owner_type=OWNER_CORPORATION, owner_id=98000001, item_id=9201,
                type_id=27, quantity=1, location_id=8000,
                location_flag="OfficeFolder", location_type="item",
                parent_location_id=8000, is_blueprint_copy=False,
                is_singleton=True,
            ),
            Asset(
                owner_type=OWNER_CORPORATION, owner_id=98000001, item_id=9200,
                type_id=34202, quantity=5, location_id=8000,
                location_flag="CorpSAG1", location_type="item",
                parent_location_id=8000, is_blueprint_copy=False,
                is_singleton=False,
            ),
        ]
    )
    await invention_chain_db.commit()
    # The office is pinned — issue #225's default measures nothing, and
    # the decryptor stock needs a counted source.
    response = await client.get(
        "/planner/plan",
        params=[("target", 22440), ("src", "office:8000")],
    )
    assert response.status_code == 200
    assert "Attainment · 5" in response.text
    assert "chip-button stocked" in response.text
    # No stock, no marker: the count suffix stays off the other chips.
    assert "Symmetry ·" not in response.text


@respx.mock
async def test_plan_page_t1_input_highlight(client, invention_chain_db):  # noqa: F811
    # The Sabre shape (the Panther consuming a Typhoon hull): the root
    # row carries the T1-input badge and the sub-tree tints.
    await _login(client)
    await invention_chain_db.execute(
        text("INSERT INTO sde_industryActivityMaterials VALUES (22441, 1, 644, 1)")
    )
    await invention_chain_db.commit()
    response = await client.get("/planner/plan", params={"target": 22440})
    assert response.status_code == 200
    assert "T1 input — feeds the Panther build" in response.text
    assert 'class="node-row t1-input"' in response.text


@respx.mock
async def test_plan_export_on_a_t2_target(client, invention_chain_db):  # noqa: F811
    """Render plan on an invention-sourced chain: the export POST
    re-resolves with the default confidence when the form carries no
    conf field (the None-overrides-default regression), snapshots, and
    the detail page renders."""
    await _login(client)
    response = await client.post(
        "/plans",
        data={"target": 22440, "qty": 1, "name": "Test Panther"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    detail = await client.get(response.headers["location"])
    assert detail.status_code == 200
    assert "Test Panther" in detail.text


@respx.mock
async def test_plan_page_auto_walk_prices_each_line_at_its_cheapest(client, chain_db):  # noqa: F811
    """#490's core route proof: under the auto default the buy side
    walks every enabled hub — a line cheaper at Delve than The Forge
    sources at Delve, a line cheaper at The Forge stays there, the
    where named per line — and the sell side recommends the best-ask
    hub with its depth and velocity context beside it."""
    await _login(client)
    hub = SyncHub(
        kind="region", name="Delve", region_id=10000016,
        enabled=True, is_seed=False,
    )
    chain_db.add(hub)
    await chain_db.flush()
    today = utc_now().date()
    chain_db.add_all(
        [
            # The Forge: Tritanium deep at 2.5, CPG at 100, the rest of
            # the chain's book, and the Typhoon at 240M.
            MarketOrder(
                order_id=801, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.5,
                volume_remain=1_000_000_000, volume_total=1_000_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=802, region_id=10000002, type_id=20410, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=100.0,
                volume_remain=10_000, volume_total=10_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=803, region_id=10000002, type_id=16672, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=20.0,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=804, region_id=10000002, type_id=4100, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.0,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=805, region_id=10000002, type_id=4102, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=0.5,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=806, region_id=10000002, type_id=644, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=240_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            # Delve: Tritanium dearer (loses), CPG cheaper at 1.0
            # (wins), and the Typhoon listed dearer — the sale
            # recommendation's pick.
            MarketOrder(
                order_id=807, region_id=10000016, type_id=34, system_id=30000030,
                location_id=60012595, is_buy_order=False, price=4.0,
                volume_remain=1_000_000_000, volume_total=1_000_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=808, region_id=10000016, type_id=20410, system_id=30000030,
                location_id=60012595, is_buy_order=False, price=1.0,
                volume_remain=10_000, volume_total=10_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=809, region_id=10000016, type_id=644, system_id=30000030,
                location_id=60012595, is_buy_order=False, price=260_000_000,
                volume_remain=5, volume_total=5, min_volume=1, range="region",
                issued=datetime(2026, 12, 1), duration=90,
            ),
            # The Forge's Typhoon velocity: three candles of 50 — the
            # sale block's context column.
            *[
                MarketHistory(
                    region_id=10000002, type_id=644, date=today - timedelta(days=i),
                    average=1.0, highest=1.0, lowest=1.0, order_count=10, volume=50,
                )
                for i in range(3)
            ],
        ]
    )
    await chain_db.commit()

    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    page = response.text
    # The sell side: Delve's higher ask is the recommendation, the
    # tile names it, and the comparison table renders both hubs with
    # their depth and velocity context.
    assert "at <b>Delve</b> — the best return across the enabled markets" in page
    assert "(260,000,000.00 Ƶ per Typhoon)" in page
    assert "recommended</span> Delve" in page
    assert "5/day" in page  # the Forge's velocity context (150 over the window)
    # The buy side: Tritanium sources at the Forge (cheaper), never
    # Delve's 4.0; the where rides the raw row.
    market = page.split("market is the floor", 1)[1]
    assert "(2.50 Ƶ each at The Forge — Jita)" in market
    assert "(4.00 Ƶ each" not in market
    # CPG's line sources at Delve — the verdict row's buy carries the
    # where beside it.
    assert "@ Delve" in page
    # The sourcing summary names both chosen hubs.
    assert "Cheapest walk across the enabled markets" in page
    assert "The Forge — Jita" in page.split("Cheapest walk", 1)[1][:400]
    assert "Delve" in page.split("Cheapest walk", 1)[1][:400]


@respx.mock
async def test_plan_page_market_panel(client, chain_db):  # noqa: F811
    """The Market panel over the seeded Forge book: the four tiles,
    the verdict rows with their chips and savings notes, the raw-gap
    rows, the totals line, and the market picker. The Typhoon reads
    Build (≈186M of materials against the 2.4B ask); the acquisition
    table gains the global-average figure."""
    await _login(client)
    chain_db.add_all(
        [
            MarketOrder(
                order_id=401, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.5,
                volume_remain=10_000_000, volume_total=10_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=402, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.7,
                volume_remain=500_000_000, volume_total=500_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=403, region_id=10000002, type_id=20410, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=100.0,
                volume_remain=10_000, volume_total=10_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=404, region_id=10000002, type_id=16672, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=20.0,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=405, region_id=10000002, type_id=4100, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.0,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=406, region_id=10000002, type_id=4102, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=0.5,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=407, region_id=10000002, type_id=644, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=240_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()
    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    assert "Market — build vs buy" in response.text
    # The tiles and their per-item forms.
    assert "Estimated sell price" in response.text
    assert "(240,000,000.00 Ƶ per Typhoon)" in response.text
    assert "Input cost (from zero) — buy verdicts" in response.text
    assert "Install cost — system index" in response.text
    assert "Estimated profit" in response.text
    # The verdict table holds sourcing decisions only — the target is
    # not one (its build economics are the readout), so it never
    # renders as a row with a Buy chip.
    assert '<span class="muted">— the target</span>' not in response.text
    assert 'class="verdict-chip build">Build' in response.text
    assert 'class="verdict-chip purchase"' in response.text
    assert '>Market</span>' in response.text
    # The raw group with the floor note — from zero (the draft stage
    # prices the full walked need; pool stock never credits it). The
    # raw rows carry their names (joined from the chain's terminators,
    # never the #<id> placeholder — the live-caught gap, 2026-12-04).
    assert "Raw materials — the market is the floor" in response.text
    assert '68,571,360 <span class="muted">of 68,571,360</span>' in response.text
    market = response.text.split("Market — build vs buy", 1)[1]
    assert "Tritanium" in market
    assert ">#34<" not in market
    # The picker and the totals line — under the auto default both
    # chips read Auto (the multi-hub walk; only The Forge is enabled
    # here, so the walk IS The Forge's book, and the sell tile names
    # the recommended hub).
    assert "Sell at: Auto — best return across enabled markets ▾" in response.text
    assert "Totals: input" in response.text
    assert "the best return across the enabled markets" in response.text
    assert "recommended</span> The Forge — Jita" in response.text
    # The where-to-shop summary (#490): every priced line's chosen hub.
    assert "Cheapest walk across the enabled markets" in response.text
    # The acquisition table's average figure (global adjusted price).
    assert "avg 2.70 Ƶ" in response.text


@respx.mock
async def test_plan_page_market_panel_at_a_player_market(client, chain_db):  # noqa: F811
    """The owner's Amamake flow: a player-structure market in the
    picker re-resolves the plan against its location-scoped book —
    the panel renders, never a 500 (the `and`-between-expressions
    crash)."""
    await _login(client)
    hub = SyncHub(
        kind="structure", name="Amamake — Test Structure", location_id=9001,
        enabled=True, is_seed=False,
    )
    chain_db.add(hub)
    chain_db.add_all(
        [
            MarketOrder(
                order_id=510, region_id=None, type_id=34, system_id=None,
                location_id=9001, is_buy_order=False, price=2.6,
                volume_remain=1_000_000_000, volume_total=1_000_000_000,
                min_volume=1, range="station",
                issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=511, region_id=None, type_id=644, system_id=None,
                location_id=9001, is_buy_order=False, price=250_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="station", issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()
    response = await client.get(
        "/planner/plan", params={"target": 644, "qty": 10, "mkt": hub.id}
    )
    assert response.status_code == 200
    assert "Market — build vs buy" in response.text
    assert "verdicts at <b>Amamake — Test Structure</b>" in response.text
    assert "(250,000,000.00 Ƶ per Typhoon)" in response.text
    # No history bracket for a player market's book.
    assert "30-day price history" not in response.text


@respx.mock
async def test_plan_page_cost_basis_control(client, chain_db):  # noqa: F811
    """The cost-basis control (the M10 open item): the Market panel's
    buy-side prices follow the selector — the split basis prices gaps
    at the bid/ask midpoint, the custom percentage at a fraction of the
    walk — while the sell side stays the lowest ask. The default page
    renders the ask-walk chip."""
    await _login(client)
    chain_db.add_all(
        [
            MarketOrder(
                order_id=430, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.5,
                volume_remain=10_000_000, volume_total=10_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=431, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.7,
                volume_remain=500_000_000, volume_total=500_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=432, region_id=10000002, type_id=20410,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=100.0, volume_remain=10_000, volume_total=10_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=433, region_id=10000002, type_id=16672,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=20.0, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=434, region_id=10000002, type_id=4100, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.0,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=435, region_id=10000002, type_id=4102, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=0.5,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=436, region_id=10000002, type_id=644, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=240_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            # The Tritanium bid side: 2.0 against the 2.5 floor ask.
            MarketOrder(
                order_id=437, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=True, price=2.0,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()

    default = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert default.status_code == 200
    assert "Cost basis: Ask walk ▾" in default.text

    split = await client.get(
        "/planner/plan", params={"target": 644, "qty": 10, "basis": "split"}
    )
    assert split.status_code == 200
    assert "Cost basis: Bid/ask split ▾" in split.text
    # The Tritanium raw gap prices at the bid/ask midpoint — composed
    # at the line's chosen hub (#490), the where named in the row.
    assert "(2.25 Ƶ each at The Forge — Jita)" in split.text
    # The sell side stays the ask pin.
    assert "(240,000,000.00 Ƶ per Typhoon)" in split.text

    custom = await client.get(
        "/planner/plan",
        params={"target": 644, "qty": 10, "basis": "custom", "pct": 80},
    )
    assert custom.status_code == 200
    assert "Cost basis: 80% of the ask walk ▾" in custom.text

    # The buy-order basis: the chip states the filed-order rate, and
    # the Tritanium raw row prices at its top bid (2.0) plus the
    # margin — the rate a filed buy order needs to head the queue.
    filed = await client.get(
        "/planner/plan",
        params={"target": 644, "qty": 10, "basis": "bid", "pct": 5},
    )
    assert filed.status_code == 200
    assert "Cost basis: Buy order (+5% over the top bid) ▾" in filed.text
    assert "(2.10 Ƶ each at The Forge — Jita)" in filed.text

    # #490: the ore basis needs a pinned buy market — under the auto
    # walk the option disables and a basis=ore URL degrades to ask
    # with the note, never a guessed ore path.
    ore = await client.get(
        "/planner/plan", params={"target": 644, "qty": 10, "basis": "ore"}
    )
    assert ore.status_code == 200
    assert "Cost basis: Ask walk ▾" in ore.text
    assert "ore basis off" in ore.text
    assert "needs a pinned buy market" in ore.text


@respx.mock
async def test_plan_detail_market_panel_and_bulk_flip(client, chain_db):  # noqa: F811
    """The rendered plan keeps its market context: the export pins the
    sell-side market, the detail renders the running-estimate panel
    over the snapshot (prices live), and the bulk action flips every
    buy-verdict commodity to Purchase in one shot — the chips stay
    individually flippable."""
    await _login(client)
    chain_db.add_all(
        [
            MarketOrder(
                order_id=601, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.5,
                volume_remain=10_000_000, volume_total=10_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=602, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.7,
                volume_remain=500_000_000, volume_total=500_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            # CPG cheap on the book: its verdict reads Buy.
            MarketOrder(
                order_id=603, region_id=10000002, type_id=20410,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=1.0, volume_remain=10_000, volume_total=10_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=604, region_id=10000002, type_id=16672,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=20.0, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=605, region_id=10000002, type_id=4100,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=2.0, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=606, region_id=10000002, type_id=4102,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=0.5, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=607, region_id=10000002, type_id=644, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=240_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()
    export = await client.post(
        "/plans",
        data={
            "target": 644, "qty": 10, "name": "Market Panel Test",
            "src": "office:8000",
        },
        follow_redirects=False,
    )
    assert export.status_code == 303
    plan_id = int(export.headers["location"].rstrip("/").split("/")[-1])

    detail = await client.get(f"/plans/{plan_id}")
    assert detail.status_code == 200
    # The market panel renders as its own tab (the 2026-12-05 tab
    # layout); the panel content is unchanged. The export carried no
    # mkt, so the pin is Auto (#490) — only The Forge is enabled, so
    # the walk IS The Forge's book and the sell side reads at the
    # recommended hub.
    assert f'href="/plans/{plan_id}?tab=market"' in detail.text
    assert (
        "Build-vs-buy verdicts at <b>Auto — best return across enabled markets</b>"
        in detail.text
    )
    assert "Estimated sell price" in detail.text
    assert "(240,000,000.00 Ƶ per Typhoon)" in detail.text
    assert "Apply buy verdicts" in detail.text
    # The single chip carries the state-appropriate action: no purchase
    # markings yet, so the reset direction is absent.
    assert "Reset to Build" not in detail.text
    # The rendered plan keeps the stock-adjusted gaps (the running
    # estimate counts only the materialized stock's shortfall).
    assert "Raw gaps — the market is the floor" in detail.text
    assert '66,571,360 <span class="muted">of 68,571,360</span>' in detail.text

    # The bulk flip: the buy-verdict commodity (CPG, cheap on the
    # book) turns Purchase in one shot.
    bulk = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"apply": "verdicts", "sourcing": "purchase"},
        follow_redirects=False,
    )
    assert bulk.status_code == 303
    after = await client.get(f"/plans/{plan_id}")
    assert after.status_code == 200
    # The marked commodity leads its state (a visual-only Purchase
    # chip, the price verdict riding as text); the Typhoon target
    # still builds — only the buy verdict flipped.
    assert ">Purchase</span>" in after.text
    assert (
        'title="prices say Buy — building costs more;'
        ' the marking follows the verdict"' in after.text
    )
    # The dead upstream (carbide, fuel — only the purchased CPG
    # consumed them) left the verdict table: their build-vs-buy
    # decisions are moot once the purchase supplies their consumer
    # (owner direction 2026-12-16). No build-verdict row remains —
    # the target still builds in the tiles, and the purchased CPG row
    # is the open decision.
    assert 'class="verdict-chip build">Build' not in after.text
    # The chip flipped direction with the state.
    assert "Reset to Build" in after.text
    assert "Apply buy verdicts" not in after.text

    # And back: the reset chip flips every purchase marking to Build.
    reset = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"apply": "reset", "sourcing": "build"},
        follow_redirects=False,
    )
    assert reset.status_code == 303
    restored = await client.get(f"/plans/{plan_id}")
    assert restored.status_code == 200
    assert "prices say" not in restored.text
    # And the chip flips back — carrying the flippable count.
    assert "Apply buy verdicts (" in restored.text
    assert "Reset to Build" not in restored.text


@respx.mock
async def test_market_apply_chip_hidden_without_buy_verdict_nodes(
    client, chain_db  # noqa: F811
):
    """The apply chip's honest gate (the owner's 2026-12-08 review
    catch): the raw-gap rows' Buy chips are facts about the shortfall,
    never flippable nodes — a plan whose every node verdict says Build
    renders NO apply chip instead of a button that clicks to nothing.
    Same world as the bulk-flip test, CPG priced to build."""
    from datetime import datetime

    from app.models import MarketOrder

    await _login(client)
    chain_db.add_all(
        [
            MarketOrder(
                order_id=701, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.5,
                volume_remain=10_000_000, volume_total=10_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            # CPG EXPENSIVE on the book: its verdict reads Build.
            MarketOrder(
                order_id=703, region_id=10000002, type_id=20410,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=500_000.0, volume_remain=10_000, volume_total=10_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=704, region_id=10000002, type_id=16672,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=20.0, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=707, region_id=10000002, type_id=644, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=240_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()
    export = await client.post(
        "/plans",
        data={"target": 644, "qty": 10, "name": "No buy verdicts", "src": "office:8000"},
        follow_redirects=False,
    )
    assert export.status_code == 303
    plan_id = int(export.headers["location"].rstrip("/").split("/")[-1])

    detail = await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    assert detail.status_code == 200
    # The panel renders with raw-gap Buy chips (facts about the
    # shortfall) but no node verdict says Buy — no dead button.
    assert "Raw gaps — the market is the floor" in detail.text
    assert '>Market</span>' in detail.text
    assert "Apply buy verdicts" not in detail.text


@respx.mock
async def test_market_reset_disables_when_all_marked_locked(
    client, chain_db  # noqa: F811
):  # noqa: F811
    """The reset chip's fresh-gate feedback (the owner's 2026-12-05
    catch): when every purchase-marked node's blueprint has left the
    pool, the reset is a guaranteed no-op — the chip disables with
    the why instead of clicking to nothing, and the action itself
    stays the documented no-op (the lock guards Build markings)."""
    from app.models import Blueprint

    await _login(client)
    chain_db.add_all(
        [
            MarketOrder(
                order_id=661, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.5,
                volume_remain=10_000_000, volume_total=10_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=662, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.7,
                volume_remain=500_000_000, volume_total=500_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            # CPG cheap on the book: its verdict reads Buy.
            MarketOrder(
                order_id=663, region_id=10000002, type_id=20410,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=1.0, volume_remain=10_000, volume_total=10_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=664, region_id=10000002, type_id=16672,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=20.0, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=665, region_id=10000002, type_id=4100,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=2.0, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=666, region_id=10000002, type_id=4102,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=0.5, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=667, region_id=10000002, type_id=644, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=240_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()
    export = await client.post(
        "/plans",
        data={"target": 644, "qty": 10, "name": "Locked Reset Test"},
        follow_redirects=False,
    )
    plan_id = int(export.headers["location"].rstrip("/").split("/")[-1])

    # Apply buy verdicts: the cheap commodities (Fuel Block, CPG)
    # turn Purchase.
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"apply": "verdicts", "sourcing": "purchase"},
        follow_redirects=False,
    )
    market = await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    assert 'name="apply" value="reset"' in market.text

    # The pool's CPG BPCs leave (both copies, by exact item id) — the
    # fresh gate now locks ONE of the two marked nodes, so the reset
    # stays active with the locked count riding its tooltip.
    for item_id in (3001, 3002):
        bp = (
            await chain_db.execute(
                select(Blueprint).where(Blueprint.item_id == item_id)
            )
        ).scalar_one()
        await chain_db.delete(bp)
    await chain_db.commit()

    partial = await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    assert partial.status_code == 200
    assert 'name="apply" value="reset"' in partial.text
    assert "1 locked node whose blueprint left the pool" in partial.text

    # The Fuel Block's blueprint leaves too — every marked node is now
    # locked, and the reset disables with the why: never a click that
    # does nothing (the owner's catch: the live plan read as broken).
    bp = (
        await chain_db.execute(
            select(Blueprint).where(Blueprint.item_id == 3003)
        )
    ).scalar_one()
    await chain_db.delete(bp)
    await chain_db.commit()

    locked = await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    assert locked.status_code == 200
    assert 'name="apply" value="reset"' not in locked.text
    disabled = re.search(
        r'<button type="button" class="chip-button" disabled title="([^"]*)">'
        r"Reset to Build</button>",
        locked.text,
    )
    assert disabled is not None
    assert "nothing to reset" in disabled.group(1)

    # The action itself stays the documented no-op: the lock guards
    # Build markings, so the nodes keep their Purchase markings.
    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"apply": "reset", "sourcing": "build"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    nodes = (
        await chain_db.execute(
            select(BuildPlanNode).where(
                BuildPlanNode.plan_id == plan_id,
                BuildPlanNode.type_id.in_([20410, 4100]),
            )
        )
    ).scalars().all()
    assert [node.sourcing for node in nodes] == ["purchase", "purchase"]


@respx.mock
async def test_sourcing_fetch_path_renders_directly(client, chain_db):  # noqa: F811
    """The marking actions' fetch path: one round trip instead of a
    303 the fetch would follow — the detail renders directly (200,
    the full page), with the final URL named in a header so the
    history entry is never the action URL. The no-script path keeps
    the redirect."""
    from sqlalchemy import select

    from app.models import BuildPlanNode

    await _login(client)
    export = await client.post(
        "/plans", data={"target": 644, "qty": 10}, follow_redirects=False
    )
    plan_id = int(export.headers["location"].rsplit("/", 1)[1])
    node = (
        await chain_db.execute(
            select(BuildPlanNode).where(
                BuildPlanNode.plan_id == plan_id, BuildPlanNode.type_id == 20410
            )
        )
    ).scalar_one()

    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"node": node.id, "sourcing": "purchase"},
        headers={"X-Requested-With": "fetch"},
        follow_redirects=False,
    )

    # Direct render: 200 with the full detail page, the final URL in
    # the header, and the marked state already visible in the body.
    # The URL carries #314's named-consequence counts when the flip
    # changed the necessity set (this one kills two nodes) — the
    # history entry stays the plan page, never the action URL.
    assert response.status_code == 200
    assert response.headers["X-Final-Url"] == f"/plans/{plan_id}?killed=2"
    assert "makes 2 nodes unnecessary" in response.text
    assert f'href="/plans/{plan_id}?tab=market"' in response.text
    assert ">Purchase</span>" in response.text
    assert 'class="market-verdict"' in response.text


@respx.mock
async def test_plan_detail_cost_basis_control(client, chain_db):  # noqa: F811
    """The rendered plan's Market panel carries the cost-basis control
    too — a view state, never pinned at export: the detail re-prices
    its live reads at the chosen basis, and the bulk-apply form carries
    the viewed basis so Apply-buy-verdicts flips what the viewer sees."""
    await _login(client)
    chain_db.add_all(
        [
            MarketOrder(
                order_id=621, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.5,
                volume_remain=10_000_000, volume_total=10_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=622, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.7,
                volume_remain=500_000_000, volume_total=500_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=623, region_id=10000002, type_id=20410,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=100.0, volume_remain=10_000, volume_total=10_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=624, region_id=10000002, type_id=16672,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=20.0, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=625, region_id=10000002, type_id=4100,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=2.0, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=626, region_id=10000002, type_id=4102,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=0.5, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=627, region_id=10000002, type_id=644, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=240_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            # The Tritanium bid side: 2.0 against the 2.5 floor ask.
            MarketOrder(
                order_id=628, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=True, price=2.0,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()
    export = await client.post(
        "/plans",
        data={"target": 644, "qty": 10, "name": "Cost Basis Test"},
        follow_redirects=False,
    )
    assert export.status_code == 303
    plan_id = int(export.headers["location"].rstrip("/").split("/")[-1])

    default = await client.get(f"/plans/{plan_id}")
    assert default.status_code == 200
    assert "Cost basis: Ask walk ▾" in default.text

    split = await client.get(f"/plans/{plan_id}", params={"basis": "split"})
    assert split.status_code == 200
    assert "Cost basis: Bid/ask split ▾" in split.text
    # The Tritanium raw gap prices at the bid/ask midpoint — composed
    # at the line's chosen hub (#490), the where named in the row; the
    # sell side stays the ask pin.
    assert "(2.25 Ƶ each at The Forge — Jita)" in split.text
    assert "(240,000,000.00 Ƶ per Typhoon)" in split.text
    # The bulk-apply form carries the viewed basis.
    assert 'name="basis" value="split"' in split.text

    custom = await client.get(
        f"/plans/{plan_id}", params={"basis": "custom", "pct": 80}
    )
    assert custom.status_code == 200
    assert "Cost basis: 80% of the ask walk ▾" in custom.text
    assert 'name="basis" value="custom"' in custom.text
    assert 'name="pct" value="80"' in custom.text

    # The view toggle keeps the basis (the acquisition table's
    # show-all link rides beside it).
    assert (
        f'href="/plans/{plan_id}?tab=materials&amp;all=1&amp;basis=split"'
        in split.text
    )

    # Every marking form carries the basis: verdicts, reset, the
    # phase-bulk toggles, and the per-node chips.
    assert split.text.count('name="basis" value="split"') >= 4

    # The action preserves the viewed basis: the 303 lands back on the
    # detail at the same basis — a reset to the ask-walk default after
    # applying split-basis verdicts reads as the basis being ignored.
    applied = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={
            "apply": "verdicts", "sourcing": "purchase", "basis": "split",
        },
        follow_redirects=False,
    )
    assert applied.status_code == 303
    # The 303 lands back at the same basis; #314's consequence counts
    # ride the same URL when the flip changed the necessity set (the
    # verdicts apply kills two nodes here).
    assert applied.headers["location"].startswith(
        f"/plans/{plan_id}?basis=split&killed="
    )
    assert "#phase-row-" in applied.headers["location"]

    # A plain action (no basis fields) redirects without the basis
    # param — absence-means-default keeps links honest. #314's named
    # consequence still rides it: the reset revives the two nodes the
    # verdict-apply killed.
    plain = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"apply": "reset", "sourcing": "build"},
        follow_redirects=False,
    )
    assert plain.status_code == 303
    assert "basis=" not in plain.headers["location"]
    assert "revived=2" in plain.headers["location"]


@respx.mock
async def test_plan_detail_bulk_flip_skips_the_target(client, chain_db):  # noqa: F811
    """The bulk action never marks the end product Purchase (the
    owner's 2026-12-02 direction, the Caracal review catch): the
    target's buy verdict is a cheaper-to-buy flag on its row, not a
    sourcing decision the bulk apply makes — the plan is a build plan,
    and the profit readout is build economics. An intermediate's buy
    verdict (CPG, cheap on the book) still flips."""
    await _login(client)
    chain_db.add_all(
        [
            MarketOrder(
                order_id=641, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.5,
                volume_remain=1_000_000_000, volume_total=1_000_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            # CPG cheap on the book: its verdict reads Buy.
            MarketOrder(
                order_id=642, region_id=10000002, type_id=20410,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=1.0, volume_remain=10_000, volume_total=10_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=643, region_id=10000002, type_id=16672,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=20.0, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=644, region_id=10000002, type_id=4100,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=2.0, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=645, region_id=10000002, type_id=4102,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=0.5, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            # The Typhoon ask far below build cost: the target's own
            # verdict reads Buy too — the flag the bulk apply must not
            # act on.
            MarketOrder(
                order_id=646, region_id=10000002, type_id=644, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=10_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()
    export = await client.post(
        "/plans",
        data={"target": 644, "qty": 10, "name": "Target Skips Bulk"},
        follow_redirects=False,
    )
    assert export.status_code == 303
    plan_id = int(export.headers["location"].rstrip("/").split("/")[-1])

    bulk = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"apply": "verdicts", "sourcing": "purchase"},
        follow_redirects=False,
    )
    assert bulk.status_code == 303
    nodes = (
        (
            await chain_db.execute(
                select(BuildPlanNode)
                .where(BuildPlanNode.plan_id == plan_id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    target = next(node for node in nodes if node.is_target)
    cpg = next(node for node in nodes if node.type_id == 20410)
    assert target.sourcing == "build"  # the flag, never a bulk flip
    assert cpg.sourcing == "purchase"  # an intermediate's verdict lands


@respx.mock
async def test_target_cheaper_to_buy_renders_as_a_flag(client, chain_db):  # noqa: F811
    """The Caracal review follow-up (owner, 2026-12-02): when buying the
    finished product beats a full-market build, the fact renders as a
    labeled flag line — with the reconciliation the panel was missing
    (the readout counts only the stock gap; pool stock is sunk) — and
    the verdict table carries no target row at all, so nothing reads as
    buy-and-flip advice."""
    await _login(client)
    chain_db.add_all(
        [
            MarketOrder(
                order_id=661, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.5,
                volume_remain=1_000_000_000, volume_total=1_000_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=662, region_id=10000002, type_id=20410,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=100.0, volume_remain=10_000, volume_total=10_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=663, region_id=10000002, type_id=16672,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=20.0, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=664, region_id=10000002, type_id=4100,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=2.0, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=665, region_id=10000002, type_id=4102,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=0.5, volume_remain=1_000_000, volume_total=1_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            # The Typhoon ask far below build cost: buying the finished
            # product beats a full-market build.
            MarketOrder(
                order_id=666, region_id=10000002, type_id=644, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=10_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()

    page = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert page.status_code == 200
    # The flag line: labeled, reconciled, never a verdict chip.
    assert "Cheaper to buy than build — the finished Typhoon" in page.text
    assert "builds from zero" in page.text
    # The verdict table carries no target row.
    assert '<span class="muted">— the target</span>' not in page.text


@respx.mock
async def test_plan_detail_carries_invention_inputs(client, invention_chain_db):  # noqa: F811
    """The invention pin: a T2 plan's detail economics includes its
    expected datacores (the input-cost tile's invention clause) — the
    overlay survives the snapshot round-trip."""
    await _login(client)
    invention_chain_db.add_all(
        [
            MarketOrder(
                order_id=701, region_id=10000002, type_id=20172,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=100_000.0, volume_remain=10_000, volume_total=10_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=702, region_id=10000002, type_id=20416,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=150_000.0, volume_remain=10_000, volume_total=10_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=703, region_id=10000002, type_id=22440,
                system_id=30000142, location_id=60003760, is_buy_order=False,
                price=240_000_000, volume_remain=100, volume_total=100,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
        ]
    )
    await invention_chain_db.commit()
    export = await client.post(
        "/plans",
        data={"target": 22440, "qty": 1, "name": "T2 Invention Pin Test"},
        follow_redirects=False,
    )
    assert export.status_code == 303
    plan_id = int(export.headers["location"].rsplit("/", 1)[1])
    detail = await client.get(f"/plans/{plan_id}")
    assert detail.status_code == 200
    assert f'href="/plans/{plan_id}?tab=market"' in detail.text
    # 224 datacores of each type at the seeded prices.
    assert "+ invention" in detail.text


@respx.mock
async def test_invention_input_move_chips(client, invention_chain_db):  # noqa: F811
    """#413's type-keyed Move markings on the invention inputs: the
    Invention tab's datacore rows carry the working chip — offered when
    the staged buffer covers the CEILING bill (the haul target the move
    satisfies, never the pinned per-attempt Expected the columns read)
    — and the POST flips the acquisition row's flavor: never a market
    line, never in the ⚗ list, the requirement keeping its ceiling
    basis. A partial buffer reads the where-to-find hint with no chip
    (the node-level rule)."""
    from sqlalchemy import select

    from app.models import BuildPlanMaterial

    await _login(client)
    # The office staged as the buffer: one datacore's full ceiling (14
    # attempts — 2× the 7 bought — × 32 per attempt = 448), the other
    # partial (300 of 448).
    invention_chain_db.add_all(
        [
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9400,
                type_id=27,
                quantity=1,
                location_id=8000,
                location_flag="OfficeFolder",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=True,
            ),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9401,
                type_id=20172,
                quantity=448,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=False,
            ),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9402,
                type_id=20416,
                quantity=300,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=False,
            ),
        ]
    )
    await invention_chain_db.commit()
    export = await client.post(
        "/plans",
        data={"target": 22440, "qty": 1, "buf": "office:8000"},
        follow_redirects=False,
    )
    assert export.status_code == 303
    plan_id = int(export.headers["location"].rsplit("/", 1)[1].split("?")[0])

    # The Invention tab: the covered datacore offers its chip; the
    # partial one reads the where-to-find hint with no chip.
    detail = (await client.get(f"/plans/{plan_id}?tab=invention")).text
    assert 'name="material" value="20172"' in detail
    assert 'name="material" value="20416"' not in detail
    assert "· buffer 300" in detail

    # Marking: the row flips — the ceiling requirement keeps its basis,
    # the release chip renders, and the ⚗ list drops the moved input
    # (nothing buys a move) while the partial one stays.
    marked = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"material": 20172, "sourcing": "move", "tab": "invention"},
        follow_redirects=False,
    )
    assert marked.status_code == 303
    row = (
        await invention_chain_db.execute(
            select(BuildPlanMaterial)
            .where(
                BuildPlanMaterial.plan_id == plan_id,
                BuildPlanMaterial.type_id == 20172,
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert row.acquire_via == "Move from buffer"
    assert not row.is_purchase_line
    assert row.required_qty == 448  # the ceiling bill, unchanged
    detail = (await client.get(f"/plans/{plan_id}?tab=invention")).text
    assert "moving from buffer" in detail
    dialog = detail.split('id="inv-multibuy-text"')[1].split("</textarea>")[0]
    assert "Datacore - Minmatar Starship Engineering" not in dialog
    assert "Datacore - Nanite Engineering" in dialog
    # The Export column reads the move, never a buy routing.
    assert "moved from the buffer — never bought" in detail

    # Releasing restores the market flavor and the ⚗ line.
    await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"material": 20172, "sourcing": "build", "tab": "invention"},
        follow_redirects=False,
    )
    row = (
        await invention_chain_db.execute(
            select(BuildPlanMaterial)
            .where(
                BuildPlanMaterial.plan_id == plan_id,
                BuildPlanMaterial.type_id == 20172,
            )
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert row.acquire_via == "Market"
    detail = (await client.get(f"/plans/{plan_id}?tab=invention")).text
    dialog = detail.split('id="inv-multibuy-text"')[1].split("</textarea>")[0]
    assert "Datacore - Minmatar Starship Engineering" in dialog


@respx.mock
async def test_copy_wave_reads_in_progress(client, invention_chain_db):  # noqa: F811
    """#299's plan-7 find (the owner's duplicate-install risk): while
    synced copy work runs on a copy wave's blueprint, the tile renders
    its PROGRESS — the runs in flight and the delivery — never its
    install ask, so a shrinking count can't read as a forgotten
    install; the ask returns once the work lands. The hover names the
    live-derivation mechanics either way (the count is a remaining
    need re-derived each refresh, never a second ask)."""
    from datetime import timedelta

    from app.db import utc_now
    from app.esi.assets import OWNER_CORPORATION
    from app.models import IndustryJob

    await _login(client)
    export = await client.post(
        "/plans",
        data={"target": 22440, "qty": 1, "name": "Copy Progress Test"},
        follow_redirects=False,
    )
    assert export.status_code == 303
    plan_id = int(export.headers["location"].rsplit("/", 1)[1].split("?")[0])

    # Without in-flight work: the copy tile asks (its job-runs line)
    # with the live-derivation hover.
    detail = (await client.get(f"/plans/{plan_id}?tab=installs")).text
    assert "Job Runs" in detail
    assert "re-derived each refresh" in detail

    # An active copy job on the source blueprint, installed by a plan
    # participant: the tile reads in progress — the runs in flight and
    # the delivery — and the ask hides.
    invention_chain_db.add(
        IndustryJob(
            owner_type=OWNER_CORPORATION,
            owner_id=98000001,
            job_id=555001,
            installer_id=MAIN,
            activity_id=5,
            blueprint_type_id=998,
            runs=14,
            successful_runs=None,
            status="active",
            start_date=utc_now() - timedelta(hours=1),
            end_date=utc_now() + timedelta(hours=2),
            station_id=None,
        )
    )
    await invention_chain_db.commit()
    detail = (await client.get(f"/plans/{plan_id}?tab=installs")).text
    assert "in progress" in detail
    assert "14 runs copying" in detail
    assert "delivers in" in detail
    assert "Job Runs" not in detail  # the ask never reads as a second install
    # The hover stays — the mechanics explain the state either way.
    assert "re-derived each refresh" in detail

    # The work lands: the ask returns (the remaining need re-derives).
    job = await invention_chain_db.get(
        IndustryJob, (OWNER_CORPORATION, 98000001, 555001)
    )
    job.status = "delivered"
    await invention_chain_db.commit()
    detail = (await client.get(f"/plans/{plan_id}?tab=installs")).text
    assert "Job Runs" in detail


@respx.mock
async def test_invention_batch_alignment(client, invention_chain_db):  # noqa: F811
    """#468 (the plan-7 find, the owner's refinement): the pending
    batch card carries the suggested split across the pool's ELIGIBLE
    installers — the overlay's activity-8 skill gate over the
    participants, each with their FREE research slots (the same pool
    the copy jobs occupy) — capacity-weighted: a sole inventor takes
    everything, and when an already-scheduled installer can't hold an
    even share the freest cover for them. Guidance, never an
    assignment."""
    from datetime import timedelta

    from app.db import utc_now
    from app.esi.assets import OWNER_CORPORATION
    from app.models import IndustryJob, Skill

    await _login(client)

    def skills(owner_id, levels):
        return [
            Skill(
                owner_type="character",
                owner_id=owner_id,
                skill_id=skill_id,
                trained_skill_level=level,
                active_skill_level=level,
                skillpoints_in_skill=1000 * level,
            )
            for skill_id, level in levels.items()
        ]

    # The main holds the Panther's invention skill set with a full lab
    # budget (1 base + Laboratory Operation 5 + Advanced 4 = 10
    # research slots).
    invention_chain_db.add_all(
        skills(MAIN, {11433: 1, 11445: 1, 21791: 1, 3406: 5, 24624: 4})
    )
    await invention_chain_db.commit()
    export = await client.post(
        "/plans",
        data={"target": 22440, "qty": 1, "name": "Alignment Test"},
        follow_redirects=False,
    )
    assert export.status_code == 303
    plan_id = int(export.headers["location"].rsplit("/", 1)[1].split("?")[0])

    # Sole eligible inventor: the split lands the batch on the main,
    # the hover carrying the free-slot basis.
    detail = (await client.get(f"/plans/{plan_id}?tab=invention")).text
    assert "align Test Pilot ×7" in detail
    assert "free slot" in detail

    # The corp-mate gains the skills but is already scheduled — four
    # active copy jobs occupy their research slots (1 + 5 − 4 = 2
    # free against the main's 10): the split weights by FREE capacity,
    # 5/2 over 7 attempts, never a blind even split.
    invention_chain_db.add_all(
        skills(CORP_MEMBER, {11433: 1, 11445: 1, 21791: 1, 3406: 5})
    )
    invention_chain_db.add_all(
        IndustryJob(
            owner_type=OWNER_CORPORATION,
            owner_id=98000001,
            job_id=556000 + index,
            installer_id=CORP_MEMBER,
            activity_id=5,
            blueprint_type_id=998,
            runs=1,
            successful_runs=None,
            status="active",
            start_date=utc_now() - timedelta(hours=1),
            end_date=utc_now() + timedelta(hours=2),
            station_id=None,
        )
        for index in range(4)
    )
    await invention_chain_db.commit()
    detail = (await client.get(f"/plans/{plan_id}?tab=invention")).text
    assert "align Corp Mate ×2 · Test Pilot ×5" in detail
    # The uneven case explains itself: the hover names each
    # installer's free slots.
    assert "Corp Mate: 2 attempts (2 free slots)" in detail
    assert "Test Pilot: 5 attempts (10 free slots)" in detail


@respx.mock
async def test_plan_page_split_market_selections(client, chain_db):  # noqa: F811
    """Issue #189's split: with bmkt pointing at a second hub, the buy
    side (the raw-gap walk) prices at the BUY hub's book while the
    sell side (the target's ask) stays at the sell hub — and an
    unknown bmkt falls back to the sell choice (pre-split behavior)."""
    await _login(client)
    hub = SyncHub(
        kind="region", name="Delve", region_id=10000016,
        enabled=True, is_seed=False,
    )
    chain_db.add(hub)
    chain_db.add_all(
        [
            # The Forge book: Tritanium at 2.5/2.7 and the Typhoon ask.
            MarketOrder(
                order_id=601, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.5,
                volume_remain=10_000_000, volume_total=10_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=602, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.7,
                volume_remain=500_000_000, volume_total=500_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=603, region_id=10000002, type_id=644, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=240_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            # Delve's book: Tritanium alone, dearer, with NO Typhoon
            # ask — the sell side must not read it.
            MarketOrder(
                order_id=604, region_id=10000016, type_id=34, system_id=30000030,
                location_id=60012595, is_buy_order=False, price=4.0,
                volume_remain=1_000_000_000, volume_total=1_000_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()

    split = await client.get(
        "/planner/plan", params={"target": 644, "qty": 10, "bmkt": hub.id}
    )
    assert split.status_code == 200
    # The split surfaces: the Buy at picker left of the sell picker
    # (Auto the sell-side default — the buy pin overrides it), the
    # panel's buy-side wording, and the setup summary line.
    assert 'data-activity="bmkt"' in split.text
    assert "Buy at: Delve ▾" in split.text
    assert 'data-activity="bmkt"' in split.text.split('data-activity="mkt"')[0]
    assert "buying at <b>Delve</b>" in split.text
    assert "· buys at Delve" in split.text
    # The sell tile still reads the Forge's ask (Delve has none) — the
    # recommended hub, named in the tile (#490).
    assert "(240,000,000.00 Ƶ per Typhoon)" in split.text
    assert "at <b>The Forge — Jita</b> — the best return across the enabled markets" in (
        split.text
    )
    # The raw walk prices Tritanium at Delve's flat 4.0 — the unit
    # price is the split's sharp signal (the total rides the walked
    # need). A pinned buy keeps the plain each-form (no where suffix).
    market = split.text.split("market is the floor", 1)[1]
    assert "Tritanium" in market
    assert "(4.00 Ƶ each)" in market

    # An unknown bmkt falls back to Auto: the multi-hub walk prices
    # Tritanium at the Forge's volume-weighted ≈2.67 (Delve's 4.0
    # loses), the chosen hub named in the row (#490).
    fallback = await client.get(
        "/planner/plan", params={"target": 644, "qty": 10, "bmkt": 999999}
    )
    assert fallback.status_code == 200
    assert "(240,000,000.00 Ƶ per Typhoon)" in fallback.text
    fallback_market = fallback.text.split("market is the floor", 1)[1]
    assert "(2.67 Ƶ each at The Forge — Jita)" in fallback_market
    assert "(4.00 Ƶ each)" not in fallback_market


@respx.mock
async def test_plan_detail_split_market_pins(client, chain_db):  # noqa: F811
    """The rendered plan honors the split pins: raw gaps price at the
    pinned BUY hub while the sell tile and profit readout stay at the
    pinned sell hub (issue #189)."""
    await _login(client)
    hub = SyncHub(
        kind="region", name="Delve", region_id=10000016,
        enabled=True, is_seed=False,
    )
    chain_db.add(hub)
    chain_db.add_all(
        [
            MarketOrder(
                order_id=621, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.5,
                volume_remain=1_000_000_000, volume_total=1_000_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=622, region_id=10000002, type_id=644, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=240_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=623, region_id=10000016, type_id=34, system_id=30000030,
                location_id=60012595, is_buy_order=False, price=4.0,
                volume_remain=1_000_000_000, volume_total=1_000_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()
    export = await client.post(
        "/plans",
        data={"target": 644, "qty": 10, "bmkt": hub.id, "name": "Split Pins Test"},
        follow_redirects=False,
    )
    assert export.status_code == 303
    plan_id = int(export.headers["location"].rstrip("/").split("/")[-1])

    detail = await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    assert detail.status_code == 200
    # The pinned-market line names both sides — the sell pin is Auto
    # (#490: the export carried no mkt), the buy pin Delve; the sell
    # side still reads the recommended hub's ask (Delve has none).
    assert (
        "Build-vs-buy verdicts at <b>Auto — best return across enabled markets</b>,"
        " buying at <b>Delve</b>" in detail.text
    )
    assert "(240,000,000.00 Ƶ per Typhoon)" in detail.text
    # The buy side prices at the pinned buy hub: Tritanium's unit is
    # Delve's 4.0, not the Forge walk's 2.5.
    gaps = detail.text.split("Raw gaps — the market is the floor", 1)[1]
    assert "(4.00 Ƶ each)" in gaps
    assert "(2.50 Ƶ each)" not in gaps


@respx.mock
async def test_plan_detail_renders_the_sale_location_block(client, chain_db):  # noqa: F811
    """#490 on the campaign plan (the owner's named surface): the
    Market tab carries the where-to-sell comparison — every enabled
    hub's floor ask, book depth against the plan's quantity, and
    30-day velocity, the best ask recommended. From sales onward the
    block renders in the money-forward zone before the estimate
    story; while tracking it rides the estimate."""
    await _login(client)
    hub = SyncHub(
        kind="region", name="Delve", region_id=10000016,
        enabled=True, is_seed=False,
    )
    chain_db.add(hub)
    await chain_db.flush()
    today = utc_now().date()
    chain_db.add_all(
        [
            MarketOrder(
                order_id=821, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.5,
                volume_remain=1_000_000_000, volume_total=1_000_000_000,
                min_volume=1, range="region", issued=datetime(2026, 12, 1),
                duration=90,
            ),
            MarketOrder(
                order_id=822, region_id=10000002, type_id=20410, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=100.0,
                volume_remain=10_000, volume_total=10_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=823, region_id=10000002, type_id=16672, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=20.0,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=824, region_id=10000002, type_id=4100, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.0,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=825, region_id=10000002, type_id=4102, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=0.5,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            # Both hubs list the Typhoon: Delve dearer (the pick), its
            # five units of depth thin against the ×10 plan.
            MarketOrder(
                order_id=826, region_id=10000002, type_id=644, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=240_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=827, region_id=10000016, type_id=644, system_id=30000030,
                location_id=60012595, is_buy_order=False, price=260_000_000,
                volume_remain=5, volume_total=5, min_volume=1, range="region",
                issued=datetime(2026, 12, 1), duration=90,
            ),
            *[
                MarketHistory(
                    region_id=10000002, type_id=644, date=today - timedelta(days=i),
                    average=1.0, highest=1.0, lowest=1.0, order_count=10, volume=50,
                )
                for i in range(3)
            ],
        ]
    )
    await chain_db.commit()
    export = await client.post(
        "/plans",
        data={"target": 644, "qty": 10, "name": "Sale Location Test"},
        follow_redirects=False,
    )
    assert export.status_code == 303
    plan_id = int(export.headers["location"].rstrip("/").split("/")[-1].split("?")[0])

    detail = await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    assert detail.status_code == 200
    # The block rides the estimate zone while tracking.
    assert 'id="sale-recommendation"' in detail.text
    assert "recommended</span> Delve" in detail.text
    assert "(260,000,000.00 Ƶ per Typhoon)" in detail.text
    assert ">thin</span>" in detail.text  # 5 units of depth against 10
    assert "5/day" in detail.text  # the Forge's velocity context (150 over the window)
    # The sell tile names the recommended hub.
    assert (
        "at <b>Delve</b> — the best return across the enabled markets" in detail.text
    )

    # From sales onward the block moves to the money-forward zone —
    # ahead of the estimate story's details element.
    await client.post(f"/plans/{plan_id}/activate", follow_redirects=False)
    await client.post(f"/plans/{plan_id}/complete", follow_redirects=False)
    sales = await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    assert sales.status_code == 200
    assert 'id="sale-recommendation"' in sales.text
    assert (
        sales.text.index('id="sale-recommendation"')
        < sales.text.index('class="plan-section estimate-story"')
    )


@respx.mock
async def test_market_panel_chips_act_pre_render(client, chain_db):  # noqa: F811
    """#211: the Market panel's verdicts become actionable before
    Render — the bulk chips and the per-row toggles are native URL
    links, and a marking re-renders the whole page: the marked node's
    chip reads Purchase, its requirement joins the acquisition table
    as a purchase line, its raw demands drop, and the deal loses it
    (purchased nodes never install — the persisted scheduler's own
    rule). The export form carries the markings as hidden fields."""
    await _login(client)
    chain_db.add_all(
        [
            MarketOrder(
                order_id=411, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.5,
                volume_remain=10_000_000, volume_total=10_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=412, region_id=10000002, type_id=20410, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=100.0,
                volume_remain=10_000, volume_total=10_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=413, region_id=10000002, type_id=16672, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=20.0,
                volume_remain=1_000_000, volume_total=1_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=414, region_id=10000002, type_id=644, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=240_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()
    page = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert page.status_code == 200

    # The apply chip: still-Build nodes whose verdict says Buy (the
    # honest gate; never the target). Follow its href.
    apply_match = re.search(
        r'href="(/planner/plan\?[^"]*)"[^>]*>Apply buy verdicts', page.text
    )
    assert apply_match, "no apply chip rendered"
    marked = await client.get(apply_match.group(1).replace("&amp;", "&"))
    assert marked.status_code == 200
    text = marked.text

    # The export form serializes the markings (the deal-param shape).
    assert re.search(
        r'<input type="hidden" name="buy" value="\d+\.\d+">', text
    )
    # The marked rows' authoritative chips read Purchase; the reset
    # chip replaces the apply chip.
    assert 'class="verdict-chip purchase" href=' in text
    reset_match = re.search(r'href="(/planner/plan\?[^"]*)"[^>]*>Reset to Build', text)
    assert reset_match, "no reset chip after marking"
    # The acquisition table carries the purchase lines (the marked
    # commodities' requirement moved there), and their raw demands
    # dropped (the fuel/ice the carbide chain demanded).
    acquisition = text.split("Raw materials — acquisition", 1)[1]
    assert ">purchase</span>" in acquisition
    # The marked node left the deal (purchased nodes never install —
    # the persisted scheduler's own rule): its per-node deal chips
    # render nowhere (the deal params are keyed by the node unit, so
    # the CPG's chips carry deal=20410.<phase>-<character> hrefs when
    # it deals, and none when it doesn't).
    assert "deal=20410." not in text.replace("&amp;", "&")

    # The reset chip clears every marking — the page returns to the
    # unmarked default (no buy params serialize).
    reset = await client.get(reset_match.group(1).replace("&amp;", "&"))
    assert reset.status_code == 200
    assert '<input type="hidden" name="buy"' not in reset.text
    assert ">purchase</span>" not in reset.text


@respx.mock
async def test_market_panel_per_row_toggle_flips_one_node(client, chain_db):  # noqa: F811
    """The per-row chip beside the recommendation: one click marks
    exactly that node purchase — the page re-renders with the single
    buy param, and the chip's own href reverses it."""
    await _login(client)
    chain_db.add_all(
        [
            MarketOrder(
                order_id=421, region_id=10000002, type_id=34, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=2.5,
                volume_remain=10_000_000, volume_total=10_000_000, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
            MarketOrder(
                order_id=422, region_id=10000002, type_id=644, system_id=30000142,
                location_id=60003760, is_buy_order=False, price=240_000_000,
                volume_remain=100, volume_total=100, min_volume=1,
                range="region", issued=datetime(2026, 12, 1), duration=90,
            ),
        ]
    )
    await chain_db.commit()
    page = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert page.status_code == 200

    # One verdict row's Build chip: the carbide (its book exists? not
    # seeded here — the CPG's toggle works regardless of the verdict:
    # the chip is the authoritative state, never the recommendation).
    toggle = re.search(
        r'href="(/planner/plan\?[^"]*buy=\d+\.\d+[^"]*)"'
        r' title="Marked Build[^"]*">Build</a>',
        page.text,
    )
    assert toggle, "no per-row Build toggle rendered"
    marked = await client.get(toggle.group(1).replace("&amp;", "&"))
    assert marked.status_code == 200
    buy_params = re.findall(r'name="buy" value="(\d+\.\d+)"', marked.text)
    assert len(buy_params) == 1  # exactly the one node

    # The marked chip now reads Purchase and its href drops the param.
    unmark = re.search(
        r'href="(/planner/plan\?[^"]*)"[^>]*'
        r'title="Marked Purchase[^"]*">Purchase</a>',
        marked.text,
    )
    assert unmark, "no unmark chip after marking"
    assert "buy=" not in unmark.group(1).replace("&amp;", "&").split("?")[1] or all(
        f"buy={value}" not in unmark.group(1) for value in buy_params
    )
    restored = await client.get(unmark.group(1).replace("&amp;", "&"))
    assert '<input type="hidden" name="buy"' not in restored.text


def _fit(family: str, size: str, me: float, security: dict | None = None):
    """A hand-built RigFit for the coverage tests."""
    from app.facilities import RigFit

    return RigFit(
        type_id=0,
        name=f"Standup {size}-Set Test",
        family=family,
        size=size,
        tier="t2",
        faction=False,
        me_base=me,
        te_base=0.0,
        calibration=0,
        security=security or {"highsec": 1.0, "lowsec": 1.0, "nullsec": 1.0},
    )


def _row(registration_id: int, name: str, structure_type: str, rigs):
    """A hand-built RegistrationRow for the coverage tests."""
    from app.facilities import RegistrationRow

    return RegistrationRow(
        registration_id=registration_id,
        structure_id=registration_id,
        activity="manufacturing",
        structure_name=name,
        structure_type=structure_type,
        system_id=None,
        system_name=None,
        security_class="lowsec",
        rigs=list(rigs),
        tax_rate=None,
        is_default=False,
        supercapital_assembly=False,
        fw_space=False,
    )


def test_coverage_gaps_name_the_best_alternative():
    """#438 (the owner's idea from the #436 rounds): the per-family
    coverage comparison — a covered family reads nothing; an
    uncovered one names the best alternative among the activity's
    other registrations (the strongest ME at its own security
    class); the two uncovered states read differently — 'no rig
    here' when a covering rig exists at the facility's size but is
    not fitted, 'no rig exists at this size' when no rig of the
    size class covers the family anywhere (the Sotiyo/drones
    shape). Stations and no-selections never chip."""
    from app.routes.planner import _coverage_gaps

    chosen = _row(
        1,
        "The Sotiyo",
        "sotiyo",
        [_fit("ship", "XL", 4.2), _fit("structure-component", "XL", 4.2)],
    )
    azbel = _row(2, "The Azbel", "azbel", [_fit("drone", "L", 3.8)])
    raitaru = _row(3, "The Raitaru", "raitaru", [_fit("drone", "M", 2.0)])
    rows = [chosen, azbel, raitaru]
    sizes = {
        "drone": frozenset({"M", "L"}),
        "component-advanced": frozenset({"XL", "L", "M"}),
        "ship": frozenset({"XL", "L", "M"}),
    }

    # Covered families read nothing; drones on the Sotiyo is the
    # structural case (no XL drone rig exists); the alternative names
    # the strongest cover (the Azbel's 3.8 over the Raitaru's 2.0).
    gaps = _coverage_gaps(
        {"ship", "drone", "component-advanced"}, chosen, rows, sizes
    )
    assert [gap["family"] for gap in gaps] == ["drone"]
    assert gaps[0]["label"] == "drones"
    assert gaps[0]["structural"] is True
    assert gaps[0]["alternative_name"] == "The Azbel"
    assert gaps[0]["alternative_me"] == 3.8

    # 'Not fitted' — the covering rig exists at the facility's size,
    # just not here: a different state from the structural verdict.
    plain = _row(4, "The Bare Azbel", "azbel", [])
    gaps = _coverage_gaps({"drone"}, plain, [plain, azbel], sizes)
    assert gaps[0]["structural"] is False
    assert gaps[0]["alternative_name"] == "The Azbel"

    # No alternative anywhere: the chip carries the state alone.
    gaps = _coverage_gaps({"drone"}, plain, [plain], sizes)
    assert gaps[0]["alternative_name"] is None

    # Stations and no-selections never chip.
    assert _coverage_gaps({"drone"}, None, rows, sizes) == []
    station = _row(5, "A Station", "station", [])
    assert _coverage_gaps({"drone"}, station, rows, sizes) == []
