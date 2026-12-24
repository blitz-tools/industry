"""Market manager tests (M15's sync_hubs): the seed rows' idempotent
ensure, toggle/delete rules (seeds never delete), custom CRUD with the
idempotent add, the scope-prerequisite badge, the region type-ahead
(catalog population + ESI-down degradation), the player-structure
search filters, and the admin-level observability content (pending
families + the hub-expansion gate). ESI is mocked with respx (region
name resolution and the catalog endpoints, never at page render)."""

from urllib.parse import parse_qs, urlparse

import pytest
import respx
from httpx import Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.db import utc_now
from app.markets import MARKETS_SCOPE, SEED_HUBS
from app.models import (
    Character,
    CostIndex,
    DataSync,
    RateLimitObservation,
    SyncHub,
    SyncRun,
    UniverseLocation,
    UniverseRegion,
)
from tests.conftest import token_response

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
REGIONS_LIST_URL = "https://esi.test/latest/universe/regions/"
NAMES_URL = "https://esi.test/latest/universe/names/"


async def _login(client):
    """Authenticate through the mocked SSO flow (call inside a respx
    context); returns the session-carrying client."""
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})
    return client


def seed_region(db_session, region_id, name):
    db_session.add(UniverseRegion(region_id=region_id, name=name))


def seed_structure_location(
    db_session,
    location_id=1_000_000_000_001,
    name="5 Times Nearly Winners",
    system_id=30004482,
    restricted=False,
):
    db_session.add(
        UniverseLocation(
            location_id=location_id,
            kind="structure",
            name=name,
            system_id=system_id,
            restricted=restricted,
        )
    )


async def seed_custom_hub(db_session, **overrides) -> SyncHub:
    hub = SyncHub(
        kind=overrides.pop("kind", "region"),
        name=overrides.pop("name", "Delve"),
        region_id=overrides.pop("region_id", 10000016),
        location_id=overrides.pop("location_id", None),
        enabled=overrides.pop("enabled", True),
        is_seed=False,
        **overrides,
    )
    db_session.add(hub)
    await db_session.flush()
    return hub


async def _hubs(db_session) -> list[SyncHub]:
    db_session.expire_all()
    return list((await db_session.execute(select(SyncHub))).scalars().all())


async def _seed_id(db_session, region_id: int) -> int:
    return (
        await db_session.execute(
            select(SyncHub.id).where(SyncHub.region_id == region_id)
        )
    ).scalar_one()


# --- Seeds and the page render -------------------------------------------------


@respx.mock
async def test_seed_hubs_created_on_first_render(app, client, db_session):
    """The reader-side ensure: the first render seeds the five trade
    hubs, The Forge enabled alone (the staged rollout), the rest
    disabled with is_seed set."""
    response = await (await _login(client)).get("/markets")
    assert response.status_code == 200
    hubs = await _hubs(db_session)
    assert len(hubs) == 5
    by_region = {hub.region_id: hub for hub in hubs}
    for region_id, name, _, enabled in SEED_HUBS:
        hub = by_region[region_id]
        assert hub.name == name
        assert hub.is_seed
        assert hub.enabled is enabled
        assert hub.kind == "region"


@respx.mock
async def test_seed_hubs_idempotent(app, client, db_session):
    logged_in = await _login(client)
    await logged_in.get("/markets")
    await logged_in.get("/markets")
    assert len(await _hubs(db_session)) == 5


@respx.mock
async def test_seed_region_ids_canonical(app, client, db_session):
    """#298's regression pin: the seed rows' hub labels must resolve to
    the canonical region ids. The original literals pointed Heimatar/
    Metropolis/Sinq Laison at Placid/Kador/Everyshore — valid regions,
    so the ESI order syncs fetched the wrong books silently for weeks,
    and no test derived from SEED_HUBS could notice (this one
    hard-codes the EVE-canonical numerals rather than the tuple
    constants, so a re-typo fails here)."""
    await (await _login(client)).get("/markets")
    by_name = {hub.name: hub.region_id for hub in await _hubs(db_session)}
    assert by_name == {
        "The Forge": 10000002,
        "Domain": 10000043,
        "Heimatar": 10000030,
        "Metropolis": 10000042,
        "Sinq Laison": 10000032,
    }


@respx.mock
async def test_page_groups_and_markup(app, client, db_session):
    """The mockup's shape: group rows, the seed location cell, status
    badges, the footer counts — and no mockup-only chrome (.anno/.var)
    or bare None renders."""
    response = await (await _login(client)).get("/markets")
    text = response.text
    assert "Trade hubs" in text
    assert "Player markets — full edit/delete" in text
    assert "Jita · region 10000002" in text
    assert '<span class="badge owned">enabled</span>' in text
    assert '<span class="badge plan-state">disabled</span>' in text
    # The provenance footer: explicit enabled/disabled counts, and the
    # staged rollout's why (headroom, rate limits) stays on the admin
    # page — user-facing surfaces state what, never why.
    assert "1 of 5 trade hubs enabled" in text
    assert "0 player markets" in text
    assert "headroom" not in text
    assert "rate-limit" not in text
    assert "seed" not in text
    assert 'id="nav-market-group"' in text
    assert "anno" not in text
    assert 'class="var"' not in text
    assert 'value="None"' not in text
    # The form panel hides until a link asks for it.
    assert '<div class="card overflow-visible" id="market-form" hidden>' in text
    # Observability is admin-level (owner direction 2026-11-30): the
    # sync-families and headroom cards render on Admin > Observability,
    # never here — and the page content never points at admin surfaces
    # (the sidebar's Admin group is separate; a future multi-user/RBAC
    # system decides who sees those).
    assert "Sync families" not in text
    assert "Rate-limit headroom" not in text
    main = text.split("<main", 1)[1]
    assert "/admin/" not in main


@respx.mock
async def test_unauthenticated_redirects(app, client):
    plain = client
    assert (await plain.get("/markets")).status_code == 302
    search = await plain.get("/markets/regions/search", params={"q": "dom"})
    assert search.status_code == 403
    assert (await plain.post("/markets", data={"kind": "region"})).status_code == 303


# --- Toggle and delete ----------------------------------------------------------


@respx.mock
async def test_toggle_hub_flips_both_ways(app, client, db_session):
    logged_in = await _login(client)
    await logged_in.get("/markets")  # seed
    forge_id = await _seed_id(db_session, 10000002)
    domain_id = await _seed_id(db_session, 10000043)

    response = await logged_in.post(f"/markets/{forge_id}/toggle")
    assert response.status_code == 303
    response = await logged_in.post(f"/markets/{domain_id}/toggle")
    assert response.status_code == 303
    hubs = {hub.region_id: hub for hub in await _hubs(db_session)}
    assert hubs[10000002].enabled is False
    assert hubs[10000043].enabled is True


@respx.mock
async def test_delete_seed_blocked(app, client, db_session):
    """Seed rows never delete — the delete route redirects untouched."""
    logged_in = await _login(client)
    await logged_in.get("/markets")
    forge_id = await _seed_id(db_session, 10000002)
    response = await logged_in.post(f"/markets/{forge_id}/delete")
    assert response.status_code == 303
    assert len(await _hubs(db_session)) == 5


@respx.mock
async def test_delete_custom_hub(app, client, db_session):
    logged_in = await _login(client)
    hub = await seed_custom_hub(db_session)
    await db_session.commit()
    response = await logged_in.post(f"/markets/{hub.id}/delete")
    assert response.status_code == 303
    assert len(await _hubs(db_session)) == 0


# --- Add / edit -----------------------------------------------------------------


@respx.mock
async def test_add_custom_region_hub(app, client, db_session):
    """A custom region adds enabled (the headroom gate is the sync
    loop's job), name from ESI at save time."""
    respx.get("https://esi.test/latest/universe/regions/10000016/").respond(
        json={"name": "Delve"}
    )
    logged_in = await _login(client)
    response = await logged_in.post(
        "/markets", data={"kind": "region", "region_id": "10000016"}
    )
    assert response.status_code == 303, response.text
    hubs = await _hubs(db_session)
    assert len(hubs) == 1
    assert (hubs[0].name, hubs[0].region_id, hubs[0].enabled) == (
        "Delve",
        10000016,
        True,
    )
    assert not hubs[0].is_seed


@respx.mock
async def test_add_seed_region_is_noop(app, client, db_session):
    """Adding an already-seeded region is an idempotent no-op — no
    re-enable (the disabled state is the gate's decision; the toggle is
    the deliberate enable control)."""
    logged_in = await _login(client)
    await logged_in.get("/markets")  # seed
    response = await logged_in.post(
        "/markets", data={"kind": "region", "region_id": "10000043"}
    )
    assert response.status_code == 303
    hubs = await _hubs(db_session)
    assert len(hubs) == 5
    domain = next(hub for hub in hubs if hub.region_id == 10000043)
    assert domain.enabled is False


@respx.mock
async def test_add_structure_hub(app, client, db_session):
    """A player-structure market adds from the sighting, landing in the
    player-markets group."""
    seed_structure_location(db_session)
    await db_session.commit()
    logged_in = await _login(client)
    response = await logged_in.post(
        "/markets", data={"kind": "structure", "location_id": "1000000000001"}
    )
    assert response.status_code == 303, response.text
    hubs = await _hubs(db_session)
    assert len(hubs) == 1
    assert (hubs[0].kind, hubs[0].name, hubs[0].location_id) == (
        "structure",
        "5 Times Nearly Winners",
        1_000_000_000_001,
    )


@respx.mock
async def test_add_structure_requires_sighting(app, client, db_session):
    """An unknown or restricted location id is a form error (422), not
    a row."""
    seed_structure_location(db_session, location_id=1_000_000_000_002,
                            name=None, restricted=True)
    await db_session.commit()
    logged_in = await _login(client)
    response = await logged_in.post(
        "/markets", data={"kind": "structure", "location_id": "9999999999999"}
    )
    assert response.status_code == 422
    assert "Pick a structure from the list" in response.text
    # No custom row landed (the 422 re-render seeds the five hubs —
    # only those exist).
    hubs = await _hubs(db_session)
    assert all(hub.is_seed for hub in hubs)


@respx.mock
async def test_add_region_resolution_failure(app, client, db_session):
    """A region neither ESI nor the local catalog knows is a form
    error, never a nameless row."""
    respx.get("https://esi.test/latest/universe/regions/99999999/").respond(
        status_code=404
    )
    logged_in = await _login(client)
    response = await logged_in.post(
        "/markets", data={"kind": "region", "region_id": "99999999"}
    )
    assert response.status_code == 422
    assert "could not be resolved" in response.text
    # No custom row landed (the 422 re-render seeds the five hubs —
    # only those exist).
    hubs = await _hubs(db_session)
    assert all(hub.is_seed for hub in hubs)


@respx.mock
async def test_edit_custom_hub_renames(app, client, db_session):
    """Edit is rename-only for custom hubs; the target is immutable."""
    hub = await seed_custom_hub(db_session, name="Delve")
    await db_session.commit()
    logged_in = await _login(client)
    response = await logged_in.post(
        "/markets",
        data={"hub_id": str(hub.id), "kind": "region", "name": "Delve (home)"},
    )
    assert response.status_code == 303, response.text
    hubs = await _hubs(db_session)
    assert hubs[0].name == "Delve (home)"
    assert hubs[0].region_id == 10000016


@respx.mock
async def test_form_panel_reveal_and_edit_prefill(app, client, db_session):
    """?form=add reveals the panel; ?hub=<custom> reveals it prefilled;
    a seed id never opens the form (seeds toggle, they don't edit)."""
    logged_in = await _login(client)
    hub = await seed_custom_hub(db_session)
    await db_session.commit()
    await logged_in.get("/markets")  # seed
    seed_id = await _seed_id(db_session, 10000002)

    hidden = await logged_in.get("/markets")
    assert '<div class="card overflow-visible" id="market-form" hidden>' in hidden.text
    assert ">Add market</a>" in hidden.text  # header button shows
    added = await logged_in.get("/markets?form=add")
    assert 'id="market-form">\n' in added.text.replace("  ", "")
    assert "Add market" in added.text
    # The header button hides while the panel is open — one Add market
    # control at a time.
    assert ">Add market</a>" not in added.text
    editing = await logged_in.get(f"/markets?hub={hub.id}")
    assert f"Edit — {hub.name}" in editing.text
    assert f'name="hub_id" value="{hub.id}"' in editing.text
    seed_link = await logged_in.get(f"/markets?hub={seed_id}")
    assert '<div class="card overflow-visible" id="market-form" hidden>' in seed_link.text


@respx.mock
async def test_partial_unique_region(app, client, db_session):
    """The partial unique index: one row per region, duplicates are
    schema-blocked."""
    await seed_custom_hub(db_session, region_id=10000016)
    await db_session.commit()
    db_session.add(SyncHub(kind="region", name="Also Delve", region_id=10000016))
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


# --- Scope-prerequisite state ----------------------------------------------------


@respx.mock
async def test_structure_scope_needed_badge(app, client, db_session):
    """With no rostered character holding the structures-market scope,
    structure rows show the prerequisite state, never an error — and
    the badge names the exact scope with a Roster pointer (the
    remediation is a link, not narrated help)."""
    hub = await seed_custom_hub(
        db_session, kind="structure", region_id=None,
        location_id=1_000_000_000_001, name="5 Times Nearly Winners",
    )
    await db_session.commit()
    response = await (await _login(client)).get("/markets")
    assert '<span class="badge missing">scope needed</span>' in response.text
    assert hub.name in response.text
    assert MARKETS_SCOPE in response.text
    assert 'href="/characters"' in response.text  # re-auth on the Roster


@respx.mock
async def test_structure_scope_held_renders_enabled(app, client, db_session):
    """A character holding the scope flips the badge to the normal
    enabled state."""
    db_session.add(
        Character(
            character_id=5678,
            name="Scoped Pilot",
            owner_hash="owner-hash-2",
            scopes=f"publicData {MARKETS_SCOPE}",
            access_token="tok",
            access_token_expires_at=utc_now(),
            refresh_token="R2",
        )
    )
    await seed_custom_hub(
        db_session, kind="structure", region_id=None,
        location_id=1_000_000_000_001, name="5 Times Nearly Winners",
    )
    await db_session.commit()
    response = await (await _login(client)).get("/markets")
    assert "scope needed" not in response.text
    assert '<span class="badge owned">enabled</span>' in response.text


# --- Type-aheads -------------------------------------------------------------------


@respx.mock
async def test_region_search_local_with_hub_state(app, client, db_session):
    """The type-ahead reads the local catalog (the list endpoint's ids
    all known, so no bulk POST) and badges seeded regions with their
    hub state."""
    seed_region(db_session, 10000043, "Domain")
    seed_region(db_session, 10000016, "Delve")
    await db_session.commit()
    respx.get(REGIONS_LIST_URL).respond(json=[10000043, 10000016])
    logged_in = await _login(client)
    await logged_in.get("/markets")  # seed the hubs
    response = await logged_in.get("/markets/regions/search", params={"q": "dom"})
    assert response.status_code == 200
    regions = response.json()["regions"]
    assert [region["name"] for region in regions] == ["Domain"]
    assert regions[0]["region_id"] == 10000043
    assert regions[0]["hub_state"] == "disabled"


@respx.mock
async def test_region_search_populates_catalog(app, client, db_session):
    """First search populates universe_regions: the id list, then one
    bulk POST /universe/names/ for the missing names (the ids→names
    direction — /universe/ids/ goes the other way)."""
    respx.get(REGIONS_LIST_URL).respond(json=[10000043])
    respx.post(NAMES_URL).respond(
        json=[{"id": 10000043, "name": "Domain", "category": "region"}]
    )
    logged_in = await _login(client)
    response = await logged_in.get("/markets/regions/search", params={"q": "dom"})
    assert response.status_code == 200
    assert [region["name"] for region in response.json()["regions"]] == ["Domain"]
    stored = (
        await db_session.execute(select(UniverseRegion))
    ).scalars().all()
    assert [(row.region_id, row.name) for row in stored] == [(10000043, "Domain")]
    # The bulk call happened exactly once.
    assert respx.post(NAMES_URL).call_count == 1


@respx.mock
async def test_region_search_esi_down_degrades(app, client, db_session):
    """ESI unreachable: the search degrades to local ILIKE over
    whatever system resolution already cached — never an error."""
    seed_region(db_session, 10000043, "Domain")
    await db_session.commit()
    respx.get(REGIONS_LIST_URL).respond(status_code=500)
    logged_in = await _login(client)
    response = await logged_in.get("/markets/regions/search", params={"q": "dom"})
    assert response.status_code == 200
    assert [region["name"] for region in response.json()["regions"]] == ["Domain"]


@respx.mock
async def test_structure_search_filters(app, client, db_session):
    """The structure search excludes restricted sightings and structures
    already on the hub list; each row carries its system name."""
    seed_structure_location(
        db_session, location_id=1_000_000_000_001, name="5 Times Nearly Winners"
    )
    seed_structure_location(
        db_session, location_id=1_000_000_000_002, name="Restricted Fort",
        restricted=True,
    )
    seed_structure_location(
        db_session, location_id=1_000_000_000_003, name="Already Listed"
    )
    db_session.add(
        UniverseLocation(location_id=30004482, kind="solar_system", name="Amamake")
    )
    await seed_custom_hub(
        db_session, kind="structure", region_id=None,
        location_id=1_000_000_000_003, name="Already Listed",
    )
    await db_session.commit()
    logged_in = await _login(client)
    response = await logged_in.get("/markets/structures/search", params={"q": ""})
    assert response.status_code == 200
    structures = response.json()["structures"]
    # Empty query still lists (the form opens with suggestions); the
    # restricted and already-added sightings never appear.
    assert [structure["name"] for structure in structures] == [
        "5 Times Nearly Winners"
    ]
    assert structures[0]["system_name"] == "Amamake"
    # CONTAINS match, not prefix — the mockup's own example finds the
    # structure mid-name ("Amamake - 5 times nearly AT winners").
    mid = await logged_in.get("/markets/structures/search", params={"q": "Nearly"})
    assert [s["name"] for s in mid.json()["structures"]] == [
        "5 Times Nearly Winners"
    ]


# --- The observability content (admin-level, owner direction 2026-11-30) ----------


@respx.mock
async def test_admin_page_families_live_and_pending(app, client, db_session):
    """Admin > Observability holds the families table: every family
    reads the one stored dataset (latest run + live count). A family
    that has never run renders the pending chip — the band completed
    2026-12-01, so no placeholder rows remain (the live-but-never-run
    chips stand until their first sync)."""
    db_session.add(
        DataSync(
            kind="cost-indices",
            owner_type="public",
            owner_id=0,
            status="ok",
            synced_at=utc_now(),
        )
    )
    db_session.add(
        SyncRun(
            kind="cost-indices",
            owner_type="public",
            owner_id=0,
            status="ok",
            duration_ms=1500,
            item_count=2,
            started_at=utc_now(),
        )
    )
    db_session.add(CostIndex(system_id=1, activity="manufacturing", cost_index=0.1))
    db_session.add(CostIndex(system_id=2, activity="manufacturing", cost_index=0.2))
    await db_session.commit()
    response = await (await _login(client)).get("/admin/sync")
    assert response.status_code == 200
    text = response.text
    assert "Cost indices" in text
    assert "2" in text  # the live row count
    assert '<span class="badge owned">fresh</span>' in text
    for label in ("Public contracts", "Orders", "History", "LP store offers"):
        assert label in text
    # The band's placeholder rows are gone; never-run live families
    # still carry the pending chip until their first sync.
    assert '<span class="badge missing">pending</span>' in text


@respx.mock
async def test_admin_page_lists_market_hubs(app, client, db_session):
    """Admin > Observability shows the sync-side view of the whole hub
    set — every trade hub, custom region, and player market with its
    enabled/scope state, not just expansion candidates (owner direction
    2026-11-30: durable panels, not milestone-framed ones)."""
    await seed_custom_hub(
        db_session, kind="structure", region_id=None,
        location_id=1_000_000_000_001, name="5 Times Nearly Winners",
    )
    await db_session.commit()
    response = await (await _login(client)).get("/admin/sync")
    assert response.status_code == 200
    text = response.text
    assert "Market hubs" in text
    for _, name, _, _ in SEED_HUBS:
        assert name in text  # all five, enabled and disabled alike
    assert "5 Times Nearly Winners" in text
    assert '<span class="badge owned">enabled</span>' in text
    assert '<span class="badge plan-state">disabled</span>' in text
    # No scope-holding character seeded: the player market shows its
    # prerequisite state, with the scope named and the Roster pointer.
    assert '<span class="badge missing">scope needed</span>' in text
    assert MARKETS_SCOPE in text
    assert 'href="/characters"' in text
    # The milestone-framed candidates table is gone.
    assert "Next hub expansion candidates" not in text
    assert "orders family not landed" not in text


# --- The client's POST path -----------------------------------------------------------


@respx.mock
async def test_post_public_records_telemetry(app, db_session):
    """post_public rides the limiter and the rate-limit telemetry like
    every request shape (the never-ride-limits standing requirement),
    and raises ESIError on non-2xx."""
    from app.esi.client import ESIClient, ESIStatusError
    from tests.conftest import TEST_SETTINGS

    respx.post(NAMES_URL).mock(
        side_effect=[
            Response(
                200,
                json=[{"id": 10000043, "name": "Domain", "category": "region"}],
                headers={
                    "X-Ratelimit-Group": "universe",
                    "X-Ratelimit-Limit": "150/15m",
                    "X-Ratelimit-Remaining": "148",
                    "X-Ratelimit-Used": "2",
                },
            ),
            Response(500, json={"error": "boom"}),
        ]
    )
    client_ = ESIClient(
        app.state.http,
        TEST_SETTINGS,
        db_session,
        clock=app.state.esi_clock,
        limiter=app.state.esi_limiter,
    )
    body = await client_.post_public("/universe/names/", json_body=[10000043])
    assert body[0]["name"] == "Domain"
    observation = (
        await db_session.execute(
            select(RateLimitObservation).where(
                RateLimitObservation.path == "/universe/names/"
            )
        )
    ).scalar_one()
    assert observation.group == "universe"
    assert observation.rate_remaining == 148
    with pytest.raises(ESIStatusError):
        await client_.post_public("/universe/names/", json_body=[10000043])


# --- The planner's sell-side market selector (market_state) ---------------------


async def test_market_state_defaults_to_the_forge(db_session):
    """The default is **Auto** (#490): the multi-hub walk sentinel,
    labeled per side — cheapest on the buy walk, best return on the
    sell recommendation; the seeded trade hubs keep their
    "Region — hub system" labels."""
    from app.markets import (
        AUTO_BUY_LABEL,
        AUTO_SELL_LABEL,
        auto_hub,
        hub_label,
        market_state,
    )

    rows, chosen, default = await market_state(db_session, {})
    forge = next(row for row in rows if row.region_id == 10000002)
    assert chosen is not None and chosen.id == default.id == 0
    assert chosen == auto_hub()
    assert hub_label(chosen) == AUTO_BUY_LABEL
    assert hub_label(chosen, sell=True) == AUTO_SELL_LABEL
    assert hub_label(forge) == "The Forge — Jita"
    # Disabled seed hubs never list.
    assert not any(row.region_id == 10000043 for row in rows)


async def test_market_state_pinned_default_keeps_the_forge(db_session):
    """`auto_default=False` keeps the pinned-market default — the
    capability surfaces' contract (the catalog-scale margins batch
    stays pinned-market in #490's v1)."""
    from app.markets import market_state

    _rows, chosen, default = await market_state(
        db_session, {}, auto_default=False
    )
    assert chosen is not None and chosen.id == default.id
    assert default.region_id == 10000002


async def test_market_state_override_and_fallback(db_session):
    """An explicit mkt picks another enabled hub; an id that isn't an
    enabled hub (unknown, or disabled) falls back to the default —
    the facility selectors' semantics. mkt=0 pins Auto back
    explicitly."""
    from app.markets import auto_hub, market_state

    hub = await seed_custom_hub(db_session)  # Delve, enabled, non-seed
    _, chosen, default = await market_state(db_session, {"mkt": str(hub.id)})
    assert chosen is not None and chosen.id == hub.id
    assert default.id == 0

    _, auto_choice, _ = await market_state(db_session, {"mkt": "0"})
    assert auto_choice == auto_hub()

    _, fallback, _ = await market_state(db_session, {"mkt": "999999"})
    assert fallback is not None and fallback.id == default.id


async def test_market_state_structure_hub_label(db_session):
    """A player market lists with its system; the custom region hub
    carries its bare name (no hub system)."""
    from app.markets import hub_label, market_state

    seed_structure_location(db_session)  # the sighting: system_id 30004482
    db_session.add(
        UniverseLocation(location_id=30004482, kind="solar_system", name="Amamake")
    )
    hub = await seed_custom_hub(
        db_session,
        kind="structure",
        name="5 Times Nearly Winners",
        location_id=1_000_000_000_001,
    )
    _, chosen, _ = await market_state(db_session, {"mkt": str(hub.id)})
    assert chosen is not None and hub_label(chosen) == (
        "5 Times Nearly Winners · Amamake"
    )


async def test_market_state_nothing_enabled(db_session):
    """A registry with every hub disabled is a real state (the staged
    rollout's owner toggle): no rows, no chosen, no default."""
    from sqlalchemy import update

    from app.markets import ensure_seed_hubs, market_state

    # The seeds ensure lazily on first read — ensure them before
    # disabling, or the update matches nothing and the ensure re-lands
    # The Forge enabled.
    await ensure_seed_hubs(db_session)
    await db_session.execute(update(SyncHub).values(enabled=False))
    await db_session.commit()
    rows, chosen, default = await market_state(db_session, {})
    assert rows == [] and chosen is None and default is None


# --- The buy-side selector beside the sell side (issue #189) ---------------------


async def test_buy_market_state_follows_the_sell_choice(db_session):
    """#490: absent bmkt means **Auto** — each side defaults to the
    multi-hub walk independently; bmkt=0 pins Auto explicitly; an
    explicit bmkt picks an enabled hub; unknown ids fall back to the
    default."""
    from app.markets import auto_hub, buy_market_state, market_state

    hub = await seed_custom_hub(db_session)  # Delve, enabled, non-seed
    _rows, forge, _default = await market_state(db_session, {})

    # Absent: the buy side defaults to Auto, whatever the sell side.
    assert await buy_market_state(db_session, {}, forge) == auto_hub()
    assert await buy_market_state(db_session, {}, hub) == auto_hub()
    # An explicit bmkt picks another enabled hub.
    buy = await buy_market_state(db_session, {"bmkt": str(hub.id)}, forge)
    assert buy is not None and buy.id == hub.id
    # bmkt=0 pins Auto back after a sell-side pin.
    assert await buy_market_state(db_session, {"bmkt": "0"}, forge) == auto_hub()
    # Unknown or disabled ids fall back to the default (Auto).
    fallback = await buy_market_state(db_session, {"bmkt": "999999"}, forge)
    assert fallback is not None and fallback.id == 0


async def test_buy_market_state_pinned_default_follows_the_sell_choice(db_session):
    """`auto_default=False` keeps #189's rule: absent bmkt means the
    sell side's hub — the capability surfaces' contract."""
    from app.markets import buy_market_state, market_state

    hub = await seed_custom_hub(db_session)  # Delve, enabled, non-seed
    _rows, _chosen, forge_default = await market_state(
        db_session, {}, auto_default=False
    )
    assert await buy_market_state(
        db_session, {}, forge_default, auto_default=False
    ) is forge_default
    buy = await buy_market_state(
        db_session, {}, hub, auto_default=False
    )
    assert buy is hub


async def test_buy_market_state_no_sell_market(db_session):
    """No sell hub (nothing enabled) means no buy hub either — the
    panel renders its no-market state on both sides."""
    from sqlalchemy import update

    from app.markets import buy_market_state, ensure_seed_hubs, market_state

    await ensure_seed_hubs(db_session)
    await db_session.execute(update(SyncHub).values(enabled=False))
    await db_session.commit()
    _rows, chosen, _default = await market_state(db_session, {})
    assert chosen is None
    assert await buy_market_state(db_session, {"bmkt": "1"}, chosen) is None


async def test_startup_seed_pass_seeds_before_any_render(app, db_session):
    """#326's anomaly resolution (the owner's 2026-12-15 call): the
    startup seed pass plants the five hub rows before any render —
    `ensure_seed_hubs` inside GETs stays a no-op select, and the
    render-purity convention holds without exception."""
    from app.main import seed_startup_state

    await seed_startup_state(app.state.session_factory)

    hubs = await _hubs(db_session)
    assert len(hubs) == 5
    by_region = {hub.region_id: hub for hub in hubs}
    for region_id, name, _, enabled in SEED_HUBS:
        hub = by_region[region_id]
        assert hub.name == name
        assert hub.is_seed
        assert hub.enabled is enabled
    # Idempotent: a second startup pass writes nothing.
    await seed_startup_state(app.state.session_factory)
    assert len(await _hubs(db_session)) == 5


async def test_startup_seed_pass_skips_in_maintenance_mode(app, db_session, monkeypatch):
    """Read-only maintenance mode holds the database: the startup seed
    skips, and the first sync pass (or the next unheld startup)
    seeds."""
    from app import main as app_main
    from app.main import seed_startup_state

    async def held():
        return True

    monkeypatch.setattr(app_main, "maintenance_mode", held)
    await seed_startup_state(app.state.session_factory)
    assert await _hubs(db_session) == []
