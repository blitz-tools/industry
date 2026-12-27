"""The plan-of-plans overview (#498): the combined bill — the stacking
scenario of record (100 + 200 + 300 of one input across three plans =
one demand line at 600, the split riding beside the total), the
multibuy gap composition (move lines and covered lines excluded), the
haul-trip grouping by chosen hub with the served-plan chips, the
unlisted bucket (a need no enabled market lists is never dropped),
and the route's scope calls: active plans only, drafts joining on
activation, the auth gate."""

import json
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
import respx
from sqlalchemy import select, update

from app.db import utc_now
from app.hauling import (
    SESSION_MARKETS_KEY,
    PlanDemand,
    PlanShare,
    market_chip_links,
    material_buy_gaps,
    parse_market_selection,
    remember_markets,
    shape_bill,
    stack_demands,
)
from app.markets import BuyQuote, HubRow, hub_rows
from app.models import (
    BuildPlan,
    BuildPlanMaterial,
    HaulingPickup,
    MarketOrder,
    SyncHub,
    UniverseLocation,
)
from app.plans import MOVE_ACQUIRE
from app.scheduler import invalidate_plan_schedule
from app.sourcing import HubQuote, SourcedQuote
from tests.conftest import token_response
from tests.test_planner_plan import MAIN, planner_db  # noqa: F401 (fixture)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"

FORGE = 10000002
HEIMATAR = 10000030
STATION = 60003760
FORGE_LABEL = "The Forge — Jita"
HEIMATAR_LABEL = "Heimatar — Rens"
TRITANIUM = 34
CPG = 20410
PYERITE = 35
MEXALLON = 36


def _hub(hub_id, name):
    """A fixture HubRow — the registry row's denormalized facts, the
    region shape the seeds carry."""
    return HubRow(
        id=hub_id,
        kind="region",
        name=name,
        region_id=10000002 + hub_id,
        location_id=None,
        enabled=True,
        is_seed=True,
        hub_system=None,
        system_name=None,
    )


def _sourced(hub, unit, covered, need, *, short=False):
    """A fixture SourcedQuote: the hub's walked quote at ``need``,
    no alternatives (the grouping under test is the chosen hub)."""
    return SourcedQuote(
        best=HubQuote(
            hub=hub,
            quote=BuyQuote(
                unit_price=unit,
                total=unit * covered,
                covered_volume=covered,
                short=short,
            ),
            floor_ask=unit,
            top_bid=None,
        ),
        alternatives=(),
        short=short,
        need=need,
    )


def _sourced_with_alts(hub, unit, covered, need, alt_specs):
    """A fixture SourcedQuote carrying where-else candidates: each
    spec a (hub, unit price, covered volume, need) tuple — #498's
    alternatives rendering under test."""
    alternatives = tuple(
        HubQuote(
            hub=alt_hub,
            quote=BuyQuote(
                unit_price=alt_unit,
                total=alt_unit * alt_covered,
                covered_volume=alt_covered,
                short=alt_covered < alt_need,
            ),
            floor_ask=alt_unit,
            top_bid=None,
        )
        for alt_hub, alt_unit, alt_covered, alt_need in alt_specs
    )
    return SourcedQuote(
        best=HubQuote(
            hub=hub,
            quote=BuyQuote(
                unit_price=unit,
                total=unit * covered,
                covered_volume=covered,
                short=covered < need,
            ),
            floor_ask=unit,
            top_bid=None,
        ),
        alternatives=alternatives,
        short=covered < need,
        need=need,
    )


# --- The pure core -----------------------------------------------------------------


def test_stacking_sums_per_type_and_orders_the_split():
    """The scenario of record: 100 + 200 + 300 of one input across three
    plans is ONE demand line at 600, the split quantity-desc so the
    render is deterministic across syncs."""
    stack, shares = stack_demands(
        [
            PlanDemand(1, "Plan 1", {TRITANIUM: 100}),
            PlanDemand(2, "Plan 2", {TRITANIUM: 200, CPG: 4}),
            PlanDemand(3, "Plan 3", {TRITANIUM: 300}),
        ]
    )
    assert stack == {TRITANIUM: 600, CPG: 4}
    assert [(share.plan_id, share.quantity) for share in shares[TRITANIUM]] == [
        (3, 300),
        (2, 200),
        (1, 100),
    ]
    assert [(share.plan_id, share.quantity) for share in shares[CPG]] == [(2, 4)]


def test_material_buy_gaps_exclude_moves_and_covered_lines():
    """The multibuy composition, type-keyed: required − available per
    line, move lines excluded (#413: nothing buys a move), covered
    lines dropped, same-type lines summed."""
    rows = [
        BuildPlanMaterial(
            plan_id=1, type_id=TRITANIUM, name="Tritanium",
            required_qty=150, available_qty=50,
        ),
        BuildPlanMaterial(
            plan_id=1, type_id=PYERITE, name="Pyerite",
            required_qty=10, available_qty=0, acquire_via=MOVE_ACQUIRE,
        ),
        BuildPlanMaterial(
            plan_id=1, type_id=MEXALLON, name="Mexallon",
            required_qty=10, available_qty=10,
        ),
        BuildPlanMaterial(
            plan_id=1, type_id=TRITANIUM, name="Tritanium",
            required_qty=90, available_qty=0,
        ),
    ]
    assert material_buy_gaps(rows) == {TRITANIUM: 190}


def test_shape_bill_groups_trips_and_keeps_unlisted():
    """The priced lines group by their chosen hub — one trip per source
    market with the walked ISK, the freight m³, the short count, and
    the plans served (deduped) — while a type no enabled market lists
    lands in its own bucket, never dropped. Short lines carry the
    shortfall at their chosen hub."""
    stack = {TRITANIUM: 600, CPG: 10, PYERITE: 50, MEXALLON: 7}
    shares = {
        TRITANIUM: (
            PlanShare(2, "Plan 2", 200),
            PlanShare(1, "Plan 1", 100),
        ),
        CPG: (PlanShare(1, "Plan 1", 4), PlanShare(2, "Plan 2", 6)),
        PYERITE: (PlanShare(3, "Plan 3", 50),),
        MEXALLON: (PlanShare(3, "Plan 3", 7),),
    }
    sourced = {
        TRITANIUM: _sourced(_hub(1, "Jita"), 4.0, 600, 600),
        CPG: _sourced(_hub(1, "Jita"), 900.0, 10, 10),
        PYERITE: _sourced(_hub(2, "Rens"), 2.0, 20, 50, short=True),
    }
    names = {
        TRITANIUM: "Tritanium",
        CPG: "Capital Power Generator",
        PYERITE: "Pyerite",
        MEXALLON: "Mexallon",
    }
    volumes = {TRITANIUM: 0.01, CPG: 100.0, PYERITE: 0.01, MEXALLON: None}
    bill = shape_bill(
        stack, shares, sourced, names, volumes, ["Plan 1", "Plan 2", "Plan 3"], 2
    )
    # Lines order need-desc, name for ties.
    assert [line.type_id for line in bill.lines] == [TRITANIUM, PYERITE, CPG]
    # Trips group by chosen hub, lines-desc first.
    assert [trip.hub for trip in bill.trips] == ["Jita", "Rens"]
    jita = bill.trips[0]
    assert [line.type_id for line in jita.lines] == [TRITANIUM, CPG]
    assert jita.isk == 600 * 4.0 + 10 * 900.0
    assert jita.m3 == 600 * 0.01 + 10 * 100.0
    assert jita.short_lines == 0
    # The served plans dedupe across the trip's lines.
    assert [share.label for share in jita.plans] == ["Plan 2", "Plan 1"]
    rens = bill.trips[1]
    assert rens.lines[0].short is True
    assert rens.lines[0].short_qty == 30
    assert rens.short_lines == 1
    # The unlisted type renders its own bucket — never dropped.
    assert [line.type_id for line in bill.unlisted] == [MEXALLON]
    assert bill.unlisted[0].hub is None
    assert bill.unlisted[0].unit_price is None
    assert bill.unlisted[0].m3 is None
    # Totals: the walked costs and known volumes only.
    assert bill.isk_total == 600 * 4.0 + 10 * 900.0 + 20 * 2.0
    assert bill.m3_total == 600 * 0.01 + 10 * 100.0 + 50 * 0.01
    assert bill.short_lines == 1


# --- The route ---------------------------------------------------------------------


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


def _plan(name, status, *, target_name="Typhoon"):
    return BuildPlan(
        name=name,
        target_type_id=644,
        target_name=target_name,
        units=1,
        status=status,
        corporation_id=98000001,
        participants_json=json.dumps([{"character_id": MAIN, "name": "Test Pilot"}]),
        facilities_json="{}",
        source_query="",
        cycles_json="[]",
        activated_at=utc_now() if status == "active" else None,
    )


def _material(plan_id, type_id, name, required, available):
    return BuildPlanMaterial(
        plan_id=plan_id,
        type_id=type_id,
        name=name,
        required_qty=required,
        available_qty=available,
    )


def _order(order_id, type_id, price, volume, *, region_id=FORGE):
    return MarketOrder(
        order_id=order_id,
        region_id=region_id,
        type_id=type_id,
        location_id=STATION,
        is_buy_order=False,
        price=price,
        volume_remain=volume,
        volume_total=volume,
        min_volume=1,
        range="region",
        issued=utc_now() - timedelta(days=1),
        duration=90,
    )


@pytest.mark.usefixtures("planner_db")
async def test_overview_requires_auth(client):
    response = await client.get("/plans/hauling", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/"


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_overview_empty_states_render_real_states(client, db_session):
    """No active campaigns is a real state, not an error — and active
    campaigns with no gaps say so too."""
    await _login(client)
    response = await client.get("/plans/hauling")
    assert response.status_code == 200
    assert "No approved or active campaigns" in response.text
    db_session.add(_plan("Plan A", "active"))
    await db_session.commit()
    response = await client.get("/plans/hauling")
    assert response.status_code == 200
    assert "none short against their measured stock" in response.text


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_overview_stacks_active_plans_into_haul_trips(client, db_session):
    """Two active plans sharing an input stack (100 + 200 = 300 walked
    as one line), each line's split carries its plan chips, the trip
    names the chosen hub with the walked totals — and a draft plan's
    demand stays out (it joins on activation)."""
    await _login(client)
    plan_a = _plan("Plan A", "active")
    plan_b = _plan("Plan B", "active")
    plan_d = _plan("Plan D", "draft")
    db_session.add_all([plan_a, plan_b, plan_d])
    await db_session.flush()
    db_session.add_all(
        [
            _material(plan_a.id, TRITANIUM, "Tritanium", 150, 50),  # gap 100
            _material(plan_a.id, CPG, "Capital Power Generator", 5, 0),
            _material(plan_b.id, TRITANIUM, "Tritanium", 200, 0),  # gap 200
            _material(plan_d.id, TRITANIUM, "Tritanium", 999, 0),  # draft: stays out
            # The Forge's book: tritanium walked ascending (100 @ 3,
            # then 200 @ 4.5 → 4.00 weighted), CPG flat 900.
            _order(1, TRITANIUM, 3.0, 100),
            _order(2, TRITANIUM, 4.5, 500),
            _order(3, CPG, 900.0, 5),
        ]
    )
    await db_session.commit()

    response = await client.get("/plans/hauling")
    assert response.status_code == 200
    page = response.text
    # The nav carries the page.
    assert 'href="/plans/hauling"' in page
    # #498's chip-nowrap scope: the region id the CSS keys on.
    assert 'id="plan-hauling"' in page
    # The stacked need, the per-plan split chips, the chosen hub.
    assert FORGE_LABEL in page
    assert "Plan A · 100" in page
    assert "Plan B · 200" in page
    assert "Plan A · 5" in page
    # The walked numbers: tritanium 300 @ 4.00 = 1,200; CPG 5 @ 900 =
    # 4,500; the trip and the tile carry the 5,700 total (exact below
    # 10k per the tile form).
    assert "1,200.00 Ƶ" in page
    assert "4,500.00 Ƶ" in page
    assert "5,700.00 Ƶ" in page
    # The freight: 300 × 0.01 + 5 × 100 = 503 m³ — the trip header's
    # haul-sizing read, the lines carrying 3 and 500 beside it.
    assert "503 m³" in page
    assert ">3</td>" in page
    assert ">500</td>" in page
    # The draft plan never joins the bill.
    assert "999" not in page
    assert "Plan D" not in page


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_overview_flags_shared_sources_on_pinned_pairs(client, db_session):
    """The overlap derivation reads the plans' PINNED sources through
    read_source_pin — a list, never the set the pair intersection
    needs (the 2026-12-27 live find: three pinned plans crashed the
    page on `list & list`). Two active plans counting the same
    container against the same type read the shared-source badge; a
    plan pinned elsewhere never flags."""
    await _login(client)
    plan_a = _plan("Plan A", "active")
    plan_b = _plan("Plan B", "active")
    plan_c = _plan("Plan C", "active")
    for plan in (plan_a, plan_b):
        plan.sources_json = json.dumps(
            {"counted": ["container:1056851923828"], "buffer": []}
        )
    plan_c.sources_json = json.dumps({"counted": ["container:999"], "buffer": []})
    db_session.add_all([plan_a, plan_b, plan_c])
    await db_session.flush()
    db_session.add_all(
        [
            _material(plan_a.id, TRITANIUM, "Tritanium", 100, 0),
            _material(plan_b.id, TRITANIUM, "Tritanium", 200, 0),
            _material(plan_c.id, CPG, "Capital Power Generator", 5, 0),
            _order(1, TRITANIUM, 3.0, 400),
            _order(2, CPG, 900.0, 5),
        ]
    )
    await db_session.commit()

    response = await client.get("/plans/hauling")
    assert response.status_code == 200
    page = response.text
    # The tritanium line carries the badge — both plans count the same
    # container against it — and the CPG line never flags: pinning
    # alone is not a collision, the shared ref against the shared type
    # is.
    assert page.count("shared source") == 1
    # The flagged plan split reads on the line.
    assert "Plan A · 100" in page and "Plan B · 200" in page


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_the_bill_rides_approved_plans_and_the_gantt_stays_active(
    client, db_session,
):
    """#538: the pickup bill's scope — APPROVED plans join the active
    ones (approval is the demand-visibility signal; the clock stays
    unstamped), while the waves-and-phases Gantt at the tab's top
    stays ACTIVE-only (an approved plan carries no calendar anchor).
    Drafts join on approval — never before."""
    await _login(client)
    approved = _plan("Gatherer", "approved")
    active = _plan("Builder", "active")
    draft = _plan("Lurker", "draft")
    db_session.add_all([approved, active, draft])
    await db_session.flush()
    db_session.add_all(
        [
            _material(approved.id, TRITANIUM, "Tritanium", 100, 0),
            _material(active.id, TRITANIUM, "Tritanium", 200, 0),
            _material(draft.id, CPG, "Capital Power Generator", 999, 0),
            _order(1, TRITANIUM, 3.0, 400),
            _order(2, CPG, 900.0, 5),
        ]
    )
    await db_session.commit()

    page = (await client.get("/plans/hauling")).text
    # The bill: the approved and active plans stack (300 tritanium),
    # the draft never rides.
    assert "Gatherer · 100" in page
    assert "Builder · 200" in page
    assert "Lurker" not in page
    # The stacked need reads the approved plan's share.
    assert ">300</td>" in page
    # The Gantt: the active plan's row rides, the approved plan's
    # never does (no calendar anchor — the clock unstamped).
    gantt = page.split('id="gantt-live"')[1].split("</script>")[0]
    assert f'href="/plans/{active.id}"' in gantt
    assert f'href="/plans/{approved.id}"' not in gantt

    # Unapprove: the demand leaves the bill — drafts join on approval.
    approved.status = "draft"
    await db_session.commit()
    page = (await client.get("/plans/hauling")).text
    assert "Gatherer · 100" not in page
    assert "Builder · 200" in page


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_overview_renders_unlisted_and_short_lines(client, db_session):
    """A type no enabled market lists renders in its own bucket with
    no guessed price, and a book that cannot cover the stack carries
    the shortfall badge — the honest floor on both sides."""
    await _login(client)
    plan_a = _plan("Plan A", "active")
    db_session.add(plan_a)
    await db_session.flush()
    db_session.add_all(
        [
            _material(plan_a.id, TRITANIUM, "Tritanium", 300, 0),
            _material(plan_a.id, CPG, "Capital Power Generator", 40, 0),
            # The Forge's tritanium book covers only 100 of 300; CPG
            # has no book at all.
            _order(1, TRITANIUM, 3.0, 100),
        ]
    )
    await db_session.commit()

    response = await client.get("/plans/hauling")
    assert response.status_code == 200
    page = response.text
    assert "No market lists these" in page
    assert "Capital Power Generator" in page
    assert "short 200" in page


# --- The travel-distance control (owner direction 2026-12-24) ---------------------


class _FakeSession(dict):
    pass


class _FakeRequest:
    def __init__(self):
        self.session = _FakeSession()


def test_market_selection_parse_and_remember():
    """The remember_homes twin's contract: explicit `mkt` params
    validate against the enabled set and write the session; absent
    params read the memory back (unknown ids drop, never 500s); the
    full-enabled selection collapses to the all-default and CLEARS the
    session; the empty sentinel is a real, remembered state."""

    request = _FakeRequest()
    enabled = frozenset({1, 2})
    # Absent with no memory: all (None).
    assert remember_markets(request, None, enabled) is None
    # An explicit subset writes the session; unknown ids drop.
    assert remember_markets(request, [1, 7], enabled) == [1]
    assert request.session[SESSION_MARKETS_KEY] == [1]
    # Absent reads the memory back.
    assert remember_markets(request, None, enabled) == [1]
    # The full set collapses to the all-default and clears the session.
    assert remember_markets(request, [2, 1], enabled) is None
    assert SESSION_MARKETS_KEY not in request.session
    # The empty sentinel persists as the empty state, never all.
    assert remember_markets(request, [], enabled) == []
    assert request.session[SESSION_MARKETS_KEY] == []
    assert remember_markets(request, None, enabled) == []


def test_parse_market_selection():
    """Absent = None (the remembered-or-all default); repeatable ids;
    a bare `mkt=` is the present-even-empty sentinel; non-numeric
    values drop."""
    from starlette.datastructures import QueryParams

    assert parse_market_selection(QueryParams()) is None
    assert parse_market_selection(QueryParams("mkt=1&mkt=2")) == [1, 2]
    assert parse_market_selection(QueryParams("mkt=")) == []
    assert parse_market_selection(QueryParams("mkt=abc&mkt=3")) == [3]


def test_market_chip_links_serialize_the_resulting_selection():
    """Every chip's href is the resulting selection, explicit: the All
    chip carries every enabled id (which the remember step collapses
    to the default), a selected hub's toggle drops it, an unselected
    hub's toggle adds it, and the empty remainder is the bare
    sentinel — the empty state, never a silent walk of everything."""
    enabled = [_hub(1, "Jita"), _hub(2, "Rens")]
    # All-selected (None): All reads selected; each hub drops itself.
    chips = market_chip_links(enabled, None)
    assert chips[0]["selected"] is True
    assert chips[1]["href"] == "/plans/hauling?mkt=2"
    assert chips[2]["href"] == "/plans/hauling?mkt=1"
    # A strict subset: the All chip unselected; Rens stays selected
    # (dropping itself empties the walk — the sentinel), Jita adds.
    chips = market_chip_links(enabled, [2])
    assert chips[0]["selected"] is False
    assert chips[1]["selected"] is False
    assert chips[1]["href"] == "/plans/hauling?mkt=1&mkt=2"
    assert chips[2]["selected"] is True
    assert chips[2]["href"] == "/plans/hauling?mkt="


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_market_selection_narrows_the_walk_and_sticks(client, db_session):
    """The walk considers only the selected markets — a dearer local
    hub beats the cheap far one when the far one is toggled off — and
    the selection survives a param-less visit (the session memory)
    until the All link restores the default. The empty sentinel
    renders its own state."""
    await _login(client)
    # Two enabled hubs: The Forge (the seed, the cheap book) and
    # Heimatar (the seed flipped on, the dearer book).
    await hub_rows(db_session)  # ensure the seed rows exist
    await db_session.execute(
        update(SyncHub).where(SyncHub.region_id == HEIMATAR).values(enabled=True)
    )
    await db_session.commit()
    heimatar_id = next(
        row.id for row in await hub_rows(db_session) if row.region_id == HEIMATAR
    )
    plan_a = _plan("Plan A", "active")
    db_session.add(plan_a)
    await db_session.flush()
    db_session.add_all(
        [
            _material(plan_a.id, TRITANIUM, "Tritanium", 300, 0),
            _order(1, TRITANIUM, 4.0, 500),  # The Forge, cheap
            _order(2, TRITANIUM, 10.0, 500, region_id=HEIMATAR),  # dear
        ]
    )
    await db_session.commit()

    # The default walks every enabled hub: the cheap Forge book wins.
    page = (await client.get("/plans/hauling")).text
    assert "1,200.00 Ƶ" in page  # 300 @ 4.0
    assert HEIMATAR_LABEL in page  # the chip row lists every enabled hub

    # Select Heimatar alone: the dearer local hub wins the trip.
    page = (
        await client.get("/plans/hauling", params={"mkt": str(heimatar_id)})
    ).text
    assert "3,000.00 Ƶ" in page  # 300 @ 10.0
    assert "1,200.00 Ƶ" not in page

    # The param-less visit reads the remembered selection.
    page = (await client.get("/plans/hauling")).text
    assert "3,000.00 Ƶ" in page
    assert "1,200.00 Ƶ" not in page

    # The All link (every enabled id) restores the default.
    all_ids = [
        ("mkt", str(row.id)) for row in await hub_rows(db_session) if row.enabled
    ]
    page = (await client.get("/plans/hauling", params=all_ids)).text
    assert "1,200.00 Ƶ" in page

    # The empty sentinel is its own state — the chips stay renderable.
    page = (await client.get("/plans/hauling", params={"mkt": ""})).text
    assert "No markets selected" in page


# --- The buy composition as a plan fact (#503) -------------------------------------


def test_ore_context_blob_round_trips_pinned_ore_view():
    """The pinned context's serialization round-trips: only non-default
    fields key the blob (absence-means-default — a plan refined at the
    default context stores {}), and a stale or malformed blob parses
    back to the defaults, never a 500."""
    from dataclasses import replace as _replace

    from app.plans import (
        OreView,
        ore_context_blob,
        pinned_ore_view,
    )

    plan = _plan("Pin", "active")
    # The default context pins to the empty blob.
    assert ore_context_blob(OreView()) == "{}"
    plan.ore_context_json = ore_context_blob(OreView())
    assert pinned_ore_view(plan) == OreView()
    # A tuned context round-trips.
    tuned = _replace(
        OreView(),
        participant_id=1234,
        refinery_id=99,
        implant="rx802",
        strategy="min_haul",
        excluded_families=frozenset({60377}),
        include_rare=True,
    )
    plan.ore_context_json = ore_context_blob(tuned)
    assert pinned_ore_view(plan) == tuned
    # Malformed blobs degrade to the defaults, never raise.
    plan.ore_context_json = "not json"
    assert pinned_ore_view(plan) == OreView()
    plan.ore_context_json = json.dumps(["not", "a", "dict"])
    assert pinned_ore_view(plan) == OreView()
    plan.ore_context_json = json.dumps({"participant_id": "bad", "strategy": "?"})
    assert pinned_ore_view(plan) == OreView()


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_ore_pin_writes_the_plan_fact(client, db_session):
    """The POST pins mode and context: raw flips the composition, ore
    re-pins carrying the tab's current context; unknown modes and
    terminal plans leave the record untouched."""
    await _login(client)
    plan_a = _plan("Plan A", "active")
    db_session.add(plan_a)
    await db_session.commit()
    # Pin raw.
    response = await client.post(
        f"/plans/{plan_a.id}/ore",
        data={"mode": "raw"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    await db_session.refresh(plan_a)
    assert plan_a.ore_minerals == "raw"
    # Re-pin ore carrying a context.
    response = await client.post(
        f"/plans/{plan_a.id}/ore",
        data={"mode": "ore", "orep": "1234", "oref": "0"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    await db_session.refresh(plan_a)
    assert plan_a.ore_minerals == "ore"
    assert json.loads(plan_a.ore_context_json) == {
        "participant_id": 1234,
        "refinery_id": 0,
    }
    # An unknown mode changes nothing.
    response = await client.post(
        f"/plans/{plan_a.id}/ore", data={"mode": "bogus"}, follow_redirects=False
    )
    assert response.status_code == 303
    await db_session.refresh(plan_a)
    assert plan_a.ore_minerals == "ore"
    # A terminal plan keeps its record.
    plan_b = _plan("Plan B", "sales")
    db_session.add(plan_b)
    await db_session.commit()
    response = await client.post(
        f"/plans/{plan_b.id}/ore", data={"mode": "raw"}, follow_redirects=False
    )
    assert response.status_code == 303
    await db_session.refresh(plan_b)
    assert plan_b.ore_minerals == "ore"


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_ore_composed_plan_stacks_its_ore_bill(client, db_session):
    """The Overview composes the plan's PINNED bill (#503): an
    ore-composed plan's tritanium gap re-solves as the compressed-ore
    bill at the default context (62.1% → 248 per batch — 4 batches for
    1000), the ore line walking at The Forge; a raw pin flips the
    composition back to the mineral, which no market lists — the
    unlisted bucket, never a guessed ore line."""
    from tests.test_plans_routes import _seed_ore_world

    await _login(client)
    await _seed_ore_world(db_session)
    plan_a = _plan("Plan A", "active")
    db_session.add(plan_a)
    await db_session.flush()
    db_session.add(_material(plan_a.id, TRITANIUM, "Tritanium", 1000, 0))
    await db_session.commit()

    # Default composition: ore. The bill walks at The Forge's seeded
    # Veldspar ask (10.0): ceil(1000 / 248) = 5 batches → 500 units
    # → 5,000.00 Ƶ.
    page = (await client.get("/plans/hauling")).text
    assert "Compressed Veldspar" in page
    assert ">500</td>" in page
    assert "5,000.00 Ƶ" in page
    assert "Tritanium" not in page

    # Pin raw: the mineral returns, unlisted (no book anywhere).
    await client.post(f"/plans/{plan_a.id}/ore", data={"mode": "raw"})
    page = (await client.get("/plans/hauling")).text
    assert "Tritanium" in page
    assert "No market lists these" in page
    assert "Compressed Veldspar" not in page


# --- The trip-worthiness comparison (#507) -----------------------------------------


def _anchored_candidate(hub_id, unit, covered, *, short=False):
    """One candidate HubQuote at a fixture hub — the walk's candidate
    shape the anchored re-selection consumes."""
    return HubQuote(
        hub=_hub(hub_id, f"Hub {hub_id}"),
        quote=BuyQuote(
            unit_price=unit,
            total=unit * covered,
            covered_volume=covered,
            short=short,
        ),
        floor_ask=None,
        top_bid=None,
    )


def _anchored_sourced(candidates, need):
    return SourcedQuote(
        best=candidates[0],
        alternatives=tuple(candidates[1:]),
        short=candidates[0].quote.short,
        need=need,
    )


def test_anchored_reselect_picks_closest_covering():
    """#507's rule (owner calls 2026-12-24): the CLOSEST hub whose book
    COVERS the need — coverage-required expansion, cheaper-far loses
    to dearer-close; a line nothing covers stops at the closest
    listing, short; unreachable hubs (no resolvable system) sort
    last; equal-distance ties break on walked price."""
    from app.hauling import anchored_reselect

    jumps = {1: 2, 2: 5, 3: None, 4: 2}
    sourced = {
        # Dearer-near covering beats cheaper-far covering.
        34: _anchored_sourced(
            [
                _anchored_candidate(2, 4.0, 300),
                _anchored_candidate(1, 10.0, 300),
            ],
            need=300,
        ),
        # Near short expands to the far covering hub.
        35: _anchored_sourced(
            [
                _anchored_candidate(1, 1.0, 5, short=True),
                _anchored_candidate(2, 8.0, 50),
            ],
            need=50,
        ),
        # Nothing covers: the closest listing renders short.
        36: _anchored_sourced(
            [
                _anchored_candidate(2, 2.0, 5, short=True),
                _anchored_candidate(1, 3.0, 8, short=True),
            ],
            need=50,
        ),
        # Unreachable covering loses to reachable covering.
        37: _anchored_sourced(
            [
                _anchored_candidate(3, 1.0, 10),
                _anchored_candidate(2, 9.0, 10),
            ],
            need=10,
        ),
        # Equal distance: the cheaper walk wins.
        38: _anchored_sourced(
            [
                _anchored_candidate(1, 100.0, 10),
                _anchored_candidate(4, 90.0, 10),
            ],
            need=10,
        ),
    }
    picked = anchored_reselect(sourced, jumps)
    assert picked[34].best.hub.id == 1
    assert picked[35].best.hub.id == 2
    assert picked[36].best.hub.id == 1
    assert picked[36].short is True
    assert picked[37].best.hub.id == 2
    assert picked[38].best.hub.id == 4


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_the_comparison_prices_the_trip_worthiness(client, db_session):
    """End to end: the selected walk buys cheap at the far market; the
    anchored walk pays dearer at the closest covering market — the
    comparison strip names both totals and the savings, the anchored
    trips expand per line (a market with no listing for a line is not
    "available"), and the anchor is session-remembered until
    cleared."""
    from sqlalchemy import text

    await _login(client)
    # The map: anchor —1 jump— near —1 jump— far (anchor→far = 2).
    for statement in (
        "INSERT INTO sde_mapSolarSystems VALUES (900001, 10000030, 'Anchor Prime')",
        "INSERT INTO sde_mapSolarSystems VALUES (900002, 10000030, 'Near Prime')",
        "INSERT INTO sde_mapSolarSystems VALUES (900003, 10000030, 'Far Prime')",
        "INSERT INTO sde_mapSolarSystemJumps VALUES"
        " (10000030, 1, 900001, 900002, 1, 10000030)",
        "INSERT INTO sde_mapSolarSystemJumps VALUES"
        " (10000030, 1, 900002, 900001, 1, 10000030)",
        "INSERT INTO sde_mapSolarSystemJumps VALUES"
        " (10000030, 1, 900002, 900003, 1, 10000030)",
        "INSERT INTO sde_mapSolarSystemJumps VALUES"
        " (10000030, 1, 900003, 900002, 1, 10000030)",
    ):
        await db_session.execute(text(statement))
    # Three structure hubs: the anchor, the near market, the far one.
    for location_id, system_id, name in (
        (910001, 900001, "Anchor Market"),
        (910002, 900002, "Near Market"),
        (910003, 900003, "Far Market"),
    ):
        db_session.add(
            SyncHub(
                kind="structure",
                name=name,
                location_id=location_id,
                enabled=location_id != 910001,
                is_seed=False,
            )
        )
        db_session.add(
            UniverseLocation(
                location_id=location_id,
                kind="structure",
                name=name,
                system_id=system_id,
            )
        )
    plan_a = _plan("Plan A", "active")
    db_session.add(plan_a)
    await db_session.flush()
    db_session.add_all(
        [
            _material(plan_a.id, TRITANIUM, "Tritanium", 300, 0),
            _material(plan_a.id, CPG, "Capital Power Generator", 5, 0),
            # The far market: cheap and covering.
            MarketOrder(
                order_id=10,
                region_id=None,
                type_id=TRITANIUM,
                location_id=910003,
                is_buy_order=False,
                price=4.0,
                volume_remain=500,
                volume_total=500,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
            MarketOrder(
                order_id=11,
                region_id=None,
                type_id=CPG,
                location_id=910003,
                is_buy_order=False,
                price=100.0,
                volume_remain=50,
                volume_total=50,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
            # The near market: dearer tritanium, NO CPG listing.
            MarketOrder(
                order_id=12,
                region_id=None,
                type_id=TRITANIUM,
                location_id=910002,
                is_buy_order=False,
                price=10.0,
                volume_remain=500,
                volume_total=500,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
        ]
    )
    await db_session.commit()
    anchor_hub = next(
        row for row in await hub_rows(db_session) if row.location_id == 910001
    )

    # No anchor picked: the hint renders, no comparison.
    page = (await client.get("/plans/hauling")).text
    assert "pick the sales area" in page
    assert "Idealized — the selected markets" not in page

    # Pick the anchor: the comparison prices the trip.
    page = (
        await client.get("/plans/hauling", params={"anchor": str(anchor_hub.id)})
    ).text
    # Selected walk (all enabled): tritanium 300@4 + CPG 5@100 = 1,700.
    assert "1,700.00 Ƶ" in page
    # Anchored walk: tritanium dearer-near 300@10 = 3,000; the CPG
    # expands to the far market (the near market has none) 5@100=500
    # → 3,500.
    assert "3,500.00 Ƶ" in page
    # The savings: 3,500 − 1,700 = 1,800, green.
    assert "+1,800.00 Ƶ" in page
    assert "The far trip's savings" in page
    # The anchored trips: near (1 jump) and the expanded far line
    # (2 jumps), the jump counts on the headers.
    assert "The anchored walk — closest to Anchor Market" in page
    assert "· 1 jump" in page
    assert "· 2 jumps" in page

    # The anchor is session-remembered on a param-less visit.
    page = (await client.get("/plans/hauling")).text
    assert "The far trip's savings" in page

    # The explicit clear drops the comparison.
    page = (await client.get("/plans/hauling", params={"anchor": "none"})).text
    assert "The far trip's savings" not in page
    assert "pick the sales area" in page


# --- The Hauling reshape: tabs and the deliveries scope (2026-12-24) ---------------


def _corp_order(order_id, type_id, *, volume=10, price=1000.0):
    from app.models import CorpMarketOrder

    return CorpMarketOrder(
        owner_type="corporation",
        owner_id=98000001,
        order_id=order_id,
        region_id=FORGE,
        type_id=type_id,
        location_id=STATION,
        is_buy_order=False,
        price=price,
        volume_remain=volume,
        volume_total=volume,
        range="region",
        issued=utc_now() - timedelta(days=1),
        duration=90,
    )


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_the_hauling_tabs_render(client, db_session):
    """The screen carries the tab row; the deliveries tab renders the
    moved markets-to-target section with the expanded scope (the
    ACTIVE campaigns' targets — the building badge — beside the listed
    and delivered ones), and the analytics page no longer carries the
    section."""
    await _login(client)
    # An active campaign building Typhoons, a recent sales-era
    # delivery of Charons, and listed Typhoon stock.
    building = _plan("Plan A", "active")
    building.target_type_id = 644
    delivered = _plan("Plan D", "sales", target_name="Charon")
    delivered.target_type_id = 20185
    delivered.completed_at = utc_now() - timedelta(days=2)
    db_session.add_all([building, delivered])
    await db_session.flush()
    db_session.add(_corp_order(1, 644, volume=7))
    await db_session.commit()

    # The pickups tab is the default: the tab row renders, the bill
    # machinery reads as before.
    page = (await client.get("/plans/hauling")).text
    assert 'href="/plans/hauling?tab=deliveries"' in page
    assert "Pickups" in page
    # The deliveries tab: the moved section with all three badges.
    page = (await client.get("/plans/hauling", params={"tab": "deliveries"})).text
    assert "Typhoon" in page
    assert "Charon" in page
    assert "7 listed across 1 order" in page
    assert "1 plan · 1 unit building" in page
    assert "1 plan · 1 unit delivered · last 30 days" in page
    # The analytics page lost the section (the move, not a copy).
    analytics = (await client.get("/markets/analytics")).text
    assert "Markets to target" not in analytics


# --- The Route tab (#509's third tab) ----------------------------------------------


def test_manufacturing_home_takes_the_dominant_pin():
    """The home base: the most common manufacturing system across the
    route's plans, ties breaking on the first-seen label; plans
    without a pin and unparseable blobs read as nothing."""
    from app.hauling import manufacturing_home

    def plan(facilities):
        row = _plan("P", "active")
        row.facilities_json = json.dumps(facilities)
        return row

    home = plan({"manufacturing": {"system_id": 900001, "structure_name": "Home"}})
    other = plan(
        {"manufacturing": {"system_id": 900001, "structure_name": "Ignored"}}
    )
    far = plan({"manufacturing": {"system_id": 900002, "structure_name": "Far"}})
    nopin = plan({})
    assert manufacturing_home([far, home, other, nopin]) == ("Home", 900001)
    assert manufacturing_home([nopin]) is None


def test_order_route_stops_greedy_nearest_first():
    """The ordering: from the home base, always the closest unvisited
    stop; ties break on the label (deterministic across syncs);
    unreachable stops sort last with their leg reading None."""
    from app.hauling import RouteStop, order_route_stops

    pairwise = {
        1: {2: 5, 3: 1, 4: None},
        3: {2: 4, 3: 0, 4: None},
        2: {2: 0, 4: None},
    }
    stops = [
        RouteStop(kind="pickup", label="Far Hub", system_id=2, jumps_from_prev=None),
        RouteStop(kind="pickup", label="Near Hub", system_id=3, jumps_from_prev=None),
        RouteStop(
            kind="deliver", label="Lost Hub", system_id=4, jumps_from_prev=None
        ),
    ]
    ordered = order_route_stops(1, stops, pairwise)
    assert [stop.label for stop in ordered] == [
        "Near Hub",
        "Far Hub",
        "Lost Hub",
    ]
    assert ordered[0].jumps_from_prev == 1
    assert ordered[1].jumps_from_prev == 4
    assert ordered[2].jumps_from_prev is None


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_the_route_orders_pickups_and_sales_deliveries(client, db_session):
    """End to end: the route starts at the dominant manufacturing
    facility, orders the pickup stop (the active plan's walked buy
    bill) nearest-first, and appends the SALES-position plan's
    delivery leg at its pinned sell market — the active plan's own
    target never delivers (the owner's rule)."""
    from sqlalchemy import text

    await _login(client)
    # The map: home —1 jump— pickup market —2 jumps— delivery market
    # (via an intermediate system), so the two legs read differently.
    for statement in (
        "INSERT INTO sde_mapSolarSystems VALUES (900001, 10000030, 'Home Prime')",
        "INSERT INTO sde_mapSolarSystems VALUES (900002, 10000030, 'Pickup Prime')",
        "INSERT INTO sde_mapSolarSystems VALUES (900003, 10000030, 'Deliver Prime')",
        "INSERT INTO sde_mapSolarSystems VALUES (900004, 10000030, 'Between Prime')",
        "INSERT INTO sde_mapSolarSystemJumps VALUES"
        " (10000030, 1, 900001, 900002, 1, 10000030)",
        "INSERT INTO sde_mapSolarSystemJumps VALUES"
        " (10000030, 1, 900002, 900001, 1, 10000030)",
        "INSERT INTO sde_mapSolarSystemJumps VALUES"
        " (10000030, 1, 900002, 900004, 1, 10000030)",
        "INSERT INTO sde_mapSolarSystemJumps VALUES"
        " (10000030, 1, 900004, 900002, 1, 10000030)",
        "INSERT INTO sde_mapSolarSystemJumps VALUES"
        " (10000030, 1, 900004, 900003, 1, 10000030)",
        "INSERT INTO sde_mapSolarSystemJumps VALUES"
        " (10000030, 1, 900003, 900004, 1, 10000030)",
    ):
        await db_session.execute(text(statement))
    facilities = json.dumps(
        {
            "manufacturing": {
                "system_id": 900001,
                "structure_name": "Home Base",
                "structure_id": 777,
            }
        }
    )
    for location_id, system_id, name in (
        (920001, 900002, "Pickup Market"),
        (920002, 900003, "Deliver Market"),
    ):
        db_session.add(
            SyncHub(
                kind="structure",
                name=name,
                location_id=location_id,
                enabled=True,
                is_seed=False,
            )
        )
        db_session.add(
            UniverseLocation(
                location_id=location_id,
                kind="structure",
                name=name,
                system_id=system_id,
            )
        )
    deliver_hub = next(
        row for row in await hub_rows(db_session) if row.location_id == 920002
    )
    building = _plan("Plan A", "active")
    building.facilities_json = facilities
    selling = _plan("Plan S", "sales", target_name="Typhoon")
    selling.target_type_id = 644
    selling.units = 3
    selling.completed_at = utc_now() - timedelta(days=1)
    selling.facilities_json = facilities
    selling.market_json = json.dumps(
        {
            "id": deliver_hub.id,
            "kind": "structure",
            "name": "Deliver Market",
            "region_id": None,
            "location_id": 920002,
        }
    )
    db_session.add_all([building, selling])
    await db_session.flush()
    # The building plan's TARGET node: its tritanium demand routes to
    # the manufacturing kind — the pickup line's final destination.
    from app.models import BuildPlanNode

    db_session.add(
        BuildPlanNode(
            plan_id=building.id,
            phase=1,
            type_id=644,
            name="Typhoon",
            qty=1,
            runs=1,
            jobs=1,
            activity_id=1,
            blueprint_type_id=998,
            products_per_run=1,
            is_target=True,
            me=0,
            te=0,
            job_seconds=3600,
            total_seconds=3600,
            install_json=json.dumps(
                {
                    "total": None,
                    "base_value": None,
                    "systemIndex": None,
                    "priced_types": 0,
                    "missing_types": 0,
                }
            ),
            skills_json="[]",
            sourcing="build",
            materials_json=json.dumps(
                [{"type_id": TRITANIUM, "required_qty": 300, "name": "Tritanium"}]
            ),
        )
    )
    db_session.add_all(
        [
            _material(building.id, TRITANIUM, "Tritanium", 300, 0),
            MarketOrder(
                order_id=20,
                region_id=None,
                type_id=TRITANIUM,
                location_id=920001,
                is_buy_order=False,
                price=4.0,
                volume_remain=500,
                volume_total=500,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
            # The delivery market's Typhoon ask — the manifest's
            # "lists at" column prices the drop.
            MarketOrder(
                order_id=21,
                region_id=None,
                type_id=644,
                location_id=920002,
                is_buy_order=False,
                price=100_000_000.0,
                volume_remain=10,
                volume_total=10,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
        ]
    )
    await db_session.commit()

    page = (await client.get("/plans/hauling", params={"tab": "route"})).text
    # The home base names itself; the stops order nearest-first: the
    # 1-jump pickup market before the 2-jump delivery market.
    assert "From <b>Home Base</b>" in page
    assert "1 jump — Pickup Market" in page
    assert "2 jumps — Deliver Market" in page
    # The pickup manifest: the itemized walked bill.
    assert "1,200.00 Ƶ" in page  # 300 tritanium @ 4.0
    assert ">Tritanium</td>" in page
    assert ">300</td>" in page
    # The drop manifest: the itemized delivery with its listing
    # price and value.
    assert ">Typhoon</td>" in page
    assert ">3</td>" in page
    assert "100,000,000.00 Ƶ" in page
    assert "300,000,000.00 Ƶ" in page
    assert "Plan S" in page
    # The cargo profile: the 3 Typhoons (245,000 m³ each) load at
    # home, the tritanium (0.01 m³ × 300) joins at the pickup stop —
    # the peak rides the leg leaving it — and the drop sheds the
    # hulls at the delivery market.
    assert "Peak cargo <b>735,003 m³</b> leaving <b>Pickup Market</b>" in page
    assert "57× Prowlers" in page
    assert "13× DSTs" in page
    assert "carrying 735,003 m³ onward" in page
    assert "-735,000 m³" in page
    assert "carrying 3 m³ onward" in page
    # The pickup manifest's final destination: the target node's
    # tritanium demand routes to the manufacturing pin.
    assert "Final destination" in page
    assert ">Home Base</span>" in page
    # The sales-only rule: the ACTIVE plan's target never delivers.
    assert "Plan A — 1 × Typhoon" not in page


# --- The cargo profile and ship sizing (#510, owner direction 2026-12-25) ----------


def test_profile_route_tracks_the_between_stops_cargo():
    """The cargo timeline: the drops LOAD at home, pickups accumulate,
    drop-offs shed — the load carried on each leg between stops
    growing and shrinking with the manifest, the PEAK identified
    where it rides, and unmeasured volumes flagging the peak as a
    floor."""
    from app.hauling import DeliveryLeg, HaulTrip, RouteStop, profile_route, ship_counts

    def _trip(m3):
        return HaulTrip(hub="X", lines=(), isk=0.0, m3=m3, short_lines=0, plans=())

    def _leg(m3):
        return DeliveryLeg(
            plan_id=1, plan_label="P", type_id=644, type_name="T", units=1,
            hub=_hub(1, "H"), m3=m3,
        )

    stops = (
        RouteStop(kind="pickup", label="Near", system_id=2, jumps_from_prev=1,
                  pickup=_trip(10_000.0)),
        RouteStop(kind="pickup", label="Far", system_id=3, jumps_from_prev=1,
                  pickup=_trip(50_000.0)),
        RouteStop(kind="deliver", label="Deliver", system_id=4, jumps_from_prev=1,
                  deliveries=(_leg(8_000.0),)),
    )
    profiled, peak, unknown, peak_label = profile_route(stops)
    # The drop loads at home: 8,000 carried from the start.
    # Near: +10,000 → 18,000. Far: +50,000 → 68,000 (the peak, riding
    # the leg leaving Far). Deliver: −8,000 → 60,000 onward.
    assert [stop.load_after_m3 for stop in profiled] == [18_000.0, 68_000.0, 60_000.0]
    assert [stop.delta_m3 for stop in profiled] == [10_000.0, 50_000.0, -8_000.0]
    assert peak == 68_000.0
    assert peak_label == "Far"
    assert unknown == 0
    # The counts: 68,000 m³ → 6 Prowlers or 2 DSTs.
    assert ship_counts(peak) == (6, 2)
    assert ship_counts(0) == (0, 0)
    # An unmeasured drop volume flags the floor.
    unmeasured = (RouteStop(kind="deliver", label="D", system_id=4,
                            jumps_from_prev=1, deliveries=(_leg(None),)),)
    _p, peak2, unknown2, label2 = profile_route(unmeasured)
    assert unknown2 == 1
    assert peak2 == 0.0
    assert label2 == ""


def test_shape_bill_renders_alternatives_destinations_and_overlap():
    """#498's four completions on the pure shaping: the where-else
    alternatives (the OTHER covering hubs beside the choice — depth-
    warned candidates stay out), the trip destinations (the ordered
    union of its lines' — one trip serving several plans' homes
    reads them all), and the overlap flag (the type whose plans'
    pinned sources collide — flagged on both the priced and the
    unlisted line, never re-allocated)."""
    stack = {TRITANIUM: 600, CPG: 10}
    shares = {
        TRITANIUM: (
            PlanShare(2, "Plan 2", 200, destinations=("Azbel A",)),
            PlanShare(1, "Plan 1", 100, destinations=("Azbel A",)),
            PlanShare(3, "Plan 3", 300, destinations=("Sotiyo S",)),
        ),
        CPG: (PlanShare(1, "Plan 1", 4, destinations=("Azbel A",)),),
    }
    sourced = {
        TRITANIUM: _sourced_with_alts(
            _hub(1, "Jita"),
            4.0,
            600,
            600,
            [(_hub(2, "Rens"), 4.6, 600, 600), (_hub(3, "Hek"), 9.0, 400, 600)],
        ),
        CPG: _sourced(_hub(2, "Rens"), 900.0, 10, 10),
    }
    names = {TRITANIUM: "Tritanium", CPG: "Capital Power Generator"}
    volumes = {TRITANIUM: 0.01, CPG: 100.0}
    bill = shape_bill(
        stack,
        shares,
        sourced,
        names,
        volumes,
        ["Plan 1", "Plan 2", "Plan 3"],
        3,
        overlaps={TRITANIUM: True},
    )
    tri = next(line for line in bill.lines if line.type_id == TRITANIUM)
    # The where-else: the covering alternative only — Hek's
    # depth-warned candidate stays out.
    assert tri.alternatives == (("Rens", 4.6),)
    assert tri.source_overlap is True
    cpg_line = next(line for line in bill.lines if line.type_id == CPG)
    assert cpg_line.source_overlap is False
    # The trips carry their destinations: the ordered union of the
    # lines' shares' — the Jita trip lands at both build sites.
    jita = next(trip for trip in bill.trips if trip.hub == "Jita")
    assert jita.destinations == ("Azbel A", "Sotiyo S")
    rens = next(trip for trip in bill.trips if trip.hub == "Rens")
    assert rens.destinations == ("Azbel A",)
    # The mode verdict rides the short count: Jita fully covers
    # (ask-walk), a short-lines trip reads buy-orders — the header's
    # chip, computed by the template from short_lines.
    assert jita.short_lines == 0


# --- The pickup markings (#540 — the double-buy bridge) ----------------------------


async def _reload_pickup(db, type_id):
    """The marking row re-read past the session's identity map (the
    marking route commits on its own session — the test's cached
    instance reads stale)."""
    return (
        (
            await db.execute(
                select(HaulingPickup)
                .where(HaulingPickup.type_id == type_id)
                .execution_options(populate_existing=True)
            )
        )
        .scalar_one_or_none()
    )

def test_shape_bill_nets_pickups_to_the_remaining_share():
    """#540's pure shaping: each line nets its cost/m³ to the
    REMAINING share (what you'll actually still buy) while the need
    and the short badge stay the full-line facts; the totals follow,
    a fully-picked line still renders (struck on the page, remaining
    zero), a fully-picked short line leaves the actionable short
    count, and the count clamps to the need."""
    stack = {TRITANIUM: 600, CPG: 10}
    shares = {
        TRITANIUM: (PlanShare(1, "Plan 1", 600, destinations=("Azbel A",)),),
        CPG: (PlanShare(1, "Plan 1", 10, destinations=("Azbel A",)),),
    }
    # Tritanium walks short: 400 of 600 covered.
    sourced = {
        TRITANIUM: _sourced(_hub(1, "Jita"), 4.0, 400, 600, short=True),
        CPG: _sourced(_hub(1, "Jita"), 900.0, 10, 10),
    }
    names = {TRITANIUM: "Tritanium", CPG: "Capital Power Generator"}
    volumes = {TRITANIUM: 0.01, CPG: 100.0}
    pickups = {TRITANIUM: 400, CPG: 999}  # CPG clamps to its need

    bill = shape_bill(
        stack, shares, sourced, names, volumes, ["Plan 1"], 1,
        pickups=pickups,
    )
    tri = bill.lines[0]
    assert tri.picked == 400 and tri.remaining == 200
    assert tri.need == 600  # the full-line fact stays
    assert tri.short and tri.short_qty == 200
    assert tri.cost == 4.0 * 200  # the remaining share at the unit price
    assert tri.m3 == 0.01 * 200
    cpg = bill.lines[1]
    assert cpg.picked == 10 and cpg.remaining == 0  # clamped at the need
    assert cpg.cost == 900.0 * 0  # fully picked nets to zero
    assert cpg.m3 == 0.0
    jita = bill.trips[0]
    assert jita.isk == tri.cost and jita.m3 == tri.m3
    assert jita.short_lines == 1  # the actionable short (trit, remaining > 0)

    # No pickups at all: the walked totals read exactly as before.
    bare = shape_bill(stack, shares, sourced, names, volumes, ["Plan 1"], 1)
    assert bare.lines[0].picked == 0 and bare.lines[0].remaining == 600
    assert bare.isk_total == 4.0 * 400 + 900.0 * 10  # the walked totals
    assert bare.short_lines == 1


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_the_pickup_marking_round_trip(client, db_session):
    """#540's route: marking a line nets the bill and lands back at
    the acted line; the full mark strikes it; zero clears; the count
    clamps to the need; a type off the bill is a no-op; and the
    marking prunes itself when the gap resolves (the sync measured
    the arrivals)."""
    await _login(client)
    plan = _plan("Plan A", "active")
    db_session.add(plan)
    await db_session.flush()
    db_session.add_all(
        [
            _material(plan.id, TRITANIUM, "Tritanium", 600, 0),
            _order(1, TRITANIUM, 4.0, 1000),
        ]
    )
    await db_session.commit()

    # A partial mark: 400 of the 600 need.
    response = await client.post(
        "/plans/hauling/pickup",
        data={"type": str(TRITANIUM), "picked": "400"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/plans/hauling#line-{TRITANIUM}"
    row = await _reload_pickup(db_session, TRITANIUM)
    assert row is not None and row.picked_qty == 400

    page = (await client.get("/plans/hauling")).text
    assert "picked 400" in page and "200 left" in page
    assert 'value="200"' in page  # the input prefills with the remaining
    assert f'id="line-{TRITANIUM}"' in page

    # The count clamps to the need; the full mark strikes the line.
    await client.post(
        "/plans/hauling/pickup",
        data={"type": str(TRITANIUM), "picked": "9999"},
        follow_redirects=False,
    )
    row = await _reload_pickup(db_session, TRITANIUM)
    assert row.picked_qty == 600
    page = (await client.get("/plans/hauling")).text
    assert 'class="picked-up"' in page
    assert "picked 600 · done" in page

    # Zero clears the marking.
    await client.post(
        "/plans/hauling/pickup",
        data={"type": str(TRITANIUM), "picked": "0"},
        follow_redirects=False,
    )
    assert await _reload_pickup(db_session, TRITANIUM) is None
    page = (await client.get("/plans/hauling")).text
    assert "picked 600" not in page

    # A type off the bill (or garbage) is a no-op redirect.
    for data in (
        {"type": str(CPG), "picked": "5"},
        {"type": "abc", "picked": "5"},
        {"type": str(TRITANIUM)},
    ):
        response = await client.post(
            "/plans/hauling/pickup", data=data, follow_redirects=False
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/plans/hauling"
    assert await _reload_pickup(db_session, TRITANIUM) is None

    # The lifecycle prune: mark, then resolve the gap (the sync
    # measured the arrivals) — the next render prunes the row.
    await client.post(
        "/plans/hauling/pickup",
        data={"type": str(TRITANIUM), "picked": "600"},
        follow_redirects=False,
    )
    material = (
        await db_session.execute(
            select(BuildPlanMaterial).where(
                BuildPlanMaterial.plan_id == plan.id,
                BuildPlanMaterial.type_id == TRITANIUM,
            )
        )
    ).scalar_one()
    material.available_qty = 600
    await db_session.commit()
    # The direct write emulates the materialization tick's own —
    # which drops the plan's caches as its last act (#329/#540's
    # contract); the test honors it the same way.
    invalidate_plan_schedule(plan.id)
    page = (await client.get("/plans/hauling")).text
    assert "none short against their measured stock" in page
    assert await _reload_pickup(db_session, TRITANIUM) is None


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_the_demand_derivation_rides_the_tick_generation(client, db_session):
    """#540's round-trip fix: the per-plan demand derivation caches
    per tick generation (#329's pattern generalized) — the marking
    POST's validation and the page render share one entry (the
    round trip never re-pays the walk), a plan mutation through its
    route drops the entry, and the tick's bump clears wholesale."""
    from app import scheduler

    await _login(client)
    plan = _plan("Plan A", "active")
    db_session.add(plan)
    await db_session.flush()
    db_session.add_all(
        [
            _material(plan.id, TRITANIUM, "Tritanium", 100, 0),
            _order(1, TRITANIUM, 4.0, 1000),
        ]
    )
    await db_session.commit()

    # The first render derives and stores; the marking POST validates
    # against the SAME entry — identity proves it never re-derived.
    assert (await client.get("/plans/hauling")).status_code == 200
    entry = scheduler.cached_derivation("hauling-demands", plan.id)
    assert entry is not scheduler.MISSING and entry is not None
    response = await client.post(
        "/plans/hauling/pickup",
        data={"type": str(TRITANIUM), "picked": "50"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert scheduler.cached_derivation("hauling-demands", plan.id) is entry

    # A plan mutation through its route drops the plan's derivation
    # (the invalidation contract): the ore pin recomposes the bill.
    response = await client.post(
        f"/plans/{plan.id}/ore", data={"mode": "raw"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert scheduler.cached_derivation("hauling-demands", plan.id) is scheduler.MISSING

    # The tick's bump clears wholesale.
    assert (await client.get("/plans/hauling")).status_code == 200
    assert scheduler.cached_derivation("hauling-demands", plan.id) is not (
        scheduler.MISSING
    )
    scheduler.bump_schedule_generation()
    assert scheduler.cached_derivation("hauling-demands", plan.id) is scheduler.MISSING
