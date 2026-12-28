"""The M12 capability match engine (slice 1): what the pool is
positioned to build. Per-target lazy — one resolved chain walked at
1 unit (existence-level: a gap means the pool holds no path at all,
never a quantity short), every buildable node checked for the four gap
types, and the result classified producible / partial / blocked with a
typed gap list.

Definitions of record (settled 2026-12-02, pinned by
tests/test_capability.py):

- **Blueprint path** — the ladder is a usable owned copy (an original,
  or a BPC with ≥1 remaining run; a spent copy is not a path) → a
  valid invention recipe whose source blueprint the pool holds a
  usable path to (in-pool by the M8 decision; the recipe's science
  skills count under the skills gap; a source held nowhere leaves a
  blueprint gap on the source itself — the owner's refinement,
  2026-12-25: invention consumes source-BPC runs, so the source —
  ideally the BPO — is a requirement at existence level, and
  invention from nothing is not a path. Relic grades carry no source
  blueprint) → a synced LP offer the pool's
  balance covers (≥ an offer's lp_cost at 1 unit) → else a
  blueprint gap. BPC-run sufficiency stays plan-time: capability never
  counts runs.
- **Facility gap** — stations host every manufacturing node except the
  supercapital classes; reactions are structure-only. A node is
  facility-gapped iff its requirement has no host in {stations} ∪
  {registered facilities}: a reactions node with no reactions
  registration, or a Supercarrier/Titan-group product with no
  registered manufacturing facility carrying supercapital assembly.
  The product-side classification is the curated invGroup-name set
  below, the mirror of the registry's curated structure-level flag.
- **Class** — a facility gap blocks (no registered host is structural:
  acquire/train/earn cannot close it); any blueprint/skill/LP gap is
  partial (the fork's remediations); none is producible.

Skills dedupe by skill at the max required level with the pool's best
holder (the underleveled-holder state); blueprints, LP offers, and
facility nodes dedupe by type — pool-level facts, stable under the
walk's (type, phase) recurrence. The catalog-scale pass (slice 2)
walks many targets over one shared catalog; `cyclic` threads through
to resolve_chain for exactly that.
"""

import asyncio
import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .esi.world import (
    KIND_PUBLIC_CONTRACTS,
    PUBLIC_OWNER_ID,
    PUBLIC_OWNER_TYPE,
)
from .facilities import registration_rows
from .industry import (
    RecipeSkill,
    active_skill_levels,
    activity_skills,
    catalog_product_ids,
    material_categories,
    type_names,
    usable_blueprint_types,
)
from .invention import (
    InventionRecipe,
    choose_source,
    invention_facts,
    invention_recipes,
)
from .margins import MarginOutcome, basis_json, catalog_margins
from .markets import CostBasis, HubRow, basis_slug
from .models import (
    CapabilityMatchRow,
    CapabilitySnapshot,
    Character,
    CharacterLoyalty,
    Contract,
    ContractItem,
    DataSync,
    LpOffer,
    MarketOrder,
    UniverseCorporation,
    UniverseRegion,
)
from .planner import (
    SDE_ACTIVITY_KEYS,
    ChainCatalog,
    ChainResult,
    build_chain_catalog,
    resolve_chain,
)

# --- Vocabulary ---------------------------------------------------------------

GAP_SKILL = "skill"
GAP_BLUEPRINT = "blueprint"
GAP_LP = "lp"
GAP_FACILITY = "facility"

PRODUCIBLE = "producible"
PARTIAL = "partial"
BLOCKED = "blocked"

# The curated product-side supercapital classification: invGroup names
# whose manufacturing no station hosts — the mirror of the registry's
# curated structure-level supercapital_assembly flag (facilities.py's
# pattern: a CCP change is a table edit, and both sides of the pin
# live in data, not logic). Verified against the live mirror 2026-12-02:
# the Hel and Ragnarok sit in Supercarrier and Titan.
SUPERCAPITAL_GROUP_NAMES = frozenset({"Supercarrier", "Titan"})


# --- Gap records ---------------------------------------------------------------


@dataclass(frozen=True)
class LpOfferVariant:
    """The existence-level slice of one synced loyalty-store offer:
    which corporation's store and what one purchase costs in LP. The
    offer's quantity (BPCs per offer) is plan-time detail — at 1 unit a
    single purchase of any variant suffices."""

    corporation_id: int
    lp_cost: int


@dataclass(frozen=True)
class SkillState:
    """One required skill at the max level any chain node requires,
    with the pool's best holder — the report's full skill surface
    (`is_gap` False rows are the held states, rendered beside the gaps
    so a covered target's report still reads). `best_holder_*` carries
    the underleveled-holder state (the Hel's Capital Ship Construction
    1→4: a holder below the requirement still names who could train);
    None and 0 mean no holder at all."""

    skill_id: int
    name: str
    required_level: int
    best_holder_name: str | None
    best_holder_level: int
    node_names: tuple[str, ...]
    is_gap: bool


@dataclass(frozen=True)
class BlueprintGap:
    """One blueprint type with no in-pool path of any kind (no usable
    copy, no invention recipe, no LP offer) — acquisition's subject.
    `activity_id` distinguishes blueprints (1) from reaction formulas
    (11) for the report's grouping."""

    blueprint_type_id: int
    name: str
    activity_id: int
    node_names: tuple[str, ...]


@dataclass(frozen=True)
class LpGap:
    """One LP-offered blueprint the pool's balance cannot buy at the
    cheapest offer — currency-gated, not acquisition-gated. The
    corporation's LP balance sums the participants' synced
    character_loyalty rows; corporation LP is un-fetchable today (ESI
    issue #1350) and stays curated until M16."""

    blueprint_type_id: int
    name: str
    corporation_id: int
    corporation_name: str | None
    lp_cost: int
    balance: int
    node_names: tuple[str, ...]


@dataclass(frozen=True)
class FacilityGap:
    """One node whose producing requirement no station hosts and no
    registered facility carries: `requirement` is "reactions" (a
    reaction node with no refinery registered) or "supercapital" (a
    Supercarrier/Titan-group product with no supercapital-assembly
    facility registered). Structural — the blocked class's only cause."""

    type_id: int
    name: str
    requirement: str
    node_names: tuple[str, ...]


@dataclass
class PoolFacts:
    """Everything the per-target checks consult, bulk-read by
    match_target (or hand-built by the pure tests): the pool's usable
    blueprint types and skill sheets, the chain's required skills per
    (blueprint, activity) plus the invention science skills per
    invention-sourced blueprint, the LP offers and pooled balances, the
    registry's two facility flags, and the name/group lookups the gap
    records carry."""

    owned_blueprint_types: set[int]
    levels: dict[int, dict[int, int]]
    participant_names: dict[int, str]
    required_skills: dict[tuple[int, int], tuple[RecipeSkill, ...]]
    invention_recipes: dict[int, InventionRecipe]
    invention_skills: dict[int, tuple[RecipeSkill, ...]]
    lp_offers: dict[int, tuple[LpOfferVariant, ...]]
    lp_balances: dict[int, int]
    corporation_names: dict[int, str]
    blueprint_names: dict[int, str]
    has_reactions_facility: bool
    has_supercapital_facility: bool
    node_groups: dict[int, str | None]
    # The T2 invention sources the pool holds a usable path for (an
    # original or a ≥1-run copy — the owner's ask, 2026-12-25:
    # invention consumes source-BPC runs, so the source blueprint is
    # a requirement at existence level, invention from nothing is not
    # a path). Defaults empty: the pure tests' hand-built facts carry
    # no invention sources unless a test names them.
    owned_source_types: set[int] = field(default_factory=set)


@dataclass
class CapabilityMatch:
    """One target's match result: the buildability class, whether any
    chain node builds from an invention-sourced blueprint (the settled
    in-pool path — a producible match may hold no blueprint at all),
    the typed gap lists (deduped by type, the pool-level facts), the
    FULL skill surface (held states beside gaps — the report renders
    both), and the resolved chain (the report's node view)."""

    target_type_id: int
    target_name: str
    buildability: str
    via_invention: bool
    skill_states: list[SkillState]
    blueprint_gaps: list[BlueprintGap]
    lp_gaps: list[LpGap]
    facility_gaps: list[FacilityGap]
    chain: ChainResult

    @property
    def skill_gaps(self) -> list[SkillState]:
        """The gap subset of the skill surface — the ranked table's
        count and the class rule read this."""
        return [state for state in self.skill_states if state.is_gap]

    @property
    def gap_counts(self) -> dict[str, int]:
        return {
            GAP_SKILL: len(self.skill_gaps),
            GAP_BLUEPRINT: len(self.blueprint_gaps),
            GAP_LP: len(self.lp_gaps),
            GAP_FACILITY: len(self.facility_gaps),
        }

    @property
    def total_gaps(self) -> int:
        return sum(self.gap_counts.values())


# --- The pure match (hermetic — no DB) -----------------------------------------


def _merge_blueprint_gap(
    gaps: list[BlueprintGap],
    blueprint_type_id: int,
    name: str,
    node_names: tuple[str, ...],
) -> None:
    """Append a blueprint gap keyed by type, merging node names when
    the type is already gapped (a chain node and an invention source
    can share a blueprint type — one acquisition row, every blocked
    node named)."""
    for idx, gap in enumerate(gaps):
        if gap.blueprint_type_id == blueprint_type_id:
            gaps[idx] = replace(
                gap,
                node_names=tuple(dict.fromkeys((*gap.node_names, *node_names))),
            )
            return
    gaps.append(
        BlueprintGap(
            blueprint_type_id=blueprint_type_id,
            name=name,
            activity_id=1,
            node_names=node_names,
        )
    )


def classify_target(
    chain: ChainResult, catalog: ChainCatalog, facts: PoolFacts
) -> CapabilityMatch:
    """Match one resolved chain against the pool at existence level.
    The walk's (type, phase) occurrences collapse to per-type checks —
    every gap is a pool-level fact — while each gap record references
    the node names it blocks for the report."""
    occurrences: dict[int, list] = {}
    for node in chain.buildable_nodes:
        occurrences.setdefault(node.type_id, []).append(node)

    skill_required: dict[int, int] = {}  # skill id -> max required level
    skill_names: dict[int, str] = {}
    skill_nodes: dict[int, set[str]] = {}
    blueprint_gaps: list[BlueprintGap] = []
    lp_gaps: list[LpGap] = []
    facility_gaps: list[FacilityGap] = []
    invention_pathed = False

    for type_id in sorted(occurrences):
        nodes = occurrences[type_id]
        node_names = tuple(node.name for node in nodes)
        header = catalog.headers[type_id]
        bp_type_id = header.blueprint_type_id

        # The blueprint-path ladder: usable copy → invention (its
        # source held — invention consumes source-BPC runs) → LP → gap.
        invention_taken = False
        if bp_type_id not in facts.owned_blueprint_types:
            if bp_type_id in facts.invention_recipes:
                invention_taken = True
                invention_pathed = True
                # The source gate (the owner's ask, 2026-12-25): the
                # path is invention FROM the source blueprint — an
                # original (ideally) or a usable copy — so a source
                # the pool holds nothing of leaves a blueprint gap on
                # the source itself, the acquisition that unlocks the
                # path. Relic grades (multiple sources) carry no
                # source blueprint and stay out.
                recipe = facts.invention_recipes[bp_type_id]
                if len(recipe.sources) == 1:
                    source = recipe.sources[0]
                    if source.source_type_id not in facts.owned_source_types:
                        _merge_blueprint_gap(
                            blueprint_gaps,
                            source.source_type_id,
                            facts.blueprint_names.get(
                                source.source_type_id,
                                f"#{source.source_type_id}",
                            ),
                            node_names,
                        )
            else:
                # Only LP-priced offers count as the LP path: the
                # dataset's zero-LP rows are item/ISK-priced trades
                # (pirate-ship BPCs against nexus chips and the like)
                # — not currency-gated, and the pool's item stock is
                # not an existence-level fact, so those types fall
                # back to blueprint gaps with the offers visible in
                # the report's acquisition panel (owner direction
                # 2026-12-03).
                offers = tuple(
                    offer
                    for offer in facts.lp_offers.get(bp_type_id, ())
                    if offer.lp_cost >= 1
                )
                if offers and not any(
                    facts.lp_balances.get(offer.corporation_id, 0)
                    >= offer.lp_cost
                    for offer in offers
                ):
                    best = min(
                        offers,
                        key=lambda offer: (offer.lp_cost, offer.corporation_id),
                    )
                    lp_gaps.append(
                        LpGap(
                            blueprint_type_id=bp_type_id,
                            name=facts.blueprint_names.get(
                                bp_type_id, f"#{bp_type_id}"
                            ),
                            corporation_id=best.corporation_id,
                            corporation_name=facts.corporation_names.get(
                                best.corporation_id
                            ),
                            lp_cost=best.lp_cost,
                            balance=facts.lp_balances.get(
                                best.corporation_id, 0
                            ),
                            node_names=node_names,
                        )
                    )
                elif not offers:
                    blueprint_gaps.append(
                        BlueprintGap(
                            blueprint_type_id=bp_type_id,
                            name=facts.blueprint_names.get(
                                bp_type_id, f"#{bp_type_id}"
                            ),
                            activity_id=header.activity_id,
                            node_names=node_names,
                        )
                    )

        # Skill gates: the producing activity's requirements, plus the
        # invention science skills when that path is the one taken.
        required = list(
            facts.required_skills.get(
                (bp_type_id, header.activity_id), ()
            )
        )
        if invention_taken:
            required += facts.invention_skills.get(bp_type_id, ())
        for gate in required:
            if gate.level > skill_required.get(gate.skill_id, 0):
                skill_required[gate.skill_id] = gate.level
            skill_names[gate.skill_id] = gate.name
            skill_nodes.setdefault(gate.skill_id, set()).update(node_names)

        # The facility check: stations host everything except reactions
        # and supercapital assembly.
        activity_key = SDE_ACTIVITY_KEYS.get(
            header.activity_id, "manufacturing"
        )
        if activity_key == "reactions":
            if not facts.has_reactions_facility:
                facility_gaps.append(
                    FacilityGap(
                        type_id=type_id,
                        name=catalog.names.get(type_id, f"#{type_id}"),
                        requirement="reactions",
                        node_names=node_names,
                    )
                )
        elif facts.node_groups.get(type_id) in SUPERCAPITAL_GROUP_NAMES:
            if not facts.has_supercapital_facility:
                facility_gaps.append(
                    FacilityGap(
                        type_id=type_id,
                        name=catalog.names.get(type_id, f"#{type_id}"),
                        requirement="supercapital",
                        node_names=node_names,
                    )
                )

    skill_states: list[SkillState] = []
    for skill_id in sorted(skill_required):
        required_level = skill_required[skill_id]
        best_level = 0
        best_name: str | None = None
        for character_id, levels in facts.levels.items():
            level = levels.get(skill_id, 0)
            if level > best_level:
                best_level = level
                best_name = facts.participant_names.get(
                    character_id, f"#{character_id}"
                )
        skill_states.append(
            SkillState(
                skill_id=skill_id,
                name=skill_names[skill_id],
                required_level=required_level,
                best_holder_name=best_name,
                best_holder_level=best_level,
                node_names=tuple(sorted(skill_nodes[skill_id])),
                is_gap=best_level < required_level,
            )
        )

    if facility_gaps:
        buildability = BLOCKED
    elif any(state.is_gap for state in skill_states) or (
        blueprint_gaps or lp_gaps
    ):
        buildability = PARTIAL
    else:
        buildability = PRODUCIBLE

    return CapabilityMatch(
        target_type_id=chain.target_type_id,
        target_name=catalog.names.get(
            chain.target_type_id, f"#{chain.target_type_id}"
        ),
        buildability=buildability,
        via_invention=invention_pathed,
        skill_states=skill_states,
        blueprint_gaps=blueprint_gaps,
        lp_gaps=lp_gaps,
        facility_gaps=facility_gaps,
        chain=chain,
    )


# --- The orchestrator (bulk reads → PoolFacts → the pure match) -----------------


@dataclass
class Pool:
    """The resolved participant pool: the corporation whose blueprints
    scope the match (the main's, regardless of participants — the
    chain_plan convention), the participant character ids, and the
    canonical `pool_key` snapshots key on."""

    corporation_id: int | None
    ids: list[int]
    names: dict[int, str]
    pool_key: str


async def resolve_pool(
    db: AsyncSession, participants: list[int] | None = None
) -> Pool:
    """The participant pool, mirroring chain_plan's resolution: the
    main's corporation members by default, else the explicit list. The
    pool key is the corporation plus the sorted participant ids, so a
    pool and an explicit selection of exactly its members are one
    pool."""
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
                    select(Character)
                    .where(Character.character_id.in_(pool_ids))
                    .order_by(Character.name)
                )
            )
            .scalars()
            .all()
            if pool_ids
            else []
        )
    ids = [character.character_id for character in roster]
    corporation_id = main.corporation_id if main is not None else None
    corp = str(corporation_id) if corporation_id is not None else "none"
    return Pool(
        corporation_id=corporation_id,
        ids=ids,
        names={character.character_id: character.name for character in roster},
        pool_key=f"corp:{corp}|chars:{','.join(str(i) for i in sorted(ids))}",
    )


async def build_pool_facts(
    db: AsyncSession,
    pool: Pool,
    bp_type_ids: list[int],
    node_type_ids: list[int],
    *,
    claimed_runs: Mapping[int, int] | None = None,
) -> PoolFacts:
    """The bulk-read pool facts over the given id sets — chain-scoped
    for match_target, catalog-wide for the batch pass. Every read is
    set-at-a-time, so one shared call covers any number of targets.
    #552: `claimed_runs` nets the ACTIVE/APPROVED campaigns'
    spoken-for BPC runs off the chain blueprints' existence read (the
    opportunities scan's pass — the capability census stays
    unclaimed)."""
    owned = await usable_blueprint_types(
        db,
        bp_type_ids,
        corporation_id=pool.corporation_id,
        participant_ids=pool.ids,
        claimed_runs=claimed_runs,
    )
    levels = await active_skill_levels(db, pool.ids) if pool.ids else {}
    required_skills = await activity_skills(db, bp_type_ids)

    # Invention paths for the unowned types, and their science gates.
    unowned = [bp for bp in bp_type_ids if bp not in owned]
    recipes = await invention_recipes(db, unowned)
    invention_skills: dict[int, tuple[RecipeSkill, ...]] = {}
    source_ids = sorted(
        {choose_source(recipe).source_type_id for recipe in recipes.values()}
    )
    facts_by_source = await invention_facts(db, source_ids) if source_ids else {}
    for bp_type_id, recipe in recipes.items():
        source = choose_source(recipe)
        invention_facts_row = facts_by_source.get(source.source_type_id)
        if invention_facts_row is not None:
            invention_skills[bp_type_id] = invention_facts_row.skills

    # The T2 invention sources' usability (the owner's ask,
    # 2026-12-25): an invention consumes source-BPC runs, so the
    # source blueprint — ideally the BPO — is a requirement at
    # existence level; invention from nothing is not a path. Relic
    # grades (multiple sources) carry no source blueprint — their
    # relics are items, and item stock is never an existence-level
    # fact — so only the single-source (T2) recipes contribute.
    t2_source_ids = sorted(
        {
            recipe.sources[0].source_type_id
            for recipe in recipes.values()
            if len(recipe.sources) == 1
        }
    )
    owned_sources = (
        await usable_blueprint_types(
            db,
            t2_source_ids,
            corporation_id=pool.corporation_id,
            participant_ids=pool.ids,
        )
        if t2_source_ids
        else set()
    )

    # LP offers for types with neither a copy nor a recipe, and the
    # pool's balances at every offering corporation.
    lp_offers: dict[int, tuple[LpOfferVariant, ...]] = {}
    lp_candidates = [bp for bp in unowned if bp not in recipes]
    if lp_candidates:
        rows = (
            (
                await db.execute(
                    select(LpOffer).where(LpOffer.type_id.in_(lp_candidates))
                )
            )
            .scalars()
            .all()
        )
        by_type: dict[int, list[LpOfferVariant]] = {}
        for row in rows:
            by_type.setdefault(row.type_id, []).append(
                LpOfferVariant(corporation_id=row.corporation_id,
                               lp_cost=row.lp_cost)
            )
        lp_offers = {bp: tuple(variants) for bp, variants in by_type.items()}
    lp_balances: dict[int, int] = {}
    if pool.ids:
        for row in (
            (
                await db.execute(
                    select(CharacterLoyalty).where(
                        CharacterLoyalty.character_id.in_(pool.ids)
                    )
                )
            )
            .scalars()
            .all()
        ):
            lp_balances[row.corporation_id] = (
                lp_balances.get(row.corporation_id, 0) + row.points
            )
    corporation_names: dict[int, str] = {}
    offer_corps = {
        variant.corporation_id
        for variants in lp_offers.values()
        for variant in variants
    }
    if offer_corps:
        corporation_names = dict(
            (
                await db.execute(
                    select(
                        UniverseCorporation.corporation_id,
                        UniverseCorporation.name,
                    ).where(
                        UniverseCorporation.corporation_id.in_(offer_corps)
                    )
                )
            ).all()
        )

    # The registry's two flags and the name/group lookups.
    registrations = await registration_rows(db)
    classified = await material_categories(db, node_type_ids)
    return PoolFacts(
        owned_blueprint_types=owned,
        levels=levels,
        participant_names=pool.names,
        required_skills=required_skills,
        invention_recipes=recipes,
        invention_skills=invention_skills,
        lp_offers=lp_offers,
        lp_balances=lp_balances,
        corporation_names=corporation_names,
        blueprint_names=await type_names(
            db, sorted({*bp_type_ids, *t2_source_ids})
        ),
        has_reactions_facility=any(
            row.activity == "reactions" for row in registrations
        ),
        has_supercapital_facility=any(
            row.activity == "manufacturing" and row.supercapital_assembly
            for row in registrations
        ),
        node_groups={
            type_id: classified.get(type_id, (None, None))[1]
            for type_id in node_type_ids
        },
        owned_source_types=owned_sources,
    )


def occurrence_keys(chain: ChainResult, catalog: ChainCatalog) -> set[int]:
    """The chain's distinct buildable product types — the id set the
    group classification read keys on."""
    return {node.type_id for node in chain.buildable_nodes}


async def match_target(
    db: AsyncSession,
    target_type_id: int,
    *,
    participants: list[int] | None = None,
    catalog: ChainCatalog | None = None,
    cyclic: set[int] | None = None,
) -> CapabilityMatch | None:
    """Resolve one target's chain and match it against the pool. The
    match is pool-relative: an out-of-pool owner's blueprint is not a
    path. `catalog`/`cyclic` let a caller walking many targets share
    one bulk-read catalog and its precomputed on-cycle set. None when
    the type is not a catalog product."""
    if catalog is None:
        catalog = await build_chain_catalog(db, [target_type_id])
    if catalog is None or target_type_id not in catalog.headers:
        return None
    chain = resolve_chain(target_type_id, 1, catalog, cyclic=cyclic)
    pool = await resolve_pool(db, participants)
    bp_type_ids = sorted(
        {
            catalog.headers[node.type_id].blueprint_type_id
            for node in chain.buildable_nodes
        }
    )
    facts = await build_pool_facts(
        db, pool, bp_type_ids, sorted(occurrence_keys(chain, catalog))
    )
    return classify_target(chain, catalog, facts)


# --- The catalog-scale batch (M12 slice 2) --------------------------------------
#
# One shared catalog walk over the whole buildable catalog (the census
# membership rule), pool facts read once, every target classified —
# ~1.7s for 5,014 products against the live mirror. The result lands
# in the DB snapshot the ranked page pages over, refreshed on demand.


@dataclass
class CapabilityBatch:
    """match_catalog's output: every catalog product's match plus the
    pool it was matched against (the snapshot's key and the picker's
    re-render state), and the shared catalog + effective target list —
    the margin pass (app/margins.py) re-resolves chains through the
    same bulk-read catalog instead of walking it again."""

    matches: list[CapabilityMatch]
    pool: Pool
    catalog: ChainCatalog
    product_ids: list[int]


async def match_catalog(
    db: AsyncSession,
    *,
    participants: list[int] | None = None,
    product_ids: list[int] | None = None,
    claimed_runs: Mapping[int, int] | None = None,
) -> CapabilityBatch | None:
    """Match the buildable catalog against the pool: one shared
    bulk-read catalog, one cyclic precompute, one pool-facts read, then
    the pure match per product. None when the catalog is empty.
    `product_ids` narrows the seed set (#495's liquidity pre-filter:
    the opportunities scan matches only the traded candidates at
    seconds scale; None is the full census). #552:
    `claimed_runs` nets the ACTIVE/APPROVED campaigns' spoken-for
    BPC runs (the opportunities pass — the capability census stays
    unclaimed)."""
    seed_ids = (
        product_ids
        if product_ids is not None
        else await catalog_product_ids(db)
    )
    if not seed_ids:
        return None
    catalog = await build_chain_catalog(db, seed_ids)
    if catalog is None:
        return None
    # The shared on-cycle set — planner's SCC pass, imported from its
    # private home (a public wrapper would only forward).
    from .planner import _cyclic_types

    cyclic = _cyclic_types(catalog)
    pool = await resolve_pool(db, participants)
    bp_type_ids = sorted(
        {header.blueprint_type_id for header in catalog.headers.values()}
    )
    facts = await build_pool_facts(
        db,
        pool,
        bp_type_ids,
        list(catalog.headers),
        claimed_runs=claimed_runs,
    )
    targets = [type_id for type_id in seed_ids if type_id in catalog.headers]
    matches = [
        classify_target(
            resolve_chain(type_id, 1, catalog, cyclic=cyclic), catalog, facts
        )
        for type_id in targets
    ]
    return CapabilityBatch(
        matches=matches, pool=pool, catalog=catalog, product_ids=targets
    )


def _gaps_json(match: CapabilityMatch) -> str:
    """The typed gap lists as JSON — the per-target gap report's input
    (a later slice), stored on the snapshot row so the report never
    re-walks."""
    return json.dumps(
        {
            GAP_SKILL: [asdict(gap) for gap in match.skill_gaps],
            GAP_BLUEPRINT: [asdict(gap) for gap in match.blueprint_gaps],
            GAP_LP: [asdict(gap) for gap in match.lp_gaps],
            GAP_FACILITY: [asdict(gap) for gap in match.facility_gaps],
        }
    )


# Snapshot writes are serialized per process: two first-visits (or a
# refresh racing one) must not interleave their wholesale replaces.
_SNAPSHOT_LOCK = asyncio.Lock()


def snapshot_key(
    pool: Pool,
    hub: HubRow | None,
    basis: CostBasis | None,
    buy_hub: HubRow | None = None,
) -> str:
    """The canonical snapshot key: the pool composition PLUS the
    margin pricing identity (the hub row id and the cost-basis slug).
    The margin slice's compute-site decision — market and basis are
    view state that selects the key, so each combination keeps its own
    snapshot and margins always ride the match they were priced with.
    No hub (nothing enabled in the registry) keys `mkt:none`: the
    match stands, the margins are all None. A SPLIT buy hub (issue
    #189) keys `bmkt:{id}` after the sell id — only when it differs,
    so single-market keys (and every pre-split snapshot) are unchanged
    and stay valid."""
    if hub is None:
        return f"{pool.pool_key}|mkt:none"
    key = f"{pool.pool_key}|mkt:{hub.id}"
    if buy_hub is not None and buy_hub.id != hub.id:
        key += f"|bmkt:{buy_hub.id}"
    return key + f"|basis:{basis_slug(basis or CostBasis())}"


async def refresh_capability_snapshot(
    db: AsyncSession,
    *,
    participants: list[int] | None = None,
    hub: HubRow | None = None,
    basis: CostBasis | None = None,
    buy_hub: HubRow | None = None,
) -> CapabilitySnapshot | None:
    """Run the catalog-scale match for the pool — and, at a chosen
    hub and cost basis, the margin pass over the same shared catalog —
    then replace that key's snapshot wholesale: the header and every
    match row go in one transaction, so a reader never sees a
    half-written pool. `buy_hub` is the split buy side (issue #189);
    None keeps the single-market pricing. None when the catalog is
    empty."""
    batch = await match_catalog(db, participants=participants)
    if batch is None:
        return None
    margins: dict[int, MarginOutcome] = {}
    if hub is not None:
        margins = await catalog_margins(
            db,
            catalog=batch.catalog,
            product_ids=batch.product_ids,
            hub=hub,
            basis=basis,
            buy_hub=buy_hub,
        )
    counts = {PRODUCIBLE: 0, PARTIAL: 0, BLOCKED: 0}
    for match in batch.matches:
        counts[match.buildability] += 1
    key = snapshot_key(batch.pool, hub, basis, buy_hub)
    old = (
        await db.execute(
            select(CapabilitySnapshot).where(
                CapabilitySnapshot.pool_key == key
            )
        )
    ).scalar_one_or_none()
    if old is not None:
        # The DB-level cascade clears the match rows (make_engine's
        # foreign-keys pragma enforces it).
        await db.delete(old)
        await db.flush()
    snapshot = CapabilitySnapshot(
        pool_key=key,
        corporation_id=batch.pool.corporation_id,
        participants_json=json.dumps(batch.pool.ids),
        product_count=len(batch.matches),
        class_counts_json=json.dumps(counts),
        market_id=hub.id if hub is not None else None,
        buy_market_id=(
            buy_hub.id
            if buy_hub is not None and hub is not None and buy_hub.id != hub.id
            else None
        ),
        basis_json=basis_json(basis),
    )
    db.add(snapshot)
    await db.flush()
    db.add_all(
        CapabilityMatchRow(
            snapshot_id=snapshot.id,
            target_type_id=match.target_type_id,
            target_name=match.target_name,
            group_name=next(
                (
                    node.group_name
                    for phase in match.chain.phases
                    for node in phase.nodes
                    if node.is_target
                ),
                None,
            ),
            buildability=match.buildability,
            via_invention=match.via_invention,
            skill_gaps=match.gap_counts[GAP_SKILL],
            blueprint_gaps=match.gap_counts[GAP_BLUEPRINT],
            lp_gaps=match.gap_counts[GAP_LP],
            facility_gaps=match.gap_counts[GAP_FACILITY],
            total_gaps=match.total_gaps,
            gap_json=_gaps_json(match),
            margin_percent=(
                margins[match.target_type_id].margin_percent
                if match.target_type_id in margins
                else None
            ),
            margin_unpriced=(
                margins[match.target_type_id].unpriced
                if match.target_type_id in margins
                else 0
            ),
            margin_output=(
                margins[match.target_type_id].output_count
                if match.target_type_id in margins
                else None
            ),
            margin_stub=(
                margins[match.target_type_id].stub
                if match.target_type_id in margins
                else False
            ),
        )
        for match in batch.matches
    )
    await db.commit()
    return snapshot


async def capability_snapshot_for(
    db: AsyncSession, pool_key: str
) -> CapabilitySnapshot | None:
    """The pool's stored snapshot, if one has been computed."""
    return (
        await db.execute(
            select(CapabilitySnapshot).where(
                CapabilitySnapshot.pool_key == pool_key
            )
        )
    ).scalar_one_or_none()


async def ensure_capability_snapshot(
    db: AsyncSession,
    *,
    participants: list[int] | None = None,
    hub: HubRow | None = None,
    basis: CostBasis | None = None,
    buy_hub: HubRow | None = None,
) -> CapabilitySnapshot | None:
    """The page's read path: the pool's snapshot at the viewed market
    and basis, computing it on a first visit (the pass is ~2s live —
    acceptable inside one request; the lock keeps concurrent
    first-visits from double-computing)."""
    pool = await resolve_pool(db, participants)
    key = snapshot_key(pool, hub, basis, buy_hub)
    snapshot = await capability_snapshot_for(db, key)
    if snapshot is not None:
        return snapshot
    async with _SNAPSHOT_LOCK:
        snapshot = await capability_snapshot_for(db, key)
        if snapshot is not None:
            return snapshot  # lost the race — the winner's result stands
        return await refresh_capability_snapshot(
            db, participants=participants, hub=hub, basis=basis, buy_hub=buy_hub
        )


# The ranked table's within-group sorts (the composed selector's chip
# pair): Fewest gaps (the default) or Est. margin — the margin slice's
# active ranking, unpriced rows last (the degrade convention).
SORT_GAPS = "gaps"
SORT_MARGIN = "margin"

# The ranked table's sortable columns in header order, with each
# column's natural first direction (the jobs/journal pattern, owner
# direction 2026-12-17): product name A→Z, fewest gaps first, best
# margin first. Buildability stays the fixed grouping axis (the
# 2026-12-03 rule: a ranking of buildable products leads with
# buildable products), so it never sorts.
CAPABILITY_SORT_KEYS: tuple[tuple[str, str], ...] = (
    ("name", "asc"),
    ("gaps", "asc"),
    ("margin", "desc"),
)

# The fixed buildability grouping's rank: producible → partial →
# blocked, ahead of either within-group sort.
_BUILDABILITY_RANK = case(
    (CapabilityMatchRow.buildability == PRODUCIBLE, 0),
    (CapabilityMatchRow.buildability == PARTIAL, 1),
    (CapabilityMatchRow.buildability == BLOCKED, 2),
    else_=3,
)


async def paged_matches(
    db: AsyncSession,
    snapshot: CapabilitySnapshot,
    *,
    page: int,
    page_size: int,
    buildability: str | None = None,
    sort: str = SORT_GAPS,
    sort_desc: bool = False,
) -> tuple[list[CapabilityMatchRow], int, int]:
    """One page of the ranked table: the rows in the fixed buildability
    grouping, within-group ordered by the chosen column sort (owner
    direction 2026-12-17: the per-column header pattern — name, gaps,
    or margin, each flippable; fewest gaps ascending is the default) —
    plus the clamped page number and page count, optionally narrowed
    to one buildability group (the footer's count links filter the
    table; the grouping itself stays fixed). The margin order keeps
    its demotion tiers in BOTH directions (the owner's 2026-12-03
    call: real margins first, then the sell-side-only stubs, then the
    unpriced — the direction flips only the percent). The caller
    renders; the order is the whole sort story."""
    conditions = [CapabilityMatchRow.snapshot_id == snapshot.id]
    if buildability is not None:
        conditions.append(CapabilityMatchRow.buildability == buildability)
    if sort == "name":
        name_col = (
            CapabilityMatchRow.target_name.desc()
            if sort_desc
            else CapabilityMatchRow.target_name.asc()
        )
        within = (name_col,)
    elif sort == "margin":
        # Three tiers: real margins, then the sell-side-only stubs
        # below every real one, then the unpriced rows — a plain
        # stub-flag-first key would rank unpriced rows above stubs
        # (the flag outranks the NULLS LAST). The tier order stands
        # in both directions; only the percent flips.
        margin_tier = case(
            (CapabilityMatchRow.margin_percent.is_(None), 2),
            (CapabilityMatchRow.margin_stub, 1),
            else_=0,
        )
        percent = (
            CapabilityMatchRow.margin_percent.desc()
            if sort_desc
            else CapabilityMatchRow.margin_percent.asc()
        )
        within = (
            margin_tier,
            percent,
            CapabilityMatchRow.target_name,
        )
    else:
        gaps_col = (
            CapabilityMatchRow.total_gaps.desc()
            if sort_desc
            else CapabilityMatchRow.total_gaps.asc()
        )
        within = (
            gaps_col,
            CapabilityMatchRow.target_name,
        )
    total = (
        await db.execute(
            select(func.count())
            .select_from(CapabilityMatchRow)
            .where(and_(*conditions))
        )
    ).scalar_one()
    pages = max(1, -(-total // page_size))
    used_page = min(max(1, page), pages)
    rows = (
        (
            await db.execute(
                select(CapabilityMatchRow)
                .where(and_(*conditions))
                .order_by(_BUILDABILITY_RANK, *within)
                .offset((used_page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    return rows, used_page, pages


# --- The gap report's acquisition reads (M12 slice 3) ----------------------------
#
# The report re-matches its target live (match_target — always current,
# and the full skill surface is not in the snapshot); these reads feed
# the acquisition-detail panel from the synced tables. The panel is an
# availability drill-down, never a transaction: matched listings,
# orders, and offers, with one action (Open in planner) — the
# 2026-11-18 no-pre-calculation-purchase-intent rule.


@dataclass(frozen=True)
class ContractListing:
    """One exact-contents public contract for a wanted blueprint type
    (the contract_backfill matching rules: every line is the wanted
    included type — a pack mixing types is a bundle, never a match),
    with the per-line BPC facts the panel renders."""

    contract_id: int
    price: int
    region_name: str
    # (type name, quantity, is BPC, runs, ME, TE) per line
    lines: tuple[tuple[str, int, bool, int | None, int | None, int | None], ...]


async def contracts_synced(db: AsyncSession) -> bool:
    """Whether the contracts family has ever synced — an unscanned
    market makes no availability claim (the honest empty state)."""
    return (
        await db.get(
            DataSync, (KIND_PUBLIC_CONTRACTS, PUBLIC_OWNER_TYPE, PUBLIC_OWNER_ID)
        )
        is not None
    )


async def contract_listings(
    db: AsyncSession, blueprint_type_id: int
) -> list[ContractListing]:
    """The exact-contents contract matches for one blueprint type with
    per-listing detail — the panel's contract path. DB-pure: contracts,
    contract_items, region names, type names."""
    candidate_ids = set(
        (
            await db.execute(
                select(ContractItem.contract_id).where(
                    ContractItem.type_id == blueprint_type_id,
                    ContractItem.is_included,
                )
            )
        ).scalars()
    )
    if not candidate_ids:
        return []
    lines = (
        await db.execute(
            select(
                ContractItem.contract_id,
                ContractItem.type_id,
                ContractItem.quantity,
                ContractItem.is_blueprint_copy,
                ContractItem.runs,
                ContractItem.material_efficiency,
                ContractItem.time_efficiency,
                ContractItem.is_included,
            ).where(ContractItem.contract_id.in_(candidate_ids))
        )
    ).all()
    uniform: dict[int, bool] = {}
    by_contract: dict[int, list[tuple]] = {}
    for row in lines:
        (contract_id, type_id, quantity, is_bpc, runs, me, te,
         is_included) = row
        if (
            not is_included
            or type_id != blueprint_type_id
            or uniform.get(contract_id) is False
        ):
            uniform[contract_id] = False  # bundle or exchange line
            continue
        uniform[contract_id] = True
        by_contract.setdefault(contract_id, []).append(
            (type_id, quantity, is_bpc, runs, me, te)
        )
    exact_ids = {
        contract_id for contract_id, ok in uniform.items() if ok
    }
    if not exact_ids:
        return []
    contracts = (
        await db.execute(
            select(
                Contract.contract_id,
                Contract.price,
                Contract.region_id,
            ).where(Contract.contract_id.in_(exact_ids))
        )
    ).all()
    region_names = dict(
        (
            await db.execute(
                select(
                    UniverseRegion.region_id, UniverseRegion.name
                ).where(
                    UniverseRegion.region_id.in_(
                        {row.region_id for row in contracts}
                    )
                )
            )
        ).all()
    )
    type_name = await type_names(db, [blueprint_type_id])
    wanted_name = type_name.get(blueprint_type_id, f"#{blueprint_type_id}")
    return [
        ContractListing(
            contract_id=row.contract_id,
            price=row.price,
            region_name=region_names.get(
                row.region_id, f"region {row.region_id}"
            ),
            lines=tuple(
                (wanted_name, quantity, is_bpc, runs, me, te)
                for (_type_id, quantity, is_bpc, runs, me, te)
                in by_contract[row.contract_id]
            ),
        )
        for row in sorted(contracts, key=lambda row: row.price)
    ]


@dataclass(frozen=True)
class SellSummary:
    """The sell-side availability of one type from the synced order
    books — the NPC-seeded formulas' market path (a real read, not a
    curated pin: seeded originals carry standing sell orders at the
    synced hubs)."""

    order_count: int
    lowest_price: float | None


async def type_sell_summary(
    db: AsyncSession, type_id: int
) -> SellSummary:
    rows = (
        (
            await db.execute(
                select(MarketOrder.price).where(
                    MarketOrder.type_id == type_id,
                    MarketOrder.is_buy_order.is_(False),
                )
            )
        )
        .scalars()
        .all()
    )
    return SellSummary(
        order_count=len(rows),
        lowest_price=min(rows) if rows else None,
    )


# --- The LP portfolio card (M12 slice 4) ------------------------------------------
#
# The TFI set's persisted view promoted to an input on the ranked page:
# the pool's loyalty balances per corporation, with the wrong-currency
# state as its own computed thing (LP does not convert between
# corporations — wealth at a store no gap wants is a real state, not an
# error). Scoping settled 2026-12-03: the PICKER POOL's balances, the
# same scope the match and lp_acquisition read. Corporations the pool's
# LP-gated types want render even at zero (the shortfall from nothing
# is the acquisition front's story); zero-balance corporations nothing
# wants stay hidden (the lp_acquisition v1 noise rule).


@dataclass(frozen=True)
class LpPortfolioRow:
    """One corporation's row: the pooled balance and why it matters —
    `wanted_types` counts the pool's LP-gated types whose cheapest path
    runs through this store (0 = wrong-currency wealth). `holders`
    breaks the balance down per participant (the roster-wide picker
    spans corporations, so WHO holds the currency is part of the
    story), largest first."""

    corporation_id: int
    name: str
    balance: int
    wanted_types: int
    holders: tuple[tuple[str, int], ...]


async def lp_portfolio(
    db: AsyncSession,
    snapshot: CapabilitySnapshot | None,
    *,
    participants: list[int] | None = None,
) -> list[LpPortfolioRow]:
    """The pool's loyalty portfolio: pooled character_loyalty balances
    per corporation, annotated with the snapshot's LP-gap demand. The
    wanted set reads the SNAPSHOT (the page's own cached match — the
    card is an input to its ranking, not a live re-match); the balances
    are live reads. Rows order wanted-first (demand descending), then
    balance descending."""
    pool = await resolve_pool(db, participants)

    wanted: dict[int, int] = {}  # corporation id → LP-gated type count
    if snapshot is not None:
        for (gap_json,) in (
            await db.execute(
                select(CapabilityMatchRow.gap_json).where(
                    CapabilityMatchRow.snapshot_id == snapshot.id,
                    CapabilityMatchRow.lp_gaps > 0,
                )
            )
        ).all():
            for gap in json.loads(gap_json)[GAP_LP]:
                wanted[gap["corporation_id"]] = (
                    wanted.get(gap["corporation_id"], 0) + 1
                )

    balances: dict[int, int] = {}
    holders: dict[int, list[tuple[str, int]]] = {}
    if pool.ids:
        for row in (
            (
                await db.execute(
                    select(CharacterLoyalty).where(
                        CharacterLoyalty.character_id.in_(pool.ids)
                    )
                )
            )
            .scalars()
            .all()
        ):
            balances[row.corporation_id] = (
                balances.get(row.corporation_id, 0) + row.points
            )
            holders.setdefault(row.corporation_id, []).append(
                (pool.names.get(row.character_id,
                                f"#{row.character_id}"), row.points)
            )

    # The portfolio's rows are the corporations the pool HOLDS loyalty
    # at (any balance) — wanted stores nobody has ever earned at are
    # the report's per-target story, not this card's. Zero-balance
    # rows stay only when something wants the currency.
    corporations = {
        corporation_id
        for corporation_id, balance in balances.items()
        if balance > 0 or corporation_id in wanted
    }
    names: dict[int, str] = {}
    if corporations:
        names = dict(
            (
                await db.execute(
                    select(
                        UniverseCorporation.corporation_id,
                        UniverseCorporation.name,
                    ).where(
                        UniverseCorporation.corporation_id.in_(corporations)
                    )
                )
            ).all()
        )
    return sorted(
        (
            LpPortfolioRow(
                corporation_id=corporation_id,
                name=names.get(corporation_id, f"#{corporation_id}"),
                balance=balances.get(corporation_id, 0),
                wanted_types=wanted.get(corporation_id, 0),
                holders=tuple(
                    sorted(
                        holders.get(corporation_id, []),
                        key=lambda holder: (-holder[1], holder[0]),
                    )
                ),
            )
            for corporation_id in corporations
        ),
        key=lambda row: (-row.wanted_types, -row.balance, row.name),
    )
