"""The skill planner (M13): per-character training plans toward a
target build.

A standalone surface (the pickup call, 2026-12-06) echoing the
planner's target picker and the capability pages' pool vocabulary —
the same pool param shape (`pool=corp|roster|custom&chars=`) the gap
report carries, so its Train chips deep-link here with the pool
intact. The plan per character is the eligibility half: the gap
between their synced skills and the chain's requirements, read beside
their synced skill queue (a queued step reaching a requirement is
"training", not a gap). The efficiency half (skills ranked by impact
on the target's overall efficiency) is the milestone's second slice.

Page renders are DB-pure like the gap report: the match re-runs live
per visit, joining synced skills, queues, and the SDE mirror. No ESI.
"""

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from ..bpo_ladder import default_target_count
from ..capability import match_target, resolve_pool
from ..deps import DbDep, is_authenticated
from ..facilities import default_facilities
from ..models import Character, UniverseCorporation
from ..planner import chain_plan
from ..templates import templates
from ..training import (
    MODEL_DISTRIBUTED,
    MODEL_FLAT,
    character_training,
    distribute_skills,
    efficiency_gains,
    train_orders,
)
from .capability import (
    POOL_CORP,
    POOL_CUSTOM,
    POOL_ROSTER,
    _participants,
    _pool_qs,
)

router = APIRouter()


def _login() -> RedirectResponse:
    return RedirectResponse("/", status_code=302)


@router.get("/training")
async def training_page(
    request: Request,
    db: DbDep,
    target: int | None = None,
    pool: str = POOL_CORP,
    chars: str | None = None,
    skill: int | None = None,
    count: int | None = None,
    model: str = MODEL_FLAT,
    char: int | None = None,
):
    """The skill planner entry. `target` selects the build the plans
    aim at (the catalog search's pick; None renders the bare picker);
    `pool`/`chars` carry the gap report's pool vocabulary; `skill` is
    the gap report's Train-chip focus — that skill's rows sort first
    on every character card; `count` sets the quantity the efficiency
    ranking measures against (the BPO ladder's count discipline: the
    target's last plan quantity by default, else 10); `model` picks
    the plan model — flat (every character's personal eligibility) or
    distributed (one suggested trainer per pool-gap skill, the
    work-distribution idea applied to skills). An invalid target
    bounces to the bare page (search only offers catalog products)."""
    if not is_authenticated(request):
        return _login()
    if pool not in (POOL_CORP, POOL_ROSTER, POOL_CUSTOM):
        pool = POOL_CORP
    if model not in (MODEL_FLAT, MODEL_DISTRIBUTED):
        model = MODEL_FLAT
    participants = await _participants(db, pool, chars)

    match = None
    views = None
    gains = None
    chain = None
    assignments = None
    orders = None
    selected_char = None
    focused_skill = None
    units = None
    count_is_default = True
    if target is not None:
        match = await match_target(db, target, participants=participants)
        if match is None:
            return RedirectResponse("/training", status_code=302)

    roster = (
        (
            await db.execute(
                select(Character).order_by(
                    Character.is_main.desc(), Character.name
                )
            )
        )
        .scalars()
        .all()
    )

    if match is not None:
        # The pool's character rows (corp default = the main's
        # corporation, mirroring match_target's own resolution).
        pool_ids = set(
            (await resolve_pool(db, participants)).ids
        )
        pool_characters = [
            character for character in roster if character.character_id in pool_ids
        ]
        views = await character_training(db, match, pool_characters)
        # The distributed model's split: one suggested trainer per
        # pool-gap skill. The flat model renders everyone's personal
        # eligibility (assignments None).
        if model == MODEL_DISTRIBUTED:
            assignments = distribute_skills(views)
        orders = await train_orders(db, views, assignments)
        # The Train chip's focus: rows for that skill sort first on
        # every card (state order holds within the focus boundary).
        if skill is not None and any(
            state.skill_id == skill for state in match.skill_states
        ):
            focused_skill = skill
            for view in views:
                view.rows.sort(key=lambda row: row.skill_id != skill)

        # The efficiency half: the chain re-resolved at the visited
        # count (the planner's default facilities, the same
        # participants), its node times the ranking measures against.
        default_count, _from_plan = await default_target_count(db, target)
        units = count if count is not None else default_count
        count_is_default = count is None
        chain = await chain_plan(
            db,
            target_type_id=target,
            units=units,
            participants=participants,
            facilities=await default_facilities(db),
        )
        if chain is not None:
            gains = await efficiency_gains(db, chain, pool_characters)

        # The character tabs: every card renders (the plan page's
        # pattern — non-selected panels carry `hidden`), the `char`
        # param selecting. An unknown id (a pool change stranding the
        # selection) falls back to the first card.
        view_ids = [view.character_id for view in views]
        selected_char = (
            char if char in view_ids else (view_ids[0] if view_ids else None)
        )

    # The view state every same-page control carries — target, focus,
    # count, pool, model, tab — so no control resets another's pick.
    def _state_parts(*, skip: str | None = None) -> list[str]:
        parts = []
        if target is not None and skip != "target":
            parts.append(f"target={target}")
        if focused_skill is not None and skip != "skill":
            parts.append(f"skill={focused_skill}")
        if count is not None and skip != "count":
            parts.append(f"count={count}")
        if pool == POOL_ROSTER and skip != "pool":
            parts.append(f"pool={POOL_ROSTER}")
        elif pool == POOL_CUSTOM and participants and skip != "pool":
            parts.append(
                f"pool={POOL_CUSTOM}&chars="
                + ",".join(str(i) for i in sorted(participants))
            )
        if model != MODEL_FLAT and skip != "model":
            parts.append(f"model={model}")
        if selected_char is not None and skip != "char":
            parts.append(f"char={selected_char}")
        return parts

    # The pool picker's custom chip row (the capability page's shape —
    # each character toggles in and out; links, so the no-script path
    # works). The rest of the view state rides (the tab included — an
    # unknown id falls back to the first card).
    selected = set(participants or [])
    selected_ids = sorted(selected)
    chips = []
    for character in roster:
        if character.character_id in selected:
            toggled = [
                cid for cid in selected_ids if cid != character.character_id
            ]
        else:
            toggled = selected_ids + [character.character_id]
        chip_chars = ",".join(str(cid) for cid in sorted(toggled))
        parts = _state_parts(skip="pool")
        parts.append(f"pool=custom&chars={chip_chars}")
        chips.append(
            {
                "name": character.name,
                "included": character.character_id in selected,
                "href": "/training?" + "&".join(parts),
            }
        )

    corp_name = None
    main = next((c for c in roster if c.is_main), None)
    if main is not None and main.corporation_id is not None:
        corp_name = (
            await db.execute(
                select(UniverseCorporation.name).where(
                    UniverseCorporation.corporation_id == main.corporation_id
                )
            )
        ).scalar_one_or_none()

    # The model chips drop the model itself (each chip carries its
    # own); the character tabs drop the char.
    def _model_url(next_model: str) -> str:
        parts = _state_parts(skip="model")
        if next_model != MODEL_FLAT:
            parts.append(f"model={next_model}")
        return "/training?" + "&".join(parts) if parts else "/training"

    model_urls = {
        MODEL_FLAT: _model_url(MODEL_FLAT),
        MODEL_DISTRIBUTED: _model_url(MODEL_DISTRIBUTED),
    }

    tabs = []
    for view in views or []:
        parts = _state_parts(skip="char")
        parts.append(f"char={view.character_id}")
        tabs.append(
            {
                "name": view.name,
                "selected": view.character_id == selected_char,
                "href": "/training?" + "&".join(parts),
                "hidden": view.character_id != selected_char,
                "view": view,
                "order": (orders or {}).get(view.character_id, []),
            }
        )

    return templates.TemplateResponse(
        request,
        "training.html",
        {
            "authenticated": True,
            "active": "training",
            "match": match,
            "views": views,
            "gains": gains,
            "chain_seconds": (
                chain.chain.total_seconds if chain is not None else None
            ),
            "count": count,
            "units": units,
            "count_is_default": count_is_default,
            "target": target,
            "focused_skill": focused_skill,
            "model": model,
            "model_urls": model_urls,
            "assignments": assignments,
            "orders": orders,
            "tabs": tabs,
            "selected_char": selected_char,
            "focused_skill_name": (
                next(
                    (
                        state.name
                        for state in match.skill_states
                        if state.skill_id == focused_skill
                    ),
                    None,
                )
                if match is not None and focused_skill is not None
                else None
            ),
            "pool_mode": pool,
            "pool_qs": _pool_qs(pool, participants),
            "chars_param": (
                ",".join(str(i) for i in sorted(participants or []))
                if pool == POOL_CUSTOM
                else ""
            ),
            "chips": chips,
            "corp_name": corp_name,
        },
    )
