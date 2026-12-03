"""Capability route tests (M12 slice 2): the ranked surface — pool
picker semantics (corp default / full roster / explicit character
selection, the pool-relative footnote's scenario), the on-demand
snapshot (first visit computes, Refresh replaces), paging over the
ranked table, and the fixed buildability grouping with the
Fewest-gaps within-group order. The planner_db fixture seeds the
world; SSO login drives the same callback the other route suites
use."""

from urllib.parse import parse_qs, urlparse

import respx
from sqlalchemy import text

from app.esi.assets import OWNER_CHARACTER, OWNER_CORPORATION
from tests.conftest import token_response
from tests.test_planner_plan import (  # noqa: F401  (fixture)
    CORP_MEMBER,
    MAIN,
    OUT_OF_CORP,
    planner_db,
)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


async def _seed_cpg_original(db, owner_type, owner_id, item_id=3101):
    from app.models import Blueprint

    db.add(
        Blueprint(
            owner_type=owner_type, owner_id=owner_id, item_id=item_id,
            type_id=20411, location_id=60003743, location_flag="Hangar",
            quantity=1, runs=-1, material_efficiency=0, time_efficiency=0,
        )
    )
    await db.commit()


async def _seed_pad_products(db, count=60):
    """`count` one-node partial products so the table pages: 'Pad
    Product N' built from 'Pad Blueprint N' (never owned — one
    blueprint gap each, name-sorted within the partial group)."""
    for i in range(count):
        await db.execute(
            text(f"INSERT INTO sde_invTypes VALUES ({30000 + i},"
                 f" 'Pad Product {i}', 1.0, 1.0, 26, 1)")
        )
        await db.execute(
            text(f"INSERT INTO sde_industryActivityProducts VALUES"
                 f" ({40000 + i}, 1, {30000 + i}, 1)")
        )
    await db.commit()


@respx.mock
async def test_capability_requires_auth(client):
    response = await client.get("/capability", follow_redirects=False)
    assert response.status_code == 302


@respx.mock
async def test_capability_post_requires_auth(client):
    response = await client.post("/capability/refresh", follow_redirects=False)
    assert response.status_code == 302


@respx.mock
async def test_capability_page_computes_and_renders(client, planner_db):  # noqa: F811
    await _login(client)
    await _seed_cpg_original(planner_db, OWNER_CORPORATION, 98000001)
    response = await client.get("/capability")
    assert response.status_code == 200
    assert "Recommended end products" in response.text
    # The fixed grouping captions, in order.
    assert (
        response.text.index("Producible — every chain layer buildable")
        < response.text.index("Partial — buildable with gaps surfaced")
        < response.text.index("Blocked — a chain layer has no in-pool path")
    )
    # The Typhoon: blueprint owned by the corp, gates held by the main —
    # producible, with the Plan link to the planner's target param.
    typhoon = response.text.index("Typhoon</td>")
    assert "producible" in response.text[typhoon:typhoon + 400]
    assert 'href="/planner?target=644"' in response.text
    # The staged-disabled margin chip (Fewest gaps active).
    assert "Fewest gaps" in response.text
    assert "Est. margin" in response.text
    # The footer's computed counts and the snapshot freshness line.
    assert "7 buildable products" in response.text
    assert "snapshot computed" in response.text
    # The pool picker's three options.
    assert "Full roster" in response.text
    assert "Pick characters" in response.text


@respx.mock
async def test_capability_pool_modes(client, planner_db):  # noqa: F811
    await _login(client)
    await _seed_cpg_original(planner_db, OWNER_CHARACTER, OUT_OF_CORP,
                             item_id=3102)

    # Default (corp) pool: the out-of-corp owner's blueprint is not a
    # path — the Typhoon reads partial.
    response = await client.get("/capability")
    assert 'href="/planner?target=644"' not in response.text

    # Custom pool chipping the out-of-corp character in: producible
    # (the pool-relative footnote's scenario).
    response = await client.get(
        "/capability", params={"pool": "custom", "chars": f"{MAIN},{OUT_OF_CORP}"}
    )
    assert 'href="/planner?target=644"' in response.text

    # The full roster: its own snapshot, distinct from the corp pool's.
    response = await client.get("/capability", params={"pool": "roster"})
    assert 'href="/planner?target=644"' in response.text


@respx.mock
async def test_capability_paging(client, planner_db):  # noqa: F811
    await _login(client)
    await _seed_pad_products(planner_db, count=60)
    response = await client.get("/capability")
    assert "Pad Product 0" in response.text
    assert "Pad Product 49" in response.text
    assert "Pad Product 50" not in response.text

    response = await client.get("/capability", params={"page": 2})
    assert "Pad Product 50" in response.text
    assert "Pad Product 59" in response.text
    assert "Pad Product 0" not in response.text

    # Out-of-range pages clamp to the last page.
    response = await client.get("/capability", params={"page": 99})
    assert "Pad Product 59" in response.text


@respx.mock
async def test_capability_sorts_within_group_by_fewest_gaps(client, planner_db):  # noqa: F811
    await _login(client)
    # The Charon's bill gains the CPG: two blueprint gaps where the
    # other partial rows carry one — the Charon sorts after them.
    await planner_db.execute(
        text("INSERT INTO sde_industryActivityMaterials"
             " VALUES (20186, 1, 20410, 1)")
    )
    await planner_db.commit()
    response = await client.get("/capability")
    assert response.text.index("Charon") > response.text.index("Typhoon Fleet Issue")


@respx.mock
async def test_capability_refresh_recomputes(client, planner_db):  # noqa: F811
    await _login(client)
    response = await client.get("/capability")
    assert 'href="/planner?target=644"' not in response.text  # CPG unowned

    await _seed_cpg_original(planner_db, OWNER_CORPORATION, 98000001)
    response = await client.post("/capability/refresh", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/capability")

    response = await client.get("/capability")
    assert 'href="/planner?target=644"' in response.text
