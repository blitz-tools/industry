"""The corporation loyalty-point surfaces (M16 slice 4): the curated
corp balance and the distribution workflow.

Corporation LP has no ESI route (esi/esi-issues#1350 — confirmed
un-fetchable today), so the balance is a curated user-state entry: one
row per LP-issuing corporation, overwritten on each entry. Withdrawing
corp LP to characters is in-game gameplay — this module records the
balance and the distribution trail, never fetches. If #1350 resolves,
a sync kind upserts the balance and the entry form retires (this
docstring and the user guide carry the retirement seam); the
distributions stay either way — the withdrawal step is gameplay
regardless of how the balance arrives.

Page renders never touch ESI; issuer names join through the universe
cache the character loyalty sync fills (universe_corporations), the
roster through the characters table."""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import distinct, select
from sqlalchemy.ext.asyncio import AsyncSession

from .db import utc_now
from .models import (
    Character,
    CharacterLoyalty,
    CorpLoyalty,
    CorpLoyaltyDistribution,
    UniverseCorporation,
)


@dataclass(frozen=True)
class CorpLoyaltyRow:
    """One curated balance as the surfaces render it: the issuer's
    name through the universe cache (#<id> degrade), the balance, and
    the verification note."""

    corporation_id: int
    corporation_name: str
    balance: int
    note: str | None


@dataclass(frozen=True)
class DistributionRow:
    """One distribution-trail entry as the history table renders it:
    the receiving character's name through the roster (#<id>
    degrade), the points, the note, when."""

    corporation_id: int
    character_id: int
    character_name: str
    points: int
    note: str | None
    distributed_at: datetime


async def corp_loyalty_balances(db: AsyncSession) -> list[CorpLoyaltyRow]:
    """Every curated corp balance, issuer-named, id-ordered."""
    rows = (
        await db.execute(
            select(CorpLoyalty, UniverseCorporation.name)
            .outerjoin(
                UniverseCorporation,
                UniverseCorporation.corporation_id
                == CorpLoyalty.corporation_id,
            )
            .order_by(CorpLoyalty.corporation_id)
        )
    ).all()
    return [
        CorpLoyaltyRow(
            corporation_id=balance.corporation_id,
            corporation_name=name or f"#{balance.corporation_id}",
            balance=balance.balance,
            note=balance.note,
        )
        for balance, name in rows
    ]


async def set_corp_loyalty_balance(
    db: AsyncSession, *, corporation_id: int, balance: int, note: str | None = None
) -> CorpLoyalty:
    """Create or update the curated balance — one row per issuer,
    overwritten whole on each entry (the verification note records
    when/where)."""
    row = await db.get(CorpLoyalty, corporation_id)
    if row is None:
        row = CorpLoyalty(corporation_id=corporation_id)
        db.add(row)
    row.balance = balance
    row.note = note
    await db.flush()
    return row


async def distribute_corp_loyalty(
    db: AsyncSession,
    *,
    corporation_id: int,
    character_id: int,
    points: int,
    note: str | None = None,
) -> CorpLoyaltyDistribution | None:
    """Record a withdrawal to a character and decrement the balance in
    the same transaction. None (no write) when no balance row exists
    or the points exceed it — the app never drives the balance
    negative; the in-game step is gameplay, this is the record."""
    row = await db.get(CorpLoyalty, corporation_id)
    if row is None or points <= 0 or points > row.balance:
        return None
    row.balance -= points
    distribution = CorpLoyaltyDistribution(
        corporation_id=corporation_id,
        character_id=character_id,
        points=points,
        note=note,
        distributed_at=utc_now(),
    )
    db.add(distribution)
    await db.flush()
    return distribution


async def loyalty_issuer_candidates(db: AsyncSession) -> list[tuple[int, str]]:
    """The set-balance form's issuer picker: every corporation the
    roster has earned loyalty at (the character sync's key set — the
    natural candidate issuers), plus any already-curated rows, named
    through the universe cache (#<id> degrade), name-ordered."""
    ids = set(
        (
            await db.execute(
                select(distinct(CharacterLoyalty.corporation_id))
            )
        ).scalars()
    )
    ids.update(
        (await db.execute(select(CorpLoyalty.corporation_id))).scalars()
    )
    if not ids:
        return []
    names = dict(
        (
            await db.execute(
                select(
                    UniverseCorporation.corporation_id,
                    UniverseCorporation.name,
                ).where(UniverseCorporation.corporation_id.in_(ids))
            )
        ).all()
    )
    return sorted(
        (
            (corporation_id, names.get(corporation_id, f"#{corporation_id}"))
            for corporation_id in ids
        ),
        key=lambda row: row[1],
    )


async def corp_loyalty_history(
    db: AsyncSession, corporation_id: int
) -> list[DistributionRow]:
    """One issuer's distribution trail, newest first, receiver-named
    through the roster."""
    rows = (
        await db.execute(
            select(CorpLoyaltyDistribution, Character.name)
            .outerjoin(
                Character, Character.character_id ==
                CorpLoyaltyDistribution.character_id
            )
            .where(CorpLoyaltyDistribution.corporation_id == corporation_id)
            .order_by(
                CorpLoyaltyDistribution.distributed_at.desc(),
                CorpLoyaltyDistribution.id.desc(),
            )
        )
    ).all()
    return [
        DistributionRow(
            corporation_id=distribution.corporation_id,
            character_id=distribution.character_id,
            character_name=name or f"#{distribution.character_id}",
            points=distribution.points,
            note=distribution.note,
            distributed_at=distribution.distributed_at,
        )
        for distribution, name in rows
    ]
