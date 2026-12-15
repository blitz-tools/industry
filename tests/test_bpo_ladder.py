"""BPO obtainment ladder tests (M12 slice 4): the closed-form
recommendation engine graduated from reference/timeline_model.py —
minimum useful BPOs, the target-count trigger, the slot-saturation
ceiling, days-saved per rung, and the priority tiers. Pure tests pin
the math against a hand-computed three-level chain (target mfg →
component mfg → reaction, the AIPS shape: a copy queue overflowing the
reaction-created dead zone); the orchestrator suite runs
bpo_ladder_for_target over the planner fixture's Typhoon, and the
count default reads the target's last exported plan.

Hand-computed schedule for the fixture chain at ×30 (pool 10 slots,
1 reaction concurrency, multiplier 1.0): reaction phase ends 0.833d;
the component's copy queue 3.333d overflows it (queue rate 0.1111
d/unit vs input-ready rate 0.0278 — min useful 4); the target's own
2.5d queue fits its 3.375d input line (min useful 1, all N)."""

import pytest

from app.bpo_ladder import (
    PRIORITY_HIGH,
    PRIORITY_LOW,
    PRIORITY_MEDIUM,
    BpoLadder,
    LadderRung,
    _prioritize,
    bpo_ladder,
    bpo_ladder_for_target,
    default_target_count,
    ladder_summary,
)
from app.planner import ChainCatalog, resolve_chain
from tests.test_planner_plan import (  # noqa: F401  (fixture)
    planner_db,
)


def header(type_id, bp, activity, per_run, *, mpl=None, duration=None,
           copy=None):
    from app.industry import RecipeHeader

    return RecipeHeader(
        type_id=type_id,
        blueprint_type_id=bp,
        blueprint_name=f"BP {bp}",
        activity_id=activity,
        products_per_run=per_run,
        max_production_limit=mpl,
        duration_seconds=duration,
        copy_duration_seconds=copy,
    )


def mat(type_id, qty):
    from app.industry import ChainMaterial

    return ChainMaterial(type_id=type_id, quantity_per_run=qty)


# The AIPS shape: a manufacturing component whose copy queue overflows
# the dead zone its reaction inputs create, under a target whose own
# queue fits — plus a flat lead-only stand-alone target.
CATALOG = ChainCatalog(
    headers={
        500: header(500, 590, 1, 1, mpl=10, duration=3600, copy=7200),
        510: header(510, 591, 1, 3, mpl=200, duration=1800, copy=14400),
        520: header(520, 592, 11, 10, mpl=1000, duration=36000),
        530: header(530, 593, 1, 1, mpl=10, duration=3600, copy=14400),
    },
    materials={
        500: [mat(510, 2), mat(1, 50)],
        510: [mat(520, 1), mat(2, 5)],
        520: [mat(3, 5)],
        530: [mat(4, 3)],
    },
    names={
        500: "Target", 510: "Component", 520: "Intermediate",
        530: "Solo", 590: "Target Blueprint", 591: "Component Blueprint",
        592: "Intermediate Formula", 593: "Solo Blueprint",
    },
)


def ladder_for(target, units, *, owned=None, costs=None):
    chain = resolve_chain(target, units, CATALOG)
    chain_double = resolve_chain(target, units * 2, CATALOG)
    return bpo_ladder(
        chain,
        chain_double,
        CATALOG,
        owned_originals=owned or {},
        pool_slots=10,
        rxn_concurrency=1,
        mfg_multiplier=1.0,
        unit_costs=costs or {},
    )


def rung_for(ladder, blueprint_type_id):
    return next(
        rung
        for rung in ladder.rungs
        if rung.blueprint_type_id == blueprint_type_id
    )


def test_overflowing_queue_rung():
    """The component's copy queue overflows its input dead zone: min
    useful 4, one BPO serves no count (the trigger reads ~0), the
    ceiling is the slot-saturation count, and one more BPO buys back
    the overflow at the chosen count."""
    ladder = ladder_for(500, 30, owned={591: 1},
                        costs={591: 100.0, 590: 50.0})
    assert ladder.units == 30
    assert ladder.chain_end_days == pytest.approx(3.5, abs=1e-3)
    component = rung_for(ladder, 591)
    assert component.min_useful == 4
    assert component.to_acquire == 3
    # The rate fit reads ~0 (overflow at every count), floored at 1 —
    # the largest count demanding a single run (3/run yield, 2/unit
    # demand): one BPO is trivially all that's useful there.
    assert component.one_bpo_max_units == pytest.approx(1.0, abs=1e-6)
    assert component.slot_ceiling == 80  # ceil(10 slots × 4h ÷ 0.5h)
    assert component.days_saved == pytest.approx(0.875, abs=1e-3)
    assert component.unit_cost == 100.0
    # The only valuable rung tops its own tier.
    assert component.priority == PRIORITY_HIGH


def test_un_gating_exposes_the_next_queue():
    """The ladder's headline behavior (TYPHOON-CHAIN's rung table): with
    the component held at its minimum useful count, its copy no longer
    gates the chain — the TARGET's own queue becomes the next gate, and
    the component's extra BPO buys nothing."""
    ladder = ladder_for(500, 30, owned={590: 1, 591: 4})
    component = rung_for(ladder, 591)
    assert component.to_acquire == 0  # held at its minimum useful count
    assert component.days_saved == 0.0
    target = rung_for(ladder, 590)
    # The target's 2.5d queue now overflows the 0.875d input line the
    # fixed component leaves: min useful 3, one more BPO buys the
    # overflow back.
    assert target.min_useful == 3
    assert target.to_acquire == 2
    assert target.one_bpo_max_units == pytest.approx(1.0, abs=1e-6)
    assert target.slot_ceiling == 20  # ceil(10 slots × 2h ÷ 1h)
    assert target.days_saved == pytest.approx(1.25, abs=1e-3)


def test_fitting_queue_rung():
    """Against the 1-BPO baseline the target's own queue fits its input
    line: one BPO serves every count, zero days saved."""
    ladder = ladder_for(500, 30, owned={590: 1, 591: 1})
    target = rung_for(ladder, 590)
    assert target.min_useful == 1
    assert target.one_bpo_max_units is None  # all N
    assert target.days_saved == 0.0


def test_reactions_never_rung():
    """The reaction formula has no copy activity — it never appears as a
    rung (formulas are bought as originals, never copied)."""
    ladder = ladder_for(500, 30)
    assert {rung.blueprint_type_id for rung in ladder.rungs} == {590, 591}


def test_count_one_never_claims_parallelism():
    """The count-1 degenerate case (the 2026-12-03 review directions):
    a single copy run never splits across BPOs, and the input line sits
    SATURATED on the reaction's job-lock (rate 0, fixed positive — the
    shape that crashed the Sabre report). Every rung reads its floor —
    min useful 1, nothing to acquire beyond it, zero days saved — never
    a claim that a second BPO speeds a one-off."""
    ladder = ladder_for(500, 1, owned={590: 1, 591: 1})
    assert ladder.units == 1
    for rung in ladder.rungs:
        assert rung.min_useful == 1
        assert rung.to_acquire == 0
        assert rung.days_saved == 0.0
        # The trigger floors at the single-run count, never below it.
        assert rung.one_bpo_max_units >= 1.0


def test_scale_invariance():
    """Min useful, the trigger, and the ceiling are per-unit rates —
    identical at ×30 and ×60. Days-saved is NOT invariant (it scales
    with the count): the doubling check only asserts it stays
    positive."""
    small = rung_for(ladder_for(500, 30, owned={591: 1}), 591)
    large = rung_for(ladder_for(500, 60, owned={591: 1}), 591)
    assert large.min_useful == small.min_useful == 4
    assert large.one_bpo_max_units == pytest.approx(
        small.one_bpo_max_units, abs=1e-6
    )
    assert large.slot_ceiling == small.slot_ceiling
    assert large.days_saved > 0


def test_lead_only_rung():
    """The flat target's blueprint sits at the deepest buildable phase —
    no input dead zone (lead only): min useful renders None and the
    rung's days-saved is the copy lead it shaves off the chain end."""
    ladder = ladder_for(530, 30)
    solo = rung_for(ladder, 593)
    assert solo.min_useful is None
    assert solo.one_bpo_max_units is None
    assert solo.owned_originals == 0
    assert solo.to_acquire == 1
    assert solo.slot_ceiling == 40  # ceil(10 slots × 4h ÷ 1h)
    assert solo.days_saved == pytest.approx(2.5, abs=1e-3)


def test_unpriced_rung_stays_low():
    """A rung with no sell order and no basePrice carries no cost and
    cannot rank on value — low priority whatever its days saved."""
    ladder = ladder_for(530, 30, costs={593: None})
    assert rung_for(ladder, 593).unit_cost is None
    assert rung_for(ladder, 593).priority == PRIORITY_LOW


def test_priority_thirds():
    """The value ranking (days-saved per cost) tiers in thirds."""
    def rung(name, days, cost):
        return LadderRung(
            blueprint_type_id=0, name=name, owned_originals=0,
            min_useful=1, to_acquire=1, one_bpo_max_units=None,
            slot_ceiling=1, days_saved=days, unit_cost=cost,
        )

    rungs = [
        rung("Cheap big save", 10.0, 100.0),   # 0.1 d/Ƶ — high
        rung("Mid", 5.0, 100.0),               # 0.05 — medium
        rung("Dear small save", 1.0, 100.0),   # 0.01 — low
        rung("No price", 9.0, None),           # cannot rank — low
        rung("No save", 0.0, 100.0),           # cannot rank — low
    ]
    priorities = {r.name: r.priority for r in _prioritize(rungs)}
    assert priorities["Cheap big save"] == PRIORITY_HIGH
    assert priorities["Mid"] == PRIORITY_MEDIUM
    assert priorities["Dear small save"] == PRIORITY_LOW
    assert priorities["No price"] == PRIORITY_LOW
    assert priorities["No save"] == PRIORITY_LOW


# --- The orchestrator (planner fixture) ------------------------------------------


async def test_ladder_for_target_typhoon(planner_db):  # noqa: F811 (fixture)
    """The fixture Typhoon at ×10: the corp holds the Typhoon BPO
    original (nothing to acquire), the rung is lead-only (the fixture's
    CPG node carries no durations — its input line reads zero), and the
    cost basis reads the synced sell order before the basePrice
    fallback."""
    from datetime import datetime

    from app.models import MarketOrder

    planner_db.add(
        MarketOrder(order_id=1, type_id=998, is_buy_order=False,
                    price=1_050_000_000.0, volume_total=1,
                    volume_remain=1, min_volume=1, range="station",
                    location_id=60003743, region_id=10000002,
                    duration=90, issued=datetime(2026, 12, 1))
    )
    await planner_db.commit()

    ladder = await bpo_ladder_for_target(planner_db, 644, count=10)
    assert ladder is not None
    assert ladder.target_name == "Typhoon"
    assert ladder.units == 10
    (rung,) = ladder.rungs
    assert rung.blueprint_type_id == 998
    assert rung.owned_originals == 1
    assert rung.to_acquire == 0
    assert rung.min_useful is None  # lead-only in the fixture
    # 40h of copying at 10 runs ÷ 2 BPOs vs 1: the halved lead.
    assert rung.days_saved == pytest.approx(20 / 24, abs=1e-3)
    # The synced sell order wins over the 975M basePrice.
    assert rung.unit_cost == 1_050_000_000.0


async def test_ladder_cost_falls_back_to_base_price(planner_db):  # noqa: F811
    """No synced book for the type: the SDE mirror's basePrice is the
    cost."""
    ladder = await bpo_ladder_for_target(planner_db, 644, count=10)
    (rung,) = ladder.rungs
    assert rung.unit_cost == 975_000_000.0


async def test_ladder_never_rungs_invented_blueprints(planner_db):  # noqa: F811
    """A blueprint whose recorded acquisition path is INVENTION never
    rungs, however copyable it is — its BPO book, where it exists, is
    collector pricing (the live Sabre BPO read 50B Ƶ from a real sell
    order; the 2026-12-03 review catch). The fixture's Panther recipe:
    the Typhoon BPC invents 22441."""
    from sqlalchemy import text

    # Make the invented blueprint copyable — without the exclusion it
    # would rung.
    await planner_db.execute(
        text("INSERT INTO sde_industryActivity VALUES (22441, 5, 14400)")
    )
    await planner_db.execute(
        text("INSERT INTO sde_industryBlueprints VALUES (22441, 10)")
    )
    await planner_db.execute(
        text("INSERT INTO sde_industryActivity VALUES (22441, 1, 18000)")
    )
    await planner_db.execute(
        text("INSERT INTO sde_industryActivityProducts VALUES"
             " (22441, 1, 22440, 1)")
    )
    await planner_db.execute(
        text("INSERT INTO sde_industryActivityMaterials VALUES"
             " (22441, 1, 644, 1)")
    )
    await planner_db.execute(
        text("INSERT INTO sde_invTypes (typeID, typeName, volume,"
             " packagedVolume, groupID, published) VALUES"
             " (22440, 'Panther', 400000.0, 400000.0, 26, 1)")
    )
    await planner_db.commit()

    ladder = await bpo_ladder_for_target(planner_db, 22440, count=10)
    assert ladder is not None
    assert 22441 not in {rung.blueprint_type_id for rung in ladder.rungs}


async def test_ladder_never_rungs_lp_offered_blueprints(planner_db):  # noqa: F811
    """A blueprint whose recorded acquisition path is the LP STORE never
    rungs — the faction BPO's basePrice is fictional (the TFI read
    750M Ƶ for a type no market sells)."""
    from sqlalchemy import text

    from app.models import LpOffer

    # The TFI's blueprint copyable + an LP offer on it: without the
    # exclusion it would rung at the 750M basePrice.
    await planner_db.execute(
        text("INSERT INTO sde_industryActivity VALUES (32312, 5, 14400)")
    )
    await planner_db.commit()
    planner_db.add(
        LpOffer(offer_id=1, corporation_id=1000182, type_id=32312,
                quantity=1, lp_cost=100_000, ak_cost=0, isk_cost=0)
    )
    await planner_db.commit()

    ladder = await bpo_ladder_for_target(planner_db, 32311, count=10)
    assert ladder is not None
    assert 32312 not in {rung.blueprint_type_id for rung in ladder.rungs}
    # The TFI's one-node chain leaves no rung at all once its only
    # blueprint is excluded.
    assert ladder.rungs == []


async def _seed_panther_chain(db):
    """The Panther over the fixture's invention recipe: 22440 ← 22441
    (invented from the Typhoon BPC 998) ← the Typhoon chain. Returns
    nothing — the inserts make 22440 a catalog product."""
    from sqlalchemy import text

    await db.execute(
        text("INSERT INTO sde_industryActivity VALUES (22441, 5, 14400)")
    )
    await db.execute(
        text("INSERT INTO sde_industryBlueprints VALUES (22441, 10)")
    )
    await db.execute(
        text("INSERT INTO sde_industryActivity VALUES (22441, 1, 18000)")
    )
    await db.execute(
        text("INSERT INTO sde_industryActivityProducts VALUES"
             " (22441, 1, 22440, 1)")
    )
    await db.execute(
        text("INSERT INTO sde_industryActivityMaterials VALUES"
             " (22441, 1, 644, 1)")
    )
    await db.execute(
        text("INSERT INTO sde_invTypes (typeID, typeName, volume,"
             " packagedVolume, groupID, published) VALUES"
             " (22440, 'Panther', 400000.0, 400000.0, 26, 1)")
    )
    await db.commit()


async def test_invention_tree_under_in_chain_source(planner_db):  # noqa: F811
    """The invention tree (the 2026-12-03 direction): an invented
    blueprint renders as an indented child under its SOURCE BPO's rung
    — the source is a chain input (the T1 hull) whose BPO the ladder
    already ranks. Estimates use base values: the decryptor-free
    probability and datacores at the settled cost basis."""
    from datetime import datetime

    from app.models import MarketOrder

    await _seed_panther_chain(planner_db)
    # Datacores: 32 × 100 Ƶ + 32 × 50 Ƶ = 4,800 Ƶ per attempt; the
    # fixture's recipe is 22% × 1 run per success → 4,800 ÷ 0.22 per
    # expected run.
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

    ladder = await bpo_ladder_for_target(planner_db, 22440, count=10)
    typhoon_rung = next(
        rung for rung in ladder.rungs if rung.blueprint_type_id == 998
    )
    (child,) = typhoon_rung.inventions
    assert child.blueprint_type_id == 22441
    assert child.name == "Panther Blueprint"
    assert child.probability == pytest.approx(0.22)
    assert child.runs_per_success == 1
    assert [(dc[0], dc[2], dc[3]) for dc in child.datacores] == [
        (20172, 32, 100.0),
        (20416, 32, 50.0),
    ]
    assert child.cost_per_run == pytest.approx(4800 / 0.22)
    # The invented type itself never rungs.
    assert 22441 not in {rung.blueprint_type_id for rung in ladder.rungs}


async def test_invention_tree_out_of_chain_source_row(planner_db):  # noqa: F811
    """The T2-ammo shape: the invention source BPO is NOT a chain input
    (the T1 BPC is consumed by invention, never built from) — it gets
    its own source_only row with the child under it, priced at the
    settled basis, and no dead-zone claims."""
    from sqlalchemy import text

    # The Rage missile as a one-level chain under the invented
    # blueprint 2680 (the fixture already carries the recipe: 26762
    # invents 2680 at 34% × 10 runs, datacores 20418 + 20420 at 1
    # each). The T1 ammo blueprint needs its own manufacturing product
    # row so it classifies as a blueprint source, not a relic.
    await planner_db.execute(
        text("INSERT INTO sde_invTypes (typeID, typeName, volume,"
             " packagedVolume, groupID, published) VALUES"
             " (26790, 'Scourge Rage Heavy Assault Missile', 0.1, 0.1,"
             " 83, 1)")
    )
    await planner_db.execute(
        text("INSERT INTO sde_invTypes (typeID, typeName, volume,"
             " packagedVolume, groupID, published) VALUES"
             " (26791, 'Scourge Heavy Assault Missile', 0.1, 0.1,"
             " 83, 1)")
    )
    await planner_db.execute(
        text("INSERT INTO sde_industryActivityProducts VALUES"
             " (26762, 1, 26791, 5000)")
    )
    await planner_db.execute(
        text("INSERT INTO sde_industryBlueprints VALUES (2680, 2000)")
    )
    await planner_db.execute(
        text("INSERT INTO sde_industryActivity VALUES (2680, 1, 45000)")
    )
    await planner_db.execute(
        text("INSERT INTO sde_industryActivity VALUES (2680, 5, 14400)")
    )
    await planner_db.execute(
        text("INSERT INTO sde_industryActivityProducts VALUES"
             " (2680, 1, 26790, 5000)")
    )
    await planner_db.execute(
        text("INSERT INTO sde_industryActivityMaterials VALUES"
             " (2680, 1, 34, 100)")
    )
    await planner_db.commit()

    ladder = await bpo_ladder_for_target(planner_db, 26790, count=10)
    # The invented blueprint never rungs; its source gets the only row.
    assert 2680 not in {rung.blueprint_type_id for rung in ladder.rungs}
    (source,) = [r for r in ladder.rungs if r.source_only]
    assert source.blueprint_type_id == 26762
    assert source.name == "Scourge Heavy Assault Missile Blueprint"
    assert source.min_useful is None
    assert source.days_saved == 0.0
    assert source.unit_cost == 600_000.0  # the basePrice fallback
    (child,) = source.inventions
    assert child.blueprint_type_id == 2680
    assert child.runs_per_success == 10
    # 1 × 20418 + 1 × 20420 per attempt, both unpriced in this seed —
    # the estimate degrades, never guesses.
    assert child.cost_per_run is None


async def test_default_count_reads_last_plan(planner_db):  # noqa: F811
    """No plan for the type: the count default is 10. An exported plan
    supplies its quantity — the most recent one wins, any status."""
    assert await default_target_count(planner_db, 644) == (10, False)

    from app.models import BuildPlan

    planner_db.add(
        BuildPlan(name="Typhoon ×7", target_type_id=644,
                  target_name="Typhoon", units=7, status="abandoned",
                  corporation_id=98000001, participants_json="[]",
                  facilities_json="{}", source_query="", cycles_json="[]")
    )
    await planner_db.flush()
    planner_db.add(
        BuildPlan(name="Typhoon ×3", target_type_id=644,
                  target_name="Typhoon", units=3, status="draft",
                  corporation_id=98000001, participants_json="[]",
                  facilities_json="{}", source_query="", cycles_json="[]")
    )
    await planner_db.commit()
    assert await default_target_count(planner_db, 644) == (3, True)


async def test_ladder_pool_relative_ownership(planner_db):  # noqa: F811
    """An out-of-pool owner's original is not the baseline: with the
    fixture's corp original removed, the outsider's BPO does not count
    for the default corp pool."""
    from sqlalchemy import delete

    from app.esi.assets import OWNER_CHARACTER
    from app.models import Blueprint

    await planner_db.execute(
        delete(Blueprint).where(Blueprint.item_id == 1001)
    )
    planner_db.add(
        Blueprint(owner_type=OWNER_CHARACTER, owner_id=9999, item_id=3301,
                  type_id=998, location_id=60003743, location_flag="Hangar",
                  quantity=1, runs=-1, material_efficiency=0,
                  time_efficiency=0)
    )
    await planner_db.commit()
    ladder = await bpo_ladder_for_target(planner_db, 644, count=10)
    (rung,) = ladder.rungs
    assert rung.owned_originals == 0
    assert rung.to_acquire == 1


def test_total_cost_sums_priced_rungs():
    """The ladder's cost total (2026-12-06 review direction): unit cost
    × BPOs to acquire over the PRICED rungs — a partial sum when a
    rung lacks a price (the install_total convention), None when
    nothing is priced. Rungs acquiring nothing add nothing."""
    def rung(name, cost, to_acquire=1):
        return LadderRung(
            blueprint_type_id=0, name=name, owned_originals=0,
            min_useful=1, to_acquire=to_acquire, one_bpo_max_units=None,
            slot_ceiling=1, days_saved=1.0, unit_cost=cost,
        )

    ladder = BpoLadder(
        target_type_id=1, target_name="T", units=1, chain_end_days=1.0,
        rungs=[
            rung("Two dear", 500.0, to_acquire=2),   # 1000
            rung("One cheap", 100.0),                # 100
            rung("Unpriced", None),                  # partial-sum hole
            rung("Nothing to acquire", 50.0, to_acquire=0),
        ],
    )
    assert ladder.total_cost == pytest.approx(1100.0)
    assert ladder.priced_rungs == 3

    empty = BpoLadder(
        target_type_id=1, target_name="T", units=1, chain_end_days=1.0,
        rungs=[rung("Unpriced", None)],
    )
    assert empty.total_cost is None
    assert empty.priced_rungs == 0


# --- The plans list's pricing-free summary (#203) ------------------------------------


async def test_ladder_summary_is_pricing_free(planner_db):  # noqa: F811
    """The flag's summary: the max-days-saved rung at the plan's own
    count, without the market reads — the same rung the priced report
    ranks (prices feed the priority badge, never the days-saved
    order)."""
    summary = await ladder_summary(planner_db, 644, count=10)
    assert summary is not None
    days, blueprint_type_id = summary
    assert blueprint_type_id == 998
    # The golden: 40h of copying at 10 runs across 2 BPOs vs 1.
    assert days == pytest.approx(20 / 24, abs=1e-3)

    # The priced ladder's top rung is the same rung.
    ladder = await bpo_ladder_for_target(planner_db, 644, count=10)
    top = ladder.rungs[0]
    assert (top.days_saved, top.blueprint_type_id) == (
        pytest.approx(days),
        998,
    )


async def test_ladder_summary_degrades_without_a_product(planner_db):  # noqa: F811
    """None when the target is not a catalog product — the refresh
    stamps NULL, the flag renders nowhere, never errors."""
    assert await ladder_summary(planner_db, 34, count=10) is None
