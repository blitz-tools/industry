"""The market-opportunities engine (issue #490): the cheapest ask walk
across every ENABLED market — the auto-sourcing layer that replaces
pinned-market pricing as the planner's default (the 2026-12-24
decisions of record on the issue).

- The BUY side, ``multi_hub_buy_quotes``: every enabled hub's sell
  book walked for the chain's demand set (three filtered reads per
  hub — the walk, the floor ask, the top bid), each line resolving to
  the single cheapest hub that COVERS its full need (the haul
  reality: one line, one trip). When no hub covers, the cheapest hub
  renders short with the shortfall (BuyQuote's whole-book weighting);
  a line no enabled hub lists keys nothing — the consumer degrades,
  never guesses. The per-hub alternatives stay beside the choice
  (#303's alternate-market fills, rendered as data).
- The SELL side, ``sale_recommendation``: every enabled hub's read
  for the target — floor ask, book depth against the plan's quantity,
  and the 30-day velocity (region hubs; a structure market's velocity
  reads None, history being region-keyed) — with the highest ask
  recommended. Best ask, context shown: the depth and velocity render
  beside the pick, the liquidity judgment stays the owner's — no
  composite formula.

The verdict engine consumes the merged quote map exactly as it
consumes one hub's today (``chain_economics`` is hub-agnostic — only
the map's provenance changes), so build-vs-buy compares against the
true cheapest acquisition. The split/bid cost bases compose per line
at that line's chosen hub (``chosen_sides``); the ore basis stays a
pinned-market read and disables under auto, never a guessed number.
"""

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from .markets import (
    BuyQuote,
    HubRow,
    hub_ask_prices,
    hub_ask_volumes,
    hub_bid_prices,
    hub_buy_quotes,
    hub_velocity,
)


@dataclass(frozen=True)
class HubQuote:
    """One type's buy-side facts at ONE hub: the walked quote (the ask
    walk at the line's need — volume-weighted, short-flagged), plus
    the hub's floor ask and top bid for the type (the split and
    filed-buy-order bases' sides). All from the per-hub reads the
    engine batches; a hub with no sell book for the type simply never
    appears as a candidate."""

    hub: HubRow
    quote: BuyQuote
    floor_ask: float | None
    top_bid: float | None


@dataclass(frozen=True)
class SourcedQuote:
    """One demand line's resolution across the enabled hubs: ``best``
    is the chosen source — the cheapest hub whose book covers the full
    need; when none covers, the cheapest hub overall with ``short``
    flagging the shortfall. ``alternatives`` carries the other hubs'
    quotes cheapest-unit-first (the display's where-else column).
    ``need`` is the line's walked quantity — the depth math's basis,
    surfaced so the where-table reads without a second lookup."""

    best: HubQuote
    alternatives: tuple[HubQuote, ...]
    short: bool
    need: int


def best_hub_quote(candidates: list[HubQuote], need: int) -> SourcedQuote:
    """The selection rule as a pure function (#490's decision): among
    hubs whose book covers the full need, the lowest walked unit
    price; when none covers, the lowest unit price overall, short.
    Ties break on hub id — the render is deterministic across syncs.
    ``need`` is carried for the display; the quotes were already
    walked against it."""
    covering = [hq for hq in candidates if not hq.quote.short]
    pool = covering or candidates
    best = min(pool, key=lambda hq: (hq.quote.unit_price, hq.hub.id))
    rest = sorted(
        (hq for hq in candidates if hq is not best),
        key=lambda hq: (hq.quote.unit_price, hq.hub.id),
    )
    return SourcedQuote(
        best=best,
        alternatives=tuple(rest),
        short=best.quote.short,
        need=need,
    )


def merge_hub_quotes(
    demands: dict[int, int],
    per_hub: list[tuple[HubRow, dict[int, BuyQuote], dict[int, float], dict[int, float]]],
) -> dict[int, SourcedQuote]:
    """The pure merge over the per-hub reads — the test surface for
    the depth, short, and tie cases (no DB in sight). Each entry is
    (hub, walked quotes, floor asks, top bids); a type resolves only
    where some hub quoted it (a sell book exists), and its chosen-hub
    floor ask / top bid ride along for the cost-basis composition."""
    candidates: dict[int, list[HubQuote]] = {}
    for hub, quotes, floor_asks, top_bids in per_hub:
        for type_id, quote in quotes.items():
            candidates.setdefault(type_id, []).append(
                HubQuote(
                    hub=hub,
                    quote=quote,
                    floor_ask=floor_asks.get(type_id),
                    top_bid=top_bids.get(type_id),
                )
            )
    return {
        type_id: best_hub_quote(candidates[type_id], need)
        for type_id, need in demands.items()
        if type_id in candidates
    }


async def multi_hub_buy_quotes(
    db: AsyncSession,
    hubs: list[HubRow],
    demands: dict[int, int],
) -> dict[int, SourcedQuote]:
    """Every enabled hub's book walked for the demand set, each line
    resolving to its cheapest covering source (merge_hub_quotes'
    rule). One walk read per hub plus the two MIN/MAX sides over the
    same type set — plan-scale loads stay three small filtered reads
    per hub, never a whole-book pull (the margins batch's shape is a
    different scale's concern). Empty demands or no hubs key nothing
    — the caller degrades."""
    if not demands or not hubs:
        return {}
    per_hub: list[
        tuple[HubRow, dict[int, BuyQuote], dict[int, float], dict[int, float]]
    ] = []
    for hub in hubs:
        quotes = await hub_buy_quotes(
            db, hub.region_id, demands, location_id=hub.location_id
        )
        if not quotes:
            continue  # nothing sells the set here — not a candidate
        quoted_ids = list(quotes)
        floor_asks = await hub_ask_prices(
            db, hub.region_id, quoted_ids, location_id=hub.location_id
        )
        top_bids = await hub_bid_prices(
            db, hub.region_id, quoted_ids, location_id=hub.location_id
        )
        per_hub.append((hub, quotes, floor_asks, top_bids))
    return merge_hub_quotes(demands, per_hub)


def chosen_quotes(sourced: dict[int, SourcedQuote]) -> dict[int, BuyQuote]:
    """The economics' quote map (``chain_economics``' input shape): one
    entry per sourced line, the chosen hub's walked quote — the same
    map one hub's walk produces, so the verdict engine runs unchanged."""
    return {type_id: sq.best.quote for type_id, sq in sourced.items()}


def chosen_sides(
    sourced: dict[int, SourcedQuote],
) -> tuple[dict[int, float], dict[int, float]]:
    """(floor asks, top bids) at each line's CHOSEN hub — the split
    and filed-buy-order bases' per-line sides. A type whose chosen
    hub lacks a side keys nothing there; ``apply_cost_basis`` keeps
    its walk (the degrade convention, composed per line instead of
    per pinned book)."""
    asks: dict[int, float] = {}
    bids: dict[int, float] = {}
    for type_id, sq in sourced.items():
        if sq.best.floor_ask is not None:
            asks[type_id] = sq.best.floor_ask
        if sq.best.top_bid is not None:
            bids[type_id] = sq.best.top_bid
    return asks, bids


# --- The sell side ---------------------------------------------------------------


@dataclass(frozen=True)
class SaleHub:
    """One enabled hub's sell-side read for the target: the floor ask
    (what a patient seller lists against), the book's total sell
    volume (``covers`` — whether it can absorb the plan's output at
    the ask side), and the 30-day traded velocity (region-keyed
    history; a structure market's velocity reads None, never a
    guess). Absent sides read None — the display renders the
    absence."""

    hub: HubRow
    ask: float | None
    ask_volume: int | None
    per_day: float | None
    velocity_days: int
    covers: bool | None


@dataclass(frozen=True)
class SaleRecommendation:
    """The target's sell-side picture across the enabled hubs:
    ``rows`` is every enabled hub (ask-descending, absence reading as
    None — the comparison is the whole market, never just the
    hubs that happen to list it), and ``recommended`` is the highest
    floor ask (#490's decision: best ask, context shown — depth and
    velocity render beside the pick, the judgment stays the owner's).
    None when no enabled hub lists the type at all."""

    quantity: int
    rows: tuple[SaleHub, ...]
    recommended: SaleHub | None


async def sale_recommendation(
    db: AsyncSession,
    hubs: list[HubRow],
    type_id: int,
    quantity: int,
    *,
    window_days: int = 30,
) -> SaleRecommendation:
    """The sell recommendation over the enabled hubs: per hub the
    floor ask, the ask-side depth against ``quantity``, and the
    window's velocity (region hubs only — history is region-keyed).
    The pick is the highest ask, ties breaking on hub id for
    determinism; the depth and velocity ride every row so the
    where-to-sell judgment reads from the same data."""
    rows: list[SaleHub] = []
    for hub in hubs:
        ask: float | None = None
        ask_volume: int | None = None
        per_day: float | None = None
        velocity_days = 0
        if hub.kind == "region" and hub.region_id is not None:
            ask = (await hub_ask_prices(db, hub.region_id, [type_id])).get(type_id)
            ask_volume = (await hub_ask_volumes(db, hub.region_id, [type_id])).get(
                type_id
            )
            velocity = await hub_velocity(
                db, hub.region_id, [type_id], window_days=window_days
            )
            per_day, velocity_days = velocity.get(type_id, (None, 0))
        elif hub.location_id is not None:
            ask = (
                await hub_ask_prices(db, None, [type_id], location_id=hub.location_id)
            ).get(type_id)
            ask_volume = (
                await hub_ask_volumes(
                    db, None, [type_id], location_id=hub.location_id
                )
            ).get(type_id)
        covers = None
        if ask_volume is not None:
            covers = ask_volume >= quantity if quantity else True
        rows.append(
            SaleHub(
                hub=hub,
                ask=ask,
                ask_volume=ask_volume,
                per_day=per_day,
                velocity_days=velocity_days,
                covers=covers,
            )
        )
    rows.sort(key=lambda row: (-(row.ask or 0.0), row.hub.id))
    recommended = next((row for row in rows if row.ask is not None), None)
    return SaleRecommendation(
        quantity=quantity,
        rows=tuple(rows),
        recommended=recommended,
    )
