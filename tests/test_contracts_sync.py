"""Public-contracts sync tests (M15's contracts family): the per-region
listing upsert over the enabled hub set, the items-once fetch with its
volume-band candidate filter, absence/region pruning, error, 404, and
unparseable-body tolerance, and the admin surfaces going live. ESI is
respx-mocked with the live-verified payload shapes (2026-12-01): the
listing carries no status field, the items lines key on record_id and
carry the BPC facts.
"""

from urllib.parse import parse_qs, urlparse

import pytest
import respx
from sqlalchemy import func, select

from app.esi.world import KIND_PUBLIC_CONTRACTS, sync_public_contracts
from app.models import Contract, ContractItem, SyncHub
from tests.conftest import token_response
from tests.test_world_sync import _make_esi, _sync_row

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
FORGE = 10000002  # the seeded, enabled-alone hub
LISTING_URL = f"https://esi.test/latest/contracts/public/{FORGE}/"
ITEMS_URL = "https://esi.test/latest/contracts/public/items/"

# Live-verified listing shape (2026-12-01): no status field — presence
# is the outstanding signal. Dates are ESI's ISO-8601 UTC.
PAGE_ONE = [
    {
        "contract_id": 101,
        "type": "item_exchange",
        "volume": 0.1,
        "price": 300_000_000.0,
        "issuer_id": 94484184,
        "date_issued": "2026-11-03T01:54:15Z",
        "date_expired": "2026-12-03T01:54:15Z",
    },
    # Big volume: item_exchange but outside the candidate band — stored,
    # never items-fetched.
    {
        "contract_id": 102,
        "type": "item_exchange",
        "volume": 5_000.0,
        "price": 10.0,
        "issuer_id": 2,
        "date_issued": "2026-11-03T01:54:15Z",
        "date_expired": "2026-12-03T01:54:15Z",
    },
    # Courier: not item_exchange — stored, never items-fetched.
    {
        "contract_id": 103,
        "type": "courier",
        "volume": 0.1,
        "price": 0.0,
        "issuer_id": 3,
        "date_issued": "2026-11-03T01:54:15Z",
        "date_expired": "2026-12-03T01:54:15Z",
    },
]
PAGE_TWO = [
    {
        "contract_id": 104,
        "type": "item_exchange",
        "volume": 0.01,
        "price": 12_400_000.0,
        "issuer_id": 4,
        "date_issued": "2026-11-03T01:54:26Z",
        "date_expired": "2026-12-03T01:54:26Z",
    },
]

# Live-verified items shape: record_id keys the line; is_blueprint_copy
# and runs/ME/TE arrive ONLY on blueprint-copy lines — a non-BPC line
# carries just the five identity fields (the first cold sweep caught a
# KeyError on exactly this, 2026-12-01).
BPC_ITEMS = [
    {
        "record_id": 9001,
        "type_id": 20187,
        "quantity": 1,
        "is_blueprint_copy": True,
        "is_included": True,
        "runs": 10,
        "material_efficiency": 10,
        "time_efficiency": 20,
    }
]
MATERIAL_ITEMS = [
    {
        "is_included": True,
        "item_id": 1056368144147,
        "quantity": 500,
        "record_id": 9002,
        "type_id": 34,
    }
]


def _listing_routes(pages: list[list[dict]], **headers) -> dict:
    """respx routes for the paginated listing, one per page."""
    return {
        page: respx.get(LISTING_URL, params={"page": page}).respond(
            json=rows, headers={"X-Pages": str(len(pages)), **headers}
        )
        for page, rows in enumerate(pages, start=1)
    }


async def _contracts(db) -> dict[int, Contract]:
    return {
        row.contract_id: row
        for row in (await db.execute(select(Contract))).scalars()
    }


@respx.mock
async def test_cold_pull_upserts_listings_and_items(app, db_session):
    routes = _listing_routes([PAGE_ONE, PAGE_TWO])
    items_101 = respx.get(f"{ITEMS_URL}101/").respond(json=BPC_ITEMS)
    items_104 = respx.get(f"{ITEMS_URL}104/").respond(json=MATERIAL_ITEMS)

    outcome = await sync_public_contracts(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced" and outcome.item_count == 4
    # Every listing row stored verbatim (the mirror philosophy — even
    # couriers and out-of-band contracts).
    contracts = await _contracts(db_session)
    assert set(contracts) == {101, 102, 103, 104}
    assert contracts[101].region_id == FORGE
    assert contracts[101].price == pytest.approx(300_000_000.0)
    assert contracts[101].date_expired.year == 2026
    # Both listing pages walked (X-Pages).
    assert all(route.called for route in routes.values())

    # Items fetched once per in-band item_exchange candidate — the big
    # volume and the courier never pay an items call.
    assert items_101.called and items_104.called
    assert contracts[101].items_fetched and contracts[104].items_fetched
    assert not contracts[102].items_fetched and not contracts[103].items_fetched

    items = (
        (await db_session.execute(select(ContractItem))).scalars().all()
    )
    by_record = {item.record_id: item for item in items}
    bpc = by_record[9001]
    # The BPC facts land intact (the selection-bias fields).
    assert bpc.contract_id == 101 and bpc.type_id == 20187
    assert bpc.is_blueprint_copy and bpc.runs == 10
    assert bpc.material_efficiency == 10 and bpc.time_efficiency == 20
    material = by_record[9002]
    assert material.quantity == 500 and material.runs is None

    sync = await _sync_row(db_session, KIND_PUBLIC_CONTRACTS)
    assert sync is not None and sync.status == "ok"


@respx.mock
async def test_items_fetched_once_and_price_revalidates(app, db_session):
    routes = _listing_routes([PAGE_ONE, PAGE_TWO])
    items_101 = respx.get(f"{ITEMS_URL}101/").respond(json=BPC_ITEMS)
    items_104 = respx.get(f"{ITEMS_URL}104/").respond(json=MATERIAL_ITEMS)
    await sync_public_contracts(db_session, _make_esi(app, db_session))
    assert items_101.call_count == 1 and items_104.call_count == 1

    # The issuer repriced contract 101; everything else re-lists. The
    # routes' responses are replaced in place (re-registering a route
    # for the same URL would leave both matching).
    repriced = [dict(PAGE_ONE[0], price=250_000_000.0), *PAGE_ONE[1:]]
    routes[1].respond(json=repriced, headers={"X-Pages": "2"})
    outcome = await sync_public_contracts(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced"
    # Items-once: contents are immutable once issued, so no contract
    # pays a second items call.
    assert items_101.call_count == 1 and items_104.call_count == 1
    contracts = await _contracts(db_session)
    assert contracts[101].price == pytest.approx(250_000_000.0)
    count = (
        await db_session.execute(select(func.count()).select_from(ContractItem))
    ).scalar_one()
    assert count == 2  # the cached contents re-landed intact


@respx.mock
async def test_vanished_contract_prunes_with_its_items(app, db_session):
    routes = _listing_routes([PAGE_ONE, PAGE_TWO])
    respx.get(f"{ITEMS_URL}101/").respond(json=BPC_ITEMS)
    respx.get(f"{ITEMS_URL}104/").respond(json=MATERIAL_ITEMS)
    await sync_public_contracts(db_session, _make_esi(app, db_session))

    # Contract 101 finished: absent from the next listing (presence is
    # the outstanding signal — the listing carries no status field).
    routes[1].respond(
        json=[PAGE_ONE[1], PAGE_ONE[2]], headers={"X-Pages": "2"}
    )
    outcome = await sync_public_contracts(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced"
    contracts = await _contracts(db_session)
    assert set(contracts) == {102, 103, 104}
    items = (
        (
            await db_session.execute(
                select(ContractItem).where(ContractItem.contract_id == 101)
            )
        )
        .scalars()
        .all()
    )
    assert items == []  # orphaned contents drop with their contract


@respx.mock
async def test_disabled_region_prunes_entirely(app, db_session):
    _listing_routes([PAGE_ONE, PAGE_TWO])
    respx.get(f"{ITEMS_URL}101/").respond(json=BPC_ITEMS)
    respx.get(f"{ITEMS_URL}104/").respond(json=MATERIAL_ITEMS)
    await sync_public_contracts(db_session, _make_esi(app, db_session))

    # The hub toggles off: its data would never revalidate, so it drops.
    hub = (
        await db_session.execute(
            select(SyncHub).where(SyncHub.region_id == FORGE)
        )
    ).scalar_one()
    hub.enabled = False
    await db_session.commit()

    outcome = await sync_public_contracts(db_session, _make_esi(app, db_session))
    assert outcome.status == "synced" and outcome.item_count == 0
    assert await _contracts(db_session) == {}
    count = (
        await db_session.execute(select(func.count()).select_from(ContractItem))
    ).scalar_one()
    assert count == 0


@respx.mock
async def test_items_error_records_family_error(app, db_session):
    _listing_routes([PAGE_ONE, PAGE_TWO])
    # A 500 is not retryable: the family errors, the listing rows stand,
    # and the candidate stays unfetched (next pass retries it).
    respx.get(f"{ITEMS_URL}101/").respond(json={"error": "boom"}, status_code=500)
    respx.get(f"{ITEMS_URL}104/").respond(json={"error": "boom"}, status_code=500)

    outcome = await sync_public_contracts(db_session, _make_esi(app, db_session))

    assert outcome.status == "error"
    assert "500" in (outcome.detail or "")
    contracts = await _contracts(db_session)
    assert set(contracts) == {101, 102, 103, 104}  # partial refresh stands
    assert not contracts[101].items_fetched
    sync = await _sync_row(db_session, KIND_PUBLIC_CONTRACTS)
    assert sync is not None and sync.status == "error"


@respx.mock
async def test_items_404_flags_fetched(app, db_session):
    _listing_routes([PAGE_ONE, PAGE_TWO])
    # A contract that vanished mid-sweep: 404 must not fail the family —
    # flag it fetched and let the next listing pass prune it.
    respx.get(f"{ITEMS_URL}101/").respond(json={}, status_code=404)
    respx.get(f"{ITEMS_URL}104/").respond(json=MATERIAL_ITEMS)

    outcome = await sync_public_contracts(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced"
    contracts = await _contracts(db_session)
    assert contracts[101].items_fetched
    items = (
        (
            await db_session.execute(
                select(ContractItem).where(ContractItem.contract_id == 101)
            )
        )
        .scalars()
        .all()
    )
    assert items == []


@respx.mock
async def test_items_unparseable_defers_without_flagging(app, db_session):
    """A zero-length 200 (live: ESI cache poison on a live contract's
    items, 2026-12-22, 239441019) defers the candidate — not flagged
    fetched, no items rows, retried next pass — while the family and
    the sibling candidates land. Unlike a 404 there is nothing to
    prune: the contract is live and its contents immutable-once-issued,
    so flagging fetched would silently lose them."""
    _listing_routes([PAGE_ONE, PAGE_TWO])
    respx.get(f"{ITEMS_URL}101/").respond(content=b"")
    respx.get(f"{ITEMS_URL}104/").respond(json=MATERIAL_ITEMS)

    outcome = await sync_public_contracts(db_session, _make_esi(app, db_session))

    assert outcome.status == "synced"  # one poison contract is not family news
    contracts = await _contracts(db_session)
    assert not contracts[101].items_fetched  # deferred, retried next pass
    assert contracts[104].items_fetched  # the sweep kept moving
    items = (
        (
            await db_session.execute(
                select(ContractItem).where(ContractItem.contract_id == 101)
            )
        )
        .scalars()
        .all()
    )
    assert items == []
    sync = await _sync_row(db_session, KIND_PUBLIC_CONTRACTS)
    assert sync is not None and sync.status == "ok"


@respx.mock
async def test_malformed_items_line_records_family_error(app, db_session):
    """A payload-shape bug (here: a line missing a required key) is a
    recorded family error, not an unhandled tick crash — the first cold
    sweep's lesson (KeyError on is_blueprint_copy, 2026-12-01)."""
    _listing_routes([PAGE_ONE, PAGE_TWO])
    respx.get(f"{ITEMS_URL}101/").respond(json=[{"record_id": 9001}])
    respx.get(f"{ITEMS_URL}104/").respond(json=[{"record_id": 9002}])

    outcome = await sync_public_contracts(db_session, _make_esi(app, db_session))

    assert outcome.status == "error"
    assert "KeyError" in (outcome.detail or "")
    sync = await _sync_row(db_session, KIND_PUBLIC_CONTRACTS)
    assert sync is not None and sync.status == "error"


@respx.mock
async def test_admin_observability_family_and_hub_column(app, client, db_session):
    await _login(client)
    _listing_routes([PAGE_ONE, PAGE_TWO])
    respx.get(f"{ITEMS_URL}101/").respond(json=BPC_ITEMS)
    respx.get(f"{ITEMS_URL}104/").respond(json=MATERIAL_ITEMS)
    await sync_public_contracts(db_session, _make_esi(app, db_session))

    response = await client.get("/admin/sync")
    assert response.status_code == 200
    # The family went live: the live row's source line renders (the
    # pending placeholder — "per enabled hub region" alone — is gone).
    assert "/contracts/public/{region_id}/" in response.text
    assert "4 contracts" in response.text
    # The disabled seed hubs state their scan state.
    assert "not scanned" in response.text


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})
