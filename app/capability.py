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
  valid invention recipe (in-pool by the M8 decision; the recipe's
  science skills count under the skills gap) → a synced LP offer the
  pool's balance covers (≥ an offer's lp_cost at 1 unit) → else a
  blueprint gap. BPC-run sufficiency stays plan-time: capability never
  counts runs. The source-BPC an invention consumes is acquisition
  detail, matching chain_plan's overlay convention.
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
from dataclasses import asdict, dataclass

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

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
from .models import (
    CapabilityMatchRow,
    CapabilitySnapshot,
    Character,
    CharacterLoyalty,
    LpOffer,
    UniverseCorporation,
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
class SkillGap:
    """One skill the pool holds nobody at the required level for, at
    the max level any chain node requires. `best_holder_*` carries the
    underleveled-holder state (the Hel's Capital Ship Construction 1→4:
    a holder below the requirement still names who could train); None
    and 0 mean no holder at all."""

    skill_id: int
    name: str
    required_level: int
    best_holder_name: str | None
    best_holder_level: int
    node_names: tuple[str, ...]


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


@dataclass
class CapabilityMatch:
    """One target's match result: the buildability class, the typed
    gap lists (deduped by type, the pool-level facts), and the resolved
    chain the per-node gap report will render against (a later slice —
    the engine carries it so the surface never re-walks)."""

    target_type_id: int
    target_name: str
    buildability: str
    skill_gaps: list[SkillGap]
    blueprint_gaps: list[BlueprintGap]
    lp_gaps: list[LpGap]
    facility_gaps: list[FacilityGap]
    chain: ChainResult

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

    for type_id in sorted(occurrences):
        nodes = occurrences[type_id]
        node_names = tuple(node.name for node in nodes)
        header = catalog.headers[type_id]
        bp_type_id = header.blueprint_type_id

        # The blueprint-path ladder: usable copy → invention → LP → gap.
        invention_taken = False
        if bp_type_id not in facts.owned_blueprint_types:
            if bp_type_id in facts.invention_recipes:
                invention_taken = True
            else:
                offers = facts.lp_offers.get(bp_type_id, ())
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

    skill_gaps: list[SkillGap] = []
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
        if best_level >= required_level:
            continue  # a holder at level — not a gap
        skill_gaps.append(
            SkillGap(
                skill_id=skill_id,
                name=skill_names[skill_id],
                required_level=required_level,
                best_holder_name=best_name,
                best_holder_level=best_level,
                node_names=tuple(sorted(skill_nodes[skill_id])),
            )
        )

    if facility_gaps:
        buildability = BLOCKED
    elif skill_gaps or blueprint_gaps or lp_gaps:
        buildability = PARTIAL
    else:
        buildability = PRODUCIBLE

    return CapabilityMatch(
        target_type_id=chain.target_type_id,
        target_name=catalog.names.get(
            chain.target_type_id, f"#{chain.target_type_id}"
        ),
        buildability=buildability,
        skill_gaps=skill_gaps,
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
) -> PoolFacts:
    """The bulk-read pool facts over the given id sets — chain-scoped
    for match_target, catalog-wide for the batch pass. Every read is
    set-at-a-time, so one shared call covers any number of targets."""
    owned = await usable_blueprint_types(
        db,
        bp_type_ids,
        corporation_id=pool.corporation_id,
        participant_ids=pool.ids,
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
        blueprint_names=await type_names(db, bp_type_ids),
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
    re-render state)."""

    matches: list[CapabilityMatch]
    pool: Pool


async def match_catalog(
    db: AsyncSession, *, participants: list[int] | None = None
) -> CapabilityBatch | None:
    """Match the whole buildable catalog against the pool: one shared
    bulk-read catalog, one cyclic precompute, one pool-facts read, then
    the pure match per product. None when the catalog is empty."""
    product_ids = await catalog_product_ids(db)
    if not product_ids:
        return None
    catalog = await build_chain_catalog(db, product_ids)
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
    facts = await build_pool_facts(db, pool, bp_type_ids, list(catalog.headers))
    matches = [
        classify_target(
            resolve_chain(type_id, 1, catalog, cyclic=cyclic), catalog, facts
        )
        for type_id in product_ids
        if type_id in catalog.headers
    ]
    return CapabilityBatch(matches=matches, pool=pool)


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


async def refresh_capability_snapshot(
    db: AsyncSession, *, participants: list[int] | None = None
) -> CapabilitySnapshot | None:
    """Run the catalog-scale match for the pool and replace its
    snapshot wholesale — the header and every match row go in one
    transaction, so a reader never sees a half-written pool. None when
    the catalog is empty."""
    batch = await match_catalog(db, participants=participants)
    if batch is None:
        return None
    counts = {PRODUCIBLE: 0, PARTIAL: 0, BLOCKED: 0}
    for match in batch.matches:
        counts[match.buildability] += 1
    old = (
        await db.execute(
            select(CapabilitySnapshot).where(
                CapabilitySnapshot.pool_key == batch.pool.pool_key
            )
        )
    ).scalar_one_or_none()
    if old is not None:
        # The DB-level cascade clears the match rows (make_engine's
        # foreign-keys pragma enforces it).
        await db.delete(old)
        await db.flush()
    snapshot = CapabilitySnapshot(
        pool_key=batch.pool.pool_key,
        corporation_id=batch.pool.corporation_id,
        participants_json=json.dumps(batch.pool.ids),
        product_count=len(batch.matches),
        class_counts_json=json.dumps(counts),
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
            skill_gaps=match.gap_counts[GAP_SKILL],
            blueprint_gaps=match.gap_counts[GAP_BLUEPRINT],
            lp_gaps=match.gap_counts[GAP_LP],
            facility_gaps=match.gap_counts[GAP_FACILITY],
            total_gaps=match.total_gaps,
            gap_json=_gaps_json(match),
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
    db: AsyncSession, *, participants: list[int] | None = None
) -> CapabilitySnapshot | None:
    """The page's read path: the pool's snapshot, computing it on a
    first visit (the pass is ~2s live — acceptable inside one request;
    the lock keeps concurrent first-visits from double-computing)."""
    pool = await resolve_pool(db, participants)
    snapshot = await capability_snapshot_for(db, pool.pool_key)
    if snapshot is not None:
        return snapshot
    async with _SNAPSHOT_LOCK:
        snapshot = await capability_snapshot_for(db, pool.pool_key)
        if snapshot is not None:
            return snapshot  # lost the race — the winner's result stands
        return await refresh_capability_snapshot(db, participants=participants)


# The ranked table's within-group order: the fixed buildability
# grouping first (producible → partial → blocked), then Fewest gaps
# (total ascending), then name — the composed selector's active chip.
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
) -> tuple[list[CapabilityMatchRow], int, int]:
    """One page of the ranked table: the rows in (group, total gaps,
    name) order plus the clamped page number and page count. The
    caller renders; the order is the whole sort story."""
    total = (
        await db.execute(
            select(func.count())
            .select_from(CapabilityMatchRow)
            .where(CapabilityMatchRow.snapshot_id == snapshot.id)
        )
    ).scalar_one()
    pages = max(1, -(-total // page_size))
    used_page = min(max(1, page), pages)
    rows = (
        (
            await db.execute(
                select(CapabilityMatchRow)
                .where(CapabilityMatchRow.snapshot_id == snapshot.id)
                .order_by(
                    _BUILDABILITY_RANK,
                    CapabilityMatchRow.total_gaps,
                    CapabilityMatchRow.target_name,
                )
                .offset((used_page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )
    return rows, used_page, pages
