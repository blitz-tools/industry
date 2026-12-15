"""SDE import tests: the SDE-over-HTTP pipeline (#294) — manifest
change detection (release + per-table versions), the selective staging
and the atomic swap, provenance stamping, and the info read's
tolerance — against the source fixture (tests/sde_source.py) served
over mocked HTTP: the same path the background loop and the CLI
take."""

import sqlite3
from pathlib import Path

import pytest
import respx

from app.sde import (
    changed_sources,
    check_and_import,
    resolve_db_path,
    sde_info,
)
from app.sde_rows import SOURCE_TABLES
from tests import sde_source


def _import_all(db_path: Path) -> str:
    """The initial import through the public engine: nothing stored →
    every consumed table changes."""
    return check_and_import(
        db_path, base_url=sde_source.BASE_URL, user_agent="test"
    )


@respx.mock
def test_first_import_builds_the_mirror(tmp_path):
    """Nothing stored: every consumed table changes, the manifest's
    adapters run end to end, and provenance (release, base URL,
    per-table versions) lands on sde_meta."""
    db_path = tmp_path / "target.db"
    routes = sde_source.serve(sde_source.manifest())

    status = _import_all(db_path)

    assert status == "completed"
    con = sqlite3.connect(db_path)
    try:
        # The mirror carries the adapter output at fixture scale:
        # types derive their meta rows, blueprints denormalize into
        # the six industry tables (reaction → 11), stargates derive
        # the jump edges with the regions filled from the systems
        # stream.
        assert con.execute(
            "SELECT COUNT(*) FROM sde_invTypes"
        ).fetchone()[0] == 3
        assert con.execute(
            "SELECT COUNT(*) FROM sde_invMetaTypes"
        ).fetchone()[0] == 2  # the meta-less Tritanium derives nothing
        assert con.execute(
            "SELECT typeID, maxProductionLimit FROM sde_industryBlueprints"
            " ORDER BY typeID"
        ).fetchall() == [(100, 1), (683, 30)]
        assert con.execute(
            "SELECT typeID, activityID, time FROM sde_industryActivity"
            " WHERE typeID = 100"
        ).fetchall() == [(100, 11, 600)]
        assert con.execute(
            "SELECT typeID, activityID, productTypeID, probability"
            " FROM sde_industryActivityProbabilities"
        ).fetchall() == [(683, 8, 39581, 0.3)]
        assert con.execute(
            "SELECT fromRegionID, fromConstellationID, fromSolarSystemID,"
            " toSolarSystemID, toConstellationID, toRegionID"
            " FROM sde_mapSolarSystemJumps"
        ).fetchall() == [(10000002, 20000002, 30000777, 30000778, 20000003, 10000002)]
        # The store list (#358): every npcCorporations row lands, the
        # non-store corp reading the empty list.
        assert con.execute(
            "SELECT corporationID, lpOfferTables FROM sde_npcCorporations"
            " ORDER BY corporationID"
        ).fetchall() == [(1000001, "[]"), (1000002, "[6,9,58,62]")]
        # Provenance: the release and the per-table versions.
        release, versions_json = con.execute(
            "SELECT release, table_versions FROM sde_meta WHERE id = 1"
        ).fetchone()
    finally:
        con.close()
    assert release == sde_source.RELEASE
    assert versions_json  # the stamped manifest versions (json)
    assert routes["types"].called


@respx.mock
def test_unchanged_release_reports_up_to_date(tmp_path):
    """A matching manifest is one small request: no table stream
    opens, the mirror is untouched, and the check records
    itself."""
    db_path = tmp_path / "target.db"
    manifest = sde_source.manifest()
    routes = sde_source.serve(manifest)
    _import_all(db_path)
    calls_after_import = routes["types"].call_count

    status = check_and_import(
        db_path, base_url=sde_source.BASE_URL, user_agent="test"
    )

    assert status == "up-to-date"
    assert routes["types"].call_count == calls_after_import
    meta, counts = sde_info(db_path)
    assert meta["check_status"] == "up-to-date"
    assert counts["sde_invTypes"] == 3


@respx.mock
def test_changed_table_streams_selectively(tmp_path):
    """One table's version moves: only that table downloads and only
    its mirror tables rebuild — the rest keep their rows (map data
    rarely changes; the old pipeline re-fetched a 141 MiB monolith)."""
    db_path = tmp_path / "target.db"
    routes = sde_source.serve(sde_source.manifest())
    _import_all(db_path)
    calls_after_import = {
        table: routes[table].call_count for table in SOURCE_TABLES
    }

    # Upstream ships a new types version with one extra type.
    manifest = sde_source.manifest(versions={"types": "v2-types"})
    routes["manifest"].respond(json=manifest)
    extra_type = (
        '{"typeID": 99, "name": {"en": "New Type"}, "published": true}\n'
    )
    routes["types"].respond(
        text=sde_source.jsonl_text("types") + extra_type
    )
    status = check_and_import(
        db_path, base_url=sde_source.BASE_URL, user_agent="test"
    )

    assert status == "completed"
    con = sqlite3.connect(db_path)
    try:
        assert con.execute(
            "SELECT COUNT(*) FROM sde_invTypes"
        ).fetchone()[0] == 4
        assert con.execute(
            "SELECT COUNT(*) FROM sde_invGroups"
        ).fetchone()[0] == 1  # untouched
    finally:
        con.close()
    assert routes["types"].call_count == calls_after_import["types"] + 1
    for table in SOURCE_TABLES:
        if table != "types":
            assert routes[table].call_count == calls_after_import[table]


@respx.mock
def test_changed_release_rebuilds_everything(tmp_path):
    """A new release re-derives the whole set together — the mirror
    never mixes releases (a mid-flight release landing can't strand
    half-old rows; the manifest's URLs are release-pinned)."""
    db_path = tmp_path / "target.db"
    sde_source.serve(sde_source.manifest())
    _import_all(db_path)

    manifest = sde_source.manifest(versions={"types": "v2-types"})
    manifest["release"] = "20270101T000000Z"
    sde_source.serve(manifest)

    assert changed_sources(db_path, manifest) == set(SOURCE_TABLES)


@respx.mock
def test_failed_table_leaves_the_previous_mirror(tmp_path):
    """Staging holds no live lock and the swap is one transaction: a
    table that 404s mid-run fails the check, and the previous mirror
    and its provenance stay intact."""
    db_path = tmp_path / "target.db"
    routes = sde_source.serve(sde_source.manifest())
    _import_all(db_path)

    manifest = sde_source.manifest(versions={"types": "v2-types", "groups": "v2-groups"})
    routes["manifest"].respond(json=manifest)
    routes["types"].respond(text=sde_source.jsonl_text("types"))
    routes["groups"].respond(status_code=404)

    status = check_and_import(
        db_path, base_url=sde_source.BASE_URL, user_agent="test"
    )

    assert status == "failed"
    con = sqlite3.connect(db_path)
    try:
        assert con.execute(
            "SELECT COUNT(*) FROM sde_invTypes"
        ).fetchone()[0] == 3  # the staged replacement never swapped in
        assert con.execute(
            "SELECT release FROM sde_meta WHERE id = 1"
        ).fetchone()[0] == sde_source.RELEASE
    finally:
        con.close()


@respx.mock
def test_jump_regions_fill_from_the_live_mirror(tmp_path):
    """mapStargates changes while mapSolarSystems doesn't: the region
    fill reads the live mirror instead of re-streaming the systems
    table — the selective-import half of the jumps derivation."""
    db_path = tmp_path / "target.db"
    routes = sde_source.serve(sde_source.manifest())
    _import_all(db_path)
    systems_calls = routes["mapSolarSystems"].call_count

    manifest = sde_source.manifest(versions={"mapStargates": "v2-mapStargates"})
    routes["manifest"].respond(json=manifest)
    routes["mapStargates"].respond(text=sde_source.jsonl_text("mapStargates") + (
        '{"stargateID":50000099,'
        '"destination":{"solarSystemID":30000001,"stargateID":50000056},'
        '"solarSystemID":30000777,"typeID":29633}\n'
    ))
    status = check_and_import(
        db_path, base_url=sde_source.BASE_URL, user_agent="test"
    )

    assert status == "completed"
    assert routes["mapSolarSystems"].call_count == systems_calls
    con = sqlite3.connect(db_path)
    try:
        jumps = con.execute(
            "SELECT fromRegionID, fromSolarSystemID, toRegionID, toSolarSystemID"
            " FROM sde_mapSolarSystemJumps ORDER BY toSolarSystemID"
        ).fetchall()
    finally:
        con.close()
    assert jumps == [
        # The new gate — regions filled from the live mirror.
        (10000002, 30000777, 10000001, 30000001),
        # The first import's gate, untouched by the selective pass.
        (10000002, 30000777, 10000002, 30000778),
    ]


@respx.mock
def test_sde_info_reads_release_and_counts(tmp_path):
    db_path = tmp_path / "target.db"
    meta, counts = sde_info(db_path)
    assert meta is None
    assert counts["sde_invTypes"] == -1  # not imported yet

    sde_source.serve(sde_source.manifest())
    _import_all(db_path)
    meta, counts = sde_info(db_path)
    assert meta["release"] == sde_source.RELEASE
    assert meta["source_url"] == sde_source.BASE_URL
    assert meta["imported_at"] is not None
    assert counts["sde_industryActivitySkills"] == 2  # one per activity
    assert counts["sde_ramActivities"] == 2


@respx.mock
def test_force_reimports_every_table(tmp_path):
    """Import now bypasses the version comparison: even a matching
    manifest re-streams everything (the initial-import and
    manual-refresh path)."""
    db_path = tmp_path / "target.db"
    routes = sde_source.serve(sde_source.manifest())
    _import_all(db_path)
    calls_after_import = {
        table: routes[table].call_count for table in SOURCE_TABLES
    }

    status = check_and_import(
        db_path, base_url=sde_source.BASE_URL, user_agent="test", force=True
    )

    assert status == "completed"
    for table in SOURCE_TABLES:
        assert routes[table].call_count == calls_after_import[table] + 1


def test_changed_sources_on_a_fresh_database(tmp_path):
    """Nothing stored: every consumed table the manifest lists is
    changed; a manifest missing a table (renamed upstream) never
    errors the check — it just isn't in the set."""
    manifest = sde_source.manifest()
    assert changed_sources(tmp_path / "missing.db", manifest) == set(SOURCE_TABLES)
    del manifest["tables"]["metaGroups"]
    assert changed_sources(tmp_path / "missing.db", manifest) == set(SOURCE_TABLES) - {
        "metaGroups"
    }


def test_resolve_db_path():
    assert resolve_db_path("sqlite+aiosqlite:////app/industry.db") == Path(
        "/app/industry.db"
    )
    assert resolve_db_path("sqlite+aiosqlite:///./industry.db") == Path(
        "./industry.db"
    )
    with pytest.raises(SystemExit, match="file-backed"):
        resolve_db_path("sqlite+aiosqlite://")
    with pytest.raises(SystemExit, match="Unsupported"):
        resolve_db_path("postgresql://nope")
