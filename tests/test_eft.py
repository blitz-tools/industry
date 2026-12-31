"""#277 — the fit plan's slice 1: the EFT parse (pure) and the
decomposition read (grouping, counting, classification).

The parse is line-faithful — 7 gun lines stay 7 items; grouping,
counting (per-fit × N), and classification (buildable vs market-only
through recipe_headers' absence signal) happen at decomposition, with
skip-ship dropping the hull entirely (the owner's scope call).

The standing case — the [NVY] Arty Thrasher fit from the issue — is
shared with the functional proof (tests/functional/test_eft_sde.py),
which pins the live mirror's classification split for the same text.
"""

import pytest
import pytest_asyncio

from app.eft import (
    EftParseError,
    FitItem,
    decompose_fit,
    parse_eft,
)
from app.models import LpOffer
from tests.sde_mirror import seed_blueprint_mirror

# The issue's standing case, verbatim (the in-game export's dialect:
# brackets inside the fit name, [Empty High slot] marker, xN cargo
# quantities, the double blank line before cargo, and a trailing
# space on the last line).
STANDING_FIT = """\
[Thrasher, [NVY] Arty Thrasher]

Damage Control II
Gyrostabilizer II

5MN Quad LiF Restrained Microwarpdrive
Fleeting Compact Stasis Webifier
Fleeting Compact Stasis Webifier

280mm Howitzer Artillery II
280mm Howitzer Artillery II
280mm Howitzer Artillery II
280mm Howitzer Artillery II
280mm Howitzer Artillery II
280mm Howitzer Artillery II
280mm Howitzer Artillery II
[Empty High slot]

Small Ancillary Current Router I
Small Transverse Bulkhead I
Small Transverse Bulkhead I


Quake S x1500
Tremor S x1500
Nanite Repair Paste x25
Republic Fleet Depleted Uranium S x1000
Republic Fleet EMP S x1000
Republic Fleet Fusion S x1000
Scan Resolution Script x1
Alumel-Wired Enduring Sensor Booster x1
Initiated Compact Warp Disruptor x1
"""


# --- The parse: pure, line-faithful ----------------------------------------


def test_parse_standing_case_header():
    fit = parse_eft(STANDING_FIT)
    assert fit.ship_type_name == "Thrasher"
    # The fit name carries brackets — the ship name ends at the FIRST
    # comma, everything else stays the name.
    assert fit.fit_name == "[NVY] Arty Thrasher"


def test_parse_standing_case_items():
    fit = parse_eft(STANDING_FIT)
    # 24 item lines: 2 low + 3 mid + 7 high + 3 rigs + 9 cargo. The
    # empty-slot marker never lands; grouping happens downstream.
    assert len(fit.items) == 24
    guns = [i for i in fit.items if i.type_name == "280mm Howitzer Artillery II"]
    assert len(guns) == 7
    assert all(g.qty == 1 for g in guns)
    quake = next(i for i in fit.items if i.type_name == "Quake S")
    assert quake.qty == 1500
    script = next(i for i in fit.items if i.type_name == "Scan Resolution Script")
    assert script.qty == 1
    names = {i.type_name for i in fit.items}
    assert "Initiated Compact Warp Disruptor" in names  # trailing space stripped


def test_parse_header_without_comma():
    fit = parse_eft("[Rifter]")
    assert fit.ship_type_name == "Rifter"
    assert fit.fit_name == ""
    assert fit.items == []


def test_parse_qty_and_offline_and_empty_slots():
    fit = parse_eft(
        "\n\n[Thrasher, Untidy]\n"
        "[Empty Low slot]\n"
        "Damage Control II /offline\n"
        "\n"
        "Warrior II x3\n"
        "[Empty rig slot]\n"
        "Nanite Repair Paste x25  \n"
    )
    assert fit.items == [
        FitItem(type_name="Damage Control II", qty=1),
        FitItem(type_name="Warrior II", qty=3),
        FitItem(type_name="Nanite Repair Paste", qty=25),
    ]


def test_parse_module_charge_pair_splits_into_cargo_items():
    fit = parse_eft(
        "[Heron, Scanner]\n"
        "Core Probe Launcher I\n"
        "125mm Railgun I, Antimatter Charge S\n"
        "125mm Railgun I, Antimatter Charge S x2\n"
    )
    assert fit.items == [
        FitItem(type_name="Core Probe Launcher I", qty=1),
        FitItem(type_name="125mm Railgun I", qty=1),
        FitItem(type_name="Antimatter Charge S", qty=1),
        FitItem(type_name="125mm Railgun I", qty=2),
        FitItem(type_name="Antimatter Charge S", qty=2),
    ]


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param("", id="empty"),
        pytest.param("   \n  \n", id="blank lines only"),
        pytest.param("Damage Control II\nGyrostabilizer II", id="no header"),
        pytest.param("[, Missing Ship]", id="no ship name"),
        pytest.param("[]", id="empty brackets"),
    ],
)
def test_parse_rejects_malformed_fits(bad):
    with pytest.raises(EftParseError):
        parse_eft(bad)


# --- The decomposition read: group, count, classify -------------------------


# The hermetic fit world rides the standard mirror world: a ship and
# two buildable items with published producer blueprints, two
# market-only module/commodity rows (one of them LP-offered), and one
# name that resolves nowhere.
EXTRA_ROWS = {
    "sde_invTypes": [
        (11082, 102, "Thrasher", 278, 0.01, 1),
        (11083, 102, "Thrasher Blueprint", 278, 0.01, 1),
        (8083, 103, "280mm Howitzer Artillery II", None, 5.0, 1),
        (8084, 103, "280mm Howitzer Artillery II Blueprint", None, 0.01, 1),
        (3306, 104, "Quake S", None, 0.0025, 1),
        (3307, 104, "Quake S Blueprint", None, 0.01, 1),
        (447, 105, "Fleeting Compact Stasis Webifier", None, 5.0, 1),
        (11129, 106, "Nanite Repair Paste", None, 0.5, 1),
        # Republic Fleet EMP S: market-only in the hermetic world AND
        # LP-offered — the standing case's acquisition-path shape.
        (21898, 104, "Republic Fleet EMP S", None, 0.0025, 1),
    ],
    "sde_industryActivityProducts": [
        (11083, 1, 11082, 1),  # Thrasher Blueprint builds the Thrasher
        (8084, 1, 8083, 1),  # gun blueprint builds the gun
        (3307, 1, 3306, 100),  # ammo blueprint builds 100 per run
    ],
    "sde_industryBlueprints": [
        (11083, 10),
        (8084, 10),
        (3307, 200),
    ],
    "sde_industryActivity": [
        (11083, 1, 18000),
        (8084, 1, 600),
        (3307, 1, 600),
    ],
    "sde_invGroups": [
        (102, 9, "Destroyer Blueprint"),
        (103, 9, "Projectile Weapon Blueprint"),
        (104, 9, "Ammo Blueprint"),
        (105, 66, "Stasis Webifier"),
        (106, 8, "Commodity"),
    ],
    "sde_invCategories": [
        (66, "Module"),
        (8, "Commodity"),
    ],
}

HERMETIC_FIT = """\
[Thrasher, Hermetic [Test] Fit]

280mm Howitzer Artillery II
280mm Howitzer Artillery II
280mm Howitzer Artillery II
Fleeting Compact Stasis Webifier /offline
[Empty High slot]

Quake S x1500
Quake S x500
Nanite Repair Paste x25
Republic Fleet EMP S x1000
Not A Real Module x3
"""


@pytest_asyncio.fixture
async def db(db_session):
    await seed_blueprint_mirror(db_session, extra_rows=EXTRA_ROWS)
    # The LP store sells the RF ammo directly — the acquisition path
    # the market-only chip reads (M15's offer-catalog shape).
    db_session.add(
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
    await db_session.commit()
    return db_session


async def test_decompose_groups_counts_and_classifies(db):
    dec = await decompose_fit(db, parse_eft(HERMETIC_FIT), fit_count=10)

    # Grouped per fit: the ship (1 from the header), 3 gun lines, and
    # Quake S's two cargo lines sum. Counts scale by the fit count.
    assert [(t.name, t.per_fit_qty, t.count) for t in dec.targets] == [
        ("Thrasher", 1, 10),
        ("280mm Howitzer Artillery II", 3, 30),
        ("Quake S", 2000, 20000),
    ]
    # The commodity-first sub-line: the derived producer blueprint.
    assert dec.targets[0].blueprint_name == "Thrasher Blueprint"
    assert all(t.acquire_via is None for t in dec.targets)
    assert dec.ship is dec.targets[0]
    assert dec.ship.is_ship

    # Market-only rows keep their quantities, flagged by blueprint_name
    # being None — they never join the member-plan set.
    assert [(t.name, t.per_fit_qty, t.count) for t in dec.market_only] == [
        ("Fleeting Compact Stasis Webifier", 1, 10),
        ("Nanite Repair Paste", 25, 250),
        ("Republic Fleet EMP S", 1000, 10000),
    ]
    assert all(t.blueprint_name is None for t in dec.market_only)
    assert not any(t.is_ship for t in dec.market_only)
    # The acquisition path: the offer catalog's LP store against the
    # plain market read.
    assert {t.name: t.acquire_via for t in dec.market_only} == {
        "Republic Fleet EMP S": "LP store",
        "Fleeting Compact Stasis Webifier": "Market",
        "Nanite Repair Paste": "Market",
    }

    # Unresolvable names flag, never drop.
    assert dec.unknown == ["Not A Real Module"]


async def test_decompose_skip_ship_drops_the_hull_entirely(db):
    dec = await decompose_fit(db, parse_eft(HERMETIC_FIT), fit_count=1, skip_ship=True)
    assert dec.skip_ship
    assert dec.ship is None
    assert all(t.name != "Thrasher" for t in dec.targets)
    assert all(t.name != "Thrasher" for t in dec.market_only)
    assert dec.unknown == ["Not A Real Module"]


async def test_decompose_unresolvable_ship_flags_and_empties_targets(db):
    dec = await decompose_fit(db, parse_eft("[Nope Ship, Ghost]\n"), fit_count=5)
    assert dec.ship is None
    assert dec.targets == []
    assert dec.market_only == []
    assert dec.unknown == ["Nope Ship"]


async def test_decompose_fit_count_floor(db):
    with pytest.raises(ValueError):
        await decompose_fit(db, parse_eft(HERMETIC_FIT), fit_count=0)


async def test_decompose_market_only_hull_stays_flagged(db):
    # A hull with no producing blueprint: still the ship row, flagged
    # market-only — skip-ship is what drops it, classification never
    # hides it.
    fit = parse_eft("[Fleeting Compact Stasis Webifier, Odd Ship]\n")
    dec = await decompose_fit(db, fit, fit_count=2)
    assert dec.ship is not None
    assert dec.ship.is_ship
    assert dec.market_only == [dec.ship]
    assert dec.targets == []
