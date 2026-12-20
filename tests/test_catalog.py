"""Catalog query layer tests (M2): commodity search, recipe reads, and
the owned-blueprint overlay over the verbatim SDE mirror. The sde_*
tables have no ORM models by design — the fixture creates them with raw
DDL in the dump's own column shapes and seeds a slice that carries the
real mirror's quirks: an unpublished CCP test artifact sitting first by
rowid (the prefer-published producer rule), an exact-duplicate skill
row, an invention-only product (excluded from the catalog), and an
orphan product row whose type lives only in universe_types (the name
merge rule's fallback path). The M8 invention slice layers activity-8
rows for the four chain-reference shapes onto the same blueprints —
inert to every catalog read (all filter activities 1/11), exercised
by tests/test_invention.py."""

from datetime import timedelta

import pytest_asyncio
from sqlalchemy import text

from app.db import utc_now
from app.esi.assets import OWNER_CHARACTER, OWNER_CORPORATION
from app.industry import (
    MaterialSource,
    commodity_recipe,
    owned_blueprints_for_type,
    search_catalog,
)
from app.models import (
    Asset,
    Blueprint,
    Character,
    UniverseCorporation,
    UniverseLocation,
    UniverseType,
)

# The dump's own column shapes (tests/test_sde_import.py keeps the full
# list; these are the tables the catalog layer reads). basePrice rides
# the slice for the BPO ladder's cost fallback (the ladder reads the
# column from the verbatim mirror; None is the dump's own null).
SDE_DDL = (
    "CREATE TABLE sde_invTypes (typeID INTEGER PRIMARY KEY, typeName TEXT,"
    " volume REAL, packagedVolume REAL, groupID INTEGER, published INTEGER,"
    " basePrice REAL)",
    "CREATE TABLE sde_invGroups (groupID INTEGER PRIMARY KEY, groupName TEXT,"
    " categoryID INTEGER)",
    "CREATE TABLE sde_invCategories (categoryID INTEGER PRIMARY KEY,"
    " categoryName TEXT)",
    "CREATE TABLE sde_industryBlueprints (typeID INTEGER PRIMARY KEY,"
    " maxProductionLimit INTEGER)",
    "CREATE TABLE sde_industryActivity (typeID INTEGER, activityID INTEGER,"
    " time INTEGER)",
    "CREATE TABLE sde_industryActivityMaterials (typeID INTEGER,"
    " activityID INTEGER, materialTypeID INTEGER, quantity INTEGER)",
    "CREATE TABLE sde_industryActivityProducts (typeID INTEGER,"
    " activityID INTEGER, productTypeID INTEGER, quantity INTEGER)",
    "CREATE TABLE sde_industryActivitySkills (typeID INTEGER,"
    " activityID INTEGER, skillID INTEGER, level INTEGER)",
    "CREATE TABLE sde_industryActivityProbabilities (typeID INTEGER,"
    " activityID INTEGER, productTypeID INTEGER, probability REAL)",
    # The reprocessing-yield table (#188's ore catalog) — same shape as
    # the verbatim mirror; empty here, the ore panel's route tests load
    # their own world into it.
    "CREATE TABLE sde_invTypeMaterials (typeID INTEGER,"
    " materialTypeID INTEGER, quantity INTEGER)",
    # The dogma attribute table (M13's prerequisite tree) — same shape
    # as the verbatim mirror.
    "CREATE TABLE sde_dgmTypeAttributes (typeID INTEGER,"
    " attributeID INTEGER, valueInt INTEGER, valueFloat REAL)",
)

SDE_ROWS = {
    "sde_invTypes": [
        (998, "Typhoon Blueprint", 0.01, 0.01, 176, 1, 975000000),
        (644, "Typhoon", 245000.0, 245000.0, 26, 1, 153900000),
        (32312, "Typhoon Fleet Issue Blueprint", 0.01, 0.01, 176, 1, 750000000),
        (32311, "Typhoon Fleet Issue", 245000.0, 245000.0, 26, 1, 219800000),
        (20186, "Charon Blueprint", 0.01, 0.01, 176, 1, 2000000000),
        (20185, "Charon", 900000.0, 900000.0, 26, 1, 1723000000),
        (34, "Tritanium", 0.01, 0.01, 18, 1, 2),
        (20411, "Capital Power Generator Blueprint", 0.01, 0.01, 176, 1, None),
        (20410, "Capital Power Generator", 100.0, 100.0, 873, 1, None),
        (3380, "Industry", 0.01, 0.01, 269, 1, 30000),
        (22242, "Advanced Industry", 0.01, 0.01, 269, 1, 75000000),
        (22441, "Panther Blueprint", 0.01, 0.01, 176, 1, None),
        # The real dump's test artifact: unpublished, and its product row
        # sits first by rowid (insertion order below mirrors that).
        (45732, "Test Reaction Blueprint", 0.01, 0.01, 176, 0, 10000000),
        (46207, "Tungsten Carbide Reaction Formula", 0.01, 0.01, 1888, 1, 20000000),
        (16672, "Tungsten Carbide", 0.1, 0.1, 28, 1, 10),
        (88888, "Orphan Producer Blueprint", 0.01, 0.01, 176, 1, None),
        # typeID 99999 is deliberately absent: the orphan product row
        # references it, and only universe_types names it.
        # --- The M8 invention slice (real ids and values from the live
        # mirror and the four chain references; see tests/test_invention.py).
        # Panther (T2): source BPC 998 invents 22441.
        (20172, "Datacore - Minmatar Starship Engineering", 0.1, 0.1, 711, 1, None),
        # The real second datacore is 20411 (High Energy Physics); the
        # miniature already spends that id on the CPG blueprint, so
        # Nanite Engineering's 20416 stands in.
        (20416, "Datacore - Nanite Engineering", 0.1, 0.1, 711, 1, None),
        (11433, "High Energy Physics", 0.1, 0.1, 269, 1, 15000000),
        (11445, "Minmatar Starship Engineering", 0.1, 0.1, 269, 1, 15000000),
        (21791, "Minmatar Encryption Methods", 0.1, 0.1, 269, 1, None),
        # Trimark (T2 rig): source BPC 25895 invents 26303.
        (25895, "Large Trimark Armor Pump I Blueprint", 0.01, 0.01, 176, 1, 1250000),
        (26303, "Large Trimark Armor Pump II Blueprint", 0.01, 0.01, 176, 1, 1250000),
        (20171, "Datacore - Hydromagnetic Physics", 0.1, 0.1, 711, 1, None),
        (11443, "Hydromagnetic Physics", 0.1, 0.1, 269, 1, 15000000),
        (11442, "Nanite Engineering", 0.1, 0.1, 269, 1, 15000000),
        (23087, "Amarr Encryption Methods", 0.1, 0.1, 269, 1, None),
        # Rage (T2 ammo): source BPC 26762 invents 2680 with the Javelin
        # sibling 24614 on the same recipe.
        (26762, "Scourge Heavy Assault Missile Blueprint", 0.01, 0.01,
         176, 1, 600000),
        (2680, "Scourge Rage Heavy Assault Missile Blueprint", 0.01, 0.01,
         176, 1, 10000000000),
        (24614, "Scourge Javelin Heavy Assault Missile Blueprint", 0.01,
         0.01, 176, 1, 10000000000),
        (20418, "Datacore - Electronic Engineering", 0.1, 0.1, 711, 1, None),
        (20420, "Datacore - Rocket Science", 0.1, 0.1, 711, 1, None),
        (11453, "Electronic Engineering", 0.1, 0.1, 269, 1, 15000000),
        (11449, "Rocket Science", 0.1, 0.1, 269, 1, 15000000),
        (21790, "Caldari Encryption Methods", 0.1, 0.1, 269, 1, None),
        # Jackdaw (T3): the relic items themselves carry activity 8; the
        # recipe is shared across all four racial tactical destroyers.
        (34829, "Jackdaw Blueprint", 0.01, 0.01, 176, 1, 40000000),
        (34318, "Confessor Blueprint", 0.01, 0.01, 176, 1, 40000000),
        (34563, "Svipul Blueprint", 0.01, 0.01, 176, 1, 40000000),
        (35684, "Hecate Blueprint", 0.01, 0.01, 176, 1, 40000000),
        (34412, "Small Intact Hull Section", 10.0, 10.0, 500, 1, None),
        # --- #436: the fitted-rig slice (real ids and dogma from the
        # live mirror, verified 2026-12-19 — app/facilities.py's decode
        # owns the attribute ids). groupID 999 has no invGroups row and
        # needs none: nothing classifies a rig item.
        (37166, "Standup L-Set Basic Large Ship Manufacturing Efficiency I",
         0.01, 0.01, 999, 1, None),
        (43712, "Standup L-Set Drone and Fighter Manufacturing Efficiency I",
         0.01, 0.01, 999, 1, None),
        (43718, "Standup L-Set Basic Capital Component Manufacturing Efficiency I",
         0.01, 0.01, 999, 1, None),
        (46496, "Standup L-Set Reactor Efficiency I", 0.01, 0.01, 999, 1, None),
        (46497, "Standup L-Set Reactor Efficiency II", 0.01, 0.01, 999, 1, None),
        (46635, "Standup M-Set Ice Grading Processor I",
         0.01, 0.01, 999, 1, None),
        (82941, "Standup Metenox Moon Drill", 0.01, 0.01, 999, 1, None),
        # The lab family's remainder (the 2026-12-20 Raitaru scan):
        # the copy/research accelerators and the cost variants.
        (43893, "Standup M-Set Blueprint Copy Accelerator I",
         0.01, 0.01, 999, 1, None),
        (43729, "Standup L-Set Blueprint Copy Optimization I",
         0.01, 0.01, 999, 1, None),
        (43883, "Standup M-Set ME Research Accelerator I",
         0.01, 0.01, 999, 1, None),
        (43889, "Standup M-Set TE Research Accelerator I",
         0.01, 0.01, 999, 1, None),
        (43879, "Standup M-Set Invention Cost Optimization I",
         0.01, 0.01, 999, 1, None),
        (37180, "Standup XL-Set Ship Manufacturing Efficiency I",
         0.01, 0.01, 999, 1, None),
        (45548, "Standup XL-Set Thukker Structure and Component Manufacturing Efficiency",
         0.01, 0.01, 999, 1, None),
        (37183, "Standup XL-Set Laboratory Optimization I",
         0.01, 0.01, 999, 1, None),
        (34414, "Small Malfunctioning Hull Section", 10.0, 10.0, 500, 1, None),
        (34416, "Small Wrecked Hull Section", 10.0, 10.0, 500, 1, None),
        (20412, "Datacore - Plasma Physics", 0.1, 0.1, 711, 1, None),
        (20424, "Datacore - Mechanical Engineering", 0.1, 0.1, 711, 1, None),
        (3408, "Sleeper Encryption Methods", 0.1, 0.1, 269, 1, 15000000),
        (11441, "Plasma Physics", 0.1, 0.1, 269, 1, 15000000),
        (11452, "Mechanical Engineering", 0.1, 0.1, 269, 1, 15000000),
    ],
    "sde_invGroups": [
        (176, "Blueprint", 9),
        (26, "Battleship", 6),
        (18, "Mineral", 4),
        # #436: the real component group id, so the family
        # classification key lands (the CPG slice's fictional name
        # rides the real capital-components group).
        (873, "Capital Construction Components", 17),
        (269, "Skills", 16),
        (28, "Composite", 16),
        # M8 slice: datacores and relics land in Misc — the acquisition
        # grouping is the resolver's concern, not the seed's.
        (711, "Datacores", 16),
        (500, "Ancient Relics", 16),
        # #436: the real reaction-formula group (the reactor-family
        # classification reads it off the formula type).
        (1888, "Composite Reaction Formulas", 9),
    ],
    "sde_invCategories": [(9, "Blueprint"), (6, "Ship"), (4, "Material"),
                          (16, "Misc"), (17, "Commodity")],
    "sde_industryBlueprints": [
        (998, 10),
        (46207, 1000),
        (20411, 600),
        # M8 slice: maxProductionLimit 1 is the T2-rig/T3-destroyer job
        # shape (volume scales job count, not job size).
        (25895, 40),
        (26303, 1),
        (26762, 300),
        (34829, 1),
    ],
    "sde_industryActivity": [
        (998, 1, 18000),
        # M8 slice: attempt durations — the Panther's 53.33 h, the
        # Trimark's 6.5 h, the Rage recipe's 12.67 h, and the relic
        # grades' 1 h each (the chain docs' attempt times).
        (998, 8, 192000),
        (25895, 8, 23400),
        (26762, 8, 45600),
        (34412, 8, 3600),
        (34414, 8, 3600),
        (34416, 8, 3600),
    ],
    "sde_industryActivityMaterials": [
        (998, 1, 34, 8000000),
        (998, 1, 20410, 55),
        # M8 slice: datacores per attempt — the Panther's 32 + 32 (one
        # id swapped per the invTypes comment), the Trimark's 3 + 3,
        # the Rage recipe's 1 + 1, and the grades-shared relic recipe's
        # 3 + 3.
        (998, 8, 20172, 32),
        (998, 8, 20416, 32),
        (25895, 8, 20416, 3),
        (25895, 8, 20171, 3),
        (26762, 8, 20418, 1),
        (26762, 8, 20420, 1),
        (34412, 8, 20412, 3),
        (34412, 8, 20424, 3),
        (34414, 8, 20412, 3),
        (34414, 8, 20424, 3),
        (34416, 8, 20412, 3),
        (34416, 8, 20424, 3),
    ],
    "sde_industryActivityProducts": [
        (998, 1, 644, 1),
        # Invention output: a blueprint, never a catalog commodity.
        (998, 8, 22441, 1),
        (32312, 1, 32311, 1),
        (20186, 1, 20185, 1),
        (20411, 1, 20410, 3),
        # The test artifact's row lands first by rowid; the published
        # formula must still win the producer slot.
        (45732, 11, 16672, 20),
        (46207, 11, 16672, 10000),
        # Orphan products: typeID 99999 has no invTypes row (named only
        # by universe_types); 77777 has no name anywhere — it must stay
        # in the catalog under its #id fallback, never silently drop.
        (88888, 1, 99999, 1),
        (88888, 1, 77777, 1),
        # M8 slice: activity-8 product quantities are BPC runs per
        # success — 1 for the T2 rig, 10 for T2 ammo, and the relic
        # grade's 20/10/3 shared across all four racial destroyers.
        (25895, 8, 26303, 1),
        (26762, 8, 2680, 10),
        (26762, 8, 24614, 10),
        (34412, 8, 34318, 20),
        (34412, 8, 34563, 20),
        (34412, 8, 34829, 20),
        (34412, 8, 35684, 20),
        (34414, 8, 34318, 10),
        (34414, 8, 34563, 10),
        (34414, 8, 34829, 10),
        (34414, 8, 35684, 10),
        (34416, 8, 34318, 3),
        (34416, 8, 34563, 3),
        (34416, 8, 34829, 3),
        (34416, 8, 35684, 3),
    ],
    "sde_industryActivitySkills": [
        (998, 1, 3380, 1),
        (998, 1, 3380, 1),  # the dump carries exact duplicates
        (998, 1, 22242, 3),
        # M8 slice: invention gates — the Panther's sole-inventor
        # 4/4/1 set, the Trimark's nobody-holds-Amarr gap, the Rage
        # and relic recipes' level-1 gates.
        (998, 8, 11433, 1),
        (998, 8, 11445, 1),
        (998, 8, 21791, 1),
        (25895, 8, 11443, 1),
        (25895, 8, 11442, 1),
        (25895, 8, 23087, 1),
        (26762, 8, 11453, 1),
        (26762, 8, 11449, 1),
        (26762, 8, 21790, 1),
        (34412, 8, 3408, 1),
        (34412, 8, 11441, 1),
        (34412, 8, 11452, 1),
        (34414, 8, 3408, 1),
        (34414, 8, 11441, 1),
        (34414, 8, 11452, 1),
        (34416, 8, 3408, 1),
        (34416, 8, 11441, 1),
        (34416, 8, 11452, 1),
    ],
    "sde_industryActivityProbabilities": [
        # M8 slice: the dispatch shapes — one row for T2 (Panther 22%,
        # Trimark 34%, the Rage recipe's two sibling products at 34%
        # each), one row per relic grade for T3 (Intact 26%,
        # Malfunctioning 21%, Wrecked 14%, every racial output at the
        # grade's probability).
        (998, 8, 22441, 0.22),
        (25895, 8, 26303, 0.34),
        (26762, 8, 2680, 0.34),
        (26762, 8, 24614, 0.34),
        (34412, 8, 34318, 0.26),
        (34412, 8, 34563, 0.26),
        (34412, 8, 34829, 0.26),
        (34412, 8, 35684, 0.26),
        (34414, 8, 34318, 0.21),
        (34414, 8, 34563, 0.21),
        (34414, 8, 34829, 0.21),
        (34414, 8, 35684, 0.21),
        (34416, 8, 34318, 0.14),
        (34416, 8, 34563, 0.14),
        (34416, 8, 34829, 0.14),
        (34416, 8, 35684, 0.14),
    ],
    # Skill prerequisites (the dogma pairs: 182/277 = requiredSkill1
    # and its level): the fixture's Advanced Industry stand-in (22242)
    # requires Industry (3380) at 2 — a real-shaped prereq edge the
    # training surface's order walk expands.
    "sde_dgmTypeAttributes": [
        (22242, 182, None, 3380.0),
        (22242, 277, None, 2.0),
        # #436: the fitted-rig dogma (real values from the live mirror
        # — app/facilities.py's decode table owns the ids; the reactor
        # rigs carry no 2355 hisec row, which IS the decode's "no
        # modifier for the class" case).
        (37166, 1153, 100, None), (37166, 2355, 1, None),
        (37166, 2356, None, 1.9), (37166, 2357, None, 2.1),
        (37166, 2593, -20, None), (37166, 2594, -2, None),
        (43712, 1153, 100, None), (43712, 2355, 1, None),
        (43712, 2356, None, 1.9), (43712, 2357, None, 2.1),
        (43712, 2593, -20, None), (43712, 2594, -2, None),
        (43718, 1153, 100, None), (43718, 2355, 1, None),
        (43718, 2356, None, 1.9), (43718, 2357, None, 2.1),
        (43718, 2593, -20, None), (43718, 2594, -2, None),
        (46496, 1153, 100, None), (46496, 2356, None, 1.0),
        (46496, 2357, None, 1.1), (46496, 2713, -20, None),
        (46496, 2714, -2, None),
        (46497, 1153, 150, None), (46497, 2356, None, 1.0),
        (46497, 2357, None, 1.1), (46497, 2713, -24, None),
        (46497, 2714, None, -2.4),
        # The ice grading processor (the comprehensive 2026-12-20
        # sweep's missing-decode find): a reprocessing-family M-Set
        # item carrying 717 = 0.51.
        (46635, 1153, 100, None), (46635, 717, None, 0.51),
        (46635, 2355, 1, None), (46635, 2356, None, 1.06),
        (46635, 2357, None, 1.12),
        # The lab family's remainder (the 2026-12-20 Raitaru scan):
        # copy/research accelerators (2593 = −20) and the cost
        # variants (no time bases — record-only).
        (43893, 1153, 100, None), (43893, 2355, 1, None),
        (43893, 2356, None, 1.9), (43893, 2357, None, 2.1),
        (43893, 2593, -20, None), (43893, 2594, 0, None),
        (43729, 1153, 100, None), (43729, 2593, -20, None),
        (43729, 2594, 0, None),
        (43883, 1153, 100, None), (43883, 2593, -20, None),
        (43883, 2594, 0, None),
        (43889, 1153, 100, None), (43889, 2593, -20, None),
        (43889, 2594, 0, None),
        (43879, 1153, 100, None), (43879, 2593, 0, None),
        (43879, 2594, 0, None),
        (37180, 1153, 100, None), (37180, 2355, 1, None),
        (37180, 2356, None, 1.9), (37180, 2357, None, 2.1),
        (37180, 2593, -20, None), (37180, 2594, -2, None),
        (45548, 1153, 100, None), (45548, 1692, 4, None),
        (45548, 2355, None, 0.1), (45548, 2356, None, 1.9),
        (45548, 2357, None, 0.1), (45548, 2593, -20, None),
        (45548, 2594, -2, None), (45548, 2653, None, -3.7),
        (37183, 1153, 100, None), (37183, 2355, 1, None),
        (37183, 2356, None, 1.9), (37183, 2357, None, 2.1),
        (37183, 2593, -20, None), (37183, 2594, 0, None),
    ],
}


@pytest_asyncio.fixture
async def catalog_db(db_session):
    """The SDE slice plus the live tables the overlay joins."""
    for ddl in SDE_DDL:
        await db_session.execute(text(ddl))
    for table, rows in SDE_ROWS.items():
        columns = range(len(rows[0]))
        marks = ", ".join(f":c{i}" for i in columns)
        await db_session.execute(
            text(f"INSERT INTO {table} VALUES ({marks})"),
            [
                {f"c{i}": value for i, value in enumerate(row)}
                for row in rows
            ],
        )
    db_session.add_all([
        Character(
            character_id=1234,
            name="Test Pilot",
            owner_hash="owner-1",
            scopes="publicData",
            access_token="tok",
            access_token_expires_at=utc_now() + timedelta(minutes=30),
            refresh_token="R",
        ),
        # Name-merge-rule rows: universe names that must NOT override
        # the SDE (the live mirror's one differing name is exactly this
        # shape — a trailing space).
        UniverseType(type_id=99999, name="Universe-Only Product"),
        UniverseType(type_id=644, name="Typhoon "),
        UniverseType(type_id=998, name="Stale Blueprint Name"),
        UniverseLocation(
            location_id=60003743,
            kind="station",
            name="Jita IV - Moon 4 CPF",
        ),
        UniverseCorporation(corporation_id=98000001, name="Federal Freight"),
        # The BPC's location is a container item id: the overlay names it
        # through the owner's asset snapshot hop (item → parent).
        Asset(
            owner_type=OWNER_CHARACTER,
            owner_id=1234,
            item_id=5000,
            type_id=12345,
            quantity=1,
            location_id=60003743,
            location_flag="Cargo",
            location_type="item",
            parent_location_id=60003743,
            is_blueprint_copy=False,
            is_singleton=True,
        ),
        Blueprint(
            owner_type=OWNER_CORPORATION,
            owner_id=98000001,
            item_id=1001,
            type_id=998,
            location_id=60003743,
            location_flag="CorpSAG2",
            quantity=1,
            runs=-1,
            material_efficiency=10,
            time_efficiency=20,
        ),
        Blueprint(
            owner_type=OWNER_CHARACTER,
            owner_id=1234,
            item_id=1002,
            type_id=998,
            location_id=5000,
            location_flag="Cargo",
            quantity=1,
            runs=15,
            material_efficiency=2,
            time_efficiency=4,
        ),
    ])
    await db_session.commit()
    return db_session


async def test_search_matches_products_with_owned_overlay(catalog_db):
    """The autocomplete row: built commodity first (prefix beats
    substring), producer blueprint and max limit derived, owned counts
    across the whole pool."""
    entries = await search_catalog(catalog_db, "typh")
    assert [e.type_name for e in entries] == ["Typhoon", "Typhoon Fleet Issue"]
    typhoon = entries[0]
    assert typhoon.type_id == 644
    assert typhoon.group_name == "Battleship"
    assert typhoon.blueprint_type_id == 998
    assert typhoon.blueprint_name == "Typhoon Blueprint"
    assert typhoon.activity_id == 1
    assert typhoon.activity_label == "Manufacturing"
    assert typhoon.products_per_run == 1
    assert typhoon.max_production_limit == 10
    assert typhoon.owned_originals == 1  # the corporation BPO
    assert typhoon.owned_copies == 1  # the character BPC


async def test_search_excludes_invention_products(catalog_db):
    """Invention outputs are blueprints, not catalog commodities — the
    Panther Blueprint's only product row is activity 8."""
    assert await search_catalog(catalog_db, "panther") == []


async def test_search_prefers_published_producer(catalog_db):
    """The unpublished CCP test artifact sits first by rowid; the
    producer slot goes to the published formula."""
    (entry,) = await search_catalog(catalog_db, "tungsten")
    assert entry.blueprint_type_id == 46207
    assert entry.blueprint_name == "Tungsten Carbide Reaction Formula"
    assert entry.activity_id == 11
    assert entry.activity_label == "Reaction"
    assert entry.products_per_run == 10000
    assert entry.max_production_limit == 1000
    assert entry.owned_count == 0


async def test_search_owned_only_filters_to_inventory(catalog_db):
    """Match From Inventory keeps products with any blueprint in the
    pool: the Typhoon (owned bp 998) stays, the Charon drops."""
    names = {e.type_name for e in await search_catalog(catalog_db, "", owned_only=True)}
    assert "Typhoon" in names
    assert "Charon" not in names


async def test_search_universe_fallback_names_orphan_products(catalog_db):
    """A product row whose type the dump lacks names through
    universe_types (the merge rule's fallback path)."""
    (entry,) = await search_catalog(catalog_db, "universe-only")
    assert entry.type_id == 99999
    assert entry.type_name == "Universe-Only Product"
    assert entry.blueprint_type_id == 88888
    assert entry.max_production_limit is None  # no industryBlueprints row


async def test_search_enumerates_full_catalog_with_id_fallback(catalog_db):
    """Empty-pattern search enumerates every catalog member (the census
    membership rule, counted at query time), and a product with no name
    anywhere stays in under its #id fallback — a NULL name must never
    silently drop a member (SQL NULL LIKE excludes it)."""
    entries = await search_catalog(catalog_db, "", limit=100)
    assert {e.type_id for e in entries} == {
        644,  # Typhoon
        32311,  # Typhoon Fleet Issue
        20185,  # Charon
        20410,  # Capital Power Generator
        16672,  # Tungsten Carbide
        99999,  # orphan, universe-named
        77777,  # orphan, nameless
    }
    (nameless,) = [e for e in entries if e.type_id == 77777]
    assert nameless.type_name == "#77777"


async def test_search_sde_name_wins_over_universe(catalog_db):
    """Where both name sources hold the type, the SDE name displays —
    the universe row's trailing space must not leak."""
    (entry,) = await search_catalog(catalog_db, "typhoon", limit=1)
    assert entry.type_name == "Typhoon"


async def test_recipe_reads_typhoon_end_to_end(catalog_db):
    """The M4 calculator's inputs: per-run materials flagged for chain
    continuation, deduped skills, duration, max limit, and the owned
    overlay with ME/TE/runs per copy."""
    recipe = await commodity_recipe(catalog_db, 644)
    assert recipe is not None
    assert recipe.blueprint_type_id == 998
    assert recipe.products_per_run == 1
    assert recipe.max_production_limit == 10
    assert recipe.duration_seconds == 18000
    # Quantity-ordered; the component carries the chain-continuation
    # flag the M5 resolver recurses on.
    assert [(m.name, m.quantity_per_run, m.buildable) for m in recipe.materials] == [
        ("Tritanium", 8000000, False),
        ("Capital Power Generator", 55, True),
    ]
    # The dump's duplicate skill row dedups to one entry per skill.
    assert [(s.name, s.level) for s in recipe.skills] == [
        ("Advanced Industry", 3),
        ("Industry", 1),
    ]
    # Owned overlay: the corporation original and the character copy,
    # each with its synced ME/TE, owner name, and resolved location
    # (the BPC's container hops to its parent station).
    assert [(o.owner_name, o.runs, o.material_efficiency, o.location_name)
            for o in recipe.owned] == [
        ("Federal Freight", -1, 10, "Jita IV - Moon 4 CPF"),
        ("Test Pilot", 15, 2, "Jita IV - Moon 4 CPF"),
    ]
    assert all(o.type_name == "Typhoon Blueprint" for o in recipe.owned)
    assert [o.icon_kind for o in recipe.owned] == ["bp", "bpc"]


async def test_recipe_none_outside_catalog(catalog_db):
    """Raw types (no producer) and invention outputs (activity 8 only)
    are not catalog commodities."""
    assert await commodity_recipe(catalog_db, 34) is None
    assert await commodity_recipe(catalog_db, 22441) is None


async def test_owned_blueprints_for_type_names_across_pool(catalog_db):
    """The overlay read on its own: every owner of the blueprint type,
    SDE name preferred over the stale universe row."""
    rows = await owned_blueprints_for_type(catalog_db, 998)
    assert len(rows) == 2
    assert {r.owner_name for r in rows} == {"Test Pilot", "Federal Freight"}
    assert all(r.type_name == "Typhoon Blueprint" for r in rows)


# --- Chain read helpers (M5): set-at-a-time reads for the resolver ------------


async def test_recipe_headers_bulk_reads_producer_facts(catalog_db):
    """Producer facts for a set of products in one read: prefer-published
    applies (the test artifact loses), and a raw type keys nothing —
    absence is the walk's terminator signal."""
    from app.industry import recipe_headers

    headers = await recipe_headers(catalog_db, [644, 16672, 20410, 34, 22441])
    typhoon = headers[644]
    assert (typhoon.blueprint_type_id, typhoon.activity_id,
            typhoon.products_per_run, typhoon.max_production_limit,
            typhoon.duration_seconds) == (998, 1, 1, 10, 18000)
    assert typhoon.copy_duration_seconds is None  # no activity-5 row here
    # The published formula wins the producer slot over the artifact.
    carbide = headers[16672]
    assert (carbide.blueprint_type_id, carbide.activity_id,
            carbide.products_per_run, carbide.max_production_limit) == (
        46207, 11, 10000, 1000)
    assert headers[20410].blueprint_type_id == 20411
    # Tritanium (raw) and the Panther Blueprint (invention-only) are not
    # catalog products.
    assert 34 not in headers and 22441 not in headers


async def test_activity_materials_grouped_by_blueprint_activity(catalog_db):
    from app.industry import activity_materials

    materials = await activity_materials(catalog_db, [998, 46207, 20411])
    assert [(m.type_id, m.quantity_per_run) for m in materials[(998, 1)]] == [
        (34, 8000000), (20410, 55)
    ]
    # A blueprint with no walk-activity materials keys nothing.
    assert (46207, 11) not in materials
    assert (20411, 1) not in materials


async def test_activity_skills_dedup_per_blueprint_activity(catalog_db):
    from app.industry import activity_skills

    skills = await activity_skills(catalog_db, [998])
    assert [(s.name, s.level) for s in skills[(998, 1)]] == [
        ("Advanced Industry", 3), ("Industry", 1)
    ]


async def test_type_names_merge_rule_over_id_set(catalog_db):
    from app.industry import type_names

    names = await type_names(catalog_db, [644, 99999, 77777, 34])
    assert names[644] == "Typhoon"  # SDE wins over the trailing-space row
    assert names[99999] == "Universe-Only Product"
    assert names[77777] == "#77777"
    assert names[34] == "Tritanium"


async def test_owned_blueprints_for_types_matches_single_read(catalog_db):
    from app.industry import owned_blueprints_for_type, owned_blueprints_for_types

    bulk = await owned_blueprints_for_types(catalog_db, [998, 46207])
    single = await owned_blueprints_for_type(catalog_db, 998)
    assert [row.item_id for row in bulk[998]] == [row.item_id for row in single]
    assert {row.owner_name for row in bulk[998]} == {
        "Test Pilot", "Federal Freight"}
    assert bulk[46207] == []
    # The raw location ids ride along (station or container item id) —
    # the location-path resolver's walk starts from them.
    assert {row.location_id for row in bulk[998]} == {60003743, 5000}


async def test_pool_on_hand_measures_corp_offices_by_default(catalog_db):
    """The M5 pool measurement: the main corporation's office hangars by
    default — participants may be job-allocation positions, not
    material sources, so their personal hangars opt in explicitly.
    Corp assets outside offices and characters outside the pool never
    count either way."""
    from app.industry import pool_on_hand

    catalog_db.add_all(
        [
            # A second character whose stock stays out of the pool.
            Character(
                character_id=2222,
                name="Excluded Pilot",
                owner_hash="owner-2",
                scopes="publicData",
                access_token="tok",
                access_token_expires_at=utc_now() + timedelta(minutes=30),
                refresh_token="R",
            ),
            # Personal stock: participant 1234 holds Tritanium and CPGs.
            Asset(
                owner_type=OWNER_CHARACTER, owner_id=1234, item_id=6001,
                type_id=34, quantity=5000, location_id=60003743,
                location_flag="Hangar", location_type="station",
                parent_location_id=60003743, is_blueprint_copy=False,
                is_singleton=False,
            ),
            Asset(
                owner_type=OWNER_CHARACTER, owner_id=1234, item_id=6002,
                type_id=20410, quantity=10, location_id=60003743,
                location_flag="Hangar", location_type="station",
                parent_location_id=60003743, is_blueprint_copy=False,
                is_singleton=False,
            ),
            Asset(
                owner_type=OWNER_CHARACTER, owner_id=2222, item_id=6003,
                type_id=34, quantity=777, location_id=60003743,
                location_flag="Hangar", location_type="station",
                parent_location_id=60003743, is_blueprint_copy=False,
                is_singleton=False,
            ),
            # The corporation's office: a type-27 marker (flag
            # OfficeFolder) whose hangar divisions share its parent.
            Asset(
                owner_type=OWNER_CORPORATION, owner_id=98000001, item_id=9000,
                type_id=27, quantity=1, location_id=8000,
                location_flag="OfficeFolder", location_type="item",
                parent_location_id=8000, is_blueprint_copy=False,
                is_singleton=True,
            ),
            Asset(
                owner_type=OWNER_CORPORATION, owner_id=98000001, item_id=9001,
                type_id=34, quantity=300, location_id=8000,
                location_flag="CorpSAG1", location_type="item",
                parent_location_id=8000, is_blueprint_copy=False,
                is_singleton=False,
            ),
            # Corp stock outside any office never counts.
            Asset(
                owner_type=OWNER_CORPORATION, owner_id=98000001, item_id=9002,
                type_id=34, quantity=999, location_id=60003743,
                location_flag="Hangar", location_type="station",
                parent_location_id=60003743, is_blueprint_copy=False,
                is_singleton=False,
            ),
        ]
    )
    await catalog_db.commit()

    # Default: the office hangars only — not the participant's personal
    # 5,000, not the excluded pilot's 777, not the non-office corp 999.
    on_hand = await pool_on_hand(
        catalog_db, [34, 20410, 16672],
        corporation_id=98000001,
    )
    assert on_hand[34] == 300
    assert on_hand[20410] == 0
    assert on_hand[16672] == 0  # unheld types key zero, not absence

    # Opting in per character adds exactly that character's hangar —
    # the read counts the ids it is handed (the participant-pool
    # intersect is chain_plan's guard, not this read's).
    personal = await pool_on_hand(
        catalog_db, [34, 20410],
        corporation_id=98000001,
        personal_character_ids=[1234],
    )
    assert personal[34] == 5300  # 5,000 personal + 300 office
    assert personal[20410] == 10
    other = await pool_on_hand(
        catalog_db, [34],
        corporation_id=98000001,
        personal_character_ids=[2222],
    )
    assert other[34] == 1077  # 777 + 300 — the read is id-literal

    # Without a corporation, the opt-in pool is personal-only.
    solo = await pool_on_hand(
        catalog_db, [34], corporation_id=None,
        personal_character_ids=[1234],
    )
    assert solo[34] == 5000


async def test_material_source_stock_buckets_disjointly(catalog_db):
    """The per-source read (M6's Material sources, reworked per issue
    #225): one source per corp hangar division, per office (the
    divisions summed — all hangars at once), per personal hangar at
    each location, and per container in a corp hangar — buckets
    disjoint (a division's quantity is its loose content, container
    contents excluded at the source and belonging to the container
    source), every source always listed (no relevance filtering — the
    owner's 2026-12-08 review call), and the office marker itself
    never inventory."""
    from app.industry import material_source_stock

    catalog_db.add_all(
        [
            # A participant (character 1234, from the fixture's roster)
            # with stock at two locations.
            Asset(
                owner_type=OWNER_CHARACTER, owner_id=1234, item_id=7001,
                type_id=34, quantity=100, location_id=60003743,
                location_flag="Hangar", location_type="station",
                parent_location_id=60003743, is_blueprint_copy=False,
                is_singleton=False,
            ),
            Asset(
                owner_type=OWNER_CHARACTER, owner_id=1234, item_id=7002,
                type_id=34, quantity=50, location_id=6001,
                location_flag="Hangar", location_type="station",
                parent_location_id=6001, is_blueprint_copy=False,
                is_singleton=False,
            ),
            # The office: marker + loose stock in two divisions + a
            # container with contents (the container's own row sits in
            # division 1 — its contents subtract from THAT division's
            # loose bucket, per issue #225's nesting rule).
            Asset(
                owner_type=OWNER_CORPORATION, owner_id=98000001, item_id=9000,
                type_id=27, quantity=1, location_id=8000,
                location_flag="OfficeFolder", location_type="item",
                parent_location_id=8000, is_blueprint_copy=False,
                is_singleton=True,
            ),
            Asset(
                owner_type=OWNER_CORPORATION, owner_id=98000001, item_id=9001,
                type_id=34, quantity=300, location_id=8000,
                location_flag="CorpSAG1", location_type="item",
                parent_location_id=8000, is_blueprint_copy=False,
                is_singleton=False,
            ),
            Asset(
                owner_type=OWNER_CORPORATION, owner_id=98000001, item_id=9002,
                type_id=34, quantity=40, location_id=8000,
                location_flag="CorpSAG2", location_type="item",
                parent_location_id=8000, is_blueprint_copy=False,
                is_singleton=False,
            ),
            Asset(
                owner_type=OWNER_CORPORATION, owner_id=98000001, item_id=9005,
                type_id=24, quantity=1, location_id=8000,
                location_flag="CorpSAG1", location_type="item",
                parent_location_id=8000, is_blueprint_copy=False,
                is_singleton=True,
            ),
            Asset(
                owner_type=OWNER_CORPORATION, owner_id=98000001, item_id=9006,
                type_id=34, quantity=200, location_id=9005,
                location_flag="None", location_type="item",
                parent_location_id=8000, is_blueprint_copy=False,
                is_singleton=False,
            ),
        ]
    )
    await catalog_db.commit()

    sources = {
        source.ref: source
        for source in await material_source_stock(
            catalog_db, [34, 16672],
            corporation_id=98000001, participant_ids=[1234],
        )
    }
    # Division 1: its 300 loose (the container's 200 contents never
    # enter the loose buckets — excluded at the source); division 2:
    # 40 loose; the office whole: the divisions summed. The container
    # carries its division.
    assert sources["division:8000:1"].quantities == {34: 300}
    assert sources["division:8000:2"].quantities == {34: 40}
    assert sources["office:8000"].quantities == {34: 340}
    assert sources["container:9005"].quantities == {34: 200}
    assert sources["container:9005"].container_type_id == 24
    assert sources["container:9005"].division == 1
    assert sources["hangar:1234:60003743"].quantities == {34: 100}
    assert sources["hangar:1234:6001"].quantities == {34: 50}
    # ALL seven divisions list, empty ones included — the
    # no-enumeration-filtering rule (the owner's 2026-12-08 review
    # call: relevance is never inferred from what a source currently
    # holds).
    assert [sources[f"division:8000:{n}"].quantities for n in range(3, 8)] == [{}] * 5
    assert set(sources) == {
        "office:8000",
        *(f"division:8000:{n}" for n in range(1, 8)),
        "container:9005",
        "hangar:1234:60003743",
        "hangar:1234:6001",
    }


async def test_select_material_sources_office_subsumes_divisions(catalog_db):
    """The selection rule (issue #225): an office ref counts the whole
    office and SUBSUMES its divisions — selecting both never
    double-counts; refs the read doesn't know are ignored."""
    from app.industry import select_material_sources

    sources = [
        MaterialSource(
            kind="office", ref="office:8000", character_id=None,
            location_id=8000, quantities={34: 140},
        ),
        MaterialSource(
            kind="division", ref="division:8000:1", character_id=None,
            location_id=8000, division=1, quantities={34: 100},
        ),
        MaterialSource(
            kind="division", ref="division:8000:2", character_id=None,
            location_id=8000, division=2, quantities={34: 40},
        ),
        MaterialSource(
            kind="container", ref="container:9005", character_id=None,
            location_id=8000, container_item_id=9005, division=1,
            quantities={34: 200},
        ),
    ]
    # The office subsumes its divisions; the container still counts
    # beside it (disjoint buckets).
    counted = select_material_sources(sources, [
        "office:8000", "division:8000:1", "division:8000:2", "container:9005",
    ])
    assert [source.ref for source in counted] == ["office:8000", "container:9005"]
    # Divisions alone count individually.
    counted = select_material_sources(sources, ["division:8000:2"])
    assert [source.ref for source in counted] == ["division:8000:2"]
    # Unknown refs are ignored — an unselected location is absent.
    assert select_material_sources(sources, ["office:9999"]) == []
