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
- The confidence tail is exact at every attempt scale (#282, settled
  at pickup 2026-12-11): the comb-sum serves small counts, a
  mode-anchored log-space walk serves the mass regime where combs
  outrun float conversion, and the attempts search brackets then
  bisects — same math at every scale, and mass T2 ammo exports
  degrade, never crash (the parse-rule discipline for plan surfaces).

The T3 grade-set ME/TE is the remaining open data-table entry; until
it pins, relic reverse engineering reads probability and runs per
success from the SDE and leaves the invented BPC's ME/TE to the
caller's inventory (owned BPCs render synced values; projections are
computed — the split the chain references settled).
"""

import math
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from .industry import ChainMaterial, RecipeSkill

# --- Modifier pins --------------------------------------------------------------


BASE_INVENTED_ME = 2
BASE_INVENTED_TE = 4

# The confidence target invention overlays buy attempts to when a plan
# carries no explicit one (the Trimark chain's 80% planning posture).
INVENTION_CONFIDENCE_DEFAULT = 0.80

# The budget ceiling's factor over the export-time attempt purchase
# (the settle decision of record): one full memoryless re-arm fits
# inside; deeper under-delivery — the binomial running genuinely
# unlucky — surfaces the owner decision instead of auto-escalating.
# The acquisition bill bills the ceiling (#411): the haul target that
# never needs a second trip under the loop's own worst case.
INVENTION_BUDGET_FACTOR = 2


@dataclass(frozen=True)
class Decryptor:
    """One decryptor's yield modifiers as applied to an invention
    attempt: the probability multiplier, the invented BPC's ME/TE
    modifiers over the pinned base, and the max-run modifier added to
    the SDE base runs. One decryptor is consumed per attempt — a
    material demand the resolver adds, because the SDE material list
    omits it (like the source-BPC run). `type_id` is the decryptor
    item's id (live mirror), so owned stock can measure against the
    attempt count."""

    name: str
    type_id: int
    probability_multiplier: float
    me_modifier: int
    te_modifier: int
    runs_modifier: int


DECRYPTORS: dict[str, Decryptor] = {
    decryptor.name: decryptor
    for decryptor in (
        Decryptor("Accelerant", 34201, 1.2, 2, 10, 1),
        Decryptor("Attainment", 34202, 1.8, -1, 4, 4),
        Decryptor("Augmentation", 34203, 0.6, -2, 2, 9),
        Decryptor("Parity", 34204, 1.5, 1, -2, 3),
        Decryptor("Process", 34205, 1.1, 3, 6, 0),
        Decryptor("Symmetry", 34206, 1.0, 1, 8, 2),
        Decryptor("Optimized Attainment", 34207, 1.9, 1, -2, 2),
        Decryptor("Optimized Augmentation", 34208, 0.9, 2, 0, 7),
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


# The comb-sum path's float ceiling: math.comb(1030, 515) is the first
# central binomial coefficient that cannot convert to float, so a comb
# summed as floats is only safe below this — the ×20,000 ammo repro
# (#282) overflowed at attempts 2219 on its way to the 5,972 an 80%
# plan buys. The threshold sits under the ceiling with headroom; the
# boundary test pins both paths agreeing at it.
EXACT_ATTEMPTS_MAX = 1000

# Where a walked term stops mattering: once below this fraction of the
# accumulated tail — or inside float's subnormal dead zone — the
# remaining terms cannot move the answer, so the walk truncates and
# the computed tail stays accurate past 1e-9 relative at ANY scale the
# planner reaches, far tails included (an absolute floor would throw
# away most of a representable 1e-185 tail — caught at the #282
# boundary test).
TAIL_TERM_RATIO = 1e-16
TAIL_TERM_DEAD = 1e-308


def probability_at_least(successes: int, probability: float, attempts: int) -> float:
    """P(at least `successes` successes in `attempts` independent
    attempts) — the binomial tail the confidence presentation reads.
    Zero successes is certain; more successes than attempts is
    impossible. Exact at every scale (#282, settled at pickup
    2026-12-11): the comb-sum path serves attempts up to
    EXACT_ATTEMPTS_MAX, and above it the log-space walk computes the
    same tail with arithmetic that cannot overflow — the mode-anchored
    terms never convert a comb to float."""
    if successes <= 0:
        return 1.0
    if attempts < successes:
        return 0.0
    if attempts <= EXACT_ATTEMPTS_MAX:
        return _binomial_tail_comb(successes, probability, attempts)
    return _binomial_tail_logspace(successes, probability, attempts)


def _binomial_tail_comb(successes: int, probability: float, attempts: int) -> float:
    """The exact tail for the small-count regime: `math.comb` terms
    summed as floats — the path the M8 goldens pin (hundreds of
    attempts at most). One blind spot, honest and pre-existing: a
    far-tail term can underflow to zero before its comb multiplies it
    back into range (0.26**700 → 0.0 while the full term is a
    representable 1e-185) — pathological only for a caller displaying
    an arbitrary small-n far tail, never for the confidence search,
    and the log-space walk serving the mass regime is exact there."""
    tail = 0.0
    for landed in range(successes, attempts + 1):
        tail += (
            math.comb(attempts, landed)
            * probability**landed
            * (1.0 - probability) ** (attempts - landed)
        )
    return tail


def _binomial_tail_logspace(successes: int, probability: float, attempts: int) -> float:
    """The same tail for the mass regime, arithmetic-stable (#282):
    anchored at the distribution's mode — the range's largest term,
    always float-representable, its log taken from the exact integer
    comb — then walked outward in both directions by the term ratio,
    truncating once terms fall below TAIL_TERM_RATIO of the accumulated
    tail. Never converts a comb to float (the overflow of record), and
    never starts from an underflowed far-tail term (a term in the
    extreme tail can round to zero before its comb multiplies it back
    into range, while the mode stays representable)."""
    if probability >= 1.0:
        return 1.0
    if probability <= 0.0:
        return 0.0
    odds = probability / (1.0 - probability)
    mode = min(attempts, max(successes, math.floor((attempts + 1) * probability)))
    mode_term = math.exp(
        math.log(math.comb(attempts, mode))
        + mode * math.log(probability)
        # log1p(−p), not log(1−p): the log form's absolute rounding
        # scales with the (n−mode) multiplications here and blows up
        # as p approaches either edge; the log1p form stays tight
        # (the tiny-p edge case's 1e-9 relies on it).
        + (attempts - mode) * math.log1p(-probability)
    )
    tail = mode_term
    # Downward from the mode: PMF(k−1) = PMF(k) × k ÷ (n−k+1) ÷ odds.
    term = mode_term
    for k in range(mode, successes, -1):
        term = term * (k / (attempts - k + 1)) / odds
        if term < tail * TAIL_TERM_RATIO or term < TAIL_TERM_DEAD:
            break
        tail += term
    # Upward from the mode: PMF(k+1) = PMF(k) × (n−k) ÷ (k+1) × odds.
    term = mode_term
    for k in range(mode, attempts):
        term = term * ((attempts - k) / (k + 1)) * odds
        if term < tail * TAIL_TERM_RATIO or term < TAIL_TERM_DEAD:
            break
        tail += term
    return min(1.0, tail)


def attempts_for_confidence(successes: int, probability: float, confidence: float) -> int:
    """The smallest attempt count whose P(≥ successes) reaches the
    confidence target — the "attempts to buy" decision. Planning to
    the expected value under-supplies about half the time (the
    Trimark chain's 55% at E[attempts]); the plan buys to a target,
    never the mean. A target of exactly 1 is rejected: certainty
    costs infinite attempts at any probability below 1. The search
    brackets by doubling, then bisects — the tail is monotone in
    attempts, so the least count meeting the target is found in O(log)
    tail evaluations (#282's mass scale buys thousands of attempts
    from a thousands-successes need; the linear walk the small-count
    regime could afford would evaluate the tail thousands of times
    per blueprint here, each evaluation an exact-comb anchor)."""
    if not 0.0 < probability <= 1.0:
        raise ValueError(f"probability must be in (0, 1], got {probability}")
    if not 0.0 < confidence < 1.0:
        raise ValueError(f"confidence must be in (0, 1), got {confidence}")
    if successes <= 0:
        return 0
    least = max(successes, 1)
    if probability_at_least(successes, probability, least) >= confidence:
        return least
    low = least
    high = least * 2
    while probability_at_least(successes, probability, high) < confidence:
        low = high
        high *= 2
    while high - low > 1:
        mid = (low + high) // 2
        if probability_at_least(successes, probability, mid) >= confidence:
            high = mid
        else:
            low = mid
    return high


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


# --- The plan shape (pure — consumes the read results, no DB) --------------------


@dataclass(frozen=True)
class InventionSibling:
    """One other product of an invention recipe: the sibling BPC's own
    probability row and runs per success — by-product output under the
    pinned semantics (T2 alternative products like the Javelin on the
    Rage recipe; the shared recipe's other racial outputs for T3,
    which a job does not roll — it targets one output)."""

    product_type_id: int
    probability: float
    runs_per_success: int


@dataclass(frozen=True)
class InventionSource:
    """One invention recipe row: the source carrying activity 8 (a T1
    BPC for T2 invention, the relic item itself for T3 reverse
    engineering — there is no source blueprint), its probability for
    the product, the BPC runs a success yields, and the recipe's other
    products."""

    source_type_id: int
    probability: float
    runs_per_success: int
    siblings: tuple[InventionSibling, ...]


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


def choose_source(recipe: InventionRecipe) -> InventionSource:
    """The source a plan runs against: the only one for T2 invention;
    for relic grades the best grade — highest probability, ties broken
    by runs per success (the Jackdaw chain's deterministic pre-pricing
    rule: every per-ship expectation falls as the grade rises, so the
    grade choice is price-only — M10's question)."""
    if len(recipe.sources) == 1:
        return recipe.sources[0]
    return max(recipe.sources, key=lambda s: (s.probability, s.runs_per_success))


@dataclass(frozen=True)
class InventionPlan:
    """The invention overlay for one blueprint type the chain builds
    from: the run-pool arithmetic (need minus owned copies — the Rage
    chain's 98-of-100 shape), the successes that cover the shortfall,
    attempts bought to the confidence target, and what those attempts
    consume and yield. `invented` is the projected T2 BPC's stats
    (None for relic grades — the T3 grade-set ME/TE is the open
    data-table entry, so T3 projections carry runs only while owned
    BPCs render their synced values)."""

    blueprint_type_id: int
    recipe: InventionRecipe
    source: InventionSource
    decryptor: Decryptor | None
    invented: InventedBlueprint | None
    runs_per_success: int
    runs_needed: int  # manufacturing runs across the chain's nodes
    owned_pool_runs: int
    shortfall_runs: int
    successes_needed: int
    probability: float  # effective, decryptor applied
    expected_attempts: float
    attempts: int  # bought to the confidence target
    confidence: float
    achieved: float  # P(≥ successes) at the bought attempts
    expected_surplus_runs: float  # E[delivered runs] − shortfall
    expected_materials: tuple[tuple[int, int], ...]  # type id → quantity
    expected_siblings: tuple[tuple[int, float], ...]  # type id → expected runs
    facts: InventionFacts | None = None


def plan_invention(
    recipe: InventionRecipe,
    *,
    runs_needed: int,
    owned_pool_runs: int = 0,
    decryptor: Decryptor | None = None,
    confidence: float = 0.80,
    facts: InventionFacts | None = None,
) -> InventionPlan:
    """Compute one blueprint type's invention overlay. The residue
    rule rides along: expected surplus runs are banked for future
    plans (the Trimark rule — never inflating this target), and
    sibling by-product runs surface for T2 only, because a T3 attempt
    targets one output rather than rolling the recipe's other
    products."""
    if len(recipe.sources) > 1 and decryptor is not None:
        raise ValueError("decryptors do not apply to relic grades")
    source = choose_source(recipe)
    if len(recipe.sources) == 1:
        invented = invented_blueprint(source.runs_per_success, decryptor)
        runs_per_success = invented.runs
    else:
        invented = None
        runs_per_success = source.runs_per_success
    probability = effective_probability(source.probability, decryptor)
    shortfall = max(0, runs_needed - max(0, owned_pool_runs))
    successes = successes_for_runs(shortfall, runs_per_success)
    attempts = attempts_for_confidence(successes, probability, confidence)
    return InventionPlan(
        blueprint_type_id=recipe.product_type_id,
        recipe=recipe,
        source=source,
        decryptor=decryptor,
        invented=invented,
        runs_per_success=runs_per_success,
        runs_needed=runs_needed,
        owned_pool_runs=owned_pool_runs,
        shortfall_runs=shortfall,
        successes_needed=successes,
        probability=probability,
        expected_attempts=expected_attempts(successes, probability),
        attempts=attempts,
        confidence=confidence,
        achieved=probability_at_least(successes, probability, attempts),
        expected_surplus_runs=attempts * probability * runs_per_success - shortfall,
        expected_materials=(
            tuple(
                (material.type_id, attempts * material.quantity_per_run)
                for material in facts.materials
            )
            if facts is not None
            else ()
        ),
        expected_siblings=(
            tuple(
                (
                    sibling.product_type_id,
                    attempts
                    * (1.0 - probability)
                    * sibling.probability
                    * sibling.runs_per_success,
                )
                for sibling in source.siblings
            )
            if len(recipe.sources) == 1
            else ()
        ),
        facts=facts,
    )


# --- Mirror reads (the SDE invention shapes; DB below this line) -----------------


def overlay_input_demands(overlay: InventionPlan, attempts: int) -> dict[int, int]:
    """One overlay's per-attempt invention inputs billed at `attempts`
    attempts (#411): the datacore set (the SDE activity-8 materials the
    recipe consumes per attempt), the pinned decryptor (one per attempt
    — a demand the SDE list omits, so it bills here; the analysis
    walk's own rule), and the T3 relic (one per attempt for relic
    grades). The T2 source-BPC runs stay out — stock or copy-layer
    costs, never market buys (the analysis layer's precedent). Empty
    for a non-positive attempt basis or a facts-less, decryptor-less
    overlay (the degraded readout never bills what it cannot see)."""
    demands: dict[int, int] = {}
    if attempts <= 0:
        return demands
    if overlay.facts is not None:
        for material in overlay.facts.materials:
            demands[material.type_id] = (
                demands.get(material.type_id, 0)
                + material.quantity_per_run * attempts
            )
    if overlay.decryptor is not None:
        demands[overlay.decryptor.type_id] = (
            demands.get(overlay.decryptor.type_id, 0) + attempts
        )
    if len(overlay.recipe.sources) > 1:  # T3: one relic per attempt
        demands[overlay.source.source_type_id] = (
            demands.get(overlay.source.source_type_id, 0) + attempts
        )
    return demands


def invention_ceiling_bill(
    overlays: Iterable[InventionPlan],
) -> dict[int, int]:
    """The invention-input acquisition bill at the CEILING (#411): the
    loop's own runaway brake — twice the confidence-sized attempt
    purchase — so the producer moves materials into the home container
    once, while invention runs, and the re-arm draws from held stock
    instead of forcing a second trip. The loop's settle re-derives the
    bill to the actual consumed attempts (invention_current_bill, the
    loop module); the marking amend recomputes it additively
    (apply_sourcing_math). Sums across a plan's overlays — a type two
    overlays share bills once, added."""
    demands: dict[int, int] = {}
    for overlay in overlays:
        for type_id, qty in overlay_input_demands(
            overlay, overlay.attempts * INVENTION_BUDGET_FACTOR
        ).items():
            demands[type_id] = demands.get(type_id, 0) + qty
    return demands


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
    sibling_ids = sorted(
        {
            product
            for products in products_by_source.values()
            for product in products
            if product not in requested
        }
    )
    sibling_probability: dict[tuple[int, int], float] = {}
    if sibling_ids:
        for source_type_id, product_type_id, probability in (
            await db.execute(
                text(
                    "SELECT typeID, productTypeID, probability"
                    " FROM sde_industryActivityProbabilities"
                    " WHERE typeID IN :source_ids"
                    " AND productTypeID IN :sibling_ids"
                ).bindparams(
                    bindparam("source_ids", expanding=True),
                    bindparam("sibling_ids", expanding=True),
                ),
                {"source_ids": source_ids, "sibling_ids": sibling_ids},
            )
        ).all():
            sibling_probability[(source_type_id, product_type_id)] = probability
    recipes: dict[int, InventionRecipe] = {}
    for product_type_id, pairs in sources_by_product.items():
        sources = []
        for source_type_id, probability in pairs:
            siblings = []
            for sibling_id in sorted(
                products_by_source.get(source_type_id, set()) - requested
            ):
                # A sibling without a probability row is not an
                # alternative product — skip it rather than guess.
                if (source_type_id, sibling_id) not in sibling_probability:
                    continue
                siblings.append(
                    InventionSibling(
                        product_type_id=sibling_id,
                        probability=sibling_probability[
                            (source_type_id, sibling_id)
                        ],
                        runs_per_success=runs_by_pair.get(
                            (source_type_id, sibling_id), 1
                        ),
                    )
                )
            sources.append(
                InventionSource(
                    source_type_id=source_type_id,
                    probability=probability,
                    runs_per_success=runs_by_pair.get(
                        (source_type_id, product_type_id), 1
                    ),
                    siblings=tuple(siblings),
                )
            )
        recipes[product_type_id] = InventionRecipe(
            product_type_id=product_type_id, sources=tuple(sources)
        )
    return recipes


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
