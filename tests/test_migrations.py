"""Migration-vs-model parity tests: the alembic chain must build the
same schema the ORM's Base.metadata would (the drift class the live
deployment hit 2026-12-04 — migration 0025 initially omitted the
TimestampMixin columns, and every hermetic test passed because the
fixtures create their schema from the models, never the migrations).
Runs the real upgrade chain against a scratch SQLite database and
compares every table's columns."""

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
