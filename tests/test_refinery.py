"""#188 M2, hermetic, no DB: the yield engine's goldens (the
community-documented worked values, reproduced by the prior-art
reference — a T2 Tatara at nullsec with all skills V and the RX-804
reads 90.63%; a 50% NPC station at all skills V reads 69.575%) plus
the NPC-station branch, the rig-gated security factor, and the greedy
mix solver's arithmetic — exact ceils and surpluses, the
strategy-per-objective picks, multi-mineral ores serving two needs in
one purchase, unmet minerals, the per-batch floor (a rate so low the
floor zeroes the yield reads as unmet, never as an infinite loop), the
hub-book depth floor (a thin book demotes below a deeper rival, never
below an unpriced fallback, and wears down as the mix buys), and the
paste-body export shape."""

from decimal import Decimal

from app.industry import OreType
from app.refinery import (
    SKILL_REPROCESSING,
    SKILL_REPROCESSING_EFFICIENCY,
    STRATEGY_MIN_COST,
    STRATEGY_MIN_HAUL,
    build_candidates,
    default_refiner,
    mineral_unit_costs,
    ore_multibuy_body,
    ore_multibuy_lines,
    refine_rate,
    solve_ore_mix,
)


def ore_type(type_id, name, yields=None, volume=None, skill_id=None):
    """A catalog entry for hand-built candidates."""
    return OreType(
        type_id=type_id,
        name=name,
        group_name=None,
        volume=volume,
        skill_id=skill_id,
        yields=dict(yields or {}),
    )


def candidate(type_id, name, per_batch, *, unit_cost=None, volume=None, book=None):
    """A solver candidate with its floored per-batch yields already in
    place (what build_candidates produces) and hand-set facts."""
    from app.refinery import OreCandidate

    return OreCandidate(
        ore=ore_type(type_id, name),
        yield_rate=Decimal("0.8"),
        per_batch=dict(per_batch),
        unit_cost=Decimal(str(unit_cost)) if unit_cost is not None else None,
        batch_volume=(
            Decimal(str(100 * volume)) if volume is not None else None
        ),
        book_units=book,
    )


# --- The yield engine ---------------------------------------------------------


def test_station_all_skills_five_reads_695750():
    """The NPC branch: 50% base × the three skill ladders, no rig,
    security, or hull terms — the community table's 69.57% case."""
    rate = refine_rate(
        reprocessing=5, efficiency=5, ore_skill=5,
        rig="none", implant="none", security="high", structure_type="station",
    )
    assert rate == Decimal("0.695750")


def test_station_ignores_rig_and_security():
    """Rig picks and security classes are refinery facts — they never
    move a station's yield."""
    kwargs = dict(
        reprocessing=5, efficiency=5, ore_skill=5,
        implant="rx804", structure_type="station",
    )
    assert refine_rate(rig="t2", security="null", **kwargs) == refine_rate(
        rig="none", security="high", **kwargs
    )


def test_t2_tatara_nullsec_all_five_is_the_worked_max():
    """The in-game worked example: 0.53 × 1.12 × 1.055 × 1.15 × 1.10 ×
    1.10 × 1.04 = 90.6281% (the community row rounds 90.63%)."""
    rate = refine_rate(
        reprocessing=5, efficiency=5, ore_skill=5,
        rig="t2", implant="rx804", security="null", structure_type="tatara",
    )
    assert rate == Decimal("0.906281")


def test_composite_combo_golden():
    """5/5/4 skills, T2 rig, lowsec, Athanor, RX-804 — a mid-grade
    composite, every factor in the chain at once."""
    rate = refine_rate(
        reprocessing=5, efficiency=5, ore_skill=4,
        rig="t2", implant="rx804", security="low", structure_type="athanor",
    )
    assert rate == Decimal("0.814197")


def test_security_factor_is_rig_gated():
    """Security class multiplies ONLY a rigged structure — the dogma
    factors sit on the rig types. Unrigged refineries ignore it."""
    rigged = dict(
        reprocessing=4, efficiency=4, ore_skill=4,
        rig="t2", implant="none", structure_type="athanor",
    )
    assert refine_rate(security="null", **rigged) > refine_rate(
        security="high", **rigged
    )
    unrigged = dict(
        reprocessing=4, efficiency=4, ore_skill=4,
        rig="none", implant="none", structure_type="athanor",
    )
    assert refine_rate(security="null", **unrigged) == refine_rate(
        security="high", **unrigged
    )


def test_implant_ladder_and_zero_skills_floor():
    """Each implant step lifts a station's all-V rate by its attr-379
    percent; unskilled refining at a station kept the raw 50%."""
    base = dict(
        efficiency=5, ore_skill=5,
        rig="none", security="high", structure_type="station",
    )
    none_rate = refine_rate(reprocessing=5, implant="none", **base)
    assert none_rate == Decimal("0.695750")
    assert refine_rate(reprocessing=5, implant="rx801", **base) == Decimal(
        "0.702708"
    )  # 0.695750 × 1.01 = 0.7027075, rounded half-up
    assert refine_rate(
        reprocessing=0, efficiency=0, ore_skill=0,
        rig="none", implant="none", security="high", structure_type="station",
    ) == Decimal("0.500000")


# --- build_candidates ---------------------------------------------------------

# The shared refinery context for the candidate-build tests: 5/5 base
# skills, T2 rig, lowsec, Athanor, RX-804 — the composite golden's
# context (0.814197 at ore-skill 4, 0.829275 at ore-skill 5).
CONTEXT = dict(
    reprocessing=5,
    efficiency=5,
    rig="t2",
    implant="rx804",
    security="low",
    structure_type="athanor",
)


def test_build_candidates_floors_per_batch_at_the_ore_family_rate():
    """Each candidate's rate follows ITS family's skill level — 400 ×
    the composite golden's rate (0.814197 at level 4) floors to 325;
    the batch volume is 100 × the unit volume."""
    veldspar = ore_type(
        62516, "Compressed Veldspar", {34: 400}, volume=0.001, skill_id=60377
    )
    candidates = build_candidates(
        [veldspar], skill_levels={60377: 4}, unit_costs={62516: 11.4}, **CONTEXT
    )
    assert len(candidates) == 1
    assert candidates[0].per_batch == {34: 325}
    assert candidates[0].yield_rate == Decimal("0.814197")
    assert candidates[0].batch_volume == Decimal("0.1")
    assert candidates[0].unit_cost == Decimal("11.4")


def test_build_candidates_prices_each_family_at_its_own_level():
    """One build, two families at different levels: the level-5 Complex
    ore floors at 0.829275 while the level-4 Simple ore floors at
    0.814197 — the per-family rates the owner's grouping requirement
    turns on."""
    veldspar = ore_type(
        62516, "Compressed Veldspar", {34: 400}, volume=0.001, skill_id=60377
    )
    spodumain = ore_type(
        62572, "Compressed Spodumain", {34: 48000}, volume=0.16, skill_id=60380
    )
    candidates = build_candidates(
        [veldspar, spodumain],
        skill_levels={60377: 4, 60380: 5},
        unit_costs={},
        **CONTEXT,
    )
    assert candidates[0].yield_rate == Decimal("0.814197")
    assert candidates[1].yield_rate == Decimal("0.829275")
    assert candidates[1].per_batch[34] == 39805  # ⌊48000 × 0.829275⌋


def test_untrained_family_refines_at_zero_ore_skill():
    """A family the participant never trained reads level 0 for that
    ore — the rate keeps the two base skills but drops the family
    ladder (and the surface shows the level so the choice is honest)."""
    veldspar = ore_type(
        62516, "Compressed Veldspar", {34: 400}, volume=0.001, skill_id=60377
    )
    [candidate_entry] = build_candidates(
        [veldspar], skill_levels={}, unit_costs={}, **CONTEXT
    )
    # 0.53 × 1.06 × 1.02 × 1.15 × 1.10 × 1.00 × 1.04 = 0.753886
    assert candidate_entry.yield_rate == Decimal("0.753886")
    assert candidate_entry.per_batch == {34: 301}


def test_build_candidates_carries_the_book_fact():
    """`book_volumes` maps each ore's hub book onto its candidate; a
    missing (or unpassed) entry reads None — the plentiful degrade."""
    veldspar = ore_type(
        62516, "Compressed Veldspar", {34: 400}, volume=0.001, skill_id=60377
    )
    [carried] = build_candidates(
        [veldspar],
        skill_levels={60377: 4},
        unit_costs={62516: 11.4},
        book_volumes={62516: 1_000_000},
        **CONTEXT,
    )
    assert carried.book_units == 1_000_000
    [bookless] = build_candidates(
        [veldspar], skill_levels={}, unit_costs={}, **CONTEXT
    )
    assert bookless.book_units is None


# --- The greedy solver --------------------------------------------------------


def test_exact_ceil_and_surplus_arithmetic():
    """One ore, one mineral: 700 needed at 300/batch buys 3 batches
    (900 units), producing 900 — 200 surplus, no shortfall."""
    trit = candidate(62516, "Compressed Veldspar", {34: 300}, unit_cost=10, volume=0.001)
    solution = solve_ore_mix({34: 700}, [trit])
    assert [(row.type_id, row.batches, row.units) for row in solution.rows] == [
        (62516, 3, 300)
    ]
    assert solution.totals[34].produced == 900
    assert solution.totals[34].surplus == 200
    assert solution.totals[34].shortfall == 0
    assert solution.cost_total == Decimal("3000")  # 300 units × 10
    assert solution.volume_total == Decimal("0.3")  # 3 batches × 0.1 m³
    assert solution.unmet == []


def test_min_cost_prefers_cheaper_per_mineral():
    """The objective is per-unit-of-need: 8 ISK for 400 Tritanium
    beats 10 ISK for 300."""
    cheap = candidate(100, "Compressed A", {34: 400}, unit_cost=8, volume=0.2)
    dear = candidate(101, "Compressed B", {34: 300}, unit_cost=10, volume=0.001)
    solution = solve_ore_mix({34: 900}, [dear, cheap], STRATEGY_MIN_COST)
    assert [row.type_id for row in solution.rows] == [100]
    assert solution.totals[34].produced == 1200


def test_min_haul_prefers_the_denser_ore():
    """Flip the strategies: A is cheaper per Tritanium, B is denser —
    cost buys A, haul buys B."""
    cheap_sparse = candidate(100, "Compressed A", {34: 300}, unit_cost=1, volume=1.6)
    dear_dense = candidate(101, "Compressed B", {34: 400}, unit_cost=100, volume=0.1)
    by_cost = solve_ore_mix({34: 600}, [cheap_sparse, dear_dense], STRATEGY_MIN_COST)
    by_haul = solve_ore_mix({34: 600}, [cheap_sparse, dear_dense], STRATEGY_MIN_HAUL)
    assert [row.type_id for row in by_cost.rows] == [100]
    assert [row.type_id for row in by_haul.rows] == [101]


def test_multi_mineral_ore_serves_two_needs_in_one_purchase():
    """A spodumain-shaped candidate yields Tritanium and Isogen in the
    same batch — one purchase satisfies both needs."""
    spod = candidate(
        62572, "Compressed Spodumain", {34: 480, 37: 10}, unit_cost=50, volume=0.16
    )
    solution = solve_ore_mix({34: 480, 37: 10}, [spod])
    assert [row.batches for row in solution.rows] == [1]
    assert solution.totals[34].shortfall == 0
    assert solution.totals[37].shortfall == 0


def test_unmet_when_no_candidate_yields_the_mineral():
    """Morphite with no Mercoxit-family candidate: the bill proceeds
    without it, the shortfall surfaces as `unmet`."""
    trit = candidate(62516, "Compressed Veldspar", {34: 300}, unit_cost=10)
    solution = solve_ore_mix({34: 300, 11399: 50}, [trit])
    assert solution.unmet == [11399]
    assert 11399 in solution.totals
    assert solution.totals[11399].shortfall == 50
    assert [row.type_id for row in solution.rows] == [62516]


def test_floored_to_zero_yields_read_as_unmet_never_a_loop():
    """A candidate whose per-batch floor reads zero (the defensive
    counterpart of build_candidates' floor — unreachable through honest
    rates, since the yield never drops below 50%) is not a contender:
    the need reads unmet and the solver terminates."""
    stunted = candidate(62516, "Compressed Veldspar", {34: 0})
    solution = solve_ore_mix({34: 1000}, [stunted], STRATEGY_MIN_HAUL)
    assert solution.unmet == [34]
    assert solution.rows == []


def test_unpriced_candidate_never_beats_a_priced_rival():
    """A missing price (or volume, under min_haul) only degrades: the
    priced ore wins the mineral they share; the unpriced ore remains
    the fallback for the mineral only it carries — and the bill's cost
    total honestly reads None."""
    priced = candidate(100, "Compressed A", {34: 300}, unit_cost=10)
    unpriced = candidate(101, "Compressed B", {37: 100})
    solution = solve_ore_mix({34: 300, 37: 100}, [unpriced, priced])
    by_mineral = {row.type_id for row in solution.rows}
    assert by_mineral == {100, 101}
    assert solution.cost_total is None
    assert solution.volume_total is None
    only_priced = solve_ore_mix({34: 300}, [unpriced, priced])
    assert [row.type_id for row in only_priced.rows] == [100]
    assert only_priced.cost_total == Decimal("1000")  # 100 units × 10


def test_identical_candidates_keep_catalog_order():
    """Ties resolve to min()'s stability — the earlier catalog entry
    wins, deterministically."""
    first = candidate(100, "Compressed A", {34: 100}, unit_cost=5, volume=0.1)
    second = candidate(101, "Compressed B", {34: 100}, unit_cost=5, volume=0.1)
    solution = solve_ore_mix({34: 100}, [first, second])
    assert [row.type_id for row in solution.rows] == [100]


# --- The hub-book depth floor (the 2026-12-10 upgrade) --------------------------


def test_thin_book_demotes_below_a_deeper_rival():
    """Plentiful before efficient, consequential: 8 ISK for 400
    Tritanium with a 3,000-unit book loses the 12,100-mineral pick
    (its 3,100-unit pick overdraws) to the 10-for-300 rival the hub
    can actually fill."""
    cheap_thin = candidate(
        100, "Compressed A", {34: 400}, unit_cost=8, volume=0.2, book=3_000
    )
    dear_deep = candidate(
        101, "Compressed B", {34: 300}, unit_cost=10, volume=0.001, book=400_000
    )
    solution = solve_ore_mix({34: 12_100}, [cheap_thin, dear_deep], STRATEGY_MIN_COST)
    assert [row.type_id for row in solution.rows] == [101]
    assert solution.totals[34].shortfall == 0


def test_no_book_fact_keeps_the_fact_less_picks():
    """The honest degrade: without book facts the same rivalry picks
    the cheap ore again — absent depth reads like absent price, a
    non-fact, never a disqualifier."""
    cheap = candidate(100, "Compressed A", {34: 400}, unit_cost=8, volume=0.2)
    dear = candidate(101, "Compressed B", {34: 300}, unit_cost=10, volume=0.001)
    solution = solve_ore_mix({34: 12_100}, [cheap, dear], STRATEGY_MIN_COST)
    assert [row.type_id for row in solution.rows] == [100]


def test_uniformly_thin_books_keep_the_strategy_order():
    """Depth demotes, it never blinds: every book thin puts every
    candidate in the same rank, and the strategy score still orders
    it — the cheapest wins, the bill honest about the fill."""
    cheap_thin = candidate(100, "Compressed A", {34: 400}, unit_cost=8, book=100)
    dear_thin = candidate(101, "Compressed B", {34: 300}, unit_cost=10, book=100)
    solution = solve_ore_mix({34: 12_100}, [cheap_thin, dear_thin], STRATEGY_MIN_COST)
    assert [row.type_id for row in solution.rows] == [100]


def test_thin_but_priced_still_beats_the_unpriced_fallback():
    """The middle rank: a real ask on a thin book outranks the
    fact-less fallback — the depth demotion never crosses the
    priced/unpriced line."""
    thin = candidate(100, "Compressed A", {34: 300}, unit_cost=10, book=5)
    unpriced = candidate(101, "Compressed B", {34: 300})
    solution = solve_ore_mix({34: 12_000}, [unpriced, thin])
    assert [row.type_id for row in solution.rows] == [100]


def test_the_book_wears_down_as_the_mix_buys():
    """Depth is tracked, not re-read: A's 250-unit book covers the first
    Tritanium pick (200 units) but after the draw-down cannot cover the
    Isogen pick, which defers to the deep rival that would have lost on
    price alone."""
    dual = candidate(
        100, "Compressed A", {34: 100, 37: 10}, unit_cost=1, volume=0.1, book=250
    )
    rival = candidate(
        101, "Compressed B", {37: 100}, unit_cost=50, volume=0.1, book=10_000
    )
    solution = solve_ore_mix({34: 200, 37: 150}, [dual, rival], STRATEGY_MIN_COST)
    assert {row.type_id: row.batches for row in solution.rows} == {100: 2, 101: 2}
    assert solution.totals[34].shortfall == 0
    assert solution.totals[37].shortfall == 0


def test_min_haul_applies_the_same_depth_floor():
    """The floor is strategy-independent: under min_haul the thin book
    demotes just the same, the density score still ordering within the
    rank — the sparse deep ore wins the pick the dense thin one would
    have taken."""
    dense_thin = candidate(
        100, "Compressed A", {34: 400}, unit_cost=1, volume=0.1, book=100
    )
    sparse_deep = candidate(
        101, "Compressed B", {34: 300}, unit_cost=100, volume=1.0, book=100_000
    )
    by_haul = solve_ore_mix({34: 600}, [dense_thin, sparse_deep], STRATEGY_MIN_HAUL)
    assert [row.type_id for row in by_haul.rows] == [101]


# --- The export ---------------------------------------------------------------


def test_multibuy_export_shape():
    """`Item Name<TAB>Quantity` rows, name-sorted, no header — the
    shape the acquisition table's export gives the in-game window."""
    trit = candidate(62516, "Compressed Veldspar", {34: 300}, unit_cost=10)
    spod = candidate(62572, "Compressed Spodumain", {34: 480, 37: 10}, unit_cost=50)
    solution = solve_ore_mix({34: 780, 37: 10}, [trit, spod])
    assert ore_multibuy_lines(solution) == [
        ("Compressed Spodumain", 100),
        ("Compressed Veldspar", 300),
    ]
    assert ore_multibuy_body(solution) == (
        "Compressed Spodumain\t100\nCompressed Veldspar\t300\n"
    )


def test_mineral_unit_costs_take_the_cheapest_batch_per_mineral():
    """The fifth basis's ore side: each priced batch costs
    unit_cost × 100 over its per-batch yields; the minimum wins per
    mineral; unpriced candidates contribute nothing (their minerals
    simply read through the walk)."""
    spod = candidate(62572, "Compressed Spodumain", {34: 48000, 37: 1000}, unit_cost=2000)
    veldspar = candidate(62516, "Compressed Veldspar", {34: 400}, unit_cost=10)
    unpriced = candidate(1, "Unpriced Ore", {37: 100})
    costs = mineral_unit_costs([spod, veldspar, unpriced])
    # Veldspar: 10 × 100 / 400 = 2.5; Spodumain's Tritanium side:
    # 2000 × 100 / 48000 ≈ 4.17 — the minimum wins.
    assert costs[34] == Decimal("2.5")
    # Only Spodumain carries Isogen: 2000 × 100 / 1000 = 200.
    assert costs[37] == Decimal("200")
    assert set(costs) == {34, 37}


# --- The default refiner pick (the 2026-12-10 owner direction) ------------------


def test_default_refiner_ranks_by_reprocessing_training():
    """The roster's most-trained reprocessor wins: highest Reprocessing
    level first, then Reprocessing Efficiency, ties name-ascending —
    and the untrained never win a trained character."""
    roster = [(1, "Alpha"), (2, "Beta"), (3, "Gamma")]
    # Reprocessing outranks Efficiency: Alpha (Rep 4, Eff 0) stays
    # over Beta (Rep 3, Eff 5); the Rep tie between Alpha and Gamma
    # breaks down the Efficiency column — Gamma's Eff 1 wins.
    levels = {
        1: {SKILL_REPROCESSING: 4, SKILL_REPROCESSING_EFFICIENCY: 0},
        2: {SKILL_REPROCESSING: 3, SKILL_REPROCESSING_EFFICIENCY: 5},
        3: {SKILL_REPROCESSING: 4, SKILL_REPROCESSING_EFFICIENCY: 1},
    }
    assert default_refiner(roster, levels) == 3
    # The name is the final tie-break: identical sheets read
    # ascending.
    levels[3] = {SKILL_REPROCESSING: 4, SKILL_REPROCESSING_EFFICIENCY: 0}
    assert default_refiner(roster, levels) == 1


def test_default_refiner_gates_on_any_reprocessing_training():
    """A sheet untouched by either reprocessing skill never wins — the
    training page's no-holder state (a fleet of haulers at 0/0 defers
    to the one character training Efficiency, whose live gate must
    be Reprocessing IV, the game's own prerequisite)."""
    roster = [(1, "Hauler A"), (2, "Hauler B"), (3, "The Refiner")]
    levels = {1: {}, 2: {}, 3: {18025: 5}}  # an unrelated skill
    assert default_refiner(roster, levels) is None
    levels[3] = {SKILL_REPROCESSING_EFFICIENCY: 4}
    assert default_refiner(roster, levels) == 3
