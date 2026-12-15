"""The SDE-over-HTTP table adapters (#294): sde.evetech.net's JSON
records reshaped into the sde_* mirror's rows.

CCP's SDE-over-HTTP API (sde.evetech.net, announced 2026-11-19)
replaces the fuzzwork SQLite dump the import mirrored verbatim. The
new source speaks JSON Lines per table — camelCase fields, localized
name dicts, and (the big one) `blueprints` rows nesting whole
activities: materials, products with inline probabilities, skills,
times, and maxProductionLimit in one record.

The MIRROR's serving contract is unchanged: the app's queries keep
reading the same sde_* tables and columns (the fuzzwork column names —
typeID, materialTypeID, `security`, and the rest), so this module is
the reshape layer that makes the new source feed them untouched. Each
adapter takes one parsed record and yields rows keyed by mirror table;
app/sde.py's import (the pipeline slice) streams the jsonl, runs every
record through its adapter, and swaps the mirror tables in.

Shapes below are live-probed (2026-12-15, release 20261215T110706Z)
and pinned by the fixture tests beside them:

- `name` is a LOCALIZED dict on every named table — the mirror stores
  the `en` string (the app renders one language).
- `types` rows carry `metaGroupID` directly, so invMetaTypes (the old
  variant table) DERIVES from the types stream: one row per type that
  has a meta group, parentTypeID NULL (nothing reads it — the app
  joins on typeID for the product's metaGroup). Live-verified the
  derivation reproduces the old table's 14,212 rows exactly.
- `blueprints` activities nest per activity; activity KEYS map to the
  activity ids the app's queries filter on. `reaction` maps to 11 —
  the legacy industry-tables quirk the old dump carried (ramActivities
  names Reactions 9, but the industry* tables' reaction rows have
  always been 11, and the app's SDE_ACTIVITY_KEYS pins 11) — the
  serving contract keeps the id the queries know.
- `typeDogma` has ONE `value` field (int or float); the mirror's
  valueInt/valueFloat pair splits on the JSON type (the app's reads
  coalesce).
- `mapStargates` rows carry solarSystemID + destination.solarSystemID
  but no region/constellation; the jumps adapter fills those from the
  mapSolarSystems stream (the import threads it through as the
  `system_regions` context), degrading to NULL for an unknown system
  — the app's BFS reads only the system ids.
- mapSolarSystems' `securityStatus` becomes the mirror's `security`
  (the facilities autocomplete reads that column name).
- Missing optional fields (marketGroupID on market types, `en` on a
  name dict) read as NULL, never KeyError — the record schema varies
  by row.
- `npcCorporations` feeds only the store list (#358): the corporation
  key plus `lpOfferTables` as compact JSON text ("[]" on non-store
  corps) — the LP offers sync iterates it against ESI's public
  loyalty-store route.
"""

import json
from collections.abc import Iterable, Mapping

# The source tables the mirror consumes, in import order (the systems
# map mapStargates needs is built while mapSolarSystems streams, so it
# goes first; the rest are order-independent). The manifest's
# per-table sha256 `version` keys the import's change detection
# (#294): unchanged sources skip download entirely — map data rarely
# changes, where the old pipeline re-fetched a 141 MiB monolith.
SOURCE_TABLES: tuple[str, ...] = (
    "mapSolarSystems",
    "mapStargates",
    "types",
    "groups",
    "categories",
    "marketGroups",
    "metaGroups",
    "typeMaterials",
    "typeDogma",
    "industryActivities",
    "blueprints",
    # The store-corporation slice (#358): npcCorporations'
    # lpOfferTables lists the loyalty-store corporations the LP
    # offers family iterates — the SDE's own store list, replacing
    # the fuzzwork dataset's.
    "npcCorporations",
)

# Each source table's mirror targets (the tables a changed source
# forces the import to rebuild). types feeds TWO mirrors (its own and
# the derived invMetaTypes); blueprints feeds the six industry tables
# its nested activities denormalize into.
SOURCE_MIRRORS: dict[str, tuple[str, ...]] = {
    "types": ("sde_invTypes", "sde_invMetaTypes"),
    "groups": ("sde_invGroups",),
    "categories": ("sde_invCategories",),
    "marketGroups": ("sde_invMarketGroups",),
    "metaGroups": ("sde_invMetaGroups",),
    "typeMaterials": ("sde_invTypeMaterials",),
    "typeDogma": ("sde_dgmTypeAttributes",),
    "blueprints": (
        "sde_industryBlueprints",
        "sde_industryActivity",
        "sde_industryActivityMaterials",
        "sde_industryActivityProducts",
        "sde_industryActivitySkills",
        "sde_industryActivityProbabilities",
    ),
    "industryActivities": ("sde_ramActivities",),
    "mapSolarSystems": ("sde_mapSolarSystems",),
    "mapStargates": ("sde_mapSolarSystemJumps",),
    "npcCorporations": ("sde_npcCorporations",),
}

# The mirror's column contract — the names the app's queries read (the
# fuzzwork dump's vocabulary). The import creates each mirror table
# with exactly these columns; superset columns the app never reads
# stay behind (the old verbatim mirror carried them, nothing wants
# them). ORDER MATTERS: rows yield positionally against it.
MIRROR_COLUMNS: dict[str, tuple[str, ...]] = {
    "sde_invTypes": (
        "typeID", "groupID", "typeName", "marketGroupID", "volume",
        "packagedVolume", "basePrice", "published", "portionSize",
    ),
    "sde_invGroups": ("groupID", "categoryID", "groupName", "published"),
    "sde_invCategories": ("categoryID", "categoryName", "published"),
    "sde_invMarketGroups": (
        "marketGroupID", "parentGroupID", "marketGroupName",
    ),
    "sde_invMetaTypes": ("typeID", "parentTypeID", "metaGroupID"),
    "sde_invMetaGroups": ("metaGroupID", "metaGroupName"),
    "sde_invTypeMaterials": ("typeID", "materialTypeID", "quantity"),
    "sde_industryBlueprints": ("typeID", "maxProductionLimit"),
    "sde_ramActivities": ("activityID", "activityName"),
    "sde_industryActivity": ("typeID", "activityID", "time"),
    "sde_industryActivityMaterials": (
        "typeID", "activityID", "materialTypeID", "quantity",
    ),
    "sde_industryActivityProducts": (
        "typeID", "activityID", "productTypeID", "quantity",
    ),
    "sde_industryActivitySkills": ("typeID", "activityID", "skillID", "level"),
    "sde_industryActivityProbabilities": (
        "typeID", "activityID", "productTypeID", "probability",
    ),
    "sde_dgmTypeAttributes": (
        "typeID", "attributeID", "valueInt", "valueFloat",
    ),
    "sde_mapSolarSystems": (
        "solarSystemID", "regionID", "constellationID",
        "solarSystemName", "security",
    ),
    "sde_mapSolarSystemJumps": (
        "fromRegionID", "fromConstellationID", "fromSolarSystemID",
        "toSolarSystemID", "toConstellationID", "toRegionID",
    ),
    # The store list (#358): the LP offers sync reads the corporation
    # key and the offer-table ids (JSON text — non-empty exactly on
    # store corporations; the LP offer TABLE ids themselves are CCP's
    # internal grouping, preserved for the day a consumer wants them).
    "sde_npcCorporations": ("corporationID", "lpOfferTables"),
}

# Every mirror table the new source feeds (the import's table
# universe — sde_info's counts read it).
MIRROR_TABLES: tuple[str, ...] = tuple(
    sorted({mirror for mirrors in SOURCE_MIRRORS.values() for mirror in mirrors})
)

# The blueprints activity keys → the activity ids the app's queries
# filter on. `reaction` is 11 by the legacy quirk recorded in the
# module docstring (ramActivities names it 9; the industry tables —
# and every query the app runs — carry 11).
ACTIVITY_IDS: dict[str, int] = {
    "manufacturing": 1,
    "research_time": 3,
    "research_material": 4,
    "copying": 5,
    "invention": 8,
    "reaction": 11,
}


def _en(name: Mapping | None):
    """A localized name dict's `en` string — the mirror's single
    language. None for a missing dict or a missing key (the schema
    varies by row; a NULL name reads as pathless, never errors)."""
    if not isinstance(name, Mapping):
        return None
    return name.get("en")


def _published(value) -> int:
    """The source's boolean published flag as the 0/1 the app's SQL
    compares against (`WHERE published = 1`)."""
    return 1 if value else 0


def types_rows(record: Mapping) -> dict[str, list[tuple]]:
    """One `types` record → invTypes row + its DERIVED invMetaTypes
    row (the old variant table, subsumed by the type's own
    metaGroupID — parentTypeID reads NULL; nothing consumes it)."""
    inv_types = (
        record.get("typeID"),
        record.get("groupID"),
        _en(record.get("name")),
        record.get("marketGroupID"),
        record.get("volume"),
        record.get("packagedVolume"),
        record.get("basePrice"),
        _published(record.get("published")),
        record.get("portionSize"),
    )
    meta_group = record.get("metaGroupID")
    return {
        "sde_invTypes": [inv_types],
        "sde_invMetaTypes": (
            [(record["typeID"], None, meta_group)] if meta_group is not None else []
        ),
    }


def groups_rows(record: Mapping) -> dict[str, list[tuple]]:
    return {
        "sde_invGroups": [
            (
                record.get("groupID"),
                record.get("categoryID"),
                _en(record.get("name")),
                _published(record.get("published")),
            )
        ],
    }


def categories_rows(record: Mapping) -> dict[str, list[tuple]]:
    return {
        "sde_invCategories": [
            (
                record.get("categoryID"),
                _en(record.get("name")),
                _published(record.get("published")),
            )
        ],
    }


def market_groups_rows(record: Mapping) -> dict[str, list[tuple]]:
    return {
        "sde_invMarketGroups": [
            (
                record.get("marketGroupID"),
                record.get("parentGroupID"),
                _en(record.get("name")),
            )
        ],
    }


def meta_groups_rows(record: Mapping) -> dict[str, list[tuple]]:
    return {
        "sde_invMetaGroups": [
            (record.get("metaGroupID"), _en(record.get("name")))
        ],
    }


def type_materials_rows(record: Mapping) -> dict[str, list[tuple]]:
    """typeMaterials nests each type's yields under `materials` — one
    flat (typeID, materialTypeID, quantity) row each."""
    type_id = record.get("typeID")
    return {
        "sde_invTypeMaterials": [
            (type_id, row.get("materialTypeID"), row.get("quantity"))
            for row in record.get("materials", ())
            if isinstance(row, Mapping)
        ],
    }


def type_dogma_rows(record: Mapping) -> dict[str, list[tuple]]:
    """typeDogma's single `value` splits on its JSON type: ints land
    in valueInt, floats in valueFloat — the app's reads coalesce the
    pair, so either side answers."""
    type_id = record.get("typeID")
    rows: list[tuple] = []
    for row in record.get("dogmaAttributes", ()):
        if not isinstance(row, Mapping):
            continue
        value = row.get("value")
        rows.append(
            (
                type_id,
                row.get("attributeID"),
                value if isinstance(value, int) and not isinstance(value, bool)
                else None,
                value if isinstance(value, float) else None,
            )
        )
    return {"sde_dgmTypeAttributes": rows}


def industry_activities_rows(record: Mapping) -> dict[str, list[tuple]]:
    """The activity reference table (the old ramActivities' name
    column: the ids here are the REFERENCE side — Reactions reads 9 —
    and stay untouched by the industry tables' legacy-11 quirk, which
    lives in ACTIVITY_IDS where the blueprint rows map)."""
    return {
        "sde_ramActivities": [
            (record.get("activityID"), record.get("name"))
        ],
    }


def blueprints_rows(record: Mapping) -> dict[str, list[tuple]]:
    """The denormalizer (the migration's big reshape): one `blueprints`
    record — activities nested whole, products with inline
    probabilities — flattened into the six industry mirror tables the
    app's queries already join on. Row-per-activity tables emit one row
    per activity the record carries; per-activity children emit one row
    per entry; a product's probability lands in BOTH the products and
    the probabilities tables (the old pair's shape)."""
    type_id = record.get("blueprintTypeID")
    header: list[tuple] = [(type_id, record.get("maxProductionLimit"))]
    times: list[tuple] = []
    materials: list[tuple] = []
    products: list[tuple] = []
    skills: list[tuple] = []
    probabilities: list[tuple] = []
    for key, activity in (record.get("activities") or {}).items():
        if not isinstance(activity, Mapping):
            continue
        activity_id = ACTIVITY_IDS.get(key)
        if activity_id is None:
            continue  # an unknown activity key never breaks the import
        if activity.get("time") is not None:
            times.append((type_id, activity_id, activity["time"]))
        for row in activity.get("materials", ()):
            if isinstance(row, Mapping):
                materials.append(
                    (type_id, activity_id, row.get("typeID"), row.get("quantity"))
                )
        for row in activity.get("products", ()):
            if not isinstance(row, Mapping):
                continue
            products.append(
                (type_id, activity_id, row.get("typeID"), row.get("quantity"))
            )
            if row.get("probability") is not None:
                probabilities.append(
                    (type_id, activity_id, row.get("typeID"), row["probability"])
                )
        for row in activity.get("skills", ()):
            if isinstance(row, Mapping):
                skills.append(
                    (type_id, activity_id, row.get("typeID"), row.get("level"))
                )
    return {
        "sde_industryBlueprints": header,
        "sde_industryActivity": times,
        "sde_industryActivityMaterials": materials,
        "sde_industryActivityProducts": products,
        "sde_industryActivitySkills": skills,
        "sde_industryActivityProbabilities": probabilities,
    }


def map_solar_systems_rows(record: Mapping) -> dict[str, list[tuple]]:
    """mapSolarSystems → the mirror row; `securityStatus` becomes the
    `security` column the facilities autocomplete reads."""
    return {
        "sde_mapSolarSystems": [
            (
                record.get("solarSystemID"),
                record.get("regionID"),
                record.get("constellationID"),
                _en(record.get("name")),
                record.get("securityStatus"),
            )
        ],
    }


def map_stargates_rows(
    record: Mapping, *, system_regions: Mapping[int, tuple[int, int]] | None = None
) -> dict[str, list[tuple]]:
    """mapStargates → the system→system edge table: each stargate is
    one directed jump (its own system → the destination's), both
    directions present because every side owns its gate — the live
    counts match the old table's 13,982 rows exactly. Region and
    constellation ids — which stargate rows don't carry — fill from
    the mapSolarSystems stream (the import threads it through); an
    unknown system degrades to NULLs (the app's BFS reads only the
    system ids)."""
    from_id = record.get("solarSystemID")
    destination = record.get("destination") or {}
    to_id = destination.get("solarSystemID")
    regions = system_regions or {}
    from_region, from_constellation = regions.get(from_id, (None, None))
    to_region, to_constellation = regions.get(to_id, (None, None))
    return {
        "sde_mapSolarSystemJumps": [
            (
                from_region,
                from_constellation,
                from_id,
                to_id,
                to_constellation,
                to_region,
            )
        ],
    }


def system_region_map(record: Mapping) -> tuple[int, tuple[int, int]]:
    """One mapSolarSystems record's (solarSystemID → (regionID,
    constellationID)) entry — the context map_stargates_rows fills
    from, built while the systems stream (the import keeps the whole
    ~8.5k-entry map in memory; the jumps fill needs random access)."""
    return (
        record["solarSystemID"],
        (record.get("regionID"), record.get("constellationID")),
    )


def npc_corporations_rows(record: Mapping) -> dict[str, list[tuple]]:
    """npcCorporations → the store-corporation slice (#358): the
    corporation key and its LP offer-table ids as compact JSON text —
    "[]" on a non-store corporation (the field is absent there),
    never NULL, so the sync's emptiness filter is a plain
    string compare away and the list survives for future consumers."""
    return {
        "sde_npcCorporations": [
            (
                record.get("corporationID"),
                json.dumps(
                    sorted(record.get("lpOfferTables") or []),
                    separators=(",", ":"),
                ),
            )
        ],
    }


ADAPTERS = {
    "types": types_rows,
    "groups": groups_rows,
    "categories": categories_rows,
    "marketGroups": market_groups_rows,
    "metaGroups": meta_groups_rows,
    "typeMaterials": type_materials_rows,
    "typeDogma": type_dogma_rows,
    "industryActivities": industry_activities_rows,
    "blueprints": blueprints_rows,
    "mapSolarSystems": map_solar_systems_rows,
    "mapStargates": map_stargates_rows,
    "npcCorporations": npc_corporations_rows,
}


def adapt_record(
    source_table: str,
    record: Mapping,
    *,
    system_regions: Mapping[int, tuple[int, int]] | None = None,
) -> dict[str, list[tuple]]:
    """One parsed source record → rows keyed by mirror table, through
    the table's adapter. The mapStargates adapter alone takes the
    systems context; every other adapter ignores it."""
    adapter = ADAPTERS[source_table]
    if source_table == "mapStargates":
        return adapter(record, system_regions=system_regions)
    return adapter(record)


def adapt_lines(
    source_table: str,
    lines: Iterable[str],
    *,
    system_regions: Mapping[int, tuple[int, int]] | None = None,
) -> "dict[str, list[tuple]]":
    """A convenience over adapt_record for whole jsonl contents (the
    fixture tests' shape); the import streams line-by-line itself and
    calls adapt_record directly so a 3 MB table never loads whole."""
    rows: dict[str, list[tuple]] = {
        mirror: [] for mirror in SOURCE_MIRRORS[source_table]
    }
    for line in lines:
        line = line.strip()
        if not line:
            continue
        for mirror, table_rows in adapt_record(
            source_table, json.loads(line), system_regions=system_regions
        ).items():
            rows.setdefault(mirror, []).extend(table_rows)
    return rows
