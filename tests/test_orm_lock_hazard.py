"""#226's sweep, pinned: long-lived ORM objects across mid-fetch
rollbacks.

The hazard class (the live 2026-12-08 /corp/assets 500, fixed at the
observed instance by PR #218's CacheEntry): the shared session rolls
back mid-fetch on SQLite's 'database is locked' — the rate-limit
telemetry or ETag store of any page — and a rollback expires EVERY
loaded instance regardless of expire_on_commit=False. The next
attribute read lazy-loads outside greenlet context: MissingGreenlet,
an anonymous 500.

The sweep's three layers, one test each:

- The class itself: a rollback expires; the read raises (this is what
  every snapshot below prevents, and what the guard diagnoses when a
  holder slips through).
- The snapshot recipe — the sync flows' facts (ids, names, scope
  grants) read ONCE while warm, survived mid-pass rollbacks at the
  sites the sweep fixed.
- The guard: an expired-instance read reaching a request degrades to
  a plain 500 with the OFFENDING ATTRIBUTE NAMED in the log — the
  next instance of the class diagnoses itself.

Out of scope by the sweep's recording: the general error-handling
pass (failure modes reading as their cause), and the residual
token-path reads a mid-pass rollback still breaks (the ESI client's
own character_id/token reads — the guard's, not a snapshot's, job
until the owner calls retry semantics).
"""

import asyncio
import logging
from urllib.parse import parse_qs, urlparse

import pytest
import respx
from sqlalchemy import select
from sqlalchemy.exc import StatementError

import app.esi.assets as esi_assets
import app.routes.character as character_module
from app.esi.assets import (
    KIND_CORP_ASSETS,
    CharacterSync,
    _sync_one_character,
    sync_corporation,
)
from app.main import _wraps_greenlet
from app.models import Character
from tests.conftest import token_response
from tests.test_assets_sync import (
    _make_esi,
    _make_resolver,
    _seed_character,
)
from tests.test_corp_assets import (
    ALPHA,
    CORP_ASSETS_URL,
    _mock_roles,
    _seed_main,
)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"


async def test_rollback_expires_and_the_read_raises(db_session):
    """The hazard class, pinned at its root: a rollback under an open
    transaction expires every loaded instance (expire_on_commit is
    irrelevant to rollbacks), and the next attribute read lazy-loads
    outside greenlet context — the ORM loader WRAPS the greenlet error
    in a StatementError (the guard's dual registration mirrors this).
    This is the failure every snapshot in the sweep prevents. The load
    must be a real SELECT: the identity-map get() hit opens no
    transaction, and a rollback with none open expires nothing."""
    seeded = await _seed_character(db_session)
    loaded = (
        (
            await db_session.execute(
                select(Character).where(
                    Character.character_id == seeded.character_id
                )
            )
        )
        .scalars()
        .one()
    )
    assert loaded.name == "Test Pilot"  # warm read, before the rollback
    # What a locked telemetry/ETag write's failure path does mid-fetch:
    await db_session.rollback()
    with pytest.raises(StatementError, match="MissingGreenlet") as raised:
        _ = loaded.name
    assert _wraps_greenlet(raised.value)


@respx.mock
async def test_rearm_outcomes_read_the_snapshot_through_rollback(
    monkeypatch, app, db_session
):
    """The sweep's snapshot recipe, character side: a mid-fetch
    rollback during the first kind expires the loaded row, and the re-
    arm short-circuit's outcome reads (id, name per kind) survive via
    CharacterSync — the pre-sweep code read the ORM row here and
    raised."""
    seeded = await _seed_character(db_session)
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)

    async def rollback_then_reauth(db, esi, resolver, character, cs):
        await db.rollback()  # the injected mid-fetch lock-rollback
        return esi_assets.SyncOutcome(cs.character_id, cs.name, "reauth")

    monkeypatch.setattr(
        esi_assets, "_sync_character_assets", rollback_then_reauth
    )
    # A real SELECT: the identity-map get() hit opens no transaction,
    # and the stub's rollback under none open would expire nothing —
    # the load must autobegin so the injected rollback is a real one.
    loaded = (
        (
            await db_session.execute(
                select(Character).where(
                    Character.character_id == seeded.character_id
                )
            )
        )
        .scalars()
        .one()
    )
    cs = CharacterSync.from_character(loaded)
    outcomes = await _sync_one_character(db_session, esi, resolver, loaded, cs)
    # The reauth short-circuit: every remaining kind records its
    # outcome from the snapshot — no attribute read touches the
    # expired row. (Eight outcomes since the char-wallet kind joined
    # the pass, 2026-12-12.)
    assert [outcome.name for outcome in outcomes] == ["Test Pilot"] * 8
    assert {outcome.status for outcome in outcomes} == {"reauth"}


@respx.mock
async def test_corp_pass_completes_through_mid_pass_rollback(
    monkeypatch, app, db_session
):
    """The sweep's snapshot recipe, corporation side: the assets kind
    with a rollback injected at its telemetry tail (what a locked
    sync-run write does), the universe/name enrichment passes stubbed
    off the critical path (they are best-effort by contract), and the
    divisions gate reading main's grant — the pre-sweep code read the
    expired row there and raised; the snapshot completes the pass."""
    await _seed_main(db_session)  # grant holds corp-assets, NOT divisions
    _mock_roles(["Director"])
    respx.get(CORP_ASSETS_URL).respond(json=[], headers={"X-Pages": "1"})

    async def rollback_instead_of_recording(db, **kwargs):
        await db.rollback()

    async def noop(db, esi, resolver, *args, **kwargs):
        return None

    monkeypatch.setattr(esi_assets, "record_sync_run", rollback_instead_of_recording)
    monkeypatch.setattr(esi_assets, "_resolve_universe", noop)
    monkeypatch.setattr(esi_assets, "_sync_asset_names", noop)

    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    outcomes = await sync_corporation(
        db_session, esi, resolver=resolver, kinds=(KIND_CORP_ASSETS,)
    )
    assert outcomes is not None
    # The pass completed: the outcome (and its SyncOutcome literals)
    # came from the snapshot and plain values, never the expired row.
    assert outcomes[0].status == "synced"
    # The divisions gate read the snapshot too: no divisions scope is
    # the seeded grant's shape, so the enrichment was skipped - had it
    # read the expired row instead, it would have raised.
    assert "esi-corporations.read_divisions.v1" not in (
        await db_session.get(Character, ALPHA)
    ).scopes


@respx.mock
async def test_sync_route_preserves_the_filter_through_rollback(
    app, monkeypatch, client, db_session
):
    """The route-side holder (#226's named example, character form): a
    sync route reading the loaded rows after the pass — the redirect's
    known-id threading — snapshots the ids warm, so a mid-pass rollback
    never reaches the read. The old code read the expired rows."""
    seeded = await _seed_character(db_session)
    # The login's roster insert ids from the token — a token defaulting
    # to the same character_id as the seed would collide the PK and
    # fail the login; log in as a different id (1234 seeded, 999 logs).
    respx.post(SSO_TOKEN_URL).respond(
        json=token_response(character_id=999, name="Web Session")
    )
    login = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(login.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "x", "state": state})

    async def syncing_but_rolled_back(db, esi, characters, *, resolver):
        await db.rollback()  # the mid-pass rollback, injected
        return []

    monkeypatch.setattr(
        character_module, "sync_all_characters", syncing_but_rolled_back
    )
    response = await client.post(
        "/character/sync",
        data={"back": "/jobs", "char": str(seeded.character_id)},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert (
        response.headers["location"]
        == f"/jobs?char={seeded.character_id}&syncing=1"
    )
    # The pass runs in the background (#330): drain it so the
    # monkeypatched sync actually executed against the rolled-back
    # session — the survival contract.
    await asyncio.gather(*app.state.sync_tasks)
    app.state.sync_tasks.clear()


async def test_guard_names_the_offending_attribute(
    monkeypatch, caplog, client, db_session
):
    """The sweep's backstop: an expired-instance read reaching a
    request degrades to a plain 500 with the offending attribute named
    in the log — the next holder that slips through the snapshots
    diagnoses itself instead of 500ing anonymously."""
    seeded = await _seed_character(db_session)
    # A real SELECT autobegins — the rollback under it is a real one
    # and expires the row (the identity-map get() hit would open no
    # transaction and expire nothing). The handler then reads the
    # natural raise: the loader's StatementError-wrapped greenlet
    # error, the guard's dual registration's other face.
    loaded = (
        (
            await db_session.execute(
                select(Character).where(
                    Character.character_id == seeded.character_id
                )
            )
        )
        .scalars()
        .one()
    )
    await db_session.rollback()

    app = client._transport.app  # the client fixture's app owns the handler

    @app.get("/__hazard_probe")
    async def hazard_probe():
        return {"name": loaded.name}  # the expired read — the guard's case

    with caplog.at_level(logging.ERROR, logger="app.main"):
        response = await client.get("/__hazard_probe")
    assert response.status_code == 500
    assert any(
        "expired-ORM read" in record.message
        and "#226" in record.message
        and "name" in record.message
        for record in caplog.records
    )
