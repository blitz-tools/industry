"""Plans section (M6): the plan of record's surfaces — the list, the
detail with live progress (the refresh tick materializes availability,
correlation, and delivery; renders stay DB-pure), the export POST, the
state-machine controls (Activate, Abandon), the Purchase⇄Build
markings (chips, phase-bulk, the fresh-gate lock), the multibuy export,
and the plan-shaping redirects. Conventions follow the structures
routes (one form, 303 redirects, the server validates everything)."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from urllib.parse import urlencode

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from markupsafe import Markup
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..analysis import chain_plan_economics
from ..assignment import chain_assignment_nodes, mode_label, suggest_allocation
from ..charts import projection_sparkline
from ..db import utc_now
from ..deps import DbDep, EsiDep, is_authenticated
from ..esi.assets import (
    KIND_CHAR_BLUEPRINTS,
    KIND_CORP_ASSETS,
    KIND_CORP_BLUEPRINTS,
    OWNER_CHARACTER,
    OWNER_CORPORATION,
    sync_all_characters,
    sync_corporation,
)
from ..esi.client import ESIClient
from ..esi.universe import UniverseResolver
from ..facilities import RIG_FAMILY_COVERAGE, default_refinery
from ..gantt import gantt_view
from ..hauling import (
    PlanDemand,
    anchor_chip_links,
    anchored_bill_view,
    combined_bill_view,
    market_chip_links,
    material_buy_gaps,
    ore_recomposed_gaps,
    parse_anchor_choice,
    parse_market_selection,
    pickup_map,
    prune_pickups,
    remember_anchor,
    remember_markets,
    route_view,
    stack_demands,
)
from ..industry import (
    ACTIVITY_LABELS,
    JOB_STATUS_CLASSES,
    material_source_stock,
    product_families,
    reactor_families,
    select_material_sources,
    type_names,
)
from ..invention import DECRYPTORS
from ..invention_loop import (
    cancel_pending_rearm,
    decide_loop,
    invention_consumed,
    invention_current_bill,
    invention_loop_view,
    read_loops,
)
from ..lifecycle import (
    market_drift,
    record_calculation_reading,
    settled_verdicts,
    unread_notification_counts,
    unread_notifications,
)
from ..locations import LocationSpec, location_paths
from ..markets import (
    buy_market_state,
    cost_basis_label,
    cost_basis_pairs,
    hub_label,
    hub_rows,
    market_state,
    parse_cost_basis,
)
from ..models import (
    AssetSync,
    BuildPlan,
    BuildPlanAssignment,
    BuildPlanJob,
    BuildPlanMaterial,
    BuildPlanNode,
    BuildPlanNotification,
    Character,
    Contract,
    ContractItem,
    HaulingPickup,
    IndustryJob,
    Structure,
    UniverseLocation,
)
from ..paging import pager_entries
from ..planner import (
    SDE_ACTIVITY_KEYS,
    chain_plan,
    facility_material_multiplier,
    job_split_overrides,
    pinned_family_factors,
    pinned_rig_fits,
)
from ..plans import (
    ACTIVITY_RECONCILE,
    BULK_ACTION_SOURCES,
    CLAIMABLE_STATUSES,
    HOME_KIND_LABELS,
    HOME_KINDS,
    MOVE_ACQUIRE,
    ORE_MINERALS_LABELS,
    ORE_MINERALS_ORE,
    ORE_STATION,
    RAW_ACQUIRE,
    WORKING_STATUSES,
    JobClaim,
    _plan_refs,
    apply_sourcing_math,
    assets_synced_at,
    blueprint_roster_view,
    container_claims,
    container_label,
    contract_backfill,
    gate_chip,
    gating_text,
    invention_facility_pin,
    invention_input_routes,
    invention_inputs_body,
    invention_source_views,
    invention_structure_name,
    job_sync_rows,
    lp_acquisition,
    lp_offer_types,
    material_categories,
    material_groups,
    necessary_nodes,
    node_home_map,
    ore_context_blob,
    ore_panel_view,
    ore_view_pairs,
    parse_assignment_state,
    parse_buffer_sources,
    parse_invention_export,
    parse_material_sources,
    parse_ore_view,
    parse_owned_containers,
    parse_sourcing_state,
    parse_type_moves,
    parse_window_hours,
    phase_views,
    pinned_ore_view,
    plan_buffer_view,
    plan_consumed,
    plan_homes,
    plan_job_views,
    plan_market_view,
    plan_multibuy_body,
    plan_read,
    plan_sources_view,
    plan_verdict_purchases,
    planner_state,
    plans_overview,
    pool_badge,
    pool_blueprints_for_types,
    raw_label,
    read_source_pin,
    refresh_job_claims,
    refresh_plan,
    remember_homes,
    snapshot_plan,
    stage_text,
    stamp_build_complete,
    state_qs,
    status_badge,
    stock_gap_meters,
    type_facility_routes,
    unit_volumes,
)
from ..presence import (
    POST_BUILD_STATUSES,
    market_presence_view,
    markets_to_target_types,
    plan_break_even_floor,
    plan_sold_counts,
    sales_projection,
)
from ..scheduler import (
    MISSING,
    cached_derivation,
    invalidate_plan_schedule,
    schedule_plan,
    store_derivation,
)
from ..shapes import (
    CONVERGE_MAX_PASSES,
    allocation_shapes,
    billed_shapes_match,
    build_shape_inputs,
)
from ..sync_now import spawn_sync
from ..templates import templates
from ..wallet import realized_ledger, recent_unassociated_entries
from ..wave_views import (
    active_copy_progress,
    bar_surface,
    observed_wall,
    plan_observation,
    wave_surface_view,
)

router = APIRouter()


def _int_field(form, key: str) -> int | None:
    """A form field as a non-negative int, None when absent or not a
    number (the server never trusts form construction)."""
    raw = (form.get(key) or "").strip()
    return int(raw) if raw.isdigit() else None


def _tag_page(request: Request) -> int:
    """The tagging offers' pager view param (`tag_page`, 1-based):
    garbage and absence read page 1 — the offers are a view, never a
    mutation."""
    raw = (request.query_params.get("tag_page") or "").strip()
    return int(raw) if raw.isdigit() and int(raw) >= 1 else 1


# The detail page's first tab — Reverse chain, the loading default.
DETAIL_TAB_DEFAULT = "chain"


def _detail_default_tab(plan: BuildPlan) -> str:
    """The detail's loading default (#387 slice 3): from sales onward
    the Market tab leads — the money-forward detail (the realized
    ledger and the sell-down readout are the point of the plan);
    the chain otherwise. The tab strip's href builder and every
    action redirect compare against THIS, so an explicit chain tab
    on a sales plan survives the round trip."""
    return "market" if plan.status in POST_BUILD_STATUSES else DETAIL_TAB_DEFAULT

# The refresh outcome's failure states as fixed display text (the soak's
# 2026-12-08 finding: a sync that cannot run must never read the same as
# a stale one). "ok" renders the success notice instead; the same map
# labels a persistently-failed corporation sync on the detail's header.
SYNC_STATE_TEXT = {
    "no-main": "no main character is selected",
    "no-roles": "the main holds no Director/CEO role",
    "no-scope": "the token lacks the corporation-assets scope",
    "reauth": "the main character needs re-authing",
    "error": "the sync errored — see Admin → Observability",
}


def _form_tab(form) -> str | None:
    """A marking form's tab field (the land-where-you-acted rule's tab
    half): the panel the viewer acted from, None when the form is a
    stale page that predates the tabs. The detail render validates the
    value — an unknown key falls back to the first tab, never errors."""
    raw = (form.get("tab") or "").strip()
    return raw or None


def _detail_tab_href(
    base_href: str, key: str, show_all: bool, basis, default_key: str
) -> str:
    """One tab link: the viewed state rides (the cost-basis
    ride-along rule), the tab param prepends — except the loading
    default's key, which serializes to nothing (absence-means-default
    keeps links honest; for a sales plan that default is the Market
    tab, #387 slice 3)."""
    pairs = [] if key == default_key else [("tab", key)]
    if show_all:
        pairs.append(("all", "1"))
    pairs += cost_basis_pairs(basis)
    return base_href + (("?" + urlencode(pairs)) if pairs else "")


def _detail_tabs(
    *,
    base_href: str,
    show_all: bool,
    basis,
    tab: str | None,
    waves,
    invention,
    market_panel,
    lp_view,
    ore_panel,
    plan_status: str,
) -> tuple[list[dict], str]:
    """The detail page's tab strip (the owner's 2026-12-05 layout
    call): the panels from Reverse chain down, in page order, each
    carrying just its name and href (the owner's call — the tabs are
    labels, never count-bearing summaries); the draft-only and
    data-dependent panels surface as tabs only when they render. The
    URL's `tab` picks the visible one; an absent, unknown, or
    no-longer-present value means the first tab (the loading
    default). Every panel stays in the DOM regardless (the
    collapsible-sections rule: hidden, never absent)."""
    entries: list[dict] = [
        {
            "key": DETAIL_TAB_DEFAULT,
            "label": "Reverse chain",
            "title": (
                "The snapshotted chain from raw terminators to the"
                " target — runs and quantities frozen at export."
            ),
        },
    ]
    # The money-forward detail (#387 slice 3): from sales onward the
    # Market tab leads — the realized ledger and the sell-down
    # readout are the plan's point — and the tracking-era Wave
    # installs tab hides (the pager/cards read nothing for a done
    # build; the install sheets are history).
    post_build = plan_status in POST_BUILD_STATUSES
    if not post_build and waves and (
        waves.get("pager") or waves.get("unscheduled")
        or waves.get("unassigned")
    ):
        entries.append(
            {
                "key": "installs",
                "label": "Wave installs",
                "title": (
                    "The scheduler's decomposition — each character's"
                    " installs per wave, computed on render."
                ),
            }
        )
    entries.append(
        {
            "key": "materials",
            "label": "Raw materials",
            "title": (
                "Chain terminators summed across all phases, measured"
                " against the pool."
            ),
        }
    )
    if ore_panel:
        entries.append(
            {
                "key": "ore",
                "label": "Ore",
                "title": (
                    "The ore purchase calculator — compressed ore to"
                    " buy and refine into the mineral gaps, priced at"
                    " the plan's buy hub and the refining"
                    " participant's live family-skill levels."
                ),
            }
        )
    if invention:
        entries.append(
            {
                "key": "invention",
                "label": "Invention",
                "title": (
                    "The invention retry loop — batches counted from"
                    " synced jobs, re-arms sized to the remaining need,"
                    " the budget ceiling's owner decision."
                ),
            }
        )
    if plan_status in WORKING_STATUSES:
        entries.append(
            {
                "key": "blueprints",
                "label": "Required blueprints",
                "title": (
                    "Every blueprint the chain needs against the pool's"
                    " originals and BPCs — live status and full location"
                    " depth, so acquisitions track to completion."
                ),
            }
        )
    if plan_status == "draft":
        entries.append(
            {
                "key": "participants",
                "label": "Participants",
                "title": (
                    "Participants pinned at export — time multipliers"
                    " and the nodes their skills gate."
                ),
            }
        )
    if market_panel:
        entries.append(
            {
                "key": "market",
                "label": "Market",
                "title": (
                    "Per-commodity build-vs-buy verdicts at the pinned"
                    " market — the running estimate."
                ),
            }
        )
    if lp_view:
        entries.append(
            {
                "key": "lp",
                "label": "LP acquisition",
                "title": (
                    "The pinned participants' live loyalty balances"
                    " against the pinned offers."
                ),
            }
        )
    keys = {entry["key"] for entry in entries}
    if post_build and "market" in keys:
        # The money-forward strip (#387 slice 3): Market first, the
        # chain right behind it — the loading default IS entries[0].
        market = next(e for e in entries if e["key"] == "market")
        entries.remove(market)
        entries.insert(0, market)
    active = tab if tab is not None and tab in keys else entries[0]["key"]
    # The panel section each tab shows — the template's own ids (the
    # installs panel predates the plan-tab-* convention). The
    # client-side switcher toggles these directly, so the href stays
    # the no-script fallback and never re-fetches what the page
    # already rendered.
    tab_panels = {
        DETAIL_TAB_DEFAULT: "plan-tab-chain",
        "installs": "wave-installs",
        "materials": "plan-tab-materials",
        "ore": "plan-tab-ore",
        "invention": "plan-tab-invention",
        "blueprints": "plan-tab-blueprints",
        "participants": "plan-tab-participants",
        "market": "plan-tab-market",
        "lp": "plan-tab-lp",
    }
    default_key = entries[0]["key"]
    for entry in entries:
        entry["href"] = _detail_tab_href(
            base_href, entry["key"], show_all, basis, default_key
        )
        entry["panel"] = tab_panels[entry["key"]]
        entry["selected"] = entry["key"] == active
    return entries, active


@router.get("/plans")
async def plans_page(request: Request, db: DbDep):
    """The plan home: stat tiles over the snapshots and the plan table
    with per-plan progress meters (delivered / buildable nodes),
    newest first. The working list is the default view; the archived
    records render beneath it in a closed-by-default disclosure
    (#387 slice 5, owner direction 2026-12-16 — the ledger's
    retirement: record kept, list clean; the panel remembers its
    open/closed state per browser through the plan-sections rule, and
    the old ?show=archived toggle died with it)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    rows, archived_rows = await plans_overview(db)
    # #395 (owner direction 2026-12-17): post-build rows track the
    # SELL-DOWN — units sold against the target, the campaign's own
    # progress bar (sold-out is the 100% mark; the build meter's story
    # ended at completion). Tracking-era rows keep the build meter and
    # read None here.
    post_build_rows = [
        row
        for row in (*rows, *archived_rows)
        if row["plan"].status in POST_BUILD_STATUSES
    ]
    sold = await plan_sold_counts(db, [row["plan"] for row in post_build_rows])
    for row in post_build_rows:
        row["sold"] = sold.get(row["plan"].id, 0)
    for row in (*rows, *archived_rows):
        # Tracking-era rows read None — the template's build meter
        # branch (the key exists on every row, so the Jinja undefined
        # never leaks into the branch).
        row.setdefault("sold", None)
    unread = await unread_notification_counts(db)
    # #544 (the owner's backlog ask, 2026-12-27): the readiness read —
    # every raw line covered means the waves can schedule. The read
    # IS the hauling bill's own demand derivation (the multibuy gap
    # composition: consumed-netted, move-excluded, ore-recomposed,
    # invention-inputs included), shared through the per-tick
    # derivation cache — the plans list and the pickup bill read one
    # derivation per plan, so the badge can never disagree with the
    # bill. A plan ABSENT from the demands carries no gaps (an empty
    # derivation caches its emptiness); approved and active only —
    # drafts aren't gathering, post-build plans track their
    # sell-down.
    working_rows = [
        row
        for row in rows
        if row["plan"].status in ("approved", "active")
    ]
    demands = await _hauling_demands(db, [row["plan"] for row in working_rows])
    gaps_by_plan = {demand.plan_id: demand.gaps for demand in demands}
    readiness = {
        row["plan"].id: (
            {"ready": True, "missing": 0}
            if row["plan"].id not in gaps_by_plan
            else {
                "ready": False,
                "missing": len(gaps_by_plan[row["plan"].id]),
            }
        )
        for row in working_rows
    }
    return templates.TemplateResponse(
        request,
        "plans.html",
        {
            "authenticated": True,
            "active": "plans",
            "rows": rows,
            "archived_rows": archived_rows,
            "unread": unread,
            "readiness": readiness,
            "drafts": sum(1 for row in rows if row["plan"].status == "draft"),
            "node_total": sum(row["nodes"] for row in rows),
            "material_total": sum(row["materials"] for row in rows),
            "pool_badge": pool_badge,
            "status_badge": status_badge,
            # The workflow map drives the bar's chip-level enabling
            # (#538's follow-on): each chip renders its source statuses
            # and the page script enables it only when the selection
            # can take that transition.
            "bulk_sources": BULK_ACTION_SOURCES,
        },
    )


@router.get("/plans/jobs")
async def plan_jobs_page(request: Request, db: DbDep):
    """The jobs-across-plans view (owner direction 2026-12-25, the
    plan-9 R.A.M. investigation's follow-on): every synced job with
    WHERE it syncs — its stored claim (plan → node) or its unclaimed
    state — and the candidate plans that could have matched, each
    carrying the gate that kept the claim (the export-date alignment,
    the pinned facility, or the one-claim rule's oldest-first order).
    The what-goes-with-what read across simultaneous plans; claims
    are read from the stored rows, never re-walked."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    refs = await _plan_refs(db, statuses=None)
    jobs = (
        (
            await db.execute(
                select(IndustryJob).order_by(IndustryJob.start_date.desc())
            )
        )
        .scalars()
        .all()
    )
    stored_claims = {}
    stored_rows = {
        (row.owner_type, row.owner_id, row.job_id): row
        for row in (
            await db.execute(select(BuildPlanJob))
        ).scalars()
    }
    for row in stored_rows.values():
        stored_claims[
            (row.owner_type, row.owner_id, row.job_id)
        ] = JobClaim(
            plan_id=row.plan_id,
            node_id=row.node_id,
            owner_type=row.owner_type,
            owner_id=row.owner_id,
            job_id=row.job_id,
        )
    sync_rows = {
        (row.owner_type, row.owner_id, row.job_id): row
        for row in job_sync_rows(refs, jobs, stored_claims)
    }
    # The name joins: blueprints, installers, plan and node labels,
    # and the stations the jobs run at.
    blueprint_names = await type_names(
        db, sorted({job.blueprint_type_id for job in jobs})
    )
    characters = (
        (await db.execute(select(Character))).scalars().all()
    )
    installer_names = {c.character_id: c.name for c in characters}
    plan_ids = {
        candidate.plan_id for row in sync_rows.values() for candidate in row.candidates
    } | {row.claim.plan_id for row in sync_rows.values() if row.claim is not None}
    plan_names = {
        plan_id: (name, status)
        for plan_id, name, status in (
            await db.execute(
                select(BuildPlan.id, BuildPlan.name, BuildPlan.status).where(
                    BuildPlan.id.in_(plan_ids)
                )
            )
        ).all()
    }
    node_ids = {
        candidate.node_id for row in sync_rows.values() for candidate in row.candidates
    } | {row.claim.node_id for row in sync_rows.values() if row.claim is not None}
    node_rows = (
        (
            await db.execute(
                select(BuildPlanNode.id, BuildPlanNode.name, BuildPlanNode.phase).where(
                    BuildPlanNode.id.in_(node_ids)
                )
            )
        )
        .all()
    )
    node_names = {row.id: (row.name, row.phase) for row in node_rows}
    station_names = {
        location_id: name
        for location_id, name in (
            await db.execute(
                select(UniverseLocation.location_id, UniverseLocation.name).where(
                    UniverseLocation.location_id.in_(
                        {job.station_id for job in jobs if job.station_id}
                    )
                )
            )
        ).all()
    }
    rows = []
    for job in jobs:
        sync = sync_rows.get((job.owner_type, job.owner_id, job.job_id))
        if sync is None:
            continue  # not claimable — the history statuses stay out of v1
        rows.append(
            {
                "job": job,
                "blueprint_name": blueprint_names.get(
                    job.blueprint_type_id, f"#{job.blueprint_type_id}"
                ),
                "installer_name": installer_names.get(job.installer_id),
                "station_name": station_names.get(job.station_id),
                "activity": ACTIVITY_LABELS.get(job.activity_id, f"#{job.activity_id}"),
                "status_class": JOB_STATUS_CLASSES.get(job.status, "warn"),
                "claim": sync.claim,
                # #561: the pinned marker rides the stored row — the
                # manual link reads as manual, with its unlink.
                "claim_pinned": (
                    stored_rows[(job.owner_type, job.owner_id, job.job_id)].pinned
                    if sync.claim is not None
                    else False
                ),
                "claim_plan": (
                    plan_names.get(sync.claim.plan_id, ("", "")) if sync.claim else None
                ),
                "claim_node": (
                    node_names.get(sync.claim.node_id) if sync.claim else None
                ),
                "candidates": [
                    {
                        "plan_id": candidate.plan_id,
                        "node_id": candidate.node_id,
                        "plan_name": plan_names.get(
                            candidate.plan_id, ("", "")
                        )[0]
                        or f"#{candidate.plan_id}",
                        "plan_status": candidate.status,
                        "node": node_names.get(candidate.node_id),
                        "gate": candidate.gate,
                        "exported_at": candidate.exported_at,
                    }
                    for candidate in sync.candidates
                    if candidate.gate != "claim"
                ],
            }
        )
    return templates.TemplateResponse(
        request,
        "plan_jobs.html",
        {
            "authenticated": True,
            "active": "plan-jobs",
            "rows": rows,
            "linked": request.query_params.get("linked") == "1",
            "unlinked": request.query_params.get("unlinked") == "1",
        },
    )


def _job_key_form(form) -> tuple[str, int, int] | None:
    """The link posts' industry-jobs key from the form: the owner kind
    plus the two ids, integers parsed server-side (the server never
    trusts form construction — a stale or hand-built form reads as a
    miss and redirects, never an error)."""
    owner_type = (form.get("owner_type") or "").strip()
    if owner_type not in (OWNER_CORPORATION, OWNER_CHARACTER):
        return None
    try:
        return (
            owner_type,
            int(form.get("owner_id") or ""),
            int(form.get("job_id") or ""),
        )
    except ValueError:
        return None


@router.post("/plans/jobs/link")
async def plan_job_link(request: Request, db: DbDep):
    """#561's manual link — the ledger-style tag for job correlation
    (owner direction 2026-12-28): a pinned claim the diff-rewrite
    preserves, the human override of the matcher's gates (the plan-17
    find — a job starting seconds before the plan's export never
    clears the date gate, by design, yet the work is this plan's).
    The link overrides GATES, never identity: the node must carry the
    job's blueprint type and reconciled activity (the same structural
    match the candidates view walks), the job must be claimable
    (cancelled jobs never link — their materials re-enter the missing
    set, #216's rule), the plan must be working (terminal plans drop
    claims by their own rules), and the job must be unclaimed (moving
    a live claim is out of v1 — the one-claim rule stays the
    matcher's). The plan refreshes synchronously (the activate
    pattern): the delivery counts, stage states, wave crediting, and
    the consumed term read the pin immediately."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    form = await request.form()
    key = _job_key_form(form)
    try:
        plan_id = int(form.get("plan_id") or "")
        node_id = int(form.get("node_id") or "")
    except ValueError:
        key = None
        plan_id = node_id = 0
    if key is None:
        return RedirectResponse("/plans/jobs", status_code=303)
    owner_type, owner_id, job_id = key
    job = (
        await db.execute(
            select(IndustryJob).where(
                IndustryJob.owner_type == owner_type,
                IndustryJob.owner_id == owner_id,
                IndustryJob.job_id == job_id,
            )
        )
    ).scalar_one_or_none()
    plan = await db.get(BuildPlan, plan_id)
    node = await db.get(BuildPlanNode, node_id)
    existing = (
        await db.execute(
            select(BuildPlanJob).where(
                BuildPlanJob.owner_type == owner_type,
                BuildPlanJob.owner_id == owner_id,
                BuildPlanJob.job_id == job_id,
            )
        )
    ).scalar_one_or_none()
    if (
        job is None
        or job.status not in CLAIMABLE_STATUSES
        or plan is None
        or plan.status not in WORKING_STATUSES
        or node is None
        or node.plan_id != plan.id
        or node.blueprint_type_id != job.blueprint_type_id
        or ACTIVITY_RECONCILE.get(job.activity_id) != node.activity_id
        or existing is not None
    ):
        return RedirectResponse("/plans/jobs", status_code=303)
    db.add(
        BuildPlanJob(
            plan_id=plan.id,
            node_id=node.id,
            owner_type=owner_type,
            owner_id=owner_id,
            job_id=job_id,
            pinned=True,
        )
    )
    await refresh_plan(db, plan)
    await db.commit()
    invalidate_plan_schedule(plan.id)
    return RedirectResponse("/plans/jobs?linked=1", status_code=303)


@router.post("/plans/jobs/unlink")
async def plan_job_unlink(request: Request, db: DbDep):
    """The pin's reverse (#561): removes a PINNED claim — the
    matcher's own claims are not un-linkable (the next pass re-claims
    them; moving or removing those is the matcher's job, never the
    owner's). Delivery is STICKY (recomputed, never lowered), so an
    unlink un-claims without un-delivering — the recorded rule holds,
    and a mis-link's correction still reads the delivered high-water
    mark until the work itself says otherwise. The plan refreshes
    synchronously, same as the link."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    form = await request.form()
    key = _job_key_form(form)
    if key is None:
        return RedirectResponse("/plans/jobs", status_code=303)
    owner_type, owner_id, job_id = key
    row = (
        await db.execute(
            select(BuildPlanJob).where(
                BuildPlanJob.owner_type == owner_type,
                BuildPlanJob.owner_id == owner_id,
                BuildPlanJob.job_id == job_id,
            )
        )
    ).scalar_one_or_none()
    if row is None or not row.pinned:
        return RedirectResponse("/plans/jobs", status_code=303)
    plan = await db.get(BuildPlan, row.plan_id)
    await db.delete(row)
    if plan is not None:
        await refresh_plan(db, plan)
    await db.commit()
    if plan is not None:
        invalidate_plan_schedule(plan.id)
    return RedirectResponse("/plans/jobs?unlinked=1", status_code=303)


@router.get("/plans/hauling")
async def hauling_page(request: Request, db: DbDep, tab: str = ""):
    """The Hauling screen (#498's surface, reshaped per owner
    direction 2026-12-24): the operation's freight in two tabs.
    PICKUPS (the default) — every approved and active campaign's buy
    demand stacked per type (#538: approval is the visibility signal,
    activation the clock — a plan gathering its materials rides the
    bill beside the ones already building), resolved through ONE
    sourced walk across the selected markets, grouped into haul
    trips, with the anchored closest-market comparison pricing
    whether the trip is worth the savings (#507). DELIVERIES — the
    finished-product legs: the markets-to-target comparison moved
    from the market Analytics page, its type scope expanded to the
    ACTIVE campaigns still building (what's coming), not just the
    sales-era delivered stock. Station-to-station moves (phase/wave
    inputs between facilities) are the recorded follow-on scope.
    #198's waves-and-phases Gantt rides the Pickups tab's top (landed
    2026-12-27): every ACTIVE campaign's schedule on one shared
    calendar, above the bill — approved plans carry no calendar
    anchor (the clock unstamped) and stay off it."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    active_tab = tab if tab in ("deliveries", "route") else "pickups"
    active_plans = (
        (
            await db.execute(
                select(BuildPlan)
                .where(BuildPlan.status.in_(("approved", "active")))
                .order_by(BuildPlan.created_at.desc(), BuildPlan.id.desc())
            )
        )
        .scalars()
        .all()
    )
    if active_tab == "deliveries":
        # The deliveries leg needs the corp (the roster's main keys
        # the listed stock and the campaign scope) — the pickups half
        # never reads the roster.
        characters = (
            (await db.execute(select(Character).order_by(Character.name)))
            .scalars()
            .all()
        )
        main = next((c for c in characters if c.is_main), None)
        return templates.TemplateResponse(
            request,
            "hauling.html",
            {
                "authenticated": True,
                "active": "hauling",
                "tab": active_tab,
                "plan_count": len(active_plans),
                "deliveries": await markets_to_target_types(
                    db, main.corporation_id if main is not None else None
                ),
            },
        )
    # The travel-distance control (owner direction 2026-12-24): the
    # walk considers only the markets worth the trip — the session
    # remembers the selection (the remember_homes pattern), explicit
    # `mkt` params override, and the full set is the all-default.
    registered = await hub_rows(db)
    enabled = [row for row in registered if row.enabled]
    chosen_ids = remember_markets(
        request,
        parse_market_selection(request.query_params),
        {hub.id for hub in enabled},
    )
    hubs = (
        enabled
        if chosen_ids is None
        else [hub for hub in enabled if hub.id in set(chosen_ids)]
    )
    # The anchor (#507, the trip-worthiness question): the picked
    # sales-area hub the closest-market walk measures from — any
    # registered hub, session-remembered the same way.
    present, anchor_pick = parse_anchor_choice(request.query_params)
    anchor_id = remember_anchor(
        request, present, anchor_pick, {hub.id for hub in registered}
    )
    anchor_row = next((hub for hub in registered if hub.id == anchor_id), None)
    demands = await _hauling_demands(db, active_plans)
    # #498's overlap flag: the types whose plans' pinned stock
    # sources collide — two active plans counting the same source
    # against the same type may double-count availability. The stack
    # is never re-allocated; the line carries the flag. read_source_pin
    # hands back a LIST (or None, unpinned) — the intersection needs
    # the set form of both sides, the pinned pair included (the
    # 2026-12-27 live find: three pinned plans crashed the page on
    # `list & list`).
    plans_by_id = {plan.id: plan for plan in active_plans}
    needs_refs = [
        (
            set(demand.gaps),
            set(
                read_source_pin(plans_by_id[demand.plan_id].sources_json)[0]
                or ()
            ),
        )
        for demand in demands
    ]
    overlap_types: set[int] = set()
    for i, (a_types, a_refs) in enumerate(needs_refs):
        for b_types, b_refs in needs_refs[i + 1 :]:
            if a_refs and a_refs & b_refs:
                overlap_types |= a_types & b_types
    overlaps = {type_id: True for type_id in overlap_types}
    # #540's picked-up counts: the shopping state every bill read nets
    # against (the pickups, the anchored comparison, the route
    # manifest — one shaping pass), and the marking's own lifecycle
    # rides the render: rows for types that left the bill prune here
    # (the gap resolved — the sync measured the arrivals — or the
    # plans moved on).
    pickups = await pickup_map(db)
    if active_tab == "route":
        # The Route tab (#509's third tab, owner direction 2026-12-24):
        # the most efficient route over the pickup trips (the same
        # session-governed walk the Pickups tab runs) and the
        # SALES-POSITION delivery legs — active plans never deliver;
        # only the sales position joins the route (the owner's rule).
        sales_plans = (
            (
                await db.execute(
                    select(BuildPlan)
                    .where(BuildPlan.status == "sales")
                    .order_by(BuildPlan.completed_at.desc().nulls_last())
                )
            )
            .scalars()
            .all()
        )
        return templates.TemplateResponse(
            request,
            "hauling.html",
            {
                "authenticated": True,
                "active": "hauling",
                "tab": active_tab,
                "plan_count": len(active_plans),
                "route": await route_view(
                    db,
                    active_plans,
                    sales_plans,
                    await combined_bill_view(
                        db, demands, hubs, overlaps, pickups
                    ),
                    enabled,
                ),
            },
        )
    # The Gantt (#198, the overview's timeline half): every active
    # campaign's waves and phases on one shared calendar, above the
    # bill — independent of the market walk beneath, so it renders in
    # every market state the tab itself can read. Active plans only
    # (#538): an approved plan carries no calendar anchor — its row
    # joins when the clock starts.
    gantt = await gantt_view(
        db, [plan for plan in active_plans if plan.status == "active"]
    )
    bill = await combined_bill_view(db, demands, hubs, overlaps, pickups)
    # The marking's lifecycle prune: the bill's own stack is the
    # honest "still gapping" set (priced and unlisted alike).
    await prune_pickups(db, set(stack_demands(demands)[0]))
    # The anchored comparison: the same all-enabled walk re-picked by
    # distance — None when no anchor is picked, or the anchor carries
    # no resolvable system (a custom region hub), the comparison's
    # own honest states.
    anchored = (
        await anchored_bill_view(db, demands, enabled, anchor_row, overlaps, pickups)
        if bill is not None and anchor_row is not None
        else None
    )
    comparison = None
    if bill is not None and anchored is not None:
        comparison = {
            "anchor_label": hub_label(anchor_row),
            "selected_isk": bill.isk_total,
            "selected_trips": len(bill.trips),
            "anchored_isk": anchored.isk_total,
            "anchored_trips": len(anchored.trips),
            "anchored_short": anchored.short_lines,
            # Positive: the close walk costs MORE — traveling for the
            # selected walk saves this much. Negative: the closest
            # markets are already the cheapest.
            "savings": anchored.isk_total - bill.isk_total,
        }
    return templates.TemplateResponse(
        request,
        "hauling.html",
        {
            "authenticated": True,
            "active": "hauling",
            "tab": active_tab,
            "gantt": gantt,
            "bill": bill,
            "anchored_bill": anchored,
            "comparison": comparison,
            "plan_count": len(active_plans),
            "enabled_count": len(enabled),
            "selected_ids": chosen_ids,
            "market_chips": market_chip_links(enabled, chosen_ids),
            "anchor_id": anchor_id,
            "anchor_chips": anchor_chip_links(registered, anchor_id),
        },
    )


@router.get("/plans/hauling/gantt")
async def hauling_gantt_fragment(request: Request, db: DbDep):
    """The Gantt's live fragment (the wave-live pattern, owner
    direction 2026-12-16, generalized to the overview): ONLY the
    Gantt's markup at the observation's current read — fetched on the
    same 30-second timer by wave-live.js and swapped into the
    container IN PLACE, so the page never reloads: the scroll never
    moves and the bill beneath is untouched. The shared now-line is
    the same observation clock every row rides, refreshed as one
    point. The fetch-target contract (the bar fragment's rule): 401
    HTML on auth failure, never a redirect the fetch would follow; 204
    when no active plans ride — nothing to swap, the page's Gantt is
    absent too."""
    if not is_authenticated(request):
        return HTMLResponse(
            "<p class='warn'>Not authorized — reload the page to sign in.</p>",
            status_code=401,
        )
    active_plans = (
        (
            await db.execute(
                select(BuildPlan)
                .where(BuildPlan.status == "active")
                .order_by(BuildPlan.created_at.desc(), BuildPlan.id.desc())
            )
        )
        .scalars()
        .all()
    )
    gantt = await gantt_view(db, active_plans)
    if gantt is None:
        return Response(status_code=204)
    return templates.TemplateResponse(request, "_gantt.html", {"gantt": gantt})


@router.post("/plans/hauling/pickup")
async def hauling_pickup_mark(request: Request, db: DbDep):
    """#540, the double-buy bridge: set one type's picked-up count
    against the bill's CURRENT line — the shopping state between
    buying an item and the sync measuring its arrival. The count
    clamps to the line's need ([0, need]; zero clears the row), and
    the type must be on the current bill — a marking for a type that
    no longer gaps is a no-op redirect, the server never trusting
    form construction. The lifecycle prune rides the redirect's
    render (rows for types that left the bill die there), and the
    redirect lands at the acted line (#523's row-anchor lesson — the
    list never jumps away mid-shop)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    form = await request.form()
    raw_type = (form.get("type") or "").strip()
    raw_picked = (form.get("picked") or "").strip()
    if not raw_type.isdigit() or not raw_picked.isdigit():
        return RedirectResponse("/plans/hauling", status_code=303)
    type_id = int(raw_type)
    active_plans = (
        (
            await db.execute(
                select(BuildPlan)
                .where(BuildPlan.status.in_(("approved", "active")))
                .order_by(BuildPlan.created_at.desc(), BuildPlan.id.desc())
            )
        )
        .scalars()
        .all()
    )
    stack, _shares = stack_demands(await _hauling_demands(db, active_plans))
    need = stack.get(type_id)
    if need is None:
        return RedirectResponse("/plans/hauling", status_code=303)
    picked = max(0, min(int(raw_picked), need))
    if picked:
        row = await db.get(HaulingPickup, type_id)
        if row is None:
            db.add(HaulingPickup(type_id=type_id, picked_qty=picked))
        else:
            row.picked_qty = picked
    else:
        await db.execute(delete(HaulingPickup).where(HaulingPickup.type_id == type_id))
    await db.commit()
    return RedirectResponse(f"/plans/hauling#line-{type_id}", status_code=303)


async def _plan_destinations(db: AsyncSession, plan, nodes) -> dict[int, tuple[str, ...]]:
    """Per material type, the FINAL DESTINATIONS (#510's manifest ask,
    owner direction 2026-12-25): the structure labels of the consuming
    facility kinds — the plan detail's own staging routes
    (`type_facility_routes` over the necessary build nodes, plus the
    invention overlay's) joined to the frozen facility pins. A type
    consumed at both manufacturing and reactions carries both (the
    split case); a kind with no pinned structure renders its system
    name, else the bare kind label — the honest fallbacks, never a
    guessed structure."""
    try:
        facilities = json.loads(plan.facilities_json or "{}")
    except ValueError:
        facilities = {}

    def kind_label(kind: str) -> str:
        pin = facilities.get(kind) or {}
        return (
            pin.get("structure_name")
            or pin.get("system_name")
            or HOME_KIND_LABELS.get(kind, kind)
        )

    routes: dict[int, set[str]] = type_facility_routes(nodes)
    from ..plans import _load_overlays as _load_plan_overlays

    for type_id, kinds in invention_input_routes(
        _load_plan_overlays(plan.invention_json).values()
    ).items():
        routes.setdefault(type_id, set()).update(kinds)
    return {
        type_id: tuple(sorted(kind_label(kind) for kind in kinds))
        for type_id, kinds in routes.items()
    }


async def _ore_refinery_label(db: AsyncSession, plan) -> str:
    """The refining facility an ore-composed plan's ore lines stage
    at: the pinned context's refinery (the registry structure's
    name), else the NPC-station branch — the honest labels, never a
    guessed structure."""
    view = pinned_ore_view(plan)
    if view.refinery_id:
        structure = await db.get(Structure, view.refinery_id)
        if structure is not None:
            return structure.name
    return "NPC station (reprocessed)"


# The hauling bill's per-plan demand derivation's cache kind (#540's
# round-trip fix): the pickups page's dominant read, shared by the
# marking POST's validation and every bill render.
_DEMAND_KIND = "hauling-demands"


async def _hauling_demands(db: AsyncSession, active_plans) -> list[PlanDemand]:
    """The active plans' stacked buy demand — shared by the Pickups
    and Route tabs (#498/#509): each plan's multibuy gaps plus the
    invention-input ceiling gaps, ore-recomposed per plan (#503),
    move lines excluded throughout — nothing buys a move. Each demand
    carries its per-type FINAL DESTINATIONS (the consuming kinds'
    pinned structures; ore lines the refining facility) for the
    Route manifest.

    The per-plan derivation rides the scheduler's generation cache
    (#540's round-trip fix, #329's pattern): the walk is the pickups
    page's dominant cost, and nothing on the page mutates it — one
    derivation per plan per tick generation, the marking POST's
    validation and the redirect's render sharing the same entry. The
    mutating routes' invalidate_plan_schedule drops a plan's entry
    (a Purchase⇄Build marking changes the bill), and the tick's bump
    clears wholesale."""
    demands: list[PlanDemand] = []
    for plan in active_plans:
        cached = cached_derivation(_DEMAND_KIND, plan.id)
        if cached is not MISSING:
            if cached is not None:
                demands.append(cached)
            continue
        materials = (
            (
                await db.execute(
                    select(BuildPlanMaterial).where(
                        BuildPlanMaterial.plan_id == plan.id
                    )
                )
            )
            .scalars()
            .all()
        )
        nodes = (
            (
                await db.execute(
                    select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
                )
            )
            .scalars()
            .all()
        )
        # #216 slice 4: the consumed term — installed jobs' and
        # attempts' shares net out of the stacked buy demand, so a
        # mid-execution plan's consumed inputs never re-enter the
        # combined bill.
        inv_consumed_map = await invention_consumed(db, plan)
        plan_consumed_map = {
            **(await plan_consumed(db, plan.id)).by_type,
            **inv_consumed_map,
        }
        gaps = material_buy_gaps(materials, plan_consumed_map)
        destinations = await _plan_destinations(db, plan, nodes)
        # #503: an ore-composed plan's mineral gaps re-solve as the
        # compressed-ore bill at the pinned context — the purchase
        # list matches the plan's own buy export. The raw composition
        # stands when the panel cannot serve a bill.
        if plan.ore_minerals == ORE_MINERALS_ORE:
            recomposed = await ore_recomposed_gaps(
                db, plan, materials, plan_consumed_map
            )
            if recomposed is not None:
                recomposed_gaps, ore_types = recomposed
                gaps = recomposed_gaps
                # The ore bill's lines stage at the REFINING facility —
                # their consumer is the reprocessing step, never a
                # chain kind.
                refinery = await _ore_refinery_label(db, plan)
                for type_id in ore_types:
                    destinations[type_id] = (refinery,)
        # The invention-input ceiling bill rides the same stock-netted
        # composition as the plan's own overlay rows (#411's haul
        # target, moved lines excluded — nothing buys a move).
        for row in await _invention_input_rows(
            db, plan, materials, inv_consumed_map
        ):
            if row["gap"] and not row["moved"]:
                gaps[row["type_id"]] = gaps.get(row["type_id"], 0) + row["gap"]
        demand = None
        if gaps:
            demand = PlanDemand(
                plan_id=plan.id,
                label=plan.name,
                gaps=gaps,
                destinations=destinations,
            )
        store_derivation(_DEMAND_KIND, plan.id, demand)
        if demand is not None:
            demands.append(demand)
    return demands


async def _invention_input_rows(
    db: AsyncSession,
    plan: BuildPlan,
    materials: Sequence[BuildPlanMaterial] = (),
    consumed: Mapping[int, int] | None = None,
) -> list[dict]:
    """The invention overlay's input bill as acquisition rows (the
    owner's 2026-12-11 datacore-export ask): one row per input type —
    datacores for T2, datacores plus the relic for T3 — with the
    expected total summed across the plan's pinned overlays at their
    bought attempt counts, stock measured live at the plan's pinned
    material sources (the same source universe the coverage meters
    read; a plan with no source selection measures nothing), and the
    net gap every export composes from. Reads the persisted overlays,
    never the loop state, so a draft the tick has not yet armed
    carries its bill identically. #413's type-keyed Move markings ride
    the acquisition rows: a move-marked input carries its material row
    id and moved flag — the chip's POST target, the multibuy's
    exclusion. `consumed` (#216 slice 4) is the installed attempts'
    share: the gap nets it out so a mid-flight loop's remaining bill
    reads honest (the bought bill minus what the installed attempts
    already took, net of stock). Empty when the plan invents nothing."""
    if not plan.invention_json:
        return []
    expected: dict[int, int] = {}
    for overlay in json.loads(plan.invention_json).values():
        for type_id, quantity in overlay.get("expected_materials") or ():
            expected[type_id] = expected.get(type_id, 0) + quantity
    if not expected:
        return []
    consumed_map = consumed or {}
    type_ids = sorted(expected)
    names = await type_names(db, type_ids)
    participants = [
        row["character_id"]
        for row in json.loads(plan.participants_json or "[]")
        if isinstance(row, dict) and isinstance(row.get("character_id"), int)
    ]
    by_type = {row.type_id: row for row in materials}
    counted_refs, buffer_refs = read_source_pin(plan.sources_json)
    sources = await material_source_stock(
        db,
        type_ids,
        corporation_id=plan.corporation_id,
        participant_ids=participants,
    )
    counted = (
        select_material_sources(sources, counted_refs) if counted_refs is not None else []
    )
    on_hand: dict[int, int] = {type_id: 0 for type_id in type_ids}
    for source in counted:
        for type_id, quantity in source.quantities.items():
            on_hand[type_id] += quantity
    # #413's buffer: the where-to-find hint beside the gap — staged
    # stock, never counted. The row's gap and the meters read the
    # counted sources only; the hint points at what a move would cover.
    buffered = select_material_sources(sources, buffer_refs) if buffer_refs else []
    buffer_by_type: dict[int, int] = {type_id: 0 for type_id in type_ids}
    for source in buffered:
        for type_id, quantity in source.quantities.items():
            buffer_by_type[type_id] += quantity
    rows = [
        {
            "type_id": type_id,
            "name": names.get(type_id, f"#{type_id}"),
            "expected": expected[type_id],
            "available": on_hand.get(type_id, 0),
            # #216 slice 4: the installed attempts' consumed share,
            # capped at the expected bill (an over-installed loop
            # never retires more than it provisioned for).
            "consumed": min(consumed_map.get(type_id, 0), expected[type_id]),
            "gap": max(
                expected[type_id]
                - min(consumed_map.get(type_id, 0), expected[type_id])
                - on_hand.get(type_id, 0),
                0,
            ),
            "buffer": buffer_by_type.get(type_id, 0),
            # The acquisition row the marking rides: the TYPE id (the
            # table's own key with the plan — the per-type design call)
            # and its requirement — the CEILING bill (#411's haul
            # target), the number the move satisfies, never the pinned
            # per-attempt Expected the columns read. None when the plan
            # predates the invention rows (no row, no chip; the gap
            # still reads).
            "material_type": type_id if type_id in by_type else None,
            "required": (
                by_type[type_id].required_qty if type_id in by_type else None
            ),
            "moved": (
                by_type[type_id].acquire_via == MOVE_ACQUIRE
                if type_id in by_type
                else False
            ),
        }
        for type_id in type_ids
    ]
    rows.sort(key=lambda row: (row["name"], row["type_id"]))
    return rows


async def _plan_detail_response(
    request: Request,
    db: DbDep,
    plan_id: int,
    *,
    show_all: bool = False,
    basis=None,
    wave: int | None = None,
    tab: str | None = None,
    amend_notice: dict | None = None,
):
    """The detail page's full render (the GET route and the marking
    actions' fetch path share it — one round trip instead of a 303 the
    fetch would follow). None (a redirect) when unauthenticated or the
    plan is unknown.

    `amend_notice` carries the marking action's named consequence
    (#314) on the fetch path — the kill/revive counts computed by the
    POST itself; the 303 landing path parses the same counts from the
    URL's one-shot params."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    read = await plan_read(db, plan_id)
    if read is None:
        return RedirectResponse("/plans", status_code=302)
    plan, nodes, materials = read
    target_node = next((node for node in nodes if node.is_target), None)
    # The Raw materials tab's routing (issue #244): each type maps to
    # its consuming necessary nodes' activities → the pinned facilities
    # (the "required at" chips), and each facility kind's claimed home
    # names its tracked container (the intro). Render-time derivations
    # — the same necessary_nodes walk the sourcing math owns, so
    # purchase-marking amends the routing live.
    facilities = json.loads(plan.facilities_json)
    facility_structures = {
        kind: (facilities.get(kind) or {}).get("structure_name")
        for kind in HOME_KINDS
    }
    # The modeled billing factors (#434's stale-pin find, #436's
    # per-family extension): the registered pins named beside the
    # requirement, so a drifted rig reads at a glance — the registry is
    # the one plan input with no live verification, and the pin freezes
    # at export. Only the material-billing activities name factors:
    # copying and invention consume fixed counts, never ME-discounted
    # materials. The unpinned shape (a pre-pin export) reads station
    # ×1.00 with no rig — exactly what the export computed.
    #
    # New-shape pins name PER FAMILY (#436): every family the plan's
    # build nodes classify into, with its covering rig and the
    # security-scaled percent — an uncovered family (the Hammerhead
    # lesson: drones at a Sotiyo) reads "no covering rig", so the
    # full-price bill explains itself. Legacy single-tier pins keep
    # the old one-line read verbatim.
    security_labels = {"high": "highsec", "low": "lowsec", "null": "nullsec"}
    family_labels = {
        "ship": "ships",
        "ship-capital": "capital ships",
        "drone": "drones",
        "component-advanced": "advanced components",
        "component-capital": "capital components",
        "reactor-composite": "composite reactions",
        "reactor-hybrid": "hybrid reactions",
        "reactor-biochemical": "biochemical reactions",
    }
    build_nodes_by_activity: dict[str, list[int]] = {
        "manufacturing": [],
        "reactions": [],
    }
    for node in nodes:
        if node.sourcing == "build":
            activity_key = SDE_ACTIVITY_KEYS.get(node.activity_id, "manufacturing")
            if activity_key in build_nodes_by_activity:
                build_nodes_by_activity[activity_key].append(node.type_id)
    family_map_cache: dict[str, dict[int, str | None]] = {}
    if any(build_nodes_by_activity.values()):
        family_map_cache["manufacturing"] = await product_families(
            db, build_nodes_by_activity["manufacturing"]
        )
        family_map_cache["reactions"] = await reactor_families(
            db, build_nodes_by_activity["reactions"]
        )
    bill_factors = []
    for activity, label in (("manufacturing", "mfg"), ("reactions", "rxn")):
        pin = facilities.get(activity) or {}
        structure_type = pin.get("structure_type") or "station"
        factors, default = pinned_family_factors(facilities.get(activity), activity)
        security = pin.get("security_class") or ""
        entry = {
            "label": label,
            "structure": structure_type,
            "hull": facility_material_multiplier(structure_type),
            "security": security_labels.get(security, security),
            "families": [],
            "unclassified": False,
            "legacy": "rigs" not in pin,
            "rig_tier": pin.get("me_rig") or "none",
            "rig_percent": default[0] if "rigs" not in pin else 0.0,
        }
        if not entry["legacy"]:
            present: dict[str, None] = {}
            unclassified = False
            for type_id in build_nodes_by_activity[activity]:
                family = family_map_cache[activity].get(type_id)
                if family is None:
                    unclassified = True
                else:
                    present.setdefault(family)
            entry["unclassified"] = unclassified
            entry["unclassified"] = unclassified
            rig_by_family = {}
            for fit in pinned_rig_fits(facilities.get(activity)) or []:
                for family in RIG_FAMILY_COVERAGE.get(fit.family, ()):
                    rig_by_family.setdefault(family, fit)
            for family in present:
                covering = rig_by_family.get(family)
                entry["families"].append(
                    {
                        "family": family,
                        "label": family_labels.get(family, family),
                        "rig": covering.name if covering is not None else None,
                        "rig_percent": (
                            factors.get(family, (0.0, 0.0))[0]
                        ),
                    }
                )
            entry["families"].sort(
                key=lambda row: (
                    row["rig_percent"] <= 0,
                    -row["rig_percent"],
                    row["label"],
                )
            )
        bill_factors.append(entry)
    routes = type_facility_routes(nodes)
    # The invention-input types join the routing (the live review's
    # staging ask): the datacores and decryptor stage at the invention
    # home — where the source BPCs are copied and the attempts install
    # from — so their rows name the 'inv' container like every other
    # material names its own.
    from ..plans import _load_overlays as _load_plan_overlays

    for type_id, kinds in invention_input_routes(
        _load_plan_overlays(plan.invention_json).values()
    ).items():
        routes.setdefault(type_id, set()).update(kinds)
    volumes = await unit_volumes(db, {row.type_id for row in materials})
    # The staging homes, per facility kind (issue #244): each claimed
    # kind's container — the synced name at render, so an in-game
    # rename only changes the label; the association is the item id.
    # Every surface resolves its own kind: the delivery alignment
    # reads the node's home (node_home_map), the setup sheets the
    # tile's pool's, the detail badges and the tab intro one per kind.
    homes = plan_homes(plan)
    home_kind_labels = {
        kind: await container_label(db, item_id) for kind, item_id in homes.items()
    }
    # #216 slice 4 — the consumed term: quantities the plan's
    # installed jobs and attempts already consumed, derived from the
    # live claims and loops (render-time only, never persisted; the
    # #325 obligation grid stays untouched). The node-demand half
    # (raw terminators, reactions) and the invention half (installed
    # attempts' datacores) merge into one map — their types are
    # disjoint by the export's own carve-out.
    consumed_read = await plan_consumed(db, plan.id)
    inv_consumed_map = await invention_consumed(db, plan)
    consumed_map = {**consumed_read.by_type, **inv_consumed_map}
    groups = material_groups(
        materials,
        routes,
        facility_structures,
        volumes,
        home_kind_labels,
        consumed_map,
    )
    # The haul-sizing total (owner direction 2026-12-14): the visible
    # rows' requirement volume — the gaps-only default sums the short
    # rows' freight, show-all the whole bill.
    visible_m3 = sum(
        row["m3"] or 0
        for _label, rows in groups
        for row in rows
        if show_all or row["meter"] != "full"
    )
    # The released-claim views (owner direction 2026-12-15): a
    # terminal plan never presents its containers as live
    # associations — completion releases the exclusivity (the claims
    # query holds draft/active only), and abandonment drops the
    # claims outright. The header's Home chips, the multibuy
    # staging hint, and the chain meta-line's stage-per-facility
    # clause all read this list and stay empty off draft/active. The
    # claims themselves stay on the row (the snapshot record);
    # home_kind_paths below keeps naming them for the invention
    # record's historical setup sheet.
    home_views = (
        [
            {
                "key": kind,
                "kind_label": HOME_KIND_LABELS[kind],
                "structure": facility_structures[kind],
                "container": home_kind_labels[kind],
            }
            for kind in homes
            if facility_structures.get(kind)
        ]
        if plan.status in WORKING_STATUSES
        else []
    )
    covered_count = sum(
        1 for _label, rows in groups for row in rows if row["meter"] == "full"
    )
    base_href = f"/plans/{plan_id}"
    # The viewed cost basis (a view state, never pinned at export)
    # rides the detail's own view links and the marking actions'
    # redirects — the panel a viewer acted from is the panel they
    # land on.
    cost_basis = basis if basis is not None else parse_cost_basis(request.query_params)
    # The Ore view parses here (before the Market panel — the fifth
    # basis composes its ore side at this same context, one URL one
    # truth), the panel builds below. #503: the PINNED composition is
    # the tab's default — an explicit `orem` param stays a per-visit
    # override for exploration (a stale or hand-built link), never the
    # plan of record; the drop re-pins on click.
    ore_view = parse_ore_view(request.query_params)
    if "orem" not in request.query_params:
        ore_view = replace(ore_view, ore_minerals=plan.ore_minerals)
    # The refresh action's outcome (a one-shot `sync` redirect param,
    # validated against the states the sync can report — garbage and
    # stale links render nothing) and the persistent corporation-sync
    # state: a sync that cannot run must never read the same as a
    # stale one, on the page or after the click (the soak's 2026-12-08
    # finding).
    sync_state = (request.query_params.get("sync") or "").strip()
    corp_sync = (
        await db.get(AssetSync, (OWNER_CORPORATION, plan.corporation_id))
        if plan.corporation_id is not None
        else None
    )
    sync_notice = (
        {
            "ok": sync_state == "ok",
            "time": (
                corp_sync.synced_at.strftime("%H:%M")
                if corp_sync is not None
                else None
            ),
            "reason": SYNC_STATE_TEXT.get(sync_state),
        }
        if sync_state == "ok" or sync_state in SYNC_STATE_TEXT
        else None
    )
    corp_sync_issue = (
        SYNC_STATE_TEXT.get(corp_sync.status) if corp_sync is not None else None
    )
    # The claim outcome notice (#316's surfaced save): the count when
    # claims persisted, the guard's refusals when they dropped — the
    # save never again silently saved a claim-less plan. Garbage and
    # stale links render nothing (the one-shot convention). A
    # drop-only save (every claim refused) renders the drops alone.
    claims_notice = None
    drop_reasons = {
        "owned": "held by another plan",
        "unlisted": "not in the measured sources",
    }
    parsed_drops = []
    for raw in request.query_params.getlist("claims_drop"):
        kind, _, reason = (raw or "").partition(":")
        if kind in HOME_KIND_LABELS and reason in drop_reasons:
            parsed_drops.append((HOME_KIND_LABELS[kind], drop_reasons[reason]))
    claims_state = (request.query_params.get("claims") or "").strip()
    if claims_state.isdigit() or parsed_drops:
        claims_notice = {
            "count": int(claims_state) if claims_state.isdigit() else 0,
            "drops": parsed_drops,
        }
    # The marking action's named consequence (#314): the purchase
    # collapse's kill/revive counts as a one-shot notice — the fetch
    # path passes the POST's computed dict; the 303's landing parses
    # the same counts from the URL (garbage and stale links render
    # nothing, the same convention).
    if amend_notice is None:
        killed_state = (request.query_params.get("killed") or "").strip()
        revived_state = (request.query_params.get("revived") or "").strip()
        if killed_state.isdigit() or revived_state.isdigit():
            amend_notice = {
                "killed": int(killed_state) if killed_state.isdigit() else 0,
                "revived": int(revived_state) if revived_state.isdigit() else 0,
            }
    # The acquisition toggle lives on the materials tab, so its link
    # carries the tab (the land-where-you-acted rule's tab half).
    toggle_params = [("tab", "materials")]
    if not show_all:
        toggle_params.append(("all", "1"))
    toggle_params += cost_basis_pairs(cost_basis)
    toggle_href = base_href + "?" + urlencode(toggle_params)
    # Snapshot rollups (display-only JSON blobs parsed once per render).
    install_totals = [json.loads(node.install_json).get("total") for node in nodes]
    copy_facility = (
        json.loads(plan.copy_facility_json)
        if plan.copy_facility_json is not None
        else None
    )
    facilities_line = " · ".join(
        f"{activity} — {facility['structure_name']}"
        for activity, facility in facilities.items()
        if facility
    )    # The single plan-wide home (issue #244's slice-1 read): the claims'
    # The per-node delivery-alignment expectations (issue #216 slice 3
    # → #244): each node reads its own facility kind's claimed
    # container, so a job's output judges against the facility it
    # actually feeds.
    job_views = await plan_job_views(
        db, plan_id, home_item_ids=node_home_map(nodes, homes)
    )
    # The counted material sources, labeled with full-depth paths (the
    # where-from surfaces): the wave installs overview and the materials
    # intro render them as chips, and the Raw materials rows carry each
    # type's per-source stock as stacked path lines — the same live read
    # the refresh measures (render-time DB-pure).
    sources_view = await plan_sources_view(db, plan, nodes, materials)
    sources_by_type: dict[int, list[tuple[str, int]]] = {}
    for source in sources_view:
        for type_id, quantity in source["quantities"].items():
            if quantity:
                sources_by_type.setdefault(type_id, []).append(
                    (source["path"], quantity)
                )
    # #413's buffer: the staged sources, the same labeled shape — the
    # raw rows' where-to-find hints render from it. Measured, never
    # counted: the meters and the refresh's availability read the
    # counted sources only.
    buffer_view = await plan_buffer_view(db, plan, nodes, materials)
    buffer_by_type: dict[int, list[tuple[str, int]]] = {}
    for source in buffer_view:
        for type_id, quantity in source["quantities"].items():
            if quantity:
                buffer_by_type.setdefault(type_id, []).append(
                    (source["path"], quantity)
                )
    # #413's type-keyed Move chips (the raw-line and invention-input
    # half): each acquisition row carries the buffer's total count and
    # its markability — a purchase line's action lives on the Market
    # panel, a node-move line's on its node row (the Reverse chain
    # chips), and everything else (raw terminators, invention inputs)
    # takes the type-keyed chip: offered when the staged buffer covers
    # the full requirement, the marked state releasing. Keyed per type,
    # the same rule both surfaces read.
    buffer_totals = {
        type_id: sum(qty for _path, qty in lines)
        for type_id, lines in buffer_by_type.items()
    }
    node_move_types = {node.type_id for node in nodes if node.sourcing == "move"}
    # The bulk Move chip's count (owner direction, 2026-12-26): the
    # lines the staged buffer fully covers and the chip could flip in
    # one shot — the per-line offerable rule, counted.
    move_offerable = 0
    for _label, group_rows in groups:
        for row in group_rows:
            material = row["row"]
            row["buffer_total"] = buffer_totals.get(material.type_id, 0)
            row["type_markable"] = (
                not material.is_purchase_line
                and material.type_id not in node_move_types
            )
            row["type_marked"] = (
                row["type_markable"] and material.acquire_via == MOVE_ACQUIRE
            )
            if (
                row["type_markable"]
                and material.acquire_via != MOVE_ACQUIRE
                and row["buffer_total"] >= material.required_qty > 0
            ):
                move_offerable += 1
    # The pinned assignment facts the Wave installs section carries
    # (the owner's 2026-12-04 review call: the detail's Job allocation
    # section dropped — the phase tree and the install cards carry the
    # who-builds-what; what survives is the distribution mode and the
    # unassigned nodes, which never wave). Unassigned surfaces only
    # when the export ran the assignment engine at all (rows exist) —
    # a pre-9b plan has no rows because it predates the engine, never
    # because nobody was eligible.
    assignment_rows = (
        (
            await db.execute(
                select(BuildPlanAssignment).where(
                    BuildPlanAssignment.plan_id == plan_id
                )
            )
        )
        .scalars()
        .all()
    )
    # The fresh-gate lock (pool blueprint existence, never the
    # export-time calc snapshot) and the stock-gap meters — both DB
    # reads, so page-render purity holds. The necessity set (what the
    # current markings still need) drives the greying and the counts.
    # The pool read is plan-scoped (#212's exclusivity, extended to the
    # BPC pool): blueprints in a container another live plan claims
    # read as not-this-plan's.
    owned = await pool_blueprints_for_types(
        db,
        list({node.blueprint_type_id for node in nodes}),
        exclude_plan_id=plan_id,
    )
    needed = necessary_nodes(nodes)
    unassigned_nodes = [
        {"name": node.name, "jobs": node.jobs, "runs": node.runs}
        for node in nodes
        if assignment_rows
        and node.sourcing == "build"
        and node.id in needed
        and node.id not in {row.node_id for row in assignment_rows}
        # #443: a service-gated node has no assignment rows by design —
        # its story is the tree's gating line (change the reactions
        # facility, or purchase the output), never "no eligible
        # builder".
        and node.state_reason != "service-gated"
    ]
    # The fresh-gate lock: a node without a pool blueprint cannot Build,
    # so Purchase is forced — the lock renders on build- and
    # purchase-marked nodes alike (#314's vocabulary). EXCEPT
    # move-marked nodes (#413: the buffer stock satisfies them; the
    # blueprint never matters, so the lock — and its forced-Purchase
    # chip — never applies).
    locked_nodes = {
        node.id
        for node in nodes
        if node.sourcing != "move"
        and not owned.get(node.blueprint_type_id)
    }
    views = phase_views(nodes, needed)
    # The Market panel (M10): the snapshot chain walked at the pinned
    # market, chip states authoritative — prices are live reads (the
    # running estimate), buy sides at the viewed cost basis.
    market_panel = await plan_market_view(
        db,
        plan,
        nodes,
        materials,
        {view["phase"]: view["name"] for view in views},
        basis=cost_basis,
        ore_view=ore_view,
    )
    if market_panel:
        # The chips ride the verdict rows: a purchase-marked commodity
        # shows its state beside the recommendation (an override when
        # they disagree).
        marked = {(node.type_id, node.phase): node.sourcing for node in nodes}
        for group in market_panel["groups"]:
            for row in group["rows"]:
                row["marked"] = marked.get((row["type_id"], row["phase"]))
        # Verdict retirement (the lifecycle variant's settled-verdicts
        # ledger): open decisions only — a row whose jobs installed or
        # whose purchase arrived rolls into the settled line below the
        # table instead of disappearing.
        nodes_by_key = {(node.type_id, node.phase): node for node in nodes}
        settled_entries: list[dict] = []
        for group in market_panel["groups"]:
            group["rows"], settled = settled_verdicts(
                group["rows"], nodes_by_key, job_views, plan.activated_at
            )
            settled_entries.extend(settled)
        market_panel["groups"] = [
            group for group in market_panel["groups"] if group["rows"]
        ]
        market_panel["settled"] = settled_entries
        # #413's type-keyed moves on the raw-gap rows: a move-marked
        # line's gap is satisfied from the staged buffer, never bought —
        # the row's chip reads the move flavor so the panel never says
        # "buy this" for a line nothing buys (the price stays: the
        # as-if-purchased fact the ledger bills).
        move_types = {
            row.type_id for row in materials if row.acquire_via == MOVE_ACQUIRE
        }
        for row in market_panel["raw_rows"]:
            row["moved"] = row["type_id"] in move_types
    build_nodes = [
        node for node in nodes if node.id in needed and node.sourcing == "build"
    ]
    delivered_nodes = sum(
        1 for node in build_nodes if node.qty and node.delivered_qty >= node.qty
    )
    participants = json.loads(plan.participants_json)
    # The Target gate chips (the calculated page's same bound, over
    # the snapshot's participant rows): the missing-skill list bounded
    # to the inline budget, the rest behind the "…X more" training
    # link. The .get() guards keep hand-written or older snapshots
    # rendering instead of 500ing — the template's lenient reads were
    # the prior behavior.
    gate_chips = {
        row["character_id"]: gate_chip(row.get("missing_target_skills") or [])
        for row in participants
        if isinstance(row, dict) and isinstance(row.get("character_id"), int)
    }
    # The Ore panel (issue #188's M3): the mineral gaps re-solved as a
    # compressed-ore bill — family-grouped at the refining
    # participant's live family-skill levels, priced at the plan's buy
    # hub. A pure view over the export snapshot: the URL state (orep/
    # oref/orei/ores/orexf) never pins at export, the family
    # chips' hrefs preserve the cost basis so the panel a viewer acted
    # from is the panel they land on, and the panel renders only when
    # a mineral gap exists (the tab's conditional rule). None for the
    # tab means hidden. ore_view parses once above — the fifth basis's
    # ore side composes at the same context: one URL, one truth.
    ore_base_pairs = [("tab", "ore")] + cost_basis_pairs(cost_basis)
    ore_panel = await ore_panel_view(
        db, plan, materials, ore_view, ore_base_pairs, consumed_map
    )
    # The buy export at the page's ore-minerals mode: replacement mode
    # composes the ore panel's bill over the covered minerals
    # (plan_multibuy_lines — the 2026-12-10 owner direction), and the
    # export link's href rides the ore view state so the no-script
    # fallback route agrees with the dialog.
    multibuy_replaces = bool(ore_panel and ore_panel["export_replaces"])
    # The export link's default refinery is the registry's flagged one:
    # an explicit station pick (oref=0) must serialize when a registry
    # default is flagged, or the no-script fallback would compose at
    # the refinery the URL never chose.
    _flagged = await default_refinery(db)
    _multibuy_pairs = ore_view_pairs(
        ore_view,
        default_refinery=(_flagged.id if _flagged else ORE_STATION),
    )
    # The invention inputs' export composition (the 2026-12-11
    # Ore-setup ask): the Invention tab's `inve` selection joins the
    # overlay's input bill in the buy export, the recorded carve-out
    # the unselected default; the param rides the href beside the ore
    # view so the no-script fallback agrees with the dialog.
    invention_inputs = await _invention_input_rows(
        db, plan, materials, inv_consumed_map
    )
    include_inputs = bool(invention_inputs) and parse_invention_export(
        request.query_params
    )
    if include_inputs:
        _multibuy_pairs.append(("inve", "1"))
    multibuy_qs = (
        "?" + urlencode(_multibuy_pairs) if _multibuy_pairs else ""
    )
    # The LP acquisition front (the fresh gate, not the export-time
    # snapshot): when the target's blueprint is LP-store-only and the
    # pool holds none, the table reads the PINNED participants' live
    # loyalty balances — roster changes never move a plan.
    lp_view = None
    if target_node is not None and not owned.get(target_node.blueprint_type_id):
        lp_view = await lp_acquisition(
            db,
            target_node.blueprint_type_id,
            [row["character_id"] for row in participants],
            target_node.runs,
        )
    # The plan-time contract-availability window (the M6-deferred
    # fallback, draft section): per missing blueprint, the synced
    # contract market's exact-contents matches. lp_types carries the
    # synced offer catalog's types for the LP-front gating flavor.
    lp_types = await lp_offer_types(db, list({node.blueprint_type_id for node in nodes}))
    # The blueprint groups (the live run's panel-filter ask,
    # 2026-12-18): each node's blueprint name and its invGroups group
    # — the in-game industry panel filters by group, so the install
    # tile names both the product AND the blueprint that makes it.
    bp_groups = await material_categories(
        db,
        sorted(
            {node.type_id for node in nodes}
        ),
    )
    # The plan's overlay blueprint set (#333 slice 2): the
    # invention-pending gating flavor keys on it.
    invention_types = set(
        int(bp_type_id)
        for bp_type_id in (json.loads(plan.invention_json or "{}"))
    )
    # #443's service-gate class map: a service-gated node names the
    # unserviced class in its gating line — the walk's own
    # classification, read at render like the LP-offer set above.
    reactor_classes = await reactor_families(
        db, [node.type_id for node in nodes if node.activity_id == 11]
    )
    backfill = await contract_backfill(
        db,
        [
            node.blueprint_type_id
            for node in nodes
            if not node.has_original and not node.bpc_pool_runs
        ],
    )
    # The Blueprints tab's roster (the plan-display design session,
    # 2026-12-08): every required blueprint with live status and full
    # location depth — the same owned read the fresh gate uses, plus
    # the missing types' contract peeks.
    bp_roster = await blueprint_roster_view(
        db,
        nodes,
        owned,
        backfill,
        # #545: the roster's missing rows name their destination —
        # the facility each activity's jobs install from (the map
        # keys are SDE_ACTIVITY_KEYS' values: manufacturing,
        # reactions).
        facility_labels={
            activity_key: (
                json.loads(plan.facilities_json or "{}").get(activity_pin) or {}
            ).get("structure_name")
            for activity_key, activity_pin in (
                ("manufacturing", "manufacturing"),
                ("reactions", "reactions"),
            )
        },
    )
    # The invention sources beside it (#513): the same live-status
    # readout the entry tier and the calculated plan carry — the
    # source is not a chain blueprint, so the roster never listed it,
    # and the copy-plan surfaces left it implicit until the full
    # render.
    bp_sources = await invention_source_views(
        db, _load_plan_overlays(plan.invention_json)
    )
    # The blueprint location paths keyed by type — the chain badges and
    # the setup sheets (wave tiles, invention batches) read this map.
    bp_paths = {
        row["blueprint_type_id"]: row["location_path"]
        for row in bp_roster
        if row["location_path"]
    }
    # Rule 0's sourced-copy paths (the owner's plan-9 find, 2026-12-23):
    # the largest owned copy per type — where the pool-backed builds'
    # BPCs sit, keyed both by blueprint type (the node badge) and by
    # product type (the wave tiles key by product, the roster by
    # blueprint — the same mapping wave_bp_paths applies to the
    # selected originals).
    copy_paths = {
        row["blueprint_type_id"]: row["copy_path"]
        for row in bp_roster
        if row["copy_path"]
    }
    # The wave tiles key by PRODUCT type (and copy tiles by the copied
    # blueprint's type) — the nodes map product → blueprint type, so
    # both key shapes resolve.
    wave_bp_paths = {
        **bp_paths,
        **{
            node.type_id: bp_paths[node.blueprint_type_id]
            for node in nodes
            if node.blueprint_type_id in bp_paths
        },
    }
    wave_pool_bp_paths = {
        **copy_paths,
        **{
            node.type_id: copy_paths[node.blueprint_type_id]
            for node in nodes
            if node.blueprint_type_id in copy_paths
        },
    }
    # The wave surfaces (M9 9c slice 2), derived once per tick
    # generation (#329's cache — the tick's bump and the mutating
    # routes' invalidation are the freshness contract) from the pinned
    # assignments at the participants' CURRENT skills and live slot
    # budgets — the scheduler's decomposition into the bar, the
    # pager, and the per-character install cards. Node readiness is
    # the refresh's materialized state with the correlated delivery
    # times, so the early-start states derive from what actually
    # happened.
    schedule = await schedule_plan(db, plan=plan)
    # Rule 0's node-badge facts (the owner's plan-9 find, 2026-12-23):
    # the pool-backed provisions keyed by node unit — the schedule's
    # own netted read (invention claims and per-type allocation
    # applied), so the badge never claims a backing the waves don't
    # install.
    pool_backed = {
        (provision.type_id, provision.phase): provision
        for provision in schedule.copies
        if provision.pool_runs > 0
    }
    # The wave line's observation read (#325, owner direction
    # 2026-12-14): the line never advances on wall clock — it crosses
    # waves only on the sync-confirmed delivered facts and rides the
    # open wave's observed job windows in between, holding at its
    # modeled end once they close. The observation clock's stamp (the
    # stalest jobs-sync row over the plan's sides) rides the wait
    # reads. Drafts and never-activated plans stay projection — day 0,
    # nothing observed. Shared with the live bar fragment's endpoint
    # (plan_observation) — one derivation, both surfaces.
    now_hours, observation = await plan_observation(
        db, plan=plan, nodes=nodes, job_views=job_views, schedule=schedule
    )
    # The sell re-check's readout clauses (the lifecycle variant):
    # drift against the at-calculation pin and the next delivery
    # event to await — reading the SAME landed derivation the wave
    # line crossed on (#325 slice 4's coherence call: one boundary
    # behind the line, the notification, and the drift).
    if market_panel:
        market_panel["drift"] = await market_drift(
            db,
            plan=plan,
            schedule=schedule,
            nodes=nodes,
            current_sell_per=market_panel["sell_per"],
            landed=(observation.landed if observation is not None else None),
        )
    # The realized ledger (M16): the automatic install actuals and the
    # curated tags composed per plan, plus the tagging offers against
    # the plan's corporation (the Market panel's realized-ledger
    # block — one-click tagging with the plan fixed).
    realized = await realized_ledger(db, plan, nodes)
    # #567 (the owner's break-even definition): the per-item floor
    # sell rate — the station's observed taxes included, the ledger's
    # basis (install + tagged/inferred expenses) — what the output can
    # list for so the build pays for itself.
    break_even_floor = await plan_break_even_floor(db, plan, realized)
    # The plan's market presence (#365): the listings + burn-down block
    # beside the ledger — what the output actually did on the market.
    presence = await market_presence_view(db, plan)
    # #480: the contract association — the picker's candidates and the
    # associated contract's display row (the sold surfaces read the
    # association through plan_sell_rate; this is the surface's own
    # facts).
    contract_candidates, contract_associated = (
        await plan_contract_association_view(db, plan)
    )
    # The realization projection (#387 slice 4, owner direction
    # 2026-12-17): the sell-down's forward readout — the potential
    # realized gain at full sell-through, the status toward it, and
    # the rate-based timelines to break even and full realization.
    # SALES only: a campaign still selling projects; finished is the
    # verdict (its net is final) and drafts haven't started selling.
    projection = (
        sales_projection(
            units=plan.units,
            sold=presence["sold"],
            proceeds=presence["proceeds"],
            per_day=presence["per_day"],
            costs=(
                # #565: the cost basis carries the raw-material
                # accounting — tagged plus imputed — so the potential
                # net and the break-even date count the materials the
                # tags haven't covered (buffer pulls, refined ore).
                realized["install_actual"] + realized["expense_total"]
            ),
            fallback_price=(
                presence["relist"]["floor_ask"]
                if presence["relist"] and presence["relist"]["floor_ask"]
                else None
            ),
        )
        if plan.status == "sales" and presence is not None
        else None
    )
    # The retirement gate (owner direction 2026-12-15, #387's abandon
    # half): archived and abandoned plans offer no NEW associations —
    # archived by design (tagging finished before the archive) and
    # abandoned because its tags released at abandon with the P&L
    # snapshot pinned. The realized record still renders; the escape
    # hatches are Unarchive and re-tagging the freed entries against
    # another plan. With the plan in hand, the offers also carry the
    # LIKELY-RELATED set (#387 slice 4): entries whose wallet
    # transactions sell this plan's target inside the campaign window
    # — guidance for the human associator, never a tag — and #520's
    # attribution hints: the buy-side bill match that flags where a
    # purchase's evidence points (this plan, another plan, a partial
    # basket, or after this plan's completion).
    # #542's scope: the offers ride the plan's OWN buy window (the
    # approved_at stamp, coalescing to created_at → completion) —
    # the tab reads as this plan's untagged buys, paginated, never
    # the global recent pool's noise.
    tag_page_size = 20
    if plan.corporation_id is not None and plan.status not in (
        "archived",
        "abandoned",
    ):
        (
            untagged,
            likely_offers,
            tag_hints,
            untagged_total,
        ) = await recent_unassociated_entries(
            db,
            plan.corporation_id,
            limit=tag_page_size,
            plan=plan,
            page=_tag_page(request),
        )
    else:
        untagged, likely_offers, tag_hints, untagged_total = [], set(), {}, 0
    tag_pages = max(
        1, -(-untagged_total // tag_page_size)
    )  # ceil — the pager's page count
    tag_pager = pager_entries(
        _tag_page(request),
        tag_pages,
        f"/plans/{plan.id}",
        [("tab", "market")],
        param="tag_page",
        fragment="tag-offers",
    )
    # The panel backgrounds (#387 slice 4, owner direction
    # 2026-12-17): the over-time graphs live behind the panels they
    # belong to — the sold tile carries the burn-down climbing the
    # fixed [0, units] domain (100% = everything the plan tracks on
    # the market, resolved), dashed to the crossing at the realized
    # rate; the cost-recovery tile (sales only) carries the proceeds
    # curve against the break-even reference. Instantaneous values
    # stay the tiles' own; the backgrounds are aria-hidden trend.
    if presence is not None:
        ledger_costs = (
            # #565: the recovery reference counts the raw materials —
            # tagged plus imputed — beside the install actual.
            realized["install_actual"] + realized["expense_total"]
        )
        presence["sold_bg"] = Markup(
            projection_sparkline(
                presence["cumulative_units"],
                target=plan.units,
                projected_to=(
                    projection["full_at"] if projection is not None else None
                ),
                x_start=plan.created_at,
            )
        )
        presence["recovery_bg"] = Markup(
            projection_sparkline(
                presence["cumulative_proceeds"],
                target=ledger_costs,
                projected_to=(
                    projection["breakeven_at"]
                    if projection is not None
                    and not projection["breakeven_passed"]
                    else None
                ),
                x_start=plan.created_at,
            )
            if plan.status == "sales" and ledger_costs > 0
            else ""
        )
    # The boundary events' nudges, unread (the lifecycle variant's
    # notification surface).
    notifications = await unread_notifications(db, plan_id)
    # The invention retry loop's readout (the variant's slice 2): the
    # Invention tab's facts and decision row, plus the batch cards the
    # Wave installs tab carries. DB-pure — the tick owns every write.
    # The setup sheets' shared facts: the run-in structure (the
    # invention facility pin's own resolution chain, #236 —
    # invention first, the copying pin the null-row fallback) and the
    # claimed home containers' full paths.
    invention_structure = invention_structure_name(facilities, copy_facility)
    # Each claimed kind's home walked to its full path (one resolver
    # batch): a kind with no claim reads no path, and the association
    # stays the item id — when an asset row can't walk (moved, or the
    # sync lags), the synced name still renders rather than a bare
    # #id. Invention reads its own claim's path (#236 — an unclaimed
    # kind honestly shows no path); copying keeps riding
    # manufacturing's home (no copying claim ask exists).
    home_kind_paths: dict[str, str | None] = {}
    if homes:
        walked = await location_paths(
            db,
            [
                LocationSpec(
                    key=kind,
                    location_id=item_id,
                    location_flag=None,
                    owner_type="corporation",
                    owner_id=plan.corporation_id or 0,
                )
                for kind, item_id in homes.items()
            ],
        )
        home_kind_paths = {
            kind: (
                home_kind_labels[kind]
                if walked.get(kind) == f"#{item_id}"
                else walked.get(kind)
            )
            for kind, item_id in homes.items()
        }
    invention = await invention_loop_view(
        db,
        plan=plan,
        inventions=schedule.inventions,
        structure_name=invention_structure,
        home_path=home_kind_paths.get("invention"),
        bp_paths=bp_paths,
        facility_pin=invention_facility_pin(facilities, copy_facility),
    )
    # The installs tab's invention group renders only while the plan
    # tracks its installs (an active plan with batches) — a draft's
    # loop has not started (its proposal lives on the Invention tab),
    # and from sales onward the whole installs tab hides (#387 slice
    # 2: the install sheets are tracking-era history).
    # The copy → invention workflow link (the live run's navigation
    # call, 2026-12-18): the invention panel lives on the Invention
    # tab alone — the Waves tab carries the job schedule only — and
    # "ready" means the (invention) copy tile has delivered its BPCs
    # (the schedule's model clock; the observed line confirms on its
    # own cadence).
    if invention is not None:
        copy_ready: set[int] = set()
        for sched_wave in schedule.waves:
            for entry in sched_wave.jobs:
                if (
                    entry.activity_id == 5
                    and entry.gate_phase is not None
                    and entry.icon_type_id is not None
                    and entry.end_hours <= now_hours
                ):
                    copy_ready.add(entry.icon_type_id)
        invention["copy_ready_types"] = copy_ready
    # The retrospective wait ledger (#325 slice 4): the observed wall
    # at completion — work (the union of the claimed jobs' actual
    # windows) + wait (everything else, the human-gated gaps the
    # wave line's waiting states named live). Pure re-read of the
    # timestamps already synced; renders on the wall tile beside the
    # modeled split. From the complete action onward (#387): the
    # completed_at anchor is the gate — sales, finished, and archived
    # all carry it.
    wall_ledger = None
    if plan.completed_at is not None:
        ledger = observed_wall(
            [
                job
                for view in job_views.values()
                for job in view["jobs"]
            ],
            activated_at=plan.activated_at,
            completed_at=plan.completed_at,
        )
        if ledger is not None:
            wall_ledger = {
                "work": ledger.work_seconds,
                "wait": ledger.wait_seconds,
                "span": ledger.span_seconds,
            }
    node_views = {
        (node.type_id, node.phase): {
            "state": node.state,
            "gating": gating_text(
                node,
                lp_types,
                # The plan's overlay set (#333 slice 2): the
                # invention-pending flavor and the per-tile backing
                # both key on it.
                invention_types,
                reactor_classes,
            )
            if node.state == "missing"
            else None,
            "bpc_pool_runs": node.bpc_pool_runs,
            "blueprint_name": node.blueprint_name,
            "product_group": (
                bp_groups.get(node.type_id) or (None, None)
            )[1],
            "deliver_in": (
                job_views[node.id]["deliver_in"]
                if node.id in job_views
                else None
            ),
        }
        for node in nodes
        if node.sourcing == "build"
    }
    # The pager lives on the installs tab — its links carry the tab
    # so paging never leaves the panel (the same ride-along rule).
    pager_params = [("tab", "installs")]
    if show_all:
        pager_params.append(("all", "1"))
    pager_params += tuple(cost_basis_pairs(cost_basis))
    # #299's in-progress read (the plan-7 find): the ACTIVE copy jobs
    # on the schedule's copy blueprints, installed by the plan's own
    # participants — a copy tile with work in flight renders its
    # progress, never its ask (the duplicate-install guard).
    copy_lock_types = sorted(
        {
            entry.lock_type_id
            for sched_wave in schedule.waves
            for entry in sched_wave.jobs
            if entry.activity_id == 5 and entry.lock_type_id
        }
    )
    copy_progress = (
        await active_copy_progress(
            db,
            copy_lock_types,
            [
                row["character_id"]
                for row in participants
                if isinstance(row, dict) and isinstance(row.get("character_id"), int)
            ],
        )
        if copy_lock_types and plan.status in WORKING_STATUSES
        else {}
    )
    waves = await wave_surface_view(
        db,
        schedule=schedule,
        characters=participants,
        node_views=node_views,
        phase_names={view["phase"]: view["name"] for view in views},
        facility_labels={
            pool: (facilities.get(activity) or {}).get("structure_name")
            for pool, activity in (
                ("manufacturing", "manufacturing"),
                ("reaction", "reactions"),
            )
        },
        now_hours=now_hours,
        wave_page=wave,
        observation=observation,
        # #387 slice 2: from sales onward the bar reads realized —
        # the whole track delivered, the tracking-era installs
        # surfaces gone with their tab.
        realized=plan.status in POST_BUILD_STATUSES,
        pager_base=f"/plans/{plan_id}"
        + (("?" + urlencode(pager_params)) if pager_params else ""),
        assignment_mode=mode_label(plan.assignment_mode),
        unassigned=unassigned_nodes,
        bp_paths=wave_bp_paths,
        pool_bp_paths=wave_pool_bp_paths,
        # The setup sheets read each tile's pool's home (issue #244) —
        # keyed by slot pool, the reaction pool from the reactions-kind
        # claim.
        home_paths={
            "manufacturing": home_kind_paths.get("manufacturing"),
            "reaction": home_kind_paths.get("reactions"),
        },
        source_labels=[source["label"] for source in sources_view],
        sources=[
            {
                "ref": source["ref"],
                "kind": source["kind"],
                "label": source["label"],
                "path": source["path"],
            }
            for source in sources_view
        ],
        copy_progress=copy_progress,
    )
    # The ISK-per-wall-hour readout (the owner's 2026-12-04 direction):
    # the running-estimate profit against the wave-scheduled wall
    # time, at the plan's pinned window.
    isk_per_hour = (
        market_panel["profit"] / waves["end_hours"]
        if market_panel
        and market_panel.get("profit") is not None
        and waves
        and waves["end_hours"] > 0
        else None
    )
    # The tab strip: every panel from Reverse chain down, the active
    # tab validated against what renders (an unknown or stale key
    # falls back to the first tab, never errors).
    tabs, active_tab = _detail_tabs(
        base_href=base_href,
        show_all=show_all,
        basis=cost_basis,
        tab=tab,
        waves=waves,
        invention=invention,
        market_panel=market_panel,
        lp_view=lp_view,
        ore_panel=ore_panel,
        plan_status=plan.status,
    )
    # #411's persistent rows carry the invention inputs at their
    # ceiling — the ad hoc inve composition never re-adds a type the
    # rows already bill (legacy plans keep it).
    material_type_ids = {row.type_id for row in materials}
    return templates.TemplateResponse(
        request,
        "plan_detail.html",
        {
            "authenticated": True,
            "active": "plans",
            "plan": plan,
            # #387's post-build flag: from sales onward the detail
            # reads money-forward — the templates gate on it (the
            # summary-row P&L, the Market tab's block order, the
            # tracking-era recedes).
            "post_build": plan.status in POST_BUILD_STATUSES,
            "target_node": target_node,
            "nodes": nodes,
            "materials": materials,
            "needed": needed,
            "phase_views": views,
            "market_panel": market_panel,
            "realized": realized,
            "break_even_floor": break_even_floor,
            "presence": presence,
            "contract_candidates": contract_candidates,
            "contract_associated": contract_associated,
            "projection": projection,
            "untagged": untagged,
            "untagged_total": untagged_total,
            "tag_pager": tag_pager,
            "likely_offers": likely_offers,
            "tag_hints": tag_hints,
            "cost_basis": cost_basis,
            "cost_basis_label": cost_basis_label(cost_basis),
            "multibuy_text": plan_multibuy_body(
                materials,
                ore_panel,
                input_lines=(
                    [
                        (row["name"], row["gap"])
                        for row in invention_inputs
                        if row["gap"]
                        and not row["moved"]
                        # #411's persistent rows carry the invention
                        # inputs at their ceiling — the ad hoc
                        # composition never re-adds a type the rows
                        # already bill (legacy plans keep it).
                        and row["type_id"] not in material_type_ids
                    ]
                    if include_inputs
                    else ()
                ),
                consumed=consumed_map,
            ),
            "multibuy_replaces": multibuy_replaces,
            "multibuy_qs": multibuy_qs,
            "invention_inputs": invention_inputs,
            "include_invention_inputs": include_inputs,
            "inv_multibuy_text": invention_inputs_body(invention_inputs),
            "ore_panel": ore_panel,
            "ore_multibuy_text": (
                ore_panel.get("multibuy_text") if ore_panel else None
            ) or "",
            "material_groups": groups,
            "move_offerable": move_offerable,
            "covered_count": covered_count,
            "show_all": show_all,
            "visible_m3": visible_m3,
            "toggle_href": toggle_href,
            "pool_badge": pool_badge(plan),
            # The multibuy dialog's staging note (issue #244): one
            # entry per facility kind holding a claim — each facility's
            # materials stage and measure in its own container.
            "home_views": home_views,
            # The modeled billing factors (#434): the pins the bills
            # computed with, named so a stale registration reads.
            "bill_factors": bill_factors,
            "source_labels": [source["label"] for source in sources_view],
            "sources": [
                {
                    "ref": source["ref"],
                    "kind": source["kind"],
                    "label": source["label"],
                    "path": source["path"],
                }
                for source in sources_view
            ],
            "sources_by_type": sources_by_type,
            "buffer_by_type": buffer_by_type,
            # The chain badges' blueprint location paths (the roster's
            # live read, keyed by blueprint type).
            "bp_paths": bp_paths,
            # Rule 0's sourced-copy facts (the owner's plan-9 find,
            # 2026-12-23): the pool-backed provisions keyed by node
            # unit, and the sourced copies' live paths keyed by
            # blueprint type — the badge names the BPC the builds
            # back from and where it sits.
            "pool_backed": pool_backed,
            "copy_paths": copy_paths,
            "status_badge": status_badge(plan),
            "gating_text": lambda node: gating_text(
                node, lp_types, invention_types, reactor_classes
            ),
            "lp_types": lp_types,
            "stage_text": stage_text,
            "job_views": job_views,
            "locked_nodes": locked_nodes,
            "stock_meters": stock_gap_meters(
                nodes, materials, consumed_read.node_demands
            ),
            "correlated_jobs": sum(len(view["jobs"]) for view in job_views.values()),
            "build_count": len(build_nodes),
            "delivered_nodes": delivered_nodes,
            "assets_synced": await assets_synced_at(db),
            "sync_notice": sync_notice,
            "claims_notice": claims_notice,
            "amend_notice": amend_notice,
            "corp_sync_issue": corp_sync_issue,
            "totals": {
                "runs": sum(node.runs for node in nodes),
                "jobs": sum(node.jobs for node in nodes),
                "seconds": sum(node.total_seconds for node in nodes),
                "install_total": sum(
                    value for value in install_totals if value is not None
                ),
                "install_missing": sum(1 for value in install_totals if value is None),
                "phases": len({node.phase for node in nodes}),
            },
            "participants": participants,
            "gate_chips": gate_chips,
            "lp_view": lp_view,
            "backfill": backfill,
            "bp_roster": bp_roster,
            "bp_sources": bp_sources,
            "facilities_line": facilities_line,
            # The parsed pins themselves (the 2026-12-16 chip pass):
            # the template renders one route-chip per activity, the
            # pinned facts in the hover.
            "facilities": facilities,
            "cycles": json.loads(plan.cycles_json),
            "copy_facility": copy_facility,
            "waves": waves,
            "observed_wall": wall_ledger,
            "isk_per_hour": isk_per_hour,
            "notifications": notifications,
            "invention": invention,
            "tabs": tabs,
            "active_tab": active_tab,
        },
    )


@router.post("/plans")
async def plans_export(request: Request, db: DbDep):
    """Render plan: re-resolve the chain from the form's planner state
    (DB-pure, no ESI), snapshot it as a new draft, and land on its
    detail page. A `from_plan` id is the Re-run fork — the one path
    that abandons another plan; fresh exports never touch siblings."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    form = await request.form()

    target = _int_field(form, "target")
    if target is None:
        return RedirectResponse("/planner", status_code=303)
    qty_field = _int_field(form, "qty")
    qty = max(1, qty_field or 1)
    me = _int_field(form, "me")
    te = _int_field(form, "te")
    # The invention selections (the plan page's chips): an unknown
    # decryptor or out-of-range confidence degrades to the default —
    # the form re-resolves, never 500s.
    decryptor_field = (form.get("decryptor", "") or "").strip()
    decryptor = decryptor_field if decryptor_field in DECRYPTORS else None
    conf_field = (form.get("conf", "") or "").strip()
    try:
        conf = float(conf_field) if conf_field else None
    except ValueError:
        conf = None
    if conf is not None and not 0.0 < conf < 1.0:
        conf = None

    participants, _registrations, chosen, defaults = await planner_state(db, form)
    material_sources = parse_material_sources(form)
    buffer_sources = parse_buffer_sources(form)
    assignment_mode, exclusions = parse_assignment_state(form)
    window_hours = parse_window_hours(form)
    # The pre-render purchase markings (#211): the form carries them
    # as the same `buy` pairs the URL state serializes — the snapshot
    # pins what the page rendered. #413's type-keyed Move markings
    # ride the same form as the dotless `mv` pairs.
    sourcing = parse_sourcing_state(form)
    raw_moves = parse_type_moves(form)
    # The staging-home claims (issues #212/#244): same parse as the
    # pages, session-remembered (#316's autosave — a wiped form saves
    # the remembered claims instead of silently saving none). The
    # snapshot's own guard re-checks each entry against the resolved
    # chain and the other live plans' claims (never a double-claim).
    raw_homes = parse_owned_containers(form)
    owned_containers = remember_homes(
        request, raw_homes, present=bool(form.getlist("home"))
    )
    from_plan_id = _int_field(form, "from_plan")
    claims = await container_claims(db, exclude_plan_id=from_plan_id)
    dropped_homes = [
        (kind, item_id, "owned")
        for kind, item_id in owned_containers.items()
        if item_id in claims
    ]
    owned_containers = {
        kind: item_id
        for kind, item_id in owned_containers.items()
        if item_id not in claims
    }
    _market_hubs, market_chosen, market_default = await market_state(db, form)
    buy_market_chosen = await buy_market_state(db, form, market_chosen)

    resolved = await chain_plan(
        db,
        target_type_id=target,
        units=qty,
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
        return RedirectResponse("/planner", status_code=303)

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
        market_chosen,
        basis=parse_cost_basis(form),
        buy_hub=buy_market_chosen,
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
        participant_ids=[
            row.character_id for row in resolved.participants
        ],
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
            target_type_id=target,
            units=qty,
            participants=participants,
            facilities=chosen,
            me_override=me,
            te_override=te,
            material_sources=material_sources,
            buffer_sources=buffer_sources,
            decryptor=decryptor,
            invention_confidence=conf,
            # #212's exclusivity, extended to the BPC pool: another live
            # plan's claimed containers hold nothing for this plan's pool.
            claimed_container_ids=set(claims),
            job_splits=job_split_overrides(resolved.chain.phases, dealt_shapes),
        )
        if resolved is None:
            return RedirectResponse("/planner", status_code=303)

    name = (form.get("name", "") or "").strip()
    if not name:
        name = f"{resolved.chain.target_node.name} ×{qty:,}"
    # The second guard class (#316's surfaced save): a claim naming a
    # container the resolved chain doesn't list reads as a visible
    # drop, never the silent degradation the live run hit. The
    # snapshot's own in-list guard becomes the no-op re-check.
    listed_containers = {
        source.container_item_id
        for source in resolved.source_stock
        if source.kind == "container"
    }
    dropped_homes += [
        (kind, item_id, "unlisted")
        for kind, item_id in owned_containers.items()
        if item_id not in listed_containers
    ]
    owned_containers = {
        kind: item_id
        for kind, item_id in owned_containers.items()
        if item_id in listed_containers
    }
    plan = await snapshot_plan(
        db,
        resolved=resolved,
        facilities=chosen,
        name=name,
        source_query=state_qs(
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
        ),
        sources=material_sources,
        buffer_sources=buffer_sources,
        market=market_chosen,
        buy_market=buy_market_chosen,
        me_override=me,
        te_override=te,
        from_plan_id=from_plan_id,
        assignment_mode=assignment_mode,
        exclusions=exclusions,
        window_hours=window_hours,
        owned_containers=owned_containers,
        sourcing=sourcing,
        allocation=allocation,
        raw_moves=raw_moves,
    )
    # One synchronous refresh so the redirect lands materialized —
    # availability re-measured, refreshed_at set (the claims pass stays
    # the tick's: a plan created this second can correlate nothing the
    # sync table doesn't already show, and the tick catches that).
    await refresh_plan(db, plan)
    # The at-calculation pin (the lifecycle variant's sell re-check
    # basis): the same walk, the same live prices, the day-0
    # availability the detail page's running estimate reads.
    await record_calculation_reading(db, plan=plan)
    await db.commit()
    # The Re-run fork's supersede drops the source plan's cached
    # schedule with its status change (#329): a fresh export has no
    # entry to drop — the fork's source does.
    if from_plan_id is not None:
        invalidate_plan_schedule(from_plan_id)
    # The claim outcome rides the redirect (#316's surfaced save): the
    # count when any claim persisted, one drop param per guard refusal
    # — the detail renders them as the one-shot notice, so a claim
    # that silently vanished (the live-run loss) can never happen
    # without the save saying so.
    export_pairs = []
    if owned_containers:
        export_pairs.append(("claims", str(len(owned_containers))))
    export_pairs.extend(
        ("claims_drop", f"{kind}:{reason}") for kind, _item, reason in dropped_homes
    )
    target_qs = ("?" + urlencode(export_pairs)) if export_pairs else ""
    return RedirectResponse(f"/plans/{plan.id}{target_qs}", status_code=303)


@router.post("/plans/{plan_id}/activate")
async def plan_activate(request: Request, db: DbDep, plan_id: int):
    """Activate: the owner forcing a working plan to active — the
    counterweight to correlation misses (a plan whose jobs the
    heuristic didn't catch still tracks). Works from draft AND
    approved (#538: approval is the preferred path, never a gate — a
    draft keeps its direct activation). Runs one synchronous refresh
    so the redirect lands with the plan's correlated jobs
    materialized. Other statuses are a no-op redirect (the reverse is
    Deactivate; completion is computed)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    if plan.status in ("draft", "approved"):
        plan.status = "active"
        plan.activated_at = utc_now()
        await refresh_job_claims(db)
        await refresh_plan(db, plan)
        await db.commit()
        # The synchronous refresh moved the plan's world (#329's
        # cache): the redirect's render re-derives.
        invalidate_plan_schedule(plan.id)
    # The DB row's id, never the raw path parameter — the url-redirection
    # hygiene every redirect follows (the param is int-coerced by FastAPI,
    # but the loaded row is provably server-side data).
    return RedirectResponse(f"/plans/{plan.id}", status_code=303)


@router.post("/plans/{plan_id}/approve")
async def plan_approve(request: Request, db: DbDep, plan_id: int):
    """Approve (#538): draft → approved — the plan is settled and its
    input demand joins the Hauling pickup bill, while the clock stays
    unstamped (the observation's zero anchor, the Gantt's calendar
    position, the auto-activation's sticky marker all wait for
    activation). The gathering state: buy and haul the materials to
    their home locations; Activate when they arrive. Drafts only —
    every other status is a no-op redirect (the reverse is
    Unapprove)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    if plan.status == "draft":
        plan.status = "approved"
        # #542's stamp: the approval moment is the tagging window's
        # floor — purchases before it are never offered.
        plan.approved_at = utc_now()
        await db.commit()
    return RedirectResponse(f"/plans/{plan.id}", status_code=303)


@router.post("/plans/{plan_id}/unapprove")
async def plan_unapprove(request: Request, db: DbDep, plan_id: int):
    """Unapprove (#538): approved → draft — the way back. The demand
    leaves the pickup bill (drafts join on approval), nothing else
    moves: the clock was never stamped, the markings and pins stay,
    and the plan can be approved again whenever. Approved only —
    every other status is a no-op redirect."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    if plan.status == "approved":
        plan.status = "draft"
        # The stamp has no second job (unlike activated_at, the
        # auto-activation's never-activated marker): an unapproved
        # plan reads honestly unstamped, and a re-approval re-stamps.
        plan.approved_at = None
        await db.commit()
    return RedirectResponse(f"/plans/{plan.id}", status_code=303)


@router.post("/plans/{plan_id}/refresh")
async def plan_refresh(request: Request, db: DbDep, esi: EsiDep, plan_id: int):
    """Refresh (the soak workflow's one click — move materials in-game,
    click, the meters re-read): force the corporation's ASSET sync —
    the plan's material sources' owner — then re-measure this plan,
    as a background pass (#330's slice: the POST returns immediately
    and the pass outlives the request; the churn overlay rides the
    redirect's `syncing` param, polls until the pass lands, then
    reloads once carrying the sync outcome — the detail's one-shot
    notice reads the same contract as before, a failed refresh never
    reading the same as a successful one). The sync covers the
    assets kind (the measurement's input) plus the corp's and the
    main's BLUEPRINTS (#545: the plan page's live blueprint reads
    surface on this button, never the blueprints sync's own tick);
    jobs and wallets stay on their own cadence and ETag-cached, so unchanged
    pages revalidate as 304s — there is no per-container ESI endpoint
    to narrow further, and CCP's caching contract is respected either
    way. A sync that cannot run (no main selected, the role gate)
    records its own outcome and the re-measure still runs against the
    world as synced. Abandoned plans redirect untouched (the tick
    skips them; nothing left to measure). The viewed tab and cost
    basis ride the form and the redirect (the land-where-you-acted
    rule) — the materials tab is where the meters get checked."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    form = await request.form()
    settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    http = request.app.state.http

    # Only a working plan re-measures (the button's own gate; a
    # completed plan's record is frozen — the owner's 2026-12-15
    # completion-freeze call).
    if plan.status in WORKING_STATUSES:
        async def work() -> str | None:
            sync_state: str | None = None
            async with session_factory() as sync_db:
                sync_esi = ESIClient(http, settings, sync_db)
                resolver = UniverseResolver(sync_db, sync_esi, settings=settings)
                # #545 (the owner's plan-16 find): the Refresh syncs
                # BLUEPRINTS beside the assets — the plan page's live
                # reads (the fresh-blueprint gate, the roster, the
                # setup sheets) all read the pool, so a freshly-moved
                # blueprint must surface on the button that says
                # "re-read this plan's world", never wait for the
                # blueprints sync's own tick. The main character's
                # blueprints ride the char pass (the pool reads both
                # owner types).
                outcomes = await sync_corporation(
                    sync_db,
                    sync_esi,
                    resolver=resolver,
                    kinds=(KIND_CORP_ASSETS, KIND_CORP_BLUEPRINTS),
                )
                if outcomes is not None:
                    main_row = (
                        await sync_db.execute(select(Character).where(Character.is_main))
                    ).scalar_one_or_none()
                    if main_row is not None:
                        await sync_all_characters(
                            sync_db,
                            sync_esi,
                            [main_row],
                            resolver=resolver,
                            kinds=(KIND_CHAR_BLUEPRINTS,),
                        )
                sync_state = (
                    "no-main"
                    if outcomes is None
                    else "ok" if outcomes[0].status == "synced" else outcomes[0].status
                )
                # The re-measure reads the plan warm on the pass's own
                # session (the sweep's re-load recipe — the sync's
                # fetches roll sessions back mid-pass, #226's hazard
                # class). Only a working plan re-measures — a
                # completed plan's record is frozen (the owner's
                # 2026-12-15 completion-freeze call).
                fresh = await sync_db.get(BuildPlan, plan_id)
                if fresh is not None and fresh.status in WORKING_STATUSES:
                    await refresh_plan(sync_db, fresh)
                await sync_db.commit()
                # The re-measure moved the plan's world (#329's
                # cache): the entry dies here, so the reload the churn
                # overlay triggers re-derives against the fresh read.
                invalidate_plan_schedule(plan_id)
            return sync_state

        spawn_sync(request.app, work, carry_outcome=True)

    basis = parse_cost_basis(form)
    tab = _form_tab(form)
    view_pairs = cost_basis_pairs(basis)
    if tab is not None and tab != _detail_default_tab(plan):
        view_pairs.append(("tab", tab))
    if plan.status in WORKING_STATUSES:
        view_pairs.append(("syncing", "1"))
    view_qs = urlencode(view_pairs)
    view_qs = f"?{view_qs}" if view_qs else ""
    return RedirectResponse(f"/plans/{plan.id}{view_qs}", status_code=303)


@router.post("/plans/{plan_id}/notifications/{notification_id}/read")
async def plan_notification_read(
    request: Request, db: DbDep, plan_id: int, notification_id: int
):
    """Dismiss one plan notification (the lifecycle variant's quiet
    rule's other half): marks it read, in place — the event's facts
    stay queryable, only the box goes. A notification of another plan
    is a no-op redirect (the id is server-side matched against the
    plan's own rows, never trusted from the path alone). The viewed
    tab rides the form and the redirect (the land-where-you-acted
    rule) — dismissing a box never yanks the viewer to another
    panel."""

    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    form = await request.form()
    tab = _form_tab(form)
    notification = await db.get(BuildPlanNotification, notification_id)
    if (
        notification is not None
        and notification.plan_id == plan.id
        and notification.read_at is None
    ):
        notification.read_at = utc_now()
        await db.commit()
    target = f"/plans/{plan.id}"
    if tab is not None and tab != _detail_default_tab(plan):
        target += f"?tab={tab}"
    return RedirectResponse(target, status_code=303)


@router.post("/plans/{plan_id}/invention/{blueprint_type_id}/cancel")
async def plan_invention_cancel(
    request: Request, db: DbDep, plan_id: int, blueprint_type_id: int
):
    """Decline a pending invention re-arm (the ✕ on the Wave installs
    tab's re-arm card): the proposal is cancelled in the ledger and the
    loop halts — resumable from the Invention tab (Re-arm now), unlike
    the exhaustion prompt's decisions of record. A blueprint the plan's
    overlays do not carry, or a loop with nothing pending, is a no-op
    redirect (the server never trusts form construction; the type id is
    matched against the plan's own overlays, never acted on alone). The
    viewed tab rides the form and the redirect."""

    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    form = await request.form()
    tab = _form_tab(form)
    if plan.status == "active":
        await cancel_pending_rearm(db, plan, blueprint_type_id)
        await db.commit()
        # The overlay change moves the invention copy track (#329's
        # cache): the redirect's render re-derives.
        invalidate_plan_schedule(plan.id)
    target = f"/plans/{plan.id}"
    if tab is not None and tab != _detail_default_tab(plan):
        target += f"?tab={tab}"
    return RedirectResponse(target, status_code=303)


@router.post("/plans/{plan_id}/invention/{blueprint_type_id}/decision")
async def plan_invention_decision(
    request: Request, db: DbDep, plan_id: int, blueprint_type_id: int
):
    """The budget-exhaustion prompt's choices, from the Invention tab's
    decision row: extend (arm the blocked proposal beyond the ceiling —
    the armed row is the extension's record, so a further shortfall is
    a new decision), buy BPCs / descope (halt the loop as decisions of
    record — the remaining need and stranded materials stay
    plan-visible), and resume (re-engage a declined re-arm). Never
    auto-applied: the loop stops at the ceiling and this route is the
    only way past it. Unknown decisions and blueprints the plan's
    overlays do not carry are no-op redirects."""

    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    form = await request.form()
    tab = _form_tab(form)
    decision = (form.get("decision") or "").strip()
    if plan.status == "active" and decision:
        await decide_loop(db, plan, blueprint_type_id, decision)
        await db.commit()
        # The decision moves the overlay the copy track reads (#329's
        # cache): the redirect's render re-derives.
        invalidate_plan_schedule(plan.id)
    target = f"/plans/{plan.id}"
    if tab is not None and tab != _detail_default_tab(plan):
        target += f"?tab={tab}"
    return RedirectResponse(target, status_code=303)


@router.post("/plans/{plan_id}/deactivate")
async def plan_deactivate(request: Request, db: DbDep, plan_id: int):
    """Deactivate: the owner pulling active→draft — the escape hatch
    for a correlation false-positive that flipped a plan early (the
    handoff's open pin, resolved: owner activation control is
    reversible). The tick's auto-activate only fires for never-
    activated plans, so a deactivated plan stays draft while its jobs
    still correlate; activated_at keeps its historical value (it is
    the never-activated marker). Re-activation is the Activate button.
    Non-active plans are a no-op redirect."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    if plan.status == "active":
        plan.status = "draft"
        await db.commit()
        invalidate_plan_schedule(plan.id)
    return RedirectResponse(f"/plans/{plan.id}", status_code=303)


@router.post("/plans/{plan_id}/abandon")
async def plan_abandon(request: Request, db: DbDep, plan_id: int):
    """Abandon: the owner closing a plan (terminal) — from draft,
    active, or sales, never from finished (#387: once finished, only
    archive — all items were allocated, tagged, and sold). Abandoning
    from sales means giving up selling or consuming the components
    differently; unsold commodities are re-allocated, untracked. The
    ledger half: the curated tags RELEASE (freeing the entries for
    re-tagging — they track generally in the wallet again) with the
    P&L snapshot pinned first so the record still reads total
    expenses vs realized gains; its claims drop immediately so the
    jobs free up for a sibling plan — the tick's correlation pass
    excludes terminal plans, so the rows would go on the next pass
    anyway; clearing here keeps the one-claim rule honest at once.
    Finished and other terminal plans are a no-op redirect."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    if plan.status in ("draft", "approved", "active", "sales"):
        from ..wallet import release_plan_ledger

        await release_plan_ledger(db, plan)
        plan.status = "abandoned"
        plan.abandoned_at = utc_now()
        await db.execute(delete(BuildPlanJob).where(BuildPlanJob.plan_id == plan_id))
        await db.commit()
        invalidate_plan_schedule(plan.id)
    return RedirectResponse(f"/plans/{plan.id}", status_code=303)


@router.post("/plans/{plan_id}/complete")
async def plan_complete(request: Request, db: DbDep, plan_id: int):
    """The complete ACTION (#387 — never a state): the owner's manual
    ✓ moving an ACTIVE plan to sales — the build's work is done even
    though the tick's timers read or pool observation missed it (the
    product can leave the container between syncs). Everything the
    transition means: container claims release (draft/active hold
    them), job claims FREEZE in place — the correlation pass only
    rewrites draft/active, so the fee→plan association stays as the
    ledger record — and the plan keeps accepting wallet tags (taxes,
    fees, sale income) for its realized ledger through the sell-down
    and final tagging. The lifecycle pass fires the same complete
    notification the tick would (local import: the cycle break, the
    bpo_ladder pattern). Active-only by design: a draft never built —
    its close-out is Abandon; finished is the tick's sold-out step.
    Other states are a no-op redirect."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    if plan.status == "active":
        prior_status = plan.status
        plan.status = "sales"
        plan.completed_at = utc_now()
        # #395: the completion declaration — the build record reads
        # complete (the tick's transition path shares the stamp).
        nodes = (
            (
                await db.execute(
                    select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
                )
            )
            .scalars()
            .all()
        )
        stamp_build_complete(list(nodes))
        from ..lifecycle import lifecycle_pass

        await lifecycle_pass(db, plan=plan, prior_status=prior_status)
        await db.commit()
        invalidate_plan_schedule(plan.id)
    return RedirectResponse(f"/plans/{plan.id}", status_code=303)


@router.post("/plans/{plan_id}/finish")
async def plan_finish(request: Request, db: DbDep, plan_id: int):
    """The sell-down's manual close-out (#518, the plan-7 find): the
    owner's finish moving a SALES plan to finished when the
    sell-through is done in reality but the attribution's
    wallet-transactions join cannot see all of it — contract sales
    the join never reads (#480 covers the automatic side), an
    attribution shortfall, or simply the record's time to close.
    Runs the tick's sold-out transition exactly (finish_sales_plan):
    the finished_at stamp, the sold_out notification carrying the
    join's honest counts plus the manual flag, so the record reads
    identically whichever path fired. Sales-only by design: active's
    close-out is the ✓ (complete); finished onward is the ledger's
    own (⇲ archive). Other states are a no-op redirect."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    if plan.status == "sales":
        # Local imports: the cycle-break convention (plan_complete's
        # own pattern).
        from ..lifecycle import finish_sales_plan
        from ..presence import plan_sell_rate

        rate = await plan_sell_rate(db, plan)
        await finish_sales_plan(
            db,
            plan,
            sold=rate.sold if rate is not None else 0,
            proceeds=rate.proceeds if rate is not None else 0.0,
            manual=True,
        )
        await db.commit()
        invalidate_plan_schedule(plan.id)
    return RedirectResponse(f"/plans/{plan.id}", status_code=303)


async def plan_contract_association_view(
    db: AsyncSession, plan: BuildPlan
) -> tuple[list[dict], dict | None]:
    """#480: the plan detail's contract association facts — the
    picker's candidates (the corp's live item_exchange contracts
    whose included contents carry the plan's target type, expiry
    ascending) and the associated contract's display row (the live
    listing row with named contents while it exists; the pruned case
    reads the id and the snapshotted units alone — the association
    outlives the listing, the count never decays)."""
    if plan.corporation_id is None:
        return [], None
    rows = (
        await db.execute(
            select(
                Contract.contract_id,
                Contract.price,
                Contract.date_expired,
                func.sum(ContractItem.quantity),
            )
            .join(
                ContractItem, ContractItem.contract_id == Contract.contract_id
            )
            .where(
                Contract.type == "item_exchange",
                Contract.issuer_id == plan.corporation_id,
                ContractItem.type_id == plan.target_type_id,
                ContractItem.is_included.is_(True),
            )
            .group_by(
                Contract.contract_id, Contract.price, Contract.date_expired
            )
            .order_by(Contract.date_expired)
        )
    ).all()
    candidates = [
        {
            "contract_id": contract_id,
            "price": price,
            "expires": date_expired,
            "units": int(units or 0),
        }
        for contract_id, price, date_expired, units in rows
    ]
    associated: dict | None = None
    if plan.contract_id is not None:
        live = await db.get(Contract, plan.contract_id)
        item_rows = (
            (
                await db.execute(
                    select(ContractItem).where(
                        ContractItem.contract_id == plan.contract_id
                    )
                )
            )
            .scalars()
            .all()
        ) if live is not None else []
        names = await type_names(
            db,
            sorted(
                {item.type_id for item in item_rows} | {plan.target_type_id}
            ),
        )
        associated = {
            "contract_id": plan.contract_id,
            "units": plan.contract_units,
            "live": live,
            "contents": [
                {
                    "name": names.get(item.type_id, f"#{item.type_id}"),
                    "quantity": item.quantity,
                    "is_included": item.is_included,
                }
                for item in item_rows
            ],
        }
    return candidates, associated


@router.post("/plans/{plan_id}/contract")
async def plan_contract_associate(request: Request, db: DbDep, plan_id: int):
    """#480 (the plan-7 case's named follow-on, owner direction
    2026-12-22): associate the corp contract the plan's output sells
    through — the association lives ON the plan, set once, and the
    sold surfaces (the bar, the burn-down, the sold-out pass) join
    its completion payment as the contract half beside market sales.
    Candidates are the corp's live item_exchange contracts whose
    included contents carry the target type; the target quantity
    snapshots at association (the listing prunes on completion — the
    association and its count outlive the row). An empty post
    clears. Terminal plans refuse (the retirement gate); every other
    state accepts — the sell-down and its final tagging stay open
    through finished."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    if plan.status in ("archived", "abandoned"):
        return RedirectResponse(f"/plans/{plan.id}", status_code=303)
    form = await request.form()
    raw = (form.get("contract") or "").strip()
    if not raw:
        plan.contract_id = None
        plan.contract_units = None
        await db.commit()
        return RedirectResponse(
            f"/plans/{plan.id}?tab=market#contract-association", status_code=303
        )
    if plan.corporation_id is None or not raw.isdigit():
        return RedirectResponse(
            f"/plans/{plan.id}?tab=market#contract-association", status_code=303
        )
    contract_id = int(raw)
    units = (
        await db.execute(
            select(func.sum(ContractItem.quantity))
            .join(Contract, Contract.contract_id == ContractItem.contract_id)
            .where(
                Contract.contract_id == contract_id,
                Contract.type == "item_exchange",
                Contract.issuer_id == plan.corporation_id,
                ContractItem.type_id == plan.target_type_id,
                ContractItem.is_included.is_(True),
            )
        )
    ).scalar_one_or_none()
    if not units:
        # Not a candidate (unknown, not the corp's, not item_exchange,
        # or the target not among its included contents) — a no-op.
        return RedirectResponse(
            f"/plans/{plan.id}?tab=market#contract-association", status_code=303
        )
    plan.contract_id = contract_id
    plan.contract_units = int(units)
    await db.commit()
    return RedirectResponse(
        f"/plans/{plan.id}?tab=market#contract-association", status_code=303
    )


@router.post("/plans/{plan_id}/archive")
async def plan_archive(request: Request, db: DbDep, plan_id: int):
    """Archive: the ledger's retirement — the plan sold out (finished,
    #387), every wallet entry tagged, the P&L realized. The record
    stays whole (every row, every tag); the plan leaves the list and
    the tag picker. FINISHED-only by design and MANUAL-only by design
    — sold-out moves a plan to finished automatically, but the final
    retirement is always the owner's call; unfinished work abandons
    instead. Reversible — Unarchive returns it to finished — so no
    confirmation dialog (the confirm pattern is for terminal actions).
    Other states are a no-op redirect."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    if plan.status == "finished":
        plan.status = "archived"
        plan.archived_at = utc_now()
        await db.commit()
        invalidate_plan_schedule(plan.id)
    return RedirectResponse(f"/plans/{plan.id}", status_code=303)


@router.post("/plans/{plan_id}/unarchive")
async def plan_unarchive(request: Request, db: DbDep, plan_id: int):
    """Unarchive: the archive escape hatch — the plan returns to
    finished, rejoining the list and the tag picker (a premature
    archive never dead-ends the final-tagging workflow; archived_at
    clears so it stamps the current state, never history). Non-archived
    plans are a no-op redirect."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    if plan.status == "archived":
        plan.status = "finished"
        plan.archived_at = None
        await db.commit()
        invalidate_plan_schedule(plan.id)
    return RedirectResponse(f"/plans/{plan.id}", status_code=303)


@router.post("/plans/bulk")
async def plans_bulk(request: Request, db: DbDep):
    """List-screen plan management: Approve, Activate, Unapprove,
    Deactivate, Complete, Finish, Abandon, Archive, Unarchive, or
    Delete the selected plans — every transition the workflow map
    (BULK_ACTION_SOURCES) defines, each action applying to the
    applicable subset of the selection:
    Approve: drafts (#538 — the demand joins the pickup bill while
    the clock stays unstamped); Activate: drafts and approved plans;
    Unapprove: approved plans (the way back to draft); Deactivate:
    active plans (the false-positive escape hatch — the tick never
    re-activates a previously activated plan); Complete: active plans
    only (#387's complete action — a draft never built, its close-out
    is Abandon; the detail route's lifecycle pass included); Finish:
    sales plans (#518's manual close-out, the bulk twin of the
    detail's ✓ — the sold-out transition runs exactly, the manual
    flag riding the notification); Abandon: drafts, approved, active,
    and sales plans (never finished — the tags release with the P&L
    snapshot pinned, the claims drop); Archive: finished plans (the
    manual retirement); Unarchive: archived plans (back to finished);
    Delete: abandoned and archived plans, permanently (#409, owner
    decision 2026-12-25 — the retirement chain keeps exactly one
    destructive exit, finished passing through archive first; the
    snapshot rows and the plan's tagged wallet entries cascade with
    the row, the FK rules; a superseded-by pointer to a deleted plan
    nulls out, never dangles). One claims pass plus a synchronous
    refresh per activation, matching the detail page's Activate;
    abandonment clears claims immediately. Plans reject every action
    they don't apply to — the map is the contract, the bar's
    chip-level enabling only the view — and the server never trusts
    form construction."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    form = await request.form()
    action = (form.get("action") or "").strip()
    if action not in BULK_ACTION_SOURCES:
        return RedirectResponse("/plans", status_code=303)
    sources = BULK_ACTION_SOURCES[action]
    plan_ids = [
        int(value) for value in form.getlist("plan_id") if value.strip().isdigit()
    ]
    activated: list[BuildPlan] = []
    for plan_id in plan_ids:
        plan = await db.get(BuildPlan, plan_id)
        if plan is None:
            continue
        if action == "approve" and plan.status in sources:
            plan.status = "approved"
            # #542's stamp: the bulk twin.
            plan.approved_at = utc_now()
        elif action == "activate" and plan.status in sources:
            plan.status = "active"
            plan.activated_at = utc_now()
            activated.append(plan)
        elif action == "unapprove" and plan.status in sources:
            plan.status = "draft"
            plan.approved_at = None
        elif action == "deactivate" and plan.status in sources:
            plan.status = "draft"
        elif action == "complete" and plan.status in sources:
            prior_status = plan.status
            plan.status = "sales"
            plan.completed_at = utc_now()
            # #395: the completion declaration (the bulk twin of the
            # detail route's stamp).
            completed_nodes = (
                (
                    await db.execute(
                        select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
                    )
                )
                .scalars()
                .all()
            )
            stamp_build_complete(list(completed_nodes))
            from ..lifecycle import lifecycle_pass

            await lifecycle_pass(db, plan=plan, prior_status=prior_status)
        elif action == "finish" and plan.status in sources:
            # #518's manual close-out, the bulk twin of the detail's ✓:
            # the tick's sold-out transition runs exactly (the manual
            # flag riding the notification), so the record reads
            # identically whichever path fired.
            from ..lifecycle import finish_sales_plan
            from ..presence import plan_sell_rate

            rate = await plan_sell_rate(db, plan)
            await finish_sales_plan(
                db,
                plan,
                sold=rate.sold if rate is not None else 0,
                proceeds=rate.proceeds if rate is not None else 0.0,
                manual=True,
            )
        elif action == "abandon" and plan.status in sources:
            from ..wallet import release_plan_ledger

            await release_plan_ledger(db, plan)
            plan.status = "abandoned"
            plan.abandoned_at = utc_now()
            await db.execute(delete(BuildPlanJob).where(BuildPlanJob.plan_id == plan.id))
        elif action == "archive" and plan.status in sources:
            plan.status = "archived"
            plan.archived_at = utc_now()
        elif action == "unarchive" and plan.status in sources:
            plan.status = "finished"
            plan.archived_at = None
        elif action == "delete" and plan.status in sources:
            await db.delete(plan)
    if activated:
        await refresh_job_claims(db)
        for plan in activated:
            await refresh_plan(db, plan)
    await db.commit()
    # The bulk actions are the detail routes' mutations in list form
    # (#329's cache): every selected plan's entry dies with its
    # action — a deleted plan's too, so the cache never outlives its
    # row.
    for plan_id in plan_ids:
        invalidate_plan_schedule(plan_id)
    return RedirectResponse("/plans", status_code=303)


@router.get("/plans/{plan_id}")
async def plan_detail_page(
    request: Request,
    db: DbDep,
    plan_id: int,
    show_all: bool = Query(False, alias="all"),
    wave: int | None = Query(None),
    tab: str | None = Query(None),
):
    """The plan of record, ordered as the execution story (the owner's
    2026-12-04 ordering call, the 2026-12-05 tab layout): snapshot
    tiles and the wave bar (the at-a-glance schedule) stay on the
    page; from the Reverse chain down, the panels render as tabs under
    the wave bar — the chain with live stage states (materialized by
    the refresh tick) and the Purchase⇄Build chips (locked where the
    FRESH blueprint gate is missing — pool blueprint existence, the
    same read the refresh runs), the Wave installs tab (the
    scheduler's real decomposition, computed on render, `wave` paging
    the pager view-only), the acquisition table (gaps-only by
    default, availability as last materialized), and the draft-only
    blueprint and time support tabs. `tab` picks the visible panel
    (the first tab is the loading default); every panel stays in the
    DOM. Every phase row renders expanded — the phases are the
    content, and the scripted marking swap remembers collapses within
    a visit."""
    return await _plan_detail_response(
        request, db, plan_id, show_all=show_all, wave=wave, tab=tab
    )


@router.get("/plans/{plan_id}/waves/bar")
async def plan_wave_bar_fragment(request: Request, db: DbDep, plan_id: int):
    """The live wave bar's fragment (owner direction 2026-12-16): ONLY
    the bar macro's markup at the observation's current read — fetched
    on a timer by wave-live.js and swapped into the bar's container IN
    PLACE, so the page never reloads: the scroll never moves, the
    active tab stays, and anything the viewer is mid-interaction with
    (a marking chip, an open dialog, the pager's wave) is untouched —
    the swap is scoped to the bar's own DOM. The observation moves the
    line (#325); the 30-second cadence is bounded by the syncs' own
    anyway (jobs ~5 min, the refresh tick's materialization ~5 min).
    Same reads as the page's wave surfaces — schedule_plan's per-tick
    cache, the shared plan_observation — so the fragment is the normal
    read-only render, cheap. The fetch-target contract (the admin
    panels' rule): 401 HTML on auth failure and 404 on an unknown
    plan, never a redirect the fetch would follow into the bar. A
    schedule with no bar (nothing waves) returns 204 — nothing to
    swap, the page's bar is absent too."""
    if not is_authenticated(request):
        return HTMLResponse(
            "<p class='warn'>Not authorized — reload the page to sign in.</p>",
            status_code=401,
        )
    read = await plan_read(db, plan_id)
    if read is None:
        return HTMLResponse("<p class='warn'>Unknown plan.</p>", status_code=404)
    plan, nodes, _materials = read
    homes = plan_homes(plan)
    job_views = await plan_job_views(
        db, plan_id, home_item_ids=node_home_map(nodes, homes)
    )
    schedule = await schedule_plan(db, plan=plan)
    now_hours, observation = await plan_observation(
        db, plan=plan, nodes=nodes, job_views=job_views, schedule=schedule
    )
    views = phase_views(nodes, necessary_nodes(nodes))
    state = bar_surface(
        schedule,
        now_hours=now_hours,
        phase_names={view["phase"]: view["name"] for view in views},
        observation=observation,
        # The early-start glyphs ride the live fragment too: the
        # refresh's materialized node states, the same read the
        # page's bar carries — the 30-second swap never drops them.
        node_views={
            (node.type_id, node.phase): {"state": node.state}
            for node in nodes
        },
        # #387 slice 2: the fragment renders the same realized read
        # the page does — the fetch only runs while active, but a
        # direct hit stays coherent with the page's bar.
        realized=plan.status in POST_BUILD_STATUSES,
    )
    if state["bar"] is None:
        return Response(status_code=204)
    return templates.TemplateResponse(
        request,
        "_wave_bar.html",
        {"waves": state, "live": plan.status == "active"},
    )


@router.post("/plans/{plan_id}/ore")
async def plan_ore_composition(request: Request, db: DbDep, plan_id: int):
    """#503: the buy composition pins to the plan — the mode plus the
    tab's current refining context (write-through pinning, owner
    direction 2026-12-24; re-clicking a mode re-pins the context, the
    v1 write-through affordance). The Overview composes the plan's
    bill from the pin, so the purchase list matches the plan's own
    buy export. Working statuses only, like the markings — a terminal
    plan keeps its record."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    if plan.status not in WORKING_STATUSES:
        return RedirectResponse(f"/plans/{plan.id}", status_code=303)
    form = await request.form()
    mode = (form.get("mode") or "").strip()
    if mode not in ORE_MINERALS_LABELS:
        return RedirectResponse(f"/plans/{plan.id}", status_code=303)
    plan.ore_minerals = mode
    plan.ore_context_json = ore_context_blob(parse_ore_view(form))
    await db.commit()
    # The pin is a demands input (#540's derivation cache rides the
    # marking routes' invalidation contract): the ore recomposition
    # changes the hauling bill, so the plan's cached derivation dies
    # with the schedule's own entry.
    invalidate_plan_schedule(plan.id)
    # Back to the viewed state (the marking redirect rule): the cost
    # basis and the tab the action came from ride the redirect, so
    # landing reads as the view being kept, never a jump to defaults.
    basis = parse_cost_basis(form)
    tab = _form_tab(form)
    view_pairs = cost_basis_pairs(basis)
    if tab is not None and tab != _detail_default_tab(plan):
        view_pairs.append(("tab", tab))
    view_qs = urlencode(view_pairs)
    return RedirectResponse(
        f"/plans/{plan.id}{f'?{view_qs}' if view_qs else ''}", status_code=303
    )


@router.post("/plans/{plan_id}/sourcing")
async def plan_sourcing(request: Request, db: DbDep, plan_id: int):
    """The Purchase⇄Build marking (per-node chips and phase-bulk
    toggles): amends node rows in place — structural changes go through
    Re-plan. The acquisition math amends BY RECOMPUTE (snapshot total
    minus the purchase-marked demands — idempotent, symmetric on
    un-mark), a purchase line joins the acquisition table per marked
    type, and one synchronous refresh lands the redirect materialized
    at the phase that changed. The fresh-gate lock: a node whose
    blueprint the pool no longer holds cannot be marked Build (missing
    blueprint forces Purchase); Purchase markings always land. #413's
    type-keyed Move markings ride the same route with a `material`
    field (raw terminators and invention inputs): a flavor flip on the
    acquisition row, never a collapse. Terminal plans reject
    markings."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=303)
    if plan.status not in WORKING_STATUSES:
        return RedirectResponse(f"/plans/{plan.id}", status_code=303)
    form = await request.form()
    target = (form.get("sourcing") or "").strip()
    if target not in ("build", "purchase", "move"):
        return RedirectResponse(f"/plans/{plan.id}", status_code=303)
    # The viewed cost basis and the tab the action came from ride
    # the redirects back to the detail — landing at the ask-walk
    # default (or the first tab) after acting at the split (or from
    # the Market panel) reads as the view being ignored. Every marking
    # form carries the viewed state; a form without the fields (a
    # stale page) lands at the defaults, never errors.
    basis = parse_cost_basis(form)
    tab = _form_tab(form)
    view_pairs = cost_basis_pairs(basis)
    if tab is not None and tab != _detail_default_tab(plan):
        view_pairs.append(("tab", tab))
    # The show-all toggle rides back with the rest of the view (the
    # 2026-12-26 owner find: a Move click from show-all dropped the
    # toggle, hiding the row the anchor points at).
    if (form.get("all") or "").strip() == "1":
        view_pairs.append(("all", "1"))
    view_qs = urlencode(view_pairs)
    view_qs = f"?{view_qs}" if view_qs else ""
    read = await plan_read(db, plan.id)
    assert read is not None  # the row loaded above
    _plan, nodes, materials = read
    apply_mode = (form.get("apply") or "").strip()
    if (form.get("scope") or "").strip() == "all" and target == "move":
        # The bulk Move twin (owner direction, 2026-12-26): every line
        # the staged buffer fully covers flips to Move in one shot —
        # the per-line chips' equal, set at once instead of one at a
        # time. The same offerable rule the per-line chips read
        # (buffer_total >= required, never a purchase line, never a
        # node-move type), the same flavor-flip machinery (the marking
        # amend's walk), one refresh. Invention-input ceiling rows are
        # materials rows too — the buffer satisfies them equally.
        counted_refs, buffer_refs = read_source_pin(plan.sources_json)
        buffer_totals: dict[int, int] = {row.type_id: 0 for row in materials}
        if buffer_refs:
            participants = [
                row["character_id"]
                for row in json.loads(plan.participants_json or "[]")
                if isinstance(row, dict)
                and isinstance(row.get("character_id"), int)
            ]
            stock = await material_source_stock(
                db,
                sorted(buffer_totals),
                corporation_id=plan.corporation_id,
                participant_ids=participants,
            )
            for source in select_material_sources(stock, buffer_refs):
                for type_id, quantity in source.quantities.items():
                    buffer_totals[type_id] = (
                        buffer_totals.get(type_id, 0) + quantity
                    )
        node_move_types = {node.type_id for node in nodes if node.sourcing == "move"}
        marked = 0
        for row in materials:
            if (
                not row.is_purchase_line
                and row.type_id not in node_move_types
                and row.acquire_via != MOVE_ACQUIRE
                and buffer_totals.get(row.type_id, 0) >= row.required_qty > 0
            ):
                row.acquire_via = MOVE_ACQUIRE
                marked += 1
        if marked:
            loops = await read_loops(db, plan)
            await apply_sourcing_math(
                db,
                nodes,
                materials,
                invention_demands=invention_current_bill(loops),
            )
            await refresh_plan(db, plan)
            await db.commit()
            invalidate_plan_schedule(plan.id)
        return RedirectResponse(
            f"/plans/{plan.id}{view_qs}#plan-tab-materials", status_code=303
        )
    if "material" in form:
        # #413's type-keyed Move marking (the raw-line and
        # invention-input half): the acquisition row's flavor flips —
        # Move satisfies from the staged buffer (never a market line,
        # never in the multibuy, the ledger's imputed line carrying it
        # as-if-purchased), the release restoring the ordinary flavor
        # exactly as the export pinned it. A FLAVOR, never a collapse:
        # the requirement recomputes through the marking amend like any
        # ordinary row, so the rebill (the invention loop's settle)
        # preserves the marking. Nothing structural changes — no
        # necessity delta, no fresh-gate lock (no blueprint involved).
        if target not in ("build", "move"):
            return RedirectResponse(f"/plans/{plan.id}{view_qs}", status_code=303)
        # The material rows key (plan, type) — the per-type design call
        # made real: the form posts the TYPE id, the route resolves the
        # plan's own row for it.
        material_type = _int_field(form, "material")
        selected_rows = [row for row in materials if row.type_id == material_type]
        if not selected_rows:
            return RedirectResponse(f"/plans/{plan.id}{view_qs}", status_code=303)
        for row in selected_rows:
            if target == "move":
                row.acquire_via = MOVE_ACQUIRE
            else:
                row.acquire_via = RAW_ACQUIRE.get(
                    raw_label(row.category_name, row.group_name, row.name),
                    "Market",
                )
        loops = await read_loops(db, plan)
        await apply_sourcing_math(
            db,
            nodes,
            materials,
            invention_demands=invention_current_bill(loops),
        )
        await refresh_plan(db, plan)
        await db.commit()
        # The marking is the one mutation that redraws the calendar
        # itself (#329's cache) — the fetch path's in-place render
        # below, or the redirect's, must re-derive.
        invalidate_plan_schedule(plan.id)
        # The fetch path skips the 303-then-refetch round trip (the
        # node markings' own pattern); the no-script path keeps the
        # plain landing — the row's own anchor (#317's scroll-reset
        # pattern: the reader lands at the line they acted on, never
        # the tab's entrance).
        if request.headers.get("X-Requested-With") == "fetch":
            response = await _plan_detail_response(
                request, db, plan.id, basis=basis, tab=tab
            )
            if not isinstance(response, RedirectResponse):
                response.headers["X-Final-Url"] = f"/plans/{plan.id}{view_qs}"
                return response
        return RedirectResponse(
            f"/plans/{plan.id}{view_qs}#mat-{material_type}", status_code=303
        )
    if apply_mode == "verdicts":
        # The Market panel's bulk action: every still-build-marked node
        # whose price verdict says Buy flips to Purchase in one shot —
        # the chips stay individually flippable afterwards. Verdicts
        # re-read the market at click time, priced at the basis the
        # viewer saw (the form carries the viewed state); Purchase
        # markings always land (the fresh-gate lock only guards Build).
        selected = await plan_verdict_purchases(db, plan, nodes, materials, basis=basis)
    elif apply_mode == "reset":
        # The panel's other direction: every purchase-marked node back
        # to Build — the fresh-gate filter below silently keeps locked
        # nodes Purchase (a blueprint that left the pool can't be
        # built), the Build-all bulk's rule.
        selected = [node for node in nodes if node.sourcing == "purchase"]
    elif "node" in form:
        node_id = _int_field(form, "node")
        selected = [node for node in nodes if node.id == node_id]
    else:
        phase = _int_field(form, "phase")
        selected = [node for node in nodes if node.phase == phase]
    if not selected:
        return RedirectResponse(f"/plans/{plan.id}{view_qs}", status_code=303)
    if target == "build":
        # The lock consults the FRESH gate — pool blueprint existence
        # as the refresh computes it — so a node whose blueprint left
        # the pool keeps its forced Purchase. Locked nodes drop out of
        # a Build-all bulk silently: they cannot be built. The pool
        # read is plan-scoped (#212's exclusivity): another plan's
        # claimed container holds nothing here.
        owned = await pool_blueprints_for_types(
            db,
            list({node.blueprint_type_id for node in selected}),
            exclude_plan_id=plan.id,
        )
        selected = [node for node in selected if owned.get(node.blueprint_type_id)]
        if not selected:
            return RedirectResponse(f"/plans/{plan.id}{view_qs}", status_code=303)
    # #314's named consequence: the necessity delta the flip causes,
    # computed around the marking itself — the story the silent
    # subtree kill never carried. Killed nodes only follow a Purchase
    # flip (a purchase supplies the consumer, everything it would have
    # consumed dies), revived only a Build flip; a flip that changes
    # nothing carries no notice.
    before_needed = necessary_nodes(nodes)
    for node in selected:
        node.sourcing = target
    loops = await read_loops(db, plan)
    await apply_sourcing_math(
        db,
        nodes,
        materials,
        invention_demands=invention_current_bill(loops),
    )
    after_needed = necessary_nodes(nodes)
    amend_notice = {
        "killed": len(before_needed - after_needed),
        "revived": len(after_needed - before_needed),
    }
    if amend_notice["killed"] or amend_notice["revived"]:
        amend_pairs = list(view_pairs)
        if amend_notice["killed"]:
            amend_pairs.append(("killed", str(amend_notice["killed"])))
        if amend_notice["revived"]:
            amend_pairs.append(("revived", str(amend_notice["revived"])))
        amend_qs = urlencode(amend_pairs)
        amend_qs = f"?{amend_qs}" if amend_qs else ""
    else:
        amend_notice = None
        amend_qs = view_qs
    await refresh_plan(db, plan)
    await db.commit()
    # The marking is the one mutation that redraws the calendar
    # itself (#329's cache): the fetch path's in-place render below —
    # or the redirect's — must re-derive, never read the pre-marking
    # schedule.
    invalidate_plan_schedule(plan.id)
    # The fetch path skips the 303-then-refetch round trip: render the
    # detail directly and name the final URL in a header (the history
    # entry must never be the action URL — the /plans/{id}/{action}
    # pin). The no-script path keeps the anchor-landing redirect.
    if request.headers.get("X-Requested-With") == "fetch":
        response = await _plan_detail_response(
            request, db, plan.id, basis=basis, tab=tab, amend_notice=amend_notice
        )
        if not isinstance(response, RedirectResponse):
            response.headers["X-Final-Url"] = f"/plans/{plan.id}{amend_qs}"
            return response
    phase = selected[0].phase
    return RedirectResponse(
        f"/plans/{plan.id}{amend_qs}#phase-row-{phase}", status_code=303
    )


@router.get("/plans/{plan_id}/multibuy")
async def plan_multibuy(request: Request, db: DbDep, plan_id: int):
    """The multibuy export: the acquisition table as a shopping list —
    one `Item Name<TAB>Quantity` line per short row (raw gaps against
    the marking-amended requirement plus purchase lines), name-sorted,
    no header or footer — pastes straight into the in-game multibuy
    window. At the ore-minerals replacement mode (`orem=ore`, the
    2026-12-10 owner direction) the same composition the ↗ dialog
    carries: the minerals the Ore bill covers drop, its ore rows join,
    the unmet minerals stay raw. With `inve=1` (the 2026-12-11
    Ore-setup ask) the invention overlay's inputs join net of measured
    stock — the Invention tab's selection riding the same href. The
    mode and its context ride the export link's href (ore_view_pairs),
    so the no-script fallback agrees with the dialog; a bare visit
    reads today's raw list."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    read = await plan_read(db, plan_id)
    if read is None:
        return RedirectResponse("/plans", status_code=302)
    plan, _nodes, materials = read
    ore_view = parse_ore_view(request.query_params)
    # #503: the pinned composition is the export's default too — a
    # bare link reads the plan of record, an explicit `orem` param
    # stays a per-visit override.
    if "orem" not in request.query_params:
        ore_view = replace(ore_view, ore_minerals=plan.ore_minerals)
    # #216 slice 4: the consumed term nets the installed attempts'
    # share out of both the raw rows and the ad hoc invention lines —
    # and, since the #563 fix, out of the ore panel's own basis: the
    # bill solves for the REMAINING need, so the replacement mode and
    # the raw mode finally agree on a mid-execution plan.
    inv_consumed_map = await invention_consumed(db, plan)
    consumed_map = {
        **(await plan_consumed(db, plan.id)).by_type,
        **inv_consumed_map,
    }
    ore_panel = None
    if ore_view.ore_minerals == ORE_MINERALS_ORE:
        ore_panel = await ore_panel_view(
            db, plan, materials, ore_view, [("tab", "ore")], consumed_map
        )
    invention_inputs = await _invention_input_rows(
        db, plan, materials, inv_consumed_map
    )
    # #411's persistent rows carry the invention inputs at their
    # ceiling — the ad hoc composition never re-adds a type the rows
    # already bill (legacy plans keep it).
    material_type_ids = {row.type_id for row in materials}
    return Response(
        plan_multibuy_body(
            materials,
            ore_panel,
            input_lines=(
                [
                    (row["name"], row["gap"])
                    for row in invention_inputs
                    if row["gap"]
                    and not row["moved"]
                    and row["type_id"] not in material_type_ids
                ]
                if invention_inputs and parse_invention_export(
                    request.query_params
                )
                else ()
            ),
            consumed=consumed_map,
        ),
        media_type="text/plain",
        headers={
            "Content-Disposition": (f'attachment; filename="plan-{plan.id}-multibuy.txt"')
        },
    )


@router.get("/plans/{plan_id}/rerun")
async def plan_rerun(request: Request, db: DbDep, plan_id: int):
    """The Re-run fork's front door: all the way back to the planner
    ENTRY with the plan's source query plus the fork context — the
    target is adjustable there (targets are a planning-phase input; the
    calculated chain is never edited in place, because spreading a
    build across jobs realigns material inputs — M9's waves own that
    math). Rendering from a re-run visit supersedes this plan."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=302)
    source_query = plan.source_query or ""
    separator = "&" if source_query.startswith("?") else "?"
    return RedirectResponse(
        f"/planner{source_query}{separator}from_plan={plan.id}",
        status_code=303,
    )


@router.get("/plans/{plan_id}/copy")
async def plan_copy(request: Request, db: DbDep, plan_id: int):
    """Copy plan: back to the CALCULATED page with the plan's source
    query, no fork context — the same build saved as a new, concurrent
    plan (the container-bucketing workflow: same chain, different
    material-source locations). The source plan is never touched."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=302)
    return RedirectResponse(f"/planner/plan{plan.source_query or ''}", status_code=303)


@router.get("/plans/{plan_id}/branch")
async def plan_branch(request: Request, db: DbDep, plan_id: int):
    """Branch plan: the planner ENTRY with the plan's setup loaded and
    NO fork context — the same planning setup (target, count,
    participants, facilities, sources) adjustable in full, saved as a
    new sibling plan. Git semantics, deliberately: a branch diverges
    and keeps its origin; superseding is Re-plan's job (from_plan)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    plan = await db.get(BuildPlan, plan_id)
    if plan is None:
        return RedirectResponse("/plans", status_code=302)
    return RedirectResponse(f"/planner{plan.source_query or ''}", status_code=303)
