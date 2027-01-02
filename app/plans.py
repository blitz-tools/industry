"""Build-plan domain layer (M6): the snapshot writer that persists a
resolved chain as the plan of record, and the reads the Plans section
renders. Mirrors the industry-reads / planner-calc split — this module
owns plan semantics, not chain math:

- The planner-state helpers (participant/source parsing, facility
  resolution, URL serialization) live here because both the planner
  pages and the export POST consume them, and `source_query` — the
  Re-run button's target — is itself a plan fact.
- Raw-material display labels and the acquire-via pins are plan
  acquisition semantics (the curated "via which in-game mechanic"
  table); the planner pages import them.
- The snapshot is one transaction: columns for anything measured or
  mutated, JSON for pure display. Re-running the planner makes a NEW
  plan; only status, timestamps, materialized columns, and the
  Purchase⇄Build markings (`sourcing` — the one mutable snapshot
  column, amended in place with the acquisition math recomputed from
  the snapshot) ever move.
"""

import asyncio
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, is_dataclass, replace
from datetime import datetime
from types import UnionType
from typing import get_args, get_origin, get_type_hints
from urllib.parse import urlencode

from sqlalchemy import and_, bindparam, func, inspect, or_, select, text, tuple_
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .analysis import ChainEconomics, chain_plan_economics, economics_at_hub
from .assignment import (
    ASSIGNMENT_MODES,
    ChainAllocation,
    chain_assignment_nodes,
    suggest_allocation,
)
from .config import maintenance_mode
from .db import utc_now
from .esi.world import (
    KIND_PUBLIC_CONTRACTS,
    PUBLIC_OWNER_ID,
    PUBLIC_OWNER_TYPE,
)
from .facilities import (
    ACTIVITIES,
    STRUCTURE_TYPES,
    RegistrationRow,
    activity_registrations,
    default_facilities,
    default_refinery,
    fitted_services,
    reactor_classes_serviced,
    refinery_rows,
)
from .industry import (
    MINERAL_IDS,
    BlueprintRow,
    MaterialSource,
    OreType,
    active_skill_levels,
    activity_skills,
    compressed_ore_catalog,
    material_categories,
    material_source_stock,
    necessary_nodes,
    owned_blueprints_for_types,
    reactor_families,
    select_material_sources,
    type_names,
)
from .invention import (
    INVENTION_CONFIDENCE_DEFAULT,
    InventionPlan,
    invention_ceiling_bill,
)
from .locations import LocationSpec, hangar_division_names, location_paths
from .markets import (
    AUTO_KIND,
    BASIS_ASK,
    BASIS_ORE,
    CostBasis,
    HubRow,
    hub_ask_prices,
    hub_ask_volumes,
    hub_label,
    hub_rows,
    market_state,
)
from .models import (
    AssetName,
    AssetSync,
    BuildPlan,
    BuildPlanAssignment,
    BuildPlanJob,
    BuildPlanMaterial,
    BuildPlanNode,
    Character,
    CharacterLoyalty,
    Contract,
    ContractItem,
    CorpLoyalty,
    DataSync,
    IndustryJob,
    LpOffer,
    LpOfferRequirement,
    Structure,
    UniverseCorporation,
    UniverseLocation,
    UniverseRegion,
)
from .planner import (
    SDE_ACTIVITY_KEYS,
    ChainNode,
    ChainPhase,
    ChainPlan,
    ChainResult,
    InstallCost,
    NodeCalculation,
    NodeDemand,
    active_node_state,
    apply_sourcing_amendments,
    bpc_pool_runs,
    chain_plan,
    fresh_node_state,
    job_split_overrides,
    select_blueprint,
)
from .refinery import (
    RARE_ORE_GROUPS,
    SKILL_REPROCESSING,
    SKILL_REPROCESSING_EFFICIENCY,
    STRATEGY_MIN_COST,
    STRATEGY_MIN_HAUL,
    OreCandidate,
    build_candidates,
    default_refiner,
    ore_multibuy_body,
    rare_excluded,
    refine_rate,
    solve_ore_mix,
)
from .scheduler import WINDOW_HOURS, bump_schedule_generation, schedule_plan
from .schema_gate import schema_pending
from .shapes import (
    CONVERGE_MAX_PASSES,
    allocation_shapes,
    billed_shapes_match,
    build_shape_inputs,
)
from .training import refining_training_rows
from .wallet import capture_plan_fees, plan_install_actuals
from .webhooks import deliver_pending_webhooks

logger = logging.getLogger(__name__)

# Raw-material display labels: SDE category/group names pinned against
# the live mirror 2026-11-23, mapped to the mockup's tier-3 labels. The
# name-list fallback covers the SDE's known misfilings (Morphite — the
# top moon material, which the dump files under 'Mineral'; the
# reference model's lesson). Anything else falls back to its group or
# category name — honest to the SDE rather than guessed.
RAW_LABELS: dict[tuple[str | None, str | None], str] = {
    ("Material", "Mineral"): "Minerals",
    ("Material", "Moon Materials"): "Moon materials",
    ("Material", "Ice Product"): "Ice products",
    ("Celestial", "Harvestable Cloud"): "Gas (harvestable clouds)",
}
RAW_NAME_FALLBACK = {"Morphite": "Moon materials"}

# The acquisition-path text per raw label (a curated pin table — the
# milestone's "via which in-game mechanic"). Price figures stay out
# until M15's market data. The relic/salvage families pin their real
# sourcing (TODO.md's item, riding with M15's synced contract data):
# ancient relics and ancient salvage are wormhole-site loot, T2-rig
# salvage comes off wreck salvaging.
RAW_ACQUIRE: dict[str, str] = {
    "Minerals": "Mining / reprocessing / market",
    "Moon materials": "Moon mining / market",
    "Ice products": "Ice mining / market",
    "Gas (harvestable clouds)": "Gas site harvesting",
    "PI commodities": "Planetary industry / market",
    "Ancient relics": "Wormhole site loot / contract market",
    "Ancient Salvage": "Wormhole site loot / contract market",
    "Salvaged Materials": "Wreck salvaging / market",
}

# #413's Move lines' acquisition flavor — the identity the amendment,
# the multibuy's exclusion, and the move-list surfaces key on. Never
# a purchase line (nothing buys a move); the requirement is satisfied
# by moving the staged buffer stock into the input home.
MOVE_ACQUIRE = "Move from buffer"

# Stage-state reason → the static gating text (fixed template, computed
# slot values only — no scenario-composed sentences).
REASON_TEXT: dict[str, str] = {
    "cycle": "SDE self-reference — cut",
    "blueprint-missing": "blueprint not owned",
    # The copy-pool shortfall (issue #219): slots are pool/runs — the
    # plan's need against the pool's copies.
    "runs-short": "pool BPCs hold {pool} of {runs} runs",
    "skill-gated": "no skilled character in the pool",
    # #443's walk-side service gate: the class word is the computed
    # slot (the node's reactor class, from the pinned facility's
    # unserviced set) — the skill gate's vocabulary, never a dead node.
    "service-gated": "no {class} reactor service at the pinned facility",
    "waiting-upstream": "waiting on phase {phase}",
    "stock-gap": "input stock short",
}

# The stage-state model's chip labels (static scaffolding — computed
# slots only, never scenario-composed sentences) and the worst-child
# rollup order for phase summaries: least advanced wins.
STAGE_TEXT: dict[str, str] = {
    "missing": "Missing inputs",
    "ready": "Ready to build",
    "running": "In progress",
    "deliver": "Ready to deliver",
    "complete": "Stage complete",
}
STAGE_ORDER: tuple[str, ...] = (
    "missing",
    "ready",
    "running",
    "deliver",
    "complete",
)


def stamp_build_complete(nodes: list[BuildPlanNode]) -> None:
    """#395's completion declaration (owner direction 2026-12-17): the
    complete action says "we finished the jobs and are moving to sell
    them" — every build node's delivery reads its qty and its stage
    reads complete, observed or not. The product can move into and out
    of the containers immediately on delivery and the ESI lag means
    the pool observation may never see it; the record carries the
    declaration, and every job-completion bar reads it (the wave bar
    already renders its own realized mode, slice 2). Purchased nodes
    keep their pool facts — acquisition observations, not job
    completion; nothing jobs them."""
    for node in nodes:
        if node.sourcing != "build":
            continue
        node.delivered_qty = node.qty
        node.running_qty = 0
        node.state = "complete"
        node.state_reason = None


def stage_text(state: str) -> str:
    """A stage state's chip label."""
    return STAGE_TEXT.get(state, state)


def raw_label(category: str | None, group: str | None, name: str) -> str:
    """An acquisition row's tier-3 display label from its SDE
    classification."""
    if name in RAW_NAME_FALLBACK:
        return RAW_NAME_FALLBACK[name]
    if (category, group) in RAW_LABELS:
        return RAW_LABELS[(category, group)]
    if category == "Planetary Commodities":
        return "PI commodities"
    if category == "Ancient Relics":
        return "Ancient relics"
    return group or category or "Other"


# The Target gate chip's inline budget: this many characters of a
# participant's missing-skill names render inside the badge before
# the rest collapse behind the "…X more" link to their training
# card. The badge is nowrap, so an unbounded list (a fresh alt
# missing every gate skill) stretches the whole participants table
# past its card. Sized in characters because skill names run long;
# names stay whole — a mid-word cut would read as another skill.
GATE_CHIP_BUDGET = 40


def gate_chip(missing: list[str]) -> tuple[list[str], int]:
    """(inline names, hidden count) for a participant's Target gate
    chip: whole skill names up to GATE_CHIP_BUDGET characters —
    always the first, so the chip never renders empty — with the rest
    left to the "…X more" training link. The budget counts the ", "
    joins, so the chip renders exactly what the template joins."""
    inline: list[str] = []
    used = 0
    for name in missing:
        cost = len(name) + (2 if inline else 0)  # the ", " join
        if inline and used + cost > GATE_CHIP_BUDGET:
            break
        inline.append(name)
        used += cost
    return inline, len(missing) - len(inline)


# --- Planner state (shared by the planner pages and the export POST) -------------


def parse_participants(params) -> list[int] | None:
    """`p` semantics: absent = the default pool; present (even empty)
    = an explicit one. Non-numeric values drop — the server stays
    authoritative over link construction."""
    if "p" not in params:
        return None
    return [int(value) for value in params.getlist("p") if value.strip().isdigit()]


def parse_material_sources(params) -> list[str] | None:
    """`src` semantics (the Material sources selector): the source refs
    the coverage measurement counts from. Absent = all sources (the
    source-from-all default); present (even empty) = an explicit set —
    the same absent/empty sentinel `p` uses, because an explicitly
    empty selection (nothing counts) is a real state."""
    if "src" not in params:
        return None
    return [value for value in params.getlist("src") if value.strip()]


def parse_buffer_sources(params) -> list[str]:
    """`buf` semantics (#413's buffer): the refs staged as BUFFERS —
    measured for the where-to-find hints, never counted toward any
    requirement until the owner moves them into a counted source (the
    home container). Absent = no buffer; the empty distinction `src`
    needs does not arise (no buffer IS the empty state)."""
    return [value for value in params.getlist("buf") if value.strip()]


# The staging-home claim kinds (issues #244/#236): the facility kinds
# whose pins stage materials. Invention claims its own container (the
# dedicated pin, #236); copying rides manufacturing's home — the
# research pool's wave tiles are copy jobs, and copying has no claim
# ask of its own.
HOME_KINDS = ("manufacturing", "reactions", "invention")

# The compact UI tag per claim kind (the selector's radio labels and
# the Exclusive chips); the full name and the pinned structure ride
# the tooltips.
HOME_KIND_LABELS = {"manufacturing": "mfg", "reactions": "rxn", "invention": "inv"}

# The working statuses (#538's approved state joins draft and active):
# the plan is being shaped (draft), gathered (approved — the demand
# rides the pickup bill while the clock stays unstamped), or built
# (active). Every mutable gate and every claim-visibility read keys on
# this set; the post-build record states (sales, finished, archived)
# and abandoned are its complement.
WORKING_STATUSES = ("draft", "approved", "active")

# The lifecycle's workflow map (#538's follow-on, owner direction
# 2026-12-27): each bulk action's SOURCE statuses — the transitions
# that actually exist, the Jira-style workflow. The Plans list's bulk
# bar renders its chips from this (only the actions the selection can
# take stay enabled; each row's checkbox carries its plan's status and
# each chip its source set) and the bulk route validates against it
# (the applicable-subset rule as data, never a parallel if-chain that
# can drift). Unapprove and Finish ride the bar beside their detail
# twins so the workflow view is complete: every defined transition is
# reachable from the list.
BULK_ACTION_SOURCES = {
    "approve": ("draft",),
    "activate": ("draft", "approved"),
    "unapprove": ("approved",),
    "deactivate": ("active",),
    "complete": ("active",),
    "finish": ("sales",),
    "abandon": ("draft", "approved", "active", "sales"),
    "archive": ("finished",),
    "unarchive": ("archived",),
    "delete": ("abandoned", "archived"),
}


def home_params(owned_containers: dict[str, int]) -> list[tuple[str, str]]:
    """The `home` params for a claims map — state_pairs' serialization
    shared with the Exclusive chips' release hrefs: the plan-wide claim
    every kind agrees on serializes as the legacy single ref (issue
    #212's shape, so Re-run URLs stay stable), a split claim as one
    per-kind ref."""
    if not owned_containers:
        return []
    if set(owned_containers) == set(HOME_KINDS) and unique_home_id(
        owned_containers
    ) is not None:
        return [("home", f"container:{unique_home_id(owned_containers)}")]
    return [
        ("home", f"{kind}:container:{item_id}")
        for kind, item_id in sorted(owned_containers.items())
    ]


def parse_owned_containers(params) -> dict[str, int]:
    """`home` semantics (issues #212/#244): the corp containers this
    plan claims as its exclusive staging homes, one per facility kind,
    as repeatable `home=<kind>:container:<item id>` refs. The legacy
    `home=container:<item id>` form (a Re-run replaying a pre-#244
    source_query) claims every kind — inert where the plan pins no
    facility for the kind, since nothing reads a home for an unpinned
    facility. `home=none` is the explicit release-all marker (#316:
    the release chips' empty remainder serializes it so the
    session-remembered claims clear rather than refill). Absent or
    malformed entries drop silently (the optional, off-by-default
    rule; the server never trusts link construction). The item id is
    the identity — the container's name is display-only."""
    homes: dict[str, int] = {}
    for raw in params.getlist("home"):
        parts = [part.strip() for part in (raw or "").split(":")]
        if len(parts) == 1 and parts[0] == "none":
            continue  # explicit-empty: nothing to claim, presence recorded
        if len(parts) == 2 and parts[0] == "container" and parts[1].isdigit():
            for kind in HOME_KINDS:
                homes[kind] = int(parts[1])
        elif (
            len(parts) == 3
            and parts[0] in HOME_KINDS
            and parts[1] == "container"
            and parts[2].isdigit()
        ):
            homes[parts[0]] = int(parts[2])
    return homes


# The session key under which the planner remembers the staging-home
# claims (#316's autosave).
SESSION_HOMES_KEY = "planner_homes"


def remember_homes(request, parsed: dict[str, int], *, present: bool) -> dict[str, int]:
    """#316's autosave — the claims survive the URL-fragility class.
    The URL/form owns the state whenever a `home` param rides the
    request (shareable links keep working), and the session REMEMBERS
    it: a later request whose params were wiped (a link-carry that
    drops them, a rebuilt query — the live-run loss, plan 1's save
    with no claims) reads the remembered set instead. `home=none`
    (the release chips' empty remainder) writes the explicit empty so
    a release clears rather than refills. Remembered values are
    re-validated by kind (a stale session from an older shape reads
    as nothing, never a 500)."""
    if present:
        request.session[SESSION_HOMES_KEY] = dict(parsed)
        return parsed
    stored = request.session.get(SESSION_HOMES_KEY) or {}
    return {
        kind: item_id
        for kind, item_id in stored.items()
        if kind in HOME_KINDS and isinstance(item_id, int)
    }


def plan_homes(plan: BuildPlan) -> dict[str, int]:
    """The plan's claimed staging homes by facility kind (issue #244):
    {activity key → container item id} over the claim kinds — the
    render-time read of the snapshot blob. Unknown keys (a kind a
    future pin adds) are dropped, never rendered."""
    if plan.owned_containers_json is None:
        return {}
    homes = json.loads(plan.owned_containers_json)
    return {kind: homes[kind] for kind in HOME_KINDS if kind in homes}


def invention_structure_name(
    facilities: Mapping[str, Mapping | None],
    copy_facility: Mapping | None,
) -> str | None:
    """The invention setup sheet's run-in structure (#236): the
    invention facility pin first — it has ridden facilities_json since
    export began; the copying pin is the fallback for a plan whose
    invention row is null, manufacturing the last resort (the
    pre-#233 stopgap's only answer)."""
    return (
        (facilities.get("invention") or {}).get("structure_name")
        or (copy_facility or {}).get("structure_name")
        or (facilities.get("manufacturing") or {}).get("structure_name")
    )


def invention_facility_pin(
    facilities: Mapping[str, Mapping | None],
    copy_facility: Mapping | None,
) -> Mapping | None:
    """#442's invention-window facility pin: the same resolution
    chain invention_structure_name follows — invention first, the
    copying pin the null-row fallback, manufacturing the last
    resort — returning the PIN itself (structure type, the frozen
    rig set, security class) so the per-attempt window reads the
    same structure the setup sheet names and the two never
    disagree."""
    return (
        facilities.get("invention")
        or copy_facility
        or facilities.get("manufacturing")
    )


def unique_home_id(homes: Mapping[str, int]) -> int | None:
    """The single plan-wide home id: the claims' unique container when
    every kind agrees (the legacy #212 shape — the pre-#244 surfaces
    that read one home), None when the kinds claim different
    containers or nothing. The per-facility surfaces resolve their own
    kind."""
    ids = set(homes.values())
    return ids.pop() if len(ids) == 1 else None


def plan_home_id(plan: BuildPlan) -> int | None:
    """`unique_home_id` over the plan's snapshot claims."""
    return unique_home_id(plan_homes(plan))


def node_home_map(
    nodes: Sequence[BuildPlanNode], homes: Mapping[str, int]
) -> dict[int, int | None]:
    """Per node, its facility kind's claimed container (issue #244):
    the node's activity → the claim kind → the homes map — the
    delivery-alignment expectation and the per-node surfaces read
    their own facility's home. Nodes whose activity holds no claim
    kind (nothing stages there) map to None."""
    return {
        node.id: homes.get(SDE_ACTIVITY_KEYS.get(node.activity_id, ""))
        for node in nodes
    }


async def container_claims(
    db: AsyncSession,
    *,
    exclude_plan_id: int | None = None,
    exclude_plan_ids: set[int] | None = None,
) -> dict[int, str]:
    """The live container claims: {container item id → plan name} over
    every working-status plan that owns containers — the per-facility
    maps' values flattened (a container homing two kinds of one plan
    claims once; exclusivity is cross-plan). A claim holds while its
    plan is working (draft, approved, or active) and releases on
    complete/abandoned, so the container returns to the shared pool.
    `exclude_plan_id` keeps a plan's own claims visible to itself (the
    Re-run fork re-plans with its claims intact; the fork's save
    auto-abandons the origin, releasing them). `exclude_plan_ids`
    (#277's group scheduler) widens the same exclusion to a SET — the
    fit page's union read excludes every member so the group's own
    claims stay visible to the group."""
    query = (
        select(BuildPlan.id, BuildPlan.owned_containers_json, BuildPlan.name)
        .where(
            BuildPlan.status.in_(WORKING_STATUSES),
            BuildPlan.owned_containers_json.is_not(None),
        )
        .order_by(BuildPlan.id)
    )
    excluded = {exclude_plan_id} if exclude_plan_id is not None else set()
    excluded |= exclude_plan_ids or set()
    if excluded:
        query = query.where(BuildPlan.id.not_in(excluded))
    claims: dict[int, str] = {}
    for _plan_id, blob, name in (await db.execute(query)).all():
        for item_id in json.loads(blob).values():
            claims[item_id] = name
    return claims


async def container_label(db: AsyncSession, item_id: int) -> str:
    """A claimed container's display label (issue #212's label rule):
    the synced AssetName at render, `container #<item id>` the
    fallback — the association is the item id, so an in-game rename
    only changes this label. The detail's home badge, the install
    surfaces' output expectation (issue #216 slice 3), and the
    multibuy staging note all read through here."""
    name = (
        await db.execute(select(AssetName.name).where(AssetName.item_id == item_id))
    ).scalar_one_or_none()
    return name or f"container #{item_id}"


async def pool_blueprints_for_types(
    db: AsyncSession,
    blueprint_type_ids: list[int],
    *,
    exclude_plan_id: int | None = None,
) -> dict[int, list[BlueprintRow]]:
    """The plan-scoped BPC pool under #212's exclusivity (the owner's
    live find, 2026-12-20): owned blueprints MINUS those sitting in a
    container another LIVE plan exclusively claims — the claim IS the
    allocation, so another plan's home container holds nothing for
    this plan's pool (the BPC-pool twin of the selector's grey-out).
    Stations, offices, hangar divisions, and this plan's own claims
    pass; a claim releases on complete/abandoned and the pool
    recovers on the next read. The blueprint ROSTER shares this read
    (the plan's viewpoint is that the rows do not exist); corp-wide
    analytics (margins) keep the unfiltered world view — this filter
    is the plan-scoped pool's, never the catalog's."""
    owned = await owned_blueprints_for_types(db, blueprint_type_ids)
    claims = await container_claims(db, exclude_plan_id=exclude_plan_id)
    if not claims:
        return owned
    return {
        type_id: [row for row in rows if row.location_id not in claims]
        for type_id, rows in owned.items()
    }


def parse_assignment_state(
    params,
) -> tuple[str, dict[tuple[int, int], set[int]]]:
    """The assignment surface's state (M9 9b + #378's three-position
    slider): `mode` names the distribution posture (absence or anything
    unknown = the throughput baseline; efficiency = the Profit end;
    balanced = the middle, real since #378's threshold) and each `deal`
    param is one per-node character exclusion, `type_id.phase-
    character_id` — the per-node chips' toggles. Malformed values drop
    silently (the server stays authoritative over link construction);
    the exclusions key by the node unit (type_id, phase) the way the
    engine does."""
    raw = params.get("mode", "").strip()
    mode = raw if raw in ASSIGNMENT_MODES else "throughput"
    exclusions: dict[tuple[int, int], set[int]] = {}
    for raw_deal in params.getlist("deal"):
        node, separator, character = raw_deal.strip().partition("-")
        type_id, dot, phase = node.partition(".")
        if not separator or not dot:
            continue
        if not (type_id.isdigit() and phase.isdigit() and character.isdigit()):
            continue
        exclusions.setdefault((int(type_id), int(phase)), set()).add(int(character))
    return mode, exclusions


def parse_sourcing_state(params) -> dict[tuple[int, int], str]:
    """The calculated page's pre-render acquisition markings (#211,
    extended by #413's Move verdict): each `buy` param is one
    purchase-marked node and each `mv` param one move-marked node,
    `type_id.phase` — the deal param's serialization shape, keyed by
    the (type_id, phase) node unit the economics and the export
    consume. Purchase acquires at the market; Move satisfies from the
    staged buffer stock (the warehouse as the source). Absence means
    Build (the default); malformed values drop silently (the server
    stays authoritative over link construction). Only purchase and
    move markings ride the URL — the detail keeps the full chip
    surface once the plan exists."""
    sourcing: dict[tuple[int, int], str] = {}
    for raw in params.getlist("buy"):
        type_id, dot, phase = raw.strip().partition(".")
        if not dot or not (type_id.isdigit() and phase.isdigit()):
            continue
        sourcing[(int(type_id), int(phase))] = "purchase"
    for raw in params.getlist("mv"):
        type_id, dot, phase = raw.strip().partition(".")
        if not dot or not (type_id.isdigit() and phase.isdigit()):
            continue
        sourcing[(int(type_id), int(phase))] = "move"
    return sourcing


def parse_type_moves(params) -> set[int]:
    """#413's Move verdict, the type-keyed half: each dotless `mv` param
    is one move-marked TYPE — a raw terminator's acquisition line or an
    invention input's row (the datacores, the decryptor, a T3 relic),
    satisfied from the staged buffer instead of the market. The node
    markings' `type_id.phase` shape rides the same param WITH its dot;
    the two halves never collide (a chain's raw terminators are never
    its buildable nodes, and invention inputs are never terminators).
    Keyed per type, never per (type, phase) — the recorded design call:
    the marking answers "where does THIS line's requirement come from,"
    and a recurring type carries one acquisition row either way.
    Malformed values drop silently (the server stays authoritative over
    link construction)."""
    moves: set[int] = set()
    for raw in params.getlist("mv"):
        value = raw.strip()
        if value.isdigit():
            moves.add(int(value))
    return moves


def parse_window_hours(params) -> int:
    """The wave scheduler's login window (M9 9c): `win` in hours — 0
    the continuous mode (no grid; installs the moment slots free) —
    the proof-outs' 6h default when absent or out of the 0–48 range
    (the server stays authoritative over link construction; the chip
    row's curated set is app/wave_views.py's WINDOW_CHOICES)."""
    raw = params.get("win", "").strip()
    if raw.isdigit() and int(raw) <= 48:
        return int(raw)
    return WINDOW_HOURS


async def planner_state(
    db: AsyncSession, params
) -> tuple[list[int] | None, dict[str, list], dict[str, object | None], dict]:
    """The facility and participant state both planner pages and the
    export POST share: every activity's registration list, the chosen
    registration (override where valid, else the registry default), and
    the defaults themselves (for serializing only real overrides).
    `params` is the request's query params or the export form's fields —
    the same names either way."""
    participants = parse_participants(params)
    registrations = {
        activity: await activity_registrations(db, activity) for activity in ACTIVITIES
    }
    defaults = await default_facilities(db)
    chosen: dict[str, object | None] = {}
    for activity in ACTIVITIES:
        raw = params.get(activity, "")
        chosen[activity] = None
        if raw.strip().isdigit():
            wanted = int(raw)
            chosen[activity] = next(
                (row for row in registrations[activity] if row.registration_id == wanted),
                None,
            )
        if chosen[activity] is None:
            chosen[activity] = defaults.get(activity)
    return participants, registrations, chosen, defaults


def state_pairs(
    target: int | None,
    qty: int,
    participants: list[int] | None,
    chosen: dict[str, object | None],
    defaults: dict | None = None,
    me: int | None = None,
    te: int | None = None,
    owned: bool = False,
    material_sources: list[str] | None = None,
    market: HubRow | None = None,
    market_default: HubRow | None = None,
    buy_market: HubRow | None = None,
    decryptor: str | None = None,
    conf: float | None = None,
    assignment_mode: str = "throughput",
    exclusions: dict[tuple[int, int], set[int]] | None = None,
    window_hours: int = WINDOW_HOURS,
    owned_containers: dict[str, int] | None = None,
    sourcing: dict[tuple[int, int], str] | None = None,
    buffer_sources: list[str] | None = None,
    raw_moves: set[int] | None = None,
) -> list[tuple[str, str]]:
    """The URL state both planner pages share, as param pairs (the
    export form serializes the same pairs as hidden fields): target,
    count, an explicit participant pool, the material-source selection,
    facility overrides (only when they differ from the registry
    default — absence-means-default keeps links honest when the default
    changes), the sell-side market override (the same
    absence-means-default rule), the buy-side market override (issue
    #189 — only when it differs from the sell choice; absent means the
    buy side follows the sell selection), ME/TE overrides, the invention
    decryptor choice (named; absence means none), the invention
    confidence target (absence means the 0.80 default), the assignment
    state (the mode only when efficiency; one deal param per per-node
    character exclusion — absence means the full pool), the wave
    scheduler's login window (only when it differs from the 6h default),
    the staging-home claims (issues #212/#244 — one `home` ref per
    facility kind, `<kind>:container:<item id>`; the plan-wide claim
    every kind agrees on serializes as the legacy single
    `container:<item id>` ref, absent = no claim), the pre-render
    purchase markings (#211 — one `buy` ref per purchase-marked node,
    `type_id.phase`; absence means Build everywhere), the buffer
    refs (#413 — one `buf` per staged source; hints never count), and
    the pre-render type-keyed Move markings (#413 — one dotless `mv`
    per move-marked type: raw terminators and invention inputs,
    satisfied from the staged buffer)."""
    params: list[tuple[str, str]] = []
    if target is not None:
        params.append(("target", str(target)))
    if qty != 1:
        params.append(("qty", str(qty)))
    if owned:
        params.append(("owned", "1"))
    params.extend(home_params(owned_containers or {}))
    if material_sources is not None:
        # The present-even-empty sentinel: an explicit empty selection
        # serializes as a bare src=.
        if material_sources:
            params.extend(("src", ref) for ref in material_sources)
        else:
            params.append(("src", ""))
    params.extend(("buf", ref) for ref in (buffer_sources or []))
    if participants is not None:
        params.extend(("p", str(pid)) for pid in participants)
    for activity in ACTIVITIES:
        row = chosen.get(activity)
        default_row = defaults.get(activity) if defaults else None
        if row is not None and (
            default_row is None or row.registration_id != default_row.registration_id
        ):
            params.append((activity, str(row.registration_id)))
    if market is not None and (market_default is None or market.id != market_default.id):
        params.append(("mkt", str(market.id)))
    # #490: the buy override serializes only as a PINNED hub — Auto is
    # the absence-means-default state, never an explicit bmkt=0.
    if (
        buy_market is not None
        and market is not None
        and buy_market.kind != AUTO_KIND
        and buy_market.id != market.id
    ):
        params.append(("bmkt", str(buy_market.id)))
    if me is not None:
        params.append(("me", str(me)))
    if te is not None:
        params.append(("te", str(te)))
    if decryptor:
        params.append(("decryptor", decryptor))
    if conf is not None and conf != INVENTION_CONFIDENCE_DEFAULT:
        params.append(("conf", str(conf)))
    if assignment_mode != "throughput":
        params.append(("mode", assignment_mode))
    for (type_id, phase), characters in sorted((exclusions or {}).items()):
        for character_id in sorted(characters):
            params.append(("deal", f"{type_id}.{phase}-{character_id}"))
    if window_hours != WINDOW_HOURS:
        params.append(("win", str(window_hours)))
    for type_id, phase in sorted(
        key for key, value in (sourcing or {}).items() if value == "purchase"
    ):
        params.append(("buy", f"{type_id}.{phase}"))
    for type_id, phase in sorted(
        key for key, value in (sourcing or {}).items() if value == "move"
    ):
        params.append(("mv", f"{type_id}.{phase}"))
    params.extend(("mv", str(type_id)) for type_id in sorted(raw_moves or set()))
    return params


def state_qs(
    target: int | None,
    qty: int,
    participants: list[int] | None,
    chosen: dict[str, object | None],
    defaults: dict | None = None,
    me: int | None = None,
    te: int | None = None,
    owned: bool = False,
    material_sources: list[str] | None = None,
    market: HubRow | None = None,
    market_default: HubRow | None = None,
    buy_market: HubRow | None = None,
    decryptor: str | None = None,
    conf: float | None = None,
    assignment_mode: str = "throughput",
    exclusions: dict[tuple[int, int], set[int]] | None = None,
    window_hours: int = WINDOW_HOURS,
    owned_containers: dict[str, int] | None = None,
    sourcing: dict[tuple[int, int], str] | None = None,
    buffer_sources: list[str] | None = None,
    raw_moves: set[int] | None = None,
) -> str:
    """state_pairs as a query string (empty string when stateless)."""
    params = state_pairs(
        target,
        qty,
        participants,
        chosen,
        defaults,
        me,
        te,
        owned,
        material_sources,
        market,
        market_default,
        buy_market,
        decryptor,
        conf,
        assignment_mode,
        exclusions,
        window_hours,
        owned_containers,
        sourcing,
        buffer_sources,
        raw_moves,
    )
    return ("?" + urlencode(params)) if params else ""


# --- The snapshot writer ---------------------------------------------------------


def _facility_pin(row: RegistrationRow | None) -> dict | None:
    """One activity's pinned registration facts: everything the plan
    detail renders and the job matcher correlates on, frozen at export —
    registry edits never move an existing plan.

    #436: the fitted rig set freezes as its DECODED facts — identity
    plus the effect bases and the rig's own security modifiers — so an
    SDE re-balance never moves an exported plan either. Pre-#436 pins
    (me_rig/te_rig tier strings, no "rigs" key) keep resolving through
    planner.pinned_family_factors' legacy branch, exactly as exported."""
    if row is None:
        return None
    return {
        "registration_id": row.registration_id,
        "activity": row.activity,
        "structure_id": row.structure_id,
        "structure_name": row.structure_name,
        "structure_type": row.structure_type,
        "system_id": row.system_id,
        "system_name": row.system_name,
        "security_class": row.security_class,
        "rigs": [
            {
                "type_id": fit.type_id,
                "name": fit.name,
                "family": fit.family,
                "size": fit.size,
                "tier": fit.tier,
                "faction": fit.faction,
                "me_base": fit.me_base,
                "te_base": fit.te_base,
                "calibration": fit.calibration,
                "security": dict(fit.security),
                "refine_base": fit.refine_base,
            }
            for fit in row.rigs
        ],
        "tax_rate": row.tax_rate,
        # #436's tax-granularity rounds: the family/lab dials frozen
        # beside the standard rate (the install math resolves
        # dial ?? rate at export; the scheduler never recomputes).
        "dials": dict(row.dials),
        "is_default": row.is_default,
        "supercapital_assembly": row.supercapital_assembly,
    }


def _market_pin(hub) -> dict | None:
    """The pinned sell-side market at export: the hub's identity, never
    its prices (those stay live reads — the running estimate's whole
    point). The _facility_pin rule: a registry edit never moves an
    existing plan's market."""
    if hub is None:
        return None
    return {
        "id": hub.id,
        "kind": hub.kind,
        "name": hub.name,
        "region_id": hub.region_id,
        "location_id": hub.location_id,
    }


def _invention_pin(overlays: dict) -> dict | None:
    """The invention overlays at export (M8), keyed by blueprint type
    id — the run-pool arithmetic, attempts bought, and expected inputs,
    so the rendered plan's economics carries its datacores, decryptors,
    and relics."""
    if not overlays:
        return None
    return {str(bp_type_id): asdict(overlay) for bp_type_id, overlay in overlays.items()}


async def snapshot_plan(
    db: AsyncSession,
    *,
    resolved: ChainPlan,
    facilities: dict[str, RegistrationRow | None],
    name: str,
    source_query: str,
    sources: list[str] | None,
    me_override: int | None = None,
    te_override: int | None = None,
    from_plan_id: int | None = None,
    market: HubRow | None = None,
    buy_market: HubRow | None = None,
    assignment_mode: str = "throughput",
    exclusions: dict[tuple[int, int], set[int]] | None = None,
    window_hours: int = WINDOW_HOURS,
    owned_containers: dict[str, int] | None = None,
    sourcing: dict[tuple[int, int], str] | None = None,
    allocation: ChainAllocation | None = None,
    buffer_sources: list[str] | None = None,
    raw_moves: set[int] | None = None,
) -> BuildPlan:
    """Persist a resolved chain as the plan of record (one transaction;
    the caller commits). Snapshots the resolved participants and pinned
    facilities, every buildable node's identity/calc/materials/skills,
    the acquisition rows from the chain terminators, the copy readout,
    the cycle cuts, the sell-side market's identity (and the buy side's,
    issue #189 — pinned independently when the split was chosen), the
    invention overlays, and the staging-home claims (issues #212/#244
    — one container per facility kind) — and initializes the
    materialized columns from the
    export-time measurement (the same values the planner page
    showed; the refresh tick owns them from here on). The claims are
    guarded at pin time, per entry: each must name a container the
    resolved chain actually lists, and one no other live plan owns (a
    hand-crafted URL claiming a taken container degrades that entry
    alone — never a double-claim, never a 500). The tuned
    assignment suggestion rides along: the mode and the per-node
    splits (the calculated page's chips) snapshot into
    build_plan_assignments — `allocation` (#378) passes the
    converge-at-export deal in directly (the resolved chain must be
    the pass that re-resolved with that deal's shapes, so the
    snapshot's bill and its deal agree); None deals fresh over the
    resolved chain here. The pre-render purchase markings (#211)
    pin onto their node rows (the detail owns the chips from here),
    reshape the acquisition rows exactly as the calculated page
    rendered them (dead subtrees dropped, purchase lines joined), and
    leave the deal — purchased nodes never install, the persisted
    scheduler's own rule. `from_plan_id` is the one auto-abandon
    path: the Re-run fork marks that plan abandoned and superseded.
    Fresh exports never touch sibling plans."""
    chain = resolved.chain
    marked = apply_sourcing_amendments(chain, sourcing, raw_moves)
    target = chain.target_node
    assert target.calc is not None  # chain_plan enriches every buildable

    # The claim guard, per entry: each container must be one this chain
    # lists (the always-list rule means an empty home container is
    # there), and one no other live plan owns — the fork's origin keeps
    # its own claims (from_plan auto-abandons on this save, releasing
    # them then).
    if owned_containers:
        listed = {
            source.container_item_id
            for source in resolved.source_stock
            if source.kind == "container"
        }
        claims = await container_claims(db, exclude_plan_id=from_plan_id)
        owned_containers = {
            kind: item_id
            for kind, item_id in owned_containers.items()
            if item_id in listed and item_id not in claims
        }

    main = (
        await db.execute(select(Character).where(Character.is_main))
    ).scalar_one_or_none()
    skills_by_bp = await activity_skills(
        db,
        list({node.blueprint_type_id for node in chain.buildable_nodes}),
    )
    now = utc_now()

    plan = BuildPlan(
        name=name[:200],
        target_type_id=target.type_id,
        target_name=target.name,
        units=chain.units,
        status="draft",
        corporation_id=main.corporation_id if main is not None else None,
        participants_json=json.dumps([asdict(row) for row in resolved.participants]),
        sources_json=_pin_sources(sources, buffer_sources),
        facilities_json=json.dumps(
            {activity: _facility_pin(facilities.get(activity)) for activity in ACTIVITIES}
        ),
        me_override=me_override,
        te_override=te_override,
        source_query=source_query,
        copy_seconds_per_run=resolved.copy_seconds_per_run,
        copy_total_seconds=resolved.copy_total_seconds,
        copy_facility_json=(
            json.dumps(_facility_pin(resolved.copy_facility))
            if resolved.copy_facility is not None
            else None
        ),
        cycles_json=json.dumps([asdict(cut) for cut in chain.cycles]),
        market_json=(json.dumps(_market_pin(market)) if market is not None else None),
        buy_market_json=(
            json.dumps(_market_pin(buy_market)) if buy_market is not None else None
        ),
        invention_json=(
            json.dumps(_invention_pin(resolved.invention_overlays))
            if resolved.invention_overlays
            else None
        ),
        assignment_mode=assignment_mode,
        window_hours=window_hours,
        owned_containers_json=(
            json.dumps(owned_containers) if owned_containers else None
        ),
    )
    db.add(plan)
    await db.flush()  # plan.id for the node rows and the fork pointer

    for node in chain.buildable_nodes:
        calc = node.calc
        assert calc is not None
        state, reason = fresh_node_state(node)
        skills = [
            {"skill_id": skill.skill_id, "name": skill.name, "level": skill.level}
            for skill in skills_by_bp.get((node.blueprint_type_id, node.activity_id), [])
        ]
        db.add(
            BuildPlanNode(
                plan_id=plan.id,
                phase=node.phase,
                type_id=node.type_id,
                name=node.name,
                group_name=node.group_name,
                qty=node.qty,
                runs=node.runs or 0,
                jobs=node.jobs,
                activity_id=node.activity_id or 0,
                blueprint_type_id=node.blueprint_type_id or 0,
                blueprint_name=node.blueprint_name,
                products_per_run=node.products_per_run,
                max_production_limit=node.max_production_limit,
                is_target=node.is_target,
                me=calc.me,
                te=calc.te,
                has_original=calc.has_original,
                bpc_pool_runs=calc.bpc_pool_runs,
                bp_demand_runs=calc.bp_demand_runs,
                blueprint_owner_name=(
                    calc.selected.owner_name if calc.selected else None
                ),
                blueprint_location_name=(
                    calc.selected.location_name if calc.selected else None
                ),
                job_seconds=calc.job_seconds,
                total_seconds=calc.total_seconds,
                install_json=json.dumps(asdict(calc.install)),
                holds_gate=calc.holds_gate,
                skills_json=json.dumps(skills),
                materials_json=json.dumps([asdict(m) for m in calc.materials]),
                sourcing=(
                    # #413's Move verdict extends the marking: the
                    # resolved dict carries the value (purchase at the
                    # market, move from the staged buffer), the marked
                    # set only the keys — build is the default.
                    (sourcing or {}).get((node.type_id, node.phase), "build")
                    if (node.type_id, node.phase) in marked
                    else "build"
                ),
                available_qty=calc.on_hand or 0,
                delivered_qty=0,
                running_qty=0,
                state=state,
                state_reason=reason,
            )
        )
    await db.flush()  # node ids for the assignment rows

    # The tuned assignment suggestion (M9 9b): the engine's splits over
    # the resolved participants, snapshotted per node — the plan of
    # record says who builds what; 9c's install lists read these rows.
    # Purchase-marked nodes never join the deal (#211): they are
    # acquired, not installed — the persisted scheduler's own rule.
    # `allocation` (#378) carries the converge-at-export deal: the
    # resolved chain already bills that deal's shapes, so the deal and
    # the snapshot agree by construction.
    if allocation is None:
        assignment_nodes = await chain_assignment_nodes(db, chain)
        assignment_nodes = [
            node
            for node in assignment_nodes
            if (node.type_id, node.phase) not in marked
        ]
        allocation = await suggest_allocation(
            db,
            nodes=assignment_nodes,
            character_ids=[row.character_id for row in resolved.participants],
            mode=assignment_mode,
            corporation_id=plan.corporation_id,
            exclusions=exclusions,
        )
    node_ids = {
        (node.phase, node.type_id): node.id
        for node in (
            await db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
            )
        ).scalars()
    }
    for split in allocation.splits:
        node_id = node_ids.get((split.phase, split.type_id))
        if node_id is None:
            continue
        for row in split.assignments:
            db.add(
                BuildPlanAssignment(
                    plan_id=plan.id,
                    node_id=node_id,
                    character_id=row.character_id,
                    jobs=row.jobs,
                    runs=row.runs,
                    run_sizes_json=json.dumps(list(row.run_sizes)),
                )
            )

    for row in chain.raw_totals:
        label = raw_label(row.category_name, row.group_name, row.name)
        db.add(
            BuildPlanMaterial(
                plan_id=plan.id,
                type_id=row.type_id,
                name=row.name,
                category_name=row.category_name,
                group_name=row.group_name,
                # #211's pre-render purchase lines pin as purchase
                # lines — the detail's amendment shape, reached at
                # export instead of by a later marking click.
                # #413's move lines pin as their own acquisition
                # flavor: never a purchase line (nothing buys them),
                # identified by their acquire_via — the move list's
                # identity, the multibuy's exclusion.
                is_purchase_line=row.purchase,
                required_qty=row.qty,
                acquire_via=(
                    "Move from buffer"
                    if row.moved
                    else RAW_ACQUIRE.get(label, "Market")
                ),
                available_qty=row.on_hand or 0,
            )
        )

    # #411 — the invention inputs bill the worst case: the loop's own
    # ceiling (twice the confidence-sized batch, its runaway brake) is
    # the haul target, moved into the home container once while
    # invention runs so the re-arm draws from held stock, never a
    # second trip. Datacores and the pinned decryptor (and a T3 relic)
    # are market lines; the T2 source-BPC runs stay out — the copy
    # layer owns their provisioning (the analysis walk's own rule).
    # The loop's settle re-derives the bill to the actual consumed
    # attempts (rebill_invention_bill); the marking amend recomputes
    # it additively (apply_sourcing_math). The post-export refresh
    # measures stock; zero here is the pin. #413's type-keyed Move
    # markings ride here too: a move-marked input satisfies from the
    # staged buffer (never a market line, never in the multibuy), the
    # row keeping its requirement — the ceiling bill it reads at.
    invention_demands = invention_ceiling_bill(
        (resolved.invention_overlays or {}).values()
    )
    if invention_demands:
        names = await type_names(db, sorted(invention_demands))
        classified = await material_categories(db, sorted(invention_demands))
        for type_id, qty in sorted(invention_demands.items()):
            category, group = classified.get(type_id, (None, None))
            db.add(
                BuildPlanMaterial(
                    plan_id=plan.id,
                    type_id=type_id,
                    name=names.get(type_id, f"#{type_id}"),
                    category_name=category,
                    group_name=group,
                    is_purchase_line=False,
                    required_qty=qty,
                    acquire_via=(
                        MOVE_ACQUIRE
                        if type_id in (raw_moves or set())
                        else "Market"
                    ),
                    available_qty=0,
                )
            )

    # The Re-run fork: the one auto-abandon path. An unknown or terminal
    # source plan degrades to a fresh export. The abandon's ledger half
    # rides here too (#387): the source's tags release (its entries free
    # for re-tagging against the fork) with its P&L snapshot pinned —
    # one semantics for the abandoned state, every path through it.
    # Local import: the wallet module reads this one's plan reads (the
    # cycle break, the bpo_ladder pattern).
    if from_plan_id is not None:
        source = await db.get(BuildPlan, from_plan_id)
        if source is not None and source.status in WORKING_STATUSES:
            from .wallet import release_plan_ledger

            await release_plan_ledger(db, source)
            source.superseded_by_plan_id = plan.id
            source.status = "abandoned"
            source.abandoned_at = now
    return plan


@dataclass
class PlanExport:
    """One export's outcome: the persisted draft plus the surfaced
    claim outcome (the save's honesty pieces — the redirect params and
    the fit surfaces render them)."""

    plan: BuildPlan
    owned_containers: dict[str, int]
    dropped_homes: list[tuple[str, int, str]]


async def export_plan_core(
    db: AsyncSession,
    *,
    target_type_id: int,
    units: int,
    participants: list[int] | None,
    chosen: dict[str, object | None],
    defaults: dict,
    me: int | None = None,
    te: int | None = None,
    decryptor: str | None = None,
    conf: float | None = None,
    material_sources: list[str] | None = None,
    buffer_sources: list[str] | None = None,
    assignment_mode: str = "throughput",
    exclusions: dict[tuple[int, int], set[int]] | None = None,
    window_hours: int = WINDOW_HOURS,
    sourcing: dict[tuple[int, int], str] | None = None,
    raw_moves: set[int] | None = None,
    owned_containers: dict[str, int] | None = None,
    market: HubRow | None = None,
    market_default: HubRow | None = None,
    buy_market: HubRow | None = None,
    cost_basis: CostBasis | None = None,
    name: str | None = None,
    from_plan_id: int | None = None,
) -> PlanExport | None:
    """The export core both the single-target Render and the fit
    batch (#277) ride, extracted from the route so the converge loop's
    semantics stay single-sourced: claims guard → resolve →
    converge-at-export (#378: deal → job-split re-resolve until the
    bill matches the deal) → snapshot → one synchronous refresh → the
    at-calculation reading. One transaction — the CALLER commits.
    `units` is clamped by the caller; None returns when the target
    fails to resolve (the caller redirects or records it). Every claim
    refusal lands in `dropped_homes` with its reason — claimed by
    another live plan, unlisted on the resolved chain — so a save
    whose claim silently vanished can never happen (#316)."""
    homes = dict(owned_containers or {})
    exclusions = exclusions or {}
    sourcing = sourcing or {}
    raw_moves = raw_moves or set()
    dropped_homes: list[tuple[str, int, str]] = []
    claims = await container_claims(db, exclude_plan_id=from_plan_id)
    dropped_homes.extend(
        (kind, item_id, "owned")
        for kind, item_id in homes.items()
        if item_id in claims
    )
    homes = {kind: item_id for kind, item_id in homes.items() if item_id not in claims}

    resolved = await chain_plan(
        db,
        target_type_id=target_type_id,
        units=units,
        participants=participants,
        facilities=chosen,
        me_override=me,
        te_override=te,
        material_sources=material_sources,
        # #413's buffer stages here too — the export's FIRST resolve
        # must measure exactly what the page rendered (the converge
        # loop's re-resolve already did; a first-pass miss left the
        # exclusivity unapplied on hand-built forms carrying a ref in
        # both lists).
        buffer_sources=buffer_sources,
        decryptor=decryptor,
        invention_confidence=conf,
        # #212's exclusivity, extended to the BPC pool: another live
        # plan's claimed containers hold nothing for this plan's pool.
        claimed_container_ids=set(claims),
    )
    if resolved is None:
        return None

    # The converge-at-export loop (#378): the deal is a scheduling
    # decision and the bill follows it. The economics walk (over the
    # pass-one even-split chain) pins the threshold's denominator and
    # the deltas' price basis; then deal → re-resolve with the dealt
    # shapes as the bill's per-node job-split overrides → re-deal,
    # until the deal repeats the shapes the chain already bills (the
    # ±1-unit circularity settles in one extra pass in practice; the
    # pass cap freezes the last deal's shapes as pinned — the bill and
    # the deal always agree, the node run counts may trail by a run in
    # the never-stable pathological case).
    economics = await chain_plan_economics(
        db,
        resolved,
        market,
        basis=cost_basis or CostBasis(mode=BASIS_ASK),
        buy_hub=buy_market,
        sourcing=sourcing,
    )
    main_corporation_id = (
        await db.execute(
            select(Character.corporation_id).where(Character.is_main)
        )
    ).scalar_one_or_none()
    shape_inputs = await build_shape_inputs(
        db,
        chain=resolved.chain,
        facilities=chosen,
        unit_prices=(economics.unit_prices if economics is not None else {}),
        corporation_id=main_corporation_id,
        participant_ids=[row.character_id for row in resolved.participants],
    )
    participant_ids = [row.character_id for row in resolved.participants]
    allocation = None
    for _ in range(CONVERGE_MAX_PASSES):
        assignment_nodes = await chain_assignment_nodes(db, resolved.chain)
        assignment_nodes = [
            node
            for node in assignment_nodes
            if (node.type_id, node.phase) not in sourcing
        ]
        allocation = await suggest_allocation(
            db,
            nodes=assignment_nodes,
            character_ids=participant_ids,
            mode=assignment_mode,
            corporation_id=main_corporation_id,
            exclusions=exclusions,
            shape_inputs=shape_inputs,
            profit=(economics.profit if economics is not None else None),
        )
        dealt_shapes = allocation_shapes(allocation)
        if billed_shapes_match(resolved.chain, dealt_shapes):
            break
        resolved = await chain_plan(
            db,
            target_type_id=target_type_id,
            units=units,
            participants=participants,
            facilities=chosen,
            me_override=me,
            te_override=te,
            material_sources=material_sources,
            buffer_sources=buffer_sources,
            decryptor=decryptor,
            invention_confidence=conf,
            claimed_container_ids=set(claims),
            job_splits=job_split_overrides(resolved.chain.phases, dealt_shapes),
        )
        if resolved is None:
            return None

    if not name:
        name = f"{resolved.chain.target_node.name} ×{units:,}"
    # The second guard class (#316's surfaced save): a claim naming a
    # container the resolved chain doesn't list reads as a visible
    # drop, never the silent degradation the live run hit. The
    # snapshot's own in-list guard becomes the no-op re-check.
    listed_containers = {
        source.container_item_id
        for source in resolved.source_stock
        if source.kind == "container"
    }
    dropped_homes.extend(
        (kind, item_id, "unlisted")
        for kind, item_id in homes.items()
        if item_id not in listed_containers
    )
    homes = {
        kind: item_id
        for kind, item_id in homes.items()
        if item_id in listed_containers
    }
    plan = await snapshot_plan(
        db,
        resolved=resolved,
        facilities=chosen,
        name=name,
        source_query=state_qs(
            target_type_id,
            units,
            participants,
            chosen,
            defaults,
            me,
            te,
            material_sources=material_sources,
            buffer_sources=buffer_sources,
            market=market,
            market_default=market_default,
            buy_market=buy_market,
            decryptor=decryptor,
            conf=conf,
            assignment_mode=assignment_mode,
            exclusions=exclusions,
            window_hours=window_hours,
            owned_containers=homes,
            sourcing=sourcing,
            raw_moves=raw_moves,
        ),
        sources=material_sources,
        buffer_sources=buffer_sources,
        market=market,
        buy_market=buy_market,
        me_override=me,
        te_override=te,
        from_plan_id=from_plan_id,
        assignment_mode=assignment_mode,
        exclusions=exclusions,
        window_hours=window_hours,
        owned_containers=homes,
        sourcing=sourcing,
        allocation=allocation,
        raw_moves=raw_moves,
    )
    # One synchronous refresh so the caller's landing renders
    # materialized — availability re-measured, refreshed_at set (the
    # claims pass stays the tick's: a plan created this second can
    # correlate nothing the sync table doesn't already show, and the
    # tick catches that).
    await refresh_plan(db, plan)
    # The at-calculation pin (the lifecycle variant's sell re-check
    # basis): the same walk, the same live prices, the day-0
    # availability the detail page's running estimate reads.
    from .lifecycle import record_calculation_reading

    await record_calculation_reading(db, plan=plan)
    return PlanExport(plan=plan, owned_containers=homes, dropped_homes=dropped_homes)


# --- The rendered plan's Market panel (M10) --------------------------------------
#
# The detail page never re-runs the resolver: the economics walk over
# a plan's SNAPSHOT — the chain shape rebuilt from the node rows, the
# invention overlays and market identity reloaded from their export
# pins, prices always live reads at the pinned hub (the running
# estimate's whole point), and the Purchase⇄Build chip states
# authoritative in the walk.


def _load_dataclass(cls, data: dict):
    """Rebuild one frozen dataclass from its asdict shape (the export
    pins' JSON), recursing into nested dataclasses and tuples of them;
    JSON's lists become tuples again. An Optional dataclass field
    (InventionPlan's `decryptor`, `invented`, `facts`) reconstructs
    through its union the same way — a dict value is never left a
    dict."""
    hints = get_type_hints(cls)
    kwargs = {}
    for name, value in data.items():
        hint = hints.get(name)
        nested = hint if is_dataclass(hint) else _optional_dataclass(hint)
        if nested is not None and isinstance(value, dict):
            kwargs[name] = _load_dataclass(nested, value)
        elif get_origin(hint) is tuple and isinstance(value, list):
            item_hint = get_args(hint)[0]
            kwargs[name] = tuple(
                _load_dataclass(item_hint, item)
                if isinstance(item, dict)
                else tuple(item)
                if isinstance(item, list)
                else item
                for item in value
            )
        else:
            kwargs[name] = value
    return cls(**kwargs)


def _optional_dataclass(hint):
    """The dataclass inside a union hint (Optional[X]'s X), None when
    the hint carries none."""
    if get_origin(hint) is not UnionType:
        return None
    for arg in get_args(hint):
        if is_dataclass(arg):
            return arg
    return None


def _load_overlays(pin: str | None) -> dict[int, InventionPlan]:
    """The invention overlays from the export pin, keyed by blueprint
    type id. Empty for plans exported before the pin — their economics
    runs without invention inputs (a Re-run carries them)."""
    if not pin:
        return {}
    return {
        int(bp_type_id): _load_dataclass(InventionPlan, data)
        for bp_type_id, data in json.loads(pin).items()
    }


async def invention_source_views(
    db: AsyncSession, overlays: Mapping[int, InventionPlan]
) -> list[dict]:
    """The invention-sources readout (#513, the shared shape PR #512
    introduced): one row per T2 invention source the plan's overlays
    consume — the source blueprint's LIVE status per the roster's
    convention (the pool at render, never the export snapshot, so a
    mid-flight acquisition shows as it is), the selected blueprint's
    resolved location path, and the invented blueprints it feeds.
    Relic grades (T3 multi-source recipes) carry no source blueprint
    and stay out — item stock is never an existence-level fact. The
    one implementation behind three surfaces: the planner entry's
    Blueprints tier, the calculated plan's Required blueprints, and
    the saved plan's Blueprints tab."""
    by_source: dict[int, list[int]] = {}
    for bp_type_id, overlay in overlays.items():
        if len(overlay.recipe.sources) == 1:
            by_source.setdefault(
                overlay.source.source_type_id, []
            ).append(bp_type_id)
    if not by_source:
        return []
    rows_by_type = await owned_blueprints_for_types(db, sorted(by_source))
    names = await type_names(
        db,
        sorted({*by_source, *(bp for bps in by_source.values() for bp in bps)}),
    )
    selected = {
        source_id: select_blueprint(rows_by_type.get(source_id, []))
        for source_id in by_source
    }
    paths = await location_paths(
        db,
        [
            LocationSpec(
                key=str(row.item_id),
                location_id=row.location_id or 0,
                location_flag=row.location_flag,
                owner_type=row.owner_type or "corporation",
                owner_id=row.owner_id or 0,
            )
            for row in selected.values()
            if row is not None and row.location_id is not None
        ],
    )
    views: list[dict] = []
    for source_id in sorted(by_source):
        rows = rows_by_type.get(source_id, [])
        has_original = any(row.is_original for row in rows)
        pool = bpc_pool_runs(rows)
        choice = selected[source_id]
        views.append(
            {
                "blueprint_type_id": source_id,
                "name": names.get(source_id, f"#{source_id}"),
                "for_names": [
                    names.get(bp_id, f"#{bp_id}")
                    for bp_id in sorted(by_source[source_id])
                ],
                "has_original": has_original,
                "pool_runs": None if has_original else pool,
                "held": has_original or pool >= 1,
                "selected": choice,
                "location_path": (
                    paths.get(str(choice.item_id))
                    if choice is not None and choice.location_id is not None
                    else None
                ),
            }
        )
    return views


def _snapshot_chain(plan: BuildPlan, nodes: list[BuildPlanNode]) -> ChainResult:
    """The resolver's chain shape rebuilt from a plan's snapshot rows:
    (type, phase) nodes with their pinned demands and install costs —
    everything the economics walk reads; display-only fields stay
    empty."""
    chain_nodes: list[ChainNode] = []
    for row in nodes:
        demands = [
            NodeDemand(
                type_id=material["type_id"],
                base_qty=material["base_qty"],
                required_qty=material["required_qty"],
            )
            for material in json.loads(row.materials_json)
        ]
        chain_nodes.append(
            ChainNode(
                type_id=row.type_id,
                name=row.name,
                phase=row.phase,
                qty=row.qty,
                runs=row.runs,
                jobs=row.jobs,
                activity_id=row.activity_id,
                blueprint_type_id=row.blueprint_type_id,
                products_per_run=row.products_per_run,
                max_production_limit=row.max_production_limit,
                is_target=row.is_target,
                cycle=False,
                blueprint_name=row.blueprint_name,
                group_name=row.group_name,
                demands=demands,
                calc=NodeCalculation(
                    me=row.me,
                    te=row.te,
                    selected=None,
                    has_original=row.has_original,
                    bpc_pool_runs=row.bpc_pool_runs,
                    materials=[],
                    base_quantities={},
                    job_seconds=row.job_seconds,
                    total_seconds=row.total_seconds,
                    install=InstallCost(**json.loads(row.install_json)),
                    holds_gate=row.holds_gate,
                    on_hand=None,
                    coverage=None,
                    has_buildable_inputs=any(
                        demand.type_id in {other.type_id for other in nodes}
                        for demand in demands
                    ),
                    inputs_ready=True,
                ),
            )
        )
    by_phase: dict[int, list[ChainNode]] = {}
    for node in chain_nodes:
        by_phase.setdefault(node.phase, []).append(node)
    return ChainResult(
        target_type_id=plan.target_type_id,
        units=plan.units,
        phases=[
            ChainPhase(phase=phase, nodes=by_phase[phase]) for phase in sorted(by_phase)
        ],
        raw_totals=[],
        cycles=[],
    )


async def resolve_pinned_market(db: AsyncSession, pin_json: str | None):
    """The plan's market: the pinned hub when it still resolves in the
    registry (the _facility_pin rule), else the registry default —
    plans exported before the pin, or with nothing enabled, carry no
    market context at all. #490: the AUTO pin (and the auto default
    for an unpinned plan) resolves to the auto sentinel — the detail
    re-walks the enabled set live, the same engine the calculated
    page runs; the pinned-path consumers that need one real hub
    branch on the sentinel themselves (presence reads the
    recommended hub, the ore context the default region)."""
    rows = await hub_rows(db)
    if pin_json:
        pin = json.loads(pin_json)
        for row in rows:
            if row.id == pin.get("id") and row.kind == pin.get("kind"):
                return row
    _hubs, chosen, default = await market_state(db, {})
    return chosen or default


async def _resolve_buy_market(
    db: AsyncSession, plan: BuildPlan, sell_hub: HubRow | None
) -> HubRow | None:
    """The plan's buy-side market (issue #189): the pinned hub when it
    still resolves, else the SELL hub — a null pin (pre-split export,
    or buy == sell at export) and a stale pin both mean the buy side
    follows the sell side, matching buy_market_state's view-state
    default rather than the registry default (a deleted buy hub should
    not silently move sourcing to Jita)."""
    if plan.buy_market_json and sell_hub is not None:
        pin = json.loads(plan.buy_market_json)
        for row in await hub_rows(db):
            if row.enabled and row.id == pin.get("id") and row.kind == pin.get("kind"):
                return row
    return sell_hub


def market_panel_view(
    chain: ChainResult,
    economics: ChainEconomics,
    phase_names: dict[int, str],
    from_zero: bool = False,
    *,
    necessary_keys: set[tuple[int, int]] | None = None,
) -> dict:
    """The Market panel's view model (both the calculated page and the
    rendered plan render it): the four tiles' numbers, the verdict rows
    joined to their nodes and grouped by phase, and the raw rows —
    only rows with a gap, the acquisition table's gaps-only convention.
    `from_zero` marks the calculated page's readout (the owner's
    2026-12-02 direction: the draft stage prices the full walked need;
    the rendered plan counts gaps over materialized stock). The TARGET
    is not a verdict row: it is what the plan produces, not a sourcing
    decision, so its build economics are the readout's tiles and its
    cheaper-to-buy comparison renders as the labeled flag line — never
    a chip that reads as buy-and-flip advice. None costs render as
    em-dashes — the degrade convention, never a guessed number.

    `necessary_keys` (the (type, phase) set the sourcing math's
    necessity walk still needs) drops DEAD nodes' verdict rows: a
    later-phase purchase supplying their consumer makes their
    build-vs-buy decision moot — the row was noise the owner had to
    read past (owner direction 2026-12-16). None keeps every row (the
    calculated page's all-build shape)."""
    node_by_key = {(n.type_id, n.phase): n for n in chain.buildable_nodes}
    by_phase: dict[int, list[dict]] = {}
    target_flag: dict | None = None
    sourced = economics.sourced
    for verdict in economics.verdicts:
        node = node_by_key[(verdict.type_id, verdict.phase)]
        if node.is_target:
            if verdict.verdict == "buy":
                target_flag = {
                    "buy_cost": verdict.buy_cost,
                    "savings": verdict.savings_percent,
                }
            continue
        if (
            necessary_keys is not None
            and (verdict.type_id, verdict.phase) not in necessary_keys
        ):
            continue  # dead: a later-phase purchase supplies its consumer
        by_phase.setdefault(verdict.phase, []).append(
            {
                "type_id": verdict.type_id,
                "phase": verdict.phase,
                "name": node.name,
                "qty": verdict.qty,
                "build": verdict.build_cost,
                "buy": verdict.buy_cost,
                "verdict": verdict.verdict,
                "savings": verdict.savings_percent,
                "is_target": node.is_target,
                # #490: the buy side's where — the hub the multi-hub
                # walk chose for this line (None on the pinned path).
                "source": (
                    hub_label(sourced[verdict.type_id].best.hub)
                    if sourced is not None and verdict.type_id in sourced
                    else None
                ),
            }
        )
    groups = [
        {
            "label": f"Phase {phase} — {phase_names.get(phase, '')}".rstrip(" —"),
            "rows": by_phase[phase],
        }
        for phase in sorted(by_phase)
        if by_phase[phase]
    ]
    raw_names = {row.type_id: row.name for row in chain.raw_totals}
    raw_rows = [
        {
            "type_id": gap.type_id,
            "name": raw_names.get(gap.type_id, f"#{gap.type_id}"),
            "need": gap.need,
            "gap": gap.gap,
            "unit": gap.unit_price,
            "cost": gap.cost,
            # #490: the acquisition line's where — the hub the
            # multi-hub walk chose, and whether any enabled hub's
            # book covers the full need (None on the pinned path).
            "source": (
                hub_label(sourced[gap.type_id].best.hub)
                if sourced is not None and gap.type_id in sourced
                else None
            ),
            "short": (
                sourced[gap.type_id].short
                if sourced is not None and gap.type_id in sourced
                else False
            ),
        }
        for gap in economics.raw_gaps
        if gap.gap > 0
    ]
    # #490: the where-to-shop summary — every priced line grouped by
    # its chosen hub, line counts with the short-everywhere flags.
    # None on the pinned path.
    sourcing_hubs = None
    if sourced is not None:
        grouped: dict[str, dict] = {}
        for line in sourced.values():
            label = hub_label(line.best.hub)
            bucket = grouped.setdefault(
                label, {"label": label, "lines": 0, "short": 0}
            )
            bucket["lines"] += 1
            if line.short:
                bucket["short"] += 1
        sourcing_hubs = sorted(
            grouped.values(), key=lambda bucket: -bucket["lines"]
        )
    # #490: the where-to-sell comparison — every enabled hub's ask,
    # depth against the plan's quantity, and 30-day velocity, the
    # recommended row marked. None on the pinned path.
    sale_rows = None
    sale_recommended = None
    if economics.sale is not None:
        sale_recommended = (
            hub_label(economics.sale.recommended.hub)
            if economics.sale.recommended is not None
            else None
        )
        sale_rows = [
            {
                "label": hub_label(row.hub),
                "ask": row.ask,
                "ask_volume": row.ask_volume,
                "covers": row.covers,
                "per_day": row.per_day,
                "recommended": row is economics.sale.recommended,
            }
            for row in economics.sale.rows
        ]
    units = chain.units
    return {
        "groups": groups,
        "raw_rows": raw_rows,
        "sell_value": economics.sell_value,
        "sell_per": economics.target_ask,
        "input_cost": economics.input_cost,
        "input_total_cost": economics.input_total_cost,
        "buy_verdict_cost": economics.buy_verdict_cost,
        "raw_gap_cost": economics.raw_gap_cost,
        "raw_total_cost": economics.raw_total_cost,
        "invention_cost": economics.invention_cost,
        "input_missing_types": economics.input_missing_types,
        "install_cost": economics.install_cost,
        "install_missing_nodes": economics.install_missing_nodes,
        "profit": economics.profit,
        "profit_per": (
            economics.profit / units if economics.profit is not None and units else None
        ),
        "margin": economics.margin_percent,
        "profit_low": economics.profit_low,
        "profit_high": economics.profit_high,
        "target_flag": target_flag,
        "from_zero": from_zero,
        "sourcing_hubs": sourcing_hubs,
        "sale_rows": sale_rows,
        "sale_recommended": sale_recommended,
        "sale_quantity": (
            economics.sale.quantity if economics.sale is not None else None
        ),
    }


# ---------------------------------------------------------------------------
# Ore panel (M3, #188): compressed-ore sourcing for the mineral gaps.
# The panel composes the catalog (compressed_ore_catalog), the roster's
# synced skills, the buy hub's books, and app/refinery.py's pure engine
# — grouped BY ORE FAMILY (the owner's 2026-12-09 direction, recorded on
# #188: ores refine through distinct family Processing skills, and the
# family a character has at 5 vs 0 is a significant yield swing, so the
# mix follows the roster's actual training).
# ---------------------------------------------------------------------------

# Manual-pick chips (the MVP decision recorded on #188: hardwirings are
# dogma attributes the synced skills sheet cannot see; an ESI implant
# scope waits behind #186's least-privilege refinement).
ORE_RIG_LABELS: dict[str, str] = {
    "none": "No rig",
    "t1": "T1 rig (base +1%)",
    "t2": "T2 rig (base +3%)",
}
ORE_IMPLANT_LABELS: dict[str, str] = {
    "none": "No implant",
    "rx801": "RX-801 (+1%)",
    "rx802": "RX-802 (+2%)",
    "rx804": "RX-804 (+4%)",
}
ORE_STRATEGY_LABELS: dict[str, str] = {
    STRATEGY_MIN_COST: "Cheapest mix",
    STRATEGY_MIN_HAUL: "Least hauling (m³)",
}

# The buy export's mineral composition (the 2026-12-10 owner direction:
# the exported buy plan lists the minerals OR the compressed ore that
# refines into them, never both). `raw` keeps the acquisition list as
# it always read; `ore` replaces every mineral the Ore tab's bill
# covers with the bill's ore rows — the UNMET minerals stay raw (the
# honest floor: no allowed ore yields them at this context).
ORE_MINERALS_RAW = "raw"
ORE_MINERALS_ORE = "ore"
ORE_MINERALS_LABELS: dict[str, str] = {
    ORE_MINERALS_RAW: "Raw minerals",
    ORE_MINERALS_ORE: "As compressed ore",
}

# The no-refinery context: the NPC-station branch (50% base, no rig,
# security, or hull terms — app/refinery's separate formula path).
ORE_DEFAULT_REFINERY = ("station", "high")

# The Ore view's explicit NPC-station pick (`oref=0`): the sentinel
# that pins the station branch when the default is a registry
# refinery — absence means the default, never the station literally.
ORE_STATION = 0


@dataclass(frozen=True)
class OreView:
    """The Ore panel's URL state (a view state, never pinned at
    export): the refining participant (default: the roster's
    most-trained reprocessor — the first pinned participant when
    nobody trains reprocessing), the registry refinery pick (default:
    the registry's DEFAULT REFINING FACILITY — the Structures page's
    refining registration flag, the 2026-12-10 owner direction —
    else the NPC-station context; 0 pins the station explicitly; the
    rig rides the pick, a curated registry fact since the 2026-12-09
    direction retired the manual Rig selector), the implant chip, the
    mix strategy, the ore families EXCLUDED from the mix (default:
    every family participates), the rare low-market-volume class's
    inclusion (default: EXCLUDED — the 2026-12-10 follow-up to the
    class's own direction, Triff.tools' own default; `orex=1` allows
    the class back in), and the BUY EXPORT's mineral composition
    (the compressed-ore bill by default — the same follow-up;
    `orem=raw` restores the plain mineral list)."""

    participant_id: int | None = None
    refinery_id: int | None = None
    implant: str = "none"
    strategy: str = STRATEGY_MIN_COST
    excluded_families: frozenset[int] = frozenset()
    include_rare: bool = False
    ore_minerals: str = ORE_MINERALS_ORE


def parse_ore_view(params) -> OreView:
    """orep/oref/orei/ores/orexf/orem/orex query semantics (the
    parse_cost_basis rule: absence means the default, and an unknown or
    stale value falls back to it, never errors): orep the refining
    character (#260: any character on the synced roster, not just the
    plan's pinned participants — refined against the roster in the
    builder; the default is the roster's most-trained reprocessor,
    `oref`'s rule), oref a registry refinery structure id (whose
    curated rig rides the pick — `orer` retired 2026-12-09 and its
    stale links simply read as the pick's rig), 0 the explicit
    NPC-station branch, absent the registry's DEFAULT REFINING
    FACILITY (the Structures page's refining flag) with the station
    when none is flagged; orei the implant, ores the mix strategy,
    orexf the comma-separated ore-family skill ids excluded from the
    mix, orem the BUY EXPORT's mineral composition (the Ore tab's
    compressed-ore bill replacing the minerals, DEFAULT — the
    2026-12-10 follow-up — or raw minerals restoring the plain
    list), and orex the rare low-market-volume class's INCLUSION
    (`1` allows Spodumain, Bezdnacine, Rakovene, Talassonite into
    the mix and the basis; the default excludes them — thin books,
    harder fills — and anything else or absence keeps them out)."""
    def pick(name: str, valid, default: str) -> str:
        raw = str(params.get(name, "") or "").strip()
        return raw if raw in valid else default

    participant_id = None
    raw = str(params.get("orep", "") or "").strip()
    if raw.isdigit():
        participant_id = int(raw)  # validated against the roster in the builder
    refinery_id = None
    raw = str(params.get("oref", "") or "").strip()
    if raw.isdigit():
        # 0 is the explicit NPC-station sentinel (ORE_STATION).
        refinery_id = int(raw)
    excluded = frozenset(
        int(token)
        for token in str(params.get("orexf", "") or "").split(",")
        if token.strip().isdigit()
    )
    return OreView(
        participant_id=participant_id,
        refinery_id=refinery_id,
        implant=pick("orei", ORE_IMPLANT_LABELS, "none"),
        strategy=pick("ores", ORE_STRATEGY_LABELS, STRATEGY_MIN_COST),
        excluded_families=excluded,
        include_rare=str(params.get("orex", "") or "").strip() == "1",
        ore_minerals=pick("orem", ORE_MINERALS_LABELS, ORE_MINERALS_ORE),
    )


def ore_view_pairs(
    view: OreView,
    *,
    default_participant: int | None = None,
    default_refinery: int = ORE_STATION,
) -> list[tuple[str, str]]:
    """The view as URL param pairs — parse_ore_view's inverse with the
    same absence-means-default rule (cost_basis_pairs' twin): every
    default serializes to nothing so links stay honest (a view whose
    refiner IS the default pick carries no orep; a refinery matching
    `default_refinery` (id or the station sentinel) carries no oref —
    the raw-view callers leave the default at the station and an
    explicit station serializes only when it differs, which it never
    does there)."""
    pairs: list[tuple[str, str]] = []
    if view.participant_id is not None and view.participant_id != default_participant:
        pairs.append(("orep", str(view.participant_id)))
    if view.refinery_id is not None and view.refinery_id != default_refinery:
        pairs.append(("oref", str(view.refinery_id)))
    if view.implant != "none":
        pairs.append(("orei", view.implant))
    if view.strategy != STRATEGY_MIN_COST:
        pairs.append(("ores", view.strategy))
    if view.excluded_families:
        joined = ",".join(str(skill_id) for skill_id in sorted(view.excluded_families))
        pairs.append(("orexf", joined))
    if view.include_rare:
        pairs.append(("orex", "1"))
    if view.ore_minerals != ORE_MINERALS_ORE:
        pairs.append(("orem", view.ore_minerals))
    return pairs


def ore_context_blob(view: OreView) -> str:
    """The pinned refining context as the plan's JSON blob (#503's
    write-through pinning): the OreView fields, only the non-defaults
    keyed (the absence-means-default rule — a plan refined at the
    default context stores `{}`, and a registry default changing
    later moves the plan honestly)."""
    blob: dict = {}
    if view.participant_id is not None:
        blob["participant_id"] = view.participant_id
    if view.refinery_id is not None:
        blob["refinery_id"] = view.refinery_id
    if view.implant != "none":
        blob["implant"] = view.implant
    if view.strategy != STRATEGY_MIN_COST:
        blob["strategy"] = view.strategy
    if view.excluded_families:
        blob["excluded_families"] = sorted(view.excluded_families)
    if view.include_rare:
        blob["include_rare"] = True
    return json.dumps(blob)


def pinned_ore_view(plan: BuildPlan) -> OreView:
    """The plan's pinned refining context (#503) as an OreView: the
    blob's fields validated under parse_ore_view's own rules (absence
    means default, stale values fall back, never a 500); a NULL blob
    reads the defaults — most-trained refiner, the registry's default
    refinery, min-cost, no exclusions. The composition COLUMN carries
    the mode; this carries the context the bill solves at."""
    view = OreView()
    if not plan.ore_context_json:
        return view
    try:
        blob = json.loads(plan.ore_context_json)
    except ValueError:
        return view
    if not isinstance(blob, dict):
        return view

    def pick(key: str, valid) -> str | None:
        raw = blob.get(key)
        return raw if raw in valid else None

    participant = blob.get("participant_id")
    refinery = blob.get("refinery_id")
    excluded = blob.get("excluded_families")
    return replace(
        view,
        participant_id=participant if isinstance(participant, int) else None,
        refinery_id=refinery if isinstance(refinery, int) else None,
        implant=pick("implant", ORE_IMPLANT_LABELS) or "none",
        strategy=pick("strategy", ORE_STRATEGY_LABELS) or STRATEGY_MIN_COST,
        excluded_families=frozenset(
            skill_id
            for skill_id in (excluded or ())
            if isinstance(skill_id, int)
        ),
        include_rare=blob.get("include_rare") is True,
    )


def _ore_href(plan_id: int, base_pairs, pairs) -> str:
    params = list(base_pairs) + list(pairs)
    return f"/plans/{plan_id}?{urlencode(params)}"


def _rare_allowed(ores: Sequence[OreType], view: OreView) -> list[OreType]:
    """The family-eligible ores less the rare low-market-volume class
    when the chip excludes it (the 2026-12-10 owner direction; the
    groups and the class's market-liquidity rationale are the curated
    Triff.tools set — app.refinery.RARE_ORE_GROUPS). One filter for
    both ore surfaces: the panel's bill AND the fifth basis's ore side
    compose from the same allowed list (one page URL, one truth)."""
    if view.include_rare:
        return list(ores)
    return rare_excluded(ores)


async def _ore_refine_context(
    db: AsyncSession, plan: BuildPlan, view: OreView
) -> dict:
    """The Ore SURFACES' shared refining context — everything the
    panel's bill and the fifth basis's ore side compose from (#260's
    roster pick, the registry refinery's curated rig and security,
    the panel's URL state): the chosen refiner over the FULL synced
    roster (participant-ids sharp, default the roster's MOST-TRAINED
    REPROCESSOR — the 2026-12-10 owner direction: the character with
    the skills and the implant refines — the first pinned participant
    when nobody trains; names from the live Character rows, never the
    pin snapshot's aged copies; a stale orep falls back to the default
    per the parse rule), their live skill levels, and the registry
    context — structure type, security class, and the rig off the
    picked refinery row (the NPC-station default: no rig, no security
    scaling, no hull terms)."""
    participants = json.loads(plan.participants_json)
    participant_ids = [row["character_id"] for row in participants]
    in_plan_ids = set(participant_ids)
    first_participant = participant_ids[0] if participant_ids else None
    roster = (
        await db.execute(
            select(Character.character_id, Character.name).order_by(Character.name)
        )
    ).all()
    roster_ids = {character_id for character_id, _name in roster}
    name_by_char = {character_id: name for character_id, name in roster}
    # The default refiner pick: the roster's most-trained reprocessor
    # (roster-wide levels read, the training page's own pattern), the
    # first pinned participant when nobody trains reprocessing at all.
    roster_levels: dict[int, dict[int, int]] = (
        (await active_skill_levels(db, sorted(roster_ids))) if roster_ids else {}
    )
    default_refiner_id = default_refiner(roster, roster_levels)
    if default_refiner_id is None:
        default_refiner_id = first_participant
    chosen_id = (
        view.participant_id
        if view.participant_id in roster_ids
        else default_refiner_id
    )
    levels: dict[int, int] = {}
    if chosen_id is not None:
        levels = roster_levels.get(chosen_id, {})
    refineries = await refinery_rows(db)
    # The refinery resolution (the 2026-12-10 owner direction):
    # `oref=0` pins the NPC-station branch EXPLICITLY; a picked id
    # reads its registry row; an absent or stale pick falls back to
    # the registry's DEFAULT REFINING FACILITY (the Structures page's
    # refining registration flag — default_refinery), the NPC-station
    # context when nothing is flagged (the prior default, unchanged
    # for an unflagged registry).
    refinery = None
    if view.refinery_id != ORE_STATION:
        if view.refinery_id is not None:
            refinery = next(
                (row for row in refineries if row.id == view.refinery_id), None
            )
        if refinery is None:
            refinery = await default_refinery(db)
    if refinery is None:
        structure_type, security, rig = *ORE_DEFAULT_REFINERY, "none"
    else:
        structure_type = refinery.structure_type
        security = refinery.security_class or "high"
        # The rig rides the pick — the registry row's curated fact.
        rig = refinery.refinery_rig or "none"
    return {
        "name_by_char": name_by_char,
        "participant_ids": participant_ids,
        "in_plan_ids": in_plan_ids,
        "default_refiner": default_refiner_id,
        # The default REFINERY id (or the station sentinel when none
        # is flagged) — the drop's default-id and the chip hrefs'
        # omission rule ride it.
        "default_refinery": refinery.id if refinery else ORE_STATION,
        "roster": roster,
        "roster_ids": roster_ids,
        "chosen_id": chosen_id,
        "levels": levels,
        "refineries": refineries,
        "refinery": refinery,
        "structure_type": structure_type,
        "security": security,
        "rig": rig,
    }


async def _ore_context_hub(db: AsyncSession, buy_hub: HubRow | None) -> HubRow | None:
    """#490: the ore surfaces — the Ore tab's bill and the fifth
    basis's candidates — read ONE market's ore books. Under an auto
    buy pin (or the auto default on an unpinned plan) the context
    resolves to the registry default region hub, the liquidity
    reference, so #188's calculator keeps working for auto plans; the
    panel's own hub line names the market it priced at, and pinning a
    buy market composes elsewhere as before. None when nothing
    enabled."""
    if buy_hub is None or buy_hub.kind != AUTO_KIND:
        return buy_hub
    _rows, chosen, default = await market_state(db, {}, auto_default=False)
    return chosen or default


async def ore_basis_candidates(
    db: AsyncSession,
    plan: BuildPlan,
    view: OreView,
    buy_hub: HubRow,
) -> list[OreCandidate]:
    """The fifth basis's ore side AT THE PLAN'S OWN ORE CONTEXT (the
    per-plan refiner context refinement, 2026-12-10): candidates built
    at exactly the refiner / registry refinery / implant / family-
    exclusion / rare-class state the Ore tab carries — one page URL,
    one context, the land-where-you-acted rule across panels. Empty
    when the mirror can't serve (the basis degrades to the plain walk,
    never a guess)."""
    context = await _ore_refine_context(db, plan, view)
    ores = await compressed_ore_catalog(db)
    if not ores:
        return []
    asks = await hub_ask_prices(
        db,
        buy_hub.region_id,
        [ore.type_id for ore in ores],
        location_id=buy_hub.location_id,
    )
    allowed = _rare_allowed(
        [
            ore
            for ore in ores
            if (ore.skill_id if ore.skill_id is not None else -1)
            not in view.excluded_families
        ],
        view,
    )
    return build_candidates(
        allowed,
        reprocessing=context["levels"].get(SKILL_REPROCESSING, 0),
        efficiency=context["levels"].get(SKILL_REPROCESSING_EFFICIENCY, 0),
        rig=context["rig"],
        implant=view.implant,
        security=context["security"],
        structure_type=context["structure_type"],
        skill_levels=context["levels"],
        unit_costs=asks,
    )


async def ore_panel_view(
    db: AsyncSession,
    plan: BuildPlan,
    materials: list[BuildPlanMaterial],
    view: OreView,
    base_pairs,
    consumed: Mapping[int, int] | None = None,
) -> dict | None:
    """The Ore panel's view model: the mineral gaps re-solved as a
    compressed-ore bill, grouped by ore family with the refiner's live
    skill levels, priced at the plan's buy hub with each ore's book
    volume (plentiful before efficient — a thin book reads beside its
    ask and now demotes in the solver's pick, the tracked depth
    floor), the refining skills' next training steps (the M13 pairing,
    training.refining_training_rows), the ore multibuy body, and the
    family chips' hrefs. The rare low-market-volume class chips in or
    out (the 2026-12-10 direction; bill rows carry the class tag). The
    refiner pool is the FULL synced roster, participants first (#260:
    an out-of-corp alt refines without ever entering the plan's
    scheduling). None when the plan has no mineral gap (the tab
    hides — the conditional-panels rule); the needs-only degrade
    dictionary when the mirror or the market cannot serve a bill (the
    degrade convention: facts go missing, the panel stays honest).

    `consumed` (#216 slice 4, the #563 fix) nets the installed jobs'
    share out of the gap basis — `required − consumed − available`,
    the same term every raw composition reads — so the ore bill
    solves for the REMAINING mineral need, never the share already
    sitting in running jobs. Every caller passes it (the Ore tab, the
    buy export's replacement mode, the combined bill's recomposition
    — the panel is the one source), and with everything consumed the
    panel reads None exactly as a no-gap plan does: nothing left to
    buy, the tab hides, the bill carries no ore lines."""
    gaps: dict[int, int] = {}
    consumed_map = consumed or {}
    for row in materials:
        if row.type_id in MINERAL_IDS:
            gap = (
                (row.required_qty or 0)
                - consumed_map.get(row.type_id, 0)
                - (row.available_qty or 0)
            )
            if gap > 0:
                gaps[row.type_id] = gap
    if not gaps:
        return None
    # The shared refining context (#260's roster, the registry
    # refinery's curated rig) — the same truth the fifth basis
    # composes from (ore_basis_candidates).
    context = await _ore_refine_context(db, plan, view)
    name_by_char = context["name_by_char"]
    participant_ids = context["participant_ids"]
    in_plan_ids = context["in_plan_ids"]
    default_refiner_id = context["default_refiner"]
    default_refinery_id = context["default_refinery"]
    roster = context["roster"]
    chosen_id = context["chosen_id"]
    levels = context["levels"]
    refineries = context["refineries"]
    refinery = context["refinery"]

    # The reprocessing table rides the SDE import — a deployment whose
    # mirror predates #188's M1 has no sde_invTypeMaterials yet, and
    # the panel degrades to the note rather than 500ing the plan page
    # (the forced re-import is the fix the note names).
    has_reprocessing_table = await db.run_sync(
        lambda sync_session: inspect(sync_session.get_bind()).has_table(
            "sde_invTypeMaterials"
        )
    )
    ores = (
        await compressed_ore_catalog(db) if has_reprocessing_table else []
    )
    mineral_names = await type_names(db, sorted(gaps))
    needs_rows = {
        type_id: {
            "name": mineral_names.get(type_id, f"#{type_id}"),
            "need": need,
        }
        for type_id, need in gaps.items()
    }

    def degrade(note: str) -> dict:
        return {
            "needs": [
                dict(
                    needs_rows[type_id],
                    produced=0,
                    surplus=0,
                    shortfall=needs_rows[type_id]["need"],
                )
                for type_id in sorted(needs_rows)
            ],
            "note": note,
            "families": [],
            "training": [],
            "bill": [],
            "unmet_names": [],
            "unmet_type_ids": [],
            # The composition reads raw while the panel degrades — the
            # honest floor (no bill to replace the minerals with).
            "export_replaces": False,
            "cost_total": None,
            "volume_total": None,
            "multibuy_text": "",
            "context": {
                "participant": name_by_char.get(chosen_id),
                "participant_in_plan": chosen_id in in_plan_ids,
                "rig": ORE_RIG_LABELS["none"],
                "implant": ORE_IMPLANT_LABELS[view.implant],
                "strategy": ORE_STRATEGY_LABELS[view.strategy],
                "ore_minerals": ORE_MINERALS_LABELS[view.ore_minerals],
                "rare": "Allowing" if view.include_rare else "Excluding",
                "refinery": None,
                "hub": None,
            },
            "participants": [],
            "refineries": [],
        }

    if not ores:
        return degrade(
            "The mirror carries no reprocessing table — an SDE re-import"
            " feeds this panel."
            if not has_reprocessing_table
            else "The mirror carries no ore catalog — an SDE re-import feeds this panel."
        )

    hub = await resolve_pinned_market(db, plan.market_json)
    buy_hub = await _resolve_buy_market(db, plan, hub)
    buy_hub = await _ore_context_hub(db, buy_hub)
    if buy_hub is None:
        return degrade(
            "No market resolves for this plan — an enabled hub prices the bill."
        )
    ore_ids = [ore.type_id for ore in ores]
    asks = await hub_ask_prices(
        db, buy_hub.region_id, ore_ids, location_id=buy_hub.location_id
    )
    book_volumes = await hub_ask_volumes(
        db, buy_hub.region_id, ore_ids, location_id=buy_hub.location_id
    )
    if not asks:
        return degrade(
            f"No compressed-ore sell orders at {hub_label(buy_hub)} — the"
            " bill needs a hub that lists ore."
        )

    structure_type = context["structure_type"]
    security = context["security"]
    rig = context["rig"]

    # Families: the catalog grouped by its skill ids (the dogma-790
    # mapping), named, leveled, and rated at the participant's live
    # level — the family table the owner's grouping requirement
    # centers (informational rows, the include checkbox the table's
    # native selection idiom — the sources list's self-applying
    # pattern).
    grouped: dict[int | None, list] = {}
    for ore in ores:
        grouped.setdefault(ore.skill_id, []).append(ore)
    family_names = await type_names(db, sorted(sid for sid in grouped if sid))
    families = []
    allowed_ores = []
    family_member_ids: dict[int, set[int]] = {}
    for skill_id in sorted(grouped, key=lambda sid: (sid is None, sid)):
        members = grouped[skill_id]
        label_key = skill_id if skill_id is not None else -1
        level = levels.get(skill_id, 0) if skill_id is not None else 0
        family_rate = refine_rate(
            reprocessing=levels.get(SKILL_REPROCESSING, 0),
            efficiency=levels.get(SKILL_REPROCESSING_EFFICIENCY, 0),
            ore_skill=level,
            rig=rig,
            implant=view.implant,
            security=security,
            structure_type=structure_type,
        )
        included = label_key not in view.excluded_families
        # The variant pins the RESOLVED context (a stale pick's chip
        # links self-heal onto the default; the resolved refinery — a
        # registry row's id or the explicit station sentinel — rides
        # `default_refinery`, so a default-context view carries no
        # oref at all).
        variant = OreView(
            participant_id=chosen_id,
            refinery_id=refinery.id if refinery else ORE_STATION,
            implant=view.implant,
            strategy=view.strategy,
            excluded_families=(
                view.excluded_families | {label_key}
                if included
                else view.excluded_families - {label_key}
            ),
            include_rare=view.include_rare,
            ore_minerals=view.ore_minerals,
        )
        families.append(
            {
                "skill_id": label_key,
                "name": (
                    family_names.get(skill_id, f"#{skill_id}")
                    if skill_id is not None
                    else "Unmapped family"
                ),
                "level": level,
                "member_count": len(members),
                "rate": family_rate,
                "included": included,
                "href": _ore_href(
                    plan.id,
                    base_pairs,
                    ore_view_pairs(
                        variant,
                        default_participant=default_refiner_id,
                        default_refinery=default_refinery_id,
                    ),
                ),
            }
        )
        family_member_ids[label_key] = {ore.type_id for ore in members}
        if included:
            allowed_ores.extend(members)

    candidates = build_candidates(
        _rare_allowed(allowed_ores, view),
        reprocessing=levels.get(SKILL_REPROCESSING, 0),
        efficiency=levels.get(SKILL_REPROCESSING_EFFICIENCY, 0),
        rig=rig,
        implant=view.implant,
        security=security,
        structure_type=structure_type,
        skill_levels=levels,
        unit_costs=asks,
        book_volumes=book_volumes,
    )
    solution = solve_ore_mix(gaps, candidates, view.strategy)
    unmet_names = ",".join(needs_rows[t]["name"] for t in solution.unmet) or None

    # The M13 pairing (the 2026-12-10 design call): the refining skills'
    # next steps beside the yield readout — every family's Processing
    # skill plus the two shared reprocessing skills, each at the chosen
    # refiner's live sheet and synced queue.
    training_rows = await refining_training_rows(
        db,
        character_id=chosen_id,
        levels=levels,
        family_skill_ids=sorted(sid for sid in grouped if sid is not None),
        rig=rig,
        implant=view.implant,
        security=security,
        structure_type=structure_type,
    )

    # The bill's rare-class tag (the 2026-12-10 chip): a row bought
    # from the class's groups reads its muted tag, so excluding the
    # class has a visible cost.
    rare_type_ids = {
        ore.type_id
        for ore in ores
        if ore.group_name in RARE_ORE_GROUPS
    }
    bill = []
    for row in solution.rows:
        line_cost = row.unit_cost * row.units if row.unit_cost is not None else None
        line_volume = (
            row.batch_volume * row.batches if row.batch_volume is not None else None
        )
        bill.append(
            {
                "name": row.name,
                "type_id": row.type_id,
                "units": row.units,
                "unit_price": asks.get(row.type_id),
                "line_cost": line_cost,
                "line_volume": line_volume,
                "book_units": book_volumes.get(row.type_id),
                "rare": row.type_id in rare_type_ids,
            }
        )
    # The family table's "in the bill" column: which families the
    # solved mix actually buys from — the aligned-to-skills decision
    # reads fact, not inference.
    for family in families:
        rows_from = [
            row
            for row in solution.rows
            if row.type_id in family_member_ids.get(family["skill_id"], set())
        ]
        family["bill_rows"] = len(rows_from)
        family["bill_units"] = sum(row.units for row in rows_from)
    needs = []
    for type_id in sorted(gaps):
        mineral = needs_rows[type_id]["name"]
        total = solution.totals.get(type_id)
        needs.append(
            {
                "name": mineral,
                "need": gaps[type_id],
                "produced": total.produced if total else 0,
                "surplus": total.surplus if total else 0,
                "shortfall": total.shortfall if total else gaps[type_id],
            }
        )
    return {
        "needs": needs,
        "note": None,
        "families": families,
        "training": training_rows,
        "bill": bill,
        "unmet_names": unmet_names,
        # The buy export's composition inputs: the full solve leaves no
        # guesswork downstream (the covered minerals drop, the bill's
        # ore rows join, the unmet minerals stay raw).
        "unmet_type_ids": solution.unmet,
        "export_replaces": view.ore_minerals == ORE_MINERALS_ORE,
        "cost_total": solution.cost_total,
        "volume_total": solution.volume_total,
        "multibuy_text": ore_multibuy_body(solution) if solution.rows else "",
        "context": {
            "participant": name_by_char.get(chosen_id),
            "participant_in_plan": chosen_id in in_plan_ids,
            "rig": ORE_RIG_LABELS[rig],
            "implant": ORE_IMPLANT_LABELS[view.implant],
            "strategy": ORE_STRATEGY_LABELS[view.strategy],
            "ore_minerals": ORE_MINERALS_LABELS[view.ore_minerals],
            "rare": "Allowing" if view.include_rare else "Excluding",
            "refinery": (
                f"{refinery.name} — "
                + STRUCTURE_TYPES.get(
                    refinery.structure_type, refinery.structure_type
                )
                if refinery
                else "NPC station (50% base)"
            ),
            "hub": hub_label(buy_hub),
        },
        # The drop-select chips' option lists (the facility-drop
        # machinery consumes these client-side). The refiner options
        # carry the roster order (participants first, #260), the
        # in-plan marker beside out-of-plan names, and the DEFAULT
        # pick — the most-trained reprocessor — as the drop's
        # default-id (picking them serializes no orep). The refinery
        # drop's default-id rides the SAME rule on the structure side:
        # the registry's flagged default refining facility, or the
        # station sentinel when none is flagged.
        "default_refiner": default_refiner_id,
        "default_refinery": default_refinery_id,
        "participants": [
            {
                "id": character_id,
                "name": name_by_char.get(character_id, f"#{character_id}"),
                "in_plan": character_id in in_plan_ids,
            }
            for character_id in participant_ids
            + [cid for cid, _name in roster if cid not in in_plan_ids]
        ],
        "refineries": [
            {
                "id": row.id,
                "label": (
                    f"{row.name} — "
                    + STRUCTURE_TYPES.get(row.structure_type, row.structure_type)
                    + f' ({row.security_class or "?"}sec'
                    + (
                        f", {ORE_RIG_LABELS[row.refinery_rig].split(' (')[0]}"
                        if row.refinery_rig in ORE_RIG_LABELS
                        and row.refinery_rig != "none"
                        else ""
                    )
                    + ")"
                ),
            }
            for row in refineries
        ],
    }


async def _plan_economics(
    db: AsyncSession,
    plan: BuildPlan,
    nodes: list[BuildPlanNode],
    materials: list[BuildPlanMaterial],
    basis: CostBasis | None = None,
    *,
    ore_view: OreView | None = None,
) -> tuple[ChainResult, ChainEconomics, HubRow, HubRow] | None:
    """The snapshot chain, its economics, and the resolved markets
    (sell hub, then buy hub — issue #189's split; equal when the plan
    pinned no separate buy side) — chip states authoritative in the
    walk; `basis` re-prices the buy side (a view state, never pinned
    at export). At the fifth basis, `ore_view` composes the ore side
    at the PLAN'S OWN Ore-panel context (refiner, refinery, implant,
    family exclusions — one page URL, one truth); None (the
    calculated page, the margins path) keeps the default refiner
    context in analysis.ore_path_unit_costs. None when no market
    resolves."""
    hub = await resolve_pinned_market(db, plan.market_json)
    if hub is None:
        return None
    buy_hub = await _resolve_buy_market(db, plan, hub)
    # #490: the ore BASIS under an auto buy pin degrades to the ask
    # walk — the calculated page's rule, so the two surfaces' basis
    # chips never disagree. (The Ore TAB stays: its own context
    # resolves the default region hub, _ore_context_hub.)
    if (
        basis is not None
        and basis.mode == BASIS_ORE
        and buy_hub is not None
        and buy_hub.kind == AUTO_KIND
    ):
        basis = CostBasis(mode=BASIS_ASK)
    acquisition = [row for row in materials if not row.is_purchase_line]
    chain = _snapshot_chain(plan, nodes)
    ore_candidates = (
        # #490: the ore candidates read one market's books — the
        # registry default region under an auto buy pin.
        await ore_basis_candidates(
            db, plan, ore_view, await _ore_context_hub(db, buy_hub)
        )
        if basis is not None and basis.mode == BASIS_ORE and ore_view is not None
        else None
    )
    economics = await economics_at_hub(
        db,
        chain,
        overlays=_load_overlays(plan.invention_json),
        on_hand={row.type_id: row.available_qty for row in acquisition},
        hub=hub,
        raw_demand_qty={row.type_id: row.required_qty for row in acquisition},
        sourcing={
            (node.type_id, node.phase): node.sourcing
            for node in nodes
            if node.sourcing in ("purchase", "move")
        },
        basis=basis,
        buy_hub=buy_hub,
        ore_candidates=ore_candidates,
        # #490: the enabled set the AUTO pin walks — an auto (or
        # unpinned, auto-default) plan re-walks every hub live, the
        # same engine the calculated page runs.
        hubs=[row for row in await hub_rows(db) if row.enabled],
    )
    if economics is None:
        return None
    return chain, economics, hub, buy_hub


async def plan_market_view(
    db: AsyncSession,
    plan: BuildPlan,
    nodes: list[BuildPlanNode],
    materials: list[BuildPlanMaterial],
    phase_names: dict[int, str],
    basis: CostBasis | None = None,
    *,
    ore_view: OreView | None = None,
) -> dict | None:
    """The rendered plan's Market panel: the snapshot chain walked at
    the pinned market with the chip states authoritative, raw gaps
    measured against the acquisition rows' materialized stock — buy
    sides priced at `basis` (the view control, never pinned; at the
    fifth basis, `ore_view` composes the ore side at the Ore tab's
    context). None when no market resolves."""
    computed = await _plan_economics(
        db, plan, nodes, materials, basis, ore_view=ore_view
    )
    if computed is None:
        return None
    chain, economics, hub, buy_hub = computed
    # The necessity walk's (type, phase) keys: dead nodes' verdict rows
    # drop (their decision is moot — a purchase supplies the consumer).
    needed = necessary_nodes(nodes)
    necessary_keys = {
        (node.type_id, node.phase) for node in nodes if node.id in needed
    }
    view = market_panel_view(
        chain, economics, phase_names, necessary_keys=necessary_keys
    )
    # The bulk-apply chip's honest gate (the owner's 2026-12-08 review
    # catch): the count of still-Build, non-target nodes whose verdict
    # says Buy — exactly what the action flips. Dead nodes never count
    # (flipping a dead node's marking changes nothing), and the
    # raw-gap rows' Buy chips are facts about the shortfall, never
    # flippable nodes, so a plan with zero buy-verdict builds renders
    # no dead button.
    buy_keys = {
        (verdict.type_id, verdict.phase)
        for verdict in economics.verdicts
        if verdict.verdict == "buy"
    }
    view["flippable_verdicts"] = sum(
        1
        for node in nodes
        if node.id in needed
        and (node.type_id, node.phase) in buy_keys
        and node.sourcing == "build"
        and not node.is_target
    )
    raw_names = {row.type_id: row.name for row in materials if not row.is_purchase_line}
    for row in view["raw_rows"]:
        row["name"] = raw_names.get(row["type_id"], row["name"])
    view["hub_label"] = hub_label(hub, sell=True)
    # The split readout (issue #189): the buy label rides the panel
    # only when the sides differ — equal markets render one line, the
    # pre-split shape.
    if buy_hub is not None and buy_hub.id != hub.id:
        view["buy_hub_label"] = hub_label(buy_hub)
    # The realized half (M16): actual install cost from the wallet's
    # fee entries through the live claims — the estimate's oracle. The
    # tile renders both until every claimed job's fees have landed.
    view["install_actuals"] = await plan_install_actuals(db, plan)
    return view


async def plan_verdict_purchases(
    db: AsyncSession,
    plan: BuildPlan,
    nodes: list[BuildPlanNode],
    materials: list[BuildPlanMaterial],
    basis: CostBasis | None = None,
) -> list[BuildPlanNode]:
    """The nodes a bulk 'apply buy verdicts' flips: still-build-marked
    nodes whose price verdict says Buy (building costs more at the
    plan's market, priced at the viewer's `basis` — the form carries
    the viewed state so the action flips what the viewer sees). The
    TARGET never flips (the owner's 2026-12-02 direction): its buy
    verdict is a cheaper-to-buy flag, and the plan is a build plan —
    the profit readout is build economics either way. Purchase
    markings always land — the fresh-gate lock only guards Build
    markings."""
    computed = await _plan_economics(db, plan, nodes, materials, basis)
    if computed is None:
        return []
    _chain, economics, _hub, _buy_hub = computed
    buy_keys = {
        (verdict.type_id, verdict.phase)
        for verdict in economics.verdicts
        if verdict.verdict == "buy"
    }
    needed = necessary_nodes(nodes)
    return [
        node
        for node in nodes
        if node.id in needed
        and (node.type_id, node.phase) in buy_keys
        and node.sourcing == "build"
        and not node.is_target
    ]


# --- Reads (DB-pure; pages never re-run the resolver) ----------------------------


async def plans_overview(db: AsyncSession) -> tuple[list[dict], list[dict]]:
    """The list page's two lists (#387 slice 5): the working rows and
    the archived ones — same shape, plans newest first with their
    snapshot counts (nodes, phases, acquisition types) and the
    progress-meter counts (delivered / needed build nodes — purchased
    and dead nodes excluded, the same necessity rule the completion
    check runs, so the meter never disagrees with a plan the tick
    already completed). Archived plans rest in their own list for the
    closed-by-default disclosure beneath the working one (owner
    directions 2026-12-15/16: archived is the ledger's retirement —
    the record remains, the working list stays clean, and the archived
    records render as an expanding panel, never a toggle away)."""
    query = select(BuildPlan).order_by(
        BuildPlan.created_at.desc(), BuildPlan.id.desc()
    )
    plans = (await db.execute(query)).scalars().all()
    nodes_by_plan: dict[int, list[BuildPlanNode]] = {}
    if plans:
        for node in (
            (
                await db.execute(
                    select(BuildPlanNode).where(
                        BuildPlanNode.plan_id.in_([plan.id for plan in plans])
                    )
                )
            )
            .scalars()
            .all()
        ):
            nodes_by_plan.setdefault(node.plan_id, []).append(node)
    material_counts: dict[int, int] = {
        plan_id: count
        for plan_id, count in (
            await db.execute(
                select(BuildPlanMaterial.plan_id, func.count()).group_by(
                    BuildPlanMaterial.plan_id
                )
            )
        ).all()
    }
    rows: list[dict] = []
    archived_rows: list[dict] = []
    # The ladder flag's rung names (#203), one batched merged read —
    # the SDE authoritative with the universe fallback, the type_names
    # rule.
    ladder_ids = sorted(
        {
            plan.ladder_blueprint_type_id
            for plan in plans
            if plan.ladder_blueprint_type_id is not None
        }
    )
    ladder_names = await type_names(db, ladder_ids) if ladder_ids else {}
    for plan in plans:
        nodes = nodes_by_plan.get(plan.id, [])
        needed = necessary_nodes(nodes)
        build = [
            node for node in nodes if node.id in needed and node.sourcing == "build"
        ]
        row = {
            "plan": plan,
            "nodes": len(nodes),
            "phases": len({node.phase for node in nodes}),
            "materials": material_counts.get(plan.id, 0),
            "build": len(build),
            "delivered": sum(1 for node in build if node.delivered_qty >= node.qty),
            "ladder_name": ladder_names.get(plan.ladder_blueprint_type_id or 0),
        }
        (archived_rows if plan.status == "archived" else rows).append(row)
    return rows, archived_rows


async def plan_read(
    db: AsyncSession, plan_id: int
) -> tuple[BuildPlan, list[BuildPlanNode], list[BuildPlanMaterial]] | None:
    """The detail page's rows: the plan, its nodes (phase, then name),
    and its acquisition lines."""
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return None
    nodes = (
        (
            await db.execute(
                select(BuildPlanNode)
                .where(BuildPlanNode.plan_id == plan_id)
                .order_by(BuildPlanNode.phase, BuildPlanNode.name)
            )
        )
        .scalars()
        .all()
    )
    materials = (
        (
            await db.execute(
                select(BuildPlanMaterial)
                .where(BuildPlanMaterial.plan_id == plan_id)
                .order_by(BuildPlanMaterial.name)
            )
        )
        .scalars()
        .all()
    )
    return plan, nodes, materials


def phase_views(nodes: list[BuildPlanNode], needed: set[int] | None = None) -> list[dict]:
    """The detail page's phase tree: one entry per phase holding nodes,
    the modal invGroups display name (the planner's rule — ties break to
    the larger requirement, then the name; groupless phases fall back to
    the largest node's own name), the marking-based build/purchased
    split and bulk-toggle direction, and the worst-child state rollup
    over the full stage-state ladder (least advanced wins) — over the
    phase's still-NEEDED build nodes only: purchased nodes track the
    pool instead of progress, and dead nodes (a purchase upstream
    supplies their consumer) carry no state — a phase with nothing left
    needed is dead outright and renders greyed in the tree and the
    chain strip. `needed` defaults to everything (the unmarked-plan
    case)."""
    if needed is None:
        needed = {node.id for node in nodes}
    by_phase: dict[int, list[BuildPlanNode]] = {}
    for node in nodes:
        by_phase.setdefault(node.phase, []).append(node)
    views = []
    for phase in sorted(by_phase):
        phase_nodes = sorted(by_phase[phase], key=lambda n: n.name)
        group_counts: dict[str, tuple[int, int, str]] = {}
        for node in phase_nodes:
            label = node.group_name or node.name
            count, qty, _name = group_counts.get(label, (0, 0, label))
            group_counts[label] = (count + 1, max(qty, node.qty), label)
        name = max(
            group_counts,
            key=lambda label: (group_counts[label][0], group_counts[label][1]),
        )
        if not any(node.group_name for node in phase_nodes):
            name = max(phase_nodes, key=lambda n: n.qty).name
        activity_ids = sorted({node.activity_id for node in phase_nodes})
        marked_build = [node for node in phase_nodes if node.sourcing == "build"]
        needed_build = [node for node in marked_build if node.id in needed]
        views.append(
            {
                "phase": phase,
                "nodes": phase_nodes,
                "name": name,
                "needed_count": sum(1 for node in phase_nodes if node.id in needed),
                "build_count": len(marked_build),
                "build_runs": sum(node.runs for node in needed_build),
                # #413: the acquired counts split — purchase at the
                # market vs move from the staged buffer (the header's
                # per-path read).
                "purchased_count": sum(
                    1 for node in phase_nodes if node.sourcing == "purchase"
                ),
                "moved_count": sum(
                    1 for node in phase_nodes if node.sourcing == "move"
                ),
                "all_purchased": not marked_build,
                "dead": not any(node.id in needed for node in phase_nodes),
                "state": (
                    min(
                        (node.state for node in needed_build),
                        key=lambda state: (
                            STAGE_ORDER.index(state) if state in STAGE_ORDER else 0
                        ),
                    )
                    if needed_build
                    else None
                ),
                "activity_ids": activity_ids,
            }
        )
    return views


def type_facility_routes(nodes: list[BuildPlanNode]) -> dict[int, set[str]]:
    """Per material type, the facility kinds its consuming necessary
    build nodes run at (issue #244's render-time routing): each
    necessary build-marked node's demands route to the node's activity
    — the walk `necessary_nodes` and the sourcing math already own, so
    purchase-marking amends the routing live (a purchased node's
    demands die with it; the purchase LINE's type routes through its
    consumers, which the same demand edges carry). A type consumed at
    both activities maps to both kinds — the both-facilities case."""
    needed = necessary_nodes(nodes)
    routes: dict[int, set[str]] = {}
    for node in nodes:
        if node.id not in needed or node.sourcing != "build":
            continue
        activity = SDE_ACTIVITY_KEYS.get(node.activity_id)
        if activity is None:
            continue
        for demand in json.loads(node.materials_json):
            routes.setdefault(demand["type_id"], set()).add(activity)
    return routes


def invention_input_routes(overlays) -> dict[int, set[str]]:
    """The invention-input types' routing (the live review's staging
    ask, 2026-12-18): the datacores, the pinned decryptor, and the
    T3 relic stage at the INVENTION home — where the source BPCs are
    copied and the attempts install from (the 'inv' claim kind,
    #236). Their demand is overlay-driven; no node ever routes them,
    so the raw-materials staging column read blank. The T2
    source-BPC type stays out (the copy layer owns its provisioning —
    the analysis walk's rule)."""
    routes: dict[int, set[str]] = {}
    for overlay in overlays:
        for type_id, _qty in overlay.expected_materials:
            routes.setdefault(type_id, set()).add("invention")
        if overlay.decryptor is not None:
            routes.setdefault(overlay.decryptor.type_id, set()).add("invention")
        if len(overlay.recipe.sources) > 1:  # T3: the relic per attempt
            routes.setdefault(overlay.source.source_type_id, set()).add(
                "invention"
            )
    return routes


async def unit_volumes(
    db: AsyncSession, type_ids: set[int]
) -> dict[int, float | None]:
    """The haul-planning volume map (owner direction 2026-12-14): type
    id → unit m³ read from the SDE mirror — the deliberate source for
    static type data. The ESI universe mirror only covers types the
    resolver has touched, which read as gaps against real bills (the
    2026-12-14 field find: Guidance Systems, Particle Accelerator
    Unit, and R.A.M.-Robotics all missing). Types absent from the SDE
    simply don't key the map — the consumer reads them as no volume
    (the no-fabricated-numbers rule: a missing volume renders a
    placeholder, never a zero)."""
    if not type_ids:
        return {}
    rows = await db.execute(
        text("SELECT typeID, volume FROM sde_invTypes WHERE typeID IN :ids")
        .bindparams(bindparam("ids", sorted(type_ids), expanding=True))
    )
    return {type_id: volume for type_id, volume in rows.all()}


def material_groups(
    materials: list[BuildPlanMaterial],
    routes: dict[int, set[str]] | None = None,
    structures: Mapping[str, str | None] | None = None,
    volumes: Mapping[int, float | None] | None = None,
    homes: Mapping[str, str | None] | None = None,
    consumed: Mapping[int, int] | None = None,
) -> list[tuple[str, list[dict]]]:
    """The acquisition table's grouping: rows by display label, largest
    requirement first within each group, each row carrying its meter
    class, gap, and — with `routes`/`structures` (issue #244) — the
    pinned facilities the type stages at, one per consuming kind, an
    unpinned kind reading nothing (the gaps-only default hides covered
    rows). `volumes` (unit_volumes) adds `m3` — the requirement's
    total volume, the haul-sizing number (owner direction 2026-12-14);
    a type without a mirror row reads None and renders a placeholder.
    `homes` (kind → claimed staging container label, the #212/#244
    claims) adds `stages_at` — the placement directive the owner
    directed 2026-12-14: each consuming facility kind with its
    structure AND its claimed container, or an explicit no-claim
    placeholder (the column must answer "where do I put it", never
    invent a container). `consumed` (#216 slice 4) is the type-keyed
    term the plan's installed jobs already consumed: the gap reads
    required − consumed − available (floored) so a mid-execution plan
    never shows its consumed inputs as a false missing, the meter and
    pct read the satisfied share (consumed + on hand — consumed share
    is progress, not stock), and the row carries the consumed
    quantity for its own readout beside the physical on_hand."""
    groups: dict[str, list[dict]] = {}
    consumed_map = consumed or {}
    for row in materials:
        label = raw_label(row.category_name, row.group_name, row.name)
        used = min(consumed_map.get(row.type_id, 0), row.required_qty)
        satisfied = row.available_qty + used
        if satisfied >= row.required_qty:
            meter = "full"
        elif satisfied * 2 >= row.required_qty:
            meter = "warn"
        else:
            meter = "low"
        at: tuple[str, ...] = ()
        stages: tuple[dict, ...] = ()
        if routes is not None and structures is not None:
            kinds = [
                kind
                for kind in HOME_KINDS
                if kind in routes.get(row.type_id, ())
                and structures.get(kind)
            ]
            at = tuple(structures[kind] for kind in kinds)
            stages = tuple(
                {
                    "kind": HOME_KIND_LABELS.get(kind, kind),
                    "structure": structures[kind],
                    "container": (homes or {}).get(kind),
                }
                for kind in kinds
            )
        unit = volumes.get(row.type_id) if volumes else None
        groups.setdefault(label, []).append(
            {
                "row": row,
                "on_hand": row.available_qty,
                # #216 slice 4: the consumed share — inputs installed
                # jobs already took. Satisfied (consumed + on hand)
                # drives the meter and the bar; on_hand stays physical
                # (what the counted sources actually hold) so the
                # readout names both halves.
                "consumed": used,
                # Un-clamped (#411): surplus stock reads as an honest
                # over-100% — provisioned beyond the need — never a
                # clamped full bar. The bar's width clamps at render;
                # the number stays true.
                "pct": (
                    int(100 * satisfied / row.required_qty)
                    if row.required_qty
                    else 0
                ),
                "meter": meter,
                "gap": max(0, row.required_qty - satisfied),
                "at": at,
                "stages_at": stages,
                "m3": row.required_qty * unit if unit is not None else None,
            }
        )
    return sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))


def gating_text(
    node: BuildPlanNode,
    lp_types: set[int],
    invention_types: set[int] | None = None,
    reactor_classes: Mapping[int, str] | None = None,
) -> str | None:
    """A node's gating reason as the static template text. `lp_types` is
    the render's precomputed lp_offer_types set (the LP-front flavor
    reads the synced offer catalog). `invention_types` is the plan's
    overlay blueprint set (#333 slice 2): a blueprint-missing node the
    chain invents reads the pending-invention story — the invention
    plan sizes the attempts — never the plain not-owned line (the
    calculated page's own phrasing, one vocabulary both sides).
    `reactor_classes` is #443's precomputed type_id → class map (the
    walk's own reactor_families read): a service-gated node names the
    unserviced class in its line — the defensive fallback covers a
    node the map misses (unclassifiable formulas never gate, so a miss
    is stale data, never a silent wrong class)."""
    if node.state_reason is None:
        return None
    if node.state_reason == "blueprint-missing":
        if invention_types and node.blueprint_type_id in invention_types:
            return (
                "BPCs pending invention — the invention plan sizes "
                "the attempts"
            )
        flavor = lp_gate_text(node.blueprint_type_id, lp_types)
        if flavor is not None:
            return flavor
    if node.state_reason == "waiting-upstream":
        return REASON_TEXT["waiting-upstream"].format(phase=node.phase - 1)
    if node.state_reason == "runs-short" and node.bpc_pool_runs is not None:
        return REASON_TEXT["runs-short"].format(
            pool=node.bpc_pool_runs, runs=node.bp_demand_runs or node.runs
        )
    if node.state_reason == "service-gated":
        family = (reactor_classes or {}).get(node.type_id)
        if family is not None:
            # `class` reads naturally in the template but is a Python
            # keyword — the mapping unpack names the slot.
            return REASON_TEXT["service-gated"].format(
                **{"class": family.removeprefix("reactor-")}
            )
        return "no reactor service at the pinned facility"
    return REASON_TEXT.get(node.state_reason, node.state_reason)


def pool_badge(plan: BuildPlan) -> str:
    """The read-only pool label: the snapshot's source set in badge form
    (the pool is structural — changing it goes through Re-run). An
    unpinned plan measures nothing (issue #225's default). A staged
    buffer rides the badge beside the counted set (#413) — the pool's
    honest shape."""
    counted_refs, buffer_refs = read_source_pin(plan.sources_json)
    if counted_refs is None and not buffer_refs:
        return "No sources"
    label = "No sources"
    if counted_refs is not None and counted_refs:
        if any(ref.startswith("hangar:") for ref in counted_refs):
            label = "Corp + personal"
        else:
            label = f"{len(counted_refs)} source{'s' if len(counted_refs) != 1 else ''}"
    if buffer_refs:
        buffer = f"{len(buffer_refs)} buffer{'s' if len(buffer_refs) != 1 else ''}"
        label = f"{label} · {buffer}" if label != "No sources" else buffer
    return label


def status_badge(plan: BuildPlan) -> str:
    """The plan-state badge's class (#387's vocabulary, #538's
    approved state): draft neutral (yellow), approved cyan (in
    motion — the plan is settled and its demand rides the pickup
    bill, but the clock has not started), active green outline, sales
    green FILL (the sell-down tracking — the money-forward state),
    finished purple (final tagging only), abandoned muted, archived
    grey (the quiet record state — neutral history)."""
    return {
        "draft": "plan-state",
        "approved": "plan-state approved",
        "active": "plan-state active",
        "sales": "plan-state sales",
        "finished": "plan-state finished",
        "abandoned": "missing",
        "archived": "plan-state archived",
    }.get(plan.status, "plan-state")


# --- Purchase marking + multibuy (M6 PR 8) ----------------------------------------


async def apply_sourcing_math(
    db: AsyncSession,
    nodes: list[BuildPlanNode],
    materials: list[BuildPlanMaterial],
    *,
    invention_demands: Mapping[int, int] | None = None,
) -> None:
    """Amend the acquisition table after a marking change, BY RECOMPUTE:
    every raw row's required_qty = the demands of the nodes the current
    markings still need (the necessary build-marked nodes' snapshotted
    demands — recomputable from materials_json, so the amend is
    lossless and un-marking is symmetric) plus the invention-input
    demands at their current basis (#411: the ceiling while the loop is
    open, the consumed attempts once closed — the caller passes
    invention_current_bill's result; None recomputes as none, for
    plans whose overlays carry no per-attempt facts), and one purchase
    line per still-needed purchase-marked node type carrying the
    needed occurrences' combined qty. Dead nodes — purchased-away
    suppliers — contribute nothing. Idempotent. Shared parents keep
    their full quantities in v1 (the M9 waves model owns re-derivation
    — never a local patch). The caller commits."""
    needed = necessary_nodes(nodes)
    demands: dict[int, int] = {}
    purchase_qty: dict[int, int] = {}
    sample: dict[int, BuildPlanNode] = {}
    move_qty: dict[int, int] = {}
    move_sample: dict[int, BuildPlanNode] = {}
    # #413's type-keyed moves: a raw terminator's or an invention
    # input's move-marked row is a FLAVOR on the ordinary acquisition
    # row, never a node's collapsed line — the walk distinguishes them
    # by the node set (a chain's terminators are never its buildables).
    node_types = {node.type_id for node in nodes}
    invention = invention_demands or {}
    for node in nodes:
        if node.id not in needed:
            continue  # dead: a purchase upstream supplies its consumer
        if node.sourcing == "purchase":
            purchase_qty[node.type_id] = purchase_qty.get(node.type_id, 0) + node.qty
            sample.setdefault(node.type_id, node)
            continue
        if node.sourcing == "move":
            # #413's move lines: the buffer satisfies them — never a
            # market purchase, never in the multibuy, the requirement
            # carried as its own acquisition flavor.
            move_qty[node.type_id] = move_qty.get(node.type_id, 0) + node.qty
            move_sample.setdefault(node.type_id, node)
            continue
        for demand in json.loads(node.materials_json):
            demands[demand["type_id"]] = (
                demands.get(demand["type_id"], 0) + demand["required_qty"]
            )
    known_types = {row.type_id for row in materials}
    for row in materials:
        if row.is_purchase_line:
            if row.type_id in purchase_qty:
                row.required_qty = purchase_qty[row.type_id]
            else:
                await db.delete(row)  # no needed occurrence remains
        elif row.acquire_via == MOVE_ACQUIRE:
            if row.type_id in move_qty:
                row.required_qty = move_qty[row.type_id]
            elif row.type_id in node_types:
                await db.delete(row)  # unmarked: back to the ordinary rows
            else:
                # #413's type-keyed move lines: a raw terminator or an
                # invention input marked Move — the flavor survives every
                # recompute (the rebill included), the requirement reading
                # the ordinary demands exactly as an unmarked row does.
                row.required_qty = (
                    demands.get(row.type_id, 0) + invention.get(row.type_id, 0)
                )
        else:
            row.required_qty = (
                demands.get(row.type_id, 0) + invention.get(row.type_id, 0)
            )
    for type_id, qty in purchase_qty.items():
        if type_id in known_types:
            continue
        node = sample[type_id]
        db.add(
            BuildPlanMaterial(
                plan_id=node.plan_id,
                type_id=type_id,
                name=node.name,
                category_name=None,
                group_name=node.group_name,
                is_purchase_line=True,
                required_qty=qty,
                acquire_via="Market",
                available_qty=0,
            )
        )
    for type_id, qty in move_qty.items():
        if type_id in known_types:
            continue
        node = move_sample[type_id]
        db.add(
            BuildPlanMaterial(
                plan_id=node.plan_id,
                type_id=type_id,
                name=node.name,
                category_name=None,
                group_name=node.group_name,
                is_purchase_line=False,
                required_qty=qty,
                acquire_via=MOVE_ACQUIRE,
                available_qty=0,
            )
        )


def multibuy_lines(
    materials: list[BuildPlanMaterial],
    consumed: Mapping[int, int] | None = None,
) -> list[tuple[str, int]]:
    """The multibuy export's rows: one (name, quantity) per acquisition
    line short against its marking-amended requirement — raw-material
    gaps plus purchase lines, move lines excluded (#413: nothing buys
    a move; the move list owns them) — name-sorted, ready to paste
    into the in-game multibuy window. `consumed` (#216 slice 4) nets
    the installed jobs' share out of both the filter and the
    quantity: what a job already consumed never re-enters the buy
    list."""
    consumed_map = consumed or {}
    return sorted(
        (
            row.name,
            row.required_qty
            - consumed_map.get(row.type_id, 0)
            - row.available_qty,
        )
        for row in materials
        if row.acquire_via != MOVE_ACQUIRE
        and row.required_qty
        > consumed_map.get(row.type_id, 0) + row.available_qty
    )


def multibuy_body(
    materials: list[BuildPlanMaterial],
    consumed: Mapping[int, int] | None = None,
) -> str:
    """The multibuy export as its paste body: one `Item Name<TAB>
    Quantity` line per row, no header or footer — the file the export
    route downloads and the shopping-list dialog shows."""
    return "".join(
        f"{name}\t{quantity}\n"
        for name, quantity in multibuy_lines(materials, consumed)
    )


def parse_invention_export(params) -> bool:
    """`inve` semantics (the datacore-export selection, the owner's
    2026-12-11 Ore-setup ask): `1` includes the invention overlay's
    input bill (datacores; T3 relics) in the buy export; absence or
    any other value keeps the recorded carve-out — invention inputs
    are their own acquisition decision, never mixed into the raw-
    materials list unchosen. The Invention tab's selection rides the
    page URL (the orem rule), and the export link's href carries it
    so the no-script fallback agrees with the dialog."""
    return str(params.get("inve", "") or "").strip() == "1"


def invention_inputs_body(rows) -> str:
    """The standalone invention-inputs export's paste body — the ⚗
    overlay's copy/paste contents, one `Item Name<TAB>Quantity` line
    per input net of measured stock, gaps only. #413's move-marked
    inputs drop (nothing buys a move — the buffer satisfies it); the
    ore-export rule holds: the overlay IS the export, never a file
    download."""
    return "".join(
        f"{row['name']}\t{row['gap']}\n"
        for row in rows
        if row["gap"] and not row.get("moved")
    )


def plan_multibuy_lines(
    materials: list[BuildPlanMaterial],
    ore_panel: Mapping | None,
    input_lines: Sequence[tuple[str, int]] = (),
    consumed: Mapping[int, int] | None = None,
) -> list[tuple[str, int]]:
    """The buy export's rows at the page's ore-minerals mode (the
    2026-12-10 owner direction — minerals or compressed ore listed,
    never both): raw mode reads multibuy_lines as ever; replacement
    mode drops every mineral the Ore tab's bill covers and joins the
    bill's ore rows in their place, composed at the page's own ore
    context. The UNMET minerals stay raw (the honest floor: no allowed
    ore yields them at this context — a family exclusion or a thin
    catalog never leaves a need silently unbought). `input_lines` —
    the invention overlay's inputs (datacores; T3 relics) as (name,
    net-of-stock) pairs — join only when the page's `inve` selection
    includes them (the 2026-12-11 Ore-setup ask; the carve-out's
    default composes nothing). `consumed` (#216 slice 4) nets the
    installed jobs' share out of the raw rows in either mode."""
    consumed_map = consumed or {}
    if not (ore_panel and ore_panel.get("export_replaces")):
        lines = multibuy_lines(materials, consumed_map)
    else:
        unmet = set(ore_panel.get("unmet_type_ids") or ())
        # #413: move lines never join the buy export in either mode —
        # nothing buys a move (the raw mode's multibuy_lines filter,
        # mirrored here where the replacement mode composes its own
        # list; the owner's plan-6 find, 2026-12-20).
        lines = [
            (
                row.name,
                row.required_qty
                - consumed_map.get(row.type_id, 0)
                - row.available_qty,
            )
            for row in materials
            if row.acquire_via != MOVE_ACQUIRE
            and row.required_qty
            > consumed_map.get(row.type_id, 0) + row.available_qty
            and not (row.type_id in MINERAL_IDS and row.type_id not in unmet)
        ]
        lines.extend(
            (row["name"], row["units"]) for row in ore_panel.get("bill", [])
        )
    lines.extend(input_lines)
    return sorted(lines)


def plan_multibuy_body(
    materials: list[BuildPlanMaterial],
    ore_panel: Mapping | None = None,
    input_lines: Sequence[tuple[str, int]] = (),
    consumed: Mapping[int, int] | None = None,
) -> str:
    """The buy export as its paste body — plan_multibuy_lines joined:
    the dialog the ↗ shows and the /multibuy download the no-script
    path serves carry the same composition."""
    return "".join(
        f"{name}\t{quantity}\n"
        for name, quantity in plan_multibuy_lines(
            materials, ore_panel, input_lines, consumed
        )
    )


def stock_gap_meters(
    nodes: list[BuildPlanNode],
    materials: list[BuildPlanMaterial],
    node_consumed: Mapping[int, Mapping[int, int]] | None = None,
) -> dict[int, int]:
    """The stock-gap gating meter's fill percentage per node: its input
    demands' coverage under materialized availability (node and material
    types together — delivered intermediates sit in the pool, so an
    arrived input stops gating its consumer). `node_consumed` (#216
    slice 4) adds the consumed term per demand: the share installed
    jobs already took is progress (satisfied outright), the stock
    covers only the remaining need — so a partially-delivered node
    that re-gates reads its pending share's honest coverage, never a
    meter that ignores the work already done."""
    available = {node.type_id: node.available_qty for node in nodes}
    available.update({row.type_id: row.available_qty for row in materials})
    shares = node_consumed or {}
    meters: dict[int, int] = {}
    for node in nodes:
        if node.state_reason != "stock-gap":
            continue
        demands = json.loads(node.materials_json)
        required = sum(demand["required_qty"] for demand in demands)
        if not required:
            continue
        node_shares = shares.get(node.id) or {}
        covered = 0
        for demand in demands:
            need = demand["required_qty"]
            used = min(node_shares.get(demand["type_id"], 0), need)
            covered += min(
                used + min(available.get(demand["type_id"], 0), need - used),
                need,
            )
        meters[node.id] = int(100 * covered / required)
    return meters


# --- LP acquisition (M6 PR 9: the currency front, on M15's synced data) -----------


@dataclass(frozen=True)
class LPOffer:
    """One loyalty-store offer variant as the surfaces render it: what
    a purchase buys (BPCs per offer) and what it costs (LP + ISK + item
    requirements, as (type_id, name, quantity) triples). Built from the
    synced fuzzwork lpstore tables (M15) — a store change is no longer
    a code edit. Runs per LP BPC stays pinned at 1 (the dataset lacks
    run counts), so `needed BPCs` reads the target node's run count."""

    corporation_id: int
    blueprint_type_id: int
    label: str
    lp_cost: int
    isk_cost: int
    items: tuple[tuple[int, str, int], ...]
    bpcs_per_offer: int


# The blueprint-missing gating flavor for LP-sourced blueprints, beside
# REASON_TEXT: the state machine's reason stays "blueprint-missing" (the
# chip lock and the fresh gate are unchanged) — this is the display
# story, that the blocker is a currency the plan must earn rather than
# a contract-market purchase.
LP_GATE_TEXT = "BPCs — LP front"


async def lp_offer_types(db: AsyncSession, type_ids: list[int]) -> set[int]:
    """Which of these blueprint types the synced offer catalog carries —
    the LP-front existence check the gating flavor and the
    contract-backfill exclusion share. Routes precompute it once per
    render so the sync helpers stay pure."""
    wanted = set(type_ids)
    if not wanted:
        return set()
    return set(
        (
            await db.execute(select(LpOffer.type_id).where(LpOffer.type_id.in_(wanted)))
        ).scalars()
    )


async def lp_offers_for(db: AsyncSession, blueprint_type_id: int) -> list[LPOffer]:
    """The synced offer variants for one blueprint type (M6's curated
    pin's replacement): the dataset's quantity is BPCs per offer (the
    label derives from it), and the requirements join as the item
    triples with SDE-authoritative names."""
    rows = (
        (
            await db.execute(
                select(LpOffer)
                .where(LpOffer.type_id == blueprint_type_id)
                .order_by(LpOffer.corporation_id, LpOffer.offer_id)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return []
    requirements = (
        (
            await db.execute(
                select(LpOfferRequirement).where(
                    tuple_(
                        LpOfferRequirement.corporation_id,
                        LpOfferRequirement.offer_id,
                    ).in_(
                        [
                            (row.corporation_id, row.offer_id)
                            for row in rows
                        ]
                    )
                )
            )
        )
        .scalars()
        .all()
    )
    names = await type_names(db, [row.type_id for row in requirements])
    # The offer join keys by the STORE PAIR — the offer id alone is
    # shared across stores (#358's live audit), so a bare-id join
    # would cross stores.
    by_offer: dict[tuple[int, int], list[LpOfferRequirement]] = {}
    for row in requirements:
        by_offer.setdefault((row.corporation_id, row.offer_id), []).append(row)
    return [
        LPOffer(
            corporation_id=row.corporation_id,
            blueprint_type_id=row.type_id,
            label="Single" if row.quantity == 1 else f"{row.quantity}-pack",
            lp_cost=row.lp_cost,
            isk_cost=row.isk_cost,
            items=tuple(
                (
                    req.type_id,
                    names.get(req.type_id, str(req.type_id)),
                    req.quantity,
                )
                for req in by_offer.get(
                    (row.corporation_id, row.offer_id), []
                )
            ),
            bpcs_per_offer=row.quantity,
        )
        for row in rows
    ]


def lp_gate_text(blueprint_type_id: int, lp_types: set[int]) -> str | None:
    """The gating flavor when the blueprint type has synced LP offers —
    an LP-sourced blueprint is currency-gated, not contract-gated, so
    'blueprint not owned' would point at the wrong acquisition path.
    `lp_types` is the render's precomputed lp_offer_types set."""
    return LP_GATE_TEXT if blueprint_type_id in lp_types else None


def best_lp_offer(offers: list[LPOffer], needed_bpcs: int) -> LPOffer:
    """The variant shown as the path: least total LP for the needed
    count (purchases rounded up per variant), ties to lower ISK, then
    fewer item requirements, then label. A display pin, not an
    optimization — variant selection stays the owner's decision (the
    decryptor-choice analog); only the best row renders."""

    def cost(offer: LPOffer) -> tuple[int, int, int, str]:
        purchases = -(-needed_bpcs // offer.bpcs_per_offer)
        return (
            purchases * offer.lp_cost,
            purchases * offer.isk_cost,
            len(offer.items),
            offer.label,
        )

    return min(offers, key=cost)


async def lp_acquisition(
    db: AsyncSession,
    blueprint_type_id: int,
    participant_ids: list[int],
    needed_bpcs: int,
) -> dict | None:
    """The LP acquisition table's view (the fresh planner page and the
    plan detail share it): one row per OFFER corporation, carrying the
    pooled participants' balance with its per-character breakdown, the
    best variant as the path, and the shortfall against it; lead time
    is "—" in v1 (the earn rate is gameplay, not synced data). A store
    nobody has earned at still renders, at zero — the shortfall from
    nothing is the acquisition front's story. The CURATED corporation
    balance (M16) joins the pool where one exists — a
    "Corporation (curated)" breakdown entry, the same shortfall math
    (corp LP has no ESI route, esi-issues#1350; the /corp/lp surface
    owns the entry and the distribution workflow). Wrong-currency rows
    (corporations the participants hold loyalty at without an offer)
    stay HIDDEN in v1 — an owner review call (2026-11-25): LP does not
    convert between corporations, and a no-offer row with a zero
    balance is noise, not wealth; they return when real balances exist
    to show. None when the blueprint has no synced offers — the
    section stays hidden. DB-pure: live character_loyalty plus the
    universe name cache."""
    offers = await lp_offers_for(db, blueprint_type_id)
    if not offers:
        return None

    balances: dict[int, int] = {}
    breakdown: dict[int, list[tuple[str, int]]] = {}
    if participant_ids:
        names = {
            character.character_id: character.name
            for character in (
                await db.execute(
                    select(Character).where(Character.character_id.in_(participant_ids))
                )
            ).scalars()
        }
        for row in (
            await db.execute(
                select(CharacterLoyalty)
                .where(CharacterLoyalty.character_id.in_(participant_ids))
                .order_by(CharacterLoyalty.points.desc())
            )
        ).scalars():
            balances[row.corporation_id] = (
                balances.get(row.corporation_id, 0) + row.points
            )
            breakdown.setdefault(row.corporation_id, []).append(
                (names.get(row.character_id, str(row.character_id)), row.points)
            )
    # The curated corporation balances join the same pool (M16).
    for row in (
        await db.execute(
            select(CorpLoyalty).where(
                CorpLoyalty.corporation_id.in_(
                    {offer.corporation_id for offer in offers}
                )
            )
        )
    ).scalars():
        balances[row.corporation_id] = (
            balances.get(row.corporation_id, 0) + row.balance
        )
        breakdown.setdefault(row.corporation_id, []).append(
            ("Corporation (curated)", row.balance)
        )
    offer_corps = {offer.corporation_id for offer in offers}
    corp_names: dict[int, str] = {}
    if offer_corps:
        corp_names = dict(
            (
                await db.execute(
                    select(
                        UniverseCorporation.corporation_id,
                        UniverseCorporation.name,
                    ).where(UniverseCorporation.corporation_id.in_(offer_corps))
                )
            ).all()
        )

    rows = []
    for corporation_id in sorted(offer_corps):
        at_store = [offer for offer in offers if offer.corporation_id == corporation_id]
        offer = best_lp_offer(at_store, needed_bpcs)
        purchases = -(-needed_bpcs // offer.bpcs_per_offer)
        lp_total = purchases * offer.lp_cost
        rows.append(
            {
                "corporation_id": corporation_id,
                "name": corp_names.get(corporation_id, str(corporation_id)),
                "balance": balances.get(corporation_id, 0),
                "breakdown": breakdown.get(corporation_id, []),
                "offer": offer,
                "purchases": purchases,
                "lp_total": lp_total,
                "isk_total": purchases * offer.isk_cost,
                "short": max(0, lp_total - balances.get(corporation_id, 0)),
            }
        )
    return {"needed": needed_bpcs, "rows": rows}


async def roster_eligibility(
    db: AsyncSession, character_ids: list[int]
) -> dict[int, dict] | None:
    """The roster's assignment-eligibility view: per character, how many
    of the active plans' nodes they hold the skill gates for (the
    nodes' snapshotted skills_json tested against current active skill
    levels) plus the plans they participate in (id, name, and target
    type for the card's commodity icon). SCOPED to each plan's pinned
    participants (owner review 2026-11-25): the pool is resolved at
    export, so a non-participant cannot be assigned regardless of
    skills — their cards render the not-in-a-pool line instead, and
    only plans they were pinned into count toward their N and M. Only
    participants key the result (absent = not in any active plan's
    pool); None when no active plans exist. DB-pure; no schema change
    (M6 PR 9)."""
    plans = (
        (await db.execute(select(BuildPlan).where(BuildPlan.status == "active")))
        .scalars()
        .all()
    )
    if not plans:
        return None
    wanted = set(character_ids)
    levels = await active_skill_levels(db, character_ids)
    views: dict[int, dict] = {}

    def holds(character_id: int, skills: list[dict]) -> bool:
        sheet = levels.get(character_id, {})
        return all(sheet.get(skill["skill_id"], 0) >= skill["level"] for skill in skills)

    for plan in plans:
        participants = {
            row["character_id"] for row in json.loads(plan.participants_json)
        } & wanted
        if not participants:
            continue
        nodes = (
            (
                await db.execute(
                    select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
                )
            )
            .scalars()
            .all()
        )
        reqs = [json.loads(node.skills_json) for node in nodes]
        entry = {
            "id": plan.id,
            "name": plan.name,
            "target_type_id": plan.target_type_id,
        }
        for character_id in participants:
            view = views.setdefault(character_id, {"holds": 0, "total": 0, "plans": []})
            view["plans"].append(entry)
            view["holds"] += sum(1 for skills in reqs if holds(character_id, skills))
            view["total"] += len(reqs)
    return views


# --- Contract backfill (the M6-deferred fallback, on M15's synced data) ----------


@dataclass(frozen=True)
class ContractPeek:
    """One missing blueprint type's contract-market availability: the
    exact-contents matches — every line the wanted type; a contract
    that merely bundles the blueprint among other items never matches —
    split BPC/BPO, the lowest BPC-match price, and the regions the
    matches list in (display metadata, never a filter). Same-type
    multiples in one contract DO match (the implementation-time call):
    a pack of identical BPCs is still exactly the wanted item."""

    type_id: int
    bpc_contracts: int
    bpo_contracts: int
    lowest_price: float | None
    regions: tuple[str, ...]


async def contract_backfill(db: AsyncSession, blueprint_type_ids: list[int]) -> dict:
    """The contract-backfill view for a set of missing blueprint types
    (the M6-deferred acquisition fallback, now reading M15's synced
    contracts): per type the exact-contents matches with their lowest
    BPC price and listing regions, plus whether the contracts family
    has ever synced — an unscanned market makes no availability claim.
    LP-sourced types stay out: the LP front is their recorded
    acquisition path, and the contract fallback must not override that
    flavor. DB-pure: contracts, contract_items, universe region names."""
    lp_types = await lp_offer_types(db, blueprint_type_ids)
    wanted = sorted(set(blueprint_type_ids) - lp_types)
    wanted_set = set(wanted)
    synced = (
        await db.get(
            DataSync, (KIND_PUBLIC_CONTRACTS, PUBLIC_OWNER_TYPE, PUBLIC_OWNER_ID)
        )
        is not None
    )
    peeks: dict[int, ContractPeek] = {}
    if wanted and synced:
        # Every consulted type keys an entry (zero when unmatched), so
        # templates distinguish "no matches" from "not scanned".
        peeks = {type_id: ContractPeek(type_id, 0, 0, None, ()) for type_id in wanted}
        # Candidates: any included line of a wanted type...
        candidate_ids = set(
            (
                await db.execute(
                    select(ContractItem.contract_id).where(
                        ContractItem.type_id.in_(wanted),
                        ContractItem.is_included,
                    )
                )
            ).scalars()
        )
        if candidate_ids:
            # ...exact only when EVERY line is one wanted included type
            # (a pack mixing two types is a bundle, not a match).
            lines = (
                await db.execute(
                    select(
                        ContractItem.contract_id,
                        ContractItem.type_id,
                        ContractItem.is_blueprint_copy,
                        ContractItem.is_included,
                    ).where(ContractItem.contract_id.in_(candidate_ids))
                )
            ).all()
            uniform: dict[int, int] = {}
            all_bpc: dict[int, bool] = {}
            for contract_id, type_id, is_bpc, is_included in lines:
                current = uniform.get(contract_id, -1)
                if current == 0:
                    continue  # already a bundle
                if not is_included or type_id not in wanted_set:
                    uniform[contract_id] = 0  # bundle or exchange line
                    continue
                if current != -1 and current != type_id:
                    uniform[contract_id] = 0  # mixed pack of two types
                    continue
                uniform[contract_id] = type_id
                all_bpc[contract_id] = all_bpc.get(contract_id, True) and is_bpc
            exact_ids = {
                contract_id for contract_id, type_id in uniform.items() if type_id != 0
            }
            if exact_ids:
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
                                UniverseRegion.region_id,
                                UniverseRegion.name,
                            ).where(
                                UniverseRegion.region_id.in_(
                                    {row.region_id for row in contracts}
                                )
                            )
                        )
                    ).all()
                )
                by_type: dict[int, list] = {}
                for row in contracts:
                    by_type.setdefault(uniform[row.contract_id], []).append(row)
                for type_id, rows in by_type.items():
                    bpc_rows = [row for row in rows if all_bpc[row.contract_id]]
                    peeks[type_id] = ContractPeek(
                        type_id=type_id,
                        bpc_contracts=len(bpc_rows),
                        bpo_contracts=len(rows) - len(bpc_rows),
                        lowest_price=(
                            min(row.price for row in bpc_rows) if bpc_rows else None
                        ),
                        regions=tuple(
                            sorted(
                                {
                                    region_names.get(
                                        row.region_id, f"region {row.region_id}"
                                    )
                                    for row in rows
                                }
                            )
                        ),
                    )
    matched = sum(
        1 for peek in peeks.values() if peek.bpc_contracts or peek.bpo_contracts
    )
    return {
        "synced": synced,
        "peeks": peeks,
        # The types actually consulted (missing, non-LP, and against a
        # scanned market — peeks keys exactly those): the "M of N with
        # matches" denominator. An unscanned market consults nothing.
        "consulted": len(peeks),
        "matched": matched,
    }


# --- Job correlation (M6 PR 6: the pure matcher + build_plan_jobs writes) --------

# ESI industry-job activity ids → the SDE recipe activity ids plan
# nodes carry. ESI reports reaction jobs under 9 (the ramActivities
# label) while the SDE dump files reaction recipes under 11 — this is
# the reconcile map the matcher joins across, verified against live
# corp jobs on the dev deployment 2026-11-25. Any other activity
# (copying, research, invention) matches nothing: build-plan nodes
# only ever carry 1 or 11.
ACTIVITY_RECONCILE: dict[int, int] = {1: 1, 9: 11, 11: 11}

# The job statuses that can carry a claim. cancelled/reverted are
# terminal failures; delivered still counts (delivery is the point).
CLAIMABLE_STATUSES = frozenset({"active", "paused", "ready", "delivered"})


@dataclass(frozen=True)
class PlanNodeRef:
    """One build_plan_nodes row as the matcher sees it: the identity
    keys plus the pinned facility's resolved sighting location — None
    when the structure is hand-entered (no location) or no facility is
    registered for the activity, in which case jobs at any location
    match (loosely — the documented failure mode)."""

    node_id: int
    phase: int
    blueprint_type_id: int
    activity_id: int
    facility_location_id: int | None


@dataclass(frozen=True)
class PlanRef:
    """One non-terminal plan as the matcher sees it. ``status`` rides
    for the jobs view (the all-plans walk): the matcher's own set
    never holds terminal plans, but their nodes still explain jobs —
    a completed effort's delivered work reads 'built by <plan>', never
    'No plan builds this'."""

    plan_id: int
    created_at: datetime
    nodes: tuple[PlanNodeRef, ...]
    status: str = ""


@dataclass(frozen=True)
class JobClaim:
    """One job→node claim: the industry_jobs key plus the plan node it
    belongs to (the build_plan_jobs row's shape)."""

    plan_id: int
    node_id: int
    owner_type: str
    owner_id: int
    job_id: int


@dataclass(frozen=True)
class AttributionNode:
    """One node as the durable attribution sees it: the identity keys
    the signal matches (blueprint + activity), phase-ordered for the
    first-match walk within the attributed plan."""

    node_id: int
    phase: int
    activity_id: int
    blueprint_type_id: int


@dataclass(frozen=True)
class AttributionPlan:
    """One plan of ANY status as the durable attribution sees it: the
    claimed home containers, the active window the job must fall in,
    and the nodes the signal walks for the claiming line. The
    owned_containers snapshot outlives the claim (claims hold while
    draft/active only), so terminal plans still attribute."""

    plan_id: int
    corporation_id: int
    created_at: datetime
    completed_at: datetime | None
    homes: frozenset[int]
    nodes: tuple[AttributionNode, ...]


def correlate_jobs(plans: list[PlanRef], jobs: list[IndustryJob]) -> list[JobClaim]:
    """The heuristic matcher (PURE): which synced industry jobs belong
    to which plan nodes. The jobs endpoint carries no plan reference,
    so a job claims a node when its blueprint type and its ESI activity
    (reconciled to the SDE id) equal the node's, it started at or after
    the plan was exported (pre-export installs belong to a previous
    effort), and — only when the node's pinned facility resolved to a
    sighting location — it runs at that location. One claim per job
    GLOBALLY: plans walk oldest-first and nodes phase-ascending (build
    order), so a job matching several nodes lands on the oldest plan's
    earliest phase. False positives are accepted by design; the escape
    hatch is #561's PINNED claim (the jobs view's Link chip) — a manual
    claim the rewrite preserves and this matcher never re-decides, so
    the human's call outranks the heuristic for as long as the pin
    stands."""
    candidates = {
        blueprint_id: [] for blueprint_id in (job.blueprint_type_id for job in jobs)
    }
    for job in jobs:
        if job.status in CLAIMABLE_STATUSES and job.start_date is not None:
            candidates[job.blueprint_type_id].append(job)

    claims: list[JobClaim] = []
    claimed: set[tuple[str, int, int]] = set()
    for plan in sorted(plans, key=lambda p: (p.created_at, p.plan_id)):
        for node in sorted(plan.nodes, key=lambda n: (n.phase, n.node_id)):
            for job in candidates.get(node.blueprint_type_id, ()):
                key = (job.owner_type, job.owner_id, job.job_id)
                if key in claimed:
                    continue
                if ACTIVITY_RECONCILE.get(job.activity_id) != node.activity_id:
                    continue
                if job.start_date < plan.created_at:
                    continue
                if (
                    node.facility_location_id is not None
                    and job.station_id != node.facility_location_id
                ):
                    continue
                claimed.add(key)
                claims.append(
                    JobClaim(
                        plan_id=plan.plan_id,
                        node_id=node.node_id,
                        owner_type=job.owner_type,
                        owner_id=job.owner_id,
                        job_id=job.job_id,
                    )
                )
    return claims


@dataclass(frozen=True)
class JobCandidate:
    """One plan whose node matches a job's blueprint and reconciled
    activity — the what-could-this-belong-to read across simultaneous
    plans — with the GATE that kept the claim from landing there:
    "claim" (this is where it landed), "claimed" (the one-claim rule
    gave it to another plan — the walk's oldest-first order), "date"
    (the job predates the plan's export — pre-export installs belong
    to a previous effort), "location" (the job runs elsewhere than
    the node's pinned facility), or "terminal" (the plan is completed
    — sales/finished/archived — its claims dropped at completion by
    the walk's own rule; a delivered job matching it reads as that
    effort's work, never an unclaimed miss). Empty gate: every check
    passes on a non-terminal plan yet no claim exists — the invariant
    flag, rendered as a loud note."""

    plan_id: int
    node_id: int
    exported_at: datetime
    gate: str
    status: str = ""


@dataclass(frozen=True)
class PlanConsumed:
    """The consumed term's derived read (#216 slice 4, the approved
    shape — job-driven consumption accounting, floored by #559's
    installed-wave obligation): the per-node input shares (the
    stock-gap gating meter's input) and the type aggregate (every
    material-level surface's gap term). Render-time only — never
    persisted, never touching the #325 obligation grid (redeal.py's
    stability rule holds by construction)."""

    node_demands: dict[int, dict[int, int]]
    by_type: dict[int, int]


def node_consumed_demands(
    nodes: Sequence[BuildPlanNode],
    jobs_by_node: Mapping[int, Sequence[IndustryJob]],
    *,
    frontier_runs: Mapping[tuple[int, int], int] | None = None,
) -> dict[int, dict[int, int]]:
    """The consumed term's per-node half (#216 slice 4): each claimed
    job's share of its node's input bill, runs-proportional — the
    job's runs against the node's, exact at integer boundaries (the
    bill is runs-linear by construction; consumed mirrors the plan's
    own ME-adjusted bill, internal consistency over external
    exactness). Claimed runs cap at the node's: an over-installed
    node never consumes more than it requires. Only CLAIMABLE_STATUSES
    jobs count — the same statuses the claims carry — so a cancelled
    job drops its claim on the next correlation pass and its
    consumption drops with it: under the no-return assumption (owner
    direction 2026-12-25) its materials genuinely re-enter the
    missing set, because the plan must re-acquire them to redo the
    work. Verified in-game (owner, 2026-12-25): a cancelled job does
    not return its materials — consumed at job start, the fact the
    claim-status behavior models exactly.

    `frontier_runs` (#559, the installed-wave floor) lifts a node's
    consumed runs to the wave model's obligation through the frontier
    wave — keyed (type_id, phase), the schedule's own unit, already
    net of the cancelled carve-out. `max` against the claims' share,
    so claims beyond the frontier (an early-started future wave)
    keep their consumption; the lift is claims-INDEPENDENT: a node
    whose wave installed around it consumes even when the matcher
    never claimed its jobs (the pre-export install, the aged-out
    sync window). PURE."""
    consumed: dict[int, dict[int, int]] = {}
    for node in nodes:
        jobs = [
            job
            for job in jobs_by_node.get(node.id, ())
            if job.status in CLAIMABLE_STATUSES
        ]
        claimed = min(sum(job.runs for job in jobs), node.runs) if jobs else 0
        if node.runs > 0 and frontier_runs is not None:
            floor = min(frontier_runs.get((node.type_id, node.phase), 0), node.runs)
            claimed = max(claimed, floor)
        if claimed <= 0:
            continue
        try:
            demands = json.loads(node.materials_json)
        except (TypeError, ValueError):
            continue
        node_share: dict[int, int] = {}
        for demand in demands:
            type_id = demand.get("type_id")
            required = demand.get("required_qty")
            if not isinstance(type_id, int) or not isinstance(required, int):
                continue
            share = required * claimed // node.runs
            if share:
                node_share[type_id] = node_share.get(type_id, 0) + share
        if node_share:
            consumed[node.id] = node_share
    return consumed


def cancelled_node_runs(
    nodes: Sequence[BuildPlanNode],
    jobs: Sequence[IndustryJob],
    plan_created_at: datetime,
) -> dict[tuple[int, int], int]:
    """The cancelled runs per node key (#559's carve-out, holding #216's
    cancel-return rule against the installed-wave floor): a cancelled
    job's materials genuinely re-enter the missing set — the plan must
    re-acquire them to redo the work — so its runs subtract from the
    floor before the floor lifts any consumption. The match mirrors
    the claims walk's gates minus the claimable-status filter: a
    cancelled job reads against the build nodes sharing its blueprint
    type (first match phase-ascending, the matcher's own order) when
    its reconciled activity equals the node's and it started at or
    after the plan's export (pre-export cancels belong to a previous
    effort). Deliberately NO facility-location gate: the matcher's
    strictness exists to prevent false CLAIMS, while a false
    subtraction only keeps a line tracked — the carve-out errs toward
    tracking, never toward hiding a redo's materials. Cancellation is
    terminal in ESI, so a job that reads cancelled stays cancelled —
    the subtraction is stable across passes. PURE."""
    by_blueprint: dict[int, list[BuildPlanNode]] = {}
    for node in nodes:
        if node.sourcing == "build":
            by_blueprint.setdefault(node.blueprint_type_id, []).append(node)
    if not by_blueprint:
        return {}
    runs: dict[tuple[int, int], int] = {}
    for job in jobs:
        if job.status != "cancelled" or job.start_date is None:
            continue
        if job.start_date < plan_created_at:
            continue
        candidates = sorted(
            by_blueprint.get(job.blueprint_type_id, ()),
            key=lambda node: (node.phase, node.id),
        )
        for node in candidates:
            if ACTIVITY_RECONCILE.get(job.activity_id) != node.activity_id:
                continue
            key = (node.type_id, node.phase)
            runs[key] = runs.get(key, 0) + (job.runs or 0)
            break
    return runs


def consumed_by_type(
    node_consumed: Mapping[int, Mapping[int, int]],
) -> dict[int, int]:
    """The consumed term aggregated by type id — the shape every
    material-level surface reads (the acquisition table's gap, the
    multibuy, the buy-gaps map). A type several nodes need
    contributes every node's share, mirroring the material rows' own
    aggregate bill. PURE."""
    by_type: dict[int, int] = {}
    for shares in node_consumed.values():
        for type_id, qty in shares.items():
            by_type[type_id] = by_type.get(type_id, 0) + qty
    return by_type


async def plan_consumed(db: AsyncSession, plan_id: int) -> PlanConsumed:
    """Derive a plan's consumed term from its live claims (#216
    slice 4) — the correlation pass's own record, rewritten per tick,
    so this read is as fresh as the last tick. The installed job IS
    the consumption fact; no schema change rides it. The claims join
    guarantees the job rows exist unless the sync window dropped
    them — a dropped job reads unclaimed and its consumption drops
    with it (the honest degraded answer, never a stale carryover).

    #559's installed-wave floor rides the same read for ACTIVE plans
    with identified jobs: the claims are the wrong sole basis for
    "this work already consumed its inputs" (a pre-export install
    never claims; a delivered job ages out of the sync window), so
    the wave model's obligation through the frontier wave — the
    highest wave the credited jobs reach — lifts the term (the
    owner's 2026-12-28 direction: all materials required up to and
    including the current jobs read delivered, no longer tracked).
    The cancelled carve-out holds #216's cancel-return rule beneath
    it. Drafts and post-build plans keep the claims-only term — the
    floor is the ACTIVE plan's execution read, and the sticky rule
    keeps a deactivated plan's tracking honest."""
    plan = await db.get(BuildPlan, plan_id)
    claims = (
        (
            await db.execute(
                select(BuildPlanJob).where(BuildPlanJob.plan_id == plan_id)
            )
        )
        .scalars()
        .all()
    )
    if not claims:
        return PlanConsumed({}, {})
    nodes = (
        (
            await db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan_id)
            )
        )
        .scalars()
        .all()
    )
    jobs = {
        (job.owner_type, job.owner_id, job.job_id): job
        for job in (
            await db.execute(
                select(IndustryJob).where(
                    or_(
                        and_(
                            IndustryJob.owner_type == claim.owner_type,
                            IndustryJob.owner_id == claim.owner_id,
                            IndustryJob.job_id == claim.job_id,
                        )
                        for claim in claims
                    )
                )
            )
        ).scalars()
    }
    nodes_by_id = {node.id: node for node in nodes}
    jobs_by_node: dict[int, list[IndustryJob]] = {}
    jobs_by_key: dict[tuple[int, int], list[IndustryJob]] = {}
    for claim in claims:
        job = jobs.get((claim.owner_type, claim.owner_id, claim.job_id))
        node = nodes_by_id.get(claim.node_id)
        if job is None or node is None:
            continue
        jobs_by_node.setdefault(claim.node_id, []).append(job)
        jobs_by_key.setdefault((node.type_id, node.phase), []).append(job)
    frontier_runs: dict[tuple[int, int], int] = {}
    if plan is not None and plan.status == "active":
        # The cycle break (wave_views' crediting walk reads this
        # module's day_label family), the bpo_ladder pattern: the
        # floor's derivation is local to the one read that composes
        # it. The schedule rides the scheduler's generation cache —
        # one derivation per tick per plan, shared with the renders.
        from .wave_views import frontier_consumed_runs

        schedule = await schedule_plan(db, plan=plan)
        frontier_runs = frontier_consumed_runs(schedule, jobs_by_key)
        if frontier_runs:
            blueprint_types = sorted(
                {
                    node.blueprint_type_id
                    for node in nodes
                    if node.sourcing == "build"
                }
            )
            cancelled_jobs = (
                (
                    await db.execute(
                        select(IndustryJob).where(
                            IndustryJob.status == "cancelled",
                            IndustryJob.blueprint_type_id.in_(blueprint_types),
                        )
                    )
                )
                .scalars()
                .all()
            )
            if cancelled_jobs:
                carved = cancelled_node_runs(nodes, cancelled_jobs, plan.created_at)
                if carved:
                    frontier_runs = {
                        key: max(0, runs - carved.get(key, 0))
                        for key, runs in frontier_runs.items()
                    }
    node_demands = node_consumed_demands(
        nodes, jobs_by_node, frontier_runs=frontier_runs
    )
    return PlanConsumed(node_demands, consumed_by_type(node_demands))


@dataclass(frozen=True)
class JobSyncRow:
    """One synced job's correlation read (the jobs-across-plans view,
    owner direction 2026-12-25 — the plan-9 R.A.M. investigation's
    follow-on): the claim when one exists, and every matching
    candidate plan with its gate. The claim is read from the stored
    claims, never re-walked — the view reports the walk's state."""

    owner_type: str
    owner_id: int
    job_id: int
    claim: JobClaim | None
    candidates: tuple[JobCandidate, ...]


def job_sync_rows(
    plans: list[PlanRef],
    jobs: list[IndustryJob],
    claims: dict[tuple[str, int, int], JobClaim],
) -> list[JobSyncRow]:
    """The pure correlation read (the correlate_jobs twin that reports
    instead of deciding): per claimable job, its stored claim and the
    candidate plans whose nodes match its blueprint and reconciled
    activity, each carrying the gate that kept the claim from landing
    there. ALL plans walk — terminal plans gate "terminal" (a
    completed effort's delivered work reads as its own); the claim is
    read from the stored claims, never re-walked. Candidates sort
    oldest-plan-first (the walk's own order, so the claiming plan
    reads first). PURE — the caller joins names."""
    # Nodes indexed by (blueprint, activity) over every plan, kept in
    # the walk's order (plan created_at, phase). Terminal plans join
    # the index too — the snapshot outlives the claim, so a completed
    # effort's work reads as its own, never as unclaimed stock.
    index: dict[tuple[int, int], list[tuple[PlanRef, PlanNodeRef]]] = {}
    for plan in sorted(plans, key=lambda p: (p.created_at, p.plan_id)):
        for node in sorted(plan.nodes, key=lambda n: (n.phase, n.node_id)):
            index.setdefault(
                (node.blueprint_type_id, node.activity_id), []
            ).append((plan, node))
    rows: list[JobSyncRow] = []
    for job in jobs:
        if job.status not in CLAIMABLE_STATUSES:
            continue
        claim = claims.get((job.owner_type, job.owner_id, job.job_id))
        candidates: list[JobCandidate] = []
        for plan, node in index.get(
            (job.blueprint_type_id, ACTIVITY_RECONCILE.get(job.activity_id, -1)), ()
        ):
            terminal = plan.status not in ("", *WORKING_STATUSES)
            if claim is not None and (
                claim.plan_id == plan.plan_id and claim.node_id == node.node_id
            ):
                gate = "claim"
            elif terminal:
                gate = "terminal"
            elif (
                job.start_date is not None and job.start_date < plan.created_at
            ):
                gate = "date"
            elif (
                node.facility_location_id is not None
                and job.station_id != node.facility_location_id
            ):
                gate = "location"
            elif claim is not None:
                gate = "claimed"
            else:
                gate = ""
            candidates.append(
                JobCandidate(
                    plan_id=plan.plan_id,
                    node_id=node.node_id,
                    exported_at=plan.created_at,
                    gate=gate,
                    status=plan.status,
                )
            )
        rows.append(
            JobSyncRow(
                owner_type=job.owner_type,
                owner_id=job.owner_id,
                job_id=job.job_id,
                claim=claim,
                candidates=tuple(candidates),
            )
        )
    return rows


def attribute_delivered_jobs(
    plans: list[AttributionPlan], jobs: list[IndustryJob]
) -> dict[int, tuple[int, int, int]]:
    """The durable output-location attribution (owner direction
    2026-12-23, the live plan-7 case): job_id → (plan_id, node_id,
    corporation_id) for every job whose output_location_id joins a
    plan's claimed home container — the job's OWN synced fact, never a
    container sighting. The heuristic walk gave two overlapping plans
    of one target type to the oldest plan (one-claim, no saturation —
    plan 7's four Hammerhead jobs landed on plan 3, ~1.02M of its
    install fees captured into the wrong ledger); the output location
    names the container each plan claimed, and the plan's snapshot
    outlives the claim, so terminal plans attribute too.

    The plan filter: the job must fall in the plan's active window —
    started at or after export (pre-export installs belong to a
    previous effort, the walk's own rule) and, when the plan
    completed, before its completion (a job started after cannot be
    its build). Several plans passing (a container re-claimed by a
    later plan): the oldest wins — the walk's own precedence. Within
    the plan, the node matches blueprint + activity, phase-ascending.
    Jobs without an output location, delivering into an unclaimed
    container, or starting before every claiming plan's export key
    nothing — the heuristic walk owns them."""
    by_container: dict[int, list[AttributionPlan]] = {}
    for plan in plans:
        for home in plan.homes:
            by_container.setdefault(home, []).append(plan)
    attribution: dict[int, tuple[int, int, int]] = {}
    for job in jobs:
        if job.output_location_id is None or job.start_date is None:
            continue
        passing = [
            plan
            for plan in by_container.get(job.output_location_id, ())
            if plan.created_at <= job.start_date
            and (plan.completed_at is None or job.start_date <= plan.completed_at)
        ]
        if not passing:
            continue
        plan = min(passing, key=lambda p: (p.created_at, p.plan_id))
        node = next(
            (
                node
                for node in plan.nodes
                if node.blueprint_type_id == job.blueprint_type_id
                and ACTIVITY_RECONCILE.get(job.activity_id) == node.activity_id
            ),
            None,
        )
        if node is not None:
            attribution[job.job_id] = (plan.plan_id, node.node_id, plan.corporation_id)
    return attribution


async def delivered_job_attribution(
    db: AsyncSession,
) -> dict[int, tuple[int, int, int]]:
    """The capture pass's durable signal, computed over every plan
    (any status — the snapshot outlives the claim) and every synced
    job carrying an output location."""
    plan_rows = (
        await db.execute(
            select(
                BuildPlan.id,
                BuildPlan.corporation_id,
                BuildPlan.created_at,
                BuildPlan.completed_at,
                BuildPlan.owned_containers_json,
            )
        )
    ).all()
    node_rows = (
        await db.execute(
            select(
                BuildPlanNode.plan_id,
                BuildPlanNode.id,
                BuildPlanNode.phase,
                BuildPlanNode.activity_id,
                BuildPlanNode.blueprint_type_id,
            ).order_by(BuildPlanNode.plan_id, BuildPlanNode.phase, BuildPlanNode.id)
        )
    ).all()
    jobs = (
        (
            await db.execute(
                select(IndustryJob).where(IndustryJob.output_location_id.is_not(None))
            )
        )
        .scalars()
        .all()
    )
    nodes_by_plan: dict[int, list[AttributionNode]] = {}
    for row in node_rows:
        nodes_by_plan.setdefault(row.plan_id, []).append(
            AttributionNode(
                node_id=row.id,
                phase=row.phase,
                activity_id=row.activity_id,
                blueprint_type_id=row.blueprint_type_id,
            )
        )
    plans = [
        AttributionPlan(
            plan_id=row.id,
            corporation_id=row.corporation_id,
            created_at=row.created_at,
            completed_at=row.completed_at,
            homes=(
                frozenset(
                    int(value)
                    for value in json.loads(row.owned_containers_json).values()
                )
                if row.owned_containers_json
                else frozenset()
            ),
            nodes=tuple(nodes_by_plan.get(row.id, ())),
        )
        for row in plan_rows
    ]
    return attribute_delivered_jobs(plans, jobs)


# The claims rewrite is serialized process-wide (the _sync_lock
# pattern): the tick's pass and a request-path refresh must never
# interleave their delete/insert cycles against the same unique key.
_claims_lock = asyncio.Lock()


async def refresh_job_claims(db: AsyncSession) -> list[JobClaim]:
    """One global correlation pass: load every non-terminal plan's
    nodes (their pinned facilities resolved to sighting locations) and
    every synced industry job, run the pure matcher, and write the
    DELTA against the stored claims (#329's diff rewrite — the old
    wholesale delete+reinsert churned the WAL every 5 minutes
    regardless of change). The pass is global so the one-claim rule
    holds across concurrent plans. The refresh tick (M6 PR 7) owns the
    cadence; nothing here mutates plans or nodes. #561's PINNED claims
    ride through untouched: the rewrite preserves them and the
    matcher's fresh claims drop their jobs, so a manual link is
    authoritative for as long as it stands (abandonment clears a
    plan's claims outright, pins included). The caller commits.

    #394's fee capture rides the pass (its last step): every fee entry
    that joins a fresh claim lands as the plan's durable expense
    record WHILE the claim exists — the association then outlives the
    claims' own departure at completion, which this same pass
    performs. The durable output-location attribution
    (delivered_job_attribution, owner direction 2026-12-23) rides
    with it: the job's own delivery fact outranks the claim walk and
    re-attributes what the walk mis-attributed. Delta-only writes; a
    quiet tick costs one SELECT."""
    async with _claims_lock:
        claims = await _rewrite_job_claims(db)
        attribution = await delivered_job_attribution(db)
        await capture_plan_fees(db, attribution)
        return claims


async def activate_claimed_drafts(db: AsyncSession) -> list[int]:
    """The jobs sync's activation half (the plan-12 find, 2026-12-26):
    never-activated DRAFT-FAMILY plans (draft or approved, #538) whose
    claims exist flip to active the moment the observation lands —
    refresh_plan's step-6 rule pulled forward onto the observation
    clock (#338's jobs sync), so a fresh install correlates and
    activates in seconds instead of a full materialization tick later
    (the observed lag: a job installed at :37, synced at :41, claimed
    and activated at :43 — with the Jobs view's invariant note loud in
    the :41–:43 window, reading as a matcher miss when it was only the
    pipeline's own cadence). The sticky rule holds exactly
    (refresh_plan's own): only never-activated plans flip — the
    owner's manual activation or deactivation is never overridden. The
    materialized surfaces (meters, delivery counts, lifecycle) catch
    up on the refresh tick's own cadence; the caller commits and
    invalidates each activated plan's schedule."""
    rows = (
        await db.execute(
            select(BuildPlan.id)
            .join(BuildPlanJob, BuildPlanJob.plan_id == BuildPlan.id)
            .where(
                BuildPlan.status.in_(("draft", "approved")),
                BuildPlan.activated_at.is_(None),
            )
            .distinct()
        )
    ).all()
    activated: list[int] = []
    for (plan_id,) in rows:
        plan = await db.get(BuildPlan, plan_id)
        if (
            plan is None
            or plan.status not in ("draft", "approved")
            or plan.activated_at is not None
        ):
            continue  # raced another writer — the sticky rule re-reads
        plan.status = "active"
        plan.activated_at = utc_now()
        activated.append(plan_id)
    return activated


async def _plan_refs(
    db: AsyncSession, statuses: tuple[str, ...] | None = WORKING_STATUSES
) -> list[PlanRef]:
    """The plans as the matcher sees them: the nodes with their pinned
    facilities resolved to sighting locations. Shared by the claim
    rewrite (the non-terminal default — the matcher's own set) and the
    jobs-across-plans view (``statuses=None`` walks EVERY plan: the
    snapshot outlives the claim, so a completed effort's delivered
    work reads 'built by <plan>', never 'No plan builds this'). One
    build, two readers, never a divergent matcher shape."""
    query = select(BuildPlan).order_by(BuildPlan.created_at, BuildPlan.id)
    if statuses is not None:
        query = query.where(BuildPlan.status.in_(statuses))
    plans = (await db.execute(query)).scalars().all()
    nodes: list[BuildPlanNode] = []
    if plans:
        nodes = (
            (
                await db.execute(
                    select(BuildPlanNode)
                    .where(BuildPlanNode.plan_id.in_([plan.id for plan in plans]))
                    .order_by(BuildPlanNode.phase, BuildPlanNode.id)
                )
            )
            .scalars()
            .all()
        )

    # The pinned facilities' structure ids → sighting locations. A
    # structure without one (hand-entered, or since deleted) leaves its
    # nodes matching loosely.
    facilities_by_plan = {plan.id: json.loads(plan.facilities_json) for plan in plans}
    structure_ids = {
        pin["structure_id"]
        for pins in facilities_by_plan.values()
        for pin in pins.values()
        if pin
    }
    locations: dict[int, int | None] = {}
    if structure_ids:
        locations = dict(
            (
                await db.execute(
                    select(Structure.id, Structure.location_id).where(
                        Structure.id.in_(structure_ids)
                    )
                )
            ).all()
        )

    nodes_by_plan: dict[int, list[BuildPlanNode]] = {}
    for node in nodes:
        nodes_by_plan.setdefault(node.plan_id, []).append(node)
    refs = []
    for plan in plans:
        pins = facilities_by_plan[plan.id]
        plan_nodes = []
        for node in nodes_by_plan.get(plan.id, []):
            pin = pins.get(SDE_ACTIVITY_KEYS.get(node.activity_id, ""))
            plan_nodes.append(
                PlanNodeRef(
                    node_id=node.id,
                    phase=node.phase,
                    blueprint_type_id=node.blueprint_type_id,
                    activity_id=node.activity_id,
                    facility_location_id=(
                        locations.get(pin["structure_id"]) if pin else None
                    ),
                )
            )
        refs.append(
            PlanRef(
                plan_id=plan.id,
                created_at=plan.created_at,
                nodes=tuple(plan_nodes),
                status=plan.status,
            )
        )
    return refs


async def _rewrite_job_claims(db: AsyncSession) -> list[JobClaim]:
    refs = await _plan_refs(db)

    jobs = (await db.execute(select(IndustryJob))).scalars().all()
    claims = correlate_jobs(refs, jobs)

    # The diff rewrite (#329): the wholesale DELETE-all + reinsert ran
    # every 5 minutes regardless of change — WAL churn the render path
    # shares. Only the DELTA writes: claims that appeared insert, rows
    # no longer claimed delete, the unchanged majority stays put. The
    # global lock keeps the read-compare-write atomic against the
    # request-path refresh.
    existing = {
        (row.plan_id, row.node_id, row.owner_type, row.owner_id, row.job_id): row
        for row in (
            await db.execute(select(BuildPlanJob))
        ).scalars()
    }
    # The pins (#561, the ledger-style manual link): the human's
    # claims survive the rewrite, and the matcher never re-decides a
    # pinned job — its fresh claims for those keys drop BEFORE the
    # diff, so the pin is authoritative wherever the two disagree.
    # Abandonment clears a plan's claims outright (pins included — a
    # retired effort releases its work); a pin whose job left the sync
    # window stays (the durable record, inert while the join reads
    # nothing).
    pinned_rows = [row for row in existing.values() if row.pinned]
    pinned_job_keys = {
        (row.owner_type, row.owner_id, row.job_id) for row in pinned_rows
    }
    if pinned_job_keys:
        claims = [
            claim
            for claim in claims
            if (claim.owner_type, claim.owner_id, claim.job_id) not in pinned_job_keys
        ]
    fresh = {
        (claim.plan_id, claim.node_id, claim.owner_type, claim.owner_id, claim.job_id)
        for claim in claims
    }
    for key, row in existing.items():
        if key not in fresh and not row.pinned:
            await db.delete(row)
    # The deletes land BEFORE the inserts (the one-claim rule can MOVE
    # a job between plans in one pass — the old row must be gone
    # before the new one satisfies the unique key).
    await db.flush()
    for claim in claims:
        key = (
            claim.plan_id,
            claim.node_id,
            claim.owner_type,
            claim.owner_id,
            claim.job_id,
        )
        if key not in existing:
            db.add(
                BuildPlanJob(
                    plan_id=claim.plan_id,
                    node_id=claim.node_id,
                    owner_type=claim.owner_type,
                    owner_id=claim.owner_id,
                    job_id=claim.job_id,
                )
            )
    # The effective claims the surfaces read: the matcher's fresh set
    # plus the pins (the pass's return value feeds the activation
    # reads and the tests — a pinned claim is a claim).
    return [
        *claims,
        *(
            JobClaim(
                plan_id=row.plan_id,
                node_id=row.node_id,
                owner_type=row.owner_type,
                owner_id=row.owner_id,
                job_id=row.job_id,
            )
            for row in pinned_rows
        ),
    ]


# --- Progress refresh (M6 PR 7: the materialization tick + state machine) --------


def _pin_sources(
    sources: list[str] | None, buffer_sources: list[str] | None
) -> str | None:
    """sources_json's writer (#413): the counted refs and the buffer
    refs in one pin. A plan with no staged buffer keeps the legacy
    plain-list shape (old plans and buffer-less pins stay one form); a
    staged buffer upgrades the pin to the dict shape."""
    if sources is None and not buffer_sources:
        return None
    if not buffer_sources:
        return json.dumps(sources)
    return json.dumps({"counted": sources, "buffer": list(buffer_sources)})


def read_source_pin(pin: str | None) -> tuple[list[str] | None, list[str]]:
    """sources_json's reader (#413): (counted refs — None = unpinned,
    the measure-nothing default; buffer refs — never None). Accepts the
    legacy plain-list shape (counted only, pre-#413 exports) and the
    dict shape."""
    if not pin:
        return None, []
    data = json.loads(pin)
    if isinstance(data, list):
        return data, []
    return data.get("counted"), data.get("buffer") or []


async def _plan_counted_sources(
    db: AsyncSession, plan: BuildPlan, sources: list[MaterialSource]
) -> list[MaterialSource]:
    """The sources the plan's measurement counts: the pinned selection
    (sources_json) — or NOTHING when unpinned (issue #225's
    default-measure-nothing, superseding M6's source-from-all: a plan
    with no source selection reads the full requirement as the gap).
    An office ref subsumes its divisions (never double-count). The
    pinned buffer refs never enter here (#413: hints, not counts)."""
    counted_refs, _buffer_refs = read_source_pin(plan.sources_json)
    if counted_refs is None:
        return []
    return select_material_sources(sources, counted_refs)


async def _plan_buffer_sources(
    plan: BuildPlan, sources: list[MaterialSource]
) -> list[MaterialSource]:
    """The plan's pinned BUFFERS (#413): measured for the where-to-find
    hints, never counted — the staged stock the owner moves into a
    counted source (the home container) when ready. An office ref
    subsumes its divisions exactly as the counted selection does."""
    _counted_refs, buffer_refs = read_source_pin(plan.sources_json)
    if not buffer_refs:
        return []
    return select_material_sources(sources, buffer_refs)


async def _plan_measured_sources(
    db: AsyncSession,
    plan: BuildPlan,
    nodes: list[BuildPlanNode],
    materials: list[BuildPlanMaterial],
) -> list[MaterialSource]:
    """The live source buckets over the plan's measured types (nodes'
    outputs and the materials' inputs) — the shared read the counted
    and buffer views both measure from."""
    participant_ids = [row["character_id"] for row in json.loads(plan.participants_json)]
    measured = list({node.type_id for node in nodes} | {row.type_id for row in materials})
    return await material_source_stock(
        db,
        measured,
        corporation_id=plan.corporation_id,
        participant_ids=participant_ids,
    )


async def _labeled_source_views(
    db: AsyncSession, plan: BuildPlan, selected: list[MaterialSource]
) -> list[dict]:
    """The selected sources, LABELED with full-depth paths, each
    carrying its per-type on-hand quantities — the shape the
    where-from surfaces render. Labels mirror the planner's Material
    sources section: offices and containers by location (a container
    by its synced custom name), personal hangars by participant ·
    location."""
    location_ids = {source.location_id for source in selected if source.location_id}
    location_names: dict[int, str | None] = {}
    if location_ids:
        location_names = dict(
            (
                await db.execute(
                    select(UniverseLocation.location_id, UniverseLocation.name).where(
                        UniverseLocation.location_id.in_(location_ids)
                    )
                )
            ).all()
        )
    container_type_ids = {
        source.container_type_id for source in selected if source.container_type_id
    }
    container_names = (
        await type_names(db, list(container_type_ids)) if container_type_ids else {}
    )
    container_item_ids = {
        source.container_item_id for source in selected if source.container_item_id
    }
    custom_names: dict[int, str] = {}
    if container_item_ids:
        custom_names = dict(
            (
                await db.execute(
                    select(AssetName.item_id, AssetName.name).where(
                        AssetName.item_id.in_(container_item_ids)
                    )
                )
            ).all()
        )
    participant_names = {
        row["character_id"]: row["name"] for row in json.loads(plan.participants_json)
    }
    division_names = await hangar_division_names(db, plan.corporation_id)
    # Full-depth paths for the container sources (structure · division ·
    # container chain) — one resolver walk, keyed by ref.
    corp_id = plan.corporation_id or 0
    container_paths = await location_paths(
        db,
        [
            LocationSpec(
                key=source.ref,
                location_id=source.container_item_id or 0,
                location_flag=None,
                owner_type="corporation",
                owner_id=corp_id,
            )
            for source in selected
            if source.kind == "container" and source.container_item_id
        ],
    )
    views: list[dict] = []
    for source in selected:
        location = location_names.get(source.location_id) or str(source.location_id)
        if source.kind == "office":
            label = location
            path = location
        elif source.kind == "division":
            name = division_names.get(source.division or 0)
            label = (
                f"Div {source.division} ({name}) · {location}"
                if name
                else f"Div {source.division} · {location}"
            )
            segment = (
                f"Div {source.division} ({name})" if name else f"Div {source.division}"
            )
            path = f"{location} · {segment}"
        elif source.kind == "container":
            custom = custom_names.get(source.container_item_id)
            if custom:
                label = f"{custom} · {location}"
            else:
                type_name = container_names.get(
                    source.container_type_id, f"Type {source.container_type_id}"
                )
                label = f"{type_name} · {location}"
            path = container_paths.get(source.ref) or label
        else:
            who = participant_names.get(source.character_id, str(source.character_id))
            label = f"{who} · {location}"
            # The participant IS the personal hangar's disambiguator —
            # the where-from path reads who · where.
            path = label
        views.append(
            {
                "ref": source.ref,
                "kind": source.kind,
                "label": label,
                "path": path,
                "quantities": dict(source.quantities),
            }
        )
    return views


async def plan_sources_view(
    db: AsyncSession,
    plan: BuildPlan,
    nodes: list[BuildPlanNode],
    materials: list[BuildPlanMaterial],
) -> list[dict]:
    """The plan's counted material sources, LABELED, each carrying its
    per-type on-hand quantities — the detail's where-from surfaces (the
    wave installs overview, the Raw materials rows) read this one
    shape; plan_pool_on_hand is its sum. Labels mirror the planner's
    Material sources section: offices and containers by location (a
    container by its synced custom name), personal hangars by
    participant · location. Render-time DB reads only — the same live
    assets the refresh measures."""
    sources = await _plan_measured_sources(db, plan, nodes, materials)
    counted = await _plan_counted_sources(db, plan, sources)
    return await _labeled_source_views(db, plan, counted)


async def plan_buffer_view(
    db: AsyncSession,
    plan: BuildPlan,
    nodes: list[BuildPlanNode],
    materials: list[BuildPlanMaterial],
) -> list[dict]:
    """The plan's pinned BUFFERS, labeled and quantified (#413): the
    staged stock the where-to-find hints render from — never counted
    toward any requirement until the owner moves it into a counted
    source (the home container). Same labeled shape as the counted
    view, from the same live read."""
    sources = await _plan_measured_sources(db, plan, nodes, materials)
    buffered = await _plan_buffer_sources(plan, sources)
    return await _labeled_source_views(db, plan, buffered)


# Roster status rank: originals first, then covered copies, then the
# short and missing tail — the group order the Blueprints tab renders.
ROSTER_STATUS_ORDER = {"original": 0, "copies": 1, "short": 2, "missing": 3}
ROSTER_GROUP_LABELS = {
    "original": "Originals in the pool",
    "copies": "Copies only",
    "short": "Runs short",
    "missing": "Missing",
}


async def blueprint_roster_view(
    db: AsyncSession,
    nodes: list[BuildPlanNode],
    owned: dict[int, list[BlueprintRow]],
    backfill,
    facility_labels: Mapping[str, str | None] | None = None,
) -> list[dict]:
    """Every blueprint the plan requires with its LIVE status and full
    location depth (the plan-display design session, 2026-12-08) — the
    Blueprints tab's roster, replacing the exceptions-only table.
    Status and location read the pool at render (owned_blueprints_
    for_types), never the export-time snapshot the chain calc pinned:
    a mid-flight acquisition or a decaying BPC pool shows as it is,
    while the planned math stays pinned by design. Each row carries
    the status (original / copies / short / missing), the best-owned
    copy arithmetic, the selected blueprint's location path (the chain
    preference: original first, then best ME/TE — select_blueprint),
    and the missing types' contract-backfill peek. Rule 0 (the
    owner's plan-9 find, 2026-12-23) adds the sourced copy: the
    largest owned copy per type with its live path — the BPC the
    pool-backed builds run against, `copy_runs` joining the
    original-held branch's best-owned read so an original never
    hides the copies behind it."""
    selected: dict[int, BlueprintRow] = {}
    for type_id, rows in owned.items():
        choice = select_blueprint(rows)
        if choice is not None:
            selected[type_id] = choice
    # The sourced copy: largest runs first, item id the stable tiebreak
    # — the same order the provision's sizing walk touches.
    sourced_copy: dict[int, BlueprintRow] = {}
    for type_id, rows in owned.items():
        copies = [
            row
            for row in rows
            if not row.is_original and (row.runs or 0) > 0
        ]
        if copies:
            sourced_copy[type_id] = sorted(
                copies, key=lambda row: (-(row.runs or 0), row.item_id)
            )[0]
    paths = await location_paths(
        db,
        [
            LocationSpec(
                key=str(row.item_id),
                location_id=row.location_id or 0,
                location_flag=row.location_flag,
                owner_type=row.owner_type or "corporation",
                owner_id=row.owner_id or 0,
            )
            for row in [*selected.values(), *sourced_copy.values()]
            if row.location_id is not None
        ],
    )
    views: list[dict] = []
    # Purchase-sourced products skip the build — their blueprints are
    # not required by the plan. Neither do dead nodes' (a later-phase
    # purchase supplies their consumer — the necessity walk the
    # sourcing math owns; owner direction 2026-12-16: the dead
    # node's requirement was data to read past, never a blueprint to
    # acquire).
    needed = necessary_nodes(nodes)
    for node in nodes:
        if node.sourcing != "build" or node.id not in needed:
            continue
        rows = owned.get(node.blueprint_type_id, [])
        need = node.bp_demand_runs if node.bp_demand_runs is not None else node.runs
        copy_runs = sum(row.runs or 0 for row in rows if not row.is_original)
        if any(row.is_original for row in rows):
            status = "original"
            # Rule 0: an original never hides the copies behind it —
            # the pool's runs ride the best-owned read so the
            # sourced-BPC story is visible beside the BPO status.
            best_owned = f"{copy_runs:,} BPC runs" if copy_runs else "—"
        elif copy_runs and copy_runs >= need:
            status = "copies"
            best_owned = f"{copy_runs:,} BPC runs"
        elif copy_runs:
            status = "short"
            best_owned = (
                f"{copy_runs:,} BPC runs — short of the {need:,}-run"
                f" need by {need - copy_runs:,}"
            )
        else:
            status = "missing"
            best_owned = "—"
        choice = selected.get(node.blueprint_type_id)
        sourced = sourced_copy.get(node.blueprint_type_id)
        views.append(
            {
                "blueprint_type_id": node.blueprint_type_id,
                "blueprint_name": node.blueprint_name,
                "activity_id": node.activity_id,
                "need": need,
                "status": status,
                "status_label": ROSTER_GROUP_LABELS[status],
                "best_owned": best_owned,
                "location_path": (
                    paths.get(str(choice.item_id)) if choice else None
                ),
                # #545: the destination a missing blueprint names —
                # the facility the node's activity runs from.
                "facility": (facility_labels or {}).get(
                    SDE_ACTIVITY_KEYS.get(node.activity_id) or ""
                ),
                "copy_runs": copy_runs,
                "copy_path": (
                    paths.get(str(sourced.item_id)) if sourced else None
                ),
                "peek": backfill["peeks"].get(node.blueprint_type_id),
                "node_id": node.id,
            }
        )
    views.sort(key=lambda row: (ROSTER_STATUS_ORDER[row["status"]], row["node_id"]))
    return views


async def plan_pool_on_hand(
    db: AsyncSession,
    plan: BuildPlan,
    nodes: list[BuildPlanNode],
    materials: list[BuildPlanMaterial],
) -> dict[int, int]:
    """Availability over the plan's pinned source set — the same
    measurement the planner page ran at export (material_source_stock
    plus the sources_json selection), re-run by the refresh tick
    against live assets. Reuses the M6 read rather than forking it;
    unheld types key zero, not absence."""
    participant_ids = [row["character_id"] for row in json.loads(plan.participants_json)]
    measured = list({node.type_id for node in nodes} | {row.type_id for row in materials})
    sources = await material_source_stock(
        db,
        measured,
        corporation_id=plan.corporation_id,
        participant_ids=participant_ids,
    )
    counted = await _plan_counted_sources(db, plan, sources)
    on_hand = {type_id: 0 for type_id in measured}
    for source in counted:
        for type_id, quantity in source.quantities.items():
            on_hand[type_id] += quantity
    return on_hand


# ESI job statuses whose timer has expired: the output is ready for
# in-game delivery or already delivered (#387's complete-action basis —
# the #325 all-windows-closed read; active/paused jobs hold a running
# timer, and cancelled jobs never claim).
_TIMERS_DONE_STATUSES = ("ready", "delivered")


def _node_satisfied(node: BuildPlanNode, node_jobs: Sequence[IndustryJob]) -> bool:
    """PURE: one node's completion read for the complete ACTION
    (#387). A purchase node completes when the commodity sits in the
    pool (available ≥ qty — the pool is its only observation). A build
    node completes when DELIVERED (the refresh's sticky materialized
    count, ≥ qty) OR its claimed jobs cover the node's planned runs
    and every claim's timer has expired — status ready/delivered —
    so the in-game delivery may still be pending (the owner's
    direction: the product can leave the container between ticks, and
    a never-installed run never completes: the claims must cover the
    plan before their timers mean anything)."""

    if node.sourcing != "build":
        return node.available_qty >= node.qty
    if node.delivered_qty >= node.qty:
        return True
    if not node_jobs:
        return False
    claimed_runs = sum(job.runs or 0 for job in node_jobs)
    if claimed_runs < node.runs:
        return False
    return all(job.status in _TIMERS_DONE_STATUSES for job in node_jobs)


async def refresh_plan(db: AsyncSession, plan: BuildPlan) -> BuildPlan:
    """Materialize one plan's progress (the tick's six steps): fresh
    availability over the pinned source set, delivery and running
    counts from the correlated jobs, node states through the
    active-state ladder, the plan's ladder flag, then the plan rollups
    and state machine. Assumes the correlation pass has already run —
    delivery reads the claims it wrote. Delivery is STICKY (recomputed,
    never lowered): a complete plan's claims drop out of the
    correlation pool, so its delivered ledger must not decay
    underneath it. The caller commits.
    """
    nodes = (
        (
            await db.execute(
                select(BuildPlanNode)
                .where(BuildPlanNode.plan_id == plan.id)
                .order_by(BuildPlanNode.phase, BuildPlanNode.id)
            )
        )
        .scalars()
        .all()
    )
    materials = (
        (
            await db.execute(
                select(BuildPlanMaterial).where(BuildPlanMaterial.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )

    # 1. Availability over the pinned source set, node and material
    # types together (delivered intermediates sit in the pool, so an
    # arrived input stops gating its consumer).
    on_hand = await plan_pool_on_hand(db, plan, nodes, materials)
    for row in nodes:
        row.available_qty = on_hand.get(row.type_id, 0)
    for row in materials:
        row.available_qty = on_hand.get(row.type_id, 0)

    # 2-4. Delivery, running, and the active-state ladder per node,
    # from the correlated jobs. delivered = min(qty, Σ successful_runs
    # × products_per_run over delivered jobs), never lowered (sticky);
    # running = Σ runs over active/paused jobs. The ladder's gating
    # rungs re-derive from fresh world state (the owner's 2026-11-25
    # call): pool blueprint existence for the node's blueprint type —
    # binary in v1, run-pool coverage arithmetic is the M8/M9 invention
    # layer — and the pinned participants' current skill levels against
    # the snapshotted requirements. The calc stays pinned: a mid-flight
    # acquisition with different ME/TE doesn't re-derive planned math.
    claims = (
        (await db.execute(select(BuildPlanJob).where(BuildPlanJob.plan_id == plan.id)))
        .scalars()
        .all()
    )
    # One IN query for every claim's job (#329's batch — the per-claim
    # db.get loop was an N+1 over the plan's claims; the claims join
    # guarantees the rows exist unless the sync window dropped them).
    jobs_by_node: dict[int, list[IndustryJob]] = {}
    if claims:
        claimed_jobs = {
            (job.owner_type, job.owner_id, job.job_id): job
            for job in (
                await db.execute(
                    select(IndustryJob).where(
                        or_(
                            and_(
                                IndustryJob.owner_type == claim.owner_type,
                                IndustryJob.owner_id == claim.owner_id,
                                IndustryJob.job_id == claim.job_id,
                            )
                            for claim in claims
                        )
                    )
                )
            ).scalars()
        }
        for claim in claims:
            job = claimed_jobs.get((claim.owner_type, claim.owner_id, claim.job_id))
            if job is not None:
                jobs_by_node.setdefault(claim.node_id, []).append(job)
    participant_ids = [row["character_id"] for row in json.loads(plan.participants_json)]
    # The plan-scoped pool (#212's exclusivity, extended to the BPC
    # pool): blueprints in a container another live plan claims read
    # as not-this-plan's — the claim is the allocation.
    owned = await pool_blueprints_for_types(
        db,
        list({node.blueprint_type_id for node in nodes}),
        exclude_plan_id=plan.id,
    )
    skill_levels = await active_skill_levels(db, participant_ids)
    # #443's fresh facility read: the pinned reactions structure's
    # CURRENT fitted services against each reaction node's class — a
    # later-fitted service module un-gates without a re-plan, exactly
    # like a trained skill or acquired blueprint does. The pin names
    # the structure; the services stay a live registry fact (the
    # owner's recording of a physical fit, never a planning input).
    # Legacy pins and facility-less plans read no services — an
    # unserviced class gates, the honest drift answer.
    facilities_pin = json.loads(plan.facilities_json or "{}")
    reactions_structure_id = (facilities_pin.get("reactions") or {}).get(
        "structure_id"
    )
    serviced = (
        reactor_classes_serviced(
            (await fitted_services(db, [reactions_structure_id])).get(
                reactions_structure_id, []
            )
        )
        if reactions_structure_id
        else set()
    )
    reaction_type_ids = [
        node.type_id for node in nodes if node.activity_id == 11
    ]
    rxn_families = (
        await reactor_families(db, reaction_type_ids)
        if reaction_type_ids
        else {}
    )
    for node in nodes:
        node_jobs = jobs_by_node.get(node.id, [])
        delivered = sum(
            (job.successful_runs or 0) for job in node_jobs if job.status == "delivered"
        )
        node.delivered_qty = max(
            node.delivered_qty, min(node.qty, delivered * node.products_per_run)
        )
        node.running_qty = sum(
            job.runs for job in node_jobs if job.status in ("active", "paused")
        )
        requirements = json.loads(node.skills_json)
        node_family = rxn_families.get(node.type_id)
        # Unclassifiable formulas never gate (the walk judges only what
        # it can classify); non-reaction nodes need no service.
        service_ok = (
            node.activity_id != 11
            or node_family is None
            or node_family in serviced
        )
        state, reason = active_node_state(
            node,
            on_hand,
            any(job.status == "ready" for job in node_jobs),
            has_blueprint=bool(owned.get(node.blueprint_type_id)),
            holds_gate=any(
                all(
                    levels.get(skill["skill_id"], 0) >= skill["level"]
                    for skill in requirements
                )
                for levels in skill_levels.values()
            ),
            service_ok=service_ok,
        )
        node.state = state
        node.state_reason = reason

    # 5. The ladder flag (#203): the plan's own count's
    # max-days-saved rung, pricing-free — the plans list's proactive
    # surfacing, maintained here so the pool's drift keeps it honest.
    # Local import: the ladder module reads this module's LP-offer
    # filter (the cycle break, the bpo_ladder pattern).
    from .bpo_ladder import ladder_summary

    summary = await ladder_summary(
        db,
        plan.target_type_id,
        count=plan.units,
        participants=participant_ids,
    )
    plan.ladder_days_saved = summary[0] if summary else None
    plan.ladder_blueprint_type_id = summary[1] if summary else None

    # 6. Plan rollups + the state machine. draft→active flips the first
    # time a job correlates (the export tooltip of record) — but only
    # for NEVER-activated plans: once the owner has activated (or
    # deactivated) a plan, their control is sticky and the tick never
    # overrides it, so a deactivated plan stays draft while its jobs
    # still correlate (the false-positive escape hatch). active→
    # sales — the complete ACTION, #387's state machine — when every
    # still-needed node is satisfied: build nodes delivered OR their
    # claimed jobs' timers all expired (the in-game delivery may still
    # be pending — the #325 all-windows-closed read), purchased nodes
    # with the commodity actually sitting in the pool (available ≥
    # qty); dead nodes (a purchase upstream supplies their consumer)
    # never block completion. No transition touches snapshot columns;
    # abandoned is an owner action or the Re-plan fork, never computed
    # here; sales→finished is the tick's sell-down pass (lifecycle),
    # never this materialization.
    now = utc_now()
    if plan.status == "draft" and plan.activated_at is None and claims:
        plan.status = "active"
        plan.activated_at = now
    needed = necessary_nodes(nodes)
    if (
        plan.status == "active"
        and nodes
        and all(
            _node_satisfied(node, jobs_by_node.get(node.id, []))
            for node in nodes
            if node.id in needed
        )
    ):
        plan.status = "sales"
        plan.completed_at = now
        # #395: the completion declaration — the build record reads
        # complete, observed delivery or not (the sticky-delivery
        # rule's terminal form: a complete plan stays complete).
        stamp_build_complete(nodes)
    plan.refreshed_at = now
    plan.refresh_error = None
    return plan


async def refresh_plans_tick(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """One progress pass over every draft and active plan — a
    completed plan's materialization freezes at completion (owner
    direction 2026-12-15: the finished record never re-measures
    against the live pool, which drifts as products move out of the
    staging containers). Never raises: a plan the pass cannot refresh
    records refresh_error on its own session and the pass moves on
    (the world_sync_tick guarantee).
    Each plan refreshes in its OWN session — a mid-plan failure rolls
    back cleanly without poisoning the others — and the lifecycle pass
    (M9's variant: boundary-event notifications and market readings)
    plus the invention retry loop's re-arm pass (the variant's slice 2)
    ride the same transaction, so a notification, a re-arm, and the
    delivery they name commit together. The pass ENDS by bumping the
    schedule-cache generation (#329, finding 1): the materialization
    just moved the world every plan page reads. Skips entirely in
    read-only maintenance mode (the marker file) — the materializing
    writes are exactly what a held database must not see — and while
    the schema gate is pending (issue #192)."""
    if maintenance_mode() or await schema_pending(session_factory):
        return
    try:
        async with session_factory() as db:
            await refresh_job_claims(db)
            await db.commit()
            plan_ids = [
                plan_id
                for (plan_id,) in (
                    await db.execute(
                        select(BuildPlan.id).where(
                            BuildPlan.status.in_(WORKING_STATUSES)
                        )
                    )
                ).all()
            ]
        for plan_id in plan_ids:
            try:
                async with session_factory() as db:
                    plan = await db.get(BuildPlan, plan_id)
                    if plan is None or plan.status not in (
                        "draft",
                        "active",
                    ):
                        continue
                    # The status BEFORE this pass's refresh — the
                    # lifecycle pass reads the transition (the complete
                    # notification fires on active→complete, never
                    # retroactively for plans that completed before the
                    # variant landed). Local import: the lifecycle
                    # module reads this module's economics walk (the
                    # cycle break — the bpo_ladder pattern).
                    prior_status = plan.status
                    await refresh_plan(db, plan)
                    from .lifecycle import lifecycle_pass

                    await lifecycle_pass(db, plan=plan, prior_status=prior_status)
                    # The invention retry loop's re-arm pass (the
                    # variant's slice 2) rides the same transaction —
                    # a re-arm and the deliveries that caused it commit
                    # together. Local import: the loop module reads this
                    # module's overlay loader (the cycle break, the
                    # bpo_ladder pattern).
                    from .invention_loop import invention_loop_pass

                    await invention_loop_pass(db, plan=plan)
                    # The deal re-derivation (#333's remaining half):
                    # the re-deal follows the loop — a settle and the
                    # deal that reads its BPCs commit together. Local
                    # import: the redeal module reads this module's
                    # overlay loader (the cycle break, the bpo_ladder
                    # pattern).
                    from .redeal import redeal_pass

                    await redeal_pass(db, plan=plan)
                    await db.commit()
            except Exception as exc:
                logger.warning("plan %s refresh failed: %s", plan_id, exc)
                try:
                    async with session_factory() as db:
                        plan = await db.get(BuildPlan, plan_id)
                        if plan is not None:
                            plan.refresh_error = str(exc)[:500]
                            await db.commit()
                except Exception:
                    logger.exception("plan %s refresh-error write failed", plan_id)
        # The sell-down pass (#387): every SALES plan checks its sold
        # count against the target — sold out moves it to finished
        # (automatic; the market presence's wallet-transactions join is
        # the ground truth). No materialization here — the sales
        # record's world is frozen at completion; only the boundary
        # event moves. Own session per plan, same shape as the refresh
        # loop, never raising past this tick.
        sales_ids = [
            plan_id
            for (plan_id,) in (
                await db.execute(
                    select(BuildPlan.id).where(BuildPlan.status == "sales")
                )
            ).all()
        ]
        for plan_id in sales_ids:
            try:
                async with session_factory() as db:
                    plan = await db.get(BuildPlan, plan_id)
                    if plan is None or plan.status != "sales":
                        continue
                    # Local import: the lifecycle module reads this
                    # module's economics walk (the cycle break — the
                    # bpo_ladder pattern).
                    from .lifecycle import sold_out_pass

                    await sold_out_pass(db, plan)
                    await db.commit()
            except Exception as exc:
                logger.warning("plan %s sell-down pass failed: %s", plan_id, exc)
        # The generation bump (#329, finding 1): every plan is
        # materialized, so the renders that follow re-derive against
        # the world this tick just wrote — one schedule per plan per
        # generation, the tick and the page renders sharing it.
        bump_schedule_generation()
    except Exception:
        logger.exception("plans refresh tick failed")


async def plans_refresh_loop(
    session_factory: async_sessionmaker[AsyncSession],
    settings,
    http=None,
) -> None:
    """The background progress refresh (world_sync_loop pattern): tick
    once shortly after startup — a restarted server converges without
    waiting out the interval — then every interval. DB-only reads, so
    a shorter cadence than the asset sync is cheap. When an httpx
    client is passed (the app lifespan's shared one), each tick's
    notifications sweep to the configured webhooks POST-COMMIT, in
    its own session — a rolled-back plan never sends, and the sweep
    never takes the tick down (see app/webhooks.py)."""
    interval = settings.plans_refresh_interval_minutes * 60
    while True:
        await refresh_plans_tick(session_factory)
        if http is not None:
            async with session_factory() as session:
                await deliver_pending_webhooks(session, http)
        await asyncio.sleep(interval)


# --- Progress reads (DB-pure surfaces) -------------------------------------------


async def assets_synced_at(db: AsyncSession) -> datetime | None:
    """The most recent asset-sync completion, any owner — the freshness
    stamp on the plan detail's availability figures."""
    return (await db.execute(select(func.max(AssetSync.synced_at)))).scalar_one_or_none()


async def plan_job_views(
    db: AsyncSession,
    plan_id: int,
    *,
    home_item_ids: Mapping[int, int | None] | None = None,
) -> dict[int, dict]:
    """The detail page's per-node matched-jobs summaries — the eyeball
    surface for the correlation heuristic: installer names, run counts,
    statuses, and time-to-delivery (the latest end date among the
    node's in-flight jobs). Claims whose job left the sync window drop
    out (the next tick rewrites them away).

    `home_item_ids` (issue #244's per-facility generalization of the
    issue #216 alignment read) keys the delivery-alignment expectation
    per node: node id → its facility kind's claimed container. Every
    view carries ITS home's label as the output expectation, and a
    correlated job whose synced output_location_id is not null and
    differs from ITS NODE'S home flags the node — informational only
    (a delivery that didn't arrive where expected); null is unknown,
    never a mismatch, and the meters stay physical."""
    rows = (
        await db.execute(
            select(BuildPlanJob, IndustryJob)
            .where(BuildPlanJob.plan_id == plan_id)
            .join(
                IndustryJob,
                (IndustryJob.owner_type == BuildPlanJob.owner_type)
                & (IndustryJob.owner_id == BuildPlanJob.owner_id)
                & (IndustryJob.job_id == BuildPlanJob.job_id),
            )
        )
    ).all()
    installer_ids = {job.installer_id for _claim, job in rows}
    names: dict[int, str] = {}
    if installer_ids:
        names = {
            character.character_id: character.name
            for character in (
                await db.execute(
                    select(Character).where(Character.character_id.in_(installer_ids))
                )
            ).scalars()
        }
    home_item_ids = home_item_ids or {}
    home_labels = {
        item_id: await container_label(db, item_id)
        for item_id in sorted({item for item in home_item_ids.values() if item})
    }
    views: dict[int, dict] = {}
    now = utc_now()
    for claim, job in rows:
        node_home = home_item_ids.get(claim.node_id)
        view = views.setdefault(
            claim.node_id,
            {
                "jobs": [],
                "installers": [],
                "deliver_in": None,
                "output_home": home_labels.get(node_home),
                "output_mismatch": False,
            },
        )
        view["jobs"].append(job)
        installer = names.get(job.installer_id, f"#{job.installer_id}")
        if installer not in view["installers"]:
            view["installers"].append(installer)
        if job.status in ("active", "paused") and job.end_date is not None:
            remaining = (job.end_date - now).total_seconds()
            if view["deliver_in"] is None or remaining > view["deliver_in"]:
                view["deliver_in"] = remaining
        if (
            node_home is not None
            and job.output_location_id is not None
            and job.output_location_id != node_home
        ):
            view["output_mismatch"] = True
    return views
