"""Planner section (M4/M5): the commodity-first planner entry and its
resolved-chain build plan.

Stateless by design — the whole planner input set (target, count,
participants, facilities, ME/TE overrides) lives in URL query params;
the one write is M6's export POST (app/routes/plans.py), whose form
serializes this same state. Param semantics, chosen once:

- `target` (type id) — invalid ids redirect to the bare planner.
- `qty` — target units, server-clamped to ≥ 1.
- `owned` — the Match From Inventory toggle on the search.
- `me` / `te` — ME/TE overrides; ABSENT means derived from the best
  owned blueprint (the flagged M4 decision; there is no mockup control
  for these — they exist for hand-checking the math). The overrides
  apply to the TARGET node only.
- `p` — participant character ids, repeatable. ABSENT means the
  default pool (the main's corporation's members); PRESENT — even
  empty (`?p=`) — is an explicit pool. Links never serialize the
  default set, so a roster change re-resolves honestly.
- `src` — material source refs, repeatable (the Material sources
  selector); absent means the corp-side default, present-even-empty an
  explicit set.
- `manufacturing` / `copying` / `invention` / `reactions` — facility
  registration ids; absent means the registry default (with copying
  falling back to invention's), so a registry edit re-resolves too.
- `mkt` — the sell-side market hub id (the Sell-side market selector);
  absent means the default (The Forge when enabled, else the first
  enabled hub). The estimated sell price and profit readout that
  consume it are M10's market panel — the selector is the input half
  (the recorded registry→selector pattern; the manager's enabled set
  is what lists).
- `bmkt` — the buy-side market hub id (issue #189): where materials
  are sourced — the verdict walks, raw-gap floors, and invention
  inputs price here while the sell side stays at `mkt`. ABSENT means
  the buy side follows the sell selection (pre-split behavior); an
  override serializes only when it differs from `mkt`'s resolved hub.
- `all` (plan page) — the acquisition table's show-all toggle; absent
  means the gaps-only default.
- `win` (plan page) — the wave scheduler's login window in hours
  (M9 9c); absent means the proof-outs' 6h default, and only
  non-default values serialize (the export persists it as a plan
  parameter).
- `wave` (plan page) — the wave pager's view page, view-only; absent
  means the current wave.
- `from_plan` (plan page) — the Re-run fork context: the plan id a
  save from this page supersedes (transient, never serialized into
  snapshots).

Renders stay DB-pure; the one JSON endpoint is the search type-ahead.
Both pages swap `<main>` in place (static/planner.js, the structures
conventions).
"""

from collections.abc import Mapping, Sequence
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select

from ..analysis import chain_plan_economics
from ..assignment import (
    MODE_LABELS,
    ChainAllocation,
    assignment_eligibility,
    chain_assignment_nodes,
    size_mix,
    skill_gaps,
    suggest_allocation,
)
from ..deps import DbDep, is_authenticated
from ..facilities import (
    ACTIVITIES,
    ACTIVITY_LABELS,
    RIG_FAMILY_COVERAGE,
    STRUCTURE_TYPES,
    RegistrationRow,
    family_factors,
    lab_te_percent,
    rig_universe,
    structure_rig_size,
)
from ..industry import (
    ACTIVITY_SLOT_POOLS,
    active_skill_levels,
    adjusted_prices,
    catalog_size,
    search_catalog,
    type_names,
)
from ..invention import (
    DECRYPTORS,
    INVENTION_CONFIDENCE_DEFAULT,
    InventionPlan,
    attempts_for_confidence,
    effective_probability,
    invented_blueprint,
)
from ..locations import LocationSpec, hangar_division_names, location_paths
from ..markets import (
    AUTO_BUY_LABEL,
    AUTO_KIND,
    AUTO_SELL_LABEL,
    BASIS_ASK,
    BASIS_ORE,
    CostBasis,
    buy_market_state,
    cost_basis_label,
    hub_label,
    market_state,
    parse_cost_basis,
)
from ..models import AssetName, Character, UniverseCorporation, UniverseLocation
from ..planner import (
    SDE_ACTIVITY_KEYS,
    ChainPlan,
    ChainResult,
    apply_sourcing_amendments,
    chain_plan,
    facility_time_multiplier,
    fresh_node_state,
    invention_attempt_seconds,
    phase_state,
    skill_time_multiplier,
)
from ..plans import (
    HOME_KIND_LABELS,
    HOME_KINDS,
    MOVE_ACQUIRE,
    RAW_ACQUIRE,
    REASON_TEXT,
    container_claims,
    contract_backfill,
    gate_chip,
    home_params,
    invention_source_views,
    lp_acquisition,
    lp_gate_text,
    lp_offer_types,
    market_panel_view,
    parse_assignment_state,
    parse_buffer_sources,
    parse_material_sources,
    parse_owned_containers,
    parse_sourcing_state,
    parse_type_moves,
    parse_window_hours,
    planner_state,
    raw_label,
    remember_homes,
    state_pairs,
    state_qs,
    unit_volumes,
)
from ..presence import sell_through_view
from ..scheduler import schedule_chain
from ..shapes import build_shape_inputs
from ..sourcing import sale_recommendation
from ..templates import templates
from ..wave_views import (
    WINDOW_CHOICES,
    wave_surface_view,
    window_chip_title,
    window_label,
)

router = APIRouter()

# The search feed's result cap: every match returns (the dropdown
# scrolls), with anything past the cap stated in the footer as a
# truncation, never silence.
SEARCH_RESULT_LIMIT = 200

# Node activity → the mockup's activity-tag class and text.
_ACTIVITY_TAGS = {1: ("mfg", "manufacture"), 11: ("rxn", "reaction")}

# The deal chips' scale guard: participants not in a node's split
# render inline up to this many, then collapse behind the "+N more"
# disclosure (a large roster never wraps every node row into walls of
# chips; the assigned chips are the deal and always stay inline).
INLINE_OTHER_CHIPS = 3


async def _labeled_sources(db: DbDep, plan: ChainPlan | None) -> list[dict]:
    """The chain's material sources (every source enumerates — no
    relevance filtering, the owner's 2026-12-08 review call), labeled
    and
    carrying their per-type quantities and selection state. Divisions
    label `Div n (name)` through the synced hangar division names
    (issue #225); containers label by their custom item name when one
    is synced (the plan-home identifier, issue #212), falling back to
    the type name. Both the planner's Material sources section and the
    plan page's acquisition breakdown read this one shape."""
    if plan is None or not plan.source_stock:
        return []
    location_ids = {
        source.location_id for source in plan.source_stock if source.location_id
    }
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
        source.container_type_id
        for source in plan.source_stock
        if source.container_type_id
    }
    container_names = (
        await type_names(db, list(container_type_ids)) if container_type_ids else {}
    )
    # Custom item names (the AssetName sync — issue #212's named
    # containers): a plan's home container is told apart by its name,
    # not its type. Item ids are globally unique, so the owner-keyed
    # table needs no owner filter here; a stale cross-owner row prunes
    # on that owner's next pass.
    container_item_ids = {
        source.container_item_id
        for source in plan.source_stock
        if source.container_item_id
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
    # Division names: the main's corporation owns the corp-side
    # sources' hangars.
    corp_id = (
        await db.execute(
            select(Character.corporation_id).where(Character.is_main)
        )
    ).scalar_one_or_none()
    division_names = await hangar_division_names(db, corp_id)
    participant_names = {row.character_id: row.name for row in plan.participants}
    all_mode = plan.material_source_refs is None
    selected = set(plan.material_source_refs or [])
    # An office ref subsumes its divisions (select_material_sources):
    # they count, so they render checked — the selector and the meters
    # must agree.
    office_parents = {
        int(ref.split(":")[1]) for ref in selected if ref.startswith("office:")
    }
    # #413's buffer: the staged refs render flagged — the same
    # office-subsumption read the counted selection applies, so the
    # selector's buffer ticks and the hint measurement agree.
    buffered_selected = set(plan.buffer_source_refs)
    buffered_office_parents = {
        int(ref.split(":")[1])
        for ref in buffered_selected
        if ref.startswith("office:")
    }

    # Full-depth paths for the container sources (structure · division ·
    # container chain) — one resolver walk, keyed by ref.
    container_paths = await location_paths(
        db,
        [
            LocationSpec(
                key=source.ref,
                location_id=source.container_item_id or 0,
                location_flag=None,
                owner_type="corporation",
                owner_id=corp_id or 0,
            )
            for source in plan.source_stock
            if source.kind == "container" and source.container_item_id
        ],
    )

    labeled = []
    for source in plan.source_stock:
        location = location_names.get(source.location_id) or str(source.location_id)
        if source.kind == "office":
            label = f"Office — {location}"
            path = location
        elif source.kind == "division":
            name = division_names.get(source.division or 0)
            label = (
                f"Div {source.division} ({name})"
                if name
                else f"Div {source.division}"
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
            # The participant IS the personal hangar's disambiguator.
            path = label
        labeled.append(
            {
                "ref": source.ref,
                "kind": source.kind,
                "label": label,
                "path": path,
                # The container item id — the claim identity (issue #212).
                "item_id": source.container_item_id,
                "location_id": source.location_id,
                "location_label": location,
                "division": source.division,
                # Default mode measures nothing (issue #225): nothing
                # pre-checked, the full requirement reads as the gap.
                "selected": (
                    (
                        source.ref in selected
                        or (
                            source.kind == "division"
                            and source.location_id in office_parents
                        )
                    )
                    if not all_mode
                    else False
                ),
                # #413's buffer: staged for the where-to-find hints —
                # mutually exclusive with `selected` server-side (the
                # buffer wins a ref carried in both lists).
                "buffered": (
                    source.ref in buffered_selected
                    or (
                        source.kind == "division"
                        and source.location_id in buffered_office_parents
                    )
                ),
                "quantities": source.quantities,
            }
        )
    return labeled


_SELECTOR_KIND_ORDER = {"office": 0, "division": 1, "container": 2, "hangar": 3}

# The row buckets within one structure group (the nesting fix, issue
# #248): the office row first, then each division row IMMEDIATELY
# followed by its own containers (bucket = the division number, 1–7),
# the division-less containers after the divisions block, and the
# personal hangars last. Kind order alone put every container after
# every division — a Div 3 container indented right under the last
# division row, misreading as its child.
_SELECTOR_OFFICE_BUCKET = 0
_SELECTOR_UNSCOPED_BUCKET = 90  # containers no CorpSAG flag names
_SELECTOR_HANGAR_BUCKET = 100


def _selector_bucket(view: dict) -> int:
    """The row's nesting bucket: the division a container sits in, so
    it sorts directly beneath its own division row."""
    if view["kind"] == "office":
        return _SELECTOR_OFFICE_BUCKET
    if view["kind"] == "hangar":
        return _SELECTOR_HANGAR_BUCKET
    return view["division"] or _SELECTOR_UNSCOPED_BUCKET


def _source_groups(labeled: list[dict]) -> list[dict]:
    """The Material sources selector's groups (issue #225's shape): one
    per structure — the office row, each hangar division with its
    containers nested directly beneath it (issue #248's fix: the
    container's own flag names the division it sits in, never the last
    division row), and the personal hangars at that structure."""
    by_location: dict[int | None, list[dict]] = {}
    labels: dict[int | None, str] = {}
    for view in labeled:
        by_location.setdefault(view["location_id"], []).append(view)
        labels.setdefault(view["location_id"], view["location_label"])
    groups = []
    for location in sorted(by_location, key=lambda loc: (labels[loc], loc or 0)):
        views = sorted(
            by_location[location],
            key=lambda view: (
                _selector_bucket(view),
                _SELECTOR_KIND_ORDER.get(view["kind"], 4),
                view["label"],
            ),
        )
        for view in views:
            # Containers render indented under their hangar.
            view["nested"] = view["kind"] == "container"
        groups.append({"label": labels[location], "views": views})
    return groups


def _apply_container_claims(
    labeled: list[dict], claims: dict[int, str], owned_ids: set[int]
) -> None:
    """The grey-out rule (issue #212): a container owned by another live
    plan renders unselected and unselectable in the Material sources
    list — in the DEFAULT mode too, where the server-side measurement
    already excludes it (the selector and the meters must agree). The
    session's own claims (the `home` params) keep their containers
    selected; the template adds the disabled state and the owning
    plan's name from the claims map."""
    for view in labeled:
        if view["kind"] != "container":
            continue
        item_id = view["item_id"]
        if item_id in claims and item_id not in owned_ids:
            view["selected"] = False


def _home_kind_views(chosen: dict[str, object | None]) -> list[dict]:
    """The selector's per-kind home radio groups (issue #244): one per
    facility kind the session pins — a kind with no pinned facility
    stages nothing, so it offers no home. The label is the compact kind
    tag; the pinned structure rides the radio's tooltip."""
    views = []
    for kind in HOME_KINDS:
        row = chosen.get(kind)
        if row is None:
            continue
        views.append(
            {
                "key": kind,
                "label": HOME_KIND_LABELS[kind],
                "structure": row.structure_name,
            }
        )
    return views


def _home_chip_views(request: Request, owned_containers: dict[str, int]) -> list[dict]:
    """The Exclusive status chips beside the Material sources box
    (issues #212/#244): one per claimed facility kind, tinted, clicking
    it releases that kind alone (the href rewrites the `home` params
    from the remaining claims — a plan-wide legacy claim releasing one
    kind narrows to the other kinds' refs). The chips never name the
    container, so their size holds however many are in play."""
    chips = []
    for kind in owned_containers:
        remaining = {
            other: item_id
            for other, item_id in owned_containers.items()
            if other != kind
        }
        pairs = [
            (key, value)
            for key, value in request.query_params.multi_items()
            if key != "home"
        ] + (
            home_params(remaining)
            or [("home", "none")]  # explicit release-all: the session clears
        )
        chips.append(
            {
                "label": f"Exclusive {HOME_KIND_LABELS[kind]}",
                "href": request.url.path + (("?" + urlencode(pairs)) if pairs else ""),
            }
        )
    return chips


def _stock_lines(plan: ChainPlan, labeled: list[dict]) -> dict[int, list[dict]]:
    """Per-type stock breakdown for the acquisition table: where each
    measured type's on-hand stock sits (label + quantity + whether the
    selection counts it, and whether it stages as #413's buffer). The
    table renders the counted lines only — unselected sources are
    noise there (the owner's 2026-12-07 call: if a source mattered, it
    would have been chipped in) — so the flag stays a per-line fact for
    the template to filter on. The buffered lines are the hint half:
    rendered separately as the where-to-find, never in the counts."""
    by_ref = {source["ref"]: source for source in labeled}
    # Office-subsumption for display (#413 makes the rule two-sided): a
    # division whose office is selected/buffered never renders its own
    # line — its content rides the office's whole bucket, the same rule
    # the measurement applies (select_material_sources). Without this,
    # a selected office double-lists its divisions' stock beside the
    # whole (2M + 2M shown against a 2M count).
    offices_counted = {
        view["location_id"]
        for view in labeled
        if view["kind"] == "office" and view["selected"]
    }
    offices_buffered = {
        view["location_id"]
        for view in labeled
        if view["kind"] == "office" and view["buffered"]
    }
    lines: dict[int, list[dict]] = {}
    for source in plan.source_stock:
        view = by_ref.get(source.ref)
        if view is None:
            continue
        if view["kind"] == "division":
            if view["selected"] and source.location_id in offices_counted:
                continue
            if view["buffered"] and source.location_id in offices_buffered:
                continue
        for type_id, quantity in source.quantities.items():
            lines.setdefault(type_id, []).append(
                {
                    "label": view["label"],
                    "path": view["path"],
                    "qty": quantity,
                    "counted": view["selected"],
                    "buffered": view["buffered"],
                }
            )
    for type_lines in lines.values():
        type_lines.sort(key=lambda line: -line["qty"])
    return lines


def _phase_views(
    chain: ChainResult,
    lp_types: set[int],
    overlays: dict[int, InventionPlan] | None = None,
    t1_inputs: dict[int, str] | None = None,
    t1_input_types: set[int] | None = None,
) -> list[dict]:
    """The phase tree's view models: one entry per phase that holds
    buildable nodes (the all-raw level is the acquisition table's
    story), each node carrying its computed stage state and gating
    text. Phases count up in build order. `lp_types` is the render's
    precomputed synced-offer type set (the LP-front flavor);
    `overlays` keys the invention overlays by blueprint type — a node
    whose blueprint is invention-sourced carries its overlay and gates
    as BPCs-pending-invention rather than a plain missing blueprint;
    `t1_inputs`/`t1_input_types` carry the T1-input sub-tree (a node
    in the set tints as feeding the T1 build, a root carries the
    consuming T2 node's name)."""
    views = []
    for phase in chain.phases:
        buildables = [node for node in phase.nodes if node.buildable]
        if not buildables:
            continue
        nodes = []
        for node in sorted(buildables, key=lambda n: n.name):
            state, reason = fresh_node_state(node)
            overlay = (overlays or {}).get(node.blueprint_type_id or 0)
            gating = None
            if overlay is not None and reason == "blueprint-missing":
                gating = "BPCs pending invention — the invention plan sizes the attempts"
            elif reason == "waiting-upstream":
                gating = REASON_TEXT[reason].format(phase=node.phase - 1)
            elif (
                reason == "runs-short"
                and node.calc is not None
                and node.calc.bpc_pool_runs is not None
            ):
                gating = REASON_TEXT[reason].format(
                    pool=node.calc.bpc_pool_runs,
                    runs=node.calc.bp_demand_runs or node.runs or 0,
                )
            elif (
                reason == "service-gated"
                and node.calc is not None
                and node.calc.service_gate
            ):
                # #443: the class word is the computed slot (the walk's
                # own classification), the skill gate's vocabulary.
                # `class` reads naturally in the template but is a
                # Python keyword — the mapping unpack names the slot.
                gating = REASON_TEXT[reason].format(
                    **{"class": node.calc.service_gate.removeprefix("reactor-")}
                )
            elif reason == "blueprint-missing" and lp_gate_text(
                node.blueprint_type_id, lp_types
            ):
                gating = lp_gate_text(node.blueprint_type_id, lp_types)
            elif reason:
                gating = REASON_TEXT.get(reason, reason)
            nodes.append(
                {
                    "node": node,
                    "state": state,
                    "reason": reason,
                    "gating": gating,
                    "tag": _ACTIVITY_TAGS.get(node.activity_id, ("mfg", "manufacture")),
                    "invention": overlay,
                    "t1_input": node.type_id in (t1_input_types or set()),
                    "t1_root": (t1_inputs or {}).get(node.type_id),
                }
            )
        # The phase's display name: the modal invGroups name among its
        # buildables (the owner's call over a commodity name — groups
        # describe what a phase produces); ties break to the larger
        # requirement, then the name. Types the mirror leaves groupless
        # fall back to the largest node's own name.
        group_counts: dict[str, tuple[int, int, str]] = {}
        for node in buildables:
            label = node.group_name or node.name
            count, qty, _name = group_counts.get(label, (0, 0, label))
            group_counts[label] = (count + 1, max(qty, node.qty), label)
        name = max(
            group_counts,
            key=lambda label: (group_counts[label][0], group_counts[label][1]),
        )
        if not any(node.group_name for node in buildables):
            name = max(buildables, key=lambda n: n.qty).name
        views.append(
            {
                "phase": phase,
                "state": phase_state(phase),
                "nodes": nodes,
                "activity_tags": sorted(
                    {
                        _ACTIVITY_TAGS.get(node.activity_id, ("mfg", "manufacture"))
                        for node in buildables
                    }
                ),
                "name": name,
            }
        )
    return views


def _intermediate_tier(views: list[dict]) -> list[dict]:
    """The planner page's Intermediates tier: the Raw materials tier's
    shape — per phase, the buildables grouped by invGroups category
    with type counts and the largest requirement. Runs and per-node
    quantities stay off (the owner's 2026-12-02 call: those are the
    calculated page's material, not plan-creation reading)."""
    tier = []
    for view in views:
        categories: dict[str, dict] = {}
        for entry in view["nodes"]:
            node = entry["node"]
            label = node.group_name or node.name
            row = categories.setdefault(
                label, {"label": label, "count": 0, "largest": node}
            )
            row["count"] += 1
            if node.qty > row["largest"].qty:
                row["largest"] = node
        tier.append(
            {
                "phase": view["phase"].phase,
                "name": view["name"],
                "categories": sorted(
                    categories.values(),
                    key=lambda row: (-row["count"], row["label"]),
                ),
            }
        )
    return tier


def _raw_groups(
    chain: ChainResult,
    t1_input_types: set[int] | None = None,
    volumes: Mapping[int, float | None] | None = None,
) -> list[tuple[str, list[dict]]]:
    """The acquisition table's grouping: chain terminators by display
    label, largest requirement first within each group, each row
    carrying its meter class and gap (the mockup's gaps-only default
    hides covered rows). `t1_input_types` tints the terminators
    specific to a T1-input sub-tree. `volumes` (unit_volumes) adds
    `m3` — the requirement's total volume, the haul-sizing number
    (owner direction 2026-12-14); a type without a mirror row reads
    None and renders a placeholder."""
    groups: dict[str, list[dict]] = {}
    for row in chain.raw_totals:
        label = raw_label(row.category_name, row.group_name, row.name)
        on_hand = row.on_hand or 0
        if on_hand >= row.qty:
            meter = "full"
        elif on_hand * 2 >= row.qty:
            meter = "warn"
        else:
            meter = "low"
        unit = volumes.get(row.type_id) if volumes else None
        groups.setdefault(label, []).append(
            {
                "row": row,
                "label": label,
                "on_hand": on_hand,
                "pct": min(100, int(100 * on_hand / row.qty)) if row.qty else 0,
                "meter": meter,
                "gap": max(0, row.qty - on_hand),
                # #413: the move line's acquisition flavor — never the
                # market strings.
                "acquire": (
                    MOVE_ACQUIRE
                    if row.moved
                    else RAW_ACQUIRE.get(label, "Market")
                ),
                "t1": row.type_id in (t1_input_types or set()),
                "m3": row.qty * unit if unit is not None else None,
            }
        )
    return sorted(groups.items(), key=lambda item: (-len(item[1]), item[0]))


async def _blueprint_views(
    db: DbDep,
    chain: ChainResult,
    overlays: dict[int, InventionPlan] | None = None,
) -> dict:
    """The chain-wide blueprint overlay: the owned summary plus the
    exceptions (no original — missing entirely or BPC-only with the
    run-coverage shortfall), and the invention sources' own status
    (the owner's ask, 2026-12-25: a T2 invention consumes source-BPC
    runs, so whether the pool holds the source — ideally the BPO —
    is a requirement the overview states up front, never a fact that
    lands only with the full render's copy plan). `overlays` marks
    the exceptions the invention plan covers (acquired by invention,
    not the contract market) and names the sources to read."""
    nodes = sorted(chain.buildable_nodes, key=lambda n: n.name)
    owned = sum(1 for node in nodes if node.calc and node.calc.selected is not None)
    with_originals = sum(1 for node in nodes if node.calc and node.calc.has_original)
    exceptions = []
    for node in nodes:
        calc = node.calc
        if calc is None or calc.has_original:
            continue
        exceptions.append(
            {
                "node": node,
                "status": "missing" if calc.selected is None else "bpc",
                "invented": (overlays or {}).get(node.blueprint_type_id or 0) is not None,
                "shortfall": (
                    None
                    if calc.bpc_pool_runs is None
                    else max(0, (node.runs or 0) - calc.bpc_pool_runs)
                ),
            }
        )
    # The T2 sources (single-source recipes; relic grades carry no
    # source blueprint) — the shared invention-sources readout
    # (#513's extraction): one implementation behind the entry tier,
    # the calculated plan, and the saved plan's Blueprints tab.
    sources = await invention_source_views(db, overlays or {})
    return {
        "total": len(nodes),
        "owned": owned,
        "with_originals": with_originals,
        "invented_count": sum(1 for row in exceptions if row["invented"]),
        "exceptions": exceptions,
        "sources": sources,
        "sources_held": sum(1 for row in sources if row["held"]),
    }


async def _invention_views(
    db: DbDep,
    plan: ChainPlan,
    inventions: Mapping | None = None,
    invention_facility: RegistrationRow | None = None,
) -> list[dict]:
    """The invention plan section's rows, one per overlay: the overlay
    carries ids and numbers, this reads the names once (blueprint,
    source, datacores, siblings) and splits the T3 grade flavor (the
    chosen grade plus its alternatives — a T3 attempt targets one
    output, so grades are alternatives, never by-products).
    `inventions` is the wave view's keyed source-provision rows (the
    Copy → Invention demand — pool netting, BPCs, lead time), threaded
    from the schedule so the two readouts never disagree.
    `invention_facility` is #442's window read: the pinned invention
    facility (the caller's own resolution — invention, the copying
    fallback, manufacturing the last resort, mirroring the detail's
    pin chain so the two surfaces agree), whose hull and lab-family
    rig TE window each attempt; None reads the station baseline."""
    if not plan.invention_overlays:
        return []
    name_ids: set[int] = set()
    for overlay in plan.invention_overlays.values():
        name_ids.add(overlay.blueprint_type_id)
        name_ids.add(overlay.source.source_type_id)
        name_ids.update(sibling.product_type_id for sibling in overlay.source.siblings)
        if overlay.facts is not None:
            name_ids.update(m.type_id for m in overlay.facts.materials)
    names = await type_names(db, sorted(name_ids))

    def _name(type_id: int | None) -> str:
        return names.get(type_id or 0, f"#{type_id}")

    # #442's window: one attempt's duration at the run-in structure —
    # hull × the pool's best invention multiplier × the lab-family rig
    # TE — replacing the raw SDE a8 the column displayed before
    # (~2.7× reality at the live fit). The readout convention is the
    # copy readout's own: the pool's best, never a specific installer.
    participant_ids = [row.character_id for row in plan.participants]
    participant_levels = (
        await active_skill_levels(db, participant_ids)
        if participant_ids
        else {}
    )
    best_invention = min(
        (
            skill_time_multiplier("invention", sheet)
            for sheet in participant_levels.values()
        ),
        default=1.0,
    )
    window_structure = (
        invention_facility.structure_type if invention_facility else "station"
    )
    window_te = (
        lab_te_percent(
            invention_facility.rigs, invention_facility.security_class, "invention"
        )
        if invention_facility is not None
        else 0.0
    )

    def _window_seconds(overlay) -> int | None:
        if overlay.facts is None or not overlay.facts.duration_seconds:
            return None
        return invention_attempt_seconds(
            overlay.facts.duration_seconds,
            structure_type=window_structure,
            skill_multiplier=best_invention,
            lab_rig_te_percent=window_te,
        )

    rows = []
    for bp_type_id in sorted(plan.invention_overlays):
        overlay = plan.invention_overlays[bp_type_id]
        is_t3 = len(overlay.recipe.sources) > 1
        rows.append(
            {
                "overlay": overlay,
                "blueprint_name": _name(bp_type_id),
                "source_name": _name(overlay.source.source_type_id),
                "source_unit": "relic" if is_t3 else "BPC run",
                "source_units": "relics" if is_t3 else "BPC runs",
                "material_lines": [
                    (_name(type_id), quantity)
                    for type_id, quantity in overlay.expected_materials
                ],
                "sibling_lines": [
                    (_name(type_id), runs) for type_id, runs in overlay.expected_siblings
                ],
                "is_t3": is_t3,
                "provision": (inventions or {}).get(bp_type_id),
                "window_seconds": _window_seconds(overlay),
                "grade_alternatives": [
                    {
                        "name": _name(source.source_type_id),
                        "probability": source.probability,
                        "runs": source.runs_per_success,
                    }
                    for source in overlay.recipe.sources
                    if source.source_type_id != overlay.source.source_type_id
                ]
                if is_t3
                else [],
            }
        )
    return rows


def _missing_blueprint_types(chain) -> list[int]:
    """The chain's buildable nodes with no blueprint in the pool — the
    types the contract-backfill peek looks up."""
    return [
        node.blueprint_type_id
        for node in chain.buildable_nodes
        if node.calc is not None and node.calc.selected is None
    ]


# The per-family display labels (#436's readouts — the multiplies
# line and the bill-factors line share the vocabulary).
_FAMILY_LABELS = {
    "ship": "ships",
    "ship-capital": "capital ships",
    "drone": "drones",
    "component-advanced": "advanced components",
    "component-capital": "capital components",
    "reactor-composite": "composite reactions",
    "reactor-hybrid": "hybrid reactions",
    "reactor-biochemical": "biochemical reactions",
    "invention": "invention",
    "copy": "copying",
}


async def _rig_family_sizes(db: DbDep) -> dict[str, frozenset[str]]:
    """#438: the size classes a family's covering rigs come in,
    anywhere in the SDE — the structural half of the coverage read: a
    facility whose size class is absent here can NEVER cover the
    family (the Sotiyo/drones shape — no XL drone set exists in the
    game), which reads differently from a rig that exists but is not
    fitted."""
    universe = await rig_universe(db)
    sizes: dict[str, set[str]] = {}
    for fit in universe.values():
        for family in RIG_FAMILY_COVERAGE.get(fit.family, ()):
            sizes.setdefault(family, set()).add(fit.size)
    return {family: frozenset(sz) for family, sz in sizes.items()}


def _coverage_gaps(
    families: set[str],
    chosen: object | None,
    rows: Sequence[object],
    sizes: Mapping[str, frozenset[str]],
) -> list[dict]:
    """The pure coverage comparison (#438): per chain family the
    chosen facility leaves uncovered, the best alternative among the
    activity's other registrations (the strongest ME percent at its
    own security class) or the structural verdict when no rig of the
    facility's size class exists anywhere. Stations and
    no-selections read empty — the registry baseline needs no
    chip. PURE over the registration rows."""
    if chosen is None or structure_rig_size(chosen.structure_type) is None:
        return []
    chosen_factors = family_factors(chosen.rigs, chosen.security_class)
    gaps: list[dict] = []
    for family in sorted(families):
        if chosen_factors.get(family, (0.0, 0.0))[0] > 0:
            continue  # covered
        best: tuple[float, object] | None = None
        for row in rows:
            if row.registration_id == chosen.registration_id:
                continue
            if structure_rig_size(row.structure_type) is None:
                continue  # stations never chip
            me = family_factors(row.rigs, row.security_class).get(
                family, (0.0, 0.0)
            )[0]
            if me > 0 and (best is None or me > best[0]):
                best = (me, row)
        gaps.append(
            {
                "family": family,
                "label": _FAMILY_LABELS.get(family, family),
                "structural": (
                    structure_rig_size(chosen.structure_type)
                    not in sizes.get(family, frozenset())
                ),
                "alternative_name": (
                    best[1].structure_name if best is not None else None
                ),
                "alternative_me": best[0] if best is not None else None,
            }
        )
    gaps.sort(key=lambda gap: gap["label"])
    return gaps


async def _facility_coverage_view(
    db: DbDep,
    plan: ChainPlan | None,
    registrations: dict[str, list],
    chosen: dict[str, object | None],
) -> dict[str, list[dict]]:
    """#438 (the owner's idea from the #436 rounds): the per-activity
    coverage mismatch chips — when the selected facility leaves a
    family the chain builds uncovered, the selector says so at
    selection time, naming the best alternative. The families ride
    #436's own walk classifications (the product families of the
    manufacturing nodes, the reactor classes of the reaction nodes,
    the lab families of the chain's invention); the coverage reads
    the same `family_factors` the demand walk bills with."""
    if plan is None:
        return {}
    families: dict[str, set[str]] = {
        "manufacturing": set(),
        "reactions": set(),
    }
    for node in plan.chain.buildable_nodes:
        activity = SDE_ACTIVITY_KEYS.get(node.activity_id, "manufacturing")
        if activity == "reactions":
            family = plan.reactor_families.get(node.type_id)
        elif activity == "manufacturing":
            family = plan.product_families.get(node.type_id)
        else:
            continue
        if family is not None:
            families[activity].add(family)
    if plan.invention_overlays:
        families["invention"] = {"invention"}
        families["copying"] = {"copy"}
    if not any(families.values()):
        return {}
    sizes = await _rig_family_sizes(db)
    return {
        activity: _coverage_gaps(
            fams, chosen.get(activity), registrations[activity], sizes
        )
        for activity, fams in families.items()
        if fams and activity in registrations
    }


def _multiplies_lines(plan: ChainPlan, chosen: dict[str, object | None]) -> list[dict]:
    """The 'This plan multiplies' readout's computed slots, per walk
    activity with a chosen facility: the per-family rig and hull
    numbers behind the material, time, and install-cost math (#436:
    family-scoped — an uncovered family reads no discount, and the
    line says so)."""
    lines = []
    for activity in ("manufacturing", "reactions"):
        facility = chosen.get(activity)
        if facility is None:
            continue
        factors = family_factors(facility.rigs, facility.security_class)
        families_map = (
            plan.reactor_families if activity == "reactions" else plan.product_families
        )
        present: dict[str, None] = {}
        for node in plan.chain.buildable_nodes:
            if SDE_ACTIVITY_KEYS.get(node.activity_id, "manufacturing") != activity:
                continue
            family = families_map.get(node.type_id)
            if family is not None:
                present.setdefault(family)
        families = [
            {
                "label": _FAMILY_LABELS.get(family, family),
                "me": factors.get(family, (0.0, 0.0))[0],
                "te": factors.get(family, (0.0, 0.0))[1],
            }
            for family in present
        ]
        families.sort(key=lambda row: (row["me"] <= 0, -row["me"], row["label"]))
        lines.append(
            {
                "activity": activity,
                "activity_label": ACTIVITY_LABELS[activity],
                "facility": facility,
                "families": families,
                "hull_time": facility_time_multiplier(facility.structure_type, activity),
                "security": facility.security_class,
                "index": plan.chain.target_node.calc.install.system_index
                if activity == "manufacturing"
                else None,
            }
        )
    return lines


@router.get("/planner")
async def planner_page(
    request: Request,
    db: DbDep,
    target: int | None = None,
    qty: int = 1,
    owned: bool = False,
    me: int | None = None,
    te: int | None = None,
    from_plan: str = "",
):
    """The planner entry: search + target + participants + facilities +
    the sell-side market selector + the full-chain requirement tiers
    (blueprints, intermediates by phase, raw terminators by category) +
    the owned-copies overlay. `from_plan` is the Re-run fork context —
    carried into Calculate so a save from the visit supersedes that
    plan."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    qty = max(1, qty or 1)

    # Roster: the main's corporation scopes the member set (the
    # participants decision of record); other-corporation characters
    # are listed per plan.
    characters = (
        (await db.execute(select(Character).order_by(Character.name))).scalars().all()
    )
    main = next((c for c in characters if c.is_main), None)
    corp_id = main.corporation_id if main else None
    corp_name = None
    if corp_id is not None:
        corp_name = (
            await db.execute(
                select(UniverseCorporation.name).where(
                    UniverseCorporation.corporation_id == corp_id
                )
            )
        ).scalar_one_or_none()
    corp_members = [c for c in characters if c.corporation_id == corp_id]
    others = [c for c in characters if c.corporation_id != corp_id]

    participants, registrations, chosen, defaults = await planner_state(
        db, request.query_params
    )
    material_sources = parse_material_sources(request.query_params)
    buffer_sources = parse_buffer_sources(request.query_params)
    # The staging-home claims (issues #212/#244): optional, off by
    # default. A `home` ref naming a container another live plan owns
    # is stale or hand-built — that entry reads as dropped here and
    # the export guard drops it again; the fork's origin keeps its own
    # claims selectable.
    from_plan_id = int(from_plan) if from_plan.strip().isdigit() else None
    claims = await container_claims(db, exclude_plan_id=from_plan_id)
    owned_containers = parse_owned_containers(request.query_params)
    owned_containers = remember_homes(
        request,
        owned_containers,
        present=bool(request.query_params.getlist("home")),
    )
    owned_containers = {
        kind: item_id
        for kind, item_id in owned_containers.items()
        if item_id not in claims
    }
    market_hubs, market_chosen, market_default = await market_state(
        db, request.query_params
    )
    buy_market_chosen = await buy_market_state(
        db, request.query_params, market_chosen
    )

    # The target: an invalid id bounces to the bare planner (search
    # only offers catalog products, so this is a stale or hand-built
    # link, not a missing feature).
    plan: ChainPlan | None = None
    if target is not None:
        plan = await chain_plan(
            db,
            target_type_id=target,
            units=qty,
            participants=participants,
            facilities=chosen,
            me_override=me,
            te_override=te,
            material_sources=material_sources,
            buffer_sources=buffer_sources,
            # #212's exclusivity, extended to the BPC pool: another live
            # plan's claimed containers hold nothing for this plan's pool.
            claimed_container_ids=set(claims),
        )
        if plan is None:
            return RedirectResponse("/planner", status_code=302)

    # The target-count suggestion (#190): the realized sell rate
    # composed with the market's velocity — advisory beside the
    # stepper, never auto-applied (the count stays the owner's input).
    # #490: under the auto sell side the suggestion reads at the
    # RECOMMENDED hub — the same walk the calculated page's sale
    # block renders, so the two surfaces never disagree.
    suggestion_hub = market_chosen
    if (
        plan is not None
        and target is not None
        and market_chosen is not None
        and market_chosen.kind == AUTO_KIND
    ):
        rec = await sale_recommendation(db, market_hubs, target, qty or 1)
        suggestion_hub = rec.recommended.hub if rec.recommended else None
    sell_through = (
        await sell_through_view(db, corp_id, suggestion_hub, target)
        if plan is not None and target is not None and suggestion_hub is not None
        else None
    )

    state_query = state_qs(
        target,
        qty,
        participants,
        chosen,
        defaults,
        me,
        te,
        owned,
        material_sources,
        market=market_chosen,
        market_default=market_default,
        buy_market=buy_market_chosen,
        owned_containers=owned_containers,
        # #413: the staged buffer refs ride Calculate like the counted
        # selection — the entry page's ticks survive the hop to the
        # calculated page (the positional form above evaded the keyword
        # threading; the owner's live find, 2026-12-20).
        buffer_sources=buffer_sources,
    )
    labeled_sources = await _labeled_sources(db, plan)
    _apply_container_claims(labeled_sources, claims, set(owned_containers.values()))
    home_chips = _home_chip_views(request, owned_containers)
    # The Tier-1 peek: per missing blueprint, the synced contract
    # market's exact-contents matches (an unscanned market renders the
    # plain dead-end text instead). lp_types carries the synced offer
    # catalog's types for the LP-front gating flavor.
    backfill = {"synced": False, "peeks": {}, "matched": 0}
    lp_types: set[int] = set()
    if plan is not None:
        lp_types = await lp_offer_types(
            db, [node.blueprint_type_id for node in plan.chain.buildable_nodes]
        )
        backfill = await contract_backfill(db, _missing_blueprint_types(plan.chain))
    views = (
        _phase_views(
            plan.chain,
            lp_types,
            plan.invention_overlays,
            plan.t1_inputs,
            plan.t1_input_types,
        )
        if plan
        else []
    )
    # Calculate carries the fork context so a save from a Re-run visit
    # supersedes the source plan.
    calculate_href = "/planner/plan" + state_query
    if from_plan.strip().isdigit():
        calculate_href += f"{'&' if state_query else '?'}from_plan={int(from_plan)}"
    return templates.TemplateResponse(
        request,
        "planner.html",
        {
            "authenticated": True,
            "active": "planner",
            "catalog_count": await catalog_size(db),
            "target": target,
            "qty": qty,
            "owned": owned,
            "material_sources": material_sources,
            "buffer_sources": buffer_sources,
            "source_groups": _source_groups(labeled_sources),
            "container_claims": claims,
            # The selector's per-kind state (issue #244): the
            # radio groups render one per pinned facility kind, each
            # reading its own claim's checked state.
            "home_kinds": _home_kind_views(chosen),
            "owned_containers": owned_containers,
            "home_chips": home_chips,
            "me_override": me,
            "te_override": te,
            "plan": plan,
            "chain": plan.chain if plan else None,
            "phase_views": views,
            "intermediate_views": _intermediate_tier(views),
            "raw_groups": (_raw_groups(plan.chain, plan.t1_input_types) if plan else []),
            "blueprints": (
                await _blueprint_views(db, plan.chain, plan.invention_overlays)
                if plan
                else None
            ),
            "invention_overlays": plan.invention_overlays if plan else {},
            "multiplies": _multiplies_lines(plan, chosen) if plan else [],
            # #438: the per-activity coverage mismatch chips — the
            # selector's pre-calculation mirror of the multiplies
            # readout.
            "coverage": (
                await _facility_coverage_view(db, plan, registrations, chosen)
                if plan
                else {}
            ),
            "backfill": backfill,
            "calculate_href": calculate_href,
            "main": main,
            "corp_id": corp_id,
            "corp_name": corp_name,
            "corp_members": corp_members,
            "other_characters": others,
            "participants": participants,
            "registrations": registrations,
            "chosen": chosen,
            "defaults": defaults,
            "market_hubs": [
                {"id": hub.id, "label": hub_label(hub)} for hub in market_hubs
            ],
            "auto_buy_label": AUTO_BUY_LABEL,
            "auto_sell_label": AUTO_SELL_LABEL,
            "market_chosen": (
                {
                    "id": market_chosen.id,
                    "label": hub_label(market_chosen, sell=True),
                }
                if market_chosen
                else None
            ),
            "buy_market_chosen": (
                {"id": buy_market_chosen.id, "label": hub_label(buy_market_chosen)}
                if buy_market_chosen
                else None
            ),
            "market_default_id": market_default.id if market_default else "",
            "sell_through": sell_through,
            # #490: the hub the suggestion's velocity read at — the
            # recommended hub under auto, the pinned sell hub otherwise.
            "suggestion_hub_label": (
                hub_label(suggestion_hub) if suggestion_hub is not None else None
            ),
            "activities": ACTIVITIES,
            "activity_labels": ACTIVITY_LABELS,
            "structure_types": STRUCTURE_TYPES,
        },
    )


@router.get("/planner/search")
async def planner_search(request: Request, db: DbDep, q: str = "", owned: bool = False):
    """The autocomplete's JSON feed: catalog entries with the owned
    overlay counts the rows badge against. Every matching product
    returns (the 2026-12-06 review direction) — the dropdown scrolls —
    capped at SEARCH_RESULT_LIMIT with the cap stated in the footer so
    a broad two-character query reads as truncated, never complete."""
    if not is_authenticated(request):
        return JSONResponse({"entries": []}, status_code=403)
    entries = await search_catalog(
        db, q, limit=SEARCH_RESULT_LIMIT, owned_only=owned
    )
    return JSONResponse(
        {
            # The footer's truncation note reads this, not a magic
            # number mirrored in the page scripts.
            "capped": len(entries) == SEARCH_RESULT_LIMIT,
            "entries": [
                {
                    "type_id": entry.type_id,
                    "type_name": entry.type_name,
                    "group_name": entry.group_name,
                    "blueprint_type_id": entry.blueprint_type_id,
                    "blueprint_name": entry.blueprint_name,
                    "activity_label": entry.activity_label,
                    "products_per_run": entry.products_per_run,
                    "max_production_limit": entry.max_production_limit,
                    "owned_originals": entry.owned_originals,
                    "owned_copies": entry.owned_copies,
                }
                for entry in entries
            ]
        }
    )


def _assignment_flag(view, pool_key: str | None) -> str | None:
    """One character's flag on one node's pool: out-of-corp carries the
    distribution step; the remote verdicts name where they would need
    to be. A flag, never a gate (the never-silently-assigned rule)."""
    if view is None:
        return None
    if view.in_corp is False:
        return "out-of-corp"
    if pool_key is not None:
        reach = view.remote.get(pool_key)
        if reach is not None and reach.verdict != "same-system":
            return reach.verdict
    return None


async def _allocation_view(
    db: DbDep,
    *,
    resolved: ChainPlan,
    chosen: dict,
    mode: str,
    exclusions: dict[tuple[int, int], set[int]],
    href_for,
    sourced_out: set[tuple[int, int]] | None = None,
    shape_inputs: Mapping[tuple[int, int], object] | None = None,
    profit: float | None = None,
) -> tuple[dict, ChainAllocation]:
    """The deal's render state (M9 9b, folded into the Reverse chain's
    node rows at the owner's 2026-12-04 direction): the engine's
    suggestion over the resolved participants as per-node rows — the
    character chips (toggling re-deals the node), the assignment
    lines, the unassigned basis — keyed by the (type_id, phase) node
    unit, plus the mode control's links and the per-character loads
    (the Participants table's rollup columns) — and the engine's
    ChainAllocation itself, the input 9c's wave scheduler places.
    `href_for(mode, exclusions)` builds the /planner/plan query string
    for a hypothetical assignment state, so every chip is a working
    native link; the clicks ride planner.js's in-main swap (same page,
    kept scroll), and the whole page re-renders — the wall-time readout
    and the export form always agree with the deal shown.
    `sourced_out` (#211) drops the purchase-marked nodes from the
    deal — acquired, never installed — so the wall time and the
    assignment rows match what the export snapshots. `shape_inputs` +
    `profit` (#378) arm the posture calculator: the mode's threshold
    governs each slot-bound node's shape, and each row carries the
    choice's record (the profit-loss trade behind the jobs count)."""
    sourced_out = sourced_out or set()
    pool = [row.character_id for row in resolved.participants]
    names = {row.character_id: row.name for row in resolved.participants}
    main = (
        await db.execute(select(Character).where(Character.is_main))
    ).scalar_one_or_none()
    corporation_id = main.corporation_id if main is not None else None

    nodes = await chain_assignment_nodes(db, resolved.chain)
    nodes = [node for node in nodes if (node.type_id, node.phase) not in sourced_out]
    allocation = await suggest_allocation(
        db,
        nodes=nodes,
        character_ids=pool,
        mode=mode,
        corporation_id=corporation_id,
        exclusions=exclusions,
        shape_inputs=shape_inputs,
        profit=profit,
    )
    levels = await active_skill_levels(db, pool)
    # The flag vocabulary over the plan's facility systems (one BFS per
    # distinct system, no gates — the engine already gated per node).
    facility_systems: dict[str, int] = {}
    for pool_key, activity in (
        ("manufacturing", "manufacturing"),
        ("reaction", "reactions"),
    ):
        registration = chosen.get(activity)
        if registration is not None and registration.system_id is not None:
            facility_systems[pool_key] = registration.system_id
    eligibility = await assignment_eligibility(
        db,
        pool,
        [],
        plan_corporation_id=corporation_id,
        facility_systems=facility_systems,
    )

    by_split = {(split.type_id, split.phase): split for split in allocation.splits}
    phases: list[dict] = []
    for node in sorted(nodes, key=lambda n: n.phase):
        split = by_split[(node.type_id, node.phase)]
        pool_key = ACTIVITY_SLOT_POOLS.get(node.activity_id)
        current = exclusions.get((node.type_id, node.phase), set())
        chips = []
        other_chips = []
        for character_id in pool:
            view = eligibility.get(character_id)
            gaps = skill_gaps(levels.get(character_id, {}), list(node.requirements))
            available = view.assignment_available if view else False
            excluded = character_id in current
            if excluded:
                state = "excluded"
            elif not available or gaps:
                state = "ineligible"
            else:
                state = "included"
            toggled = current ^ {character_id}
            toggled_all = {key: set(value) for key, value in exclusions.items()}
            if toggled:
                toggled_all[(node.type_id, node.phase)] = toggled
            else:
                toggled_all.pop((node.type_id, node.phase), None)
            chip = {
                "character_id": character_id,
                "label": names.get(character_id, str(character_id)),
                "state": state,
                "flag": _assignment_flag(view, pool_key),
                "href": "/planner/plan" + href_for(mode, toggled_all),
                "title": (
                    f"missing {len(gaps)} required skill level(s)"
                    if gaps
                    else (
                        "Include in this node's split"
                        if excluded
                        else "Exclude from this node's split"
                    )
                ),
            }
            # The scale guard (the owner's 2026-12-04 direction): the
            # assigned chips ARE the deal and stay inline; everything
            # not in the split (excluded or ineligible) collects
            # behind the "+N more" disclosure past the threshold, so
            # a large roster never wraps every node row into walls of
            # chips.
            (chips if state == "included" else other_chips).append(chip)
        group = next((g for g in phases if g["phase"] == node.phase), None)
        if group is None:
            group = {"phase": node.phase, "rows": []}
            phases.append(group)
        shape_note = None
        shape_title = None
        if getattr(split, "shape", None) is not None:
            shape = split.shape
            if shape.free:
                shape_note = "free parallelism"
                shape_title = (
                    "Free parallelism — the shape's per-job roundings sum to "
                    "the fewest-jobs bill and it needs no new copies, so any "
                    "posture takes it."
                )
            elif shape.profit_loss is not None:
                shape_note = f"+{shape.profit_loss:.1%} profit"
                shape_title = (
                    f"The parallel shape spends {shape.profit_loss:.1%} of the "
                    "plan's profit on per-job rounding deltas"
                    + (
                        " and new BPCs"
                        if shape.delta_copy_cost
                        else ""
                    )
                    + " — the posture's threshold accepted it."
                )
            else:
                shape_note = "max parallelism"
                shape_title = (
                    "Throughput — maximum parallelism regardless of upfront "
                    "costs."
                )
        group["rows"].append(
            {
                "type_id": node.type_id,
                "phase": node.phase,
                "name": node.name,
                "jobs": split.jobs,
                "basis": split.basis,
                "shape_note": shape_note,
                "shape_title": shape_title,
                "chips": chips,
                "other_chips": other_chips,
                "collapse_others": len(other_chips) > INLINE_OTHER_CHIPS,
                "assignments": [
                    {
                        "name": names.get(row.character_id, str(row.character_id)),
                        "jobs": row.jobs,
                        "runs": row.runs,
                        "sizes": size_mix(row.run_sizes),
                    }
                    for row in split.assignments
                ],
            }
        )

    rollup = {}
    for character_id in pool:
        loads = allocation.per_character.get(character_id, {})
        rollup[character_id] = loads
    rows = {
        (row["type_id"], row["phase"]): row
        for group in phases
        for row in group["rows"]
    }
    view = {
        "mode": mode,
        "total_jobs": sum(split.jobs for split in allocation.splits),
        # The profit-vs-throughput slider (M9 9e; the balanced middle
        # went real with #378's computable threshold): three positions,
        # each a working link — the chip picks the profit-loss
        # threshold the shape calculator enforces per node (Profit:
        # free parallelism only; Balanced: the settings-tunable 5%;
        # Throughput: unconstrained), while the distribution half
        # keeps the engine's modes (Profit IS the efficiency
        # weighting; Balanced deals round-robin under its threshold).
        "mode_links": [
            {
                "key": key,
                "label": MODE_LABELS[key],
                "selected": mode == key,
                "href": "/planner/plan" + href_for(key, exclusions),
            }
            for key in ("efficiency", "balanced", "throughput")
        ],
        "rows": rows,
        "per_character": rollup,
    }
    return view, allocation


async def _calculated_waves_view(
    db: DbDep,
    *,
    resolved: ChainPlan,
    allocation,
    chosen: dict,
    views: list[dict],
    window_hours: int,
    href_for_window,  # choice -> the win chip's href (planner state)
    exclude_plan_id: int | None = None,
) -> dict | None:
    """The calculated page's wave surfaces (M9 9c): the current
    allocation placed by the scheduler at the viewed window, day 0
    (nothing has materialized yet), the chain's fresh gating as node
    readiness. The page renders the BAR only — the wall-time
    consequence of the deal, with the window chips beside it (the
    owner's workflow calls: the install cards are the rendered plan's
    execution output; the bar stays as tuning feedback)."""
    schedule = await schedule_chain(
        db,
        plan=resolved,
        allocation=allocation,
        window_hours=float(window_hours),
        exclude_plan_id=exclude_plan_id,
    )
    return await wave_surface_view(
        db,
        schedule=schedule,
        characters=[
            {"character_id": row.character_id, "name": row.name}
            for row in resolved.participants
        ],
        node_views={
            (entry["node"].type_id, view["phase"].phase): {
                "state": entry["state"],
                "gating": entry["gating"],
                "deliver_in": None,
            }
            for view in views
            for entry in view["nodes"]
        },
        phase_names={view["phase"].phase: view["name"] for view in views},
        facility_labels={
            pool: (
                chosen.get(activity).structure_name
                if chosen.get(activity) is not None
                else None
            )
            for pool, activity in (
                ("manufacturing", "manufacturing"),
                ("reaction", "reactions"),
            )
        },
        now_hours=0.0,
        window_chips=[
            {
                "key": choice,
                "label": window_label(choice),
                "selected": choice == window_hours,
                "href": href_for_window(choice),
                "title": window_chip_title(choice),
            }
            for choice in WINDOW_CHOICES
        ],
    )


@router.get("/planner/plan")
async def planner_plan_page(
    request: Request,
    db: DbDep,
    target: int | None = None,
    qty: int = 1,
    me: int | None = None,
    te: int | None = None,
    show_all: bool = Query(False, alias="all"),
    from_plan: str = "",
    decryptor: str = "",
    conf: float | None = None,
):
    """The calculated chain build plan (Calculate's destination): stat
    tiles and the wave bar (the wall-time consequence of the deal,
    with the login-window chips), the chain-flow strip, the phase tree
    with stage states AND the deal folded into its node rows (the
    distribution mode and wall-time readout in the tools strip, the
    per-node character chips and assignment lines on each row — the
    owner's 2026-12-04 fold), the invention plan (when the chain
    builds from invention-sourced blueprints — the decryptor and
    attempts-at-confidence selections land here as URL-state chips),
    the participants table (eligibility and load), the raw-material
    acquisition table with coverage meters (gaps-only by default), and
    the Save-plan export form (M6). `from_plan` is the Re-run fork
    context: the plan id a save from this page supersedes. An unknown
    `decryptor` or an out-of-range `conf` degrades to the default — a
    stale link re-resolves, never 500s."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    if target is None:
        return RedirectResponse("/planner", status_code=302)
    qty = max(1, qty or 1)
    participants, _registrations, chosen, defaults = await planner_state(
        db, request.query_params
    )
    material_sources = parse_material_sources(request.query_params)
    buffer_sources = parse_buffer_sources(request.query_params)
    assignment_mode, exclusions = parse_assignment_state(request.query_params)
    window_hours = parse_window_hours(request.query_params)
    # The pre-render Purchase⇄Build markings (#211): the calculated
    # page's URL state, keyed (type, phase) like the deal — purchase-
    # marked nodes are acquired wholesale, their build demand drops
    # out, and the markings flow into the export snapshot. #413's
    # type-keyed Move markings ride the same `mv` params dotless —
    # raw terminators and invention inputs satisfied from the staged
    # buffer, the flavor never a collapse.
    sourcing = parse_sourcing_state(request.query_params)
    raw_moves = parse_type_moves(request.query_params)
    cost_basis = parse_cost_basis(request.query_params)
    # The fork context rides every link (the acquisition toggle, the
    # back-to-planner link, Calculate's round trips) so a save from a
    # Re-run visit keeps its source plan; a fresh visit never carries
    # it and never touches siblings.
    fork_id = int(from_plan) if from_plan.strip().isdigit() else None
    # The staging-home claims (issues #212/#244): same rules as the
    # entry page — optional, off by default, a ref owned by another
    # live plan reads as a dropped entry, and the fork's origin keeps
    # its own claims.
    claims = await container_claims(db, exclude_plan_id=fork_id)
    owned_containers = parse_owned_containers(request.query_params)
    owned_containers = remember_homes(
        request,
        owned_containers,
        present=bool(request.query_params.getlist("home")),
    )
    owned_containers = {
        kind: item_id
        for kind, item_id in owned_containers.items()
        if item_id not in claims
    }
    _market_hubs, market_chosen, market_default = await market_state(
        db, request.query_params
    )
    buy_market_chosen = await buy_market_state(
        db, request.query_params, market_chosen
    )
    # #490: the ore basis is a pinned-market read (the buy hub's ore
    # books and the refiner's context); under an auto buy side it
    # disables with the why — the walk stands, never a guessed ore
    # path. A URL carrying basis=ore into auto degrades to ask, the
    # stale-link rule.
    ore_basis_available = not (
        buy_market_chosen is not None and buy_market_chosen.kind == AUTO_KIND
    )
    ore_basis_note = None
    if (
        not ore_basis_available
        and cost_basis is not None
        and cost_basis.mode == BASIS_ORE
    ):
        cost_basis = CostBasis(mode=BASIS_ASK)
        ore_basis_note = (
            "The ore basis needs a pinned buy market — the auto walk priced "
            "the minerals at their cheapest ask instead."
        )
    decryptor_name = decryptor if decryptor in DECRYPTORS else None
    confidence = conf if conf is not None and 0.0 < conf < 1.0 else None

    plan = await chain_plan(
        db,
        target_type_id=target,
        units=qty,
        participants=participants,
        facilities=chosen,
        me_override=me,
        te_override=te,
        material_sources=material_sources,
        buffer_sources=buffer_sources,
        decryptor=decryptor_name,
        invention_confidence=confidence,
        # #212's exclusivity, extended to the BPC pool: another live
            # plan's claimed containers hold nothing for this plan's pool.
            claimed_container_ids=set(claims),
    )
    if plan is None:
        return RedirectResponse("/planner", status_code=302)

    # The markings reshape the resolved chain before anything renders
    # (#211): the acquisition table, the economics' raw basis, and the
    # snapshot at export all read the amended chain — one truth, the
    # same amendment the export re-derives.
    marked = apply_sourcing_amendments(plan.chain, sourcing, raw_moves)

    def _state(decryptor=None, conf=None) -> str:
        return state_qs(
            target,
            qty,
            participants,
            chosen,
            defaults,
            me,
            te,
            material_sources=material_sources,
            buffer_sources=buffer_sources,
            market=market_chosen,
            market_default=market_default,
            buy_market=buy_market_chosen,
            decryptor=decryptor,
            conf=conf,
            assignment_mode=assignment_mode,
            exclusions=exclusions,
            window_hours=window_hours,
            owned_containers=owned_containers,
            sourcing=sourcing,
            raw_moves=raw_moves,
        )

    def _href_for(mode, node_exclusions) -> str:
        query = state_qs(
            target,
            qty,
            participants,
            chosen,
            defaults,
            me,
            te,
            material_sources=material_sources,
            buffer_sources=buffer_sources,
            market=market_chosen,
            market_default=market_default,
            buy_market=buy_market_chosen,
            decryptor=decryptor_name,
            conf=confidence,
            assignment_mode=mode,
            exclusions=node_exclusions,
            window_hours=window_hours,
            owned_containers=owned_containers,
            sourcing=sourcing,
            raw_moves=raw_moves,
        )
        # The fork context rides every link (a save from a Re-run visit
        # keeps its source plan) — the assignment chips included.
        if fork_id:
            query += f"{'&' if query else '?'}from_plan={fork_id}"
        return query

    # The fork context rides every link (the acquisition toggle, the
    # back-to-planner link, Calculate's round trips) so a save from a
    # Re-run visit keeps its source plan; a fresh visit never carries
    # it and never touches siblings.
    state_query = _state(decryptor_name, confidence)
    fork_qs = f"{'&' if state_query else '?'}from_plan={fork_id}" if fork_id else ""
    # The economics walk runs BEFORE the deal (#378): its profit is
    # the shape calculator's threshold denominator and its quotes are
    # the deltas' price basis — the same numbers the Market panel
    # renders, so the posture's choices price exactly as the readout.
    economics = await chain_plan_economics(
        db,
        plan,
        market_chosen,
        basis=cost_basis,
        buy_hub=buy_market_chosen,
        sourcing=sourcing,
        hubs=_market_hubs,
    )
    main_corporation_id = (
        await db.execute(
            select(Character.corporation_id).where(Character.is_main)
        )
    ).scalar_one_or_none()
    shape_inputs = await build_shape_inputs(
        db,
        chain=plan.chain,
        facilities=chosen,
        unit_prices=(economics.unit_prices if economics is not None else {}),
        corporation_id=main_corporation_id,
        participant_ids=[row.character_id for row in plan.participants],
    )
    allocation_view, allocation = await _allocation_view(
        db,
        resolved=plan,
        chosen=chosen,
        mode=assignment_mode,
        exclusions=exclusions,
        href_for=_href_for,
        sourced_out=marked,
        shape_inputs=shape_inputs,
        profit=(economics.profit if economics is not None else None),
    )
    base_href = "/planner/plan" + state_query + fork_qs
    toggle_href = (
        base_href if show_all else base_href + ("&all=1" if state_query else "?all=1")
    )

    # The invention plan's chip rows: each chip's link carries the
    # plan state minus the dimension the chip sets (a selection
    # replaces, never duplicates). Decryptor chips render only for T2
    # chains — relic grades have no decryptor slot. Each chip's hover
    # title carries the simple overview (the applied p and the BPC's
    # ME/TE/runs), read from one reference recipe — the target's when
    # it invents, else the first T2 overlay — and a chip with enough
    # owned stock for its own attempt count reads green.
    confidence_used = (
        confidence if confidence is not None else INVENTION_CONFIDENCE_DEFAULT
    )
    has_t2 = any(
        len(overlay.recipe.sources) == 1 for overlay in plan.invention_overlays.values()
    )
    decryptor_chips = []
    if plan.invention_overlays and has_t2:
        chip_base = "/planner/plan" + _state(conf=confidence) + fork_qs

        def _chip(base: str, key: str, value: str) -> str:
            return f"{base}{'&' if '?' in base else '?'}{key}={quote(value)}"

        t2_overlays = [
            overlay
            for overlay in plan.invention_overlays.values()
            if len(overlay.recipe.sources) == 1
        ]
        reference = (
            plan.invention_overlays.get(plan.chain.target_node.blueprint_type_id or 0)
            or t2_overlays[0]
        )
        plain = invented_blueprint(reference.source.runs_per_success, None)
        decryptor_chips = [
            {
                "label": "No decryptor",
                "href": chip_base,
                "selected": decryptor_name is None,
                "title": (
                    f"p {reference.source.probability:.2f} ·"
                    f" BPC ME {plain.me} / TE {plain.te} / {plain.runs} runs"
                ),
                "stocked": False,
                "count": None,
            }
        ]
        for name, decryptor in DECRYPTORS.items():
            stats = invented_blueprint(reference.source.runs_per_success, decryptor)
            p_eff = effective_probability(reference.source.probability, decryptor)
            needed = attempts_for_confidence(
                reference.successes_needed, p_eff, confidence_used
            )
            owned = plan.decryptor_stock.get(decryptor.type_id, 0)
            decryptor_chips.append(
                {
                    "label": name,
                    "href": _chip(chip_base, "decryptor", name),
                    "selected": decryptor_name == name,
                    "title": (
                        f"p {reference.source.probability:.2f} → {p_eff:.2f} ·"
                        f" BPC ME {stats.me} / TE {stats.te} / {stats.runs} runs ·"
                        f" {needed} attempts"
                    ),
                    "stocked": owned >= needed,
                    "count": owned or None,
                }
            )
    conf_chips = []
    if plan.invention_overlays:
        chip_base = "/planner/plan" + _state(decryptor_name) + fork_qs
        conf_chips = [
            {
                "label": f"{int(level * 100)}%",
                "href": (
                    chip_base
                    if abs(level - INVENTION_CONFIDENCE_DEFAULT) < 1e-9
                    else f"{chip_base}{'&' if '?' in chip_base else '?'}conf={level}"
                ),
                "selected": (
                    confidence is None
                    and abs(level - INVENTION_CONFIDENCE_DEFAULT) < 1e-9
                )
                or (confidence is not None and abs(confidence - level) < 1e-9),
            }
            for level in (0.80, 0.90, 0.95)
        ]
    labeled_sources = await _labeled_sources(db, plan)
    _apply_container_claims(labeled_sources, claims, set(owned_containers.values()))
    home_chips = _home_chip_views(request, owned_containers)
    raw_groups = _raw_groups(
        plan.chain,
        plan.t1_input_types,
        await unit_volumes(db, {row.type_id for row in plan.chain.raw_totals}),
    )
    covered_count = sum(
        1 for _label, rows in raw_groups for row in rows if row["meter"] == "full"
    )
    # The haul-sizing total (owner direction 2026-12-14): the visible
    # rows' requirement volume — gaps-only sums the short rows'
    # freight, show-all the whole bill.
    visible_m3 = sum(
        row["m3"] or 0
        for _label, rows in raw_groups
        for row in rows
        if show_all or row["meter"] != "full"
    )
    target_node = plan.chain.target_node
    # The LP acquisition front: when the target's blueprint is
    # LP-store-only and none is owned, the acquisition table reads the
    # pooled participants' loyalty balances against the pinned offers.
    lp_view = None
    if target_node.calc is not None and target_node.calc.selected is None:
        lp_view = await lp_acquisition(
            db,
            target_node.blueprint_type_id or 0,
            [row.character_id for row in plan.participants],
            target_node.runs or 0,
        )
    # The plan-time contract-availability window (the M6-deferred
    # fallback): per missing blueprint, the synced contract market's
    # exact-contents matches. lp_types carries the synced offer
    # catalog's types for the LP-front gating flavor.
    lp_types = await lp_offer_types(
        db, [node.blueprint_type_id for node in plan.chain.buildable_nodes]
    )
    backfill = await contract_backfill(db, _missing_blueprint_types(plan.chain))
    views = _phase_views(
        plan.chain,
        lp_types,
        plan.invention_overlays,
        plan.t1_inputs,
        plan.t1_input_types,
    )
    # The wave bar (M9 9c): the deal's wall-time consequence, computed
    # at the current URL state — the window chips ride its header as
    # planner state (the mode-control precedent; the owner's call to
    # keep the bar as tuning feedback while the install cards stay
    # rendered-plan-only).
    def _win_href(choice: int) -> str:
        query = state_qs(
            target,
            qty,
            participants,
            chosen,
            defaults,
            me,
            te,
            material_sources=material_sources,
            buffer_sources=buffer_sources,
            market=market_chosen,
            market_default=market_default,
            buy_market=buy_market_chosen,
            decryptor=decryptor_name,
            conf=confidence,
            assignment_mode=assignment_mode,
            exclusions=exclusions,
            window_hours=choice,
            sourcing=sourcing,
            raw_moves=raw_moves,
        )
        return "/planner/plan" + query + fork_qs

    waves_view = await _calculated_waves_view(
        db,
        resolved=plan,
        allocation=allocation,
        chosen=chosen,
        views=views,
        window_hours=window_hours,
        href_for_window=_win_href,
        exclude_plan_id=fork_id,
    )

    def _sourcing_href(
        new_sourcing: dict[tuple[int, int], str],
        new_raw_moves: set[int] | None = None,
    ) -> str:
        """The calculated page's own query at a hypothetical marking
        set (#211): every chip is a working native link — the deal
        chips' pattern, the whole page re-rendering per click. The
        type-keyed Move set defaults to the page's current one (#413):
        a node chip never disturbs the raw-line markings, and
        _raw_move_href below owns the reverse direction."""
        return "/planner/plan" + state_qs(
            target,
            qty,
            participants,
            chosen,
            defaults,
            me,
            te,
            material_sources=material_sources,
            buffer_sources=buffer_sources,
            market=market_chosen,
            market_default=market_default,
            buy_market=buy_market_chosen,
            decryptor=decryptor_name,
            conf=confidence,
            assignment_mode=assignment_mode,
            exclusions=exclusions,
            window_hours=window_hours,
            owned_containers=owned_containers,
            sourcing=new_sourcing,
            raw_moves=(
                raw_moves if new_raw_moves is None else new_raw_moves
            ),
        ) + fork_qs

    def _raw_move_href(new_raw_moves: set[int]) -> str:
        """The type-keyed Move chips' href (#413): the node markings
        stay as they are — the two state dimensions flip
        independently, each chip's link carrying the other's current
        set."""
        return _sourcing_href(sourcing, new_raw_moves)

    market_panel = (
        market_panel_view(
            plan.chain,
            economics,
            {view["phase"].phase: view["name"] for view in views},
            from_zero=True,
        )
        if economics is not None
        else None
    )
    if market_panel:
        # The verdict rows become actionable pre-render (#211): each
        # row carries its authoritative chip state as a URL toggle
        # (marking/unmarking re-renders the whole page — the same
        # self-applying pattern the assignment chips use), and the
        # panel's bulk chips flip the set. The honest gate mirrors the
        # detail's: the apply chip counts still-Build, non-target
        # nodes whose verdict says Buy — never the target, never the
        # raw-gap rows' facts. The target never appears as a verdict
        # row (market_panel_view's rule), so every row is flippable.
        buy_keys = {
            (verdict.type_id, verdict.phase)
            for verdict in economics.verdicts
            if verdict.verdict == "buy"
        }
        target_key = (target_node.type_id, target_node.phase)
        for group in market_panel["groups"]:
            for row in group["rows"]:
                key = (row["type_id"], row["phase"])
                row["marked"] = "purchase" if key in marked else "build"
                row["toggle_href"] = _sourcing_href(
                    {k: v for k, v in sourcing.items() if k != key}
                    if key in marked
                    else {**sourcing, key: "purchase"}
                )
        market_panel["marked_count"] = len(marked)
        market_panel["flippable_verdicts"] = sum(
            1
            for node in plan.chain.buildable_nodes
            if (node.type_id, node.phase) in buy_keys
            and (node.type_id, node.phase) not in marked
            and not node.is_target
        )
        market_panel["apply_href"] = _sourcing_href(
            {
                **sourcing,
                **{
                    key: "purchase"
                    for key in buy_keys
                    if key not in marked and key != target_key
                },
            }
        )
        market_panel["reset_href"] = _sourcing_href({})
        # #413's type-keyed moves on the raw-gap rows: a move-marked
        # line's gap is satisfied from the staged buffer, never bought
        # — the row's chip reads the move flavor so the panel never
        # says "buy this" for a line nothing buys (the price fact
        # stays: as-if-purchased at the hub).
        for row in market_panel["raw_rows"]:
            row["moved"] = row["type_id"] in raw_moves
    # The ISK-per-wall-hour readout (the owner's 2026-12-04 direction):
    # the from-zero profit against the wave-scheduled wall time — the
    # profitability rate of the plan as designed, moving with every
    # tuning choice (participants, distribution, window).
    isk_per_hour = (
        market_panel["profit"] / waves_view["end_hours"]
        if market_panel
        and market_panel.get("profit") is not None
        and waves_view
        and waves_view["end_hours"] > 0
        else None
    )
    avg_prices = await adjusted_prices(db, [row.type_id for row in plan.chain.raw_totals])
    # #413's Move verdict on the Reverse chain: each node row carries
    # the staged buffer's availability and the working-native Move
    # chip — offered when the buffer covers the node's output (the
    # partial case reads the availability with no chip), the marked
    # state rendering the release. The _sourcing_href pattern: every
    # chip re-renders the page; the marking pins at export.
    for view in views:
        for entry in view["nodes"]:
            node = entry["node"]
            entry["buffer_qty"] = plan.buffer_stock.get(node.type_id, 0)
            key = (node.type_id, view["phase"].phase)
            entry["move_marked"] = sourcing.get(key) == "move"
            if entry["move_marked"]:
                entry["move_href"] = _sourcing_href(
                    {k: v for k, v in sourcing.items() if k != key}
                )
            elif entry["buffer_qty"] >= (node.qty or 0):
                entry["move_href"] = _sourcing_href({**sourcing, key: "move"})
            else:
                entry["move_href"] = None
    # #413's Move verdict on the raw terminators (the type-keyed half):
    # each acquisition-table line carries the staged buffer's count and
    # the working-native Move chip — offered at full buffer coverage
    # (the node-level rule; a partial buffer keeps the where-to-find
    # hint as the read), the marked state rendering the release. The
    # marking is a FLAVOR: the requirement and its meter never change,
    # only the acquire path — nothing buys a move. A node-marked line
    # (purchase or move) never carries the type chip — its action lives
    # on its node row, the Reverse chain chips.
    node_marked_types = {key[0] for key in marked}
    for _label, group_rows in raw_groups:
        for row in group_rows:
            type_id = row["row"].type_id
            row["buffer_qty"] = plan.buffer_stock.get(type_id, 0)
            if type_id in node_marked_types or row["row"].purchase:
                row["move_marked"] = False
                row["move_href"] = None
                continue
            row["move_marked"] = type_id in raw_moves
            if row["move_marked"]:
                row["move_href"] = _raw_move_href(raw_moves - {type_id})
            elif row["buffer_qty"] >= row["row"].qty > 0:
                row["move_href"] = _raw_move_href(raw_moves | {type_id})
            else:
                row["move_href"] = None
    # The bulk Move sweep (the owner's single-sweep ask, 2026-12-20):
    # one chip marks every unmarked build node the staged buffer fully
    # covers — never the target (#211's bulk rule). With moves marked
    # the chip flips to the release, the Market panel's bulk pattern.
    move_bulk_keys = {
        (entry["node"].type_id, view["phase"].phase)
        for view in views
        for entry in view["nodes"]
        if not entry["node"].is_target
        and (entry["node"].qty or 0) > 0
        and sourcing.get((entry["node"].type_id, view["phase"].phase)) is None
        and entry["buffer_qty"] >= (entry["node"].qty or 0)
    }
    move_marked_keys = {k for k, v in sourcing.items() if v == "move"}
    if move_marked_keys:
        move_bulk = {
            "label": f"Release moves ({len(move_marked_keys)})",
            "href": _sourcing_href(
                {k: v for k, v in sourcing.items() if v != "move"}
            ),
            "title": (
                "Release every move-marked node back to Build — their raw "
                "demands return to the acquisition table and the deal takes "
                "them again. The per-node chips stay individually "
                "flippable afterwards."
            ),
        }
    elif move_bulk_keys:
        move_bulk = {
            "label": f"Move all from buffer ({len(move_bulk_keys)})",
            "href": _sourcing_href(
                {**sourcing, **{key: "move" for key in move_bulk_keys}}
            ),
            "title": (
                "Mark every node the staged buffers fully cover as Move "
                "from buffer — the requirements are satisfied by moving "
                "stock into the input homes; nothing builds, nothing "
                "buys, and the ledger bills each at the hub's ask walk. "
                "Never the target; partially-covered nodes stay Build. "
                "The per-node chips stay individually flippable "
                "afterwards."
            ),
        }
    else:
        move_bulk = None
    # The raw-line bulk twin (the 2026-12-26 owner find, #524's
    # review): the per-line Move chips' one-shot equal on the
    # calculated page — every unmarked, buffer-covered raw line
    # flips in one link, the node bulk's own pattern and flip: with
    # marked lines the chip reads the release. Node-marked and
    # purchase lines never join (their action lives elsewhere); a
    # partial buffer keeps its hint.
    raw_move_marked = {
        row["row"].type_id
        for _label, group_rows in raw_groups
        for row in group_rows
        if row.get("move_marked")
    }
    raw_move_offerable = {
        row["row"].type_id
        for _label, group_rows in raw_groups
        for row in group_rows
        if row.get("move_href") and not row.get("move_marked")
    }
    if raw_move_marked:
        raw_move_bulk = {
            "label": f"Release raw moves ({len(raw_move_marked)})",
            "href": _raw_move_href(raw_moves - raw_move_marked),
            "title": (
                "Release every move-marked raw line back to the market — "
                "their lines rejoin the buy list and the ledger's "
                "as-if-purchased imputation drops. The per-line chips "
                "stay individually flippable afterwards."
            ),
        }
    elif raw_move_offerable:
        raw_move_bulk = {
            "label": f"Move all from buffer ({len(raw_move_offerable)})",
            "href": _raw_move_href(raw_moves | raw_move_offerable),
            "title": (
                "Mark every raw line the staged buffers fully cover as "
                "moving-from-buffer — the requirements are satisfied by "
                "moving stock into the input homes; nothing buys a move, "
                "and the ledger bills each as-if-purchased at the hub's "
                "ask walk. Partially-covered lines keep their hints; the "
                "per-line chips stay individually flippable afterwards."
            ),
        }
    else:
        raw_move_bulk = None
    # The Target gate chips: each participant's missing-skill list
    # bounded to the inline budget, the rest behind the "…X more"
    # training link — the nowrap badge with an unbounded list is what
    # stretched the participants table past its card.
    gate_chips = {
        row.character_id: gate_chip(row.missing_target_skills)
        for row in plan.participants
    }
    return templates.TemplateResponse(
        request,
        "plan.html",
        {
            "authenticated": True,
            "active": "planner",
            "plan": plan,
            "chain": plan.chain,
            "phase_views": views,
            "move_bulk": move_bulk,
            "raw_move_bulk": raw_move_bulk,
            "raw_groups": raw_groups,
            "covered_count": covered_count,
            "blueprints": await _blueprint_views(
                db, plan.chain, plan.invention_overlays
            ),
            # #442's window facility: the invention pin first, then the
            # copying fallback, manufacturing the last resort — the
            # detail's invention_facility_pin chain mirrored, so the
            # calculated page's windows and the exported detail's
            # never disagree.
            "invention_views": await _invention_views(
                db,
                plan,
                (waves_view or {}).get("inventions_by_blueprint"),
                invention_facility=(
                    chosen.get("invention")
                    or chosen.get("copying")
                    or chosen.get("manufacturing")
                ),
            ),
            "decryptor_chips": decryptor_chips,
            "conf_chips": conf_chips,
            "t1_inputs": plan.t1_inputs,
            "market_panel": market_panel,
            "avg_prices": avg_prices,
            "market_hubs": [
                {"id": hub.id, "label": hub_label(hub)} for hub in _market_hubs
            ],
            "auto_buy_label": AUTO_BUY_LABEL,
            "auto_sell_label": AUTO_SELL_LABEL,
            "market_chosen_label": (
                hub_label(market_chosen, sell=True) if market_chosen else None
            ),
            "market_chosen_id": (market_chosen.id if market_chosen else None),
            "buy_market_label": (
                hub_label(buy_market_chosen) if buy_market_chosen else None
            ),
            "market_default_id": market_default.id if market_default else "",
            "cost_basis": cost_basis,
            "cost_basis_label": cost_basis_label(cost_basis),
            "ore_basis_available": ore_basis_available,
            "ore_basis_note": ore_basis_note,
            "show_all": show_all,
            "visible_m3": visible_m3,
            "toggle_href": toggle_href,
            "planner_href": "/planner" + state_query + fork_qs,
            "qty": qty,
            "market_label": (
                hub_label(market_chosen, sell=True) if market_chosen else None
            ),
            "material_sources": material_sources,
            "buffer_sources": buffer_sources,
            # The plan-setup summary line (the owner's workflow-review
            # call: the calculated page is where you confirm the
            # planning inputs before committing — build locations,
            # participants, sources, and market read in one line, with
            # the entry one click away for adjustments).
            "setup_facilities": [
                {"label": ACTIVITY_LABELS[activity], "name": row.structure_name}
                for activity in ACTIVITIES
                if (row := chosen.get(activity)) is not None
            ],
            "source_groups": _source_groups(labeled_sources),
            "container_claims": claims,
            # The selector's per-kind state (issue #244): the
            # radio groups render one per pinned facility kind, each
            # reading its own claim's checked state.
            "home_kinds": _home_kind_views(chosen),
            "owned_containers": owned_containers,
            "home_chips": home_chips,
            "stock_lines": _stock_lines(plan, labeled_sources),
            "me_override": me,
            "te_override": te,
            # The export form: the URL state as hidden fields, the
            # prefilled default name, and the fork context.
            "export_pairs": state_pairs(
                target,
                qty,
                participants,
                chosen,
                defaults,
                me,
                te,
                material_sources=material_sources,
                buffer_sources=buffer_sources,
                market=market_chosen,
                market_default=market_default,
                buy_market=buy_market_chosen,
                decryptor=decryptor_name,
                conf=confidence,
                assignment_mode=assignment_mode,
                exclusions=exclusions,
                window_hours=window_hours,
                owned_containers=owned_containers,
                sourcing=sourcing,
                raw_moves=raw_moves,
            ),
            "default_plan_name": f"{target_node.name} ×{qty:,}",
            "from_plan": fork_id,
            "allocation": allocation_view,
            "gate_chips": gate_chips,
            "waves": waves_view,
            "isk_per_hour": isk_per_hour,
            "lp_view": lp_view,
            "backfill": backfill,
        },
    )
