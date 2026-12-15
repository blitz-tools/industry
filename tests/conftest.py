"""Shared fixtures: in-memory DB, test app, mocked SSO/ESI, JWT factory."""

import os

# app.main instantiates a module-level app (for `uvicorn app.main:app`),
# which loads Settings from the environment. Keep tests hermetic when no
# .env exists; explicit TEST_SETTINGS below overrides everything anyway.
os.environ.setdefault("ESI_CLIENT_ID", "conftest-placeholder")
os.environ.setdefault("ESI_CLIENT_SECRET", "conftest-placeholder")
os.environ.setdefault("SECRET_KEY", "conftest-placeholder-secret")

import time
from datetime import UTC, datetime, timedelta

import httpx
import jwt
import pytest
import pytest_asyncio
import respx
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.pool import StaticPool

from app import models  # noqa: F401  (register models)
from app.config import Settings
from app.db import Base, make_engine, utc_now
from app.esi.limiter import ESILimiter
from app.main import create_app
from app.scheduler import reset_schedule_cache
from app.schema_gate import GATE, code_revision


class FakeClock:
    """Records sleeps instead of waiting, so backoff/limiter tests are fast
    and their pause durations assertable."""

    def __init__(self):
        self._now = utc_now()
        self.sleeps: list[float] = []

    def now(self):
        return self._now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)


TEST_SETTINGS = Settings(
    esi_client_id="test-client-id",
    esi_client_secret="test-client-secret",
    esi_callback_url="http://testserver/auth/eve/callback",
    esi_scopes=[
        "publicData",
        "esi-wallet.read_character_wallet.v1",
        "esi-assets.read_assets.v1",
        "esi-location.read_location.v1",
        "esi-skills.read_skillqueue.v1",
    ],
    base_url="http://testserver",
    secret_key="test-secret-key",
    database_url="sqlite+aiosqlite://",
    # Point SSO/ESI at hosts respx mocks.
    sso_base_url="https://sso.test",
    esi_base_url="https://esi.test/latest",
    # The dev container sets DEV_AUTO_RELOAD=1; tests must stay hermetic.
    dev_auto_reload=False,
)


def make_access_token(
    character_id: int = 1234,
    name: str = "Test Pilot",
    owner: str = "owner-hash-1",
    scopes: list[str] | str | None = None,
    expires_in: int = 1200,
) -> str:
    """Fabricate an SSO v2 access-token JWT. Decoding is unverified, so any
    signature works; scopes exercise both the list and bare-string forms."""
    if scopes is None:
        scopes = [
            "publicData",
            "esi-wallet.read_character_wallet.v1",
            "esi-assets.read_assets.v1",
            "esi-location.read_location.v1",
            "esi-skills.read_skillqueue.v1",
        ]
    now = int(time.time())
    payload = {
        "sub": f"CHARACTER:EVE:{character_id}",
        "name": name,
        "owner": owner,
        "scp": scopes,
        "iss": "login.eveonline.com",
        "exp": now + expires_in,
        "jti": "test-jti",
    }
    # 32-byte key: PyJWT warns on short HMAC keys even for throwaway tokens.
    return jwt.encode(payload, key="0" * 32, algorithm="HS256")


def token_response(
    character_id: int = 1234,
    owner: str = "owner-hash-1",
    name: str = "Test Pilot",
    access_token: str | None = None,
    refresh_token: str = "R1",
    expires_in: int = 1200,
) -> dict:
    return {
        "access_token": access_token or make_access_token(character_id, name, owner),
        "refresh_token": refresh_token,
        "expires_in": expires_in,
        "token_type": "Bearer",
    }


def mock_roster_metadata() -> dict:
    """respx routes for the roster page's per-character metadata fetches
    (corporation, alliance, location, training) for the default test
    character (1234). Returns the authed routes so tests can count calls."""
    now = datetime.now(UTC)
    respx.get("https://esi.test/latest/characters/1234/").respond(
        json={"corporation_id": 98000001, "alliance_id": 99000001}
    )
    respx.get("https://esi.test/latest/corporations/98000001/").respond(
        json={"name": "Federal Freight"}
    )
    respx.get("https://esi.test/latest/alliances/99000001/").respond(
        json={"name": "Eve University"}
    )
    routes = {
        "location": respx.get(
            "https://esi.test/latest/characters/1234/location/"
        ).respond(json={"solar_system_id": 30000142, "station_id": 60003743})
    }
    respx.get("https://esi.test/latest/universe/systems/30000142/").respond(
        json={"name": "Jita"}
    )
    routes["skillqueue"] = respx.get(
        "https://esi.test/latest/characters/1234/skillqueue/"
    ).respond(
        json=[
            {
                "skill_id": 3327,
                "queue_position": 0,
                "start_date": (now - timedelta(days=1)).isoformat(),
                "finish_date": (now + timedelta(days=2)).isoformat(),
                "finished_level": 5,
            }
        ]
    )
    respx.get("https://esi.test/latest/universe/types/3327/").respond(
        json={"name": "Hull Upgrades"}
    )
    return routes


@pytest_asyncio.fixture
async def app():
    """App wired to a fresh in-memory database per test.

    ASGITransport does not run the lifespan, so the shared httpx client the
    lifespan would create is provided here directly; respx intercepts it
    regardless of which client instance makes the call. A FakeClock-backed
    limiter keeps limiter pauses and retry backoff instant and observable.
    """
    application = create_app(TEST_SETTINGS)
    engine = make_engine(
        "sqlite+aiosqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,  # keeps the shared :memory: database alive
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # The schema gate reads alembic_version; the harness builds
        # schema with create_all, so stamp the code's head to make the
        # gate pass for real (tests/test_schema_gate.py manipulates
        # the stamp to exercise the pending paths).
        await conn.execute(
            text(
                "CREATE TABLE IF NOT EXISTS alembic_version"
                " (version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
            )
        )
        await conn.execute(
            text("INSERT INTO alembic_version (version_num) VALUES (:rev)"),
            {"rev": code_revision()},
        )
    # Each test gets a fresh database — drop the shared gate's cache.
    GATE.reset()
    # …and the schedule cache's (#329): plan ids restart with each
    # fresh database, so a prior test's cached WaveSchedule must never
    # answer for this one's plan 1.
    reset_schedule_cache()
    application.state.session_factory = async_sessionmaker(engine, expire_on_commit=False)
    application.state.http = httpx.AsyncClient()
    clock = FakeClock()
    application.state.esi_clock = clock
    application.state.esi_limiter = ESILimiter(clock)
    yield application
    await application.state.http.aclose()
    await engine.dispose()


@pytest.fixture
def fake_clock(app) -> FakeClock:
    return app.state.esi_clock


@pytest_asyncio.fixture
async def client(app):
    """Browser-like client that carries the session cookie."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as c:
        yield c


@pytest_asyncio.fixture
async def db_session(app):
    """Direct DB access for seeding and asserting rows."""
    async with app.state.session_factory() as session:
        yield session
