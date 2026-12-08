"""Location-path resolver tests (the plan-display design session,
2026-12-08): the full-depth place strings — structure · division ·
container chain — composed from the owner's asset snapshot. The hop
walk (item id → container → … → station), the office MARKER as a
structural row the walk ends at (the live Upwell shape: the marker is
an asset row at the office container id, never a container segment),
the division segment from the hangar-level row's flag, division names
from the synced hangar_divisions, custom container names over
type-name fallbacks, and the never-erroring #<id> degrades."""

import pytest
from sqlalchemy import text

from app.esi.assets import OWNER_CHARACTER, OWNER_CORPORATION
from app.locations import LocationSpec, location_paths
from app.models import Asset, AssetName, HangarDivision, UniverseLocation

STATION = 6001
STATION_NAME = "Jita IV - Moon 4 CPF"
# The office's structure (the marker's parent).
STRUCTURE = 6002
STRUCTURE_NAME = "Amarr Trade Hub"
# The live Upwell-office shape: the office container id IS an asset row
# — the office marker (type 27, OfficeFolder flag) sitting at the
# structure. Contents and containers hang off the id; the walk treats
# the marker as structural, never a container segment.
OFFICE = 9001
CORP = 98000001
CHAR = 1234

# Containers: __001 sits in the office's division 3; __002 nests inside
# __001. Type names come from the SDE mirror table type_names reads.
CONTAINER = 5001
CONTAINER_TYPE = 1230
NESTED = 5002
NESTED_TYPE = 1231


async def _seed(db_session):
    await db_session.execute(
        text(
            "CREATE TABLE sde_invTypes (typeID INTEGER PRIMARY KEY,"
            " groupID INTEGER, typeName TEXT, marketGroupID INTEGER)"
        )
    )
    await db_session.execute(
        text(
            "INSERT INTO sde_invTypes (typeID, typeName) VALUES"
            " (:container, 'Station Container'),"
            " (:nested, 'Cargo Container'),"
            " (:office, 'Office')"
        ),
        {
            "container": CONTAINER_TYPE,
            "nested": NESTED_TYPE,
            "office": 27,
        },
    )
    db_session.add_all([
        UniverseLocation(location_id=STATION, kind="station", name=STATION_NAME),
        UniverseLocation(
            location_id=STRUCTURE, kind="station", name=STRUCTURE_NAME
        ),
        HangarDivision(
            owner_type=OWNER_CORPORATION, owner_id=CORP, division=3,
            name="Build Plans",
        ),
        AssetName(
            owner_type=OWNER_CORPORATION, owner_id=CORP,
            item_id=CONTAINER, name="__001",
        ),
        AssetName(
            owner_type=OWNER_CORPORATION, owner_id=CORP,
            item_id=NESTED, name="__002",
        ),
        # The office marker: the structural row at the office container
        # id (the live shape).
        Asset(
            owner_type=OWNER_CORPORATION, owner_id=CORP,
            item_id=OFFICE, type_id=27, quantity=1,
            location_id=STRUCTURE, location_flag="OfficeFolder",
            location_type="station", parent_location_id=STRUCTURE,
            is_blueprint_copy=False, is_singleton=True,
        ),
        # The container chain: __002 inside __001 inside the office's
        # division 3.
        Asset(
            owner_type=OWNER_CORPORATION, owner_id=CORP,
            item_id=CONTAINER, type_id=CONTAINER_TYPE, quantity=1,
            location_id=OFFICE, location_flag="CorpSAG3",
            location_type="item", parent_location_id=STRUCTURE,
            is_blueprint_copy=False, is_singleton=True,
        ),
        Asset(
            owner_type=OWNER_CORPORATION, owner_id=CORP,
            item_id=NESTED, type_id=NESTED_TYPE, quantity=1,
            location_id=CONTAINER, location_flag="CorpSAG3",
            location_type="item", parent_location_id=STRUCTURE,
            is_blueprint_copy=False, is_singleton=True,
        ),
    ])
    await db_session.commit()


def _spec(key, location_id, flag, owner_type=OWNER_CORPORATION, owner_id=CORP):
    return LocationSpec(
        key=key, location_id=location_id, location_flag=flag,
        owner_type=owner_type, owner_id=owner_id,
    )


async def test_paths_compose_structure_division_containers(db_session):
    """The vocabulary cases in one read: loose-in-office, container,
    nested container, personal hangar, unknown terminal, and a
    character-owned corp-hangar row (division bare — the names belong
    to the corporation). The office marker ends the walk without a
    segment — the structure names the terminal, the innermost
    hangar-level row's flag names the division."""
    await _seed(db_session)
    # A character asset row so the personal walk owns its container:
    db_session.add(
        Asset(
            owner_type=OWNER_CHARACTER, owner_id=CHAR,
            item_id=7000, type_id=CONTAINER_TYPE, quantity=1,
            location_id=STATION, location_flag="Hangar",
            location_type="station", parent_location_id=STATION,
            is_blueprint_copy=False, is_singleton=True,
        )
    )
    await db_session.commit()

    paths = await location_paths(db_session, [
        _spec("loose", OFFICE, "CorpSAG3"),
        _spec("container", CONTAINER, "CorpSAG3"),
        _spec("nested", NESTED, "CorpSAG3"),
        _spec("unnamed-division", OFFICE, "CorpSAG5"),
        _spec("personal", STATION, "Hangar",
              owner_type=OWNER_CHARACTER, owner_id=CHAR),
        _spec("personal-container", 7000, "Hangar",
              owner_type=OWNER_CHARACTER, owner_id=CHAR),
        _spec("unknown", 999999, "CorpSAG2"),
        _spec("char-corp-hangar", OFFICE, "CorpSAG3",
              owner_type=OWNER_CHARACTER, owner_id=CHAR),
    ])

    assert paths == {
        # Loose in the office's division 3: the spec's own flag carries
        # the division (the marker ends the walk, never a segment).
        "loose": f"{STRUCTURE_NAME} · Div 3 (Build Plans)",
        # In __001: the container's own flag carries the division; the
        # custom name renders over the type name.
        "container": f"{STRUCTURE_NAME} · Div 3 (Build Plans) · __001",
        # Nested: both containers, outermost first.
        "nested": f"{STRUCTURE_NAME} · Div 3 (Build Plans) · __001 · __002",
        # A division with no persisted name renders bare.
        "unnamed-division": f"{STRUCTURE_NAME} · Div 5",
        # Personal hangar: no division segment, the station alone.
        "personal": STATION_NAME,
        # A personal container still walks — type name when no custom
        # name exists for this owner's item.
        "personal-container": f"{STATION_NAME} · Station Container",
        # Unknown terminal degrades, never errors — the flag's division
        # still renders.
        "unknown": "#999999 · Div 2",
        # Character-owned rows in corp hangars render the division
        # bare (the names belong to the corporation) — and the walk is
        # owner-scoped, so a character row at the corp's office id
        # degrades its terminal honestly.
        "char-corp-hangar": "#9001 · Div 3",
    }


async def test_paths_share_reads_across_specs(db_session):
    """Overlapping chains walk once: the hop map is filled
    breadth-first for every spec together, so repeated containers cost
    one read, not one per spec."""
    await _seed(db_session)
    specs = [_spec(f"k{i}", NESTED, "CorpSAG3") for i in range(5)]
    paths = await location_paths(db_session, specs)
    assert set(paths.values()) == {
        f"{STRUCTURE_NAME} · Div 3 (Build Plans) · __001 · __002"
    }


async def test_paths_terminate_on_cycles(db_session):
    """Malformed snapshots (two containers claiming each other as
    parent) terminate: the walk caps at depth and degrades the
    terminal, never looping."""
    await _seed(db_session)
    db_session.add_all([
        Asset(
            owner_type=OWNER_CORPORATION, owner_id=CORP,
            item_id=8001, type_id=CONTAINER_TYPE, quantity=1,
            location_id=8002, location_flag="CorpSAG2",
            location_type="item", parent_location_id=STRUCTURE,
            is_blueprint_copy=False, is_singleton=True,
        ),
        Asset(
            owner_type=OWNER_CORPORATION, owner_id=CORP,
            item_id=8002, type_id=CONTAINER_TYPE, quantity=1,
            location_id=8001, location_flag="CorpSAG2",
            location_type="item", parent_location_id=STRUCTURE,
            is_blueprint_copy=False, is_singleton=True,
        ),
    ])
    await db_session.commit()

    path = await location_paths(db_session, [_spec("cycle", 8001, "CorpSAG2")])
    # Depth-capped chain, terminal unresolved — a place string, not a
    # hang. The exact composition is data-order-dependent; assert the
    # shape: no exception, ' · ' separated, ends past the cycle.
    value = path["cycle"]
    assert value.count("·") >= 2
    assert "Div 2" in value


@pytest.mark.parametrize("empty", [[], None])
async def test_paths_empty_specs(db_session, empty):
    assert await location_paths(db_session, empty) == {}
