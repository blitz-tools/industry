"""Page routes: index, dashboard overview, character roster."""

from dataclasses import dataclass, field

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import utc_now
from ..deps import DbDep, is_authenticated
from ..esi.assets import KIND_CHAR_WALLET
from ..models import (
    Character,
    DataSync,
    SkillQueue,
    UniverseCorporation,
    UniverseLocation,
    UniverseType,
)
from ..plans import roster_eligibility
from ..sync_now import sync_carry_outcome, sync_running
from ..templates import portrait_url, templates

router = APIRouter()

# Roman numerals for skill levels (EVE training caps at V).
_SKILL_LEVELS = {1: "I", 2: "II", 3: "III", 4: "IV", 5: "V"}


def _corp_filter(request: Request, groups: list[dict]) -> tuple[list[dict], dict]:
    """The roster's corporation filter (#202): the structures grid's
    #399/#402 pattern as multi-select URL-state chips — `corp` params
    when present (an empty value IS present — All), the session
    otherwise, every choice stores back, and unknown or stale ids
    self-heal (dropped; an empty set means All — so the roster's POST
    actions, which redirect to the bare page, keep the filter alive
    through the session). Returns the filtered groups and the render
    state: one chip per group in the assets page's corp-row vocabulary
    (logo, name, member count) with self-contained toggle hrefs, never
    an assignment."""
    known = {g["corporation_id"] for g in groups if g["corporation_id"]}

    raw = request.query_params.getlist("corp")
    if not raw:
        raw = list(request.session.get("roster_corps") or [])
    selected = {
        int(value) for value in raw if str(value).strip().isdigit()
    } & known
    # Store back — the validated set, so a stale session entry
    # self-heals to All on the next render.
    request.session["roster_corps"] = [str(value) for value in sorted(selected)]

    active = bool(selected)
    filtered = (
        [g for g in groups if g["corporation_id"] in selected]
        if active
        else list(groups)
    )

    def _href(next_set: set[int]) -> str:
        if not next_set:
            return "/characters?corp="
        return "/characters?" + "&".join(
            f"corp={value}" for value in sorted(next_set)
        )

    chips = []
    for group in groups:
        corp_id = group["corporation_id"]
        if corp_id is None:
            # The unresolved-name panel carries no id to key a chip on;
            # it renders only unfiltered (the "All" chip reaches it).
            continue
        chips.append(
            {
                "id": corp_id,
                "label": group["name"],
                "count": len(group["cards"]),
                "selected": corp_id in selected,
                "href": _href(
                    (selected - {corp_id})
                    if corp_id in selected
                    else (selected | {corp_id})
                ),
            }
        )
    return filtered, {
        "chips": chips,
        "active": active,
        "all_href": "/characters?corp=",
    }


async def _load_characters(db: AsyncSession) -> list[Character]:
    return (await db.execute(select(Character).order_by(Character.name))).scalars().all()


@router.get("/")
async def index(request: Request):
    if is_authenticated(request):
        return RedirectResponse("/dashboard", status_code=302)
    return templates.TemplateResponse(request, "index.html", {"authenticated": False})


@dataclass
class CardIssue:
    """One message in a roster card's notification box. `detail` joins the
    box's hover tooltip; severity picks the message's color class."""

    message: str
    detail: str | None = None
    severity: str = "info"  # "info" | "error"


@dataclass
class CharacterCard:
    """View-model for one character tile on the roster page."""

    character: Character
    portrait: str
    wallet: float | None
    needs_reauth: bool
    corporation_name: str | None
    alliance_name: str | None  # None: no alliance, or unresolved
    location_name: str | None  # current system; None without the scope
    training: str | None  # skill in progress, or None
    # The assignment-eligibility view (M6): {holds, total, plans} for
    # characters pinned into at least one active plan — plans carries
    # {id, name, target_type_id} per plan for the participation block;
    # with active plans elsewhere, None reads "not in an active plan's
    # pool", and with no active plans at all the active_plans flag
    # carries the "no active plans" line.
    plan_view: dict | None
    active_plans: bool
    # Notification-box messages; non-empty also tints the card background.
    issues: list[CardIssue] = field(default_factory=list)

    @property
    def issue_tooltip(self) -> str | None:
        """Combined hover text for the notification box."""
        details = [issue.detail for issue in self.issues if issue.detail]
        return "\n".join(details) or None


async def _training_summaries(
    db: AsyncSession, character_ids: list[int]
) -> dict[int, str | None]:
    """Per-character training line from the SYNCED skill queue (the
    render-time ESI retirement, 2026-12-12): "Skill V" for the first
    entry whose finish date is still ahead, "Paused" when the queue
    holds skills but none training (an Omega-lapsed queue's entries
    carry no dates), None when empty or never synced. Semantics are
    _current_queue_entry's, moved onto the snapshot rows."""
    if not character_ids:
        return {}
    now = utc_now()
    rows = (
        (
            await db.execute(
                select(SkillQueue, UniverseType.name)
                .outerjoin(
                    UniverseType, UniverseType.type_id == SkillQueue.skill_id
                )
                .where(SkillQueue.character_id.in_(character_ids))
                .order_by(SkillQueue.queue_position)
            )
        )
        .all()
    )
    queued = {row.character_id for row, _name in rows}
    summaries: dict[int, str | None] = {
        character_id: None for character_id in character_ids
    }
    for queue_row, type_name in rows:
        character_id = queue_row.character_id
        if summaries.get(character_id) is not None:
            continue  # an earlier position already won
        if queue_row.finish_date is None or queue_row.finish_date <= now:
            continue
        level = _SKILL_LEVELS.get(queue_row.finished_level)
        text = f"{type_name} {level}" if level else type_name
        summaries[character_id] = text
    for character_id in queued:
        if summaries.get(character_id) is None:
            summaries[character_id] = "Paused"
    return summaries


async def _location_names(
    db: AsyncSession, system_ids: set[int]
) -> dict[int, str | None]:
    """System names from the universe cache (the char-location sync
    resolves them); unknown reads as None — '—' at the card."""
    if not system_ids:
        return {}
    rows = (
        await db.execute(
            select(UniverseLocation.location_id, UniverseLocation.name).where(
                UniverseLocation.location_id.in_(system_ids)
            )
        )
    ).all()
    return {location_id: name for location_id, name in rows}


async def _corporation_names(
    db: AsyncSession, corporation_ids: set[int]
) -> dict[int, str | None]:
    """Corporate names from the universe cache (the char-wallet sync
    refreshes the rows); unknown reads as None — the 'Unknown
    corporation' panel."""
    if not corporation_ids:
        return {}
    rows = (
        await db.execute(
            select(UniverseCorporation.corporation_id, UniverseCorporation.name)
            .where(UniverseCorporation.corporation_id.in_(corporation_ids))
        )
    ).all()
    return {corporation_id: name for corporation_id, name in rows}


async def _wallet_sync_statuses(
    db: AsyncSession, character_ids: list[int]
) -> dict[int, str]:
    """Latest char-wallet sync status per character — the roster's
    needs-reauthorization signal (the reauth record is what the live
    wallet fetch's failure used to carry)."""
    if not character_ids:
        return {}
    rows = (
        await db.execute(
            select(DataSync)
            .where(
                DataSync.kind == KIND_CHAR_WALLET,
                DataSync.owner_id.in_(character_ids),
            )
            .order_by(DataSync.synced_at)
        )
    ).scalars().all()
    return {row.owner_id: row.status for row in rows}


@router.get("/sync/status")
async def sync_status(request: Request):
    """The churn overlay's poll target (#330's slice): whether a
    spawned sync pass is in flight, and the most recent pass's outcome
    for the final reload. 401 HTML-on-JSON for an unauthenticated
    fetch — the overlay stops polling and leaves the page as-is."""
    if not is_authenticated(request):
        return JSONResponse(
            {"running": False, "outcome": None, "carry_outcome": False},
            status_code=401,
        )
    return JSONResponse(
        {
            "running": sync_running(request.app),
            "outcome": getattr(request.app.state, "sync_outcome", None),
            "carry_outcome": sync_carry_outcome(request.app),
        }
    )


@router.get("/dashboard")
async def dashboard(request: Request, db: DbDep):
    """Sparse overview: totals across all stored characters. DB-pure
    (2026-12-12, the render-time ESI retirement): the wallet rides the
    char-wallet sync — an unsynced or re-needing-auth character reads
    as unavailable instead of blocking the page on ESI."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)

    characters = await _load_characters(db)
    total_wallet = sum(c.wallet_balance or 0.0 for c in characters)
    unavailable = sum(1 for c in characters if c.wallet_balance is None)

    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "authenticated": True,
            "active": "dashboard",
            "total_wallet": total_wallet,
            "character_count": len(characters),
            "account_count": len({c.owner_hash for c in characters}),
            "unavailable": unavailable,
        },
    )


@router.get("/characters")
async def characters_page(request: Request, db: DbDep):
    """Character roster: grid of cards with wallet and character metadata.

    DB-pure (2026-12-12, the render-time ESI retirement): wallet,
    location, training, membership, and alliance all read the sync's
    rows — the per-character sync pass and the save-time seed after
    authorization own freshness. The card fan-out that fetched each
    character's metadata live stretched the page 10-24 s on a slow
    ESI day and its held-open sessions starved the tick's WAL
    checkpoints; the page-purity rule's one carve-out (by age, not
    design) is closed. Every name/batch read below is one query."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)

    characters = await _load_characters(db)
    ids = [c.character_id for c in characters]
    eligibility = await roster_eligibility(db, ids)
    training = await _training_summaries(db, ids)
    location_names = await _location_names(
        db, {c.current_system_id for c in characters if c.current_system_id}
    )
    corporation_names = await _corporation_names(
        db,
        {c.corporation_id for c in characters if c.corporation_id},
    )
    wallet_statuses = await _wallet_sync_statuses(db, ids)

    cards = []
    for character in characters:
        card = CharacterCard(
            character=character,
            portrait=portrait_url(character.character_id, 64),
            wallet=character.wallet_balance,
            needs_reauth=wallet_statuses.get(character.character_id) == "reauth",
            corporation_name=(
                corporation_names.get(character.corporation_id)
                if character.corporation_id
                else None
            ),
            alliance_name=character.alliance_name,
            location_name=(
                location_names.get(character.current_system_id)
                if character.current_system_id
                else None
            ),
            training=training.get(character.character_id),
            plan_view=(
                eligibility.get(character.character_id)
                if eligibility is not None
                else None
            ),
            active_plans=eligibility is not None,
        )
        # Notification box: anything wrong with this character's grant.
        if card.needs_reauth:
            card.issues.append(CardIssue("Needs re-authorization", severity="error"))
        # Scopes the app now requests that this grant predates.
        missing = sorted(
            set(request.app.state.settings.esi_scopes) - set(character.scopes.split())
        )
        if missing:
            card.issues.append(
                CardIssue(
                    f"Scopes out of sync ({len(missing)}) — Re-Auth to update",
                    detail="Missing: " + ", ".join(missing),
                )
            )
        cards.append(card)

    # Characters grouped into per-corporation panels (owner direction
    # 2026-11-25): the main's corporation leads, then alphabetical;
    # unresolved names share an "Unknown corporation" panel.
    by_corp: dict[str, list[CharacterCard]] = {}
    for card in cards:
        by_corp.setdefault(
            card.corporation_name or "Unknown corporation", []
        ).append(card)

    def corp_order(name: str) -> tuple[int, str]:
        is_mains = any(
            card.character.is_main for card in by_corp[name]
        )
        return (0 if is_mains else 1, name.lower())

    groups = [
        {
            "name": name,
            "corporation_id": next(
                (
                    card.character.corporation_id
                    for card in by_corp[name]
                    if card.character.corporation_id
                ),
                None,
            ),
            "cards": by_corp[name],
        }
        for name in sorted(by_corp, key=corp_order)
    ]
    # The corporation filter (#202): URL-state chips over the groups —
    # the sections variant (grouped cards under one selector) stays the
    # issue's recorded follow-up; the simpler filter lands first per the
    # pickup direction.
    groups, corp_filter = _corp_filter(request, groups)

    return templates.TemplateResponse(
        request,
        "characters.html",
        {
            "authenticated": True,
            "active": "characters",
            "groups": groups,
            "corp_filter": corp_filter,
        },
    )


@router.post("/characters/{character_id}/main")
async def set_main(character_id: int, request: Request, db: DbDep):
    """Mark one character as the main; any previous main is demoted.
    Single-user app: exactly one main defines which corporation the
    Corporation section targets."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)

    character = await db.get(Character, character_id)
    if character is not None:
        await db.execute(
            update(Character).where(Character.is_main).values(is_main=False)
        )
        character.is_main = True
        await db.commit()
    # Set-main lives on the roster; stay there.
    return RedirectResponse("/characters", status_code=303)


@router.post("/characters/{character_id}/assignment")
async def toggle_assignment(character_id: int, request: Request, db: DbDep):
    """Toggle the roster's available-for-assignment flag (M9's
    eligibility opt-out — default on, so the toggle is the exclusion
    for alts). The flag flip is a ~15ms write; the fetch path
    (roster.js, X-Requested-With) gets JSON and updates the card in
    place — the native POST stays as the no-JS fallback. Kept when the
    roster render went DB-pure (2026-12-12): a JSON round trip beats a
    re-render even at 50 ms."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)

    is_fetch = request.headers.get("x-requested-with") == "fetch"
    character = await db.get(Character, character_id)
    if character is None:
        if is_fetch:
            return JSONResponse({"error": "unknown character"}, status_code=404)
        return RedirectResponse("/characters", status_code=303)
    character.available_for_assignment = not character.available_for_assignment
    await db.commit()
    if is_fetch:
        return {
            "character_id": character_id,
            "available": character.available_for_assignment,
        }
    return RedirectResponse("/characters", status_code=303)
