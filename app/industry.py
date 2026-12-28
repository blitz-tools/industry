"""Industry data view layer: pure DB reads for the blueprint, job, and
skill pages (character and corporation). The planner (M4+) builds on
these joins — blueprints carry ME/TE/runs the planner multiplies against,
jobs carry the activity ids that join the SDE, skills feed time math and
slot ceilings.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from urllib.parse import urlencode

from sqlalchemy import (
    String,
    and_,
    asc,
    bindparam,
    cast,
    false,
    func,
    literal,
    or_,
    select,
    text,
)
from sqlalchemy import desc as sql_desc
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from .esi.assets import (
    KIND_CHAR_SKILLS,
    OFFICE_FLAGS,
    OFFICE_TYPE_ID,
    OWNER_CHARACTER,
    OWNER_CORPORATION,
    RENAMABLE_GROUPS,
)
from .models import (
    Asset,
    Blueprint,
    BuildPlanNode,
    Character,
    CostIndex,
    DataSync,
    IndustryJob,
    MarketPrice,
    Skill,
    SkillQueue,
    UniverseLocation,
    UniverseType,
)

# ramActivities ids (the SDE is the authority once M2 lands; this covers
# everything ESI reports today).
ACTIVITY_LABELS = {
    1: "Manufacturing",
    2: "Research (Tech)",
    3: "Research TE",
    4: "Research ME",
    5: "Copying",
    7: "Duplication",
    8: "Invention",
    9: "Reactions",
}

# Job statuses that occupy a slot or await delivery; the history toggle
# adds the terminal ones (delivered, cancelled, reverted).
ACTIVE_JOB_STATUSES = frozenset({"active", "paused", "ready"})

# Status → badge color class on the jobs table.
JOB_STATUS_CLASSES = {
    "active": "ok",
    "ready": "ok",
    "paused": "warn",
    "delivered": "done",
    "cancelled": "failed",
    "reverted": "failed",
}

# Roman numerals for skill levels (EVE training caps at V).
SKILL_LEVELS = {1: "I", 2: "II", 3: "III", 4: "IV", 5: "V"}


# --- M9 slot math: skill → job-slot pools (dogma-pinned 2026-12-03) --------
#
# Industry jobs draw from three SEPARATE slot pools — manufacturing,
# research (ME/TE research, copying, invention), and reaction — each
# granted by its own skill pair over a base of 1 slot (live-proven:
# the pool roster peaked at 10 concurrent manufacturing jobs
# 2026-09-12 at Mass Production 5 + Advanced Mass Production 4; true
# max is 11, not the reference model's 10). Pinned from live ESI
# dogma (/universe/types + /dogma/attributes, cross-checked against
# the mirror's skill descriptions — provenance and the worked live
# closes in MILESTONES.md M9's pickup note): each granting skill
# carries its pool's slot-bonus attribute at +1 slot per level.
# Remote-install range is per family as well: 5 jumps per level of
# the pool's remote skill, max 25; level 0 means same-system only.


@dataclass(frozen=True)
class SlotPool:
    """One activity family's job-slot pool: which skills grant slots
    and which grants remote-install range. A CCP balance pass is a
    table edit, never a code change (the facilities.py rule)."""

    key: str
    # The dogma attribute that grants the pool's slots (provenance
    # only — the mirror carries no dgmTypeAttributes table).
    slot_attribute_id: int
    # +1 slot per level of each, over the base.
    slot_skills: tuple[int, ...]
    # The remote-install range skill for the family.
    remote_skill_id: int
    base: int = 1


SLOT_POOLS: dict[str, SlotPool] = {
    "manufacturing": SlotPool(
        "manufacturing",
        450,  # manufacturingSlotBonus
        (3387, 24625),  # Mass Production, Advanced Mass Production
        24268,  # Supply Chain Management
    ),
    "research": SlotPool(
        "research",
        471,  # laboratorySlotsBonus
        (3406, 24624),  # Laboratory Operation, Advanced Laboratory Operation
        24270,  # Scientific Networking
    ),
    "reaction": SlotPool(
        "reaction",
        2661,  # reactionSlotBonus
        (45748, 45749),  # Mass Reactions, Advanced Mass Reactions
        45750,  # Remote Reactions
    ),
}

# Which slot pool a synced job's ESI activity id draws from (the same
# id domain as ACTIVITY_LABELS; reactions report as 9 or 11 — see
# plans.ACTIVITY_RECONCILE). Ids outside the map hold no slot today
# (ramActivities is fully enumerated here).
ACTIVITY_SLOT_POOLS: dict[int, str] = {
    1: "manufacturing",
    2: "research",
    3: "research",
    4: "research",
    5: "research",
    7: "research",
    8: "research",
    9: "reaction",
    11: "reaction",
}

# HISTORICAL RECORD (pinned 2026-12-05, decoded 2026-12-20 — #450):
# the copy-time "maxProductionLimit factor" table, live-pinned from
# the synced job history at Amamake's Police Weapons Facility (the
# Sotiyo) by AI-5 installers. The decode, from the synced BPC table's
# licensed runs: the model was never mpl-keyed — per-BPC copy time is
# LICENSED-RUNS-keyed (planner.copy_time_seconds: a5 × 0.75 × licensed
# × BPCs × hull × skill × the lab rig TE), and this table reads
# exactly 0.595 × 0.465 × {2, 10, 25} — the observation basis (Sotiyo
# 0.70 × AI-5 0.85) times the 0.465-effective constant (0.75 × 0.62,
# the lab rig absorbed) times the licensed settings of the measurement
# jobs: Thrasher copies at 2 licensed, CTR/CPG at 10, AIPS/LSBU/rig
# BPs at 25. Every old-model puzzle resolves: the "exactly constant
# per mpl group" was constant licensed settings; the k-ratios 5.0 and
# 2.5 are the licensed ratios 10/2 and 25/10; the "not known to be
# smooth" curve is linear in licensed; the "flat SDE base contradicted
# 3–7×" was a5 × licensed vs a5. Nothing reads this table — the
# decoded model is the measurement of record; the evidence chain
# lives on issues #442/#450.
COPY_TIME_MPL_FACTORS: dict[int, float] = {
    20: 0.553347,  # Thrasher BP, two 20-BPC jobs at 2 licensed
    40: 2.766750,  # CTR (5- and 10-BPC jobs at 10 licensed, thrice-reproduced)
    200: 6.916875,  # AIPS/LSBU (10-BPC jobs at 25 licensed; the 7-BPC job agrees)
}
# The observation basis: Sotiyo hull time × AI-5 skill — the decode's
# 0.595 term. Kept with the table as the old model's record.
COPY_FACTOR_BASIS = 0.70 * 0.85


@dataclass
class BlueprintRow:
    item_id: int
    type_id: int
    type_name: str | None
    # Imageserver render: originals ("bp") and copies ("bpc") need their
    # dedicated blueprint endpoints (see templates.type_icon_url).
    icon_kind: str
    material_efficiency: int
    time_efficiency: int
    runs: int | None  # -1 marks an original (unlimited runs)
    # Resolved name; ESI's quantity is a sentinel (-2 copy, -1/1 original)
    # and never a real count, so it is not carried.
    location_name: str
    location_flag: str
    # Owning character's name; None on single-owner (corporation) views.
    owner_name: str | None = None
    # The raw location id (station/structure or container item id) the
    # one-hop location_name resolved from — the location-path resolver
    # (app.locations) walks it to full depth.
    location_id: int | None = None
    # The owning side's kind and id — the resolver's walk is
    # owner-scoped (the asset snapshot that provides the hops).
    owner_type: str | None = None
    owner_id: int | None = None
    # #187's plan chips: this row's planner deep-links — one per
    # activity 1/11 product the blueprint can load, carrying the
    # pre-filled target and count ({'label', 'href', 'title'}). Filled
    # by blueprint_plan_chips; empty means no chip (an exhausted copy,
    # or a blueprint the mirror can't decode).
    plan_chips: tuple[dict, ...] = ()

    @property
    def is_original(self) -> bool:
        return self.runs == -1 or self.runs is None


@dataclass
class JobRow:
    job_id: int
    activity: str
    blueprint_type_id: int
    blueprint_type_name: str | None
    installer_name: str | None  # None: not one of the tracked characters
    installer_id: int
    runs: int
    successful_runs: int | None
    status: str
    start_date: datetime | None
    end_date: datetime | None
    # Owning character's name; None on single-owner (corporation) views.
    owner_name: str | None = None

    @property
    def status_class(self) -> str:
        return JOB_STATUS_CLASSES.get(self.status, "warn")


@dataclass
class SkillRow:
    skill_id: int
    name: str | None
    trained_level: int
    active_level: int  # includes implant/booster effects
    skillpoints: int

    @property
    def trained_roman(self) -> str:
        return SKILL_LEVELS.get(self.trained_level, str(self.trained_level))

    @property
    def active_roman(self) -> str:
        return SKILL_LEVELS.get(self.active_level, str(self.active_level))


@dataclass
class SkillSummary:
    """One character's skill sheet at a glance (the skills page's default
    view); counts and total SP read 0 before the first sync."""

    character: Character
    skill_count: int
    total_sp: int
    status: str | None  # None = never synced
    detail: str | None
    synced_at: datetime | None


# --- Blueprint facets (the blueprints pages' filters, 2026-12-06) ----
#
# The classification reads the mirror (raw SQL, the catalog section's
# convention): every rule below is a data read, never a guess — the
# tree depths, metaGroup ids, and group names were probed against the
# live mirror at implementation.

# The market-group tree's fixed depth pair: a blueprint type's own
# market group sits at depth 3 below the "Blueprints & Reactions" root
# (root > Ships > Destroyers > Minmatar), so TYPE = the depth-1
# ancestor ("Ships") and SUB-TYPE = the depth-2 ancestor
# ("Destroyers") — the owner's example exactly. Families with shorter
# paths fall back: the own group is the sub-type at depth 2, and a
# depth-1 own group has no sub-type (the type IS the family).
FACET_TYPE_DEPTH = 1
FACET_SUBTYPE_DEPTH = 2

# The product's metaGroup → the tech bucket (blueprint types carry no
# meta rows of their own; the product's meta is the signal — probed
# live: metaGroup 14 is Tech III and 3 is Storyline, NOT the classic
# ids). Anything present beyond these maps to faction — the
# catch-all "special variant" bucket (officer/deadspace/abyssal
# blueprints barely exist; when they do, faction is the honest shelf).
TECH_BUCKET_BY_META = {2: "t2", 14: "t3"}
TECH_T2, TECH_T3, TECH_FACTION = "t2", "t3", "faction"
TECH_CHOICES = (
    ("t1", "Tech I"),
    (TECH_FACTION, "Faction / storyline"),
    (TECH_T2, "Tech II"),
    (TECH_T3, "Tech III"),
    ("capital", "Capital"),
)

# The capital bucket (owner call: ALL capital-classed blueprints —
# ships, construction components, modules). Ship and component
# blueprint groups name their class; capital modules share plain
# module groups but their TYPE names carry the "Capital " prefix; the
# four jump freighters share the plain Freighter group and are named.
# A CCP group reshuffle is a table edit (the HULL_BONUSES pattern).
CAPITAL_BP_GROUPS = frozenset(
    {
        "Titan Blueprint",
        "Supercarrier Blueprints",
        "Carrier Blueprint",
        "Dreadnought Blueprint",
        "Force Auxiliary Blueprint",
        "Capital Industrial Ship Blueprint",
        "Capital Construction Blueprints",
        "Advanced Capital Construction Component Blueprints",
    }
)
CAPITAL_BP_TYPES = frozenset(
    {"Anshar Blueprint", "Ark Blueprint", "Rhea Blueprint", "Nomad Blueprint"}
)


@dataclass(frozen=True)
class BlueprintFilters:
    """The blueprints pages' URL-state facets: kind (bpo/bpc), the
    market-group tree pair (category = the depth-1 "type" node id,
    group = the depth-2 "sub-type" node id), and the tech bucket."""

    kind: str | None = None  # "bpo" | "bpc"
    category: int | None = None
    group: int | None = None
    tech: str | None = None


async def blueprint_facets(
    db: AsyncSession, owner_type: str, owner_ids: list[int] | None
) -> dict[int, dict]:
    """Per blueprint TYPE over an owner set: the market-group path
    (own/parent/grandparent ids+names for the type > sub-type filters)
    and the classification (tech bucket, capital flag). Reads the
    mirror raw — the whole market-group table is 2k rows, loaded once
    and walked in Python; the per-type read joins invTypes for the
    market group and group name, and the product's metaGroup through
    the activity-products table. Types with no mirror row (dump
    orphans) read as pathless T1 — the page's name fallback owns that
    state."""
    conditions = ["b.owner_type = :owner_type"]
    params: dict[str, object] = {"owner_type": owner_type}
    if owner_ids is not None:
        conditions.append(
            "b.owner_id IN (" + ",".join(f":oid{i}" for i in range(len(owner_ids))) + ")"
        )
        params.update({f"oid{i}": oid for i, oid in enumerate(owner_ids)})
    where = " AND ".join(conditions)
    rows = (
        await db.execute(
            text(
                "SELECT DISTINCT b.type_id, it.marketGroupID, it.typeName,"
                " g.groupName,"
                " (SELECT mt.metaGroupID FROM sde_industryActivityProducts p"
                "   JOIN sde_invMetaTypes mt ON mt.typeID = p.productTypeID"
                "  WHERE p.typeID = b.type_id AND p.activityID = 1 LIMIT 1)"
                f" FROM blueprints b LEFT JOIN sde_invTypes it ON it.typeID = b.type_id"
                " LEFT JOIN sde_invGroups g ON g.groupID = it.groupID"
                f" WHERE {where}"
            ),
            params,
        )
    ).all()
    # The market-group table once: id -> (parent_id, name).
    groups = {
        market_group_id: (parent_id, name)
        for market_group_id, parent_id, name in (
            await db.execute(
                text("SELECT marketGroupID, parentGroupID, marketGroupName"
                     " FROM sde_invMarketGroups")
            )
        ).all()
    }

    def path(market_group_id: int | None) -> list[int]:
        """The chain from the root down to the group (ids only)."""
        chain: list[int] = []
        current = market_group_id
        while current is not None and current in groups:
            chain.append(current)
            current = groups[current][0]
        chain.reverse()  # root-first
        return chain

    facets: dict[int, dict] = {}
    for type_id, market_group_id, type_name, group_name, meta in rows:
        chain = path(market_group_id)
        # Depth from the chain root: chain[0] is the tree root
        # ("Blueprints & Reactions"); the facet levels sit below it.
        category_id = chain[FACET_TYPE_DEPTH] if len(chain) > FACET_TYPE_DEPTH else None
        subtype_id = (
            chain[FACET_SUBTYPE_DEPTH] if len(chain) > FACET_SUBTYPE_DEPTH else None
        )
        if meta is None or meta == 1:
            tech = "t1"
        elif meta in TECH_BUCKET_BY_META:
            tech = TECH_BUCKET_BY_META[meta]
        else:
            tech = TECH_FACTION
        is_capital = (
            (group_name in CAPITAL_BP_GROUPS)
            or (type_name in CAPITAL_BP_TYPES)
            or (type_name is not None and type_name.startswith("Capital "))
        )
        facets[type_id] = {
            "category_id": category_id,
            "category_name": (
                groups[category_id][1] if category_id in groups else None
            ),
            "subtype_id": subtype_id,
            "subtype_name": groups[subtype_id][1] if subtype_id in groups else None,
            "tech": "capital" if is_capital else tech,
            "is_capital": is_capital,
        }
    return facets


def blueprint_filter_types(
    facets: dict[int, dict], filters: BlueprintFilters
) -> set[int] | None:
    """The type ids a market/tech filter narrows to (None = no
    narrowing — every type passes). The kind filter is SQL-side (a
    row property, not a type property)."""
    if filters.category is None and filters.group is None and filters.tech is None:
        return None
    matching = set()
    for type_id, facet in facets.items():
        if filters.category is not None and facet["category_id"] != filters.category:
            continue
        if filters.group is not None and facet["subtype_id"] != filters.group:
            continue
        if filters.tech is not None and facet["tech"] != filters.tech:
            continue
        matching.add(type_id)
    return matching


async def normalize_blueprint_filters(
    db: AsyncSession, filters: BlueprintFilters
) -> BlueprintFilters:
    """Coherent filter state (the 2026-12-06 review catch): a sub-type
    survives only under its own type IN THE MARKET TREE (one indexed
    lookup — validity is a property of the tree, not of what the owner
    happens to hold). The form's dependent select only disables on the
    NEXT render, so clearing or swapping the type can submit a stale
    group — and a hand-built or stale URL can carry one from another
    family, or with no type at all. The group drops silently (the
    server stays authoritative over link construction); the JS cascade
    reset in app.js keeps well-formed submits clean so this is the
    backstop."""
    if filters.group is None:
        return filters
    parent = (
        await db.execute(
            text(
                "SELECT parentGroupID FROM sde_invMarketGroups"
                " WHERE marketGroupID = :group"
            ),
            {"group": filters.group},
        )
    ).scalar_one_or_none()
    if parent is None or parent != filters.category:
        return replace(filters, group=None)
    return filters


def blueprint_facet_options(
    facets: dict[int, dict],
) -> tuple[list[dict], list[dict]]:
    """The dropdown option lists over an owner set (the assets-page
    rule: options reflect the owner filter only, never the other
    facets, so relaxing a filter shows what it would offer): the
    depth-1 types and depth-2 sub-types present, name-ordered, with
    their counts."""
    categories: dict[int, dict] = {}
    subtypes: dict[int, dict] = {}
    for facet in facets.values():
        category_id = facet["category_id"]
        if category_id is not None:
            entry = categories.setdefault(
                category_id,
                {"id": category_id, "name": facet["category_name"], "count": 0},
            )
            entry["count"] += 1
        subtype_id = facet["subtype_id"]
        if subtype_id is not None:
            entry = subtypes.setdefault(
                subtype_id,
                {
                    "id": subtype_id,
                    "name": facet["subtype_name"],
                    "category": category_id,
                    "count": 0,
                },
            )
            entry["count"] += 1
    return (
        sorted(categories.values(), key=lambda row: row["name"] or ""),
        sorted(subtypes.values(), key=lambda row: row["name"] or ""),
    )


def parse_blueprint_params(
    params,
) -> tuple[BlueprintFilters, str | None, bool]:
    """The blueprints pages' filter/sort URL state: `kind` (bpo/bpc),
    `cat`/`grp` (the market-tree pair, ids), `tech` (the bucket key),
    `sort` + `dir`. Malformed values drop silently (the server stays
    authoritative over link construction — the planner-state rule)."""

    def as_int(name: str) -> int | None:
        raw = params.get(name, "").strip()
        return int(raw) if raw.isdigit() else None

    kind = params.get("kind", "").strip()
    tech = params.get("tech", "").strip()
    filters = BlueprintFilters(
        kind=kind if kind in ("bpo", "bpc") else None,
        category=as_int("cat"),
        group=as_int("grp"),
        tech=tech if tech in {key for key, _label in TECH_CHOICES} else None,
    )
    sort = params.get("sort", "").strip() or None
    return filters, sort, params.get("dir", "").strip() == "desc"


def blueprint_param_pairs(
    filters: BlueprintFilters,
    sort: str | None,
    sort_desc: bool,
    extra: Sequence[tuple[str, str]] = (),
) -> list[tuple[str, str]]:
    """The blueprints pages' carried state as query pairs — everything
    the pager and header links must keep: the page's own params (the
    character selection), the facets, and the active sort. The page
    number rides last (pager_entries appends it)."""
    pairs: list[tuple[str, str]] = list(extra)
    if filters.kind:
        pairs.append(("kind", filters.kind))
    if filters.category is not None:
        pairs.append(("cat", str(filters.category)))
    if filters.group is not None:
        pairs.append(("grp", str(filters.group)))
    if filters.tech:
        pairs.append(("tech", filters.tech))
    if sort:
        pairs.append(("sort", sort))
        pairs.append(("dir", "desc" if sort_desc else "asc"))
    return pairs


def blueprint_sort_links(
    base: str,
    filters: BlueprintFilters,
    current_sort: str | None,
    current_desc: bool,
    extra: Sequence[tuple[str, str]] = (),
) -> dict[str, str]:
    """The sortable headers' hrefs: the current state's params with the
    column applied — clicking the sorted column flips the direction,
    any other starts ascending. `extra` carries the page's own params
    (the character selection) so sorting never drops them."""
    state: list[tuple[str, str]] = list(extra)
    if filters.kind:
        state.append(("kind", filters.kind))
    if filters.category is not None:
        state.append(("cat", str(filters.category)))
    if filters.group is not None:
        state.append(("grp", str(filters.group)))
    if filters.tech:
        state.append(("tech", filters.tech))
    links: dict[str, str] = {}
    for key in ("type", "character", "me", "te", "runs", "location", "flag"):
        direction = "asc" if current_sort == key and current_desc else "desc"
        # Hmm: a fresh column starts ascending; only the sorted column
        # offers the flip. Computed per key below.
        if current_sort == key:
            pairs = [*state, ("sort", key), ("dir", direction)]
        else:
            pairs = [*state, ("sort", key), ("dir", "asc")]
        links[key] = f"{base}?{urlencode(pairs)}"
    return links


async def blueprints_page(
    db: AsyncSession,
    *,
    owner_type: str,
    owner_ids: list[int] | None,
    page: int,
    page_size: int,
    filters: BlueprintFilters | None = None,
    facets: dict[int, dict] | None = None,
    sort: str | None = None,
    desc: bool = False,
) -> tuple[list[BlueprintRow], int, int]:
    """One page of an owner set's blueprints, name-ordered by default.
    Location names come from the universe cache (asset syncs populate
    it); unknown locations read as None and the template falls back to
    the raw id. `owner_ids` None means every owner of that type. The
    facet filters (2026-12-06): `facets` is the owner set's
    blueprint_facets() read (the route computes it once for the
    dropdown options too); the market/tech filters narrow to the
    matching type ids, the kind filter is row-side SQL, and `sort`
    picks a whitelisted column with `desc` for the direction — the
    default (owner, name, item) order always breaks ties."""
    conditions = [Blueprint.owner_type == owner_type]
    if owner_ids is not None:
        conditions.append(Blueprint.owner_id.in_(owner_ids))
    if filters is not None:
        if filters.kind == "bpo":
            conditions.append(or_(Blueprint.runs == -1, Blueprint.runs.is_(None)))
        elif filters.kind == "bpc":
            conditions.append(Blueprint.runs >= 0)
        matching = blueprint_filter_types(facets or {}, filters)
        if matching is not None:
            conditions.append(
                Blueprint.type_id.in_(matching) if matching else false()
            )
    # Count with the same join the rows use: the character view's inner
    # Character join hides orphaned owner ids (a forgotten character's
    # leftovers), and a count that includes them would disagree with the
    # rendered rows and the pagination boundaries.
    count_query = select(func.count()).select_from(Blueprint).where(*conditions)
    if owner_type == OWNER_CHARACTER:
        count_query = count_query.join(
            Character, Character.character_id == Blueprint.owner_id
        )
    total = (await db.execute(count_query)).scalar_one()
    pages = max(1, -(-total // page_size))
    page = min(max(1, page), pages)

    type_name = func.coalesce(
        UniverseType.name, "#" + cast(Blueprint.type_id, String)
    )
    # A blueprint's location_id may be a station/structure — or the item
    # id of the office/container it sits in (ESI reports office contents
    # against the office item itself). The owner's asset snapshot provides
    # the hop: item id → its denormalized top-level parent location.
    parent_location = aliased(UniverseLocation)
    location_name = func.coalesce(
        UniverseLocation.name,
        parent_location.name,
        "#" + cast(Blueprint.location_id, String),
    )
    # The character view can span several owners, so it selects and groups
    # by the owner's name (characters always resolve — rows only exist for
    # stored characters — so the join is inner); the single-owner
    # corporation view selects a NULL instead of joining.
    owner_char = aliased(Character)
    multi_owner = owner_type == OWNER_CHARACTER
    owner_name = owner_char.name if multi_owner else literal(None)
    columns = [
        Blueprint.item_id,
        Blueprint.type_id,
        UniverseType.name,
        Blueprint.material_efficiency,
        Blueprint.time_efficiency,
        Blueprint.runs,
        location_name,
        Blueprint.location_flag,
        owner_name,
    ]
    order = [owner_name, type_name, Blueprint.item_id] if multi_owner else [
        type_name, Blueprint.item_id
    ]
    # The sortable columns (the assets fragment-table precedent: a
    # whitelisted key per header link, direction toggling). "character"
    # only exists on the multi-owner view.
    sort_columns = {
        "type": type_name,
        "me": Blueprint.material_efficiency,
        "te": Blueprint.time_efficiency,
        "runs": Blueprint.runs,
        "location": location_name,
        "flag": Blueprint.location_flag,
    }
    if multi_owner:
        sort_columns["character"] = owner_name
    if sort in sort_columns:
        column = sort_columns[sort]
        direction = sql_desc(column) if desc else asc(column)
        # The default order breaks ties (minus the sorted column itself
        # when it leads — name sorts don't re-apply the name key).
        tiebreak = order[1:] if sort in ("type", "character") else order
        order = [direction, *tiebreak]
    query = (
        select(*columns)
        .outerjoin(UniverseType, UniverseType.type_id == Blueprint.type_id)
        .outerjoin(
            UniverseLocation, UniverseLocation.location_id == Blueprint.location_id
        )
        .outerjoin(
            Asset,
            and_(
                Asset.owner_type == owner_type,
                Asset.owner_id == Blueprint.owner_id,
                Asset.item_id == Blueprint.location_id,
            ),
        )
        .outerjoin(
            parent_location,
            parent_location.location_id == Asset.parent_location_id,
        )
    )
    if multi_owner:
        query = query.join(owner_char, owner_char.character_id == Blueprint.owner_id)
    rows_raw = (
        await db.execute(
            query.where(*conditions)
            .order_by(*order)
            .limit(page_size)
            .offset((page - 1) * page_size)
        )
    ).all()
    rows = [
        BlueprintRow(
            item_id=item_id,
            type_id=type_id,
            type_name=name or f"Unknown type #{type_id}",
            icon_kind="bp" if runs in (-1, None) else "bpc",
            material_efficiency=me,
            time_efficiency=te,
            runs=runs,
            location_name=loc_name,
            location_flag=flag,
            owner_name=owner,
        )
        for (item_id, type_id, name, me, te, runs, loc_name, flag, owner) in rows_raw
    ]
    return rows, total, page


async def blueprint_plan_chips(db: AsyncSession, rows: Sequence[BlueprintRow]) -> None:
    """#187's plan chips, filled in place: each blueprint row's planner
    deep-links — one per activity 1/11 product the blueprint can build,
    at the max target a copy supports (remaining runs × products per
    run — the commodity-first rule: run math is computed, never asked)
    and a BPO at 1 (unlimited runs, so the count is the owner's to
    step up). An exhausted BPC loads nothing; a blueprint the mirror
    can't decode offers no chip. Multi-product blueprints (reactions)
    carry one chip per product, name-ordered; single-product chips keep
    the compact label. The product of an activity 1/11 row is a catalog
    member by construction (census parity), so every chip's target
    resolves in the planner.

    #187's skill companion rides every chip: the roster's coverage of
    the blueprint's activity skill gates (the planner's own gate
    semantics — at least one character holding every required skill at
    level; the pool is the whole roster, the pages carry no plan
    context). Held states the fact on the chip; a gap deep-links M13's
    /training planner per product, which computes the per-character
    plans toward the build."""
    type_ids = sorted({row.type_id for row in rows})
    if not type_ids:
        return
    products = (
        await db.execute(
            text(
                "SELECT p.typeID, p.activityID, p.productTypeID, p.quantity,"
                " COALESCE(inv.typeName, uni.name,"
                " '#' || p.productTypeID) AS product_name"
                " FROM sde_industryActivityProducts p"
                " LEFT JOIN sde_invTypes inv ON inv.typeID = p.productTypeID"
                " LEFT JOIN universe_types uni ON uni.type_id = p.productTypeID"
                " WHERE p.activityID IN (1, 11) AND p.typeID IN :ids"
                " ORDER BY product_name, p.productTypeID"
            ).bindparams(bindparam("ids", expanding=True)),
            {"ids": type_ids},
        )
    ).all()
    by_blueprint: dict[int, list] = {}
    for bp_type_id, activity_id, product_id, per_run, name in products:
        by_blueprint.setdefault(bp_type_id, []).append(
            (product_id, int(per_run or 1), name, int(activity_id))
        )
    # #187's skill companion: the roster's coverage of each
    # blueprint's activity-1/11 skill gates — the eligibility check
    # the planner's skill gate already computes, surfaced per row
    # (held states the fact; a gap deep-links M13's /training
    # planner, which computes the per-character plans toward the
    # build). The pool is the whole roster — the blueprints pages
    # carry no plan context.
    skills = await activity_skills(db, type_ids)
    roster_ids = [
        character_id
        for (character_id,) in (
            await db.execute(select(Character.character_id).order_by(
                Character.character_id
            ))
        ).all()
    ]
    levels = await active_skill_levels(db, roster_ids)

    def _skill_state(bp_type_id: int, activity_id: int) -> dict:
        required = skills.get((bp_type_id, activity_id), [])
        if not required:
            return {"held": True, "missing": []}
        holder = any(
            all(
                levels.get(cid, {}).get(skill.skill_id, 0) >= skill.level
                for skill in required
            )
            for cid in roster_ids
        )
        missing = [] if holder else [
            f"{skill.name} {skill.level}" for skill in required
        ]
        return {"held": holder, "missing": missing}

    for row in rows:
        chips = []
        for product_id, per_run, name, activity_id in by_blueprint.get(row.type_id, ()):
            if row.is_original:
                count = 1
                basis = "a BPO — unlimited runs, so the target count is yours to step up"
            elif (row.runs or 0) <= 0:
                continue  # an exhausted copy loads nothing
            else:
                count = row.runs * per_run
                basis = (
                    f"the max target this copy supports — {row.runs} remaining run"
                    f"{'s' if row.runs != 1 else ''} × {per_run} per run"
                )
            label = f"Plan ×{count:,}"
            if len(by_blueprint[row.type_id]) > 1:
                label = f"Plan {name} ×{count:,}"
            skill = _skill_state(row.type_id, activity_id)
            chips.append(
                {
                    "product_id": product_id,
                    "label": label,
                    "href": f"/planner?target={product_id}"
                    + (f"&qty={count}" if count != 1 else ""),
                    "title": (
                        f"Load {name} into the planner at ×{count:,} — {basis}."
                        " The commodity-first rule: the planner computes the run"
                        " math; the count is the starting target."
                    ),
                    "skills_held": skill["held"],
                    "train_href": (
                        f"/training?target={product_id}"
                        if not skill["held"]
                        else None
                    ),
                    "missing_skills": skill["missing"],
                }
            )
        row.plan_chips = tuple(chips)


async def corporation_blueprints(
    db: AsyncSession,
    corporation_id: int,
    *,
    page: int,
    page_size: int,
    filters: BlueprintFilters | None = None,
    facets: dict[int, dict] | None = None,
    sort: str | None = None,
    desc: bool = False,
) -> tuple[list[BlueprintRow], int, int]:
    """One page of the corporation's blueprints (single-owner view),
    with the facet filters and column sort threaded through."""
    return await blueprints_page(
        db,
        owner_type=OWNER_CORPORATION,
        owner_ids=[corporation_id],
        page=page,
        page_size=page_size,
        filters=filters,
        facets=facets,
        sort=sort,
        desc=desc,
    )


# --- Purchase marking's necessity walk (M6 PR 8, shared) ------------------------


def necessary_nodes(nodes: list[BuildPlanNode]) -> set[int]:
    """The node ids the current markings still need — backward
    reachability from the target through the build-marked nodes'
    snapshotted demands. A purchase-marked node is acquired, not built,
    so the walk does not continue through it: everything it would have
    consumed is dead. The target itself purchase-marked means nothing
    is built. Shared parents stay necessary in full while any necessary
    consumer demands them — quantities never shrink in v1 (full
    re-derivation around a local change is the M9 waves model's job),
    but dead suppliers drop out entirely. A node without a target row
    (defensive — exports always carry one) degrades to everything
    necessary.

    Shared by every surface that must respect the purchase collapse
    (plans.py's sourcing math and tree, the scheduler's calendar, the
    market verdicts, the blueprint roster): dead nodes contribute
    nothing anywhere — their builds never schedule, their inputs never
    bill, their decisions never render."""
    target = next((node for node in nodes if node.is_target), None)
    if target is None:
        return {node.id for node in nodes}
    if target.sourcing != "build":
        return {target.id}
    try:
        target_demands = json.loads(target.materials_json or "[]")
    except (TypeError, ValueError):
        target_demands = []
    if not any(demand.get("buildable") for demand in target_demands):
        # No demand graph modeled (a raw-only target, or a hand-built
        # snapshot without edges): necessity can't be judged, so
        # nothing drops — the never-silently-drop-real-work direction.
        return {node.id for node in nodes}
    by_key = {(node.type_id, node.phase): node for node in nodes}
    by_id = {node.id: node for node in nodes}
    needed = {target.id}
    stack = [target.id]
    while stack:
        node = by_id[stack.pop()]
        for demand in json.loads(node.materials_json):
            if not demand["buildable"]:
                continue
            child = by_key.get((demand["type_id"], node.phase - 1))
            if child is None or child.id in needed:
                continue
            needed.add(child.id)
            if child.sourcing == "build":
                stack.append(child.id)
    return needed


def parse_sort_params(
    params,
    keys: Sequence[tuple[str, str]],
) -> tuple[str | None, bool]:
    """The jobs and journal pages' sort URL state: a whitelisted column
    key plus `dir` (the blueprint param grammar). Malformed or unknown
    values drop silently — the server stays authoritative over link
    construction (the planner-state rule)."""
    sort = params.get("sort", "").strip()
    return (
        sort if sort in {key for key, _first in keys} else None,
        params.get("dir", "").strip() == "desc",
    )


def header_sort_links(
    base: str,
    keys: Sequence[tuple[str, str]],
    current_sort: str | None,
    current_desc: bool,
    state: Sequence[tuple[str, str]],
) -> dict[str, str]:
    """The sortable headers' hrefs for a key-whitelisted table: the
    carried state (filters, the character selection, the history
    toggle) plus the column's own sort/dir. A fresh column starts at
    its natural direction — dates and counts newest/biggest first,
    names A→Z — and clicking the sorted column flips the direction (the
    blueprints-page rule)."""
    links: dict[str, str] = {}
    for key, first_dir in keys:
        if current_sort == key:
            direction = "asc" if current_desc else "desc"
        else:
            direction = first_dir
        links[key] = f"{base}?{urlencode([*state, ('sort', key), ('dir', direction)])}"
    return links


# The jobs tables' sortable columns in header order, with each column's
# natural first direction. "character" exists only on the multi-owner
# (character) view.
JOBS_SORT_KEYS: tuple[tuple[str, str], ...] = (
    ("activity", "asc"),
    ("blueprint", "asc"),
    ("installer", "asc"),
    ("runs", "desc"),
    ("status", "asc"),
    ("start", "desc"),
    ("end", "desc"),
)
JOBS_SORT_KEYS_OWNER: tuple[tuple[str, str], ...] = (
    ("activity", "asc"),
    ("blueprint", "asc"),
    ("character", "asc"),
    ("installer", "asc"),
    ("runs", "desc"),
    ("status", "asc"),
    ("start", "desc"),
    ("end", "desc"),
)


def jobs_sort_keys(multi_owner: bool) -> tuple[tuple[str, str], ...]:
    """The sortable-header key list for a jobs table: the multi-owner
    (character) view carries the Character column."""
    return JOBS_SORT_KEYS_OWNER if multi_owner else JOBS_SORT_KEYS


async def jobs_page(
    db: AsyncSession,
    *,
    owner_type: str,
    owner_ids: list[int] | None,
    include_completed: bool,
    page: int,
    page_size: int,
    sort: str | None = None,
    desc: bool = False,
) -> tuple[list[JobRow], int, int]:
    """One page of an owner set's industry jobs, newest first. Installers
    resolve through the tracked characters (the common case); anyone else
    reads as their raw character id. `owner_ids` None means every owner of
    that type. `sort` picks a whitelisted column with `desc` for the
    direction (the blueprints-page precedent); nulls always sort last."""
    conditions = [IndustryJob.owner_type == owner_type]
    if owner_ids is not None:
        conditions.append(IndustryJob.owner_id.in_(owner_ids))
    if not include_completed:
        conditions.append(IndustryJob.status.in_(ACTIVE_JOB_STATUSES))
    # Same join-symmetry rule as blueprints_page: the count matches the
    # row query's inner Character join in the character view.
    count_query = select(func.count()).select_from(IndustryJob).where(*conditions)
    if owner_type == OWNER_CHARACTER:
        count_query = count_query.join(
            Character, Character.character_id == IndustryJob.owner_id
        )
    total = (await db.execute(count_query)).scalar_one()
    pages = max(1, -(-total // page_size))
    page = min(max(1, page), pages)

    installer = aliased(Character)
    owner_char = aliased(Character)
    # See blueprints_page: the character view spans owners and groups by
    # the owner's name; the corporation view selects a NULL.
    multi_owner = owner_type == OWNER_CHARACTER
    owner_name = owner_char.name if multi_owner else literal(None)
    columns = [
        IndustryJob.job_id,
        IndustryJob.activity_id,
        IndustryJob.blueprint_type_id,
        UniverseType.name,
        installer.name,
        IndustryJob.installer_id,
        IndustryJob.runs,
        IndustryJob.successful_runs,
        IndustryJob.status,
        IndustryJob.start_date,
        IndustryJob.end_date,
        owner_name,
    ]
    query = (
        select(*columns)
        .outerjoin(
            UniverseType, UniverseType.type_id == IndustryJob.blueprint_type_id
        )
        .outerjoin(installer, installer.character_id == IndustryJob.installer_id)
    )
    order = [
        owner_name,
        IndustryJob.start_date.desc().nulls_last(),
        IndustryJob.job_id,
    ] if multi_owner else [
        IndustryJob.start_date.desc().nulls_last(),
        IndustryJob.job_id,
    ]
    # The sortable columns (the blueprints-page whitelist rule). Date
    # and count columns start newest/biggest first; names A→Z. NULLs
    # sort last in both directions — a running job's missing end date
    # never breaks the started/ends reads.
    sort_columns = {
        "activity": IndustryJob.activity_id,
        "blueprint": UniverseType.name,
        "installer": installer.name,
        "runs": IndustryJob.runs,
        "status": IndustryJob.status,
        "start": IndustryJob.start_date,
        "end": IndustryJob.end_date,
    }
    if multi_owner:
        sort_columns["character"] = owner_name
    if sort in sort_columns:
        column = sort_columns[sort]
        direction = (
            sql_desc(column) if desc else asc(column)
        ).nulls_last()
        # The default order breaks ties, minus the sorted column when
        # it already leads it.
        tiebreak = order[1:] if sort in ("start",) or (
            multi_owner and sort == "character"
        ) else order
        order = [direction, *tiebreak]
    if multi_owner:
        query = query.join(owner_char, owner_char.character_id == IndustryJob.owner_id)
    rows_raw = (
        await db.execute(
            query.where(*conditions)
            .order_by(*order)
            .limit(page_size)
            .offset((page - 1) * page_size)
        )
    ).all()
    rows = [
        JobRow(
            job_id=job_id,
            activity=ACTIVITY_LABELS.get(activity_id, f"Activity #{activity_id}"),
            blueprint_type_id=blueprint_type_id,
            blueprint_type_name=name or f"Unknown type #{blueprint_type_id}",
            installer_name=installer_name,
            installer_id=installer_id,
            runs=runs,
            successful_runs=successful_runs,
            status=status,
            start_date=start_date,
            end_date=end_date,
            owner_name=owner,
        )
        for (
            job_id,
            activity_id,
            blueprint_type_id,
            name,
            installer_name,
            installer_id,
            runs,
            successful_runs,
            status,
            start_date,
            end_date,
            owner,
        ) in rows_raw
    ]
    return rows, total, page


async def corporation_jobs(
    db: AsyncSession,
    corporation_id: int,
    *,
    include_completed: bool,
    page: int,
    page_size: int,
    sort: str | None = None,
    desc: bool = False,
) -> tuple[list[JobRow], int, int]:
    """One page of the corporation's industry jobs (single-owner view)."""
    return await jobs_page(
        db,
        owner_type=OWNER_CORPORATION,
        owner_ids=[corporation_id],
        include_completed=include_completed,
        page=page,
        page_size=page_size,
        sort=sort,
        desc=desc,
    )


async def character_skills(
    db: AsyncSession, character_id: int, *, page: int, page_size: int
) -> tuple[list[SkillRow], int, int]:
    """One page of a character's skill sheet, name-ordered. Skill names
    come from the universe cache (the skills sync populates it); unknown
    skills read as None and the template falls back to the raw id."""
    conditions = [
        Skill.owner_type == OWNER_CHARACTER,
        Skill.owner_id == character_id,
    ]
    total = (
        await db.execute(select(func.count()).select_from(Skill).where(*conditions))
    ).scalar_one()
    pages = max(1, -(-total // page_size))
    page = min(max(1, page), pages)

    skill_name = func.coalesce(UniverseType.name, "#" + cast(Skill.skill_id, String))
    rows_raw = (
        await db.execute(
            select(
                Skill.skill_id,
                UniverseType.name,
                Skill.trained_skill_level,
                Skill.active_skill_level,
                Skill.skillpoints_in_skill,
            )
            .outerjoin(UniverseType, UniverseType.type_id == Skill.skill_id)
            .where(*conditions)
            .order_by(skill_name, Skill.skill_id)
            .limit(page_size)
            .offset((page - 1) * page_size)
        )
    ).all()
    rows = [
        SkillRow(
            skill_id=skill_id,
            name=name or f"Unknown skill #{skill_id}",
            trained_level=trained,
            active_level=active,
            skillpoints=skillpoints,
        )
        for (skill_id, name, trained, active, skillpoints) in rows_raw
    ]
    return rows, total, page


async def skill_summaries(
    db: AsyncSession, characters: list[Character]
) -> list[SkillSummary]:
    """Per-character skill counts and total SP (0 before the first sync),
    each with its last skills-sync outcome."""
    stats = {
        owner_id: (count, sp or 0)
        for owner_id, count, sp in (
            await db.execute(
                select(
                    Skill.owner_id,
                    func.count(),
                    func.sum(Skill.skillpoints_in_skill),
                )
                .where(Skill.owner_type == OWNER_CHARACTER)
                .group_by(Skill.owner_id)
            )
        ).all()
    }
    syncs = {
        sync.owner_id: sync
        for sync in (
            await db.execute(
                select(DataSync).where(
                    DataSync.kind == KIND_CHAR_SKILLS,
                    DataSync.owner_type == OWNER_CHARACTER,
                )
            )
        ).scalars()
    }
    return [
        SkillSummary(
            character=character,
            skill_count=stats.get(character.character_id, (0, 0))[0],
            total_sp=stats.get(character.character_id, (0, 0))[1],
            status=sync.status if (sync := syncs.get(character.character_id)) else None,
            detail=sync.detail if sync else None,
            synced_at=sync.synced_at if sync else None,
        )
        for character in characters
    ]


async def character_sync_notes(
    db: AsyncSession,
    kind: str,
    characters: list[Character],
    selected: list[int] | None,
) -> tuple[list[tuple[str, str]], datetime | None]:
    """(notes, last attempt) for a per-character data kind across the
    characters in scope (None = all). Notes surface only problem outcomes —
    a clean pass renders nothing; the page's own empty-state note covers a
    never-synced sheet."""
    ids = (
        [character.character_id for character in characters]
        if selected is None
        else selected
    )
    if not ids:
        return [], None
    syncs = {
        sync.owner_id: sync
        for sync in (
            await db.execute(
                select(DataSync).where(
                    DataSync.kind == kind,
                    DataSync.owner_type == OWNER_CHARACTER,
                    DataSync.owner_id.in_(ids),
                )
            )
        ).scalars()
    }
    names = {character.character_id: character.name for character in characters}
    notes: list[tuple[str, str]] = []
    for owner_id in ids:
        sync = syncs.get(owner_id)
        if sync is None or sync.status == "ok":
            continue
        name = names.get(owner_id, f"Character #{owner_id}")
        if sync.status == "no-scope":
            notes.append(
                (
                    "error",
                    f"{name}'s grant is missing a required scope — re-auth it. "
                    f"{sync.detail or ''}".strip(),
                )
            )
        elif sync.status == "reauth":
            notes.append(("error", f"{name} needs re-authorization."))
        else:
            notes.append(
                ("error", f"{name}: last sync failed — {sync.detail or 'unknown'}")
            )
    last = max((sync.synced_at for sync in syncs.values()), default=None)
    return notes, last


# ---------------------------------------------------------------------------
# Catalog query layer (M2) — commodity search and recipe reads over the SDE
# mirror, plus the owned-blueprint overlay. The M4 planner consumes these;
# the sde_* tables stay verbatim (no ORM models), so everything here is raw
# SQL and every interpretation of the dump lives in this section.
# ---------------------------------------------------------------------------

# The buildable catalog: products of manufacturing (activity 1) and
# reactions. ramActivities labels reactions 9, but the dump's recipe data
# lives on activity 11 (reference/README.md) — labels here speak SDE.
CATALOG_ACTIVITIES = (1, 11)
SDE_ACTIVITY_LABELS = {1: "Manufacturing", 11: "Reaction"}

# Name merge rule (decided here per MILESTONES.md M2): the SDE name is
# authoritative wherever the mirror has the type — the catalog IS the
# mirror, and universe_types is write-once so preferring it would pin
# names at first-sync time (live evidence: one universe name carries a
# trailing space the SDE lacks). universe_types only names ids the dump
# lacks — orphan product rows and SDE release lag — so every coalesce
# below reads SDE first. ESI-synced-id pages (blueprints, jobs, skills)
# keep their existing universe-only resolution.

# Producer selection: the reference model takes a product's first
# industryActivityProducts row (rowid order); on the real mirror that
# picks CCP test artifacts where they sit first (Tungsten Carbide's
# "Test Reaction Blueprint", unpublished). This layer prefers the first
# *published* producer, falling back to the first row when none is
# published (210 products' only producers are unpublished). All ten chain
# anchors have a single published producer, so the golden values are
# unaffected; M5's resolver adopts the same rule.
_PRODUCER_CTE = """
    SELECT p.productTypeID AS product_id,
           p.typeID AS bp_type_id,
           p.activityID AS activity_id,
           p.quantity AS products_per_run,
           ROW_NUMBER() OVER (
               PARTITION BY p.productTypeID
               ORDER BY CASE WHEN bp.published = 1 THEN 0 ELSE 1 END, p.rowid
           ) AS rn
    FROM sde_industryActivityProducts p
    LEFT JOIN sde_invTypes bp ON bp.typeID = p.typeID
    WHERE p.activityID IN (1, 11)
"""


@dataclass
class CatalogEntry:
    """One buildable product in the catalog search (the planner's
    commodity-first autocomplete row): the built commodity, its derived
    producer blueprint, and pool-wide owned-blueprint counts."""

    type_id: int
    type_name: str
    group_name: str | None
    blueprint_type_id: int
    blueprint_name: str
    activity_id: int  # SDE activity (1 manufacturing, 11 reaction)
    products_per_run: int
    max_production_limit: int | None  # None: no industryBlueprints row
    owned_originals: int  # BPOs across the whole pool (corp + characters)
    owned_copies: int

    @property
    def activity_label(self) -> str:
        return SDE_ACTIVITY_LABELS.get(self.activity_id, f"Activity {self.activity_id}")

    @property
    def owned_count(self) -> int:
        return self.owned_originals + self.owned_copies


@dataclass
class RecipeMaterial:
    """One build input per run, flagged for chain continuation (M5's
    recursion signal: the material is itself a catalog product)."""

    type_id: int
    name: str
    quantity_per_run: int
    buildable: bool


@dataclass
class RecipeSkill:
    """One required skill level for the activity. The dump carries exact
    duplicate skill rows; the read dedups."""

    skill_id: int
    name: str
    level: int


@dataclass
class RecipeHeader:
    """One buildable product's producer facts, bulk-read for the chain
    resolver (M5): the prefer-published producer (the same _PRODUCER_CTE
    rule the single-commodity reads use), products per run, max
    production limit, and the activity + copy durations. A type with no
    header row is a chain terminator — absence is the walk's stop
    signal, never an error."""

    type_id: int
    blueprint_type_id: int
    blueprint_name: str
    activity_id: int  # 1 manufacturing, 11 reactions
    products_per_run: int
    max_production_limit: int | None
    duration_seconds: int | None  # None: no industryActivity row
    copy_duration_seconds: int | None  # activity 5; None: not copyable


@dataclass
class ChainMaterial:
    """One per-run build input of a product's producing blueprint, as
    the chain resolver consumes it (bulk-read by product type id — the
    producer choice is already applied by the read)."""

    type_id: int
    quantity_per_run: int


@dataclass
class MaterialSource:
    """One location the coverage measurement can count from (M6's
    Material sources selector, reworked per issue #225): a corp office
    (all its hangar divisions at once), one corp hangar division, a
    participant's personal hangar at one location, or a station
    container inside a corp hangar division. `ref` is the selection
    identity used in URL state and the plan snapshot —
    "office:<structure id>", "division:<structure id>:<n>",
    "hangar:<character id>:<structure id>", "container:<item id>".
    `quantities` holds this source's on-hand stock per measured type.
    Labeling is the view layer's job; this read returns ids only."""

    kind: str  # "office" | "division" | "hangar" | "container"
    ref: str
    character_id: int | None  # hangar sources only
    location_id: int | None  # structure/station the source sits at
    container_item_id: int | None = None  # container sources only
    container_type_id: int | None = None  # container sources only (labeling)
    division: int | None = None  # division/container sources: the hangar number
    quantities: dict[int, int] = field(default_factory=dict)


# The corp hangar division flags: an asset row's location_flag names
# the division it sits in (a personal hangar's "Hangar" flag is not a
# division; office markers carry the Office/OfficeFolder flags).
CORP_DIVISION_FLAGS = {f"CorpSAG{n}": n for n in range(1, 8)}


def select_material_sources(
    sources: list[MaterialSource], refs: list[str] | set[str]
) -> list[MaterialSource]:
    """The counted sources for an explicit ref selection: each ref
    counts its bucket, and an office ref SUBSUMES its divisions — the
    office whole already carries every hangar's loose content, so a
    division ref beside it never double-counts (the selector offers
    both levels; the measurement stays disjoint either way)."""
    selected = set(refs)
    office_parents = {
        int(ref.split(":")[1]) for ref in selected if ref.startswith("office:")
    }
    counted: list[MaterialSource] = []
    for source in sources:
        if source.ref not in selected:
            continue
        if source.kind == "division" and source.location_id in office_parents:
            continue
        counted.append(source)
    return counted


@dataclass
class CommodityRecipe:
    """Everything the M4 calculator needs for one selected commodity:
    the producing blueprint, its per-run inputs and skills, the activity
    duration, the per-run copy duration (activity 5 — M4's copy-time
    math), and the owned-blueprint overlay (ME/TE/runs per copy)."""

    type_id: int
    type_name: str
    group_name: str | None
    blueprint_type_id: int
    blueprint_name: str
    activity_id: int
    products_per_run: int
    max_production_limit: int | None
    duration_seconds: int | None  # None: no industryActivity row
    copy_duration_seconds: int | None  # activity 5; None: not copyable
    materials: list[RecipeMaterial]
    skills: list[RecipeSkill]
    owned: list[BlueprintRow]

    @property
    def activity_label(self) -> str:
        return SDE_ACTIVITY_LABELS.get(self.activity_id, f"Activity {self.activity_id}")


async def search_catalog(
    db: AsyncSession,
    query: str,
    *,
    limit: int = 10,
    owned_only: bool = False,
) -> list[CatalogEntry]:
    """Name-ordered catalog search over the buildable products
    (products of activities 1 and 11, no published filter — the census
    membership rule; the catalog's size is whatever the current SDE
    release holds and is never referenced as a constant). Prefix
    matches sort first. `owned_only` keeps products with any blueprint
    in the inventory pool (the planner's Match From Inventory
    toggle)."""
    pattern = f"%{query.strip()}%"
    prefix = f"{query.strip()}%"
    owned_filter = (
        "AND EXISTS (SELECT 1 FROM blueprints b WHERE b.type_id = prod.bp_type_id)"
        if owned_only
        else ""
    )
    rows = (
        await db.execute(
            text(
                f"""
                WITH prod AS ({_PRODUCER_CTE})
                SELECT prod.product_id,
                       coalesce(t.typeName, u.name,
                                '#' || prod.product_id) AS type_name,
                       g.groupName AS group_name,
                       prod.bp_type_id,
                       coalesce(bp.typeName, '#' || prod.bp_type_id)
                           AS blueprint_name,
                       prod.activity_id,
                       prod.products_per_run,
                       mpl.maxProductionLimit AS max_production_limit,
                       (SELECT count(*) FROM blueprints b
                         WHERE b.type_id = prod.bp_type_id
                           AND (b.runs = -1 OR b.runs IS NULL)) AS owned_originals,
                       (SELECT count(*) FROM blueprints b
                         WHERE b.type_id = prod.bp_type_id AND b.runs >= 0)
                           AS owned_copies
                FROM prod
                LEFT JOIN sde_invTypes t ON t.typeID = prod.product_id
                LEFT JOIN universe_types u ON u.type_id = prod.product_id
                LEFT JOIN sde_invGroups g ON g.groupID = t.groupID
                LEFT JOIN sde_invTypes bp ON bp.typeID = prod.bp_type_id
                LEFT JOIN sde_industryBlueprints mpl
                       ON mpl.typeID = prod.bp_type_id
                WHERE prod.rn = 1
                  AND coalesce(t.typeName, u.name,
                               '#' || prod.product_id) LIKE :pattern
                  {owned_filter}
                ORDER BY (coalesce(t.typeName, u.name,
                                   '#' || prod.product_id) LIKE :prefix) DESC,
                         coalesce(t.typeName, u.name,
                                  '#' || prod.product_id),
                         prod.product_id
                LIMIT :limit
                """
            ),
            {"pattern": pattern, "prefix": prefix, "limit": limit},
        )
    ).all()
    return [
        CatalogEntry(
            type_id=product_id,
            type_name=type_name,
            group_name=group_name,
            blueprint_type_id=bp_type_id,
            blueprint_name=blueprint_name,
            activity_id=activity_id,
            products_per_run=products_per_run,
            max_production_limit=max_production_limit,
            owned_originals=owned_originals,
            owned_copies=owned_copies,
        )
        for (
            product_id,
            type_name,
            group_name,
            bp_type_id,
            blueprint_name,
            activity_id,
            products_per_run,
            max_production_limit,
            owned_originals,
            owned_copies,
        ) in rows
    ]


async def catalog_size(db: AsyncSession) -> int:
    """The buildable catalog's live size (the census membership rule,
    counted at query time — never referenced as a constant; whatever
    the current SDE release holds)."""
    return (
        await db.execute(
            text(
                f"""
                SELECT count(*) FROM (
                    SELECT DISTINCT p.productTypeID
                    FROM sde_industryActivityProducts p
                    WHERE p.activityID IN {CATALOG_ACTIVITIES}
                )
                """
            )
        )
    ).scalar_one()


async def catalog_product_ids(db: AsyncSession) -> list[int]:
    """Every buildable catalog product's type id — the capability
    batch's seed set: the census membership rule (same as
    catalog_size) minus the dump's orphan products, the ~20 dead types
    whose product rows survive in sde_industryActivityProducts while
    the type itself has no sde_invTypes row (deleted from the game —
    live ESI 404s; the discontinued outpost-upgrade lines). The
    capability match doesn't rank phantoms; the catalog layer's
    membership rule itself is unchanged (census parity)."""
    return [
        row[0]
        for row in (
            await db.execute(
                text(
                    f"""
                    SELECT DISTINCT p.productTypeID
                    FROM sde_industryActivityProducts p
                    WHERE p.activityID IN {CATALOG_ACTIVITIES}
                      AND EXISTS (SELECT 1 FROM sde_invTypes t
                                  WHERE t.typeID = p.productTypeID)
                    ORDER BY 1
                    """
                )
            )
        ).all()
    ]


async def commodity_recipe(db: AsyncSession, type_id: int) -> CommodityRecipe | None:
    """The full recipe read for one buildable commodity: producer
    blueprint (prefer-published first row), per-run materials flagged for
    chain continuation, deduped skills, duration, max production limit,
    and the owned-blueprint overlay. None when the type is not a catalog
    product (raw, or invention-sourced BPC)."""
    header = (
        await db.execute(
            text(
                f"""
                WITH prod AS ({_PRODUCER_CTE})
                SELECT prod.product_id,
                       coalesce(t.typeName, u.name,
                                '#' || prod.product_id) AS type_name,
                       g.groupName AS group_name,
                       prod.bp_type_id,
                       coalesce(bp.typeName, '#' || prod.bp_type_id)
                           AS blueprint_name,
                       prod.activity_id,
                       prod.products_per_run,
                       mpl.maxProductionLimit AS max_production_limit
                FROM prod
                LEFT JOIN sde_invTypes t ON t.typeID = prod.product_id
                LEFT JOIN universe_types u ON u.type_id = prod.product_id
                LEFT JOIN sde_invGroups g ON g.groupID = t.groupID
                LEFT JOIN sde_invTypes bp ON bp.typeID = prod.bp_type_id
                LEFT JOIN sde_industryBlueprints mpl
                       ON mpl.typeID = prod.bp_type_id
                WHERE prod.rn = 1 AND prod.product_id = :type_id
                """
            ),
            {"type_id": type_id},
        )
    ).first()
    if header is None:
        return None
    (
        product_id,
        type_name,
        group_name,
        bp_type_id,
        blueprint_name,
        activity_id,
        products_per_run,
        max_production_limit,
    ) = header

    duration = (
        await db.execute(
            text(
                "SELECT time FROM sde_industryActivity"
                " WHERE typeID = :bp AND activityID = :activity"
            ),
            {"bp": bp_type_id, "activity": activity_id},
        )
    ).scalar_one_or_none()
    # Per-run copy time (SDE activity 5) for the copy-time math; a
    # blueprint with no copying row is not copyable.
    copy_duration = (
        await db.execute(
            text(
                "SELECT time FROM sde_industryActivity"
                " WHERE typeID = :bp AND activityID = 5"
            ),
            {"bp": bp_type_id},
        )
    ).scalar_one_or_none()

    materials = [
        RecipeMaterial(
            type_id=material_type_id,
            name=name,
            quantity_per_run=quantity,
            buildable=bool(buildable),
        )
        for (material_type_id, name, quantity, buildable) in (
            await db.execute(
                text(
                    """
                    SELECT m.materialTypeID,
                           coalesce(mt.typeName, um.name,
                                    '#' || m.materialTypeID) AS name,
                           m.quantity,
                           EXISTS (
                               SELECT 1 FROM sde_industryActivityProducts p
                                WHERE p.productTypeID = m.materialTypeID
                                  AND p.activityID IN (1, 11)
                           ) AS buildable
                    FROM sde_industryActivityMaterials m
                    LEFT JOIN sde_invTypes mt ON mt.typeID = m.materialTypeID
                    LEFT JOIN universe_types um ON um.type_id = m.materialTypeID
                    WHERE m.typeID = :bp AND m.activityID = :activity
                    ORDER BY m.quantity DESC, name, m.materialTypeID
                    """
                ),
                {"bp": bp_type_id, "activity": activity_id},
            )
        ).all()
    ]

    skills = [
        RecipeSkill(skill_id=skill_id, name=name, level=level)
        for (skill_id, name, level) in (
            await db.execute(
                text(
                    """
                    SELECT DISTINCT s.skillID,
                           coalesce(st.typeName, us.name,
                                    '#' || s.skillID) AS name,
                           s.level
                    FROM sde_industryActivitySkills s
                    LEFT JOIN sde_invTypes st ON st.typeID = s.skillID
                    LEFT JOIN universe_types us ON us.type_id = s.skillID
                    WHERE s.typeID = :bp AND s.activityID = :activity
                    ORDER BY s.level DESC, name, s.skillID
                    """
                ),
                {"bp": bp_type_id, "activity": activity_id},
            )
        ).all()
    ]

    owned = await owned_blueprints_for_type(db, bp_type_id)
    return CommodityRecipe(
        type_id=product_id,
        type_name=type_name,
        group_name=group_name,
        blueprint_type_id=bp_type_id,
        blueprint_name=blueprint_name,
        activity_id=activity_id,
        products_per_run=products_per_run,
        max_production_limit=max_production_limit,
        duration_seconds=duration,
        copy_duration_seconds=copy_duration,
        materials=materials,
        skills=skills,
        owned=owned,
    )


async def owned_blueprints_for_type(
    db: AsyncSession, blueprint_type_id: int
) -> list[BlueprintRow]:
    """Every owned copy of one blueprint type across the whole pool
    (corporation + characters) — the M4 planner's ME/TE pre-fill source.
    Owner names resolve through the tracked characters and the universe
    corporation cache; locations follow the blueprints-page hop rule
    (owner's asset snapshot: item id → top-level parent location)."""
    bulk = await owned_blueprints_for_types(db, [blueprint_type_id])
    return bulk.get(blueprint_type_id, [])


async def owned_blueprints_for_types(
    db: AsyncSession, blueprint_type_ids: list[int]
) -> dict[int, list[BlueprintRow]]:
    """The owned-blueprint overlay for a set of blueprint types, keyed by
    type — the chain-wide availability read (M5) the single-type read
    above delegates to. Same joins and ordering per type."""
    if not blueprint_type_ids:
        return {}
    rows_raw = (
        await db.execute(
            text(
                """
                SELECT b.item_id,
                       b.type_id,
                       coalesce(t.typeName, ut.name, '#' || b.type_id) AS name,
                       b.material_efficiency,
                       b.time_efficiency,
                       b.runs,
                       coalesce(loc.name, parent.name,
                                '#' || b.location_id) AS location_name,
                       b.location_flag,
                       coalesce(ch.name, uc.name) AS owner_name,
                       b.location_id,
                       b.owner_type,
                       b.owner_id
                FROM blueprints b
                LEFT JOIN sde_invTypes t ON t.typeID = b.type_id
                LEFT JOIN universe_types ut ON ut.type_id = b.type_id
                LEFT JOIN universe_locations loc
                       ON loc.location_id = b.location_id
                LEFT JOIN assets a
                       ON a.owner_type = b.owner_type
                      AND a.owner_id = b.owner_id
                      AND a.item_id = b.location_id
                LEFT JOIN universe_locations parent
                       ON parent.location_id = a.parent_location_id
                LEFT JOIN characters ch
                       ON b.owner_type = :char_kind
                      AND ch.character_id = b.owner_id
                LEFT JOIN universe_corporations uc
                       ON b.owner_type = :corp_kind
                      AND uc.corporation_id = b.owner_id
                WHERE b.type_id IN :blueprint_type_ids
                ORDER BY b.type_id, owner_name, b.item_id
                """
            ).bindparams(bindparam("blueprint_type_ids", expanding=True)),
            {
                "blueprint_type_ids": list(blueprint_type_ids),
                "char_kind": OWNER_CHARACTER,
                "corp_kind": OWNER_CORPORATION,
            },
        )
    ).all()
    grouped: dict[int, list[BlueprintRow]] = {
        type_id: [] for type_id in blueprint_type_ids
    }
    for (item_id, type_id, name, me, te, runs, location_name, flag, owner,
         location_id, owner_type, owner_id) in rows_raw:
        grouped.setdefault(type_id, []).append(
            BlueprintRow(
                item_id=item_id,
                type_id=type_id,
                type_name=name or f"Unknown type #{type_id}",
                icon_kind="bp" if runs in (-1, None) else "bpc",
                material_efficiency=me,
                time_efficiency=te,
                runs=runs,
                location_name=location_name,
                location_flag=flag,
                owner_name=owner,
                location_id=location_id,
                owner_type=owner_type,
                owner_id=owner_id,
            )
        )
    return grouped


def net_claimed_runs(
    runs_by_type: Mapping[int, int],
    claimed_runs: Mapping[int, int] | None,
) -> set[int]:
    """#552 (the owner's rule, pure): the blueprint types whose BPC
    runs SURVIVE the active/approved campaigns' claims — a type keeps
    a usable path when it holds an original (never claimed — an
    original always builds more) or its copy runs exceed the
    spoken-for count. Consumed BPC sets read unusable: the campaigns
    in flight are building them, so a fully-claimed set is not a
    new-build opportunity."""
    if not claimed_runs:
        return set(runs_by_type)
    survivors: set[int] = set()
    for type_id, runs in runs_by_type.items():
        if runs is None or runs < 0:  # an original — never claimed
            survivors.add(type_id)
        elif runs - claimed_runs.get(type_id, 0) > 0:
            survivors.add(type_id)
    return survivors


async def usable_blueprint_types(
    db: AsyncSession,
    blueprint_type_ids: list[int],
    *,
    corporation_id: int | None = None,
    participant_ids: list[int] | None = None,
    claimed_runs: Mapping[int, int] | None = None,
) -> set[int]:
    """The existence-level blueprint overlay (M12 capability): which of
    these blueprint types the pool holds a usable path for — an original
    (runs −1/null) or a copy with at least one remaining run; a spent
    0-run copy is not a path. Owner scope: with `corporation_id` and/or
    `participant_ids` given, only those owners' rows count (the
    capability match is pool-relative — an out-of-pool owner's blueprint
    is not a path); both None reads the whole synced pool, the
    owned_blueprints_for_types convention. Whether the pool's runs cover
    a target count is plan-time, never this read's question.

    #552: `claimed_runs` nets the ACTIVE/APPROVED campaigns' spoken-for
    BPC runs (the opportunities scan's pass — a fully-claimed BPC set
    is not a new-build opportunity; an original always survives). The
    capability census stays unclaimed (its own read is what the corp
    is positioned to produce, campaigns or not)."""
    if not blueprint_type_ids:
        return set()
    conditions = [
        Blueprint.type_id.in_(blueprint_type_ids),
        or_(
            Blueprint.runs.is_(None),
            Blueprint.runs == -1,
            Blueprint.runs >= 1,
        ),
    ]
    if corporation_id is not None or participant_ids is not None:
        scope = []
        if corporation_id is not None:
            scope.append(
                and_(
                    Blueprint.owner_type == OWNER_CORPORATION,
                    Blueprint.owner_id == corporation_id,
                )
            )
        if participant_ids:
            scope.append(
                and_(
                    Blueprint.owner_type == OWNER_CHARACTER,
                    Blueprint.owner_id.in_(participant_ids),
                )
            )
        # An explicitly-empty scope (no main corporation, no roster)
        # holds nothing — it must not degrade to the unscoped read.
        conditions.append(or_(*scope) if scope else false())
    rows = (
        (
            await db.execute(
                select(Blueprint.type_id, Blueprint.runs).where(and_(*conditions))
            )
        )
        .unique()
        .all()
    )
    if not claimed_runs:
        return {type_id for type_id, _runs in rows}
    # Aggregate the copy runs per type (originals read runs −1/null),
    # then net the claims — the pure helper's own read.
    runs_by_type: dict[int, int] = {}
    for type_id, runs in rows:
        if runs is None or runs < 0:
            runs_by_type[type_id] = -1  # an original — the helper never claims it
        else:
            runs_by_type[type_id] = runs_by_type.get(type_id, 0) + runs
    return net_claimed_runs(runs_by_type, claimed_runs)


async def owned_original_counts(
    db: AsyncSession,
    blueprint_type_ids: list[int],
    *,
    corporation_id: int | None = None,
    participant_ids: list[int] | None = None,
) -> dict[int, int]:
    """How many ORIGINALS of each blueprint type the pool holds (M12's
    BPO ladder: originals are the copy-capable asset; a BPC cannot copy
    itself). Same owner scoping as usable_blueprint_types — pool-relative
    by design. Types the pool holds no original of key 0."""
    if not blueprint_type_ids:
        return {}
    conditions = [
        Blueprint.type_id.in_(blueprint_type_ids),
        or_(Blueprint.runs.is_(None), Blueprint.runs == -1),
    ]
    if corporation_id is not None or participant_ids is not None:
        scope = []
        if corporation_id is not None:
            scope.append(
                and_(
                    Blueprint.owner_type == OWNER_CORPORATION,
                    Blueprint.owner_id == corporation_id,
                )
            )
        if participant_ids:
            scope.append(
                and_(
                    Blueprint.owner_type == OWNER_CHARACTER,
                    Blueprint.owner_id.in_(participant_ids),
                )
            )
        conditions.append(or_(*scope) if scope else false())
    rows = (
        await db.execute(
            select(Blueprint.type_id, func.count())
            .where(and_(*conditions))
            .group_by(Blueprint.type_id)
        )
    ).all()
    counts = {type_id: 0 for type_id in blueprint_type_ids}
    counts.update(dict(rows))
    return counts


# ---------------------------------------------------------------------------
# Planner read helpers (M4) — skills, world data, and raw-material
# classification. Same layer rules as the catalog section: pure DB reads,
# interpretation lives with the consumer (app/planner.py).
# ---------------------------------------------------------------------------

# Registry activity key → ESI's /industry/systems/ activity string
# (pinned from a live response 2026-11-23: copying, invention,
# manufacturing, reaction, researching_material_efficiency,
# researching_time_efficiency — the mirror stores these verbatim).
COST_INDEX_ACTIVITIES: dict[str, str] = {
    "manufacturing": "manufacturing",
    "copying": "copying",
    "invention": "invention",
    "reactions": "reaction",
}


async def active_skill_levels(
    db: AsyncSession, character_ids: list[int]
) -> dict[int, dict[int, int]]:
    """Active skill levels (implants/boosters included — what gameplay
    math sees, the deliberate M4 pick) for a set of characters, keyed
    {character_id: {skill_id: level}}. Characters with no synced sheet
    simply key an empty dict."""
    if not character_ids:
        return {}
    rows = (
        await db.execute(
            select(Skill.owner_id, Skill.skill_id, Skill.active_skill_level).where(
                Skill.owner_type == OWNER_CHARACTER,
                Skill.owner_id.in_(character_ids),
            )
        )
    ).all()
    levels: dict[int, dict[int, int]] = {cid: {} for cid in character_ids}
    for owner_id, skill_id, level in rows:
        levels[owner_id][skill_id] = level
    return levels


async def skill_queue_steps(
    db: AsyncSession, character_ids: list[int]
) -> dict[int, list[SkillQueue]]:
    """The synced skill-queue steps for a set of characters, keyed
    {character_id: [steps in queue order]} — one row per level step, so
    a skill training 1→4 spans three entries. M13's training surface
    reads this beside active_skill_levels: a queued step reaching a
    requirement is "training", not a gap. A character with no synced
    queue keys an empty list; the data_syncs record distinguishes
    never-synced from genuinely empty (the caller's honesty read)."""
    if not character_ids:
        return {}
    rows = (
        await db.execute(
            select(SkillQueue)
            .where(SkillQueue.character_id.in_(character_ids))
            .order_by(SkillQueue.character_id, SkillQueue.queue_position)
        )
    ).scalars()
    steps: dict[int, list[SkillQueue]] = {cid: [] for cid in character_ids}
    for step in rows:
        steps[step.character_id].append(step)
    return steps


# Dogma attribute ids carrying skill prerequisites, live-verified
# against ESI's /dogma/attributes/ (2026-12-06): 182/183/184 are
# requiredSkill1/2/3 (the prerequisite's type id), 277/278/279 their
# levels. Three slots is the ceiling — the classic 182/183-as-a-pair
# mapping does not match the dump.
_PREREQ_ATTR_PAIRS = ((182, 277), (183, 278), (184, 279))


async def skill_prerequisites(
    db: AsyncSession, skill_ids: list[int]
) -> dict[int, tuple[RecipeSkill, ...]]:
    """One skill's DIRECT prerequisites from the dogma mirror: the
    (prerequisite skill, required level) pairs each queried skill
    declares. Every queried id keys an entry (empty when the skill
    declares none) so callers can walk to a fixpoint. Names follow the
    merge rule (SDE first, universe fallback) — the prerequisite ids
    are arbitrary skills the requirement surface never names."""
    if not skill_ids:
        return {}
    rows = (
        await db.execute(
            text(
                """
                SELECT d.typeID, d.attributeID,
                       coalesce(d.valueInt, d.valueFloat) AS value,
                       coalesce(st.typeName, us.name,
                                '#' || coalesce(d.valueInt, d.valueFloat))
                           AS name
                FROM sde_dgmTypeAttributes d
                LEFT JOIN sde_invTypes st
                       ON st.typeID = coalesce(d.valueInt, d.valueFloat)
                LEFT JOIN universe_types us
                       ON us.type_id = coalesce(d.valueInt, d.valueFloat)
                WHERE d.attributeID IN (182, 183, 184, 277, 278, 279)
                  AND d.typeID IN :skill_ids
                """
            ).bindparams(bindparam("skill_ids", expanding=True)),
            {"skill_ids": list(skill_ids)},
        )
    ).all()
    refs: dict[int, dict[int, tuple[int, str]]] = {
        skill_id: {} for skill_id in skill_ids
    }
    levels: dict[int, dict[int, int]] = {skill_id: {} for skill_id in skill_ids}
    slot_by_ref = {182: 0, 183: 1, 184: 2}
    slot_by_level = {277: 0, 278: 1, 279: 2}
    for type_id, attribute_id, value, name in rows:
        if value is None:
            continue
        if attribute_id in slot_by_ref:
            refs[type_id][slot_by_ref[attribute_id]] = (int(value), name)
        else:
            levels[type_id][slot_by_level[attribute_id]] = int(value)
    return {
        skill_id: tuple(
            RecipeSkill(
                skill_id=refs[skill_id][slot][0],
                name=refs[skill_id][slot][1],
                level=levels[skill_id].get(slot, 1),
            )
            for slot in sorted(refs[skill_id])
        )
        for skill_id in skill_ids
    }


# The dogma attribute carrying a skill's rank (skillTimeConstant,
# live-verified against ESI's /dogma/attributes/): SP to train a level
# = 250 × rank × sqrt(32)^(level−1) — ESI's own formula text.
SKILL_RANK_ATTRIBUTE = 275


async def skill_ranks(
    db: AsyncSession, skill_ids: list[int]
) -> dict[int, float]:
    """Each skill's training rank (the SP multiplier) from the dogma
    mirror, keyed by skill id. Skills carrying no rank row (the odd
    non-skill type) default to 1.0 — the read never blocks a render."""
    if not skill_ids:
        return {}
    rows = (
        await db.execute(
            text(
                """
                SELECT typeID, coalesce(valueInt, valueFloat)
                FROM sde_dgmTypeAttributes
                WHERE attributeID = :rank_attribute
                  AND typeID IN :skill_ids
                """
            ).bindparams(bindparam("skill_ids", expanding=True)),
            {
                "rank_attribute": SKILL_RANK_ATTRIBUTE,
                "skill_ids": list(skill_ids),
            },
        )
    ).all()
    ranks = {skill_id: 1.0 for skill_id in skill_ids}
    for skill_id, value in rows:
        if value is not None and value > 0:
            ranks[skill_id] = float(value)
    return ranks


def slot_ceilings(levels: dict[int, int]) -> dict[str, int]:
    """One character's job-slot ceiling per pool from their active
    skill levels ({skill_id: level}; a missing skill is level 0): base
    1 plus one slot per level of each granting skill. A character with
    no slot skills still runs one job of each family — and so does a
    character with no synced sheet (empty levels)."""
    return {
        key: pool.base + sum(levels.get(skill_id, 0) for skill_id in pool.slot_skills)
        for key, pool in SLOT_POOLS.items()
    }


def remote_range_jumps(pool_key: str, levels: dict[int, int]) -> int:
    """One character's remote-install range in jumps for a slot pool:
    5 jumps per level of the pool's remote skill, capped at 25. Level
    0 reads 0 — without the skill, jobs install only in the system the
    character sits in (the M9 flag-don't-silently-assign input)."""
    level = levels.get(SLOT_POOLS[pool_key].remote_skill_id, 0)
    return min(5 * level, 25)


@dataclass
class SlotBudget:
    """One character × pool slot position: the ceiling skills grant,
    the occupancy live jobs hold, and their difference (floored at 0 —
    occupancy exceeding a shrunken ceiling is the skill-extraction
    edge, never a negative assignment budget)."""

    ceiling: int
    occupied: int

    @property
    def available(self) -> int:
        return max(0, self.ceiling - self.occupied)


async def slot_occupancy(
    db: AsyncSession, character_ids: list[int]
) -> dict[int, dict[str, int]]:
    """Live slot occupancy per character per pool: synced industry jobs
    in a slot-holding status (ACTIVE_JOB_STATUSES — active, paused, or
    awaiting delivery), grouped by installer and pool. Job slots are
    always the INSTALLER's, so corporation-owned jobs count against
    the installing character and no owner filter applies. Jobs with an
    activity id outside ACTIVITY_SLOT_POOLS hold no slot and are not
    counted."""
    if not character_ids:
        return {}
    rows = (
        await db.execute(
            select(
                IndustryJob.installer_id,
                IndustryJob.activity_id,
                func.count(),
            )
            .where(
                IndustryJob.installer_id.in_(character_ids),
                IndustryJob.status.in_(ACTIVE_JOB_STATUSES),
            )
            .group_by(IndustryJob.installer_id, IndustryJob.activity_id)
        )
    ).all()
    occupancy: dict[int, dict[str, int]] = {
        cid: {key: 0 for key in SLOT_POOLS} for cid in character_ids
    }
    for installer_id, activity_id, count in rows:
        pool_key = ACTIVITY_SLOT_POOLS.get(activity_id)
        if pool_key is not None:
            occupancy[installer_id][pool_key] += count
    return occupancy


async def character_slots(
    db: AsyncSession, character_ids: list[int]
) -> dict[int, dict[str, SlotBudget]]:
    """The M9 slot read for a roster slice: per character per pool, the
    skill ceiling minus live occupancy (ceilings from ACTIVE skill
    levels — the deliberate M4 pick, what gameplay math sees)."""
    levels = await active_skill_levels(db, character_ids)
    occupancy = await slot_occupancy(db, character_ids)
    return {
        cid: {
            key: SlotBudget(ceiling=ceiling, occupied=occupancy[cid][key])
            for key, ceiling in slot_ceilings(levels.get(cid, {})).items()
        }
        for cid in character_ids
    }


async def system_names(db: AsyncSession, system_ids: list[int]) -> dict[int, str]:
    """Solar-system names from the mirrored mapSolarSystems (the map
    tables ride the SDE import — M9's remote-range math). Missing ids
    (never-named, or a mirror without the map tables) key nothing; the
    caller's fallback renders the bare id."""
    wanted = {sid for sid in system_ids if sid is not None}
    if not wanted:
        return {}
    rows = (
        await db.execute(
            text(
                """
                SELECT solarSystemID, solarSystemName
                FROM sde_mapSolarSystems
                WHERE solarSystemID IN :system_ids
                """
            ).bindparams(bindparam("system_ids", expanding=True)),
            {"system_ids": sorted(wanted)},
        )
    ).all()
    return {system_id: name for system_id, name in rows}


async def jump_distances(
    db: AsyncSession, origin_system_id: int, target_system_ids: list[int]
) -> dict[int, int | None]:
    """Gate-jump counts from one system to each target, BFS over the
    mirrored mapSolarSystemJumps edges (built undirected — the table
    lists each connection both ways, but the build never depends on
    that). None: no gate path (wormhole space is absent from the
    table) — reads unreachable, never infinitely far. The whole graph
    loads per call (~8.5k systems); the eligibility layer calls once
    per distinct facility system."""
    return (await jump_distances_multi(db, [origin_system_id], target_system_ids))[
        origin_system_id
    ]


async def jump_distances_multi(
    db: AsyncSession,
    origin_system_ids: list[int],
    target_system_ids: list[int],
) -> dict[int, dict[int, int | None]]:
    """One edge load, BFS from EACH origin (jump_distances' multi-stop
    successor — the Hauling Route tab's stop ordering needs pairwise
    distances and refuses to reload the map per origin). Origins key
    their own target maps; the single-origin rules hold per row: None
    reads unreachable, never infinitely far."""
    targets = {sid for sid in target_system_ids if sid is not None}
    result: dict[int, dict[int, int | None]] = {
        origin: {sid: None for sid in targets} for origin in origin_system_ids
    }
    if not targets or not origin_system_ids:
        return result
    edges = (
        await db.execute(
            text(
                "SELECT fromSolarSystemID, toSolarSystemID"
                " FROM sde_mapSolarSystemJumps"
            )
        )
    ).all()
    adjacency: dict[int, set[int]] = {}
    for origin, dest in edges:
        adjacency.setdefault(origin, set()).add(dest)
        adjacency.setdefault(dest, set()).add(origin)
    for origin in origin_system_ids:
        distances = result[origin]
        if origin in distances:
            distances[origin] = 0
        if origin not in adjacency:
            continue
        frontier = [origin]
        seen = {origin}
        depth = 0
        while frontier and targets - seen:
            depth += 1
            nxt: list[int] = []
            for system_id in frontier:
                for neighbor in adjacency.get(system_id, ()):
                    if neighbor not in seen:
                        seen.add(neighbor)
                        nxt.append(neighbor)
                        if neighbor in distances:
                            distances[neighbor] = depth
            frontier = nxt
    return result


async def adjusted_prices(
    db: AsyncSession, type_ids: list[int]
) -> dict[int, float | None]:
    """Adjusted base prices (ESI /markets/prices/, synced by the world
    band) for a set of types. Types with no synced price (or a null
    adjusted_price) key None — the install-cost math degrades on them
    rather than crashing."""
    if not type_ids:
        return {}
    rows = (
        await db.execute(
            select(MarketPrice.type_id, MarketPrice.adjusted_price).where(
                MarketPrice.type_id.in_(type_ids)
            )
        )
    ).all()
    prices = {type_id: None for type_id in type_ids}
    for type_id, adjusted in rows:
        prices[type_id] = adjusted
    return prices


async def cost_index(
    db: AsyncSession, system_id: int | None, activity_key: str
) -> float | None:
    """One system's cost index for a registry activity key. None when
    the system is unknown or the world band has not synced it — the
    install-cost readout degrades, never crashes."""
    if system_id is None:
        return None
    esi_activity = COST_INDEX_ACTIVITIES.get(activity_key)
    if esi_activity is None:
        return None
    return (
        await db.execute(
            select(CostIndex.cost_index).where(
                CostIndex.system_id == system_id,
                CostIndex.activity == esi_activity,
            )
        )
    ).scalar_one_or_none()


async def material_categories(
    db: AsyncSession, type_ids: list[int]
) -> dict[int, tuple[str | None, str | None]]:
    """(category_name, group_name) for a set of types via the SDE's
    invGroups/invCategories — the raw-material classification M4's tier
    view groups by and M5's terminator table reuses. Types the mirror
    lacks (or with no group) key (None, None); the display layer falls
    back to a name-list for the catch-all groups (the reference model's
    lesson: 'Commodities' and 'Mineral' hide members that belong
    elsewhere)."""
    if not type_ids:
        return {}
    rows = (
        await db.execute(
            text(
                """
                SELECT t.typeID, c.categoryName, g.groupName
                FROM sde_invTypes t
                LEFT JOIN sde_invGroups g ON g.groupID = t.groupID
                LEFT JOIN sde_invCategories c ON c.categoryID = g.categoryID
                WHERE t.typeID IN :type_ids
                """
            ).bindparams(bindparam("type_ids", expanding=True)),
            {"type_ids": list(type_ids)},
        )
    ).all()
    categories = {type_id: (None, None) for type_id in type_ids}
    for type_id, category_name, group_name in rows:
        categories[type_id] = (category_name, group_name)
    return categories


# --- #436: the rig-family classification (the demand walk's input) ------------
#
# The fitted-rig registry bills per product family; this is the
# product-side classification. Keys align with
# app.facilities.RIG_FAMILY_COVERAGE's product families. Keyed on SDE
# GROUP/CATEGORY IDS (stable across SDE releases; the names ride the
# comments), verified against the live mirror 2026-12-19.

# The capital ship groups (category 6 Ship): decoded but UNTRUSTED —
# the XL-Set Ship rig's capital boundary verifies live before it
# bills, so capitals classify apart from "ship" and only the Capital
# Ship rig covers them (Titan 30, Dreadnought 485, Carrier 547,
# Supercarrier 659, Capital Industrial Ship 883, Force Auxiliary
# 1538).
CAPITAL_SHIP_GROUPS = frozenset({30, 485, 547, 659, 883, 1538})

# Manufacturing families by SDE group id: 334 "Construction
# Components" — the T2 advanced set (PAU 57478, the twelve-point
# series anchor); 873 "Capital Construction Components" — the capital
# set (Capital Armor Plates). The T1 basic "components" (Construction
# Blocks & co.) are PI commodities (Refined Commodities groups) and
# cover nothing.
RIG_FAMILY_BY_GROUP: dict[int, str] = {
    334: "component-advanced",
    873: "component-capital",
}

# Manufacturing families by SDE category id: 6 Ship (Typhoon 644,
# group 27 Battleship — flat, the issue's rule); 18 Drone and 87
# Fighter (Hammerhead II 2185, group 100 Combat Drone — the #436
# regression anchor; the L-Set Drone and Fighter rig covers both).
RIG_FAMILY_BY_CATEGORY: dict[int, str] = {
    6: "ship",
    18: "drone",
    87: "drone",
}

# Reaction families by the FORMULA's SDE group id (the product types
# themselves sit in the undifferentiated Composite/Material groups —
# Tungsten Carbide 16672 is group 429 "Composite", so the reactor
# class reads off the producing formula): 1888 Composite Reaction
# Formulas → reactor-composite, 1889 Polymer Reaction Formulas →
# reactor-hybrid, 1890 Biochemical Reaction Formulas →
# reactor-biochemical. The molecular-forged (4097) and erratic-ore
# formulas stay outside the trusted set (they match no rig family the
# registry decodes).
RIG_REACTION_FAMILY_BY_FORMULA_GROUP: dict[int, str] = {
    1888: "reactor-composite",
    1889: "reactor-hybrid",
    1890: "reactor-biochemical",
}


async def product_families(
    db: AsyncSession, type_ids: list[int]
) -> dict[int, str | None]:
    """The manufacturing-side rig family per product type (#436's
    demand-walk input): ship / drone / component-*, else None — no
    rig, the conservative direction (the bill errs high, never short).
    Capital ships decode to "ship-capital", which only the Capital
    Ship rig covers: the XL-Set Ship rig's capital boundary needs live
    verification before it bills."""
    if not type_ids:
        return {}
    rows = (
        await db.execute(
            text(
                """
                SELECT t.typeID, c.categoryID, g.groupID
                FROM sde_invTypes t
                LEFT JOIN sde_invGroups g ON g.groupID = t.groupID
                LEFT JOIN sde_invCategories c ON c.categoryID = g.categoryID
                WHERE t.typeID IN :type_ids
                """
            ).bindparams(bindparam("type_ids", expanding=True)),
            {"type_ids": list(type_ids)},
        )
    ).all()
    families: dict[int, str | None] = {type_id: None for type_id in type_ids}
    for type_id, category_id, group_id in rows:
        if group_id in CAPITAL_SHIP_GROUPS:
            families[type_id] = "ship-capital"
        elif group_id in RIG_FAMILY_BY_GROUP:
            families[type_id] = RIG_FAMILY_BY_GROUP[group_id]
        elif category_id in RIG_FAMILY_BY_CATEGORY:
            families[type_id] = RIG_FAMILY_BY_CATEGORY[category_id]
    return families


async def reactor_families(
    db: AsyncSession, type_ids: list[int]
) -> dict[int, str | None]:
    """The reaction-side family per product type: the reactor class
    (composite / hybrid / biochemical) its formula runs in, read from
    the formula's SDE group — the walk's per-family rig lookup key for
    reaction nodes. None for non-reaction products and formulas outside
    the three trusted reactor classes."""
    if not type_ids:
        return {}
    rows = (
        await db.execute(
            text(
                """
                SELECT p.productTypeID, g.groupID
                FROM sde_industryActivityProducts p
                JOIN sde_invTypes f ON f.typeID = p.typeID
                LEFT JOIN sde_invGroups g ON g.groupID = f.groupID
                WHERE p.activityID = 11 AND p.productTypeID IN :type_ids
                """
            ).bindparams(bindparam("type_ids", expanding=True)),
            {"type_ids": list(type_ids)},
        )
    ).all()
    families: dict[int, str | None] = {type_id: None for type_id in type_ids}
    for type_id, group_id in rows:
        families[type_id] = RIG_REACTION_FAMILY_BY_FORMULA_GROUP.get(group_id)
    return families


# --- #188: the compressed-ore catalog (M1) -----------------------------------


# The eight minerals the ore purchase calculator targets (#188) —
# Tritanium 34 through Megacyte 40, plus Morphite 11399. Ice products
# stay absent (the ice target set is a later track), and this filter is
# exactly what self-excludes compressed ice from the catalog:
# live 2026-12-09, Compressed Blue Ice 28433 reprocesses into fuel and
# isotopes (Heavy Water, Liquid Ozone, Strontium Clathrates, Oxygen
# Isotopes) — not one mineral.
MINERAL_IDS: tuple[int, ...] = (34, 35, 36, 37, 38, 39, 40, 11399)

# Dogma attribute 790 (`reprocessingSkillType`): every ore type names
# its ore-family Processing skill. Live rows ride the valueFloat side
# (2026-12-09): compressed Veldspar → Simple Ore Processing 60377,
# Spodumain → Complex Ore Processing 60380, Mercoxit → Mercoxit Ore
# Processing 12189, ice → Ice Processing 18025, moon → 46152 (the
# Ubiquitous family). One pinned constant carries the whole mapping —
# the per-ore skills the prior art knew are unpublished today.
ORE_SKILL_ATTRIBUTE = 790


@dataclass
class OreType:
    """One compressed-ore catalog entry. Live-probed shapes 2026-12-09:
    compressed ore rides the BASE ore's group (62516 "Compressed
    Veldspar" sits in group "Veldspar" beside raw 1230), never a
    "Compressed X" group; moon ores carry mineral rows too (compressed
    Coesite yields Pyerite and Mexallon beside Silicates), so only ice
    self-excludes. `yields` are invTypeMaterials.quantity — the base
    mineral amounts per one 100-unit portion, the same basis raw and
    compressed; `skill_id` is attribute 790's family skill."""

    type_id: int
    name: str
    group_name: str | None
    volume: float | None
    skill_id: int | None
    yields: dict[int, int]


async def compressed_ore_catalog(db: AsyncSession) -> list[OreType]:
    """The compressed-ore catalog the ore purchase calculator solves
    over: every published Asteroid-category `Compressed %` type carrying
    at least one mineral yield, with its per-portion yields and its
    ore-family skill. Types with no mineral rows drop (ice); the
    category rule keeps out the dump's other "Compressed ..." names
    (blueprints, celestials), the prefix rule keeps out raw ore and the
    legacy `Batch Compressed` family. An empty mirror reads as an empty
    catalog — the caller degrades, never errors."""
    rows = (
        await db.execute(
            text(
                """
                SELECT t.typeID, t.typeName, t.volume, g.groupName,
                       coalesce(d.valueInt, d.valueFloat) AS skill_id,
                       m.materialTypeID, m.quantity
                FROM sde_invTypes t
                JOIN sde_invGroups g ON g.groupID = t.groupID
                JOIN sde_invCategories c ON c.categoryID = g.categoryID
                LEFT JOIN sde_dgmTypeAttributes d
                       ON d.typeID = t.typeID
                      AND d.attributeID = :skill_attribute
                LEFT JOIN sde_invTypeMaterials m
                       ON m.typeID = t.typeID
                      AND m.materialTypeID IN :minerals
                WHERE c.categoryName = 'Asteroid'
                  AND t.typeName LIKE 'Compressed %'
                  AND t.published = 1
                ORDER BY t.typeName, m.materialTypeID
                """
            ).bindparams(bindparam("minerals", expanding=True)),
            {
                "skill_attribute": ORE_SKILL_ATTRIBUTE,
                "minerals": list(MINERAL_IDS),
            },
        )
    ).all()
    catalog: dict[int, OreType] = {}
    for (
        type_id,
        name,
        volume,
        group_name,
        skill_id,
        material_id,
        quantity,
    ) in rows:
        entry = catalog.get(type_id)
        if entry is None:
            entry = OreType(
                type_id=type_id,
                name=name,
                group_name=group_name,
                volume=volume,
                skill_id=int(skill_id) if skill_id is not None else None,
                yields={},
            )
            catalog[type_id] = entry
        if material_id is not None:
            entry.yields[int(material_id)] = int(quantity)
    return [entry for entry in catalog.values() if entry.yields]


# ---------------------------------------------------------------------------
# Chain read helpers (M5) — set-at-a-time reads for the recursive resolver.
# The single-commodity reads above run several queries per type, fine for
# one blueprint and unacceptable for an eighty-buildable chain; these batch
# the same data (same producer rule, same name merge) so a whole chain
# resolves in a handful of queries. app/planner.py's resolver and
# orchestrators consume them; interpretation stays there.
# ---------------------------------------------------------------------------


async def recipe_headers(
    db: AsyncSession, type_ids: list[int]
) -> dict[int, RecipeHeader]:
    """Producer facts for a set of product types in one read: the
    prefer-published producer (the rule every catalog read uses),
    products per run, max production limit, and the producing + copy
    durations. Types with no producing activity-1/11 row key nothing —
    absence is the chain walk's terminator signal, never an error."""
    if not type_ids:
        return {}
    rows = (
        await db.execute(
            text(
                f"""
                WITH prod AS (
                    {_PRODUCER_CTE} AND p.productTypeID IN :type_ids
                )
                SELECT prod.product_id,
                       prod.bp_type_id,
                       coalesce(bpName.typeName, bpUni.name,
                                '#' || prod.bp_type_id) AS blueprint_name,
                       prod.activity_id,
                       prod.products_per_run,
                       ib.maxProductionLimit,
                       act.time AS duration,
                       cpy.time AS copy_duration
                FROM prod
                LEFT JOIN sde_invTypes bpName ON bpName.typeID = prod.bp_type_id
                LEFT JOIN universe_types bpUni ON bpUni.type_id = prod.bp_type_id
                LEFT JOIN sde_industryBlueprints ib
                       ON ib.typeID = prod.bp_type_id
                LEFT JOIN sde_industryActivity act
                       ON act.typeID = prod.bp_type_id
                      AND act.activityID = prod.activity_id
                LEFT JOIN sde_industryActivity cpy
                       ON cpy.typeID = prod.bp_type_id
                      AND cpy.activityID = 5
                WHERE prod.rn = 1
                """
            ).bindparams(bindparam("type_ids", expanding=True)),
            {"type_ids": list(type_ids)},
        )
    ).all()
    return {
        product_id: RecipeHeader(
            type_id=product_id,
            blueprint_type_id=bp_type_id,
            blueprint_name=blueprint_name,
            activity_id=activity_id,
            products_per_run=products_per_run,
            max_production_limit=max_limit,
            duration_seconds=duration,
            copy_duration_seconds=copy_duration,
        )
        for (product_id, bp_type_id, blueprint_name, activity_id,
             products_per_run, max_limit, duration, copy_duration) in rows
    }


async def activity_materials(
    db: AsyncSession, bp_type_ids: list[int]
) -> dict[tuple[int, int], list[ChainMaterial]]:
    """Per-run material lists for a set of blueprints' walk activities
    (1 and 11), keyed (blueprint_type_id, activity_id) — the resolver
    re-keys by product through the header. Ordered quantity-first like
    the single-commodity read."""
    if not bp_type_ids:
        return {}
    rows = (
        await db.execute(
            text(
                """
                SELECT m.typeID, m.activityID, m.materialTypeID, m.quantity
                FROM sde_industryActivityMaterials m
                WHERE m.typeID IN :bp_type_ids AND m.activityID IN (1, 11)
                ORDER BY m.typeID, m.activityID,
                         m.quantity DESC, m.materialTypeID
                """
            ).bindparams(bindparam("bp_type_ids", expanding=True)),
            {"bp_type_ids": list(bp_type_ids)},
        )
    ).all()
    materials: dict[tuple[int, int], list[ChainMaterial]] = {}
    for bp_type_id, activity_id, material_type_id, quantity in rows:
        materials.setdefault((bp_type_id, activity_id), []).append(
            ChainMaterial(type_id=material_type_id, quantity_per_run=quantity)
        )
    return materials


async def activity_skills(
    db: AsyncSession, bp_type_ids: list[int]
) -> dict[tuple[int, int], list[RecipeSkill]]:
    """DISTINCT-deduped required skills per (blueprint, activity) for the
    walk activities — the chain's per-node skill gates. Names follow the
    merge rule (SDE first, universe fallback)."""
    if not bp_type_ids:
        return {}
    rows = (
        await db.execute(
            text(
                """
                SELECT DISTINCT s.typeID, s.activityID, s.skillID,
                       coalesce(st.typeName, us.name,
                                '#' || s.skillID) AS name,
                       s.level
                FROM sde_industryActivitySkills s
                LEFT JOIN sde_invTypes st ON st.typeID = s.skillID
                LEFT JOIN universe_types us ON us.type_id = s.skillID
                WHERE s.typeID IN :bp_type_ids AND s.activityID IN (1, 11)
                ORDER BY s.typeID, s.activityID, s.level DESC, name, s.skillID
                """
            ).bindparams(bindparam("bp_type_ids", expanding=True)),
            {"bp_type_ids": list(bp_type_ids)},
        )
    ).all()
    skills: dict[tuple[int, int], list[RecipeSkill]] = {}
    for bp_type_id, activity_id, skill_id, name, level in rows:
        skills.setdefault((bp_type_id, activity_id), []).append(
            RecipeSkill(skill_id=skill_id, name=name, level=level)
        )
    return skills


async def type_names(db: AsyncSession, type_ids: list[int]) -> dict[int, str]:
    """Names for an arbitrary id set (terminators included) under the
    merge rule: the SDE name authoritative, universe_types only for ids
    the dump lacks, '#<id>' when neither holds."""
    if not type_ids:
        return {}
    sde = dict(
        (
            await db.execute(
                text(
                    "SELECT typeID, typeName FROM sde_invTypes"
                    " WHERE typeID IN :type_ids"
                ).bindparams(bindparam("type_ids", expanding=True)),
                {"type_ids": list(type_ids)},
            )
        ).all()
    )
    universe: dict[int, str] = {}
    missing = [type_id for type_id in type_ids if sde.get(type_id) is None]
    if missing:
        universe = dict(
            (
                await db.execute(
                    text(
                        "SELECT type_id, name FROM universe_types"
                        " WHERE type_id IN :type_ids"
                    ).bindparams(bindparam("type_ids", expanding=True)),
                    {"type_ids": missing},
                )
            ).all()
        )
    names: dict[int, str] = {}
    for type_id in type_ids:
        name = sde.get(type_id)
        if name is None:
            name = universe.get(type_id)
        names[type_id] = name if name is not None else f"#{type_id}"
    return names


async def type_base_prices(db: AsyncSession, type_ids: list[int]) -> dict[int, float]:
    """invTypes.basePrice for an id set — the NPC reference price (M12's
    BPO ladder cost fallback when the synced books carry no sell order).
    Types the dump prices null key nothing; the caller degrades."""
    if not type_ids:
        return {}
    rows = (
        await db.execute(
            text(
                "SELECT typeID, basePrice FROM sde_invTypes"
                " WHERE typeID IN :type_ids AND basePrice IS NOT NULL"
            ).bindparams(bindparam("type_ids", expanding=True)),
            {"type_ids": list(type_ids)},
        )
    ).all()
    return {type_id: price for type_id, price in rows}


async def pool_on_hand(
    db: AsyncSession,
    type_ids: list[int],
    *,
    corporation_id: int | None,
    personal_character_ids: list[int] | None = None,
) -> dict[int, int]:
    """On-hand quantities per type over the plan's inventory pool. The
    default measures the main corporation's office hangars ONLY — the
    shared pool corporate plans draw from; personal hangars opt in
    per character via `personal_character_ids` (the owner's
    per-character call, 2026-11-24: participants — out-of-corp ones
    especially — may be job-allocation positions rather than material
    sources, so whose hangar counts is an individual choice, never a
    pool-wide switch). The caller owns the intersect with the
    participant pool; this read counts exactly the ids it is handed.
    Corporation assets outside offices never count. Unheld types key
    zero, not absence."""
    if not type_ids:
        return {}
    on_hand = {type_id: 0 for type_id in type_ids}
    if personal_character_ids:
        rows = (
            await db.execute(
                text(
                    """
                    SELECT a.type_id, sum(a.quantity)
                    FROM assets a
                    WHERE a.owner_type = :char_kind
                      AND a.owner_id IN :personal_ids
                      AND a.type_id IN :type_ids
                    GROUP BY a.type_id
                    """
                ).bindparams(
                    bindparam("personal_ids", expanding=True),
                    bindparam("type_ids", expanding=True),
                ),
                {
                    "char_kind": OWNER_CHARACTER,
                    "personal_ids": list(personal_character_ids),
                    "type_ids": list(type_ids),
                },
            )
        ).all()
        for type_id, quantity in rows:
            on_hand[type_id] += quantity
    if corporation_id is not None:
        # Office hangars only: contents share the office marker's parent
        # (the corporation_offices pattern); the marker itself is not
        # inventory and never counts.
        rows = (
            await db.execute(
                text(
                    """
                    SELECT a.type_id, sum(a.quantity)
                    FROM assets a
                    WHERE a.owner_type = :corp_kind
                      AND a.owner_id = :corporation_id
                      AND a.type_id IN :type_ids
                      AND a.type_id != :office_type
                      AND a.parent_location_id IN (
                          SELECT parent_location_id FROM assets
                           WHERE owner_type = :corp_kind
                             AND owner_id = :corporation_id
                             AND location_flag IN :office_flags
                      )
                    GROUP BY a.type_id
                    """
                ).bindparams(
                    bindparam("type_ids", expanding=True),
                    bindparam("office_flags", expanding=True),
                ),
                {
                    "corp_kind": OWNER_CORPORATION,
                    "corporation_id": corporation_id,
                    "type_ids": list(type_ids),
                    "office_type": OFFICE_TYPE_ID,
                    "office_flags": list(OFFICE_FLAGS),
                },
            )
        ).all()
        for type_id, quantity in rows:
            on_hand[type_id] += quantity
    return on_hand


async def material_source_stock(
    db: AsyncSession,
    type_ids: list[int],
    *,
    corporation_id: int | None,
    participant_ids: list[int],
) -> list[MaterialSource]:
    """Per-source on-hand stock over the plan's material sources: one
    MaterialSource per corp office (all its hangar divisions at once),
    per corp hangar division, per participant personal hangar at each
    location, and per station container inside a corp hangar division
    (issue #225's rework). Every row ALWAYS lists, empty ones included
    — every office, all seven of its divisions, every container, and
    every personal hangar per participant per location (the owner's
    2026-12-08 review call: names and usage change dynamically, so
    relevance is never inferred from what a source currently holds; a
    source is selected for what it will hold). Buckets are
    DISJOINT: a division's quantity is its loose hangar content, the
    office whole is its divisions summed, and container contents
    belong to their container source (excluded from the loose buckets
    at the source — the container's own flag names the division it
    sits in) — so division + containers never double-count, and office
    + containers neither. Personal containers roll into their
    location's hangar source. The caller applies selection (sum
    a subset, or all when no selection exists); this read never
    filters."""
    if not type_ids:
        return []
    sources: list[MaterialSource] = []
    if corporation_id is not None:
        # Office parents (the structures with a rented office), then
        # everything under them grouped per office, minus the containers
        # (computed in Python — no SQL NOT IN edge cases).
        office_rows = (
            await db.execute(
                text(
                    """
                    SELECT DISTINCT parent_location_id FROM assets
                    WHERE owner_type = :corp_kind
                      AND owner_id = :corporation_id
                      AND location_flag IN :office_flags
                    """
                ).bindparams(bindparam("office_flags", expanding=True)),
                {
                    "corp_kind": OWNER_CORPORATION,
                    "corporation_id": corporation_id,
                    "office_flags": list(OFFICE_FLAGS),
                },
            )
        ).all()
        office_parents = [row[0] for row in office_rows]
        # Containers FIRST: corp asset rows inside office hangars that
        # other corp assets report as their location_id (the marker
        # itself is the office, never a container), UNION the
        # container-family singletons (the name sync's
        # RENAMABLE_GROUPS) so an EMPTY container lists too — a plan's
        # home candidate is placed before it holds anything (issue
        # #212: corp containers always list; offices and personal
        # hangars keep the measured-type relevance filter, where a
        # roster spans dozens of locations). No offices means no corp
        # containers either — the parent filter is what scopes them to
        # the hangars. Detection precedes the office-content read so
        # container contents are EXCLUDED at the source: the loose
        # buckets never contain them, and no subtraction can
        # mis-attribute a container's contents to the wrong division.
        per_container: dict[int, dict[int, int]] = {}
        container_parent: dict[int, int] = {}
        container_types: dict[int, int] = {}
        container_divisions: dict[int, int | None] = {}
        container_rows: list[tuple[int, int, int, str | None]] = []
        family_rows: list[tuple[int, int, int, str | None]] = []
        if office_parents:
            container_rows = (
                await db.execute(
                    text(
                        """
                        SELECT DISTINCT c.item_id, c.parent_location_id,
                                        c.type_id, c.location_flag
                        FROM assets c
                        WHERE c.owner_type = :corp_kind
                          AND c.owner_id = :corporation_id
                          AND c.parent_location_id IN :office_parents
                          AND c.location_flag NOT IN :office_flags
                          AND c.item_id IN (
                              SELECT location_id FROM assets
                               WHERE owner_type = :corp_kind
                                 AND owner_id = :corporation_id
                                 AND location_type = 'item'
                          )
                        """
                    ).bindparams(
                        bindparam("office_parents", expanding=True),
                        bindparam("office_flags", expanding=True),
                    ),
                    {
                        "corp_kind": OWNER_CORPORATION,
                        "corporation_id": corporation_id,
                        "office_parents": office_parents,
                        "office_flags": list(OFFICE_FLAGS),
                    },
                )
            ).all()
        if office_parents:
            family_rows = (
                await db.execute(
                    text(
                        """
                        SELECT a.item_id, a.parent_location_id, a.type_id,
                               a.location_flag
                        FROM assets a
                        JOIN universe_types ut ON ut.type_id = a.type_id
                        JOIN universe_groups ug ON ug.group_id = ut.group_id
                        WHERE a.owner_type = :corp_kind
                          AND a.owner_id = :corporation_id
                          AND a.parent_location_id IN :office_parents
                          AND a.location_flag NOT IN :office_flags
                          AND a.is_singleton = 1
                          AND ug.name IN :families
                        """
                    ).bindparams(
                        bindparam("office_parents", expanding=True),
                        bindparam("office_flags", expanding=True),
                        bindparam("families", expanding=True),
                    ),
                    {
                        "corp_kind": OWNER_CORPORATION,
                        "corporation_id": corporation_id,
                        "office_parents": office_parents,
                        "office_flags": list(OFFICE_FLAGS),
                        "families": sorted(RENAMABLE_GROUPS),
                    },
                )
            ).all()
        for row in [*container_rows, *family_rows]:
            container_parent.setdefault(row[0], row[1])
            container_types.setdefault(row[0], row[2])
            # The container's OWN row carries the division it sits in
            # (issue #225's nesting rule).
            container_divisions.setdefault(
                row[0], CORP_DIVISION_FLAGS.get(row[3])
            )
        # Office content per (parent, division), container contents
        # excluded: the asset row's own location_flag names the hangar
        # division it sits in (issue #225). None-division rows
        # (non-CorpSAG flags) still count toward the office whole
        # without listing as a division source.
        per_office: dict[tuple[int, int | None], dict[int, int]] = {}
        if office_parents:
            exclusion = (
                "AND a.location_id NOT IN :container_ids"
                if container_parent
                else ""
            )
            rows = (
                await db.execute(
                    text(
                        f"""
                        SELECT a.parent_location_id, a.location_flag,
                               a.type_id, sum(a.quantity)
                        FROM assets a
                        WHERE a.owner_type = :corp_kind
                          AND a.owner_id = :corporation_id
                          AND a.type_id IN :type_ids
                          AND a.type_id != :office_type
                          AND a.parent_location_id IN :office_parents
                          {exclusion}
                        GROUP BY a.parent_location_id, a.location_flag,
                                 a.type_id
                        """
                    ).bindparams(
                        bindparam("type_ids", expanding=True),
                        bindparam("office_parents", expanding=True),
                        *(
                            [bindparam("container_ids", expanding=True)]
                            if container_parent
                            else []
                        ),
                    ),
                    {
                        "corp_kind": OWNER_CORPORATION,
                        "corporation_id": corporation_id,
                        "type_ids": list(type_ids),
                        "office_type": OFFICE_TYPE_ID,
                        "office_parents": office_parents,
                        **(
                            {"container_ids": list(container_parent)}
                            if container_parent
                            else {}
                        ),
                    },
                )
            ).all()
            for parent, flag, type_id, quantity in rows:
                division = CORP_DIVISION_FLAGS.get(flag)
                per_office.setdefault((parent, division), {})[type_id] = quantity
        if container_parent:
            rows = (
                await db.execute(
                    text(
                        """
                        SELECT a.location_id, a.type_id, sum(a.quantity)
                        FROM assets a
                        WHERE a.owner_type = :corp_kind
                          AND a.owner_id = :corporation_id
                          AND a.type_id IN :type_ids
                          AND a.location_id IN :container_ids
                        GROUP BY a.location_id, a.type_id
                        """
                    ).bindparams(
                        bindparam("type_ids", expanding=True),
                        bindparam("container_ids", expanding=True),
                    ),
                    {
                        "corp_kind": OWNER_CORPORATION,
                        "corporation_id": corporation_id,
                        "type_ids": list(type_ids),
                        "container_ids": list(container_parent),
                    },
                )
            ).all()
            for item_id, type_id, quantity in rows:
                per_container.setdefault(item_id, {})[type_id] = quantity
        # Division and office sources per office parent: the loose
        # buckets are already container-free (excluded at the source),
        # so a division IS its bucket and the office whole is the
        # divisions summed — selecting it counts every hangar at once.
        # Divisions and offices ALWAYS list, all seven, empty ones
        # included (the owner's 2026-12-08 review call: names and
        # usage change dynamically, so relevance is never inferred
        # from what a division currently holds). Disjoint buckets
        # throughout (see docstring).
        for parent in sorted(set(office_parents)):
            office_loose: dict[int, int] = {}
            for division in sorted(CORP_DIVISION_FLAGS.values()):
                quantities = dict(per_office.get((parent, division), {}))
                for type_id, quantity in quantities.items():
                    office_loose[type_id] = office_loose.get(type_id, 0) + quantity
                sources.append(
                    MaterialSource(
                        kind="division",
                        ref=f"division:{parent}:{division}",
                        character_id=None,
                        location_id=parent,
                        division=division,
                        quantities=quantities,
                    )
                )
            # Non-CorpSAG-flagged content (None division) still counts
            # toward the office whole without listing as a division.
            for type_id, quantity in per_office.get((parent, None), {}).items():
                office_loose[type_id] = office_loose.get(type_id, 0) + quantity
            sources.append(
                MaterialSource(
                    kind="office",
                    ref=f"office:{parent}",
                    character_id=None,
                    location_id=parent,
                    container_item_id=None,
                    quantities=office_loose,
                    )
                )
        # Every detected container lists, empty ones included — the
        # plan-home rule above. Sorted for deterministic render order.
        for item_id in sorted(container_parent):
            sources.append(
                MaterialSource(
                    kind="container",
                    ref=f"container:{item_id}",
                    character_id=None,
                    location_id=container_parent.get(item_id),
                    container_item_id=item_id,
                    container_type_id=container_types.get(item_id),
                    division=container_divisions.get(item_id),
                    quantities=per_container.get(item_id, {}),
                )
            )
    if participant_ids:
        rows = (
            await db.execute(
                text(
                    """
                    SELECT a.owner_id, a.parent_location_id, a.type_id,
                           sum(a.quantity)
                    FROM assets a
                    WHERE a.owner_type = :char_kind
                      AND a.owner_id IN :participant_ids
                      AND a.type_id IN :type_ids
                    GROUP BY a.owner_id, a.parent_location_id, a.type_id
                    """
                ).bindparams(
                    bindparam("participant_ids", expanding=True),
                    bindparam("type_ids", expanding=True),
                ),
                {
                    "char_kind": OWNER_CHARACTER,
                    "participant_ids": list(participant_ids),
                    "type_ids": list(type_ids),
                },
            )
        ).all()
        per_hangar: dict[tuple[int, int], dict[int, int]] = {}
        for owner, parent, type_id, quantity in rows:
            per_hangar.setdefault((owner, parent), {})[type_id] = quantity
        # Personal hangars ALWAYS list per participant per location,
        # empty ones included — the same no-enumeration-filtering rule
        # as the corp side (the owner's 2026-12-08 review call): every
        # location the participant holds anything at enumerates, the
        # measured quantities filling what they fill.
        locations = (
            await db.execute(
                text(
                    """
                    SELECT DISTINCT a.owner_id, a.parent_location_id
                    FROM assets a
                    WHERE a.owner_type = :char_kind
                      AND a.owner_id IN :participant_ids
                    """
                ).bindparams(
                    bindparam("participant_ids", expanding=True),
                ),
                {
                    "char_kind": OWNER_CHARACTER,
                    "participant_ids": list(participant_ids),
                },
            )
        ).all()
        for owner, parent in locations:
            per_hangar.setdefault((owner, parent), {})
        for (owner, parent), quantities in sorted(per_hangar.items()):
            sources.append(
                MaterialSource(
                    kind="hangar",
                    ref=f"hangar:{owner}:{parent}",
                    character_id=owner,
                    location_id=parent,
                    container_item_id=None,
                    quantities=quantities,
                )
            )
    return sources
