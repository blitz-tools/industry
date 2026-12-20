"""#188's ore purchase calculators M2: the reprocessing yield engine
and the ore-mix solver — pure functions, no DB, no framework, so the
golden tests run hermetic. The panel (M3) composes the catalog
(app/industry.py's compressed_ore_catalog), the roster's synced skill
levels, the market's ore asks, and these functions into the shopping
list the plan detail page renders.

Yield formula provenance (pinned from live dogma 2026-12-09, the
facilities.py dated-pin pattern; community-documented formula
cross-checked against the prior-art implementation, which
reproduces it exactly — prior art and credit of record:
THIRD_PARTY_NOTICES.md):

```text
yield = (0.5 + rig)                    # rig additive: T1 +1%, T2 +3%
      × (1 + sec)     [rigged only]    # high 0 / low +6% / null+WH +12%
      × (1 + hull)                     # Athanor +2%, Tatara +5.5%
      × (1 + 3% × Reprocessing)        # skill 3385, attr 379
      × (1 + 2% × Reprocessing Eff.)   # skill 3389, attr 379
      × (1 + 2% × ore Processing)      # family skill via dogma attr 790
      × (1 + implant)                  # RX-801/802/804: +1/+2/+4%
      clamped to [0, 1]
```

Worked pin: a T2-rigged Tatara in nullsec, all skills V, RX-804 =
90.63% (0.53 × 1.12 × 1.055 × 1.15 × 1.10 × 1.10 × 1.04). NPC stations
are a separate branch — no rig, security, or hull terms; a 50% base
with skills and implant stacking on top (69.575% at all skills V —
the community table's 69.57%).

Solver: the prior-art greedy repair — repeatedly the
largest-remaining mineral picks the candidate with the best
objective-per-unit-of-it (ISK or m³), buys the ceil'd batches, and
subtracts the floored yields. One batch = 100 units (the SDE's own
portion basis); yields floor per batch before any multiply — each
candidate at its OWN family's yield rate, since a level-5 Simple Ore
Processing character refining untrained Complex ores prices very
differently (the owner's rationale for family grouping). A mineral
no candidate yields lands in `unmet` (e.g. Morphite with no
Mercoxit-family ore); an unpriced candidate never wins a priced one
but stays as the fallback when it is all a mineral has.

Book depth is consequential (the 2026-12-10 upgrade of "plentiful
before efficient" from visible to consequential): each candidate
carries the hub's listed sell volume (`book_units`, hub_ask_volumes —
the ask price's twin read off the same order rows), the solver tracks
what remains as it buys, and a pick the remaining book cannot cover
demotes the candidate below full-depth rivals — never below an
unpriced fallback. The strategy score still orders within each rank,
so a uniformly thin or fact-less field picks exactly as before (the
same honest degrade as a missing price), and the bill itself never
caps at the book: a depth-short mix keeps its full demand line, the
panel's hub column tells the fill truth.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal

from .industry import OreType

# --- The pinned constants (see module docstring for provenance) ---------------


# Skill ids and per-level rates: attribute 379 `refiningYieldMutator`.
SKILL_REPROCESSING = 3385
SKILL_REPROCESSING_RATE = Decimal("0.03")
SKILL_REPROCESSING_EFFICIENCY = 3389  # 3386 is Mining — the easy wrong id
SKILL_REPROCESSING_EFFICIENCY_RATE = Decimal("0.02")
ORE_SKILL_RATE = Decimal("0.02")

REFINE_BASE = Decimal("0.5")

# Hardwirings are dogma attributes, invisible to the synced skills
# sheet — the UI picks them (the MVP decision; an ESI implant scope is
# a later track behind #186).
IMPLANT_BONUS: dict[str, Decimal] = {
    "none": Decimal("0"),
    "rx801": Decimal("0.01"),
    "rx802": Decimal("0.02"),
    "rx804": Decimal("0.04"),
}

# Refinery rigs: additive to the 50% base (dogma attribute 717
# `refiningYieldMultiplier` = 0.51/0.53 on the T1/T2 rig types).
REFINING_RIG_BONUS: dict[str, Decimal] = {
    "none": Decimal("0"),
    "t1": Decimal("0.01"),
    "t2": Decimal("0.03"),
}

# Security scaling multiplies ONLY a rigged structure (dogma attributes
# 2355/2356/2357 sit on the rig types: 1.0/1.06/1.12). Class values are
# facilities.SECURITY_CLASSES keys; wormholes classify null.
SECURITY_RIG_BONUS: dict[str, Decimal] = {
    "high": Decimal("0"),
    "low": Decimal("0.06"),
    "null": Decimal("0.12"),
}

# Refinery hull bonuses (the live trait rows read "+2% / +5.5% bonus
# to refining yield"). Stations carry no hull term — the NPC branch.
# EC hulls carry none either (the 2026-12-20 owner find: the
# Reprocessing Facility service fits engineering complexes, so an EC
# with it fitted IS a reprocessing facility — at the 50% base, rig
# and skills only; the hull YIELD bonus stays refinery territory).
REFINERY_HULL_BONUS: dict[str, Decimal] = {
    "station": Decimal("0"),
    "raitaru": Decimal("0"),
    "azbel": Decimal("0"),
    "sotiyo": Decimal("0"),
    "athanor": Decimal("0.02"),
    "tatara": Decimal("0.055"),
}

STRATEGY_MIN_COST = "min_cost"
STRATEGY_MIN_HAUL = "min_haul"
STRATEGIES = (STRATEGY_MIN_COST, STRATEGY_MIN_HAUL)

# One batch = 100 units — the SDE's portionSize basis.
BATCH_UNITS = 100

# The low-market-volume "rare" ore class (the 2026-12-10 owner
# direction: curation follows the owner's prior art — Triff.tools'
# compressed-ore planner, its "Ignore low-market-volume
# (Spod/Bezd/Rako/Talas)" exclude set; GPL-3.0-or-later, credit of
# record in THIRD_PARTY_NOTICES.md). GROUP-keyed, so every grade of
# the four carries the class. The class is market liquidity, not
# astrophysics: Spodumain is a classic nullsec ore and the other
# three ARE the whole Abyssal family — the moon tiers stay plain
# families (their processing skills are the tiers) per the owner's
# note that moon "Rare" is less rare than the name implies.
RARE_ORE_GROUPS: frozenset[str] = frozenset(
    {"Spodumain", "Bezdnacine", "Rakovene", "Talassonite"}
)

# The greedy loop's iteration guard (pure defense: each pass satisfies
# exactly one mineral, so a valid solve needs at most one per target).
SOLVE_ITERATION_LIMIT = 10_000


# --- The yield engine ---------------------------------------------------------


def refine_rate(
    *,
    reprocessing: int,
    efficiency: int,
    ore_skill: int,
    rig: str,
    implant: str,
    security: str,
    structure_type: str,
) -> Decimal:
    """The effective reprocessing yield at a character's live skill
    levels, a chosen rig tier, implant, and refinery context (pure).
    NPC stations take the separate branch — no rig, security, or hull
    terms — matching the game's own math; an unknown structure or class
    degrades to 0 bonus, never errors. One terminal quantize at six
    decimal places (the round_half_up convention keeps floors
    deterministic)."""
    rig_bonus = Decimal("0")
    security_multiplier = Decimal("1")
    hull = Decimal("0")
    if structure_type != "station":
        rig_bonus = REFINING_RIG_BONUS.get(rig, Decimal("0"))
        hull = REFINERY_HULL_BONUS.get(structure_type, Decimal("0"))
        if rig_bonus > 0:
            security_multiplier = Decimal("1") + (
                SECURITY_RIG_BONUS.get(security, Decimal("0"))
            )
    rate = (
        (REFINE_BASE + rig_bonus)
        * security_multiplier
        * (Decimal("1") + hull)
        * (Decimal("1") + SKILL_REPROCESSING_RATE * reprocessing)
        * (Decimal("1") + SKILL_REPROCESSING_EFFICIENCY_RATE * efficiency)
        * (Decimal("1") + ORE_SKILL_RATE * ore_skill)
        * (Decimal("1") + IMPLANT_BONUS.get(implant, Decimal("0")))
    )
    if rate > Decimal("1"):
        rate = Decimal("1")
    elif rate < Decimal("0"):
        rate = Decimal("0")
    return rate.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


# --- The rare-class curation ----------------------------------------------------


def rare_excluded(ores: Sequence[OreType]) -> list[OreType]:
    """The catalog less the rare low-market-volume class — the default
    curation every ore surface shares (the 2026-12-10 follow-up: the
    class is out everywhere by default; the plan surfaces' chip opts
    back in with orex=1, and the no-view margins fallback never reads
    it at all — rare ores are not easy to get, so a priced path over
    them would confuse). Pure."""
    return [ore for ore in ores if ore.group_name not in RARE_ORE_GROUPS]


# --- The mix solver's data shapes ----------------------------------------------


@dataclass(frozen=True)
class OreCandidate:
    """One purchasable ore the solver scores: the catalog entry, the
    effective yield the row reprocesses at (per candidate — each ore
    family reads its own Processing skill), the FLOORED per-batch
    mineral amounts, and the pricing/haul facts the objectives read.
    `unit_cost` prices one unit; `batch_volume` is m³ per batch
    (100 × the unit volume); `book_units` is the hub's listed sell
    volume (the depth the pick draws against — None when the caller
    carries no book fact, which reads as plentiful)."""

    ore: OreType
    yield_rate: Decimal
    per_batch: dict[int, int]
    unit_cost: Decimal | None
    batch_volume: Decimal | None
    book_units: int | None = None


@dataclass
class OreRow:
    """One purchased ore in the bill: batches and paste-ready units
    (batches × 100), the line's volume and cost."""

    name: str
    type_id: int
    batches: int
    units: int
    batch_volume: Decimal | None
    unit_cost: Decimal | None


@dataclass
class MineralTotal:
    """One mineral's outcome: the target need, what the bill produces,
    and the surplus or shortfall between them."""

    target: int
    produced: int
    surplus: int
    shortfall: int


@dataclass
class OreSolution:
    """The solved shopping list: purchased rows (name-sorted), per-
    mineral totals over every targeted mineral, the minerals no
    candidate can supply, and the bill's totals — `None` where a
    purchased ore lacks the priced/volume fact (the degrade
    convention: rows stay honest, the sum stays unknown)."""

    rows: list[OreRow] = field(default_factory=list)
    totals: dict[int, MineralTotal] = field(default_factory=dict)
    unmet: list[int] = field(default_factory=list)
    cost_total: Decimal | None = None
    volume_total: Decimal | None = None


def build_candidates(
    ores: Sequence[OreType],
    *,
    reprocessing: int,
    efficiency: int,
    rig: str,
    implant: str,
    security: str,
    structure_type: str,
    skill_levels: Mapping[int, int],
    unit_costs: Mapping[int, Decimal | float | None],
    book_volumes: Mapping[int, int] | None = None,
) -> list[OreCandidate]:
    """Turn catalog entries + the refinery context + the participant's
    skill levels + hub unit prices into solver candidates (pure). The
    owner's grouping requirement is engine-level here: every ore
    refines through its own family's Processing skill (dogma attribute
    790), so each candidate's yield rate is computed AT that family's
    level — `skill_levels` maps skill id → active level, untrained
    families read 0 — and the per-batch yields floor at the candidate's
    own rate BEFORE any multiply (the one place flooring happens).
    Unpriced ores stay candidates — the solver keeps them as a
    mineral's fallback, never a priced ore's rival. `book_volumes`
    (hub_ask_volumes' mapping) carries each ore's hub book; left off,
    every candidate reads book-less and the solver scores exactly as
    the depth-less path did."""
    candidates: list[OreCandidate] = []
    for ore in ores:
        rate = refine_rate(
            reprocessing=reprocessing,
            efficiency=efficiency,
            ore_skill=skill_levels.get(ore.skill_id, 0) if ore.skill_id else 0,
            rig=rig,
            implant=implant,
            security=security,
            structure_type=structure_type,
        )
        per_batch = {
            mineral: int(
                (Decimal(quantity) * rate).to_integral_value(rounding=ROUND_FLOOR)
            )
            for mineral, quantity in ore.yields.items()
        }
        cost = unit_costs.get(ore.type_id)
        candidates.append(
            OreCandidate(
                ore=ore,
                yield_rate=rate,
                per_batch=per_batch,
                unit_cost=Decimal(str(cost)) if cost is not None else None,
                batch_volume=(
                    Decimal(str(BATCH_UNITS * ore.volume))
                    if ore.volume is not None
                    else None
                ),
                book_units=(
                    book_volumes.get(ore.type_id)
                    if book_volumes is not None
                    else None
                ),
            )
        )
    return candidates


def _score(
    candidate: OreCandidate,
    mineral: int,
    strategy: str,
    need: int,
    book_left: Mapping[int, int],
):
    """(rank, score) — rank 0 are full-fact candidates whose remaining
    hub book can cover the pick (or that carry no book fact), rank 1
    the fact-carrying candidates whose book reads thin for this pick,
    rank 2 the fallbacks lacking the strategy's objective fact; the
    strategy score orders within each rank — a uniformly thin or
    bookless field picks exactly as the depth-less solver did — and
    ties keep catalog order through min()'s stability."""
    per_mineral = candidate.per_batch[mineral]
    if strategy == STRATEGY_MIN_HAUL:
        fact = candidate.batch_volume
    else:
        fact = candidate.unit_cost
    if fact is None:
        return (2, Decimal("0"))
    score = fact / per_mineral
    remaining_book = book_left.get(candidate.ore.type_id)
    pick_units = -(-need // per_mineral) * BATCH_UNITS  # the pick's ceil
    if remaining_book is not None and remaining_book < pick_units:
        return (1, score)
    return (0, score)


def solve_ore_mix(
    targets: Mapping[int, int],
    candidates: Sequence[OreCandidate],
    strategy: str = STRATEGY_MIN_COST,
) -> OreSolution:
    """The ore mix satisfying a mineral bill (pure): the prior-art
    greedy repair — the largest-remaining mineral (ties to the smaller
    id) picks the best candidate by strategy-per-unit, buys the ceil'd
    batches, subtracts the floored yields; a mineral nothing yields
    lands in `unmet` and the bill proceeds without it. Book depth is
    the tracked floor (see the module docstring): the hub book draws
    down as the mix buys, a pick it cannot cover demotes the candidate
    within the fact-carrying ranks, and the bill never caps at the
    book — the demand stays whole, the shortfall surfaces in the
    panel's hub column. Zero-remaining targets read as satisfied — an
    empty bill for an empty need."""
    remaining = {
        mineral: need
        for mineral, need in targets.items()
        if need and need > 0
    }
    totals = {
        mineral: MineralTotal(need, 0, 0, need)
        for mineral, need in remaining.items()
    }
    unmet: list[int] = []
    purchases: dict[int, int] = {}
    bought: dict[int, OreCandidate] = {}
    book_left = {
        candidate.ore.type_id: candidate.book_units
        for candidate in candidates
        if candidate.book_units is not None
    }
    guard = 0
    while remaining:
        guard += 1
        if guard > SOLVE_ITERATION_LIMIT:
            break
        main = min(remaining, key=lambda m: (-remaining[m], m))
        contenders = [c for c in candidates if c.per_batch.get(main, 0) > 0]
        if not contenders:
            unmet.append(main)
            del remaining[main]
            continue
        best = min(
            contenders,
            key=lambda c: _score(c, main, strategy, remaining[main], book_left),
        )
        per_main = best.per_batch[main]
        batches = -(-remaining[main] // per_main)  # ceil
        purchases[best.ore.type_id] = (
            purchases.get(best.ore.type_id, 0) + batches
        )
        bought[best.ore.type_id] = best
        if best.ore.type_id in book_left:
            book_left[best.ore.type_id] -= batches * BATCH_UNITS
        for mineral, per_batch in best.per_batch.items():
            if mineral in remaining and per_batch > 0:
                remaining[mineral] = max(
                    0, remaining[mineral] - batches * per_batch
                )
        remaining = {m: need for m, need in remaining.items() if need > 0}

    solution = OreSolution()
    for type_id in sorted(purchases, key=lambda t: bought[t].ore.name):
        candidate = bought[type_id]
        batches = purchases[type_id]
        solution.rows.append(
            OreRow(
                name=candidate.ore.name,
                type_id=type_id,
                batches=batches,
                units=batches * BATCH_UNITS,
                batch_volume=candidate.batch_volume,
                unit_cost=candidate.unit_cost,
            )
        )
        for mineral, per_batch in candidate.per_batch.items():
            if mineral in totals:
                totals[mineral].produced += batches * per_batch
    for _mineral, total in totals.items():
        total.surplus = max(0, total.produced - total.target)
        total.shortfall = max(0, total.target - total.produced)
    solution.totals = totals
    solution.unmet = sorted(unmet)
    if solution.rows:
        costs = [
            row.unit_cost * row.units
            for row in solution.rows
            if row.unit_cost is not None
        ]
        if len(costs) == len(solution.rows):
            solution.cost_total = sum(costs)
        volumes = [
            row.batch_volume * row.batches
            for row in solution.rows
            if row.batch_volume is not None
        ]
        if len(volumes) == len(solution.rows):
            solution.volume_total = sum(volumes)
    return solution


def ore_multibuy_lines(solution: OreSolution) -> list[tuple[str, int]]:
    """The ore bill's paste rows for the in-game multibuy window:
    (name, units), name-sorted — the same shape multibuy_lines gives
    the acquisition table."""
    return sorted((row.name, row.units) for row in solution.rows)


def mineral_unit_costs(candidates: Sequence[OreCandidate]) -> dict[int, Decimal]:
    """#188's fifth basis's ore side: the cheapest per-mineral unit
    cost over the priced candidates — for each batch, its cost
    (unit_cost × the 100 units) spread across the minerals it yields
    (batch_cost ÷ per-batch yield), minimum per mineral (pure). Keys
    are mineral type ids by construction, so the basis application
    composes by dictionary presence: non-mineral terminators never
    see an ore side at all."""
    costs: dict[int, Decimal] = {}
    for candidate in candidates:
        if candidate.unit_cost is None:
            continue
        batch_cost = candidate.unit_cost * BATCH_UNITS
        for mineral, per_batch in candidate.per_batch.items():
            if per_batch <= 0:
                continue
            unit = batch_cost / per_batch
            if mineral not in costs or unit < costs[mineral]:
                costs[mineral] = unit
    return costs


def ore_multibuy_body(solution: OreSolution) -> str:
    """The ore multibuy export as its paste body: one `Item Name<TAB>
    Quantity` line per row, no header or footer."""
    return "".join(
        f"{name}\t{quantity}\n" for name, quantity in ore_multibuy_lines(solution)
    )


def default_refiner(
    roster: Sequence[tuple[int, str]],
    levels_by_char: Mapping[int, Mapping[int, int]],
) -> int | None:
    """The roster's most-trained reprocessor — the default refiner pick
    (the 2026-12-10 owner direction: the character with the
    reprocessing skills and the implant refines): highest Reprocessing
    level, then Reprocessing Efficiency, ties name-ascending for
    determinism. A character trains by holding either skill at all —
    Efficiency cannot exist without Reprocessing IV, so the gate
    catches every real sheet. None when nobody on the roster trains
    reprocessing; the callers fall back to their own previous default
    (pure)."""
    trained = [
        (character_id, name)
        for character_id, name in roster
        if levels_by_char.get(character_id, {}).get(SKILL_REPROCESSING, 0) > 0
        or levels_by_char.get(character_id, {})
        .get(SKILL_REPROCESSING_EFFICIENCY, 0)
        > 0
    ]
    if not trained:
        return None

    def rank(entry: tuple[int, str]):
        character_id, name = entry
        levels = levels_by_char.get(character_id, {})
        return (
            -levels.get(SKILL_REPROCESSING, 0),
            -levels.get(SKILL_REPROCESSING_EFFICIENCY, 0),
            name,
        )

    return min(trained, key=rank)[0]
