"""Capability match engine tests (M12 slice 1): the per-target lazy
match — per-node blueprint / skill / LP / facility checks → buildability
class + typed gap list. Pure tests pin the three settled definitions of
record against hand-built catalogs (facility gap = activity + supercap
capability, stations host everything else; blueprint path = usable copy
≥1 run → invention → LP → gap; facility gap ⇒ blocked); the
orchestrator suite runs match_target over the planner fixture extended
with the LP and supercap slices, including the pool-relative blueprint
scoping (an out-of-pool owner is not a path)."""

from sqlalchemy import text

from app.capability import (
    LpOfferVariant,
    PoolFacts,
    classify_target,
    match_target,
)
from app.esi.assets import OWNER_CHARACTER, OWNER_CORPORATION
from app.industry import (
    ChainMaterial,
    RecipeHeader,
    RecipeSkill,
    usable_blueprint_types,
)
from app.invention import InventionRecipe, InventionSource
from app.models import (
    Blueprint,
    CharacterLoyalty,
    LpOffer,
    Structure,
    StructureRegistration,
    UniverseCorporation,
)
from app.planner import ChainCatalog, resolve_chain
from tests.test_planner_plan import (  # noqa: F401  (fixture)
    CORP_MEMBER,
    MAIN,
    OUT_OF_CORP,
    planner_db,
)


def header(type_id, bp, activity, per_run):
    return RecipeHeader(
        type_id=type_id,
        blueprint_type_id=bp,
        blueprint_name=f"BP {bp}",
        activity_id=activity,
        products_per_run=per_run,
        max_production_limit=None,
        duration_seconds=600,
        copy_duration_seconds=None,
    )


def mat(type_id, qty):
    return ChainMaterial(type_id=type_id, quantity_per_run=qty)


def skill(skill_id, level, name=None):
    return RecipeSkill(skill_id=skill_id, name=name or f"Skill {skill_id}",
                       level=level)


# A three-level chain (target mfg → component mfg → reaction) plus two
# stand-alone targets: a supercapital hull and an invention-sourced T2
# product. Every pure test walks one target over this catalog.
CATALOG = ChainCatalog(
    headers={
        500: header(500, 590, 1, 1),
        510: header(510, 591, 1, 3),
        520: header(520, 592, 11, 200),
        530: header(530, 593, 1, 1),
        540: header(540, 594, 1, 1),
    },
    materials={
        500: [mat(510, 2), mat(1, 50)],
        510: [mat(520, 1), mat(2, 5)],
        520: [mat(3, 5)],
        530: [mat(1, 10)],
        540: [mat(4, 2)],
    },
    names={
        500: "Target", 510: "Component", 520: "Intermediate",
        530: "Supercarrier", 540: "T2 Product",
        590: "Target Blueprint", 591: "Component Blueprint",
        592: "Intermediate Formula", 593: "Supercarrier Blueprint",
        594: "T2 Product Blueprint",
    },
)

GROUPS = {500: "Battleship", 510: "Component", 520: "Composite",
          530: "Supercarrier", 540: "Module"}

INDUSTRY = 3380


def facts(**overrides) -> PoolFacts:
    """The fully-covered pool over CATALOG: every blueprint usable-owned,
    the Industry gate held, both structure kinds registered. Tests
    override the one fact under examination."""
    base = dict(
        owned_blueprint_types={590, 591, 592, 593, 594},
        levels={1: {INDUSTRY: 5}},
        participant_names={1: "Solo"},
        required_skills={(bp, 1): (skill(INDUSTRY, 1),)
                         for bp in (590, 591, 593, 594)}
        | {(592, 11): (skill(INDUSTRY, 1),)},
        invention_recipes={},
        invention_skills={},
        lp_offers={},
        lp_balances={},
        corporation_names={},
        blueprint_names=dict(CATALOG.names),
        has_reactions_facility=True,
        has_supercapital_facility=False,
        node_groups=dict(GROUPS),
    )
    base.update(overrides)
    return PoolFacts(**base)


def match(target, pool_facts, catalog=CATALOG):
    return classify_target(
        resolve_chain(target, 1, catalog), catalog, pool_facts
    )


# --- The settled definitions (pure) ------------------------------------------


def test_fully_covered_target_is_producible():
    result = match(500, facts())
    assert result.buildability == "producible"
    assert result.gap_counts == {"skill": 0, "blueprint": 0, "lp": 0,
                                 "facility": 0}


def test_blueprint_gap_when_no_path_of_any_kind():
    """Zero usable copies + no invention recipe + no LP offer = a
    blueprint gap on exactly the nodes building from that type."""
    result = match(500, facts(owned_blueprint_types={590, 592, 593, 594}))
    assert result.buildability == "partial"
    assert result.gap_counts == {"skill": 0, "blueprint": 1, "lp": 0,
                                 "facility": 0}
    (gap,) = result.blueprint_gaps
    assert gap.blueprint_type_id == 591
    assert gap.name == "Component Blueprint"
    assert gap.node_names == ("Component",)


def test_invention_path_covers_blueprint_and_adds_science_skills():
    """The settled invention decision, source-refined (owner direction
    2026-12-25): an unowned T2 blueprint with a valid recipe whose
    source the pool holds is an in-pool path (no blueprint gap), and
    the recipe's science skills count under the skills gap."""
    recipe = InventionRecipe(
        product_type_id=594,
        sources=(InventionSource(source_type_id=595, probability=0.3,
                                 runs_per_success=10, siblings=()),),
    )
    result = match(
        540,
        facts(
            owned_blueprint_types={590, 591, 592, 593},
            invention_recipes={594: recipe},
            invention_skills={
                594: (skill(11445, 1, "Minmatar Starship Engineering"),
                      skill(21791, 1, "Minmatar Encryption Methods"))
            },
            owned_source_types={595},
        ),
    )
    assert result.buildability == "partial"
    assert result.gap_counts == {"skill": 2, "blueprint": 0, "lp": 0,
                                 "facility": 0}
    assert [gap.name for gap in result.skill_gaps] == [
        "Minmatar Starship Engineering", "Minmatar Encryption Methods"
    ]
    assert all(gap.best_holder_name is None for gap in result.skill_gaps)
    assert result.via_invention is True


def test_invention_source_missing_leaves_a_blueprint_gap_on_the_source():
    """The source gate (the owner's ask, 2026-12-25): invention
    consumes source-BPC runs, so a source the pool holds nothing of
    leaves a blueprint gap on the SOURCE itself — the acquisition that
    unlocks the path — while the path stays invention (the science
    skills still gate) and the invented blueprint itself reads no
    gap."""
    recipe = InventionRecipe(
        product_type_id=594,
        sources=(InventionSource(source_type_id=595, probability=0.3,
                                 runs_per_success=10, siblings=()),),
    )
    result = match(
        540,
        facts(
            owned_blueprint_types={590, 591, 592, 593},
            invention_recipes={594: recipe},
            invention_skills={594: (skill(21791, 1, "Encryption"),)},
            blueprint_names={**dict(CATALOG.names), 595: "Source Blueprint"},
        ),
    )
    assert result.buildability == "partial"
    assert result.gap_counts == {"skill": 1, "blueprint": 1, "lp": 0,
                                 "facility": 0}
    (gap,) = result.blueprint_gaps
    assert gap.blueprint_type_id == 595
    assert gap.name == "Source Blueprint"
    assert gap.activity_id == 1  # a blueprint, never a formula — the report's grouping
    assert gap.node_names == ("T2 Product",)
    assert result.via_invention is True


def test_relic_grades_carry_no_source_gate():
    """T3 reverse engineering consumes relic ITEMS, not source
    blueprints — item stock is never an existence-level fact, so a
    multi-source recipe never leaves a source gap."""
    recipe = InventionRecipe(
        product_type_id=594,
        sources=(
            InventionSource(source_type_id=701, probability=0.3,
                            runs_per_success=3, siblings=()),
            InventionSource(source_type_id=702, probability=0.2,
                            runs_per_success=4, siblings=()),
        ),
    )
    result = match(
        540,
        facts(
            owned_blueprint_types={590, 591, 592, 593},
            invention_recipes={594: recipe},
        ),
    )
    assert result.buildability == "producible"
    assert result.gap_counts == {"skill": 0, "blueprint": 0, "lp": 0,
                                 "facility": 0}
    assert result.via_invention is True


def test_invention_skills_do_not_gate_when_copy_owned():
    """The ladder only walks to invention when no usable copy exists —
    an owned blueprint never consults the recipe's science skills."""
    recipe = InventionRecipe(
        product_type_id=594,
        sources=(InventionSource(source_type_id=595, probability=0.3,
                                 runs_per_success=10, siblings=()),),
    )
    result = match(
        540,
        facts(
            invention_recipes={594: recipe},
            invention_skills={594: (skill(21791, 1, "Encryption"),)},
        ),
    )
    assert result.buildability == "producible"


def test_lp_offer_affordable_is_in_pool_path():
    """An LP-offered blueprint the pool can buy (balance ≥ an offer's
    lp_cost at 1 unit) is not a gap of any kind."""
    result = match(
        540,
        facts(
            owned_blueprint_types={590, 591, 592, 593},
            lp_offers={594: (LpOfferVariant(7001, 100_000),
                             LpOfferVariant(7001, 200_000))},
            lp_balances={7001: 150_000},
            corporation_names={7001: "Tribal Liberation Force"},
        ),
    )
    assert result.buildability == "producible"
    assert result.gap_counts == {"skill": 0, "blueprint": 0, "lp": 0,
                                 "facility": 0}


def test_lp_gap_when_balance_short():
    """The same offers with a short balance are an LP gap carrying the
    cheapest offer's cost and currency — never a blueprint gap."""
    result = match(
        540,
        facts(
            owned_blueprint_types={590, 591, 592, 593},
            lp_offers={594: (LpOfferVariant(7001, 200_000),
                             LpOfferVariant(7002, 100_000))},
            lp_balances={7001: 150_000},
            corporation_names={7001: "Navy", 7002: "Militia"},
        ),
    )
    assert result.buildability == "partial"
    assert result.gap_counts == {"skill": 0, "blueprint": 0, "lp": 1,
                                 "facility": 0}
    (gap,) = result.lp_gaps
    assert gap.blueprint_type_id == 594
    assert gap.name == "T2 Product Blueprint"
    assert gap.corporation_id == 7002
    assert gap.corporation_name == "Militia"
    assert gap.lp_cost == 100_000
    assert gap.balance == 0


def test_reactions_facility_gap():
    """Reactions are structure-only — no registered facility means the
    reaction node has no in-pool host, and a facility gap blocks."""
    result = match(500, facts(has_reactions_facility=False))
    assert result.buildability == "blocked"
    assert result.gap_counts == {"skill": 0, "blueprint": 0, "lp": 0,
                                 "facility": 1}
    (gap,) = result.facility_gaps
    assert gap.type_id == 520
    assert gap.requirement == "reactions"


def test_supercapital_facility_gap():
    """A Supercarrier/Titan-group product needs a registered
    manufacturing facility carrying supercapital assembly; stations
    host everything else but not this."""
    result = match(530, facts())
    assert result.buildability == "blocked"
    (gap,) = result.facility_gaps
    assert gap.type_id == 530
    assert gap.requirement == "supercapital"

    result = match(530, facts(has_supercapital_facility=True))
    assert result.buildability == "producible"


def test_plain_manufacturing_never_facility_gaps():
    """No registrations at all: no manufacturing node ever carries a
    facility gap — stations host it (the app's standing model). Only
    the reaction node (and supercap hulls) read the registry."""
    result = match(500, facts(has_reactions_facility=False,
                              node_groups={}))
    assert [gap.type_id for gap in result.facility_gaps] == [520]


def test_facility_gap_beats_other_gaps_for_class():
    """The class rule of record: any facility gap blocks even when
    acquirable gaps ride along."""
    result = match(
        500,
        facts(
            has_reactions_facility=False,
            owned_blueprint_types={590, 592, 593, 594},
        ),
    )
    assert result.buildability == "blocked"
    assert result.gap_counts == {"skill": 0, "blueprint": 1, "lp": 0,
                                 "facility": 1}


def test_recurring_type_is_one_gap():
    """A commodity the walk expands at two phases is one pool-level
    fact — the gap list dedupes by type, with both occurrences
    referenced (the Charon chain's recurring components)."""
    catalog = ChainCatalog(
        headers={
            500: header(500, 590, 1, 1),
            510: header(510, 591, 1, 3),
            520: header(520, 592, 1, 5),
        },
        materials={
            500: [mat(510, 2), mat(520, 1)],
            510: [mat(1, 5)],
            520: [mat(510, 1)],
        },
        names={500: "Target", 510: "Component", 520: "Wrapper",
               590: "Target Blueprint", 591: "Component Blueprint",
               592: "Wrapper Blueprint"},
    )
    result = match(500, facts(owned_blueprint_types={590, 592, 593, 594}),
                   catalog=catalog)
    assert result.gap_counts["blueprint"] == 1
    (gap,) = result.blueprint_gaps
    assert gap.node_names == ("Component", "Component")  # both occurrences


def test_skill_gap_dedupes_at_max_required_level():
    """One skill required at two levels by two nodes is one gap at the
    max required level, with the pool's best holder for the
    underleveled state (the Hel's CSC 1→4 shape)."""
    catalog = ChainCatalog(
        headers={
            500: header(500, 590, 1, 1),
            510: header(510, 591, 1, 3),
        },
        materials={500: [mat(510, 2)], 510: [mat(1, 5)]},
        names={500: "Target", 510: "Component", 590: "Target Blueprint",
               591: "Component Blueprint"},
    )
    pool = facts(
        levels={1: {INDUSTRY: 2}, 2: {INDUSTRY: 1}},
        participant_names={1: "Holder", 2: "Trainee"},
        required_skills={(590, 1): (skill(INDUSTRY, 1),),
                         (591, 1): (skill(INDUSTRY, 3),)},
    )
    result = match(500, pool, catalog=catalog)
    assert result.gap_counts == {"skill": 1, "blueprint": 0, "lp": 0,
                                 "facility": 0}
    (gap,) = result.skill_gaps
    assert gap.required_level == 3
    assert gap.best_holder_name == "Holder"  # max active level in pool
    assert gap.best_holder_level == 2


# --- The pool-scoped blueprint read -------------------------------------------


async def test_usable_blueprint_types_existence_rule(planner_db):  # noqa: F811 (fixture)
    """The existence rule at the read: an original or a copy with ≥1
    run is a path; a spent (0-run) copy is not; owners outside the
    pool scope are not paths."""
    planner_db.add_all(
        [
            Blueprint(owner_type=OWNER_CORPORATION, owner_id=98000001,
                      item_id=3001, type_id=998, location_id=60003743,
                      location_flag="Hangar", quantity=1, runs=-1,
                      material_efficiency=0, time_efficiency=0),
            Blueprint(owner_type=OWNER_CHARACTER, owner_id=MAIN,
                      item_id=3002, type_id=20411, location_id=60003743,
                      location_flag="Hangar", quantity=1, runs=5,
                      material_efficiency=0, time_efficiency=0),
            Blueprint(owner_type=OWNER_CHARACTER, owner_id=MAIN,
                      item_id=3003, type_id=20186, location_id=60003743,
                      location_flag="Hangar", quantity=1, runs=0,
                      material_efficiency=0, time_efficiency=0),
            Blueprint(owner_type=OWNER_CHARACTER, owner_id=OUT_OF_CORP,
                      item_id=3004, type_id=22441, location_id=60003743,
                      location_flag="Hangar", quantity=1, runs=3,
                      material_efficiency=0, time_efficiency=0),
        ]
    )
    await planner_db.commit()

    owned = await usable_blueprint_types(
        planner_db, [998, 20411, 20186, 22441],
        corporation_id=98000001, participant_ids=[MAIN, CORP_MEMBER],
    )
    assert owned == {998, 20411}  # original + live copy; not the spent
    # or out-of-pool rows.
    wider = await usable_blueprint_types(
        planner_db, [998, 20411, 20186, 22441],
        corporation_id=98000001,
        participant_ids=[MAIN, CORP_MEMBER, OUT_OF_CORP],
    )
    assert wider == {998, 20411, 22441}
    unscoped = await usable_blueprint_types(
        planner_db, [998, 20411, 20186, 22441]
    )
    assert unscoped == {998, 20411, 22441}  # no scope: the whole sync


# --- The orchestrator (match_target over the planner fixture) -----------------


async def _seed_cpg_original(db, owner_type, owner_id, item_id=3101):
    db.add(
        Blueprint(
            owner_type=owner_type, owner_id=owner_id, item_id=item_id,
            type_id=20411, location_id=60003743, location_flag="Hangar",
            quantity=1, runs=-1, material_efficiency=0, time_efficiency=0,
        )
    )
    await db.commit()


async def test_match_target_typhoon_producible(planner_db):  # noqa: F811 (fixture)
    """The golden shape: a fully-covered T1 target (the Typhoon chain —
    both blueprints owned in pool, the Industry/AI gates held by the
    main) reports producible end to end."""
    await _seed_cpg_original(planner_db, OWNER_CORPORATION, 98000001)
    result = await match_target(planner_db, 644)
    assert result is not None
    assert result.target_name == "Typhoon"
    assert result.buildability == "producible"
    assert result.gap_counts == {"skill": 0, "blueprint": 0, "lp": 0,
                                 "facility": 0}


async def test_match_target_blueprint_gap_names_blocked_nodes(planner_db):  # noqa: F811 (fixture)
    """The CPG blueprint unowned: partial, one blueprint gap, naming
    the blocked intermediate and the missing type."""
    result = await match_target(planner_db, 644)
    assert result.buildability == "partial"
    (gap,) = result.blueprint_gaps
    assert gap.blueprint_type_id == 20411
    assert gap.name == "Capital Power Generator Blueprint"
    assert gap.node_names == ("Capital Power Generator",)


async def test_match_target_pool_relative_blueprints(planner_db):  # noqa: F811 (fixture)
    """An out-of-corp owner's blueprint is not a path for the default
    pool (main's corporation members) — the participants distinction —
    but is one when that character joins the pool explicitly."""
    await _seed_cpg_original(planner_db, OWNER_CHARACTER, OUT_OF_CORP)
    result = await match_target(planner_db, 644)
    assert result.buildability == "partial"
    assert result.gap_counts["blueprint"] == 1

    result = await match_target(
        planner_db, 644, participants=[MAIN, CORP_MEMBER, OUT_OF_CORP]
    )
    assert result.buildability == "producible"


async def test_match_target_lp_gap_from_synced_offers(planner_db):  # noqa: F811 (fixture)
    """The TFI's LP ladder: no owned copy, no invention recipe, synced
    TLF offers — the empty balance reads as an LP gap at the cheapest
    single offer; a covering balance reads as no gap at all."""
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

    result = await match_target(planner_db, 32311)
    assert result.target_name == "Typhoon Fleet Issue"
    assert result.buildability == "partial"
    assert result.gap_counts == {"skill": 0, "blueprint": 0, "lp": 1,
                                 "facility": 0}
    (gap,) = result.lp_gaps
    assert gap.corporation_name == "Tribal Liberation Force"
    assert gap.lp_cost == 100_000
    assert gap.balance == 0

    planner_db.add(
        CharacterLoyalty(character_id=MAIN, corporation_id=1000182,
                         points=150_000)
    )
    await planner_db.commit()
    result = await match_target(planner_db, 32311)
    assert result.buildability == "producible"


async def test_match_target_reactions_facility_blocks(planner_db):  # noqa: F811 (fixture)
    """A chain that runs through reactions with no registered refinery:
    blocked, the facility gap on the reaction node — and registering
    one unblocks it (the remaining formula gap still partial)."""
    await planner_db.execute(
        text("INSERT INTO sde_industryActivityMaterials"
             " VALUES (20411, 1, 16672, 10)")
    )
    await _seed_cpg_original(planner_db, OWNER_CORPORATION, 98000001)
    await planner_db.commit()

    result = await match_target(planner_db, 644)
    assert result.buildability == "blocked"
    (gap,) = result.facility_gaps
    assert gap.type_id == 16672  # Tungsten Carbide, the reaction node
    assert gap.requirement == "reactions"

    tatara = Structure(
        name="Amamake - Test Tatara",
        structure_type="tatara",
        system_id=30002510,
        system_name="Amamake",
        security_class="low",
    )
    planner_db.add(tatara)
    await planner_db.flush()
    planner_db.add(
        StructureRegistration(structure_id=tatara.id, activity="reactions",
                              is_default=True)
    )
    await planner_db.commit()

    result = await match_target(planner_db, 644)
    assert result.buildability == "partial"  # formula still unowned
    assert result.gap_counts["blueprint"] == 1
    assert result.blueprint_gaps[0].name == "Tungsten Carbide Reaction Formula"


async def test_match_target_supercapital_assembly(planner_db):  # noqa: F811 (fixture)
    """A Supercarrier-group product: blocked without a registered
    supercapital-assembly facility, producible with one (blueprint
    owned, no gates)."""
    await planner_db.execute(text(
        "INSERT INTO sde_invGroups VALUES (600, 'Supercarrier', 6)"
    ))
    await planner_db.execute(text(
        "INSERT INTO sde_invTypes (typeID, typeName, volume,"
        " packagedVolume, groupID, published) VALUES"
        " (9001, 'Test Hel', 1000.0, 1000.0, 600, 1)"
    ))
    await planner_db.execute(text(
        "INSERT INTO sde_industryActivity VALUES (9002, 1, 3600)"
    ))
    await planner_db.execute(text(
        "INSERT INTO sde_industryActivityProducts VALUES (9002, 1, 9001, 1)"
    ))
    planner_db.add(
        Blueprint(owner_type=OWNER_CORPORATION, owner_id=98000001,
                  item_id=3201, type_id=9002, location_id=60003743,
                  location_flag="Hangar", quantity=1, runs=-1,
                  material_efficiency=0, time_efficiency=0)
    )
    await planner_db.commit()

    result = await match_target(planner_db, 9001)
    assert result.buildability == "blocked"
    (gap,) = result.facility_gaps
    assert gap.requirement == "supercapital"

    await planner_db.execute(
        text("UPDATE structures SET supercapital_assembly = 1")
    )
    await planner_db.commit()
    result = await match_target(planner_db, 9001)
    assert result.buildability == "producible"


async def test_match_target_invention_skills_count_under_skills(planner_db):  # noqa: F811 (fixture)
    """The fixture's Panther recipe end to end: the unowned Panther
    Blueprint is invented from the owned Typhoon BPC (an in-pool path,
    no blueprint gap), and the recipe's science gates — held by nobody
    in the default pool — read as skill gaps on the hull node."""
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

    result = await match_target(planner_db, 22440)
    assert result.target_name == "Panther"
    assert result.buildability == "partial"
    assert result.gap_counts == {"skill": 3, "blueprint": 0, "lp": 0,
                                 "facility": 0}
    assert {gap.name for gap in result.skill_gaps} == {
        "High Energy Physics", "Minmatar Starship Engineering",
        "Minmatar Encryption Methods",
    }


async def test_match_target_none_for_non_catalog_type(planner_db):  # noqa: F811 (fixture)
    assert await match_target(planner_db, 34) is None  # Tritanium: raw


# --- The catalog-scale batch (M12 slice 2) --------------------------------------
#
# The fixture's whole buildable catalog: 644 Typhoon, 32311 TFI, 20185
# Charon, 20410 CPG, 16672 Tungsten Carbide — five products walked over
# one shared catalog with the pool facts read once. The fixture's two
# orphan products (99999, 77777 — product rows with no sde_invTypes
# row) are the dump's dead types: the batch excludes them (live ESI
# 404s on their kind; the capability match doesn't rank phantoms).

import json  # noqa: E402

from sqlalchemy import select  # noqa: E402

from app.capability import (  # noqa: E402
    match_catalog,
    refresh_capability_snapshot,
)
from app.models import CapabilityMatchRow, CapabilitySnapshot  # noqa: E402


def _by_target(batch):
    return {match.target_type_id: match for match in batch.matches}


async def test_match_catalog_walks_the_whole_catalog(planner_db):  # noqa: F811
    await _seed_cpg_original(planner_db, OWNER_CORPORATION, 98000001)
    batch = await match_catalog(planner_db)
    assert batch is not None
    assert set(_by_target(batch)) == {644, 32311, 20185, 20410, 16672}
    by_target = _by_target(batch)
    # Both blueprints owned, gates held: producible.
    assert by_target[644].buildability == "producible"
    assert by_target[20410].buildability == "producible"
    # Unowned blueprints with no invention/LP path: partial.
    assert by_target[20185].buildability == "partial"
    assert by_target[32311].buildability == "partial"
    # The reaction product: formula unowned AND no registered refinery
    # (the fixture registers manufacturing only) — blocked, the class
    # rule exercised at batch scale.
    assert by_target[16672].buildability == "blocked"
    assert by_target[16672].gap_counts["facility"] == 1


async def test_match_catalog_excludes_dump_orphan_products(planner_db):  # noqa: F811
    """Product rows whose type has no sde_invTypes row are dead types
    (deleted from the game — the discontinued outpost-upgrade lines):
    the batch never ranks them, so the table shows no #id rows."""
    batch = await match_catalog(planner_db)
    assert 99999 not in _by_target(batch)  # named only by universe_types
    assert 77777 not in _by_target(batch)  # named nowhere at all


async def test_match_catalog_is_pool_relative(planner_db):  # noqa: F811
    await _seed_cpg_original(planner_db, OWNER_CHARACTER, OUT_OF_CORP)
    batch = await match_catalog(planner_db)
    assert _by_target(batch)[644].buildability == "partial"
    batch = await match_catalog(
        planner_db, participants=[MAIN, CORP_MEMBER, OUT_OF_CORP]
    )
    assert _by_target(batch)[644].buildability == "producible"


async def test_match_catalog_keys_pools(planner_db):  # noqa: F811
    default = await match_catalog(planner_db)
    roster = await match_catalog(
        planner_db, participants=[MAIN, CORP_MEMBER, OUT_OF_CORP]
    )
    assert default.pool.pool_key != roster.pool.pool_key
    # The same pool resolves to the same key (corp mode and an explicit
    # selection of exactly the corp members are one pool).
    explicit = await match_catalog(planner_db, participants=[MAIN, CORP_MEMBER])
    assert explicit.pool.pool_key == default.pool.pool_key


async def test_refresh_snapshot_replaces_within_pool(planner_db):  # noqa: F811
    await _seed_cpg_original(planner_db, OWNER_CORPORATION, 98000001)
    first = await refresh_capability_snapshot(planner_db)
    assert first.product_count == 5
    rows = (
        await planner_db.execute(
            select(CapabilityMatchRow).where(
                CapabilityMatchRow.snapshot_id == first.id
            )
        )
    ).scalars().all()
    assert len(rows) == 5

    # A second refresh for the same pool replaces wholesale: one
    # snapshot header, fresh rows.
    second = await refresh_capability_snapshot(planner_db)
    assert second.pool_key == first.pool_key
    headers = (
        await planner_db.execute(
            select(CapabilitySnapshot).where(
                CapabilitySnapshot.pool_key == first.pool_key
            )
        )
    ).scalars().all()
    assert len(headers) == 1
    live_rows = (
        (await planner_db.execute(select(CapabilityMatchRow))).scalars().all()
    )
    assert len(live_rows) == 5

    # A different pool keeps its own snapshot.
    other = await refresh_capability_snapshot(
        planner_db, participants=[MAIN, CORP_MEMBER, OUT_OF_CORP]
    )
    assert other.id != second.id
    assert len(
        (
            await planner_db.execute(
                select(CapabilitySnapshot)
            )
        ).scalars().all()
    ) == 2


async def test_snapshot_rows_carry_the_typed_gaps(planner_db):  # noqa: F811
    await refresh_capability_snapshot(planner_db)
    row = (
        await planner_db.execute(
            select(CapabilityMatchRow).where(
                CapabilityMatchRow.target_type_id == 20185
            )
        )
    ).scalar_one()
    assert row.buildability == "partial"
    assert row.blueprint_gaps == 1
    assert row.total_gaps == 1
    gaps = json.loads(row.gap_json)
    assert gaps["blueprint"][0]["blueprint_type_id"] == 20186
    assert gaps["blueprint"][0]["name"] == "Charon Blueprint"


# --- The full skill surface (M12 slice 3) ---------------------------------------


def test_skill_surface_carries_held_states():
    """The report's skill surface renders EVERY required skill with its
    holder state — held rows beside gaps (the mockup's "the state still
    legible" story) — while skill_gaps stays the gap subset."""
    catalog = ChainCatalog(
        headers={
            500: header(500, 590, 1, 1),
        },
        materials={500: [mat(1, 50)]},
        names={500: "Target", 590: "Target Blueprint"},
    )
    pool = facts(
        required_skills={
            (590, 1): (
                skill(INDUSTRY, 1, "Industry"),
                skill(22242, 3, "Advanced Industry"),
            )
        },
    )
    result = match(500, pool, catalog=catalog)
    states = {state.name: state for state in result.skill_states}
    assert set(states) == {"Industry", "Advanced Industry"}
    assert states["Industry"].is_gap is False
    assert states["Industry"].best_holder_name == "Solo"
    assert states["Industry"].best_holder_level == 5
    assert states["Advanced Industry"].is_gap is True
    assert states["Advanced Industry"].best_holder_name is None
    assert [gap.name for gap in result.skill_gaps] == ["Advanced Industry"]
    assert result.buildability == "partial"


def test_via_invention_marks_invention_pathed_matches():
    """A producible match whose chain builds from an invention-sourced
    blueprint carries via_invention (the ranked table's marker);
    an owned-blueprint match does not. The invention path requires its
    source held (the owner's refinement, 2026-12-25)."""
    recipe = InventionRecipe(
        product_type_id=594,
        sources=(InventionSource(source_type_id=595, probability=0.3,
                                 runs_per_success=10, siblings=()),),
    )
    result = match(
        540,
        facts(
            owned_blueprint_types={590, 591, 592, 593},
            invention_recipes={594: recipe},
            invention_skills={594: ()},
            owned_source_types={595},
        ),
    )
    assert result.buildability == "producible"
    assert result.via_invention is True

    result = match(540, facts())
    assert result.buildability == "producible"
    assert result.via_invention is False


def test_zero_lp_offers_are_not_in_pool_paths():
    """The dataset's zero-LP offers (item/ISK-priced trades — the
    pirate-ship BPCs against nexus chips) are not currency-gated paths
    (owner direction 2026-12-03): the type falls back to a blueprint
    gap, never a free producible or an LP gap."""
    result = match(
        540,
        facts(
            owned_blueprint_types={590, 591, 592, 593},
            lp_offers={594: (LpOfferVariant(7001, 0),)},
            corporation_names={7001: "Sisters"},
        ),
    )
    assert result.buildability == "partial"
    assert result.gap_counts == {"skill": 0, "blueprint": 1, "lp": 0,
                                 "facility": 0}

    # A priced offer still gates as an LP gap.
    result = match(
        540,
        facts(
            owned_blueprint_types={590, 591, 592, 593},
            lp_offers={594: (LpOfferVariant(7001, 0),
                             LpOfferVariant(7001, 100_000))},
            corporation_names={7001: "Sisters"},
        ),
    )
    assert result.gap_counts["lp"] == 1
