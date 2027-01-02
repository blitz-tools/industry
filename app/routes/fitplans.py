"""#277 — the fit plan's surfaces, part one: the planner's fit-import
entry mode and the fit page's first half.

The entry flow is one form, no JS (the two submits ride `formaction`;
the plan-setup controls are native form fields under the same names
the single-target planner parses — `p`, the activity keys,
`mkt`/`bmkt` — so the fit mode and the URL grammar stay one
vocabulary):

- GET /planner/fit — the paste box + the shared plan setup at the
  registry defaults.
- POST /planner/fit — Import fit: parse + decompose, render the
  review (Build checkboxes, count overrides, market-only rows flagged
  Market / LP store). A parse error re-renders the entry with the
  message — never a 500.
- POST /planner/fit/export — Calculate: the review's choices reshape
  the decomposition (`apply_review_choices` — unchecked Build boxes
  are ABSENT from the form, HTML's own skip semantics) and the batch
  export creates the group + members, landing on the fit page.

The fit page (GET /fits/{id}) carries the pinned origin, the member
rollup (ordinary plans with their own status), and the acquisition
set — the not-built completion story: skipped buildables plus
market-only rows, the LP lines carrying their synced offer economics.
The stacked bill (the hub walk + haul trips) and the merged waves join
with the bill half and slice 4.
"""

import json

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from ..deps import DbDep, is_authenticated
from ..eft import EftParseError, decompose_fit, parse_eft
from ..facilities import ACTIVITIES, ACTIVITY_LABELS, STRUCTURE_TYPES
from ..fitplans import apply_review_choices, export_fit_plan
from ..hauling import PlanDemand, combined_bill_view, pickup_map, source_overlap_types
from ..markets import buy_market_state, hub_label, hub_rows, market_state
from ..models import BuildPlan, Character, FitPlan, LpOffer, UniverseCorporation
from ..plans import planner_state, status_badge
from ..scheduler import schedule_fit_plan
from ..templates import templates
from ..wave_views import bar_surface
from .plans import _hauling_demands

router = APIRouter()


def _count_field(form, key: str) -> int:
    raw = str(form.get(key, "") or "").strip()
    return max(1, int(raw)) if raw.isdigit() else 1


async def _entry_context(db: DbDep, params) -> dict:
    """The plan-setup reads the entry and review pages share — the
    roster, the facility selectors, and the market picks, parsed from
    the same names either surface sends."""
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
    participants, registrations, chosen, defaults = await planner_state(db, params)
    market_hubs, market_chosen, market_default = await market_state(db, params)
    buy_market_chosen = await buy_market_state(db, params, market_chosen)
    return {
        "main": main,
        "corp_id": corp_id,
        "corp_name": corp_name,
        "corp_members": [c for c in characters if c.corporation_id == corp_id],
        "other_characters": [c for c in characters if c.corporation_id != corp_id],
        "participants": participants,
        "registrations": registrations,
        "chosen": chosen,
        "defaults": defaults,
        "market_hubs": [
            {"id": hub.id, "label": hub_label(hub)} for hub in market_hubs
        ],
        "market_chosen": (
            {"id": market_chosen.id, "label": hub_label(market_chosen, sell=True)}
            if market_chosen
            else None
        ),
        "buy_market_chosen": (
            {"id": buy_market_chosen.id, "label": hub_label(buy_market_chosen)}
            if buy_market_chosen
            else None
        ),
        "activities": ACTIVITIES,
        "activity_labels": ACTIVITY_LABELS,
        "structure_types": STRUCTURE_TYPES,
    }


def _parse_or_none(fit_text: str):
    """Parse the fit, None + None when the text is empty. Raises
    EftParseError to the caller's handler — the paste box's feedback."""
    return parse_eft(fit_text) if fit_text else None


@router.get("/planner/fit")
async def fit_entry_page(request: Request, db: DbDep):
    """The fit-import entry: the paste box + the shared plan setup at
    the registry defaults. Import fit parses and decomposes in place —
    the single-target entry stays one link away."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    context = await _entry_context(db, request.query_params)
    context.update(
        authenticated=True,
        active="planner",
        fit_text="",
        fit_count=1,
        decomposition=None,
        error=None,
    )
    return templates.TemplateResponse(request, "planner_fit.html", context)


@router.post("/planner/fit")
async def fit_review_page(request: Request, db: DbDep):
    """Import fit: parse + decompose, render the review. A parse error
    re-renders the entry with the message beside the paste box (the
    form's other state survives — nothing typed is lost)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    form = await request.form()
    context = await _entry_context(db, form)
    fit_text = str(form.get("fit", "") or "")
    fit_count = _count_field(form, "fit_count")
    decomposition = None
    error = None
    if fit_text.strip():
        try:
            decomposition = await decompose_fit(
                db, _parse_or_none(fit_text), fit_count=fit_count
            )
        except EftParseError as exc:
            error = str(exc)
    context.update(
        authenticated=True,
        active="planner",
        fit_text=fit_text,
        fit_count=fit_count,
        decomposition=decomposition,
        error=error,
    )
    return templates.TemplateResponse(request, "planner_fit.html", context)


@router.post("/planner/fit/export")
async def fit_export(request: Request, db: DbDep):
    """Calculate: the review's Build checkboxes (absent = skipped,
    HTML's own semantics) and count overrides reshape the
    decomposition, and the batch export creates the group plus one
    member plan per planned target — one transaction, landing on the
    fit page. A parse error or a fit with nothing planned bounces back
    to the entry."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    form = await request.form()
    fit_text = str(form.get("fit", "") or "")
    fit_count = _count_field(form, "fit_count")
    try:
        fit = _parse_or_none(fit_text)
    except EftParseError:
        return RedirectResponse("/planner/fit", status_code=303)
    if fit is None:
        return RedirectResponse("/planner/fit", status_code=303)
    decomposition = await decompose_fit(db, fit, fit_count=fit_count)
    planned = set()
    counts: dict[int, int] = {}
    for key in form:
        if key.startswith("build_") and key.removeprefix("build_").isdigit():
            planned.add(int(key.removeprefix("build_")))
        elif key.startswith("count_") and key.removeprefix("count_").isdigit():
            raw = str(form.get(key) or "").strip()
            if raw.isdigit():
                counts[int(key.removeprefix("count_"))] = max(1, int(raw))
    apply_review_choices(decomposition, planned, counts)
    participants, _registrations, chosen, defaults = await planner_state(db, form)
    _hubs, market_chosen, market_default = await market_state(db, form)
    buy_market_chosen = await buy_market_state(db, form, market_chosen)
    result = await export_fit_plan(
        db,
        fit_text=fit_text,
        decomposition=decomposition,
        participants=participants,
        chosen=chosen,
        defaults=defaults,
        market=market_chosen,
        market_default=market_default,
        buy_market=buy_market_chosen,
    )
    if result is None:
        return RedirectResponse("/planner/fit", status_code=303)
    await db.commit()
    return RedirectResponse(f"/fits/{result.group.id}", status_code=303)


async def _lp_costs(db: DbDep, type_ids: list[int]) -> dict[int, LpOffer]:
    """The cheapest-by-LP offer per type — the acquisition set's LP
    lines read the synced catalog's real economics."""
    if not type_ids:
        return {}
    rows = (
        (
            await db.execute(
                select(LpOffer).where(LpOffer.type_id.in_(type_ids))
            )
        )
        .scalars()
        .all()
    )
    best: dict[int, LpOffer] = {}
    for offer in rows:
        current = best.get(offer.type_id)
        if current is None or offer.lp_cost < current.lp_cost:
            best[offer.type_id] = offer
    return best


@router.get("/fits")
async def fit_plans_page(request: Request, db: DbDep):
    """The fit plans index — the nav's Fits: every group with its
    member rollup, and the Import entry one click away. The plans list
    remains the all-plans surface (its group rows are slice 3 part
    three); this index is the fit groups' own browse home."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    groups = (
        (
            await db.execute(
                select(FitPlan).order_by(FitPlan.id.desc())
            )
        )
        .scalars()
        .all()
    )
    members = (
        (
            await db.execute(
                select(BuildPlan).where(BuildPlan.fit_plan_id.is_not(None))
            )
        )
        .scalars()
        .all()
    )
    by_group: dict[int, list[BuildPlan]] = {}
    for member in members:
        by_group.setdefault(member.fit_plan_id, []).append(member)
    rows = []
    for group in groups:
        plans = by_group.get(group.id, [])
        counts: dict[str, int] = {}
        for plan in plans:
            counts[plan.status] = counts.get(plan.status, 0) + 1
        rows.append(
            {
                "group": group,
                "member_count": len(plans),
                "status_counts": counts,
            }
        )
    return templates.TemplateResponse(
        request,
        "fit_plans.html",
        {
            "authenticated": True,
            "active": "fits",
            "rows": rows,
        },
    )


@router.get("/fits/{fit_plan_id}")
async def fit_plan_page(request: Request, db: DbDep, fit_plan_id: int):
    """The fit page, part one: the pinned origin (the decomposition of
    record — never re-decomposed), the member rollup (ordinary plans,
    their own status), and the acquisition set (skipped + market-only
    rows, the LP lines with their synced offer economics). The stacked
    bill and the merged waves join with the bill half and slice 4."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    group = await db.get(FitPlan, fit_plan_id)
    if group is None:
        return RedirectResponse("/plans", status_code=303)
    members = (
        (
            await db.execute(
                select(BuildPlan)
                .where(BuildPlan.fit_plan_id == group.id)
                .order_by(BuildPlan.id)
            )
        )
        .scalars()
        .all()
    )
    pinned = json.loads(group.decomposition_json)
    lp_types = [
        row["type_id"]
        for row in pinned["skipped"] + pinned["market_only"]
        if row.get("acquire_via") == "LP store"
    ]
    lp_costs = await _lp_costs(db, lp_types)
    status_counts: dict[str, int] = {}
    for member in members:
        status_counts[member.status] = status_counts.get(member.status, 0) + 1
    acquisition = pinned["skipped"] + pinned["market_only"]

    # The merged waves (#277 slice 4): ONE schedule for the sum of the
    # working members — shared slots and locks, phase-serial over the
    # union. The bar renders the modeled projection (day 0 = the
    # group's first install); live anchoring rides a follow-on.
    schedule = await schedule_fit_plan(db, group=group)
    bar_view = bar_surface(
        schedule, now_hours=0.0, phase_names={}, observation=None
    )
    waves = None
    if bar_view is not None:
        waves = {
            **bar_view,
            "progress_label": (
                f"the sum of {len(members)} member plan"
                f"{'s' if len(members) != 1 else ''}"
            ),
        }
    # Each member's slice: its first install wave and its wave/job
    # counts inside the merged schedule — the column that keeps the
    # member's own page and the group's merged read saying the same
    # thing about when its work happens.
    member_waves: dict[int, set[int]] = {}
    member_jobs: dict[int, int] = {}
    for wave in schedule.waves:
        for entry in wave.jobs:
            if entry.plan_id is None:
                continue
            member_waves.setdefault(entry.plan_id, set()).add(wave.index)
            member_jobs[entry.plan_id] = member_jobs.get(entry.plan_id, 0) + 1
    member_slice = {
        plan_id: {"first": min(ws), "waves": len(ws), "jobs": member_jobs[plan_id]}
        for plan_id, ws in member_waves.items()
    }

    # The bill half (#277 part two): #498's engine scoped to the
    # group — the approved+active members' stacked buy demand, one
    # sourced walk, the shared-source overlap flag, and the haul
    # trips. Drafts join on approval (the cross-plan bill's rule —
    # committed work only); the pickup markings read the same map the
    # Pickups tab nets against, so the two surfaces agree.
    billing_members = [
        member for member in members if member.status in ("approved", "active")
    ]
    hubs = [row for row in await hub_rows(db) if row.enabled]
    bill = None
    if billing_members:
        demands = await _hauling_demands(db, billing_members)
        overlaps = source_overlap_types(
            demands, {member.id: member for member in billing_members}
        )
        bill = await combined_bill_view(
            db,
            demands,
            hubs,
            overlaps=overlaps,
            pickups=await pickup_map(db),
        )
    # The acquisition set's market reads: the walk over the not-built
    # rows — market lines join the haul trips beside the members';
    # LP lines price their market alt (the offer stays the primary
    # cost, and they never haul — redeemed at the offer stations).
    acq_rows = []
    market_gaps: dict[int, int] = {}
    lp_gaps: dict[int, int] = {}
    for row in acquisition:
        if row.get("acquire_via") == "LP store":
            lp_gaps[row["type_id"]] = row["count"]
        else:
            market_gaps[row["type_id"]] = row["count"]

    async def _walk(gaps: dict[int, int]):
        if not hubs or not gaps:
            return None
        return await combined_bill_view(
            db,
            [
                PlanDemand(
                    plan_id=0,
                    label="Acquisition set",
                    gaps=dict(gaps),
                )
            ],
            hubs,
        )

    market_bill = await _walk(market_gaps)
    lp_bill = await _walk(lp_gaps)
    by_type: dict[int, object] = {}
    for source in (market_bill, lp_bill):
        if source:
            for line in source.lines + source.unlisted:
                by_type[line.type_id] = line
    for row in acquisition:
        entry = {**row, "quote": by_type.get(row["type_id"])}
        offer = lp_costs.get(row["type_id"])
        if row.get("acquire_via") == "LP store" and offer is not None:
            # Whole offers only — the LP store sells in lots; the
            # estimate rounds up to the covering offer count.
            offers = -(-row["count"] // offer.quantity)
            entry["offer"] = offer
            entry["offer_count"] = offers
            entry["offer_isk"] = offer.isk_cost * offers
            entry["offer_lp"] = offer.lp_cost * offers
        acq_rows.append(entry)
    # The trips merge: the member bill's plus the acquisition market
    # rows', grouped by hub label (the acquisition's shares carry no
    # plan link — the label names the set).
    trips: dict[str, dict] = {}
    for source in (bill, market_bill):
        if source is None:
            continue
        for trip in source.trips:
            entry = trips.setdefault(
                trip.hub,
                {"hub": trip.hub, "lines": 0, "isk": 0.0, "m3": 0.0, "short": 0},
            )
            entry["lines"] += len(trip.lines)
            entry["isk"] += trip.isk
            entry["m3"] += trip.m3
            entry["short"] += trip.short_lines
    # The acquisition row's Trip chip: the hub its market line rides.
    trip_by_type: dict[int, str] = {}
    if market_bill is not None:
        for trip in market_bill.trips:
            for line in trip.lines:
                trip_by_type[line.type_id] = trip.hub

    return templates.TemplateResponse(
        request,
        "fit.html",
        {
            "authenticated": True,
            "active": "fits",
            "group": group,
            "pinned": pinned,
            "members": [
                {"plan": member, "badge": status_badge(member)}
                for member in members
            ],
            "status_counts": status_counts,
            "acquisition": acq_rows,
            "lp_costs": lp_costs,
            "bill": bill,
            "trips": sorted(trips.values(), key=lambda t: -t["isk"]),
            "trip_by_type": trip_by_type,
            "waves": waves,
            "member_slice": member_slice,
        },
    )
