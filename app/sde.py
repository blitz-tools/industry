"""SDE import: mirror EVE's static data from sde.evetech.net into
sde_* tables.

The recipe data the planner needs (what blueprints build from and
produce, their skills and durations) is not served by ESI — it lives
in the SDE. This module is the managed import from MILESTONES.md M2,
re-sourced 2026-12-15 (#294) to CCP's SDE-over-HTTP API after CCP
retired the download-zip pipeline:

    podman compose -f compose.dev.yml run --rm dev python -m app.sde import
    podman compose -f compose.dev.yml run --rm dev python -m app.sde info

The new source speaks per-table JSON Lines at a stable base URL
(`sde_base_url`): `{base}/latest/` is a MANIFEST pinning the exact
release — build number, release date, and one entry per table, each
carrying a sha256 `version` that changes only when that table's data
changes. The import runs in four steps:

1. FETCH the manifest (one small request; the `latest` URL redirects
   to the concrete release, so a release landing mid-import cannot
   mix versions — the manifest's URLs are release-pinned).
2. COMPARE each consumed table's manifest version against the stored
   import (`sde_meta.table_versions`, keyed by source table, stamped
   with the release): unchanged tables SKIP DOWNLOAD ENTIRELY — map
   data rarely changes, where the old pipeline re-fetched a 141 MiB
   monolith per release to rebuild everything.
3. STAGE each changed table into a temp SQLite database: stream its
   jsonl (gzip transfer; no auth) through the table's adapter
   (app/sde_rows.py — the reshape layer; the mirror's serving
   contract stays the fuzzwork vocabulary the queries read), batching
   inserts. Staging holds no lock on the live database; a stop
   request lands between lines and between tables, and the previous
   mirror stays intact.
4. SWAP atomically: one transaction drops and recreates each changed
   mirror table from its staged twin and stamps provenance (release,
   per-table versions, base URL, imported timestamp) onto sde_meta.
   Unchanged mirror tables are untouched.

The sde_* namespace stays outside the app schema (alembic knows
nothing about it — the import owns its tables); interpreting the data
(blueprint→product mappings, skill dedup, activity labels) belongs to
the consuming query layer, never here.

`import`/Check now compare the manifest first and exit without
downloading when the release is unchanged; Import now (`--force`)
re-imports everything — the initial-import and manual-refresh path.
Synchronous by design: a batch job, not request-path code. It writes
to the same SQLite database the app uses; the staging keeps the live
write transaction to the short swap at the end (SQLite locks per
write transaction).
"""

import argparse
import asyncio
import json
import logging
import sqlite3
import tempfile
import threading
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx

from .config import get_settings, maintenance_mode
from .sde_rows import (
    MIRROR_COLUMNS,
    MIRROR_TABLES,
    SOURCE_MIRRORS,
    SOURCE_TABLES,
    adapt_record,
    system_region_map,
)

logger = logging.getLogger(__name__)

META_TABLE = "sde_meta"

# The admin-section background check: how often the loop re-evaluates
# whether a check is due (the interval itself lives in settings).
CHECK_POLL_SECONDS = 3600

# Staging insert batch: one executemany per batch keeps a 660k-row
# table's memory bounded without per-row statement overhead.
STAGE_BATCH = 2000

# One check/import at a time (loop vs admin button).
_import_lock = threading.Lock()
_import_running = threading.Event()
# Cooperative cancellation for the admin Stop button: checked between
# manifest fetch and table, and between jsonl lines.
_cancel_requested = threading.Event()


class ImportCancelled(Exception):
    """The administrator stopped a running check/import."""


def request_cancel() -> None:
    """Ask the running check/import (if any) to stop at the next
    boundary; a run that is already cancelled stays cancelled."""
    _cancel_requested.set()


def _cancel_pending() -> bool:
    return _cancel_requested.is_set()


def resolve_db_path(database_url: str) -> Path:
    """The SQLite file behind the app's async database URL."""
    prefix = "sqlite+aiosqlite://"
    if not database_url.startswith(prefix):
        raise SystemExit(f"Unsupported database URL for SDE import: {database_url}")
    rest = database_url[len(prefix) :]
    if not rest.strip("/"):
        raise SystemExit("The SDE import needs a file-backed database, not :memory:")
    if rest.startswith("//"):
        return Path(rest[1:])  # four slashes: absolute path
    return Path(rest.lstrip("/"))


# --- The manifest: release identity and per-table versions -------------------------


def fetch_manifest(base_url: str, *, user_agent: str) -> dict:
    """The `/latest/` manifest, following its redirect to the concrete
    release: `release`, `buildNumber`, `releaseDate`, and `tables`
    (name → {version, jsonl.url, …}). The release-pinned table URLs
    inside make a mid-import release landing harmless — every stream
    this import opens belongs to the release the manifest named."""
    response = httpx.get(
        f"{base_url.rstrip('/')}/latest/",
        headers={"User-Agent": user_agent},
        follow_redirects=True,
        timeout=30.0,
    )
    response.raise_for_status()
    manifest = response.json()
    if not isinstance(manifest, dict) or not manifest.get("release") or not isinstance(
        manifest.get("tables"), dict
    ):
        raise RuntimeError("the SDE manifest is missing its release or tables")
    return manifest


def _table_versions(manifest: dict) -> dict[str, str]:
    """{source table → sha256 version} for the tables the mirror
    consumes (absent tables read as missing — a renamed source never
    breaks the check)."""
    return {
        name: entry.get("version") if isinstance(entry, dict) else None
        for name, entry in manifest["tables"].items()
        if name in SOURCE_MIRRORS
    }


def _stored_import(db_path: Path) -> tuple[str | None, dict[str, str]]:
    """(release, {source table → version}) from the stored import —
    (None, {}) when nothing is imported yet or the meta predates the
    new columns (the first new-source check then re-imports
    everything, which is required anyway: the old zip-era mirror must
    be rebuilt from the new source as one set)."""
    if not db_path.exists():
        return None, {}
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        try:
            row = con.execute(
                f"SELECT release, table_versions FROM {META_TABLE} WHERE id = 1"
            ).fetchone()
        except sqlite3.OperationalError:
            return None, {}
    finally:
        con.close()
    if row is None or row[0] is None:
        return None, {}
    try:
        versions = json.loads(row[1]) if row[1] else {}
    except ValueError:
        versions = {}
    return row[0], versions if isinstance(versions, dict) else {}


def changed_sources(db_path: Path, manifest: dict) -> set[str]:
    """The source tables the manifest would (re)build: those never
    imported, those whose version changed, or — when the release
    itself moved — every consumed table (a new release re-derives the
    whole set together; the mirror never mixes releases)."""
    release, stored = _stored_import(db_path)
    if release != manifest["release"]:
        return {
            name for name in SOURCE_TABLES if name in _table_versions(manifest)
        }
    return {
        name
        for name, version in _table_versions(manifest).items()
        if stored.get(name) != version
    }


# --- Staging: stream the changed tables through their adapters ----------------------


def _iter_jsonl(url: str, *, user_agent: str, cancel_check=None):
    """One parsed JSON record at a time from a table's jsonl stream
    (gzip transfer decoded transparently). The cancel check lands
    between lines — a stop request never waits out a table."""
    with httpx.Client(follow_redirects=True, timeout=60.0) as client:
        with client.stream(
            "GET", url, headers={"User-Agent": user_agent}
        ) as response:
            response.raise_for_status()
            for line in response.iter_lines():
                if cancel_check and cancel_check():
                    raise ImportCancelled
                line = line.strip()
                if line:
                    yield json.loads(line)


def _flush(stage: sqlite3.Connection, pending: dict[str, list[tuple]]) -> None:
    for mirror, rows in pending.items():
        if not rows:
            continue
        marks = ",".join("?" * len(MIRROR_COLUMNS[mirror]))
        stage.executemany(
            f"INSERT INTO {mirror} VALUES ({marks})", rows
        )


def _live_system_regions(db_path: Path) -> dict[int, tuple[int, int]]:
    """solarSystemID → (regionID, constellationID) from the live
    mirror — the jumps fill when mapSolarSystems itself is unchanged
    this pass. Empty when nothing is imported yet (the first import
    always streams the systems table with the stargates)."""
    if not db_path.exists():
        return {}
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        try:
            rows = con.execute(
                "SELECT solarSystemID, regionID, constellationID"
                " FROM sde_mapSolarSystems"
            ).fetchall()
        except sqlite3.OperationalError:
            return {}
    finally:
        con.close()
    return {row[0]: (row[1], row[2]) for row in rows if row[0] is not None}


def import_release(
    db_path: Path,
    *,
    base_url: str,
    manifest: dict,
    sources,
    user_agent: str,
    cancel_check=None,
) -> dict[str, int]:
    """Stage each changed source table (streamed through its adapter
    into a temp database — no lock on the live file), then swap the
    mirror tables and stamp provenance in one transaction. `sources`
    is the set of source-table names to (re)build. Returns the
    swapped mirror tables' row counts."""
    sources = set(sources)
    # The jumps fill needs the systems map: built while the systems
    # table streams (it orders first), read from the live mirror when
    # the table itself is unchanged this pass.
    system_regions: dict[int, tuple[int, int]] = {}
    if "mapStargates" in sources and "mapSolarSystems" not in sources:
        system_regions = _live_system_regions(db_path)
        if not system_regions:
            sources.add("mapSolarSystems")  # never imported: stream it too
    versions = _table_versions(manifest)
    swapped: list[str] = []
    with tempfile.TemporaryDirectory(prefix="sde-import-") as tmp:
        stage = sqlite3.connect(Path(tmp) / "staged.sqlite")
        try:
            for source in SOURCE_TABLES:
                if source not in sources:
                    continue
                entry = manifest["tables"].get(source) or {}
                url = (entry.get("jsonl") or {}).get("url")
                if not url:
                    raise RuntimeError(f"the manifest carries no URL for {source}")
                mirrors = SOURCE_MIRRORS[source]
                for mirror in mirrors:
                    columns = ", ".join(MIRROR_COLUMNS[mirror])
                    stage.execute(f"CREATE TABLE {mirror} ({columns})")
                    swapped.append(mirror)
                pending: dict[str, list[tuple]] = defaultdict(list)
                for record in _iter_jsonl(
                    url, user_agent=user_agent, cancel_check=cancel_check
                ):
                    for mirror, rows in adapt_record(
                        source, record, system_regions=system_regions
                    ).items():
                        pending[mirror].extend(rows)
                    if source == "mapSolarSystems":
                        system_id, regions = system_region_map(record)
                        system_regions[system_id] = regions
                    if sum(len(rows) for rows in pending.values()) >= STAGE_BATCH:
                        _flush(stage, pending)
                        pending = defaultdict(list)
                _flush(stage, pending)
                stage.commit()
                if cancel_check and cancel_check():
                    raise ImportCancelled
            stage.close()
            counts = _swap(
                db_path,
                Path(tmp) / "staged.sqlite",
                swapped,
                base_url=base_url,
                manifest=manifest,
                versions=versions,
            )
        finally:
            stage.close()
    return counts


def _swap(
    db_path: Path,
    stage_path: Path,
    swapped: list[str],
    *,
    base_url: str,
    manifest: dict,
    versions: dict[str, str],
) -> dict[str, int]:
    """The atomic finish: one live transaction replaces each changed
    mirror table from its staged twin and stamps sde_meta. A failure
    rolls back to the previous mirror; unchanged tables are never
    touched. sde_meta is UPDATED in place (never dropped), so the
    check history and pause flag survive imports."""
    # The meta columns must exist before the transactional update;
    # this call is a pure read when they already do (the
    # admin-page-normalization pattern).
    ensure_sde_meta(db_path)
    con = sqlite3.connect(db_path, isolation_level=None)
    try:
        con.execute("ATTACH DATABASE ? AS staged", (str(stage_path),))
        try:
            con.execute("BEGIN")
            for mirror in swapped:
                # Schema-QUALIFIED drop, always: this SQLite's
                # unqualified DROP TABLE IF EXISTS resolves into the
                # attached database when main lacks the table — it
                # deletes the staged twin mid-swap (3.51.2, found the
                # hard way). main.<table> pins the drop to the
                # database being replaced.
                con.execute(f"DROP TABLE IF EXISTS main.{mirror}")
                con.execute(f"CREATE TABLE {mirror} AS SELECT * FROM staged.{mirror}")
            con.execute(
                f"UPDATE {META_TABLE} SET release = ?, source_url = ?, "
                "imported_at = ?, table_versions = ? WHERE id = 1",
                (
                    manifest["release"],
                    base_url,
                    datetime.now(UTC)
                    .replace(tzinfo=None)
                    .isoformat(sep=" ", timespec="seconds"),
                    json.dumps(versions),
                ),
            )
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        finally:
            con.execute("DETACH DATABASE staged")
        return {
            mirror: _count(con, mirror)
            for mirror in swapped
        }
    finally:
        con.close()


def _count(con: sqlite3.Connection, table: str) -> int:
    try:
        return con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    except sqlite3.OperationalError:
        return -1  # not imported yet


# --- The meta read/write surface ------------------------------------------------------


def sde_info(db_path: Path) -> tuple[dict[str, str | None] | None, dict[str, int]]:
    """(sde_meta row as a dict, per-table counts) for the info and
    admin pages. Tolerates an older sde_meta schema (new fields read
    as None until the first new-source import normalizes them; the
    zip-era `version` reads as the release so an old import still
    names its date)."""
    if not db_path.exists():
        return None, {mirror: -1 for mirror in MIRROR_TABLES}
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        meta_row = None
        for columns in (
            "release, version, source_url, imported_at, "
            "last_checked_at, check_status, check_detail, paused",
            "version, source_url, imported_at, "
            "last_checked_at, check_status, check_detail, paused",
            "version, source_url, imported_at, "
            "last_checked_at, check_status, check_detail",  # pre-pause schema
            "version, source_url, imported_at",  # pre-check schema
        ):
            try:
                meta_row = con.execute(
                    f"SELECT {columns} FROM {META_TABLE} WHERE id = 1"
                ).fetchone()
                break
            except sqlite3.OperationalError:
                continue
        meta = None
        if meta_row is not None:
            meta = {
                "release": meta_row[0] if meta_row[0] is not None else meta_row[1],
                "source_url": meta_row[2],
                "imported_at": meta_row[3],
                "last_checked_at": meta_row[4] if len(meta_row) > 4 else None,
                "check_status": meta_row[5] if len(meta_row) > 5 else None,
                "check_detail": meta_row[6] if len(meta_row) > 6 else None,
                "paused": bool(meta_row[7]) if len(meta_row) > 7 else False,
            }
        counts = {mirror: _count(con, mirror) for mirror in MIRROR_TABLES}
        return meta, counts
    finally:
        con.close()


def _read_paused(con: sqlite3.Connection) -> bool:
    """The pause flag from an existing sde_meta, if present."""
    try:
        columns = {row[1] for row in con.execute(f"PRAGMA table_info({META_TABLE})")}
    except sqlite3.OperationalError:
        return False
    if "paused" not in columns:
        return False
    row = con.execute(f"SELECT paused FROM {META_TABLE} WHERE id = 1").fetchone()
    return bool(row and row[0])


def ensure_sde_meta(db_path: Path) -> None:
    """Normalize an existing sde_meta to the current shape (adds the
    check, pause, release, and table-versions columns, creates the
    row). The import updates the row in place; this covers databases
    whose last import predates the newer fields.

    Reads first (2026-12-12: the SDE admin page 500ed whenever the
    write lock was held — a once-per-view INSERT OR IGNORE made every
    page load a writer): an already-current table is a pure read, and
    only an actual normalization opens the write connection, with a
    busy timeout long enough to ride out the scheduler's sync
    transactions. Callers still treat a lock failure as a degradation
    (the info read tolerates the older shapes), never a crash."""
    META_COLUMNS = {
        "id", "version", "source_url", "imported_at", "last_checked_at",
        "check_status", "check_detail", "paused", "release", "table_versions",
    }
    ADD_COLUMNS = (
        ("last_checked_at", "TEXT"),
        ("check_status", "TEXT"),
        ("check_detail", "TEXT"),
        ("paused", "INTEGER DEFAULT 0"),
        ("release", "TEXT"),
        ("table_versions", "TEXT"),
    )
    if not db_path.exists():
        has_row = False  # the write path below creates the database file
    else:
        probe = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            try:
                columns = {
                    row[1] for row in probe.execute(f"PRAGMA table_info({META_TABLE})")
                }
                has_row = (
                    META_COLUMNS.issubset(columns)
                    and probe.execute(
                        f"SELECT 1 FROM {META_TABLE} WHERE id = 1"
                    ).fetchone() is not None
                )
            except sqlite3.OperationalError:
                has_row = False
            if has_row:
                return  # already current — nothing to write
        finally:
            probe.close()

    con = sqlite3.connect(db_path, isolation_level=None, timeout=15)
    try:
        try:
            columns = {row[1] for row in con.execute(f"PRAGMA table_info({META_TABLE})")}
        except sqlite3.OperationalError:
            columns = set()
        if not columns:
            con.execute(
                f"CREATE TABLE IF NOT EXISTS {META_TABLE} ("
                "id INTEGER PRIMARY KEY, version TEXT, source_url TEXT, "
                "imported_at TEXT, last_checked_at TEXT, check_status TEXT, "
                "check_detail TEXT, paused INTEGER DEFAULT 0, release TEXT, "
                "table_versions TEXT)"
            )
        else:
            for column, kind in ADD_COLUMNS:
                if column not in columns:
                    con.execute(
                        f"ALTER TABLE {META_TABLE} ADD COLUMN {column} {kind}"
                    )
        con.execute(f"INSERT OR IGNORE INTO {META_TABLE} (id) VALUES (1)")
    finally:
        con.close()


def import_exists(db_path: Path) -> bool:
    """True once an SDE set has been imported — the background loop only
    maintains an existing mirror; the initial import is the
    administrator's call (Import now or the CLI)."""
    if not db_path.exists():
        return False
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        try:
            row = con.execute(
                f"SELECT imported_at FROM {META_TABLE} WHERE id = 1"
            ).fetchone()
        except sqlite3.OperationalError:
            return False
        return row is not None and row[0] is not None
    finally:
        con.close()


def is_paused(db_path: Path) -> bool:
    """True when the administrator paused automatic imports."""
    if not db_path.exists():
        return False
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return _read_paused(con)
    finally:
        con.close()


def set_paused(db_path: Path, value: bool) -> None:
    ensure_sde_meta(db_path)
    con = sqlite3.connect(db_path, isolation_level=None)
    try:
        con.execute(
            f"UPDATE {META_TABLE} SET paused = ? WHERE id = 1",
            (1 if value else 0,),
        )
    finally:
        con.close()


def record_check(db_path: Path, *, status: str, detail: str | None = None) -> None:
    """Stamp the check outcome onto sde_meta (creating the row/table when
    needed, so even a never-imported database records its checks)."""
    ensure_sde_meta(db_path)
    con = sqlite3.connect(db_path, isolation_level=None)
    try:
        con.execute(
            f"UPDATE {META_TABLE} SET last_checked_at = ?, check_status = ?, "
            "check_detail = ? WHERE id = 1",
            (
                datetime.now(UTC)
                .replace(tzinfo=None)
                .isoformat(sep=" ", timespec="seconds"),
                status,
                detail,
            ),
        )
    finally:
        con.close()


def check_due(db_path: Path, interval_hours: int) -> bool:
    """True when no check has run within the interval — the 'at most once
    a day' gate for the background loop (restarts don't reset it)."""
    if not db_path.exists():
        return True
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        try:
            row = con.execute(
                f"SELECT last_checked_at FROM {META_TABLE} WHERE id = 1"
            ).fetchone()
        except sqlite3.OperationalError:
            return True
    finally:
        con.close()
    if row is None or row[0] is None:
        return True
    try:
        checked = datetime.fromisoformat(row[0])
    except ValueError:
        return True
    return datetime.now(UTC).replace(tzinfo=None) - checked >= timedelta(
        hours=interval_hours
    )


def import_in_progress() -> bool:
    """Whether a check/import is running right now (in-process flag)."""
    return _import_running.is_set()


# --- The check: manifest compare → selective import -----------------------------------


def check_and_import(
    db_path: Path,
    *,
    base_url: str,
    user_agent: str,
    force: bool = False,
) -> str:
    """The admin-section check: fetch the manifest, compare per-table
    versions with the stored import, and (re)build the changed tables
    — unchanged tables skip download entirely. The comparison is
    honored unless `force` (the Import now button — the initial
    import on a fresh deployment, or a manual refresh, re-imports
    everything); only the background loop's interval gate decides
    WHEN to check automatically. Returns "up-to-date", "completed",
    "cancelled", "failed", or "in-progress" when another check holds
    the lock. The check timestamp is stamped at the START of the
    attempt, so a killed attempt still backs off for the interval."""
    if not _import_lock.acquire(blocking=False):
        return "in-progress"
    _import_running.set()
    _cancel_requested.clear()
    try:
        record_check(db_path, status="in-progress")
        if _cancel_pending():
            record_check(db_path, status="cancelled")
            return "cancelled"
        try:
            manifest = fetch_manifest(base_url, user_agent=user_agent)
        except (httpx.HTTPError, RuntimeError) as exc:
            record_check(
                db_path, status="failed", detail=f"Manifest unavailable: {exc}"
            )
            return "failed"
        if _cancel_pending():
            record_check(db_path, status="cancelled")
            return "cancelled"
        changed = changed_sources(db_path, manifest)
        if not changed and not force:
            record_check(db_path, status="up-to-date")
            return "up-to-date"
        import_release(
            db_path,
            base_url=base_url,
            manifest=manifest,
            sources=changed if not force else import_all_sources(manifest),
            user_agent=user_agent,
            cancel_check=_cancel_pending,
        )
        record_check(db_path, status="completed")
        return "completed"
    except ImportCancelled:
        record_check(db_path, status="cancelled", detail="stopped by administrator")
        return "cancelled"
    except Exception as exc:  # the loop must survive anything
        record_check(db_path, status="failed", detail=str(exc)[:500])
        return "failed"
    finally:
        _import_running.clear()
        _import_lock.release()


def import_all_sources(manifest: dict) -> set[str] | None:
    """`force`'s source set: every consumed table the manifest lists.
    None-handling stays with the caller (check_and_import passes the
    set explicitly)."""
    return {name for name in SOURCE_TABLES if name in manifest.get("tables", {})}


def clear_stale_check(db_path: Path) -> None:
    """A persisted in-progress status can only come from a previous
    process killed mid-check (a restart during the download). It reads
    as failed so the page never shows a phantom running import; the
    last-checked timestamp keeps the interval backoff, and the admin
    button recovers immediately."""
    if not db_path.exists():
        return
    con = sqlite3.connect(db_path, isolation_level=None)
    try:
        try:
            row = con.execute(
                f"SELECT check_status FROM {META_TABLE} WHERE id = 1"
            ).fetchone()
        except sqlite3.OperationalError:
            return
        if row is not None and row[0] == "in-progress":
            con.execute(
                f"UPDATE {META_TABLE} SET check_status = 'failed', "
                "check_detail = 'interrupted by a restart' WHERE id = 1"
            )
    finally:
        con.close()


async def sde_check_loop(settings) -> None:
    """Background SDE check: poll hourly, run the check at most once per
    configured interval (persisted gate — restarts don't reset it). The
    loop only MAINTAINS an existing mirror: a fresh deployment waits for
    the administrator's initial import (Import now or the CLI), and a
    paused system skips checks entirely. A changed manifest version
    streams only the changed tables — in a worker thread so the event
    loop never blocks on the download."""
    db_path = resolve_db_path(settings.database_url)
    clear_stale_check(db_path)
    while True:
        try:
            if (
                import_exists(db_path)
                and not is_paused(db_path)
                and not maintenance_mode()
                and check_due(db_path, settings.sde_check_interval_hours)
            ):
                status = await asyncio.to_thread(
                    check_and_import,
                    db_path,
                    base_url=settings.sde_base_url,
                    user_agent=settings.esi_user_agent,
                )
                logger.info("SDE check: %s", status)
        except Exception:
            logger.exception("SDE check tick failed")
        await asyncio.sleep(CHECK_POLL_SECONDS)


# --- The CLI ---------------------------------------------------------------------------


def _run_import(args: argparse.Namespace) -> int:
    settings = get_settings()
    db_path = resolve_db_path(settings.database_url)
    base_url = args.base_url or settings.sde_base_url

    # Change detection first: the manifest costs one small request;
    # unchanged versions mean the latest release is already loaded.
    try:
        manifest = fetch_manifest(base_url, user_agent=settings.esi_user_agent)
    except (httpx.HTTPError, RuntimeError) as exc:
        raise SystemExit(f"Manifest unavailable: {exc}") from exc
    changed = changed_sources(db_path, manifest)
    if not args.force and not changed:
        meta, _ = sde_info(db_path)
        print(
            f"Already up to date (release {meta['release'] or 'unknown'}, "
            f"imported {meta['imported_at']}) — use --force to re-import."
        )
        return 0
    if args.force:
        sources = import_all_sources(manifest)
        print(f"forced re-import of every table (release {manifest['release']}) …")
    else:
        sources = changed
        print(
            f"release {manifest['release']}: "
            f"{len(sources)} changed table(s) — {', '.join(sorted(sources))}"
        )
    print(f"staging into {db_path} …")
    counts = import_release(
        db_path,
        base_url=base_url,
        manifest=manifest,
        sources=sources,
        user_agent=settings.esi_user_agent,
    )
    for mirror in sorted(counts):
        print(f"  {mirror}: {counts[mirror]:,}")
    print("done.")
    return 0


def _run_info(_args: argparse.Namespace) -> int:
    db_path = resolve_db_path(get_settings().database_url)
    meta, counts = sde_info(db_path)
    if meta is None:
        print("No SDE data imported yet — run `python -m app.sde import`.")
        return 1
    print(f"release:    {meta['release'] or 'unknown'}")
    print(f"source:     {meta['source_url']}")
    print(f"imported:   {meta['imported_at']}")
    for mirror, count in counts.items():
        print(f"  {mirror}: {count:,}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.sde",
        description="Import EVE SDE recipe data into the sde_* tables.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_import = sub.add_parser("import", help="download and load the SDE")
    p_import.add_argument(
        "--base-url",
        default=None,
        help="SDE API base URL (default: settings.sde_base_url)",
    )
    p_import.add_argument(
        "--force",
        action="store_true",
        help="re-import every table even when the manifest is unchanged",
    )
    sub.add_parser("info", help="show the loaded SDE set")
    args = parser.parse_args(argv)

    if args.command == "import":
        return _run_import(args)
    return _run_info(args)


if __name__ == "__main__":
    raise SystemExit(main())
