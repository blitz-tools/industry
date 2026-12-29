"""The wallet surfaces' query layer (M16): DB-pure reads for the
/corp/wallets browser — division balance cards with labels (the
divisions scope names them; NULL falls back to "Division N", division
1 = Master by game rule), and the filtered, paginated journal table
with counterparty labels (rostered characters join through the
characters table, corporations through the universe cache the journal
sync fills; everything else degrades to #<id>).

The automatic job association (slice 2): industry fee entries carry
the Job ID in context_id, so a live three-way join — journal ⋈
industry_jobs ⋈ the CURRENT build_plan_jobs claims — attributes
actual install cost per plan. The association is DERIVED, never
stored: claims are wholesale-rewritten every refresh
(_rewrite_job_claims), so a stored fee→plan row would go stale the
moment a claim moves; deriving through the live claims keeps fees
following their jobs automatically. Association is opt-in per division
(the reconcile flag) with the baseline cutoff dismissing history —
owner direction 2026-12-06.

The curated half (slice 3): reference-less expenses and revenues
(multibuy purchases, material contracts, sales of plan outputs)
associate through explicit per-entry tags — one review row per entry
(`tagged` to a plan, or `dismissed`), reversible by deleting it. The
realized ledger composes both halves per plan.

The flow chart (slice 2c): revenue/expense/net bucketed over time
(adaptive granularity) with the SVG geometry computed here — the
template renders exactly these slots, never math.

Page renders never touch ESI."""

import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import asc, bindparam, delete, func, select, text
from sqlalchemy import desc as sql_desc
from sqlalchemy.ext.asyncio import AsyncSession

from .db import utc_now
from .esi.assets import OWNER_CORPORATION
from .models import (
    BuildPlan,
    BuildPlanFee,
    BuildPlanJob,
    BuildPlanMaterial,
    BuildPlanNode,
    Character,
    CorpMarketOrder,
    IndustryJob,
    UniverseCorporation,
    UniverseLocation,
    WalletBalance,
    WalletDivision,
    WalletEntryTag,
    WalletJournal,
    WalletTransaction,
)

# Division 1 is the Master wallet by game rule — the label ESI reports
# is a corp rename; the fallback states the meaning.
MASTER_DIVISION = 1


@dataclass(frozen=True)
class DivisionCard:
    """One division's balance card: the snapshot's balance, the config
    row's label (or the numbered fallback), and the reconciliation
    opt-in + baseline cutoff (the config form's state)."""

    division: int
    label: str
    balance: float
    reconcile: bool
    baseline_at: datetime | None
    # The config form's date-input value (YYYY-MM-DD; None renders
    # empty — no baseline).
    baseline_date: str | None


@dataclass(frozen=True)
class JournalRow:
    """One journal row for the browser table. `counterparty_label` is
    the party that is not the corporation itself ("Internal" when both
    sides are corp divisions); `division_label` shares the card
    fallback; `context_label` names the entry's job association when
    its context_id joins a synced industry job ("Job <id>", plus the
    claiming plan's name when one holds the claim — the derived
    association surfacing where the ledger reads it). `tag_state` /
    `tag_plan_name` carry the curated review row; `taggable` marks the
    rows the tagging flow offers (no review row, reconciled division
    past its baseline, not job-linked)."""

    entry_id: int
    date: datetime
    division: int
    division_label: str
    ref_type: str
    description: str
    reason: str | None
    amount: float
    balance: float
    context_id: int | None
    counterparty_label: str
    context_label: str | None
    tag_state: str | None = None
    tag_plan_name: str | None = None
    taggable: bool = False
    # The market record the journal lacks (owner direction
    # 2026-12-14): the entry's transactions join via journal_ref_id —
    # each carries item name, quantity, and unit price. One entry may
    # join several (a batched escrow release); None means no
    # transaction joins (fees, contracts, transfers — the non-market
    # rows).
    tx_items: list[tuple[str, int, float]] | None = None


def division_label(division: int, name: str | None) -> str:
    """The display label: the corp-renamed name when the divisions
    scope provided one, else the numbered fallback."""
    if name:
        return name
    if division == MASTER_DIVISION:
        return "Division 1 — Master"
    return f"Division {division}"


async def wallet_divisions_view(
    db: AsyncSession, corporation_id: int
) -> list[DivisionCard]:
    """One card per division seen in the balances snapshot or the
    config table (either can lead: a config row the balances haven't
    reported yet still renders, a balance without config falls back to
    the numbered label)."""
    balances = {
        row.division: row.balance
        for row in (
            await db.execute(
                select(WalletBalance).where(
                    WalletBalance.owner_type == OWNER_CORPORATION,
                    WalletBalance.owner_id == corporation_id,
                )
            )
        ).scalars()
    }
    configs = {
        row.division: row
        for row in (
            await db.execute(
                select(WalletDivision).where(
                    WalletDivision.owner_type == OWNER_CORPORATION,
                    WalletDivision.owner_id == corporation_id,
                )
            )
        ).scalars()
    }
    return [
        DivisionCard(
            division=division,
            label=division_label(
                division, configs[division].name if division in configs else None
            ),
            balance=balances.get(division, 0.0),
            reconcile=configs[division].reconcile if division in configs else False,
            baseline_at=(
                configs[division].baseline_at if division in configs else None
            ),
            baseline_date=(
                configs[division].baseline_at.strftime("%Y-%m-%d")
                if division in configs and configs[division].baseline_at
                else None
            ),
        )
        for division in sorted(set(balances) | set(configs))
    ]


async def _entry_transaction_rows(
    db: AsyncSession,
    owner_type: str,
    owner_id: int,
    entries: list,
) -> dict[tuple[int, int], list[tuple[int, int, int, float]]]:
    """The two-stage transaction join, the market record's core (owner
    direction 2026-12-14): per-entry matched transaction rows keyed
    (division, entry id) → (transaction_id, type_id, quantity,
    unit_price) — the rich core the item lines (_entry_transaction_lines,
    names applied on top) and the tag-first sold attribution's
    ownership map (tagged_transaction_plans) both project, so every
    surface reads one join.

    The primary join keys the transaction's journal_ref_id —
    buys land it on their escrow release rows. The fallback (owner
    direction 2026-12-15) covers the sell side: ESI points a SELL
    transaction's journal_ref_id at a journal row that never exists
    in the corp journal (live 2026-12-15: 5 of 79 transactions dangle
    this way), so a market_transaction row the primary join missed
    matches its transaction on division + timestamp + amount instead
    (proceeds are quantity × unit_price, taxes ride separate rows),
    signed by the buy/sell flag. A UNIQUE match attributes; an
    ambiguous one stays out — never a guess. Entries without either
    match key nothing — the caller reads nothing (fees, contracts,
    transfers).

    #494: each matched row carries the transaction's `location_id`
    — where the trade executed — so the campaign-where aggregation
    reads the same join every other surface does (one attribution,
    every reader).
    """
    if not entries:
        return {}
    tx_rows = (
        await db.execute(
            select(
                WalletTransaction.transaction_id,
                WalletTransaction.division,
                WalletTransaction.journal_ref_id,
                WalletTransaction.type_id,
                WalletTransaction.quantity,
                WalletTransaction.unit_price,
                WalletTransaction.location_id,
            ).where(
                WalletTransaction.owner_type == owner_type,
                WalletTransaction.owner_id == owner_id,
                WalletTransaction.journal_ref_id.in_(
                    [e.entry_id for e in entries]
                ),
            )
        )
    ).all()
    raw: dict[tuple[int, int], list[tuple[int, int, int, float, int | None]]] = {}
    matched_tx: set[int] = set()
    for tx_id, division, entry_id, type_id, quantity, unit_price, location_id in tx_rows:
        matched_tx.add(tx_id)
        raw.setdefault((division, int(entry_id or 0)), []).append(
            (tx_id, type_id, quantity, unit_price, location_id)
        )
    # The sell-side fallback: unmatched market_transaction rows
    # only — taxes, fees, and escrow releases are not item-bearing
    # trades, and anything the primary join already matched keeps
    # its attribution.
    fallback = [
        entry
        for entry in entries
        if entry.ref_type == "market_transaction"
        and (entry.division, entry.entry_id) not in raw
    ]
    if fallback:
        query = select(
            WalletTransaction.transaction_id,
            WalletTransaction.division,
            WalletTransaction.date,
            WalletTransaction.type_id,
            WalletTransaction.is_buy,
            WalletTransaction.quantity,
            WalletTransaction.unit_price,
            WalletTransaction.location_id,
        ).where(
            WalletTransaction.owner_type == owner_type,
            WalletTransaction.owner_id == owner_id,
            WalletTransaction.date.in_({entry.date for entry in fallback}),
        )
        if matched_tx:
            query = query.where(
                ~WalletTransaction.transaction_id.in_(matched_tx)
            )
        candidates = (await db.execute(query)).all()
        for entry in fallback:
            fits = [
                candidate
                for candidate in candidates
                if candidate.division == entry.division
                and candidate.date == entry.date
                # Sell proceeds are positive, buy costs negative —
                # the flag and the sign must agree.
                and candidate.is_buy == (entry.amount < 0)
                and math.isclose(
                    abs(entry.amount),
                    candidate.quantity * candidate.unit_price,
                    abs_tol=0.005,
                )
            ]
            if len(fits) == 1:
                tx_id, _, _, type_id, _, quantity, unit_price, location_id = fits[0]
                matched_tx.add(tx_id)
                raw.setdefault((entry.division, entry.entry_id), []).append(
                    (tx_id, type_id, quantity, unit_price, location_id)
                )
    return raw


async def _entry_transaction_lines(
    db: AsyncSession,
    owner_type: str,
    owner_id: int,
    entries: list,
) -> dict[tuple[int, int], list[tuple[int, int, float]]]:
    """The market record's item lines: _entry_transaction_rows
    projected to (type_id, quantity, unit_price) — the SOLD type the
    per-item attribution reads (#363), names applied by
    _entry_transactions on top."""
    return {
        key: [
            (type_id, quantity, unit_price)
            for _tx_id, type_id, quantity, unit_price, _location_id in rows
        ]
        for key, rows in (
            await _entry_transaction_rows(db, owner_type, owner_id, entries)
        ).items()
    }


async def _entry_transactions(
    db: AsyncSession,
    owner_type: str,
    owner_id: int,
    entries: list,
) -> dict[tuple[int, int], list[tuple[str, int, float]]]:
    """The market record joining wallet entries (owner direction
    2026-12-14): per-entry item lines (name, quantity, unit price),
    names resolved in one batch — _entry_transaction_lines with the
    names applied. The shared read behind the wallet journal's, the
    realized ledger's, and the tag-offers' Item columns — one join,
    three surfaces, no drift."""
    return await _apply_tx_names(
        db, await _entry_transaction_lines(db, owner_type, owner_id, entries)
    )


async def _apply_tx_names(
    db: AsyncSession,
    raw: dict[tuple[int, int], list[tuple[int, int, float]]],
) -> dict[tuple[int, int], list[tuple[str, int, float]]]:
    """The transactions join's display half: the raw (type id,
    quantity, unit price) lines name-resolved in one batch. Split out
    so a caller holding the raw lines (the tag offers' likely-related
    pass) resolves names without re-querying the join."""
    if not raw:
        return {}
    type_ids = {type_id for lines in raw.values() for type_id, _, _ in lines}
    tx_names: dict[int, str] = {}
    if type_ids:
        tx_names = dict(
            (
                await db.execute(
                    text(
                        "SELECT typeID, typeName FROM sde_invTypes"
                        " WHERE typeID IN :ids"
                    ).bindparams(bindparam("ids", sorted(type_ids), expanding=True))
                )
            ).all()
        )
    return {
        key: [
            (tx_names.get(type_id, f"#{type_id}"), quantity, unit_price)
            for type_id, quantity, unit_price in lines
        ]
        for key, lines in raw.items()
    }


async def tagged_transaction_plans(
    db: AsyncSession, owner_type: str, owner_id: int
) -> dict[int, int]:
    """The tag-first sold attribution's ownership map (owner direction
    2026-12-22, the live plan-7 case: a successor drafted while the
    predecessor still sells — "association matters"):
    transaction_id → plan_id for every transaction whose journal
    entry carries a tagged REVENUE claim — the ledger's explicit
    sale-to-plan association. The sold-count surfaces read it to
    attribute each tagged sale to its plan alone; the campaign-window
    heuristic keeps the untagged residue. The revenue kind is the
    claim (an expense tag carries fees, never units); dismissed or
    untagged entries key nothing. Built on _entry_transaction_rows —
    the same join the ledger's Item column reads, so the sold bar and
    the ledger never disagree about which entry a transaction belongs
    to."""
    entries = (
        await db.execute(
            select(
                WalletEntryTag.plan_id,
                WalletJournal.division,
                WalletJournal.entry_id,
                WalletJournal.ref_type,
                WalletJournal.date,
                WalletJournal.amount,
            )
            .join(
                WalletJournal,
                (WalletJournal.owner_type == WalletEntryTag.owner_type)
                & (WalletJournal.owner_id == WalletEntryTag.owner_id)
                & (WalletJournal.division == WalletEntryTag.division)
                & (WalletJournal.entry_id == WalletEntryTag.entry_id),
            )
            .where(
                WalletEntryTag.owner_type == owner_type,
                WalletEntryTag.owner_id == owner_id,
                WalletEntryTag.state == "tagged",
                WalletEntryTag.kind == "revenue",
                WalletEntryTag.plan_id.is_not(None),
            )
        )
    ).all()
    if not entries:
        return {}
    raw = await _entry_transaction_rows(db, owner_type, owner_id, entries)
    ownership: dict[int, int] = {}
    for entry in entries:
        for tx_id, _type_id, _quantity, _unit_price, _location_id in raw.get(
            (entry.division, entry.entry_id), []
        ):
            ownership[tx_id] = entry.plan_id
    return ownership


@dataclass(frozen=True)
class ObservedMarketRates:
    """One market's observed drag for one type (owner direction
    2026-12-23, the break-even readout): the rates the corporation
    actually paid there, read from the wallet's own record — never a
    formula guess. None on a rate with no observations (the honest
    absence: history predating the located-transaction column, or a
    market the corporation has not traded)."""

    sale_rate: float | None
    listing_rate: float | None


async def observed_market_rates(
    db: AsyncSession,
    corporation_id: int,
    location_id: int,
    type_id: int,
    *,
    window_days: int = 30,
) -> ObservedMarketRates:
    """The market's drag for the type, located and type-scoped (the
    break-even readout's rate source, owner direction 2026-12-23 —
    observed only, never derived from CCP's formulas):

    - **sale_rate** — the per-sale levy over proceeds: the located
      sell-side transactions of the type at the location, their
      transaction_tax entries paired on division + timestamp.
    - **listing_rate** — the placement levy over order value: the live
      sell orders of the type at the location issued inside the
      window, with their brokers_fee + market_provider_tax pairs
      matched on the issue stamp (division + timestamp). Expired and
      sold-out orders drop out of the numerator and the denominator
      together — their fees match no live order, self-consistent. A
      stamp shared by several orders, or matched by no complete pair,
      stays out — never a guess; modification fees charge without an
      order row and stay out too (the read is the placement drag).
    """
    since = utc_now() - timedelta(days=window_days)

    # The sale half: located sales of the type at the market.
    sales = (
        await db.execute(
            select(
                WalletTransaction.division,
                WalletTransaction.date,
                WalletTransaction.quantity,
                WalletTransaction.unit_price,
            ).where(
                WalletTransaction.owner_type == OWNER_CORPORATION,
                WalletTransaction.owner_id == corporation_id,
                WalletTransaction.type_id == type_id,
                WalletTransaction.is_buy.is_(False),
                WalletTransaction.location_id == location_id,
                WalletTransaction.date >= since,
            )
        )
    ).all()
    sale_rate = None
    if sales:
        proceeds = sum(row.quantity * row.unit_price for row in sales)
        stamps = {(row.division, row.date) for row in sales}
        tax_rows = (
            await db.execute(
                select(
                    WalletJournal.division,
                    WalletJournal.date,
                    WalletJournal.amount,
                ).where(
                    WalletJournal.owner_type == OWNER_CORPORATION,
                    WalletJournal.owner_id == corporation_id,
                    WalletJournal.ref_type == "transaction_tax",
                    WalletJournal.date >= since,
                )
            )
        ).all()
        tax = sum(
            abs(row.amount) for row in tax_rows if (row.division, row.date) in stamps
        )
        if proceeds > 0 and tax > 0:
            sale_rate = tax / proceeds

    # The listing half: live orders of the type at the market, placed
    # in the window, with their placement fee pairs.
    orders = (
        await db.execute(
            select(
                CorpMarketOrder.wallet_division,
                CorpMarketOrder.issued,
                CorpMarketOrder.price,
                CorpMarketOrder.volume_total,
            ).where(
                CorpMarketOrder.owner_type == OWNER_CORPORATION,
                CorpMarketOrder.owner_id == corporation_id,
                CorpMarketOrder.type_id == type_id,
                CorpMarketOrder.is_buy_order.is_(False),
                CorpMarketOrder.location_id == location_id,
                CorpMarketOrder.issued >= since,
            )
        )
    ).all()
    listing_rate = None
    if orders:
        fee_rows = (
            await db.execute(
                select(
                    WalletJournal.division,
                    WalletJournal.date,
                    WalletJournal.ref_type,
                    WalletJournal.amount,
                ).where(
                    WalletJournal.owner_type == OWNER_CORPORATION,
                    WalletJournal.owner_id == corporation_id,
                    WalletJournal.ref_type.in_(
                        ("brokers_fee", "market_provider_tax")
                    ),
                    WalletJournal.date >= since,
                )
            )
        ).all()
        fees_by_stamp: dict[tuple[int, datetime], dict[str, float]] = {}
        for row in fee_rows:
            fees_by_stamp.setdefault((row.division, row.date), {})[
                row.ref_type
            ] = abs(row.amount)
        stamp_counts: dict[tuple[int, datetime], int] = {}
        for row in orders:
            key = (row.wallet_division, row.issued)
            stamp_counts[key] = stamp_counts.get(key, 0) + 1
        order_value = 0.0
        fee_total = 0.0
        for row in orders:
            key = (row.wallet_division, row.issued)
            pair = fees_by_stamp.get(key)
            if not pair or stamp_counts[key] != 1:
                continue
            order_value += row.price * row.volume_total
            fee_total += sum(pair.values())
        if order_value > 0:
            listing_rate = fee_total / order_value
    return ObservedMarketRates(sale_rate=sale_rate, listing_rate=listing_rate)


def _line_share(
    lines: list[tuple[int, int, float]], entry_amount: float
) -> dict[int, float]:
    """One entry's signed amount split across its transaction lines
    (#363): proceeds allocate proportionally to each line's
    quantity × unit price (a multi-item sale divides by value, never
    by count). Types repeating across lines sum their shares."""
    total = sum(quantity * unit_price for _type_id, quantity, unit_price in lines)
    if total <= 0:
        return {}
    shares: dict[int, float] = {}
    for type_id, quantity, unit_price in lines:
        share = entry_amount * (quantity * unit_price) / total
        shares[type_id] = shares.get(type_id, 0.0) + share
    return shares


def _journal_counterparty(
    first: int | None,
    second: int | None,
    corporation_id: int,
    known: dict[int, str],
) -> str:
    """The party that is not the corporation itself; "Internal" when
    both sides are corp divisions — the counterparty rule the journal
    browser and the realized ledger share."""
    if first is not None and first != corporation_id:
        return known.get(first, f"#{first}")
    if second is not None and second != corporation_id:
        return known.get(second, f"#{second}")
    return "Internal"


def _labels_from_configs(configs: dict[int, WalletDivision]) -> dict[int, str]:
    """The per-division display labels over the config rows (the
    corp-renamed names, the numbered fallback otherwise) — one
    implementation shared by every journal-row surface, so a division
    reads identically on the wallet browser, the ledger, and the tag
    offers."""
    return {
        division: division_label(division, config.name)
        for division, config in configs.items()
    }


async def _division_labels(
    db: AsyncSession, owner_type: str, owner_id: int
) -> dict[int, str]:
    """The division labels for a ledger surface that has no other
    need of the config rows (the realized ledger, the tag offers)."""
    configs = {
        row.division: row
        for row in (
            await db.execute(
                select(WalletDivision).where(
                    WalletDivision.owner_type == owner_type,
                    WalletDivision.owner_id == owner_id,
                )
            )
        ).scalars()
    }
    return _labels_from_configs(configs)


async def _party_labels(
    db: AsyncSession, party_ids: set[int]
) -> dict[int, str]:
    """The counterparty label cache: rostered characters join through
    the characters table, corporations through the universe cache the
    journal sync fills; everything else degrades to #<id> at render
    (the caller's fallback). Shared by the journal browser and the
    realized ledger's rows."""
    known: dict[int, str] = {}
    if not party_ids:
        return known
    known.update(
        {
            character.character_id: character.name
            for character in (
                await db.execute(
                    select(Character).where(
                        Character.character_id.in_(party_ids)
                    )
                )
            ).scalars()
        }
    )
    known.update(
        {
            corp.corporation_id: corp.name
            for corp in (
                await db.execute(
                    select(UniverseCorporation).where(
                        UniverseCorporation.corporation_id.in_(party_ids)
                    )
                )
            ).scalars()
        }
    )
    return known


async def wallet_journal_page(
    db: AsyncSession,
    corporation_id: int,
    *,
    division: int | None = None,
    direction: str | None = None,
    association: str | None = None,
    page: int = 1,
    page_size: int = 50,
    sort: str | None = None,
    desc: bool = False,
) -> tuple[list[JournalRow], int, int]:
    """One page of the corporation's journal, newest first, filtered by
    division, amount direction ("expense" = negative, "revenue" =
    positive), and job association ("job" = context_id joins a synced
    industry job, "unlinked" = it doesn't — the join is the
    association gate). Counterparty, division, and job-context labels
    resolve per page (bounded id lookups, never per-row queries).
    `sort` picks a whitelisted column with `desc` for the direction
    (the blueprints-page precedent); nulls always sort last."""
    conditions = [
        WalletJournal.owner_type == OWNER_CORPORATION,
        WalletJournal.owner_id == corporation_id,
    ]
    if division is not None:
        conditions.append(WalletJournal.division == division)
    if direction == "expense":
        conditions.append(WalletJournal.amount < 0)
    elif direction == "revenue":
        conditions.append(WalletJournal.amount > 0)
    if association in ("job", "unlinked"):
        # The subquery of synced job ids: an entry is job-linked when
        # its context_id joins one (the same gate the fee association
        # reads).
        known_jobs = select(IndustryJob.job_id)
        if association == "job":
            conditions.append(WalletJournal.context_id.in_(known_jobs))
        else:
            conditions.append(
                ~WalletJournal.context_id.in_(known_jobs)
                | WalletJournal.context_id.is_(None)
            )

    total = (
        await db.execute(
            select(func.count()).select_from(WalletJournal).where(*conditions)
        )
    ).scalar()
    used_page = max(1, page)
    # The sortable columns (the blueprints-page whitelist rule). Dates
    # and amounts start newest/biggest first; division/ref type A→Z.
    sort_columns = {
        "date": WalletJournal.date,
        "division": WalletJournal.division,
        "ref": WalletJournal.ref_type,
        "amount": WalletJournal.amount,
        "balance": WalletJournal.balance,
    }
    order = [WalletJournal.date.desc(), WalletJournal.entry_id.desc()]
    if sort in sort_columns:
        column = sort_columns[sort]
        direction = (
            sql_desc(column) if desc else asc(column)
        ).nulls_last()
        # The entry id breaks ties; the default's date leg drops when
        # date itself is the sorted column.
        tiebreak = [WalletJournal.entry_id.desc()] if sort == "date" else order
        order = [direction, *tiebreak]
    rows = (
        (
            await db.execute(
                select(WalletJournal)
                .where(*conditions)
                .order_by(*order)
                .offset((used_page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )

    configs = {
        row.division: row
        for row in (
            await db.execute(
                select(WalletDivision).where(
                    WalletDivision.owner_type == OWNER_CORPORATION,
                    WalletDivision.owner_id == corporation_id,
                )
            )
        ).scalars()
    }
    labels = _labels_from_configs(configs)

    # Counterparty ids for this page: the party that is not the corp.
    party_ids = set()
    for row in rows:
        for party_id in (row.first_party_id, row.second_party_id):
            if party_id is not None and party_id != corporation_id:
                party_ids.add(party_id)
    known = await _party_labels(db, party_ids)

    def _counterparty(row: WalletJournal) -> str:
        return _journal_counterparty(
            row.first_party_id, row.second_party_id, corporation_id, known
        )

    # Job-context labels for this page: the context ids that join a
    # synced industry job, with the claiming plan's name when one
    # holds the claim (the derived association, read live).
    context_ids = {
        row.context_id for row in rows if row.context_id is not None
    }
    context_labels: dict[int, str] = {}
    if context_ids:
        claimed = (
            await db.execute(
                select(
                    BuildPlanJob.job_id,
                    BuildPlan.name,
                )
                .join(BuildPlan, BuildPlan.id == BuildPlanJob.plan_id)
                .where(BuildPlanJob.job_id.in_(context_ids))
            )
        ).all()
        plans_by_job: dict[int, str] = {}
        for job_id, plan_name in claimed:
            plans_by_job.setdefault(job_id, plan_name)
        joined_jobs = set(
            (
                await db.execute(
                    select(IndustryJob.job_id).where(
                        IndustryJob.job_id.in_(context_ids)
                    )
                )
            ).scalars()
        )
        for job_id in joined_jobs:
            plan_name = plans_by_job.get(job_id)
            context_labels[job_id] = (
                f"Job {job_id} · {plan_name}"
                if plan_name
                else f"Job {job_id}"
            )

    # Review rows for this page (the curated half's state), with the
    # tagged plan's name.
    page_entry_ids = [row.entry_id for row in rows]
    tags: dict[tuple[int, int], tuple[WalletEntryTag, str | None]] = {}
    if page_entry_ids:
        tag_rows = (
            await db.execute(
                select(WalletEntryTag, BuildPlan.name)
                .outerjoin(
                    BuildPlan, BuildPlan.id == WalletEntryTag.plan_id
                )
                .where(
                    WalletEntryTag.owner_type == OWNER_CORPORATION,
                    WalletEntryTag.owner_id == corporation_id,
                    WalletEntryTag.state == "tagged",
                    WalletEntryTag.entry_id.in_(page_entry_ids),
                )
            )
        ).all()
        tags = {
            (tag.division, tag.entry_id): (tag, plan_name)
            for tag, plan_name in tag_rows
        }
        dismissed_keys = set(
            (
                await db.execute(
                    select(
                        WalletEntryTag.division, WalletEntryTag.entry_id
                    ).where(
                        WalletEntryTag.owner_type == OWNER_CORPORATION,
                        WalletEntryTag.owner_id == corporation_id,
                        WalletEntryTag.state == "dismissed",
                        WalletEntryTag.entry_id.in_(page_entry_ids),
                    )
                )
            ).all()
        )
    else:
        dismissed_keys = set()

    # The market record per page row (owner direction 2026-12-14): the
    # shared transactions join — the Item column's data.
    tx_items = await _entry_transactions(
        db,
        OWNER_CORPORATION,
        corporation_id,
        rows,
    )

    def _taggable(row) -> bool:
        config = configs.get(row.division)
        if config is None or not config.reconcile:
            return False
        if config.baseline_at is not None and row.date <= config.baseline_at:
            return False
        if row.context_id is not None and row.context_id in context_labels:
            return False  # job-linked — it associates automatically
        return (row.division, row.entry_id) not in dismissed_keys

    page_rows = []
    for row in rows:
        tag, plan_name = tags.get((row.division, row.entry_id), (None, None))
        context_label = (
            context_labels.get(row.context_id)
            if row.context_id is not None
            else None
        )
        page_rows.append(
            JournalRow(
                entry_id=row.entry_id,
                date=row.date,
                division=row.division,
                division_label=labels.get(
                    row.division, division_label(row.division, None)
                ),
                ref_type=row.ref_type,
                description=row.description,
                reason=row.reason,
                amount=row.amount,
                balance=row.balance,
                tx_items=tx_items.get((row.division, row.entry_id)),
                context_id=row.context_id,
                counterparty_label=_counterparty(row),
                context_label=context_label,
                tag_state=(
                    tag.state
                    if tag is not None
                    else ("dismissed"
                          if (row.division, row.entry_id) in dismissed_keys
                          else None)
                ),
                tag_plan_name=plan_name,
                taggable=_taggable(row),
            )
        )
    return page_rows, total or 0, used_page


# The journal ref types whose entries are industry fees. These carry
# the Job ID in context_id (live-verified 2026-12-06: the
# manufacturing + industry_job_tax pairs for jobs 679092770/837/893,
# copying fees alongside). The context_id→industry_jobs join is the
# authoritative association gate; this set is the defensive pre-filter
# — a non-fee entry whose context_id collides with a job id (a
# withdrawal citing a character id in the job-id range, say) never
# associates. A missing activity fee is a table edit.
JOB_FEE_REF_TYPES = frozenset(
    {
        "manufacturing",
        "industry_job_tax",
        "copying",
        "invention",
        "reactions",
    }
)


@dataclass(frozen=True)
class JobFeeRow:
    """One fee entry associated to a plan claim: the entry's facts plus
    the job and the claiming plan/node it attributes to. Job ids are
    globally unique, so the industry_jobs join matches any owner row
    (a member-installed corp job syncs under both the corporation and
    the installer's character key; each claimed row attributes)."""

    entry_id: int
    division: int
    date: datetime
    ref_type: str
    amount: float
    job_id: int
    plan_id: int
    node_id: int


def _fee_candidates_query():
    """The capture pass's read (owner direction 2026-12-23): every fee
    entry of a reconcile-enabled division joined to its industry job
    (context_id = job id), LEFT-JOINed to the live claim and its plan.
    The BASELINE no longer gates fee association (a claimed job's fee
    is a mechanical expense, never curation noise; the cutoff keeps
    gating the curated/review surfaces only). Claimless rows flow too:
    the durable output-location signal attributes fee entries whose
    claims departed — a plan completed before its wallet sync landed
    the fees (live 2026-12-23: a ~23h backfill after a restart) once
    lost them forever. The context_id→industry_jobs join is the
    authoritative association gate; JOB_FEE_REF_TYPES is the defensive
    pre-filter — a non-fee entry whose context_id collides with a job
    id (a withdrawal citing a character id in the job-id range, say)
    never associates. A missing activity fee is a table edit."""
    return (
        select(
            WalletJournal.owner_id.label("wallet_owner_id"),
            WalletJournal.division,
            WalletJournal.entry_id,
            WalletJournal.date,
            WalletJournal.ref_type,
            WalletJournal.amount,
            IndustryJob.job_id,
            BuildPlanJob.plan_id.label("claim_plan_id"),
            BuildPlanJob.node_id.label("claim_node_id"),
            BuildPlan.corporation_id.label("claim_corp_id"),
        )
        .select_from(WalletJournal)
        .join(
            WalletDivision,
            (WalletDivision.owner_type == WalletJournal.owner_type)
            & (WalletDivision.owner_id == WalletJournal.owner_id)
            & (WalletDivision.division == WalletJournal.division),
        )
        .join(IndustryJob, IndustryJob.job_id == WalletJournal.context_id)
        .outerjoin(
            BuildPlanJob,
            (BuildPlanJob.owner_type == IndustryJob.owner_type)
            & (BuildPlanJob.owner_id == IndustryJob.owner_id)
            & (BuildPlanJob.job_id == IndustryJob.job_id),
        )
        .outerjoin(BuildPlan, BuildPlan.id == BuildPlanJob.plan_id)
        .where(
            WalletJournal.owner_type == OWNER_CORPORATION,
            WalletJournal.ref_type.in_(JOB_FEE_REF_TYPES),
            WalletDivision.reconcile.is_(True),
        )
    )


async def capture_plan_fees(
    db: AsyncSession,
    output_attribution: dict[int, tuple[int, int, int]] | None = None,
) -> int:
    """#394's durable capture: every fee entry that joins a claimed job
    lands as the plan's expense record, once — the delta write, so a
    quiet tick costs one SELECT and nothing else. The capture rides
    every claims pass (the tick's, the activation paths'), so a fee
    associates within minutes of the wallet sync landing it and stays
    associated after the claims themselves leave at completion. The
    unique constraint is the wallet entry: re-running never duplicates.

    The attribution rules (owner direction 2026-12-23, the live plan-7
    case — the job's own synced facts are durable; sightings and claim
    shifts are not):

    - **The output location outranks everything**
      (`output_attribution`, computed by plans.delivered_job_attribution
      over plans of ANY status): a job delivering into a plan's
      claimed home container attributes to that plan, and MAY
      re-attribute an existing capture that disagrees — the signal is
      the job telling us who it ran for, correcting what the
      heuristic walk mis-attributed (two overlapping plans of one
      type). It also captures claimless entries (the late-landing
      window: a plan completed before its fees landed).
    - **The live claim walk fills the gaps** (jobs without an output
      location, the claiming plan's own corporation wallet) and never
      moves an existing capture — a post-completion claim shift
      cannot rewrite history.
    - **Neither signal**: the existing capture stands — the
      post-completion durability #394 was built for."""
    rows = (await db.execute(_fee_candidates_query())).all()
    if not rows:
        return 0
    # One row per wallet entry: the industry_jobs join can duplicate
    # (a member-installed corp job syncs under both the corporation
    # and the installer's character key), and a claim rides any of
    # them — keep the claimed copy.
    by_entry: dict[tuple[int, int, int], Any] = {}
    for row in rows:
        key = (row.wallet_owner_id, row.division, row.entry_id)
        prior = by_entry.get(key)
        if prior is None or (
            prior.claim_plan_id is None and row.claim_plan_id is not None
        ):
            by_entry[key] = row
    existing = {
        (row.wallet_owner_id, row.division, row.entry_id): row
        for row in (
            await db.execute(
                select(BuildPlanFee).where(
                    BuildPlanFee.wallet_owner_type == OWNER_CORPORATION
                )
            )
        ).scalars()
    }
    signal_map = output_attribution or {}
    changed = 0
    for key, row in by_entry.items():
        signal = signal_map.get(row.job_id)
        if signal is not None and signal[2] == row.wallet_owner_id:
            plan_id, node_id, _corporation_id = signal
            fee = existing.get(key)
            if fee is None:
                db.add(_fee_capture(row, plan_id, node_id))
                changed += 1
            elif (
                (fee.plan_id, fee.node_id) != (plan_id, node_id)
                or fee.job_id != row.job_id
            ):
                fee.plan_id, fee.node_id, fee.job_id = plan_id, node_id, row.job_id
                changed += 1
            continue
        # The claim walk: inserts only, never moves (the write-once
        # rule for the heuristic class).
        if (
            row.claim_plan_id is not None
            and row.claim_corp_id == row.wallet_owner_id
            and key not in existing
        ):
            db.add(_fee_capture(row, row.claim_plan_id, row.claim_node_id))
            changed += 1
    return changed


def _fee_capture(row, plan_id: int, node_id: int) -> BuildPlanFee:
    """One capture row from a candidate row and its attribution."""
    return BuildPlanFee(
        plan_id=plan_id,
        node_id=node_id,
        job_id=row.job_id,
        wallet_owner_type=OWNER_CORPORATION,
        wallet_owner_id=row.wallet_owner_id,
        division=row.division,
        entry_id=row.entry_id,
        date=row.date,
        ref_type=row.ref_type,
        amount=row.amount,
    )


async def job_fee_entries(
    db: AsyncSession, corporation_id: int
) -> list[JobFeeRow]:
    """Every fee entry captured against a plan claim (#394's durable
    read — the capture pass is the writer, this is the reader): the
    automatic association as a record, so archived and finished plans
    keep their install costs and the analytics curves stay whole. Fees
    for jobs no plan claims were never captured and stay out (they
    surface in the browser as job-linked, no plan claim)."""
    rows = (
        await db.execute(
            select(BuildPlanFee)
            .where(
                BuildPlanFee.wallet_owner_type == OWNER_CORPORATION,
                BuildPlanFee.wallet_owner_id == corporation_id,
            )
            .order_by(BuildPlanFee.date.desc(), BuildPlanFee.entry_id)
        )
    ).scalars().all()
    return [
        JobFeeRow(
            entry_id=row.entry_id,
            division=row.division,
            date=row.date,
            ref_type=row.ref_type,
            amount=row.amount,
            job_id=row.job_id,
            plan_id=row.plan_id,
            node_id=row.node_id,
        )
        for row in rows
    ]


async def plan_install_actuals(
    db: AsyncSession, plan: BuildPlan
) -> dict:
    """The plan's actual install cost from the CAPTURED fee record
    (#394): fee entries whose jobs the plan claimed, written once by
    the capture pass and durable past the claims' own departure at
    completion — the money-forward half reads the same figures whether
    the plan is building, selling, or archived. Amounts are signed
    expenses, so actual = −Σ amount; the facility tax paid to a
    third-party structure owner counts too (exactly the tax the
    structure registry models). `claimed_jobs` reads the MAXIMUM of
    the live claim count and the captured job count — live while the
    plan builds (fees land behind claims), the captured record once
    the claims leave (the "n of m jobs' fees recorded" denominator
    never reads 0 against fees that exist). A plan with no corporation
    reads zeroed, never None — absence of data and absence of fees
    render the same."""
    actuals = {
        "actual_total": 0.0,
        "entry_count": 0,
        "fee_jobs": 0,
        "claimed_jobs": 0,
        "per_node": {},
    }
    claimed = (
        await db.execute(
            select(BuildPlanJob).where(BuildPlanJob.plan_id == plan.id)
        )
    ).scalars().all()
    actuals["claimed_jobs"] = len(claimed)
    corporation_id = plan.corporation_id
    if corporation_id is None:
        return actuals

    fees = (
        await db.execute(
            select(BuildPlanFee)
            .where(
                BuildPlanFee.wallet_owner_type == OWNER_CORPORATION,
                BuildPlanFee.wallet_owner_id == corporation_id,
                BuildPlanFee.plan_id == plan.id,
            )
            .order_by(BuildPlanFee.date, BuildPlanFee.entry_id)
        )
    ).scalars().all()
    if not fees and not claimed:
        return actuals

    per_node: dict[int, dict] = {}
    jobs: set[int] = set()
    total = 0.0
    for row in fees:
        total += row.amount
        jobs.add(row.job_id)
        node = per_node.setdefault(
            row.node_id, {"actual": 0.0, "jobs": set(), "entries": 0}
        )
        node["actual"] += row.amount
        node["jobs"].add(row.job_id)
        node["entries"] += 1
    actuals["actual_total"] = -total
    actuals["entry_count"] = len(fees)
    actuals["fee_jobs"] = len(jobs)
    actuals["claimed_jobs"] = max(actuals["claimed_jobs"], len(jobs))
    actuals["per_node"] = {
        node_id: {
            "actual": -node["actual"],
            "jobs": len(node["jobs"]),
            "entries": node["entries"],
        }
        for node_id, node in per_node.items()
    }
    return actuals


# --- The flow chart (slice 2c) -------------------------------------------------
#
# Revenue and expenses as mirrored columns around the zero baseline
# (the diverging form — polarity is the data's job), the per-bucket net
# as a 2px line over them. Mark colors are CSS variables (style.css:
# darker steps of the app's green/pink/gold accents snapped into the
# dark-mode lightness band and validated with the dataviz palette
# checks, 2026-12-06); this module computes geometry only.


def _flow_bucket_key(day: date, size: str) -> date:
    """The bucket a day folds into: itself (day), its Monday-starting
    week (week), its month (month)."""
    if size == "day":
        return day
    if size == "week":
        return day - timedelta(days=day.weekday())
    return day.replace(day=1)


def _flow_series(
    rows: list[tuple[datetime, float]], window_days: int
) -> dict | None:
    """The shared windowing + bucketing behind the analytics page's
    two charts (the wallet's total movement and the plan-attributed
    P&L, owner direction 2026-12-15): (entry date, signed amount)
    pairs → the recent window measured back from the newest entry,
    adaptive granularity (daily through a 120-day span, weekly
    through 400, monthly beyond), and per-bucket revenue/expense/net
    from the signed amounts. None when the window holds nothing.

    The domain is always the FULL window (owner direction
    2026-12-17, the 30-day lock): every bucket from the window's
    start to the newest entry renders, zero-filled where nothing
    landed — sparse data reads at its true position in the span,
    never stretched across the whole axis."""
    if not rows:
        return None
    rows = sorted(rows, key=lambda row: row[0])
    window_end = rows[-1][0].date()
    window_start = window_end - timedelta(days=window_days - 1)
    rows = [row for row in rows if row[0].date() >= window_start]
    if not rows:
        return None
    span_days = (window_end - window_start).days
    size = "day" if span_days <= 120 else ("week" if span_days <= 400 else "month")
    # The skeleton: every bucket key across the window, zero-filled.
    # Month keys step by calendar month (a fixed day-count can stall:
    # the 1st plus 28 days folds back to the same month key).
    cells: dict[date, list[float]] = {}
    if size == "month":
        year, month = window_start.year, window_start.month
        while date(year, month, 1) <= window_end:
            cells[date(year, month, 1)] = [0.0, 0.0]
            month += 1
            if month == 13:
                year, month = year + 1, 1
    else:
        key = _flow_bucket_key(window_start, size)
        step = 1 if size == "day" else 7
        while key <= window_end:
            cells[key] = [0.0, 0.0]
            key = key + timedelta(days=step)
    for entry_date, amount in rows:
        key = _flow_bucket_key(entry_date.date(), size)
        cell = cells.setdefault(key, [0.0, 0.0])
        if amount >= 0:
            cell[0] += amount
        else:
            cell[1] += -amount
    return {
        "size": size,
        "first": window_start,
        "last": window_end,
        "buckets": [
            {
                "key": key,
                "revenue": cell[0],
                "expense": cell[1],
                "net": cell[0] - cell[1],
            }
            for key, cell in sorted(cells.items())
        ],
    }


async def wallet_flow_series(
    db: AsyncSession,
    corporation_id: int,
    *,
    division: int | None = None,
    window_days: int = 30,
) -> dict | None:
    """Revenue/expense/net bucketed over the journal's recent window
    (30 days by default — the owner's 2026-12-17 lock — measured back
    from the newest entry and always spanning the full window, sparse
    data zero-filled at its true position; the chart is the wallet's
    raw cash-flow story, never gated by the reconciliation opt-in).
    Daily buckets through a 120-day span, weekly through 400, monthly
    beyond. None when no entries are held."""
    conditions = [
        WalletJournal.owner_type == OWNER_CORPORATION,
        WalletJournal.owner_id == corporation_id,
    ]
    if division is not None:
        conditions.append(WalletJournal.division == division)
    rows = (
        await db.execute(
            select(WalletJournal.date, WalletJournal.amount)
            .where(*conditions)
            .order_by(WalletJournal.date)
        )
    ).all()
    return _flow_series([(row.date, row.amount) for row in rows], window_days)


def _clean_step(value: float) -> float:
    """Round up to a 1/2/2.5/5 × 10^k axis tick at or above the value."""
    if value <= 0:
        return 0.0
    magnitude = 10 ** math.floor(math.log10(value))
    for step in (1, 2, 2.5, 5):
        if step * magnitude >= value:
            return step * magnitude
    return 10 * magnitude


def _axis_isk(value: float) -> str:
    """The axis/tick ISK form: compact, no symbol (the axis label
    carries the unit)."""
    magnitude = abs(value)
    for threshold, unit in ((1e12, "T"), (1e9, "B"), (1e6, "M")):
        if magnitude >= threshold:
            return f"{value / threshold:.1f}{unit}"
    if magnitude >= 1e3:
        return f"{value / 1e3:.0f}K"
    return f"{value:.0f}"


def _chart_isk(value: float) -> str:
    """The tooltip/end-label form: signed, compact, with the symbol
    (negatives carry their minus through _axis_isk)."""
    sign = "+" if value > 0 else ""
    return f"{sign}{_axis_isk(value)} Ƶ"


def _bar_path(x: float, y: float, w: float, h: float, *, rounded_top: bool) -> str:
    """A column with a 4px rounded data-end and a square baseline end
    (the mark spec); the radius collapses when the bar is too small
    to carry it."""
    r = min(4.0, w / 2, h) if h > 0 else 0.0
    if rounded_top:
        return (
            f"M{x:.1f},{y + h:.1f} L{x:.1f},{y + r:.1f} "
            f"Q{x:.1f},{y:.1f} {x + r:.1f},{y:.1f} "
            f"L{x + w - r:.1f},{y:.1f} "
            f"Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + r:.1f} "
            f"L{x + w:.1f},{y + h:.1f} Z"
        )
    return (
        f"M{x:.1f},{y:.1f} L{x + w:.1f},{y:.1f} "
        f"L{x + w:.1f},{y + h - r:.1f} "
        f"Q{x + w:.1f},{y + h:.1f} {x + w - r:.1f},{y + h:.1f} "
        f"L{x + r:.1f},{y + h:.1f} "
        f"Q{x:.1f},{y + h:.1f} {x:.1f},{y + h - r:.1f} Z"
    )


def wallet_flow_chart(series: dict) -> dict | None:
    """The flow chart's SVG geometry (pure — the template renders these
    slots, never math): revenue columns growing up from the zero
    baseline, expense columns down, the net line through the bucket
    centers with an end marker and end label. The baseline sits
    proportionally between the two peaks so neither side clips. None
    for a degenerate (all-zero) series."""
    buckets = series["buckets"]
    max_revenue = max((b["revenue"] for b in buckets), default=0.0)
    max_expense = max((b["expense"] for b in buckets), default=0.0)
    total = max_revenue + max_expense
    if total <= 0:
        return None

    # The compressed frame (owner direction 2026-12-17): the 30-day
    # lock densifies the columns on its own; the margins and type
    # shrink with them — smaller ticks (the CSS sizes ride the svg's
    # base), a thinner y-axis rail. The follow-up pass: taller plots
    # (170) with real headroom above (top 16) so the peak line and
    # its end label never clip the frame.
    width, height = 800.0, 170.0
    left, right, top, bottom = 38.0, 10.0, 16.0, 22.0
    plot_w = width - left - right
    plot_h = height - top - bottom
    baseline_y = top + plot_h * (max_revenue / total)

    def y_pos(value: float) -> float:
        # Signed: positive above the baseline, negative below.
        return baseline_y - (value / total) * plot_h

    n = len(buckets)
    band = plot_w / n
    # The candlestick share (owner direction 2026-12-17, the forex
    # look): each bar takes ~45% of its band — narrow columns with
    # real gaps between, never the near-touching slabs the full-band
    # width drew — capped so sparse charts don't grow monster bars.
    bar_w = min(14.0, max(2.0, band * 0.45))

    bars = []
    points = []
    hits = []
    for i, bucket in enumerate(buckets):
        center = left + band * i + band / 2
        x = center - bar_w / 2
        if bucket["revenue"] > 0:
            y = y_pos(bucket["revenue"])
            bars.append(
                {"d": _bar_path(x, y, bar_w, baseline_y - y, rounded_top=True),
                 "kind": "revenue"}
            )
        if bucket["expense"] > 0:
            y = baseline_y
            bars.append(
                {"d": _bar_path(x, y, bar_w, y_pos(-bucket["expense"]) - y,
                                rounded_top=False),
                 "kind": "expense"}
            )
        points.append((center, y_pos(bucket["net"])))
        hits.append(
            {
                "x": left + band * i,
                "w": band,
                "label": bucket["key"].strftime(
                    "%Y-%m-%d" if series["size"] != "month" else "%Y-%m"
                ),
                "revenue": _chart_isk(bucket["revenue"]),
                "expense": _chart_isk(bucket["expense"]),
                "net": _chart_isk(bucket["net"]),
            }
        )

    line_d = " ".join(
        f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(points)
    )
    end_x, end_y = points[-1]
    tick_top = _clean_step(max_revenue)
    tick_bottom = _clean_step(max_expense)
    # Evenly spaced ticks (the no-collision rule): roughly five labels
    # across the domain, never the last-two-adjacent collision the
    # {0, n-1, ...} set drew — the newest date rides the end label and
    # the hits, not a tick.
    x_tick_indexes = sorted(set(range(0, n, max(1, n // 5))))
    return {
        "width": int(width),
        "height": int(height),
        "left": left,
        "right": width - right,
        "top": top,
        "plot_bottom": height - bottom,
        "baseline_y": baseline_y,
        "size": series["size"],
        "bars": bars,
        "line_d": line_d,
        "end_x": end_x,
        "end_y": end_y,
        # The end label rides above the marker unless the line ends
        # near the plot's top edge.
        "end_dy": -8 if end_y > top + 18 else 16,
        "end_label": _chart_isk(buckets[-1]["net"]),
        # The axis ticks render only inside the frame (owner direction
        # 2026-12-17: the wallet flow's top grid line clipped when the
        # clean step overshot the data peak — an out-of-bounds tick is
        # dropped, never half-drawn). The zero baseline always renders.
        "y_ticks": [
            tick
            for tick in (
                {"y": baseline_y, "label": "0"},
                {
                    "y": y_pos(tick_top),
                    "label": _axis_isk(tick_top),
                },
                {
                    "y": y_pos(-tick_bottom),
                    "label": f"-{_axis_isk(tick_bottom)}",
                },
            )
            if tick["label"] == "0"
            or top + 2 <= tick["y"] <= height - bottom - 2
        ],
        "x_ticks": [
            {
                "x": left + band * i + band / 2,
                "label": buckets[i]["key"].strftime(
                    "%b %d" if series["size"] != "month" else "%b %Y"
                ),
            }
            for i in x_tick_indexes
        ],
        "hits": hits,
    }


# --- The curated tags and the realized ledger (slice 3) ------------------------


async def _entry_tag(
    db: AsyncSession, corporation_id: int, division: int, entry_id: int
) -> WalletEntryTag | None:
    """The review row for one entry (the entry key, not the surrogate
    id — the unique constraint is the lookup)."""
    return (
        await db.execute(
            select(WalletEntryTag).where(
                WalletEntryTag.owner_type == OWNER_CORPORATION,
                WalletEntryTag.owner_id == corporation_id,
                WalletEntryTag.division == division,
                WalletEntryTag.entry_id == entry_id,
            )
        )
    ).scalar_one_or_none()


async def tag_entry(
    db: AsyncSession,
    corporation_id: int,
    *,
    division: int,
    entry_id: int,
    plan_id: int,
    node_id: int | None = None,
    note: str | None = None,
) -> WalletEntryTag | None:
    """Associate a journal entry to a plan (the curated half): writes
    the review row with `kind` taken from the entry's amount sign.
    None when the entry doesn't exist or the plan is RETIRED (the
    route's validation) — abandoned plans' tags released at abandon
    (#387) and archived plans accept no new associations (the
    retirement rule), so neither takes a fresh tag. Re-tagging the
    same entry moves it — one entry, one plan."""
    entry = await db.get(
        WalletJournal,
        (OWNER_CORPORATION, corporation_id, division, entry_id),
    )
    if entry is None:
        return None
    plan = await db.get(BuildPlan, plan_id)
    if plan is None or plan.status in ("abandoned", "archived"):
        return None
    tag = await _entry_tag(db, corporation_id, division, entry_id)
    if tag is None:
        tag = WalletEntryTag(
            owner_type=OWNER_CORPORATION,
            owner_id=corporation_id,
            division=division,
            entry_id=entry_id,
        )
        db.add(tag)
    tag.state = "tagged"
    tag.plan_id = plan_id
    tag.node_id = node_id
    tag.kind = "revenue" if entry.amount >= 0 else "expense"
    tag.note = note
    await db.flush()
    return tag


async def untag_entry(
    db: AsyncSession, corporation_id: int, *, division: int, entry_id: int
) -> bool:
    """Remove an entry's review row — the reversible half of both
    tagging and dismissing (un-tag and un-dismiss are the same
    delete). True when a row was removed."""
    tag = await _entry_tag(db, corporation_id, division, entry_id)
    if tag is None:
        return False
    await db.delete(tag)
    await db.flush()
    return True


async def dismiss_entry(
    db: AsyncSession,
    corporation_id: int,
    *,
    division: int,
    entry_id: int,
    note: str | None = None,
) -> bool:
    """Mark an entry not-for-reconciliation: the review row with
    state="dismissed" and no plan. True when the entry exists."""
    entry = await db.get(
        WalletJournal,
        (OWNER_CORPORATION, corporation_id, division, entry_id),
    )
    if entry is None:
        return False
    tag = await _entry_tag(db, corporation_id, division, entry_id)
    if tag is None:
        tag = WalletEntryTag(
            owner_type=OWNER_CORPORATION,
            owner_id=corporation_id,
            division=division,
            entry_id=entry_id,
        )
        db.add(tag)
    tag.state = "dismissed"
    tag.plan_id = None
    tag.node_id = None
    tag.kind = None
    tag.note = note
    await db.flush()
    return True


@dataclass(frozen=True)
class TaggedEntryRow:
    """One tagged entry as the realized ledger renders it: the entry's
    facts plus the tag's attribution."""

    entry_id: int
    division: int
    division_label: str
    date: datetime
    ref_type: str
    description: str
    reason: str | None
    amount: float
    counterparty_label: str
    note: str | None
    node_id: int | None
    # The market record the journal lacks (owner direction 2026-12-14,
    # the realized-ledger twin of the wallet page's Item column): the
    # entry's transactions via journal_ref_id — item, quantity, unit
    # price. None on non-market rows.
    tx_items: list[tuple[str, int, float]] | None = None


async def _captured_fee_rows(
    db: AsyncSession, plan: BuildPlan
) -> list[dict]:
    """#548 (the owner's ledger-items find): the captured fee rows as
    the ledger's ITEMIZED install costs — the automatic association
    rendered beside the curated tags, the tile totals' own line items
    (the "N of M jobs' fees recorded" story made visible). The capture
    is the record (#394), so the rows carry no untag action and never
    re-associate; the journal join adds the entry's own facts (the
    description, the counterparty, the reason)."""
    rows = (
        await db.execute(
            select(BuildPlanFee, WalletJournal)
            .join(
                WalletJournal,
                (WalletJournal.owner_type == BuildPlanFee.wallet_owner_type)
                & (WalletJournal.owner_id == BuildPlanFee.wallet_owner_id)
                & (WalletJournal.division == BuildPlanFee.division)
                & (WalletJournal.entry_id == BuildPlanFee.entry_id),
            )
            .where(BuildPlanFee.plan_id == plan.id)
            .order_by(WalletJournal.date.desc(), BuildPlanFee.entry_id)
        )
    ).all()
    if not rows:
        return []
    corporation_id = plan.corporation_id
    party_ids = set()
    for _fee, journal in rows:
        for party_id in (journal.first_party_id, journal.second_party_id):
            if party_id is not None and party_id != corporation_id:
                party_ids.add(party_id)
    known = await _party_labels(db, party_ids)
    division_labels = await _division_labels(db, OWNER_CORPORATION, corporation_id)
    return [
        {
            "entry_id": journal.entry_id,
            "division": journal.division,
            "division_label": division_labels.get(
                journal.division, division_label(journal.division, None)
            ),
            "date": journal.date,
            "ref_type": journal.ref_type,
            "description": journal.description,
            "reason": journal.reason,
            "amount": journal.amount,
            "counterparty_label": _journal_counterparty(
                journal.first_party_id,
                journal.second_party_id,
                corporation_id,
                known,
            ),
            "note": None,
            "node_id": fee.node_id,
            "job_id": fee.job_id,
            "tx_items": None,
            "fee": True,
        }
        for fee, journal in rows
    ]


async def _tagged_entries(
    db: AsyncSession, plan_id: int, *, kind: str
) -> list[TaggedEntryRow]:
    rows = (
        await db.execute(
            select(
                WalletEntryTag.owner_type,
                WalletEntryTag.owner_id,
                WalletEntryTag.entry_id,
                WalletEntryTag.division,
                WalletEntryTag.note,
                WalletEntryTag.node_id,
                WalletJournal.date,
                WalletJournal.ref_type,
                WalletJournal.description,
                WalletJournal.reason,
                WalletJournal.amount,
                WalletJournal.first_party_id,
                WalletJournal.second_party_id,
            )
            .join(
                WalletJournal,
                (WalletJournal.owner_type == WalletEntryTag.owner_type)
                & (WalletJournal.owner_id == WalletEntryTag.owner_id)
                & (WalletJournal.division == WalletEntryTag.division)
                & (WalletJournal.entry_id == WalletEntryTag.entry_id),
            )
            .where(
                WalletEntryTag.plan_id == plan_id,
                WalletEntryTag.state == "tagged",
                WalletEntryTag.kind == kind,
            )
            .order_by(WalletJournal.date.desc(), WalletEntryTag.entry_id)
        )
    ).all()
    if not rows:
        return []
    # The market record per tagged row (owner direction 2026-12-14):
    # the shared transactions join — the wallet page's Item column,
    # twin surface. The rows carry the full entry facts so the
    # fallback's division + timestamp + amount match rides too.
    tx_items = await _entry_transactions(
        db,
        rows[0].owner_type,
        rows[0].owner_id,
        rows,
    )
    corporation_id = rows[0].owner_id
    party_ids = set()
    for row in rows:
        for party_id in (row.first_party_id, row.second_party_id):
            if party_id is not None and party_id != corporation_id:
                party_ids.add(party_id)
    known = await _party_labels(db, party_ids)
    division_labels = await _division_labels(
        db, rows[0].owner_type, corporation_id
    )
    return [
        TaggedEntryRow(
            entry_id=row.entry_id,
            division=row.division,
            division_label=division_labels.get(
                row.division, division_label(row.division, None)
            ),
            date=row.date,
            ref_type=row.ref_type,
            description=row.description,
            reason=row.reason,
            amount=row.amount,
            counterparty_label=_journal_counterparty(
                row.first_party_id, row.second_party_id,
                corporation_id, known,
            ),
            note=row.note,
            node_id=row.node_id,
            tx_items=tx_items.get((row.division, row.entry_id)),
        )
        for row in rows
    ]


async def _tagged_material_coverage(
    db: AsyncSession, plan: BuildPlan, expenses: list[TaggedEntryRow]
) -> dict[int, int]:
    """#555's follow-on (the owner's rule, 2026-12-28), generalized by
    #565: the raw materials the plan's TAGGED expense entries cover —
    the realized OVERRIDING the imputed estimate, per type, never
    double-counting. A tag naming an imputed subject's type covers its
    own quantity directly (minerals, ice, PI — every raw row the
    imputation walks); a tag naming a compressed ore covers the
    minerals its refined yield produces at the plan's own pinned
    context (the same refiner, rig, security, and implant the Ore
    tab's bill reads). Tags naming anything else cover nothing here —
    they are not the imputed line's subject (a covered type the
    imputation never walks is simply inert)."""
    if not expenses:
        return {}
    from .industry import MINERAL_IDS  # noqa: PLC0415 (the cycle break)

    lines_map = await _entry_transaction_lines(
        db, OWNER_CORPORATION, plan.corporation_id, expenses
    )
    covered: dict[int, int] = {}
    other_lines: dict[int, int] = {}
    for row in expenses:
        for type_id, qty, _price in lines_map.get(
            (row.division, row.entry_id), []
        ):
            if type_id in MINERAL_IDS:
                covered[type_id] = covered.get(type_id, 0) + qty
            else:
                other_lines[type_id] = other_lines.get(type_id, 0) + qty
    if not other_lines:
        return covered
    # The compressed ores among the tagged types feed the refined-yield
    # walk below; every other type covers its own quantity directly
    # (#565's generalization — the imputed line's subject is the plan's
    # raw rows, whatever they are, and the realized overrides the
    # estimate per type).
    from .industry import compressed_ore_catalog

    ore_catalog = {
        row.type_id: row for row in await compressed_ore_catalog(db)
    }
    ore_lines: dict[int, int] = {}
    for type_id, qty in other_lines.items():
        if type_id in ore_catalog:
            ore_lines[type_id] = qty
        else:
            covered[type_id] = covered.get(type_id, 0) + qty
    if not ore_lines:
        return covered
    # The ore tags' refined yield at the plan's own context.
    from .plans import (  # noqa: PLC0415 (the cycle break)
        _ore_refine_context,
        pinned_ore_view,
    )
    from .refinery import (
        SKILL_REPROCESSING,
        SKILL_REPROCESSING_EFFICIENCY,
        refine_rate,
    )

    ores = {
        type_id: ore_catalog[type_id] for type_id in ore_lines if type_id in ore_catalog
    }
    if not ores:
        return covered
    view = pinned_ore_view(plan)
    context = await _ore_refine_context(db, plan, view)
    levels = context["levels"]
    for type_id, qty in ore_lines.items():
        ore = ores.get(type_id)
        if ore is None:
            continue
        rate = refine_rate(
            reprocessing=levels.get(SKILL_REPROCESSING, 0),
            efficiency=levels.get(SKILL_REPROCESSING_EFFICIENCY, 0),
            ore_skill=levels.get(ore.skill_id, 0) if ore.skill_id else 0,
            rig=context["rig"],
            implant=view.implant,
            security=context["security"],
            structure_type=context["structure_type"],
        )
        for mineral, per_hundred in ore.yields.items():
            if mineral in MINERAL_IDS:
                covered[mineral] = covered.get(mineral, 0) + int(
                    qty * per_hundred * rate / 100
                )
    return covered


async def realized_ledger(
    db: AsyncSession, plan: BuildPlan, nodes: list[BuildPlanNode]
) -> dict:
    """The plan's realized P&L — the Market panel's realized ledger:
    the automatic install actuals plus the curated tags, composed per
    plan. `install_estimated` sums the nodes' pinned install math (the
    estimate the actuals validate); `net_realized` counts what has
    landed — revenue − install actual − tagged expenses. The estimated
    sell value stays the estimate until revenue is tagged; absence of
    data and absence of money render the same (zeroed, never None).
    The install half reads #394's CAPTURED fee record — durable past
    the claims' departure at completion, so the money-forward surfaces
    (sales, finished, archived alike) read the fees the jobs actually
    cost.

    An abandoned plan reads its PINNED SNAPSHOT (#387): abandon
    releases the curated tags, so the live composition would read the
    fees alone — the snapshot keeps the record's totals readable (total
    expenses vs realized gains, the owner's direction) with the entry
    lists honestly gone. Plans abandoned before the snapshot existed
    degrade to the live (empty) read."""
    if plan.abandoned_pnl_json:
        try:
            snap = json.loads(plan.abandoned_pnl_json)
        except ValueError:
            snap = None
        if snap is not None:
            snap_tagged = snap.get("tagged_expense_total", 0.0)
            snap_imputed = snap.get("imputed_expense_total", 0.0)
            return {
                "install_actual": snap.get("install_actual", 0.0),
                "install_estimated": snap.get("install_estimated", 0.0),
                "fee_jobs": snap.get("fee_jobs", 0),
                "claimed_jobs": snap.get("claimed_jobs", 0),
                "fees": [],
                "expenses": [],
                "revenue": [],
                "tagged_expense_total": snap_tagged,
                "tagged_revenue_total": snap.get("tagged_revenue_total", 0.0),
                "imputed_expense_total": snap_imputed,
                # #565: pre-#565 snapshots carry the parts — the sum
                # composes; new snapshots pin it (below).
                "expense_total": snap.get(
                    "expense_total", snap_tagged + snap_imputed
                ),
                "net_realized": snap.get("net_realized", 0.0),
                "abandoned": True,
            }
    actuals = await plan_install_actuals(db, plan)
    install_estimated = 0.0
    for node in nodes:
        try:
            total = json.loads(node.install_json).get("total")
        except (TypeError, ValueError):
            total = None
        if total is not None:
            install_estimated += total
    # #413's imputed cost line: move-marked requirements satisfy from
    # the staged buffer, and no wallet entry tags a container move — so
    # the plan's realized P&L carries them at the pinned buy market's
    # ask walk (as-if-purchased, the owner's 2026-12-20 rule). The ONE
    # move list is the acquisition rows' own flavor: every move marking
    # — a node's collapsed line, a raw terminator's flagged row, an
    # invention input's flagged row — lands as a MOVE_ACQUIRE row
    # (the export pin and the marking amend both guarantee it), so the
    # ledger walks the rows, never a per-surface re-derivation.
    # #549 extended the same convention to the ore-composed plan's raw
    # minerals (the owner's 2026-12-28 call: all raw minerals, as if
    # coming from buffer); #565 removes the composition gate — EVERY
    # plan's raw rows impute, raw materials accounting no matter what
    # (the owner's rule), the tags' per-type coverage netting below so
    # the realized overrides the estimate and nothing double-counts.
    # The basis re-derives at render from the live books; unpriceable
    # rows read zero (the ledger's zeroed convention), the estimate
    # side's degrade carrying the missing-price signal.
    imputed_expense_total = 0.0
    # MOVE_ACQUIRE rides a local import — plans imports wallet at module
    # level, so the constant flows through the cycle-break pattern.
    from .plans import MOVE_ACQUIRE  # noqa: PLC0415 (the cycle break)

    move_rows = list(
        
            (
                await db.execute(
                    select(BuildPlanMaterial).where(
                        BuildPlanMaterial.plan_id == plan.id,
                        BuildPlanMaterial.acquire_via == MOVE_ACQUIRE,
                    )
                )
            )
            .scalars()
            .all()
        
    )
    # #565: every plan's raw rows — the acquisition table's raw
    # terminators, minerals and everything else — join the imputation,
    # composition-independent (raw materials account no matter what;
    # the ask-walk average is the standing estimate when the tags
    # don't cover them). Move-marked rows keep their own walk above
    # (the explicit marking wins, never double-counted); purchase
    # lines stay out — their wallet entries are the tags' own account.
    move_rows.extend(
        
            (
                await db.execute(
                    select(BuildPlanMaterial).where(
                        BuildPlanMaterial.plan_id == plan.id,
                        BuildPlanMaterial.is_purchase_line.is_(False),
                        BuildPlanMaterial.acquire_via != MOVE_ACQUIRE,
                    )
                )
            )
            .scalars()
            .all()
        
    )
    # #548/#555: the tagged expenses read ONCE, before the imputed
    # walk — the walk's coverage netting and the totals below share
    # the one query.
    expenses = await _tagged_entries(db, plan.id, kind="expense")
    if move_rows:
        pin = json.loads(plan.buy_market_json or "null") or json.loads(
            plan.market_json or "null"
        )
        # The pin resolves to its walk (#554, the owner's analytics
        # gap find): the AUTO pin — every current plan's own shape —
        # rides the multi-hub cheapest ask walk (#490's engine, the
        # same walk the pickup bill and the economics run), a
        # specific hub pins its own book. The zeroed degrade stands
        # only when nothing resolves (no pin, no enabled hub, no
        # book) — the honest floor, never a guessed price.
        # #555's follow-on: the tagged purchases OVERRIDE the
        # estimate for the raw materials they cover — the demand nets
        # per type, the realized replacing the imputed, never
        # double-counting.
        covered = await _tagged_material_coverage(db, plan, expenses)
        demands: dict[int, int] = {}
        for row in move_rows:
            demand = row.required_qty
            if covered:
                demand = max(0, demand - covered.get(row.type_id, 0))
            if demand > 0:
                demands[row.type_id] = demands.get(row.type_id, 0) + demand
        quotes: dict[int, object] | None = None
        from .markets import AUTO_KIND, hub_rows

        if isinstance(pin, dict) and pin.get("kind") == AUTO_KIND:
            from .sourcing import chosen_quotes, multi_hub_buy_quotes

            enabled = [row for row in await hub_rows(db) if row.enabled]
            if enabled:
                sourced = await multi_hub_buy_quotes(db, enabled, demands)
                quotes = chosen_quotes(sourced)
        elif pin:
            from .markets import hub_buy_quotes

            hub = next(
                (row for row in await hub_rows(db) if row.id == pin.get("id")),
                None,
            )
            if hub is not None:
                quotes = await hub_buy_quotes(
                    db, hub.region_id, demands, location_id=hub.location_id
                )
        if quotes is not None:
            imputed_expense_total = sum(quote.total for quote in quotes.values())
    revenue = await _tagged_entries(db, plan.id, kind="revenue")
    # #548: the capture's own line items — the install actual's
    # itemization, rendered beside the curated tags.
    fees = await _captured_fee_rows(db, plan)
    tagged_expense_total = -sum(row.amount for row in expenses)
    tagged_revenue_total = sum(row.amount for row in revenue)
    return {
        "install_actual": actuals["actual_total"],
        "install_estimated": install_estimated,
        "fee_jobs": actuals["fee_jobs"],
        "claimed_jobs": actuals["claimed_jobs"],
        "fees": fees,
        "expenses": expenses,
        "revenue": revenue,
        "tagged_expense_total": tagged_expense_total,
        "tagged_revenue_total": tagged_revenue_total,
        # #413: the moved stock's as-if-purchased bill — no wallet
        # entry tags a move, so the P&L carries the assumption
        # explicitly, never as free inputs. #565 widens it to every
        # plan's raw rows: raw materials account no matter what, the
        # tags' coverage netted per type.
        "imputed_expense_total": imputed_expense_total,
        # #565: the expenses read that carries the raw-material
        # accounting — tagged plus imputed, the number every expenses
        # surface reads so revenue − expenses − install adds up to the
        # net.
        "expense_total": tagged_expense_total + imputed_expense_total,
        "net_realized": (
            tagged_revenue_total
            - actuals["actual_total"]
            - tagged_expense_total
            - imputed_expense_total
        ),
        "abandoned": False,
    }


# The snapshot's carried keys: the ledger's totals and counts — the
# rows themselves release, the aggregate record stays.
_ABANDON_SNAPSHOT_KEYS = (
    "install_actual",
    "install_estimated",
    "fee_jobs",
    "claimed_jobs",
    "tagged_expense_total",
    "tagged_revenue_total",
    "imputed_expense_total",
    "expense_total",
    "net_realized",
)


async def release_plan_ledger(db: AsyncSession, plan: BuildPlan) -> None:
    """The abandon action's ledger half (#387): pin the plan's realized
    P&L snapshot, then RELEASE its curated tags — the totals stay
    readable on the abandoned record (total expenses vs realized
    gains, the owner's direction) while every tagged entry frees for
    re-tagging elsewhere (a released entry tracks generally in the
    wallet again). Composes the ledger FIRST: the install actuals read
    the live job claims, which the abandon's claims delete (the
    caller's step, after this) would empty. The caller commits."""
    nodes = (
        (
            await db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )
    ledger = await realized_ledger(db, plan, list(nodes))
    plan.abandoned_pnl_json = json.dumps(
        {key: ledger[key] for key in _ABANDON_SNAPSHOT_KEYS}
    )
    await db.execute(
        delete(WalletEntryTag).where(WalletEntryTag.plan_id == plan.id)
    )


async def plan_traded_locations(db: AsyncSession, plan: BuildPlan) -> list[dict]:
    """#494 (the analytics campaign-where, #490's named follow-on):
    the plan's traded where — its tagged entries' transactions
    aggregated by location: spent per buy location (the expense
    tags' escrow releases), earned per sell location (the revenue
    tags' sales), the trade's quantity × price per location. The
    tag-first association owns the attribution — a transaction no
    tag claims never lands here (the drill-down's unattributed
    bucket is its own read, never guessed into a plan). NULL
    locations (history predating the located-transaction column,
    #458) read the unnamed bucket, never a guess. Sorted by the
    location's total traded, descending; empty when nothing
    traded."""
    if plan.corporation_id is None:
        return []
    entries = (
        await db.execute(
            select(
                WalletEntryTag.kind,
                WalletJournal.division,
                WalletJournal.entry_id,
                WalletJournal.ref_type,
                WalletJournal.amount,
                WalletJournal.date,
            )
            .join(
                WalletJournal,
                (WalletJournal.owner_type == WalletEntryTag.owner_type)
                & (WalletJournal.owner_id == WalletEntryTag.owner_id)
                & (WalletJournal.division == WalletEntryTag.division)
                & (WalletJournal.entry_id == WalletEntryTag.entry_id),
            )
            .where(
                WalletEntryTag.owner_type == OWNER_CORPORATION,
                WalletEntryTag.owner_id == plan.corporation_id,
                WalletEntryTag.state == "tagged",
                WalletEntryTag.plan_id == plan.id,
                WalletEntryTag.kind.in_(("revenue", "expense")),
            )
        )
    ).all()
    if not entries:
        return []
    raw = await _entry_transaction_rows(
        db, OWNER_CORPORATION, plan.corporation_id, entries
    )
    spent: dict[int | None, float] = {}
    earned: dict[int | None, float] = {}
    for entry in entries:
        bucket = earned if entry.kind == "revenue" else spent
        for _tx, _type, quantity, unit_price, location_id in raw.get(
            (entry.division, entry.entry_id), []
        ):
            bucket[location_id] = (
                bucket.get(location_id, 0.0) + quantity * unit_price
            )
    location_ids = {lid for lid in (*spent, *earned) if lid is not None}
    names: dict[int, str | None] = {}
    if location_ids:
        names = dict(
            (
                await db.execute(
                    select(
                        UniverseLocation.location_id,
                        UniverseLocation.name,
                    ).where(
                        UniverseLocation.location_id.in_(location_ids)
                    )
                )
            ).all()
        )
    rows = [
        {
            "location_id": location_id,
            "name": (
                names.get(location_id)
                if location_id is not None
                else None
            ),
            "spent": spent.get(location_id, 0.0),
            "earned": earned.get(location_id, 0.0),
        }
        for location_id in {*spent, *earned}
    ]
    rows.sort(key=lambda row: -(row["spent"] + row["earned"]))
    return rows


async def realized_plans_overview(db: AsyncSession) -> list[dict]:
    """The market analytics page's rows (M17): the ledger read
    cross-plan — one row per plan with any realized composition
    (claimed jobs, tagged expenses, or tagged revenue — the same
    non-empty condition the plan detail renders its ledger on).
    Archived plans JOIN the table: their rows are the historical
    record the dashboard exists to read (an archived plan was tagged
    out by design), and their P&L reads FINAL (#387 slice 5) —
    `tag_entry` refuses retired plans, so nothing lands on the record
    again and its net is the campaign's last word — while plans with
    nothing realized stay off — nothing to compare. An abandoned plan
    reads its PINNED snapshot (#387: its tags released at abandon, but
    the totals stay readable — total expenses vs realized gains, the
    owner's direction). Newest first; the row's drill-down link lands
    on the plan's own Market tab (the per-plan granularity's home,
    owner direction 2026-12-15)."""
    plans = (
        (
            await db.execute(
                select(BuildPlan).order_by(
                    BuildPlan.created_at.desc(), BuildPlan.id.desc()
                )
            )
        )
        .scalars()
        .all()
    )
    rows: list[dict] = []
    for plan in plans:
        nodes = (
            (
                await db.execute(
                    select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
                )
            )
            .scalars()
            .all()
        )
        ledger = await realized_ledger(db, plan, nodes)
        if not (
            ledger["claimed_jobs"] or ledger["expenses"] or ledger["revenue"]
        ):
            continue
        rows.append(
            {
                "plan": plan,
                "install_actual": ledger["install_actual"],
                "install_estimated": ledger["install_estimated"],
                "fee_jobs": ledger["fee_jobs"],
                "claimed_jobs": ledger["claimed_jobs"],
                "tagged_expense_total": ledger["tagged_expense_total"],
                "imputed_expense_total": ledger["imputed_expense_total"],
                # #565: the expenses read that carries the raw-material
                # accounting — tagged plus imputed, so the row adds up
                # (revenue − expenses − install = net).
                "expense_total": ledger["expense_total"],
                "tagged_revenue_total": ledger["tagged_revenue_total"],
                "net_realized": ledger["net_realized"],
                "entries": len(ledger["expenses"]) + len(ledger["revenue"]),
                # #494: the campaign-where — the plan's tagged
                # transactions aggregated by location.
                "traded_where": await plan_traded_locations(db, plan),
            }
        )
    return rows


async def realized_pl_series(
    db: AsyncSession, corporation_id: int, *, window_days: int = 30
) -> dict | None:
    """The plan-attributed P&L bucketed over time (M17's #362 slice,
    owner direction 2026-12-15): the realized ledger's two halves
    across every plan — the automatic install fees (`job_fee_entries`'
    read: the #394 captured record, durable past the claims' own
    departure, exactly the per-plan ledger's fee half) and the curated
    tags (expenses and revenue) — bucketed by each entry's journal date
    through the shared flow-series windowing (30 days by default — the
    owner's 2026-12-17 lock — measured back from the newest entry and
    always spanning the full window). Archived plans are the
    durable historical record here (their tags stay —
    the retirement); an abandoned plan's tags RELEASED at abandon
    (#387 — the entries track generally in the wallet again, and the
    abandoned record reads its pinned snapshot totals on the plan's
    own Market tab instead of this curve). The wallet flow chart's
    total-movement lens sits beside it on the analytics page; this is
    what the plans EARNED and BURNED. Dismissed entries never count.
    None when nothing is attributed."""
    fees = await job_fee_entries(db, corporation_id)
    rows: list[tuple[datetime, float]] = [
        (fee.date, fee.amount) for fee in fees
    ]
    tagged = (
        await db.execute(
            select(WalletJournal.date, WalletJournal.amount)
            .join(
                WalletEntryTag,
                (WalletEntryTag.owner_type == WalletJournal.owner_type)
                & (WalletEntryTag.owner_id == WalletJournal.owner_id)
                & (WalletEntryTag.division == WalletJournal.division)
                & (WalletEntryTag.entry_id == WalletJournal.entry_id),
            )
            .where(
                WalletEntryTag.owner_type == OWNER_CORPORATION,
                WalletEntryTag.owner_id == corporation_id,
                WalletEntryTag.state == "tagged",
            )
        )
    ).all()
    rows.extend((row.date, row.amount) for row in tagged)
    return _flow_series(rows, window_days)


async def _plan_bill_windows(
    db: AsyncSession, corporation_id: int
) -> list[tuple[int, str, frozenset[int], datetime, datetime | None]]:
    """#520: the buy-side matcher's plan facts — every taggable plan's
    acquisition-bill type ids and its buy window (export →
    completion; a buy after completion belongs to a successor
    campaign, the same window discipline the sold-count's campaign
    window reads). Move lines never match (nothing buys a move — the
    buffer owns them)."""
    # MOVE_ACQUIRE rides a local import — plans imports wallet at
    # module level, so the constant flows through the cycle-break
    # pattern.
    from .plans import MOVE_ACQUIRE  # noqa: PLC0415 (the cycle break)

    plans = (
        (
            await db.execute(
                select(BuildPlan)
                .where(
                    BuildPlan.corporation_id == corporation_id,
                    BuildPlan.status.not_in(("archived", "abandoned")),
                )
                .order_by(BuildPlan.created_at)
            )
        )
        .scalars()
        .all()
    )
    if not plans:
        return []
    rows = (
        await db.execute(
            select(
                BuildPlanMaterial.plan_id,
                BuildPlanMaterial.type_id,
            ).where(
                BuildPlanMaterial.plan_id.in_([p.id for p in plans]),
                BuildPlanMaterial.acquire_via != MOVE_ACQUIRE,
            )
        )
    ).all()
    bills: dict[int, set[int]] = {p.id: set() for p in plans}
    for plan_id, type_id in rows:
        bills[plan_id].add(type_id)
    return [
        (
            p.id,
            p.name,
            frozenset(bills[p.id]),
            p.approved_at or p.created_at,
            p.completed_at,
        )
        for p in plans
    ]


def buy_match_hint(
    entry,
    lines,
    plan,
    plan_facts: list[tuple[int, str, frozenset[int], datetime, datetime | None]],
) -> dict | None:
    """One offered expense entry's buy-side attribution read (#520,
    the plan-7/8 mis-tag incident's guard) — PURE. An entry with buy
    transaction lines matches a plan when every line's type sits in
    that plan's acquisition bill and the entry's date falls inside
    the plan's buy window. The hint names the relation to the VIEWING
    plan: "this" (the lines match its bill inside its window),
    "other" (they match another plan's — the offer flags where the
    evidence points, never silently; the incident's batch would have
    read plan 8's bill and window, not the panel it surfaced on), or
    None. #542 adds the PARTIAL tier: a mixed basket (some lines in
    the viewing plan's bill, some not, matching no plan whole) reads
    its overlap counts — in-window only, never beside a full match.

    The post-completion flag (the 2026-12-26 plan-8 find, scoped): it
    fires ONLY on the mis-tag hazard — a buy whose types sit in the
    VIEWING plan's own bill but post-date its completion (it looks
    like this plan's materials, and it is too late to be them). A
    buy matching another plan already names its destination (the
    flag is suppressed as redundant), and a buy unrelated to this
    plan's bill never warns — a completed plan's panel would
    otherwise badge every
    other campaign's purchases. Fees and taxes — no transaction
    lines — never warn: they legitimately land post-completion on
    the sell side."""
    if plan is None or entry.date is None or entry.amount >= 0 or not lines:
        return None
    matched: list[tuple[int, str]] = []
    for pid, name, bill, start, end in plan_facts:
        if entry.date < start:
            continue
        if end is not None and entry.date > end:
            continue
        if bill and all(type_id in bill for type_id, _qty, _price in lines):
            matched.append((pid, name))
    hint: dict = {}
    if matched:
        if any(pid == plan.id for pid, _name in matched):
            hint["relation"] = "this"
        else:
            hint["relation"] = "other"
            hint["names"] = [name for _pid, name in matched]
            return hint  # the destination named — no completion noise
    this_bill = next(
        (bill for pid, _n, bill, _s, _e in plan_facts if pid == plan.id),
        frozenset(),
    )
    if (
        not matched
        and plan.completed_at is not None
        and entry.date > plan.completed_at
        and any(type_id in this_bill for type_id, _qty, _price in lines)
    ):
        hint["post_completion"] = True
        return hint
    # #542's partial tier: a mixed basket — some lines in the viewing
    # plan's bill, some not, matching no one plan whole — finally
    # gets guidance. In-window only (a post-completion buy warned
    # above; a pre-window buy is not this plan's business), and
    # never beside a full match (the relation tiers own that read).
    if not matched and this_bill:
        this_window = next(
            ((start, end) for pid, _n, _b, start, end in plan_facts if pid == plan.id),
            (None, None),
        )
        start, end = this_window
        in_window = start is not None and entry.date >= start and (
            end is None or entry.date <= end
        )
        if in_window:
            overlap = sum(1 for type_id, _q, _p in lines if type_id in this_bill)
            if 0 < overlap < len(lines):
                hint["partial"] = (overlap, len(lines))
    return hint or None


async def recent_unassociated_entries(
    db: AsyncSession,
    corporation_id: int | None,
    *,
    limit: int = 20,
    plan: BuildPlan | None = None,
    page: int = 1,
) -> tuple[list[JournalRow], set[int], dict[int, dict], int]:
    """The tagging offers: entries with no review row, from
    reconcile-enabled divisions past their baseline, whose context_id
    joins no synced industry job (job fees associate automatically —
    tagging one would double-count). Newest first, bounded.

    #542's scope call: with a plan in hand the offers ride the plan's
    OWN buy window FLOOR — entries dated at or after its approval
    stamp (coalescing to created_at: purchases before the plan
    settled are never offered), no ceiling by design (a completed
    plan still offers its post-completion stragglers — the #520
    hazard warnings live on that panel) — paginated (`page`, `limit`
    per page), the fourth return the window's total for the pager.
    The plan's tab reads as THIS plan's untagged buys; a 15-item
    shopping run shows all of them across pages. Without a plan the
    pool stays the recent global one (page 1 only).

    With a plan (#387 slice 4, owner direction 2026-12-17), the
    second return is the LIKELY-RELATED set: offered entries whose
    wallet transactions sell the plan's TARGET type inside the
    campaign window — the same association discipline the burn-down
    reads (materials and incidental sales never match; sales before
    the export never match). Guidance, never a tag: the entries stay
    unassociated until a human tags them; the flag only marks where
    the transactions point.

    #520 (the plan-7/8 mis-tag incident) adds the third return: the
    attribution hints, entry id → {relation: this|partial,
    post_completion}. The BUY-side mirror of the likely-related set:
    an expense entry whose buy transactions match a plan's
    acquisition bill inside its buy window flags that plan — "this"
    when it is the viewing plan (a render-side no-op since #542's
    window scoping: the pool IS this plan's own buys, so the
    full-match read is the panel's default and carries no badge —
    the hint still computes it, the other-campaign filter reads it),
    "partial" when a mixed basket
    overlaps the viewing plan's bill without matching any one plan
    whole (#542: inputs plus a non-bill item in one transaction
    finally get guidance), and post_completion on buys dated after
    the viewing plan's completion (they belong to a successor
    campaign). #542's second scope call SUPERSEDES the "other"
    relation's display: a row matching another campaign's bill whole
    never offers on THIS plan's tab (it rides that campaign's own
    offers), so the wrong-panel mis-tag surface dies structurally —
    the hint still computes "other" (the filter reads it), but the
    offers never carry it. Guidance, never a tag.
    """
    if corporation_id is None:
        return [], set(), {}, 0
    # #542's window: with a plan, only entries dated after the plan's
    # floor are offered — the approval stamp, coalescing to
    # created_at: purchases before the plan settled are never
    # offered. NO ceiling by design (the owner's scope call was the
    # floor alone): a completed plan still offers its post-completion
    # stragglers — the #520 hazard warnings live on that panel, and a
    # hard close would starve them — and the buy-match hints carry
    # the completion ceiling themselves. Paginated against the
    # window's full count (the pager's total). Without a plan the
    # pool stays the bounded recent global one — one page, the total
    # its own length.
    window = (
        (plan.approved_at or plan.created_at) if plan is not None else None
    )
    job_linked = select(IndustryJob.job_id)
    base = (
        select(WalletJournal)
        .join(
            WalletDivision,
            (WalletDivision.owner_type == WalletJournal.owner_type)
            & (WalletDivision.owner_id == WalletJournal.owner_id)
            & (WalletDivision.division == WalletJournal.division),
        )
        .outerjoin(
            WalletEntryTag,
            (WalletEntryTag.owner_type == WalletJournal.owner_type)
            & (WalletEntryTag.owner_id == WalletJournal.owner_id)
            & (WalletEntryTag.division == WalletJournal.division)
            & (WalletEntryTag.entry_id == WalletJournal.entry_id),
        )
        .where(
            WalletJournal.owner_type == OWNER_CORPORATION,
            WalletJournal.owner_id == corporation_id,
            WalletDivision.reconcile.is_(True),
            (WalletDivision.baseline_at.is_(None))
            | (WalletJournal.date > WalletDivision.baseline_at),
            WalletEntryTag.id.is_(None),
            # NULL context (most entries) never matches an IN;
            # the explicit is_(None) keeps them in the offer
            # set — they are exactly the taggable ones.
            WalletJournal.context_id.is_(None)
            | ~WalletJournal.context_id.in_(job_linked),
        )
    )
    if window is not None:
        base = base.where(WalletJournal.date >= window)
    offset = (page - 1) * limit if page > 1 else 0
    # #542's second scope call (the owner's follow-up find): rows
    # whose evidence points WHOLE at another campaign never show on
    # this plan's tab — they ride THAT campaign's own offers (where
    # they read "likely this plan's inputs"), and the wrong-panel
    # mis-tag surface dies structurally (#520's guard, superseded:
    # the row never offers here, never tags from here). The filter
    # must run BEFORE the pagination slice, so the in-window rows
    # fetch whole, the hints run over them, and the page slices the
    # survivors — the pager's count is the plan's OWN pool. Without
    # a plan the bounded recent pool stays (page 1 only).
    rows = (
        (
            await db.execute(
                base.order_by(
                    WalletJournal.date.desc(), WalletJournal.entry_id.desc()
                )
                .offset(offset if window is None else 0)
                .limit(limit if window is None else None)
            )
        )
        .scalars()
        .all()
    )
    # The market record per offer row (owner direction 2026-12-14):
    # the shared transactions join — the tag offers get the same Item
    # column the journal and the ledger render. The RAW lines (type
    # ids, pre-name-resolution) feed the likely-related pass: one
    # query, both reads.
    raw = await _entry_transaction_lines(
        db, OWNER_CORPORATION, corporation_id, rows
    )
    likely: set[int] = set()
    hints: dict[int, dict] = {}
    if plan is not None:
        plan_facts = await _plan_bill_windows(db, corporation_id)
        by_key = {(row.division, row.entry_id): row for row in rows}
        for (division, entry_id), lines in raw.items():
            entry = by_key.get((division, entry_id))
            if entry is None or entry.date is None:
                continue
            # #520: the buy-side attribution read — the guidance the
            # incident's batch never had. It self-guards (buy-side
            # entries only) and runs BEFORE the viewing plan's window
            # skip: a buy predating this plan can still match
            # ANOTHER plan's bill — and #542's filter drops it from
            # THIS plan's offers whole (it rides the campaign whose
            # bill it matches, where it reads "likely this plan's
            # inputs").
            hint = buy_match_hint(entry, lines, plan, plan_facts)
            if hint is not None:
                hints[entry_id] = hint
            if entry.date < plan.created_at:
                continue
            if (
                entry.amount > 0
                and any(
                    type_id == plan.target_type_id
                    for type_id, _qty, _price in lines
                )
            ):
                likely.add(entry_id)
        # The other-campaign filter runs before the pagination slice:
        # the survivors are this plan's own pool (neutral rows, this
        # and partial matches, likely sales, the post-completion
        # warnings), the pager's count and pages over them alone. A
        # relation cannot be both "other" (buy-side) and a likely
        # sale (sell-side) — the amount's sign owns that split.
        other_only = {
            entry_id
            for entry_id, hint in hints.items()
            if hint.get("relation") == "other"
        }
        if other_only:
            rows = [row for row in rows if row.entry_id not in other_only]
            hints = {
                entry_id: hint
                for entry_id, hint in hints.items()
                if entry_id not in other_only
            }
        total = len(rows)
        rows = rows[offset : offset + limit]
    else:
        total = offset + len(rows)
    tx_items = await _apply_tx_names(db, raw)
    # The division labels resolve through the same configs read the
    # journal browser uses (owner direction 2026-12-15: the corp's
    # renamed names, not the numbered fallback — every journal-row
    # surface names a division identically), and the counterparty
    # through the shared party-label cache.
    labels = await _division_labels(db, OWNER_CORPORATION, corporation_id)
    party_ids = set()
    for row in rows:
        for party_id in (row.first_party_id, row.second_party_id):
            if party_id is not None and party_id != corporation_id:
                party_ids.add(party_id)
    known = await _party_labels(db, party_ids)
    offered = [
        JournalRow(
            entry_id=row.entry_id,
            date=row.date,
            division=row.division,
            division_label=labels.get(
                row.division, division_label(row.division, None)
            ),
            ref_type=row.ref_type,
            description=row.description,
            reason=row.reason,
            amount=row.amount,
            balance=row.balance,
            context_id=row.context_id,
            counterparty_label=_journal_counterparty(
                row.first_party_id,
                row.second_party_id,
                corporation_id,
                known,
            ),
            context_label=None,
            tx_items=tx_items.get((row.division, row.entry_id)),
        )
        for row in rows
    ]
    return offered, likely, hints, total


async def taggable_plans(db: AsyncSession) -> list[tuple[int, str, str]]:
    """The tag form's plan picker: every plan that can still receive
    tags (id, name, status), newest first — a draft is taggable too
    (its ledger reads what lands as it activates), and so are sales
    and finished plans (owner direction 2026-12-16: the sell-down and
    its final tagging — market taxes, fees, and sale income keep
    landing after the work ends — the realized ledger's revenue
    side). Abandoned plans never resurface (their tags released at
    abandon, #387); archived plans are retired by design — the
    tagging finished before the archive."""
    rows = (
        await db.execute(
            select(BuildPlan.id, BuildPlan.name, BuildPlan.status)
            .where(BuildPlan.status.not_in(("abandoned", "archived")))
            .order_by(BuildPlan.created_at.desc(), BuildPlan.id.desc())
        )
    ).all()
    return [(row.id, row.name, row.status) for row in rows]


async def per_item_view(db: AsyncSession, corporation_id: int) -> dict | None:
    """Type-level gains and losses across plans (#363, owner decisions
    of record 2026-12-16): which items the corporation EARNS isk
    building and which BURN it, feeding future build decisions.

    The attribution rule (the owner's settled combination):

    - **Costs attribute through the claims join** — each fee entry's
      job claims a plan node, and the node carries the type the job
      builds; curated expenses attribute the same way when a signal
      exists.
    - **Revenue**: the transactions join first (the market record
      names the SOLD type — the strongest signal, no tagging burden;
      a multi-line entry splits by line value through _line_share);
      a curated node tag stands in where no transaction matches; the
      plan's target type catches the residue (contract sales of the
      output).
    - **Expenses never fall back to the target type** (the owner's
      poison rule): without a transaction match or a node tag they
      roll into the plan-level unattributed bucket — visible on the
      table's footer, never in a type's row.

    Archived and abandoned plans are the historical record (their
    tagged entries and captured fees still attribute); dismissed
    entries never count (the read is state="tagged" only). None when
    nothing attributes."""
    fees = await job_fee_entries(db, corporation_id)
    tagged = (
        await db.execute(
            select(
                WalletEntryTag.plan_id,
                WalletEntryTag.node_id,
                WalletEntryTag.kind,
                WalletEntryTag.division,
                WalletEntryTag.entry_id,
                WalletJournal.ref_type,
                WalletJournal.date,
                WalletJournal.amount,
            )
            .join(
                WalletJournal,
                (WalletJournal.owner_type == WalletEntryTag.owner_type)
                & (WalletJournal.owner_id == WalletEntryTag.owner_id)
                & (WalletJournal.division == WalletEntryTag.division)
                & (WalletJournal.entry_id == WalletEntryTag.entry_id),
            )
            .where(
                WalletEntryTag.owner_type == OWNER_CORPORATION,
                WalletEntryTag.owner_id == corporation_id,
                WalletEntryTag.state == "tagged",
            )
        )
    ).all()
    if not fees and not tagged:
        return None

    # The node → type map (the claims join's target) and the plan →
    # target map (the revenue fallback).
    node_rows = (
        await db.execute(
            select(
                BuildPlanNode.plan_id,
                BuildPlanNode.id,
                BuildPlanNode.type_id,
            )
        )
    ).all()
    node_type = {
        (row.plan_id, row.id): row.type_id for row in node_rows
    }
    plan_rows = (
        await db.execute(
            select(BuildPlan.id, BuildPlan.target_type_id)
        )
    ).all()
    plan_target = {row.id: row.target_type_id for row in plan_rows}

    # The transactions join over every tagged entry at once (one
    # query, the shared core — same primary join, same fallback).
    tx_lines = await _entry_transaction_lines(
        db, OWNER_CORPORATION, corporation_id, tagged
    )

    types: dict[int, dict] = {}
    unattributed = {"expenses": 0.0, "entries": 0}

    def _type_row(type_id: int) -> dict:
        return types.setdefault(
            type_id,
            {
                "type_id": type_id,
                "revenue": 0.0,
                "fees": 0.0,
                "expenses": 0.0,
                "sold": 0,
                "plans": set(),
            },
        )

    # The fee half: each fee attributes to its claimed node's type.
    for fee in fees:
        type_id = node_type.get((fee.plan_id, fee.node_id))
        if type_id is None:
            continue  # a claim whose node left the snapshot
        row = _type_row(type_id)
        row["fees"] += -fee.amount
        row["plans"].add(fee.plan_id)

    # The tag half: attribution precedence per the owner's rule.
    for (
        plan_id,
        node_id,
        kind,
        division,
        entry_id,
        _ref_type,
        _date,
        amount,
    ) in tagged:
        lines = tx_lines.get((division, entry_id))
        if lines:
            # The transactions join names the sold/bought types; the
            # entry's amount splits across the lines by value.
            for type_id, share in _line_share(lines, amount).items():
                row = _type_row(type_id)
                if kind == "revenue":
                    row["revenue"] += share
                    row["sold"] += sum(
                        quantity
                        for line_type, quantity, _price in lines
                        if line_type == type_id
                    )
                else:
                    row["expenses"] += -share
                row["plans"].add(plan_id)
            continue
        type_id = node_type.get((plan_id, node_id)) if node_id else None
        if type_id is None and kind == "revenue":
            # The target-type fallback: a revenue entry with no other
            # signal is most plausibly the output's sale.
            type_id = plan_target.get(plan_id)
        if type_id is None:
            # An expense without a signal never poisons a type — the
            # unattributed bucket (the owner's rule).
            if kind != "revenue":
                unattributed["expenses"] += -amount
                unattributed["entries"] += 1
            continue
        row = _type_row(type_id)
        if kind == "revenue":
            row["revenue"] += amount
        else:
            row["expenses"] += -amount
        row["plans"].add(plan_id)

    if not types:
        return (
            {"rows": [], "unattributed": unattributed}
            if unattributed["entries"]
            else None
        )
    names = dict(
        (
            await db.execute(
                text(
                    "SELECT typeID, typeName FROM sde_invTypes"
                    " WHERE typeID IN :ids"
                ).bindparams(
                    bindparam("ids", sorted(types), expanding=True)
                )
            )
        ).all()
    )
    rows = []
    for type_id, row in types.items():
        net = row["revenue"] - row["fees"] - row["expenses"]
        rows.append(
            {
                "type_id": type_id,
                "name": names.get(type_id, f"#{type_id}"),
                "revenue": row["revenue"],
                "fees": row["fees"],
                "expenses": row["expenses"],
                "net": net,
                "sold": row["sold"],
                "plans": len(row["plans"]),
            }
        )
    # The earns-first order (the burns sit at the bottom); sortable
    # columns land with #362's pattern.
    rows.sort(key=lambda row: (-row["net"], row["name"]))
    return {"rows": rows, "unattributed": unattributed}
