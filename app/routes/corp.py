"""Corporation section: the overview page, the corporation asset browser,
and the data sub-pages (blueprints, jobs, wallets — plus stub slots for
future ones).

The section targets exactly one corporation — the main character's (see
`Character.is_main`). The overview resolves that corporation and runs the
role gate: the main's tokens stand in for the corp on corp-scoped ESI
calls, which only works while they hold Director or CEO. Sub-pages stay
inaccessible until the gate passes, so users never hit guaranteed-403
syncs; every failure mode gets an explanatory state on the overview
instead (same philosophy as restricted-structure parking).

The corporation assets page reuses the character browser's view layer
(`app/assets.py` is owner-parameterized) and the same background sync
machinery (`app/esi/assets.py`); its renders are pure DB reads like the
character page — only the render-time role gate touches ESI, through the
ETag cache.
"""

import re
from datetime import datetime
from urllib.parse import parse_qsl, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from ..assets import (
    apply_region_filter,
    carry_query,
    corp_sync_note,
    corporation_offices,
    humanize_sync_age,
    is_office_location,
    keep_selected_category,
    owner_sync_status,
    parse_category,
    parse_direction,
    parse_region,
    parse_sort,
    sort_headers,
    structure_page,
    system_groups,
)
from ..deps import DbDep, EsiDep, is_authenticated
from ..esi.assets import (
    KIND_CORP_BLUEPRINTS,
    KIND_CORP_JOBS,
    KIND_CORP_WALLET_JOURNAL,
    OWNER_CORPORATION,
    sync_corporation,
)
from ..esi.client import ESIClient
from ..esi.roles import CorpAccess, check_corp_access
from ..esi.universe import UniverseResolver
from ..industry import (
    TECH_CHOICES,
    blueprint_facet_options,
    blueprint_facets,
    blueprint_param_pairs,
    blueprint_plan_chips,
    blueprint_sort_links,
    corporation_blueprints,
    corporation_jobs,
    header_sort_links,
    jobs_sort_keys,
    normalize_blueprint_filters,
    parse_blueprint_params,
    parse_sort_params,
)
from ..loyalty import (
    corp_loyalty_balances,
    corp_loyalty_history,
    distribute_corp_loyalty,
    loyalty_issuer_candidates,
    set_corp_loyalty_balance,
)
from ..margins import blueprint_price_chips
from ..markets import default_market_hub
from ..models import Character, DataSync, UniverseCorporation, WalletDivision
from ..paging import pager_entries, pager_window
from ..sync_now import spawn_sync
from ..templates import templates
from ..wallet import (
    dismiss_entry,
    tag_entry,
    taggable_plans,
    untag_entry,
    wallet_divisions_view,
    wallet_flow_chart,
    wallet_flow_series,
    wallet_journal_page,
)
from . import trusted_target

router = APIRouter()

CORP_PAGES: dict[str, str] = {}

CORP_ASSETS_FRAGMENT_BASE = "/corp/assets/structure"

# Pages the shared sync button may return to.
SYNC_BACK_TARGETS = frozenset(
    {"/corp/assets", "/corp/blueprints", "/corp/jobs", "/corp/wallets"}
)


async def _load_main(db) -> Character | None:
    return (
        await db.execute(select(Character).where(Character.is_main))
    ).scalar_one_or_none()


def _resolve_corporation_id(main: Character) -> int | None:
    """The main's persisted corporation id — DB-pure (#330's slice, the
    roster-page precedent): the character sync resolves and persists
    it (the wallet kind's public-sheet pass), so renders never touch
    ESI. None before the first sync after a fresh registration."""
    return main.corporation_id


async def _cached_corporation_name(db, corporation_id: int | None) -> str | None:
    """The synced corporation name from universe_corporations — the
    render read (#330's slice): the sync's corporation_name upserts
    the cache, so the page serves the resolved row and never blocks
    on live ESI. None before the first sync names it."""
    if not corporation_id:
        return None
    row = await db.get(UniverseCorporation, corporation_id)
    return row.name if row is not None else None


async def _resolve_corporation(db, main: Character) -> tuple[int | None, str | None]:
    """The corporation id plus its synced name (overview only — data
    pages need just the id; both reads are DB-pure)."""
    corporation_id = _resolve_corporation_id(main)
    return corporation_id, await _cached_corporation_name(db, corporation_id)


@router.get("/corp")
async def corp_overview(request: Request, db: DbDep, esi: EsiDep):
    """Corporation landing page: the main character, their corporation,
    and the role-gate status that unlocks the sub-pages."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)

    main = await _load_main(db)
    access = CorpAccess("no-main")
    corporation_id = None
    corporation_name_text = None
    if main is not None:
        corporation_id, corporation_name_text = await _resolve_corporation(db, main)
        access = await check_corp_access(esi, main)

    return templates.TemplateResponse(
        request,
        "corp_overview.html",
        {
            "authenticated": True,
            "active": "corp",
            "main": main,
            "corporation_id": corporation_id,
            "corporation_name": corporation_name_text,
            "access": access,
        },
    )


@router.get("/corp/assets")
async def corp_assets_page(request: Request, db: DbDep, esi: EsiDep):
    """The corporation asset browser: the main's corporation snapshot in
    the same system → structure shape as the character page, plus the
    office summary (the shared inventory pool). Pure DB reads apart from
    the render-time role gate."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)

    main = await _load_main(db)
    if main is None or (await check_corp_access(esi, main)).status != "ok":
        return RedirectResponse("/corp", status_code=302)
    corporation_id = _resolve_corporation_id(main)

    selected_category = parse_category(request.query_params.get("category"))
    view = await system_groups(
        db,
        owner_ids=[corporation_id] if corporation_id else [],
        category=selected_category,
        owner_type=OWNER_CORPORATION,
    )
    selected_region = await apply_region_filter(
        db, view, parse_region(request.query_params.get("region"))
    )
    keep_selected_category(view, selected_category)

    sync = (
        await owner_sync_status(db, OWNER_CORPORATION, corporation_id)
        if corporation_id
        else None
    )
    return templates.TemplateResponse(
        request,
        "corp_assets.html",
        {
            "authenticated": True,
            "active": "corp-assets",
            "corporation_id": corporation_id,
            "view": view,
            "selected_region": selected_region,
            "selected_category": selected_category,
            "offices": (
                await corporation_offices(db, corporation_id)
                if corporation_id
                else []
            ),
            "sync_note": corp_sync_note(sync),
            "last_sync_text": humanize_sync_age(sync.synced_at if sync else None),
            "page_size": request.app.state.settings.assets_page_size,
        },
    )


@router.get("/corp/assets/structure/{location_id}")
async def corp_structure_fragment(
    request: Request, db: DbDep, location_id: int, page: int = 1
):
    """Per-structure panel contents for the corporation browser. Same
    fetch-target contract as the character fragment (401 HTML on auth
    failure); no owner column — the page names the single owner."""
    if not is_authenticated(request):
        return HTMLResponse(
            "<p class='warn'>Not authorized — reload the page to sign in.</p>",
            status_code=401,
        )

    main = await _load_main(db)
    corporation_id = main.corporation_id if main is not None else None
    if corporation_id is None:
        return HTMLResponse(
            "<p class='warn'>No corporation targeted — set a main character.</p>",
            status_code=409,
        )

    category = parse_category(request.query_params.get("category"))
    sort = parse_sort(request.query_params.get("sort"))
    direction = parse_direction(request.query_params.get("dir"))
    page_size = request.app.state.settings.assets_page_size
    rows, total, used_page = await structure_page(
        db,
        location_id,
        page=page,
        page_size=page_size,
        owner_ids=[corporation_id],
        category=category,
        sort=sort,
        direction=direction,
        owner_type=OWNER_CORPORATION,
    )
    pages = max(1, -(-total // page_size))
    return templates.TemplateResponse(
        request,
        "assets_structure.html",
        {
            "location_id": location_id,
            "rows": rows,
            "page": used_page,
            "pages": pages,
            "pager_window": pager_window(used_page, pages),
            "total": total,
            "selected_category": category,
            "sort": sort,
            "direction": direction,
            "sort_headers": sort_headers(
                location_id,
                current_sort=sort,
                current_dir=direction,
                chars=None,
                category=category,
                base=CORP_ASSETS_FRAGMENT_BASE,
                include_owner=False,
            ),
            "carry_qs": carry_query(
                chars=None,
                category=category,
                sort=sort,
                direction=direction,
            ),
            "fragment_base": CORP_ASSETS_FRAGMENT_BASE,
            "show_owner": False,
            "is_office": await is_office_location(
                db, OWNER_CORPORATION, corporation_id, location_id
            ),
        },
    )


@router.post("/corp/assets/sync")
async def sync_corp_assets(request: Request, db: DbDep, esi: EsiDep):
    """Force a corporation sync as a background pass (#330's slice: the
    POST returns immediately; the pass outlives the request, and the
    churn overlay reloads the page when it lands), then back to
    /corp/assets preserving the active filters."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)

    settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    http = request.app.state.http

    async def work() -> str | None:
        async with session_factory() as sync_db:
            sync_esi = ESIClient(http, settings, sync_db)
            resolver = UniverseResolver(sync_db, sync_esi, settings=settings)
            await sync_corporation(sync_db, sync_esi, resolver=resolver)
        return None

    spawn_sync(request.app, work)

    form = await request.form()
    params = [
        (name, value)
        for name, value in (
            ("region", form.get("region")),
            ("category", form.get("category")),
        )
        if value
    ]
    params.append(("syncing", "1"))
    return RedirectResponse("/corp/assets?" + urlencode(params), status_code=303)


@router.post("/corp/sync")
async def sync_corp_data(request: Request, db: DbDep, esi: EsiDep):
    """The blueprints/jobs pages' Sync now: same corporation sync as a
    background pass (#330's slice), back to the page that asked
    (whitelisted)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)

    settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    http = request.app.state.http

    async def work() -> str | None:
        async with session_factory() as sync_db:
            sync_esi = ESIClient(http, settings, sync_db)
            resolver = UniverseResolver(sync_db, sync_esi, settings=settings)
            await sync_corporation(sync_db, sync_esi, resolver=resolver)
        return None

    spawn_sync(request.app, work)

    form = await request.form()
    back = trusted_target(form.get("back"), SYNC_BACK_TARGETS, "/corp/assets")
    return RedirectResponse(
        back + ("?" if "?" not in back else "&") + "syncing=1", status_code=303
    )


async def _data_sync(db, kind: str, corporation_id: int | None):
    if corporation_id is None:
        return None
    return await db.get(DataSync, (kind, OWNER_CORPORATION, corporation_id))


@router.get("/corp/blueprints")
async def corp_blueprints_page(request: Request, db: DbDep, esi: EsiDep, page: int = 1):
    """The corporation's blueprints: type, ME/TE, runs (originals vs
    copies), location. Pure DB reads apart from the render-time role
    gate; locations label from the universe cache the asset syncs fill.
    The facet filters (2026-12-06) mirror the character page: BPO/BPC,
    the market-group type > sub-type pair, the tech bucket, sortable
    columns with direction toggling."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)

    main = await _load_main(db)
    if main is None or (await check_corp_access(esi, main)).status != "ok":
        return RedirectResponse("/corp", status_code=302)
    corporation_id = _resolve_corporation_id(main)

    filters, sort, sort_desc = parse_blueprint_params(request.query_params)
    facets = await blueprint_facets(db, OWNER_CORPORATION, [corporation_id or 0])
    categories, subtypes = blueprint_facet_options(facets)
    filters = await normalize_blueprint_filters(db, filters)
    rows, total, used_page = await corporation_blueprints(
        db,
        corporation_id or 0,
        page=page,
        page_size=request.app.state.settings.assets_page_size,
        filters=filters,
        facets=facets,
        sort=sort,
        desc=sort_desc,
    )
    # #187's plan chips: the page's rows carry their planner deep-links
    # (a BPC at its max target, a BPO at 1)...
    await blueprint_plan_chips(db, rows)
    # ...and the price companion (the remainder, 2026-12-26): the
    # default hub's per-unit sell and margin per chip, batched in one
    # catalog_margins pass.
    await blueprint_price_chips(db, rows, await default_market_hub(db))
    page_size = request.app.state.settings.assets_page_size
    pages = max(1, -(-total // page_size))
    sync = await _data_sync(db, KIND_CORP_BLUEPRINTS, corporation_id)
    return templates.TemplateResponse(
        request,
        "corp_blueprints.html",
        {
            "authenticated": True,
            "active": "corp-blueprints",
            "rows": rows,
            "total": total,
            "page": used_page,
            "pages": pages,
            "pager": pager_entries(
                used_page,
                pages,
                "/corp/blueprints",
                blueprint_param_pairs(filters, sort, sort_desc),
            ),
            "filters": filters,
            "categories": categories,
            "subtypes": subtypes,
            "tech_choices": TECH_CHOICES,
            "sort": sort,
            "sort_desc": sort_desc,
            "sort_links": blueprint_sort_links(
                "/corp/blueprints", filters, sort, sort_desc
            ),
            "sync_note": corp_sync_note(sync),
            "last_sync_text": humanize_sync_age(sync.synced_at if sync else None),
        },
    )


@router.get("/corp/jobs")
async def corp_jobs_page(
    request: Request, db: DbDep, esi: EsiDep, page: int = 1, all: bool = False
):
    """The corporation's industry jobs: active ones by default, the full
    history (delivered/cancelled/reverted) behind the toggle. Installer
    names resolve through the tracked characters."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)

    main = await _load_main(db)
    if main is None or (await check_corp_access(esi, main)).status != "ok":
        return RedirectResponse("/corp", status_code=302)
    corporation_id = _resolve_corporation_id(main)

    sort_keys = jobs_sort_keys(multi_owner=False)
    sort, sort_desc = parse_sort_params(request.query_params, sort_keys)
    rows, total, used_page = await corporation_jobs(
        db,
        corporation_id or 0,
        include_completed=all,
        page=page,
        page_size=request.app.state.settings.assets_page_size,
        sort=sort,
        desc=sort_desc,
    )
    sync = await _data_sync(db, KIND_CORP_JOBS, corporation_id)
    base_state = [("all", "1")] if all else []
    sort_state = (
        [("sort", sort), ("dir", "desc" if sort_desc else "asc")] if sort else []
    )
    return templates.TemplateResponse(
        request,
        "corp_jobs.html",
        {
            "authenticated": True,
            "active": "corp-jobs",
            "rows": rows,
            "total": total,
            "page": used_page,
            "pages": max(1, -(-total // request.app.state.settings.assets_page_size)),
            "show_all": all,
            "sort": sort,
            "sort_desc": sort_desc,
            "sort_links": header_sort_links(
                "/corp/jobs", sort_keys, sort, sort_desc, base_state
            ),
            "pager": pager_entries(
                used_page,
                max(1, -(-total // request.app.state.settings.assets_page_size)),
                "/corp/jobs",
                [*base_state, *sort_state],
            ),
            "sync_note": corp_sync_note(sync),
            "last_sync_text": humanize_sync_age(sync.synced_at if sync else None),
        },
    )


# The grammar of back targets the wallet surfaces themselves generate
# (corp_wallets.html's back_url and plan_detail.html's market tab): the
# wallets page's filter query, the plan detail's tab, and the
# post-action anchors — the journal rows, the realized ledger, and the
# tag-offers block (the 2026-12-15 owner find: a tag from the offers
# list lands BACK on the offers list, not the market panel's top).
_WALLET_BACK_QUERY: dict[str, tuple[str, ...]] = {
    "dir": ("expense", "revenue", "asc", "desc"),
    "assoc": ("job", "unlinked"),
    "sort": ("date", "division", "ref", "amount", "balance"),
    "tab": ("market",),
}
_WALLET_BACK_ANCHORS = ("journal", "realized-ledger", "tag-offers")


def _wallet_back(value: str | None) -> str:
    """A trusted redirect target for the tag/untag/dismiss posts: the
    wallets page (with its filter query) or one plan detail (its market
    tab), each with its anchor. The target is REBUILT from validated
    parts — path constants, whitelisted query keys and values, a
    whitelisted anchor — never the request-derived string itself
    (the trusted_target rule of `app/routes/__init__.py`, extended to
    dynamic targets; CWE-601). Anything outside the grammar falls
    back to the wallets page."""
    if not value:
        return "/corp/wallets"
    # Anchor first, then query: a back with an anchor but no query
    # (the unfiltered journal — /corp/wallets#entry-…) must parse the
    # anchor, not glue it to the path (the 2026-12-14 find — the old
    # ?-first split sent every unfiltered anchor through the plan-path
    # branch and fell back to the bare page).
    path_q, _, anchor = value.partition("#")
    path, _, query = path_q.partition("?")
    if path == "/corp/wallets":
        target = "/corp/wallets"
    else:
        plan_id = path.removeprefix("/plans/")
        if not path.startswith("/plans/") or not plan_id.isdigit():
            return "/corp/wallets"
        target = f"/plans/{int(plan_id)}"
    pairs: list[tuple[str, str]] = []
    for key, item in parse_qsl(query):
        if key == "division" and item.isdigit():
            # int() → str() rewrites the numerals server-side.
            pairs.append(("division", str(int(item))))
        elif key == "page" and item.isdigit():
            # Same numeral rewrite; the tagged row's page rides the
            # back so a page-3 tag lands on page 3 (the 2026-12-14
            # scroll-reset find).
            pairs.append(("page", str(int(item))))
        else:
            # The comparison uses the request's copy; the append uses the
            # whitelisted constant (the taint break).
            for allowed_key, allowed_values in _WALLET_BACK_QUERY.items():
                if key == allowed_key:
                    for candidate in allowed_values:
                        if item == candidate:
                            pairs.append((allowed_key, candidate))
    if pairs:
        target += "?" + urlencode(pairs)
    for allowed_anchor in _WALLET_BACK_ANCHORS:
        if anchor == allowed_anchor:
            target += "#" + allowed_anchor
    # The per-row anchors (the 2026-12-14 scroll-reset find): a tag or
    # untag lands on the row it acted on, so the reconciliation keeps
    # its place down a long journal. Validated by pattern, not
    # enumeration — the row grammar is entry-<division>-<entry id>.
    if re.fullmatch(r"entry-\d+-\d+", anchor):
        target += "#" + anchor
    return target


@router.get("/corp/wallets")
async def corp_wallets_page(
    request: Request, db: DbDep, esi: EsiDep, page: int = 1
):
    """The corporation's wallets (M16): per-division balance cards with
    the reconciliation opt-in + baseline cutoffs, and the filtered,
    paginated journal table with counterparty labels (rostered
    characters join through the characters table, corporations through
    the universe cache the journal sync fills; everything else degrades
    to #<id>). The flow chart renders here AND on the market analytics
    dashboard (owner direction 2026-12-17 — the total-movement lens
    belongs beside the balances it summarizes; the analytics page keeps
    the plan-attributed P&L beside its copy). Pure DB reads apart from
    the render-time role gate — the journal sync's universe cache names
    the counterparties, and job-context labels read the live claims.
    The tag dialog (the curated half's browser surface) renders once;
    the row buttons fill it client-side."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)

    main = await _load_main(db)
    if main is None or (await check_corp_access(esi, main)).status != "ok":
        return RedirectResponse("/corp", status_code=302)
    corporation_id = _resolve_corporation_id(main)

    flow_series = await wallet_flow_series(db, corporation_id or 0)
    flow_chart = wallet_flow_chart(flow_series) if flow_series else None

    division_param = request.query_params.get("division")
    division = (
        int(division_param)
        if division_param and division_param.isdigit()
        else None
    )
    direction = request.query_params.get("dir")
    if direction not in ("expense", "revenue"):
        direction = None
    association = request.query_params.get("assoc")
    if association not in ("job", "unlinked"):
        association = None
    journal_sort_keys = (
        ("date", "desc"),
        ("division", "asc"),
        ("ref", "asc"),
        ("amount", "desc"),
        ("balance", "desc"),
    )
    sort, sort_desc = parse_sort_params(request.query_params, journal_sort_keys)

    # The tag dialog's plan picker (rendered once; the row buttons
    # fill the entry facts client-side).
    plans = await taggable_plans(db)
    divisions = await wallet_divisions_view(db, corporation_id or 0)
    page_size = request.app.state.settings.assets_page_size
    rows, total, used_page = await wallet_journal_page(
        db,
        corporation_id or 0,
        division=division,
        direction=direction,
        association=association,
        page=page,
        page_size=page_size,
        sort=sort,
        desc=sort_desc,
    )
    pages = max(1, -(-total // page_size))
    filter_pairs = [
        pair
        for pair in (
            ("division", str(division) if division is not None else None),
            ("dir", direction),
            ("assoc", association),
        )
        if pair[1]
    ]
    sort_state = (
        [("sort", sort), ("dir", "desc" if sort_desc else "asc")] if sort else []
    )
    sync = await _data_sync(db, KIND_CORP_WALLET_JOURNAL, corporation_id)
    # The tag posts' back target carries the WHOLE view state — filters,
    # sort, and page — so a page-3 tag with an active sort lands back on
    # page 3, same sort, at the row it acted on (the 2026-12-14
    # scroll-reset find; the row anchors ride the forms themselves).
    back_pairs = [*filter_pairs, *sort_state]
    if used_page > 1:
        back_pairs.append(("page", str(used_page)))
    back_url = "/corp/wallets" + (
        ("?" + urlencode(back_pairs)) if back_pairs else ""
    )
    return templates.TemplateResponse(
        request,
        "corp_wallets.html",
        {
            "authenticated": True,
            "active": "corp-wallets",
            "divisions": divisions,
            "rows": rows,
            "total": total,
            "page": used_page,
            "pages": pages,
            "pager": pager_entries(
                used_page, pages, "/corp/wallets", [*filter_pairs, *sort_state]
            ),
            "division": division,
            "direction": direction,
            "association": association,
            "sort": sort,
            "sort_desc": sort_desc,
            "sort_links": header_sort_links(
                "/corp/wallets", journal_sort_keys, sort, sort_desc, filter_pairs
            ),
            "plans": plans,
            "back_url": back_url,
            "sync_note": corp_sync_note(sync),
            "last_sync_text": humanize_sync_age(sync.synced_at if sync else None),
            "wallet_flow": flow_chart,
        },
    )


@router.post("/corp/wallets/tag")
async def corp_wallets_tag(request: Request, db: DbDep, esi: EsiDep):
    """Tag a journal entry to a plan (the curated half's write): the
    note arrives prefilled from the entry's reason comment where the
    form offered it. Back to the page that asked (whitelisted)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    main = await _load_main(db)
    if main is None or (await check_corp_access(esi, main)).status != "ok":
        return RedirectResponse("/corp", status_code=303)
    corporation_id = _resolve_corporation_id(main)

    form = await request.form()
    division = form.get("division")
    entry_id = form.get("entry_id")
    plan_id = form.get("plan_id")
    if (
        not str(division or "").isdigit()
        or not str(entry_id or "").isdigit()
        or not str(plan_id or "").isdigit()
    ):
        return RedirectResponse("/corp/wallets", status_code=303)
    note = str(form.get("note") or "").strip() or None
    tag = await tag_entry(
        db,
        corporation_id or 0,
        division=int(division),
        entry_id=int(entry_id),
        plan_id=int(plan_id),
        note=note,
    )
    if tag is None:
        return RedirectResponse("/corp/wallets", status_code=303)
    await db.commit()
    return RedirectResponse(_wallet_back(form.get("back")), status_code=303)


@router.post("/corp/wallets/untag")
async def corp_wallets_untag(request: Request, db: DbDep, esi: EsiDep):
    """Remove an entry's review row — un-tag and un-dismiss are the
    same delete (both reversible states restore by removal)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    main = await _load_main(db)
    if main is None or (await check_corp_access(esi, main)).status != "ok":
        return RedirectResponse("/corp", status_code=303)
    corporation_id = _resolve_corporation_id(main)

    form = await request.form()
    division = form.get("division")
    entry_id = form.get("entry_id")
    if not str(division or "").isdigit() or not str(entry_id or "").isdigit():
        return RedirectResponse("/corp/wallets", status_code=303)
    await untag_entry(
        db,
        corporation_id or 0,
        division=int(division),
        entry_id=int(entry_id),
    )
    await db.commit()
    return RedirectResponse(_wallet_back(form.get("back")), status_code=303)


@router.post("/corp/wallets/dismiss")
async def corp_wallets_dismiss(request: Request, db: DbDep, esi: EsiDep):
    """Dismiss an entry from reconciliation (reversible — the untag
    delete restores it)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    main = await _load_main(db)
    if main is None or (await check_corp_access(esi, main)).status != "ok":
        return RedirectResponse("/corp", status_code=303)
    corporation_id = _resolve_corporation_id(main)

    form = await request.form()
    division = form.get("division")
    entry_id = form.get("entry_id")
    if not str(division or "").isdigit() or not str(entry_id or "").isdigit():
        return RedirectResponse("/corp/wallets", status_code=303)
    await dismiss_entry(
        db,
        corporation_id or 0,
        division=int(division),
        entry_id=int(entry_id),
    )
    await db.commit()
    return RedirectResponse(_wallet_back(form.get("back")), status_code=303)


@router.post("/corp/wallets/divisions")
async def corp_wallets_divisions_save(request: Request, db: DbDep, esi: EsiDep):
    """Save the per-division reconciliation opt-in and baseline cutoffs
    (M16): association with jobs/plans is never required — a division
    stays a pure wallet until reconcile is checked — and the baseline
    dismisses history at or before it without deleting rows (the whole
    backfill stays queryable). The form carries every division each
    save; an unchecked box or an empty date field clears that
    division's setting. Malformed dates clear too — the form never
    errors, it just round-trips."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)

    main = await _load_main(db)
    if main is None or (await check_corp_access(esi, main)).status != "ok":
        return RedirectResponse("/corp", status_code=303)
    corporation_id = _resolve_corporation_id(main)

    form = await request.form()
    configs = (
        await db.execute(
            select(WalletDivision).where(
                WalletDivision.owner_type == OWNER_CORPORATION,
                WalletDivision.owner_id == (corporation_id or 0),
            )
        )
    ).scalars().all()
    for config in configs:
        config.reconcile = form.get(f"reconcile-{config.division}") == "1"
        raw = form.get(f"baseline-{config.division}")
        baseline_at = None
        if raw:
            try:
                parsed = datetime.strptime(str(raw).strip(), "%Y-%m-%d")
            except ValueError:
                parsed = None
            if parsed is not None:
                # The date is inclusive: everything on or before that
                # day is dismissed, so the cutoff sits at its end.
                baseline_at = parsed.replace(hour=23, minute=59, second=59)
        config.baseline_at = baseline_at
    await db.commit()
    return RedirectResponse("/corp/wallets", status_code=303)


@router.get("/corp/lp")
async def corp_lp_page(request: Request, db: DbDep, esi: EsiDep):
    """The corporation's curated LP balances and distribution workflow
    (M16): corp LP has no ESI route (esi/esi-issues#1350), so the
    balance is a curated entry and the withdrawal-to-characters step
    is recorded gameplay. Pure DB reads apart from the render-time
    role gate."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)

    main = await _load_main(db)
    if main is None or (await check_corp_access(esi, main)).status != "ok":
        return RedirectResponse("/corp", status_code=302)

    balances = await corp_loyalty_balances(db)
    issuers = await loyalty_issuer_candidates(db)
    history = []
    for row in balances:
        for entry in await corp_loyalty_history(db, row.corporation_id):
            history.append(
                {
                    "issuer": row.corporation_name,
                    "character": entry.character_name,
                    "points": entry.points,
                    "note": entry.note,
                    "when": entry.distributed_at,
                }
            )
    history.sort(key=lambda row: row["when"], reverse=True)
    roster = (
        await db.execute(select(Character).order_by(Character.name))
    ).scalars().all()
    overdraw = request.query_params.get("overdraw") == "1"
    return templates.TemplateResponse(
        request,
        "corp_lp.html",
        {
            "authenticated": True,
            "active": "corp-lp",
            "balances": balances,
            "issuers": issuers,
            "history": history,
            "roster": roster,
            "overdraw": overdraw,
        },
    )


@router.post("/corp/lp/balance")
async def corp_lp_balance_save(request: Request, db: DbDep, esi: EsiDep):
    """Set (create or overwrite) one issuer's curated corp balance —
    one row per issuer, the verification note recording when/where."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    main = await _load_main(db)
    if main is None or (await check_corp_access(esi, main)).status != "ok":
        return RedirectResponse("/corp", status_code=303)

    form = await request.form()
    corporation_id = form.get("corporation_id")
    balance = form.get("balance")
    if (
        not str(corporation_id or "").isdigit()
        or not str(balance or "").lstrip("-").isdigit()
    ):
        return RedirectResponse("/corp/lp", status_code=303)
    note = str(form.get("note") or "").strip() or None
    await set_corp_loyalty_balance(
        db,
        corporation_id=int(corporation_id),
        balance=int(balance),
        note=note,
    )
    await db.commit()
    return RedirectResponse("/corp/lp", status_code=303)


@router.post("/corp/lp/distribute")
async def corp_lp_distribute(request: Request, db: DbDep, esi: EsiDep):
    """Record a withdrawal to a character: the balance decrements in
    the same transaction. A refused distribution (points beyond the
    balance — the app never drives it negative) redirects with the
    overdraw flag."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    main = await _load_main(db)
    if main is None or (await check_corp_access(esi, main)).status != "ok":
        return RedirectResponse("/corp", status_code=303)

    form = await request.form()
    corporation_id = form.get("corporation_id")
    character_id = form.get("character_id")
    points = form.get("points")
    if (
        not str(corporation_id or "").isdigit()
        or not str(character_id or "").isdigit()
        or not str(points or "").isdigit()
    ):
        return RedirectResponse("/corp/lp", status_code=303)
    note = str(form.get("note") or "").strip() or None
    distribution = await distribute_corp_loyalty(
        db,
        corporation_id=int(corporation_id),
        character_id=int(character_id),
        points=int(points),
        note=note,
    )
    if distribution is None:
        return RedirectResponse("/corp/lp?overdraw=1", status_code=303)
    await db.commit()
    return RedirectResponse("/corp/lp", status_code=303)


@router.get("/corp/{page}")
async def corp_page(request: Request, page: str, db: DbDep, esi: EsiDep):
    """Stub pages for the Corporation section, gated on the main's role
    check. Real implementations land with the corporation data work."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    title = CORP_PAGES.get(page)
    if title is None:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"authenticated": True, "message": f"No such page: /corp/{page}"},
            status_code=404,
        )

    main = await _load_main(db)
    # Gate: without a passing role check the sub-pages stay closed — the
    # overview explains why (and what to do about it).
    if main is None or (await check_corp_access(esi, main)).status != "ok":
        return RedirectResponse("/corp", status_code=302)
    return templates.TemplateResponse(
        request,
        "corp_stub.html",
        {"authenticated": True, "active": f"corp-{page}", "title": title},
    )
