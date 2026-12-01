"""Invention and T3 reverse engineering (M8): the pinned modifier
tables and the expected-value math that turns "BPC runs needed" into
"attempts to buy at a confidence target" — the probabilistic half of
blueprint acquisition. Plans present expected value alongside a
confidence range and never silently shrink the target (the Trimark
retry rule: under-delivery is a blocked plan with an owner decision,
not a smaller one).

Pins (decisions of record — MILESTONES.md M8, settled at pickup
2026-12-01):

- Invented-BPC base ME/TE is **2/4**, not the community-doc −4/−4:
  the Rage chain's live-BPC reconciliation (base + Attainment
  reproduces the seven owned ammo BPCs' 14 runs / ME 1 / TE 8
  exactly). Absent from SDE/ESI.
- Decryptor modifiers are pinned from live ESI dogma (2026-11-19;
  attributes 1112/1113/1114/1124) — dogma is not part of the SDE
  mirror. Transplanted from reference/chain_expand.py's DECRYPTORS,
  the reference scripts' table of record.
- Sibling products are by-products with mutually exclusive outcomes:
  one attempt lands at most one product, the target's probability is
  its own SDE row, and a sibling landing on a target-failure attempt
  is usable, sellable output — never a silent miss.
- Skill levels are assumed NOT to modify invention probability
  (post-Crius; an open data-table entry in MILESTONES.md).

The T3 grade-set ME/TE is the remaining open data-table entry; until
it pins, relic reverse engineering reads probability and runs per
success from the SDE and leaves the invented BPC's ME/TE to the
caller's inventory (owned BPCs render synced values; projections are
computed — the split the chain references settled).
"""

import math
from dataclasses import dataclass

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from .industry import ChainMaterial, RecipeSkill

# --- Modifier pins --------------------------------------------------------------


BASE_INVENTED_ME = 2
BASE_INVENTED_TE = 4


@dataclass(frozen=True)
class Decryptor:
    """One decryptor's yield modifiers as applied to an invention
    attempt: the probability multiplier, the invented BPC's ME/TE
    modifiers over the pinned base, and the max-run modifier added to
    the SDE base runs. One decryptor is consumed per attempt — a
    material demand the resolver adds, because the SDE material list
    omits it (like the source-BPC run)."""

    name: str
    probability_multiplier: float
    me_modifier: int
    te_modifier: int
    runs_modifier: int


DECRYPTORS: dict[str, Decryptor] = {
    decryptor.name: decryptor
    for decryptor in (
        Decryptor("Accelerant", 1.2, 2, 10, 1),
        Decryptor("Attainment", 1.8, -1, 4, 4),
        Decryptor("Augmentation", 0.6, -2, 2, 9),
        Decryptor("Parity", 1.5, 1, -2, 3),
        Decryptor("Process", 1.1, 3, 6, 0),
        Decryptor("Symmetry", 1.0, 1, 8, 2),
        Decryptor("Optimized Attainment", 1.9, 1, -2, 2),
        Decryptor("Optimized Augmentation", 0.9, 2, 0, 7),
    )
}


# --- Pure engine (hermetic — no DB past this line until the reads) --------------


@dataclass(frozen=True)
class InventedBlueprint:
    """The BPC one successful attempt yields: run count and ME/TE —
    the pinned base plus the decryptor's modifiers."""

    runs: int
    me: int
    te: int


def effective_probability(base_probability: float, decryptor: Decryptor | None) -> float:
    """An attempt's success probability: the SDE base row × the
    decryptor's multiplier (1.0 with none), capped at certainty — a
    multiplied row above 1.0 is a cap, never a coin-flip above
    certain."""
    multiplier = decryptor.probability_multiplier if decryptor else 1.0
    return min(1.0, base_probability * multiplier)


def invented_blueprint(base_runs: int, decryptor: Decryptor | None) -> InventedBlueprint:
    """The invented BPC's stats: SDE base runs (the activity-8 product
    quantity) plus the decryptor's run modifier, ME/TE from the pinned
    2/4 base plus the decryptor's modifiers — the combination that
    reproduces the owned Rage BPCs exactly (the pin's evidence)."""
    return InventedBlueprint(
        runs=base_runs + (decryptor.runs_modifier if decryptor else 0),
        me=BASE_INVENTED_ME + (decryptor.me_modifier if decryptor else 0),
        te=BASE_INVENTED_TE + (decryptor.te_modifier if decryptor else 0),
    )


def successes_for_runs(runs_needed: int, runs_per_success: int) -> int:
    """Successful inventions needed to cover `runs_needed` runs when
    each success yields `runs_per_success` (the SDE activity-8 product
    quantity — 1 for ships and rigs, 10 for T2 ammo, the relic grade's
    value for T3): ⌈runs ÷ runs-per-success⌉, the same ceiling math as
    runs_for_units over probabilistic deliveries."""
    if runs_needed <= 0 or runs_per_success <= 0:
        return 0
    return math.ceil(runs_needed / runs_per_success)


def probability_at_least(successes: int, probability: float, attempts: int) -> float:
    """P(at least `successes` successes in `attempts` independent
    attempts) — the binomial tail the confidence presentation reads.
    Zero successes is certain; more successes than attempts is
    impossible."""
    if successes <= 0:
        return 1.0
    if attempts < successes:
        return 0.0
    tail = 0.0
    for landed in range(successes, attempts + 1):
        tail += (
            math.comb(attempts, landed)
            * probability**landed
            * (1.0 - probability) ** (attempts - landed)
        )
    return tail


def attempts_for_confidence(successes: int, probability: float, confidence: float) -> int:
    """The smallest attempt count whose P(≥ successes) reaches the
    confidence target — the "attempts to buy" decision. Planning to
    the expected value under-supplies about half the time (the
    Trimark chain's 55% at E[attempts]); the plan buys to a target,
    never the mean."""
    if not 0.0 < probability <= 1.0:
        raise ValueError(f"probability must be in (0, 1], got {probability}")
    if successes <= 0:
        return 0
    attempts = max(successes, 1)
    while probability_at_least(successes, probability, attempts) < confidence:
        attempts += 1
    return attempts


def expected_attempts(successes: int, probability: float) -> float:
    """E[attempts] = successes ÷ probability — the mean, presented
    alongside the confidence number, never alone."""
    return successes / probability


def expected_sibling_successes(
    attempts: int, target_probability: float, sibling_probability: float
) -> float:
    """E[sibling BPCs] from `attempts` aimed at another product of the
    same recipe: the by-product pin — outcomes are mutually exclusive,
    so siblings roll only on target-failure attempts, each attempt
    contributing (1−p_target) × p_sibling of usable, sellable output
    (the roster's 8,595 Javelin missiles are the live precedent)."""
    return attempts * (1.0 - target_probability) * sibling_probability


# --- Mirror reads (the SDE invention shapes; DB below this line) -----------------


@dataclass(frozen=True)
class InventionSource:
    """One invention recipe row: the source carrying activity 8 (a T1
    BPC for T2 invention, the relic item itself for T3 reverse
    engineering — there is no source blueprint), its probability for
    the product, the BPC runs a success yields, and the recipe's other
    products (sibling BPCs at their own probability rows for T2; the
    shared recipe's other racial outputs for T3)."""

    source_type_id: int
    probability: float
    runs_per_success: int
    sibling_product_ids: tuple[int, ...]


@dataclass(frozen=True)
class InventionRecipe:
    """How a blueprint type is invented. One source is the T2 shape
    (source BPC, decryptors apply, one source-BPC run consumed per
    attempt); multiple sources are the T3 relic grades (the grade sets
    both probability and runs per success; no decryptors, no job-lock
    — each attempt consumes its relic)."""

    product_type_id: int
    sources: tuple[InventionSource, ...]


@dataclass(frozen=True)
class InventionFacts:
    """Per-attempt facts for one invention source: the activity-8
    material list (datacores — the consumed source-BPC run or relic
    and the decryptor are implicit in the game, absent from the SDE),
    the required skills, and one attempt's duration."""

    materials: tuple[ChainMaterial, ...]
    skills: tuple[RecipeSkill, ...]
    duration_seconds: int | None


async def invention_recipes(
    db: AsyncSession, product_type_ids: list[int]
) -> dict[int, InventionRecipe]:
    """Invention recipes for a set of product blueprint types in two
    reads: the probability rows (keyed source → product), then the
    activity-8 product quantities for runs per success and each
    source's other products. Types with no probability row key
    nothing — absence means not invention-sourced, the same
    never-an-error convention as recipe_headers."""
    if not product_type_ids:
        return {}
    prob_rows = (
        await db.execute(
            text(
                "SELECT typeID, productTypeID, probability"
                " FROM sde_industryActivityProbabilities"
                " WHERE productTypeID IN :product_ids"
                " ORDER BY productTypeID, typeID"
            ).bindparams(bindparam("product_ids", expanding=True)),
            {"product_ids": list(product_type_ids)},
        )
    ).all()
    sources_by_product: dict[int, list[tuple[int, float]]] = {}
    for source_type_id, product_type_id, probability in prob_rows:
        sources_by_product.setdefault(product_type_id, []).append(
            (source_type_id, probability)
        )
    if not sources_by_product:
        return {}
    source_ids = sorted(
        {source for pairs in sources_by_product.values() for source, _p in pairs}
    )
    product_rows = (
        await db.execute(
            text(
                "SELECT typeID, productTypeID, quantity"
                " FROM sde_industryActivityProducts"
                " WHERE activityID = 8"
                " AND (productTypeID IN :product_ids OR typeID IN :source_ids)"
                " ORDER BY typeID, productTypeID"
            ).bindparams(
                bindparam("product_ids", expanding=True),
                bindparam("source_ids", expanding=True),
            ),
            {"product_ids": list(product_type_ids), "source_ids": source_ids},
        )
    ).all()
    runs_by_pair: dict[tuple[int, int], int] = {}
    products_by_source: dict[int, set[int]] = {}
    for source_type_id, product_type_id, quantity in product_rows:
        runs_by_pair[(source_type_id, product_type_id)] = quantity
        products_by_source.setdefault(source_type_id, set()).add(product_type_id)
    requested = set(product_type_ids)
    return {
        product_type_id: InventionRecipe(
            product_type_id=product_type_id,
            sources=tuple(
                InventionSource(
                    source_type_id=source_type_id,
                    probability=probability,
                    runs_per_success=runs_by_pair.get(
                        (source_type_id, product_type_id), 1
                    ),
                    sibling_product_ids=tuple(
                        sorted(
                            products_by_source.get(source_type_id, set()) - requested
                        )
                    ),
                )
                for source_type_id, probability in pairs
            ),
        )
        for product_type_id, pairs in sources_by_product.items()
    }


async def invention_facts(
    db: AsyncSession, source_type_ids: list[int]
) -> dict[int, InventionFacts]:
    """Per-attempt facts for a set of invention sources in three
    reads: activity-8 materials (ordered quantity-first like
    activity_materials), DISTINCT-deduped skills under the name-merge
    rule (like activity_skills), and the attempt duration. A source
    with no activity-8 row at all keys nothing; one with rows but no
    duration carries None — the readout degrades, never crashes."""
    if not source_type_ids:
        return {}
    material_rows = (
        await db.execute(
            text(
                "SELECT m.typeID, m.materialTypeID, m.quantity"
                " FROM sde_industryActivityMaterials m"
                " WHERE m.typeID IN :source_ids AND m.activityID = 8"
                " ORDER BY m.typeID, m.quantity DESC, m.materialTypeID"
            ).bindparams(bindparam("source_ids", expanding=True)),
            {"source_ids": list(source_type_ids)},
        )
    ).all()
    skill_rows = (
        await db.execute(
            text(
                """
                SELECT DISTINCT s.typeID, s.skillID,
                       coalesce(st.typeName, us.name,
                                '#' || s.skillID) AS name,
                       s.level
                FROM sde_industryActivitySkills s
                LEFT JOIN sde_invTypes st ON st.typeID = s.skillID
                LEFT JOIN universe_types us ON us.type_id = s.skillID
                WHERE s.typeID IN :source_ids AND s.activityID = 8
                ORDER BY s.typeID, s.level DESC, name, s.skillID
                """
            ).bindparams(bindparam("source_ids", expanding=True)),
            {"source_ids": list(source_type_ids)},
        )
    ).all()
    duration_rows = (
        await db.execute(
            text(
                "SELECT typeID, time FROM sde_industryActivity"
                " WHERE typeID IN :source_ids AND activityID = 8"
            ).bindparams(bindparam("source_ids", expanding=True)),
            {"source_ids": list(source_type_ids)},
        )
    ).all()
    materials: dict[int, list[ChainMaterial]] = {}
    skills: dict[int, list[RecipeSkill]] = {}
    durations: dict[int, int] = {}
    for source_type_id, material_type_id, quantity in material_rows:
        materials.setdefault(source_type_id, []).append(
            ChainMaterial(type_id=material_type_id, quantity_per_run=quantity)
        )
    for source_type_id, skill_id, name, level in skill_rows:
        skills.setdefault(source_type_id, []).append(
            RecipeSkill(skill_id=skill_id, name=name, level=level)
        )
    for source_type_id, duration in duration_rows:
        durations[source_type_id] = duration
    seen = materials.keys() | skills.keys() | durations.keys()
    return {
        source_type_id: InventionFacts(
            materials=tuple(materials.get(source_type_id, ())),
            skills=tuple(skills.get(source_type_id, ())),
            duration_seconds=durations.get(source_type_id),
        )
        for source_type_id in sorted(seen)
    }
