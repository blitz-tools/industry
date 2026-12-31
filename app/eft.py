"""Issue #277 — the fit plan: the EFT parse (pure) and the
decomposition read that turns a pasted fit into the grouped,
classified target list the batch export creates member plans from.

Scope of record (owner calls, 2026-12-30, on the issue): one fit × N
count for V1; market-only fit items are flagged and excluded (they
never become plans); skip-ship drops the hull entirely. The
decomposition is the review surface's data: identical fit lines group
into one target with a per-fit quantity, count = per-fit × N, and each
row classifies buildable vs market-only through the catalog's own
absence signal (`recipe_headers`: types with no producing
activity-1/11 row key nothing — absence is the terminator signal,
never an error — so a market-only chip is just that absence surfaced
at entry time).

The Republic Fleet direction (owner review, 2026-12-30): the
BPC-from-an-LP-store path is buildable and already honored — anything
with an SDE recipe classifies buildable wherever its blueprint comes
from (every RF module with an LP-store BPC, and the two RF ammo
variants carrying SDE blueprints, build today). The data finding
behind the direction: six of eight RF ammo variants — EMP, Fusion,
Nuclear, Phased Plasma, Proton, Titanium Sabot — have NO blueprint
type anywhere, and the synced LP-offer catalog sells the finished
ammo directly (5,000-round lots, zero ammo-BPC offers) — so their
honest read is an LP-store acquisition, not a plain market one.
Market-only rows therefore carry their acquisition path: "LP store"
when the synced offer catalog holds the type (the capability ladder's
own LP branch — an offer with lp_cost ≥ 1), "Market" otherwise.

The parse is the in-game "Copy to Clipboard" dialect (EFT format):
`[Ship, Fit Name]` header — fit names may carry brackets and commas,
so the ship name ends at the FIRST comma — `[Empty <slot> slot]`
markers skipped, `/offline` suffixes stripped (state is not a build
input), `xN` quantity suffixes on drones/cargo lines, and
module-charge pairs where the charge becomes its own cargo item (the
same reading the in-game import gives). Unresolvable names — typos,
mutated-item details — flag into `unknown`, never dropped silently;
the resolve is exact-match against the SDE's published type names,
the same names the game exports.
"""

import re
from dataclasses import dataclass, field

from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.industry import recipe_headers


class EftParseError(ValueError):
    """Malformed fit text — the message is the paste box's feedback."""


@dataclass
class FitItem:
    """One parsed fit line (or charge): a type name and its quantity."""

    type_name: str
    qty: int


@dataclass
class ParsedFit:
    """The parse result: the header's ship and fit name plus every
    item line. Grouping by type happens at decomposition, not here —
    the parse stays line-faithful (7 gun lines are 7 items)."""

    ship_type_name: str
    fit_name: str
    items: list[FitItem]


@dataclass
class FitTarget:
    """One grouped, classified fit item. `count` is per-fit quantity ×
    fit count — the member plan's units. `blueprint_name` is the
    derived producer (the planner's commodity-first sub-line); None on
    market-only rows. `acquire_via` is the market-only row's
    acquisition path — "LP store" when the synced offer catalog holds
    the type, "Market" otherwise; None on buildable rows (the
    blueprint's own origin is the plan-time gate's story)."""

    type_id: int
    name: str
    blueprint_name: str | None
    per_fit_qty: int
    count: int
    is_ship: bool = False
    acquire_via: str | None = None


@dataclass
class FitDecomposition:
    """The decomposition read's answer: buildable targets (the member
    plans), market-only rows (flagged, excluded — never plans), and
    unresolvable names (flagged, never dropped). The ship is a target
    like any other unless skip-ship dropped it. `skipped` holds the
    review's Build-checkbox skips (reshaped by
    `fitplans.apply_review_choices`): buildable targets unchecked at
    entry — untracked from an inputs perspective, still part of the
    fit's completion set."""

    ship_type_name: str
    fit_name: str
    fit_count: int
    skip_ship: bool
    ship: FitTarget | None
    targets: list[FitTarget]
    market_only: list[FitTarget]
    unknown: list[str]
    skipped: list[FitTarget] = field(default_factory=list)


_EMPTY_SLOT = re.compile(r"^\[Empty\b.*\]$")
_OFFLINE = re.compile(r"\s*/offline\s*$", re.IGNORECASE)
_QTY = re.compile(r"\s+[xX](\d+)$")


def parse_eft(fit_text: str) -> ParsedFit:
    """Parse an EFT-format fit. Pure: no DB, no name resolution —
    every line's name resolves (or flags) at decomposition. Raises
    EftParseError when the text carries no `[Ship, Fit Name]`
    header."""
    lines = [line.strip() for line in fit_text.splitlines()]
    header_index = next((i for i, line in enumerate(lines) if line), None)
    if header_index is None:
        raise EftParseError(
            "The fit is empty — paste an EFT export "
            "([Ship, Fit Name] plus its module and cargo lines)."
        )
    header = lines[header_index]
    if not (header.startswith("[") and header.endswith("]")):
        raise EftParseError(
            f"The first line must be the [Ship, Fit Name] header — got “{header}”."
        )
    ship_name, _, fit_name = header[1:-1].strip().partition(",")
    ship_name = ship_name.strip()
    fit_name = fit_name.strip()
    if not ship_name:
        raise EftParseError("The header names no ship — expected [Ship, Fit Name].")
    items: list[FitItem] = []
    for raw in lines[header_index + 1 :]:
        if not raw or _EMPTY_SLOT.match(raw):
            continue
        line = _OFFLINE.sub("", raw).strip()
        if not line or _EMPTY_SLOT.match(line):
            continue
        qty = 1
        qty_match = _QTY.search(line)
        if qty_match:
            qty = int(qty_match.group(1))
            line = line[: qty_match.start()].rstrip()
        # A comma on an item line is the module-charge pair: the charge
        # rides its module (one per module — the in-game import reads
        # it into cargo; EVE type names never carry commas).
        for part in line.split(",") if "," in line else (line,):
            name = part.strip()
            if name:
                items.append(FitItem(type_name=name, qty=qty))
    return ParsedFit(ship_type_name=ship_name, fit_name=fit_name, items=items)


async def _resolve_type_names(db: AsyncSession, names: list[str]) -> dict[str, int]:
    """Exact-match resolution of type names against the SDE's
    published types (the names the game exports). Duplicate names
    resolve deterministically to the lowest type id. The universe
    fallback follows the catalog read's coalesce (sde first, ESI
    universe names second)."""
    if not names:
        return {}
    rows = (
        await db.execute(
            text(
                """
                SELECT coalesce(t.typeName, u.name) AS name, t.typeID AS id
                FROM sde_invTypes t
                LEFT JOIN universe_types u ON u.type_id = t.typeID
                WHERE coalesce(t.typeName, u.name) IN :names
                  AND t.published = 1
                ORDER BY t.typeID
                """
            ).bindparams(bindparam("names", expanding=True)),
            {"names": list(names)},
        )
    ).all()
    resolved: dict[str, int] = {}
    for name, type_id in rows:
        resolved.setdefault(name, type_id)
    return resolved


async def _lp_offered_types(db: AsyncSession, type_ids: list[int]) -> set[int]:
    """Types the synced LP-offer catalog carries — the capability
    ladder's own LP branch (an offer with lp_cost ≥ 1 is an LP-store
    acquisition path). M15's snapshot: ESI's public loyalty route,
    replaced wholesale per sync, so the read is always the live store
    set."""
    if not type_ids:
        return set()
    rows = (
        await db.execute(
            text(
                """
                SELECT DISTINCT type_id FROM lp_offers
                WHERE type_id IN :type_ids AND lp_cost >= 1
                """
            ).bindparams(bindparam("type_ids", expanding=True)),
            {"type_ids": list(type_ids)},
        )
    ).all()
    return {row[0] for row in rows}


async def decompose_fit(
    db: AsyncSession,
    fit: ParsedFit,
    *,
    fit_count: int,
    skip_ship: bool = False,
) -> FitDecomposition:
    """Group, count, and classify a parsed fit. The ship named in the
    header is a target like any other item (the header "carries" one
    of it); skip-ship drops it entirely — the owner's scope call, so
    the hull simply isn't a member. Market-only rows (resolved types
    with no producing blueprint) stay in the answer, flagged for the
    review surface, but never join `targets` — the batch export
    creates member plans from `targets` alone. Market-only rows carry
    their acquisition path (`acquire_via`): the LP store where the
    synced offer catalog holds the type, the market otherwise."""
    if fit_count < 1:
        raise ValueError("fit_count must be at least 1")
    names = {fit.ship_type_name}
    for item in fit.items:
        names.add(item.type_name)
    resolved = await _resolve_type_names(db, sorted(names))

    # The ship rides the item stream as one unit so grouping treats it
    # like any other line (a fit that also lists the hull in cargo
    # groups with the header's).
    entries = [FitItem(type_name=fit.ship_type_name, qty=1)] + fit.items
    per_fit: dict[int, int] = {}
    canonical: dict[int, str] = {}
    unknown: list[str] = []
    seen_unknown: set[str] = set()
    for item in entries:
        type_id = resolved.get(item.type_name)
        if type_id is None:
            if item.type_name not in seen_unknown:
                seen_unknown.add(item.type_name)
                unknown.append(item.type_name)
            continue
        per_fit[type_id] = per_fit.get(type_id, 0) + item.qty
        canonical.setdefault(type_id, item.type_name)

    headers = await recipe_headers(db, list(per_fit))
    # Market-only rows carry their acquisition path (the Republic
    # Fleet direction): the synced offer catalog names the types the
    # LP stores sell directly — never a plain market read where
    # loyalty is the real path.
    lp_types = await _lp_offered_types(
        db, [type_id for type_id in per_fit if type_id not in headers]
    )
    ship_id = resolved.get(fit.ship_type_name)

    def build(type_id: int) -> FitTarget:
        header = headers.get(type_id)
        return FitTarget(
            type_id=type_id,
            name=canonical[type_id],
            blueprint_name=header.blueprint_name if header else None,
            per_fit_qty=per_fit[type_id],
            count=per_fit[type_id] * fit_count,
            is_ship=(type_id == ship_id),
            acquire_via=(
                None if header else ("LP store" if type_id in lp_types else "Market")
            ),
        )

    targets: list[FitTarget] = []
    market_only: list[FitTarget] = []
    for type_id in per_fit:
        (targets if type_id in headers else market_only).append(build(type_id))
    targets.sort(key=lambda t: (not t.is_ship, t.name.lower()))
    market_only.sort(key=lambda t: (not t.is_ship, t.name.lower()))
    if skip_ship:
        targets = [t for t in targets if not t.is_ship]
        market_only = [t for t in market_only if not t.is_ship]
    ship = next((t for t in targets + market_only if t.is_ship), None)
    return FitDecomposition(
        ship_type_name=fit.ship_type_name,
        fit_name=fit.fit_name,
        fit_count=fit_count,
        skip_ship=skip_ship,
        ship=ship,
        targets=targets,
        market_only=market_only,
        unknown=unknown,
    )
