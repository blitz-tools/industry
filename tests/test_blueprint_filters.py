"""The blueprints pages' facet filters, column sorting, and the
windowed pager (2026-12-06): BPO/BPC, the market-group type > sub-type
pair, the tech bucket (T1/faction/T2/T3/capital — derived from the
PRODUCT's metaGroup, probed live: 14 is Tech III, 3 is Storyline),
sortable columns with direction toggling, and the M12 windowed pager
generalized from the capability surface. The classification rules are
data reads — every bucket here is pinned against the fixture world
that mirrors the live-probed shapes."""

import re

import respx

from app.industry import (
    BlueprintFilters,
    blueprint_facet_options,
    blueprint_facets,
    blueprint_filter_types,
    parse_blueprint_params,
)
from app.models import Blueprint, UniverseType
from tests.sde_mirror import seed_blueprint_mirror
from tests.test_character_data import ALPHA, STATION, _login

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"

# The richer world rides on the standard mirror slice: a Tech III
# subsystem blueprint, a faction blueprint (storyline meta), a capital
# ship blueprint (group rule), a capital module blueprint (name rule),
# the Anshar (jump freighter — plain group, named), and an unmarketized
# type (no market group: the "—" bucket, T1).
EXTRA_ROWS = {
    "sde_invGroups": [
        (110, 9, "Subsystem Blueprint"),
        (111, 9, "Faction Battleship Blueprint"),
        (112, 9, "Dreadnought Blueprint"),
        (113, 9, "Armor Repair System Blueprint"),
        (114, 9, "Freighter Blueprint"),
        (115, 9, "Structure Blueprint"),
    ],
    "sde_invMarketGroups": [
        (209, 204, "Subsystems"),  # under Ships
        (210, 204, "Faction Battleships"),
        (211, 204, "Dreadnoughts"),
        (212, 2, "Structures"),  # a second depth-1 family
    ],
    "sde_invTypes": [
        (300, 110, "Loki Defensive Coercion Matrix Blueprint", 209, None, 1),
        (301, 111, "Fleet Typhoon Blueprint", 210, None, 1),
        (302, 112, "Naglfar Blueprint", 211, None, 1),
        (303, 113, "Capital Armor Repair System Blueprint", None, None, 1),
        (304, 114, "Anshar Blueprint", None, None, 1),
        (305, 115, "Astrahus Blueprint", 212, None, 1),
    ],
    "sde_invMetaTypes": [
        (30000, 29970, 14),  # the subsystem product: Tech III
        (30001, 644, 3),  # the faction product: Storyline
    ],
    "sde_industryActivityProducts": [
        (300, 1, 30000, 1),
        (301, 1, 30001, 1),
        (302, 1, 30200, 1),
        (303, 1, 30300, 1),
        (304, 1, 30400, 1),
        (305, 1, 30500, 1),
    ],
}

# The blueprint rows over the world: every type as one original plus a
# copy where a kind split is interesting.
SEED_BLUEPRINTS = [
    # (item_id, type_id, runs, me, te)
    (1000, 999, -1, 10, 14),  # Typhoon Blueprint — T1 original
    (1001, 999, 5, 0, 0),  # Typhoon Blueprint — T1 copy
    (1002, 998, 10, 2, 4),  # Panther Blueprint — T2 copy
    (1003, 300, 3, 1, 0),  # subsystem — T3 copy
    (1004, 301, -1, 3, 6),  # faction battleship — storyline, original
    (1005, 302, -1, 2, 2),  # Naglfar — capital by group, original
    (1006, 303, -1, 5, 8),  # capital module — capital by name, original
    (1007, 304, -1, 0, 0),  # Anshar — capital by name set, original
    (1008, 305, -1, 1, 1),  # Astrahus — unmarketized, original
]


async def _seed_world(db_session):
    await seed_blueprint_mirror(db_session, extra_rows=EXTRA_ROWS)
    db_session.add_all(
        [
            UniverseType(type_id=type_id, name=name)
            for type_id, name in [
                (999, "Typhoon Blueprint"),
                (998, "Panther Blueprint"),
                (300, "Loki Defensive Coercion Matrix Blueprint"),
                (301, "Fleet Typhoon Blueprint"),
                (302, "Naglfar Blueprint"),
                (303, "Capital Armor Repair System Blueprint"),
                (304, "Anshar Blueprint"),
                (305, "Astrahus Blueprint"),
            ]
        ]
    )
    db_session.add_all(
        [
            Blueprint(
                owner_type="character",
                owner_id=ALPHA,
                item_id=item_id,
                type_id=type_id,
                location_id=STATION,
                location_flag="Hangar",
                quantity=1,
                runs=runs,
                material_efficiency=me,
                time_efficiency=te,
            )
            for item_id, type_id, runs, me, te in SEED_BLUEPRINTS
        ]
    )
    await db_session.commit()


# --- The classification (unit level) ----------------------------------------------


async def test_blueprint_facets_classify_every_bucket(db_session):
    await _seed_world(db_session)
    """The buckets against the probed rules: no meta row (or 1) = T1;
    2 = T2; 14 = T3; anything else (Storyline 3, Faction 4) = faction;
    capital wins the bucket regardless (group set, name prefix, the
    named jump freighters). The market path pair: type = the depth-1
    node, sub-type = depth-2; unmarketized types carry neither."""
    facets = await blueprint_facets(db_session, "character", [ALPHA])

    assert facets[999]["tech"] == "t1"
    assert facets[999]["category_name"] == "Ships"
    assert facets[999]["subtype_name"] == "Battleships"
    assert facets[998]["tech"] == "t2"
    assert facets[300]["tech"] == "t3"
    assert facets[301]["tech"] == "faction"
    for capital_type in (302, 303, 304):
        assert facets[capital_type]["tech"] == "capital"
        assert facets[capital_type]["is_capital"]
    assert facets[305]["tech"] == "t1"
    assert facets[305]["category_name"] == "Structures"  # the second family
    # The kind split is row-side (SQL), never a facet.


async def test_blueprint_filter_types_and_options(db_session):
    await _seed_world(db_session)
    facets = await blueprint_facets(db_session, "character", [ALPHA])

    ships = blueprint_filter_types(
        facets, BlueprintFilters(category=204, group=None, tech=None)
    )
    assert 999 in ships and 305 not in ships  # the Structures family drops
    dreadnoughts = blueprint_filter_types(
        facets, BlueprintFilters(category=204, group=211, tech=None)
    )
    assert dreadnoughts == {302}
    capital = blueprint_filter_types(
        facets, BlueprintFilters(category=None, group=None, tech="capital")
    )
    assert capital == {302, 303, 304}

    categories, subtypes = blueprint_facet_options(facets)
    by_name = {row["name"]: row for row in categories}
    assert set(by_name) == {"Ships", "Structures"}
    assert by_name["Ships"]["count"] == 5  # every ship-family type
    # (the capital module and the Anshar have no market group at all)
    subtype_names = {row["name"] for row in subtypes}
    assert "Battleships" in subtype_names and "Dreadnoughts" in subtype_names


def test_parse_blueprint_params():
    class Params:
        def __init__(self, values):
            self.values = values

        def get(self, key, default=""):
            return self.values.get(key, default)

    filters, sort, desc = parse_blueprint_params(
        Params({"kind": "bpc", "cat": "204", "grp": "207", "tech": "t2"})
    )
    assert filters == BlueprintFilters("bpc", 204, 207, "t2")
    assert sort is None and not desc

    filters, sort, desc = parse_blueprint_params(
        Params({"kind": "nonsense", "cat": "x", "tech": "bogus", "sort": "me",
                "dir": "desc"})
    )
    assert filters == BlueprintFilters(None, None, None, None)
    assert sort == "me" and desc


# --- The surfaces (route level) ---------------------------------------------------


@respx.mock
async def test_character_blueprints_filters_and_sort(client, db_session):
    await _login(client)
    await _seed_world(db_session)

    # The kind filter: originals only.
    response = await client.get("/blueprints", params={"kind": "bpo"})
    assert response.status_code == 200
    text = response.text
    assert "Original" in text and ">Copy<" not in text
    assert "Panther Blueprint" not in text  # the T2 copy drops

    # The market pair: Ships > Dreadnoughts narrows to the Naglfar.
    response = await client.get("/blueprints", params={"cat": "204", "grp": "211"})
    text = response.text
    assert "Naglfar Blueprint" in text
    assert "Typhoon Blueprint" not in text

    # The tech buckets.
    for tech, expected in (
        ("t2", "Panther Blueprint"),
        ("t3", "Loki Defensive Coercion Matrix Blueprint"),
        ("faction", "Fleet Typhoon Blueprint"),
        ("capital", "Anshar Blueprint"),
    ):
        response = await client.get("/blueprints", params={"tech": tech})
        text = response.text
        assert expected in text, f"{tech} missing {expected}"
        assert "Astrahus Blueprint" not in text

    # The dropdowns: dynamic options with counts; the sub-type select
    # cascades on the selected category (disabled until one is picked).
    response = await client.get("/blueprints")
    text = response.text
    assert "Ships (5)" in text and "Structures (1)" in text
    assert 'name="grp"' in text and "disabled" in text.split('name="grp"')[1][:80]
    response = await client.get("/blueprints", params={"cat": "204"})
    assert "Battleships (2)" in response.text
    assert "Dreadnoughts (1)" in response.text

    # Column sorting: ME descending puts the highest ME first; the
    # header link carries the flip.
    response = await client.get("/blueprints", params={"sort": "me", "dir": "desc"})
    text = response.text
    typhoon = text.index("Typhoon Blueprint")
    anshar = text.index("Anshar Blueprint")
    assert typhoon < anshar  # ME 10 leads, ME 0 trails
    assert re.search(r'href="/blueprints\?sort=me&amp;dir=asc"', text)
    assert 'aria-sort="descending"' in text

    # A filter plus a sort co-exist: the header hrefs carry both.
    response = await client.get(
        "/blueprints", params={"tech": "capital", "sort": "runs", "dir": "desc"}
    )
    hrefs = re.findall(r'href="(/blueprints\?[^"]*sort=me[^"]*)"', response.text)
    assert hrefs and "tech=capital" in hrefs[0]


@respx.mock
async def test_blueprints_windowed_pager(app, client, db_session, monkeypatch):
    """The 100+-page shape (the M12 windowed pager generalized): past
    nine pages the chip set is the window — first/last anchored,
    ellipses, decade jump chips — never a wall of every page."""
    await _login(client)
    await _seed_world(db_session)
    # Grow the set past the decade ladder's floor: 80 more Typhoon
    # copies → 89 rows at size 4 → 23 pages (the ladder renders from
    # ~20 pages).
    # A small page size grows the page count past the nine-page window
    # without seeding hundreds of rows. monkeypatch, not assignment: the
    # app fixture shares one Settings instance across tests, so a bare
    # write leaks into every later test in the file.
    monkeypatch.setattr(app.state.settings, "assets_page_size", 4)
    db_session.add_all(
        [
            Blueprint(
                owner_type="character",
                owner_id=ALPHA,
                item_id=2000 + i,
                type_id=999,
                location_id=STATION,
                location_flag="Hangar",
                quantity=1,
                runs=i,
                material_efficiency=0,
                time_efficiency=0,
            )
            for i in range(80)
        ]
    )
    await db_session.commit()

    response = await client.get("/blueprints")
    assert response.status_code == 200
    text = response.text
    # 23 pages: the window renders with ellipses and the decade chip.
    assert '<span class="page gap">…</span>' in text
    assert ">10</a>" in text  # the decade jump chip
    assert ">23</a>" in text  # the last page anchored
    # Never every page: page 5 (outside the window around page 1)
    # renders no chip.
    assert 'href="/blueprints?page=5&amp;' not in text
    # The pager carries the filter state (a filtered view's page links
    # keep it).
    response = await client.get("/blueprints", params={"kind": "bpc"})
    assert 'kind=bpc&amp;page=10' in response.text


@respx.mock
async def test_corp_blueprints_filters(client, db_session):
    """The corporation page mirrors the character page's facets (the
    same machinery, single-owner)."""
    from tests.test_corp_data import _login_with_main, _mock_roles, _seed_data_world

    await _login_with_main(client, db_session)
    await _seed_data_world(db_session)
    _mock_roles(["Director"])

    response = await client.get("/corp/blueprints", params={"kind": "bpo"})
    assert response.status_code == 200
    text = response.text
    # The kind filter keeps the originals only (the Panther is a copy).
    assert "Typhoon Blueprint" in text
    assert "Panther Blueprint" not in text
    assert 'name="grp"' in text  # the facet toolbar renders


@respx.mock
async def test_stale_group_filter_drops(client, db_session):
    """The review catch (2026-12-06): clearing the type after picking a
    sub-type doesn't reset the dependent select before the submit (it
    only disables on the NEXT render), so a stale `grp` rides along —
    and a hand-built URL can carry a group from another type's family.
    The server drops an incoherent group: without its type, or under a
    different type, the sub-type filter is ignored, never silently
    narrowing the table."""
    await _login(client)
    await _seed_world(db_session)

    # A group without its type: the full table renders (the owner's
    # "swap back to All types doesn't reset" case).
    response = await client.get("/blueprints", params={"grp": "207"})
    assert response.status_code == 200
    text = response.text
    assert "Astrahus Blueprint" in text  # the Structures family is back
    assert "Naglfar Blueprint" in text
    # The select renders its disabled placeholder — no stale selection.
    assert "— pick a type first —" in text

    # A group from another type's family: dropped, the category's own
    # filter stands.
    response = await client.get(
        "/blueprints", params={"cat": "212", "grp": "207"}
    )
    text = response.text
    assert "Astrahus Blueprint" in text
    assert "Typhoon Blueprint" not in text

    # A coherent pair still narrows (the control).
    response = await client.get(
        "/blueprints", params={"cat": "204", "grp": "207"}
    )
    assert "Typhoon Blueprint" in response.text
    assert "Naglfar Blueprint" not in response.text
