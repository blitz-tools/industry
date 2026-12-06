"""The blueprints pages' mirror-fixture slice (2026-12-06): the facet
pass reads sde_invTypes/invGroups/invMarketGroups/invMetaTypes and the
activity-products table raw, so every fixture exercising those pages
needs the tables. This module is the shared DDL plus the standard
seeded world — the character/corp fixtures' Typhoon/Panther blueprint
types with real market paths (root > Ships > Battleships > Minmatar)
and the Panther's product carrying metaGroup 2 (Tech II), matching the
live-probed shapes the classification rules were built on."""

from sqlalchemy import text

# Only the columns the app's queries touch — the verbatim mirror
# carries more, but the fixture slice serves the reads, not the dump.
MIRROR_DDL = (
    "CREATE TABLE sde_invTypes (typeID INTEGER PRIMARY KEY, groupID INTEGER,"
    " typeName TEXT, marketGroupID INTEGER)",
    "CREATE TABLE sde_invGroups (groupID INTEGER PRIMARY KEY, categoryID"
    " INTEGER, groupName TEXT)",
    "CREATE TABLE sde_invMarketGroups (marketGroupID INTEGER PRIMARY KEY,"
    " parentGroupID INTEGER, marketGroupName TEXT)",
    "CREATE TABLE sde_invMetaTypes (typeID INTEGER, parentTypeID INTEGER,"
    " metaGroupID INTEGER)",
    "CREATE TABLE sde_industryActivityProducts (typeID INTEGER, activityID"
    " INTEGER, productTypeID INTEGER, quantity INTEGER)",
)

# The standard world: the ships market chain plus the two fixture
# blueprint types on it (Typhoon = plain T1; Panther = Tech II through
# its product's meta row).
MIRROR_ROWS = {
    "sde_invGroups": [
        (100, 9, "Battleship Blueprint"),
        (101, 9, "Black Ops Blueprint"),
    ],
    "sde_invMarketGroups": [
        (2, None, "Blueprints & Reactions"),
        (204, 2, "Ships"),
        (207, 204, "Battleships"),
        (278, 207, "Minmatar"),
    ],
    "sde_invTypes": [
        (999, 100, "Typhoon Blueprint", 278),
        (998, 101, "Panther Blueprint", 278),
    ],
    "sde_invMetaTypes": [
        (22440, 644, 2),  # the Panther product: Tech II
    ],
    "sde_industryActivityProducts": [
        (999, 1, 644, 1),  # Typhoon Blueprint builds the Typhoon
        (998, 1, 22440, 1),  # Panther Blueprint builds the Panther
    ],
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
