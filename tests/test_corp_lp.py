"""The corporation loyalty-point curated state (M16 slice 4): the
balance round-trip (one row per issuer, overwritten whole), the
distribution workflow (decrement + trail in one transaction, never
negative), the history read, and the name joins' degrade paths. The
balance is curated — corp LP has no ESI route (esi/esi-issues#1350);
the retirement seam lives in the module docstring and the user
guide."""

from app.db import utc_now
from app.loyalty import (
    corp_loyalty_balances,
    corp_loyalty_history,
    distribute_corp_loyalty,
    set_corp_loyalty_balance,
)
from app.models import Character, CorpLoyalty, UniverseCorporation

ISSUER = 1000182  # the Tribal Liberation Force — the live TLF anchor
ALPHA = 1234
PARTY_CORP = 98888888


async def _seed_names(db_session) -> None:
    db_session.add_all(
        [
            UniverseCorporation(corporation_id=ISSUER, name="Tribal Liberation Force"),
            Character(
                character_id=ALPHA,
                name="Alpha Pilot",
                owner_hash="owner-alpha",
                scopes=(
                    "publicData esi-characters.read_corporation_roles.v1"
                ),
                access_token="tok",
                access_token_expires_at=utc_now(),
                refresh_token="R",
                is_main=True,
                corporation_id=98000001,
            ),
        ]
    )
    await db_session.commit()


async def test_balance_round_trip(db_session):
    await _seed_names(db_session)

    await set_corp_loyalty_balance(
        db_session, corporation_id=ISSUER, balance=200_000, note="verified in-game"
    )
    await db_session.commit()

    balances = await corp_loyalty_balances(db_session)
    assert len(balances) == 1
    assert balances[0].corporation_name == "Tribal Liberation Force"
    assert balances[0].balance == 200_000
    assert balances[0].note == "verified in-game"

    # Re-entering overwrites whole — one row per issuer.
    await set_corp_loyalty_balance(db_session, corporation_id=ISSUER, balance=150_000)
    await db_session.commit()

    balances = await corp_loyalty_balances(db_session)
    assert len(balances) == 1
    assert balances[0].balance == 150_000
    assert balances[0].note is None

    # An issuer the universe cache hasn't named degrades to #<id>
    # (balances are id-ordered).
    await set_corp_loyalty_balance(db_session, corporation_id=PARTY_CORP, balance=10)
    await db_session.commit()

    balances = await corp_loyalty_balances(db_session)
    assert [row.corporation_name for row in balances] == [
        "Tribal Liberation Force",
        f"#{PARTY_CORP}",
    ]


async def test_distribution_decrements_and_trails(db_session):
    await _seed_names(db_session)
    await set_corp_loyalty_balance(db_session, corporation_id=ISSUER, balance=200_000)
    await db_session.commit()

    distribution = await distribute_corp_loyalty(
        db_session,
        corporation_id=ISSUER,
        character_id=ALPHA,
        points=50_000,
        note="withdrawal for the TFI BPCs",
    )
    await db_session.commit()

    assert distribution is not None
    assert distribution.points == 50_000
    balance = await db_session.get(CorpLoyalty, ISSUER)
    assert balance.balance == 150_000

    history = await corp_loyalty_history(db_session, ISSUER)
    assert len(history) == 1
    assert history[0].character_name == "Alpha Pilot"
    assert history[0].points == 50_000
    assert history[0].note == "withdrawal for the TFI BPCs"


async def test_distribution_refuses_overdraw(db_session):
    """The app never drives the balance negative: points beyond the
    balance (or non-positive, or with no balance row) write nothing."""
    await _seed_names(db_session)
    await set_corp_loyalty_balance(db_session, corporation_id=ISSUER, balance=100)
    await db_session.commit()

    assert (
        await distribute_corp_loyalty(
            db_session, corporation_id=ISSUER, character_id=ALPHA, points=101
        )
        is None
    )
    assert (
        await distribute_corp_loyalty(
            db_session, corporation_id=ISSUER, character_id=ALPHA, points=0
        )
        is None
    )
    assert (
        await distribute_corp_loyalty(
            db_session, corporation_id=ISSUER, character_id=ALPHA, points=-5
        )
        is None
    )
    assert (
        await distribute_corp_loyalty(
            db_session, corporation_id=PARTY_CORP, character_id=ALPHA, points=1
        )
        is None
    )
    await db_session.commit()

    balance = await db_session.get(CorpLoyalty, ISSUER)
    assert balance.balance == 100
    assert await corp_loyalty_history(db_session, ISSUER) == []


# --- The page (slice 4b) ---------------------------------------------------------

from urllib.parse import parse_qs, urlparse  # noqa: E402

import respx  # noqa: E402

from tests.conftest import make_access_token, token_response  # noqa: E402

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
ROLES_URL = "https://esi.test/latest/characters/1234/roles/"


async def _login(client) -> None:
    # The roles scope rides the grant — the corp pages' gate needs it
    # (the fixture main is the logged-in character).
    access_token = make_access_token(
        scopes=["publicData", "esi-characters.read_corporation_roles.v1"],
        name="Alpha Pilot",
    )
    respx.post(SSO_TOKEN_URL).respond(
        json=token_response(
            name="Alpha Pilot", access_token=access_token
        )
    )
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


def _mock_director() -> None:
    respx.get(ROLES_URL).respond(json={"roles": ["Director"]})


@respx.mock
async def test_corp_lp_page_round_trip(client, db_session):
    """The /corp/lp surface: the set-balance form writes (and
    overwrites), the page renders the balances with the issuer named,
    and distribution decrements with its trail — a refused
    distribution redirects with the overdraw flag and writes
    nothing."""
    await _seed_names(db_session)
    await _login(client)
    _mock_director()

    response = await client.get("/corp/lp")
    assert response.status_code == 200
    assert "No curated balances yet" in response.text

    response = await client.post(
        "/corp/lp/balance",
        data={
            "corporation_id": str(ISSUER),
            "balance": "200000",
            "note": "verified in-game",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/corp/lp"

    # The issuer's name joins through the universe cache the page's
    # seed provides; the roster picker lists the character.
    response = await client.get("/corp/lp")
    assert response.status_code == 200
    assert "Tribal Liberation Force" in response.text
    assert "200,000" in response.text
    assert "Alpha Pilot" in response.text

    response = await client.post(
        "/corp/lp/distribute",
        data={
            "corporation_id": str(ISSUER),
            "character_id": str(ALPHA),
            "points": "50000",
            "note": "withdrawal for the TFI BPCs",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    response = await client.get("/corp/lp")
    assert "150,000" in response.text
    assert "Distribution history" in response.text
    assert "withdrawal for the TFI BPCs" in response.text

    # A refused distribution: the overdraw flag renders, nothing
    # writes.
    response = await client.post(
        "/corp/lp/distribute",
        data={
            "corporation_id": str(ISSUER),
            "character_id": str(ALPHA),
            "points": "999999",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/corp/lp?overdraw=1"
    response = await client.get("/corp/lp?overdraw=1")
    assert "Distribution refused" in response.text
    assert "150,000" in response.text


@respx.mock
async def test_corp_lp_page_gated(client, db_session):
    await _login(client)

    response = await client.get("/corp/lp", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/corp"
