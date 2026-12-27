"""Character data pages: blueprints, skills, and industry jobs — the
character-side mirrors of the Corporation section's data pages.

Pure DB reads like every data page: all ESI traffic belongs to the
background sync or the shared Sync now button (POST /character/sync),
which runs the same per-character pass. A `?char=` filter narrows a page
to one character; absent it, every registered character's rows render
together.
"""

from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from ..assets import humanize_sync_age
from ..deps import DbDep, EsiDep, is_authenticated
from ..esi.assets import (
    KIND_CHAR_BLUEPRINTS,
    KIND_CHAR_JOBS,
    KIND_CHAR_SKILLS,
    OWNER_CHARACTER,
    sync_all_characters,
)
from ..esi.client import ESIClient
from ..esi.universe import UniverseResolver
from ..industry import (
    TECH_CHOICES,
    blueprint_facet_options,
    blueprint_facets,
    blueprint_param_pairs,
    blueprint_plan_chips,
    blueprint_sort_links,
    blueprints_page,
    character_skills,
    character_sync_notes,
    header_sort_links,
    jobs_page,
    jobs_sort_keys,
    normalize_blueprint_filters,
    parse_blueprint_params,
    parse_sort_params,
    skill_summaries,
)
from ..margins import blueprint_price_chips
from ..markets import default_market_hub
from ..models import Character
from ..paging import pager_entries
from ..sync_now import spawn_sync
from ..templates import templates
from . import trusted_target

router = APIRouter()

# Pages the shared sync button may return to.
SYNC_BACK_TARGETS = frozenset({"/blueprints", "/skills", "/jobs"})


async def _load_characters(db) -> list[Character]:
    return (
        (await db.execute(select(Character).order_by(Character.name))).scalars().all()
    )


def _selected_character(
    request: Request, characters: list[Character]
) -> Character | None:
    """The `?char=` filter: the matching tracked character, or None
    (absent, garbage, or an unknown id — all mean "every character")."""
    raw = request.query_params.get("char")
    if raw is None or not raw.strip():
        return None
    try:
        character_id = int(raw)
    except ValueError:
        return None
    return next(
        (
            character
            for character in characters
            if character.character_id == character_id
        ),
        None,
    )


@router.get("/blueprints")
async def character_blueprints_page(
    request: Request,
    db: DbDep,
    page: int = 1,
):
    """Every registered character's blueprints: type, ME/TE, runs
    (originals vs copies), location — the same shape as the corporation
    page, plus the owning character. The facet filters (2026-12-06):
    BPO/BPC, the market-group type > sub-type pair, the tech bucket —
    URL state, options from the owner-filtered set (the assets-page
    rule), sortable columns with direction toggling."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)

    characters = await _load_characters(db)
    selected = _selected_character(request, characters)
    owner_ids = [selected.character_id] if selected else None
    filters, sort, sort_desc = parse_blueprint_params(request.query_params)
    facets = await blueprint_facets(db, OWNER_CHARACTER, owner_ids)
    categories, subtypes = blueprint_facet_options(facets)
    filters = await normalize_blueprint_filters(db, filters)
    rows, total, used_page = await blueprints_page(
        db,
        owner_type=OWNER_CHARACTER,
        owner_ids=owner_ids,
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
    notes, last = await character_sync_notes(
        db, KIND_CHAR_BLUEPRINTS, characters, owner_ids
    )
    char_pair = (
        [("char", str(selected.character_id))] if selected else []
    )
    return templates.TemplateResponse(
        request,
        "character_blueprints.html",
        {
            "authenticated": True,
            "active": "blueprints",
            "characters": characters,
            "selected": selected,
            "rows": rows,
            "total": total,
            "page": used_page,
            "pages": max(1, -(-total // page_size)),
            "page_size": page_size,
            "pager": pager_entries(
                used_page,
                max(1, -(-total // page_size)),
                "/blueprints",
                blueprint_param_pairs(filters, sort, sort_desc, char_pair),
            ),
            "filters": filters,
            "categories": categories,
            "subtypes": subtypes,
            "tech_choices": TECH_CHOICES,
            "sort": sort,
            "sort_desc": sort_desc,
            "sort_links": blueprint_sort_links(
                "/blueprints", filters, sort, sort_desc, char_pair
            ),
            "sync_notes": notes,
            "last_sync_text": humanize_sync_age(last),
        },
    )


@router.get("/skills")
async def skills_page(request: Request, db: DbDep, page: int = 1):
    """Character skills. Without a `?char=` selection: one summary card
    per character (skill count, total SP, sync state). With one: that
    character's full sheet, name-ordered and paginated."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)

    characters = await _load_characters(db)
    selected = _selected_character(request, characters)
    if selected is None:
        summaries = await skill_summaries(db, characters)
        notes, last = await character_sync_notes(
            db, KIND_CHAR_SKILLS, characters, None
        )
        return templates.TemplateResponse(
            request,
            "character_skills.html",
            {
                "authenticated": True,
                "active": "skills",
                "characters": characters,
                "selected": None,
                "summaries": summaries,
                "sync_notes": notes,
                "last_sync_text": humanize_sync_age(last),
            },
        )

    rows, total, used_page = await character_skills(
        db,
        selected.character_id,
        page=page,
        page_size=request.app.state.settings.assets_page_size,
    )
    notes, last = await character_sync_notes(
        db, KIND_CHAR_SKILLS, characters, [selected.character_id]
    )
    return templates.TemplateResponse(
        request,
        "character_skills.html",
        {
            "authenticated": True,
            "active": "skills",
            "characters": characters,
            "selected": selected,
            "rows": rows,
            "total": total,
            "page": used_page,
            "pages": max(1, -(-total // request.app.state.settings.assets_page_size)),
            "pager": pager_entries(
                used_page,
                max(1, -(-total // request.app.state.settings.assets_page_size)),
                "/skills",
                [("char", str(selected.character_id))],
            ),
            "sync_notes": notes,
            "last_sync_text": humanize_sync_age(last),
        },
    )


@router.get("/jobs")
async def character_jobs_page(
    request: Request, db: DbDep, page: int = 1, all: bool = False
):
    """Every registered character's industry jobs: active by default, the
    full history behind the toggle — the same shape as the corporation
    page, plus the owning character."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)

    characters = await _load_characters(db)
    selected = _selected_character(request, characters)
    owner_ids = [selected.character_id] if selected else None
    sort_keys = jobs_sort_keys(multi_owner=True)
    sort, sort_desc = parse_sort_params(request.query_params, sort_keys)
    rows, total, used_page = await jobs_page(
        db,
        owner_type=OWNER_CHARACTER,
        owner_ids=owner_ids,
        include_completed=all,
        page=page,
        page_size=request.app.state.settings.assets_page_size,
        sort=sort,
        desc=sort_desc,
    )
    notes, last = await character_sync_notes(
        db, KIND_CHAR_JOBS, characters, owner_ids
    )
    # The active/history toggle flips `all` and keeps the character filter.
    toggle_params = []
    if not all:
        toggle_params.append(("all", "1"))
    if selected:
        toggle_params.append(("char", str(selected.character_id)))
    toggle_url = "/jobs" + ("?" + urlencode(toggle_params) if toggle_params else "")
    # The current view state (NOT the toggle): the history toggle's
    # value, the character filter — the sort headers and pager links
    # carry it, plus the active sort for the pager.
    base_state = []
    if all:
        base_state.append(("all", "1"))
    if selected:
        base_state.append(("char", str(selected.character_id)))
    sort_state = (
        [("sort", sort), ("dir", "desc" if sort_desc else "asc")] if sort else []
    )
    return templates.TemplateResponse(
        request,
        "character_jobs.html",
        {
            "authenticated": True,
            "active": "jobs",
            "characters": characters,
            "selected": selected,
            "rows": rows,
            "total": total,
            "page": used_page,
            "pages": max(1, -(-total // request.app.state.settings.assets_page_size)),
            "show_all": all,
            "toggle_url": toggle_url,
            "sort": sort,
            "sort_desc": sort_desc,
            "sort_links": header_sort_links(
                "/jobs", sort_keys, sort, sort_desc, base_state
            ),
            "pager": pager_entries(
                used_page,
                max(1, -(-total // request.app.state.settings.assets_page_size)),
                "/jobs",
                [*base_state, *sort_state],
            ),
            "sync_notes": notes,
            "last_sync_text": humanize_sync_age(last),
        },
    )


@router.post("/character/sync")
async def sync_character_data(request: Request, db: DbDep, esi: EsiDep):
    """The character data pages' Sync now: the per-character sync pass as
    a background task (#330's slice — the POST returns immediately and
    the pass outlives the request; the churn overlay reloads the page
    when it lands), then back to the page that asked (whitelisted),
    keeping its character filter."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)

    characters = await _load_characters(db)
    # The filter re-derives from the tracked ids so only a known one is
    # threaded through — same trusted-constant rule as back. Read warm
    # before the pass spawns; the pass re-loads its own roster.
    char_ids = {c.character_id for c in characters}
    settings = request.app.state.settings
    session_factory = request.app.state.session_factory
    http = request.app.state.http

    async def work() -> str | None:
        async with session_factory() as sync_db:
            sync_esi = ESIClient(http, settings, sync_db)
            resolver = UniverseResolver(sync_db, sync_esi, settings=settings)
            roster = await _load_characters(sync_db)
            await sync_all_characters(sync_db, sync_esi, roster, resolver=resolver)
        return None

    spawn_sync(request.app, work)

    form = await request.form()
    back = trusted_target(form.get("back"), SYNC_BACK_TARGETS, "/blueprints")
    params = []
    raw_char = (form.get("char") or "").strip()
    char = next((cid for cid in char_ids if str(cid) == raw_char), None)
    if char is not None:
        params.append(("char", str(char)))
    if form.get("all") == "1":
        params.append(("all", "1"))
    params.append(("syncing", "1"))
    return RedirectResponse(back + "?" + urlencode(params), status_code=303)
