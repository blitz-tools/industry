"""Invention layer tests (M8): the decryptor/base pins, the binomial
expected-value math, and the SDE mirror reads — golden values
hand-transcribed from the four chain references (PANTHER-CHAIN.md's
T2 decryptor scenarios, TRIMARK-CHAIN.md's ten-successes-at-34%
confidence table, RAGE-CHAIN.md's sibling by-products and live-BPC
reconciliation, JACKDAW-CHAIN.md's relic grades) and re-derived under
the 2026-12-01 pickup pins where the docs predate them: the docs'
ME_eff columns assume the stale −4/−4 base, and the Rage doc's
E[Javelin] treats sibling rolls as independent — both superseded by
the pinned 2/4 base and by-product-on-the-failure-space semantics
noted per test."""

import math

import pytest
import pytest_asyncio
from sqlalchemy import text

from app.industry import ChainMaterial
from app.invention import (
    DECRYPTORS,
    InventedBlueprint,
    InventionFacts,
    InventionRecipe,
    InventionSibling,
    InventionSource,
    attempts_for_confidence,
    effective_probability,
    expected_attempts,
    expected_sibling_successes,
    invented_blueprint,
    invention_facts,
    invention_recipes,
    plan_invention,
    probability_at_least,
    successes_for_runs,
)
from tests.test_catalog import SDE_DDL, SDE_ROWS

# The miniature's invention ids (real ids, real values — see the seed
# comments in tests/test_catalog.py).
TYPHOON_BP = 998
PANTHER_BP = 22441
TRIMARK_T1_BP = 25895
TRIMARK_T2_BP = 26303
SCOURGE_HAM_BP = 26762
RAGE_BP = 2680
JAVELIN_BP = 24614
INTACT_RELIC = 34412
MALFUNCTIONING_RELIC = 34414
WRECKED_RELIC = 34416
JACKDAW_BP = 34829
CONFESSOR_BP = 34318
SVIPUL_BP = 34563
HECATE_BP = 35684

# The four chains' recipe shapes for the pure overlay tests (mirroring
# the seeded rows — real probabilities, runs, and siblings).
PANTHER_RECIPE = InventionRecipe(
    product_type_id=PANTHER_BP,
    sources=(
        InventionSource(TYPHOON_BP, 0.22, 1, ()),
    ),
)
TRIMARK_RECIPE = InventionRecipe(
    product_type_id=TRIMARK_T2_BP,
    sources=(
        InventionSource(TRIMARK_T1_BP, 0.34, 1, ()),
    ),
)
RAGE_RECIPE = InventionRecipe(
    product_type_id=RAGE_BP,
    sources=(
        InventionSource(
            SCOURGE_HAM_BP, 0.34, 10, (InventionSibling(JAVELIN_BP, 0.34, 10),)
        ),
    ),
)
JACKDAW_RECIPE = InventionRecipe(
    product_type_id=JACKDAW_BP,
    sources=(
        InventionSource(INTACT_RELIC, 0.26, 20, ()),
        InventionSource(MALFUNCTIONING_RELIC, 0.21, 10, ()),
        InventionSource(WRECKED_RELIC, 0.14, 3, ()),
    ),
)


def _facts(materials, duration):
    return InventionFacts(
        materials=tuple(
            ChainMaterial(type_id=type_id, quantity_per_run=quantity)
            for type_id, quantity in materials
        ),
        skills=(),
        duration_seconds=duration,
    )


# --- Decryptor application (the pinned base + modifiers) -----------------------


def test_invented_blueprint_matches_the_live_rage_bpcs():
    """The base pin's evidence, reproduced: SDE base 10 runs plus
    Attainment (+4 runs, −1 ME, +4 TE) over the pinned 2/4 base lands
    exactly on the seven owned Rage BPCs' 14 runs / ME 1 / TE 8
    (RAGE-CHAIN.md's reconciliation — the only decryptor/base
    combination that matches)."""
    assert invented_blueprint(10, DECRYPTORS["Attainment"]) == InventedBlueprint(
        runs=14, me=1, te=8
    )


def test_invented_blueprint_without_decryptor_is_the_pinned_base():
    assert invented_blueprint(10, None) == InventedBlueprint(runs=10, me=2, te=4)
    assert invented_blueprint(1, None) == InventedBlueprint(runs=1, me=2, te=4)


def test_effective_probability_multiplies_the_decryptor():
    """PANTHER-CHAIN.md's scenario table: 0.22 base × the multiplier
    (the doc rounds 0.396/0.418 to 0.40/0.42)."""
    assert effective_probability(0.22, DECRYPTORS["Attainment"]) == pytest.approx(
        0.396
    )
    assert effective_probability(
        0.22, DECRYPTORS["Optimized Attainment"]
    ) == pytest.approx(0.418)
    assert effective_probability(0.22, None) == pytest.approx(0.22)


def test_effective_probability_caps_at_certainty():
    # A multiplied row above 1.0 is a cap, never a coin-flip above
    # certain.
    assert effective_probability(0.6, DECRYPTORS["Optimized Attainment"]) == 1.0


# --- Successes, attempts, confidence -------------------------------------------


def test_successes_for_runs_covers_the_shortfall():
    """The four chains' shapes: the Trimark's ten 1-run successes, the
    Rage top-up's one 10-run success covering a 2-run shortfall, the
    Jackdaw's single Intact success over-delivering any target up to
    20 runs."""
    assert successes_for_runs(10, 1) == 10
    assert successes_for_runs(2, 10) == 1
    assert successes_for_runs(1, 20) == 1
    assert successes_for_runs(20, 20) == 1
    assert successes_for_runs(21, 20) == 2
    assert successes_for_runs(0, 10) == 0


def test_expected_attempts_matches_the_chain_tables():
    assert expected_attempts(1, 0.22) == pytest.approx(4.55, abs=0.01)  # Panther
    assert expected_attempts(10, 0.34) == pytest.approx(29.4, abs=0.05)  # Trimark
    assert expected_attempts(1, 0.26) == pytest.approx(3.85, abs=0.01)  # Jackdaw


def test_probability_at_least_single_success_panther():
    """PANTHER-CHAIN.md: P(≥1) at n = 4/7/10/15 → 63/82/92/98%."""
    for attempts, expected in ((4, 0.63), (7, 0.82), (10, 0.92), (15, 0.98)):
        assert probability_at_least(1, 0.22, attempts) == pytest.approx(
            expected, abs=0.005
        )


def test_probability_at_least_single_success_rage_and_jackdaw():
    """RAGE-CHAIN.md: 71% at n=3, 81% at n=4. JACKDAW-CHAIN.md's Intact
    grade: 70% at n=4, 78% at n=5."""
    assert probability_at_least(1, 0.34, 3) == pytest.approx(0.71, abs=0.005)
    assert probability_at_least(1, 0.34, 4) == pytest.approx(0.81, abs=0.005)
    assert probability_at_least(1, 0.26, 4) == pytest.approx(0.70, abs=0.005)
    assert probability_at_least(1, 0.26, 5) == pytest.approx(0.78, abs=0.005)


def test_probability_at_least_multi_success_trimark():
    """TRIMARK-CHAIN.md's confidence table: P(≥10 successes at 34%) at
    n = 25/29/30/35/40/45 → 33/55/60/80/92/97% — the multi-success
    binomial the single-success chains never expose."""
    for attempts, expected in (
        (25, 0.33),
        (29, 0.55),
        (30, 0.60),
        (35, 0.80),
        (40, 0.92),
        (45, 0.97),
    ):
        assert probability_at_least(10, 0.34, attempts) == pytest.approx(
            expected, abs=0.005
        )


def test_probability_at_least_boundaries():
    assert probability_at_least(0, 0.34, 0) == 1.0
    assert probability_at_least(3, 0.9, 2) == 0.0
    assert probability_at_least(2, 1.0, 2) == 1.0


def test_attempts_for_confidence_buys_past_the_mean():
    """The Trimark planning surface: E[attempts] = 29.4 succeeds 55%
    of the time; an 80% plan buys 35. The Panther's 92% window is
    n=10 (0.9166 — the doc's rounded 92); the Rage top-up's 81% is
    n=4."""
    assert attempts_for_confidence(10, 0.34, 0.80) == 35
    assert attempts_for_confidence(1, 0.22, 0.90) == 10
    assert attempts_for_confidence(1, 0.34, 0.81) == 4


def test_attempts_for_confidence_is_the_smallest_meeting_target():
    # The doc's "a 95% plan buys ~44" — assert the contract, not the
    # approximation: the returned n meets the target, n−1 does not.
    n = attempts_for_confidence(10, 0.34, 0.95)
    assert probability_at_least(10, 0.34, n) >= 0.95
    assert probability_at_least(10, 0.34, n - 1) < 0.95


def test_attempts_for_confidence_rejects_impossible_probability():
    with pytest.raises(ValueError):
        attempts_for_confidence(1, 0.0, 0.8)
    with pytest.raises(ValueError):
        attempts_for_confidence(1, 1.5, 0.8)


def test_attempts_for_confidence_rejects_certainty_target():
    # Certainty costs infinite attempts at any probability below 1 —
    # a target of exactly 1 (or below 0) is a caller bug, never a
    # search.
    with pytest.raises(ValueError):
        attempts_for_confidence(1, 0.22, 1.0)
    with pytest.raises(ValueError):
        attempts_for_confidence(1, 0.22, 0.0)


# --- #282: the mass-scale tail (exact at every scale) ----------------------------


def _comb_tail(successes, probability, attempts):
    """The pre-#282 comb-sum — the boundary-agreement reference, valid
    wherever its own intermediates stay in float range (p^k and
    q^(n−k) not underflowing before their comb multiplies back): true
    on the agreement grid, false on the far-tail golden below."""
    return sum(
        math.comb(attempts, landed)
        * probability**landed
        * (1.0 - probability) ** (attempts - landed)
        for landed in range(successes, attempts + 1)
    )


def test_probability_at_least_paths_agree_at_the_dispatch_boundary():
    """#282's dispatch pin: the comb-sum path serves attempts up to
    EXACT_ATTEMPTS_MAX and the log-space walk everything above, and
    both compute the same tail — agreement pinned at 1e-9 relative on
    a grid straddling the threshold (998 and 1000 dispatch comb; 1001
    and 1029 dispatch log-space, 1029 being the comb path's last
    usable size before math.comb(1030, 515) outruns float
    conversion)."""
    for successes, probability in (
        (1, 0.34),
        (10, 0.34),
        (250, 0.5),
        (340, 0.34),  # the midrange: a half-mass tail at the boundary
        (700, 0.70),
    ):
        for attempts in (998, 1000, 1001, 1029):
            assert probability_at_least(
                successes, probability, attempts
            ) == pytest.approx(_comb_tail(successes, probability, attempts), rel=1e-9)


def test_probability_at_least_far_tail_survives_the_walk():
    """A far upper tail the comb path cannot represent (0.26**700
    underflows to 0.0 before its comb multiplies it back into range),
    pinned against 60-digit Decimal summation of the exact combs
    (2026-12-11): the mode anchor keeps the term in range, and the
    RELATIVE truncation floor keeps the tail's mass — an absolute
    floor threw away 15% of this very tail before the boundary test
    caught it."""
    assert probability_at_least(700, 0.26, 1001) == pytest.approx(
        2.8027047229156372e-185, rel=1e-12
    )


def test_probability_at_least_mass_scale_edges():
    """The log-space walk's edge guards at mass scale: certainty is
    certain however many attempts; zero need is certain at any scale;
    an all-must-land tail underflows honestly toward zero (the
    pre-#282 path raised OverflowError walking here — the export 500
    of record); and a per-attempt probability small enough that the
    distribution's mode is 1 still sums from the mode, never from an
    underflowed first term (P(≥1) is the complement closed form,
    expm1-composed because a naive 1−q**n amplifies its own rounding
    by the exponent)."""
    assert probability_at_least(2, 1.0, 1500) == 1.0
    assert probability_at_least(0, 0.34, 5000) == 1.0
    assert 0.0 <= probability_at_least(2000, 0.34, 2000) < 1e-200
    expected = -math.expm1(1_000_000 * math.log1p(-1e-6))
    assert probability_at_least(1, 1e-6, 1_000_000) == pytest.approx(
        expected, rel=1e-9
    )


def test_attempts_for_confidence_mass_ammo_scale():
    """#282's repro as the golden: the ×20,000 Rage-class ammo program
    needs 2,000 successes at 34% (10 runs per success), and an 80%
    confidence plan buys 5,972 attempts — derived by 60-digit Decimal
    summation of the exact combs (5,971 fails at 0.7986), a scale the
    old comb-sum path could not reach (it overflowed at attempts 2219
    and the export 500'd). The bracket is the contract itself: the
    bought count meets the target, one less does not."""
    attempts = attempts_for_confidence(2000, 0.34, 0.80)
    assert attempts == 5972
    assert probability_at_least(2000, 0.34, attempts) >= 0.80
    assert probability_at_least(2000, 0.34, attempts - 1) < 0.80


def test_plan_invention_mass_ammo_scale_exports_without_overflow():
    """The export path of record (#282's 500, from the live ×20,000
    validation attempt): the full Rage-class overlay computes
    end-to-end at mass scale — attempts bought to the target, achieved
    confidence reported, the Javelin by-product expectation on the
    failure space, surplus banked per the residue rule."""
    plan = plan_invention(RAGE_RECIPE, runs_needed=20000, confidence=0.80)
    assert plan.successes_needed == 2000
    assert plan.attempts == 5972
    assert plan.achieved >= 0.80
    assert plan.expected_attempts == pytest.approx(2000 / 0.34)
    assert plan.expected_siblings == (
        (JAVELIN_BP, pytest.approx(5972 * 0.66 * 0.34 * 10)),
    )
    assert plan.expected_surplus_runs == pytest.approx(5972 * 0.34 * 10 - 20000)


def test_attempts_for_confidence_ten_times_the_golden_still_brackets():
    """The degradation pin at ten times the repro scale (a 200,000-unit
    ammo program): no exception, and the least-count contract holds —
    degrade, never crash. The doubling-then-bisect search keeps this a
    couple dozen tail evaluations; the pre-#282 linear walk would have
    needed tens of thousands, each an exact-comb anchor at this
    size."""
    attempts = attempts_for_confidence(20000, 0.34, 0.80)
    assert probability_at_least(20000, 0.34, attempts) >= 0.80
    assert probability_at_least(20000, 0.34, attempts - 1) < 0.80
    assert 58000 < attempts < 61000  # the golden's shape, scaled


def test_expected_sibling_successes_rides_the_failure_space():
    """The Rage Javelin by-product under the pinned semantics: outcomes
    are mutually exclusive, so siblings land only on target-failure
    attempts — n=4 at p=0.34 both gives 4 × 0.66 × 0.34 ≈ 0.90
    expected Javelin BPCs. (RAGE-CHAIN.md's ≈1.4 treated the rolls as
    independent; it predates the pin and is superseded.)"""
    assert expected_sibling_successes(4, 0.34, 0.34) == pytest.approx(0.8976)


# --- The plan overlay (run pools, attempts, by-products) ------------------------


def test_plan_invention_panther_from_zero():
    """The Panther's from-zero shape (PANTHER-CHAIN.md): one success at
    22%, E[attempts] 4.55, an 80% plan buys 7 (P(≥1) = 82%), 224 of
    each datacore at 32 per attempt — and the projected BPC is the
    pinned base, 1 run / ME 2 / TE 4."""
    plan = plan_invention(
        PANTHER_RECIPE, runs_needed=1, facts=_facts(((20172, 32), (20416, 32)), 192000)
    )
    assert plan.invented == InventedBlueprint(runs=1, me=2, te=4)
    assert plan.runs_per_success == 1
    assert plan.probability == pytest.approx(0.22)
    assert plan.expected_attempts == pytest.approx(4.55, abs=0.01)
    assert plan.attempts == 7
    assert plan.achieved == pytest.approx(0.8243, abs=0.001)  # P(≥1) at n=7
    assert plan.expected_surplus_runs == pytest.approx(0.54, abs=0.01)
    assert plan.expected_materials == ((20172, 224), (20416, 224))
    assert plan.expected_siblings == ()
    assert plan.facts.duration_seconds == 192000


def test_plan_invention_trimark_multi_success():
    """The Trimark's ten-successes shape (TRIMARK-CHAIN.md): E[attempts]
    29.4 succeeds 55% of the time — the mean under-supplies — an 80%
    plan buys 35, and the residue rides along: E[successes] 11.9 banks
    ≈ 1.9 surplus 1-run BPCs for future plans without inflating this
    target."""
    plan = plan_invention(TRIMARK_RECIPE, runs_needed=10)
    assert plan.successes_needed == 10
    assert plan.expected_attempts == pytest.approx(29.4, abs=0.05)
    assert plan.attempts == 35
    assert plan.expected_surplus_runs == pytest.approx(1.9, abs=0.01)


def test_plan_invention_trimark_with_attainment():
    """The decryptor compounds across successes: Attainment lifts p to
    0.612 and runs per BPC to 5, so ten 1-run rigs become two 5-run
    BPCs — E[attempts] 3.27, the attempts-vs-cost trade with no
    ship-style runs payoff at maxProductionLimit 1."""
    plan = plan_invention(
        TRIMARK_RECIPE, runs_needed=10, decryptor=DECRYPTORS["Attainment"]
    )
    assert plan.invented == InventedBlueprint(runs=5, me=1, te=8)
    assert plan.probability == pytest.approx(0.612)
    assert plan.runs_per_success == 5
    assert plan.successes_needed == 2
    assert plan.expected_attempts == pytest.approx(3.27, abs=0.01)
    assert probability_at_least(2, 0.612, plan.attempts) >= 0.80
    assert probability_at_least(2, 0.612, plan.attempts - 1) < 0.80


def test_plan_invention_rage_run_pool_top_up():
    """The Rage top-up (RAGE-CHAIN.md): 98 owned runs against a
    100-run need — the shortfall is 2 runs, one 10-run success covers
    it, 4 attempts buy 80% (P(≥1) = 81%). The Javelin by-product rides
    the failure space: ≈ 0.90 expected successes × 10 runs."""
    plan = plan_invention(
        RAGE_RECIPE,
        runs_needed=100,
        owned_pool_runs=98,
        facts=_facts(((20418, 1), (20420, 1)), 45600),
    )
    assert plan.shortfall_runs == 2
    assert plan.successes_needed == 1
    assert plan.attempts == 4
    assert plan.expected_attempts == pytest.approx(2.94, abs=0.01)
    assert plan.expected_surplus_runs == pytest.approx(11.6, abs=0.01)
    assert plan.expected_materials == ((20418, 4), (20420, 4))
    ((sibling_id, sibling_runs),) = plan.expected_siblings
    assert sibling_id == JAVELIN_BP
    assert sibling_runs == pytest.approx(8.976, abs=0.001)


def test_plan_invention_pool_covers_the_need():
    # The availability overlay: owned copies covering the need zero
    # the invention layer entirely — stock is the live shortcut.
    plan = plan_invention(RAGE_RECIPE, runs_needed=98, owned_pool_runs=98)
    assert plan.shortfall_runs == 0
    assert plan.successes_needed == 0
    assert plan.attempts == 0


def test_plan_invention_jackdaw_grade_choice():
    """The T3 grade dispatch (JACKDAW-CHAIN.md): the best grade (Intact
    — highest probability) is chosen, one success over-delivers (20
    runs against a 1-run need, the surplus reading as inventory), and
    no decryptor applies — the projected BPC is None, the grade-set
    ME/TE pin still open."""
    plan = plan_invention(JACKDAW_RECIPE, runs_needed=1)
    assert plan.source.source_type_id == INTACT_RELIC
    assert plan.invented is None
    assert plan.runs_per_success == 20
    assert plan.probability == pytest.approx(0.26)
    assert plan.expected_attempts == pytest.approx(3.85, abs=0.01)
    assert plan.attempts == 6
    assert plan.expected_surplus_runs == pytest.approx(30.2, abs=0.01)
    assert plan.expected_siblings == ()


def test_plan_invention_rejects_decryptor_on_relic_grades():
    with pytest.raises(ValueError):
        plan_invention(
            JACKDAW_RECIPE, runs_needed=1, decryptor=DECRYPTORS["Attainment"]
        )


# --- Mirror reads --------------------------------------------------------------


@pytest_asyncio.fixture
async def invention_db(db_session):
    """The catalog slice with its M8 invention rows: the four chain
    shapes seeded with real ids and values from the live mirror."""
    for ddl in SDE_DDL:
        await db_session.execute(text(ddl))
    for table, rows in SDE_ROWS.items():
        columns = range(len(rows[0]))
        marks = ", ".join(f":c{i}" for i in columns)
        await db_session.execute(
            text(f"INSERT INTO {table} VALUES ({marks})"),
            [{f"c{i}": value for i, value in enumerate(row)} for row in rows],
        )
    return db_session


async def test_invention_recipes_t2_single_source(invention_db):
    """The T2 shape (PANTHER-CHAIN.md): the Typhoon Blueprint invents
    the Panther Blueprint at 0.22, one run per success, no siblings on
    the recipe."""
    recipes = await invention_recipes(invention_db, [PANTHER_BP])
    recipe = recipes[PANTHER_BP]
    assert len(recipe.sources) == 1
    source = recipe.sources[0]
    assert source.source_type_id == TYPHOON_BP
    assert source.probability == pytest.approx(0.22)
    assert source.runs_per_success == 1
    assert source.siblings == ()


async def test_invention_recipes_reports_siblings(invention_db):
    """The Rage shape (RAGE-CHAIN.md): one source BPC whose recipe
    carries the Javelin sibling at its own probability row, 10 runs
    per success."""
    recipes = await invention_recipes(invention_db, [RAGE_BP])
    source = recipes[RAGE_BP].sources[0]
    assert source.source_type_id == SCOURGE_HAM_BP
    assert source.probability == pytest.approx(0.34)
    assert source.runs_per_success == 10
    (sibling,) = source.siblings
    assert sibling.product_type_id == JAVELIN_BP
    assert sibling.probability == pytest.approx(0.34)
    assert sibling.runs_per_success == 10


async def test_invention_recipes_sibling_becomes_a_target(invention_db):
    # Requesting both products of one recipe leaves neither a sibling:
    # the by-product pin is a planner decision over targets, and the
    # read reports recipe membership relative to what was asked.
    recipes = await invention_recipes(invention_db, [RAGE_BP, JAVELIN_BP])
    assert recipes[RAGE_BP].sources[0].siblings == ()
    assert recipes[JAVELIN_BP].sources[0].siblings == ()


async def test_invention_recipes_t3_grade_dispatch(invention_db):
    """The T3 shape (JACKDAW-CHAIN.md): one row per relic grade, the
    grade setting both probability and runs per success (Intact
    0.26/20, Malfunctioning 0.21/10, Wrecked 0.14/3), with the shared
    recipe's other racial outputs as each source's products."""
    recipes = await invention_recipes(invention_db, [JACKDAW_BP])
    sources = recipes[JACKDAW_BP].sources
    assert [source.source_type_id for source in sources] == [
        INTACT_RELIC,
        MALFUNCTIONING_RELIC,
        WRECKED_RELIC,
    ]
    assert [(source.probability, source.runs_per_success) for source in sources] == [
        (pytest.approx(0.26), 20),
        (pytest.approx(0.21), 10),
        (pytest.approx(0.14), 3),
    ]
    for source in sources:
        # The shared recipe's probability row is the grade's, applied
        # to every product of that relic.
        grade = {
            INTACT_RELIC: (0.26, 20),
            MALFUNCTIONING_RELIC: (0.21, 10),
            WRECKED_RELIC: (0.14, 3),
        }[source.source_type_id]
        assert [
            (sibling.product_type_id, sibling.probability, sibling.runs_per_success)
            for sibling in source.siblings
        ] == [
            (CONFESSOR_BP, pytest.approx(grade[0]), grade[1]),
            (SVIPUL_BP, pytest.approx(grade[0]), grade[1]),
            (HECATE_BP, pytest.approx(grade[0]), grade[1]),
        ]


async def test_invention_recipes_absence_means_not_invention_sourced(invention_db):
    # A buildable commodity and an empty request key nothing — the
    # never-an-error convention.
    assert await invention_recipes(invention_db, [644]) == {}
    assert await invention_recipes(invention_db, []) == {}


async def test_invention_facts_reads_activity_8(invention_db):
    """Per-attempt facts from activity 8 on the sources: the Panther's
    32 + 32 datacores at 192000 s (53.33 h) and the Trimark's 3 + 3 at
    23400 s (6.5 h) — the chain docs' attempt recipes and times. (The
    Panther's second datacore id is the seed's documented swap.)"""
    facts = await invention_facts(invention_db, [TYPHOON_BP, TRIMARK_T1_BP])
    panther = facts[TYPHOON_BP]
    assert [
        (material.type_id, material.quantity_per_run) for material in panther.materials
    ] == [(20172, 32), (20416, 32)]
    assert [(skill.skill_id, skill.level) for skill in panther.skills] == [
        (11433, 1),
        (21791, 1),
        (11445, 1),
    ]
    assert panther.duration_seconds == 192000
    trimark = facts[TRIMARK_T1_BP]
    assert [
        (material.type_id, material.quantity_per_run) for material in trimark.materials
    ] == [(20171, 3), (20416, 3)]
    assert trimark.duration_seconds == 23400


async def test_invention_facts_relic_recipe(invention_db):
    """The relic recipe (JACKDAW-CHAIN.md): 3 + 3 datacores, the
    level-1 gate set, 3600 s (1 h) per attempt — identical across
    grades, because the grade lives in the probability and runs rows,
    not the attempt recipe."""
    facts = await invention_facts(
        invention_db, [INTACT_RELIC, MALFUNCTIONING_RELIC, WRECKED_RELIC]
    )
    for source in (INTACT_RELIC, MALFUNCTIONING_RELIC, WRECKED_RELIC):
        assert [
            (material.type_id, material.quantity_per_run)
            for material in facts[source].materials
        ] == [(20412, 3), (20424, 3)]
        assert [(skill.skill_id, skill.level) for skill in facts[source].skills] == [
            (11452, 1),
            (11441, 1),
            (3408, 1),
        ]
        assert facts[source].duration_seconds == 3600


async def test_invention_facts_absent_source_keys_nothing(invention_db):
    assert await invention_facts(invention_db, [644]) == {}
    assert await invention_facts(invention_db, []) == {}
