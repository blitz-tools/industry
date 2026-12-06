"""The wallet surfaces' query layer (M16): DB-pure reads for the
/corp/wallets browser — division balance cards with labels (the
divisions scope names them; NULL falls back to "Division N", division
1 = Master by game rule), and the filtered, paginated journal table
with counterparty labels (rostered characters join through the
characters table, corporations through the universe cache the journal
sync fills; everything else degrades to #<id>).

Reconciliation state — the per-entry tags, the division opt-in, the
baseline cutoff — rides the later slices; this module starts as the
read-only browser's data source. Page renders never touch ESI."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .esi.assets import OWNER_CORPORATION
from .models import (
    Character,
    UniverseCorporation,
    WalletBalance,
    WalletDivision,
    WalletJournal,
)

# Division 1 is the Master wallet by game rule — the label ESI reports
# is a corp rename; the fallback states the meaning.
MASTER_DIVISION = 1


@dataclass(frozen=True)
class DivisionCard:
    """One division's balance card: the snapshot's balance and the
    config row's label (or the numbered fallback)."""

    division: int
    label: str
    balance: float


@dataclass(frozen=True)
class JournalRow:
    """One journal row for the browser table. `counterparty_label` is
    the party that is not the corporation itself ("Internal" when both
    sides are corp divisions); `division_label` shares the card
    fallback."""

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
        )
        for division in sorted(set(balances) | set(configs))
    ]


async def wallet_journal_page(
    db: AsyncSession,
    corporation_id: int,
    *,
    division: int | None = None,
    direction: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[JournalRow], int, int]:
    """One page of the corporation's journal, newest first, filtered by
    division and amount direction ("expense" = negative, "revenue" =
    positive). Counterparty and division labels resolve per page (two
    bounded id lookups, never per-row queries)."""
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

    total = (
        await db.execute(
            select(func.count()).select_from(WalletJournal).where(*conditions)
        )
    ).scalar()
    used_page = max(1, page)
    rows = (
        (
            await db.execute(
                select(WalletJournal)
                .where(*conditions)
                .order_by(
                    WalletJournal.date.desc(), WalletJournal.entry_id.desc()
                )
                .offset((used_page - 1) * page_size)
                .limit(page_size)
            )
        )
        .scalars()
        .all()
    )

    labels = {
        row.division: division_label(
            row.division,
            row.name,
        )
        for row in (
            await db.execute(
                select(WalletDivision).where(
                    WalletDivision.owner_type == OWNER_CORPORATION,
                    WalletDivision.owner_id == corporation_id,
                )
            )
        ).scalars()
    }

    # Counterparty ids for this page: the party that is not the corp.
    party_ids = set()
    for row in rows:
        for party_id in (row.first_party_id, row.second_party_id):
            if party_id is not None and party_id != corporation_id:
                party_ids.add(party_id)
    known: dict[int, str] = {}
    if party_ids:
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

    def _counterparty(row: WalletJournal) -> str:
        first, second = row.first_party_id, row.second_party_id
        if first is not None and first != corporation_id:
            party_id = first
        elif second is not None and second != corporation_id:
            party_id = second
        else:
            return "Internal"
        return known.get(party_id, f"#{party_id}")

    page_rows = [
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
            counterparty_label=_counterparty(row),
        )
        for row in rows
    ]
    return page_rows, total or 0, used_page
