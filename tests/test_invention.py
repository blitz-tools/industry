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

import pytest
import pytest_asyncio
from sqlalchemy import text

from app.invention import (
    DECRYPTORS,
    InventedBlueprint,
    attempts_for_confidence,
    effective_probability,
    expected_attempts,
    expected_sibling_successes,
    invented_blueprint,
    invention_facts,
    invention_recipes,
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


def test_expected_sibling_successes_rides_the_failure_space():
    """The Rage Javelin by-product under the pinned semantics: outcomes
    are mutually exclusive, so siblings land only on target-failure
    attempts — n=4 at p=0.34 both gives 4 × 0.66 × 0.34 ≈ 0.90
    expected Javelin BPCs. (RAGE-CHAIN.md's ≈1.4 treated the rolls as
    independent; it predates the pin and is superseded.)"""
    assert expected_sibling_successes(4, 0.34, 0.34) == pytest.approx(0.8976)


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
    assert source.sibling_product_ids == ()


async def test_invention_recipes_reports_siblings(invention_db):
    """The Rage shape (RAGE-CHAIN.md): one source BPC whose recipe
    carries the Javelin sibling at its own probability row, 10 runs
    per success."""
    recipes = await invention_recipes(invention_db, [RAGE_BP])
    source = recipes[RAGE_BP].sources[0]
    assert source.source_type_id == SCOURGE_HAM_BP
    assert source.probability == pytest.approx(0.34)
    assert source.runs_per_success == 10
    assert source.sibling_product_ids == (JAVELIN_BP,)


async def test_invention_recipes_sibling_becomes_a_target(invention_db):
    # Requesting both products of one recipe leaves neither a sibling:
    # the by-product pin is a planner decision over targets, and the
    # read reports recipe membership relative to what was asked.
    recipes = await invention_recipes(invention_db, [RAGE_BP, JAVELIN_BP])
    assert recipes[RAGE_BP].sources[0].sibling_product_ids == ()
    assert recipes[JAVELIN_BP].sources[0].sibling_product_ids == ()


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
        assert source.sibling_product_ids == (CONFESSOR_BP, SVIPUL_BP, HECATE_BP)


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
