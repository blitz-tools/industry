"""Markets section (M15's market manager): the synced market sources —
the sync_hubs registry page.

The sibling surface to the structures registry (the design/markets
mockup is the spec): seeded trade hubs toggle enable/disable without
deletion, custom region hubs and player-structure markets carry full
CRUD. Observability is admin-level (owner direction 2026-11-30): sync
families and rate-limit headroom render on Admin > Observability, not
here — and user-facing pages never point at admin surfaces (a future
multi-user/RBAC system decides who sees those). Page renders stay
DB-pure — ESI (region name resolution) happens at save time and in the
type-ahead endpoints only, through the cached public client.
"""

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..deps import DbDep, EsiDep, is_authenticated
from ..esi.assets import OWNER_CORPORATION
from ..esi.client import ESIError
from ..industry import header_sort_links, parse_sort_params
from ..markets import (
    FORGE_REGION_ID,
    KIND_LABELS,
    KIND_REGION,
    KIND_STRUCTURE,
    MARKETS_SCOPE,
    HubRow,
    hub_label,
    hub_rows,
    region_suggestions,
    structure_scope_held,
    structure_suggestions,
)
from ..models import (
    BuildPlan,
    Character,
    CorpMarketOrder,
    SyncHub,
    UniverseLocation,
    UniverseRegion,
)
from ..opportunities import opportunity_scan_cached, scan_cache_age_seconds
from ..plans import status_badge
from ..presence import (
    current_orders_view,
    expected_returns_view,
)
from ..sourcing import sale_recommendation
from ..templates import templates
from ..wallet import (
    per_item_view,
    realized_pl_series,
    realized_plans_overview,
    wallet_flow_chart,
)

# The per-plan table's sortable columns in header order, with each
# column's natural first direction (#362's remainder, the jobs/journal
# pattern): names and statuses A→Z, counts and money biggest-first.
ANALYTICS_SORT_KEYS: tuple[tuple[str, str], ...] = (
    ("plan", "asc"),
    ("status", "asc"),
    ("units", "desc"),
    ("returns", "desc"),
    ("install", "desc"),
    ("expenses", "desc"),
    ("expected", "desc"),
    ("net", "desc"),
    ("entries", "desc"),
)

# The opportunities table's sortable columns in header order, with
# each column's natural first direction (#495). The screen opens at
# markup desc — the biggest markups lead, the 30-day ISK volume beside
# them the trap-check.
OPPORTUNITY_SORT_KEYS: tuple[tuple[str, str], ...] = (
    ("name", "asc"),
    ("build", "asc"),
    ("sell", "desc"),
    ("profit", "desc"),
    ("markup", "desc"),
    ("volume_isk", "desc"),
    ("volume_units", "desc"),
    ("per_day", "desc"),
    ("supply", "asc"),
)

# The markup column's filter chips (the "appropriate markup" gate): the
# rendered presets plus the unfiltered default.
OPPORTUNITY_MARKUP_FLOORS: tuple[int, ...] = (10, 25, 50, 100)
_ANALYTICS_SORT_VALUE = {
    "plan": lambda row: row["plan"].name.lower(),
    "status": lambda row: (row["plan"].status, row["plan"].name.lower()),
    "units": lambda row: row["plan"].units,
    "returns": lambda row: row["tagged_revenue_total"],
    "install": lambda row: row["install_actual"],
    "expenses": lambda row: row["expense_total"],
    # Nones sort last in both directions (the -inf sentinel).
    "expected": lambda row: (
        row["expected"]["expected_net"] if row.get("expected") else float("-inf")
    ),
    "net": lambda row: row["net_realized"],
    "entries": lambda row: row["entries"],
}

router = APIRouter()


def _login() -> RedirectResponse:
    return RedirectResponse("/", status_code=302)


async def _resolve_region_name(
    db: DbDep, esi: EsiDep, region_id: int
) -> str | None:
    """A region's name: ESI's region endpoint (public, ETag-cached)
    first, the local universe_regions row as fallback when ESI is
    unreachable — the resolve_system shape. None when neither source
    knows the id."""
    try:
        body = await esi.get_public(f"/universe/regions/{region_id}/")
    except ESIError:
        body = None
    if body is not None and body.get("name"):
        return str(body["name"])
    return (
        await db.execute(
            select(UniverseRegion.name).where(UniverseRegion.region_id == region_id)
        )
    ).scalar_one_or_none()


async def _page_context(request: Request, db: DbDep) -> dict:
    """The shared render context (the GET page and the 422 re-render
    build the same page)."""
    rows = await hub_rows(db)
    region_hubs = [row for row in rows if row.kind == KIND_REGION]
    structure_hubs = [row for row in rows if row.kind == KIND_STRUCTURE]
    return {
        "authenticated": True,
        "active": "markets",
        "region_hubs": region_hubs,
        "structure_hubs": structure_hubs,
        "kind_labels": KIND_LABELS,
        "structure_scope_held": await structure_scope_held(db),
        "markets_scope": MARKETS_SCOPE,
        "show_form": False,
        "form_hub": None,
        "form_errors": None,
        "form_values": None,
    }


@router.get("/markets")
async def markets_page(
    request: Request,
    db: DbDep,
    form: str | None = None,
    hub: int | None = None,
):
    """The market manager page. DB-pure: hub_rows ensures the seed hubs
    (a DB-only write), the families and headroom cards read the stored
    dataset, and no ESI call happens on a passive load."""
    if not is_authenticated(request):
        return _login()
    context = await _page_context(request, db)
    # The form panel: the Add market button (?form=add) or a custom
    # hub's Edit link (?hub=<id>) reveals it. Seed rows never edit —
    # they toggle, so a seed id here leaves the panel hidden.
    if hub is not None:
        form_hub = (
            await db.execute(select(SyncHub).where(SyncHub.id == hub))
        ).scalar_one_or_none()
        if form_hub is not None and not form_hub.is_seed:
            context["show_form"] = True
            context["form_hub"] = form_hub
    elif form == "add":
        context["show_form"] = True
    return templates.TemplateResponse(request, "markets.html", context)


async def campaign_listing_view(
    db: AsyncSession, plans: list[BuildPlan], hubs: list[HubRow]
) -> dict[int, dict]:
    """#530 (the Traded where column's second half, owner direction
    2026-12-26): the campaign's listing read — where the output IS
    (or should be) listed. The LISTED half: the corporation's active
    sell orders for the plan's target name the market(s) (the
    corp-market-orders family, #365's own-orders sync — the sells
    read is_buy_order NULL, the sync's live-verified shape). The
    IDEAL half (when nothing is listed): the sell recommendation's
    pick — the highest floor ask across the enabled hubs (#190's
    engine, #490's decision of record: best ask, depth and velocity
    beside it, the judgment stays the owner's). One own-orders read
    over every target, one recommendation per distinct target (the
    campaigns of one type share the read); the where-history rides
    the caller's tooltip for the record."""
    if not plans or not hubs:
        return {}
    targets = sorted({plan.target_type_id for plan in plans})
    listed_rows = (
        await db.execute(
            select(
                CorpMarketOrder.type_id,
                CorpMarketOrder.location_id,
                CorpMarketOrder.price,
                CorpMarketOrder.volume_remain,
                CorpMarketOrder.volume_total,
            )
            .where(
                CorpMarketOrder.owner_type == OWNER_CORPORATION,
                CorpMarketOrder.owner_id == plans[0].corporation_id,
                CorpMarketOrder.type_id.in_(targets),
                or_(CorpMarketOrder.is_buy_order.is_(None),
                    CorpMarketOrder.is_buy_order.is_(False)),
            )
            .order_by(CorpMarketOrder.price)
        )
    ).all()
    location_names: dict[int, str | None] = {}
    location_ids = {row.location_id for row in listed_rows} - {None}
    if location_ids:
        location_names = dict(
            (
                await db.execute(
                    select(
                        UniverseLocation.location_id, UniverseLocation.name
                    ).where(UniverseLocation.location_id.in_(location_ids))
                )
            ).all()
        )
    listed: dict[int, list[dict]] = {}
    for row in listed_rows:
        listed.setdefault(row.type_id, []).append(
            {
                "location_id": row.location_id,
                "name": location_names.get(row.location_id),
                "price": row.price,
                "volume_remain": row.volume_remain,
                "volume_total": row.volume_total,
            }
        )
    by_target: dict[int, dict] = {}
    for plan in plans:
        target = plan.target_type_id
        if target in by_target:
            continue  # one recommendation per distinct target
        ideal = None
        if target not in listed:
            recommendation = await sale_recommendation(
                db, hubs, target, plan.units
            )
            if recommendation.recommended is not None:
                pick = recommendation.recommended
                ideal = {
                    "hub": pick.hub.name,
                    "ask": pick.ask,
                    "ask_volume": pick.ask_volume,
                    "per_day": pick.per_day,
                    "covers": pick.covers,
                }
        by_target[target] = {"listed": listed.get(target, []), "ideal": ideal}
    return {plan.id: by_target[plan.target_type_id] for plan in plans}


@router.get("/markets/analytics")
async def markets_analytics_page(request: Request, db: DbDep):
    """The market analytics dashboard (M17's aggregation layer, owner
    direction 2026-12-15): realized P&L per plan with drill-down into
    each plan's Market tab (the per-plan granularity's home — this
    page links, it never duplicates), the totals tiles, and the
    wallet flow chart migrated here from /corp/wallets (the wallets
    page keeps the balances, journal, and reconciliation; the
    analytics live under the Market nav). The per-plan rows sort
    server-side (the jobs/journal pattern: whitelisted keys, natural
    first directions, unknown values dropping silently back to the
    newest-first default), and the commodity drill-down
    (owner direction 2026-12-17: the markets-to-target chips link
    here) filters them with ?target=<type_id> — the totals tiles
    aggregate the filtered set, garbage dropping the filter silently.
    DB-pure — everything reads the synced ledger tables."""
    if not is_authenticated(request):
        return _login()
    main = (
        await db.execute(select(Character).where(Character.is_main))
    ).scalar_one_or_none()
    corporation_id = main.corporation_id if main is not None else None
    rows = await realized_plans_overview(db)
    # #530: the listing read — the listed markets when the campaign's
    # output is up, the ideal market when it is not (the Traded where
    # column's second half; the where-history rides the tooltip).
    listing = await campaign_listing_view(
        db, [row["plan"] for row in rows], await hub_rows(db)
    )
    for row in rows:
        row["listing"] = listing.get(row["plan"].id)
    # The Expected column (owner direction 2026-12-23): the
    # at-calculation pin refined by the observed market drag —
    # attached before the filter/sort so the drill-down carries it.
    expected = await expected_returns_view(db, [row["plan"] for row in rows])
    for row in rows:
        row["expected"] = expected.get(row["plan"].id)
    # The commodity drill-down (owner direction 2026-12-17): the
    # markets-to-target chips link here with ?target=<type_id>, and the
    # per-plan rows filter to the campaigns that delivered that
    # commodity — the totals tiles aggregate the filtered set. Garbage
    # and unknown ids drop the filter silently.
    target_state = (request.query_params.get("target") or "").strip()
    target = int(target_state) if target_state.isdigit() else None
    sort, sort_desc = parse_sort_params(request.query_params, ANALYTICS_SORT_KEYS)
    target_name = None
    target_clear_url = None
    if target is not None:
        target_name = next(
            (
                row["plan"].target_name
                for row in rows
                if row["plan"].target_type_id == target
            ),
            None,
        )
        rows = [
            row for row in rows if row["plan"].target_type_id == target
        ]
        # The clear control (owner direction 2026-12-17): strips the
        # target param while keeping any active sort — the filtered
        # read's escape hatch rides the section's indicator.
        clear_pairs = []
        if sort:
            clear_pairs = [
                ("sort", sort),
                ("dir", "desc" if sort_desc else "asc"),
            ]
        target_clear_url = "/markets/analytics" + (
            ("?" + urlencode(clear_pairs)) if clear_pairs else ""
        )
    if sort:
        # The rows are composed dicts (the ledger read), so the sort is
        # Python-side — stable, keeping the newest-first order as the
        # tiebreak.
        rows.sort(
            key=_ANALYTICS_SORT_VALUE[sort], reverse=sort_desc
        )
    pl_series = await realized_pl_series(db, corporation_id or 0)
    pl_chart = wallet_flow_chart(pl_series) if pl_series else None
    per_item = await per_item_view(db, corporation_id or 0)
    orders = await current_orders_view(db, corporation_id)
    totals = {
        "net": sum(row["net_realized"] for row in rows),
        "revenue": sum(row["tagged_revenue_total"] for row in rows),
        "install": sum(row["install_actual"] for row in rows),
        # #565: the expenses tile carries the raw-material accounting
        # — tagged plus imputed — so the tiles add up against the net.
        "expenses": sum(row["expense_total"] for row in rows),
        "plans": len(rows),
    }
    return templates.TemplateResponse(
        request,
        "market_analytics.html",
        {
            "authenticated": True,
            "active": "market-analytics",
            "rows": rows,
            "totals": totals if rows else None,
            "pl_chart": pl_chart,
            "per_item": per_item,
            "orders": orders,
            "sort": sort,
            "sort_desc": sort_desc,
            "target": target,
            "target_name": target_name,
            "target_clear_url": target_clear_url,
            "sort_links": header_sort_links(
                "/markets/analytics",
                ANALYTICS_SORT_KEYS,
                sort,
                sort_desc,
                [("target", str(target))] if target is not None else [],
            ),
            "status_badge": status_badge,
        },
    )


@router.get("/markets/opportunities")
async def markets_opportunities_page(
    request: Request,
    db: DbDep,
    mkt: str = "",
    near: str = "",
    floor: str = "",
    bp: str = "",
    sort: str = "",
    dir: str = "",
):
    """The opportunities screen (#495): the buildable items that will
    sell at a markup, scanned against one target market — the build
    side prices at the auto walk across every enabled hub (#490's
    engine), the sell side at the target's floor ask (else the 30-day
    average, the basis marked), and the liquidity columns (turnover,
    velocity, days of supply) from the target region's candles. The
    target defaults to the first enabled player structure (the owner's
    Amamake), else the liquidity-reference region; every enabled hub
    is selectable. Producible-only by default, the skill/blueprint
    near-misses behind the toggle, the blueprint slice (`owned` /
    `missing`) over the same rows, the run-short rows carrying the
    now/ideal Plan chips (the skill-only near-misses a Train chip);
    server-side sort with markup desc
    the opening read. DB-pure and computed on demand — the liquidity
    pre-filter keeps the scan seconds-scale."""
    if not is_authenticated(request):
        return _login()
    rows = [row for row in await hub_rows(db) if row.enabled]
    if not rows:
        return templates.TemplateResponse(
            request,
            "opportunities.html",
            {
                "authenticated": True,
                "active": "market-opportunities",
                "hubs": [],
                "target": None,
                "scan": None,
                "table_rows": [],
                "sort": None,
                "sort_desc": False,
                "sort_links": {},
                "near": False,
                "near_count": 0,
                "floor": None,
                "floor_links": {},
                "bp": None,
                "bp_links": {},
                "target_links": {},
            },
        )
    # The default target: the first enabled player structure (the
    # owner's Amamake registry), else the liquidity-reference region,
    # else the first enabled row. `mkt` follows the planner's
    # absence-means-default rule; an unknown id falls back.
    default = next(
        (row for row in rows if row.kind == KIND_STRUCTURE),
        next(
            (row for row in rows if row.region_id == FORGE_REGION_ID),
            rows[0],
        ),
    )
    target: HubRow = default
    if mkt.strip().isdigit():
        wanted = int(mkt)
        target = next(
            (row for row in rows if row.id == wanted),
            default,
        )
    include_near = near.strip() == "1"
    # The blueprint slice (the owner's filter ask, 2026-12-25): `owned`
    # keeps the candidates whose chain blueprints the pool already
    # holds, `missing` the candidates with at least one blueprint gap —
    # the acquisition decisions. Both slices are defined over the
    # near-miss rows (every missing-blueprint row IS a near-miss, and
    # an owned slice without them would be a no-op — producible rows
    # hold their blueprints by definition), so an active slice implies
    # the toggle's shown state. Garbage drops silently (the floor's
    # rule).
    blueprint_state = (
        bp.strip() if bp.strip() in ("owned", "missing") else None
    )
    near_effective = include_near or blueprint_state is not None
    markup_floor = (
        float(floor)
        if floor.strip().replace(".", "", 1).isdigit()
        and float(floor) > 0
        else None
    )
    # The cached scan (owner direction 2026-12-24): one scan per
    # (target, near-miss rows — the toggle or an active slice sets it)
    # per window — the sort, floor, and slice clicks re-render over the
    # cached rows instead of re-walking the books, and a seconds-scale
    # event-loop-blocking compute can't stack behind a burst of view
    # changes.
    scan = await opportunity_scan_cached(
        db,
        target=target,
        buy_hubs=rows,
        include_near_misses=near_effective,
    )
    scan_age = (
        round(scan_cache_age_seconds(scan)) if scan is not None else None
    )
    # The rows' view shape: the scan is the one truth, the route adds
    # the display state (the plan chip's href, the near-miss flags'
    # links) and sorts. A markup floor drops the rows below it — the
    # "appropriate markup" gate; unpriced rows drop with it (a floor
    # is a focus ask, and an unpriced row cannot clear it).
    table_rows = []
    if scan is not None:
        for row in scan.rows:
            if markup_floor is not None:
                if row.markup is None or row.markup < markup_floor:
                    continue
            # The blueprint slice rides the floor (the same route-side
            # filter over the cached rows): `owned` keeps the rows
            # whose chain blueprints the pool already holds (a
            # producible row holds them by definition; so does a
            # near-miss missing only skills), `missing` the rows with
            # a gap.
            if blueprint_state == "owned" and row.blueprint_gaps:
                continue
            if blueprint_state == "missing" and not row.blueprint_gaps:
                continue
            plan_href = (
                "/planner?target="
                + str(row.type_id)
                + (f"&qty={row.plan_qty}" if row.plan_qty and row.plan_qty != 1 else "")
            )
            # The now-plan chip (the owner's ask, 2026-12-25): the
            # achievable count when the pool's BPC runs fall short of
            # the ideal — the plan against what is actually possible
            # right now. None when the row is clean, the pools cover
            # nothing, or skills already gate the build (a near-miss's
            # "now" is zero regardless of runs).
            now_href = None
            if (
                row.runs_short is not None
                and row.runs_short.qty_now >= 1
                and not row.near_miss
            ):
                now_href = (
                    f"/planner?target={row.type_id}"
                    f"&qty={row.runs_short.qty_now}"
                )
            # The training chip (the owner's ask, 2026-12-25): the
            # skill-only near-misses — every chain blueprint held, the
            # gap training alone — deep-link M13's planner, which
            # computes the per-character plans toward this build. The
            # default pool matches the scan's own.
            train_href = (
                "/training?target=" + str(row.type_id)
                if row.near_miss and row.skill_gaps and not row.blueprint_gaps
                else None
            )
            table_rows.append(
                {
                    "row": row,
                    "plan_href": plan_href,
                    "now_href": now_href,
                    "train_href": train_href,
                    "sell_basis_label": {
                        "ask": "the floor ask",
                        "avg": "the 30-day average",
                        "none": None,
                    }[row.sell_basis],
                }
            )
    sort_key, sort_desc = parse_sort_params(
        request.query_params, OPPORTUNITY_SORT_KEYS
    )
    if sort_key is None:
        sort_key, sort_desc = "markup", True

    def _sort_value(entry):
        row = entry["row"]
        if sort_key == "name":
            return row.name.lower()
        if sort_key == "build":
            return (row.build_cost_per is not None, row.build_cost_per or 0.0)
        if sort_key == "sell":
            return (row.sell_price is not None, row.sell_price or 0.0)
        if sort_key == "profit":
            return (row.profit_per is not None, row.profit_per or 0.0)
        if sort_key == "markup":
            return (row.markup is not None, row.markup or 0.0)
        if sort_key == "volume_isk":
            return row.volume_isk
        if sort_key == "volume_units":
            return row.volume_units
        if sort_key == "per_day":
            return (row.per_day is not None, row.per_day or 0.0)
        if sort_key == "supply":
            # Ascending: the least-saturated books first; an unknown
            # supply (no book or no candles) sorts last.
            return (
                row.days_of_supply is not None,
                -(row.days_of_supply or 0.0),
            )
        return 0.0

    table_rows.sort(key=_sort_value, reverse=sort_desc)
    # The carried state: every control's link preserves the others —
    # the target, the toggle, the floor, and the blueprint slice (each
    # control drops only itself).
    def _carry(drop: frozenset[str] = frozenset()) -> list[tuple[str, str]]:
        params: list[tuple[str, str]] = []
        if "mkt" not in drop:
            params.append(("mkt", str(target.id)))
        if include_near and "near" not in drop:
            params.append(("near", "1"))
        if markup_floor is not None and "floor" not in drop:
            params.append(("floor", str(markup_floor)))
        if blueprint_state is not None and "bp" not in drop:
            params.append(("bp", blueprint_state))
        return params

    sort_links = header_sort_links(
        "/markets/opportunities",
        OPPORTUNITY_SORT_KEYS,
        sort_key,
        sort_desc,
        _carry(),
    )
    # The near toggle reads the effective state (an active slice
    # implies the near-miss rows), and its off link clears the slice
    # with it — hiding the near-miss rows while keeping a slice
    # defined over them would render an empty table, a no-op click.
    near_links = {
        "on": "/markets/opportunities?"
        + urlencode([*_carry({"near"}), ("near", "1")]),
        "off": "/markets/opportunities?" + urlencode(_carry({"near", "bp"})),
    }
    floor_links = {
        str(value): "/markets/opportunities?"
        + urlencode([*_carry({"floor"}), ("floor", str(value))])
        for value in OPPORTUNITY_MARKUP_FLOORS
    }
    floor_links["clear"] = "/markets/opportunities?" + urlencode(
        _carry({"floor"})
    )
    bp_links = {
        "any": "/markets/opportunities?" + urlencode(_carry({"bp"})),
        "owned": "/markets/opportunities?"
        + urlencode([*_carry({"bp"}), ("bp", "owned")]),
        "missing": "/markets/opportunities?"
        + urlencode([*_carry({"bp"}), ("bp", "missing")]),
    }
    target_links = {
        row.id: "/markets/opportunities?"
        + urlencode([*_carry({"mkt"}), ("mkt", str(row.id))])
        for row in rows
    }
    return templates.TemplateResponse(
        request,
        "opportunities.html",
        {
            "authenticated": True,
            "active": "market-opportunities",
            "hubs": [
                {"id": row.id, "label": hub_label(row)} for row in rows
            ],
            "target": {"id": target.id, "label": hub_label(target)},
            "scan": scan,
            "table_rows": table_rows,
            "sort": sort_key,
            "sort_desc": sort_desc,
            "sort_links": sort_links,
            "near": near_effective,
            "near_count": (scan.near_misses_hidden if scan else 0),
            "near_links": near_links,
            "floor": markup_floor,
            "floor_links": floor_links,
            "bp": blueprint_state,
            "bp_links": bp_links,
            "target_links": target_links,
            "horizon_days": 3,
            "scan_age": scan_age,
        },
    )


@router.get("/markets/regions/search")
async def markets_regions_search(
    request: Request, db: DbDep, esi: EsiDep, q: str = ""
):
    """The add form's region type-ahead (action-triggered, so the
    catalog ensure's ESI calls are allowed here — like the structures
    system search)."""
    if not is_authenticated(request):
        return JSONResponse({"regions": []}, status_code=403)
    return JSONResponse({"regions": await region_suggestions(db, esi, q)})


@router.get("/markets/structures/search")
async def markets_structures_search(request: Request, db: DbDep, q: str = ""):
    """The add form's player-structure type-ahead over the asset sync's
    sightings. DB-only."""
    if not is_authenticated(request):
        return JSONResponse({"structures": []}, status_code=403)
    return JSONResponse({"structures": await structure_suggestions(db, q)})


@router.post("/markets")
async def markets_save(request: Request, db: DbDep, esi: EsiDep):
    """Add a market source, or rename a custom one. Adding an
    already-listed region is an idempotent no-op (303, nothing changed —
    re-enabling is the toggle's deliberate act, never the add form's);
    custom adds land enabled — whether the sync loop actually syncs a
    hub is the headroom gate's job, not the form's."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    form = await request.form()

    errors: list[str] = []
    kind = form.get("kind", "")
    if kind not in (KIND_REGION, KIND_STRUCTURE):
        errors.append("Pick a market type.")
    hub_id = (form.get("hub_id", "") or "").strip()
    hub_id = int(hub_id) if hub_id.isdigit() else None
    region_id = (form.get("region_id", "") or "").strip()
    region_id = int(region_id) if region_id.isdigit() else None
    location_id = (form.get("location_id", "") or "").strip()
    location_id = int(location_id) if location_id.isdigit() else None
    name = (form.get("name", "") or "").strip()

    hub = None
    if hub_id is not None:
        hub = (
            await db.execute(select(SyncHub).where(SyncHub.id == hub_id))
        ).scalar_one_or_none()
        if hub is None or hub.is_seed:
            errors.append("That market no longer exists.")

    sighting: UniverseLocation | None = None
    if not errors and hub is None:
        if kind == KIND_REGION:
            if region_id is None:
                errors.append("Pick a region from the list.")
        else:
            if location_id is None:
                errors.append("Pick a structure from the list.")
            else:
                sighting = (
                    await db.execute(
                        select(UniverseLocation).where(
                            UniverseLocation.location_id == location_id,
                            UniverseLocation.kind == "structure",
                        )
                    )
                ).scalar_one_or_none()
                if sighting is None or sighting.restricted or not sighting.name:
                    errors.append(
                        "Pick a structure from the list — restricted sightings "
                        "cannot be markets."
                    )

    if errors:
        context = await _page_context(request, db)
        context["show_form"] = True  # errors render inside the panel
        context["form_hub"] = hub
        context["form_errors"] = errors
        context["form_values"] = {
            "kind": kind,
            "region_id": region_id,
            "location_id": location_id,
            "name": name,
        }
        return templates.TemplateResponse(
            request, "markets.html", context, status_code=422
        )

    # Rename (custom hubs only — the target is immutable; changing a
    # hub's region or structure is delete + re-add).
    if hub is not None:
        if name:
            hub.name = name
            await db.commit()
        return RedirectResponse("/markets", status_code=303)

    if kind == KIND_REGION:
        # Idempotent no-op on an already-listed region (a raced insert
        # hits the partial unique and degrades the same way — never a
        # 500).
        existing = (
            await db.execute(
                select(SyncHub).where(SyncHub.region_id == region_id)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return RedirectResponse("/markets", status_code=303)
        resolved_name = await _resolve_region_name(db, esi, region_id)
        if resolved_name is None:
            context = await _page_context(request, db)
            context["show_form"] = True
            context["form_errors"] = [
                "That region could not be resolved — pick one from the list."
            ]
            context["form_values"] = {
                "kind": kind,
                "region_id": region_id,
                "location_id": location_id,
                "name": name,
            }
            return templates.TemplateResponse(
                request, "markets.html", context, status_code=422
            )
        hub = SyncHub(
            kind=KIND_REGION,
            name=name or resolved_name,
            region_id=region_id,
            enabled=True,
            is_seed=False,
        )
    else:
        existing = (
            await db.execute(
                select(SyncHub).where(SyncHub.location_id == location_id)
            )
        ).scalar_one_or_none()
        if existing is not None:
            return RedirectResponse("/markets", status_code=303)
        hub = SyncHub(
            kind=KIND_STRUCTURE,
            name=name or sighting.name,
            location_id=location_id,
            enabled=True,
            is_seed=False,
        )
    db.add(hub)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
    return RedirectResponse("/markets", status_code=303)


@router.post("/markets/{hub_id}/toggle")
async def markets_toggle(request: Request, db: DbDep, hub_id: int):
    """Flip a hub's enabled flag — any hub, seeded or custom. This is
    the deliberate enable control (the staged rollout's owner act); the
    headroom card is the same gate rendered legibly, and the add form
    never bypasses it."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    hub = (
        await db.execute(select(SyncHub).where(SyncHub.id == hub_id))
    ).scalar_one_or_none()
    if hub is not None:
        hub.enabled = not hub.enabled
        await db.commit()
    return RedirectResponse("/markets", status_code=303)


@router.post("/markets/{hub_id}/delete")
async def markets_delete(request: Request, db: DbDep, hub_id: int):
    """Delete a custom market. Seed rows redirect untouched — the five
    trade hubs toggle, they never delete (the structures missing-row
    no-op pattern)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    hub = (
        await db.execute(select(SyncHub).where(SyncHub.id == hub_id))
    ).scalar_one_or_none()
    if hub is not None and not hub.is_seed:
        await db.delete(hub)
        await db.commit()
    return RedirectResponse("/markets", status_code=303)
