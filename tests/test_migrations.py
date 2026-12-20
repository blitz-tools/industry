"""Migration-vs-model parity tests: the alembic chain must build the
same schema the ORM's Base.metadata would (the drift class the live
deployment hit 2026-12-04 — migration 0025 initially omitted the
TimestampMixin columns, and every hermetic test passed because the
fixtures create their schema from the models, never the migrations).
Runs the real upgrade chain against a scratch SQLite database and
compares every table's columns."""

import json
import os
import sqlite3
import subprocess
import tempfile
from pathlib import Path

from sqlalchemy import create_engine

from app.db import Base

REPO_ROOT = Path(__file__).resolve().parents[1]


def _affinity(declared: str) -> str:
    """SQLite type affinity for a declared column type — the honest
    comparison key (FLOAT and DOUBLE are the same REAL affinity; the
    declared strings are cosmetic in SQLite)."""
    declared = declared.upper()
    if "INT" in declared:
        return "INT"
    if "CHAR" in declared or "CLOB" in declared or "TEXT" in declared:
        return "TEXT"
    if "BLOB" in declared or not declared:
        return "BLOB"
    if "REAL" in declared or "FLOA" in declared or "DOUB" in declared:
        return "REAL"
    return "NUMERIC"


def _columns(path: Path) -> dict[str, list[tuple]]:
    """Every table's columns as (name, affinity, notnull) — the
    comparison keys. Defaults are deliberately NOT compared (migrations
    carry server defaults for in-place adds to existing rows while the
    models use Python-side defaults) and declared types compare at
    SQLite affinity (FLOAT/DOUBLE are the same REAL) — missing columns,
    wrong affinities, and wrong nullability are the drift classes that
    break the ORM at runtime, the class this test pins. Tables come
    back sorted for stable diffs."""
    db = sqlite3.connect(path)
    try:
        tables = sorted(
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
                " AND name NOT LIKE 'sqlite_%' AND name != 'alembic_version'"
            )
        )
        return {
            table: sorted(
                (row[1], _affinity(row[2]), row[3])
                for row in db.execute(f"PRAGMA table_info({table})")
            )
            for table in tables
        }
    finally:
        db.close()


def test_upgrade_chain_matches_the_models():
    with tempfile.TemporaryDirectory() as tmp:
        migrated = Path(tmp) / "migrated.db"
        subprocess.run(
            ["python", "-m", "alembic", "upgrade", "head"],
            env={**os.environ, "DATABASE_URL": f"sqlite:///{migrated}"},
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        )
        modeled = Path(tmp) / "modeled.db"
        engine = create_engine(f"sqlite:///{modeled}")
        Base.metadata.create_all(engine)
        engine.dispose()

        migrated_schema = _columns(migrated)
        modeled_schema = _columns(modeled)

        assert set(migrated_schema) == set(modeled_schema), (
            "tables differ between the migration chain and the models:"
            f" {sorted(set(migrated_schema) ^ set(modeled_schema))}"
        )
        for table in modeled_schema:
            assert migrated_schema[table] == modeled_schema[table], (
                f"columns of {table} differ between the migration chain and the models"
            )


def test_0050_moves_complete_plans_to_sales():
    """#387's migration: the sales state machine grows the sales and
    finished statuses with "complete" as an ACTION, never a state —
    every existing complete plan moves to sales (the build done, the
    sell-down tracking is exactly where it is), archived/abandoned
    stay put, the two new columns land beside their lifecycle
    siblings, and the downgrade folds sales/finished back to the
    pre-#387 complete state."""
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "sales_state.db"
        env = {**os.environ, "DATABASE_URL": f"sqlite:///{db}"}
        subprocess.run(
            ["python", "-m", "alembic", "upgrade", "0049"],
            env=env,
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        )
        conn = sqlite3.connect(db)
        statuses = ("complete", "archived", "abandoned", "active")
        for status in statuses:
            conn.execute(
                "INSERT INTO build_plans (name, target_type_id, target_name, units,"
                " status, participants_json, facilities_json, source_query,"
                " cycles_json, assignment_mode, window_hours, created_at,"
                " updated_at)"
                f" VALUES ('__{status}', 644, 'Typhoon', 9, '{status}', '[]',"
                " '{}', '', '[]', 'throughput', 6, '2026-12-16 00:00:00',"
                " '2026-12-16 00:00:00')"
            )
        conn.commit()
        conn.close()
        subprocess.run(
            ["python", "-m", "alembic", "upgrade", "head"],
            env=env,
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        )
        conn = sqlite3.connect(db)
        try:
            rows = dict(conn.execute("SELECT name, status FROM build_plans"))
            assert rows["__complete"] == "sales"
            assert rows["__archived"] == "archived"
            assert rows["__abandoned"] == "abandoned"
            assert rows["__active"] == "active"
            columns = [
                row[1] for row in conn.execute("PRAGMA table_info(build_plans)")
            ]
            assert "finished_at" in columns
            assert "abandoned_pnl_json" in columns
        finally:
            conn.close()
        # The downgrade: sales and finished fold back to complete.
        conn = sqlite3.connect(db)
        try:
            conn.execute(
                "UPDATE build_plans SET status = 'finished' WHERE name = '__active'"
            )
            conn.commit()
        finally:
            conn.close()
        subprocess.run(
            ["python", "-m", "alembic", "downgrade", "0049"],
            env=env,
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        )
        conn = sqlite3.connect(db)
        try:
            rows = dict(conn.execute("SELECT name, status FROM build_plans"))
            assert rows["__complete"] == "complete"
            assert rows["__active"] == "complete"  # was finished
            assert rows["__archived"] == "archived"
            columns = [
                row[1] for row in conn.execute("PRAGMA table_info(build_plans)")
            ]
            assert "finished_at" not in columns
            assert "abandoned_pnl_json" not in columns
        finally:
            conn.close()


def test_0052_stamps_the_completion_declaration():
    """#395's migration: the plans that completed before the stamp
    existed read their build record as DECLARED — delivered at qty,
    stage complete, nothing running — while tracking-era plans keep
    their live materialization and purchased nodes keep their pool
    facts (acquisition observations, not job completion)."""
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "completion_stamp.db"
        env = {**os.environ, "DATABASE_URL": f"sqlite:///{db}"}
        subprocess.run(
            ["python", "-m", "alembic", "upgrade", "0051"],
            env=env,
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        )
        conn = sqlite3.connect(db)
        try:
            for status in ("sales", "finished", "archived", "active"):
                conn.execute(
                    "INSERT INTO build_plans (name, target_type_id, target_name,"
                    " units, status, participants_json, facilities_json,"
                    " source_query, cycles_json, assignment_mode, window_hours,"
                    " created_at, updated_at)"
                    f" VALUES ('__{status}', 644, 'Typhoon', 9, '{status}', '[]',"
                    " '{}', '', '[]', 'throughput', 6, '2026-12-16 00:00:00',"
                    " '2026-12-16 00:00:00')"
                )
            plan_ids = dict(conn.execute("SELECT name, id FROM build_plans"))
            for plan_id in plan_ids.values():
                for sourcing, state, type_id, phase in (
                    ("build", "running", 644, 1),
                    ("purchase", "missing", 34, 2),
                ):
                    conn.execute(
                        "INSERT INTO build_plan_nodes (plan_id, phase, type_id,"
                        " name, qty, runs, jobs, activity_id, blueprint_type_id,"
                        " products_per_run, is_target, me, te, has_original,"
                        " job_seconds, total_seconds, install_json, holds_gate,"
                        " skills_json, materials_json, sourcing, available_qty,"
                        " delivered_qty, running_qty, state, state_reason,"
                        " created_at, updated_at)"
                        " VALUES (?, ?, ?, 'Typhoon', 9, 9, 1, 1, 645, 1, 1,"
                        " 0, 0, 0, 0, 0, '{}', 0, '[]', '[]', ?, 0, 0, 5, ?,"
                        " 'blueprint-missing', '2026-12-16 00:00:00',"
                        " '2026-12-16 00:00:00')",
                        (plan_id, phase, type_id, sourcing, state),
                    )
            conn.commit()
        finally:
            conn.close()
        subprocess.run(
            ["python", "-m", "alembic", "upgrade", "head"],
            env=env,
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        )
        conn = sqlite3.connect(db)
        try:
            for status in ("sales", "finished", "archived"):
                plan_id = plan_ids[f"__{status}"]
                build, purchased = conn.execute(
                    "SELECT delivered_qty, running_qty, state, state_reason"
                    " FROM build_plan_nodes WHERE plan_id = ?"
                    " ORDER BY sourcing",
                    (plan_id,),
                ).fetchall()
                # The build node: declared complete, observed or not.
                assert build == (9, 0, "complete", None)
                # The purchased node keeps its pool facts.
                assert purchased == (0, 5, "missing", "blueprint-missing")
            # The tracking-era plan keeps its live materialization.
            active_build = conn.execute(
                "SELECT delivered_qty, running_qty, state, state_reason"
                " FROM build_plan_nodes WHERE plan_id = ?"
                " AND sourcing = 'build'",
                (plan_ids["__active"],),
            ).fetchone()
            assert active_build == (0, 5, "running", "blueprint-missing")
        finally:
            conn.close()


def test_0053_and_0054_the_fitted_rig_set_lands_and_the_tier_columns_drop():
    """#436's migrations: 0053 lands structure_rigs (one row per fitted
    rig, unique per structure × rig item) and seeds the owner's
    VERIFIED Sotiyo fit by name — the three XL rigs at 100 calibration
    each (Ship ME I, the Thukker Structure and Component, Laboratory
    Optimization I); a registry without that structure seeds nothing.
    The single-tier me_rig/te_rig columns survive 0053 (the old form
    still wrote them) and drop with 0054 (the rebuilt registry's
    whole-structure save), returning as empty 'none' columns on
    downgrade — the tier strings they carried are not reconstructible
    from the fitted set."""
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "structure_rigs.db"
        env = {**os.environ, "DATABASE_URL": f"sqlite:///{db}"}
        subprocess.run(
            ["python", "-m", "alembic", "upgrade", "0052"],
            env=env,
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        )
        conn = sqlite3.connect(db)
        try:
            for name in (
                "Amamake - Police Weapons Facility",
                "Amamake - Police Refinery",
            ):
                conn.execute(
                    "INSERT INTO structures (name, structure_type, system_id,"
                    " system_name, security_class, supercapital_assembly,"
                    " created_at, updated_at)"
                    " VALUES (?, 'sotiyo', 30002510, 'Amamake', 'low', 0,"
                    " '2026-12-19 00:00:00', '2026-12-19 00:00:00')",
                    (name,),
                )
            conn.commit()
        finally:
            conn.close()
        # 0053: the table lands, the seed runs, the tier columns stay.
        subprocess.run(
            ["python", "-m", "alembic", "upgrade", "0053"],
            env=env,
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        )
        conn = sqlite3.connect(db)
        try:
            columns = [
                row[1] for row in conn.execute("PRAGMA table_info(structure_rigs)")
            ]
            assert columns == [
                "id", "structure_id", "rig_type_id", "position",
                "created_at", "updated_at",
            ]
            rows = conn.execute(
                "SELECT s.name, r.rig_type_id, r.position FROM structure_rigs r"
                " JOIN structures s ON s.id = r.structure_id"
                " ORDER BY r.position"
            ).fetchall()
            # Only the named Sotiyo seeds; the other structures'
            # single-tier pins cleared to nothing (the conservative
            # direction — their bills read full until re-fitted).
            assert rows == [
                ("Amamake - Police Weapons Facility", 37180, 1),
                ("Amamake - Police Weapons Facility", 45548, 2),
                ("Amamake - Police Weapons Facility", 37183, 3),
            ]
            registration_columns = [
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(structure_registrations)"
                )
            ]
            assert "me_rig" in registration_columns
            assert "te_rig" in registration_columns
        finally:
            conn.close()
        # 0054 + 0055 + 0056: the tier columns drop, the refinery's
        # real fit seeds (the owner's fitting-window read: Reactor
        # Efficiency II + Reprocessing Monitor II — the curated t1
        # column was stale), the structures column goes, and the
        # service slots land with the refinery's four modules.
        subprocess.run(
            ["python", "-m", "alembic", "upgrade", "head"],
            env=env,
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        )
        conn = sqlite3.connect(db)
        try:
            registration_columns = [
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(structure_registrations)"
                )
            ]
            assert "me_rig" not in registration_columns
            assert "te_rig" not in registration_columns
            structure_columns = [
                row[1]
                for row in conn.execute("PRAGMA table_info(structures)")
            ]
            assert "refinery_rig" not in structure_columns
            # The rigs: the refinery's real two-rig fit plus the
            # Sotiyo's three.
            rigs = conn.execute(
                "SELECT s.name, r.rig_type_id, r.position FROM structure_rigs r"
                " JOIN structures s ON s.id = r.structure_id"
                " ORDER BY s.name, r.position"
            ).fetchall()
            assert rigs == [
                ("Amamake - Police Refinery", 46497, 0),
                ("Amamake - Police Refinery", 46640, 1),
                ("Amamake - Police Weapons Facility", 37180, 1),
                ("Amamake - Police Weapons Facility", 45548, 2),
                ("Amamake - Police Weapons Facility", 37183, 3),
            ]
            # The services: the refinery's four modules (0056) plus
            # the Weapons Facility's five (0057's seed from the
            # owner's fitting-window read).
            services = conn.execute(
                "SELECT s.name, v.service_type_id, v.position"
                " FROM structure_services v"
                " JOIN structures s ON s.id = v.structure_id"
                " ORDER BY s.name, v.position"
            ).fetchall()
            assert services == [
                ("Amamake - Police Refinery", 45537, 0),
                ("Amamake - Police Refinery", 45538, 1),
                ("Amamake - Police Refinery", 45539, 2),
                ("Amamake - Police Refinery", 35899, 3),
                ("Amamake - Police Weapons Facility", 35881, 0),
                ("Amamake - Police Weapons Facility", 35894, 1),
                ("Amamake - Police Weapons Facility", 45550, 2),
                ("Amamake - Police Weapons Facility", 35886, 3),
                ("Amamake - Police Weapons Facility", 35878, 4),
            ]
            # The tax dials: the Weapons Facility's three extras and
            # the Huola facility's three reaction rates — the Huola
            # structure itself isn't seeded by these migrations, so
            # its dials land only where the registry carries it.
            dials = conn.execute(
                "SELECT s.name, x.tax_key, x.tax_rate"
                " FROM structure_taxes x"
                " JOIN structures s ON s.id = x.structure_id"
                " ORDER BY s.name, x.tax_key"
            ).fetchall()
            assert dials == [
                ("Amamake - Police Weapons Facility", "me_research", 0.01),
                ("Amamake - Police Weapons Facility", "mfg_capitals", 0.0075),
                ("Amamake - Police Weapons Facility", "te_research", 0.01),
            ]
            # The offices column landed (record-only).
            structure_columns = [
                row[1]
                for row in conn.execute("PRAGMA table_info(structures)")
            ]
            assert "office_rate" in structure_columns
        finally:
            conn.close()
        # The 0054 downgrade restores empty 'none' tier columns; the
        # 0053 downgrade drops the fitted set entirely.
        subprocess.run(
            ["python", "-m", "alembic", "downgrade", "0053"],
            env=env,
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        )
        conn = sqlite3.connect(db)
        try:
            registration_columns = [
                row[1]
                for row in conn.execute(
                    "PRAGMA table_info(structure_registrations)"
                )
            ]
            assert "me_rig" in registration_columns
            assert "te_rig" in registration_columns
        finally:
            conn.close()
        subprocess.run(
            ["python", "-m", "alembic", "downgrade", "0052"],
            env=env,
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        )
        conn = sqlite3.connect(db)
        try:
            assert conn.execute(
                "SELECT COUNT(*) FROM sqlite_master"
                " WHERE type = 'table' AND name = 'structure_rigs'"
            ).fetchone()[0] == 0
        finally:
            conn.close()


def test_0039_backfills_the_single_claim_to_the_plan_wide_map():
    """Issue #244's migration: each single owned_container_item_id
    becomes the plan-wide map — the id under every claim kind (inert
    where the plan pins no facility for the kind) — so every reader
    sees the same container it did; claim-free plans stay null; the
    old column drops."""
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "backfill.db"
        env = {**os.environ, "DATABASE_URL": f"sqlite:///{db}"}
        subprocess.run(
            ["python", "-m", "alembic", "upgrade", "0038"],
            env=env,
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        )
        conn = sqlite3.connect(db)
        # One claiming plan and one claim-free plan, at the pre-0039
        # shape (TimestampMixin columns carry no server defaults, so
        # the raw insert supplies them).
        conn.execute(
            "INSERT INTO build_plans (name, target_type_id, target_name, units,"
            " status, participants_json, facilities_json, source_query,"
            " cycles_json, assignment_mode, window_hours, created_at,"
            " updated_at, owned_container_item_id)"
            " VALUES ('__claiming', 644, 'Typhoon', 9, 'draft', '[]', '{}', '',"
            " '[]', 'throughput', 6, '2026-12-08 00:00:00',"
            " '2026-12-08 00:00:00', 9200)"
        )
        conn.execute(
            "INSERT INTO build_plans (name, target_type_id, target_name, units,"
            " status, participants_json, facilities_json, source_query,"
            " cycles_json, assignment_mode, window_hours, created_at,"
            " updated_at, owned_container_item_id)"
            " VALUES ('__free', 644, 'Typhoon', 9, 'draft', '[]', '{}', '',"
            " '[]', 'throughput', 6, '2026-12-08 00:00:00',"
            " '2026-12-08 00:00:00', NULL)"
        )
        conn.commit()
        conn.close()
        subprocess.run(
            ["python", "-m", "alembic", "upgrade", "head"],
            env=env,
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
        )
        conn = sqlite3.connect(db)
        try:
            maps = dict(
                conn.execute("SELECT name, owned_containers_json FROM build_plans")
            )
            assert json.loads(maps["__claiming"]) == {
                "manufacturing": 9200,
                "reactions": 9200,
            }
            assert maps["__free"] is None
            columns = [
                row[1] for row in conn.execute("PRAGMA table_info(build_plans)")
            ]
            assert "owned_container_item_id" not in columns
        finally:
            conn.close()
