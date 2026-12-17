"""Asset page routes: the structure browser, per-structure fragments, and
the manual sync trigger.

The page and fragment handlers are pure DB reads — all ESI traffic belongs
to the background sync (see app/esi/assets.py). Only POST /assets/sync
touches ESI, and it does so through the same sync entry point.
"""

from datetime import timedelta
from urllib.parse import quote, urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import select

from ..assets import (
    apply_region_filter,
    carry_query,
    character_filter_groups,
    character_sync_status,
    humanize_sync_age,
    keep_selected_category,
    parse_category,
    parse_chars,
    parse_direction,
    parse_region,
    parse_sort,
    sort_headers,
    structure_page,
    system_groups,
)
from ..deps import DbDep, EsiDep, is_authenticated
from ..esi.assets import sync_all_characters
from ..esi.client import ESIClient
from ..esi.universe import UniverseResolver
from ..models import Character
from ..paging import pager_window
from ..sync_now import spawn_sync
from ..templates import templates

router = APIRouter()


async def _load_characters(db) -> list[Character]:
    return (
        (await db.execute(select(Character).order_by(Character.name))).scalars().all()
    )


@router.get("/assets")
async def assets_page(request: Request, db: DbDep):
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)

    characters = await _load_characters(db)
    # The character selection lives in the URL when present, and is
    # remembered in the session otherwise — leaving and returning to the
    # page keeps the chosen characters. "All" is stored as its sentinel so
    # it survives too.
    raw_chars = request.query_params.getlist("chars")
    if not raw_chars:
        stored = request.session.get("assets_chars")
        if stored is not None:
            raw_chars = [stored]
    selected = parse_chars(raw_chars, characters)
    if raw_chars:
        request.session["assets_chars"] = (
            "all" if selected is None else ",".join(str(c) for c in selected)
        )
    # #199 (owner direction 2026-12-11): the category and region
    # selections get the same treatment as the characters — the URL
    # state when present, remembered in the session otherwise, so
    # leaving and returning keeps the view. "All" is its own
    # remembered value (the chars "all" sentinel's twin); the stored
    # value round-trips through the same parse/validation as the URL
    # (an unknown stored category or region degrades to All, and a
    # region the validator drops stores back as All — self-healing).
    raw_category = request.query_params.get("category")
    if raw_category is None:
        raw_category = request.session.get("assets_category")
    selected_category = parse_category(raw_category)
    if raw_category is not None:
        request.session["assets_category"] = selected_category or "all"
    view = await system_groups(db, owner_ids=selected, category=selected_category)

    # Region filter: validated against known regions, then applied to the
    # resolved system list (a structure's region is fixed, so fragments
    # never need to re-check it).
    raw_region = request.query_params.get("region")
    if raw_region is None:
        raw_region = request.session.get("assets_region")
    selected_region = await apply_region_filter(
        db, view, parse_region(raw_region)
    )
    if raw_region is not None:
        request.session["assets_region"] = (
            str(selected_region) if selected_region is not None else "all"
        )
    # Category options are dynamic (buckets with assets under the owner
    # filter); a selected-but-empty bucket stays visible.
    keep_selected_category(view, selected_category)

    sync_statuses, last_sync = await character_sync_status(db, characters)
    # "Fresh" means synced within two sync intervals; older reads as stale.
    fresh_after = timedelta(
        minutes=2 * request.app.state.settings.assets_sync_interval_minutes
    )
    # The #200 deep link: characters needing re-authorization surface
    # a direct re-auth link that lands back HERE — the current
    # filters ride the next target verbatim (the page's own params
    # are already valid).
    reauth_count = sum(1 for s in sync_statuses if s.status == "reauth")
    reauth_href = None
    if reauth_count:
        target = "/assets" + (
            f"?{request.url.query}" if request.url.query else ""
        )
        reauth_href = "/auth/eve/login?next=" + quote(target, safe="")
    return templates.TemplateResponse(
        request,
        "assets.html",
        {
            "authenticated": True,
            "active": "assets",
            "selected": selected,
            "view": view,
            "selected_region": selected_region,
            "selected_category": selected_category,
            "character_groups": await character_filter_groups(
                db,
                characters,
                sync_statuses,
                selected=selected,
                fresh_after=fresh_after,
            ),
            "last_sync_text": humanize_sync_age(last_sync),
            "reauth_count": reauth_count,
            "reauth_href": reauth_href,
            "page_size": request.app.state.settings.assets_page_size,
        },
    )


@router.get("/assets/structure/{location_id}")
async def structure_fragment(
    request: Request, db: DbDep, location_id: int, page: int = 1
):
    """Per-structure panel contents, fetched on expand. Auth failures
    return 401 HTML rather than a redirect — this is a fetch target."""
    if not is_authenticated(request):
        return HTMLResponse(
            "<p class='warn'>Not authorized — reload the page to sign in.</p>",
            status_code=401,
        )

    characters = await _load_characters(db)
    selected = parse_chars(request.query_params.getlist("chars"), characters)
    category = parse_category(request.query_params.get("category"))
    sort = parse_sort(request.query_params.get("sort"))
    direction = parse_direction(request.query_params.get("dir"))
    page_size = request.app.state.settings.assets_page_size
    rows, total, used_page = await structure_page(
        db,
        location_id,
        page=page,
        page_size=page_size,
        owner_ids=selected,
        category=category,
        sort=sort,
        direction=direction,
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
            "selected": selected,
            "selected_category": category,
            "sort": sort,
            "direction": direction,
            "sort_headers": sort_headers(
                location_id,
                current_sort=sort,
                current_dir=direction,
                chars=selected,
                category=category,
            ),
            "carry_qs": carry_query(
                chars=selected,
                category=category,
                sort=sort,
                direction=direction,
            ),
            "fragment_base": "/assets/structure",
            "show_owner": True,
            "is_office": False,
        },
    )


@router.post("/assets/sync")
async def sync_assets(request: Request, db: DbDep, esi: EsiDep):
    """Force a full sync now — as a background pass (#330's slice: the
    POST spawns it and returns immediately; leaving the page never
    cancels it), then back to /assets preserving the active filters.
    The churn overlay rides the redirect's `syncing` param and reloads
    the page when the pass lands."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)

    settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    http = request.app.state.http

    async def work() -> str | None:
        async with session_factory() as sync_db:
            sync_esi = ESIClient(http, settings, sync_db)
            resolver = UniverseResolver(sync_db, sync_esi, settings=settings)
            # Fresh rows on the pass's own session — the request's
            # instances never cross sessions (#226's hazard class).
            roster = await _load_characters(sync_db)
            await sync_all_characters(
                sync_db, sync_esi, roster, resolver=resolver
            )
        return None

    spawn_sync(request.app, work)

    form = await request.form()
    params = [
        (name, value)
        for name, value in (
            ("chars", form.get("chars")),
            ("region", form.get("region")),
            ("category", form.get("category")),
        )
        if value
    ]
    params.append(("syncing", "1"))
    return RedirectResponse("/assets?" + urlencode(params), status_code=303)
