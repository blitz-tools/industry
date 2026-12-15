"""Admin SDE check tests: the change-detection engine (up-to-date,
changed-version selective re-import, unavailable manifest), the
interval gate the background loop honors across restarts, and the
admin page/button.

The engine is exercised end to end against the source fixture
(tests/sde_source.py) served over mocked HTTP — the same path the
background loop and the Check now button take."""

import asyncio
import sqlite3
import time
from urllib.parse import parse_qs, urlparse

import respx

from app.sde import (
    check_and_import,
    check_due,
    ensure_sde_meta,
    record_check,
    request_cancel,
    sde_info,
)
from tests import sde_source
from tests.conftest import token_response

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"


def _import_all(db_path) -> str:
    return check_and_import(
        db_path, base_url=sde_source.BASE_URL, user_agent="test"
    )


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response(name="Alpha Pilot"))
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


@respx.mock
def test_ensure_meta_is_read_only_when_current(tmp_path):
    """The 2026-12-12 incident: ensure_sde_meta ran an INSERT OR IGNORE
    on every admin-page view, so any held write lock (a wedged worker
    connection) 500ed the page. A current sde_meta must make the call a
    pure read — a held write transaction neither blocks it nor is
    waited on."""
    db_path = tmp_path / "sde.db"
    ensure_sde_meta(db_path)  # the write path creates the current shape

    holder = sqlite3.connect(db_path)
    holder.execute("BEGIN IMMEDIATE")
    try:
        started = time.perf_counter()
        ensure_sde_meta(db_path)
        assert time.perf_counter() - started < 1.0  # no busy-timeout wait
    finally:
        holder.execute("ROLLBACK")
        holder.close()


@respx.mock
async def test_admin_sde_page_renders_under_a_held_write_lock(
    client, app, tmp_path
):
    """The admin page renders while another connection holds the
    database's write lock: the readonly fast path needs no write, and
    sde_info's schema tolerance covers anything the (deferred, if ever
    needed) normalization would have fixed. This is the regression
    shape of the 2026-12-12 crash — a page view is never a writer."""
    db_path = tmp_path / "target.db"
    ensure_sde_meta(db_path)
    record_check(db_path, status="completed")
    app.state.settings = app.state.settings.model_copy(
        update={"database_url": f"sqlite+aiosqlite:///{db_path}"}
    )
    await _login(client)

    holder = sqlite3.connect(db_path)
    holder.execute("BEGIN IMMEDIATE")
    try:
        response = await client.get("/admin/sde")
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert response.status_code == 200
    assert "SDE Data" in response.text


@respx.mock
def test_check_up_to_date(tmp_path):
    """A manifest matching the stored import reports up-to-date — no
    table stream opens, but the check is recorded."""
    db_path = tmp_path / "target.db"
    routes = sde_source.serve(sde_source.manifest())
    _import_all(db_path)
    streams_before = routes["types"].call_count

    status = check_and_import(
        db_path, base_url=sde_source.BASE_URL, user_agent="test"
    )

    assert status == "up-to-date"
    meta, counts = sde_info(db_path)
    assert meta["check_status"] == "up-to-date"
    assert meta["last_checked_at"] is not None
    assert routes["types"].call_count == streams_before
    assert counts["sde_invTypes"] == 3


@respx.mock
def test_check_detects_change_and_reimports(tmp_path):
    """A changed table version triggers the selective re-import: the
    changed table's mirror is replaced, provenance and check status
    land."""
    db_path = tmp_path / "target.db"
    routes = sde_source.serve(sde_source.manifest())
    _import_all(db_path)

    manifest = sde_source.manifest(versions={"types": "v2-types"})
    routes["manifest"].respond(json=manifest)
    routes["types"].respond(
        text=sde_source.jsonl_text("types")
        + '{"typeID": 99, "name": {"en": "New Type"}, "published": true}\n'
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
            "SELECT release FROM sde_meta WHERE id = 1"
        ).fetchone()[0] == sde_source.RELEASE
    finally:
        con.close()
    meta, counts = sde_info(db_path)
    assert meta["check_status"] == "completed"
    assert counts["sde_invTypes"] == 4


@respx.mock
def test_check_failed_when_manifest_unavailable(tmp_path):
    db_path = tmp_path / "target.db"
    respx.get(f"{sde_source.BASE_URL}/latest/").respond(status_code=404)

    status = check_and_import(
        db_path, base_url=sde_source.BASE_URL, user_agent="test"
    )

    assert status == "failed"
    meta, _ = sde_info(db_path)
    assert meta["check_status"] == "failed"
    assert "unavailable" in meta["check_detail"]
    # The check still counts: the interval gate backs off.
    assert meta["last_checked_at"] is not None


def test_check_due_interval_gate(tmp_path):
    """The persisted last-checked timestamp gates the loop — a recent
    check is not due, a stale one is, and restarts can't reset it."""
    db_path = tmp_path / "target.db"
    assert check_due(db_path, 24)  # nothing checked yet

    record_check(db_path, status="up-to-date")
    assert not check_due(db_path, 24)
    assert check_due(db_path, 0)  # zero interval: always due

    # A stale timestamp is due again.
    con = sqlite3.connect(db_path)
    con.execute("UPDATE sde_meta SET last_checked_at = '2020-01-01 00:00:00'")
    con.commit()
    con.close()
    assert check_due(db_path, 24)


@respx.mock
async def test_admin_sde_page(client, app, tmp_path):
    await _login(client)
    db_path = tmp_path / "target.db"
    sde_source.serve(sde_source.manifest())
    _import_all(db_path)
    app.state.settings = app.state.settings.model_copy(
        update={"database_url": f"sqlite+aiosqlite:///{db_path}"}
    )

    response = await client.get("/admin/sde")
    assert response.status_code == 200
    assert "SDE Data" in response.text
    assert "Last checked:" in response.text
    assert "import completed" in response.text
    assert sde_source.RELEASE in response.text
    assert "sde_invTypes" in response.text
    # The nav carries the Admin group with SDE Data active.
    assert 'href="/admin/sde" class="active"' in response.text


@respx.mock
async def test_admin_sde_check_button(client, app, tmp_path):
    await _login(client)
    db_path = tmp_path / "target.db"
    sde_source.serve(sde_source.manifest())
    _import_all(db_path)
    app.state.settings = app.state.settings.model_copy(
        update={
            "database_url": f"sqlite+aiosqlite:///{db_path}",
            "sde_base_url": sde_source.BASE_URL,
        }
    )

    response = await client.post("/admin/sde/check", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/sde"

    # The background task runs the check; give it a beat to land.
    meta = None
    for _ in range(50):
        await asyncio.sleep(0.05)
        meta, _ = sde_info(db_path)
        if meta and meta["check_status"] in ("up-to-date", "completed", "failed"):
            break
    assert meta["check_status"] == "up-to-date"
    assert meta["last_checked_at"] is not None


@respx.mock
def test_import_now_forces_reimport(tmp_path):
    """Import now bypasses the version comparison: even a matching
    manifest re-streams and re-imports every table (the initial-import
    and manual-refresh path)."""
    db_path = tmp_path / "target.db"
    routes = sde_source.serve(sde_source.manifest())
    _import_all(db_path)
    calls_after_import = {
        table: routes[table].call_count
        for table in routes
        if table != "manifest"
    }

    status = check_and_import(
        db_path, base_url=sde_source.BASE_URL, user_agent="test", force=True
    )

    assert status == "completed"
    meta, _ = sde_info(db_path)
    assert meta["check_status"] == "completed"
    for table, calls in calls_after_import.items():
        assert routes[table].call_count == calls + 1


@respx.mock
def test_stop_cancels_during_stream(tmp_path):
    """A stop request lands between jsonl lines: the running check
    records a cancelled status and leaves the previous mirror
    intact."""
    import threading

    db_path = tmp_path / "target.db"
    routes = sde_source.serve(sde_source.manifest())
    _import_all(db_path)

    manifest = sde_source.manifest(versions={"types": "v2-types"})
    routes["manifest"].respond(json=manifest)

    def slow_content():
        text = sde_source.jsonl_text("types")
        yield text[:64].encode()
        time.sleep(1.5)  # the stop lands while this is pending
        yield text[64:].encode()

    routes["types"].respond(content=slow_content())
    threading.Timer(0.3, request_cancel).start()

    status = check_and_import(
        db_path, base_url=sde_source.BASE_URL, user_agent="test"
    )

    assert status == "cancelled"
    meta, counts = sde_info(db_path)
    assert meta["check_status"] == "cancelled"
    assert "stopped" in meta["check_detail"]
    # The previous mirror is untouched.
    assert counts["sde_invTypes"] == 3


@respx.mock
def test_pause_and_import_exists_gating(tmp_path):
    """The loop only maintains an existing mirror: no import yet means
    no automatic checks, and the pause flag stops them entirely. The
    flag also survives a re-import."""
    from app.sde import import_exists, is_paused, set_paused

    db_path = tmp_path / "target.db"
    assert not import_exists(db_path)  # fresh deployment: admin's call

    sde_source.serve(sde_source.manifest())
    _import_all(db_path)
    assert import_exists(db_path)

    set_paused(db_path, True)
    assert is_paused(db_path)

    # The pause flag is administrator state — a re-import keeps it.
    check_and_import(
        db_path, base_url=sde_source.BASE_URL, user_agent="test", force=True
    )
    assert is_paused(db_path)

    set_paused(db_path, False)
    assert not is_paused(db_path)


@respx.mock
async def test_admin_import_pause_stop_routes(client, app, tmp_path):
    await _login(client)
    db_path = tmp_path / "target.db"
    sde_source.serve(sde_source.manifest())
    _import_all(db_path)
    app.state.settings = app.state.settings.model_copy(
        update={
            "database_url": f"sqlite+aiosqlite:///{db_path}",
            "sde_base_url": sde_source.BASE_URL,
        }
    )

    # Pause / resume toggle.
    response = await client.post("/admin/sde/pause", follow_redirects=False)
    assert response.status_code == 303
    from app.sde import is_paused

    assert is_paused(db_path)
    response = await client.post("/admin/sde/pause", follow_redirects=False)
    assert response.status_code == 303
    assert not is_paused(db_path)

    # Import now: forced — completes even though the manifest matches.
    response = await client.post("/admin/sde/import", follow_redirects=False)
    assert response.status_code == 303
    meta = None
    for _ in range(50):
        await asyncio.sleep(0.05)
        meta, _ = sde_info(db_path)
        if meta and meta["check_status"] in ("completed", "failed"):
            break
    assert meta["check_status"] == "completed"

    # Stop with nothing running: harmless no-op.
    response = await client.post("/admin/sde/stop", follow_redirects=False)
    assert response.status_code == 303
