"""Market manager data layer (M15's sync_hubs): the market-source
registry constants, seed rows, and read/suggestion helpers — plus the
M10 consumer reads over the synced order book and history.

The sibling registry to app/facilities.py — division of record: industry
facilities in the structure manager, markets here. The planner's
sell-side market selector reads the enabled set the same way the
facilities section reads structure registrations (the registry→selector
pattern); the heavier sync families (contracts, orders, history) read it
too when they land, which is why the seed ensure hangs off the readers
rather than any one route.

Real data throughout: the five hub regions and their ids, the hub
systems, and the staged-rollout decision (The Forge enabled alone) come
from MILESTONES' recorded market-data region policy. Headroom rendering
follows the no-fabricated-numbers rule — groups without observations
render placeholders, never illustrative percentages.
"""

import contextlib
import logging
import math
from dataclasses import dataclass
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .db import utc_now
from .esi.client import ESIClient
from .models import (
    Character,
    MarketHistory,
    MarketOrder,
    SyncHub,
    UniverseLocation,
    UniverseRegion,
)

logger = logging.getLogger(__name__)

# --- Registry vocabulary ------------------------------------------------------

KIND_REGION = "region"
KIND_STRUCTURE = "structure"

KIND_LABELS: dict[str, str] = {
    KIND_REGION: "trade hub",
    KIND_STRUCTURE: "player market",
}

# The scope player-structure markets need (already in .env.example's
# requested set; per-character grants live on Character.scopes). The row
# shows the prerequisite state, never an error — the universe-resolver
# scope-gating pattern.
MARKETS_SCOPE = "esi-markets.structure_markets.v1"

# The five seed hubs (the market-data region policy's target set):
# region id, region name, hub system, enabled. The Forge alone is
# enabled — the staged-rollout decision; the four disabled rows are the
# gate's decision, not missing configuration.
SEED_HUBS: tuple[tuple[int, str, str, bool], ...] = (
    (10000002, "The Forge", "Jita", True),
    (10000043, "Domain", "Amarr", False),
    (10000030, "Heimatar", "Rens", False),
    (10000042, "Metropolis", "Hek", False),
    (10000032, "Sinq Laison", "Dodixie", False),
)

# Seed rows' location-cell display: "Jita · region 10000002". Keyed by
# region_id so custom region hubs (no hub system) simply don't look up.
HUB_SYSTEMS: dict[int, str] = {
    region_id: hub_system for region_id, _, hub_system, _ in SEED_HUBS
}

# The auto-sourcing sentinel (#490's decision of record): the selector
# default that walks every enabled hub — the cheapest ask walk per
# demand line on the buy side, the best-ask recommendation on the sell
# side. A HubRow so the pins, the labels, and the serialization flow
# through the existing plumbing with kind branches where behavior
# differs; id 0 never collides with a registry row.
AUTO_KIND = "auto"
AUTO_HUB_ID = 0
# The auto sentinel's selector wording, one per side (#490): the buy
# side walks the cheapest covering ask per line; the sell side prices
# at the best return — the highest floor ask. "Cheapest" never names
# the sell side (the owner's 2026-12-24 wording call).
AUTO_BUY_LABEL = "Auto — cheapest across enabled markets"
AUTO_SELL_LABEL = "Auto — best return across enabled markets"


# --- Hub reads -----------------------------------------------------------------


@dataclass
class HubRow:
    """One market source for the registry table, with the display facts
    denormalized (the RegistrationRow pattern)."""

    id: int
    kind: str
    name: str
    region_id: int | None
    location_id: int | None
    enabled: bool
    is_seed: bool
    # Seed display: "Jita"; custom region hubs have none.
    hub_system: str | None
    # Structure rows: the sighting's system name, for the location cell.
    system_name: str | None


def auto_hub() -> HubRow:
    """The auto-sourcing sentinel (#490's default), freshly built — the
    frozen dataclass compares by value, so call sites pass or compare
    without sharing a mutable. A hub-shaped row so the pins, the
    labels, and the serialization flow through the existing plumbing;
    `kind` is where behavior branches."""
    return HubRow(
        id=AUTO_HUB_ID,
        kind=AUTO_KIND,
        name="Auto",
        region_id=None,
        location_id=None,
        enabled=True,
        is_seed=False,
        hub_system=None,
        system_name=None,
    )


async def ensure_seed_hubs(db: AsyncSession) -> None:
    """Insert any missing seed hubs (idempotent — the five rows exist on
    every reader's first call, including create_all-based test schema,
    which is why seeding is code-side rather than a migration insert).
    Never raises: a failed write must not break the render."""
    try:
        existing = set(
            (
                await db.execute(
                    select(SyncHub.region_id).where(
                        SyncHub.is_seed, SyncHub.region_id.is_not(None)
                    )
                )
            ).scalars()
        )
        missing = [
            SyncHub(
                kind=KIND_REGION,
                name=name,
                region_id=region_id,
                enabled=enabled,
                is_seed=True,
            )
            for region_id, name, _, enabled in SEED_HUBS
            if region_id not in existing
        ]
        if missing:
            db.add_all(missing)
            await db.commit()
    except Exception:
        logger.warning("seed hub ensure failed", exc_info=True)
        with contextlib.suppress(Exception):
            await db.rollback()


async def hub_rows(db: AsyncSession) -> list[HubRow]:
    """Every market source, seeds first then name-ordered within each
    kind. Ensures the seeds exist (the reader-side ensure — future
    family syncs call this or enabled_regions and get seeds for free)."""
    await ensure_seed_hubs(db)
    hubs = (
        await db.execute(
            select(SyncHub).order_by(SyncHub.kind, SyncHub.is_seed.desc(), SyncHub.name)
        )
    ).scalars().all()
    # Structure rows' system names, one lookup for the whole table.
    system_ids = {
        hub.location_id for hub in hubs if hub.kind == KIND_STRUCTURE
    } - {None}
    system_names: dict[int, str | None] = {}
    if system_ids:
        locations = (
            await db.execute(
                select(UniverseLocation.location_id, UniverseLocation.system_id).where(
                    UniverseLocation.location_id.in_(system_ids)
                )
            )
        ).all()
        sys_ids = {system_id for _, system_id in locations if system_id}
        sys_names = {}
        if sys_ids:
            sys_names = dict(
                (
                    await db.execute(
                        select(UniverseLocation.location_id, UniverseLocation.name)
                        .where(
                            UniverseLocation.location_id.in_(sys_ids),
                            UniverseLocation.kind == "solar_system",
                        )
                    )
                ).all()
            )
        system_names = {
            location_id: sys_names.get(system_id)
            for location_id, system_id in locations
        }
    return [
        HubRow(
            id=hub.id,
            kind=hub.kind,
            name=hub.name,
            region_id=hub.region_id,
            location_id=hub.location_id,
            enabled=hub.enabled,
            is_seed=hub.is_seed,
            hub_system=HUB_SYSTEMS.get(hub.region_id or -1),
            system_name=system_names.get(hub.location_id or -1),
        )
        for hub in hubs
    ]


async def default_market_hub(db: AsyncSession) -> HubRow | None:
    """The Opportunities default target, as a reusable read (#187's
    price companion resolves it for the blueprint chips): the first
    enabled player structure (the owner's Amamake registry), else the
    liquidity-reference region, else the first enabled row. None when
    nothing is enabled — the caller skips the price read, never
    guesses a hub."""
    rows = [row for row in await hub_rows(db) if row.enabled]
    if not rows:
        return None
    return next(
        (row for row in rows if row.kind == KIND_STRUCTURE),
        next(
            (row for row in rows if row.region_id == FORGE_REGION_ID),
            rows[0],
        ),
    )


async def enabled_regions(db: AsyncSession) -> set[int]:
    """The enabled region hubs' region ids — the reader the heavier sync
    families (contracts, orders, history) and the planner's sell-side
    selector consume when they land. Ensures the seeds first."""
    await ensure_seed_hubs(db)
    return set(
        (
            await db.execute(
                select(SyncHub.region_id).where(
                    SyncHub.kind == KIND_REGION, SyncHub.enabled
                )
            )
        ).scalars()
    )


async def enabled_structures(db: AsyncSession) -> list[tuple[int, str]]:
    """The enabled structure hubs as (location_id, name) — the scoped
    structure-markets family's input set (enabled_regions' twin). The
    seeds are irrelevant here but ensured anyway for one shared read
    path."""
    await ensure_seed_hubs(db)
    return [
        (hub.location_id, hub.name)
        for hub in (
            (
                await db.execute(
                    select(SyncHub)
                    .where(SyncHub.kind == KIND_STRUCTURE, SyncHub.enabled)
                    .order_by(SyncHub.name)
                )
            )
            .scalars()
            .all()
        )
        if hub.location_id is not None
    ]


async def structure_scope_held(db: AsyncSession) -> bool:
    """Whether any tracked character holds the structure-markets scope
    (the universe-resolver's inline gating pattern — a scopeless 403
    never parks and would burn error budget, so the row shows the
    prerequisite state instead)."""
    characters = (
        await db.execute(select(Character.scopes))
    ).scalars().all()
    return any(MARKETS_SCOPE in scopes.split() for scopes in characters)


# The liquidity-reference default (SEED_HUBS[0]): price lookups default
# to The Forge per the recorded market-data region policy.
FORGE_REGION_ID = 10000002


def hub_label(row: HubRow, *, sell: bool = False) -> str:
    """One hub's selector label: "The Forge — Jita" for seeded trade
    hubs (region name + hub system), the bare name for custom regions
    (no hub system), name + system for player markets. The AUTO
    sentinel carries one wording per side — the buy-side cheapest
    walk by default, `sell=True` for the sell-side best return."""
    if row.kind == AUTO_KIND:
        return AUTO_SELL_LABEL if sell else AUTO_BUY_LABEL
    if row.kind == KIND_REGION:
        if row.hub_system:
            return f"{row.name} — {row.hub_system}"
        return row.name
    if row.system_name:
        return f"{row.name} · {row.system_name}"
    return row.name


async def market_state(
    db: AsyncSession, params, *, auto_default: bool = True
) -> tuple[list[HubRow], HubRow | None, HubRow | None]:
    """The planner's sell-side market selector state: every ENABLED hub
    (the manager's enabled set — the registry→selector pattern,
    facilities' twin), the chosen hub, and the default for serializing
    only real overrides. `mkt` semantics match the facility selectors:
    absent = the default, and an id that isn't an enabled hub falls
    back to the default rather than erroring. The default is **Auto**
    (#490's decision of record) — the multi-hub walk — when any hub is
    enabled; nothing enabled means no selector and no market context
    (a disabled-everything registry is a real state — the staged
    rollout's owner toggle). `auto_default=False` keeps the
    pinned-market default (The Forge, the liquidity reference) for the
    capability surfaces, whose catalog-scale margins batch stays
    pinned-market in v1 — its whole-book reads multiply by the hub
    count under Auto, its own performance slice."""
    rows = [row for row in await hub_rows(db) if row.enabled]
    if not rows:
        return [], None, None
    if auto_default:
        default = auto_hub()
    else:
        default = next(
            (row for row in rows if row.region_id == FORGE_REGION_ID),
            rows[0],
        )
    chosen = default
    raw = str(params.get("mkt", "") or "").strip()
    if raw.isdigit():
        wanted = int(raw)
        chosen = next((row for row in rows if row.id == wanted), default)
    return rows, chosen, default


async def buy_market_state(
    db: AsyncSession, params, sell_chosen: HubRow | None, *, auto_default: bool = True
) -> HubRow | None:
    """The buy-side market beside the sell-side selection (issue
    #189): where materials are sourced — the verdict walks, the raw-gap
    floors, the invention inputs. `bmkt` follows `mkt`'s
    absence-means-default rule; the default is **Auto** (#490) — each
    side defaults to the multi-hub walk independently, so the old
    follow-the-sell-side rule applies only under `auto_default=False`
    (the capability surfaces). An explicit `bmkt=0` pins Auto back
    after a sell-side pin, and a hub id that isn't an enabled hub
    falls back to the default rather than erroring."""
    if sell_chosen is None:
        return None
    default = auto_hub() if auto_default else sell_chosen
    raw = str(params.get("bmkt", "") or "").strip()
    if raw.isdigit():
        wanted = int(raw)
        if wanted == AUTO_HUB_ID and auto_default:
            return auto_hub()
        for row in await hub_rows(db):
            if row.enabled and row.id == wanted:
                return row
    return default


# --- Suggestions (the add form's type-aheads) -----------------------------------


async def ensure_region_catalog(db: AsyncSession, esi: ESIClient) -> None:
    """Populate universe_regions with every region's name, once: the
    id list (ETag-cached, free after the first call) diffed against the
    table, the missing names resolved in one bulk POST /universe/names/
    call (the ids→names direction; /universe/ids/ goes the other way).
    Never raises — the search degrades to local ILIKE over whatever
    regions system resolution has already cached."""
    try:
        ids = await esi.get_public("/universe/regions/")
        existing = set(
            (await db.execute(select(UniverseRegion.region_id))).scalars()
        )
        missing = sorted({int(region_id) for region_id in ids} - existing)
        if not missing:
            return
        resolved = await esi.post_public("/universe/names/", json_body=missing)
        for entry in resolved:
            if entry.get("category") != "region":
                continue
            region_id = int(entry["id"])
            if region_id in existing:
                continue
            db.add(UniverseRegion(region_id=region_id, name=entry["name"]))
        await db.commit()
    except Exception:
        logger.warning("region catalog ensure failed", exc_info=True)
        with contextlib.suppress(Exception):
            await db.rollback()


async def region_suggestions(
    db: AsyncSession, esi: ESIClient, query: str, *, limit: int = 8
) -> list[dict]:
    """Type-ahead over the region catalog (the planner autocomplete,
    repurposed a second time — structures used it for systems). Each
    row carries the hub state so the form can badge seeded regions
    (adding one of those is an idempotent no-op, so the badge is the
    honest warning)."""
    await ensure_region_catalog(db, esi)
    pattern = f"{query.strip()}%"
    rows = (
        await db.execute(
            select(UniverseRegion.region_id, UniverseRegion.name)
            .where(UniverseRegion.name.ilike(pattern))
            .order_by(UniverseRegion.name)
            .limit(limit)
        )
    ).all()
    hub_states = dict(
        (
            await db.execute(
                select(SyncHub.region_id, SyncHub.enabled).where(
                    SyncHub.kind == KIND_REGION
                )
            )
        ).all()
    )
    suggestions = []
    for region_id, name in rows:
        enabled = hub_states.get(region_id)
        suggestions.append(
            {
                "region_id": region_id,
                "name": name,
                "hub_system": HUB_SYSTEMS.get(region_id),
                # None = not a hub; "enabled"/"disabled" = already listed.
                "hub_state": None if enabled is None else (
                    "enabled" if enabled else "disabled"
                ),
            }
        )
    return suggestions


async def structure_suggestions(
    db: AsyncSession, query: str, *, limit: int = 8
) -> list[dict]:
    """Type-ahead over the asset sync's structure sightings (the
    structures import card's source). Restricted sightings are excluded
    — unnamed and unresolvable, meaningless as a market row — and so
    are structures already on the hub list. DB-only. CONTAINS match,
    not prefix: sighting names are long ("Amamake - 5 times nearly AT
    winners"), so the mockup's own example ("5 Times…") must find its
    structure mid-name."""
    pattern = f"%{query.strip()}%"
    added = set(
        (
            await db.execute(
                select(SyncHub.location_id).where(
                    SyncHub.kind == KIND_STRUCTURE,
                    SyncHub.location_id.is_not(None),
                )
            )
        ).scalars()
    )
    rows = (
        (
            await db.execute(
                select(UniverseLocation)
                .where(
                    UniverseLocation.kind == "structure",
                    UniverseLocation.restricted.is_(False),
                    UniverseLocation.name.is_not(None),
                    UniverseLocation.name.ilike(pattern),
                )
                .order_by(UniverseLocation.name)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    system_ids = {row.system_id for row in rows if row.system_id}
    system_names: dict[int, str] = {}
    if system_ids:
        system_names = dict(
            (
                await db.execute(
                    select(UniverseLocation.location_id, UniverseLocation.name).where(
                        UniverseLocation.location_id.in_(system_ids),
                        UniverseLocation.kind == "solar_system",
                    )
                )
            ).all()
        )
    return [
        {
            "location_id": row.location_id,
            "name": row.name,
            "system_name": system_names.get(row.system_id) if row.system_id else None,
        }
        for row in rows
        if row.location_id not in added
    ]


# --- The M10 consumer reads (the synced book and history) ----------------------


@dataclass(frozen=True)
class BuyQuote:
    """One type's buy-side price at a hub region: the volume-weighted
    unit price of walking the region's sell orders ascending until the
    need is covered (the 2026-12-02 pickup pin — a bulk need at the
    floor order's volume is fiction). When the book cannot cover the
    need, the whole book is weighted and `short` flags the depth gap;
    `covered_volume` is what the walk took (the full book when short).
    Types with no sell orders at the region key nothing — the consumer
    degrades, never guesses."""

    unit_price: float
    total: float
    covered_volume: int
    short: bool


def walk_buy_quotes(
    book: dict[int, list[tuple[float, int]]],
    demands: dict[int, int],
) -> dict[int, BuyQuote]:
    """The volume-weighted walk over an in-memory book — hub_buy_quotes'
    pure core, shared with the catalog-scale margin batch (app/margins.py)
    so both surfaces walk identically. `book` keys each type's sell rows
    as (price, volume) lists in ascending price order (volume-0 rows
    already dropped); types with no list key nothing — the consumer
    degrades, never guesses."""
    quotes: dict[int, BuyQuote] = {}
    for type_id, need in demands.items():
        rows = book.get(type_id)
        if not rows:
            continue
        taken = 0
        spend = 0.0
        for price, volume in rows:
            if taken >= need:
                break
            take = min(volume, need - taken)
            spend += price * take
            taken += take
        short = taken < need
        if short:  # weight the whole book — the need exceeds its depth
            taken = sum(volume for _price, volume in rows)
            spend = sum(price * volume for price, volume in rows)
        quotes[type_id] = BuyQuote(
            unit_price=spend / taken if taken else 0.0,
            total=spend,
            covered_volume=taken,
            short=short,
        )
    return quotes


async def hub_buy_quotes(
    db: AsyncSession,
    region_id: int | None,
    demands: dict[int, int],
    *,
    location_id: int | None = None,
) -> dict[int, BuyQuote]:
    """Volume-weighted buy quotes for a set of (type id → needed
    quantity) at one hub, in a single read over the snapshot-replaced
    order book. A region hub reads its region's rows; a player market
    passes region_id None with the structure's location_id — its book
    is its own selector's context, never mixed into a region's."""
    if not demands:
        return {}
    if region_id is not None:
        book = MarketOrder.region_id == region_id
    else:
        # A player market's book: the structure's rows — `&`, never
        # `and`, between expressions (the Amamake crash).
        book = MarketOrder.region_id.is_(None) & (
            MarketOrder.location_id == (location_id or 0)
        )
    rows = (
        await db.execute(
            select(MarketOrder.type_id, MarketOrder.price, MarketOrder.volume_remain)
            .where(
                book,
                MarketOrder.is_buy_order.is_(False),
                MarketOrder.type_id.in_(list(demands)),
            )
            .order_by(MarketOrder.type_id, MarketOrder.price)
        )
    ).all()
    book_by_type: dict[int, list[tuple[float, int]]] = {}
    for type_id, price, volume in rows:
        if volume:
            book_by_type.setdefault(type_id, []).append((price, volume))
    return walk_buy_quotes(book_by_type, demands)


async def hub_ask_prices(
    db: AsyncSession,
    region_id: int | None,
    type_ids: list[int],
    *,
    location_id: int | None = None,
) -> dict[int, float]:
    """The lowest active sell order per type at a hub — the ask side a
    patient seller lists against (the estimated-sell-price basis, the
    2026-12-02 pickup pin). Region hubs read their region's rows;
    player markets pass region_id None with the structure's
    location_id. Absent types key nothing."""
    if not type_ids:
        return {}
    if region_id is not None:
        book = MarketOrder.region_id == region_id
    else:
        book = MarketOrder.region_id.is_(None) & (
            MarketOrder.location_id == (location_id or 0)
        )
    rows = (
        await db.execute(
            select(
                MarketOrder.type_id,
                func.min(MarketOrder.price),
            ).where(
                book,
                MarketOrder.is_buy_order.is_(False),
                MarketOrder.type_id.in_(type_ids),
            )
            .group_by(MarketOrder.type_id)
        )
    ).all()
    return {type_id: price for type_id, price in rows}


async def hub_ask_volumes(
    db: AsyncSession,
    region_id: int | None,
    type_ids: list[int],
    *,
    location_id: int | None = None,
) -> dict[int, int]:
    """The total sell-order volume per type at a hub (hub_ask_prices'
    twin): how many units the book actually offers — #188's Ore panel's
    "plentiful before efficient" fact, so a thin book is visible beside
    the cheapest ask. Absent types key nothing."""
    if not type_ids:
        return {}
    if region_id is not None:
        book = MarketOrder.region_id == region_id
    else:
        book = MarketOrder.region_id.is_(None) & (
            MarketOrder.location_id == (location_id or 0)
        )
    rows = (
        await db.execute(
            select(
                MarketOrder.type_id,
                func.sum(MarketOrder.volume_remain),
            ).where(
                book,
                MarketOrder.is_buy_order.is_(False),
                MarketOrder.type_id.in_(type_ids),
            )
            .group_by(MarketOrder.type_id)
        )
    ).all()
    return {type_id: int(volume) for type_id, volume in rows}


async def hub_bid_prices(
    db: AsyncSession,
    region_id: int | None,
    type_ids: list[int],
    *,
    location_id: int | None = None,
) -> dict[int, float]:
    """The highest active buy order per type at a hub — the bid side the
    split cost basis reads (the M10 open item). Region hubs read their
    region's rows; player markets pass region_id None with the
    structure's location_id. Absent types key nothing."""
    if not type_ids:
        return {}
    if region_id is not None:
        book = MarketOrder.region_id == region_id
    else:
        book = MarketOrder.region_id.is_(None) & (
            MarketOrder.location_id == (location_id or 0)
        )
    rows = (
        await db.execute(
            select(
                MarketOrder.type_id,
                func.max(MarketOrder.price),
            ).where(
                book,
                MarketOrder.is_buy_order.is_(True),
                MarketOrder.type_id.in_(type_ids),
            )
            .group_by(MarketOrder.type_id)
        )
    ).all()
    return {type_id: price for type_id, price in rows}


async def hub_order_book(
    db: AsyncSession,
    region_id: int | None,
    *,
    location_id: int | None = None,
) -> tuple[dict[int, list[tuple[float, int]]], dict[int, float], dict[int, float]]:
    """The hub's whole order book in one read, shaped for the
    catalog-scale margin batch (app/margins.py): per-type sell rows as
    (price, volume) lists in ascending price order (the walk's input —
    volume-0 rows dropped), the floor ask per type (the sell side's
    lowest order, hub_ask_prices' equal), and the top bid per type
    (hub_bid_prices' equal — the split and filed-buy-order bases). A
    region hub reads its region's rows; a player market its location's
    book. Region-keyed rows at other locations never leak in, and the
    batch never re-reads the book per chain — every quote walks these
    lists in memory, so a margin and a plan panel price identically."""
    if region_id is not None:
        where = MarketOrder.region_id == region_id
    else:
        where = MarketOrder.region_id.is_(None) & (
            MarketOrder.location_id == (location_id or 0)
        )
    rows = (
        await db.execute(
            select(
                MarketOrder.type_id,
                MarketOrder.is_buy_order,
                MarketOrder.price,
                MarketOrder.volume_remain,
            ).where(where).order_by(MarketOrder.type_id, MarketOrder.price)
        )
    ).all()
    sells: dict[int, list[tuple[float, int]]] = {}
    asks: dict[int, float] = {}
    bids: dict[int, float] = {}
    for type_id, is_buy, price, volume in rows:
        if is_buy:
            if type_id not in bids or price > bids[type_id]:
                bids[type_id] = price
            continue
        # The floor ask spans every sell row (hub_ask_prices' min),
        # while the walk's lists drop volume-0 rows — parity with both.
        if type_id not in asks or price < asks[type_id]:
            asks[type_id] = price
        if volume:
            sells.setdefault(type_id, []).append((price, volume))
    return sells, asks, bids


async def hub_velocity(
    db: AsyncSession,
    region_id: int,
    type_ids: list[int],
    *,
    window_days: int = 30,
) -> dict[int, tuple[float | None, int]]:
    """The types' daily traded volume at a region: the window's total
    volume over the WINDOW WIDTH in calendar days — a no-trade day
    has no row and still counts its zero, the same average the
    in-game market's 30-day figure takes (dividing by the candle
    count instead overstated sparse markets — a 1-trade month read
    "1/day", the 2026-12-30 Rens find):
    {type: (per_day, trading_days)}, (None, 0) for types with no
    candles in the window. The trading-day count is the sparseness
    context, never the divisor. The batched velocity read behind the
    sell-through suggestion, the markets-to-target comparison, and
    #490's sale recommendation — one query per region for a whole
    type set. Region-keyed (history's shape): a player structure's
    book reads but its candles can't, so callers pass region ids
    only."""
    if not type_ids:
        return {}
    rows = (
        await db.execute(
            select(
                MarketHistory.type_id,
                func.count(MarketHistory.date),
                func.sum(MarketHistory.volume),
            )
            .where(
                MarketHistory.region_id == region_id,
                MarketHistory.type_id.in_(type_ids),
                # The window EXCLUDES the cutoff day: the last
                # `window_days` calendar dates including today — the
                # in-game 30-day read's exact span, so the divisor
                # below never covers a 31st day.
                MarketHistory.date
                > (utc_now() - timedelta(days=window_days)).date(),
            )
            .group_by(MarketHistory.type_id)
        )
    ).all()
    out: dict[int, tuple[float | None, int]] = {
        type_id: (None, 0) for type_id in type_ids
    }
    for type_id, trading_days, volume in rows:
        days = int(trading_days or 0)
        out[type_id] = (
            (float(volume or 0) / window_days) if days else None,
            days,
        )
    return out


# --- The cost-basis control (the M10 open item, landed as M12 slice 0) -----------


# The buy-side pricing bases the Market panel's control selects among:
# the walked ask (the default), the hub's bid/ask split, a custom
# percentage of the walk (corporation purchase programs — "we buy from
# capsuleers at 90% of Jita sell"), or a FILED BUY ORDER — the top bid
# plus the margin it takes to head the queue, capped at the floor ask
# (owner direction 2026-12-02). Explicit per-type rates stay the
# deferred half of the open item's wording.
BASIS_ASK = "ask"
BASIS_SPLIT = "split"
BASIS_CUSTOM = "custom"
BASIS_BID = "bid"
# #188's fifth basis: mineral terminators at the CHEAPER OF the market
# side (the walked ask — the default this mode composes over, not
# split/bid/custom, by the recorded v1 decision) and the ore path
# (compressed-ore batch cost ÷ the refiner's per-batch yield). Only
# mineral type ids ever carry an ore side; every other terminator
# keeps its walk.
BASIS_ORE = "ore"

# The custom percentage's default — the owner's corp-purchase example.
BASIS_PERCENT_DEFAULT = 90.0

# The buy-order margin's default — the outbid-to-fill headroom.
BID_MARGIN_DEFAULT = 5.0


@dataclass(frozen=True)
class CostBasis:
    """How a plan prices market ACQUISITION — every buy side: verdict
    comparisons, raw gaps, invention inputs. The sell side is its own
    pin (the hub's lowest ask) and never follows the basis."""

    mode: str = BASIS_ASK
    percent: float | None = None  # custom mode only


def parse_cost_basis(params) -> CostBasis:
    """`basis`/`pct` query or form semantics: absent or an unknown value
    means the ask walk (a stale link re-resolves, never errors — the
    market_state rule); `custom` reads `pct` as a percentage of the
    walk (90 default) and `bid` as the margin over the top bid (5
    default), `ore` is #188's fifth basis (the cheaper of the walk
    and the ore path, no side params), and an out-of-range or
    unparseable value resets to the mode's default — never a guessed
    basis."""
    mode = str(params.get("basis", "") or "").strip()
    if mode == BASIS_SPLIT:
        return CostBasis(mode=BASIS_SPLIT)
    if mode == BASIS_ORE:
        return CostBasis(mode=BASIS_ORE)
    if mode not in (BASIS_CUSTOM, BASIS_BID):
        return CostBasis(mode=BASIS_ASK)
    percent = BASIS_PERCENT_DEFAULT if mode == BASIS_CUSTOM else BID_MARGIN_DEFAULT
    raw = str(params.get("pct", "") or "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = None
        if value is not None and 0 < value <= 100:
            percent = value
    return CostBasis(mode=mode, percent=percent)


def cost_basis_label(basis: CostBasis) -> str:
    """The control's chip and panel-prose label."""
    if basis.mode == BASIS_SPLIT:
        return "Bid/ask split"
    if basis.mode == BASIS_CUSTOM:
        return f"{(basis.percent or BASIS_PERCENT_DEFAULT):g}% of the ask walk"
    if basis.mode == BASIS_BID:
        return (
            f"Buy order (+{(basis.percent or BID_MARGIN_DEFAULT):g}%"
            " over the top bid)"
        )
    if basis.mode == BASIS_ORE:
        return "Ore: cheaper of market and refining"
    return "Ask walk"


def cost_basis_pairs(basis: CostBasis) -> list[tuple[str, str]]:
    """The basis as URL param pairs — parse_cost_basis's inverse, with
    the same absence-means-default rule (the ask walk serializes to
    nothing, so links stay honest). The detail page's view links and
    the marking actions' redirects ride these, so the panel a viewer
    acted from is the panel they land on."""
    if basis.mode == BASIS_SPLIT:
        return [("basis", BASIS_SPLIT)]
    if basis.mode == BASIS_ORE:
        return [("basis", BASIS_ORE)]
    if basis.mode in (BASIS_CUSTOM, BASIS_BID):
        return [
            ("basis", basis.mode),
            ("pct", f"{(basis.percent or BASIS_PERCENT_DEFAULT):g}"),
        ]
    return []


def basis_slug(basis: CostBasis) -> str:
    """The basis's compact key form — the capability snapshot's margin
    pricing identity beside the market id: `ask` (the default),
    `split`, `ore`, or `custom:90` / `bid:5` carrying the percentage.
    Two views at the same slug price identically; parse_cost_basis's
    absence-means-default rule keeps the ask slug the common one."""
    if basis.mode == BASIS_ASK:
        return BASIS_ASK
    if basis.mode in (BASIS_SPLIT, BASIS_ORE):
        return basis.mode
    return f"{basis.mode}:{(basis.percent or 0):g}"


def apply_cost_basis(
    quotes: dict[int, BuyQuote],
    basis: CostBasis,
    *,
    asks: dict[int, float] | None = None,
    bids: dict[int, float] | None = None,
    ore_minerals: dict[int, float] | None = None,
) -> dict[int, BuyQuote]:
    """Re-price walked buy quotes at a cost basis (pure): `ask` passes
    through; `custom` scales each walked unit by the percentage;
    `split` prices at the midpoint of the hub's top bid and floor ask;
    `bid` prices a FILED BUY ORDER — the top bid plus the margin, the
    rate that heads the queue, capped at the floor ask (never above
    instant fill); `ore` prices MINERAL terminators at the cheaper of
    the walk and the ore path (`ore_minerals`, the per-mineral ore unit
    costs — keyed by mineral ids only, so every other type keeps its
    walk; a mineral with no priced ore keeps its walk too, the degrade
    convention). A type with no bid side keeps its walk (nothing to
    outbid or split against), and a type with no quote stays absent.
    Totals re-derive from the new unit over the walked volume."""
    if basis.mode == BASIS_ASK:
        return quotes
    adjusted: dict[int, BuyQuote] = {}
    for type_id, quote in quotes.items():
        unit = quote.unit_price
        if basis.mode == BASIS_CUSTOM:
            unit = unit * (basis.percent or BASIS_PERCENT_DEFAULT) / 100
        elif basis.mode == BASIS_ORE:
            ore_unit = (ore_minerals or {}).get(type_id)
            if ore_unit is not None and ore_unit < unit:
                unit = ore_unit
        elif bids is not None and type_id in bids:
            if basis.mode == BASIS_SPLIT:
                if asks is not None and type_id in asks:
                    unit = (bids[type_id] + asks[type_id]) / 2
                # a bid with no ask side: the walk stands
            else:  # the filed buy order
                unit = bids[type_id] * (
                    1 + (basis.percent or BID_MARGIN_DEFAULT) / 100
                )
                if asks is not None and type_id in asks:
                    unit = min(unit, asks[type_id])
        adjusted[type_id] = BuyQuote(
            unit_price=unit,
            total=unit * quote.covered_volume,
            covered_volume=quote.covered_volume,
            short=quote.short,
        )
    return adjusted


async def history_percentile_range(
    db: AsyncSession,
    region_id: int,
    type_id: int,
    days: int = 30,
) -> tuple[float, float] | None:
    """The 5th–95th percentile of the daily average over the last
    `days` of synced history — the profit readout's bracket (the
    mockup program's 'the range spans the 5th–95th percentile of the
    30-day price history'). Linear interpolation between the sorted
    daily values; None when the window holds nothing (the readout
    degrades to the point estimate alone)."""
    since = date.today() - timedelta(days=days)
    values = sorted(
        (
            await db.execute(
                select(MarketHistory.average)
                .where(
                    MarketHistory.region_id == region_id,
                    MarketHistory.type_id == type_id,
                    MarketHistory.date >= since,
                    MarketHistory.average.is_not(None),
                )
                .order_by(MarketHistory.date)
            )
        )
        .scalars()
        .all()
    )
    if not values:
        return None

    def _percentile(fraction: float) -> float:
        position = fraction * (len(values) - 1)
        lower = math.floor(position)
        upper = math.ceil(position)
        if lower == upper:
            return values[lower]
        return values[lower] + (values[upper] - values[lower]) * (
            position - lower
        )

    return (_percentile(0.05), _percentile(0.95))
