"""The curated tags and the realized ledger (M16 slice 3): the
per-entry review state (tag to a plan, dismiss, untag — all
reversible), the realized ledger composing the automatic install
actuals with the curated tags per plan, and the tagging offers
(recent unassociated entries from reconciled divisions). The
MILESTONES validation record lives here as a test: a Typhoon plan,
the fee pair joining automatically, a tagged material-contract
expense with its reason comment, and a tagged sale — the ledger shows
actual vs estimated install cost plus the tagged expense plus the
realized return."""

import json
from datetime import timedelta

from sqlalchemy import select

from app.db import utc_now
from app.models import (
    BuildPlanNode,
    WalletDivision,
    WalletEntryTag,
    WalletJournal,
)
from app.plans import refresh_job_claims
from app.wallet import (
    dismiss_entry,
    realized_ledger,
    recent_unassociated_entries,
    tag_entry,
    untag_entry,
)
from tests.test_planner_chain import (  # noqa: F401 (fixtures)
    CARBIDE,
    FUEL,
    chain_db,
)
from tests.test_planner_plan import planner_db  # noqa: F401 (fixture)
from tests.test_plans_correlation import (
    CORP,
    FUEL_BP,
    _export,
    _job,
)
from tests.test_wallet_realized import _fee, _seed_divisions

# Journal entry ids unique across the file.
_entry_seq = iter(range(900_000, 1_000_000))


def _row(entry_id: int, amount: float, *, reason: str | None = None):
    """A reference-less journal row (no context) — the taggable kind:
    a material-contract expense when negative, a sale when positive."""
    return WalletJournal(
        owner_type="corporation",
        owner_id=CORP,
        division=1,
        entry_id=entry_id,
        date=utc_now() - timedelta(days=1),
        ref_type="contract_price_payment_corp",
        description="Contract",
        reason=reason,
        amount=amount,
        balance=0.0,
        context_id=None,
        first_party_id=CORP,
        second_party_id=None,
    )


async def test_tag_untag_dismiss_round_trip(chain_db):  # noqa: F811
    plan = await _export(chain_db)
    expense = _row(next(_entry_seq), -50_000_000.0, reason="Multibuy materials")
    sale = _row(next(_entry_seq), 250_000_000.0)
    chain_db.add_all([expense, sale])
    await chain_db.commit()

    # Tag the expense: kind comes from the amount sign, the note from
    # the form (the route prefills it from the reason comment).
    tag = await tag_entry(
        chain_db,
        CORP,
        division=1,
        entry_id=expense.entry_id,
        plan_id=plan.id,
        note="Multibuy materials",
    )
    assert tag is not None
    assert tag.state == "tagged"
    assert tag.kind == "expense"
    assert tag.plan_id == plan.id

    # Re-tagging the same entry moves it (one entry, one plan).
    moved = await tag_entry(
        chain_db, CORP, division=1, entry_id=expense.entry_id, plan_id=plan.id
    )
    assert moved.id == tag.id

    # Dismiss the sale, then un-dismiss (the same delete as untag).
    assert await dismiss_entry(chain_db, CORP, division=1, entry_id=sale.entry_id)
    dismissed = (await chain_db.execute(select(WalletEntryTag))).scalars().all()
    assert {row.state for row in dismissed} == {"tagged", "dismissed"}
    assert await untag_entry(chain_db, CORP, division=1, entry_id=sale.entry_id)
    remaining = (await chain_db.execute(select(WalletEntryTag))).scalars().all()
    assert [row.entry_id for row in remaining] == [expense.entry_id]

    # Untag removes the last row; a second untag reports False.
    assert await untag_entry(chain_db, CORP, division=1, entry_id=expense.entry_id)
    assert not await untag_entry(
        chain_db, CORP, division=1, entry_id=expense.entry_id
    )

    # Tagging a nonexistent entry reads None.
    assert (
        await tag_entry(chain_db, CORP, division=1, entry_id=42, plan_id=plan.id)
        is None
    )


async def test_realized_ledger_composes_both_halves(chain_db):  # noqa: F811
    """The validation record: the fee pair joins automatically, the
    tagged material-contract expense and tagged sale ride the curated
    half, and the ledger composes them — actual vs estimated install,
    tagged totals, net realized."""
    plan = await _export(chain_db)
    fuel_job = _job(blueprint_type_id=FUEL_BP, activity_id=1)
    chain_db.add(fuel_job)
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    await _seed_divisions(chain_db)
    expense = _row(next(_entry_seq), -50_000_000.0, reason="Multibuy materials")
    sale = _row(next(_entry_seq), 250_000_000.0)
    chain_db.add_all(
        [
            _fee(fuel_job.job_id, -100.0),
            _fee(fuel_job.job_id, -10.0, ref_type="industry_job_tax"),
            expense,
            sale,
        ]
    )
    await chain_db.commit()
    await tag_entry(
        chain_db,
        CORP,
        division=1,
        entry_id=expense.entry_id,
        plan_id=plan.id,
        note="Multibuy materials",
    )
    await tag_entry(
        chain_db, CORP, division=1, entry_id=sale.entry_id, plan_id=plan.id
    )
    await chain_db.commit()

    nodes = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )
    ledger = await realized_ledger(chain_db, plan, nodes)

    # The automatic half: the fee pair (110.0) against the estimate
    # (Σ the nodes' pinned install math, all priced in the golden
    # chain world).
    assert ledger["install_actual"] == 110.0
    assert ledger["fee_jobs"] == 1
    assert ledger["claimed_jobs"] == 1
    estimated = sum(
        json.loads(node.install_json).get("total") or 0.0 for node in nodes
    )
    assert ledger["install_estimated"] == estimated
    assert estimated > 0

    # The curated half: the tagged expense and sale with their facts.
    assert ledger["tagged_expense_total"] == 50_000_000.0
    assert ledger["tagged_revenue_total"] == 250_000_000.0
    assert [row.reason for row in ledger["expenses"]] == ["Multibuy materials"]
    assert ledger["expenses"][0].note == "Multibuy materials"
    assert [row.amount for row in ledger["revenue"]] == [250_000_000.0]

    # Net realized: revenue − install actual − tagged expenses.
    assert ledger["net_realized"] == 250_000_000.0 - 110.0 - 50_000_000.0


async def test_tagging_offers_exclude_the_associated(chain_db):  # noqa: F811
    """The offers list only what needs a human: no review row, from
    reconciled divisions past their baseline, and never a job-linked
    fee (it associates automatically — tagging it would
    double-count)."""
    plan = await _export(chain_db)
    fuel_job = _job(blueprint_type_id=FUEL_BP, activity_id=1)
    chain_db.add(fuel_job)
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    await _seed_divisions(chain_db)  # division 1 reconciled, 2 not
    tagged = _row(next(_entry_seq), -50_000_000.0)
    dismissed = _row(next(_entry_seq), -10_000.0)
    offered = _row(next(_entry_seq), -25_000_000.0)
    other_division = _row(next(_entry_seq), -5_000_000.0)
    other_division.division = 2
    old = _row(next(_entry_seq), -999.0)
    old.date = utc_now() - timedelta(days=30)
    chain_db.add_all(
        [
            _fee(fuel_job.job_id, -100.0),
            tagged,
            dismissed,
            offered,
            other_division,
            old,
        ]
    )
    await chain_db.commit()
    await tag_entry(
        chain_db, CORP, division=1, entry_id=tagged.entry_id, plan_id=plan.id
    )
    await dismiss_entry(chain_db, CORP, division=1, entry_id=dismissed.entry_id)
    # Baseline two days back dismisses the 30-day-old entry.
    config = await chain_db.get(WalletDivision, ("corporation", CORP, 1))
    config.baseline_at = utc_now() - timedelta(days=2)
    await chain_db.commit()

    offers = await recent_unassociated_entries(chain_db, CORP)

    assert [row.entry_id for row in offers] == [offered.entry_id]
