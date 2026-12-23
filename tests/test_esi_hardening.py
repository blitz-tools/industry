"""ESI client hardening tests: ETag caching, limiter pauses, back-off.

All sleeps go through the app fixture's FakeClock, so pauses are recorded,
never waited out. Directly-constructed clients (for exact backoff timing)
inject zero jitter.
"""

from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import respx
from sqlalchemy import select

from app.esi.client import ESIClient, ESIError, ESIUnparseableBodyError
from app.esi.etag import make_key, parse_http_date
from app.esi.limiter import ESILimiter
from app.models import Character, EsiCache
from tests.conftest import TEST_SETTINGS, token_response

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
WALLET_URL = "https://esi.test/latest/characters/1234/wallet/"
ASSETS_URL = "https://esi.test/latest/characters/1234/assets/"

PAST_EXPIRES = "Thu, 01 Jan 2026 00:00:00 GMT"
FUTURE_EXPIRES = "Wed, 01 Jan 2031 00:00:00 GMT"


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


def _make_client(app, db_session) -> ESIClient:
    """Direct client with zero jitter, for exact backoff assertions."""
    return ESIClient(
        app.state.http,
        TEST_SETTINGS,
        db_session,
        clock=app.state.esi_clock,
        limiter=app.state.esi_limiter,
        jitter=lambda: 0.0,
    )


async def _get_character(db_session) -> Character:
    character = await db_session.get(Character, 1234)
    assert character is not None
    return character


# --- ETag caching ---------------------------------------------------------


@respx.mock
async def test_second_call_sends_if_none_match(app, client, db_session):
    await _login(client)
    wallet = respx.get(WALLET_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                json=4321.5,
                headers={"ETag": '"wallet-v1"', "Expires": PAST_EXPIRES},
            ),
            httpx.Response(304, headers={"ETag": '"wallet-v1"'}),
        ]
    )
    esi = _make_client(app, db_session)
    character = await _get_character(db_session)
    path = "/characters/{character_id}/wallet/"

    # (2026-12-12) the wallet GET is driven through the client directly —
    # the dashboard render no longer fetches it (the char-wallet sync).
    assert await esi.get(character, path) == 4321.5
    assert await esi.get(character, path) == 4321.5

    assert wallet.call_count == 2
    assert wallet.calls.last.request.headers["If-None-Match"] == '"wallet-v1"'


@respx.mock
async def test_fresh_window_makes_no_request(app, client, db_session):
    await _login(client)
    wallet = respx.get(WALLET_URL).respond(json=99.0, headers={"Expires": FUTURE_EXPIRES})
    esi = _make_client(app, db_session)
    character = await _get_character(db_session)
    path = "/characters/{character_id}/wallet/"

    assert await esi.get(character, path) == 99.0
    assert await esi.get(character, path) == 99.0
    assert await esi.get(character, path) == 99.0
    assert wallet.call_count == 1  # the fresh window served the rest


@respx.mock
async def test_304_refreshes_expiry_window(app, client, db_session):
    await _login(client)
    wallet = respx.get(WALLET_URL).mock(
        side_effect=[
            httpx.Response(
                200, json=1.0, headers={"ETag": '"w"', "Expires": PAST_EXPIRES}
            ),
            httpx.Response(304, headers={"ETag": '"w"', "Expires": FUTURE_EXPIRES}),
        ]
    )
    esi = _make_client(app, db_session)
    character = await _get_character(db_session)
    path = "/characters/{character_id}/wallet/"

    assert await esi.get(character, path) == 1.0  # 200: store body + ETag
    assert await esi.get(character, path) == 1.0  # 304: revalidate, refresh
    assert await esi.get(character, path) == 1.0  # fresh window: no request
    assert wallet.call_count == 2


@respx.mock
async def test_stray_304_without_cache_refetches(app, client, db_session):
    await _login(client)
    wallet = respx.get(WALLET_URL).mock(
        side_effect=[
            httpx.Response(304, headers={"ETag": '"w"'}),
            httpx.Response(200, json=7.0),
        ]
    )
    esi = _make_client(app, db_session)
    character = await _get_character(db_session)

    result = await esi.get(character, "/characters/{character_id}/wallet/")
    assert result == 7.0
    assert wallet.call_count == 2


@respx.mock
async def test_mid_fetch_rollback_never_breaks_cached_reads(
    app, client, db_session, monkeypatch
):
    """The live 2026-12-08 /corp/assets 500: a mid-fetch SQLite lock
    made the rate-limit telemetry's commit_retrying_locked roll the
    shared session back — a rollback expires every loaded ORM instance
    regardless of expire_on_commit, so the 304 revalidation's read of
    the cached row's headers lazy-loaded outside greenlet context
    (MissingGreenlet). The cache read is a detached snapshot now: the
    row's values are taken once at load, and a rollback mid-fetch
    changes nothing the fetch still needs."""
    await _login(client)
    wallet = respx.get(WALLET_URL).mock(
        side_effect=[
            httpx.Response(
                200, json=1.0, headers={"ETag": '"w"', "Expires": PAST_EXPIRES}
            ),
            httpx.Response(304, headers={"ETag": '"w"', "Expires": FUTURE_EXPIRES}),
        ]
    )
    esi = _make_client(app, db_session)
    character = await _get_character(db_session)

    # Prime the cache with a lapsed window, so the second call
    # revalidates and takes the 304 path.
    assert await esi.get(character, "/characters/{character_id}/wallet/") == 1.0

    # The revalidating fetch hits a locked database: the telemetry
    # write rolls the session back mid-fetch (the expiry source).
    async def _locked_rollback(db, response, *, path, owner_id):
        await db.rollback()

    monkeypatch.setattr(
        "app.esi.client.record_rate_limit", _locked_rollback
    )
    assert await esi.get(character, "/characters/{character_id}/wallet/") == 1.0
    assert wallet.call_count == 2

    # The refreshed expiry window still landed: the third call serves
    # from the fresh window with no request. The character re-loads
    # first (production parity — a route loads its character per
    # request; the test's long-lived handle is what the rollback
    # expired, not anything the fetch itself still needed).
    character = await _get_character(db_session)
    assert await esi.get(character, "/characters/{character_id}/wallet/") == 1.0
    assert wallet.call_count == 2


@respx.mock
async def test_params_keying_produces_distinct_rows(app, client, db_session):
    await _login(client)
    respx.get(url__startswith=ASSETS_URL).respond(json=[])
    esi = _make_client(app, db_session)
    character = await _get_character(db_session)

    await esi.get(character, "/characters/{character_id}/assets/", params={"page": 1})
    await esi.get(character, "/characters/{character_id}/assets/", params={"page": 2})

    rows = (await db_session.execute(select(EsiCache))).scalars().all()
    assert sorted(r.params_json for r in rows) == ['{"page":1}', '{"page":2}']


def test_make_key_ignores_param_order():
    assert make_key(1, "/p", {"a": 1, "b": 2}) == make_key(1, "/p", {"b": 2, "a": 1})
    assert make_key(1, "/p", {"a": 1}) != make_key(2, "/p", {"a": 1})


def test_parse_http_date():
    parsed = parse_http_date("Thu, 01 Jan 2026 00:00:00 GMT")
    assert parsed is not None and parsed.year == 2026 and parsed.tzinfo is None
    assert parse_http_date(None) is None
    assert parse_http_date("garbage") is None


# --- Limiter and back-off -------------------------------------------------


@respx.mock
async def test_unparseable_200_retries_and_never_poisons_cache(
    app, db_session, fake_clock
):
    """A 200 whose body doesn't parse (live: ESI sent zero-length 200s
    on two contract-items requests, 2026-12-01) is transient — retried
    with backoff, and never cached (a stored empty body would re-raise
    on every fresh-window hit)."""
    prices = respx.get("https://esi.test/latest/markets/prices/").mock(
        side_effect=[
            httpx.Response(200, content=b""),
            httpx.Response(200, json=[{"type_id": 34, "adjusted_price": 2.7}]),
        ]
    )
    esi = _make_client(app, db_session)

    body = await esi.get_public("/markets/prices/")

    assert body == [{"type_id": 34, "adjusted_price": 2.7}]
    assert prices.call_count == 2  # the empty 200 was retried, not returned
    assert fake_clock.sleeps  # backoff ran between the attempts
    cached = (
        await db_session.execute(select(EsiCache))
    ).scalars().all()
    assert len(cached) == 1
    assert cached[0].body != ""  # only the parseable body was stored


@respx.mock
async def test_unparseable_200_gives_up_after_max_attempts(app, db_session):
    respx.get("https://esi.test/latest/markets/prices/").mock(
        return_value=httpx.Response(200, content=b"")
    )
    esi = _make_client(app, db_session)

    with pytest.raises(ESIUnparseableBodyError, match="unparseable body"):
        await esi.get_public("/markets/prices/")
    cached = (
        await db_session.execute(select(EsiCache))
    ).scalars().all()
    assert cached == []  # nothing poisoned the cache


@respx.mock
async def test_error_limit_pause_before_next_request(app, client, db_session, fake_clock):
    await _login(client)
    respx.get(WALLET_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                json=1.0,
                headers={
                    "X-Esi-Error-Limit-Remain": "10",
                    "X-Esi-Error-Limit-Reset": "30",
                },
            ),
            httpx.Response(200, json=2.0),
        ]
    )
    esi = _make_client(app, db_session)
    character = await _get_character(db_session)
    path = "/characters/{character_id}/wallet/"

    assert await esi.get(character, path) == 1.0
    assert fake_clock.sleeps == []  # nothing paused before the first request

    assert await esi.get(character, path) == 2.0
    # Remain <= floor paused us for Reset + skew.
    assert len(fake_clock.sleeps) == 1
    assert 30 <= fake_clock.sleeps[0] <= 32


@respx.mock
async def test_420_sets_global_pause_from_reset(app, client, db_session, fake_clock):
    await _login(client)
    wallet = respx.get(WALLET_URL).mock(
        side_effect=[
            httpx.Response(420, headers={"X-Esi-Error-Limit-Reset": "20"}),
            httpx.Response(200, json=3.0),
        ]
    )
    esi = _make_client(app, db_session)
    character = await _get_character(db_session)

    assert await esi.get(character, "/characters/{character_id}/wallet/") == 3.0
    assert wallet.call_count == 2
    assert len(fake_clock.sleeps) == 1
    assert 20 <= fake_clock.sleeps[0] <= 22


@respx.mock
async def test_429_respects_retry_after(app, client, db_session, fake_clock):
    await _login(client)
    respx.get(WALLET_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "5"}),
            httpx.Response(200, json=4.0),
        ]
    )
    esi = _make_client(app, db_session)
    character = await _get_character(db_session)
    assert await esi.get(character, "/characters/{character_id}/wallet/") == 4.0
    assert len(fake_clock.sleeps) == 1
    assert 5 <= fake_clock.sleeps[0] <= 7


@respx.mock
async def test_429_without_headers_uses_default_pause(
    app, client, db_session, fake_clock
):
    await _login(client)
    respx.get(WALLET_URL).mock(
        side_effect=[httpx.Response(429), httpx.Response(200, json=4.0)]
    )
    esi = _make_client(app, db_session)
    character = await _get_character(db_session)
    assert await esi.get(character, "/characters/{character_id}/wallet/") == 4.0
    assert len(fake_clock.sleeps) == 1
    assert 4 <= fake_clock.sleeps[0] <= 8


@respx.mock
async def test_5xx_exponential_backoff_then_success(app, client, db_session, fake_clock):
    await _login(client)
    wallet = respx.get(WALLET_URL).mock(
        side_effect=[
            httpx.Response(503),
            httpx.Response(503),
            httpx.Response(200, json=5.0),
        ]
    )
    esi = _make_client(app, db_session)
    character = await _get_character(db_session)

    result = await esi.get(character, "/characters/{character_id}/wallet/")
    assert result == 5.0
    assert wallet.call_count == 3
    assert fake_clock.sleeps == [0.5, 1.0]  # base * 2**attempt, zero jitter


@respx.mock
async def test_persistent_5xx_gives_up_after_max_attempts(
    app, client, db_session, fake_clock
):
    await _login(client)
    wallet = respx.get(WALLET_URL).respond(status_code=503)
    esi = _make_client(app, db_session)
    character = await _get_character(db_session)

    with pytest.raises(ESIError, match="gave up"):
        await esi.get(character, "/characters/{character_id}/wallet/")
    assert wallet.call_count == 4


@respx.mock
async def test_client_error_never_retries(app, client, db_session, fake_clock):
    await _login(client)
    wallet = respx.get(WALLET_URL).respond(status_code=404, json={"error": "not found"})
    esi = _make_client(app, db_session)
    character = await _get_character(db_session)

    with pytest.raises(ESIError, match="404"):
        await esi.get(character, "/characters/{character_id}/wallet/")
    assert wallet.call_count == 1
    assert fake_clock.sleeps == []


@respx.mock
async def test_mid_flight_401_refreshes_token_and_retries(app, client, db_session):
    await _login(client)
    respx.post(SSO_TOKEN_URL).respond(
        json={"access_token": "A2", "refresh_token": "R2", "expires_in": 1199}
    )
    wallet = respx.get(WALLET_URL).mock(
        side_effect=[
            httpx.Response(401, json={"error": "invalid_token"}),
            httpx.Response(200, json=6.0),
        ]
    )
    esi = _make_client(app, db_session)
    character = await _get_character(db_session)

    assert await esi.get(character, "/characters/{character_id}/wallet/") == 6.0
    assert wallet.call_count == 2
    assert wallet.calls.last.request.headers["Authorization"] == "Bearer A2"


# --- Limiter unit tests ---------------------------------------------------


def test_limiter_observes_error_limit_headers(fake_clock):
    limiter = ESILimiter(fake_clock)
    limiter.observe(
        httpx.Response(
            200,
            headers={"X-Esi-Error-Limit-Remain": "5", "X-Esi-Error-Limit-Reset": "45"},
        )
    )
    assert fake_clock.sleeps == []  # observing alone does not sleep


async def test_limiter_waits_for_global_pause(fake_clock):
    limiter = ESILimiter(fake_clock)
    limiter.observe(
        httpx.Response(
            200,
            headers={"X-Esi-Error-Limit-Remain": "5", "X-Esi-Error-Limit-Reset": "45"},
        )
    )
    await limiter.wait_if_paused()
    assert len(fake_clock.sleeps) == 1
    assert 45 <= fake_clock.sleeps[0] <= 47


async def test_limiter_group_pause_is_not_global(fake_clock):
    limiter = ESILimiter(fake_clock)
    limiter.observe(
        httpx.Response(
            200,
            headers={
                "X-Ratelimit-Group": "assets",
                "X-Ratelimit-Remaining": "3",
            },
        )
    )
    # A different group (and the global check) must not wait.
    await limiter.wait_if_paused("wallets")
    await limiter.wait_if_paused()
    assert fake_clock.sleeps == []
    # The paused group does wait.
    await limiter.wait_if_paused("assets")
    assert len(fake_clock.sleeps) == 1


def test_limiter_tolerates_missing_and_garbage_headers(fake_clock):
    limiter = ESILimiter(fake_clock)
    limiter.observe(httpx.Response(200))  # no headers at all
    limiter.observe(httpx.Response(200, headers={"X-Esi-Error-Limit-Remain": "garbage"}))
    limiter.observe(httpx.Response(420, headers={"X-Esi-Error-Limit-Reset": "garbage"}))


# --- The locked-write retry (M16: the snapshot-upgrade catch) -------------------


async def test_commit_retrying_locked_recovers(db_session, monkeypatch):
    """A locked first commit rolls back and retries: the second
    attempt commits, the row lands, the helper reports success."""
    from sqlalchemy.exc import OperationalError

    from app.db import commit_retrying_locked, utc_now
    from app.models import SyncRun

    real_commit = db_session.commit
    calls: list[int] = []

    async def flaky_commit():
        calls.append(1)
        if len(calls) == 1:
            raise OperationalError(
                "INSERT", {}, Exception("database is locked")
            )
        await real_commit()

    monkeypatch.setattr(db_session, "commit", flaky_commit)

    async def write():
        db_session.add(
            SyncRun(
                kind="test",
                owner_type="character",
                owner_id=1,
                status="ok",
                started_at=utc_now(),
            )
        )

    assert (
        await commit_retrying_locked(
            db_session, write, backoff_seconds=0
        )
        is True
    )
    assert len(calls) == 2
    rows = (
        await db_session.execute(select(SyncRun))
    ).scalars().all()
    assert len(rows) == 1


async def test_commit_retrying_locked_gives_up(db_session, monkeypatch):
    """A lock that outlives the attempts reports failure without
    raising; every failed attempt rolled the stale transaction back."""
    from sqlalchemy.exc import OperationalError

    from app.db import commit_retrying_locked

    async def always_locked():
        raise OperationalError("INSERT", {}, Exception("database is locked"))

    rolled: list[int] = []

    async def counting_rollback():
        rolled.append(1)

    monkeypatch.setattr(db_session, "commit", always_locked)
    monkeypatch.setattr(db_session, "rollback", counting_rollback)

    async def write():
        pass

    assert (
        await commit_retrying_locked(
            db_session, write, attempts=2, backoff_seconds=0
        )
        is False
    )
    assert len(rolled) == 2


async def test_commit_retrying_locked_passes_other_errors_through(
    db_session, monkeypatch,
):
    """Only the locked flavor retries — any other database error
    reports failure on the first attempt (the caller's never-raise
    contract owns the handling)."""
    from sqlalchemy.exc import OperationalError

    from app.db import commit_retrying_locked

    calls: list[int] = []

    async def broken_commit():
        calls.append(1)
        raise OperationalError("INSERT", {}, Exception("no such table"))

    monkeypatch.setattr(db_session, "commit", broken_commit)

    async def write():
        pass

    assert (
        await commit_retrying_locked(
            db_session, write, attempts=3, backoff_seconds=0
        )
        is False
    )
    assert len(calls) == 1


async def test_limiter_fail_fast_raises_instead_of_sleeping(fake_clock):
    """#330's slice: a UI-context caller (fail_fast=True) refuses the
    up-to-120s hold a bulk sync's pause would impose on a request —
    RateLimitPaused, an ESIError the catch-and-degrade handlers map to
    a retry-shortly state. The sync default keeps the patient wait."""
    import pytest

    from app.esi.client import RateLimitPaused

    limiter = ESILimiter(fake_clock)
    limiter.observe(
        httpx.Response(
            200,
            headers={"X-Esi-Error-Limit-Remain": "5", "X-Esi-Error-Limit-Reset": "45"},
        )
    )
    with pytest.raises(RateLimitPaused) as raised:
        await limiter.wait_if_paused(fail_fast=True)
    assert "retry shortly" in str(raised.value)
    # No sleep: the fail-fast path never waited.
    assert fake_clock.sleeps == []
    # The same pause, sync default: the patient wait (what the sync
    # paths see).
    await limiter.wait_if_paused()
    assert len(fake_clock.sleeps) == 1
    # A fresh, unpaused limiter: neither flavor waits or raises.
    fresh = ESILimiter(fake_clock)
    await fresh.wait_if_paused(fail_fast=True)
    await fresh.wait_if_paused()
    assert len(fake_clock.sleeps) == 1


@respx.mock
async def test_ui_flag_fails_fast_through_the_client(app, db_session):
    """The client's ui=True threads the fail-fast: a paused limiter
    makes a UI-flagged call raise RateLimitPaused immediately, while
    the sync default sleeps it out (the injectable clock records the
    wait)."""
    import pytest

    from app.esi.client import ESIClient, RateLimitPaused

    esi = ESIClient(
        app.state.http,
        TEST_SETTINGS,
        db_session,
        clock=app.state.esi_clock,
        limiter=app.state.esi_limiter,
        jitter=lambda: 0.0,
    )
    esi._limiter.observe(
        httpx.Response(
            200,
            headers={"X-Esi-Error-Limit-Remain": "5", "X-Esi-Error-Limit-Reset": "45"},
        )
    )
    with pytest.raises(RateLimitPaused):
        await esi.get_public("/universe/systems/1/", ui=True)
    assert app.state.esi_clock.sleeps == []  # never waited


@respx.mock
async def test_roles_check_fails_fast_through_a_pause(app, db_session):
    """#330's recorded case, end to end: the corp overview's live roles
    check — the one request-path ESI call left after the DB-pure
    slices — refuses a bulk sync's limiter pause, degrading to the
    explanatory error state instead of holding the page render for up
    to 120 seconds."""
    from datetime import timedelta

    from app.db import utc_now
    from app.esi.roles import CorpAccess, check_corp_access
    from app.models import Character

    character = Character(
        character_id=1234,
        name="Test Pilot",
        owner_hash="hash",
        scopes="esi-characters.read_corporation_roles.v1",
        access_token="tok",
        access_token_expires_at=utc_now() + timedelta(minutes=30),
        refresh_token="R",
    )
    db_session.add(character)
    await db_session.commit()

    esi = ESIClient(
        app.state.http,
        TEST_SETTINGS,
        db_session,
        clock=app.state.esi_clock,
        limiter=app.state.esi_limiter,
        jitter=lambda: 0.0,
    )
    esi._limiter.observe(
        httpx.Response(
            200,
            headers={"X-Esi-Error-Limit-Remain": "5", "X-Esi-Error-Limit-Reset": "45"},
        )
    )
    access = await check_corp_access(esi, character)
    assert isinstance(access, CorpAccess)
    assert access.status == "error"
    assert "retry shortly" in (access.detail or "")
    assert app.state.esi_clock.sleeps == []  # the render never waited
