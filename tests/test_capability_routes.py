"""Capability route tests (M12 slice 2): the ranked surface — pool
picker semantics (corp default / full roster / explicit character
selection, the pool-relative footnote's scenario), the on-demand
snapshot (first visit computes, Refresh replaces), paging over the
ranked table, and the fixed buildability grouping with the
Fewest-gaps within-group order. The planner_db fixture seeds the
world; SSO login drives the same callback the other route suites
use."""

from datetime import datetime
from urllib.parse import parse_qs, urlparse

import respx
from sqlalchemy import text

from app.esi.assets import OWNER_CHARACTER, OWNER_CORPORATION
from tests.conftest import token_response
from tests.test_planner_chain import seed_panther_sde  # noqa: F401 (helper)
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
            text(f"INSERT INTO sde_invTypes (typeID, typeName, volume,"
                 f" packagedVolume, groupID, published) VALUES"
                 f" ({30000 + i}, 'Pad Product {i}', 1.0, 1.0, 26, 1)")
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
    # The sortable headers (the jobs/journal pattern): the three
    # columns carry sort links, fewest gaps the default ordering.
    assert "ranked within buildability groups by fewest gaps" in response.text
    assert 'href="/capability?sort=name&amp;dir=asc"' in response.text
    assert 'href="/capability?sort=gaps&amp;dir=desc"' in response.text
    assert 'href="/capability?sort=margin&amp;dir=desc"' in response.text
    # The footer's computed counts and the snapshot freshness line.
    assert "5 buildable products" in response.text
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
    assert "Pad Product 59" not in response.text  # lexicographic order:
    # names sort as strings, so 59 sits deep past the page-1 window

    response = await client.get("/capability", params={"page": 2})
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


# --- The per-target gap report (M12 slice 3) ------------------------------------


from app.esi.world import (  # noqa: E402
    KIND_PUBLIC_CONTRACTS,
    PUBLIC_OWNER_ID,
    PUBLIC_OWNER_TYPE,
)
from app.models import (  # noqa: E402
    Contract,
    ContractItem,
    DataSync,
    LpOffer,
    MarketOrder,
    UniverseCorporation,
    UniverseRegion,
)


async def _seed_contracts_synced(db):
    """The contracts family's ever-synced marker, so the panel reads
    the synced tables instead of rendering not-scanned."""
    db.add(
        DataSync(
            kind=KIND_PUBLIC_CONTRACTS,
            owner_type=PUBLIC_OWNER_TYPE,
            owner_id=PUBLIC_OWNER_ID,
            status="ok",
        )
    )
    await db.commit()


async def _seed_charon_contract(db, contract_id=9001, price=300_000_000,
                                bundle=False):
    """One exact-contents item-exchange contract for the Charon
    Blueprint (a 10× 1-run ME 10/TE 20 BPC pack, the recorded anchor
    shape); `bundle=True` mixes a second type so it must NOT match."""
    db.add(
        Contract(
            contract_id=contract_id,
            region_id=10000002,
            type="item_exchange",
            volume=0.01,
            price=price,
            issuer_id=1,
            date_issued=datetime(2026, 12, 1),
            date_expired=datetime(2027, 1, 1),
            items_fetched=True,
        )
    )
    db.add(
        ContractItem(
            record_id=contract_id * 10,
            contract_id=contract_id,
            type_id=20186,
            quantity=10,
            is_blueprint_copy=True,
            is_included=True,
            runs=1,
            material_efficiency=10,
            time_efficiency=20,
        )
    )
    if bundle:
        db.add(
            ContractItem(
                record_id=contract_id * 10 + 1,
                contract_id=contract_id,
                type_id=34,
                quantity=5,
                is_blueprint_copy=False,
                is_included=True,
            )
        )
    await db.commit()


@respx.mock
async def test_report_requires_auth(client):
    response = await client.get("/capability/report/644",
                                follow_redirects=False)
    assert response.status_code == 302


@respx.mock
async def test_report_non_catalog_redirects(client, planner_db):  # noqa: F811
    await _login(client)
    response = await client.get("/capability/report/34",
                                follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/capability"


@respx.mock
async def test_report_producible_target_renders_held_skills(client, planner_db):  # noqa: F811
    """A fully-covered target's report reads the held-state skill rows
    — gaps at zero, the state still legible (the mockup's Charon
    story) — and no acquisition rows."""
    await _login(client)
    await _seed_cpg_original(planner_db, OWNER_CORPORATION, 98000001)
    response = await client.get("/capability/report/644")
    assert response.status_code == 200
    assert "Gap report — Typhoon" in response.text
    # The Typhoon's gates (Industry 1, the fixture's AI stand-in at 3)
    # held: held rows, no gap badges. The Industry tie at 5 resolves to
    # Corp Mate (the roster is name-ordered); the AI stand-in to the
    # main.
    assert "held: Corp Mate (level 5)" in response.text
    assert "held: Test Pilot (level 3)" in response.text
    assert "Skills — 2 required" in response.text
    assert "Blueprints — " not in response.text
    # The skill rows carry the Train chips — live links into the skill
    # planner (the 2026-12-06 review round removed the Farm chip:
    # farming is plan-node marking per M14's scope, not a per-skill
    # remedy).
    assert "Train" in response.text
    assert 'href="/training?target=644' in response.text
    assert "Farm" not in response.text
    # The report links from EVERY row (the 2026-12-03 direction): the
    # BPO ladder is an efficiency surface for producible targets too.
    ranked = await client.get("/capability")
    assert 'href="/capability/report/644' in ranked.text


@respx.mock
async def test_report_gap_rows_with_acquire_panel(client, planner_db):  # noqa: F811
    """The Charon: one manufacturing blueprint gap, the panel closed by
    default and opened by ?acquire= — the contract listing (runs/ME/TE)
    renders when the family has synced; a bundle never matches."""
    await _login(client)
    response = await client.get("/capability/report/20185")
    assert response.status_code == 200
    assert "Blueprints — 1 manufacturing type" in response.text
    assert "Charon Blueprint" in response.text
    # Not scanned: the honest empty state, never an availability claim.
    assert "not scanned" in response.text

    # The ranked table's gapped rows carry the Report link.
    ranked = await client.get("/capability")
    assert 'href="/capability/report/20185' in ranked.text

    planner_db.add(
        UniverseRegion(region_id=10000002, name="The Forge")
    )
    await planner_db.commit()
    await _seed_contracts_synced(planner_db)
    await _seed_charon_contract(planner_db, bundle=True)  # must NOT match
    await _seed_charon_contract(planner_db, contract_id=9002)
    response = await client.get("/capability/report/20185?acquire=20186")
    assert "1 listing" in response.text
    assert "10 × 1-run BPC" in response.text
    assert "ME 10 / TE 20" in response.text
    assert "300,000,000.00" in response.text  # the listing's price
    assert "The Forge" in response.text  # the region name
    # The one action, and only the one.
    assert 'href="/planner?target=20185"' in response.text


@respx.mock
async def test_report_market_orders_in_the_panel(client, planner_db):  # noqa: F811
    """The formula path: sell orders for the blueprint type from the
    synced books (the NPC-seeded formulas' acquisition)."""
    await _login(client)
    planner_db.add_all(
        [
            MarketOrder(
                order_id=1, region_id=10000002, type_id=46207,
                system_id=30000142, location_id=60003743,
                is_buy_order=False, price=25_000.0, volume_remain=10,
                volume_total=10, min_volume=1, range="station",
                issued=datetime(2026, 12, 1),
                duration=365,
            ),
            MarketOrder(
                order_id=2, region_id=10000002, type_id=46207,
                system_id=30000142, location_id=60003743,
                is_buy_order=False, price=20_000.0, volume_remain=5,
                volume_total=5, min_volume=1, range="station",
                issued=datetime(2026, 12, 1),
                duration=365,
            ),
        ]
    )
    await planner_db.commit()
    response = await client.get("/capability/report/16672?acquire=46207")
    assert response.status_code == 200
    assert "Formulas — 1 reaction type" in response.text
    assert "2 sell orders" in response.text
    assert "20,000.00" in response.text  # the lowest ask


@respx.mock
async def test_report_lp_group_with_offers(client, planner_db):  # noqa: F811
    """The TFI's LP gap: the row carries the currency detail, and the
    acquire panel lists the store's offer variants against the pooled
    balance."""
    await _login(client)
    planner_db.add_all(
        [
            LpOffer(offer_id=1, corporation_id=1000182, type_id=32312,
                    quantity=1, lp_cost=100_000, ak_cost=0, isk_cost=0),
            LpOffer(offer_id=2, corporation_id=1000182, type_id=32312,
                    quantity=10, lp_cost=200_000, ak_cost=0,
                    isk_cost=200_000_000),
            UniverseCorporation(corporation_id=1000182,
                                name="Tribal Liberation Force"),
        ]
    )
    await planner_db.commit()
    response = await client.get("/capability/report/32311")
    assert response.status_code == 200
    assert "Loyalty — 1 LP-gated type" in response.text
    assert "100,000 LP at Tribal Liberation Force" in response.text
    assert "balance 0" in response.text

    response = await client.get("/capability/report/32311?acquire=32312")
    assert "Single" in response.text  # the best variant per store
    assert "short 100,000" in response.text


@respx.mock
async def test_report_facility_group_links_structures(client, planner_db):  # noqa: F811
    """The reaction product with no registered refinery: the facility
    row's remediation links the structures registry (the fix lives
    there), and the skill rows carry the live Train links."""
    await _login(client)
    response = await client.get("/capability/report/16672")
    assert "Facility — 1" in response.text
    assert "no registered refinery" in response.text
    assert 'href="/structures"' in response.text


@respx.mock
async def test_capability_urls_carry_validated_values_only(client, planner_db):  # noqa: F811
    """The taint-break rule (code-scanning alert #6): the refresh
    redirect and the page's links are built from the RESOLVED
    participant ids, never the raw chars param — junk and unknown ids
    drop, and the Location header carries server-derived values
    only."""
    await _login(client)
    response = await client.post(
        "/capability/refresh",
        params={"pool": "custom", "chars": "junk,1234,zz"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/capability?pool=custom&chars=1234"

    # The page's own links normalize the same way.
    response = await client.get(
        "/capability", params={"pool": "custom", "chars": "junk,1234,zz"}
    )
    assert response.status_code == 200
    assert "chars=1234" in response.text
    assert "junk" not in response.text


@respx.mock
async def test_ranked_table_marks_via_invention(client, planner_db):  # noqa: F811
    """The producible group mixes owned-blueprint and invention-pathed
    rows; the latter carry the via-invention note (owner direction
    2026-12-03 — "producible" must never read as "we hold the
    blueprints")."""
    await _login(client)
    # The Panther: built from the invented Blueprint off the owned
    # Typhoon BPC, every gate held (the main holds the science
    # stand-ins? No — seed them for the sole inventor). Simplest held
    # path: seed the science skills on the main.
    from app.esi.assets import OWNER_CHARACTER
    from app.models import Skill
    planner_db.add_all(
        [
            Skill(owner_type=OWNER_CHARACTER, owner_id=MAIN, skill_id=11433,
                  trained_skill_level=1, active_skill_level=1,
                  skillpoints_in_skill=1000),
            Skill(owner_type=OWNER_CHARACTER, owner_id=MAIN, skill_id=11445,
                  trained_skill_level=1, active_skill_level=1,
                  skillpoints_in_skill=1000),
            Skill(owner_type=OWNER_CHARACTER, owner_id=MAIN, skill_id=21791,
                  trained_skill_level=1, active_skill_level=1,
                  skillpoints_in_skill=1000),
        ]
    )
    await planner_db.execute(text(
        "INSERT INTO sde_invTypes (typeID, typeName, volume,"
        " packagedVolume, groupID, published) VALUES"
        " (22440, 'Panther', 400000.0, 400000.0, 26, 1)"
    ))
    await planner_db.execute(text(
        "INSERT INTO sde_industryActivityProducts VALUES (22441, 1, 22440, 1)"
    ))
    await planner_db.execute(text(
        "INSERT INTO sde_industryActivityMaterials VALUES (22441, 1, 644, 1)"
    ))
    await _seed_cpg_original(planner_db, OWNER_CORPORATION, 98000001)
    await planner_db.commit()
    await client.post("/capability/refresh", follow_redirects=False)

    response = await client.get("/capability")
    assert "via invention" in response.text
    typhoon = response.text.index("Typhoon</td>")
    assert "via invention" not in response.text[typhoon:typhoon + 400]


@respx.mock
async def test_group_filter_and_numbered_pager(client, planner_db):  # noqa: F811
    """The footer's counts filter the table to one group; the pager
    carries numbered jump links (the window) and the filter's pager
    counts only that group's rows."""
    await _login(client)
    await _seed_pad_products(planner_db, count=60)
    response = await client.get("/capability")
    # The footer's count links filter.
    assert 'href="/capability?group=producible"' in response.text
    assert 'href="/capability?group=partial"' in response.text
    # The numbered pager window (67 products → 2 pages).
    assert 'href="/capability?page=2"' in response.text

    response = await client.get("/capability", params={"group": "producible"})
    assert response.status_code == 200
    assert "All groups" in response.text
    assert "Pad Product 0" not in response.text  # partial rows filtered out

    response = await client.get("/capability", params={"group": "partial"})
    assert "Pad Product 0" in response.text


# --- M12 slice 4: the BPO ladder card + the LP portfolio card ----------------------


async def _seed_tfi_lp_gap(db):
    """The TFI as an LP-gapped partial: the unowned blueprint 32312
    with a TLF offer the pool's balance cannot cover — the snapshot's
    LP-gap row the portfolio card's wanted set reads."""
    from app.models import LpOffer, UniverseCorporation

    db.add_all(
        [
            LpOffer(offer_id=1, corporation_id=1000182, type_id=32312,
                    quantity=1, lp_cost=100_000, ak_cost=0, isk_cost=0),
            UniverseCorporation(corporation_id=1000182,
                                name="Tribal Liberation Force"),
        ]
    )
    await db.commit()


@respx.mock
async def test_report_renders_bpo_ladder(client, planner_db):  # noqa: F811
    """The gap report carries the BPO obtainment ladder: one rung per
    copyable manufacturing blueprint, the count default footnoted (no
    plan for the target → 10), and the count form riding the pool
    state."""
    await _login(client)
    await _seed_cpg_original(planner_db, OWNER_CORPORATION, 98000001)
    response = await client.get("/capability/report/644")
    assert response.status_code == 200
    assert "BPO obtainment ladder" in response.text
    assert "Typhoon Blueprint" in response.text
    assert "no plan for this target, 10" in response.text
    assert 'name="count"' in response.text


@respx.mock
async def test_report_count_param_overrides_default(client, planner_db):  # noqa: F811
    """?count= is the card's chosen input — the footnote names the
    applied count and drops the default wording. Count 1 (the small-
    count degenerate case that crashed the Sabre report live) renders:
    every rung at its floor, no parallelism claims."""
    await _login(client)
    await _seed_cpg_original(planner_db, OWNER_CORPORATION, 98000001)
    response = await client.get("/capability/report/644",
                                params={"count": 5})
    assert response.status_code == 200
    assert "count 5" in response.text
    assert "the default" not in response.text

    response = await client.get("/capability/report/644",
                                params={"count": 1})
    assert response.status_code == 200
    assert "BPO obtainment ladder" in response.text


@respx.mock
async def test_report_count_defaults_from_last_plan(client, planner_db):  # noqa: F811
    """The target's most recent exported plan supplies the default
    count — any status, the latest id wins."""
    from app.models import BuildPlan

    await _login(client)
    await _seed_cpg_original(planner_db, OWNER_CORPORATION, 98000001)
    planner_db.add(
        BuildPlan(name="Typhoon ×7", target_type_id=644,
                  target_name="Typhoon", units=7, status="abandoned",
                  corporation_id=98000001, participants_json="[]",
                  facilities_json="{}", source_query="", cycles_json="[]")
    )
    await planner_db.commit()
    response = await client.get("/capability/report/644")
    assert "the target's last plan quantity" in response.text
    assert "count 7" in response.text


@respx.mock
async def test_lp_portfolio_card(client, planner_db):  # noqa: F811
    """The LP portfolio card: the wanted corporation renders its pooled
    balance against the snapshot's LP-gated types; wrong-currency
    wealth renders as its own state; a zero-balance corporation
    nothing wants stays hidden."""
    from app.models import CharacterLoyalty, UniverseCorporation

    await _login(client)
    await _seed_tfi_lp_gap(planner_db)
    planner_db.add_all(
        [
            # The pooled TLF balance: two pool members, short of the
            # 100k offer — the wanted row.
            CharacterLoyalty(character_id=MAIN, corporation_id=1000182,
                             points=500),
            CharacterLoyalty(character_id=CORP_MEMBER,
                             corporation_id=1000182, points=400),
            # Wrong-currency wealth: a balance no gap wants.
            CharacterLoyalty(character_id=MAIN, corporation_id=1000009,
                             points=632_000),
            UniverseCorporation(corporation_id=1000009, name="Paragon"),
            # A zero-balance corporation nothing wants — noise, hidden.
            CharacterLoyalty(character_id=MAIN, corporation_id=1000051,
                             points=0),
            UniverseCorporation(corporation_id=1000051,
                                name="Republic Fleet"),
        ]
    )
    await planner_db.commit()

    response = await client.get("/capability")
    assert response.status_code == 200
    assert "LP portfolio — input" in response.text
    assert "Tribal Liberation Force" in response.text
    assert "900 LP" in response.text
    assert "wanted — 1 LP-gated type" in response.text
    # The holder breakdown names who holds the pooled currency.
    assert "Test Pilot 500" in response.text
    assert "Corp Mate 400" in response.text
    assert "Paragon" in response.text
    assert "632,000 LP" in response.text
    assert "wrong-currency" in response.text
    assert "Republic Fleet" not in response.text


@respx.mock
async def test_lp_portfolio_pool_scoped(client, planner_db):  # noqa: F811
    """The card reads the PICKER POOL's balances: the out-of-corp
    outsider's loyalty is not pool wealth until they're chipped in —
    pooled with the in-pool holder when they are."""
    from app.models import CharacterLoyalty

    await _login(client)
    await _seed_tfi_lp_gap(planner_db)  # seeds the TLF corporation name
    planner_db.add_all(
        [
            CharacterLoyalty(character_id=MAIN, corporation_id=1000182,
                             points=100),
            CharacterLoyalty(character_id=OUT_OF_CORP,
                             corporation_id=1000182, points=250_000),
        ]
    )
    await planner_db.commit()

    # Default corp pool: the outsider's balance is out — the pooled
    # TLF row reads the in-pool holder's 100 alone.
    response = await client.get("/capability")
    assert "100 LP" in response.text
    assert "250,100 LP" not in response.text

    # The custom pool chipping the outsider in: the balance pools.
    response = await client.get(
        "/capability",
        params={"pool": "custom", "chars": f"{MAIN},{OUT_OF_CORP}"},
    )
    assert "250,100 LP" in response.text


async def _seed_panther_chain(db):
    """The capability report's Panther setup: the shared T2 SDE slice
    plus the datacores' sell orders the ladder's base-value estimates
    read."""
    from datetime import datetime

    from app.models import MarketOrder

    await seed_panther_sde(db)
    db.add_all(
        [
            MarketOrder(order_id=10, type_id=20172, is_buy_order=False,
                        price=100.0, volume_total=1, volume_remain=1,
                        min_volume=1, range="station",
                        location_id=60003743, region_id=10000002,
                        duration=90, issued=datetime(2026, 12, 1)),
            MarketOrder(order_id=11, type_id=20416, is_buy_order=False,
                        price=50.0, volume_total=1, volume_remain=1,
                        min_volume=1, range="station",
                        location_id=60003743, region_id=10000002,
                        duration=90, issued=datetime(2026, 12, 1)),
        ]
    )
    await db.commit()


@respx.mock
async def test_report_renders_invention_tree(client, planner_db):  # noqa: F811
    """The ladder's invention tree: the invented blueprint renders as
    an indented child under its source BPO's rung, with the datacore
    bill per attempt and the base-value estimate per expected run."""
    await _login(client)
    await _seed_cpg_original(planner_db, OWNER_CORPORATION, 98000001)
    await _seed_panther_chain(planner_db)

    response = await client.get("/capability/report/22440")
    assert response.status_code == 200
    assert "BPO obtainment ladder" in response.text
    assert "invents Panther Blueprint" in response.text
    assert "per attempt" in response.text
    assert "per expected run" in response.text
    # Base values stated on the line.
    assert "base values" in response.text


@respx.mock
async def test_report_gaps_the_invention_source_when_not_held(client, planner_db):  # noqa: F811
    """The source gate at the report (the owner's ask, 2026-12-25):
    the Typhoon BPO deleted, the Panther's invention has no source to
    consume — the Blueprints group carries the SOURCE blueprint as the
    acquisition (one merged row: it blocks both its own chain node and
    the invention), and the invented blueprint itself reads no gap."""
    from sqlalchemy import delete

    from app.models import Blueprint

    await _login(client)
    await _seed_cpg_original(planner_db, OWNER_CORPORATION, 98000001)
    await _seed_panther_chain(planner_db)
    await planner_db.execute(delete(Blueprint).where(Blueprint.type_id == 998))
    await planner_db.commit()

    response = await client.get("/capability/report/22440")
    assert response.status_code == 200
    assert "Blueprints — 1 manufacturing type" in response.text
    assert "Typhoon Blueprint" in response.text
    # The merged row names both blocked nodes.
    assert "Typhoon" in response.text and "Panther" in response.text
    # The invented blueprint itself is not gapped — the source is.
    assert "Panther Blueprint" not in response.text.split("BPO obtainment ladder")[0]


# --- The pager's decade jumps (M12 slice 5's final direction) --------------------


def test_pager_window_decade_jumps():
    """The numbered pager's jump ladder (owner direction 2026-12-03):
    every 10th page of the half the viewer is in — the first half's
    decades up to the middle (50 of 100), the back half's once the
    middle is reached — beside the current page's fine steps, so any
    page sits within five steps of a chip and the middle jump swaps in
    the back half's ladder rather than re-showing the front's."""
    from app.routes.capability import _pager_window

    # The front: every 10th page up to 50, anchored by first and last.
    assert _pager_window(1, 100) == [
        1, 2, 3, "…", 10, "…", 20, "…", 30, "…", 40, "…", 50, "…", 100,
    ]
    # Mid-front: the fine steps stay around the current page with the
    # decade chips flanking it on either side.
    assert _pager_window(23, 100) == [
        1, "…", 10, "…", 20, 21, 22, 23, 24, 25,
        "…", 30, "…", 40, "…", 50, "…", 100,
    ]
    # Reaching the middle swaps in the BACK half's ladder.
    assert _pager_window(50, 100) == [
        1, "…", 48, 49, 50, 51, 52, "…", 60, "…", 70, "…", 80, "…", 90,
        "…", 100,
    ]
    assert _pager_window(73, 100) == [
        1, "…", 60, "…", 70, 71, 72, 73, 74, 75, "…", 80, "…", 90, "…", 100,
    ]
    # Short tables list every page, no ladder.
    assert _pager_window(1, 9) == [1, 2, 3, 4, 5, 6, 7, 8, 9]
    # Very long tables widen the decade step (10 → 20 → 40) rather
    # than the chip count.
    assert _pager_window(1, 500) == [
        1, 2, 3, "…", 10, "…", 50, "…", 90, "…", 130, "…", 170, "…", 210,
        "…", 250, "…", 500,
    ]


# --- The margin slice (M12 slice 5) ---------------------------------------------


async def _seed_margin_products(db, specs):
    """Pad products with real material bills and books, for the margin
    sort: each spec is (product id, 'Name', trit per run, ask or None,
    bid or None) — a one-node manufacturing chain off Tritanium with a
    Forge ask, so margins compute and differ."""
    from datetime import datetime

    from app.models import MarketOrder

    for type_id, name, trit_qty, ask, bid in specs:
        bp_id = 50000 + type_id
        await db.execute(text(
            f"INSERT INTO sde_invTypes (typeID, typeName, volume,"
            f" packagedVolume, groupID, published) VALUES"
            f" ({type_id}, '{name}', 1.0, 1.0, 26, 1)"
        ))
        await db.execute(text(
            f"INSERT INTO sde_industryBlueprints VALUES ({bp_id}, 10)"
        ))
        await db.execute(text(
            f"INSERT INTO sde_industryActivity VALUES ({bp_id}, 1, 600)"
        ))
        await db.execute(text(
            f"INSERT INTO sde_industryActivityProducts VALUES"
            f" ({bp_id}, 1, {type_id}, 1)"
        ))
        if trit_qty:
            await db.execute(text(
                f"INSERT INTO sde_industryActivityMaterials VALUES"
                f" ({bp_id}, 1, 34, {trit_qty})"
            ))
        orders = []
        if ask is not None:
            orders.append(
                MarketOrder(order_id=60000 + type_id, type_id=type_id,
                            is_buy_order=False, price=ask, volume_total=10,
                            volume_remain=10, min_volume=1, range="region",
                            location_id=60003760, region_id=10000002,
                            duration=90, issued=datetime(2026, 12, 1))
            )
        if bid is not None:
            orders.append(
                MarketOrder(order_id=60001 + type_id, type_id=type_id,
                            is_buy_order=True, price=bid, volume_total=10,
                            volume_remain=10, min_volume=1, range="region",
                            location_id=60003760, region_id=10000002,
                            duration=90, issued=datetime(2026, 12, 1))
            )
        db.add_all(orders)
    await db.commit()


def _trit_book(db, price=2.5, order_id=61000):
    """A deep Forge Tritanium book (the pads' only input)."""
    from datetime import datetime

    from app.models import MarketOrder

    db.add(
        MarketOrder(order_id=order_id, type_id=34, is_buy_order=False,
                    price=price, volume_total=1_000_000_000,
                    volume_remain=1_000_000_000, min_volume=1,
                    range="region", location_id=60003760,
                    region_id=10000002, duration=90,
                    issued=datetime(2026, 12, 1))
    )


@respx.mock
async def test_margin_sort_ranks_within_groups(client, planner_db):  # noqa: F811 (fixture)
    """The Est. margin chip's retirement: both sorts are live links,
    the staged-disabled badge and the 'not yet present' placeholders
    are gone, the column carries real margins with the per-run output
    count where the target's ppr exceeds 1, and the margin sort orders
    within the buildability group by margin descending with unpriced
    rows last (the degrade convention)."""
    await _login(client)
    _trit_book(planner_db)
    # Three partial pads: a healthy margin, a negative one, and an
    # unpriceable one (no ask — never a guessed number).
    await _seed_margin_products(
        planner_db,
        [
            (31001, "Pad Margin High", 100, 1_000.0, None),
            (31002, "Pad Margin Low", 400, 1_000.0, None),
            (31003, "Pad Margin None", 100, None, None),
        ],
    )
    # A special-edition shape: no bill at all, a real ask — the
    # sell-side-only stub (owner review 2026-12-03).
    await _seed_margin_products(
        planner_db, [(31004, "Pad Event Hull", None, 1_000_000.0, None)]
    )
    await planner_db.commit()

    response = await client.get("/capability")
    assert response.status_code == 200
    # The staged-disabled treatment retired: the headers are the sort
    # controls, no placeholder badges anywhere.
    assert "not yet present" not in response.text
    assert "ranked within buildability groups by fewest gaps" in response.text
    assert 'href="/capability?sort=margin&amp;dir=desc"' in response.text
    # The market picker beside the pool picker (The Forge enabled).
    assert "The Forge — Jita" in response.text

    response = await client.get("/capability?sort=margin&dir=desc")
    assert response.status_code == 200
    # The active header carries the arrow and flips itself.
    assert (
        'class="sort-link active" href="/capability?sort=margin&amp;dir=asc"'
        in response.text
    )
    assert 'aria-sort="descending"' in response.text
    assert (
        "ranked within buildability groups by estimated margin"
        " (per run) (descending)" in response.text
    )
    # The within-group order (the 2026-12-03 demotion call): real
    # margins first — high, then the negative — then the sell-side-only
    # stub below every real margin, the unpriced row last.
    high = response.text.index("Pad Margin High")
    low = response.text.index("Pad Margin Low")
    stub = response.text.index("Pad Event Hull")
    none = response.text.index("Pad Margin None")
    assert high < low < stub < none
    assert "+7" in response.text[high:high + 400]  # ~+74.x%
    assert "-" in response.text[low:low + 400]  # negative
    # The stub renders distinctly with its why, and the legend names it.
    assert 'class="margin-stub"' in response.text[stub:stub + 500]
    assert "sell-side only" in response.text[stub:stub + 500]
    assert "rank below every real margin" in response.text
    # A real-bill row never carries the stub class.
    assert 'class="margin-stub"' not in response.text[high:high + 500]

    # The ascending direction (the app-wide bare-sort convention: no
    # dir means ascending): the demotion tiers stand and only the
    # percent flips — the negative real margin leads the reals.
    response = await client.get("/capability?sort=margin&dir=asc")
    assert response.status_code == 200
    high = response.text.index("Pad Margin High")
    low = response.text.index("Pad Margin Low")
    stub = response.text.index("Pad Event Hull")
    none = response.text.index("Pad Margin None")
    assert low < high < stub < none


@respx.mock
async def test_margin_output_count_renders_for_multi_ppr(client, planner_db):  # noqa: F811 (fixture)
    """A target whose blueprint produces several units per run carries
    its output count beside the margin — one run of the target's
    blueprint, the count explicit (the settled pricing basis)."""
    from datetime import datetime

    from app.models import MarketOrder

    await _login(client)
    _trit_book(planner_db)
    # The pad's blueprint produces 3 per run.
    await planner_db.execute(text(
        "INSERT INTO sde_invTypes (typeID, typeName, volume,"
        " packagedVolume, groupID, published) VALUES"
        " (31011, 'Pad Triple', 1.0, 1.0, 26, 1)"
    ))
    await planner_db.execute(text(
        "INSERT INTO sde_industryBlueprints VALUES (51000, 10)"
    ))
    await planner_db.execute(text(
        "INSERT INTO sde_industryActivity VALUES (51000, 1, 600)"
    ))
    await planner_db.execute(text(
        "INSERT INTO sde_industryActivityProducts VALUES (51000, 1, 31011, 3)"
    ))
    await planner_db.execute(text(
        "INSERT INTO sde_industryActivityMaterials VALUES (51000, 1, 34, 100)"
    ))
    planner_db.add(
        MarketOrder(order_id=62000, type_id=31011, is_buy_order=False,
                    price=1_000.0, volume_total=10, volume_remain=10,
                    min_volume=1, range="region", location_id=60003760,
                    region_id=10000002, duration=90,
                    issued=datetime(2026, 12, 1))
    )
    await planner_db.commit()

    response = await client.get("/capability?sort=margin")
    row = response.text.index("Pad Triple")
    window = response.text[row:row + 500]
    assert "%" in window
    assert "3/run" in window


@respx.mock
async def test_snapshot_rekeys_per_market_and_basis(client, planner_db):  # noqa: F811 (fixture)
    """The compute-site decision: the snapshot keys on pool + market +
    basis — a basis change computes (and keeps) its own snapshot, and
    the two views carry different margins (the split basis re-prices
    the buy side against the bid)."""
    from sqlalchemy import select

    from app.models import CapabilityMatchRow, CapabilitySnapshot

    await _login(client)
    _trit_book(planner_db)
    # A Tritanium bid: the split basis prices the input at the
    # bid/ask midpoint, cheaper than the ask walk.
    from datetime import datetime

    from app.models import MarketOrder

    planner_db.add(
        MarketOrder(order_id=63000, type_id=34, is_buy_order=True,
                    price=2.0, volume_total=1_000_000_000,
                    volume_remain=1_000_000_000, min_volume=1,
                    range="region", location_id=60003760,
                    region_id=10000002, duration=90,
                    issued=datetime(2026, 12, 1))
    )
    await _seed_margin_products(
        planner_db, [(31021, "Pad Rekey", 100, 1_000.0, None)]
    )
    await planner_db.commit()

    first = await client.get("/capability")
    assert first.status_code == 200
    second = await client.get("/capability?basis=split")
    assert second.status_code == 200

    snapshots = (
        (
            await planner_db.execute(
                select(CapabilitySnapshot).order_by(CapabilitySnapshot.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(snapshots) == 2
    assert snapshots[0].pool_key != snapshots[1].pool_key
    assert "basis:split" in snapshots[1].pool_key
    assert snapshots[0].market_id == snapshots[1].market_id  # The Forge

    margins = {}
    for snapshot in snapshots:
        row = (
            (
                await planner_db.execute(
                    select(CapabilityMatchRow).where(
                        CapabilityMatchRow.snapshot_id == snapshot.id,
                        CapabilityMatchRow.target_name == "Pad Rekey",
                    )
                )
            )
            .scalars()
            .one()
        )
        margins[snapshot.id] = row.margin_percent
    ask_margin = margins[snapshots[0].id]
    split_margin = margins[snapshots[1].id]
    ask_margin = margins[snapshots[0].id]
    split_margin = margins[snapshots[1].id]
    assert ask_margin is not None and split_margin is not None
    assert split_margin > ask_margin  # cheaper inputs at the split

    # The ask view reads its own cached snapshot (no third compute).
    again = await client.get("/capability")
    assert again.status_code == 200
    count = len(
        (
            await planner_db.execute(select(CapabilitySnapshot.id))
        )
        .scalars()
        .all()
    )
    assert count == 2


@respx.mock
async def test_refresh_carries_the_view_state(client, planner_db):  # noqa: F811 (fixture)
    """The refresh POST re-runs the match AND margins at the viewed
    market and basis, and the redirect restores the exact view."""
    await _login(client)
    _trit_book(planner_db)
    await _seed_margin_products(
        planner_db, [(31031, "Pad Refresh", 100, 1_000.0, None)]
    )
    await planner_db.commit()
    await client.get("/capability?basis=split&sort=margin")

    response = await client.post(
        "/capability/refresh?basis=split&sort=margin",
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "basis=split" in response.headers["location"]
    assert "sort=margin" in response.headers["location"]


@respx.mock
async def test_custom_basis_input_renders(client, planner_db):  # noqa: F811 (fixture)
    """The custom and filed-order bases carry their percentage input —
    the plan surfaces' basis control shape, on the ranked page."""
    await _login(client)
    response = await client.get("/capability?basis=custom")
    assert response.status_code == 200
    assert 'name="pct"' in response.text
    response = await client.get("/capability?basis=bid")
    assert response.status_code == 200
    assert 'name="pct"' in response.text


@respx.mock
async def test_snapshot_rekeys_per_buy_market(client, planner_db):  # noqa: F811 (fixture)
    """Issue #189's capability half: a split buy market keys its own
    snapshot (`bmkt:` rides the key only when the sides differ —
    single-market keys stay valid) and prices inputs at the BUY hub
    while the sell side stays at the sell hub."""
    from datetime import datetime

    from sqlalchemy import select

    from app.models import CapabilityMatchRow, CapabilitySnapshot, MarketOrder, SyncHub

    await _login(client)
    _trit_book(planner_db, price=2.5)  # The Forge: Tritanium at 2.5
    hub = SyncHub(
        kind="region", name="Delve", region_id=10000016,
        enabled=True, is_seed=False,
    )
    planner_db.add(hub)
    planner_db.add(
        MarketOrder(order_id=64000, type_id=34, is_buy_order=False,
                    price=1.5, volume_total=1_000_000_000,
                    volume_remain=1_000_000_000, min_volume=1,
                    range="region", location_id=60012595,
                    region_id=10000016, duration=90,
                    issued=datetime(2026, 12, 1))
    )
    await _seed_margin_products(
        planner_db, [(31022, "Pad Bmkt", 100, 1_000.0, None)]
    )
    await planner_db.commit()

    first = await client.get("/capability")
    assert first.status_code == 200
    # The buy-side select rides the view form, defaulting to
    # "Same as sell-side".
    assert 'name="bmkt"' in first.text
    assert "Same as sell-side" in first.text
    split = await client.get("/capability", params={"bmkt": hub.id})
    assert split.status_code == 200
    # The override stays selected and rides the view links.
    assert f'<option value="{hub.id}" selected>Delve</option>' in split.text
    assert f"bmkt={hub.id}" in split.text

    snapshots = (
        (
            await planner_db.execute(
                select(CapabilitySnapshot).order_by(CapabilitySnapshot.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(snapshots) == 2
    assert snapshots[0].pool_key != snapshots[1].pool_key
    assert f"|bmkt:{hub.id}" in snapshots[1].pool_key
    assert "|bmkt:" not in snapshots[0].pool_key
    # The sell identity is shared; the buy identity records the split.
    assert snapshots[0].market_id == snapshots[1].market_id  # The Forge
    assert snapshots[0].buy_market_id is None
    assert snapshots[1].buy_market_id == hub.id

    margins = {}
    for snapshot in snapshots:
        row = (
            (
                await planner_db.execute(
                    select(CapabilityMatchRow).where(
                        CapabilityMatchRow.snapshot_id == snapshot.id,
                        CapabilityMatchRow.target_name == "Pad Bmkt",
                    )
                )
            )
            .scalars()
            .one()
        )
        margins[snapshot.id] = row.margin_percent
    forge_margin = margins[snapshots[0].id]
    delve_margin = margins[snapshots[1].id]
    assert forge_margin is not None and delve_margin is not None
    # Cheaper Tritanium at the buy hub lifts the margin (the sell side
    # — the 1,000.0 ask — stays at The Forge for both).
    assert delve_margin > forge_margin
