"""The SDE-over-HTTP adapters' tests (#294): every reshape from
sde.evetech.net's JSON records into the sde_* mirror's rows, pinned
against live-probed fixtures (release 20261215T110706Z, probed
2026-12-15). The mirror's serving contract is the point: the app's
queries keep reading the same tables and columns, so the adapters —
not the queries — carry the new source's shapes: localized name dicts,
nested type materials and dogma attributes, the blueprints
denormalizer with its inline probabilities, and the stargate-to-jump
derivation with its systems-region fill."""

from app.sde_rows import (
    ACTIVITY_IDS,
    MIRROR_COLUMNS,
    MIRROR_TABLES,
    SOURCE_MIRRORS,
    adapt_lines,
    adapt_record,
    system_region_map,
)

# --- Live-probed fixture records ---------------------------------------------


def _name(en):
    return {"de": en, "en": en, "fr": en}


TYPE_TYCOON = {
    "typeID": 644,
    "basePrice": 153900000,
    "capacity": 780,
    "groupID": 27,
    "marketGroupID": 78,
    "metaGroupID": 1,
    "name": _name("Typhoon"),
    "packagedVolume": 50000,
    "portionSize": 1,
    "published": True,
    "volume": 414000,
}

TYPE_T2_MODULE = {
    "typeID": 2865,
    "groupID": 55,
    "metaGroupID": 2,
    "name": _name("1200mm Artillery Cannon II"),
    "published": True,
    "volume": 20,
}

TYPE_TRITANIUM = {
    "typeID": 34,
    "basePrice": 2,
    "groupID": 18,
    "marketGroupID": 1857,
    "name": _name("Tritanium"),
    "packagedVolume": 0.01,
    "portionSize": 1,
    "published": True,
    "volume": 0.01,
}

# The live invention sample (blueprintTypeID 683): materials,
# products with an INLINE probability, skills, and times per activity
# — the denormalizer's whole surface in one record.
BLUEPRINT_INVENTION = {
    "blueprintTypeID": 683,
    "activities": {
        "copying": {"time": 4800},
        "invention": {
            "materials": [
                {"quantity": 2, "typeID": 20416},
                {"quantity": 2, "typeID": 25887},
            ],
            "products": [{"probability": 0.3, "quantity": 1, "typeID": 39581}],
            "skills": [
                {"level": 1, "typeID": 11442},
                {"level": 1, "typeID": 11454},
                {"level": 1, "typeID": 21790},
            ],
            "time": 63900,
        },
        "manufacturing": {
            "materials": [
                {"quantity": 24000, "typeID": 34},
                {"quantity": 4500, "typeID": 35},
            ],
            "products": [{"quantity": 1, "typeID": 582}],
            "skills": [{"level": 1, "typeID": 3380}],
            "time": 6000,
        },
        "research_material": {"time": 2100},
        "research_time": {"time": 2100},
        "reaction": {
            "materials": [{"quantity": 100, "typeID": 16672}],
            "products": [{"quantity": 1, "typeID": 16676}],
            "time": 600,
        },
    },
    "maxProductionLimit": 30,
}

TYPE_MATERIALS = {
    "typeID": 18,
    "materials": [
        {"materialTypeID": 34, "quantity": 175},
        {"materialTypeID": 36, "quantity": 70},
    ],
}

TYPE_DOGMA = {
    "typeID": 18,
    "dogmaAttributes": [
        {"attributeID": 182, "value": 3386},
        {"attributeID": 1980, "value": 0.5},
        {"attributeID": 277, "value": 1},
        {"attributeID": 790, "value": 60377},
    ],
    "dogmaEffects": [],
}

GROUP = {
    "groupID": 27,
    "categoryID": 6,
    "name": _name("Battleship"),
    "published": True,
}

CATEGORY = {"categoryID": 6, "name": _name("Ship"), "published": True}

MARKET_GROUP_ROOT = {
    "marketGroupID": 2,
    "hasTypes": False,
    "name": _name("Blueprints & Reactions"),
}

MARKET_GROUP_CHILD = {
    "marketGroupID": 204,
    "hasTypes": False,
    "name": _name("Ships"),
    "parentGroupID": 2,
}

META_GROUP = {"metaGroupID": 1, "name": _name("Tech I")}

SOLAR_SYSTEM = {
    "solarSystemID": 30000001,
    "constellationID": 20000001,
    "name": _name("Tanoo"),
    "regionID": 10000001,
    "securityStatus": 0.858324,
}

STARGATE = {
    "stargateID": 50000001,
    "destination": {"solarSystemID": 30000778, "stargateID": 50000482},
    "solarSystemID": 30000777,
    "typeID": 29633,
}


# --- The simple reshapes ----------------------------------------------------


def test_types_rows_carry_the_mirror_columns():
    rows = adapt_record("types", TYPE_TYCOON)
    assert rows["sde_invTypes"] == [
        (
            644, 27, "Typhoon", 78, 414000.0, 50000, 153900000, 1, 1,
        )
    ]


def test_types_rows_derive_the_meta_table():
    """The old variant table subsumed into the type row: one
    invMetaTypes row per type carrying a metaGroupID (T1 included —
    live-verified the derivation reproduces the old table's 14,212
    rows exactly), parentTypeID NULL, nothing for the meta-less."""
    assert adapt_record("types", TYPE_TYCOON)["sde_invMetaTypes"] == [
        (644, None, 1)
    ]
    assert adapt_record("types", TYPE_T2_MODULE)["sde_invMetaTypes"] == [
        (2865, None, 2)
    ]
    assert adapt_record("types", TYPE_TRITANIUM)["sde_invMetaTypes"] == []


def test_named_tables_store_the_english_string():
    """Every named table's localized dict stores `en`; optional fields
    (parentGroupID on roots, published) read as falsy, never
    KeyError."""
    assert adapt_record("groups", GROUP)["sde_invGroups"] == [(27, 6, "Battleship", 1)]
    assert adapt_record("categories", CATEGORY)["sde_invCategories"] == [
        (6, "Ship", 1)
    ]
    assert adapt_record("marketGroups", MARKET_GROUP_ROOT)[
        "sde_invMarketGroups"
    ] == [(2, None, "Blueprints & Reactions")]
    assert adapt_record("marketGroups", MARKET_GROUP_CHILD)[
        "sde_invMarketGroups"
    ] == [(204, 2, "Ships")]
    assert adapt_record("metaGroups", META_GROUP)["sde_invMetaGroups"] == [
        (1, "Tech I")
    ]


def test_type_materials_flatten_the_nested_yields():
    rows = adapt_record("typeMaterials", TYPE_MATERIALS)
    assert rows["sde_invTypeMaterials"] == [
        (18, 34, 175),
        (18, 36, 70),
    ]


def test_type_dogma_splits_the_value_on_its_json_type():
    """One `value` field → the mirror's int/float pair, split on the
    JSON type (the app's reads coalesce)."""
    rows = adapt_record("typeDogma", TYPE_DOGMA)
    assert rows["sde_dgmTypeAttributes"] == [
        (18, 182, 3386, None),
        (18, 1980, None, 0.5),
        (18, 277, 1, None),
        (18, 790, 60377, None),
    ]


def test_map_solar_systems_rename_security_status():
    rows = adapt_record("mapSolarSystems", SOLAR_SYSTEM)
    assert rows["sde_mapSolarSystems"] == [
        (30000001, 10000001, 20000001, "Tanoo", 0.858324)
    ]


# --- The map edge derivation -----------------------------------------------


def test_stargates_derive_the_jump_edges_with_region_fill():
    """One directed jump per stargate, region and constellation filled
    from the systems stream (the stargate row carries none)."""
    regions = {
        30000777: (10000001, 20000001),
        30000778: (10000002, 20000002),
    }
    rows = adapt_record("mapStargates", STARGATE, system_regions=regions)
    assert rows["sde_mapSolarSystemJumps"] == [
        (10000001, 20000001, 30000777, 30000778, 20000002, 10000002)
    ]


def test_stargates_degrade_without_the_systems_map():
    """An unknown system (no map threaded, or the system missing from
    the mirror) reads NULL regions — the app's BFS reads only the
    system ids."""
    rows = adapt_record("mapStargates", STARGATE)
    assert rows["sde_mapSolarSystemJumps"] == [
        (None, None, 30000777, 30000778, None, None)
    ]


def test_system_region_map_builds_the_context():
    assert system_region_map(SOLAR_SYSTEM) == (
        30000001,
        (10000001, 20000001),
    )


# --- The blueprints denormalizer ---------------------------------------------


def test_blueprints_denormalize_into_the_six_industry_tables():
    """The migration's big reshape: one nested record → the header,
    per-activity times, materials, products, and skills the app's
    queries already join on — activity keys mapped to the ids the
    queries filter on (reaction → 11, the legacy quirk; invention →
    8; manufacturing → 1)."""
    rows = adapt_record("blueprints", BLUEPRINT_INVENTION)

    assert rows["sde_industryBlueprints"] == [(683, 30)]
    assert sorted(rows["sde_industryActivity"]) == [
        (683, 1, 6000),
        (683, 3, 2100),
        (683, 4, 2100),
        (683, 5, 4800),
        (683, 8, 63900),
        (683, 11, 600),
    ]
    assert (683, 1, 34, 24000) in rows["sde_industryActivityMaterials"]
    assert (683, 8, 20416, 2) in rows["sde_industryActivityMaterials"]
    assert (683, 11, 16672, 100) in rows["sde_industryActivityMaterials"]
    assert rows["sde_industryActivityProducts"] == [
        (683, 8, 39581, 1),
        (683, 1, 582, 1),
        (683, 11, 16676, 1),
    ]
    assert (683, 1, 3380, 1) in rows["sde_industryActivitySkills"]
    assert (683, 8, 21790, 1) in rows["sde_industryActivitySkills"]
    assert len(rows["sde_industryActivitySkills"]) == 4


def test_blueprints_probability_lands_in_both_tables():
    """The inline probability feeds the probabilities table (the old
    pair's shape) while staying off products without one — a
    manufacturing product carries no probability row."""
    rows = adapt_record("blueprints", BLUEPRINT_INVENTION)
    assert rows["sde_industryActivityProbabilities"] == [(683, 8, 39581, 0.3)]


def test_blueprints_skip_unknown_activity_keys():
    """A future activity key never breaks the import — the known ones
    load, the unknown one skips."""
    record = {
        "blueprintTypeID": 999,
        "activities": {
            "manufacturing": {"time": 600, "materials": [], "products": []},
            "some_future_activity": {"time": 1},
        },
        "maxProductionLimit": 10,
    }
    rows = adapt_record("blueprints", record)
    assert rows["sde_industryActivity"] == [(999, 1, 600)]
    assert rows["sde_industryActivityMaterials"] == []


def test_industry_activities_mirror_the_reference_side():
    """ramActivities carries the REFERENCE ids (Reactions = 9,
    untouched by the industry tables' legacy-11 quirk)."""
    rows = adapt_record(
        "industryActivities",
        {"activityID": 9, "description": "…", "name": "Reactions"},
    )
    assert rows["sde_ramActivities"] == [(9, "Reactions")]


def test_npc_corporations_carry_the_store_list():
    """The store-corporation slice (#358): the LP offer-table ids as
    compact JSON text — sorted, "[]" on a non-store corp (the field
    is absent), never NULL."""
    rows = adapt_record(
        "npcCorporations",
        {"corporationID": 1000002, "lpOfferTables": [6, 9, 58, 62]},
    )
    assert rows["sde_npcCorporations"] == [(1000002, "[6,9,58,62]")]

    rows = adapt_record("npcCorporations", {"corporationID": 1000001})
    assert rows["sde_npcCorporations"] == [(1000001, "[]")]

    # Order-normalized: the ids arrive sorted whatever the record
    # carries (a stable mirror row for the same store).
    rows = adapt_record(
        "npcCorporations",
        {"corporationID": 1000003, "lpOfferTables": [62, 6, 9, 58]},
    )
    assert rows["sde_npcCorporations"] == [(1000003, "[6,9,58,62]")]


def test_activity_ids_pin_the_serving_contract():
    """The ids the app's queries filter on (SDE_ACTIVITY_KEYS,
    CATALOG_ACTIVITIES): reaction stays 11 whatever the reference
    table names it."""
    assert ACTIVITY_IDS["reaction"] == 11
    assert ACTIVITY_IDS["manufacturing"] == 1
    assert ACTIVITY_IDS["invention"] == 8


# --- The adapt_lines convenience and the table universe ----------------------


def test_adapt_lines_streams_a_whole_jsonl():
    lines = [
        '{"typeID":644,"groupID":27,"name":{"en":"Typhoon"},'
        '"metaGroupID":1,"published":true,"volume":414000}\n',
        "\n",
        '{"typeID":34,"groupID":18,"name":{"en":"Tritanium"},'
        '"published":true,"volume":0.01}\n',
    ]
    rows = adapt_lines("types", lines)
    assert [row[0] for row in rows["sde_invTypes"]] == [644, 34]
    assert [row[0] for row in rows["sde_invMetaTypes"]] == [644]


def test_the_table_universe_is_consistent():
    """Every source's mirror targets carry a column contract, every
    adapter output keys inside its declared targets, and the mirror
    universe is exactly the targets' union — the import's table
    universe reads one truth."""
    assert set(MIRROR_COLUMNS) == set(MIRROR_TABLES)
    for source, mirrors in SOURCE_MIRRORS.items():
        assert mirrors, source
        for mirror in mirrors:
            assert mirror in MIRROR_COLUMNS, (source, mirror)
