"""Character and corporation data sync: assets, blueprints, skills, and
industry jobs, pulled from ESI into owner-keyed tables with the universe
IDs each snapshot references resolved alongside.

Page fetches go through the ETag cache (a fresh-window pass makes zero
HTTP calls; an expired one revalidates with cheap 304s). The snapshot
replace (delete + insert) is deliberately the LAST write for an owner:
ETagCache.store() commits the shared session mid-fetch, so a failure
before the replace leaves the previous snapshot intact.

Owner-agnostic by design: rows carry owner_type/owner_id. The corporation
sync targets the main character's corporation — their tokens stand in
for the corp, so the Director/CEO role gate runs before anything touches
a corp endpoint (a call we know will 403 burns ESI's error-limit budget).
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, insert, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..config import Settings, maintenance_mode
from ..db import checkpoint_wal, utc_now
from ..models import (
    Asset,
    AssetName,
    AssetSync,
    Blueprint,
    Character,
    CharacterLoyalty,
    CorpMarketOrder,
    DataSync,
    HangarDivision,
    IndustryJob,
    Skill,
    SkillQueue,
    UniverseCorporation,
    UniverseGroup,
    UniverseType,
    WalletBalance,
    WalletDivision,
    WalletJournal,
    WalletJournalSync,
    WalletTransaction,
)
from ..schema_gate import schema_pending
from .client import ESIClient, ESIError, ESIStatusError, ReauthorizationRequired
from .roles import check_corp_access
from .telemetry import elapsed_ms, monotonic_start, record_sync_run
from .universe import UniverseResolver, corporation_name

logger = logging.getLogger(__name__)

ASSETS_SCOPE = "esi-assets.read_assets.v1"
CORP_ASSETS_SCOPE = "esi-assets.read_corporation_assets.v1"
CORP_BLUEPRINTS_SCOPE = "esi-corporations.read_blueprints.v1"
CORP_JOBS_SCOPE = "esi-industry.read_corporation_jobs.v1"
CORP_WALLETS_SCOPE = "esi-wallet.read_corporation_wallets.v1"
# The corporation's own live market orders (#365's listed half):
# registered on the portal from the start, first synced 2026-12-15.
CORP_MARKET_ORDERS_SCOPE = "esi-markets.read_corporation_orders.v1"
# Division NAMES are optional enrichment: the balances and journal key
# by division number alone. Registered on the portal 2026-12-06; older
# grants lack it and the wallet surfaces render fallback labels until
# the main re-authorizes.
CORP_DIVISIONS_SCOPE = "esi-corporations.read_divisions.v1"
CHAR_BLUEPRINTS_SCOPE = "esi-characters.read_blueprints.v1"
SKILLS_SCOPE = "esi-skills.read_skills.v1"
SKILLQUEUE_SCOPE = "esi-skills.read_skillqueue.v1"
CHAR_JOBS_SCOPE = "esi-industry.read_character_jobs.v1"
LOYALTY_SCOPE = "esi-characters.read_loyalty.v1"
LOCATION_SCOPE = "esi-location.read_location.v1"
CHAR_WALLET_SCOPE = "esi-wallet.read_character_wallet.v1"

# data_syncs kinds for the data this module syncs.
KIND_CORP_BLUEPRINTS = "corp-blueprints"
KIND_CORP_JOBS = "corp-jobs"
KIND_CORP_WALLETS = "corp-wallets"
KIND_CORP_WALLET_JOURNAL = "corp-wallet-journal"
KIND_CORP_WALLET_TRANSACTIONS = "corp-wallet-transactions"
KIND_CORP_MARKET_ORDERS = "corp-market-orders"
KIND_CHAR_BLUEPRINTS = "char-blueprints"
KIND_CHAR_SKILLS = "char-skills"
KIND_CHAR_SKILL_QUEUE = "char-skill-queue"
KIND_CHAR_JOBS = "char-jobs"
KIND_CHAR_LOYALTY = "char-loyalty"
KIND_CHAR_LOCATION = "char-location"
KIND_CHAR_WALLET = "char-wallet"
# The asset kinds record into asset_syncs (owner-keyed, no kind column),
# so these exist only for the sync_runs history — the one dataset every
# kind joins (M15's observability slice).
KIND_CHAR_ASSETS = "char-assets"
KIND_CORP_ASSETS = "corp-assets"

# The corporation pass's kinds, in run order (balances before journal:
# the journal walk reads the division set the balances snapshot
# establishes). sync_corporation's `kinds` filter selects from this
# tuple; None means every kind, the background tick's shape.
CORP_KINDS = (
    KIND_CORP_ASSETS,
    KIND_CORP_BLUEPRINTS,
    KIND_CORP_JOBS,
    KIND_CORP_WALLETS,
    KIND_CORP_WALLET_JOURNAL,
    KIND_CORP_WALLET_TRANSACTIONS,
    KIND_CORP_MARKET_ORDERS,
)

# ESI's marker item for a rented office (corporation assets only): each
# office shows up as a type-27 "Office" row (flag "OfficeFolder" for
# structure offices, "Office" for NPC stations) whose parent group holds
# the office's hangar divisions. The marker itself is bookkeeping, not
# inventory — corporation views exclude it from tables and counts. The
# parent container id is reported with location_type "item" but is worth
# resolving as a structure: characters with docking access there get a
# real name and system for it.
OFFICE_TYPE_ID = 27
OFFICE_FLAGS = ("Office", "OfficeFolder")

# Serializes sync passes (manual button vs background tick). Single-process,
# like the per-character refresh locks in client.py.
_sync_lock = asyncio.Lock()

# Containers can nest (ship in a hangar, crate in a ship); cap the walk.
MAX_CHAIN_DEPTH = 10

# The journal's initial backfill reaches one year back (owner decision,
# 2026-12-06: far enough to cover every plan the app has tracked plus
# margin; older history stays out unless it was fetched). The page cap
# is the pathology bound for one pass — a backfill that hits it stores
# its deepest page and resumes there next pass.
WALLET_BACKFILL_DAYS = 365
MAX_JOURNAL_PAGES = 50
# Party-name resolution budget per journal pass (one batched
# /universe/names/ call covers up to this many ids).
WALLET_NAMES_BATCH = 500

OWNER_CHARACTER = "character"
OWNER_CORPORATION = "corporation"

# The container families whose items can carry custom names worth
# syncing — M9's work locations (per-character install lists name
# containers). Matched by group name through the universe mirror, the
# HULL_BONUSES pattern: a CCP group reshuffle is a table edit. The SDE's
# 2026 release folded the station container types into the Audit Log
# Secure Container group, so these four cover everything held today.
# Ships are renamable in-game too but stay out of scope: every held ship
# is a singleton candidate, and unnamed ones outnumber named ones enough
# that asking about them burns the fallback budget every pass.
RENAMABLE_GROUPS = frozenset(
    {
        "Cargo Container",
        "Secure Cargo Container",
        "Audit Log Secure Container",
        "Freight Container",
    }
)

# Item ids asked about per names POST. Live candidate sets are small
# (tens); the chunk bounds the blast radius of a wholesale 404.
NAMES_BATCH_SIZE = 100
# Per-item requests the wholesale-404 fallback may make per pass. Every
# 404 counts against ESI's error limit, so the cap is the error-budget
# discipline: an oversized fallback stops, and the residue retries next
# pass (with the memo below shrinking it).
MAX_NAME_ITEM_REQUESTS = 25
# Item ids this process has learned are never named (a single-item
# request 404s like the batch does). Memoized so steady-state passes ask
# only about ids that answer: without it, every unnamed container would
# cost a recurring 404 per pass. The trade-off: a memoized id renamed
# in-game stays stale until the process restarts. Single-process, like
# the refresh locks in client.py.
_never_named_ids: set[int] = set()


@dataclass
class SyncOutcome:
    owner_id: int
    name: str
    status: str  # "synced" | "reauth" | "no-scope" | "no-roles" | "error"
    item_count: int = 0
    detail: str | None = None


def has_assets_scope(character: Character) -> bool:
    return ASSETS_SCOPE in character.scopes.split()


def has_corp_assets_scope(character: Character) -> bool:
    return CORP_ASSETS_SCOPE in character.scopes.split()


@dataclass(frozen=True)
class CharacterSync:
    """One character's sync-time facts, detached from the ORM instance
    (#226's sweep, the CacheEntry pattern): the shared session rolls
    back mid-fetch on SQLite's 'database is locked' (the rate-limit
    telemetry and ETag store of every page are rollback candidates),
    and a rollback expires every loaded instance regardless of
    expire_on_commit — a later attribute read then lazy-loads outside
    greenlet context (the live 2026-12-08 500 class). All facts the
    sync flows read are taken once, while the row is warm; the ORM
    instance itself survives only as the ESI calls' token holder (the
    client's refresh path — its own reads are the guard's to
    diagnose)."""

    character_id: int
    name: str
    corporation_id: int | None
    scopes: str

    @classmethod
    def from_character(cls, character: Character) -> "CharacterSync":
        return cls(
            character_id=character.character_id,
            name=character.name,
            corporation_id=character.corporation_id,
            scopes=character.scopes,
        )


async def sync_all_characters(
    db: AsyncSession,
    esi: ESIClient,
    characters: Sequence[Character],
    *,
    resolver: UniverseResolver,
    kinds: Sequence[str] | None = None,
) -> list[SyncOutcome]:
    """Sync every character's data kinds — all of them, or the `kinds`
    subset (#338's jobs fast path); one failure never aborts the rest.
    Every character's facts snapshot BEFORE the first fetch — the pass
    reads no ORM attribute mid-flow (#226)."""
    async with _sync_lock:
        snapshots = [CharacterSync.from_character(c) for c in characters]
        return [
            outcome
            for character, cs in zip(characters, snapshots, strict=True)
            for outcome in await _sync_one_character(
                db, esi, resolver, character, cs, kinds=kinds
            )
        ]


async def _sync_one_character(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    character: Character,
    cs: CharacterSync,
    *,
    kinds: Sequence[str] | None = None,
) -> list[SyncOutcome]:
    """Sync one character's kinds — all of them, or the `kinds`
    subset (#338's jobs fast path) — each with its own scope gate and
    outcome. A dead refresh token short-circuits the remaining kinds —
    they would all fail the same way, and each failure re-attempts the
    refresh. The kind tuple stays in pass order (assets first: the
    heaviest kind and its universe resolution lead; the order is
    behavior, not convention) and resolves at call time — a `kinds`
    selection filters it, never reorders it."""
    outcomes: list[SyncOutcome] = []
    dead_token = False
    for kind, fetch in (
        (KIND_CHAR_ASSETS, _sync_character_assets),
        (KIND_CHAR_BLUEPRINTS, _sync_character_blueprints),
        (KIND_CHAR_SKILLS, _sync_character_skills),
        (KIND_CHAR_SKILL_QUEUE, _sync_character_skill_queue),
        (KIND_CHAR_LOYALTY, _sync_character_loyalty),
        (KIND_CHAR_JOBS, _sync_character_jobs),
        (KIND_CHAR_LOCATION, _sync_character_location),
        (KIND_CHAR_WALLET, _sync_character_wallet),
    ):
        if kinds is not None and kind not in kinds:
            continue
        if dead_token:
            # Near-zero duration is honest: the kind was skipped, not run.
            await _record_data_sync(
                db,
                kind,
                OWNER_CHARACTER,
                cs.character_id,
                "reauth",
                duration_ms=elapsed_ms(monotonic_start()),
            )
            outcomes.append(SyncOutcome(cs.character_id, cs.name, "reauth"))
            continue
        outcome = await fetch(db, esi, resolver, character, cs)
        outcomes.append(outcome)
        dead_token = outcome.status == "reauth"
    return outcomes


async def _sync_character_assets(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    character: Character,
    cs: CharacterSync,
) -> SyncOutcome:
    # Calling the endpoint without the scope is a guaranteed 403, and 403s
    # burn ESI's error-limit budget. The gate reads the snapshot (#226):
    # every below-read must survive a mid-fetch lock-rollback.
    if not has_assets_scope(cs):
        await _record_sync(
            db,
            OWNER_CHARACTER,
            cs.character_id,
            "no-scope",
            f"Grant lacks {ASSETS_SCOPE}",
            kind=KIND_CHAR_ASSETS,
            duration_ms=elapsed_ms(monotonic_start()),
        )
        return SyncOutcome(cs.character_id, cs.name, "no-scope")

    start = monotonic_start()
    try:
        rows = await esi.get_paginated(character, "/characters/{character_id}/assets/")
    except ReauthorizationRequired:
        await _record_sync(
            db,
            OWNER_CHARACTER,
            cs.character_id,
            "reauth",
            kind=KIND_CHAR_ASSETS,
            duration_ms=elapsed_ms(start),
        )
        return SyncOutcome(cs.character_id, cs.name, "reauth")
    except ESIError as exc:
        await _record_sync(
            db,
            OWNER_CHARACTER,
            cs.character_id,
            "error",
            str(exc),
            kind=KIND_CHAR_ASSETS,
            duration_ms=elapsed_ms(start),
        )
        return SyncOutcome(
            cs.character_id, cs.name, "error", detail=str(exc)
        )

    assets = _build_assets(OWNER_CHARACTER, cs.character_id, rows)
    # Snapshot replace: strictly after all page fetches (see module docstring).
    await db.execute(
        delete(Asset).where(
            Asset.owner_type == OWNER_CHARACTER, Asset.owner_id == cs.character_id
        )
    )
    if assets:
        await db.execute(insert(Asset), assets)
    await _record_sync(
        db,
        OWNER_CHARACTER,
        cs.character_id,
        "ok",
        kind=KIND_CHAR_ASSETS,
        duration_ms=elapsed_ms(start),
        item_count=len(rows),
    )

    # Universe resolution is best-effort and outside the snapshot write:
    # a failing name lookup must not lose a good snapshot.
    await _resolve_universe(db, esi, resolver, character, rows, assets)
    # Container custom names, same best-effort contract.
    await _sync_asset_names(
        db,
        esi,
        character,
        owner_type=OWNER_CHARACTER,
        owner_id=cs.character_id,
    )

    return SyncOutcome(
        cs.character_id, cs.name, "synced", item_count=len(rows)
    )


async def _sync_data_kind(
    db: AsyncSession,
    *,
    kind: str,
    holder: "Character | CharacterSync",
    owner_type: str,
    owner_id: int,
    owner_name: str,
    scope: str,
    replace: Callable[[], Awaitable[int]],
) -> SyncOutcome:
    """The scaffolding every data-kind sync shares: scope gate (a scopeless
    call is a guaranteed 403 and burns ESI's error-limit budget), outcome
    recording, and the SyncOutcome. `holder` is the character whose grant
    is checked — the SNAPSHOT, never the ORM row (#226: the gate reads
    mid-flow, after prior fetches' lock-rollback potential) — the synced
    character's, or the main standing in for the
    corporation. `replace` performs the page fetches and the snapshot
    replace and returns the item count; keeping the replace inside it
    preserves the module's ordering rule (the snapshot replace is the
    fetch's last write, so a failure leaves the previous snapshot)."""
    if scope not in holder.scopes.split():
        detail = f"Grant lacks {scope}"
        await _record_data_sync(
            db,
            kind,
            owner_type,
            owner_id,
            "no-scope",
            detail,
            duration_ms=elapsed_ms(monotonic_start()),
        )
        return SyncOutcome(owner_id, owner_name, "no-scope", detail=detail)
    start = monotonic_start()
    try:
        item_count = await replace()
    except ReauthorizationRequired:
        await _record_data_sync(
            db, kind, owner_type, owner_id, "reauth", duration_ms=elapsed_ms(start)
        )
        return SyncOutcome(owner_id, owner_name, "reauth")
    except ESIError as exc:
        await _record_data_sync(
            db,
            kind,
            owner_type,
            owner_id,
            "error",
            str(exc),
            duration_ms=elapsed_ms(start),
        )
        return SyncOutcome(owner_id, owner_name, "error", detail=str(exc))
    await _record_data_sync(
        db,
        kind,
        owner_type,
        owner_id,
        "ok",
        duration_ms=elapsed_ms(start),
        item_count=item_count,
    )
    return SyncOutcome(owner_id, owner_name, "synced", item_count=item_count)


def _blueprint_values(
    owner_type: str, owner_id: int, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """ESI blueprint rows to owner-keyed table values (character and
    corporation endpoints share the shape)."""
    return [
        {
            "owner_type": owner_type,
            "owner_id": owner_id,
            "item_id": row["item_id"],
            "type_id": row["type_id"],
            "location_id": row["location_id"],
            "location_flag": row.get("location_flag", ""),
            "quantity": row.get("quantity", 1),
            "runs": row.get("runs"),
            "material_efficiency": row.get("material_efficiency", 0),
            "time_efficiency": row.get("time_efficiency", 0),
        }
        for row in rows
    ]


def _job_values(
    owner_type: str, owner_id: int, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """ESI industry-job rows to owner-keyed table values (character and
    corporation endpoints share the shape but NOT the facility key:
    the character endpoint returns `station_id`, the corporation
    endpoint only `facility_id` — the same structure id under the
    other name, verified live 2026-12-04 after every corp-synced row
    read NULL). `output_location_id` is null-tolerant (issue #216
    slice 3): older jobs and edge installs return null, and null means
    unknown, never a mismatch."""
    return [
        {
            "owner_type": owner_type,
            "owner_id": owner_id,
            "job_id": row["job_id"],
            "installer_id": row.get("installer_id", 0),
            "activity_id": row.get("activity_id", 0),
            "blueprint_type_id": row.get("blueprint_type_id", 0),
            "runs": row.get("runs", 0),
            "successful_runs": row.get("successful_runs"),
            "status": row.get("status", ""),
            "start_date": _parse_esi_datetime(row.get("start_date")),
            "end_date": _parse_esi_datetime(row.get("end_date")),
            "completed_date": _parse_esi_datetime(row.get("completed_date")),
            "station_id": row.get("station_id", row.get("facility_id")),
            "output_location_id": row.get("output_location_id"),
        }
        for row in rows
    ]


async def _resolve_blueprint_locations(
    db: AsyncSession,
    resolver: UniverseResolver,
    *,
    owner_type: str,
    owner_id: int,
    rows: list[dict[str, Any]],
) -> None:
    """Name blueprint locations the owner's asset snapshot can't hop:
    location ids that are not snapshot items resolve on their own (station
    or structure — see UniverseResolver.resolve_location_ids). Hop-able
    ids (containers, offices) keep naming through their parent at render
    time, so this never parks a placeholder over a name the hop would
    find. Best-effort like all universe resolution; the resolver never
    raises."""
    if not rows:
        return
    location_ids = {row["location_id"] for row in rows}
    hopable = set(
        (
            await db.execute(
                select(Asset.item_id).where(
                    Asset.owner_type == owner_type,
                    Asset.owner_id == owner_id,
                    Asset.item_id.in_(location_ids),
                )
            )
        ).scalars()
    )
    unresolvable = location_ids - hopable
    if not unresolvable:
        return
    all_characters = (
        (await db.execute(select(Character).order_by(Character.name))).scalars().all()
    )
    await resolver.resolve_location_ids(unresolvable, characters=all_characters)


async def _sync_character_blueprints(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    character: Character,
    cs: CharacterSync,
) -> SyncOutcome:
    """Character blueprint snapshot, same shape as the corporation kind."""
    fetched: list[dict[str, Any]] = []

    async def replace() -> int:
        rows = await esi.get_paginated(
            character, "/characters/{character_id}/blueprints/"
        )
        fetched.extend(rows)
        values = _blueprint_values(OWNER_CHARACTER, cs.character_id, rows)
        await db.execute(
            delete(Blueprint).where(
                Blueprint.owner_type == OWNER_CHARACTER,
                Blueprint.owner_id == cs.character_id,
            )
        )
        if values:
            await db.execute(insert(Blueprint), values)
        return len(rows)

    outcome = await _sync_data_kind(
        db,
        kind=KIND_CHAR_BLUEPRINTS,
        holder=cs,
        owner_type=OWNER_CHARACTER,
        owner_id=cs.character_id,
        owner_name=cs.name,
        scope=CHAR_BLUEPRINTS_SCOPE,
        replace=replace,
    )
    if outcome.status == "synced":
        # Blueprint type names for the page, best-effort and outside the
        # outcome (a failing name lookup must not lose a good snapshot;
        # the resolver never raises).
        await resolver.ensure_types({row["type_id"] for row in fetched})
        # And the locations the owner's snapshot can't hop (structures
        # named directly — see _resolve_blueprint_locations).
        await _resolve_blueprint_locations(
            db,
            resolver,
            owner_type=OWNER_CHARACTER,
            owner_id=cs.character_id,
            rows=fetched,
        )
    return outcome


async def _sync_character_skills(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    character: Character,
    cs: CharacterSync,
) -> SyncOutcome:
    """Character skills snapshot: the whole sheet in one response (not
    paginated)."""
    sheet: list[dict[str, Any]] = []

    async def replace() -> int:
        body = await esi.get(character, "/characters/{character_id}/skills/")
        sheet.extend(body.get("skills", []) if isinstance(body, dict) else [])
        values = [
            {
                "owner_type": OWNER_CHARACTER,
                "owner_id": cs.character_id,
                "skill_id": skill["skill_id"],
                "trained_skill_level": skill.get("trained_skill_level", 0),
                "active_skill_level": skill.get("active_skill_level", 0),
                "skillpoints_in_skill": skill.get("skillpoints_in_skill", 0),
            }
            for skill in sheet
        ]
        await db.execute(
            delete(Skill).where(
                Skill.owner_type == OWNER_CHARACTER,
                Skill.owner_id == cs.character_id,
            )
        )
        if values:
            await db.execute(insert(Skill), values)
        return len(sheet)

    outcome = await _sync_data_kind(
        db,
        kind=KIND_CHAR_SKILLS,
        holder=cs,
        owner_type=OWNER_CHARACTER,
        owner_id=cs.character_id,
        owner_name=cs.name,
        scope=SKILLS_SCOPE,
        replace=replace,
    )
    if outcome.status == "synced":
        # Skill names for the page, best-effort (see blueprints above).
        await resolver.ensure_types({skill["skill_id"] for skill in sheet})
    return outcome


async def _sync_character_skill_queue(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    character: Character,
    cs: CharacterSync,
) -> SyncOutcome:
    """Character skill-queue snapshot: the queued level steps in
    position order, one unpaginated GET (not paginated). M13's training
    surface reads it — a queued step reaching a requirement is
    "training", not a gap. The queue can hold skills absent from the
    sheet (training from level 0), so the type-ensure pass matters more
    here than on the sheet itself."""
    entries: list[dict[str, Any]] = []

    async def replace() -> int:
        rows = await esi.get(character, "/characters/{character_id}/skillqueue/")
        entries.extend(rows if isinstance(rows, list) else [])
        values = [
            {
                "character_id": cs.character_id,
                "skill_id": row["skill_id"],
                "finished_level": row.get("finished_level", 0),
                # ESI's position is authoritative; the index is the
                # shape-faithful fallback (the dashboard's live read
                # sorts by it the same way).
                "queue_position": row.get("queue_position", position),
                "start_date": _parse_esi_datetime(row.get("start_date")),
                "finish_date": _parse_esi_datetime(row.get("finish_date")),
                "level_start_sp": row.get("level_start_sp"),
                "level_end_sp": row.get("level_end_sp"),
            }
            for position, row in enumerate(entries)
        ]
        await db.execute(
            delete(SkillQueue).where(
                SkillQueue.character_id == cs.character_id
            )
        )
        if values:
            await db.execute(insert(SkillQueue), values)
        return len(entries)

    outcome = await _sync_data_kind(
        db,
        kind=KIND_CHAR_SKILL_QUEUE,
        holder=cs,
        owner_type=OWNER_CHARACTER,
        owner_id=cs.character_id,
        owner_name=cs.name,
        scope=SKILLQUEUE_SCOPE,
        replace=replace,
    )
    if outcome.status == "synced":
        # Queue entries name skills the sheet may not hold yet — the
        # training page's rows join universe_types for names.
        await resolver.ensure_types({row["skill_id"] for row in entries})
    return outcome


async def _sync_character_loyalty(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    character: Character,
    cs: CharacterSync,
) -> SyncOutcome:
    """Character loyalty-point balances: one row per corporation the
    character holds points with (not paginated), replaced wholesale.
    M6's LP acquisition node reads these — the offer variants stay a
    curated pin until M15 syncs the lpstore dataset."""
    balances: list[dict[str, Any]] = []

    async def replace() -> int:
        # The loyalty route is /loyalty/points/ — the bare /loyalty/
        # path 404s (the live failure this fixed, 2026-11-25; the
        # tests had mocked the wrong route faithfully).
        rows = await esi.get(character, "/characters/{character_id}/loyalty/points/")
        balances.extend(rows if isinstance(rows, list) else [])
        values = [
            {
                "character_id": cs.character_id,
                "corporation_id": row["corporation_id"],
                "points": row.get("points", 0),
            }
            for row in balances
        ]
        await db.execute(
            delete(CharacterLoyalty).where(
                CharacterLoyalty.character_id == cs.character_id
            )
        )
        if values:
            await db.execute(insert(CharacterLoyalty), values)
        return len(balances)

    outcome = await _sync_data_kind(
        db,
        kind=KIND_CHAR_LOYALTY,
        holder=cs,
        owner_type=OWNER_CHARACTER,
        owner_id=cs.character_id,
        owner_name=cs.name,
        scope=LOYALTY_SCOPE,
        replace=replace,
    )
    if outcome.status == "synced":
        # Corporation names for the LP ledger, best-effort (see skills
        # above) — renders stay pure universe_corporations joins.
        for row in balances:
            await corporation_name(db, esi, row["corporation_id"])
    return outcome


async def _sync_character_location(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    character: Character,
    cs: CharacterSync,
) -> SyncOutcome:
    """Character current solar system — a scalar on the character row,
    not a snapshot table: M9's remote-install range check reads it
    against a plan's pinned facility systems over the mirrored map
    tables. One unpaginated GET; the trailing data-sync record's commit
    persists the write (a failure leaves the previous location)."""

    async def replace() -> int:
        body = await esi.get(character, "/characters/{character_id}/location/")
        character.current_system_id = body.get("solar_system_id")
        if character.current_system_id:
            # The system's name persists into the universe cache — the
            # roster renders it from there (the 2026-12-12 render-time
            # ESI retirement; the render used to resolve it live).
            await resolver.ensure_systems({character.current_system_id})
        return 1 if character.current_system_id else 0

    return await _sync_data_kind(
        db,
        kind=KIND_CHAR_LOCATION,
        holder=cs,
        owner_type=OWNER_CHARACTER,
        owner_id=cs.character_id,
        owner_name=cs.name,
        scope=LOCATION_SCOPE,
        replace=replace,
    )


async def _sync_character_wallet(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    character: Character,
    cs: CharacterSync,
) -> SyncOutcome:
    """The roster and dashboard's render facts, retired from the renders
    (2026-12-12: both pages fetched wallet + infosheet + corporation +
    alliance live per view — the app's last render-time ESI; a slow day
    at ESI stretched the page and its open read-marks starved the tick's
    WAL checkpoints). The wallet balance lands as a scalar on the
    character row (the current_system_id precedent), the infosheet's
    membership persists for the assets grouping, and its alliance name
    rides along. Failure leaves the previous values (the kind's
    snapshot semantics); the reauth status is the roster's
    needs-reauthorization signal."""

    async def replace() -> int:
        # Corporation and alliance are PUBLIC data: resolve them FIRST,
        # so they survive a dead token (the render contract the live
        # era documented). The infosheet writes ride the status
        # record's commit even when the wallet fetch below goes reauth.
        info = await esi.get_public(f"/characters/{cs.character_id}/")
        corporation_id = info.get("corporation_id")
        if corporation_id and corporation_id != character.corporation_id:
            character.corporation_id = corporation_id
        await corporation_name(db, esi, corporation_id)  # the cache row
        alliance_id = info.get("alliance_id")
        if alliance_id:
            try:
                character.alliance_name = (
                    await esi.get_public(f"/alliances/{alliance_id}/")
                ).get("name")
            except ESIError:
                pass  # previous value stands (failure-leaves-previous)
        else:
            character.alliance_name = None
        character.wallet_balance = float(
            await esi.get(character, "/characters/{character_id}/wallet/")
        )
        return 1

    return await _sync_data_kind(
        db,
        kind=KIND_CHAR_WALLET,
        holder=cs,
        owner_type=OWNER_CHARACTER,
        owner_id=cs.character_id,
        owner_name=cs.name,
        scope=CHAR_WALLET_SCOPE,
        replace=replace,
    )


async def seed_roster_facts(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    character: Character,
) -> None:
    """Save-time seed after authorization (the page-purity rule: ESI at
    save time is allowed, at render time never): run the roster-visible
    kinds — skill queue, location, wallet — once so the first roster
    view renders values instead of em-dashes, ahead of the background
    tick. Best-effort: any failure leaves previous values standing and
    the tick fills in; a seed failure must never break the login
    redirect. Re-authorization re-seeds too — re-auth is the roster's
    own Re-Auth button."""
    cs = CharacterSync.from_character(character)
    for fetch in (
        _sync_character_skill_queue,
        _sync_character_location,
        _sync_character_wallet,
    ):
        try:
            await fetch(db, esi, resolver, character, cs)
        except Exception:  # noqa: BLE001 — one kind's failure never
            continue  # blocks the rest; the tick fills the gaps


async def _sync_character_jobs(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    character: Character,
    cs: CharacterSync,
) -> SyncOutcome:
    """Character industry job snapshot, completed jobs included — the
    planner correlates history, not just live slots (same view as the
    corporation kind)."""

    async def replace() -> int:
        rows = await esi.get_paginated(
            character,
            "/characters/{character_id}/industry/jobs/",
            params={"include_completed": "true"},
        )
        values = _job_values(OWNER_CHARACTER, cs.character_id, rows)
        await db.execute(
            delete(IndustryJob).where(
                IndustryJob.owner_type == OWNER_CHARACTER,
                IndustryJob.owner_id == cs.character_id,
            )
        )
        if values:
            await db.execute(insert(IndustryJob), values)
        return len(rows)

    return await _sync_data_kind(
        db,
        kind=KIND_CHAR_JOBS,
        holder=cs,
        owner_type=OWNER_CHARACTER,
        owner_id=cs.character_id,
        owner_name=cs.name,
        scope=CHAR_JOBS_SCOPE,
        replace=replace,
    )


def _build_assets(
    owner_type: str, owner_id: int, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Dedupe by item_id (page boundaries can shift mid-sync) and resolve
    each row's top-level location (container chains collapse to their
    station/structure/system parent)."""
    by_item = {row["item_id"]: row for row in rows}
    locations = {
        item_id: (row["location_id"], row["location_type"])
        for item_id, row in by_item.items()
    }
    assets = []
    for item_id, row in by_item.items():
        assets.append(
            {
                "owner_type": owner_type,
                "owner_id": owner_id,
                "item_id": item_id,
                "type_id": row["type_id"],
                "quantity": row["quantity"],
                "location_id": row["location_id"],
                "location_flag": row.get("location_flag", ""),
                "location_type": row["location_type"],
                "parent_location_id": _parent_location_id(row, locations),
                "is_blueprint_copy": row.get("is_blueprint_copy", False),
                "is_singleton": row.get("is_singleton", False),
            }
        )
    return assets


def _parent_location_id(
    item: dict[str, Any], locations: dict[int, tuple[int, str]]
) -> int:
    """Walk item → container → … until a station/structure/system. ESI
    reports contents of ships/containers against the container's item_id;
    the denormalized parent keeps grouping and pagination indexed."""
    location_id = item["location_id"]
    location_type = item["location_type"]
    seen: set[int] = set()
    depth = 0
    while location_type == "item" and depth < MAX_CHAIN_DEPTH and location_id not in seen:
        seen.add(location_id)
        parent = locations.get(location_id)
        if parent is None:
            break  # container not in the snapshot; keep the raw location
        location_id, location_type = parent
        depth += 1
    return location_id


async def _resolve_universe(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    character: Character,
    rows: list[dict[str, Any]],
    assets: list[dict[str, Any]],
) -> None:
    """Resolve types and locations referenced by the fresh snapshot. The
    resolver never raises; failures degrade names to placeholders that the
    next sync pass retries."""
    type_ids = {row["type_id"] for row in rows}
    item_ids = {row["item_id"] for row in rows}
    # Top-level locations: rows that sit directly in one (containers point
    # at their parent, so every parent is covered).
    wanted = {
        (row["location_id"], row["location_type"])
        for row in rows
        if row["location_type"] != "item"
    }
    # Dangling item locations: ESI reports some structure-hangar contents
    # (and personal items in corporation offices) against ids that are
    # never asset rows in the owner's snapshot — no hop exists. They
    # resolve like any untyped location id (stations/structures answer,
    # docking access permitting; an id that resolves nowhere parks as
    # restricted instead of burning the error budget every pass).
    dangling = {
        row["location_id"]
        for row in rows
        if row["location_type"] == "item" and row["location_id"] not in item_ids
    }
    # Office contents (and the marker) hang off container ids reported as
    # "item" that are really the office's structure — resolving them names
    # the office panels and places them in their system (needs a character
    # with the structures scope and docking access; otherwise parks).
    wanted |= {
        (row["parent_location_id"], "structure")
        for row in assets
        if row["owner_type"] == OWNER_CORPORATION and row["location_flag"] in OFFICE_FLAGS
    }
    if not type_ids and not wanted and not dangling:
        return
    all_characters = (
        (await db.execute(select(Character).order_by(Character.name))).scalars().all()
    )
    await resolver.ensure_types(type_ids)
    # Groups/categories power the asset type filter. Collected from the
    # stored types (including previously-synced ones), so a filter shipped
    # after types were already resolved backfills on the next sync pass.
    if type_ids:
        group_ids = {
            group_id
            for group_id in (
                await db.execute(
                    select(UniverseType.group_id).where(
                        UniverseType.type_id.in_(type_ids)
                    )
                )
            ).scalars()
            if group_id is not None
        }
        await resolver.ensure_groups(group_ids)
    infos = await resolver.resolve_locations(wanted, characters=all_characters)
    # Dangling ids classify and resolve like any untyped location id
    # (see resolve_location_ids) — this is what names structure-hangar
    # contents on the assets AND blueprints pages.
    if dangling:
        infos.update(
            await resolver.resolve_location_ids(dangling, characters=all_characters)
        )
    system_ids = {info.system_id for info in infos.values() if info.system_id}
    await resolver.ensure_systems(system_ids)


async def _sync_asset_names(
    db: AsyncSession,
    esi: ESIClient,
    holder: Character,
    *,
    owner_type: str,
    owner_id: int,
) -> None:
    """Best-effort custom-name pass after the asset snapshot replace
    (never inside it: a failed name fetch keeps the previous names —
    the AssetName design). `holder` is the character whose token makes
    the call — the synced character, or the main standing in for the
    corporation. Never raises; every failure degrades to next pass.

    The gotcha this pass is built around (PR #52 investigation): a
    batch containing ANY never-named id 404s wholesale ("Invalid IDs in
    the request"), so candidates are filtered to the container families
    and the batch falls back per item, capped, memoizing what it
    learns."""
    # Prune names the fresh snapshot orphaned (items no longer held can
    # never join anything); runs regardless of the fetch's outcome, since
    # staleness is a fact of the snapshot that already succeeded.
    await db.execute(
        delete(AssetName).where(
            AssetName.owner_type == owner_type,
            AssetName.owner_id == owner_id,
            AssetName.item_id.not_in(
                select(Asset.item_id).where(
                    Asset.owner_type == owner_type,
                    Asset.owner_id == owner_id,
                )
            ),
        )
    )
    await db.commit()

    # Candidates: singleton items of the container families. Unresolved
    # types drop out of the join — the next pass catches them once the
    # resolver lands the type.
    candidates = sorted(
        set(
            (
                await db.execute(
                    select(Asset.item_id)
                    .join(UniverseType, UniverseType.type_id == Asset.type_id)
                    .join(UniverseGroup, UniverseGroup.group_id == UniverseType.group_id)
                    .where(
                        Asset.owner_type == owner_type,
                        Asset.owner_id == owner_id,
                        Asset.is_singleton,
                        UniverseGroup.name.in_(RENAMABLE_GROUPS),
                        Asset.item_id.not_in(_never_named_ids),
                    )
                )
            ).scalars()
        )
    )
    if not candidates:
        return

    path = (
        "/characters/{character_id}/assets/names/"
        if owner_type == OWNER_CHARACTER
        else f"/corporations/{owner_id}/assets/names/"
    )
    names: dict[int, str] = {}
    fallback_budget = MAX_NAME_ITEM_REQUESTS
    capped = False
    try:
        for start in range(0, len(candidates), NAMES_BATCH_SIZE):
            if capped:
                break
            chunk = candidates[start : start + NAMES_BATCH_SIZE]
            try:
                rows = await esi.post(holder, path, json_body=chunk)
                names.update(
                    {row["item_id"]: row["name"] for row in rows if "item_id" in row}
                )
                continue
            except ESIStatusError as exc:
                if exc.status_code != 404:
                    raise  # not the wholesale-unnamed case; keep previous names
            # Wholesale 404: some id in the chunk is never named. Ask
            # per item while the budget lasts; 404s memoize as never
            # named so they stop costing budget on later passes.
            for item_id in chunk:
                if fallback_budget <= 0:
                    capped = True
                    logger.info(
                        "asset name fallback cap hit for %s %s; unresolved "
                        "ids retry next pass",
                        owner_type,
                        owner_id,
                    )
                    break
                fallback_budget -= 1
                try:
                    rows = await esi.post(holder, path, json_body=[item_id])
                    names.update(
                        {row["item_id"]: row["name"] for row in rows if "item_id" in row}
                    )
                except ESIStatusError as exc:
                    if exc.status_code != 404:
                        raise
                    _never_named_ids.add(item_id)
    except (ESIError, ReauthorizationRequired) as exc:
        # Best-effort: keep whatever resolved and every previous name.
        # No rollback — the prune committed before the fetch and the
        # client's telemetry commits its own writes, so the session
        # holds nothing pending (and a rollback would expire the
        # caller's ORM objects).
        logger.info("asset name pass failed for %s %s: %s", owner_type, owner_id, exc)
        return

    for item_id, name in names.items():
        row = await db.get(AssetName, (owner_type, owner_id, item_id))
        if row is None:
            db.add(
                AssetName(
                    owner_type=owner_type,
                    owner_id=owner_id,
                    item_id=item_id,
                    name=name,
                )
            )
        else:
            row.name = name
    await db.commit()


async def _record_sync(
    db: AsyncSession,
    owner_type: str,
    owner_id: int,
    status: str,
    detail: str | None = None,
    *,
    kind: str,
    duration_ms: int | None = None,
    item_count: int = 0,
) -> None:
    """Upsert the owner's asset_syncs row (the assets page's read) and
    append the run to the sync_runs history with its kind (M15's one
    dataset — the asset kinds join the data kinds there)."""
    sync = await db.get(AssetSync, (owner_type, owner_id))
    if sync is None:
        sync = AssetSync(owner_type=owner_type, owner_id=owner_id)
        db.add(sync)
    sync.status = status
    sync.detail = detail
    sync.synced_at = utc_now()
    await db.commit()
    await record_sync_run(
        db,
        kind=kind,
        owner_type=owner_type,
        owner_id=owner_id,
        status=status,
        duration_ms=duration_ms,
        item_count=item_count,
        detail=detail,
    )


async def sync_corporation(
    db: AsyncSession,
    esi: ESIClient,
    *,
    resolver: UniverseResolver,
    kinds: Sequence[str] | None = None,
) -> list[SyncOutcome] | None:
    """Sync the main character's corporation data: assets, blueprints,
    industry jobs, and the wallets/journal pair. None when no main is
    selected (nothing to target). The role gate runs once; each kind
    records its own outcome, so a missing kind-specific scope fails only
    that kind. `kinds` narrows the pass to a subset of CORP_KINDS (the
    plan detail's Refresh runs the assets kind alone — the material
    measurement's only input); None means every kind."""
    async with _sync_lock:
        return await _sync_corporation_locked(db, esi, resolver, kinds=kinds)


async def _sync_corporation_locked(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    kinds: Sequence[str] | None = None,
) -> list[SyncOutcome] | None:
    main = (
        await db.execute(select(Character).where(Character.is_main))
    ).scalar_one_or_none()
    if main is None:
        return None

    # The main's sync-time snapshot (#226's sweep): the corp kinds'
    # role-gates and division enrichment read main's facts mid-flow,
    # after prior fetches' lock-rollback potential; the ORM row stays
    # with the client's token machinery and the membership write-back.
    main_cs = CharacterSync.from_character(main)

    corp_id = main_cs.corporation_id
    if corp_id is None:
        # Roster renders and the corp overview persist membership; resolve
        # here too so the background tick converges without a page visit.
        try:
            corp_id = (await esi.get_public(f"/characters/{main_cs.character_id}/")).get(
                "corporation_id"
            )
        except ESIError:
            corp_id = None
        if corp_id is None:
            return None  # nothing to key a sync row against; retry next pass
        main.corporation_id = corp_id
        await db.commit()
    label = f"corporation {corp_id}"
    selected = [kind for kind in CORP_KINDS if kinds is None or kind in kinds]

    # Role gate first: the main's tokens stand in for the corporation.
    gate_start = monotonic_start()
    access = await check_corp_access(esi, main)
    if access.status != "ok":
        if access.status == "insufficient":
            status, detail = "no-roles", "Main holds no Director/CEO role"
        else:
            status, detail = access.status, f"Role gate: {access.status}"
        duration_ms = elapsed_ms(gate_start)
        for kind in selected:
            if kind == KIND_CORP_ASSETS:
                await _record_sync(
                    db,
                    OWNER_CORPORATION,
                    corp_id,
                    status,
                    detail,
                    kind=kind,
                    duration_ms=duration_ms,
                )
            else:
                await _record_data_sync(
                    db,
                    kind,
                    OWNER_CORPORATION,
                    corp_id,
                    status,
                    detail,
                    duration_ms=duration_ms,
                )
        return [SyncOutcome(corp_id, label, status, detail=detail)]

    runners = {
        KIND_CORP_ASSETS: lambda: _sync_corp_assets(
            db, esi, resolver, main, main_cs, corp_id, label
        ),
        KIND_CORP_BLUEPRINTS: lambda: _sync_corp_blueprints(
            db, esi, resolver, main, main_cs, corp_id, label
        ),
        KIND_CORP_JOBS: lambda: _sync_corp_jobs(
            db, esi, main, main_cs, corp_id, label
        ),
        KIND_CORP_WALLETS: lambda: _sync_corp_wallets(
            db, esi, main, main_cs, corp_id, label
        ),
        KIND_CORP_WALLET_JOURNAL: lambda: _sync_corp_wallet_journal(
            db, esi, main, main_cs, corp_id, label
        ),
        KIND_CORP_WALLET_TRANSACTIONS: lambda: _sync_corp_wallet_transactions(
            db, esi, main, main_cs, corp_id, label
        ),
        KIND_CORP_MARKET_ORDERS: lambda: _sync_corp_market_orders(
            db, esi, resolver, main, main_cs, corp_id, label
        ),
    }
    return [await runners[kind]() for kind in selected]


async def _sync_corp_assets(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    main: Character,
    main_cs: CharacterSync,
    corp_id: int,
    label: str,
) -> SyncOutcome:
    """Corporation asset snapshot (role gate already passed)."""
    if not has_corp_assets_scope(main_cs):
        detail = f"Main grant lacks {CORP_ASSETS_SCOPE}"
        await _record_sync(
            db,
            OWNER_CORPORATION,
            corp_id,
            "no-scope",
            detail,
            kind=KIND_CORP_ASSETS,
            duration_ms=elapsed_ms(monotonic_start()),
        )
        return SyncOutcome(corp_id, label, "no-scope", detail=detail)

    start = monotonic_start()
    try:
        rows = await esi.get_paginated(main, f"/corporations/{corp_id}/assets/")
    except ReauthorizationRequired:
        await _record_sync(
            db,
            OWNER_CORPORATION,
            corp_id,
            "reauth",
            kind=KIND_CORP_ASSETS,
            duration_ms=elapsed_ms(start),
        )
        return SyncOutcome(corp_id, label, "reauth")
    except ESIError as exc:
        await _record_sync(
            db,
            OWNER_CORPORATION,
            corp_id,
            "error",
            str(exc),
            kind=KIND_CORP_ASSETS,
            duration_ms=elapsed_ms(start),
        )
        return SyncOutcome(corp_id, label, "error", detail=str(exc))

    assets = _build_assets(OWNER_CORPORATION, corp_id, rows)
    # Snapshot replace: strictly after all page fetches (see module docstring).
    await db.execute(
        delete(Asset).where(
            Asset.owner_type == OWNER_CORPORATION, Asset.owner_id == corp_id
        )
    )
    if assets:
        await db.execute(insert(Asset), assets)
    await _record_sync(
        db,
        OWNER_CORPORATION,
        corp_id,
        "ok",
        kind=KIND_CORP_ASSETS,
        duration_ms=elapsed_ms(start),
        item_count=len(rows),
    )

    # Universe resolution is best-effort and outside the snapshot write.
    await _resolve_universe(db, esi, resolver, main, rows, assets)
    # Container custom names ride the corp snapshot with the main's
    # token, same best-effort contract.
    await _sync_asset_names(
        db,
        esi,
        main,
        owner_type=OWNER_CORPORATION,
        owner_id=corp_id,
    )
    # Hangar division names ride the corp snapshot too (issue #225): the
    # assets' location_flags name divisions, and the names should land
    # with the rows that need them — same best-effort contract.
    await _refresh_division_names(db, esi, main, main_cs, corp_id)

    return SyncOutcome(corp_id, label, "synced", item_count=len(rows))


async def _sync_corp_blueprints(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    main: Character,
    main_cs: CharacterSync,
    corp_id: int,
    label: str,
) -> SyncOutcome:
    """Corporation blueprint snapshot (role gate already passed)."""
    fetched: list[dict[str, Any]] = []

    async def replace() -> int:
        rows = await esi.get_paginated(main, f"/corporations/{corp_id}/blueprints/")
        fetched.extend(rows)
        values = _blueprint_values(OWNER_CORPORATION, corp_id, rows)
        await db.execute(
            delete(Blueprint).where(
                Blueprint.owner_type == OWNER_CORPORATION,
                Blueprint.owner_id == corp_id,
            )
        )
        if values:
            await db.execute(insert(Blueprint), values)
        return len(rows)

    outcome = await _sync_data_kind(
        db,
        kind=KIND_CORP_BLUEPRINTS,
        holder=main_cs,
        owner_type=OWNER_CORPORATION,
        owner_id=corp_id,
        owner_name=label,
        scope=CORP_BLUEPRINTS_SCOPE,
        replace=replace,
    )
    if outcome.status == "synced":
        # Locations the corp snapshot can't hop, same as the character
        # kind (see _resolve_blueprint_locations).
        await _resolve_blueprint_locations(
            db,
            resolver,
            owner_type=OWNER_CORPORATION,
            owner_id=corp_id,
            rows=fetched,
        )
    return outcome


async def _sync_corp_jobs(
    db: AsyncSession,
    esi: ESIClient,
    main: Character,
    main_cs: CharacterSync,
    corp_id: int,
    label: str,
) -> SyncOutcome:
    """Corporation industry job snapshot, completed jobs included — the
    planner will correlate history, not just live slots (role gate
    already passed)."""

    async def replace() -> int:
        rows = await esi.get_paginated(
            main,
            f"/corporations/{corp_id}/industry/jobs/",
            params={"include_completed": "true"},
        )
        values = _job_values(OWNER_CORPORATION, corp_id, rows)
        await db.execute(
            delete(IndustryJob).where(
                IndustryJob.owner_type == OWNER_CORPORATION,
                IndustryJob.owner_id == corp_id,
            )
        )
        if values:
            await db.execute(insert(IndustryJob), values)
        return len(rows)

    return await _sync_data_kind(
        db,
        kind=KIND_CORP_JOBS,
        holder=main_cs,
        owner_type=OWNER_CORPORATION,
        owner_id=corp_id,
        owner_name=label,
        scope=CORP_JOBS_SCOPE,
        replace=replace,
    )


def _wallet_balance_values(
    owner_type: str, owner_id: int, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """ESI wallet rows ({division, balance} — keyed by division NUMBER
    only; names are separate enrichment) to owner-keyed table values."""
    return [
        {
            "owner_type": owner_type,
            "owner_id": owner_id,
            "division": row["division"],
            "balance": row.get("balance", 0.0),
        }
        for row in rows
    ]


def _journal_values(
    owner_type: str, owner_id: int, division: int, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """ESI journal rows to owner-keyed table values. Rows without an id
    or a parseable date are skipped (a malformed row never poisons the
    append-only table). `ref_type` accepts both ESI spellings."""
    values = []
    for row in rows:
        entry_id = row.get("id")
        date = _parse_esi_datetime(row.get("date"))
        if entry_id is None or date is None:
            continue
        values.append(
            {
                "owner_type": owner_type,
                "owner_id": owner_id,
                "division": division,
                "entry_id": entry_id,
                "date": date,
                "ref_type": row.get("ref_type") or row.get("type") or "",
                "description": row.get("description") or "",
                "reason": row.get("reason"),
                "amount": row.get("amount", 0.0),
                "balance": row.get("balance", 0.0),
                "context_id": row.get("context_id"),
                "first_party_id": row.get("first_party_id"),
                "second_party_id": row.get("second_party_id"),
            }
        )
    return values


async def _sync_corp_wallets(
    db: AsyncSession,
    esi: ESIClient,
    main: Character,
    main_cs: CharacterSync,
    corp_id: int,
    label: str,
) -> SyncOutcome:
    """Corporation wallet balances snapshot (role gate already passed).
    Also seeds a wallet_divisions config row per division seen, so the
    reconciliation surface has rows to toggle; division NAMES are
    best-effort enrichment after a successful sync (they need the
    divisions scope — without it the surfaces render fallback labels)."""

    async def replace() -> int:
        rows = await esi.get(main, f"/corporations/{corp_id}/wallets/")
        values = _wallet_balance_values(OWNER_CORPORATION, corp_id, rows)
        await db.execute(
            delete(WalletBalance).where(
                WalletBalance.owner_type == OWNER_CORPORATION,
                WalletBalance.owner_id == corp_id,
            )
        )
        if values:
            await db.execute(insert(WalletBalance), values)
            # Config rows seed insert-if-absent: names, reconcile flags
            # and baselines are owner decisions and survive the snapshot.
            await db.execute(
                sqlite_insert(WalletDivision)
                .on_conflict_do_nothing()
                .values(
                    [
                        {
                            "owner_type": OWNER_CORPORATION,
                            "owner_id": corp_id,
                            "division": value["division"],
                            "reconcile": False,
                        }
                        for value in values
                    ]
                )
            )
        return len(rows)

    outcome = await _sync_data_kind(
        db,
        kind=KIND_CORP_WALLETS,
        holder=main_cs,
        owner_type=OWNER_CORPORATION,
        owner_id=corp_id,
        owner_name=label,
        scope=CORP_WALLETS_SCOPE,
        replace=replace,
    )
    if outcome.status == "synced":
        await _refresh_division_names(db, esi, main, main_cs, corp_id)
    return outcome


async def _refresh_division_names(
    db: AsyncSession,
    esi: ESIClient,
    main: Character,
    main_cs: CharacterSync,
    corp_id: int,
) -> None:
    """Best-effort division-name enrichment, both halves of the
    corporations/divisions payload: the wallet names (M16's config
    surface) and the hangar names (issue #225's location-path
    vocabulary). Needs the divisions scope on the main's grant
    (portal-registered 2026-12-06; older grants lack it). Silent no-op
    without the scope, silent failure on ESI errors — the balances,
    journal, and assets are complete without names."""
    if CORP_DIVISIONS_SCOPE not in main_cs.scopes.split():
        return
    try:
        payload = await esi.get(main, f"/corporations/{corp_id}/divisions/")
    except ESIError:
        return
    for row in payload.get("wallet", []):
        await db.execute(
            sqlite_insert(WalletDivision)
            .values(
                {
                    "owner_type": OWNER_CORPORATION,
                    "owner_id": corp_id,
                    "division": row["division"],
                    "name": row.get("name"),
                    "reconcile": False,
                }
            )
            .on_conflict_do_update(
                index_elements=[
                    "owner_type",
                    "owner_id",
                    "division",
                ],
                set_={"name": row.get("name")},
            )
        )
    for row in payload.get("hangar", []):
        await db.execute(
            sqlite_insert(HangarDivision)
            .values(
                {
                    "owner_type": OWNER_CORPORATION,
                    "owner_id": corp_id,
                    "division": row["division"],
                    "name": row.get("name"),
                }
            )
            .on_conflict_do_update(
                index_elements=[
                    "owner_type",
                    "owner_id",
                    "division",
                ],
                set_={"name": row.get("name")},
            )
        )
    await db.commit()


async def _sync_corp_wallet_journal(
    db: AsyncSession,
    esi: ESIClient,
    main: Character,
    main_cs: CharacterSync,
    corp_id: int,
    label: str,
) -> SyncOutcome:
    """Corporation wallet journal, append-only and incremental by entry
    id (role gate already passed). Journals are unbounded and newest-
    first, so the walk streams pages (iter_paginated) and breaks on the
    caller's conditions instead of fetching everything:

    - backfilling (first sync per division): stop at the retention
      cutoff (every entry on the page older than WALLET_BACKFILL_DAYS)
      or ESI's natural end — both mark the backfill complete — or the
      page cap, which stores the deepest page and resumes there next
      pass (new entries land at the top and only shift older entries
      deeper, so resuming at the marker never skips anything);
    - incremental (backfill complete): stop at the first fully-known
      page (deeper pages are known too — entries only shift down as new
      ones land).

    Append-only inserts are idempotent, so per-page insert-then-fetch-
    next is safe despite ETagCache.store() committing the shared session
    mid-walk — a deliberate exception to the module's snapshot-replace-
    last rule (a mid-walk failure leaves a prefix the next pass
    completes)."""

    async def replace() -> int:
        now = utc_now()
        appended = 0
        divisions = (
            await db.execute(
                select(WalletBalance.division).where(
                    WalletBalance.owner_type == OWNER_CORPORATION,
                    WalletBalance.owner_id == corp_id,
                )
            )
        ).scalars().all()
        for division in sorted(divisions):
            marker = await db.get(
                WalletJournalSync, (OWNER_CORPORATION, corp_id, division)
            )
            if marker is None:
                marker = WalletJournalSync(
                    owner_type=OWNER_CORPORATION,
                    owner_id=corp_id,
                    division=division,
                    backfill_complete=False,
                    backfill_page=0,
                    synced_at=now,
                )
                db.add(marker)
            backfilling = not marker.backfill_complete
            cutoff = now - timedelta(days=WALLET_BACKFILL_DAYS) if backfilling else None
            start_page = marker.backfill_page + 1 if backfilling else 1
            complete = not backfilling
            page_count = 0
            async for page in esi.iter_paginated(
                main,
                f"/corporations/{corp_id}/wallets/{division}/journal/",
                start_page=start_page,
            ):
                page_count += 1
                values = _journal_values(OWNER_CORPORATION, corp_id, division, page)
                if values:
                    result = await db.execute(
                        sqlite_insert(WalletJournal)
                        .on_conflict_do_nothing()
                        .values(values)
                    )
                    appended += result.rowcount or 0
                    if cutoff is not None and all(
                        value["date"] <= cutoff for value in values
                    ):
                        # Reached the retention cutoff — the backfill is
                        # done; deeper pages are older still.
                        complete = True
                        break
                    if not backfilling and (result.rowcount or 0) == 0:
                        # A fully-known page: deeper pages are known too.
                        break
                if page_count >= MAX_JOURNAL_PAGES:
                    break
            else:
                # ESI's natural end: walked every page there is.
                complete = True
            if backfilling:
                marker.backfill_complete = complete
                # Resume next pass where this one stopped; reset once
                # complete (incremental walks always start at page 1).
                marker.backfill_page = (
                    marker.backfill_page + page_count if not complete else 0
                )
            marker.synced_at = now
            await db.flush()
        return appended

    outcome = await _sync_data_kind(
        db,
        kind=KIND_CORP_WALLET_JOURNAL,
        holder=main_cs,
        owner_type=OWNER_CORPORATION,
        owner_id=corp_id,
        owner_name=label,
        scope=CORP_WALLETS_SCOPE,
        replace=replace,
    )
    if outcome.status == "synced":
        # Party names are enrichment, never worth an error status.
        await _resolve_journal_parties(db, esi, corp_id)
    return outcome


def _transaction_values(
    owner_type: str, owner_id: int, division: int, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """ESI wallet-transaction rows to owner-keyed table values — the
    market record the journal lacks (owner direction 2026-12-14). Rows
    without a transaction id or a parseable date are skipped; the price
    key accepts both ESI spellings (`unit_price`, older `price`)."""
    values = []
    for row in rows:
        transaction_id = row.get("transaction_id")
        date = _parse_esi_datetime(row.get("date"))
        if transaction_id is None or date is None:
            continue
        values.append(
            {
                "owner_type": owner_type,
                "owner_id": owner_id,
                "division": division,
                "transaction_id": transaction_id,
                "journal_ref_id": row.get("journal_ref_id"),
                "type_id": row.get("type_id") or 0,
                "is_buy": bool(row.get("is_buy")),
                "quantity": row.get("quantity") or 0,
                "unit_price": row.get("unit_price") or row.get("price") or 0.0,
                "client_id": row.get("client_id"),
                "date": date,
                "location_id": row.get("location_id"),
            }
        )
    return values


async def _sync_corp_wallet_transactions(
    db: AsyncSession,
    esi: ESIClient,
    main: Character,
    main_cs: CharacterSync,
    corp_id: int,
    label: str,
) -> SyncOutcome:
    """The transactions mirror of the journal family (owner direction
    2026-12-14): per-division paginated walk of
    /corporations/{id}/wallets/{division}/transactions/, append-only
    inserts on the game-global transaction id. No backfill marker —
    the walk always starts at page 1 and stops at the first fully-known
    page (transactions only append newest-first, so a known page means
    the deeper ones are known too), the page cap, or ESI's natural end.
    The journal_ref_id column is the exact join back to wallet_journal;
    #318's recommended-tag matching rides it."""

    async def replace() -> int:
        appended = 0
        divisions = (
            await db.execute(
                select(WalletBalance.division).where(
                    WalletBalance.owner_type == OWNER_CORPORATION,
                    WalletBalance.owner_id == corp_id,
                )
            )
        ).scalars().all()
        for division in sorted(divisions):
            page_count = 0
            async for page in esi.iter_paginated(
                main,
                f"/corporations/{corp_id}/wallets/{division}/transactions/",
            ):
                page_count += 1
                values = _transaction_values(
                    OWNER_CORPORATION, corp_id, division, page
                )
                if values:
                    result = await db.execute(
                        sqlite_insert(WalletTransaction)
                        .on_conflict_do_nothing()
                        .values(values)
                    )
                    appended += result.rowcount or 0
                    if (result.rowcount or 0) == 0:
                        # A fully-known page: deeper pages are known too.
                        break
                if page_count >= MAX_JOURNAL_PAGES:
                    break
        return appended

    return await _sync_data_kind(
        db,
        kind=KIND_CORP_WALLET_TRANSACTIONS,
        holder=main_cs,
        owner_type=OWNER_CORPORATION,
        owner_id=corp_id,
        owner_name=label,
        scope=CORP_WALLETS_SCOPE,
        replace=replace,
    )


def _corp_order_values(
    owner_type: str, owner_id: int, rows: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """ESI corp-order rows to owner-keyed table values (#365's listed
    half). SELL rows omit `is_buy_order`, `escrow`, and `min_volume`
    entirely (live-verified 2026-12-15: the buy-only fields drop out
    server-side), so a missing `is_buy_order` key IS the sell answer
    and the buy-only columns read NULL. Rows without an order id or a
    parseable issued date are skipped (a malformed row never poisons
    the snapshot)."""
    values = []
    for row in rows:
        order_id = row.get("order_id")
        issued = _parse_esi_datetime(row.get("issued"))
        if order_id is None or issued is None:
            continue
        values.append(
            {
                "owner_type": owner_type,
                "owner_id": owner_id,
                "order_id": order_id,
                "region_id": row.get("region_id") or 0,
                "type_id": row.get("type_id") or 0,
                "location_id": row.get("location_id") or 0,
                "is_buy_order": bool(row.get("is_buy_order", False)),
                "price": row.get("price") or 0.0,
                "volume_remain": row.get("volume_remain") or 0,
                "volume_total": row.get("volume_total") or 0,
                "min_volume": row.get("min_volume"),
                "escrow": row.get("escrow"),
                "range": row.get("range") or "",
                "issued": issued,
                "duration": row.get("duration") or 0,
                "issued_by": row.get("issued_by"),
                "wallet_division": row.get("wallet_division"),
            }
        )
    return values


async def _sync_corp_market_orders(
    db: AsyncSession,
    esi: ESIClient,
    resolver: UniverseResolver,
    main: Character,
    main_cs: CharacterSync,
    corp_id: int,
    label: str,
) -> SyncOutcome:
    """The corporation's own live market orders (#365's listed half,
    role gate already passed): the corp-scoped twin of the public book
    — ownership attribution the public orders family can't give.
    Snapshot-replaced per sync; the route returns only OPEN orders, so
    expired and cancelled orders drop out (the SOLD half's history
    lives in wallet_transactions — a future orders-history route can
    extend the record if a surface ever needs cancelled listings)."""
    fetched: list[dict[str, Any]] = []

    async def replace() -> int:
        rows = await esi.get_paginated(main, f"/corporations/{corp_id}/orders/")
        fetched.extend(rows)
        values = _corp_order_values(OWNER_CORPORATION, corp_id, rows)
        await db.execute(
            delete(CorpMarketOrder).where(
                CorpMarketOrder.owner_type == OWNER_CORPORATION,
                CorpMarketOrder.owner_id == corp_id,
            )
        )
        if values:
            await db.execute(insert(CorpMarketOrder), values)
        return len(rows)

    outcome = await _sync_data_kind(
        db,
        kind=KIND_CORP_MARKET_ORDERS,
        holder=main_cs,
        owner_type=OWNER_CORPORATION,
        owner_id=corp_id,
        owner_name=label,
        scope=CORP_MARKET_ORDERS_SCOPE,
        replace=replace,
    )
    if outcome.status == "synced":
        # Order type names and station/structure names for the surfaces,
        # best-effort and outside the outcome (a failing name lookup
        # must not lose a good snapshot; the resolver never raises).
        await resolver.ensure_types({row.get("type_id") for row in fetched} - {None})
        await resolver.resolve_location_ids(
            {row.get("location_id") for row in fetched} - {None},
            characters=(
                (
                    await db.execute(select(Character).order_by(Character.name))
                )
                .scalars()
                .all()
            ),
        )
    return outcome


async def _resolve_journal_parties(
    db: AsyncSession, esi: ESIClient, corp_id: int
) -> None:
    """Best-effort party-name resolution for the journal's first/second
    party ids: one batched POST /universe/names/ per pass over ids not
    yet named, upserting corporation results into universe_corporations
    (the render-side join target). Rostered characters join through the
    characters table at render; ids the batch can't name degrade to
    #<id>. Bounded by WALLET_NAMES_BATCH so one pass never spends the
    error budget on names."""
    party_ids = set(
        (
            await db.execute(
                select(WalletJournal.first_party_id).where(
                    WalletJournal.owner_type == OWNER_CORPORATION,
                    WalletJournal.owner_id == corp_id,
                    WalletJournal.first_party_id.is_not(None),
                )
            )
        ).scalars()
    )
    party_ids.update(
        (
            await db.execute(
                select(WalletJournal.second_party_id).where(
                    WalletJournal.owner_type == OWNER_CORPORATION,
                    WalletJournal.owner_id == corp_id,
                    WalletJournal.second_party_id.is_not(None),
                )
            )
        ).scalars()
    )
    known = set(
        (
            await db.execute(select(UniverseCorporation.corporation_id))
        ).scalars()
    )
    known.update(
        (await db.execute(select(Character.character_id))).scalars()
    )
    unresolved = sorted(party_ids - known)[:WALLET_NAMES_BATCH]
    if not unresolved:
        return
    try:
        names = await esi.post_public("/universe/names/", json_body=unresolved)
    except ESIError:
        return
    for row in names:
        if row.get("category") == "corporation":
            await db.execute(
                sqlite_insert(UniverseCorporation)
                .values(
                    corporation_id=row["id"],
                    name=row.get("name", ""),
                )
                .on_conflict_do_update(
                    index_elements=["corporation_id"],
                    set_={"name": row.get("name", "")},
                )
            )
    await db.commit()


def _parse_esi_datetime(value: str | None):
    """ISO-8601 (ESI sends UTC with a Z suffix) to naive UTC, or None."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


async def _record_data_sync(
    db: AsyncSession,
    kind: str,
    owner_type: str,
    owner_id: int,
    status: str,
    detail: str | None = None,
    *,
    duration_ms: int | None = None,
    item_count: int | None = None,
) -> None:
    sync = await db.get(DataSync, (kind, owner_type, owner_id))
    if sync is None:
        sync = DataSync(kind=kind, owner_type=owner_type, owner_id=owner_id)
        db.add(sync)
    sync.status = status
    sync.detail = detail
    sync.synced_at = utc_now()
    await db.commit()
    await record_sync_run(
        db,
        kind=kind,
        owner_type=owner_type,
        owner_id=owner_id,
        status=status,
        duration_ms=duration_ms,
        item_count=item_count,
        detail=detail,
    )


async def sync_tick(
    session_factory: async_sessionmaker[AsyncSession],
    http: Any,
    settings: Settings,
) -> None:
    """One background sync pass with its own session (the pass's read
    transaction still rides the per-kind ESI fetches — bounded pins,
    the #226 hunt's residual — so the tick tail runs the
    wal_checkpoint net alongside the world tick's). Never raises: the
    loop must survive ESI outages. Skips entirely in read-only
    maintenance mode (the marker file) — the database is being held
    for administrative work; pages keep rendering from the synced
    tables — and while the schema gate is pending (issue #192: the
    database lags the code, so every write risks the no-such-column
    cascade)."""
    if maintenance_mode() or await schema_pending(session_factory):
        return
    try:
        async with session_factory() as db:
            characters = (
                (await db.execute(select(Character).order_by(Character.name)))
                .scalars()
                .all()
            )
            if not characters:
                return
            esi = ESIClient(http, settings, db)
            resolver = UniverseResolver(db, esi, settings=settings)
            outcomes = await sync_all_characters(db, esi, characters, resolver=resolver)
            # The corporation sync shares the resolver and the tick's
            # never-raise contract; the gate inside records failures.
            corp_outcomes = await sync_corporation(db, esi, resolver=resolver)
            if corp_outcomes is not None:
                outcomes.extend(corp_outcomes)
            for outcome in outcomes:
                if outcome.status == "error":
                    logger.warning(
                        "asset sync failed for %s: %s", outcome.name, outcome.detail
                    )
    except Exception:
        logger.exception("asset sync tick failed")
    # The tick-tail WAL net (#226): the pass is the other heavyweight
    # writer, and its session closes here — the checkpoint runs with
    # every tick connection released.
    await checkpoint_wal(session_factory)


async def asset_sync_loop(
    session_factory: async_sessionmaker[AsyncSession],
    http: Any,
    settings: Settings,
) -> None:
    """Tick once shortly after startup (a restarted server converges
    without waiting out the interval), then every interval."""
    interval = settings.assets_sync_interval_minutes * 60
    while True:
        await sync_tick(session_factory, http, settings)
        await asyncio.sleep(interval)


async def jobs_sync_tick(
    session_factory: async_sessionmaker[AsyncSession],
    http: Any,
    settings: Settings,
) -> None:
    """One jobs-only sync pass (#338): every character's char-jobs
    plus the corp's corp-jobs — the #325 observation clock's fast
    path, decoupled from the heavyweight 30-minute pass. ESI
    edge-caches the jobs routes for ~5 minutes (observed on the dev
    deployment), so this cadence asks exactly as often as the answer
    can change; the ETag layer makes the full pass's overlapping fetch
    a 304. The full pass keeps syncing jobs as belt-and-braces. Same
    never-raise contract, maintenance-mode/schema-gate skips, scope
    gates, and snapshot discipline as the full pass; the lightweight
    write matches the plans tick's posture (no WAL checkpoint — the
    full pass and the world tick carry the net)."""
    if maintenance_mode() or await schema_pending(session_factory):
        return
    try:
        async with session_factory() as db:
            characters = (
                (await db.execute(select(Character).order_by(Character.name)))
                .scalars()
                .all()
            )
            if not characters:
                return
            esi = ESIClient(http, settings, db)
            resolver = UniverseResolver(db, esi, settings=settings)
            outcomes = await sync_all_characters(
                db, esi, characters, resolver=resolver, kinds=(KIND_CHAR_JOBS,)
            )
            # The corporation sync shares the tick's never-raise
            # contract; the gate inside records failures.
            corp_outcomes = await sync_corporation(
                db, esi, resolver=resolver, kinds=(KIND_CORP_JOBS,)
            )
            if corp_outcomes is not None:
                outcomes.extend(corp_outcomes)
            for outcome in outcomes:
                if outcome.status == "error":
                    logger.warning(
                        "jobs sync failed for %s: %s", outcome.name, outcome.detail
                    )
            # The observation drives its consumer (the plan-12 find,
            # 2026-12-26): the correlation pass and the draft
            # activation ride the jobs sync itself — a fresh install
            # claims and activates in seconds, never a full
            # materialization tick later. The materialization (meters,
            # delivery counts, the lifecycle) stays on the refresh
            # tick's own cadence; the sticky activation rule holds.
            # Local imports: the cycle-break convention (the
            # bpo_ladder pattern).
            from ..plans import activate_claimed_drafts, refresh_job_claims
            from ..scheduler import clear_derivations, invalidate_plan_schedule

            await refresh_job_claims(db)
            await db.commit()
            activated = await activate_claimed_drafts(db)
            await db.commit()
            for plan_id in activated:
                invalidate_plan_schedule(plan_id)
            # The claims rewrite feeds the consumed term (the demand
            # walks' netting), and every plan's claims may have moved
            # — the derivation cache dies wholesale; the schedules
            # read none of it, so the generation stands.
            clear_derivations()
    except Exception:
        logger.exception("jobs sync tick failed")


async def jobs_sync_loop(
    session_factory: async_sessionmaker[AsyncSession],
    http: Any,
    settings: Settings,
) -> None:
    """Tick once shortly after startup (a restarted server converges
    without waiting out the interval), then every interval."""
    interval = settings.jobs_sync_interval_minutes * 60
    while True:
        await jobs_sync_tick(session_factory, http, settings)
        await asyncio.sleep(interval)
