"""The planner calculation engine (M4) and chain resolver (M5): run
math, material adjustment, job time, install cost, and copy time per
blueprint — and the recursive BOM explosion that turns one target into
the phased chain both planner pages render.

Layout: the sections above the orchestrators are PURE (no DB, no
framework) so the golden-value tests run hermetic; the orchestrators
below compose the bulk catalog reads (app/industry.py), the facility
registry (app/facilities.py), and the synced world data into one
ChainPlan — the resolved, enriched chain.

Multiplier provenance (pinned from live sources, the facilities.py
pattern — a CCP balance pass is a table edit, never a code change):

- Skill→time: live ESI dogma 2026-11-23. Industry (3380) carries dogma
  attribute 440 (manufacturingTimeBonus) −4%/level, manufacturing only;
  Advanced Industry (3388) carries attribute 1961
  (advancedIndustrySkillIndustryJobTimeBonus) −3%/level on ALL industry
  job times — its dogma effects name manufacturing, copying, invention,
  and TE/ME research. Reactions (45746) carries attribute 2660
  (reactionTimeBonus) −4%/level, reactions only — the M4 pin "reactions
  are absent (no skill reduces them)" corrected 2026-12-04 by the live
  close: 3.0h × 0.80 (Reactions 5) × 0.75 (Tatara) × 0.76 (T2 reactor
  rig, lowsec) = 1.368h/run matching the clean 1-run live jobs.
  Bonuses stack multiplicatively: Industry 5 + Advanced Industry 5 =
  0.80 × 0.85 = 0.68 (the reference model's max-skills scenario, now
  confirmed rather than assumed). The deliberate M4 pick: ACTIVE skill
  levels (implants/boosters included — what gameplay math sees).
- Facility hull/rig/security multipliers: app/facilities.py (live ESI
  dogma 2026-11-23).
- Install cost (the composition pinned by the owner's live panel
  2026-12-10 — an Algos job at Amamake - Police Weapons Facility):
  basis = EIV (Estimated Item Value) = Σ base quantity × adjusted
  price × runs, the UN-ME-adjusted SDE quantities (the M4 Typhoon
  hand-check's basis survives under the game's own name); gross = EIV
  × system cost index × (1−FW) × hull cost role (the −30% Faction
  Warfare bonus for structures in FW space — membership DERIVED from
  the synced /fw/systems/ snapshot, facilities.fw_system_ids, and
  facilities.FACTION_WARFARE_COST_BONUS; the
  role is the hull's cost multiplier, Sotiyo ×0.95); taxes = EIV ×
  (facility tax + the 4% SCC surcharge) — taxes read EIV DIRECTLY,
  never the bonused gross; total = gross + taxes. The hand-check:
  EIV 1,696,391, index 9.32%, FW −30%, Sotiyo role −5%, tax 0.75%,
  SCC 4% → gross 105,127, taxes 80,579, total 185,706 — exact (the
  SCC pin of record; if a panel disagrees, the fix is here).
- Rounding: materials round half-up ONCE, at the end of the multiplier
  chain (the SDE math rule), with a floor of one unit per run; job
  time rounds to the second at the end of its chain.
"""

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .facilities import (
    FACTION_WARFARE_COST_BONUS,
    HULL_BONUSES,
    SCC_SURCHARGE,
    RegistrationRow,
    RigFit,
    effective_rig_percent,
    family_factors,
    lab_te_percent,
    reactor_classes_serviced,
)
from .industry import (
    BlueprintRow,
    ChainMaterial,
    MaterialSource,
    RecipeHeader,
    active_skill_levels,
    activity_materials,
    activity_skills,
    adjusted_prices,
    cost_index,
    material_categories,
    material_source_stock,
    owned_blueprints_for_types,
    product_families,
    reactor_families,
    recipe_headers,
    select_material_sources,
    type_names,
)
from .invention import (
    DECRYPTORS,
    INVENTION_CONFIDENCE_DEFAULT,
    InventionFacts,
    InventionPlan,
    InventionRecipe,
    choose_source,
    invented_blueprint,
    invention_facts,
    invention_recipes,
    plan_invention,
)
from .models import BuildPlanNode, Character

# --- Skill→time multipliers (the M4 data table) -------------------------------

SKILL_INDUSTRY = 3380
SKILL_ADVANCED_INDUSTRY = 3388
SKILL_REACTIONS = 45746

ACTIVITY_SKILL_MAPPING: dict[str, dict[int, float]] = {
    # per-level fractional reductions; see module docstring for provenance.
    "manufacturing": {SKILL_INDUSTRY: 0.04, SKILL_ADVANCED_INDUSTRY: 0.03},
    "copying": {SKILL_ADVANCED_INDUSTRY: 0.03},
    "invention": {SKILL_ADVANCED_INDUSTRY: 0.03},
    "reactions": {SKILL_REACTIONS: 0.04},
}

# SDE activity id → registry activity key (the catalog speaks SDE).
SDE_ACTIVITY_KEYS = {1: "manufacturing", 11: "reactions"}

# Hull bonus keys by effect (facilities.HULL_BONUSES): reactions read
# the refinery's reaction_time, everything else the EC time bonus.
_HULL_TIME_KEYS: dict[str, tuple[str, ...]] = {
    "reactions": ("reaction_time",),
    "manufacturing": ("time",),
    "copying": ("time",),
    "invention": ("time",),
}


# --- Pure engine (hermetic — no DB past this line until the orchestrator) -----


def runs_for_units(units: int, products_per_run: int) -> int:
    """Runs needed to build `units` of a commodity yielding
    `products_per_run` per run: ⌈units ÷ products-per-run⌉ (the
    commodity-first run math — computed, never asked)."""
    if products_per_run <= 0:
        return 0
    return math.ceil(units / products_per_run)


def job_count(runs: int, max_production_limit: int | None) -> int:
    """Jobs the runs split into, bounded by the blueprint's max
    production limit per job (the game's ~30-day ceiling). No limit row
    means a single job. M9's even deliver-together split is scheduling;
    M4 just counts the jobs."""
    if runs <= 0:
        return 0
    if max_production_limit is None or max_production_limit <= 0:
        return 1
    return math.ceil(runs / max_production_limit)


def round_half_up(value: Decimal | float) -> int:
    """Round half away from zero at the end of a multiplier chain (the
    SDE math rule — Decimal, so a chain landing exactly on .5 rounds up
    deterministically)."""
    return int(Decimal(str(value)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def skill_time_multiplier(activity_key: str, levels: dict[int, int]) -> float:
    """One character's time multiplier for an activity from their active
    skill levels: every mapped skill's per-level reduction, stacking
    multiplicatively (Industry 5 + Advanced Industry 5 = 0.68)."""
    multiplier = Decimal("1")
    for skill_id, per_level in ACTIVITY_SKILL_MAPPING.get(activity_key, {}).items():
        level = levels.get(skill_id, 0)
        multiplier *= Decimal("1") - Decimal(str(per_level)) * level
    return float(multiplier)


def facility_material_multiplier(structure_type: str) -> float:
    """The hull's material-consumption multiplier (ECs ×0.99); stations
    and refineries without a material bonus read 1.0."""
    return HULL_BONUSES.get(structure_type, {}).get("material", 1.0)


def facility_time_multiplier(structure_type: str, activity_key: str) -> float:
    """The hull's job-time multiplier for an activity: refineries read
    their reaction_time (Tatara ×0.75), ECs and everything else the
    general time bonus (Azbel ×0.80)."""
    bonuses = HULL_BONUSES.get(structure_type, {})
    for key in _HULL_TIME_KEYS.get(activity_key, ("time",)):
        if key in bonuses:
            return bonuses[key]
    return 1.0


def facility_cost_multiplier(structure_type: str) -> float:
    """The hull's install-cost multiplier (ECs ×0.97/×0.96/×0.95)."""
    return HULL_BONUSES.get(structure_type, {}).get("cost", 1.0)


# Per-family tax dials (#436's tax-granularity rounds): a node's
# family can override its activity's standard rate when the structure
# sets the dial — capital-ship manufacturing reads Manufacturing
# (Capitals), each reaction class reads its own dial. CAPITAL SHIPS
# ONLY for the capitals dial (the shipyard's jobs; capital COMPONENTS
# build at the Manufacturing Plant's standard rate) — a live-verified
# boundary like the ship-rig splits. Unset (None) falls back to the
# registration's standard rate.
_FAMILY_TAX_DIALS: dict[str, str] = {
    "ship-capital": "mfg_capitals",
    "reactor-composite": "rxn_composite",
    "reactor-hybrid": "rxn_hybrid",
    "reactor-biochemical": "rxn_biochemical",
}


def node_tax_rate(
    registration: RegistrationRow | None, family: str | None
) -> float | None:
    """The node's install-tax rate: the family's dial when the
    structure sets one, else the activity registration's standard
    rate (None = NPC-set)."""
    if registration is None:
        return None
    dial = _FAMILY_TAX_DIALS.get(family or "")
    if dial is not None:
        rate = registration.dials.get(dial)
        if rate is not None:
            return rate
    return registration.tax_rate


def pinned_rig_fits(pin: Mapping | None) -> list[RigFit] | None:
    """A facilities_json pin's frozen rig set as RigFits — None for
    legacy pins (no "rigs" key; their tier strings resolve through the
    legacy constants instead). Pre-fold pins lack refine_base (the
    reprocessing decode post-dates them) and read it as 0."""
    pin = pin or {}
    if "rigs" not in pin:
        return None
    fits: list[RigFit] = []
    for rig in pin["rigs"]:
        facts = dict(rig)
        facts["security"] = dict(facts.get("security") or {})
        facts.setdefault("refine_base", 0.0)
        fits.append(RigFit(**facts))
    return fits


def pinned_family_factors(
    pin: Mapping | None, activity: str
) -> tuple[dict[str, tuple[float, float]], tuple[float, float]]:
    """(family → (ME%, TE%), the default for families the map does not
    carry) from one facilities_json pin — the frozen-at-export read
    the re-deal and the scheduler bill pinned-plan nodes with.

    New-shape pins (#436) carry the decoded rig set frozen at export:
    identity plus the effect bases and the rig's OWN security
    modifiers, so an SDE re-balance never moves an exported plan. The
    map covers only the trusted families; nodes that classify to no
    family read the 0 default — the conservative walk, exactly as the
    export billed.

    Legacy pins (no "rigs" key) keep their exported single-tier
    behavior verbatim: the generic tier percent is the DEFAULT for
    every node, classified or not — the number the export computed
    with."""
    pin = pin or {}
    security_class = pin.get("security_class") or ""
    fits = pinned_rig_fits(pin)
    if fits is None:
        return {}, (
            effective_rig_percent(
                activity, "me", pin.get("me_rig") or "none", security_class
            ),
            effective_rig_percent(
                activity, "te", pin.get("te_rig") or "none", security_class
            ),
        )
    return family_factors(fits, security_class), (0.0, 0.0)


def pinned_lab_te_percent(pin: Mapping | None, activity: str) -> float:
    """The pinned-plan twin of facilities.lab_te_percent: the lab
    rig TE for one lab activity ("copy" | "invention") off a
    facilities_json pin — the frozen-at-export read the persisted
    scheduler and the detail's readouts bill with. New-shape pins
    (#436) carry the decoded rig set, lab families included; legacy
    pins keep their exported tier verbatim through
    pinned_family_factors' legacy branch — copying never carried a
    rig effect (the recorded boundary held the old model back), and
    invention's tier was decoded but unapplied, so a legacy invention
    pin now bills its recorded tier (#442's six-job proof made it
    live). No pin at all reads 0 — the honest drift answer."""
    family_map, default = pinned_family_factors(pin, activity)
    return family_map.get(activity, default)[1]


def adjusted_material_quantity(
    base_qty: int,
    runs: int,
    *,
    me_percent: int,
    hull_material: float,
    rig_me_percent: float,
    max_production_limit: int | None = None,
    job_sizes: Sequence[int] | None = None,
) -> int:
    """One material's required quantity across the node's jobs — the
    game's rule, pinned live on plan 2's Particle Accelerator Unit
    install quote (the owner's 2026-12-16 four-run-count series,
    twelve points exact):

        per job:  max(job_runs, ceil(job_runs × base × (1−ME/100)
                                    × hull × (1−rig/100)))
        per node: the sum over the node's jobs — the dealt run sizes
                  when the caller knows them (#378: the deal is a
                  scheduling decision and the bill follows it), else
                  the blueprint's max production limit splitting full
                  jobs plus a remainder

    The game rounds PER JOB — once, ceiling, over the job's whole
    bill — and never lets a material fall below one per run. The PAU
    series at ME 10 on the Sotiyo (×0.99 hull, ×0.962 T1 rig lowsec —
    factor exactly 6/7): Crystalline Carbonide (base 31) reads
    27/266/665/1329 at 1/10/25/50 runs and Fullerides (base 11) reads
    10/95/236/472 — every point ceil(runs × base × 6/7) — while the
    base-1 Hypersynaptic Fibers read exactly the run count (the
    one-per-run floor). The #332-era per-run rounding read
    1350/450 — wrong in both directions across materials.

    #332's Guidance Systems pin (60 for two 10-run jobs at ME 2) is
    the SAME rule on a quote without the rig's discount:
    2 × ceil(10 × 3 × 0.98 × 0.99) = 60 — the per-run "fix" that
    reproduced it was the right number for the wrong reason (the
    rig wasn't in that quote). The factor chain — ME × hull × rig —
    is correct and re-confirmed by the twelve-point series.

    `job_sizes` (the dealt shape — the scheduler's actual run sizes)
    OVERRIDES the even split: the bill sums the per-job roundings
    over exactly the jobs the deal deals, so the acquisition covers
    the shape the install sheets name (the PAU drift of record: one
    50-run job bills 1,329/472 while the dealt ten 5-run jobs bill
    1,330/480 — the game's own numbers at both shapes). Sizes whose
    sum trails `runs` bill what they cover (the convergence loop
    re-deals over the re-resolved chain, so the stable pass never
    carries a trailing shape); the split-superadditivity invariant
    guarantees the ragged shape never reads below the single-job
    bill."""
    if runs <= 0 or base_qty <= 0:
        return 0
    factor = (
        (Decimal("1") - Decimal(me_percent) / 100)
        * Decimal(str(hull_material))
        * (Decimal("1") - Decimal(str(rig_me_percent)) / 100)
    )

    def _job(job_runs: int) -> int:
        need = math.ceil(Decimal(base_qty) * job_runs * factor)
        # One per run: ME never reduces a consumable below the run count.
        return max(job_runs, need)

    if job_sizes:
        return sum(_job(size) for size in job_sizes if size > 0)
    limit = (
        max_production_limit
        if max_production_limit and max_production_limit > 0
        else runs
    )
    full_jobs, remainder = divmod(runs, limit)
    total = full_jobs * _job(limit)
    if remainder:
        total += _job(remainder)
    return total


def job_time_seconds(
    duration_seconds: int,
    runs: int,
    *,
    te_percent: int,
    structure_type: str,
    activity_key: str,
    rig_te_percent: float,
    skill_multiplier: float = 1.0,
) -> int:
    """One job's duration: per-run duration × runs × (1−TE/100) × hull
    time × (1−rig/100) × skill multiplier, rounded to the second at the
    end of the chain."""
    product = (
        Decimal(duration_seconds)
        * runs
        * (Decimal("1") - Decimal(te_percent) / 100)
        * Decimal(str(facility_time_multiplier(structure_type, activity_key)))
        * (Decimal("1") - Decimal(str(rig_te_percent)) / 100)
        * Decimal(str(skill_multiplier))
    )
    return max(1, round_half_up(product))


def copy_time_seconds(
    copy_duration_seconds: int,
    runs: int,
    *,
    structure_type: str,
    skill_multiplier: float = 1.0,
    lab_rig_te_percent: float = 0.0,
) -> int:
    """Copying `runs` total copy runs of a blueprint (#450's
    licensed-keyed model, decoded from the synced job history — 22 of
    23 jobs exact):

        copy_time = a5 × 0.75 × licensed_runs_per_copy × BPC_count
                    × hull × skill × (1 − lab_rig_te)

    The time is LINEAR in licensed × BPC count — the total copy runs —
    so the single `runs` parameter carries their product and the BPC
    split is a placement choice, never a time choice (a 10-run BPC and
    ten 1-run BPCs cost the same). The 0.75 is the RIG-FREE base
    (#442's resolution: the old mpl-keyed table's 0.465-effective
    constant was 0.75 × 0.62 with the measurement Sotiyo's XL-Set
    Laboratory Optimization ABSORBED — six synced invention jobs pin
    that rig's TE live, and the copy constant never shifted across
    the fit's window, so the base and the rig term split here and
    compose back to 0.465 at that fit). The mpl-keyed table this
    replaces (industry.COPY_TIME_MPL_FACTORS, the historical record)
    encoded the measurement jobs' licensed settings — billing a 1-run
    BPC of an mpl-40 blueprint 10× its real cost and a 40-run BPC 4×
    under. Blueprint TE does not apply to copy jobs.

    Live-history pins (the fitted Sotiyo: hull 0.70, AI-5 0.85, the
    lab rig −38% at lowsec → 0.465-effective): CTR 10 BPCs @ 10
    licensed = 177,072s; AIPS/LSBU 10 @ 25 = 99,603s; Thrasher 20 @
    2 = 79,682s; LSBU 7 @ 25 = 69,722s; the December 1-licensed jobs
    (Station Container 10 @ 1 = 3,320s, Scourge Torpedo 1 @ 1 =
    199s, Hammerhead I 6 @ 1 = 797s) — all exact."""
    product = (
        Decimal(copy_duration_seconds)
        * Decimal("0.75")
        * runs
        * Decimal(str(facility_time_multiplier(structure_type, "copying")))
        * Decimal(str(skill_multiplier))
        * (Decimal("1") - Decimal(str(lab_rig_te_percent)) / 100)
    )
    return max(1, round_half_up(product))


def invention_attempt_seconds(
    invention_duration_seconds: int,
    *,
    structure_type: str,
    skill_multiplier: float = 1.0,
    lab_rig_te_percent: float = 0.0,
) -> int:
    """One invention attempt's duration (#442's wired window,
    live-pinned by the six synced invention jobs at the fitted
    Sotiyo — the resolution's proof, four decimals):

        attempt = a8 × hull × skill × (1 − lab_rig_te)

    The jobs: Algos a8 96,000 × 0.70 × 0.85 × 0.62 = 35,414 per
    attempt (the 2-attempt job read 70,828 exactly); Hammerhead I
    a8 15,900 → 5,866 (the four 1-attempt jobs read 5,865–5,866 —
    the game's own rounding edge at .51; the 8-attempt job read
    46,923 against the model's 46,924, the same sub-second noise).
    0.62 is the XL-Set Laboratory Optimization
    I's decoded −38% at lowsec — the same rig the copy base's 0.75
    composes with (#450). Both invention surfaces displayed raw SDE
    a8 before this — ~2.7× reality at that fit."""
    product = (
        Decimal(invention_duration_seconds)
        * Decimal(str(facility_time_multiplier(structure_type, "invention")))
        * Decimal(str(skill_multiplier))
        * (Decimal("1") - Decimal(str(lab_rig_te_percent)) / 100)
    )
    return max(1, round_half_up(product))


@dataclass
class InstallCost:
    """Install cost for the plan's jobs. `base_value` is the EIV — Σ
    base_qty × adjusted_price over priced inputs, the composition the
    2026-12-10 Algos hand-check pins (see the module docstring);
    `gross` is the index-and-bonus-scaled basis (EIV × index × (1−FW)
    × hull cost role) and `taxes` the EIV-read surcharges (facility
    tax + the 4% SCC), total = gross + taxes. `total` (with its parts)
    is None whenever the inputs are missing (no synced cost index for
    the system, or unpriced materials) — the readout degrades, never
    crashes."""

    total: float | None
    base_value: float | None  # the EIV: Σ base_qty × adjusted_price
    system_index: float | None
    priced_types: int
    missing_types: int
    gross: float | None = None
    taxes: float | None = None


def install_cost(
    base_quantities: dict[int, int],
    prices: dict[int, float | None],
    *,
    system_index: float | None,
    structure_type: str,
    tax_rate: float | None,
    fw_space: bool = False,
) -> InstallCost:
    """The in-game job-cost composition (pinned by the 2026-12-10
    Algos hand-check — the module docstring's pin of record): gross =
    EIV × system cost index × (1−FW when flagged) × hull cost role;
    taxes = EIV × (facility tax + the 4% SCC surcharge), reading EIV
    DIRECTLY, never the bonused gross; total = gross + taxes. The EIV
    bills the UN-ME-adjusted SDE quantities. Materials without a
    synced adjusted price count as missing and force the total (and
    its parts) to None; an NPC-set tax (None) reads 0 — the SCC keeps
    applying at every facility."""
    base_value = Decimal("0")
    priced = missing = 0
    for type_id, quantity in base_quantities.items():
        price = prices.get(type_id)
        if price is None:
            missing += 1
            continue
        priced += 1
        base_value += Decimal(quantity) * Decimal(str(price))
    total: float | None = None
    gross: float | None = None
    taxes_total: float | None = None
    if system_index is not None and missing == 0 and (priced or not base_quantities):
        # No materials at all bills zero (a recipe with an empty material
        # list is not missing price data).
        fw = (
            Decimal("1") - Decimal(str(FACTION_WARFARE_COST_BONUS))
            if fw_space
            else Decimal("1")
        )
        gross = float(
            base_value
            * Decimal(str(system_index))
            * fw
            * Decimal(str(facility_cost_multiplier(structure_type)))
        )
        taxes_total = float(
            base_value
            * (
                Decimal(str(tax_rate if tax_rate is not None else 0))
                + Decimal(str(SCC_SURCHARGE))
            )
        )
        total = gross + taxes_total
    return InstallCost(
        total=total,
        base_value=float(base_value) if priced else None,
        system_index=system_index,
        priced_types=priced,
        missing_types=missing,
        gross=gross,
        taxes=taxes_total,
    )


def select_blueprint(owned: list[BlueprintRow]) -> BlueprintRow | None:
    """The blueprint the calculation runs against: originals first
    (unlimited runs makes an original strictly more capable at equal
    ME/TE), then best ME, ties broken by TE, then item id. The full
    multi-copy selection policy stays parked for M5 (open question of
    record); this default matches the build-plan mockup's "best-ME"
    wording."""
    if not owned:
        return None
    return min(
        owned,
        key=lambda row: (
            0 if row.is_original else 1,
            -row.material_efficiency,
            -row.time_efficiency,
            row.item_id,
        ),
    )


def bpc_pool_runs(owned: list[BlueprintRow]) -> int:
    """Total remaining runs across every owned copy of the type — the
    run-coverage number that drives M5/M9 copy planning when no
    original exists."""
    return sum(row.runs or 0 for row in owned if not row.is_original)


def bpc_capacities_for(
    has_original: bool,
    owned: list[BlueprintRow],
    overlay: InventionPlan | None,
) -> tuple[int, ...] | None:
    """The deal's copy-capacity pool for one node (issue #333): the
    actual owned copies' runs (largest first) when any are held; while
    invention is pending with nothing owned yet, the overlay's
    PROJECTED shape stands in — successes_needed copies at
    runs_per_success each — so the split sizes minimal jobs against the
    physical shape the loop is buying (2 × 10 for a 20-run target),
    never the bare slot pool (which dealt 10 two-run jobs against zero
    copies on the live plan 1). None keeps the slot-bound deal: an
    original held (the copy track owns parallelism) or nothing held
    with no overlay (the missing-blueprint surface owns that state)."""
    if has_original:
        return None
    if owned:
        return tuple(
            sorted(
                (row.runs for row in owned if row.runs is not None and row.runs >= 0),
                reverse=True,
            )
        )
    if (
        overlay is not None
        and overlay.runs_per_success > 0
        and overlay.successes_needed > 0
    ):
        return (overlay.runs_per_success,) * overlay.successes_needed
    return None


@dataclass
class PlanMaterial:
    """One build input of a node: the SDE per-run quantity, the required
    quantity adjusted for the node's ME/rig/hull at its runs, split by
    whether it is itself buildable (the chain-continuation signal)."""

    type_id: int
    name: str
    base_qty: int  # SDE quantity per run
    required_qty: int  # adjusted for ME/rig/hull at the node's runs
    buildable: bool
    category_name: str | None = None
    group_name: str | None = None


# --- Chain resolver (M5: recursive BOM explosion → phases) ----------------------
#
# Pure like the engine above: the walk consumes an in-memory ChainCatalog
# (bulk-read by the orchestrators below) and produces the phase tree the
# chain-view surfaces render. Structural rules of record:
#
# - Level-by-level aggregation from the target (the executable spec,
#   reference/chain_expand.py's aggregated_phases): same-type demands
#   merge within a level, then round runs once — never per parent (the
#   Typhoon chain's RCF 8→7 runs saving), and never across levels (the
#   Charon chain's recurring commodities: one node per (type, phase)
#   occurrence, runs rounded per occurrence).
# - Phases count up in build order: the final all-terminal level is
#   phase 0, the target is phases[-1]. A level's rows mix buildables and
#   terminators whenever a recipe takes both (the Typhoon's direct
#   minerals sit well above phase 0).
# - Cycle detection is mandatory (reference/CENSUS.md: 51 cycles in the
#   mfg+reaction producer graph, mostly self-referential structure
#   arrays): a material that sits on a producer-graph cycle AND was
#   already expanded at or above the consumer's level is a back-edge —
#   rendered as a flagged terminal row one phase below the consumer,
#   recorded in ChainResult.cycles, never recursed, never counted as a
#   raw to acquire. Non-cyclic recurrence (the Charon's PO at two
#   phases) is never cut — cyclic status is what tells them apart.
# - Quantities adjust per node when ChainAdjustments carries the pool's
#   blueprint ME and the facility material multipliers; with no
#   adjustments the walk is exactly the unadjusted golden shape the
#   chain documents pin (the functional diff harness runs it that way).


@dataclass
class ChainCatalog:
    """The recipe closure for one walk, bulk-read upfront: producer
    headers and per-run material lists keyed by PRODUCT type id (the
    prefer-published producer choice is already applied by the read),
    plus the name map covering terminators (which have no header row).
    Types absent from `headers` are terminators."""

    headers: dict[int, RecipeHeader]
    materials: dict[int, list[ChainMaterial]]
    names: dict[int, str]


@dataclass
class ChainAdjustments:
    """Per-node multiplier inputs the walk applies when demanding
    inputs: the pool's blueprint ME per product type, and per activity
    the facility's (hull material multiplier, family → rig ME percent)
    — kept separate so the walk's arithmetic is identical to M4's
    material chain (one Decimal rounding at the end). Empty (the
    default) is the unadjusted golden walk — ME 0, no facility.

    `job_splits` (#378) overrides a node's job shape for the BILL:
    (type_id, level) → the dealt run sizes. The deal is a scheduling
    decision and the bill follows it — the per-job roundings sum over
    exactly the jobs the install sheets name. Absent keys keep the
    even max-production-limit split (the pre-deal calculated page's
    fallback); the level key is the phase key's mirror (phase =
    depth−1−level), stable across the converge-at-export passes."""

    me_percent: dict[int, int] = field(default_factory=dict)
    # Per-activity facility factors for the walk (#436: per PRODUCT
    # FAMILY): activity → (hull material multiplier, family → ME
    # percent). The family keys are the classification's — ship /
    # drone / component-* for manufacturing, reactor-* for reactions —
    # and a family no fitted rig covers simply reads absent (no
    # discount, the conservative direction: the bill errs high, never
    # short).
    material_factors: dict[str, tuple[float, dict[str, float]]] = field(
        default_factory=dict
    )
    # The classification maps (#436): node product type → rig family,
    # manufacturing side (category/group classification) and reaction
    # side (the formula's reactor class) separately.
    product_families: Mapping[int, str | None] = field(default_factory=dict)
    reactor_families: Mapping[int, str | None] = field(default_factory=dict)
    job_splits: Mapping[tuple[int, int], Sequence[int]] | None = None


@dataclass
class NodeDemand:
    """One of a node's material demands at its runs: the SDE per-run
    quantity (un-adjusted — what install cost bills) and the required
    quantity after the node's ME and facility multipliers."""

    type_id: int
    base_qty: int
    required_qty: int


@dataclass
class NodeCalculation:
    """The enrichment layer over one buildable node (filled by
    chain_plan, None from the pure walk): blueprint selection and
    ME/TE, the adjusted material rows, un-skilled time at the facility,
    install cost, and the pool-stock coverage of the node's own type."""

    me: int
    te: int
    selected: BlueprintRow | None
    has_original: bool
    bpc_pool_runs: int | None  # None: an original is owned (unlimited)
    materials: list[PlanMaterial]  # adjusted quantities, names, categories
    base_quantities: dict[int, int]  # UN-adjusted (install cost)
    job_seconds: int  # one job at facility + best gate-holder
    total_seconds: int  # every job, serial
    install: InstallCost
    holds_gate: bool  # any participant holds the blueprint's skills
    on_hand: int | None  # pool stock for the node's type
    coverage: float | None  # on_hand ÷ qty, uncapped
    has_buildable_inputs: bool  # any demand is itself a chain node
    inputs_ready: bool  # every terminator demand covered by pool stock
    # The pool's per-copy run counts, largest first (issue #219): the
    # copy-bound concurrency basis — a node's parallel jobs are its
    # distinct copies, never the slot pool alone. None: an original is
    # owned (the copy track owns extendable parallelism there).
    bpc_capacities: tuple[int, ...] | None = None
    # The blueprint type's demanded runs AGGREGATED across the chain
    # (a recurring commodity is several nodes drawing one pool — the
    # runs-short check compares the pool against the aggregate, never
    # one phase's share alone). None: an original is owned.
    bp_demand_runs: int | None = None
    # Rule 0's pool read for original-held nodes (the owner's plan-9
    # find, 2026-12-23): the owned copies' total runs of the type —
    # the stock the copy layer nets before provisioning, so the
    # calculated page can identify it beside the BPO. None for
    # BPC-only nodes (bpc_pool_runs already carries the same sum
    # there, and the runs-short gate owns its semantics).
    owned_copy_runs: int | None = None
    # One run at the facility, un-skilled — the wave scheduler's
    # per-character duration basis (each assignee's multiplier applies
    # at their own jobs). Default 0: the export's snapshot rebuild
    # carries no time basis (the persisted scheduler re-derives from
    # the SDE mirror and the pinned facility facts).
    per_run_seconds: int = 0
    # #443's walk-side service gate: the reactor CLASS key the node's
    # reaction runs in when the pinned reactions facility carries no
    # permitting service module ("reactor-composite" et al.), else None
    # — gated nodes can never install at that facility (the skill-gate
    # pattern: a distinct state, remediation by facility change or
    # purchase, never a dead node). Manufacturing/copying/invention
    # read None unconditionally: their activities install by default.
    service_gate: str | None = None


@dataclass
class ChainNode:
    """One commodity occurrence in the chain: the unit is (type, phase)
    — a recurring commodity is several nodes. `runs` is None on
    terminal rows (raw materials and cycle cuts); `cycle` marks a row
    created by a broken back-edge."""

    type_id: int
    name: str
    phase: int
    qty: int  # required units, merged within the phase
    runs: int | None
    jobs: int
    activity_id: int | None
    blueprint_type_id: int | None
    products_per_run: int  # 0 on terminal rows
    max_production_limit: int | None
    is_target: bool
    cycle: bool
    blueprint_name: str | None = None
    group_name: str | None = None  # invGroups name (the phase display name)
    demands: list[NodeDemand] = field(default_factory=list)
    calc: NodeCalculation | None = None
    # The billed job shape (#378): the dealt run sizes when the walk
    # carried a job-split override for this node, else None — the even
    # max-production-limit split (job_count's rule). The surfaces that
    # bill materials read the demands; this field names the shape they
    # were billed at (the deal's own sizes when convergence held).
    job_sizes: tuple[int, ...] | None = None

    @property
    def buildable(self) -> bool:
        return self.runs is not None


@dataclass
class ChainPhase:
    """One dependency layer, counting up in build order (phase 0 = the
    final all-terminal level)."""

    phase: int
    nodes: list[ChainNode]

    @property
    def total_runs(self) -> int:
        return sum(node.runs or 0 for node in self.nodes)

    @property
    def total_jobs(self) -> int:
        return sum(node.jobs for node in self.nodes)

    @property
    def activity_ids(self) -> list[int]:
        """The distinct producing activities among the phase's buildable
        nodes (a phase can mix manufacturing and reactions)."""
        return sorted({node.activity_id for node in self.nodes if node.activity_id})


@dataclass
class CycleBreak:
    """One broken back-edge: the consumer whose expansion was cut, the
    cyclic material it demanded, the phase the flagged row landed on,
    and the demand quantity. Surfaced, never silently truncated; names
    filled by chain_plan."""

    consumer_type_id: int
    material_type_id: int
    phase: int
    qty: int
    consumer_name: str | None = None
    material_name: str | None = None


@dataclass
class RawTotal:
    """One chain terminator summed across every phase — the
    raw-material acquisition table's row. `on_hand` (the pool
    measurement) and the category/group classification are filled by
    chain_plan; None marks the pure walk. `purchase` marks a
    pre-render purchase line (#211): a purchase-marked node's
    requirement moved to acquisition, named by the node — the
    raw-table shape the detail's purchase lines carry. `moved` marks
    #413's Move line: a move-marked node's requirement satisfied from
    the staged buffer stock — priced at the hub like a purchase
    (as-if-purchased, the ledger rule) but never bought: the multibuy
    excludes it, the move list carries it."""

    type_id: int
    name: str
    qty: int
    on_hand: int | None = None
    category_name: str | None = None
    group_name: str | None = None
    purchase: bool = False
    moved: bool = False


@dataclass
class ChainResult:
    """The resolved chain: ascending phases (target in phases[-1]),
    chain-wide terminator totals, and the cycle cuts. Node-level
    calculation, time, and coverage live on each node's calc (filled by
    chain_plan; the pure walk leaves them None)."""

    target_type_id: int
    units: int
    phases: list[ChainPhase]
    raw_totals: list[RawTotal]
    cycles: list[CycleBreak]

    @property
    def target_node(self) -> ChainNode:
        return next(node for phase in self.phases for node in phase.nodes
                    if node.is_target)

    @property
    def node_count(self) -> int:
        return sum(len(phase.nodes) for phase in self.phases)

    @property
    def buildable_nodes(self) -> list[ChainNode]:
        return [node for phase in self.phases for node in phase.nodes
                if node.buildable and not node.cycle]

    @property
    def total_runs(self) -> int:
        return sum(phase.total_runs for phase in self.phases)

    @property
    def total_jobs(self) -> int:
        return sum(phase.total_jobs for phase in self.phases)

    @property
    def total_seconds(self) -> int:
        return sum(node.calc.total_seconds for node in self.buildable_nodes
                   if node.calc is not None)

    @property
    def install_total(self) -> float:
        """Sum of the priced nodes' install costs — a partial sum
        whenever a node's materials lack synced prices (the readout
        carries install_missing_nodes beside it)."""
        return sum(node.calc.install.total for node in self.buildable_nodes
                   if node.calc is not None and node.calc.install.total is not None)

    @property
    def install_missing_nodes(self) -> int:
        return sum(1 for node in self.buildable_nodes
                   if node.calc is not None and node.calc.install.total is None)


def apply_sourcing_amendments(
    chain: ChainResult,
    sourcing: Mapping[tuple[int, int], str] | None,
    raw_moves: set[int] | None = None,
) -> set[tuple[int, int]]:
    """The pre-render acquisition amendment (#211, extended by #413's
    Move verdict): the URL state's markings reshape the RESOLVED chain
    the way the detail's apply_sourcing_math reshapes the snapshot —
    necessary_nodes' walk over ChainResult, purchase-marked nodes
    acquired wholesale at the market, MOVE-marked nodes satisfied from
    the staged buffer stock (the warehouse as the source — the same
    demand drop, a different acquisition line), dead subtrees (whose
    only consumers are acquired) dropped, and one line per still-needed
    marked type joining the acquisition table (RawTotal.purchase=True
    for buys, RawTotal.moved=True for moves — the economics' raw gap
    basis and the acquisition table read the same rows; the economics
    EXCLUDES purchase lines from raw_demand_qty, whose cost flows
    through the verdict walk's buy side instead; move lines price at
    the hub too, the as-if-purchased ledger rule).

    `raw_moves` carries #413's type-keyed half — the raw terminators
    and invention inputs marked Move. The marking is a FLAVOR on the
    line, never a demand collapse: the row keeps its requirement and
    pool measurement and reads satisfied-from-the-buffer (the multibuy
    excludes it, the move list carries it, the ledger bills it
    as-if-purchased). A marking with no row is inert — the server
    stays authoritative over link construction.

    The walk mirrors plans.necessary_nodes exactly: backward
    reachability from the target through the still-BUILD nodes'
    demands (a producer lives at the demanding node's phase − 1),
    never expanding through a marked node — everything it would have
    consumed is dead. A demand counts toward the raw terminators when
    the row at (type, phase − 1) is terminal (the walk renders every
    demand as a row there): buildable rows supply their consumers,
    and the walk's cycle CUTS surface as cycle rows at the same key
    (the cut demand bills nothing, exactly as the resolver never
    accumulated it). The target marked means nothing builds —
    everything is acquisition. Amends chain.raw_totals in place; an
    empty marking set changes nothing (the identity the export
    re-derives). Returns the marked node keys."""
    marked = {
        key
        for key, value in (sourcing or {}).items()
        if value in ("purchase", "move")
    }
    type_moves = raw_moves or set()
    if not marked and not type_moves:
        return set()

    if marked:
        rows: dict[tuple[int, int], ChainNode] = {
            (node.type_id, node.phase): node
            for phase in chain.phases
            for node in phase.nodes  # cycle rows included: they gate raw
        }
        buildable = {
            (node.type_id, node.phase): node for node in chain.buildable_nodes
        }
        target = chain.target_node

        # The necessary walk, keyed by the (type, phase) node unit. The
        # target is always necessary — purchase-marked, its own line is
        # the acquisition and nothing else builds.
        necessary: set[tuple[int, int]] = set()
        stack: list[tuple[int, int]] = []
        target_key = (target.type_id, target.phase)
        necessary.add(target_key)
        if target_key not in marked:
            stack.append(target_key)
        while stack:
            node = buildable[stack.pop()]
            for demand in node.demands:
                child_key = (demand.type_id, node.phase - 1)
                if child_key not in buildable or child_key in necessary:
                    continue
                necessary.add(child_key)
                if child_key not in marked:
                    stack.append(child_key)

        # The raw terminators recomputed over the necessary BUILD nodes —
        # dead subtrees and purchased nodes contribute nothing. A demand
        # counts toward the terminators when the row sitting at (type,
        # phase − 1) is a TERMINAL row (or nothing): buildable rows supply
        # their consumers, and the walk's cycle CUTS surface as cycle rows
        # there (the cut demand bills nothing, exactly as the resolver
        # never accumulated it). Terminal rows land at the same key — the
        # walk renders every demand as a row at the demanding node's
        # phase − 1 — so the row's kind, never its mere existence, is the
        # test.
        demands_qty: dict[int, int] = {}
        for key in necessary:
            if key in marked:
                continue
            node = buildable[key]
            for demand in node.demands:
                row = rows.get((demand.type_id, node.phase - 1))
                if row is not None and (row.buildable or row.cycle):
                    continue
                demands_qty[demand.type_id] = (
                    demands_qty.get(demand.type_id, 0) + demand.required_qty
                )
        for row in chain.raw_totals:
            if not row.purchase:
                row.qty = demands_qty.get(row.type_id, 0)

        # One acquisition line per still-needed marked type — the node's
        # own identity and pool measurement (a recurring commodity sums
        # its marked occurrences, apply_sourcing_math's shape). Purchase
        # lines and move lines share the walk; the flag tells the surfaces
        # which acquisition path each rides (#413's Move: the warehouse as
        # the source, the multibuy excludes it, the ledger bills it
        # as-if-purchased).
        lines: dict[int, tuple[int, ChainNode, str]] = {}
        for key in necessary:
            if key not in marked:
                continue
            node = buildable[key]
            value = (sourcing or {}).get(key, "purchase")
            qty, _sample, existing = lines.get(node.type_id, (0, node, value))
            if existing != value:
                # A recurring type marked differently across phases keeps
                # the first marking's flavor — the detail's amendment
                # resolves the mixed case per node.
                value = existing
            lines[node.type_id] = (qty + node.qty, node, value)
        for type_id, (qty, node, value) in lines.items():
            chain.raw_totals.append(
                RawTotal(
                    type_id=type_id,
                    name=node.name,
                    qty=qty,
                    on_hand=(node.calc.on_hand if node.calc is not None else None),
                    category_name=None,
                    group_name=node.group_name,
                    purchase=value == "purchase",
                    moved=value == "move",
                )
            )

    # #413's type-keyed Move flags, independent of the node walk: the
    # raw terminators marked Move keep their requirement and pool
    # measurement (a flavor, never a collapse) and read
    # satisfied-from-the-buffer on every surface the node marking
    # feeds — the acquisition table, the multibuy exclusion, the
    # export pin. A type with no raw row is inert (an invention
    # input's row pins at export instead; anything else never
    # renders a chip to click).
    for row in chain.raw_totals:
        if row.type_id in type_moves and not row.purchase:
            row.moved = True
    return marked


def _cyclic_types(catalog: ChainCatalog) -> set[int]:
    """Types on a producer-graph cycle: members of a non-trivial
    strongly connected component of the material graph, plus self-loops
    (a one-node SCC with an edge to itself). Iterative Tarjan over the
    catalog closure — the walk's whole graph is in memory, so this is
    cheap and hermetic."""
    graph: dict[int, list[int]] = {t: [] for t in catalog.headers}
    for product, materials in catalog.materials.items():
        graph.setdefault(product, [])
        for material in materials:
            graph[product].append(material.type_id)
            graph.setdefault(material.type_id, [])

    index: dict[int, int] = {}
    low: dict[int, int] = {}
    on_stack: set[int] = set()
    stack: list[int] = []
    counter = 0
    cyclic: set[int] = set()
    for root in graph:
        if root in index:
            continue
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        work = [(root, iter(graph[root]))]
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(graph[child])))
                    advanced = True
                    break
                if child in on_stack:
                    low[node] = min(low[node], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                component = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                if len(component) > 1:
                    cyclic.update(component)
                elif component[0] in graph[component[0]]:
                    cyclic.add(component[0])  # self-loop
    return cyclic


def resolve_chain(
    target_type_id: int,
    units: int,
    catalog: ChainCatalog,
    adjustments: ChainAdjustments | None = None,
    cyclic: set[int] | None = None,
) -> ChainResult:
    """Walk the target's manufacturing (1) and reaction (11) inputs to
    the full chain: level by level from the target, same-type demands
    merging within a level, runs rounding once per merged occurrence,
    back-edges cut and flagged. The level list is built target-first and
    reversed once at the end so phases ascend in build order. Every
    demand path is simple (a revisited type is a cycle, and cycles cut
    once expanded), so the walk always terminates; the SDE bounds phase
    depth at 7 for published targets but nothing here assumes a
    ceiling. `cyclic` (the catalog's on-cycle types, precomputed) lets a
    caller walking many targets over one catalog skip the per-walk SCC
    pass."""
    adjustments = adjustments or ChainAdjustments()
    cyclic = _cyclic_types(catalog) if cyclic is None else cyclic
    units = max(1, units)

    levels: list[list[ChainNode]] = []
    expanded_at: dict[int, int] = {}  # type id -> level it expanded at
    recorded_cuts: list[tuple[int, int, int, int]] = []  # consumer, material, level, qty
    raw_accum: dict[int, int] = {}
    reqs: dict[int, int] = {target_type_id: units}
    pending_cuts: dict[int, int] = {}  # cut rows to render at the next level
    level_idx = 0

    def _node(type_id: int, qty: int, *, runs: int | None, cycle: bool,
              is_target: bool = False, jobs: int | None = None,
              job_sizes: tuple[int, ...] | None = None) -> ChainNode:
        header = catalog.headers.get(type_id)
        return ChainNode(
            type_id=type_id,
            name=catalog.names.get(type_id, f"#{type_id}"),
            phase=0,  # assigned by the reversal below
            qty=qty,
            runs=runs,
            jobs=(jobs if jobs is not None else
                  job_count(runs, header.max_production_limit)
                  if header and runs is not None else 0),
            activity_id=header.activity_id if header else None,
            blueprint_type_id=header.blueprint_type_id if header else None,
            blueprint_name=header.blueprint_name if header else None,
            products_per_run=header.products_per_run if header else 0,
            max_production_limit=header.max_production_limit if header else None,
            is_target=is_target,
            cycle=cycle,
            job_sizes=job_sizes,
        )

    while reqs or pending_cuts:
        rows: list[ChainNode] = [
            _node(type_id, qty, runs=None, cycle=True)
            for type_id, qty in sorted(pending_cuts.items())
        ]
        pending_cuts = {}

        buildable: dict[int, tuple[int, RecipeHeader]] = {}
        for type_id, qty in sorted(reqs.items()):
            header = catalog.headers.get(type_id)
            if header is None:
                rows.append(_node(type_id, qty, runs=None, cycle=False,
                                  is_target=level_idx == 0))
                raw_accum[type_id] = raw_accum.get(type_id, 0) + qty
            else:
                buildable[type_id] = (qty, header)
        row_by_type: dict[int, ChainNode] = {}
        for type_id, (qty, header) in sorted(buildable.items()):
            runs = runs_for_units(qty, header.products_per_run)
            # The dealt-shape override (#378): the bill's job split is
            # the deal's, not the even max-production-limit split.
            sizes = (
                (adjustments.job_splits or {}).get((type_id, level_idx))
            )
            sizes = (
                tuple(sizes)
                if sizes and sum(sizes) > 0
                else None
            )
            node = _node(
                type_id,
                qty,
                runs=runs,
                cycle=False,
                is_target=level_idx == 0,
                jobs=len(sizes) if sizes else None,
                job_sizes=sizes,
            )
            rows.append(node)
            row_by_type[type_id] = node
            expanded_at[type_id] = level_idx
        levels.append(rows)

        # Expand this level's buildables into the next level's demands,
        # cutting back-edges (cyclic materials already expanded at or
        # above this level).
        nxt: dict[int, int] = {}
        cuts: dict[int, int] = {}
        for type_id, (qty, header) in sorted(buildable.items()):
            runs = runs_for_units(qty, header.products_per_run)
            me = adjustments.me_percent.get(type_id, 0)
            activity_key = SDE_ACTIVITY_KEYS.get(header.activity_id, "manufacturing")
            hull_material, family_me = adjustments.material_factors.get(
                activity_key, (1.0, {})
            )
            # #436's per-family demand walk: classify the node's
            # product, apply only the fitted rig covering it. A family
            # no fitted rig covers — or a node that classifies to
            # None (the conservative default for everything beyond
            # ship / drone / component) — bills no rig.
            family = (
                adjustments.reactor_families
                if activity_key == "reactions"
                else adjustments.product_families
            ).get(type_id)
            rig_me = family_me.get(family, 0.0) if family else 0.0
            sizes = row_by_type[type_id].job_sizes
            demands: list[NodeDemand] = []
            for material in catalog.materials.get(type_id, []):
                required = adjusted_material_quantity(
                    material.quantity_per_run,
                    runs,
                    me_percent=me,
                    hull_material=hull_material,
                    rig_me_percent=rig_me,
                    max_production_limit=header.max_production_limit,
                    job_sizes=sizes,
                )
                demands.append(NodeDemand(
                    type_id=material.type_id,
                    base_qty=material.quantity_per_run,
                    required_qty=required,
                ))
                if (material.type_id in cyclic
                        and expanded_at.get(material.type_id, level_idx + 1)
                        <= level_idx):
                    cuts[material.type_id] = cuts.get(material.type_id, 0) + required
                    recorded_cuts.append(
                        (type_id, material.type_id, level_idx + 1, required)
                    )
                else:
                    nxt[material.type_id] = nxt.get(material.type_id, 0) + required
            row_by_type[type_id].demands = demands
        reqs = nxt
        pending_cuts = cuts
        level_idx += 1

    # Reverse once: level 0 (the target) becomes the highest phase.
    depth = len(levels)
    phases: list[ChainPhase] = []
    for i, rows in enumerate(levels):
        for node in rows:
            node.phase = depth - 1 - i
        phases.append(ChainPhase(phase=depth - 1 - i, nodes=rows))
    phases.reverse()

    raw_totals = [
        RawTotal(type_id=type_id, name=catalog.names.get(type_id, f"#{type_id}"),
                 qty=qty)
        for type_id, qty in sorted(raw_accum.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    cycles = [
        CycleBreak(consumer_type_id=consumer, material_type_id=material,
                   phase=depth - 1 - cut_level, qty=qty)
        for consumer, material, cut_level, qty in recorded_cuts
    ]
    return ChainResult(
        target_type_id=target_type_id,
        units=units,
        phases=phases,
        raw_totals=raw_totals,
        cycles=cycles,
    )


def job_split_overrides(
    phases: Sequence[ChainPhase],
    shapes: Mapping[tuple[int, int], Sequence[int]],
) -> dict[tuple[int, int], tuple[int, ...]]:
    """Translate a deal's (type_id, phase)-keyed run sizes into the
    walk's (type_id, level) override keys (#378): the deal speaks the
    surfaces' node unit, the walk speaks levels (phase = depth−1−level
    after the reversal). Sizes from a chain the structure no longer
    matches drop silently — the node falls back to the even split,
    never errors."""
    depth = len(phases)
    overrides: dict[tuple[int, int], tuple[int, ...]] = {}
    for (type_id, phase), sizes in shapes.items():
        if 0 <= phase < depth and sizes:
            overrides[(type_id, depth - 1 - phase)] = tuple(sizes)
    return overrides


# --- Chain orchestrators (M5: bulk reads + enrichment) -------------------------
#
# Everything from here down touches the DB. build_chain_catalog collects
# the recipe closure in level-sized batches; chain_plan enriches each
# buildable node with the M4 engine per node — selection, ME/TE, adjusted
# materials at the node's OWN activity facility, time at the best
# gate-holding participant, install cost, pool-stock coverage — and rolls
# the chain totals up from the nodes.


def fresh_node_state(node: ChainNode) -> tuple[str, str | None]:
    """(state, reason) for a buildable node on a fresh plan, per the
    stage-state model: computed from ownership, skills, dependencies,
    and stock — exactly the inputs M5 holds. The running/deliver/
    complete states are active-plan progress (M6) and never appear here.
    Reasons order by what the owner can act on: a missing blueprint or
    an unheld skill gate outranks waiting on an upstream phase, which
    resolves itself as the chain builds. #443's service gate sits
    beside the skill gate — an unserviced reaction class at the pinned
    facility is the same class of fact (a pool/facility that cannot
    install, alive the moment either changes), never a dead node."""
    if node.cycle:
        return ("missing", "cycle")
    calc = node.calc
    if calc is None:
        return ("missing", None)
    if calc.selected is None:
        return ("missing", "blueprint-missing")
    if (
        calc.bpc_pool_runs is not None
        and calc.bpc_pool_runs < (calc.bp_demand_runs or node.runs or 0)
    ):
        # Copy-backed and the pool's copies cannot cover the blueprint
        # type's aggregated demand (a recurring commodity's phases draw
        # one pool — the comparison is the aggregate, never one phase's
        # share) — an acquisition action like a missing blueprint
        # (issue #219: the check is runs, regardless of blueprint
        # count).
        return ("missing", "runs-short")
    if not calc.holds_gate:
        return ("missing", "skill-gated")
    if calc.service_gate is not None:
        # #443: the pinned reactions facility carries no service module
        # permitting this node's class — the two remediations mirror
        # the skill gate's (change the facility, or purchase the
        # output).
        return ("missing", "service-gated")
    if calc.has_buildable_inputs:
        return ("missing", "waiting-upstream")
    if not calc.inputs_ready:
        return ("missing", "stock-gap")
    return ("ready", None)


def phase_state(phase: ChainPhase) -> str:
    """A phase summary's state: worst buildable child wins (the
    stage-state rollup rule)."""
    buildables = [node for node in phase.nodes if node.buildable and not node.cycle]
    if any(fresh_node_state(node)[0] == "missing" for node in buildables):
        return "missing"
    return "ready" if buildables else "ready"


def active_node_state(
    node: BuildPlanNode,
    available_by_type: dict[int, int],
    job_ready: bool,
    has_blueprint: bool,
    holds_gate: bool,
    service_ok: bool = True,
) -> tuple[str, str | None]:
    """(state, reason) for a node of an exported plan, per the
    stage-state model's progress ladder — BESIDE fresh_node_state, never
    a change to it: M5's function answers the fresh-plan question from
    live chain facts; this one answers the plan-of-record question from
    materialized progress. The ladder: complete (delivered) → deliver
    (a correlated job is ready) → running (correlated jobs in flight) →
    the fresh-state fallback — EVERY rung re-derives from fresh world
    state (the owner's 2026-11-25 call: gating is a measured readiness
    fact, not a planning input): `has_blueprint` and `holds_gate` are
    the refresh's fresh reads (pool blueprint existence, the pinned
    participants' current skill levels vs the snapshotted requirements
    — a later-acquired BPO or trained skill un-gates without a re-plan;
    the calc itself stays pinned, so mid-flight acquisitions with
    different ME/TE don't re-derive the planned math), and
    `service_ok` is #443's fresh facility read (the pinned reactions
    structure's CURRENT fitted services against the node's class — a
    later-fitted service module un-gates the same way, without a
    re-plan), while waiting-upstream / stock-gap re-derive from the
    node's snapshotted demands against materialized availability
    (delivered intermediates sit in the pool, so an arrived input stops
    gating). The fallback facts arrive as parameters — this function
    stays pure and session-free. `available_by_type` covers both node
    and material types; `job_ready` is any correlated job in ESI's
    ready state."""
    if node.qty and node.delivered_qty >= node.qty:
        return ("complete", None)
    if job_ready:
        return ("deliver", None)
    if node.running_qty > 0:
        return ("running", None)
    if not has_blueprint:
        return ("missing", "blueprint-missing")
    if node.bpc_pool_runs is not None and node.bpc_pool_runs < (
        node.bp_demand_runs or node.runs
    ):
        # The snapshotted copy pool cannot cover the blueprint type's
        # aggregated demand (the pinned-calc philosophy: the pool
        # arithmetic is export-time fact, fresh reads own blueprint
        # EXISTENCE). The target never silently shrinks — the gating
        # says what to acquire (issue #219).
        return ("missing", "runs-short")
    if not holds_gate:
        return ("missing", "skill-gated")
    if not service_ok:
        return ("missing", "service-gated")
    buildable_short = raw_short = False
    for demand in json.loads(node.materials_json):
        if available_by_type.get(demand["type_id"], 0) >= demand["required_qty"]:
            continue
        if demand["buildable"]:
            buildable_short = True
        else:
            raw_short = True
    if buildable_short:
        return ("missing", "waiting-upstream")
    if raw_short:
        return ("missing", "stock-gap")
    return ("ready", None)


@dataclass
class ChainParticipantTime:
    """One participant's chain-level readout: their time multipliers per
    walk activity, how many chain nodes their skills gate them onto, and
    their solo serial time over those nodes (assignment itself is M9 —
    this is the eligibility picture)."""

    character_id: int
    name: str
    multipliers: dict[str, float]  # activity key -> multiplier
    nodes_gated: int
    gated_total_seconds: int
    holds_target_gate: bool
    # Skill names with the required level ("Advanced Industry 3") —
    # the setup panel's missing readout names what to train toward.
    missing_target_skills: list[str] = field(default_factory=list)


@dataclass
class ChainPlan:
    """chain_plan's output: the enriched chain plus the plan-level
    readouts both planner pages render — the participant rows, the
    target blueprint's owned-copies overlay, its copy-time math (M4's
    readout, unchanged), and the material-source stock (M6: per-source
    on-hand quantities the coverage meters and the acquisition
    breakdown read — the selection lives here too, None = all
    sources)."""

    chain: ChainResult
    participants: list[ChainParticipantTime]
    target_owned: list[BlueprintRow]
    copy_facility: RegistrationRow | None
    copy_seconds_per_run: int | None
    copy_total_seconds: int | None
    source_stock: list[MaterialSource] = field(default_factory=list)
    material_source_refs: list[str] | None = None
    # #413's buffer: the staged refs (hints, never counts) and their
    # summed stock per measured type — the where-to-find hints read
    # from the same source_stock buckets, keyed off the refs.
    buffer_source_refs: list[str] = field(default_factory=list)
    buffer_stock: dict[int, int] = field(default_factory=dict)
    # #436: the walk's classification maps (node product type → rig
    # family, manufacturing and reaction sides) — surfaced so the
    # planner's "This plan multiplies" readout names exactly the
    # families the chain builds, per family.
    product_families: Mapping[int, str | None] = field(default_factory=dict)
    reactor_families: Mapping[int, str | None] = field(default_factory=dict)
    # M8: per invention-sourced blueprint type (keyed by blueprint type
    # id), the run-pool arithmetic and attempts-to-buy overlay; the
    # owned decryptor stock measured with the coverage meters (type id
    # → quantity); and the T1-input sub-trees — root T1 type → the
    # consuming T2 node's name, plus the highlight set (the roots and
    # everything they transitively demand, shared inputs included).
    invention_overlays: dict[int, InventionPlan] = field(default_factory=dict)
    decryptor_stock: dict[int, int] = field(default_factory=dict)
    t1_inputs: dict[int, str] = field(default_factory=dict)
    t1_input_types: set[int] = field(default_factory=set)


async def build_chain_catalog(
    db: AsyncSession, target_type_ids: list[int]
) -> ChainCatalog | None:
    """The recipe closure for one or more seeds, read in level-sized
    batches: producer headers for the frontier, then the frontier's
    material lists, repeating on unseen material types. Each type is
    read once (the visited set also terminates cycles), so an
    eighty-buildable chain costs a handful of queries. None when no seed
    is a catalog product. Seed sets are read in chunks — the census
    passes every product id at once and SQLite's bind-parameter limit
    is not a contract."""
    _CHUNK = 900

    async def _headers_for(ids: list[int]) -> dict[int, RecipeHeader]:
        out: dict[int, RecipeHeader] = {}
        for start in range(0, len(ids), _CHUNK):
            for header in (
                await recipe_headers(db, ids[start : start + _CHUNK])
            ).values():
                out[header.type_id] = header
        return out

    seeds = list(dict.fromkeys(target_type_ids))
    headers = await _headers_for(seeds)
    if not headers:
        return None

    materials: dict[int, list[ChainMaterial]] = {}
    frontier = list(headers)
    while frontier:
        by_bp: dict[tuple[int, int], list[ChainMaterial]] = {}
        for start in range(0, len(frontier), _CHUNK):
            by_bp.update(
                await activity_materials(
                    db,
                    [headers[t].blueprint_type_id
                     for t in frontier[start : start + _CHUNK]],
                )
            )
        candidates: list[int] = []
        for type_id in frontier:
            header = headers[type_id]
            mats = by_bp.get((header.blueprint_type_id, header.activity_id), [])
            materials[type_id] = mats
            candidates.extend(m.type_id for m in mats if m.type_id not in headers)
        if candidates:
            for header in (
                await _headers_for(list(dict.fromkeys(candidates)))
            ).values():
                headers.setdefault(header.type_id, header)
        frontier = [
            type_id for type_id in dict.fromkeys(candidates) if type_id in headers
        ]

    touched = list(headers) + [
        m.type_id for mats in materials.values() for m in mats
    ]
    names = await type_names(db, list(dict.fromkeys(touched)))
    return ChainCatalog(headers=headers, materials=materials, names=names)


async def chain_plan(
    db: AsyncSession,
    *,
    target_type_id: int,
    units: int,
    participants: list[int] | None = None,
    facilities: dict[str, RegistrationRow | None] | None = None,
    me_override: int | None = None,
    te_override: int | None = None,
    material_sources: list[str] | None = None,
    decryptor: str | None = None,
    invention_confidence: float = INVENTION_CONFIDENCE_DEFAULT,
    claimed_container_ids: set[int] | None = None,
    job_splits: Mapping[tuple[int, int], Sequence[int]] | None = None,
    buffer_sources: list[str] | None = None,
) -> ChainPlan | None:
    """Resolve and calculate the full chain for one commodity: the pure
    walk over the bulk-read catalog, then per-node enrichment (selection
    and ME/TE per node — overrides apply to the target node only,
    preserving M4's hand-check semantics; materials at each node's own
    activity facility; time at the best gate-holding participant; install
    cost against the synced world data; pool-stock coverage). None when
    the type is not a catalog product. `facilities` maps registry
    activity keys to chosen registrations; each node resolves its own
    entry, copying reads the "copying" entry. `material_sources` narrows
    the coverage measurement to the listed source refs (MaterialSource
    ref format); None means the default measures NOTHING (issue #225's
    default-measure-nothing, superseding M6's source-from-all) — the
    full requirement reads as the gap until sources are picked through
    the selector. Refs the read doesn't know are ignored — an
    unselected location is simply absent. An
    office ref subsumes its divisions (select_material_sources — the
    measurement stays disjoint). `claimed_container_ids` (#212's
    exclusivity, extended to the BPC pool by the owner's 2026-12-20
    live find): the container item ids other LIVE plans exclusively
    claim (the routes' container_claims read, the fork's origin kept
    visible) — owned blueprints sitting in them read as not-this-
    plan's pool, so the overlay's projection stands back in and the
    deal sizes against the honest shape (the phantom 20-run pool that
    dealt an impossible 20-run job and mis-billed GS/Robotics/Morphite
    at 119 instead of 120). `buffer_sources` (#413) stages refs as
    BUFFERS — measured for the where-to-find hints, never counted
    toward any requirement; a ref carried in both lists reads buffer
    only (server-side exclusivity). `decryptor`
    names the plan's fixed decryptor choice
    (the v1 UX pin — one decryptor per plan, unknown names raise), and
    `invention_confidence` is the target the invention overlays buy
    attempts to. A T2/T3 blueprint with no owned original gains an
    invention overlay: the projected T2 BPC's ME/TE (base 2/4 plus the
    decryptor) pins into the walk — material determinism with a fixed
    choice — while an owned blueprint's synced ME/TE wins whenever one
    is selected (inventory is read, projections are computed; a mixed
    pool computes the whole bill at the owned values, a v1
    simplification). T3 grade ME/TE stays the open data-table entry:
    T3 overlays carry runs only. `job_splits` (#378) overrides the
    bill's per-node job shape: (type_id, LEVEL) → the dealt run sizes
    (job_split_overrides translates a deal's phase-keyed shapes into
    the level keys). The bill — every node's material demands, the
    raw totals, the install basis — follows the dealt shape; absent
    keys keep the even max-production-limit split (the calculated
    page's pre-deal fallback)."""
    catalog = await build_chain_catalog(db, [target_type_id])
    if catalog is None or target_type_id not in catalog.headers:
        return None
    facilities = facilities or {}
    units = max(1, units)

    # The participant pool: the main's corporation's members by default
    # (the participants decision of record), else the explicit list. The
    # main's corporation is the office pool regardless — the shared
    # inventory corporate plans draw from.
    main = (
        await db.execute(select(Character).where(Character.is_main))
    ).scalar_one_or_none()
    if participants is None:
        query = select(Character)
        if main is not None and main.corporation_id is not None:
            query = query.where(Character.corporation_id == main.corporation_id)
        roster = (
            (await db.execute(query.order_by(Character.name))).scalars().all()
        )
    else:
        pool_ids = list(participants)
        roster = (
            (
                await db.execute(
                    select(Character).where(Character.character_id.in_(pool_ids))
                )
            ).scalars().all()
            if pool_ids
            else []
        )
    pool_ids = [character.character_id for character in roster]
    corporation_id = main.corporation_id if main is not None else None
    levels = await active_skill_levels(db, pool_ids) if pool_ids else {}
    roster_names = {character.character_id: character.name for character in roster}

    # Blueprint selection and ME/TE per product type (best owned, else 0).
    owned_map = await owned_blueprints_for_types(
        db,
        list({header.blueprint_type_id for header in catalog.headers.values()}),
    )
    # #212's exclusivity, extended to the BPC pool (the owner's
    # 2026-12-20 live find): blueprints sitting in a container another
    # LIVE plan claims read as not-this-plan's — the claim IS the
    # allocation. This filters EVERY pool read downstream (the
    # selection/ME overlay, the coverage, bpc_capacities_for's copy
    # pool, the invention overlay's owned runs): with the phantom pool
    # gone, the overlay's projection stands back in and the deal sizes
    # the honest shape.
    if claimed_container_ids:
        owned_map = {
            type_id: [
                row
                for row in rows
                if row.location_id not in claimed_container_ids
            ]
            for type_id, rows in owned_map.items()
        }
    selected_by_type = {
        type_id: select_blueprint(owned_map.get(header.blueprint_type_id, []))
        for type_id, header in catalog.headers.items()
    }
    me_percent = {
        type_id: selected.material_efficiency if selected is not None else 0
        for type_id, selected in selected_by_type.items()
    }
    te_percent = {
        type_id: selected.time_efficiency if selected is not None else 0
        for type_id, selected in selected_by_type.items()
    }

    # Invention overlays (M8): a blueprint type with no owned original
    # is acquired by invention. The fixed decryptor choice (a plan
    # parameter, the v1 UX pin) pins the projected T2 BPC's ME/TE into
    # the walk; T3 grade ME/TE is the open data-table entry, so relic
    # grades leave the walk's ME/TE at the owned-or-zero default.
    chosen_decryptor = DECRYPTORS.get(decryptor) if decryptor else None
    if decryptor is not None and chosen_decryptor is None:
        raise ValueError(f"unknown decryptor: {decryptor}")
    # None means the default here too — an explicitly-passed None must
    # not override the parameter default (the export POST's no-conf
    # form tripped this: the overlay path then compared against None).
    if invention_confidence is None:
        invention_confidence = INVENTION_CONFIDENCE_DEFAULT
    invention_map = await invention_recipes(
        db, sorted({header.blueprint_type_id for header in catalog.headers.values()})
    )
    for type_id, header in catalog.headers.items():
        if selected_by_type[type_id] is not None:
            continue  # an owned blueprint's synced ME/TE wins
        recipe = invention_map.get(header.blueprint_type_id)
        if recipe is None or len(recipe.sources) != 1:
            continue
        invented = invented_blueprint(
            recipe.sources[0].runs_per_success, chosen_decryptor
        )
        me_percent[type_id] = invented.me
        te_percent[type_id] = invented.te

    if me_override is not None:
        me_percent[target_type_id] = me_override
    if te_override is not None:
        te_percent[target_type_id] = te_override

    # Per-activity facility factors for the walk (#436: per product
    # family — the fitted rig set covers families, never a generic
    # tier; a family no fitted rig covers reads no discount, the
    # conservative direction). The TE halves feed the node durations
    # below; the classification maps key every node the chain can
    # build (the catalog's headers) once, consumed per node by family.
    # #443: the serviced reaction classes ride beside them — the
    # demand walk's install gate (an unserviced class can never
    # install at the pinned facility, whatever its skills or rigs).
    material_factors: dict[str, tuple[float, dict[str, float]]] = {}
    family_te: dict[str, dict[str, float]] = {}
    serviced_classes: dict[str, set[str]] = {}
    for activity_key in ("manufacturing", "reactions"):
        facility = facilities.get(activity_key)
        factors = family_factors(
            facility.rigs if facility is not None else [],
            facility.security_class if facility is not None else None,
        )
        material_factors[activity_key] = (
            facility_material_multiplier(
                facility.structure_type if facility else "station"
            ),
            {family: me for family, (me, _te) in factors.items()},
        )
        family_te[activity_key] = {
            family: te for family, (_me, te) in factors.items()
        }
        serviced_classes[activity_key] = reactor_classes_serviced(
            facility.services if facility is not None else []
        )
    mfg_families = await product_families(db, list(catalog.headers))
    rxn_families = await reactor_families(db, list(catalog.headers))

    result = resolve_chain(
        target_type_id,
        units,
        catalog,
        adjustments=ChainAdjustments(
            me_percent=me_percent,
            material_factors=material_factors,
            product_families=mfg_families,
            reactor_families=rxn_families,
            job_splits=job_splits,
        ),
    )

    # The invention overlays: per invention-sourced blueprint type the
    # chain builds from, the run-pool arithmetic and the attempts-to-
    # buy plan. Runs sum across the chain's nodes of that type (the
    # node unit is (type, phase) — a recurring type's need is one pool
    # comparison). An owned original (unlimited runs) or a covering
    # copy pool zeroes the overlay: stock is the live shortcut, the
    # from-zero shape is the projection. Computed before the stock
    # read so the decryptor items ride the same measurement.
    runs_by_bp: dict[int, int] = {}
    for node in result.buildable_nodes:
        header = catalog.headers[node.type_id]
        runs_by_bp[header.blueprint_type_id] = (
            runs_by_bp.get(header.blueprint_type_id, 0) + (node.runs or 0)
        )
    overlay_inputs: list[tuple[int, InventionRecipe, int, int]] = []
    for bp_type_id, recipe in sorted(invention_map.items()):
        runs_needed = runs_by_bp.get(bp_type_id)
        if runs_needed is None:
            continue  # the chain never builds from this blueprint
        owned = owned_map.get(bp_type_id, [])
        if any(row.is_original for row in owned):
            continue
        pool = bpc_pool_runs(owned)
        if pool >= runs_needed:
            continue
        overlay_inputs.append((bp_type_id, recipe, runs_needed, pool))
    facts_by_source: dict[int, InventionFacts] = {}
    if overlay_inputs:
        facts_by_source = await invention_facts(
            db,
            sorted(
                {choose_source(recipe).source_type_id
                 for _bp, recipe, _runs, _pool in overlay_inputs}
            ),
        )
    invention_overlays: dict[int, InventionPlan] = {}
    for bp_type_id, recipe, runs_needed, pool in overlay_inputs:
        source = choose_source(recipe)
        invention_overlays[bp_type_id] = plan_invention(
            recipe,
            runs_needed=runs_needed,
            owned_pool_runs=pool,
            decryptor=chosen_decryptor,
            confidence=invention_confidence,
            facts=facts_by_source.get(source.source_type_id),
        )

    # The T1-input sub-trees: an invention-sourced node whose build
    # consumes the T1 item its blueprint invents from (the Sabre's
    # Thrasher hull — 589 of 1201 invention products do this,
    # recipe-specific, not ship-specific). The highlight set is the
    # FULL transitive closure under the root — shared inputs included
    # (the owner's 2026-12-01 call: the tint answers "what feeds the
    # T1 build", and a shared row's requirement shrinks rather than
    # vanishes when the T1 input is purchased; the legend says so).
    t1_inputs: dict[int, str] = {}
    for node in result.buildable_nodes:
        recipe = invention_map.get(catalog.headers[node.type_id].blueprint_type_id)
        if recipe is None or len(recipe.sources) != 1:
            continue
        source_bp = recipe.sources[0].source_type_id
        for demand in node.demands:
            header = catalog.headers.get(demand.type_id)
            if header is not None and header.blueprint_type_id == source_bp:
                t1_inputs[demand.type_id] = node.name
    t1_input_types = set(t1_inputs)
    frontier = list(t1_input_types)
    while frontier:
        for material in catalog.materials.get(frontier.pop(), []):
            if material.type_id not in t1_input_types:
                t1_input_types.add(material.type_id)
                frontier.append(material.type_id)

    # Shared enrichment reads: skills, prices, cost indices, raw
    # categories, and the pool's on-hand stock — one batch each.
    skills_by_bp = await activity_skills(
        db,
        list({header.blueprint_type_id for header in catalog.headers.values()}),
    )
    price_ids = list(
        {
            demand.type_id
            for node in result.buildable_nodes
            for demand in node.demands
        }
    )
    prices = await adjusted_prices(db, price_ids)
    index_cache: dict[str, float | None] = {}
    for activity_key in ("manufacturing", "reactions"):
        facility = facilities.get(activity_key)
        index_cache[activity_key] = await cost_index(
            db, facility.system_id if facility else None, activity_key
        )
    terminator_ids = [
        demand.type_id
        for node in result.buildable_nodes
        for demand in node.demands
        if demand.type_id not in catalog.headers
    ]
    # invGroups classification for both the terminators (the
    # acquisition table's categories) and the buildable nodes (the
    # phase display names) — one read.
    classified = await material_categories(
        db,
        list(
            dict.fromkeys(
                terminator_ids + [node.type_id for node in result.buildable_nodes]
            )
        ),
    )
    measured_ids = list(
        dict.fromkeys(
            [node.type_id for node in result.buildable_nodes]
            + [row.type_id for row in result.raw_totals]
            # Invention inputs (the datacores and source items the
            # attempts consume) measure with everything else when the
            # chain invents: the Material sources selector then lists
            # the hangars and containers holding them — the corp's
            # named "invention" container, a plan's home candidate
            # (issue #212). They stay out of raw_totals: acquisition
            # meters for datacores are their own decision (the
            # mockups' datacore-gap story), not this listing fix.
            + [type_id
               for overlay in invention_overlays.values()
               for type_id, _ in overlay.expected_materials]
            # The decryptor items measure with everything else when the
            # chain invents — the chip highlight reads owned stock
            # against the attempt count.
            + ([row.type_id for row in DECRYPTORS.values()]
               if invention_overlays else [])
        )
    )
    # Per-source stock over every material source; the coverage meters
    # sum the selection (all sources when none is given) and the
    # acquisition breakdown renders the full list.
    source_stock = await material_source_stock(
        db,
        measured_ids,
        corporation_id=corporation_id,
        participant_ids=pool_ids,
    )
    if material_sources is None:
        # The default measures NOTHING (issue #225's
        # default-measure-nothing, superseding M6's source-from-all):
        # an unselected plan reads the full requirement as the gap
        # until sources are picked. `default_exclude_refs` (issue
        # #212) is inert on this path — nothing is counted to exclude
        # from — and stays for the explicit-selection caller.
        counted = []
    else:
        # #413's server-side exclusivity: a ref staged as a buffer is
        # a hint, never a count — a hand-built URL carrying it in both
        # lists reads buffer only.
        buffer_set = set(buffer_sources or [])
        counted = select_material_sources(
            source_stock,
            [ref for ref in material_sources if ref not in buffer_set],
        )
    on_hand: dict[int, int] = {type_id: 0 for type_id in measured_ids}
    for source in counted:
        for type_id, quantity in source.quantities.items():
            on_hand[type_id] += quantity
    # #413's buffer: the staged refs measured for the where-to-find
    # hints — NEVER counted, against the raw materials or any input
    # requirement. The owner moves buffer stock into a counted source
    # (the home container) to satisfy; until then it only points at
    # availability.
    buffer_refs = sorted(set(buffer_sources or []))
    buffered = select_material_sources(source_stock, buffer_refs) if buffer_refs else []
    # Cross-direction subsumption: a buffered division whose office
    # counts never hints — its content already counts (the same
    # office-subsumes-division rule the counted selection applies,
    # mirrored across the two lists). The reverse shape (a counted
    # division under a buffered office) keeps the office's whole-bucket
    # hint: the where-to-find read stays honest even when part of the
    # bucket counts.
    counted_offices = {
        int(ref.split(":")[1])
        for ref in (material_sources or [])
        if ref.startswith("office:")
    }
    if counted_offices:
        buffered = [
            source
            for source in buffered
            if not (
                source.kind == "division" and source.location_id in counted_offices
            )
        ]
    buffer_stock: dict[int, int] = {type_id: 0 for type_id in measured_ids}
    for source in buffered:
        for type_id, quantity in source.quantities.items():
            buffer_stock[type_id] += quantity
    decryptor_stock = (
        {row.type_id: on_hand.get(row.type_id, 0) for row in DECRYPTORS.values()}
        if invention_overlays
        else {}
    )
    for row in result.raw_totals:
        row.on_hand = on_hand.get(row.type_id, 0)
        category, group = classified.get(row.type_id, (None, None))
        row.category_name = category
        row.group_name = group

    def _gate_holders(required: list) -> list[int]:
        return [
            character_id
            for character_id in pool_ids
            if all(
                levels.get(character_id, {}).get(skill.skill_id, 0) >= skill.level
                for skill in required
            )
        ]

    for node in result.buildable_nodes:
        header = catalog.headers[node.type_id]
        node.group_name = classified.get(node.type_id, (None, None))[1]
        owned = owned_map.get(header.blueprint_type_id, [])
        selected = selected_by_type[node.type_id]
        has_original = selected is not None and selected.is_original
        activity_key = SDE_ACTIVITY_KEYS.get(header.activity_id, "manufacturing")
        facility = facilities.get(activity_key)
        structure_type = facility.structure_type if facility else "station"
        # #436: the TE rig follows the same per-family coverage as ME
        # — the node's own product classifies, only a covering rig
        # discounts its duration.
        node_family = (
            rxn_families if activity_key == "reactions" else mfg_families
        ).get(node.type_id)
        rig_te = (
            family_te.get(activity_key, {}).get(node_family, 0.0)
            if node_family
            else 0.0
        )
        # #443's walk-side service gate: a reaction node whose class
        # the pinned facility does not service can never install
        # there. Unclassifiable formulas (family None — outside the
        # three trusted reactor classes) never gate: the walk judges
        # only what it can classify, and manufacturing needs no
        # service module at all.
        service_gate = (
            node_family
            if (
                activity_key == "reactions"
                and node_family is not None
                and node_family not in serviced_classes.get(activity_key, set())
            )
            else None
        )
        required = skills_by_bp.get((header.blueprint_type_id, header.activity_id), [])
        holders = _gate_holders(required)
        best_multiplier = min(
            (
                skill_time_multiplier(activity_key, levels.get(character_id, {}))
                for character_id in holders
            ),
            default=1.0,
        )

        materials: list[PlanMaterial] = []
        base_quantities: dict[int, int] = {}
        has_buildable_inputs = False
        inputs_ready = True
        for demand in node.demands:
            buildable = demand.type_id in catalog.headers
            category = group = None
            if buildable:
                has_buildable_inputs = True
            else:
                category, group = classified.get(demand.type_id, (None, None))
                if on_hand.get(demand.type_id, 0) < demand.required_qty:
                    inputs_ready = False
            materials.append(
                PlanMaterial(
                    type_id=demand.type_id,
                    name=catalog.names.get(demand.type_id, f"#{demand.type_id}"),
                    base_qty=demand.base_qty,
                    required_qty=demand.required_qty,
                    buildable=buildable,
                    category_name=category,
                    group_name=group,
                )
            )
            base_quantities[demand.type_id] = demand.base_qty * node.runs

        per_job = (
            job_time_seconds(
                header.duration_seconds,
                min(node.runs, header.max_production_limit or node.runs),
                te_percent=te_percent.get(node.type_id, 0),
                structure_type=structure_type,
                activity_key=activity_key,
                rig_te_percent=rig_te,
                skill_multiplier=best_multiplier,
            )
            if header.duration_seconds
            else 0
        )
        # The billed shape's serial total (#378): the sum of each dealt
        # job's time when the walk carried an override (the ragged
        # shape's honest serial span), else the even-split product the
        # readouts always read.
        if node.job_sizes:
            total_seconds = sum(
                job_time_seconds(
                    header.duration_seconds,
                    size,
                    te_percent=te_percent.get(node.type_id, 0),
                    structure_type=structure_type,
                    activity_key=activity_key,
                    rig_te_percent=rig_te,
                    skill_multiplier=best_multiplier,
                )
                for size in node.job_sizes
                if header.duration_seconds
            )
        else:
            total_seconds = per_job * node.jobs
        # One run at the facility, no skill multiplier — the wave
        # scheduler's per-character duration basis (each assignee's
        # multiplier applies at their own jobs).
        per_run = (
            job_time_seconds(
                header.duration_seconds,
                1,
                te_percent=te_percent.get(node.type_id, 0),
                structure_type=structure_type,
                activity_key=activity_key,
                rig_te_percent=rig_te,
            )
            if header.duration_seconds
            else 0
        )
        node.calc = NodeCalculation(
            me=me_percent.get(node.type_id, 0),
            te=te_percent.get(node.type_id, 0),
            selected=selected,
            has_original=has_original,
            bpc_pool_runs=None if has_original else bpc_pool_runs(owned),
            owned_copy_runs=bpc_pool_runs(owned) if has_original else None,
            bp_demand_runs=(
                None if has_original else runs_by_bp.get(header.blueprint_type_id)
            ),
            bpc_capacities=bpc_capacities_for(
                has_original,
                owned,
                invention_overlays.get(header.blueprint_type_id),
            ),
            materials=materials,
            base_quantities=base_quantities,
            job_seconds=per_job,
            per_run_seconds=per_run,
            total_seconds=total_seconds,
            install=install_cost(
                base_quantities,
                prices,
                system_index=index_cache.get(activity_key),
                structure_type=structure_type,
                tax_rate=node_tax_rate(facility, node_family),
                fw_space=facility.fw_space if facility else False,
            ),
            holds_gate=bool(holders),
            on_hand=on_hand.get(node.type_id),
            coverage=(on_hand.get(node.type_id, 0) / node.qty) if node.qty else None,
            has_buildable_inputs=has_buildable_inputs,
            inputs_ready=inputs_ready,
            service_gate=service_gate,
        )

    # Per-participant chain readouts: multipliers, gate coverage, and
    # the solo serial time over the nodes their skills allow.
    participant_rows: list[ChainParticipantTime] = []
    for character_id in pool_ids:
        char_levels = levels.get(character_id, {})
        gated = 0
        gated_seconds = 0
        for node in result.buildable_nodes:
            header = catalog.headers[node.type_id]
            required = skills_by_bp.get(
                (header.blueprint_type_id, header.activity_id), []
            )
            if not all(
                char_levels.get(skill.skill_id, 0) >= skill.level
                for skill in required
            ):
                continue
            gated += 1
            activity_key = SDE_ACTIVITY_KEYS.get(header.activity_id, "manufacturing")
            facility = facilities.get(activity_key)
            node_family = (
                rxn_families if activity_key == "reactions" else mfg_families
            ).get(node.type_id)
            per_job = (
                job_time_seconds(
                    header.duration_seconds,
                    min(node.runs, header.max_production_limit or node.runs),
                    te_percent=te_percent.get(node.type_id, 0),
                    structure_type=(
                        facility.structure_type if facility else "station"
                    ),
                    activity_key=activity_key,
                    rig_te_percent=(
                        family_te.get(activity_key, {}).get(node_family, 0.0)
                        if node_family
                        else 0.0
                    ),
                    skill_multiplier=skill_time_multiplier(activity_key, char_levels),
                )
                if header.duration_seconds
                else 0
            )
            gated_seconds += per_job * node.jobs
        target_header = catalog.headers[target_type_id]
        target_required = skills_by_bp.get(
            (target_header.blueprint_type_id, target_header.activity_id), []
        )
        # Name plus the required level, the panel's own reading
        # ("missing: Advanced Medium Ship Construction 4") — the level
        # is the target gate's, not the character's held one.
        missing = [
            f"{skill.name} {skill.level}"
            for skill in target_required
            if char_levels.get(skill.skill_id, 0) < skill.level
        ]
        participant_rows.append(
            ChainParticipantTime(
                character_id=character_id,
                name=roster_names.get(character_id, f"Character #{character_id}"),
                multipliers={
                    activity_key: skill_time_multiplier(activity_key, char_levels)
                    for activity_key in ("manufacturing", "reactions")
                },
                nodes_gated=gated,
                gated_total_seconds=gated_seconds,
                holds_target_gate=not missing,
                missing_target_skills=missing,
            )
        )

    # Copy time for the target's blueprint at the copy facility (M4's
    # readout): best pool multiplier, hull time, and the lab-family
    # copy rig TE — #450's licensed-keyed model (base 0.75 × the rig;
    # see copy_time_seconds). Per run is licensed-linear, so the
    # readout's "per run · for N runs" pair is exact at any BPC split.
    target_header = catalog.headers[target_type_id]
    target_node = result.target_node
    copy_facility = facilities.get("copying")
    copy_seconds_per_run: int | None = None
    copy_total_seconds: int | None = None
    if target_header.copy_duration_seconds:
        best_multiplier = min(
            (
                skill_time_multiplier("copying", levels.get(character_id, {}))
                for character_id in pool_ids
            ),
            default=1.0,
        )
        copy_structure = (
            copy_facility.structure_type if copy_facility else "station"
        )
        copy_te = lab_te_percent(
            copy_facility.rigs if copy_facility else [],
            copy_facility.security_class if copy_facility else None,
            "copy",
        )
        copy_seconds_per_run = copy_time_seconds(
            target_header.copy_duration_seconds,
            1,
            structure_type=copy_structure,
            skill_multiplier=best_multiplier,
            lab_rig_te_percent=copy_te,
        )
        copy_total_seconds = copy_time_seconds(
            target_header.copy_duration_seconds,
            target_node.runs or 1,
            structure_type=copy_structure,
            skill_multiplier=best_multiplier,
            lab_rig_te_percent=copy_te,
        )

    for cut in result.cycles:
        cut.consumer_name = catalog.names.get(cut.consumer_type_id)
        cut.material_name = catalog.names.get(cut.material_type_id)

    return ChainPlan(
        chain=result,
        participants=participant_rows,
        target_owned=owned_map.get(target_header.blueprint_type_id, []),
        copy_facility=copy_facility,
        product_families=mfg_families,
        reactor_families=rxn_families,
        copy_seconds_per_run=copy_seconds_per_run,
        copy_total_seconds=copy_total_seconds,
        source_stock=source_stock,
        material_source_refs=material_sources,
        buffer_source_refs=buffer_refs,
        buffer_stock=buffer_stock,
        invention_overlays=invention_overlays,
        decryptor_stock=decryptor_stock,
        t1_inputs=t1_inputs,
        t1_input_types=t1_input_types,
    )
