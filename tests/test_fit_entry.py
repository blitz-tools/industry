"""The fit plan's surface tests (#277 slice 3, part one): the
fit-import entry mode's auth gates, the parse-error degrade (never a
500 — the message renders beside the paste box), the decomposition
review's grouping and classification rendering, the Calculate flow's
skip/count semantics (unchecked Build boxes are absent from the form —
HTML's own skip semantics), and the fit page's member rollup and
acquisition set."""

from urllib.parse import parse_qs, urlparse

import respx
from sqlalchemy import select, text, update

from app.db import utc_now
from app.models import (
    BuildPlan,
    FitPlan,
    LpOffer,
    MarketOrder,
    SyncHub,
    UniverseLocation,
)
from tests.conftest import token_response
from tests.test_fitplans import EXTRA_ROWS, FIT_TEXT  # noqa: F401
from tests.test_planner_plan import planner_db  # noqa: F401 (fixture)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"

THRASHER = 11082
GUNS = 8083
QUAKE = 3306
TRITANIUM = 34
WEBIFIER = 447


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


async def _fit_db(planner_db):  # noqa: F811
    """The planner fixture's world plus the fit slice (the same rows
    tests/test_fitplans.py seeds)."""
    for table, rows in EXTRA_ROWS.items():
        columns = range(len(rows[0]))
        marks = ", ".join(f":c{i}" for i in columns)
        await planner_db.execute(
            text(f"INSERT INTO {table} VALUES ({marks})"),
            [{f"c{i}": value for i, value in enumerate(row)} for row in rows],
        )
    planner_db.add(
        LpOffer(
            offer_id=1,
            corporation_id=1000046,
            type_id=21898,
            quantity=5000,
            lp_cost=1200,
            ak_cost=0,
            isk_cost=1_200_000,
        )
    )
    await planner_db.commit()


async def test_fit_entry_requires_auth(client):
    response = await client.get("/planner/fit", follow_redirects=False)
    assert response.status_code == 302


async def test_fit_page_requires_auth(client, planner_db):  # noqa: F811
    response = await client.get("/fits/1", follow_redirects=False)
    assert response.status_code == 302


@respx.mock
async def test_fit_entry_renders_the_paste_box(client, planner_db):  # noqa: F811
    await _login(client)
    response = await client.get("/planner/fit")
    assert response.status_code == 200
    body = response.text
    assert 'name="fit"' in body
    assert "Paste a fit and Import to review" in body


@respx.mock
async def test_fit_review_renders_the_decomposition(client, planner_db):  # noqa: F811
    await _fit_db(planner_db)
    await _login(client)
    response = await client.post(
        "/planner/fit",
        data={"fit": FIT_TEXT, "fit_count": "10"},
    )
    assert response.status_code == 200
    body = response.text
    # Grouped, classified, counted: the hull, the guns at 3 per fit
    # × 10, the LP-store chip on the RF EMP rounds, and the Build
    # checkboxes riding the same form as the plan setup.
    assert "buildable member" in body
    assert f'name="build_{THRASHER}"' in body
    assert f'name="build_{GUNS}"' in body
    assert 'value="30"' in body
    assert "LP store" in body
    assert "Republic Fleet EMP S" in body
    assert "Not A Real Module" in body
    assert 'name="manufacturing"' in body
    assert 'formaction="/planner/fit/export"' in body


@respx.mock
async def test_fit_review_parse_error_never_500s(client, planner_db):  # noqa: F811
    await _login(client)
    response = await client.post(
        "/planner/fit",
        data={"fit": "Damage Control II\nno header", "fit_count": "1"},
    )
    assert response.status_code == 200
    assert "must be the [Ship, Fit Name] header" in response.text


async def test_fit_index_requires_auth(client):
    response = await client.get("/fits", follow_redirects=False)
    assert response.status_code == 302


@respx.mock
async def test_fit_index_lists_groups(client, planner_db):  # noqa: F811
    await _fit_db(planner_db)
    await _login(client)
    # The empty state first: the import entry is the call to action.
    empty = await client.get("/fits")
    assert empty.status_code == 200
    assert "No fit plans yet" in empty.text
    assert 'href="/planner/fit"' in empty.text

    form = {
        "fit": FIT_TEXT,
        "fit_count": "10",
        f"build_{THRASHER}": "on",
        f"build_{GUNS}": "on",
        f"build_{QUAKE}": "on",
    }
    export = await client.post(
        "/planner/fit/export", data=form, follow_redirects=False
    )
    assert export.status_code == 303
    group_id = int(export.headers["location"].rsplit("/", 1)[1])

    # The nav's Fits lists the group with its rollup, and the fit page
    # carries the active nav highlight.
    index = await client.get("/fits")
    assert index.status_code == 200
    assert "Thrasher — Hermetic [Test] Fit ×10 fits" in index.text
    assert f'href="/fits/{group_id}"' in index.text
    assert "3 draft" in index.text  # the member rollup

    page = await client.get(f"/fits/{group_id}")
    assert 'class="active" aria-current="page"' in page.text


@respx.mock
async def test_fit_export_creates_the_group_and_members(client, planner_db):  # noqa: F811
    await _fit_db(planner_db)
    await _login(client)
    # The review's semantics: unchecked Build boxes are ABSENT — the
    # market-only rows carry no boxes at all, and the guns' count
    # overrides to 100 (beating the per-fit 3 × 10 = 30).
    form = {
        "fit": FIT_TEXT,
        "fit_count": "10",
        f"build_{THRASHER}": "on",
        f"build_{GUNS}": "on",
        f"build_{QUAKE}": "on",
        f"count_{GUNS}": "100",
    }
    response = await client.post(
        "/planner/fit/export", data=form, follow_redirects=False
    )
    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("/fits/")

    group = (await planner_db.execute(select(FitPlan))).scalars().one()
    assert group.id == int(location.rsplit("/", 1)[1])
    assert group.name == "Thrasher — Hermetic [Test] Fit ×10 fits"
    assert group.skip_ship is False
    assert group.fit_count == 10

    members = (
        (
            await planner_db.execute(
                select(BuildPlan)
                .where(BuildPlan.fit_plan_id == group.id)
                .order_by(BuildPlan.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(members) == 3
    by_target = {m.target_type_id: m for m in members}
    assert by_target[THRASHER].units == 10
    assert by_target[GUNS].units == 100  # the count override beat ×30
    assert by_target[QUAKE].units == 15000

    # The export lands on the fit page: the rollup, the acquisition
    # set, and the LP line's synced economics.
    page = await client.get(location)
    assert page.status_code == 200
    assert "Member plans" in page.text
    assert "acquisition set" in page.text
    assert "Republic Fleet EMP S" in page.text
    assert "1,200 LP" in page.text


@respx.mock
async def test_fit_export_skip_moves_the_hull_to_the_acquisition_set(
    client, planner_db  # noqa: F811
):
    """The skip semantics: an unchecked Build box creates no member and
    the item pins into the group's skipped set — the fit page renders
    it with its count intact and skip_ship records the hull's state."""
    await _fit_db(planner_db)
    await _login(client)
    form = {
        "fit": FIT_TEXT,
        "fit_count": "10",
        # The hull skips (no build box); the rest plan.
        f"build_{GUNS}": "on",
        f"build_{QUAKE}": "on",
    }
    response = await client.post(
        "/planner/fit/export", data=form, follow_redirects=False
    )
    assert response.status_code == 303
    group = (await planner_db.execute(select(FitPlan))).scalars().one()
    assert group.skip_ship is True

    members = (
        (
            await planner_db.execute(
                select(BuildPlan).where(BuildPlan.fit_plan_id == group.id)
            )
        )
        .scalars()
        .all()
    )
    assert all(m.target_type_id != THRASHER for m in members)
    assert len(members) == 2

    page = await client.get(f"/fits/{group.id}")
    assert "skipped" in page.text
    assert "Thrasher" in page.text  # the hull renders in the acquisition set


@respx.mock
async def test_fit_export_with_nothing_planned_bounces(client, planner_db):  # noqa: F811
    await _fit_db(planner_db)
    await _login(client)
    response = await client.post(
        "/planner/fit/export",
        data={"fit": FIT_TEXT, "fit_count": "1"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/planner/fit"


async def _seed_market(planner_db):  # noqa: F811
    """One enabled structure market with a Tritanium book and a
    webifier ask — the walk's fixture (the hauling suite's shape)."""
    from datetime import timedelta

    planner_db.add_all(
        [
            SyncHub(
                kind="structure",
                name="Test Market",
                location_id=910003,
                enabled=True,
                is_seed=False,
            ),
            UniverseLocation(
                location_id=910003,
                kind="structure",
                name="Test Market",
                system_id=900003,
            ),
            MarketOrder(
                order_id=101,
                region_id=None,
                type_id=TRITANIUM,
                location_id=910003,
                is_buy_order=False,
                price=4.0,
                volume_remain=50000,
                volume_total=50000,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
            MarketOrder(
                order_id=102,
                region_id=None,
                type_id=WEBIFIER,
                location_id=910003,
                is_buy_order=False,
                price=2.5e6,
                volume_remain=50,
                volume_total=50,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
        ]
    )
    await planner_db.commit()


async def _export_group(client):
    form = {
        "fit": FIT_TEXT,
        "fit_count": "10",
        f"build_{THRASHER}": "on",
        f"build_{GUNS}": "on",
        f"build_{QUAKE}": "on",
    }
    response = await client.post(
        "/planner/fit/export", data=form, follow_redirects=False
    )
    assert response.status_code == 303
    return int(response.headers["location"].rsplit("/", 1)[1])


@respx.mock
async def test_fit_page_bill_drafts_note(client, planner_db):  # noqa: F811
    """Fresh exports are drafts: the bill section reads its real state
    (drafts join on approval), never invented work."""
    await _fit_db(planner_db)
    await _login(client)
    group_id = await _export_group(client)
    page = await client.get(f"/fits/{group_id}")
    assert page.status_code == 200
    assert "Every member is a draft" in page.text
    assert "Raw materials — the merged bill" in page.text


@respx.mock
async def test_fit_page_bill_stacks_members_and_walks(client, planner_db):  # noqa: F811
    """The merged bill: two members sharing Tritanium stack into ONE
    line (100 + 200 = 600 — the scenario of record), the per-member
    split rides beside the total, the walk prices it at the seeded
    book, and the acquisition rows read their own quotes (the
    webifier's market line, the LP round's offer + market alt)."""
    await _fit_db(planner_db)
    await _seed_market(planner_db)
    await _login(client)
    group_id = await _export_group(client)

    # Approve the members — drafts join the bill on approval.
    await planner_db.execute(
        update(BuildPlan).values(status="approved").where(
            BuildPlan.fit_plan_id == group_id
        )
    )
    await planner_db.commit()

    page = await client.get(f"/fits/{group_id}")
    assert page.status_code == 200
    body = page.text

    # The stacked line: guns and Quake both consume Tritanium —
    # 2,970 + 7,426 after the facility's ME math — one line with both
    # member shares beside the total.
    assert "10,396" in body
    assert "2,970" in body
    assert "7,426" in body
    assert "280mm Howitzer Artillery II ×30" in body  # the share chip
    assert "Quake S ×15,000" in body
    # The walk's read: the seeded book's price at the hub.
    assert "Test Market" in body
    assert "41,584" in body  # 10,396 × 4.0 — the walked cost
    # The trip row (members' bill + the acquisition market lines ride
    # the same hub).
    assert "Haul trips" in body
    assert "ask-walk" in body
    # The acquisition set's market read: the webifier's cheapest
    # market with its walked total (10 × 2.5M) and its Trip chip.
    assert "25,000,000.00" in body
    assert "Trip · Test Market" in body
    # The LP round: the offer economics with the market alt absent
    # (no book lists it).
    assert "1,200 LP" in body
    assert "not a market haul" in body
