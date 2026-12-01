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

The remaining heavier families (regional orders/history, LP store
offers, player-structure markets) land with the rest of the band; they
bring cadence semantics these full-snapshot families don't need. The
contracts family has landed (live-verified endpoints, 2026-12-01):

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

Both fetches go through the ETag-cached public client, and the snapshot
replace (delete + insert) is deliberately the LAST write —
ETagCache.store() commits the shared session mid-fetch, so a failure
before the replace leaves the previous snapshot intact (the ordering
rule from esi/assets.py). data_syncs rows key on the "public" owner
(0): status is only ok/error, because no scope or role gate exists to
fail any other way.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import delete, func, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ..config import Settings
from ..db import utc_now
from ..markets import enabled_regions
from ..models import Contract, ContractItem, CostIndex, DataSync, MarketPrice
from .assets import SyncOutcome, _parse_esi_datetime
from .client import ESIClient, ESIStatusError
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
KIND_PUBLIC_CONTRACTS = "public-contracts"

# The candidate pre-filter before any items call: contract type
# item_exchange plus a tight volume band. A BPC contract is ≈ 0.1 m³
# (live-measured 2026-12-01: a single BPC is 0.01 m³, the recorded
# ten-pack Charon contract 0.1 m³), so the band skips hauling and
# module-bundle contracts while covering every BPC pack shape. No price
# filtering — below-market BPCs are finds, not noise.
CONTRACT_CANDIDATE_MAX_VOLUME = 1.0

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
        sync = DataSync(
            kind=kind, owner_type=PUBLIC_OWNER_TYPE, owner_id=PUBLIC_OWNER_ID
        )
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
        await _record_data_sync(
            db, kind, "error", detail, duration_ms=elapsed_ms(start)
        )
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
            await db.execute(
                select(Contract).where(Contract.region_id == region_id)
            )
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
            if (
                contract.price != new_price
                or contract.date_expired != new_expired
            ):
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
            listings = await esi.get_public_paginated(
                f"/contracts/public/{region_id}/"
            )
            await _upsert_region_contracts(db, region_id, listings)

        # Regions that left the enabled set drop entirely (their data
        # would never revalidate); with no enabled hub the table empties.
        # The enabled set is a handful of regions — one statement.
        if regions:
            await db.execute(
                delete(Contract).where(Contract.region_id.not_in(regions))
            )
        else:
            await db.execute(delete(Contract))

        # Items-once: candidates are item_exchange contracts inside the
        # volume band that have never been fetched. Contents are
        # immutable once issued, so this list only ever holds new
        # contracts and stragglers from a failed pass. A 404 means the
        # contract vanished mid-sweep — flag it fetched and let the next
        # listing pass prune it, rather than failing the family.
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
            # Delete-then-insert keeps a refetch idempotent (a prior
            # pass may have landed rows without flipping the marker).
            await db.execute(
                delete(ContractItem).where(
                    ContractItem.contract_id == contract.contract_id
                )
            )
            db.add_all(
                _item_row(contract.contract_id, line) for line in lines
            )
            contract.items_fetched = True

        # Orphaned contents rows (contract pruned above) drop with
        # their contract — the tables describe the live market.
        await db.execute(
            delete(ContractItem).where(
                ContractItem.contract_id.not_in(
                    select(Contract.contract_id)
                )
            )
        )
        return (
            await db.execute(select(func.count()).select_from(Contract))
        ).scalar_one()

    return await _sync_public_kind(db, kind=KIND_PUBLIC_CONTRACTS, fetch=fetch)


async def world_sync_tick(
    session_factory: async_sessionmaker[AsyncSession],
    http: Any,
    settings: Settings,
) -> None:
    """One public-sync pass with its own session. Never raises: the loop
    must survive ESI outages. Deliberately NOT part of sync_tick (the
    character-sync pass) — that tick early-returns on an empty roster,
    and public data must sync regardless."""
    try:
        async with session_factory() as db:
            esi = ESIClient(http, settings, db)
            async with _sync_lock:
                outcomes = [
                    await sync_cost_indices(db, esi),
                    await sync_market_prices(db, esi),
                    await sync_public_contracts(db, esi),
                ]
            for outcome in outcomes:
                if outcome.status == "error":
                    logger.warning(
                        "public sync failed (%s): %s",
                        outcome.name,
                        outcome.detail,
                    )
            # Retention pruning rides this tick (it runs unconditionally,
            # unlike the roster-gated character tick).
            await prune_telemetry(db)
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
