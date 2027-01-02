"""#277 — the fit plan group and batch export: one EFT fit decomposed
into member plans through the same export core the single-target
Render rides (the converge loop single-sourced), the group pinning the
origin and the decomposition of record. Market-only rows and a skipped
hull never become plans; unresolvable names pin flagged."""

import json

import pytest_asyncio
from sqlalchemy import select, text

from app.eft import decompose_fit, parse_eft
from app.fitplans import default_fit_group_name, export_fit_plan
from app.models import BuildPlan, LpOffer
from tests.test_planner_plan import planner_db  # noqa: F401 (fixture)

# The fit world rides the planner fixture's Typhoon slice: three
# buildable members with empty material bills (the walk terminates at
# the target — export mechanics, not chain depth), one market-only
# module, one LP-offered faction round, one unresolvable name. Column
# shapes follow the test_catalog DDL this world seeds.
EXTRA_ROWS = {
    "sde_invTypes": [
        (11082, "Thrasher", 28750.0, 25000.0, 26, 1, None),
        (11083, "Thrasher Blueprint", 0.01, 0.01, 176, 1, None),
        (8083, "280mm Howitzer Artillery II", 5.0, 5.0, 74, 1, None),
        (8084, "280mm Howitzer Artillery II Blueprint", 0.01, 0.01, 166, 1, None),
        (3306, "Quake S", 0.0025, 0.0025, 83, 1, None),
        (3307, "Quake S Blueprint", 0.01, 0.01, 166, 1, None),
        (447, "Fleeting Compact Stasis Webifier", 5.0, 5.0, 65, 1, None),
        (21898, "Republic Fleet EMP S", 0.0025, 0.0025, 83, 1, None),
    ],
    "sde_industryActivityProducts": [
        (11083, 1, 11082, 1),
        (8084, 1, 8083, 1),
        (3307, 1, 3306, 100),
    ],
    # Both the guns and the ammo consume Tritanium — the fit world's
    # stacking case: two members sharing one material.
    "sde_industryActivityMaterials": [
        (8084, 1, 34, 100),
        (3307, 1, 34, 50),
    ],
    "sde_industryBlueprints": [
        (11083, 10),
        (8084, 30),
        (3307, 200),
    ],
    "sde_industryActivity": [
        (11083, 1, 18000),
        (8084, 1, 900),
        (3307, 1, 300),
    ],
}

FIT_TEXT = """\
[Thrasher, Hermetic [Test] Fit]

280mm Howitzer Artillery II
280mm Howitzer Artillery II
280mm Howitzer Artillery II
Fleeting Compact Stasis Webifier

Quake S x1500
Republic Fleet EMP S x1000
Not A Real Module x2
"""


@pytest_asyncio.fixture
async def db(planner_db):  # noqa: F811 (fixture)
    # planner_db seeded the catalog slice + roster + facilities; the
    # fit world extends it (the same session).
    for table, rows in EXTRA_ROWS.items():
        columns = range(len(rows[0]))
        marks = ", ".join(f":c{i}" for i in columns)
        await planner_db.execute(
            text(f"INSERT INTO {table} VALUES ({marks})"),
            [{f"c{i}": value for i, value in enumerate(row)} for row in rows],
        )
    # The LP store sells the RF round directly — the acquisition-path
    # chip the decomposition pins.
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
    return planner_db


async def _export(db, *, fit_text=FIT_TEXT, fit_count=10, skip_ship=False):
    """The entry flow's shape (slice 3 wires the form): decompose the
    review's state, export it, commit the one transaction."""
    dec = await decompose_fit(
        db, parse_eft(fit_text), fit_count=fit_count, skip_ship=skip_ship
    )
    result = await export_fit_plan(db, fit_text=fit_text, decomposition=dec)
    await db.commit()
    return result


async def test_batch_export_creates_group_and_members(db):
    result = await _export(db)
    assert result is not None
    group = result.group
    assert group.name == "Thrasher — Hermetic [Test] Fit ×10 fits"
    assert group.fit_name == "Hermetic [Test] Fit"
    assert group.ship_type_id == 11082
    assert group.ship_name == "Thrasher"
    assert group.fit_count == 10
    assert group.skip_ship is False
    assert group.fit_text == FIT_TEXT
    assert group.corporation_id == 98000001
    assert result.failed_targets == []

    # One member per buildable target, through the same export core:
    # ordinary draft plans keyed to the group.
    members = sorted(result.members, key=lambda m: m.plan.id)
    assert [m.plan.name for m in members] == [
        "Thrasher ×10",
        "280mm Howitzer Artillery II ×30",
        "Quake S ×15,000",
    ]
    by_name = {m.plan.name: m.plan for m in members}
    assert by_name["Thrasher ×10"].target_type_id == 11082
    assert by_name["280mm Howitzer Artillery II ×30"].units == 30
    assert by_name["Quake S ×15,000"].target_type_id == 3306
    assert by_name["Quake S ×15,000"].units == 15000
    for member in members:
        assert member.plan.fit_plan_id == group.id
        assert member.plan.status == "draft"

    plans = (
        await db.execute(select(BuildPlan).order_by(BuildPlan.id))
    ).scalars().all()
    assert [plan.fit_plan_id for plan in plans] == [group.id] * len(plans)

    # The decomposition of record pins the review's shape: targets,
    # market-only rows with acquisition paths, unknown names.
    pinned = json.loads(group.decomposition_json)
    assert {t["name"]: t["count"] for t in pinned["targets"]} == {
        "Thrasher": 10,
        "280mm Howitzer Artillery II": 30,
        "Quake S": 15000,
    }
    assert {t["name"]: t["acquire_via"] for t in pinned["market_only"]} == {
        "Fleeting Compact Stasis Webifier": "Market",
        "Republic Fleet EMP S": "LP store",
    }
    assert pinned["unknown"] == ["Not A Real Module"]
    assert pinned["fit_count"] == 10
    assert pinned["skip_ship"] is False


async def test_batch_export_skip_ship_drops_the_hull(db):
    result = await _export(db, skip_ship=True)
    assert result is not None
    assert result.group.skip_ship is True
    assert [m.plan.name for m in result.members] == [
        "280mm Howitzer Artillery II ×30",
        "Quake S ×15,000",
    ]
    pinned = json.loads(result.group.decomposition_json)
    assert all(t["name"] != "Thrasher" for t in pinned["targets"])
    assert pinned["skip_ship"] is True


async def test_batch_export_requires_a_buildable_target(db):
    fit_text = "[Fleeting Compact Stasis Webifier, Odd Ship]\n"
    dec = await decompose_fit(db, parse_eft(fit_text), fit_count=3)
    result = await export_fit_plan(db, fit_text=fit_text, decomposition=dec)
    assert result is None


async def test_default_group_name(db):
    dec = await decompose_fit(db, parse_eft(FIT_TEXT), fit_count=25)
    assert default_fit_group_name(dec) == "Thrasher — Hermetic [Test] Fit ×25 fits"
    # A header-only fit (the ship alone names it — resolution is not
    # the name's business).
    header_only = await decompose_fit(db, parse_eft("[Rifter]"), fit_count=1)
    assert default_fit_group_name(header_only) == "Rifter ×1 fits"
