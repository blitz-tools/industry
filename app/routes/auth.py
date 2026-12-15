"""EVE SSO auth routes: login, callback, logout, forget."""

import hmac
import secrets
from datetime import timedelta

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import utc_now
from ..deps import DbDep, HttpDep, make_esi_client
from ..esi.assets import OWNER_CHARACTER, seed_roster_facts
from ..esi.etag import purge_character
from ..esi.sso import (
    CharacterClaims,
    SSOClient,
    SSOError,
    TokenResponse,
    decode_access_token,
)
from ..esi.universe import UniverseResolver
from ..models import Asset, AssetSync, Blueprint, Character, DataSync, IndustryJob, Skill
from ..templates import templates

router = APIRouter()

STATE_SESSION_KEY = "sso_state"
NEXT_SESSION_KEY = "sso_next"
# Post-login destinations the app itself offers — the whitelist guards
# against open redirects through the ?next= parameter.
VALID_NEXT = frozenset({"/dashboard", "/characters", "/corp"})


def safe_next(next: str) -> str:
    """A safe internal destination for the post-login redirect: the
    curated whitelist, or any relative path — the #200 deep links
    carry a full path+query (an assets page's filters, a markets
    view's basis) so a re-auth lands exactly where the reader
    started. Absolute URLs and protocol-relative forms read the
    dashboard; the app has no open redirect."""
    if next in VALID_NEXT:
        return next
    if (
        next.startswith("/")
        and not next.startswith("//")
        and "\\" not in next
        and ":" not in next
    ):
        return next
    return "/dashboard"


def sso_from(request: Request, http) -> SSOClient:
    return SSOClient(http, request.app.state.settings)


async def upsert_character(
    db: AsyncSession, claims: CharacterClaims, tokens: TokenResponse
) -> Character:
    """Create or update the character row for these claims.

    A changed owner_hash means the character was transferred between EVE
    accounts; the previous owner's grants are void, so tokens are overwritten
    wholesale either way.
    """
    character = await db.get(Character, claims.character_id)
    if character is None:
        character = Character(character_id=claims.character_id)
        db.add(character)
    elif character.owner_hash != claims.owner_hash:
        # Transfer: the previous owner's cached ESI responses belong to a
        # different grant; drop them so nothing stale is ever served.
        await purge_character(db, claims.character_id)
    character.name = claims.name
    character.owner_hash = claims.owner_hash
    character.scopes = " ".join(claims.scopes)
    character.access_token = tokens.access_token
    character.refresh_token = tokens.refresh_token
    character.access_token_expires_at = utc_now() + timedelta(seconds=tokens.expires_in)
    await db.commit()
    await db.refresh(character)
    return character


@router.get("/auth/eve/login")
async def login(request: Request, http: HttpDep, next: str = "/dashboard"):
    """Start the OAuth flow. Also used as "Add character" — EVE's SSO screen
    lets the user pick a different character (or account) each time. `next`
    is where the callback returns afterwards: the roster's Re-Auth and
    Add-character buttons pass /characters so the flow lands where it
    started; a plain sign-in keeps the dashboard."""
    state = secrets.token_urlsafe(24)
    request.session[STATE_SESSION_KEY] = state
    request.session[NEXT_SESSION_KEY] = safe_next(next)
    return RedirectResponse(sso_from(request, http).authorize_url(state), status_code=302)


@router.get("/auth/eve/callback")
async def callback(
    request: Request,
    http: HttpDep,
    db: DbDep,
    code: str | None = None,
    state: str | None = None,
):
    expected = request.session.pop(STATE_SESSION_KEY, None)  # one-shot
    destination = request.session.pop(NEXT_SESSION_KEY, None) or "/dashboard"
    if code is None or state is None or expected is None:
        return templates.TemplateResponse(
            request,
            "error.html",
            {
                "authenticated": False,
                "message": "Missing code or state in the SSO response.",
            },
            status_code=400,
        )
    if not hmac.compare_digest(state, expected):
        return templates.TemplateResponse(
            request,
            "error.html",
            {
                "authenticated": False,
                "message": "SSO state mismatch — please try signing in again.",
            },
            status_code=400,
        )

    sso = sso_from(request, http)
    try:
        tokens = await sso.exchange_code(code)
        claims = decode_access_token(tokens.access_token)
    except SSOError as exc:
        return templates.TemplateResponse(
            request,
            "error.html",
            {"authenticated": False, "message": f"EVE SSO error: {exc}"},
            status_code=502,
        )

    character = await upsert_character(db, claims, tokens)
    request.session["authenticated"] = True
    # Save-time roster seed (the page-purity rule: ESI at save time is
    # allowed, at render time never): the roster/dashboard read the
    # char-wallet, char-location, and skill-queue syncs — without a
    # seed here, a brand-new character renders em-dashes until the
    # background tick reaches it. Best-effort by design; the tick
    # fills whatever it misses.
    try:
        settings = request.app.state.settings
        esi = make_esi_client(request, db)
        resolver = UniverseResolver(db, esi, settings=settings)
        await seed_roster_facts(db, esi, resolver, character)
    except Exception:  # noqa: BLE001 — the login redirect always wins
        pass
    return RedirectResponse(destination, status_code=302)


@router.get("/auth/logout")
async def logout(request: Request):
    """Clear the browser session only; character rows and their refresh
    tokens survive, so the next login shows every authorized character."""
    request.session.clear()
    return RedirectResponse("/", status_code=302)


@router.post("/characters/{character_id}/forget")
async def forget(character_id: int, request: Request, http: HttpDep, db: DbDep):
    character = await db.get(Character, character_id)
    if character is not None:
        sso = sso_from(request, http)
        try:
            await sso.revoke(character.refresh_token)
        except SSOError:
            pass  # best-effort; drop the row regardless
        await db.delete(character)
        # Their snapshots and sync state go with the character: assets
        # (and its sync row) plus every owner-keyed data kind —
        # blueprints, skills, industry jobs, and the per-kind data_syncs
        # records. Anything left behind would orphan rows the character
        # can never be re-synced to replace.
        await db.execute(
            delete(Asset).where(
                Asset.owner_type == OWNER_CHARACTER, Asset.owner_id == character_id
            )
        )
        await db.execute(
            delete(AssetSync).where(
                AssetSync.owner_type == OWNER_CHARACTER,
                AssetSync.owner_id == character_id,
            )
        )
        await db.execute(
            delete(Blueprint).where(
                Blueprint.owner_type == OWNER_CHARACTER,
                Blueprint.owner_id == character_id,
            )
        )
        await db.execute(
            delete(Skill).where(
                Skill.owner_type == OWNER_CHARACTER, Skill.owner_id == character_id
            )
        )
        await db.execute(
            delete(IndustryJob).where(
                IndustryJob.owner_type == OWNER_CHARACTER,
                IndustryJob.owner_id == character_id,
            )
        )
        await db.execute(
            delete(DataSync).where(
                DataSync.owner_type == OWNER_CHARACTER,
                DataSync.owner_id == character_id,
            )
        )
        await db.commit()
    # Forget lives on the roster; stay there.
    return RedirectResponse("/characters", status_code=303)
