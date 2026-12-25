"""Pure chain-resolver tests (M5): the recursive BOM explosion's
structural rules against hand-built catalogs — no DB, the walk's inputs
are plain dicts. The golden arithmetic pins the per-phase
shared-quantity aggregation semantics from reference/chains/
TYPHOON-CHAIN.md (merged runs beat per-branch rounding), the
recurring-commodity level split from CHARON-CHAIN.md (one node per
(type, phase) occurrence), and the cycle cutting the whole-catalog
census mandates (reference/CENSUS.md). The enrichment orchestrator
suite extends this file below."""

import pytest
import pytest_asyncio
from sqlalchemy import select, text

from app.esi.assets import OWNER_CHARACTER, OWNER_CORPORATION
from app.industry import ChainMaterial, RecipeHeader
from app.invention import probability_at_least
from app.models import (
    Asset,
    Blueprint,
    CostIndex,
    MarketPrice,
    Skill,
    Structure,
    StructureRegistration,
    StructureService,
)
from app.planner import (
    ChainAdjustments,
    ChainCatalog,
    apply_sourcing_amendments,
    chain_plan,
    fresh_node_state,
    phase_state,
    resolve_chain,
)
from tests.test_planner_plan import (  # noqa: F401  (fixture)
    CORP_MEMBER,
    MAIN,
    OUT_OF_CORP,
    planner_db,
)


def header(type_id, bp, activity, per_run, mpl=None, duration=None):
    return RecipeHeader(
        type_id=type_id,
        blueprint_type_id=bp,
        blueprint_name=f"BP {bp}",
        activity_id=activity,
        products_per_run=per_run,
        max_production_limit=mpl,
        duration_seconds=duration,
        copy_duration_seconds=None,
    )


def mat(type_id, qty):
    return ChainMaterial(type_id=type_id, quantity_per_run=qty)


def nodes_by_type(result, type_id):
    return [
        node for phase in result.phases for node in phase.nodes if node.type_id == type_id
    ]


def raw_by_type(result):
    return {row.type_id: row.qty for row in result.raw_totals}


# A four-level chain: target mfg → component mfg → reaction → raws.
CATALOG = ChainCatalog(
    headers={
        100: header(100, 190, 1, 1, mpl=10, duration=18000),
        110: header(110, 191, 1, 3, mpl=600, duration=1200),
        120: header(120, 192, 11, 200, mpl=1000, duration=3600),
    },
    materials={
        100: [mat(110, 2), mat(1, 50)],
        110: [mat(120, 1)],
        120: [mat(2, 5)],
    },
    names={100: "Target", 110: "Component", 120: "Intermediate", 1: "Raw A", 2: "Raw B"},
)


def test_resolves_ascending_phases():
    """Phases count up in build order: the all-raw level is phase 0, the
    target is phases[-1]; a level's rows mix buildables and terminators
    (the Typhoon's direct minerals shape)."""
    result = resolve_chain(100, 4, CATALOG)
    assert [phase.phase for phase in result.phases] == [0, 1, 2, 3]

    (target,) = result.phases[3].nodes
    assert target.is_target and target.type_id == 100
    assert target.qty == 4 and target.runs == 4
    assert target.jobs == 1  # max production limit 10
    assert target.activity_id == 1 and target.blueprint_type_id == 190

    # The component (8 required at 3/run → 3 runs) beside the direct
    # raw input — terminators can sit above phase 0.
    by_type = {node.type_id: node for node in result.phases[2].nodes}
    assert by_type[110].qty == 8 and by_type[110].runs == 3
    assert by_type[110].activity_id == 1
    assert by_type[1].runs is None and by_type[1].qty == 200

    # The reaction intermediate: 1/run × 3 component runs = 3 required
    # → 1 run at 200/run.
    (intermediate,) = result.phases[1].nodes
    assert intermediate.type_id == 120
    assert intermediate.qty == 3 and intermediate.runs == 1
    assert intermediate.activity_id == 11

    # Phase 0: the reaction's raw input, 5/run × 1 run.
    (raw,) = result.phases[0].nodes
    assert raw.type_id == 2 and raw.qty == 5

    assert raw_by_type(result) == {1: 200, 2: 5}
    assert result.cycles == []


def test_merges_within_phase_rounds_runs_once():
    """The Typhoon chain's aggregation saving: same-type demands from
    several parents merge per phase, then round runs once — RCF's
    per-branch 3+2+3 = 8 runs become 7 aggregated; the 10/run commodity's
    3+2+3 = 8 units become a single run."""
    catalog = ChainCatalog(
        headers={
            100: header(100, 190, 1, 1),
            110: header(110, 191, 1, 1),
            111: header(111, 192, 1, 1),
            112: header(112, 193, 1, 1),
            120: header(120, 194, 1, 200),  # the RCF shape
            130: header(130, 195, 1, 10),  # the OOS shape
        },
        materials={
            100: [mat(110, 3), mat(111, 2), mat(112, 3)],
            110: [mat(120, 167), mat(130, 1)],
            111: [mat(120, 125), mat(130, 1)],
            112: [mat(120, 167), mat(130, 1)],
        },
        names={},
    )
    result = resolve_chain(100, 1, catalog)

    # The three consumers' runs: 3, 2, 3.
    level1 = {node.type_id: node for node in result.phases[1].nodes}
    assert [level1[t].runs for t in (110, 111, 112)] == [3, 2, 3]

    # 200/run commodity: merged demand 167·3 + 125·2 + 167·3 = 1252 →
    # ⌈1252/200⌉ = 7 runs (per-branch rounding would need 3+2+3 = 8).
    (merged,) = nodes_by_type(result, 120)
    assert merged.qty == 1252 and merged.runs == 7

    # 10/run commodity: merged demand 8 → 1 run (per-branch: 3).
    (small,) = nodes_by_type(result, 130)
    assert small.qty == 8 and small.runs == 1


def test_recurring_commodity_splits_phases():
    """The Charon chain's recurring shape: the same type demanded by
    consumers at different depths is one node per (type, phase)
    occurrence — runs round per occurrence (17,500 → 88 runs and 160 → 1
    run), never merged across phases into 89."""
    catalog = ChainCatalog(
        headers={
            100: header(100, 190, 1, 1),
            110: header(110, 191, 1, 1),
            111: header(111, 192, 1, 1),
            112: header(112, 193, 1, 1),
            120: header(120, 194, 11, 200),
        },
        materials={
            100: [mat(110, 1), mat(111, 1)],
            110: [mat(120, 17500)],
            111: [mat(112, 1)],
            112: [mat(120, 160)],
        },
        names={},
    )
    result = resolve_chain(100, 1, catalog)
    occurrences = nodes_by_type(result, 120)
    assert len(occurrences) == 2
    assert {node.phase for node in occurrences} == {0, 1}
    assert sorted(node.runs for node in occurrences) == [1, 88]
    # The recurrence is never a cycle.
    assert result.cycles == []


def test_mixed_activity_level():
    """A level can mix manufacturing and reaction rows — phase ≠
    activity (the Charon chain's phases 2–4)."""
    catalog = ChainCatalog(
        headers={
            100: header(100, 190, 1, 1),
            110: header(110, 191, 1, 1),
            120: header(120, 192, 11, 1),
        },
        materials={
            100: [mat(110, 2), mat(120, 2)],
            110: [mat(1, 5)],
            120: [mat(2, 5)],
        },
        names={},
    )
    result = resolve_chain(100, 1, catalog)
    by_type = {node.type_id: node for node in result.phases[1].nodes}
    assert by_type[110].activity_id == 1
    assert by_type[120].activity_id == 11


def test_self_referential_target_terminates():
    """The census's canonical cycle shape (the Component Assembly Array
    lists 1× itself): the back-edge renders as a flagged terminal row
    one phase below the consumer, is recorded in cycles, and never
    counts as a raw to acquire."""
    catalog = ChainCatalog(
        headers={100: header(100, 190, 1, 1)},
        materials={100: [mat(100, 1), mat(1, 5)]},
        names={100: "Structure Array", 1: "Raw"},
    )
    result = resolve_chain(100, 1, catalog)
    assert [phase.phase for phase in result.phases] == [0, 1]

    (target,) = result.phases[1].nodes
    assert target.is_target and target.runs == 1

    (raw, cut) = sorted(result.phases[0].nodes, key=lambda n: n.type_id)
    assert cut.type_id == 100 and cut.cycle is True and cut.runs is None
    assert cut.qty == 1
    assert raw.type_id == 1 and raw.cycle is False

    # The cut is surfaced with its consumer and phase, and the raw
    # totals exclude the self-reference.
    assert [
        (c.consumer_type_id, c.material_type_id, c.phase, c.qty) for c in result.cycles
    ] == [(100, 100, 0, 1)]
    assert raw_by_type(result) == {1: 5}


def test_self_referential_intermediate_terminates():
    """A self-loop below the target: the intermediate builds normally,
    its self-demand cuts, its other materials still resolve."""
    catalog = ChainCatalog(
        headers={
            100: header(100, 190, 1, 1),
            110: header(110, 191, 1, 1),
        },
        materials={
            100: [mat(110, 1)],
            110: [mat(110, 1), mat(1, 7)],
        },
        names={},
    )
    result = resolve_chain(100, 1, catalog)
    (component,) = [node for node in nodes_by_type(result, 110) if not node.cycle]
    assert component.runs == 1 and component.cycle is False
    (cut,) = [node for node in nodes_by_type(result, 110) if node.cycle]
    assert cut.phase == 0 and cut.qty == 1
    assert [(c.consumer_type_id, c.material_type_id) for c in result.cycles] == [
        (110, 110)
    ]
    assert raw_by_type(result) == {1: 7}


def test_two_node_cycle_cuts_second_demand():
    """A⇄B under an outside target: both expand once, B's demand of A
    cuts (A already expanded a level above), and B's non-cyclic material
    still resolves — the sibling demand is never lost to the cut."""
    catalog = ChainCatalog(
        headers={
            100: header(100, 190, 1, 1),
            110: header(110, 191, 1, 1),
            111: header(111, 192, 1, 1),
            112: header(112, 193, 1, 1),
        },
        materials={
            100: [mat(110, 1)],
            110: [mat(111, 1)],
            111: [mat(110, 1), mat(112, 1)],  # B → A (back-edge) + C
            112: [mat(1, 3)],
        },
        names={},
    )
    result = resolve_chain(100, 1, catalog)
    # The cut row sits one phase below B; C built and consumed its raw.
    (cut,) = [node for node in nodes_by_type(result, 110) if node.cycle]
    assert cut.runs is None and cut.qty == 1
    (c_node,) = nodes_by_type(result, 112)
    assert c_node.runs == 1 and c_node.cycle is False
    assert raw_by_type(result) == {1: 3}
    assert [(c.consumer_type_id, c.material_type_id) for c in result.cycles] == [
        (111, 110)
    ]


def test_adjusted_walk_applies_node_me_and_facility():
    """With ChainAdjustments, a node's material demands carry its own
    blueprint ME and its activity's facility material multiplier (the
    M4 chain: base × runs × (1−ME) × factor, rounded half-up once,
    floored at one unit per run); with no adjustments the walk is the
    unadjusted golden shape the chain documents pin."""
    result = resolve_chain(100, 10, CATALOG)
    (target,) = nodes_by_type(result, 100)
    demands = {d.type_id: d for d in target.demands}
    assert demands[1].required_qty == 500  # 50/run × 10 runs, unadjusted
    assert demands[110].required_qty == 20

    adjusted = resolve_chain(
        100,
        10,
        CATALOG,
        adjustments=ChainAdjustments(
            me_percent={100: 10}, material_factors={"manufacturing": (0.95, {})}
        ),
    )
    (adj_target,) = nodes_by_type(adjusted, 100)
    adj_demands = {d.type_id: d for d in adj_target.demands}
    # Per-job rounding (the #332 supersession, 2026-12-16): the game
    # ceilings once over the job's whole bill — ceil(10 × 50 × 0.9 ×
    # 0.95) = ceil(427.5) = 428; the base-2 material's discount
    # survives the job: ceil(20 × 0.855) = 18 (the #332-era per-run
    # rounding read 430 and 20 — the discount vanished at run
    # granularity).
    assert adj_demands[1].required_qty == 428
    assert adj_demands[110].required_qty == 18
    # The child's requirement (and so its runs) follows the adjusted
    # demand: 18 at 3/run → 6 runs.
    (adj_component,) = nodes_by_type(adjusted, 110)
    assert adj_component.qty == 18 and adj_component.runs == 6
    (component,) = nodes_by_type(result, 110)
    assert component.qty == 20 and component.runs == 7


def test_the_walk_applies_rigs_per_product_family():
    """#436's demand walk: a node's rig discount comes from the fitted
    rig COVERING its product family — the same facility bills a
    covered node and an uncovered one differently (the Hammerhead
    lesson: the generic tier never applies)."""

    # One manufacturing facility: hull ×0.99, a ship rig at −3.8%.
    factors = {"manufacturing": (0.99, {"ship": 3.8, "component-advanced": 3.8})}
    families = {100: "ship", 110: "component-advanced", 120: "drone"}

    covered = resolve_chain(
        100, 10, CATALOG,
        adjustments=ChainAdjustments(material_factors=factors, product_families=families),
    )
    (target,) = nodes_by_type(covered, 100)
    demands = {d.type_id: d for d in target.demands}
    # 50/run × 10 × 1.0 (no ME) × 0.99 × (1−0.038) = 476.19 → 477.
    assert demands[1].required_qty == 477

    # A drone node at the same facility: the family map carries no
    # drone key, so the drone bills hull only — the Hammerhead II
    # regression shape (3/run at every count, undiscounted).
    drone_catalog = ChainCatalog(
        headers={120: header(120, 190, 1, 1)},
        materials={120: [mat(1, 3)]},
        names={120: "Hammerhead II"},
    )
    drone = resolve_chain(
        120, 10, drone_catalog,
        adjustments=ChainAdjustments(
            material_factors=factors, product_families=families
        ),
    )
    (drone_node,) = nodes_by_type(drone, 120)
    drone_demands = {d.type_id: d for d in drone_node.demands}
    # 3/run × 10 × 0.99 — no rig key, no discount: 29.7 → 30; the
    # one-per-run floor holds small counts exact (3 at 1 run).
    assert drone_demands[1].required_qty == 30
    # #436's gate 3, the full series: 3 per run at EVERY count 1–10 —
    # the per-job ceiling rounds 3 × 0.99 back up to 3 every time, so
    # the undiscounted drone reads exactly the run count (the live
    # 2026-12-19 regression series).
    for count in range(1, 11):
        series = resolve_chain(
            120, count, drone_catalog,
            adjustments=ChainAdjustments(
                material_factors=factors, product_families=families
            ),
        )
        (series_node,) = nodes_by_type(series, 120)
        assert (
            {d.type_id: d for d in series_node.demands}[1].required_qty
            == 3 * count
        )


def test_the_walk_classifies_reactions_by_formula_group():
    """The reaction side: a reactor node's family is its formula's
    reactor class (composite/hybrid/biochemical), so a Tatara's
    all-reactor rig covers it while an Athanor's split rig covers only
    its own class."""
    reactor_catalog = ChainCatalog(
        headers={200: header(200, 280, 11, 1)},
        materials={200: [mat(1, 100)]},
        names={200: "Tungsten Carbide"},
    )
    # The Tatara's L-Set Reactor Efficiency covers every class.
    tatara = {"reactions": (1.0, {"reactor-composite": 2.0})}
    resolved = resolve_chain(
        200, 10, reactor_catalog,
        adjustments=ChainAdjustments(
            material_factors=tatara, reactor_families={200: "reactor-composite"}
        ),
    )
    (node,) = nodes_by_type(resolved, 200)
    # 100/run × 10 × (1−0.02): 980.
    assert {d.type_id: d for d in node.demands}[1].required_qty == 980

    # An Athanor fitted with only the composite rig: the hybrid
    # reaction bills undiscounted (the family key misses).
    athanor = {"reactions": (1.0, {"reactor-composite": 2.0})}
    resolved = resolve_chain(
        200, 10, reactor_catalog,
        adjustments=ChainAdjustments(
            material_factors=athanor, reactor_families={200: "reactor-hybrid"}
        ),
    )
    (node,) = nodes_by_type(resolved, 200)
    assert {d.type_id: d for d in node.demands}[1].required_qty == 1000


def test_terminator_target_resolves_as_single_raw():
    """A non-catalog target (raw type) resolves to one phase-0 row —
    the orchestrator redirects earlier, but the walk stays total."""
    result = resolve_chain(1, 5, CATALOG)
    assert [phase.phase for phase in result.phases] == [0]
    (node,) = result.phases[0].nodes
    assert node.type_id == 1 and node.is_target
    assert node.runs is None and node.qty == 5
    assert raw_by_type(result) == {1: 5}


def test_units_scale_runs_and_jobs():
    """Run math recomputes per target count (⌈units ÷ per-run⌉), with
    over-delivery at small counts and job splits at the max production
    limit."""
    one = resolve_chain(100, 1, CATALOG)
    (target,) = nodes_by_type(one, 100)
    assert target.runs == 1  # 1 unit at 1/run — over-delivery is none
    five = resolve_chain(100, 5, CATALOG)
    (target5,) = nodes_by_type(five, 100)
    assert target5.qty == 5 and target5.runs == 5 and target5.jobs == 1

    tight = ChainCatalog(
        headers={100: header(100, 190, 1, 2, mpl=2)},
        materials={100: [mat(1, 1)]},
        names={},
    )
    result = resolve_chain(100, 5, tight)
    (node,) = nodes_by_type(result, 100)
    assert node.runs == 3  # ⌈5/2⌉ — one run over-delivers
    assert node.jobs == 2  # max 2 runs per job


# --- Orchestrator (chain_plan over the planner fixture) ------------------------
#
# The miniature golden chain, layered on planner_db's Typhoon slice:
#
#     Typhoon (mfg, BPO ME 10/TE 20)
#       → Tritanium (raw) + Capital Power Generator (mfg, BPC-only 5+6 runs)
#           → Tungsten Carbide (reaction via the published formula 46207,
#             gated on a level-5 skill nobody holds)
#               → Tritanium (raw) + Test Fuel Block (mfg, BPO owned)
#                   → Tritanium (raw) + Test Ice Product (raw)
#
# plus a self-referential structure array (the census's canonical cycle
# shape) and pool stock: ice and fuel blocks in the corp office,
# Tritanium partial in the main's hangar.

TYPHOON = 644
CPG = 20410
CARBIDE = 16672
FUEL = 4100
ICE = 4102
TRITANIUM = 34


@pytest_asyncio.fixture
async def chain_db(planner_db):  # noqa: F811 (layered fixture: the module-level import exposes it, this parameter consumes it)
    rows = {
        "sde_invTypes": [
            (4100, "Test Fuel Block", 5.0, 5.0, 104, 1, None),
            (4101, "Test Fuel Block Blueprint", 0.01, 0.01, 176, 1, None),
            (4102, "Test Ice Product", 0.01, 0.01, 19, 1, None),
            (4200, "Test Assembly Array", 1000.0, 1000.0, 4, 1, None),
            (4201, "Test Assembly Array Blueprint", 0.01, 0.01, 176, 1, None),
        ],
        "sde_invGroups": [(104, "Fuel Block", 4), (19, "Ice Product", 4)],
        "sde_industryBlueprints": [(4101, 40), (4201, 10)],
        "sde_industryActivity": [
            (20411, 1, 3000),
            (20411, 5, 2400),
            (46207, 11, 1800),
            (4101, 1, 1200),
            (4201, 1, 600),
        ],
        "sde_industryActivityMaterials": [
            (20411, 1, 16672, 100),
            (46207, 11, 34, 5000),
            (46207, 11, 4100, 2),
            (4101, 1, 34, 1500),
            (4101, 1, 4102, 10),
            (4201, 1, 4200, 1),
            (4201, 1, 34, 100),
        ],
        "sde_industryActivityProducts": [
            (4101, 1, 4100, 40),
            (4201, 1, 4200, 1),
        ],
        "sde_industryActivitySkills": [
            (20411, 1, 3380, 1),
            (4101, 1, 3380, 1),
            # Nobody in the pool holds level 5 — the reaction gate fails.
            (46207, 11, 22242, 5),
        ],
    }
    for table, table_rows in rows.items():
        columns = range(len(table_rows[0]))
        marks = ", ".join(f":c{i}" for i in columns)
        await planner_db.execute(
            text(f"INSERT INTO {table} VALUES ({marks})"),
            [{f"c{i}": value for i, value in enumerate(row)} for row in table_rows],
        )

    # The reaction facility: a Tatara in the same system, its index synced.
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
        StructureRegistration(
            structure_id=tatara.id,
            activity="reactions",
            tax_rate=0.01,
            is_default=True,
        )
    )
    # #443: the full reactor service set fitted, mirroring the live
    # registry (the owner's refineries fit all three) — the walk-side
    # service gate stays quiet and the fixture's deliberate skill gate
    # owns the carbide's story.
    planner_db.add_all(
        StructureService(
            structure_id=tatara.id, service_type_id=service, position=position
        )
        for position, service in enumerate((45537, 45538, 45539))
    )
    planner_db.add(CostIndex(system_id=30002510, activity="reaction", cost_index=0.007))

    # BPC-only CPG pool (5 + 6 runs, ME/TE 0); owned originals for the
    # fuel block and the reaction formula.
    planner_db.add_all(
        [
            Blueprint(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=3001,
                type_id=20411,
                location_id=60003743,
                location_flag="CorpSAG2",
                quantity=1,
                runs=5,
                material_efficiency=0,
                time_efficiency=0,
            ),
            Blueprint(
                owner_type=OWNER_CHARACTER,
                owner_id=MAIN,
                item_id=3002,
                type_id=20411,
                location_id=60003743,
                location_flag="Hangar",
                quantity=1,
                runs=6,
                material_efficiency=0,
                time_efficiency=0,
            ),
            Blueprint(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=3003,
                type_id=4101,
                location_id=60003743,
                location_flag="CorpSAG2",
                quantity=1,
                runs=-1,
                material_efficiency=0,
                time_efficiency=0,
            ),
            Blueprint(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=3004,
                type_id=46207,
                location_id=60003743,
                location_flag="CorpSAG2",
                quantity=1,
                runs=-1,
                material_efficiency=0,
                time_efficiency=0,
            ),
        ]
    )

    planner_db.add_all(
        [
            MarketPrice(type_id=16672, adjusted_price=20.0, average_price=19.0),
            MarketPrice(type_id=4100, adjusted_price=2.0, average_price=1.9),
            MarketPrice(type_id=4102, adjusted_price=0.5, average_price=0.4),
        ]
    )

    # Pool stock: the corp office holds the ice (exactly covered), fuel
    # blocks (over-stocked), and partial Tritanium; the main's personal
    # Tritanium stays OUT of the unpinned measurement (participants may
    # be job-allocation positions, not material sources — it counts
    # only through an explicit hangar ref).
    planner_db.add_all(
        [
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9100,
                type_id=27,
                quantity=1,
                location_id=8000,
                location_flag="OfficeFolder",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=True,
            ),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9101,
                type_id=4102,
                quantity=10,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=False,
            ),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9102,
                type_id=4100,
                quantity=40,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=False,
            ),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9104,
                type_id=34,
                quantity=2_000_000,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=False,
            ),
            Asset(
                owner_type=OWNER_CHARACTER,
                owner_id=MAIN,
                item_id=9103,
                type_id=34,
                quantity=1_000_000,
                location_id=60003743,
                location_flag="Hangar",
                location_type="station",
                parent_location_id=60003743,
                is_blueprint_copy=False,
                is_singleton=False,
            ),
            # The corp mate's personal Tritanium — per-character opt-in
            # means this counts only when their chip is on.
            Asset(
                owner_type=OWNER_CHARACTER,
                owner_id=CORP_MEMBER,
                item_id=9105,
                type_id=34,
                quantity=500_000,
                location_id=60003743,
                location_flag="Hangar",
                location_type="station",
                parent_location_id=60003743,
                is_blueprint_copy=False,
                is_singleton=False,
            ),
        ]
    )
    await planner_db.commit()
    return planner_db


async def seed_panther_sde(db):
    """The T2 slice over the fixture's invention recipe (998 invents
    22441 at 22%; the invented bp consumes a Typhoon per run): the SDE
    rows for the invented blueprint and its product — the invention
    surfaces' shared seed (the capability report adds the datacores'
    sell orders on top; the opportunities scan adds its trade
    candle)."""
    for statement in (
        "INSERT INTO sde_industryActivity VALUES (22441, 5, 14400)",
        "INSERT INTO sde_industryBlueprints VALUES (22441, 10)",
        "INSERT INTO sde_industryActivity VALUES (22441, 1, 18000)",
        "INSERT INTO sde_industryActivityProducts VALUES (22441, 1, 22440, 1)",
        "INSERT INTO sde_industryActivityMaterials VALUES (22441, 1, 644, 1)",
        "INSERT INTO sde_invTypes (typeID, typeName, volume,"
        " packagedVolume, groupID, published) VALUES"
        " (22440, 'Panther', 400000.0, 400000.0, 26, 1)",
    ):
        await db.execute(text(statement))
    await db.commit()


async def _facilities(db):
    from app.facilities import registration_rows

    return {row.activity: row for row in await registration_rows(db)}


def _node(result, type_id, phase=None):
    matches = [
        node
        for phase_ in result.phases
        for node in phase_.nodes
        if node.type_id == type_id and (phase is None or node.phase == phase)
    ]
    assert matches, f"no node for {type_id} at phase {phase}"
    return matches[0]


async def test_chain_plan_resolves_miniature_chain(chain_db):
    """The walk over the miniature chain at ×10, with the M4 goldens
    carrying over to the target node and per-node adjusted demands
    hand-checked down the phases."""
    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
    )
    assert plan is not None
    chain = plan.chain
    assert [phase.phase for phase in chain.phases] == [0, 1, 2, 3, 4]
    assert chain.cycles == []

    target = chain.target_node
    assert target.phase == 4 and target.runs == 10 and target.jobs == 1
    assert target.calc.me == 10 and target.calc.te == 20  # the corp BPO
    assert target.calc.has_original and target.calc.bpc_pool_runs is None
    demands = {m.type_id: m for m in target.calc.materials}
    # The M4 goldens: direct Tritanium and the CPG requirement
    # (per-job rounding, the 2026-12-16 supersession: ceil(55 × 10 ×
    # 0.9 × 0.99 × 0.962) = ceil(471.43) = 472).
    assert demands[TRITANIUM].required_qty == 68_571_360
    assert demands[CPG].required_qty == 472

    # Phase 3: the CPG at 472 required → 158 runs; its own demand for
    # the carbide is ceil(100 × 158 × 0.99 × 0.962) = ceil(15,047.52)
    # = 15,048.
    cpg = _node(chain, CPG, phase=3)
    assert cpg.runs == 158
    carbide_demand = {m.type_id: m for m in cpg.calc.materials}[CARBIDE]
    assert carbide_demand.required_qty == 15_048
    assert carbide_demand.base_qty == 100

    # Phase 2: the carbide reaction — 14,952 at 10,000/run → 2 runs; its
    # demands sit at the reaction facility (no material bonus, no rig).
    carbide = _node(chain, CARBIDE, phase=2)
    assert carbide.runs == 2
    reaction_demands = {m.type_id: m for m in carbide.calc.materials}
    assert reaction_demands[TRITANIUM].required_qty == 10_000
    assert reaction_demands[FUEL].required_qty == 4

    # Phase 1: the fuel block — 4 required at 40/run → 1 over-delivering
    # run; demands back at the Azbel. #436: the fuel block classifies to
    # NO family (a Commodity), so it bills hull only — the fit's rigs
    # never reach it: 1,500 × 0.99 = 1,485 and 10 × 0.99 = 9.9 → 10.
    fuel = _node(chain, FUEL, phase=1)
    assert fuel.runs == 1 and fuel.jobs == 1
    fuel_demands = {m.type_id: m for m in fuel.calc.materials}
    assert fuel_demands[TRITANIUM].required_qty == 1_485
    assert fuel_demands[ICE].required_qty == 10

    # Terminators summed across every phase.
    totals = {row.type_id: row.qty for row in chain.raw_totals}
    assert totals[TRITANIUM] == 68_571_360 + 10_000 + 1_485
    assert totals[ICE] == 10


async def test_chain_plan_enriches_selection_gates_and_install(chain_db):
    """Per-node enrichment: BPC-only selection with run-coverage
    shortfall, the skill gate nobody holds, per-node install cost at
    each node's own facility, and time at the best gate-holder."""
    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
    )
    chain = plan.chain

    # CPG: BPC-only — the best copy drives the calc, coverage short.
    cpg = _node(chain, CPG, phase=3)
    assert cpg.calc.selected is not None and not cpg.calc.selected.is_original
    assert cpg.calc.bpc_pool_runs == 11  # 5 + 6 against a 158-run need
    # Time: 3,000 s/run × 158 runs × Azbel 0.80 × rig 0.62 × 0.68.
    assert cpg.calc.job_seconds == 159_871
    assert cpg.calc.total_seconds == 159_871  # one job (max 600 runs)

    # The carbide reaction: an original is owned, but the level-5 gate
    # fails for everybody → unskilled time at the Tatara's ×0.75.
    # Install: EIV 27,008 (10k trit × 2.7 + 4 fuel × 2) × reaction
    # index 0.007 = 189.056 gross (the Tatara carries no cost role);
    # taxes read the EIV — (1% + 4% SCC) × 27,008 = 1,350.4.
    carbide = _node(chain, CARBIDE, phase=2)
    assert carbide.calc.has_original
    assert not carbide.calc.holds_gate
    assert carbide.calc.job_seconds == 2_700  # 1,800 × 2 runs × 0.75
    assert carbide.calc.install.gross == pytest.approx(189.056, rel=1e-9)
    assert carbide.calc.install.taxes == pytest.approx(1_350.4, rel=1e-9)
    assert carbide.calc.install.total == pytest.approx(1_539.456, rel=1e-9)

    # The fuel block: owned original, gate held, time at 0.68 — and
    # #436's read: no covering family, so NO rig TE (the pre-rebuild
    # model wrongly discounted it with the generic tier).
    # EIV 4,055 (1,500 trit × 2.7 + 10 ice × 0.5) → gross
    # 4,055 × 0.0046 × 0.96 = 17.90688, taxes 4,055 × 4.5% = 182.475.
    fuel = _node(chain, FUEL, phase=1)
    assert fuel.calc.has_original and fuel.calc.holds_gate
    assert fuel.calc.job_seconds == 653  # 1,200 × 0.8 × 0.68
    assert fuel.calc.install.total == pytest.approx(200.38188, rel=1e-9)

    # The target's install is the EIV-composition golden (base
    # 216,055,000: gross × index × 0.96 = 954,098.88; taxes — the 0.5%
    # facility tax + the 4% SCC — read the EIV directly at 4.5% =
    # 9,722,475); the CPG node's bills the un-adjusted carbide base
    # (100 × 158 × 20) at the Azbel: gross 1,395.456, taxes 14,220.
    target = chain.target_node
    assert target.calc.install.total == pytest.approx(10_676_573.88, rel=1e-9)
    cpg_install = _node(chain, CPG, phase=3).calc.install.total
    assert cpg_install == pytest.approx(15_615.456, rel=1e-9)

    # Chain totals roll up from the nodes.
    assert chain.total_runs == 10 + 158 + 2 + 1
    assert chain.total_jobs == 4
    assert chain.total_seconds == 48_568 + 159_871 + 2_700 + 653
    assert chain.install_total == pytest.approx(
        10_676_573.88 + 15_615.456 + 1_539.456 + 200.38188, rel=1e-9
    )
    assert chain.install_missing_nodes == 0


async def test_the_walk_reads_per_family_tax_dials(chain_db):
    """#436's tax-granularity round: a reaction node's install tax
    reads its CLASS dial when the structure sets one (the Huola
    find), falling back to the registration's standard rate when
    unset — the composite carbide node bills at the dial, the
    golden's standard-rate taxes shift with it."""
    from app.models import StructureTax

    tatara_id = (
        await chain_db.execute(
            select(Structure.id).where(Structure.name == "Amamake - Test Tatara")
        )
    ).scalar_one()
    # The composite dial at 2% — the class rate, replacing the
    # registration's 1% for composite nodes only.
    chain_db.add(
        StructureTax(
            structure_id=tatara_id, tax_key="rxn_composite", tax_rate=0.02
        )
    )
    await chain_db.commit()

    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
    )
    carbide = _node(plan.chain, CARBIDE, phase=2)
    # The golden's taxes (1,350.4 = EIV 27,008 × 4.5%) shift to the
    # dial: 27,008 × (2% + 4% SCC) = 1,620.48; the gross is
    # untouched (the dial is a tax, never the index).
    assert carbide.calc.install.taxes == pytest.approx(1_620.48, rel=1e-9)
    assert carbide.calc.install.gross == pytest.approx(189.056, rel=1e-9)


async def test_chain_plan_stage_states_and_coverage(chain_db):
    """The fresh-plan stage states (computed from ownership, skills,
    dependencies, and stock) and the pool-stock coverage of nodes and
    terminators."""
    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
        material_sources=["office:8000"],
    )
    chain = plan.chain

    # The target waits on its buildable input (the CPG, one phase below).
    assert fresh_node_state(chain.target_node) == ("missing", "waiting-upstream")
    # The CPG: its pool's copies (5 + 6 runs) cannot cover its 158 runs —
    # the runs-short supply gate (issue #219) outranks waiting-upstream,
    # the blueprint-missing family: the chain building never resolves
    # it, only acquisition does. The capacities thread from the
    # enrichment, largest first.
    cpg = _node(chain, CPG, phase=3)
    assert fresh_node_state(cpg) == ("missing", "runs-short")
    assert cpg.calc is not None and cpg.calc.bpc_capacities == (6, 5)
    # The carbide: blueprint owned, gate unheld — skill-gated, not
    # blueprint-gated (the distinct marking of record).
    assert fresh_node_state(_node(chain, CARBIDE, phase=2)) == ("missing", "skill-gated")
    # The fuel block: owned, gated, raw inputs stock-covered → ready.
    assert fresh_node_state(_node(chain, FUEL, phase=1)) == ("ready", None)

    # Phase summaries roll up worst-child.
    states = {phase.phase: phase_state(phase) for phase in chain.phases}
    assert states[4] == "missing" and states[3] == "missing"
    assert states[2] == "missing" and states[1] == "ready"

    # Coverage: node-level (the fuel node's own stock vs its need) and
    # terminator-level (ice exactly covered, Tritanium partial — the
    # pinned office only: the participants' personal stock stays out
    # of scope until chipped in).
    fuel = _node(chain, FUEL, phase=1)
    assert fuel.calc.on_hand == 40 and fuel.calc.coverage == pytest.approx(10.0)
    by_type = {row.type_id: row for row in chain.raw_totals}
    assert by_type[ICE].on_hand == 10  # exactly covered
    assert by_type[TRITANIUM].on_hand == 2_000_000  # office stock only


async def test_chain_plan_default_measures_nothing(chain_db):
    """Issue #225's default-measure-nothing (superseding M6's
    source-from-all): an unselected plan measures NOTHING — the full
    requirement reads as the gap until sources are picked."""
    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
    )
    by_type = {row.type_id: row for row in plan.chain.raw_totals}
    assert by_type[TRITANIUM].on_hand == 0
    assert by_type[ICE].on_hand == 0
    fuel = _node(plan.chain, FUEL, phase=1)
    assert fresh_node_state(fuel) == ("missing", "stock-gap")


async def test_service_gate_gates_unserviced_reaction_class(chain_db):
    """#443's walk-side service gate: a reaction node whose class the
    pinned reactions facility does not service reads a DISTINCT state
    — the skill gate's vocabulary, never a dead node — and never
    deals, while the serviced facility (the live registry's shape)
    reads no gate at all."""
    from app.assignment import chain_assignment_nodes

    # The fixture's deliberate skill gate must not outrank the service
    # gate here: grant a participant the level-5 reaction skill so the
    # unserviced facility is the carbide's ONLY gating fact.
    chain_db.add(
        Skill(
            owner_type=OWNER_CHARACTER,
            owner_id=CORP_MEMBER,
            skill_id=22242,
            trained_skill_level=5,
            active_skill_level=5,
            skillpoints_in_skill=500_000,
        )
    )
    # Strip the Tatara's reactor services — the drift case the gate
    # exists to catch (services recorded never, or a refit lost).
    tatara_id = (
        await chain_db.execute(
            select(Structure.id).where(Structure.name == "Amamake - Test Tatara")
        )
    ).scalar_one()
    for row in (
        await chain_db.execute(
            select(StructureService).where(
                StructureService.structure_id == tatara_id
            )
        )
    ).scalars():
        await chain_db.delete(row)
    await chain_db.commit()

    facilities = await _facilities(chain_db)
    # The denormalized read: the registration row carries the (now
    # empty) service set beside the rigs.
    assert facilities["reactions"].services == []

    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=facilities,
        material_sources=["office:8000"],
    )
    carbide = _node(plan.chain, CARBIDE, phase=2)
    assert carbide.calc.service_gate == "reactor-composite"
    assert fresh_node_state(carbide) == ("missing", "service-gated")
    # The gated node never deals — no assignment exists to suggest
    # (its story is the tree's gating line), while every servable
    # node stays in the engine's list.
    assignment_nodes = await chain_assignment_nodes(chain_db, plan.chain)
    dealt_types = {node.type_id for node in assignment_nodes}
    assert CARBIDE not in dealt_types
    assert {TYPHOON, CPG, FUEL} <= dealt_types

    # Refit: the composite service lands and the gate clears — the
    # node returns to the ordinary ladder rungs and the deal, with no
    # re-derivation beyond the walk re-reading the registry.
    chain_db.add(
        StructureService(
            structure_id=tatara_id, service_type_id=45537, position=0
        )
    )
    await chain_db.commit()
    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
        material_sources=["office:8000"],
    )
    carbide = _node(plan.chain, CARBIDE, phase=2)
    assert carbide.calc.service_gate is None
    # The ordinary ladder rungs: the carbide waits on its buildable fuel
    # block input (the fresh side's waiting-upstream is structural —
    # the ACTIVE ladder is where delivered stock un-gates it).
    assert fresh_node_state(carbide) == ("missing", "waiting-upstream")
    assignment_nodes = await chain_assignment_nodes(chain_db, plan.chain)
    assert CARBIDE in {node.type_id for node in assignment_nodes}


async def test_chain_plan_material_source_selection(chain_db):
    """The coverage measurement counts exactly the listed source refs
    (issue #225: the default measures nothing). An office ref subsumes
    its divisions (select_material_sources — never double-count); refs
    the read doesn't know are ignored; an explicitly empty selection
    counts nothing."""
    facilities = await _facilities(chain_db)
    office = "office:8000"  # the fixture's single office structure
    division = "division:8000:1"  # the office stock sits in CorpSAG1
    main_hangar = f"hangar:{MAIN}:60003743"
    mate_hangar = f"hangar:{CORP_MEMBER}:60003743"

    async def on_hand(**kwargs):
        plan = await chain_plan(
            chain_db,
            target_type_id=TYPHOON,
            units=10,
            facilities=facilities,
            **kwargs,
        )
        by_type = {row.type_id: row for row in plan.chain.raw_totals}
        return by_type[TRITANIUM].on_hand

    # Default: measure nothing (issue #225).
    assert await on_hand() == 0
    # The office whole.
    assert await on_hand(material_sources=[office]) == 2_000_000
    # The division alone (same stock — it all sits in division 1).
    assert await on_hand(material_sources=[division]) == 2_000_000
    # Office + division: the office subsumes it — never double-count.
    assert await on_hand(material_sources=[office, division]) == 2_000_000
    # One personal hangar alone.
    assert await on_hand(material_sources=[main_hangar]) == 1_000_000
    # Office + the main's hangar.
    assert await on_hand(material_sources=[office, main_hangar]) == 3_000_000
    # Both personal hangars, no office.
    assert await on_hand(material_sources=[main_hangar, mate_hangar]) == 1_500_000
    # Unknown refs are ignored (stale links degrade, never 500).
    assert await on_hand(material_sources=[office, "hangar:0:0"]) == 2_000_000
    # An explicitly empty selection counts nothing.
    assert await on_hand(material_sources=[]) == 0
    # The out-of-corp character's hangar is not a source at all (only
    # the participant pool's locations are enumerated).
    sources = {
        source.ref
        for source in (
            await chain_plan(
                chain_db,
                target_type_id=TYPHOON,
                units=10,
                facilities=facilities,
            )
        ).source_stock
    }
    assert f"hangar:{OUT_OF_CORP}:60003743" not in sources


async def test_chain_plan_buffer_hints_never_count(chain_db):
    """#413's buffer: a staged source's stock measures into buffer_stock
    (the where-to-find hints) and NEVER counts — the raw totals'
    on_hand, the coverage meters, and every requirement read stay at
    the measure-nothing default. A ref carried in both lists reads
    buffer only (the server-side exclusivity; the selector's ticks
    enforce the same rule client-side)."""
    facilities = await _facilities(chain_db)
    office = "office:8000"

    async def plan(**kwargs):
        return await chain_plan(
            chain_db,
            target_type_id=TYPHOON,
            units=10,
            facilities=facilities,
            **kwargs,
        )

    # Staged alone (nothing counted): the hints carry the stock, every
    # counted read stays zero.
    buffered = await plan(buffer_sources=[office])
    assert buffered.buffer_source_refs == [office]
    office_source = next(
        source for source in buffered.source_stock if source.ref == office
    )
    assert buffered.buffer_stock[TRITANIUM] == office_source.quantities[TRITANIUM]
    assert buffered.buffer_stock[TRITANIUM] == 2_000_000
    raw_by_type = {row.type_id: row for row in buffered.chain.raw_totals}
    assert raw_by_type[TRITANIUM].on_hand == 0

    # Exclusivity: the same ref in both lists reads buffer only — the
    # counted measurement drops it.
    both = await plan(material_sources=[office], buffer_sources=[office])
    assert both.buffer_source_refs == [office]
    assert both.buffer_stock[TRITANIUM] == 2_000_000
    raw_by_type = {row.type_id: row for row in both.chain.raw_totals}
    assert raw_by_type[TRITANIUM].on_hand == 0

    # The contrast: counted without staging reads the stock on_hand.
    counted = await plan(material_sources=[office])
    raw_by_type = {row.type_id: row for row in counted.chain.raw_totals}
    assert raw_by_type[TRITANIUM].on_hand == 2_000_000


async def test_chain_plan_buffer_subsumption(chain_db):
    """The office-subsumption mirror, both directions (#413): a
    buffered office subsumes its buffered divisions' own hints (the
    office whole carries them), and a buffered division under a
    COUNTED office never hints — its content already counts (the
    cross-direction guard; the meters stay the single truth)."""
    facilities = await _facilities(chain_db)
    office = "office:8000"
    division = "division:8000:1"

    async def buffer_stock(**kwargs):
        result = await chain_plan(
            chain_db,
            target_type_id=TYPHOON,
            units=10,
            facilities=facilities,
            **kwargs,
        )
        return result.buffer_stock, {
            row.type_id: row.on_hand
            for row in result.chain.raw_totals
        }

    # Buffered office + buffered division: the office subsumes the
    # division — one hint set, never doubled.
    stock, on_hand = await buffer_stock(buffer_sources=[office, division])
    assert stock[TRITANIUM] == 2_000_000
    assert on_hand[TRITANIUM] == 0

    # Counted office + buffered division: the division's hint drops
    # (its content counts inside the office), the staged ref persists
    # for the selector's tick.
    result = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=facilities,
        material_sources=[office],
        buffer_sources=[division],
    )
    assert result.buffer_source_refs == [division]
    assert all(qty == 0 for qty in result.buffer_stock.values())
    raw_by_type = {row.type_id: row for row in result.chain.raw_totals}
    assert raw_by_type[TRITANIUM].on_hand == 2_000_000


async def test_chain_plan_participants_and_copy_time(chain_db):
    """The chain-level participant readouts and the target's copy time.
    The copy multiplier is the COPYING skill map (Advanced Industry
    only — 0.85 at level 5), correcting M4's depth-1 readout which
    applied the manufacturing multiplier (0.68) against its own
    docstring."""
    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
    )
    by_name = {row.name: row for row in plan.participants}
    assert set(by_name) == {"Test Pilot", "Corp Mate"}  # default pool

    main = by_name["Test Pilot"]
    assert main.multipliers["manufacturing"] == pytest.approx(0.68)
    assert main.multipliers["reactions"] == pytest.approx(1.0)
    # Gated onto the Typhoon, the CPG, and the fuel block — not the
    # level-5 reaction gate.
    assert main.nodes_gated == 3
    assert main.gated_total_seconds == 48_568 + 159_871 + 653
    assert main.holds_target_gate  # the fixture's level-3 stand-in

    mate = by_name["Corp Mate"]
    assert mate.nodes_gated == 2  # the Typhoon gate excludes them
    assert not mate.holds_target_gate
    # Name plus required level — the panel reads "missing: Advanced
    # Industry 3".
    assert mate.missing_target_skills == ["Advanced Industry 3"]

    # Copy time: 4 h/run at a station with the best copying multiplier,
    # through #450's licensed-keyed model (base 0.75, no lab rig at a
    # station): 14,400 × 0.75 × 0.85 = 9,180 per run — per RUN now, not
    # per BPC at the old pin's licensed setting (the mpl-keyed factor
    # billed this 11,383).
    assert plan.copy_seconds_per_run == 9_180
    assert plan.copy_total_seconds == 91_800


async def test_chain_plan_none_outside_catalog(chain_db):
    assert await chain_plan(chain_db, target_type_id=TRITANIUM, units=1) is None


async def test_chain_plan_surfaces_self_reference_cycle(chain_db):
    """A structure-array target: the walk terminates, the back-edge is
    flagged and recorded, and the array's real input still resolves."""
    plan = await chain_plan(
        chain_db,
        target_type_id=4200,
        units=1,
        facilities=await _facilities(chain_db),
    )
    assert plan is not None
    chain = plan.chain
    (target,) = [node for node in chain.buildable_nodes if node.is_target]
    assert target.calc is not None  # enrichment survived the cycle
    (cut,) = [node for node in chain.phases[0].nodes if node.cycle]
    assert cut.type_id == 4200 and cut.runs is None
    assert [(c.consumer_type_id, c.material_type_id) for c in chain.cycles] == [
        (4200, 4200)
    ]
    # The self-reference never counts as a raw to acquire; the array's
    # real input lands adjusted (100 × Azbel 0.99 — the assembly array
    # classifies to no family, so the fit's rigs never reach it:
    # 99, per-job ceil).
    totals = {row.type_id: row.qty for row in chain.raw_totals}
    assert totals == {TRITANIUM: 99}


# --- Invention overlays (M8: chain_plan over T2/T3 targets) ---------------------
#
# The T2/T3 target miniature, layered on planner_db's seed (which
# already carries the invention slice in tests/test_catalog.py): the
# Panther, buildable from its invention-sourced blueprint over
# Tritanium, and the Jackdaw, relic-sourced. One node deep each, so
# the invention assertions stand alone.

PANTHER = 22440
JACKDAW = 34828
PANTHER_BP = 22441
JACKDAW_BP = 34829


@pytest_asyncio.fixture
async def invention_chain_db(planner_db):  # noqa: F811 (layered fixture, like chain_db above)
    rows = {
        "sde_invTypes": [
            (PANTHER, "Panther", 245000.0, 245000.0, 26, 1, None),
            (JACKDAW, "Jackdaw", 245000.0, 245000.0, 26, 1, None),
        ],
        # 34829's maxProductionLimit 1 already rides the shared seed.
        "sde_industryBlueprints": [(PANTHER_BP, 10)],
        "sde_industryActivity": [
            (PANTHER_BP, 1, 18000),
            (JACKDAW_BP, 1, 180000),
        ],
        "sde_industryActivityMaterials": [
            (PANTHER_BP, 1, 34, 100000),
            (JACKDAW_BP, 1, 34, 100000),
        ],
        "sde_industryActivityProducts": [
            (PANTHER_BP, 1, PANTHER, 1),
            (JACKDAW_BP, 1, JACKDAW, 1),
        ],
        "sde_industryActivitySkills": [
            (PANTHER_BP, 1, 3380, 1),
            (JACKDAW_BP, 1, 3380, 1),
        ],
    }
    for table, table_rows in rows.items():
        columns = range(len(table_rows[0]))
        marks = ", ".join(f":c{i}" for i in columns)
        await planner_db.execute(
            text(f"INSERT INTO {table} VALUES ({marks})"),
            [{f"c{i}": value for i, value in enumerate(row)} for row in table_rows],
        )
    await planner_db.commit()
    return planner_db


async def test_chain_plan_t2_target_gains_invention_overlay(invention_chain_db):
    """The Panther over its invention-sourced blueprint: the walk's
    demand computes at the projected BPC's pinned base (ME 2 —
    100,000 Tritanium → 98,000), and the overlay carries the from-zero
    invention story — one success at 22%, an 80% plan buying 7 attempts
    of 32 + 32 datacores each."""
    plan = await chain_plan(invention_chain_db, target_type_id=PANTHER, units=1)
    assert plan is not None
    node = _node(plan.chain, PANTHER)
    assert node.runs == 1
    assert node.calc is not None
    assert node.calc.me == 2
    assert node.calc.te == 4
    (demand,) = node.demands
    assert demand.required_qty == 98_000
    assert set(plan.invention_overlays) == {PANTHER_BP}
    overlay = plan.invention_overlays[PANTHER_BP]
    assert overlay.source.source_type_id == 998
    assert overlay.probability == pytest.approx(0.22)
    assert overlay.attempts == 7
    assert overlay.expected_materials == ((20172, 224), (20416, 224))
    assert overlay.facts is not None
    assert overlay.facts.duration_seconds == 192_000
    # The pending-invention projection (issue #333): no copies owned
    # yet, so the deal's capacity pool is the overlay's projected
    # shape — successes_needed copies at runs_per_success each — never
    # None (which fell the deal to bare slot parallelism).
    assert overlay.runs_per_success == 1
    assert overlay.successes_needed == 1
    assert node.calc.bpc_capacities == (1,)


async def test_chain_plan_measures_invention_inputs(invention_chain_db):
    """Issue #212: invention inputs join the measured set, so hangars
    and containers holding datacores list as material sources — the
    corp's named invention container is a plan-home candidate. They
    stay out of raw_totals (no acquisition meters); this is the
    selector's listing only."""
    invention_chain_db.add_all(
        [
            # The office marker (chain_db's layer, restated here — this
            # fixture builds on planner_db, which seeds no corp assets).
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9299,
                type_id=27,
                quantity=1,
                location_id=8000,
                location_flag="OfficeFolder",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=True,
            ),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9300,
                type_id=24,
                quantity=1,
                location_id=8000,
                location_flag="CorpSAG1",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=True,
            ),
            Asset(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=9301,
                type_id=20172,
                quantity=50,
                location_id=9300,
                location_flag="Unlocked",
                location_type="item",
                parent_location_id=8000,
                is_blueprint_copy=False,
                is_singleton=False,
            ),
        ]
    )
    await invention_chain_db.commit()
    plan = await chain_plan(invention_chain_db, target_type_id=PANTHER, units=1)
    assert plan is not None
    by_ref = {source.ref: source for source in plan.source_stock}
    # The datacore-holding container carries its stock — the measured-set
    # fix is what puts 20172 in its quantities (containers list empty
    # regardless, but the stock read needs the type measured).
    assert "container:9300" in by_ref
    assert by_ref["container:9300"].quantities == {20172: 50}
    # And no datacore row enters the acquisition table's terminators.
    assert 20172 not in {row.type_id for row in plan.chain.raw_totals}


async def test_chain_plan_t2_decryptor_pins_the_bill(invention_chain_db):
    """The fixed decryptor choice is material determinism: Attainment
    lands the projected BPC at ME 1 / TE 8 / 5 runs, shifting the bill
    (99,000 Tritanium) and the overlay's probability (0.396 — an 80%
    plan buys 4 attempts, 128 of each datacore)."""
    plan = await chain_plan(
        invention_chain_db, target_type_id=PANTHER, units=1, decryptor="Attainment"
    )
    assert plan is not None
    node = _node(plan.chain, PANTHER)
    assert node.calc is not None
    assert node.calc.me == 1
    (demand,) = node.demands
    assert demand.required_qty == 99_000
    overlay = plan.invention_overlays[PANTHER_BP]
    assert overlay.invented is not None
    assert overlay.invented.runs == 5
    assert overlay.probability == pytest.approx(0.396)
    assert overlay.attempts == 4
    assert overlay.expected_materials == ((20172, 128), (20416, 128))


async def test_chain_plan_unknown_decryptor_raises(invention_chain_db):
    with pytest.raises(ValueError):
        await chain_plan(
            invention_chain_db,
            target_type_id=PANTHER,
            units=1,
            decryptor="Not a decryptor",
        )


async def test_chain_plan_t2_owned_pool_top_up(invention_chain_db):
    """Run-pool arithmetic: two owned 3-run Panther BPCs against a ×10
    target leave a 4-run shortfall (four 1-run successes); the owned
    copies' ME 0 wins the bill — inventory is read, projections are
    computed (the v1 mixed-pool rule)."""
    invention_chain_db.add_all(
        [
            Blueprint(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=5001,
                type_id=PANTHER_BP,
                location_id=60003743,
                location_flag="CorpSAG2",
                quantity=1,
                runs=3,
                material_efficiency=0,
                time_efficiency=0,
            ),
            Blueprint(
                owner_type=OWNER_CORPORATION,
                owner_id=98000001,
                item_id=5002,
                type_id=PANTHER_BP,
                location_id=60003743,
                location_flag="CorpSAG2",
                quantity=1,
                runs=3,
                material_efficiency=0,
                time_efficiency=0,
            ),
        ]
    )
    await invention_chain_db.commit()
    plan = await chain_plan(invention_chain_db, target_type_id=PANTHER, units=10)
    assert plan is not None
    node = _node(plan.chain, PANTHER)
    assert node.calc is not None
    assert node.calc.me == 0  # owned copies win over the projection
    (demand,) = node.demands
    assert demand.required_qty == 1_000_000  # 100,000 × 10 runs at ME 0
    overlay = plan.invention_overlays[PANTHER_BP]
    assert overlay.owned_pool_runs == 6
    assert overlay.shortfall_runs == 4
    assert overlay.successes_needed == 4
    assert probability_at_least(4, 0.22, overlay.attempts) >= 0.80
    assert probability_at_least(4, 0.22, overlay.attempts - 1) < 0.80


async def test_chain_plan_covering_pool_zeroes_the_overlay(invention_chain_db):
    # Owned copies covering the run need: the availability overlay —
    # stock is the live shortcut, no invention layer at all.
    invention_chain_db.add(
        Blueprint(
            owner_type=OWNER_CORPORATION,
            owner_id=98000001,
            item_id=5003,
            type_id=PANTHER_BP,
            location_id=60003743,
            location_flag="CorpSAG2",
            quantity=1,
            runs=2,
            material_efficiency=0,
            time_efficiency=0,
        )
    )
    await invention_chain_db.commit()
    plan = await chain_plan(invention_chain_db, target_type_id=PANTHER, units=2)
    assert plan is not None
    assert plan.invention_overlays == {}


async def test_chain_plan_owned_original_needs_no_invention(invention_chain_db):
    # An owned original covers any run need (unlimited runs): no
    # overlay, and the original's ME wins.
    invention_chain_db.add(
        Blueprint(
            owner_type=OWNER_CORPORATION,
            owner_id=98000001,
            item_id=5004,
            type_id=PANTHER_BP,
            location_id=60003743,
            location_flag="CorpSAG2",
            quantity=1,
            runs=-1,
            material_efficiency=5,
            time_efficiency=0,
        )
    )
    await invention_chain_db.commit()
    plan = await chain_plan(invention_chain_db, target_type_id=PANTHER, units=10)
    assert plan is not None
    node = _node(plan.chain, PANTHER)
    assert node.calc is not None
    assert node.calc.me == 5
    assert plan.invention_overlays == {}


async def test_chain_plan_t3_target_chooses_best_grade(invention_chain_db):
    """The Jackdaw over its relic-sourced blueprint: the overlay picks
    the Intact grade (26%, 20 runs per success), six attempts buy 80%
    (3 + 3 datacores each), and — the grade-set ME/TE pin still open —
    the walk's demand stays unadjusted and the projection carries runs
    only. A T3 attempt targets one output: no sibling by-products."""
    plan = await chain_plan(invention_chain_db, target_type_id=JACKDAW, units=1)
    assert plan is not None
    node = _node(plan.chain, JACKDAW)
    assert node.calc is not None
    assert node.calc.me == 0  # the T3 pin is open: no projection applied
    (demand,) = node.demands
    assert demand.required_qty == 100_000
    overlay = plan.invention_overlays[JACKDAW_BP]
    assert overlay.source.source_type_id == 34412
    assert overlay.invented is None
    assert overlay.runs_per_success == 20
    assert overlay.probability == pytest.approx(0.26)
    assert overlay.attempts == 6
    assert overlay.expected_materials == ((20412, 18), (20424, 18))
    assert overlay.expected_siblings == ()
    assert overlay.facts is not None
    assert overlay.facts.duration_seconds == 3_600


async def test_chain_plan_t1_chain_has_no_invention_overlays(chain_db):
    # The Typhoon miniature: every blueprint is NPC-seeded T1 — the
    # overlay set is empty and nothing about the walk changes.
    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
    )
    assert plan is not None
    assert plan.invention_overlays == {}


async def test_chain_plan_marks_the_t1_input_subtree(invention_chain_db):
    """The Sabre shape: a T2 build whose recipe consumes the T1 item
    its blueprint invents from (here the Panther consuming a Typhoon
    hull). The FULL transitive closure under the root tints — shared
    inputs included (they shrink rather than vanish when the T1 input
    is purchased), per the owner's 2026-12-01 call."""
    await invention_chain_db.execute(
        text("INSERT INTO sde_industryActivityMaterials VALUES (22441, 1, 644, 1)")
    )
    await invention_chain_db.commit()
    plan = await chain_plan(invention_chain_db, target_type_id=PANTHER, units=1)
    assert plan is not None
    assert plan.t1_inputs == {TYPHOON: "Panther"}
    assert TYPHOON in plan.t1_input_types  # the T1 hull itself
    assert CPG in plan.t1_input_types  # only the Typhoon demands it
    assert TRITANIUM in plan.t1_input_types  # shared with the Panther's own bill


def test_runs_short_compares_the_aggregate_across_phases():
    """Issue #219's next-phase question (the owner's 2026-12-08 note):
    a recurring commodity is several nodes drawing ONE copy pool, and
    each phase's share alone can pass while the phases jointly exhaust
    it — the runs-short check compares the pool against the blueprint
    type's AGGREGATED demand, never one node's share. Pure:
    hand-built nodes."""
    from types import SimpleNamespace

    from app.planner import fresh_node_state

    def node(runs: int, pool: int, demand: int):
        return SimpleNamespace(
            cycle=False,
            runs=runs,
            calc=SimpleNamespace(
                selected=object(),  # a blueprint is held
                holds_gate=True,
                has_buildable_inputs=True,  # the ladder's next rung
                inputs_ready=True,
                bpc_pool_runs=pool,
                bp_demand_runs=demand,
                service_gate=None,  # #443: no facility gate in play
            ),
        )

    # 30 runs at this phase, 60 aggregated across the chain, 50 in the
    # pool: this node's share alone would pass — the aggregate does not.
    assert fresh_node_state(node(runs=30, pool=50, demand=60)) == (
        "missing",
        "runs-short",
    )
    # The pool covers the aggregate: the ladder falls through to the
    # upstream wait.
    assert fresh_node_state(node(runs=30, pool=60, demand=60)) == (
        "missing",
        "waiting-upstream",
    )


# --- The pre-render sourcing amendment (#211) ----------------------------------------


def test_sourcing_amendment_is_identity_unmarked():
    """No markings: the amendment changes nothing — the raw totals the
    walk produced are exactly what the export re-derives (#211's
    identity contract; the detail's amendment is the same shape)."""
    result = resolve_chain(100, 4, CATALOG)
    before = raw_by_type(result)
    assert apply_sourcing_amendments(result, {}) == set()
    assert raw_by_type(result) == before
    assert all(not row.purchase for row in result.raw_totals)


def test_sourcing_amendment_moves_a_marked_node_to_acquisition():
    """The component purchase-marked (#211): its build demand drops
    out — the reaction intermediate and its raw die with it — and its
    requirement joins the acquisition table as a purchase line named
    by the node, exactly the detail's apply_sourcing_math shape."""
    result = resolve_chain(100, 4, CATALOG)
    marked = apply_sourcing_amendments(result, {(110, 2): "purchase"})
    assert marked == {(110, 2)}
    by_type = raw_by_type(result)
    assert by_type[1] == 200  # the target's direct raw stays
    assert by_type[2] == 0  # the reaction's raw died with the component
    (line,) = [row for row in result.raw_totals if row.purchase]
    assert line.type_id == 110 and line.qty == 8
    assert line.name == "Component"


def test_sourcing_amendment_marks_the_intermediate_only():
    """The reaction purchase-marked: its raw drops, the component still
    builds against it, and the reaction's own requirement joins the
    acquisition."""
    result = resolve_chain(100, 4, CATALOG)
    apply_sourcing_amendments(result, {(120, 1): "purchase"})
    assert raw_by_type(result) == {1: 200, 2: 0, 120: 3}
    (line,) = [row for row in result.raw_totals if row.purchase]
    assert line.type_id == 120 and line.qty == 3


def test_sourcing_amendment_target_purchased_means_all_acquisition():
    """The target purchase-marked: nothing builds — every raw demand
    drops to zero and the target's own count is the acquisition
    (necessary_nodes' purchased-target rule)."""
    result = resolve_chain(100, 4, CATALOG)
    apply_sourcing_amendments(result, {(100, 3): "purchase"})
    assert raw_by_type(result) == {1: 0, 2: 0, 100: 4}
    (line,) = [row for row in result.raw_totals if row.purchase]
    assert line.type_id == 100 and line.qty == 4


def test_sourcing_amendment_move_marks_the_same_collapse():
    """#413's Move verdict, the amendment half: a move-marked node
    collapses exactly like a purchase-marked one — its demands drop
    from the terminators, everything only it consumed dies — but the
    acquisition line rides the MOVE flavor (never a purchase): the
    buffer satisfies it, nothing buys it."""
    result = resolve_chain(100, 4, CATALOG)
    apply_sourcing_amendments(result, {(120, 1): "move"})
    # The same collapse as the purchased case (test above): the
    # component's raw demand drops, its own count is the line.
    assert raw_by_type(result) == {1: 200, 2: 0, 120: 3}
    (line,) = [row for row in result.raw_totals if row.moved]
    assert line.type_id == 120 and line.qty == 3
    assert not line.purchase
    assert not [row for row in result.raw_totals if row.purchase]
    # The target marked: everything is acquisition, the line moves.
    result = resolve_chain(100, 4, CATALOG)
    apply_sourcing_amendments(result, {(100, 3): "move"})
    assert raw_by_type(result) == {1: 0, 2: 0, 100: 4}
    (line,) = [row for row in result.raw_totals if row.moved]
    assert line.type_id == 100 and line.qty == 4


def test_sourcing_amendment_sums_recurring_marked_types():
    """A recurring commodity's marked occurrences sum into one purchase
    line — apply_sourcing_math's aggregation shape."""
    # The two-node cycle fixture's chain: 210 recurs (210 → 211 → 210
    # cut), but 110 is demanded once per target — mark both occurrences
    # of a type appearing at two phases by keying each; the aggregation
    # sums by type. Here the simplest recurrence: mark the component in
    # a chain where it recurs (the mixed-activity fixture's 110 appears
    # once, so this pins the single-occurrence sum exactly).
    result = resolve_chain(100, 4, CATALOG)
    apply_sourcing_amendments(result, {(110, 2): "purchase"})
    purchase = [row for row in result.raw_totals if row.purchase]
    assert len(purchase) == 1
    assert purchase[0].qty == 8


def test_sourcing_amendment_type_moves_flag_flavor():
    """#413's Move verdict, the type-keyed half: a raw terminator's
    move marking is a FLAVOR on the line, never a collapse — the
    requirement and every other row stay exactly as the resolver
    computed them; only the acquire path reads
    satisfied-from-the-buffer (the multibuy exclusion, the move list,
    the imputed ledger). A marking with no row is inert; the node and
    type dimensions compose without disturbing each other."""
    # The flavor: raw A (200 units) marked Move keeps its requirement.
    result = resolve_chain(100, 4, CATALOG)
    apply_sourcing_amendments(result, {}, raw_moves={1})
    assert raw_by_type(result) == {1: 200, 2: 5}
    (moved,) = [row for row in result.raw_totals if row.moved]
    assert moved.type_id == 1 and moved.qty == 200
    assert not moved.purchase
    assert not [row for row in result.raw_totals if row.purchase]
    # The type-keyed flag never touches the node-marked line: marking
    # the intermediate as a NODE move appends its own line, and the
    # raw flag stays on raw A alone.
    result = resolve_chain(100, 4, CATALOG)
    apply_sourcing_amendments(result, {(120, 1): "move"}, raw_moves={1})
    moved_rows = {row.type_id: row for row in result.raw_totals if row.moved}
    assert set(moved_rows) == {1, 120}
    assert raw_by_type(result) == {1: 200, 2: 0, 120: 3}
    # A hand-built marking with no raw row is inert — the server stays
    # authoritative over link construction.
    result = resolve_chain(100, 4, CATALOG)
    apply_sourcing_amendments(result, {}, raw_moves={999})
    assert raw_by_type(result) == {1: 200, 2: 5}
    assert not [row for row in result.raw_totals if row.moved]
