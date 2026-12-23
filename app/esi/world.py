"""Public world-state syncs (the M15 framework slice): endpoints with no
character scopes and no role gates — the sync category's definition.

This module carries the band's first two families, the light public
snapshots M4's install-cost math consumes:

- cost indices: /industry/systems/ → cost_indices, one row per system ×
  activity. The activity strings are ESI's own enum ("manufacturing",
  "reaction", …), stored verbatim per the mirror philosophy — mapping to
  the registry's activity keys is a query-layer concern
  (app.industry.cost_index). Pinned from a live response 2026-11-23:
  copying, invention, manufacturing, reaction,
  researching_material_efficiency, researching_time_efficiency; 5,485
  systems; not paginated.
- market prices: /markets/prices/ → market_prices. Either price can be
  absent per type (live 2026-11-23: adjusted present on all 16,234 rows,
  average missing on ~2,000) — consumers degrade, never crash. Not
  paginated.
- FW systems: /fw/systems/ (versionless under the base, #292's
  re-versioned route) → fw_systems, the Faction Warfare
  membership list (the 2026-12-10 job-cost pin: planner.install_cost
  drops a structure's gross 30% while its system sits in the war —
  facilities.fw_system_ids, a derived read, never a curated flag).
  Pinned from a live response 2026-12-10: 160 systems, keyed
  `solar_system_id`, `contested` the enum
  "uncontested"/"contested", owner/occupier the warring faction ids.
  Not paginated. Snapshot-replaced — absence from the list IS the
  fact that a system left the war, so a flip re-reads on the next
  sync with no curation step.

All the band's families have landed (live-verified endpoints,
2026-11-18 → 2026-12-01):

- public contracts: /contracts/public/{region_id}/ → contracts over the
  enabled hub set (app.markets.enabled_regions), then
  /contracts/public/items/{contract_id}/ → contract_items ONCE per
  candidate (contents are immutable once issued). The listing is
  paginated (X-Pages; The Forge is ~35 pages × 1,000 rows) and carries
  NO status field — it returns a region's open contracts only, so
  presence is the outstanding signal and absence prunes. Upserts are
  per-row idempotent (not snapshot-replace): a mid-pass failure leaves
  a consistent partial refresh, and the items-once marker
  (contracts.items_fetched) only flips after the items rows land.
- orders & history — the band's heaviest family (The Forge's order
  book is ~418 pages × 1,000 rows on the 12000/15m market-order rate
  group, so a full sweep is ~7% of one window):
  - orders: /markets/{region_id}/orders/ → market_orders,
    snapshot-replaced per region. Pages stream through
    iter_public_paginated and convert to insert tuples as they land —
    the full book is never held as JSON. No `expires` column: ESI
    sends duration + issued, expiry is their sum (query-layer).
  - history: /markets/{region_id}/history/?type_id= → market_history,
    append-only (insert-if-absent on region × type × date, NEVER
    pruned by sync — windowing is a query-layer concern). Fetched in
    bounded batches over the region's traded types (the orders
    snapshot's set), scheduled by the market_history_syncs markers so
    stopped types can't crowd out active ones.
- structure markets — the band's one character-scoped source:
  /markets/structures/{structure_id}/ per enabled structure hub,
  under a per-structure owner (owner_type "structure", owner_id the
  hub's location_id). Rows land in market_orders with region_id NULL
  (ESI order ids are game-global). Only scope-holding characters are
  tried (main first), each 403 passing to the next holder; a
  structure nobody can access parks as an error and retries at the
  slow STRUCTURE_PARK_RETRY_MINUTES cadence (403s burn the
  error-limit budget, the scope-gate discipline).
- LP store offers (#358's first-party pair): the store corporations
  from the SDE mirror (npcCorporations.lpOfferTables), each store's
  offers from ESI's public loyalty route into lp_offers /
  lp_offer_requirements, snapshot-replaced weekly through the shared
  ETag-cached client (an empty aggregate never replaces the tables).
  The plans side reads the synced tables where M6's curated LP_OFFERS
  pin stood.

Per-family cadence: the tick consults FAMILY_CADENCE_MINUTES against
each kind's data_syncs.synced_at and skips families not yet due —
orders runs deliberately conservative (its cost is payload and the
row rewrite, not rate limits); history rides every tick with its
batches doing the pacing.

Both fetches go through the ETag-cached public client, and the snapshot
replace (delete + insert) is deliberately the LAST write —
ETagCache.store() commits the shared session mid-fetch, so a failure
before the replace leaves the previous snapshot intact (the ordering
rule from esi/assets.py). data_syncs rows key on the "public" owner
(0): status is only ok/error, because no scope or role gate exists to
fail any other way.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, insert, select, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..config import Settings, maintenance_mode
from ..db import checkpoint_wal, utc_now
from ..markets import MARKETS_SCOPE, enabled_regions, enabled_structures
from ..models import (
    Character,
    Contract,
    ContractItem,
    CostIndex,
    DataSync,
    FwSystem,
    LpOffer,
    LpOfferRequirement,
    MarketHistory,
    MarketHistorySync,
    MarketOrder,
    MarketPrice,
)
from ..schema_gate import schema_pending
from .assets import SyncOutcome, _parse_esi_datetime
from .client import (
    ESIClient,
    ESIError,
    ESIStatusError,
    ESIUnparseableBodyError,
    ReauthorizationRequired,
)
from .telemetry import (
    elapsed_ms,
    monotonic_start,
    prune_telemetry,
    record_sync_run,
)

logger = logging.getLogger(__name__)

# data_syncs kinds for the public families (owner_type "public", owner 0).
KIND_COST_INDICES = "cost-indices"
KIND_MARKET_PRICES = "market-prices"
KIND_FW_SYSTEMS = "fw-systems"
KIND_PUBLIC_CONTRACTS = "public-contracts"
KIND_ORDERS = "orders"
KIND_HISTORY = "history"

# The band's one character-scoped source (M15's structure-markets
# family): per-structure data_syncs rows under this owner_type with
# the hub's location_id as the owner — the per-hub last-run/rows shape
# the Market hubs panel reads.
KIND_STRUCTURE_MARKETS = "structure-markets"
OWNER_STRUCTURE = "structure"

# The LP family's source pair (#358): the STORE LIST lives in the SDE
# mirror — npcCorporations.lpOfferTables, non-empty exactly on store
# corporations — and each store's offers pull from ESI's public
# loyalty route (the Loyalty category's one unauthenticated route,
# edge-cached ~5 minutes). First-party end to end: fuzzwork's lpstore
# CSVs retired with this, the app's last non-CCP data dependency.
KIND_LP_OFFERS = "lp-offers"

# The candidate pre-filter before any items call: contract type
# item_exchange plus a tight volume band. A BPC contract is ≈ 0.1 m³
# (live-measured 2026-12-01: a single BPC is 0.01 m³, the recorded
# ten-pack Charon contract 0.1 m³), so the band skips hauling and
# module-bundle contracts while covering every BPC pack shape. No price
# filtering — below-market BPCs are finds, not noise.
CONTRACT_CANDIDATE_MAX_VOLUME = 1.0

# Per-family cadence (minutes between runs), checked by the tick
# against each kind's data_syncs.synced_at. None = every tick. The
# light families and contracts revalidate on ETags (near-free passes).
# Orders sits at 3× the endpoint's 5-minute ESI cache timer (the
# 2026-12-04 retune against the cache-timer findings): a full The
# Forge sweep is ~7% of one 12000/15m window and ESI serves changed
# data at every expiry in a hub, so polling AT the 5-minute timer
# would sustain ~21% of the window plus a full snapshot rewrite every
# pass — 15 minutes keeps the book at most ~20 minutes old for a
# third of that.
ORDERS_CADENCE_MINUTES = 15

# The #309 chunk: rows per replace transaction. Each chunk is one
# committed transaction — delete its stale rows, insert its fresh
# ones — so the write-lock holds stay ~1-2 seconds instead of the
# ~40-second whole-region transaction that stalled page renders
# 3-7× (measured 2026-12-14, the issue's reproduced timeline: the
# stall tracks the open region transaction, not the WAL's idle
# residue). Sized so a ~944k-row book needs only dozens of commits.
ORDERS_REPLACE_CHUNK = 25_000

# The #309 checkpoint discipline: the orders family is the
# heavyweight writer — start it against a clean log (the replace
# runs faster, and the reader's WAL exposure is the pass's own
# growth) and truncate its residue the moment the family ends. The
# tick-tail checkpoint alone left the ~100MB high-water alive
# through the history family's whole run (measured 2026-12-14) —
# the residue never outlives the family now.
HEAVY_BOOK_KINDS = frozenset({KIND_ORDERS})

# The history family's batch shape: every pass fetches at most this
# many due types per region (oldest marker first, never-synced ahead
# of everything), and a type is due again after this long — so the
# full traded set (~17k types in The Forge) cycles roughly daily at
# the hourly tick.
HISTORY_BATCH_TYPES = 750
HISTORY_TYPE_DUE = timedelta(hours=20)

# A structure nobody on the roster can access (or that no longer
# exists) parks as an error and retries at this cadence, not hourly —
# 403/404 responses burn ESI's error-limit budget (the scope-gate
# discipline; 5 tokens per refusal).
STRUCTURE_PARK_RETRY_MINUTES = 360

# A FAILED family run retries at this cadence, never the family's full
# interval — an error parked for a week (the LP family's first live
# mistake, 2026-12-01: a pre-migration failure left the weekly cadence
# gating its retry) starves the family behind one transient error.
FAMILY_ERROR_RETRY_MINUTES = 60

FAMILY_CADENCE_MINUTES: dict[str, int | None] = {
    KIND_COST_INDICES: None,
    KIND_MARKET_PRICES: None,
    KIND_FW_SYSTEMS: None,
    KIND_PUBLIC_CONTRACTS: None,
    KIND_ORDERS: ORDERS_CADENCE_MINUTES,
    # History holds an explicit hourly cadence (the 2026-12-04 retune:
    # at the 5-minute tick, every-tick batching would hammer 304
    # revalidations pointlessly) — the 750-type batch bound plus the
    # 20h type-due keeps the full traded set cycling roughly daily.
    KIND_HISTORY: 60,
    # The LP store catalog changes slowly; the dataset carries ETags,
    # so a weekly revalidation is near-free.
    KIND_LP_OFFERS: 10_080,
}


async def _family_due(db: AsyncSession, kind: str) -> bool:
    """Whether a family's cadence has elapsed since its last recorded
    run (never-run families are due). A FAILED run retries at the short
    FAMILY_ERROR_RETRY_MINUTES cadence instead — errors are usually
    transient and must not park a family for its full interval. The
    admin Sync-now button bypasses this via the tick's force flag."""
    cadence = FAMILY_CADENCE_MINUTES.get(kind)
    if not cadence:
        return True
    sync = await db.get(DataSync, (kind, PUBLIC_OWNER_TYPE, PUBLIC_OWNER_ID))
    if sync is None:
        return True
    if sync.status == "error":
        cadence = FAMILY_ERROR_RETRY_MINUTES
    return utc_now() - sync.synced_at >= timedelta(minutes=cadence)


PUBLIC_OWNER_TYPE = "public"
PUBLIC_OWNER_ID = 0

# Serializes sync passes against the background tick (single-process,
# like esi/assets.py's lock; no manual button exists yet — M15's sync
# panel may add one).
_sync_lock = asyncio.Lock()


async def _record_data_sync(
    db: AsyncSession,
    kind: str,
    status: str,
    detail: str | None = None,
    *,
    duration_ms: int | None = None,
    item_count: int | None = None,
) -> None:
    """Upsert the kind's public data_syncs row (the assets-module
    pattern, keyed on the constant public owner) and append the run to
    the sync_runs history (M15's one dataset). Row counts are not
    recorded on the upsert — the status view reads them live from the
    tables."""
    sync = await db.get(DataSync, (kind, PUBLIC_OWNER_TYPE, PUBLIC_OWNER_ID))
    if sync is None:
        sync = DataSync(kind=kind, owner_type=PUBLIC_OWNER_TYPE, owner_id=PUBLIC_OWNER_ID)
        db.add(sync)
    sync.status = status
    sync.detail = detail
    sync.synced_at = utc_now()
    await db.commit()
    await record_sync_run(
        db,
        kind=kind,
        owner_type=PUBLIC_OWNER_TYPE,
        owner_id=PUBLIC_OWNER_ID,
        status=status,
        duration_ms=duration_ms,
        item_count=item_count,
        detail=detail,
    )


async def _sync_public_kind(
    db: AsyncSession,
    *,
    kind: str,
    fetch: Callable[[], Awaitable[int]],
) -> SyncOutcome:
    """The scaffolding a public family shares: fetch + snapshot replace
    (inside `fetch`, so the replace stays the fetch's last write), the
    data_syncs record, the sync_runs history row with the attempt's
    duration, and the outcome. No scope gate exists to check — a public
    endpoint either answers or errors. Any failure records as the
    family's error (not just ESIError — a payload-shape bug must show
    on Admin > Observability, not only in the log; the first cold sweep
    caught exactly that, 2026-12-01)."""
    label = "public"
    start = monotonic_start()
    try:
        item_count = await fetch()
    except Exception as exc:  # noqa: BLE001 — recorded, never raised
        detail = f"{type(exc).__name__}: {exc}"
        await _record_data_sync(db, kind, "error", detail, duration_ms=elapsed_ms(start))
        return SyncOutcome(PUBLIC_OWNER_ID, label, "error", detail=detail)
    await _record_data_sync(
        db, kind, "ok", duration_ms=elapsed_ms(start), item_count=item_count
    )
    return SyncOutcome(PUBLIC_OWNER_ID, label, "synced", item_count=item_count)


async def sync_cost_indices(db: AsyncSession, esi: ESIClient) -> SyncOutcome:
    """Snapshot /industry/systems/ into cost_indices: every system ×
    activity row, ESI's activity strings verbatim."""

    def rows_from(systems: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {
                "system_id": system["solar_system_id"],
                "activity": entry["activity"],
                "cost_index": float(entry["cost_index"]),
            }
            for system in systems
            for entry in system.get("cost_indices", [])
        ]

    async def fetch() -> int:
        systems = await esi.get_public("/industry/systems/")
        values = rows_from(systems)
        # Snapshot replace: strictly after the fetch (module docstring).
        await db.execute(delete(CostIndex))
        if values:
            await db.execute(insert(CostIndex), values)
        return len(values)

    return await _sync_public_kind(db, kind=KIND_COST_INDICES, fetch=fetch)


async def sync_fw_systems(db: AsyncSession, esi: ESIClient) -> SyncOutcome:
    """Snapshot the Faction Warfare systems into fw_systems: the
    membership list, replaced wholesale — absence IS the fact a system
    left the war (the 2026-12-10 job-cost pin; module docstring).

    #292's resolution (2026-12-13): the FW rework RE-VERSIONED the
    route upstream. The old path (/latest + /v2/fw/systems/ — the
    composite the client builds) 404s; the route serves versionless
    under the base (the owner's diagnostic instinct: "does just
    /fw/systems/ work?"). Same payload, same keys."""

    async def fetch() -> int:
        systems = await esi.get_public("/fw/systems/")
        values = [
            {
                "system_id": row["solar_system_id"],
                "owner_faction_id": row.get("owner_faction_id"),
                "occupier_faction_id": row.get("occupier_faction_id"),
                "contested": row.get("contested"),
                "victory_points": row.get("victory_points"),
                "victory_points_threshold": row.get("victory_points_threshold"),
            }
            for row in systems
        ]
        # Snapshot replace: strictly after the fetch (module docstring).
        await db.execute(delete(FwSystem))
        if values:
            await db.execute(insert(FwSystem), values)
        return len(values)

    return await _sync_public_kind(db, kind=KIND_FW_SYSTEMS, fetch=fetch)


async def sync_market_prices(db: AsyncSession, esi: ESIClient) -> SyncOutcome:
    """Snapshot /markets/prices/ into market_prices: every type's global
    adjusted/average price, either column allowed absent."""

    async def fetch() -> int:
        prices = await esi.get_public("/markets/prices/")
        values = [
            {
                "type_id": row["type_id"],
                "adjusted_price": row.get("adjusted_price"),
                "average_price": row.get("average_price"),
            }
            for row in prices
        ]
        await db.execute(delete(MarketPrice))
        if values:
            await db.execute(insert(MarketPrice), values)
        return len(values)

    return await _sync_public_kind(db, kind=KIND_MARKET_PRICES, fetch=fetch)


def _contract_row(region_id: int, row: dict[str, Any]) -> dict[str, Any]:
    """One listing row as a contracts insert, verbatim (the mirror
    philosophy: interpretation is the query layer's job)."""
    return {
        "contract_id": row["contract_id"],
        "region_id": region_id,
        "type": row["type"],
        "volume": float(row["volume"]),
        "price": float(row["price"]),
        "issuer_id": row["issuer_id"],
        "date_issued": _parse_esi_datetime(row["date_issued"]),
        "date_expired": _parse_esi_datetime(row["date_expired"]),
    }


def _item_row(contract_id: int, line: dict[str, Any]) -> ContractItem:
    """One contents line as a contract_items row, verbatim — the BPC
    facts (runs/ME/TE) and is_blueprint_copy itself arrive only on
    blueprint-copy lines (live-verified 2026-12-01: a non-BPC line
    carries only is_included/item_id/quantity/record_id/type_id), so
    the flag defaults false and the numbers stay null."""
    return ContractItem(
        record_id=line["record_id"],
        contract_id=contract_id,
        type_id=line["type_id"],
        quantity=line["quantity"],
        is_blueprint_copy=line.get("is_blueprint_copy", False),
        is_included=line["is_included"],
        runs=line.get("runs"),
        material_efficiency=line.get("material_efficiency"),
        time_efficiency=line.get("time_efficiency"),
    )


async def _upsert_region_contracts(
    db: AsyncSession, region_id: int, listings: list[dict[str, Any]]
) -> None:
    """One region's listing pass: upsert every row (only the mutable
    cells — an issuer can reprice an outstanding contract), then drop
    the region's contracts that left the listing (finished/expired —
    presence is the outstanding signal; the listing carries no status
    field). Deletes are chunked: a listing sweep is ~35k ids."""
    existing = {
        contract.contract_id: contract
        for contract in (
            await db.execute(select(Contract).where(Contract.region_id == region_id))
        ).scalars()
    }
    seen: set[int] = set()
    pending: list[dict[str, Any]] = []
    for row in listings:
        contract_id = row["contract_id"]
        seen.add(contract_id)
        contract = existing.get(contract_id)
        if contract is not None:
            # Mutable cells only, and only when they moved — unchanged
            # rows stay clean so the steady-state pass writes nothing.
            new_price = float(row["price"])
            new_expired = _parse_esi_datetime(row["date_expired"])
            if contract.price != new_price or contract.date_expired != new_expired:
                contract.price = new_price
                contract.date_expired = new_expired
            continue
        pending.append(_contract_row(region_id, row))
    for start in range(0, len(pending), 1000):
        await db.execute(insert(Contract), pending[start : start + 1000])
    vanished = sorted(set(existing) - seen)
    for start in range(0, len(vanished), 500):
        await db.execute(
            delete(Contract).where(
                Contract.contract_id.in_(vanished[start : start + 500])
            )
        )


async def sync_public_contracts(db: AsyncSession, esi: ESIClient) -> SyncOutcome:
    """The contracts family: per-region listing sync over the enabled
    hub set, items fetched ONCE per candidate into contract_items, and
    absence-based pruning so the tables describe the live market. Cold
    sweeps pay the items calls once (ETag-cached thereafter); later
    passes revalidate the listing and only fetch new candidates."""

    async def fetch() -> int:
        regions = sorted(await enabled_regions(db))
        for region_id in regions:
            listings = await esi.get_public_paginated(f"/contracts/public/{region_id}/")
            await _upsert_region_contracts(db, region_id, listings)

        # Regions that left the enabled set drop entirely (their data
        # would never revalidate); with no enabled hub the table empties.
        # The enabled set is a handful of regions — one statement.
        if regions:
            await db.execute(delete(Contract).where(Contract.region_id.not_in(regions)))
        else:
            await db.execute(delete(Contract))

        # Items-once: candidates are item_exchange contracts inside the
        # volume band that have never been fetched. Contents are
        # immutable once issued, so this list only ever holds new
        # contracts and stragglers from a failed pass. A 404 means the
        # contract vanished mid-sweep — flag it fetched and let the next
        # listing pass prune it, rather than failing the family. An
        # unparseable items body (ESI cache poison on a live contract,
        # 2026-12-22) defers without the flag — retried next pass, and
        # the family keeps moving.
        candidates = (
            (
                await db.execute(
                    select(Contract).where(
                        Contract.type == "item_exchange",
                        Contract.volume <= CONTRACT_CANDIDATE_MAX_VOLUME,
                        Contract.items_fetched.is_(False),
                    )
                )
            )
            .scalars()
            .all()
        )
        for contract in candidates:
            try:
                lines = await esi.get_public(
                    f"/contracts/public/items/{contract.contract_id}/"
                )
            except ESIStatusError as exc:
                if exc.status_code == 404:
                    contract.items_fetched = True
                    continue
                raise
            except ESIUnparseableBodyError:
                # ESI's cache served a zero-length 200 for this one
                # contract (2026-12-22, 239441019: empty body, cache
                # HIT, contract live for two more weeks). One poison
                # candidate must not fail the family — defer it (stay
                # a straggler, retried next pass; heals when ESI's
                # cache window turns) and keep the sweep moving. Not
                # items_fetched=True: the contract is live and its
                # contents immutable-once-issued, so marking would
                # silently lose them.
                logger.warning(
                    "contract %s items body unparseable — deferred to a"
                    " later pass",
                    contract.contract_id,
                )
                continue
            # Delete-then-insert keeps a refetch idempotent (a prior
            # pass may have landed rows without flipping the marker).
            await db.execute(
                delete(ContractItem).where(
                    ContractItem.contract_id == contract.contract_id
                )
            )
            db.add_all(_item_row(contract.contract_id, line) for line in lines)
            contract.items_fetched = True

        # Orphaned contents rows (contract pruned above) drop with
        # their contract — the tables describe the live market.
        await db.execute(
            delete(ContractItem).where(
                ContractItem.contract_id.not_in(select(Contract.contract_id))
            )
        )
        return (await db.execute(select(func.count()).select_from(Contract))).scalar_one()

    return await _sync_public_kind(db, kind=KIND_PUBLIC_CONTRACTS, fetch=fetch)


def _order_row(region_id: int | None, row: dict[str, Any]) -> dict[str, Any]:
    """One order as a market_orders insert, verbatim — region_id and
    system_id None mark a structure-market row (the scoped family's
    rows key on the structure's location_id, and the structures route
    carries no system_id — live-verified 2026-12-01; the structure's
    system is derivable via universe_locations); no `expires`: ESI
    sends duration + issued and expiry is their sum (query-layer
    derivation, the mirror philosophy)."""
    return {
        "order_id": row["order_id"],
        "region_id": region_id,
        "type_id": row["type_id"],
        "system_id": row.get("system_id"),
        "location_id": row["location_id"],
        "is_buy_order": row["is_buy_order"],
        "price": float(row["price"]),
        "volume_remain": row["volume_remain"],
        "volume_total": row["volume_total"],
        "min_volume": row["min_volume"],
        "range": row["range"],
        "issued": _parse_esi_datetime(row["issued"]),
        "duration": row["duration"],
    }


async def _replace_region_book(
    db: AsyncSession, region_id: int, values: list[dict[str, Any]]
) -> int:
    """One region's book, replaced in chunked committed transactions
    (#309's lever, the settled trade of 2026-12-14): every chunk
    flips its orders atomically — delete the stale rows, insert the
    fresh ones, COMMIT — so no write-lock hold outlasts a couple of
    seconds and mid-pass readers always see a dense, current-ish book
    (each chunk's orders flip in place; the transaction never rides
    the next region's fetch, the #328 scoping). The vanish sweep —
    orders that left the book — deletes the same way after the
    chunks. A mid-region failure now leaves a partially-updated book
    (the committed chunks stand, the failing one rolls back whole):
    the previous intact-book rule drops, the accepted trade — the
    15-minute cadence self-heals it. The region-scoped deletes keep
    the structure-market rows out of this family's reach, and the
    insert stays conflict-tolerant (a synced structure inside a
    synced region delivers the same order to both families; first
    writer wins)."""

    fresh_ids = {row["order_id"] for row in values}
    old_ids = set(
        (
            await db.execute(
                select(MarketOrder.order_id).where(
                    MarketOrder.region_id == region_id
                )
            )
        ).scalars()
    )
    vanished = sorted(old_ids - fresh_ids)
    ordered = sorted(values, key=lambda row: row["order_id"])
    for start in range(0, len(ordered), ORDERS_REPLACE_CHUNK):
        chunk = ordered[start : start + ORDERS_REPLACE_CHUNK]
        stale = [row["order_id"] for row in chunk if row["order_id"] in old_ids]
        if stale:
            await db.execute(
                delete(MarketOrder).where(
                    MarketOrder.region_id == region_id,
                    MarketOrder.order_id.in_(stale),
                )
            )
        # Statement batches stay at the proven 1000-row shape (~15k
        # bind parameters — SQLite's variable ceiling is 32,766, and
        # the chunk as one statement blows it: the live 2026-12-15
        # pass failed on exactly that). The TRANSACTION is still one
        # per chunk — the statements inside it are the batch detail.
        for offset in range(0, len(chunk), 1000):
            await db.execute(
                sqlite_insert(MarketOrder)
                .on_conflict_do_nothing()
                .values(chunk[offset : offset + 1000])
            )
        await db.commit()
        # Pacing (lever 4, measured necessary 2026-12-15): the
        # passive checkpoint copies this chunk's frames into the main
        # DB before the next chunk appends — the live WAL stays at
        # one chunk's depth and the post-family TRUNCATE copies only
        # the tail. Without it the chunk commits became an ~80s
        # firehose that outran the autocheckpoint, left a ~400MB log,
        # and the deferred copy owned seven minutes of 2-5s render
        # stalls after the write phase (the after-measurement on the
        # issue).
        await db.execute(text("PRAGMA wal_checkpoint(PASSIVE)"))
    for start in range(0, len(vanished), ORDERS_REPLACE_CHUNK):
        await db.execute(
            delete(MarketOrder).where(
                MarketOrder.region_id == region_id,
                MarketOrder.order_id.in_(
                    vanished[start : start + ORDERS_REPLACE_CHUNK]
                ),
            )
        )
        await db.commit()
    return len(values)


async def sync_market_orders(db: AsyncSession, esi: ESIClient) -> SyncOutcome:
    """The orders family: the regional order book, snapshot-replaced
    per enabled region in chunked committed transactions (the #309
    rework; see _replace_region_book). Pages stream and convert to
    insert tuples as they land (the ~944k-row book is never held as
    JSON); the replace stays strictly after the region's fetch. ESI's
    pagination over a live book is not snapshot-consistent — an order
    can appear on two pages when the list re-sorts mid-walk — so rows
    dedupe by order id, and the insert is conflict-tolerant: ESI order
    ids are game-global, and a synced structure sitting in a synced
    region delivers the same order to both this family and the
    structure-markets family (first writer wins; each family's own
    replace still cleans its rows)."""

    async def fetch() -> int:
        regions = sorted(await enabled_regions(db))
        total = 0
        for region_id in regions:
            by_id: dict[int, dict[str, Any]] = {}
            async for page in esi.iter_public_paginated(f"/markets/{region_id}/orders/"):
                for row in page:
                    converted = _order_row(region_id, row)
                    by_id[converted["order_id"]] = converted
            total += await _replace_region_book(db, region_id, list(by_id.values()))
        # Regions that left the enabled set drop entirely.
        if regions:
            await db.execute(
                delete(MarketOrder).where(MarketOrder.region_id.not_in(regions))
            )
        else:
            await db.execute(delete(MarketOrder))
        return total

    return await _sync_public_kind(db, kind=KIND_ORDERS, fetch=fetch)


async def sync_market_history(db: AsyncSession, esi: ESIClient) -> SyncOutcome:
    """The history family: append-only daily candles, fetched in
    bounded batches over each region's traded types (the orders
    snapshot's set — run after orders in the tick). Rows
    insert-if-absent on (region, type, date) and are never rewritten;
    the marker rows advance on every fetch so a stopped type can't
    crowd out active ones from the batch. A region with no orders
    snapshot yet contributes nothing (ok, zero)."""

    async def fetch() -> int:
        now = utc_now()
        appended = 0
        for region_id in sorted(await enabled_regions(db)):
            traded = set(
                (
                    await db.execute(
                        select(MarketOrder.type_id)
                        .where(MarketOrder.region_id == region_id)
                        .distinct()
                    )
                ).scalars()
            )
            if not traded:
                continue
            markers = dict(
                (
                    await db.execute(
                        select(
                            MarketHistorySync.type_id,
                            MarketHistorySync.synced_at,
                        ).where(MarketHistorySync.region_id == region_id)
                    )
                ).all()
            )
            due = [
                type_id
                for type_id in traded
                if type_id not in markers or now - markers[type_id] >= HISTORY_TYPE_DUE
            ]
            # Never-synced types first, then oldest marker.
            due.sort(key=lambda type_id: markers.get(type_id, datetime.min))
            for type_id in due[:HISTORY_BATCH_TYPES]:
                try:
                    rows = await esi.get_public(
                        f"/markets/{region_id}/history/",
                        params={"type_id": type_id},
                    )
                except ESIStatusError as exc:
                    if exc.status_code not in (400, 404):
                        raise
                    # No history for this type in this region — an
                    # answer, not an outage, in two live flavors
                    # (2026-12-01): unpublished types ("Expired …
                    # Booster" items) 404, and published-but-excluded
                    # types (Alliance Tournament backgrounds, which
                    # carry lingering orders yet 400 "Type not
                    # tradable on market!"). Insert nothing, mark the
                    # type, and keep the batch moving.
                    rows = []
                values = [
                    {
                        "region_id": region_id,
                        "type_id": type_id,
                        "date": date.fromisoformat(row["date"]),
                        "average": row["average"],
                        "highest": row["highest"],
                        "lowest": row["lowest"],
                        "order_count": row["order_count"],
                        "volume": row["volume"],
                    }
                    for row in rows
                ]
                if values:
                    result = await db.execute(
                        sqlite_insert(MarketHistory)
                        .on_conflict_do_nothing()
                        .values(values)
                    )
                    appended += result.rowcount or 0
                marker = await db.get(MarketHistorySync, (region_id, type_id))
                if marker is None:
                    db.add(
                        MarketHistorySync(
                            region_id=region_id, type_id=type_id, synced_at=now
                        )
                    )
                else:
                    marker.synced_at = now
        return appended

    return await _sync_public_kind(db, kind=KIND_HISTORY, fetch=fetch)


async def _record_structure_sync(
    db: AsyncSession,
    location_id: int,
    status: str,
    detail: str | None = None,
    *,
    duration_ms: int | None = None,
    item_count: int | None = None,
) -> None:
    """Upsert one structure's data_syncs row (owner_type "structure",
    owner_id the hub's location_id) and append the sync_runs history —
    the per-structure twin of _record_data_sync."""
    sync = await db.get(DataSync, (KIND_STRUCTURE_MARKETS, OWNER_STRUCTURE, location_id))
    if sync is None:
        sync = DataSync(
            kind=KIND_STRUCTURE_MARKETS,
            owner_type=OWNER_STRUCTURE,
            owner_id=location_id,
        )
        db.add(sync)
    sync.status = status
    sync.detail = detail
    sync.synced_at = utc_now()
    await db.commit()
    await record_sync_run(
        db,
        kind=KIND_STRUCTURE_MARKETS,
        owner_type=OWNER_STRUCTURE,
        owner_id=location_id,
        status=status,
        duration_ms=duration_ms,
        item_count=item_count,
        detail=detail,
    )


async def sync_structure_markets(
    db: AsyncSession, esi: ESIClient, *, force: bool = False
) -> list[SyncOutcome]:
    """The band's one character-scoped source: each enabled structure
    hub's order book via /markets/structures/{id}/, recorded under a
    per-structure owner. Only scope-holding characters are tried (main
    first), each 403 passing to the next holder — a structure nobody
    can access parks as an error and retries at the slow cadence, not
    hourly (403s burn the error-limit budget, the scope-gate
    discipline). Rows land in market_orders with region_id NULL; a
    structure hub that disables or leaves the registry drops entirely
    (the region prune's twin)."""
    hubs = await enabled_structures(db)
    if not hubs:
        # No enabled structure hubs: whatever rows remain drop entirely
        # (the region prune's twin — the delete matches nothing on a
        # Forge-only deployment, and the region index carries it).
        await db.execute(delete(MarketOrder).where(MarketOrder.region_id.is_(None)))
        return []
    # Scope-holding characters, the main first (its grant is the one
    # the app manages most actively), then name order.
    characters = (
        (
            await db.execute(
                select(Character).order_by(Character.is_main.desc(), Character.name)
            )
        )
        .scalars()
        .all()
    )
    holders = [c for c in characters if MARKETS_SCOPE in c.scopes.split()]
    outcomes: list[SyncOutcome] = []
    now = utc_now()

    for location_id, name in hubs:
        sync = await db.get(
            DataSync, (KIND_STRUCTURE_MARKETS, OWNER_STRUCTURE, location_id)
        )
        if (
            not force
            and sync is not None
            and sync.status == "error"
            and now - sync.synced_at < timedelta(minutes=STRUCTURE_PARK_RETRY_MINUTES)
        ):
            continue  # parked (403/404): retry slowly, not hourly

        if not holders:
            detail = f"Grant lacks {MARKETS_SCOPE}"
            await _record_structure_sync(db, location_id, "no-scope", detail)
            outcomes.append(SyncOutcome(location_id, name, "no-scope", detail=detail))
            continue

        start = monotonic_start()
        orders: list[Any] | None = None
        detail: str | None = None
        for holder in holders:
            try:
                orders = await esi.get_paginated(
                    holder, f"/markets/structures/{location_id}/"
                )
                break
            except ReauthorizationRequired:
                continue  # dead refresh token — the next holder
            except ESIStatusError as exc:
                if exc.status_code == 403:
                    continue  # no access via this holder — the next
                detail = str(exc)
                break
        if orders is None:
            if detail is None:
                detail = f"No scope-holding character can access structure {location_id}"
            await _record_structure_sync(
                db, location_id, "error", detail, duration_ms=elapsed_ms(start)
            )
            outcomes.append(SyncOutcome(location_id, name, "error", detail=detail))
            continue

        # Snapshot-replace the structure's rows, strictly after the
        # fetch (the light-family ordering rule). A payload-shape bug
        # here records as THIS structure's error, not a dead tick —
        # the per-structure form of the family-error lesson (the
        # contracts soak's KeyError, PR #116). The same live-book
        # pagination rules as the orders family apply: dedupe by
        # order id (the walk can repeat a row when the list re-sorts),
        # and the insert is conflict-tolerant so an order the enabled
        # region book already wrote (a synced structure inside a
        # synced region — the same game-global order id) skips
        # instead of colliding; this family's replace still cleans
        # its own region-NULL rows by location.
        try:
            by_id: dict[int, dict[str, Any]] = {}
            for row in orders:
                converted = _order_row(None, row)
                by_id[converted["order_id"]] = converted
            values = list(by_id.values())
            await db.execute(
                delete(MarketOrder).where(
                    MarketOrder.region_id.is_(None),
                    MarketOrder.location_id == location_id,
                )
            )
            for start_at in range(0, len(values), 1000):
                await db.execute(
                    sqlite_insert(MarketOrder)
                    .on_conflict_do_nothing()
                    .values(values[start_at : start_at + 1000])
                )
        except Exception as exc:  # noqa: BLE001 — recorded, never raised
            detail = f"{type(exc).__name__}: {exc}"
            await _record_structure_sync(
                db, location_id, "error", detail, duration_ms=elapsed_ms(start)
            )
            outcomes.append(SyncOutcome(location_id, name, "error", detail=detail))
            continue
        await _record_structure_sync(
            db,
            location_id,
            "ok",
            duration_ms=elapsed_ms(start),
            item_count=len(values),
        )
        outcomes.append(SyncOutcome(location_id, name, "synced", item_count=len(values)))

    # Structure hubs that disabled or left the registry drop entirely.
    location_ids = [location_id for location_id, _name in hubs]
    await db.execute(
        delete(MarketOrder).where(
            MarketOrder.region_id.is_(None),
            MarketOrder.location_id.not_in(location_ids),
        )
    )
    return outcomes


async def sync_lp_offers(db: AsyncSession, esi: ESIClient) -> SyncOutcome:
    """The LP family (#358's first-party pair): the store corporations
    from the SDE mirror (npcCorporations.lpOfferTables — 182 stores
    live-verified identical to the retired fuzzwork dataset's), each
    store's offers from ESI's public loyalty route, snapshot-replaced
    wholesale. The offers and their required items land in the same
    two tables the consuming surfaces have always read — the offer_id
    is now the game's real id (the CSVs carried a synthetic row
    counter). An empty aggregate never replaces the tables (a
    truncated pull is a transient failure, not an empty store), and a
    mirror with no store corporations fails loudly naming the
    prerequisite — the SDE import is the family's bootstrap."""

    async def fetch() -> int:
        try:
            mirror_rows = (
                await db.execute(
                    text(
                        "SELECT corporationID, lpOfferTables"
                        " FROM sde_npcCorporations"
                        " ORDER BY corporationID"
                    )
                )
            ).all()
        except OperationalError:
            # The mirror table is absent — the SDE import never ran.
            mirror_rows = []
        store_corps = [
            row[0] for row in mirror_rows if json.loads(row[1] or "[]")
        ]
        if not store_corps:
            raise ESIError(
                "the SDE mirror lists no loyalty-store corporations — "
                "run the SDE import (python -m app.sde import)"
            )
        offer_values: list[dict] = []
        requirement_values: list[dict] = []
        for corporation_id in store_corps:
            offers = await esi.get_public(
                f"/loyalty/stores/{corporation_id}/offers/"
            )
            for offer in offers:
                offer_values.append(
                    {
                        "offer_id": offer["offer_id"],
                        "corporation_id": corporation_id,
                        "type_id": offer["type_id"],
                        "quantity": offer["quantity"],
                        "lp_cost": offer["lp_cost"],
                        "ak_cost": offer["ak_cost"],
                        "isk_cost": offer["isk_cost"],
                    }
                )
                for item in offer.get("required_items") or ():
                    requirement_values.append(
                        {
                            # The store pair keys the join — the offer
                            # id alone is shared across stores.
                            "corporation_id": corporation_id,
                            "offer_id": offer["offer_id"],
                            "type_id": item["type_id"],
                            "quantity": item["quantity"],
                        }
                    )
        if not offer_values:
            raise ESIError(
                "every loyalty store came back empty — "
                "refusing to replace the tables"
            )
        # Snapshot replace, both tables, strictly after the pulls.
        await db.execute(delete(LpOfferRequirement))
        await db.execute(delete(LpOffer))
        for start in range(0, len(offer_values), 1000):
            await db.execute(insert(LpOffer), offer_values[start : start + 1000])
        for start in range(0, len(requirement_values), 1000):
            await db.execute(
                insert(LpOfferRequirement),
                requirement_values[start : start + 1000],
            )
        return len(offer_values)

    return await _sync_public_kind(db, kind=KIND_LP_OFFERS, fetch=fetch)


# The tick's family walk, in order: history reads the orders snapshot's
# traded set, so it runs after orders. The fw-systems family is back on
# the walk (2026-12-13, closing #292): the FW rework RE-VERSIONED the
# route upstream — the composite the client built (/latest + the old
# /v2/fw/systems/) 404s, while the versionless route under the base
# serves (the probes of 2026-12-13, once the composite was actually
# tested, nailed it; the "every version path works" read was true on
# the root and false for the app's URL). The family restores with the
# one-line path change in sync_fw_systems.
_TICK_FAMILIES: tuple[tuple[str, Callable[..., Awaitable[SyncOutcome]]], ...] = (
    (KIND_COST_INDICES, sync_cost_indices),
    (KIND_MARKET_PRICES, sync_market_prices),
    (KIND_FW_SYSTEMS, sync_fw_systems),
    (KIND_PUBLIC_CONTRACTS, sync_public_contracts),
    (KIND_ORDERS, sync_market_orders),
    (KIND_HISTORY, sync_market_history),
    (KIND_LP_OFFERS, sync_lp_offers),
)

_TICK_SYNC = dict(_TICK_FAMILIES)


async def world_sync_tick(
    session_factory: async_sessionmaker[AsyncSession],
    http: Any,
    settings: Settings,
    *,
    force: bool = False,
) -> None:
    """One public-sync pass. Never raises: the loop must survive ESI
    outages. Deliberately NOT part of sync_tick (the character-sync
    pass) — that tick early-returns on an empty roster, and public
    data must sync regardless. Families whose cadence hasn't elapsed
    are skipped, except under `force` (the admin Sync-now button —
    ETags make an early revalidation cheap). Skips entirely in
    read-only maintenance mode (the marker file) — the database is
    being held for administrative work; pages keep rendering from the
    synced tables — and while the schema gate is pending (issue #192).

    #226's transaction hygiene (2026-12-10): the dues read in their
    own session — CLOSED before any ESI await — and each family syncs
    on a fresh one. The old single-session pass opened a read
    transaction at the first due-check and held its WAL read mark
    across every family's paginated ESI minutes, pinning the log so
    resets never ran (the 100MB WAL that stretched the orders replace
    past the busy timeout and 500'd exports). Family-scoped sessions
    bound each pin to one fetch; the tick-tail checkpoint resets the
    log every tick by construction, all tick sessions closed. #309
    adds the heavy-book discipline: the orders family checkpoints
    before and after itself (the ~100MB high-water never outlives the
    family), beside this tail net."""
    if maintenance_mode() or await schema_pending(session_factory):
        return
    try:
        async with session_factory() as db:
            due = [
                kind
                for kind, _sync in _TICK_FAMILIES
                if force or await _family_due(db, kind)
            ]
        async with _sync_lock:
            outcomes = []
            for kind in due:
                # The #309 checkpoint discipline: the heavyweight book
                # starts against a clean log and its WAL residue never
                # outlives the family.
                if kind in HEAVY_BOOK_KINDS:
                    await checkpoint_wal(session_factory)
                async with session_factory() as db:
                    esi = ESIClient(http, settings, db)
                    outcomes.append(await _TICK_SYNC[kind](db, esi))
                if kind in HEAVY_BOOK_KINDS:
                    await checkpoint_wal(session_factory)
            # The band's one character-scoped source in its own session
            # too, under its own per-structure owners (the parked retry
            # cadence inside honors force the same way).
            async with session_factory() as db:
                esi = ESIClient(http, settings, db)
                outcomes.extend(await sync_structure_markets(db, esi, force=force))
        for outcome in outcomes:
            if outcome.status == "error":
                logger.warning(
                    "public sync failed (%s): %s",
                    outcome.name,
                    outcome.detail,
                )
        # Retention pruning rides this tick (it runs unconditionally,
        # unlike the roster-gated character tick) — its own session.
        async with session_factory() as db:
            await prune_telemetry(db)
        await checkpoint_wal(session_factory)
    except Exception:
        logger.exception("world sync tick failed")


async def world_sync_loop(
    session_factory: async_sessionmaker[AsyncSession],
    http: Any,
    settings: Settings,
) -> None:
    """Tick once shortly after startup (a restarted server converges
    without waiting out the interval), then every interval."""
    interval = settings.world_sync_interval_minutes * 60
    while True:
        await world_sync_tick(session_factory, http, settings)
        await asyncio.sleep(interval)


async def public_sync_rows(db: AsyncSession) -> list[DataSync]:
    """The public families' data_syncs rows for the admin status view
    (M15's Observability page grows from this)."""
    return list(
        (
            await db.execute(
                select(DataSync)
                .where(DataSync.owner_type == PUBLIC_OWNER_TYPE)
                .order_by(DataSync.kind)
            )
        )
        .scalars()
        .all()
    )
