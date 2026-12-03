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
    # The staged-disabled margin chip (Fewest gaps active).
    assert "Fewest gaps" in response.text
    assert "Est. margin" in response.text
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
    # The skill rows carry the staged fork chips.
    assert "Train" in response.text and "M13" in response.text
    assert "Farm" in response.text and "M14" in response.text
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
    there), and the Train/Farm chips render staged-disabled."""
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


@respx.mock
async def test_report_renders_invention_tree(client, planner_db):  # noqa: F811
    """The ladder's invention tree: the invented blueprint renders as
    an indented child under its source BPO's rung, with the datacore
    bill per attempt and the base-value estimate per expected run."""
    from datetime import datetime

    from app.models import MarketOrder

    await _login(client)
    await _seed_cpg_original(planner_db, OWNER_CORPORATION, 98000001)
    # The Panther chain over the fixture's invention recipe (22440 ←
    # the invented 22441 ← the Typhoon chain).
    await planner_db.execute(text(
        "INSERT INTO sde_industryActivity VALUES (22441, 5, 14400)"
    ))
    await planner_db.execute(text(
        "INSERT INTO sde_industryBlueprints VALUES (22441, 10)"
    ))
    await planner_db.execute(text(
        "INSERT INTO sde_industryActivity VALUES (22441, 1, 18000)"
    ))
    await planner_db.execute(text(
        "INSERT INTO sde_industryActivityProducts VALUES (22441, 1, 22440, 1)"
    ))
    await planner_db.execute(text(
        "INSERT INTO sde_industryActivityMaterials VALUES (22441, 1, 644, 1)"
    ))
    await planner_db.execute(text(
        "INSERT INTO sde_invTypes (typeID, typeName, volume,"
        " packagedVolume, groupID, published) VALUES"
        " (22440, 'Panther', 400000.0, 400000.0, 26, 1)"
    ))
    planner_db.add_all(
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
    await planner_db.commit()

    response = await client.get("/capability/report/22440")
    assert response.status_code == 200
    assert "BPO obtainment ladder" in response.text
    assert "invents Panther Blueprint" in response.text
    assert "per attempt" in response.text
    assert "per expected run" in response.text
    # Base values stated on the line.
    assert "base values" in response.text
