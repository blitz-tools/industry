"""Contract-backfill tests (the M6-deferred acquisition fallback, on
M15's synced contracts): the exact-contents matching rules, the
LP-front interplay, and the three planner/plans surfaces rendering the
peek — the planner entry's Tier-1 line, the calculated plan's blueprint
window, and the plan detail's. Seeded against the planner_db fixture's
missing CPG blueprint (20411), with a seeded LP offer on the TFI
blueprint (32312) carrying the interplay."""

from urllib.parse import parse_qs, urlparse

import pytest
import pytest_asyncio
import respx

from app.db import utc_now
from app.esi.world import (
    KIND_PUBLIC_CONTRACTS,
    PUBLIC_OWNER_ID,
    PUBLIC_OWNER_TYPE,
)
from app.models import (
    Contract,
    ContractItem,
    DataSync,
    LpOffer,
    UniverseRegion,
)
from app.plans import contract_backfill
from tests.conftest import token_response
from tests.test_planner_plan import planner_db  # noqa: F401  (fixture)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
TYPHOON = 644
CPG_BLUEPRINT = 20411  # missing in the fixture's pool
TFI_BLUEPRINT = 32312  # the LP_OFFERS pin's type
FORGE = 10000002


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


def _contract(
    contract_id: int, *, volume: float = 0.1, price: float = 0.0
) -> Contract:
    return Contract(
        contract_id=contract_id,
        region_id=FORGE,
        type="item_exchange",
        volume=volume,
        price=price,
        issuer_id=contract_id,
        date_issued=utc_now(),
        date_expired=utc_now(),
        items_fetched=True,
    )


def _line(
    record_id: int,
    contract_id: int,
    type_id: int,
    *,
    is_bpc: bool = True,
    included: bool = True,
) -> ContractItem:
    return ContractItem(
        record_id=record_id,
        contract_id=contract_id,
        type_id=type_id,
        quantity=1,
        is_blueprint_copy=is_bpc,
        is_included=included,
        runs=10 if is_bpc else None,
        material_efficiency=10 if is_bpc else None,
        time_efficiency=20 if is_bpc else None,
    )


@pytest_asyncio.fixture
async def contracts_db(db_session, planner_db):  # noqa: F811
    """The planner fixture plus a synced-looking contract market: two
    exact BPC matches (one a same-type pack), one BPO match, and the
    non-matches (bundle, exchange line)."""
    db_session.add(
        DataSync(
            kind=KIND_PUBLIC_CONTRACTS,
            owner_type=PUBLIC_OWNER_TYPE,
            owner_id=PUBLIC_OWNER_ID,
            status="ok",
        )
    )
    db_session.add(UniverseRegion(region_id=FORGE, name="The Forge"))
    db_session.add_all(
        [
            _contract(101, price=300_000_000.0),
            _contract(102, price=310_000_000.0),
            _contract(103, price=1_200_000_000.0),
            _contract(104, price=5_000_000.0),
            _contract(105, price=50_000_000.0),
        ]
    )
    db_session.add_all(
        [
            # 101: exactly one CPG BPC — a match.
            _line(1, 101, CPG_BLUEPRINT),
            # 102: a pack of identical BPCs — same-type multiples match.
            _line(2, 102, CPG_BLUEPRINT),
            _line(3, 102, CPG_BLUEPRINT),
            # 103: a CPG BPO — an exact match of the other kind.
            _line(4, 103, CPG_BLUEPRINT, is_bpc=False),
            # 104: the BPC bundled with Tritanium — never a match.
            _line(5, 104, CPG_BLUEPRINT),
            _line(6, 104, 34, is_bpc=False),
            # 105: the BPC requested in exchange, not included — no match.
            _line(7, 105, CPG_BLUEPRINT, included=False),
        ]
    )
    await db_session.commit()
    return db_session


async def test_contract_backfill_matching_rules(contracts_db):
    backfill = await contract_backfill(contracts_db, [CPG_BLUEPRINT])

    assert backfill["synced"] is True
    assert backfill["consulted"] == 1 and backfill["matched"] == 1
    (peek,) = backfill["peeks"].values()
    assert peek.type_id == CPG_BLUEPRINT
    assert peek.bpc_contracts == 2  # the single and the pack
    assert peek.bpo_contracts == 1
    assert peek.lowest_price == pytest.approx(300_000_000.0)
    assert peek.regions == ("The Forge",)


async def test_contract_backfill_excludes_lp_front(contracts_db):
    """LP-sourced blueprints stay out — the LP front is their recorded
    acquisition path, and the contract fallback must not override it."""
    contracts_db.add(
        LpOffer(
            offer_id=1,
            corporation_id=1000182,
            type_id=TFI_BLUEPRINT,
            quantity=1,
            lp_cost=100_000,
            ak_cost=0,
            isk_cost=0,
        )
    )
    await contracts_db.commit()
    backfill = await contract_backfill(contracts_db, [TFI_BLUEPRINT])
    assert backfill["consulted"] == 0
    assert backfill["peeks"] == {}


async def test_contract_backfill_unscanned_makes_no_claim(planner_db):  # noqa: F811
    backfill = await contract_backfill(planner_db, [CPG_BLUEPRINT])
    assert backfill["synced"] is False
    assert backfill["peeks"] == {} and backfill["matched"] == 0


@respx.mock
async def test_planner_entry_renders_tier1_peek(client, contracts_db):
    await _login(client)
    response = await client.get("/planner", params={"target": TYPHOON, "qty": 10})
    assert response.status_code == 200
    # The missing CPG blueprint's muted line carries the peek.
    assert "2 BPC contracts from 300.00 M Ƶ" in response.text
    assert "(The Forge)" in response.text


@respx.mock
async def test_plan_page_renders_contract_window(client, contracts_db):
    await _login(client)
    response = await client.get(
        "/planner/plan", params={"target": TYPHOON, "qty": 10}
    )
    assert response.status_code == 200
    # The dead-end parenthetical is gone; the window states the count.
    assert "the contract scan is M15" not in response.text
    assert "(1 of 1 with matches in the scanned hubs)" in response.text
    # The exceptions table's Contracts column.
    assert "Contracts" in response.text
    assert "2 BPC contracts from 300.00 M Ƶ" in response.text
    assert "1 BPO" in response.text


@respx.mock
async def test_plan_detail_renders_contract_window(client, contracts_db):
    await _login(client)
    response = await client.post(
        "/plans", data={"target": TYPHOON, "qty": 10}, follow_redirects=False
    )
    assert response.status_code == 303
    plan_id = response.headers["location"].rsplit("/", 1)[1]

    detail = await client.get(f"/plans/{plan_id}")
    assert detail.status_code == 200
    assert "the contract scan is M15" not in detail.text
    assert "(1 of 1 with matches in the scanned hubs)" in detail.text
    assert "2 BPC contracts from 300.00 M Ƶ" in detail.text


@respx.mock
async def test_plan_page_unscanned_renders_no_claim(
    client, planner_db  # noqa: F811
):
    """With no contracts sync on record, the surfaces make no
    availability claim — the plain dead-end text stands."""
    await _login(client)
    response = await client.get(
        "/planner/plan", params={"target": TYPHOON, "qty": 10}
    )
    assert response.status_code == 200
    assert "the contract scan is M15" not in response.text
    assert "with matches in the scanned hubs" not in response.text
    assert "none in the scanned hubs" not in response.text


@respx.mock
async def test_plan_page_zero_match_renders_none_line(
    client, planner_db  # noqa: F811
):
    """A synced market with no match states it (versus the unscanned
    case above making no claim at all)."""
    planner_db.add(
        DataSync(
            kind=KIND_PUBLIC_CONTRACTS,
            owner_type=PUBLIC_OWNER_TYPE,
            owner_id=PUBLIC_OWNER_ID,
            status="ok",
        )
    )
    await planner_db.commit()
    await _login(client)
    response = await client.get(
        "/planner/plan", params={"target": TYPHOON, "qty": 10}
    )
    assert response.status_code == 200
    assert "none in the scanned hubs" in response.text
    # The meta-line states the zero honestly.
    assert "(0 of 1 with matches in the scanned hubs)" in response.text
