"""The SDE-over-HTTP source fixture (#294): a manifest and per-table
JSON Lines served over mocked HTTP — the live-probed record shapes at
fixture scale (two or three records a table; the adapters' fidelity
tests live in tests/test_sde_rows.py), with per-table versions the
change-detection tests vary. The pipeline tests (test_sde_import,
test_sde_admin) serve this over respx: the same path the background
loop, the CLI, and the admin buttons take."""

import json

from app.sde_rows import SOURCE_TABLES

BASE_URL = "https://sde.test/tranquility"
RELEASE = "20261215T110706Z"
BUILD_NUMBER = 3844434


def _name(en):
    return {"de": en, "en": en, "fr": en}


RECORDS = {
    "mapSolarSystems": [
        {
            "solarSystemID": 30000001,
            "constellationID": 20000001,
            "name": _name("Tanoo"),
            "regionID": 10000001,
            "securityStatus": 0.858324,
        },
        {
            "solarSystemID": 30000777,
            "constellationID": 20000002,
            "name": _name("Camal"),
            "regionID": 10000002,
            "securityStatus": 0.4,
        },
        {
            "solarSystemID": 30000778,
            "constellationID": 20000003,
            "name": _name("Tori"),
            "regionID": 10000002,
            "securityStatus": -0.1,
        },
    ],
    "mapStargates": [
        {
            "stargateID": 50000001,
            "destination": {"solarSystemID": 30000778, "stargateID": 50000482},
            "solarSystemID": 30000777,
            "typeID": 29633,
        },
    ],
    "types": [
        {
            "typeID": 644,
            "basePrice": 153900000,
            "groupID": 27,
            "marketGroupID": 78,
            "metaGroupID": 1,
            "name": _name("Typhoon"),
            "packagedVolume": 50000,
            "portionSize": 1,
            "published": True,
            "volume": 414000,
        },
        {
            "typeID": 34,
            "basePrice": 2,
            "groupID": 18,
            "name": _name("Tritanium"),
            "packagedVolume": 0.01,
            "portionSize": 1,
            "published": True,
            "volume": 0.01,
        },
        {
            "typeID": 2865,
            "groupID": 55,
            "metaGroupID": 2,
            "name": _name("1200mm Artillery Cannon II"),
            "published": True,
            "volume": 20,
        },
    ],
    "groups": [
        {"categoryID": 6, "groupID": 27, "name": _name("Battleship"), "published": True},
    ],
    "categories": [
        {"categoryID": 6, "name": _name("Ship"), "published": True},
    ],
    "marketGroups": [
        {"marketGroupID": 2, "hasTypes": False, "name": _name("Blueprints & Reactions")},
        {
            "marketGroupID": 204,
            "hasTypes": False,
            "name": _name("Ships"),
            "parentGroupID": 2,
        },
    ],
    "metaGroups": [
        {"metaGroupID": 1, "name": _name("Tech I")},
    ],
    "typeMaterials": [
        {
            "typeID": 18,
            "materials": [
                {"materialTypeID": 34, "quantity": 175},
                {"materialTypeID": 36, "quantity": 70},
            ],
        },
    ],
    "typeDogma": [
        {
            "typeID": 18,
            "dogmaAttributes": [
                {"attributeID": 182, "value": 3386},
                {"attributeID": 1980, "value": 0.5},
            ],
        },
    ],
    "industryActivities": [
        {
            "activityID": 1,
            "description": "Manufacturing of things",
            "name": "Manufacturing",
        },
        {"activityID": 9, "description": "Combining materials", "name": "Reactions"},
    ],
    "blueprints": [
        {
            "blueprintTypeID": 683,
            "activities": {
                "copying": {"time": 4800},
                "invention": {
                    "materials": [{"quantity": 2, "typeID": 20416}],
                    "products": [
                        {"probability": 0.3, "quantity": 1, "typeID": 39581}
                    ],
                    "skills": [{"level": 1, "typeID": 11442}],
                    "time": 63900,
                },
                "manufacturing": {
                    "materials": [{"quantity": 24000, "typeID": 34}],
                    "products": [{"quantity": 1, "typeID": 582}],
                    "skills": [{"level": 1, "typeID": 3380}],
                    "time": 6000,
                },
            },
            "maxProductionLimit": 30,
        },
        {
            # A reaction blueprint: the legacy-11 activity mapping
            # (the reference table names Reactions 9; the industry
            # tables — and the app's queries — carry 11).
            "blueprintTypeID": 100,
            "activities": {
                "reaction": {
                    "materials": [{"quantity": 100, "typeID": 16672}],
                    "products": [{"quantity": 1, "typeID": 16676}],
                    "time": 600,
                },
            },
            "maxProductionLimit": 1,
        },
    ],
    # The store-corporation slice (#358): lpOfferTables non-empty
    # exactly on store corporations — the LP offers sync's store
    # list. The live-probed shape (CBD Corporation carries
    # [6, 9, 58, 62]; non-store corps omit the field entirely).
    "npcCorporations": [
        {
            "corporationID": 1000002,
            "lpOfferTables": [6, 9, 58, 62],
            "name": _name("CBD Corporation"),
        },
        {"corporationID": 1000001, "name": _name("Doomheim")},
    ],
}


def jsonl_text(table: str, records=None) -> str:
    """The table's records as JSON Lines text."""
    rows = RECORDS[table] if records is None else records
    return "".join(json.dumps(record) + "\n" for record in rows)


def manifest(versions: dict[str, str] | None = None) -> dict:
    """The `/latest/` manifest: every consumed table pinned to the
    release with its own sha256-shaped version (`v1-<table>` unless
    overridden — the change-detection tests vary one at a time)."""
    return {
        "release": RELEASE,
        "buildNumber": BUILD_NUMBER,
        "releaseDate": "2026-12-15T11:07:06Z",
        "tables": {
            table: {
                "version": (versions or {}).get(table, f"v1-{table}"),
                "jsonl": {"url": f"{BASE_URL}/{RELEASE}/{table}.jsonl"},
            }
            for table in SOURCE_TABLES
        },
    }


def serve(manifest: dict, *, contents: dict[str, str] | None = None) -> dict:
    """respx routes: the manifest at `{base}/latest/` and every table's
    jsonl stream. Returns the routes — call counts and re-`respond`s
    read on them (the skip-download assertions)."""
    import respx

    routes = {
        "manifest": respx.get(f"{BASE_URL}/latest/").respond(json=manifest)
    }
    for table in SOURCE_TABLES:
        routes[table] = respx.get(
            f"{BASE_URL}/{RELEASE}/{table}.jsonl"
        ).respond(text=(contents or {}).get(table, jsonl_text(table)))
    return routes
