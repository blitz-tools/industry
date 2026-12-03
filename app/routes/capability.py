"""Capability section (M12's ranked surface): what this pool is
positioned to build.

The design/capability mockup is the spec: the pool picker (the main's
corporation by default, the full roster, or an explicit character
selection — the pool-relative footnote's scenario), the ranked
end-products table with the FIXED buildability grouping (producible /
partial / blocked) and the composed sort selector (Fewest gaps active;
Est. margin staged-disabled until the margin slice — it needs this
page's cost-basis control and batch-scale pricing, settled as its own
slice). The market picker lands with the margin work: nothing else on
this page consumes a market.

Page renders read the DB snapshot (the catalog-scale match cached per
pool, refreshed on demand); a first visit computes it synchronously
(~2s live). No ESI anywhere — the match joins synced skills,
blueprints, loyalty, and the registry against the SDE mirror.
"""

import json

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from ..capability import (
    BLOCKED,
    PARTIAL,
    PRODUCIBLE,
    ensure_capability_snapshot,
    paged_matches,
    refresh_capability_snapshot,
)
from ..deps import DbDep, is_authenticated
from ..models import Character, UniverseCorporation
from ..templates import templates

router = APIRouter()

POOL_CORP = "corp"
POOL_ROSTER = "roster"
POOL_CUSTOM = "custom"

# The fixed grouping's captions (the mockup's wording, static
# scaffolding — the counts ride the group row as a field).
GROUP_CAPTIONS = {
    PRODUCIBLE: "Producible — every chain layer buildable in pool",
    PARTIAL: "Partial — buildable with gaps surfaced",
    BLOCKED: "Blocked — a chain layer has no in-pool path",
}

# The stage-state badge class per buildability (the plans surfaces'
# vocabulary: ready / deliver / missing).
GROUP_BADGES = {PRODUCIBLE: "ready", PARTIAL: "deliver", BLOCKED: "missing"}


def _login() -> RedirectResponse:
    return RedirectResponse("/", status_code=302)


async def _participants(
    db: DbDep, pool: str, chars: str | None
) -> list[int] | None:
    """The pool param's participant resolution: None (the corp
    default) unless the mode says otherwise. Custom selections keep
    only tracked ids — an unknown id in the URL is dropped, never an
    error."""
    if pool == POOL_ROSTER:
        return [
            row[0]
            for row in (
                await db.execute(
                    select(Character.character_id).order_by(Character.name)
                )
            ).all()
        ]
    if pool == POOL_CUSTOM and chars:
        tracked = set(
            (
                await db.execute(select(Character.character_id))
            ).scalars()
        )
        selected = []
        for part in chars.split(","):
            try:
                character_id = int(part)
            except ValueError:
                continue
            if character_id in tracked and character_id not in selected:
                selected.append(character_id)
        return selected
    return None


def _pool_qs(pool: str, chars: str | None) -> str:
    """The pool's query string, carried by paging links and the
    refresh redirect."""
    if pool == POOL_CUSTOM and chars:
        return f"pool={POOL_CUSTOM}&chars={chars}"
    if pool == POOL_ROSTER:
        return f"pool={POOL_ROSTER}"
    return ""


@router.get("/capability")
async def capability_page(
    request: Request,
    db: DbDep,
    pool: str = POOL_CORP,
    chars: str | None = None,
    page: int = 1,
):
    """The ranked end-products page. The snapshot read is the pool's
    own (keyed by composition); a first visit computes it."""
    if not is_authenticated(request):
        return _login()
    if pool not in (POOL_CORP, POOL_ROSTER, POOL_CUSTOM):
        pool = POOL_CORP
    participants = await _participants(db, pool, chars)

    snapshot = await ensure_capability_snapshot(
        db, participants=participants
    )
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
    selected = set(participants or [])

    # The pool picker's custom chip row: each character toggles in and
    # out of the selection (links, so the no-script path works).
    selected_ids = sorted(selected)
    chips = []
    for character in roster:
        if character.character_id in selected:
            toggled = [
                cid for cid in selected_ids if cid != character.character_id
            ]
        else:
            toggled = selected_ids + [character.character_id]
        chips.append(
            {
                "name": character.name,
                "included": character.character_id in selected,
                "chars": ",".join(str(cid) for cid in sorted(toggled)),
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

    counts = (
        json.loads(snapshot.class_counts_json) if snapshot is not None else {}
    )
    rows = []
    used_page = pages = 1
    if snapshot is not None:
        match_rows, used_page, pages = await paged_matches(
            db,
            snapshot,
            page=page,
            page_size=request.app.state.settings.capability_page_size,
        )
        for row in match_rows:
            gaps = []
            if row.skill_gaps:
                gaps.append(("skills", row.skill_gaps))
            if row.blueprint_gaps:
                gaps.append(("blueprints", row.blueprint_gaps))
            if row.lp_gaps:
                gaps.append(("lp", row.lp_gaps))
            if row.facility_gaps:
                gaps.append(("facility", row.facility_gaps))
            rows.append(
                {
                    "type_id": row.target_type_id,
                    "name": row.target_name,
                    "buildability": row.buildability,
                    "gaps": gaps,
                    "plan_url": (
                        f"/planner?target={row.target_type_id}"
                        if row.buildability == PRODUCIBLE
                        else None
                    ),
                }
            )

    pool_qs = _pool_qs(pool, chars)
    return templates.TemplateResponse(
        request,
        "capability.html",
        {
            "authenticated": True,
            "active": "capability",
            "snapshot": snapshot,
            "rows": rows,
            "page": used_page,
            "pages": pages,
            "counts": counts,
            "group_captions": GROUP_CAPTIONS,
            "group_badges": GROUP_BADGES,
            "pool_mode": pool,
            "pool_qs": pool_qs,
            "chars_param": chars or "",
            "chips": chips,
            "corp_name": corp_name,
        },
    )


@router.post("/capability/refresh")
async def capability_refresh(
    request: Request,
    db: DbDep,
    pool: str = POOL_CORP,
    chars: str | None = None,
):
    """Re-run the pool's catalog-scale match — the snapshot's on-demand
    refresh (a roster change, a blueprint acquisition, a registry
    edit). The pool params ride the form's action query; the redirect
    restores them."""
    if not is_authenticated(request):
        return _login()
    if pool not in (POOL_CORP, POOL_ROSTER, POOL_CUSTOM):
        pool = POOL_CORP
    participants = await _participants(db, pool, chars)
    await refresh_capability_snapshot(db, participants=participants)
    target = "/capability"
    qs = _pool_qs(pool, chars)
    return RedirectResponse(
        f"{target}?{qs}" if qs else target, status_code=303
    )
