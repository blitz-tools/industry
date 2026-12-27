"""The mirror-fixture slice: the DDL and standard world every fixture
needs for reads that touch the sde_* raw tables. Two consumers so far —
the blueprints pages' facet pass (2026-12-06: invTypes/invGroups/
invMarketGroups/invMetaTypes and the activity-products table, the
character/corp fixtures' Typhoon/Panther blueprint types with real
market paths, root > Ships > Battleships > Minmatar) and #188's ore
catalog (2026-12-09: the reprocessing-yield and dogma tables plus a
compressed-ore world — every row a live-probed shape, the golden values
recorded on the issue: compressed Veldspar 400 Tritanium per portion,
Spodumain and Mercoxit exactly as the prior-art constants have them)."""

from sqlalchemy import text

# Only the columns the app's queries touch — the verbatim mirror
# carries more, but the fixture slice serves the reads, not the dump.
MIRROR_DDL = (
    "CREATE TABLE sde_invTypes (typeID INTEGER PRIMARY KEY, groupID INTEGER,"
    " typeName TEXT, marketGroupID INTEGER, volume REAL, published INTEGER)",
    "CREATE TABLE sde_invGroups (groupID INTEGER PRIMARY KEY, categoryID"
    " INTEGER, groupName TEXT)",
    "CREATE TABLE sde_invCategories (categoryID INTEGER PRIMARY KEY,"
    " categoryName TEXT)",
    "CREATE TABLE sde_invMarketGroups (marketGroupID INTEGER PRIMARY KEY,"
    " parentGroupID INTEGER, marketGroupName TEXT)",
    "CREATE TABLE sde_invMetaTypes (typeID INTEGER, parentTypeID INTEGER,"
    " metaGroupID INTEGER)",
    "CREATE TABLE sde_invTypeMaterials (typeID INTEGER, materialTypeID"
    " INTEGER, quantity INTEGER)",
    "CREATE TABLE sde_dgmTypeAttributes (typeID INTEGER, attributeID"
    " INTEGER, valueInt INTEGER, valueFloat REAL)",
    "CREATE TABLE sde_industryActivityProducts (typeID INTEGER, activityID"
    " INTEGER, productTypeID INTEGER, quantity INTEGER)",
    "CREATE TABLE sde_industryActivitySkills (typeID INTEGER, activityID"
    " INTEGER, skillID INTEGER, level INTEGER)",
    # The margins engine's reads (#187's price companion reaches them
    # through build_chain_catalog): the standard world's blueprints
    # carry their production limits and EMPTY material bills — the
    # companion runs the real read and degrades honestly (no book, no
    # ask, no bill: the chip keeps its absence, never a guess).
    "CREATE TABLE sde_industryBlueprints (typeID INTEGER,"
    " maxProductionLimit INTEGER)",
    "CREATE TABLE sde_industryActivityMaterials (typeID INTEGER, activityID"
    " INTEGER, materialTypeID INTEGER, quantity INTEGER)",
    "CREATE TABLE sde_industryActivity (typeID INTEGER, activityID INTEGER,"
    " time INTEGER)",
    "CREATE TABLE sde_industryActivityProbabilities (typeID INTEGER,"
    " productTypeID INTEGER, probability REAL)",
)

# The standard world: the ships market chain plus the two fixture
# blueprint types on it (Typhoon = plain T1; Panther = Tech II through
# its product's meta row), and the ore world the #188 catalog reads —
# raw and compressed Veldspar sharing a group, a grade variant with its
# own yields, the Spodumain/Mercoxit goldens, an ice type whose yields
# are fuel and isotopes (the self-exclusion pin), a moon ore whose
# mineral rows keep it a candidate, and the prefix/category edge rows
# (legacy Batch Compressed on the Asteroid category; the ice-compression
# blueprint whose name matches the pattern from the wrong category).
MIRROR_ROWS = {
    "sde_invCategories": [
        (9, "Blueprint"),
        (25, "Asteroid"),
    ],
    "sde_invGroups": [
        (100, 9, "Battleship Blueprint"),
        (101, 9, "Black Ops Blueprint"),
        (462, 25, "Veldspar"),
        (461, 25, "Spodumain"),
        (468, 25, "Mercoxit"),
        (465, 25, "Ice"),
        (450, 25, "Arkonor"),
        (1884, 25, "Ubiquitous Moon Asteroids"),
        (890, 9, "Ice Compression Blueprints"),
    ],
    "sde_invMarketGroups": [
        (2, None, "Blueprints & Reactions"),
        (204, 2, "Ships"),
        (207, 204, "Battleships"),
        (278, 207, "Minmatar"),
    ],
    "sde_invTypes": [
        (999, 100, "Typhoon Blueprint", 278, 0.01, 1),
        (998, 101, "Panther Blueprint", 278, 0.01, 1),
        (1230, 462, "Veldspar", None, 0.1, 1),
        (62516, 462, "Compressed Veldspar", None, 0.001, 1),
        (62517, 462, "Compressed Veldspar II-Grade", None, 0.001, 1),
        (62572, 461, "Compressed Spodumain", None, 0.16, 1),
        (62586, 468, "Compressed Mercoxit", None, 0.4, 1),
        # Compressed Blue Ice: an Asteroid-category ore whose
        # reprocessing output is fuel and isotopes, never minerals.
        (28433, 465, "Compressed Blue Ice", None, 100.0, 1),
        # Compressed Coesite: moon ore — mineral rows keep it in the
        # catalog; the Silicates row is not a mineral and drops.
        (62457, 1884, "Compressed Coesite", None, 0.1, 1),
        # Legacy Batch Compressed: published Asteroid ore with mineral
        # yields — only the name prefix keeps it out.
        (28367, 450, "Batch Compressed Arkonor", None, 8.8, 1),
        # The ice-compression blueprint: matches "Compressed %" from the
        # wrong (unpublished, Blueprint) side.
        (28494, 890, "Compressed Blue Ice Blueprint", None, 0.01, 0),
    ],
    "sde_invMetaTypes": [
        (22440, 644, 2),  # the Panther product: Tech II
    ],
    "sde_invTypeMaterials": [
        # Raw and compressed Veldspar share a portion basis — 400
        # Tritanium per 100 units either way; the II-Grade variant
        # carries its own, richer row.
        (1230, 34, 400),
        (62516, 34, 400),
        (62517, 34, 420),
        # The Spodumain and Mercoxit goldens.
        (62572, 34, 48000),
        (62572, 37, 1000),
        (62572, 38, 160),
        (62572, 39, 80),
        (62572, 40, 40),
        (62586, 11399, 140),
        # Ice: fuel and isotopes — the whole self-exclusion pin.
        (28433, 16272, 69),  # Heavy Water
        (28433, 16273, 35),  # Liquid Ozone
        (28433, 16275, 1),  # Strontium Clathrates
        (28433, 17887, 414),  # Oxygen Isotopes
        # Moon ore: minerals stay, Silicates (16636) is filtered out.
        (62457, 35, 2000),
        (62457, 36, 400),
        (62457, 16636, 65),
        # Batch Compressed Arkonor: real mineral rows, so only the
        # prefix excludes it.
        (28367, 35, 3200),
        (28367, 36, 1200),
        (28367, 40, 120),
    ],
    "sde_dgmTypeAttributes": [
        # Attribute 790 (reprocessingSkillType) — live rows ride the
        # valueFloat side; the II-Grade row pins the valueInt side of
        # the coalesce.
        (1230, 790, None, 60377.0),  # Simple Ore Processing
        (62516, 790, None, 60377.0),
        (62517, 790, 60377, None),
        (62572, 790, None, 60380.0),  # Complex Ore Processing
        (62586, 790, None, 12189.0),  # Mercoxit Ore Processing
        (28433, 790, None, 18025.0),  # Ice Processing
        (62457, 790, None, 46152.0),  # Ubiquitous Moon Ore Processing
    ],
    "sde_industryActivityProducts": [
        (999, 1, 644, 1),  # Typhoon Blueprint builds the Typhoon
        (998, 1, 22440, 1),  # Panther Blueprint builds the Panther
    ],
    "sde_industryBlueprints": [
        (999, 10),
        (998, 10),
    ],
    "sde_industryActivitySkills": [],
    "sde_industryActivityMaterials": [],
    "sde_industryActivity": [],
    "sde_industryActivityProbabilities": [],
}


async def seed_blueprint_mirror(db, *, extra_rows: dict | None = None) -> None:
    """Create the mirror slice and seed the standard world (plus any
    `extra_rows` keyed by table name, appended after the standard rows
    — the filter tests' richer types ride on the same world)."""
    for ddl in MIRROR_DDL:
        await db.execute(text(ddl))
    rows = {table: list(values) for table, values in MIRROR_ROWS.items()}
    for table, values in (extra_rows or {}).items():
        rows.setdefault(table, []).extend(values)
    for table, values in rows.items():
        if not values:
            continue
        marks = ", ".join(f":c{i}" for i in range(len(values[0])))
        await db.execute(
            text(f"INSERT INTO {table} VALUES ({marks})"),
            [{f"c{i}": value for i, value in enumerate(row)} for row in values],
        )
