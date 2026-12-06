"""Corporation wallets (M16 slice 1): the balance snapshot and the
append-only, incremental-by-entry-id journal sync — per-kind scope
gates, the one-year backfill cutoff, the page-cap resume marker,
division-name enrichment behind its own scope, and party-name
resolution through the batched universe-names call. The browser page
rides slice 1b; these tests exercise the sync foundation alone."""

from datetime import datetime, timedelta

import httpx
import respx
from sqlalchemy import func, select

from app.db import utc_now
from app.models import (
    Character,
    DataSync,
    UniverseCorporation,
    WalletBalance,
    WalletDivision,
    WalletJournal,
    WalletJournalSync,
)
from tests.conftest import TEST_SETTINGS

ROLES_URL = "https://esi.test/latest/characters/1234/roles/"
WALLETS_URL = "https://esi.test/latest/corporations/98000001/wallets/"
JOURNAL_URL = "https://esi.test/latest/corporations/98000001/wallets/{division}/journal/"
DIVISIONS_URL = "https://esi.test/latest/corporations/98000001/divisions/"
NAMES_URL = "https://esi.test/latest/universe/names/"

ALPHA = 1234
CORP_ID = 98000001
# A third-party structure owner the facility tax flows to (the live
# anchor's Oblivion Watch).
PARTY_CORP = 98888888
# The live-verified fee-pair job (a -57.6M build fee plus a -4.1M
# facility tax, both carrying the Job ID in context_id).
FEE_JOB_ID = 679488396

GRANT = (
    "publicData esi-characters.read_corporation_roles.v1 "
    "esi-wallet.read_corporation_wallets.v1 "
    "esi-corporations.read_divisions.v1"
)


def _page(entries: list[dict], pages: int = 1) -> httpx.Response:
    return httpx.Response(200, json=entries, headers={"X-Pages": str(pages)})


def _entry(
    entry_id: int,
    days_ago: float,
    *,
    ref_type: str = "player_donation",
    amount: float = -100.0,
    reason: str | None = None,
    context_id: int | None = None,
    second_party_id: int | None = None,
    type_spelling: bool = False,
) -> dict:
    """A journal row in ESI's live shape. `type_spelling` emits the
    alternate `type` key instead of `ref_type` (both spellings
    observed)."""
    row: dict = {
        "id": entry_id,
        "date": (utc_now() - timedelta(days=days_ago)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        ),
        "description": "Description",
        "reason": reason,
        "amount": amount,
        "balance": 1000.0,
        "context_id": context_id,
        "first_party_id": CORP_ID,
        "second_party_id": second_party_id,
    }
    row["type" if type_spelling else "ref_type"] = ref_type
    return row


async def _seed_main(db_session, scopes: str = GRANT) -> None:
    db_session.add(
        Character(
            character_id=ALPHA,
            name="Alpha Pilot",
            owner_hash="owner-alpha",
            scopes=scopes,
            access_token="tok",
            access_token_expires_at=utc_now() + timedelta(minutes=30),
            refresh_token="R",
            is_main=True,
            corporation_id=CORP_ID,
        )
    )
    await db_session.commit()


async def _run_sync(app, db_session):
    from app.esi.assets import sync_corporation
    from app.esi.client import ESIClient
    from app.esi.universe import UniverseResolver

    esi = ESIClient(
        app.state.http,
        TEST_SETTINGS,
        db_session,
        clock=app.state.esi_clock,
        limiter=app.state.esi_limiter,
        jitter=lambda: 0.0,
    )
    resolver = UniverseResolver(db_session, esi, settings=TEST_SETTINGS)
    return await sync_corporation(db_session, esi, resolver=resolver)


def _mock_common(
    *,
    balances: list[dict] | None = None,
    division_names: list[dict] | None = None,
) -> dict:
    """The endpoints every wallet sync touches. Returns the routes so
    tests can reconfigure one (route.respond again) or assert on call
    counts. The divisions endpoint is only registered when the grant
    under test can call it."""
    routes = {
        "roles": respx.get(ROLES_URL).respond(json={"roles": ["Director"]}),
        "wallets": respx.get(WALLETS_URL).respond(
            json=balances or [{"division": 1, "balance": 10.0}]
        ),
        "names": respx.post(NAMES_URL).respond(json=[]),
    }
    if division_names is not None:
        routes["divisions"] = respx.get(DIVISIONS_URL).respond(
            json={"wallet": division_names}
        )
    return routes


async def _journal_rows(db_session) -> dict[int, object]:
    return {
        row.entry_id: row
        for row in (await db_session.execute(select(WalletJournal))).scalars()
    }


# --- Sync ----------------------------------------------------------------------


@respx.mock
async def test_sync_wallet_balances_and_journal(app, db_session):
    await _seed_main(db_session)
    _mock_common(
        balances=[
            {"division": 1, "balance": 1234.56},
            {"division": 2, "balance": 9_876_543.21},
        ],
        division_names=[
            {"division": 1, "name": "Master"},
            {"division": 2, "name": "Industry"},
        ],
    )
    # Division 1: the live fee-pair anchor (Job 679488396's -57.6M fee
    # and -4.1M facility tax, context_id carrying the Job ID) plus a
    # player entry with the reason comment. Division 2: one entry in
    # the alternate `type` spelling.
    respx.get(JOURNAL_URL.format(division=1)).respond(
        json=[
            _entry(
                101,
                10,
                ref_type="industry_job_tax",
                amount=-57_600_000.0,
                context_id=FEE_JOB_ID,
                second_party_id=PARTY_CORP,
            ),
            _entry(
                102,
                10,
                ref_type="industry_job_tax",
                amount=-4_100_000.0,
                context_id=FEE_JOB_ID,
                second_party_id=PARTY_CORP,
            ),
            _entry(
                103,
                5,
                amount=-50_000_000.0,
                reason="Module purchase Jita to Indy acct",
            ),
        ],
        headers={"X-Pages": "1"},
    )
    respx.get(JOURNAL_URL.format(division=2)).respond(
        json=[
            _entry(
                201,
                3,
                ref_type="contract_collateral",
                amount=250_000.0,
                type_spelling=True,
            )
        ],
        headers={"X-Pages": "1"},
    )
    respx.post(NAMES_URL).respond(
        json=[
            {"id": CORP_ID, "name": "Blitz Holdings", "category": "corporation"},
            {"id": PARTY_CORP, "name": "Oblivion Watch", "category": "corporation"},
        ]
    )

    outcomes = await _run_sync(app, db_session)

    # The grant holds no blueprints/jobs/assets scopes and those
    # endpoints are unmocked — no-scope without HTTP (the implicit
    # scope-gate assertion); both wallet kinds sync.
    assert [outcome.status for outcome in outcomes] == [
        "no-scope",
        "no-scope",
        "no-scope",
        "synced",
        "synced",
    ]
    assert outcomes[3].item_count == 2
    assert outcomes[4].item_count == 4

    balances = {
        row.division: row.balance
        for row in (await db_session.execute(select(WalletBalance))).scalars()
    }
    assert balances == {1: 1234.56, 2: 9_876_543.21}

    divisions = {
        row.division: row
        for row in (await db_session.execute(select(WalletDivision))).scalars()
    }
    assert set(divisions) == {1, 2}
    assert divisions[1].name == "Master"
    assert divisions[2].name == "Industry"
    # Reconciliation is opt-in: seeded off, no baseline.
    assert divisions[1].reconcile is False
    assert divisions[2].reconcile is False
    assert divisions[2].baseline_at is None

    journal = await _journal_rows(db_session)
    assert set(journal) == {101, 102, 103, 201}
    assert journal[101].context_id == FEE_JOB_ID
    assert journal[101].amount == -57_600_000.0
    assert journal[102].amount == -4_100_000.0
    assert journal[103].reason == "Module purchase Jita to Indy acct"
    assert journal[201].ref_type == "contract_collateral"
    assert journal[201].division == 2

    markers = {
        row.division: row
        for row in (
            await db_session.execute(select(WalletJournalSync))
        ).scalars()
    }
    assert set(markers) == {1, 2}
    # Both walks reached ESI's natural end within the cutoff: backfill
    # complete, no resume page.
    assert markers[1].backfill_complete is True
    assert markers[1].backfill_page == 0
    assert markers[2].backfill_complete is True

    for kind in ("corp-wallets", "corp-wallet-journal"):
        sync = await db_session.get(DataSync, (kind, "corporation", CORP_ID))
        assert sync.status == "ok"

    party = await db_session.get(UniverseCorporation, PARTY_CORP)
    assert party is not None and party.name == "Oblivion Watch"


@respx.mock
async def test_journal_second_pass_appends_nothing(app, db_session):
    await _seed_main(db_session)
    _mock_common(division_names=[])
    route = respx.get(JOURNAL_URL.format(division=1)).respond(
        json=[_entry(101, 10)], headers={"X-Pages": "1"}
    )

    first = await _run_sync(app, db_session)
    second = await _run_sync(app, db_session)

    assert first[4].item_count == 1
    # The incremental walk stops at the first fully-known page.
    assert second[4].item_count == 0
    count = (
        await db_session.execute(select(func.count()).select_from(WalletJournal))
    ).scalar()
    assert count == 1
    # One page fetch per pass: the second pass revalidated page 1 (no
    # fresh window on these responses) and broke on the known ids.
    assert route.call_count == 2


@respx.mock
async def test_journal_incremental_picks_up_new_entries(app, db_session):
    await _seed_main(db_session)
    _mock_common(division_names=[])
    respx.get(JOURNAL_URL.format(division=1)).mock(
        side_effect=[
            _page([_entry(101, 10), _entry(102, 12)]),
            # A new entry landed at the top between passes.
            _page([_entry(100, 1), _entry(101, 10), _entry(102, 12)]),
        ]
    )

    first = await _run_sync(app, db_session)
    second = await _run_sync(app, db_session)

    assert first[4].item_count == 2
    assert second[4].item_count == 1
    assert set(await _journal_rows(db_session)) == {100, 101, 102}


@respx.mock
async def test_journal_backfill_stops_at_cutoff(app, db_session):
    """The initial backfill walks to the one-year cutoff: the boundary
    page's entries land (page granularity) and the marker completes."""
    await _seed_main(db_session)
    _mock_common(division_names=[])
    route = respx.get(JOURNAL_URL.format(division=1)).mock(
        side_effect=[
            _page([_entry(101, 30)], pages=3),
            _page([_entry(102, 400), _entry(103, 500)], pages=3),
        ]
    )

    outcomes = await _run_sync(app, db_session)

    assert outcomes[4].item_count == 3
    assert set(await _journal_rows(db_session)) == {101, 102, 103}
    marker = await db_session.get(WalletJournalSync, ("corporation", CORP_ID, 1))
    assert marker.backfill_complete is True
    assert marker.backfill_page == 0
    # The cutoff ended the walk at page 2; page 3 (X-Pages says it
    # exists) was never requested.
    assert route.call_count == 2


@respx.mock
async def test_journal_backfill_resumes_at_marker_page(
    app, db_session, monkeypatch
):
    """A backfill that hits the page cap stores its deepest page and
    the next pass resumes there — pages already walked are not
    re-requested."""
    from app.esi import assets as assets_module

    monkeypatch.setattr(assets_module, "MAX_JOURNAL_PAGES", 2)
    await _seed_main(db_session)
    _mock_common(division_names=[])
    route = respx.get(JOURNAL_URL.format(division=1)).mock(
        side_effect=[
            _page([_entry(101, 10)], pages=3),
            _page([_entry(102, 11)], pages=3),
            _page([_entry(103, 12)], pages=3),
        ]
    )

    first = await _run_sync(app, db_session)

    assert first[4].item_count == 2
    marker = await db_session.get(WalletJournalSync, ("corporation", CORP_ID, 1))
    assert marker.backfill_complete is False
    assert marker.backfill_page == 2

    second = await _run_sync(app, db_session)

    assert second[4].item_count == 1
    assert set(await _journal_rows(db_session)) == {101, 102, 103}
    # Three page fetches total: pages 1-2 (pass one), page 3 (the
    # resumed pass two) — the resume is the assertion.
    assert route.call_count == 3
    assert "page=3" in str(route.calls[2].request.url)
    marker = await db_session.get(WalletJournalSync, ("corporation", CORP_ID, 1))
    assert marker.backfill_complete is True
    assert marker.backfill_page == 0


@respx.mock
async def test_wallet_kinds_missing_scope(app, db_session):
    await _seed_main(
        db_session,
        scopes="publicData esi-characters.read_corporation_roles.v1",
    )
    routes = _mock_common()
    journal_route = respx.get(JOURNAL_URL.format(division=1))

    outcomes = await _run_sync(app, db_session)

    assert [outcome.status for outcome in outcomes][-2:] == [
        "no-scope",
        "no-scope",
    ]
    assert routes["wallets"].call_count == 0
    assert journal_route.call_count == 0
    for kind in ("corp-wallets", "corp-wallet-journal"):
        sync = await db_session.get(DataSync, (kind, "corporation", CORP_ID))
        assert sync.status == "no-scope"
        assert "read_corporation_wallets" in sync.detail


@respx.mock
async def test_division_names_need_their_scope(app, db_session):
    """Without the divisions scope the name fetch is a silent no-op:
    config rows still seed, names stay NULL (the fallback label)."""
    await _seed_main(
        db_session,
        scopes=(
            "publicData esi-characters.read_corporation_roles.v1 "
            "esi-wallet.read_corporation_wallets.v1"
        ),
    )
    routes = _mock_common()
    respx.get(JOURNAL_URL.format(division=1)).respond(
        json=[_entry(101, 10)], headers={"X-Pages": "1"}
    )
    # Registered to prove it is NOT called (the grant lacks the scope).
    routes["divisions"] = respx.get(DIVISIONS_URL).respond(
        json={"wallet": [{"division": 1, "name": "Master"}]}
    )

    outcomes = await _run_sync(app, db_session)

    assert outcomes[3].status == "synced"
    assert routes["divisions"].call_count == 0
    division = await db_session.get(WalletDivision, ("corporation", CORP_ID, 1))
    assert division is not None
    assert division.name is None
    assert division.reconcile is False


@respx.mock
async def test_division_names_failure_is_silent(app, db_session):
    """A failing divisions endpoint never fails the wallet sync — the
    names are enrichment."""
    await _seed_main(db_session)
    routes = _mock_common(division_names=[])
    routes["divisions"].respond(status_code=500, json="boom")
    respx.get(JOURNAL_URL.format(division=1)).respond(
        json=[_entry(101, 10)], headers={"X-Pages": "1"}
    )

    outcomes = await _run_sync(app, db_session)

    assert outcomes[3].status == "synced"
    sync = await db_session.get(DataSync, ("corp-wallets", "corporation", CORP_ID))
    assert sync.status == "ok"


@respx.mock
async def test_party_names_failure_is_silent(app, db_session):
    """A failing universe-names call never fails the journal sync —
    party names degrade to #<id> at render."""
    await _seed_main(db_session)
    routes = _mock_common(division_names=[])
    respx.get(JOURNAL_URL.format(division=1)).respond(
        json=[_entry(101, 10, second_party_id=PARTY_CORP)],
        headers={"X-Pages": "1"},
    )
    routes["names"].respond(status_code=500, json="boom")

    outcomes = await _run_sync(app, db_session)

    assert outcomes[4].status == "synced"
    assert (await _journal_rows(db_session))[101].second_party_id == PARTY_CORP
    assert await db_session.get(UniverseCorporation, PARTY_CORP) is None


# --- Pages ----------------------------------------------------------------------

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
LOGIN_GRANT = (
    "publicData esi-characters.read_corporation_roles.v1 "
    "esi-wallet.read_corporation_wallets.v1 "
    "esi-corporations.read_divisions.v1"
)


async def _login(client, scopes: list[str] | None = None):
    from tests.conftest import make_access_token, token_response

    access_token = (
        make_access_token(scopes=scopes, name="Alpha Pilot")
        if scopes is not None
        else None
    )
    respx.post(SSO_TOKEN_URL).respond(
        json=token_response(name="Alpha Pilot", access_token=access_token)
    )
    from urllib.parse import parse_qs, urlparse

    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


async def _login_with_main(client, db_session):
    await _login(client, scopes=LOGIN_GRANT.split())
    await client.post(f"/characters/{ALPHA}/main")
    alpha = await db_session.get(Character, ALPHA)
    alpha.corporation_id = CORP_ID
    await db_session.commit()


async def _seed_wallet_world(db_session) -> None:
    """A synced-looking wallet state: two divisions with balances and
    config rows (division 1 unnamed — the fallback label; division 2
    named — the divisions scope landed), and journal rows in the live
    shapes: the fee pair (context_id = Job ID, third-party structure
    owner), a player donation with a reason comment, a rostered-
    character counterparty, and a division-2 revenue entry. The fee
    job is synced and claimed by a minimal plan, so the Job column
    shows the derived association."""
    from app.models import (
        BuildPlan,
        BuildPlanJob,
        BuildPlanNode,
        IndustryJob,
    )

    now = utc_now()
    plan = BuildPlan(
        name="Typhoon ×10",
        target_type_id=644,
        target_name="Typhoon",
        units=10,
        status="active",
        corporation_id=CORP_ID,
        participants_json="[]",
        facilities_json="{}",
        source_query="",
        cycles_json="[]",
    )
    db_session.add(plan)
    await db_session.flush()
    node = BuildPlanNode(
        plan_id=plan.id,
        phase=1,
        type_id=644,
        name="Typhoon",
        qty=10,
        runs=10,
        jobs=1,
        activity_id=1,
        blueprint_type_id=999,
        products_per_run=1,
        me=0,
        te=0,
        job_seconds=3600,
        total_seconds=3600,
        install_json="{}",
        skills_json="[]",
        materials_json="[]",
    )
    job = IndustryJob(
        owner_type="corporation", owner_id=CORP_ID, job_id=FEE_JOB_ID,
        installer_id=ALPHA, activity_id=1, blueprint_type_id=999,
        runs=10, successful_runs=None, status="active",
        start_date=now - timedelta(days=2), end_date=None,
        completed_date=None, station_id=None,
    )
    db_session.add_all(
        [
            node,
            WalletBalance(
                owner_type="corporation", owner_id=CORP_ID, division=1,
                balance=1234.56,
            ),
            WalletBalance(
                owner_type="corporation", owner_id=CORP_ID, division=2,
                balance=9_876_543.21,
            ),
            WalletDivision(
                owner_type="corporation", owner_id=CORP_ID, division=1,
                name=None, reconcile=False,
            ),
            WalletDivision(
                owner_type="corporation", owner_id=CORP_ID, division=2,
                name="Industry", reconcile=False,
            ),
            job,
            WalletJournal(
                owner_type="corporation", owner_id=CORP_ID, division=1,
                entry_id=101, date=now - timedelta(days=2),
                ref_type="manufacturing", description="Job fee",
                reason=None, amount=-57_600_000.0, balance=1000.0,
                context_id=FEE_JOB_ID, first_party_id=CORP_ID,
                second_party_id=PARTY_CORP,
            ),
            WalletJournal(
                owner_type="corporation", owner_id=CORP_ID, division=1,
                entry_id=102, date=now - timedelta(days=2),
                ref_type="industry_job_tax", description="Job tax",
                reason=None, amount=-4_100_000.0, balance=1000.0,
                context_id=FEE_JOB_ID, first_party_id=CORP_ID,
                second_party_id=PARTY_CORP,
            ),
            WalletJournal(
                owner_type="corporation", owner_id=CORP_ID, division=1,
                entry_id=103, date=now - timedelta(days=1),
                ref_type="player_donation",
                description="Alpha Pilot transferred ISK",
                reason="Module purchase Jita to Indy acct",
                amount=-50_000_000.0, balance=1000.0,
                context_id=None, first_party_id=CORP_ID,
                second_party_id=ALPHA,
            ),
            WalletJournal(
                owner_type="corporation", owner_id=CORP_ID, division=2,
                entry_id=201, date=now - timedelta(days=1),
                ref_type="contract_price_payment_corp",
                description="Contract payment",
                reason=None, amount=250_000_000.0, balance=2000.0,
                context_id=None, first_party_id=PARTY_CORP,
                second_party_id=CORP_ID,
            ),
            UniverseCorporation(
                corporation_id=PARTY_CORP, name="Oblivion Watch"
            ),
        ]
    )
    await db_session.flush()
    db_session.add(
        BuildPlanJob(
            plan_id=plan.id,
            node_id=node.id,
            owner_type="corporation",
            owner_id=CORP_ID,
            job_id=FEE_JOB_ID,
        )
    )
    await db_session.commit()


@respx.mock
async def test_corp_wallets_page_renders(client, db_session):
    await _login_with_main(client, db_session)
    await _seed_wallet_world(db_session)
    roles_route = _mock_common()["roles"]

    response = await client.get("/corp/wallets")

    assert response.status_code == 200
    # Balance cards: the named division and the numbered fallback
    # (division 1 states the Master rule). Tiles carry the compact ISK
    # form (they must never overflow); the exact figure rides the
    # tooltip.
    assert "Industry" in response.text
    assert "Division 1 — Master" in response.text
    assert "1,234.56" in response.text
    assert "9.88 M" in response.text
    assert "9,876,543.21" in response.text
    # Journal rows: the fee pair, the reason comment, counterparty
    # labels (universe cache for the structure owner, the roster for
    # the character), signed amounts.
    assert "manufacturing" in response.text
    assert "industry_job_tax" in response.text
    assert "Module purchase Jita to Indy acct" in response.text
    assert "Oblivion Watch" in response.text
    assert "Alpha Pilot" in response.text
    assert "-57,600,000.00" in response.text
    assert "+250,000,000.00" in response.text
    # DB-pure apart from the role gate (the roles route is the only
    # ESI call; no journal endpoint is even mocked).
    assert roles_route.call_count == 1


@respx.mock
async def test_corp_wallets_page_filters(client, db_session):
    await _login_with_main(client, db_session)
    await _seed_wallet_world(db_session)
    _mock_common()

    response = await client.get("/corp/wallets?division=2")

    assert response.status_code == 200
    assert "contract_price_payment_corp" in response.text
    assert "manufacturing" not in response.text
    # The pager carries the filter.
    assert "division=2" in response.text

    response = await client.get("/corp/wallets?dir=expense")

    assert response.status_code == 200
    assert "manufacturing" in response.text
    assert "player_donation" in response.text
    assert "contract_price_payment_corp" not in response.text

    response = await client.get("/corp/wallets?dir=revenue")

    assert response.status_code == 200
    assert "contract_price_payment_corp" in response.text
    assert "manufacturing" not in response.text


@respx.mock
async def test_corp_wallets_page_gated(client, db_session):
    await _login(client)

    response = await client.get("/corp/wallets", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/corp"


@respx.mock
async def test_corp_wallets_page_context_labels(client, db_session):
    """The Job column reads the derived association: the fee pair's
    context_id joins the synced job and its claim, labeling with the
    job id and the claiming plan; entries without a job context read
    the em dash."""
    await _login_with_main(client, db_session)
    await _seed_wallet_world(db_session)
    _mock_common()

    response = await client.get("/corp/wallets")

    assert response.status_code == 200
    assert f"Job {FEE_JOB_ID} · Typhoon ×10" in response.text


@respx.mock
async def test_corp_wallets_page_association_filter(client, db_session):
    await _login_with_main(client, db_session)
    await _seed_wallet_world(db_session)
    _mock_common()

    response = await client.get("/corp/wallets?assoc=job")

    assert response.status_code == 200
    assert "Job fee" in response.text
    assert "Alpha Pilot transferred ISK" not in response.text
    assert "Contract payment" not in response.text

    response = await client.get("/corp/wallets?assoc=unlinked")

    assert response.status_code == 200
    assert "Alpha Pilot transferred ISK" in response.text
    assert "Contract payment" in response.text
    assert "Job fee" not in response.text


@respx.mock
async def test_corp_wallets_division_config_save(client, db_session):
    """The reconciliation opt-in round-trips: checking a division and
    setting a baseline date persists (the date is inclusive — the
    cutoff sits at the day's end); an unchecked box or an empty date
    clears. The form never errors — malformed dates clear."""
    from app.models import WalletDivision

    await _login_with_main(client, db_session)
    await _seed_wallet_world(db_session)
    _mock_common()

    response = await client.post(
        "/corp/wallets/divisions",
        data={"reconcile-1": "1", "baseline-1": "2026-11-01"},
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/corp/wallets"
    division = await db_session.get(WalletDivision, ("corporation", CORP_ID, 1))
    assert division.reconcile is True
    assert division.baseline_at == datetime(2026, 11, 1, 23, 59, 59)
    other = await db_session.get(WalletDivision, ("corporation", CORP_ID, 2))
    assert other.reconcile is False
    assert other.baseline_at is None

    # The config form renders the saved state (checkbox checked, the
    # date filled).
    page = await client.get("/corp/wallets")
    assert 'name="reconcile-1" value="1" checked' in page.text
    assert 'value="2026-11-01"' in page.text

    # Unchecking and clearing the date round-trips back to off.
    response = await client.post(
        "/corp/wallets/divisions",
        data={"reconcile-1": "", "baseline-1": "not-a-date"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    await db_session.refresh(division)
    assert division.reconcile is False
    assert division.baseline_at is None
