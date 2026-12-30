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

import pytest
from sqlalchemy import select

from app.db import utc_now
from app.models import (
    BuildPlan,
    BuildPlanMaterial,
    BuildPlanNode,
    MarketOrder,
    WalletDivision,
    WalletEntryTag,
    WalletJournal,
    WalletTransaction,
)
from app.plans import MOVE_ACQUIRE, apply_sourcing_math, refresh_job_claims
from app.wallet import (
    dismiss_entry,
    realized_ledger,
    recent_unassociated_entries,
    tag_entry,
    tagged_transaction_plans,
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


async def test_tagged_transaction_plans_claims_both_join_ways(chain_db):  # noqa: F811
    """The tag-first attribution's ownership map (owner direction
    2026-12-22): a tagged revenue entry claims its transaction through
    the primary journal_ref_id join; a SELL whose journal_ref_id
    dangles (live: ESI points it at a journal row that never exists)
    still claims through the division + timestamp + amount fallback.
    An expense tag and a dismissed tag claim nothing — the revenue
    kind is the claim, and dismissed entries never count."""
    plan = await _export(chain_db)
    now = utc_now()
    seq = iter(range(700_500_001, 700_500_010))

    def _market_entry(hours_ago, amount):
        return WalletJournal(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            entry_id=next(_entry_seq),
            date=now - timedelta(hours=hours_ago),
            ref_type="market_transaction",
            description="Market sale",
            reason=None,
            amount=amount,
            balance=0.0,
            context_id=None,
            first_party_id=CORP,
            second_party_id=None,
        )

    def _sale_tx(entry, quantity, unit_price, *, ref_id=None):
        return WalletTransaction(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            transaction_id=next(seq),
            journal_ref_id=ref_id if ref_id is not None else entry.entry_id,
            type_id=FUEL_BP,
            is_buy=False,
            quantity=quantity,
            unit_price=unit_price,
            client_id=9000001,
            date=entry.date,
        )

    def _tag(entry, *, kind="revenue", state="tagged"):
        return WalletEntryTag(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            entry_id=entry.entry_id,
            state=state,
            plan_id=plan.id,
            node_id=None,
            kind=kind,
            note=None,
        )

    primary = _market_entry(4, 5_000_000.0)
    dangling = _market_entry(3, 6_000_000.0)
    expense = _market_entry(2, 7_000_000.0)
    dismissed = _market_entry(1, 8_000_000.0)
    tx_primary = _sale_tx(primary, 5, 1_000_000.0)
    # The dangling shape: journal_ref_id points at a row that never
    # exists — the fallback claims it (division + timestamp + amount,
    # UNIQUE match only).
    tx_dangling = _sale_tx(dangling, 3, 2_000_000.0, ref_id=999_999_999)
    tx_expense = _sale_tx(expense, 7, 1_000_000.0)
    tx_dismissed = _sale_tx(dismissed, 8, 1_000_000.0)
    chain_db.add_all(
        [
            tx_primary,
            tx_dangling,
            tx_expense,
            tx_dismissed,
            primary,
            dangling,
            expense,
            dismissed,
            _tag(primary),
            _tag(dangling),
            _tag(expense, kind="expense"),
            _tag(dismissed, state="dismissed"),
        ]
    )
    await chain_db.commit()

    ownership = await tagged_transaction_plans(chain_db, "corporation", CORP)

    assert set(ownership) == {
        tx_primary.transaction_id,
        tx_dangling.transaction_id,
    }
    assert ownership[tx_primary.transaction_id] == plan.id  # primary join
    assert ownership[tx_dangling.transaction_id] == plan.id  # fallback join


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
    from app.wallet import capture_plan_fees

    await capture_plan_fees(chain_db)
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
    # #413's imputed line rides the shape at zero — no move-marked
    # nodes here, and the key is part of the ledger's contract.
    assert ledger["imputed_expense_total"] == 0.0


async def test_realized_ledger_carries_the_imputed_move_line(chain_db):  # noqa: F811
    """#413's imputed cost line: a move-marked node satisfies from the
    staged buffer, no wallet entry tags a move, so the realized P&L
    carries the assumption explicitly — the ONE move list is the
    acquisition rows' MOVE flavor (the amend guarantees the row), and
    the ledger walks the rows. Without a market pin (or without a book
    at the hub) the line reads zero — the ledger's zeroed convention,
    the estimate side's degrade carrying the signal — and
    net_realized subtracts it."""
    from app.plans import apply_sourcing_math

    plan = await _export(chain_db)
    # Move-mark the fuel node and run the marking amend — the route's
    # own shape, so the MOVE row exists (the ledger's walk reads rows,
    # never a per-surface re-derivation).
    nodes = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )
    materials = (
        (
            await chain_db.execute(
                select(BuildPlanMaterial).where(
                    BuildPlanMaterial.plan_id == plan.id
                )
            )
        )
        .scalars()
        .all()
    )
    fuel = next(node for node in nodes if node.type_id == 4100)
    fuel.sourcing = "move"
    await apply_sourcing_math(chain_db, list(nodes), list(materials))
    await chain_db.commit()

    ledger = await realized_ledger(chain_db, plan, nodes)
    # No market pin on this fixture's plan: the imputed read degrades
    # to zero (never None — the zeroed convention).
    assert ledger["imputed_expense_total"] == 0.0
    assert (
        ledger["net_realized"]
        == ledger["tagged_revenue_total"]
        - ledger["install_actual"]
        - ledger["tagged_expense_total"]
        - ledger["imputed_expense_total"]
    )


async def test_realized_ledger_bills_the_one_move_list(chain_db):  # noqa: F811
    """#413's imputed line bills the ONE move list — every move marking
    lands as a MOVE_ACQUIRE acquisition row (a node's collapsed line, a
    raw terminator's flagged flavor), and the ledger prices each row's
    requirement at the pinned buy market's ask walk: as-if-purchased,
    the owner's rule, never free inputs."""

    plan = await _export(chain_db)
    # Pin The Forge (the seeded hub id 1) and give it a book: fuel
    # blocks at 10.0, ice products at 5.0.
    plan.market_json = json.dumps(
        {"id": 1, "kind": "region", "name": "The Forge", "region_id": 10000002}
    )
    chain_db.add_all(
        [
            MarketOrder(
                order_id=9101,
                region_id=10000002,
                type_id=4100,
                system_id=30000142,
                location_id=60003760,
                is_buy_order=False,
                price=10.0,
                volume_remain=1_000,
                volume_total=1_000,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
            MarketOrder(
                order_id=9102,
                region_id=10000002,
                type_id=34,
                system_id=30000142,
                location_id=60003760,
                is_buy_order=False,
                price=2.5,
                volume_remain=100_000_000,
                volume_total=100_000_000,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
        ]
    )
    nodes = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )
    materials = (
        (
            await chain_db.execute(
                select(BuildPlanMaterial).where(
                    BuildPlanMaterial.plan_id == plan.id
                )
            )
        )
        .scalars()
        .all()
    )
    # The node move (the route's amend shape) and the raw-line flavor,
    # keyed per type — two markings, one move list. The raw move rides
    # Tritanium (a demand the fuel node's collapse never touches —
    # the ice line's only consumer IS the fuel node, so that pair
    # composes to a zero-requirement flavor, the preservation rule).
    fuel = next(node for node in nodes if node.type_id == 4100)
    fuel.sourcing = "move"
    trit = next(row for row in materials if row.type_id == 34)
    trit.acquire_via = MOVE_ACQUIRE
    await apply_sourcing_math(chain_db, list(nodes), list(materials))
    await chain_db.commit()

    # The move rows carry the requirements the ledger bills: the fuel
    # node's 4-unit build and the Tritanium line's surviving need.
    move_rows = [
        row
        for row in (
            (
                await chain_db.execute(
                    select(BuildPlanMaterial).where(
                        BuildPlanMaterial.plan_id == plan.id,
                        BuildPlanMaterial.acquire_via == MOVE_ACQUIRE,
                    )
                )
            )
            .scalars()
            .all()
        )
    ]
    billed = {row.type_id: row.required_qty for row in move_rows}
    assert set(billed) == {4100, 34}
    assert billed[4100] == 4
    trit_qty = billed[34]

    ledger = await realized_ledger(chain_db, plan, nodes)
    # The ask-walk bill: the fuel node's 4-unit build at 10.0 and the
    # Tritanium line's full requirement at 2.5 — as-if-purchased, never
    # free inputs.
    assert ledger["imputed_expense_total"] == 4 * 10.0 + trit_qty * 2.5
    assert (
        ledger["net_realized"]
        == ledger["tagged_revenue_total"]
        - ledger["install_actual"]
        - ledger["tagged_expense_total"]
        - ledger["imputed_expense_total"]
    )


async def test_abandon_releases_the_tags_and_pins_the_pnl(chain_db):  # noqa: F811
    """#387's abandon ledger half: the P&L snapshot pins FIRST (the
    install actuals read #394's captured fee record — durable past the
    claims), then the curated tags RELEASE — the abandoned record
    keeps its totals readable (total expenses vs realized gains) while
    every freed entry can tag against another plan."""
    from app.wallet import realized_ledger, release_plan_ledger

    plan = await _export(chain_db)
    fuel_job = _job(blueprint_type_id=FUEL_BP, activity_id=1)
    chain_db.add(fuel_job)
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    await _seed_divisions(chain_db)
    expense = _row(next(_entry_seq), -50_000_000.0, reason="Multibuy materials")
    sale = _row(next(_entry_seq), 250_000_000.0)
    chain_db.add_all([_fee(fuel_job.job_id, -100.0), expense, sale])
    await chain_db.commit()
    from app.wallet import capture_plan_fees

    await capture_plan_fees(chain_db)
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
    # The sell-down abandon case: past the build (the claims freeze in
    # place — the correlation pass only rewrites draft/active).
    plan.status = "sales"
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
    before = await realized_ledger(chain_db, plan, nodes)
    assert before["install_actual"] == 100.0
    assert before["tagged_expense_total"] == 50_000_000.0
    assert before["tagged_revenue_total"] == 250_000_000.0
    assert before["net_realized"] == 250_000_000.0 - 100.0 - 50_000_000.0
    assert before["abandoned"] is False

    await release_plan_ledger(chain_db, plan)
    await chain_db.commit()

    # The tags are gone — the freed entries re-tag against another plan.
    remaining = (
        (
            await chain_db.execute(
                select(WalletEntryTag).where(WalletEntryTag.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )
    assert remaining == []
    other = await _export(chain_db)
    moved = await tag_entry(
        chain_db, CORP, division=1, entry_id=expense.entry_id, plan_id=other.id
    )
    assert moved is not None and moved.plan_id == other.id

    # The abandoned record reads the PINNED snapshot, not the (now
    # empty) live composition: totals stay, the entry lists honestly
    # gone.
    after = await realized_ledger(chain_db, plan, nodes)
    assert after["abandoned"] is True
    assert after["install_actual"] == before["install_actual"]
    assert after["install_estimated"] == before["install_estimated"]
    assert after["tagged_expense_total"] == before["tagged_expense_total"]
    assert after["tagged_revenue_total"] == before["tagged_revenue_total"]
    assert after["net_realized"] == before["net_realized"]
    assert after["expenses"] == [] and after["revenue"] == []

    # A plan abandoned before the snapshot existed (the pre-#387
    # abandoned rows) degrades to the live empty read.
    legacy = await _export(chain_db)
    legacy.status = "abandoned"
    await chain_db.commit()
    legacy_nodes = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == legacy.id)
            )
        )
        .scalars()
        .all()
    )
    legacy_ledger = await realized_ledger(chain_db, legacy, legacy_nodes)
    assert legacy_ledger["abandoned"] is False
    assert legacy_ledger["tagged_expense_total"] == 0.0


async def test_tagging_rejects_retired_plans(chain_db):  # noqa: F811
    """The retirement rule made server-side: abandoned plans (their
    tags released at abandon, #387) and archived plans (tagging
    finished before the archive) accept no NEW tags — the picker's
    exclusion enforced at the write, never just the form."""
    plan = await _export(chain_db)
    entry = _row(next(_entry_seq), -50_000_000.0)
    chain_db.add(entry)
    await chain_db.commit()

    # Taggable while open.
    assert (
        await tag_entry(
            chain_db, CORP, division=1, entry_id=entry.entry_id, plan_id=plan.id
        )
        is not None
    )

    for status in ("abandoned", "archived"):
        plan.status = status
        await chain_db.commit()
        assert (
            await tag_entry(
                chain_db, CORP, division=1, entry_id=entry.entry_id, plan_id=plan.id
            )
            is None
        )

    # An unknown plan id is equally refused.
    assert (
        await tag_entry(
            chain_db, CORP, division=1, entry_id=entry.entry_id, plan_id=999_999
        )
        is None
    )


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

    offers, likely, _hints, _total = await recent_unassociated_entries(chain_db, CORP)

    assert [row.entry_id for row in offers] == [offered.entry_id]
    assert likely == set()  # no plan in hand: no likely marking


async def test_offers_mark_likely_target_sales(chain_db):  # noqa: F811
    """#387 slice 4 (owner direction 2026-12-17): the LIKELY-RELATED
    marking — offered entries whose wallet transactions sell the
    plan's TARGET type inside the campaign window carry the flag
    (the burn-down's own association discipline). Material sales,
    pre-plan sales, and buy-side entries never do. Guidance, never a
    tag: the rows stay unassociated until tagged."""
    from tests.test_planner_chain import TYPHOON

    plan = await _export(chain_db)
    # The campaign window: age the plan so the seeded sales fall
    # inside it and one falls before it.
    plan.created_at = utc_now() - timedelta(days=2)
    await chain_db.commit()
    await _seed_divisions(chain_db)
    now = utc_now()
    # The plan's output selling — an entry + its matching transaction.
    sale = _row(next(_entry_seq), 210_000_000.0)
    sale.ref_type = "market_transaction"
    sale.date = now - timedelta(hours=5)
    # A material sale — same shape, wrong type.
    material = _row(next(_entry_seq), 4_000_000.0)
    material.ref_type = "market_transaction"
    material.date = now - timedelta(hours=4)
    # A sale of the target BEFORE the plan exported — outside the
    # campaign window, never this plan's.
    early = _row(next(_entry_seq), 105_000_000.0)
    early.ref_type = "market_transaction"
    early.date = plan.created_at - timedelta(hours=1)
    chain_db.add_all([sale, material, early])
    chain_db.add_all(
        [
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=910_001,
                journal_ref_id=None,
                type_id=TYPHOON,
                is_buy=False,
                quantity=2,
                unit_price=105_000_000.0,
                client_id=None,
                date=sale.date,
            ),
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=910_002,
                journal_ref_id=None,
                type_id=CARBIDE,
                is_buy=False,
                quantity=8_000,
                unit_price=500.0,
                client_id=None,
                date=material.date,
            ),
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=910_003,
                journal_ref_id=None,
                type_id=TYPHOON,
                is_buy=False,
                quantity=1,
                unit_price=105_000_000.0,
                client_id=None,
                date=early.date,
            ),
        ]
    )
    await chain_db.commit()

    offers, likely, _hints, _total = await recent_unassociated_entries(
        chain_db, CORP, plan=plan
    )

    offered_ids = {row.entry_id for row in offers}
    # #542's floor scope: the pre-plan sale is never even offered.
    assert offered_ids == {sale.entry_id, material.entry_id}
    assert early.entry_id not in offered_ids
    # Only the in-window target sale carries the mark.
    assert likely == {sale.entry_id}
    # Guidance, never a tag: no review rows exist.
    assert (
        await chain_db.execute(select(WalletEntryTag))
    ).scalars().all() == []


# --- The surfaces (slice 3b) ----------------------------------------------------

import respx  # noqa: E402

from tests.test_corp_wallets import _login as _login_scoped  # noqa: E402
from tests.test_plans_routes import (  # noqa: E402
    _export as _export_route,
)


@respx.mock
async def test_offers_hint_where_a_buy_belongs(client, chain_db):  # noqa: F811
    """#520 (the plan-7/8 mis-tag incident's guard): the buy-side
    attribution hints. An offered buy matching a successor plan's
    acquisition bill inside its buy window — dated after the
    predecessor's completion — flags 'other' with the successor's
    name plus the post-completion warning on the predecessor's
    panel, and 'this' on the successor's own panel. Entries without
    transaction lines (fees, taxes) never hint: they legitimately
    land post-completion on the sell side."""
    from app.models import BuildPlanMaterial

    predecessor = await _export(chain_db)
    now = utc_now()
    predecessor.created_at = now - timedelta(days=3)
    predecessor.completed_at = now - timedelta(days=2)
    await chain_db.commit()
    successor = await _export(chain_db)
    assert successor.created_at > predecessor.completed_at
    await _seed_divisions(chain_db)
    # A type from the chain's own acquisition bill (the raw
    # terminators the plan hauls).
    bill_type = (
        await chain_db.execute(
            select(BuildPlanMaterial.type_id)
            .where(BuildPlanMaterial.plan_id == successor.id)
            .limit(1)
        )
    ).scalar_one()

    # The successor's input haul — one escrow entry buying a bill
    # type, dated inside the successor's window and after the
    # predecessor's completion.
    haul = _row(next(_entry_seq), -2_000_000.0)
    haul.ref_type = "market_escrow"
    haul.date = utc_now()
    # The mis-tag hazard (the guard's true case): a buy of the bill's
    # own types dated after the predecessor's completion but before
    # any successor's export — no plan's window contains it, but it
    # LOOKS like the predecessor's materials.
    hazard = _row(next(_entry_seq), -1_000_000.0)
    hazard.ref_type = "market_escrow"
    hazard.date = now - timedelta(days=1)
    # The plan-8 find (2026-12-26): an unrelated post-completion buy
    # (a type in no bill) — never warned, or every completed plan's
    # panel badges the world's purchases.
    unrelated = _row(next(_entry_seq), -150_000.0)
    unrelated.ref_type = "market_escrow"
    unrelated.date = utc_now()
    # A post-completion fee — no transaction lines, never a hint.
    tax = _row(next(_entry_seq), -67_500.0)
    tax.ref_type = "transaction_tax"
    tax.date = utc_now()
    chain_db.add_all([haul, hazard, unrelated, tax])
    chain_db.add_all(
        [
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=920_001,
                journal_ref_id=haul.entry_id,
                type_id=bill_type,
                is_buy=True,
                quantity=400,
                unit_price=5_000.0,
                client_id=None,
                date=haul.date,
            ),
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=920_002,
                journal_ref_id=hazard.entry_id,
                type_id=bill_type,
                is_buy=True,
                quantity=200,
                unit_price=5_000.0,
                client_id=None,
                date=hazard.date,
            ),
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=920_003,
                journal_ref_id=unrelated.entry_id,
                type_id=987654,
                is_buy=True,
                quantity=1,
                unit_price=150_000.0,
                client_id=None,
                date=unrelated.date,
            ),
        ]
    )
    await chain_db.commit()

    # On the predecessor's panel (#542's second scope call): the haul
    # — whose evidence points WHOLE at the successor — never offers
    # (it rides the successor's own tab; the wrong-panel mis-tag
    # surface dies structurally). The hazard (the bill's own types,
    # post-completion, no successor window) warns alone; the
    # unrelated buy and the lineless fee never hint.
    offers, _likely, hints, _total = await recent_unassociated_entries(
        chain_db, CORP, plan=predecessor
    )
    offered_ids = {row.entry_id for row in offers}
    assert haul.entry_id not in offered_ids
    assert hints[hazard.entry_id] == {"post_completion": True}
    assert unrelated.entry_id not in hints
    assert tax.entry_id not in hints

    # On the successor's own panel: the haul reads relation "this"
    # (the API contract — the render drops the badge: the
    # window-scoped pool makes the full match the default read, and
    # the owner's repeated find killed the chip), no post-completion
    # flag (the window is open).
    _offers, _likely, hints, _total = await recent_unassociated_entries(
        chain_db, CORP, plan=successor
    )
    assert hints[haul.entry_id] == {"relation": "this"}

    # The rendered surface: the predecessor's panel carries the
    # post-completion warning and never the successor's haul; the
    # successor's own panel reads likely-this-plan's-inputs.
    await _login_scoped(client)
    detail = (
        await client.get(
            f"/plans/{predecessor.id}", params={"tab": "market"}
        )
    ).text
    assert "Looks like this plan's materials" in detail
    own = (
        await client.get(f"/plans/{successor.id}", params={"tab": "market"})
    ).text
    # The this-relation badge never renders (the window-scoped pool's
    # default read — the owner's repeated find killed the chip); the
    # hint still computes it at the API level above. #548 brings the
    # which-are-related signal back as the quiet tint.
    assert "likely this plan's inputs" not in own
    assert 'class="likely"' in own
    assert "Looks like this plan's materials" not in own
async def _login_director(client) -> None:
    """Log in as the fixture main (1234) holding the roles scope —
    the corp pages' role gate needs both."""
    await _login_scoped(
        client,
        scopes=[
            "publicData",
            "esi-characters.read_corporation_roles.v1",
        ],
    )


def _mock_director() -> None:
    """The corp pages' role gate: the fixture main (1234) reads as
    Director."""
    respx.get("https://esi.test/latest/characters/1234/roles/").respond(
        json={"roles": ["Director"]}
    )


async def _seed_route_world(client, db, *, reconcile: bool = True):
    """A route-testable wallet world: division 1 reconciled (or not),
    a job-linked fee pair, an unassociated contract expense with a
    reason comment, and a sale. The plan exports through the real
    route (the client and the session share the app DB). The fee pair
    is CAPTURED (#394) — the analytics and ledger reads are the
    durable record, not the live join."""
    from app.plans import refresh_job_claims
    from app.wallet import capture_plan_fees

    plan_id = await _export_route(client)
    plan = await db.get(BuildPlan, plan_id)
    # #542's floor: the plan predates the fixture entries (dated
    # yesterday) — the real-world order, so they fall inside its
    # tagging window.
    plan.created_at = utc_now() - timedelta(days=2)
    fuel_job = _job(blueprint_type_id=FUEL_BP, activity_id=1)
    db.add(fuel_job)
    await refresh_job_claims(db)
    await db.commit()
    await _seed_divisions(db, reconcile=reconcile)
    expense = _row(next(_entry_seq), -50_000_000.0, reason="Multibuy materials")
    sale = _row(next(_entry_seq), 250_000_000.0)
    db.add_all(
        [
            _fee(fuel_job.job_id, -100.0),
            _fee(fuel_job.job_id, -10.0, ref_type="industry_job_tax"),
            expense,
            sale,
        ]
    )
    await db.commit()
    await capture_plan_fees(db)
    await db.commit()
    return plan, fuel_job, expense, sale


@respx.mock
async def test_corp_wallets_tag_flow(client, chain_db):  # noqa: F811
    """The browser's tag flow: the tag dialog renders once with the
    plan picker; the eligible row's button carries the entry facts and
    the reason as data for the client-side fill; tagging writes the
    review row and the journal shows the plan name; untag removes it.
    The job-linked fee pair never offers a tag."""
    await _login_director(client)
    _mock_director()
    plan, fuel_job, expense, sale = await _seed_route_world(client, chain_db)

    page = await client.get("/corp/wallets")

    assert page.status_code == 200
    # The dialog (rendered once) with the plan picker.
    assert 'id="tag-dialog"' in page.text
    assert "Tag entry to a plan" in page.text
    assert plan.name in page.text
    assert "/static/wallet-tags.js" in page.text
    # The eligible row's button carries the fill data (facts, the
    # reason comment).
    assert 'class="icon-button tag-open"' in page.text
    assert f'data-entry="{expense.entry_id}"' in page.text
    assert 'data-reason="Multibuy materials"' in page.text

    response = await client.post(
        "/corp/wallets/tag",
        data={
            "division": "1",
            "entry_id": str(expense.entry_id),
            "plan_id": str(plan.id),
            "note": "Multibuy materials",
            "back": "/corp/wallets",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == "/corp/wallets"
    page = await client.get("/corp/wallets")
    assert plan.name in page.text  # the tagged-plan label

    # The plan detail's Market panel carries the realized ledger.
    detail = await client.get(f"/plans/{plan.id}", params={"tab": "market"})
    assert detail.status_code == 200
    assert "Realized ledger" in detail.text
    assert "50,000,000.00" in detail.text

    # The tag offers list the sale (unassociated), never the fees.
    assert "Tag an entry against this plan" in detail.text
    assert "250,000,000.00" in detail.text
    # The offers block anchors itself and its forms land back on it —
    # tagging from the list keeps the reader at the list (the
    # 2026-12-15 owner find; the #317 scroll-reset pattern's sibling).
    assert 'id="tag-offers"' in detail.text
    assert 'data-section="tag-offers"' in detail.text
    assert f'back" value="/plans/{plan.id}?tab=market#tag-offers"' in detail.text

    # Tagging the sale through the offers form lands on the offers
    # anchor, not the panel top.
    response = await client.post(
        "/corp/wallets/tag",
        data={
            "division": "1",
            "entry_id": str(sale.entry_id),
            "plan_id": str(plan.id),
            "back": f"/plans/{plan.id}?tab=market#tag-offers",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert (
        response.headers["location"] == f"/plans/{plan.id}?tab=market#tag-offers"
    )

    # Untag from the plan detail returns to its market tab.
    response = await client.post(
        "/corp/wallets/untag",
        data={
            "division": "1",
            "entry_id": str(expense.entry_id),
            "back": f"/plans/{plan.id}?tab=market",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/plans/{plan.id}?tab=market"

    # Untrusted backs fall back to the wallets page.
    response = await client.post(
        "/corp/wallets/untag",
        data={
            "division": "1",
            "entry_id": str(expense.entry_id),
            "back": "https://evil.example",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/corp/wallets"


@respx.mock
async def test_corp_wallets_dismiss_flow(client, chain_db):  # noqa: F811
    """Dismiss hides an entry from the offers; the restore button (the
    same untag delete) brings it back."""
    await _login_director(client)
    _mock_director()
    plan, fuel_job, expense, sale = await _seed_route_world(client, chain_db)

    response = await client.post(
        "/corp/wallets/dismiss",
        data={"division": "1", "entry_id": str(sale.entry_id)},
        follow_redirects=False,
    )

    assert response.status_code == 303
    page = await client.get("/corp/wallets")
    assert "Dismissed" in page.text
    # The dismissed sale left the plan detail's offers.
    detail = await client.get(f"/plans/{plan.id}", params={"tab": "market"})
    assert "250,000,000.00" not in detail.text

    response = await client.post(
        "/corp/wallets/untag",
        data={"division": "1", "entry_id": str(sale.entry_id)},
        follow_redirects=False,
    )

    assert response.status_code == 303
    detail = await client.get(f"/plans/{plan.id}", params={"tab": "market"})
    assert "250,000,000.00" in detail.text


@respx.mock
async def test_tagging_needs_the_division_opt_in(client, chain_db):  # noqa: F811
    """With reconciliation off, the journal offers no tags and the tag
    form still renders (manual association stays possible) — but the
    plan detail's offers list stays empty."""
    await _login_director(client)
    _mock_director()
    plan, fuel_job, expense, sale = await _seed_route_world(
        client, chain_db, reconcile=False
    )

    page = await client.get("/corp/wallets")

    assert page.status_code == 200
    assert 'class="icon-button tag-open"' not in page.text

    detail = await client.get(f"/plans/{plan.id}", params={"tab": "market"})
    assert "Tag an entry against this plan" not in detail.text


@respx.mock
async def test_corp_wallets_no_plans_hides_the_tag_glyph(client, chain_db):  # noqa: F811
    """The zero-plans state (the 2026-12-15 live find): the dialog
    renders only when a plan can receive tags, so the glyph rides the
    same condition — a rendered glyph with no dialog behind it is a
    dead button that reads as broken. The #387 abandon rule: the only
    plan abandoned means its tags RELEASED at abandon (the entries
    free for re-tagging once a new plan exists) — no tagged rows
    render, and the abandoned plan's own page offers no NEW tags (the
    record reads the pinned P&L totals instead)."""
    from app.wallet import release_plan_ledger

    await _login_director(client)
    _mock_director()
    plan, fuel_job, expense, sale = await _seed_route_world(client, chain_db)
    # The owner's live shape: the only plan, with a tag recorded
    # against it — then abandoned (the release frees the entry).
    await tag_entry(
        chain_db, CORP, division=1, entry_id=expense.entry_id, plan_id=plan.id
    )
    await chain_db.commit()
    await release_plan_ledger(chain_db, plan)
    plan.status = "abandoned"
    plan.abandoned_at = utc_now()
    await chain_db.commit()

    page = await client.get("/corp/wallets")

    assert page.status_code == 200
    # No plan can receive tags: no dialog, no glyph, the note instead.
    assert 'id="tag-dialog"' not in page.text
    assert "tag-open" not in page.text
    assert "No plan can receive new tags" in page.text
    # The released entry renders tag-free — its review row is gone
    # (freed for re-tagging once another plan exists).
    assert "/corp/wallets/untag" not in page.text

    # The abandoned plan's own page offers no NEW tags either (the
    # retirement made server-side) — the realized record reads the
    # pinned totals.
    detail = await client.get(f"/plans/{plan.id}", params={"tab": "market"})
    assert "Tag an entry against this plan" not in detail.text
    assert "Pinned at abandon" in detail.text


@respx.mock
async def test_fresh_activation_renders_the_ledger_and_offers(client, chain_db):  # noqa: F811
    """The chicken-and-egg fix (the 2026-12-16 live find, plan 2's first
    fresh activation since M16): a plan with NOTHING realized yet — no
    claimed jobs, no tagged entries — still renders the realized
    ledger (the zeroed-render convention realized_ledger's docstring
    names) and with it the tag-offers picker. The offers used to sit
    behind "has anything realized yet", so tagging could never start;
    now the zeroed tiles anchor the estimate and the offers anchor the
    first tag."""
    await _login_director(client)
    _mock_director()
    plan_id = await _export_route(client)
    # #542's floor: the plan predates the fixture entries (dated
    # yesterday), the real-world order.
    plan = await chain_db.get(BuildPlan, plan_id)
    plan.created_at = utc_now() - timedelta(days=2)
    await chain_db.commit()
    # Divisions reconciled, an unassociated expense and sale offered —
    # but no claimed job and no tags: the all-zero ledger.
    await _seed_divisions(chain_db)
    expense = _row(next(_entry_seq), -50_000_000.0, reason="Multibuy materials")
    sale = _row(next(_entry_seq), 250_000_000.0)
    chain_db.add_all([expense, sale])
    await chain_db.commit()

    detail = await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    assert detail.status_code == 200
    # The ledger renders zeroed — the tiles present, the empty state
    # named, the estimate anchored.
    assert 'id="realized-ledger"' in detail.text
    assert "Realized ledger" in detail.text
    assert "Nothing realized yet" in detail.text
    assert "Install actual" in detail.text
    # The offers are the tagging entry point — visible before anything
    # is tagged, with the unassociated rows offered.
    assert "Tag an entry against this plan" in detail.text
    assert 'id="tag-offers"' in detail.text
    assert f'back" value="/plans/{plan_id}?tab=market#tag-offers"' in detail.text
    assert "Multibuy materials" in detail.text
    # The tagged-entries table stays hidden until something is tagged.
    assert "Untag" not in detail.text


@respx.mock
async def test_ledger_rows_carry_the_market_record(client, chain_db):  # noqa: F811
    """The transactions join's sell-side fallback (owner direction
    2026-12-15): ESI points a SELL transaction's journal_ref_id at a
    journal row that never exists in the corp journal (live-verified
    — 5 of 79 dangle), so the sale matches its transaction on
    division + timestamp + amount instead. The ledger's revenue row
    carries the item × quantity, the ref type, and the counterparty
    beside it; buy-side escrow releases keep their primary-ref join;
    an ambiguous match stays out — never a guess."""
    await _login_director(client)
    _mock_director()
    plan, fuel_job, expense, sale = await _seed_route_world(client, chain_db)
    when = utc_now() - timedelta(hours=2)
    # The sale: proceeds +1,050,000, its transaction dangling.
    sold = _row(901_000, 1_050_000.0)
    sold.ref_type = "market_transaction"
    sold.date = when
    sold.second_party_id = 1234  # the rostered main — the counterparty
    # The buy: an escrow release joined by journal_ref_id (primary).
    bought = _row(901_001, -735_000.0)
    bought.ref_type = "market_escrow"
    bought.date = when
    # A second sale whose two candidate transactions share the
    # timestamp and total — ambiguous, so it never attributes.
    ambiguous = _row(901_002, 210_000.0)
    ambiguous.ref_type = "market_transaction"
    ambiguous.date = when
    chain_db.add_all(
        [
            sold,
            bought,
            ambiguous,
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=7_001,
                journal_ref_id=999_999_999,  # never in the journal
                type_id=FUEL,
                is_buy=False,
                quantity=10,
                unit_price=105_000.0,
                client_id=1234,
                date=when,
            ),
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=7_002,
                journal_ref_id=bought.entry_id,
                type_id=4102,  # Test Ice Product
                is_buy=True,
                quantity=98,
                unit_price=7_500.0,
                client_id=None,
                date=when,
            ),
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=7_003,
                journal_ref_id=999_999_998,
                type_id=FUEL,
                is_buy=False,
                quantity=210_000.0,
                unit_price=1.0,
                client_id=None,
                date=when,
            ),
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=7_004,
                journal_ref_id=999_999_997,
                type_id=4102,  # Test Ice Product — the ambiguity's other item
                is_buy=False,
                quantity=1_000,
                unit_price=210.0,
                client_id=None,
                date=when,
            ),
        ]
    )
    await chain_db.commit()
    await tag_entry(
        chain_db, CORP, division=1, entry_id=sold.entry_id, plan_id=plan.id
    )
    await chain_db.commit()

    # The wallets journal: the fallback's item line beside its sale
    # row, the primary join beside the buy, nothing on the ambiguous.
    page = await client.get("/corp/wallets")
    assert page.status_code == 200
    assert "10 × Test Fuel Block" in page.text  # the fallback match
    assert "98 × Test Ice Product" in page.text  # the primary-ref join

    # The ledger's revenue row: item, ref type, and counterparty.
    detail = await client.get(f"/plans/{plan.id}", params={"tab": "market"})
    assert "10 × Test Fuel Block" in detail.text
    assert "<td>Revenue</td>" in detail.text
    assert "market_transaction" in detail.text
    assert "Alpha Pilot" in detail.text

    # The offers share the same row facts (the macro-driven parity,
    # owner direction 2026-12-15): the division label, the ref type,
    # and the counterparty beside the item column — the bought row
    # offers with its escrow ref type and division named.
    assert "Division 1 — Master" in detail.text
    assert "market_escrow" in detail.text
    assert "98 × Test Ice Product" in detail.text


def test_wallet_back_grammar():
    """_wallet_back rebuilds its target from validated parts — only the
    grammar the wallet surfaces generate survives, and the
    request-derived string itself never flows into the redirect
    (CodeQL py/url-redirection, alerts 7–9; the trusted_target rule
    extended to dynamic targets)."""
    from app.routes.corp import _wallet_back

    assert _wallet_back(None) == "/corp/wallets"
    assert _wallet_back("/corp/wallets") == "/corp/wallets"
    assert (
        _wallet_back("/corp/wallets?division=5&dir=expense#journal")
        == "/corp/wallets?division=5&dir=expense#journal"
    )
    assert _wallet_back("/corp/wallets?assoc=job") == "/corp/wallets?assoc=job"
    assert (
        _wallet_back("/plans/14?tab=market#realized-ledger")
        == "/plans/14?tab=market#realized-ledger"
    )
    # The tag-offers anchor (the 2026-12-15 owner find): a tag from
    # the market tab's offers list lands back on the offers block,
    # not the panel top.
    assert (
        _wallet_back("/plans/14?tab=market#tag-offers")
        == "/plans/14?tab=market#tag-offers"
    )
    # Outside the grammar: unknown keys, values, and anchors are
    # dropped; untrusted targets fall back whole.
    assert _wallet_back("/corp/wallets?evil=https://x.example") == "/corp/wallets"
    assert _wallet_back("/corp/wallets?dir=evil") == "/corp/wallets"
    assert _wallet_back("/corp/wallets#evil") == "/corp/wallets"
    assert _wallet_back("https://evil.example") == "/corp/wallets"
    assert _wallet_back("//evil.example") == "/corp/wallets"
    assert _wallet_back("/plans/not-a-number") == "/corp/wallets"


@respx.mock
async def test_replan_fork_releases_the_source_ledger(client, chain_db):  # noqa: F811
    """#387's one semantics for the abandoned state: the Re-run fork's
    auto-abandon (the only auto-abandon path) releases the source's
    tags too — the snapshot pins first, the freed entries re-tag
    against the fork, and the source's record reads the pinned
    totals."""
    from sqlalchemy import select as _select

    from app.models import WalletEntryTag
    await _login_director(client)
    _mock_director()
    source = await _export(chain_db)
    expense = _row(next(_entry_seq), -50_000_000.0, reason="Multibuy materials")
    chain_db.add(expense)
    await chain_db.commit()
    await tag_entry(
        chain_db, CORP, division=1, entry_id=expense.entry_id, plan_id=source.id
    )
    await chain_db.commit()

    fork = await client.post(
        "/plans",
        data={"target": 644, "qty": 10, "from_plan": source.id},
        follow_redirects=False,
    )
    assert fork.status_code == 303
    fork_id = int(fork.headers["location"].rsplit("/", 1)[1].split("?")[0])
    # The route ran on its own session: re-read past the identity map
    # (the _reload_plan recipe from the plans-route tests).
    fresh = (
        (
            await chain_db.execute(
                _select(BuildPlan)
                .where(BuildPlan.id == source.id)
                .execution_options(populate_existing=True)
            )
        )
        .scalar_one()
    )
    assert fresh.status == "abandoned"
    assert fresh.superseded_by_plan_id == fork_id
    # The snapshot pinned before the release.
    assert json.loads(fresh.abandoned_pnl_json)["tagged_expense_total"] == 50_000_000.0
    tags = (
        (
            await chain_db.execute(
                _select(WalletEntryTag).where(WalletEntryTag.plan_id == source.id)
            )
        )
        .scalars()
        .all()
    )
    assert tags == []
    # The freed entry re-tags against the fork.
    moved = await tag_entry(
        chain_db, CORP, division=1, entry_id=expense.entry_id, plan_id=fork_id
    )
    assert moved is not None and moved.plan_id == fork_id


async def test_plan_traded_locations(chain_db):  # noqa: F811
    """#494 (the analytics campaign-where, #490's named follow-on):
    the plan's tagged trades aggregate by location — spent per buy
    location (the expense tags' escrow releases joining their
    transactions), earned per sell location (the revenue tags'
    sales — the primary join, and the dangling-ref fallback ESI's
    sells carry). An untagged trade never lands (the tag-first
    association owns the attribution, never a guess); the NULL
    location (history predating the located-transaction column)
    reads the unnamed bucket; the sort is total-descending."""
    from app.models import UniverseLocation
    from app.wallet import plan_traded_locations

    plan = await _export(chain_db)
    await _seed_divisions(chain_db)
    chain_db.add_all(
        [
            UniverseLocation(
                location_id=6001,
                name="Hek VIII",
                kind="station",
                system_id=None,
                region_id=None,
            ),
            UniverseLocation(
                location_id=6002,
                name="Rens VI",
                kind="station",
                system_id=None,
                region_id=None,
            ),
        ]
    )
    # The buy side: an escrow release tagged as an expense, its
    # transaction located at Hek (the primary join — journal_ref_id).
    buy = _row(next(_entry_seq), -40_000_000.0)
    buy.ref_type = "market_escrow"
    chain_db.add(buy)
    chain_db.add(
        WalletTransaction(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            transaction_id=930_001,
            journal_ref_id=buy.entry_id,
            type_id=FUEL,
            is_buy=True,
            quantity=8000,
            unit_price=5_000.0,
            client_id=None,
            date=buy.date,
            location_id=6001,
        )
    )
    # The sell side one: the primary join at Rens.
    sale1 = _row(next(_entry_seq), 25_000_000.0)
    sale1.ref_type = "market_transaction"
    chain_db.add(sale1)
    chain_db.add(
        WalletTransaction(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            transaction_id=930_002,
            journal_ref_id=sale1.entry_id,
            type_id=FUEL,
            is_buy=False,
            quantity=5000,
            unit_price=5_000.0,
            client_id=None,
            date=sale1.date,
            location_id=6002,
        )
    )
    # The sell side two: the dangling journal ref — the fallback join
    # (division + timestamp + amount), no location (the pre-#458
    # history bucket).
    sale2 = _row(next(_entry_seq), 12_000_000.0)
    sale2.ref_type = "market_transaction"
    chain_db.add(sale2)
    chain_db.add(
        WalletTransaction(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            transaction_id=930_003,
            journal_ref_id=None,
            type_id=FUEL,
            is_buy=False,
            quantity=3000,
            unit_price=4_000.0,
            client_id=None,
            date=sale2.date,
            location_id=None,
        )
    )
    # An untagged trade at Rens — never guessed into the plan.
    stray = _row(next(_entry_seq), -9_000_000.0)
    stray.ref_type = "market_escrow"
    chain_db.add(stray)
    chain_db.add(
        WalletTransaction(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            transaction_id=930_004,
            journal_ref_id=stray.entry_id,
            type_id=FUEL,
            is_buy=True,
            quantity=1800,
            unit_price=5_000.0,
            client_id=None,
            date=stray.date,
            location_id=6002,
        )
    )
    await chain_db.commit()
    for entry in (buy, sale1, sale2):
        await tag_entry(
            chain_db, CORP, division=1, entry_id=entry.entry_id, plan_id=plan.id
        )
    await chain_db.commit()

    rows = await plan_traded_locations(chain_db, plan)
    by_name = {row["name"]: row for row in rows}
    # Hek: the tagged buy alone — 8,000 × 5,000.
    assert by_name["Hek VIII"]["spent"] == 40_000_000.0
    assert by_name["Hek VIII"]["earned"] == 0.0
    # Rens: the tagged sell — 5,000 × 5,000 — never the stray buy.
    assert by_name["Rens VI"]["earned"] == 25_000_000.0
    assert by_name["Rens VI"]["spent"] == 0.0
    # The unnamed bucket: the fallback-matched sell, located NULL.
    unnamed = next(row for row in rows if row["name"] is None)
    assert unnamed["earned"] == 12_000_000.0
    # The sort: Hek first (40M total), Rens second (25M), unnamed
    # last (12M).
    assert [row["name"] for row in rows] == ["Hek VIII", "Rens VI", None]


# --- #542: the window floor, the partial tier, the pagination --------------------


def test_buy_match_hint_marks_partial_baskets():
    """#542's partial tier (pure): a mixed basket — some lines in the
    viewing plan's bill, some not, matching no plan whole — reads its
    overlap counts, in-window only, never beside a full match (the
    relation tiers own that read) or the post-completion warning."""
    from types import SimpleNamespace

    from app.wallet import buy_match_hint

    t0 = utc_now() - timedelta(days=2)
    plan = SimpleNamespace(id=7, completed_at=None)
    bill = frozenset({34, 35})
    facts = [
        (7, "Plan A", bill, t0, None),
        (8, "Plan B", frozenset({36}), t0, None),
    ]

    # A mixed basket in-window: 1 of 2 lines in the viewing plan's
    # bill, the other matching no plan.
    entry = SimpleNamespace(date=t0 + timedelta(hours=1), amount=-100.0)
    mixed = [(34, 10, 5.0), (99, 1, 500.0)]
    assert buy_match_hint(entry, mixed, plan, facts) == {"partial": (1, 2)}

    # A full match owns the read — never partial beside it.
    whole = [(34, 10, 5.0), (35, 2, 3.0)]
    assert buy_match_hint(entry, whole, plan, facts) == {"relation": "this"}

    # Another plan's full match: the destination named, no partial
    # noise on the viewing plan's panel.
    theirs = [(36, 1, 2.0)]
    assert buy_match_hint(entry, theirs, plan, facts) == {
        "relation": "other",
        "names": ["Plan B"],
    }

    # Before the window floor: not this plan's business.
    early = SimpleNamespace(date=t0 - timedelta(hours=1), amount=-100.0)
    assert buy_match_hint(early, mixed, plan, facts) is None

    # Past a completed plan: the hazard warning alone, never partial.
    t1 = utc_now() - timedelta(days=1)
    done = SimpleNamespace(id=7, completed_at=t1)
    facts_done = [(7, "Plan A", bill, t0, t1)]
    late = SimpleNamespace(date=t1 + timedelta(hours=1), amount=-100.0)
    assert buy_match_hint(late, mixed, done, facts_done) == {
        "post_completion": True
    }


@respx.mock
async def test_the_offers_ride_the_plans_window_floor(client, chain_db):  # noqa: F811
    """#542's scope: the offers start at the plan's floor — the
    approved_at stamp (coalescing to created_at), so draft-era
    purchases never surface — and the window paginates: a 25-buy
    shopping run walks pages of 20, the pager riding the tab state."""
    from app.models import BuildPlan

    await _login_director(client)
    _mock_director()
    plan_id = await _export_route(client)
    plan = await chain_db.get(BuildPlan, plan_id)
    plan.created_at = utc_now() - timedelta(days=3)
    # The approval stamp moves the floor past the draft era.
    plan.approved_at = utc_now() - timedelta(days=1, hours=12)
    await chain_db.commit()
    await _seed_divisions(chain_db)

    # A draft-era purchase (after creation, before approval): never
    # offered. Then 25 purchases after approval — the shopping run.
    draft_era = _row(next(_entry_seq), -1_000_000.0, reason="Draft era")
    draft_era.date = plan.created_at + timedelta(hours=1)
    chain_db.add(draft_era)
    run = []
    for index in range(25):
        row = _row(next(_entry_seq), -1_000_000.0, reason=f"Run {index:02d}")
        row.date = plan.approved_at + timedelta(minutes=index + 1)
        chain_db.add(row)
        run.append(row)
    await chain_db.commit()

    # Page 1: the 20 newest of the run — the draft-era buy never
    # surfaces.
    page = (
        await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    ).text
    assert "Run 24" in page and "Run 05" in page
    assert "Run 04" not in page
    assert "Draft era" not in page
    assert "(26" not in page  # the total is the run alone, never the floor-less count

    # Page 2: the remainder, the pager carrying the tab state.
    page2 = (
        await client.get(
            f"/plans/{plan_id}", params={"tab": "market", "tag_page": "2"}
        )
    ).text
    assert "Run 04" in page2 and "Run 00" in page2
    assert "Run 05" not in page2
    assert 'class="pagination"' in page2
    assert "25 offered" in page2
    # The pager's own links (the owner's find: the chips carried the
    # wrong param name — page 1's URL changed, the offers never did):
    # each chip reads tag_page and lands at the offers' anchor.
    assert (
        f'href="/plans/{plan_id}?tab=market&amp;tag_page=1#tag-offers"' in page2
    )
    assert (
        f'href="/plans/{plan_id}?tab=market&amp;tag_page=2#tag-offers"' in page2
    )


@respx.mock
async def test_ore_composed_plans_impute_their_minerals(chain_db):  # noqa: F811
    """#549 (the owner's ore-cost rule) → #565 (raw materials account
    no matter what): every plan's raw rows impute at the pinned buy
    market's ask walk — composition-independent. The shared
    compressed-ore purchase can't tag per-plan and the refined
    minerals carry no wallet entry, and a raw-composed plan's
    untagged purchases read the same way: the as-if-purchased line is
    the standing estimate, the tags' coverage netting per type. A
    move-marked row never double-counts."""
    plan = await _export(chain_db)
    # Pin The Forge and give it a book: tritanium at 4.0.
    plan.market_json = json.dumps(
        {"id": 1, "kind": "region", "name": "The Forge", "region_id": 10000002}
    )
    chain_db.add_all(
        [
            MarketOrder(
                order_id=9201,
                region_id=10000002,
                type_id=34,
                system_id=30000142,
                location_id=60003760,
                is_buy_order=False,
                price=4.0,
                volume_remain=100_000_000,
                volume_total=100_000_000,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
        ]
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
    trit = (
        (
            await chain_db.execute(
                select(BuildPlanMaterial).where(
                    BuildPlanMaterial.plan_id == plan.id,
                    BuildPlanMaterial.type_id == 34,
                )
            )
        )
        .scalar_one()
    )

    # The raw composition: the minerals impute exactly as the ore
    # composition's — composition-independent, the owner's "no matter
    # what" rule (#565 supersedes #550's carve-out).
    plan.ore_minerals = "raw"
    await chain_db.commit()
    ledger = await realized_ledger(chain_db, plan, nodes)
    assert ledger["imputed_expense_total"] == pytest.approx(
        trit.required_qty * 4.0
    )
    # The ore composition reads the same line — and the expense_total
    # carries it beside the tagged share.
    plan.ore_minerals = "ore"
    await chain_db.commit()
    ledger = await realized_ledger(chain_db, plan, nodes)
    assert ledger["imputed_expense_total"] == pytest.approx(
        trit.required_qty * 4.0
    )
    assert ledger["expense_total"] == pytest.approx(
        ledger["tagged_expense_total"] + ledger["imputed_expense_total"]
    )
    # The net carries the line like the move rule's own.
    assert (
        ledger["net_realized"]
        == ledger["tagged_revenue_total"]
        - ledger["install_actual"]
        - ledger["tagged_expense_total"]
        - ledger["imputed_expense_total"]
    )

    # A move-marked mineral row stays the move walk's own — the
    # imputation never double-counts the explicit marking.
    trit.acquire_via = MOVE_ACQUIRE
    await chain_db.commit()
    move_only = await realized_ledger(chain_db, plan, nodes)
    assert move_only["imputed_expense_total"] == pytest.approx(
        trit.required_qty * 4.0
    )


@respx.mock
async def test_the_auto_pin_walks_the_imputed_line(chain_db):  # noqa: F811
    """#554 (the owner's analytics gap find): the AUTO buy-market pin —
    every current plan's own shape — resolves to the multi-hub
    cheapest ask walk (#490's engine, the pickup bill's own walk), so
    the imputed line carries the minerals' ask-walk bill instead of
    degrading to zero. The specific-hub pin keeps its own book; no
    enabled hub (or no pin) reads the zeroed honest floor."""
    plan = await _export(chain_db)
    # The ore composition (the export's default) imputes the minerals.
    plan.market_json = json.dumps({"id": 0, "kind": "auto", "name": "Auto"})
    # The Forge's book: tritanium at 2.5 — the walk's cheapest ask.
    chain_db.add_all(
        [
            MarketOrder(
                order_id=9301,
                region_id=10000002,
                type_id=34,
                system_id=30000142,
                location_id=60003760,
                is_buy_order=False,
                price=2.5,
                volume_remain=100_000_000,
                volume_total=100_000_000,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
        ]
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
    trit = (
        (
            await chain_db.execute(
                select(BuildPlanMaterial).where(
                    BuildPlanMaterial.plan_id == plan.id,
                    BuildPlanMaterial.type_id == 34,
                )
            )
        )
        .scalar_one()
    )

    ledger = await realized_ledger(chain_db, plan, nodes)
    assert ledger["imputed_expense_total"] == pytest.approx(
        trit.required_qty * 2.5
    )


@respx.mock
async def test_a_tagged_mineral_purchase_overrides_the_imputation(chain_db):  # noqa: F811
    """#555's follow-on (the owner's rule): a tagged mineral purchase
    REPLACES the imputed estimate for the type it covers — the demand
    nets per type, the realized overriding, never double-counting. The
    uncovered minerals keep their ask-walk imputation."""
    plan = await _export(chain_db)  # ore-composed by default
    plan.market_json = json.dumps(
        {"id": 1, "kind": "region", "name": "The Forge", "region_id": 10000002}
    )
    chain_db.add_all(
        [
            MarketOrder(
                order_id=9401,
                region_id=10000002,
                type_id=34,
                system_id=30000142,
                location_id=60003760,
                is_buy_order=False,
                price=2.5,
                volume_remain=100_000_000,
                volume_total=100_000_000,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
        ]
    )
    trit = (
        (
            await chain_db.execute(
                select(BuildPlanMaterial).where(
                    BuildPlanMaterial.plan_id == plan.id,
                    BuildPlanMaterial.type_id == 34,
                )
            )
        )
        .scalar_one()
    )
    nodes = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )
    # Before the tag: the tritanium imputes at the ask walk.
    ledger = await realized_ledger(chain_db, plan, nodes)
    assert ledger["imputed_expense_total"] == pytest.approx(
        trit.required_qty * 2.5
    )
    assert ledger["tagged_expense_total"] == 0.0

    # The tagged tritanium purchase — the entry, its transaction line,
    # and the tag covering the type's whole requirement.
    entry = _row(
        next(_entry_seq), -(trit.required_qty * 2.5), reason="Mineral buy"
    )
    chain_db.add_all(
        [
            entry,
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=9402,
                journal_ref_id=entry.entry_id,
                type_id=34,
                is_buy=True,
                quantity=trit.required_qty,
                unit_price=2.5,
                client_id=None,
                date=entry.date,
            ),
            WalletEntryTag(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                entry_id=entry.entry_id,
                plan_id=plan.id,
                state="tagged",
                kind="expense",
                note="Mineral buy",
            ),
        ]
    )
    await chain_db.commit()

    ledger = await realized_ledger(chain_db, plan, nodes)
    # The realized tag replaced the tritanium's imputation: the
    # imputed line reads zero (the only booked mineral), the tagged
    # expense carries the purchase.
    assert ledger["imputed_expense_total"] == pytest.approx(0.0)
    assert ledger["tagged_expense_total"] == pytest.approx(
        trit.required_qty * 2.5
    )


@respx.mock
async def test_a_tagged_raw_purchase_covers_its_type(chain_db):  # noqa: F811
    """#565's generalization: the coverage netting is TYPE-general —
    the imputed line's subject is the plan's raw rows, minerals and
    everything else (the ice product here), so a tag naming a
    non-mineral raw covers its quantity exactly as a mineral tag does,
    and the raw row itself imputes at the ask walk when nothing covers
    it (composition-independent, the owner's no-matter-what rule)."""
    plan = await _export(chain_db)
    plan.market_json = json.dumps(
        {"id": 1, "kind": "region", "name": "The Forge", "region_id": 10000002}
    )
    chain_db.add_all(
        [
            MarketOrder(
                order_id=9501,
                region_id=10000002,
                type_id=34,
                system_id=30000142,
                location_id=60003760,
                is_buy_order=False,
                price=2.5,
                volume_remain=100_000_000,
                volume_total=100_000_000,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
            MarketOrder(
                order_id=9502,
                region_id=10000002,
                type_id=4102,
                system_id=30000142,
                location_id=60003760,
                is_buy_order=False,
                price=0.5,
                volume_remain=1_000_000,
                volume_total=1_000_000,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
        ]
    )
    await chain_db.commit()
    rows = {
        row.type_id: row
        for row in (
            (
                await chain_db.execute(
                    select(BuildPlanMaterial).where(
                        BuildPlanMaterial.plan_id == plan.id
                    )
                )
            )
            .scalars()
            .all()
        )
    }
    trit = rows[34]
    ice = rows[4102]
    nodes = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )

    # Before the tag: both raw rows impute — the ice included, the
    # ask-walk average standing in for the untagged share.
    ledger = await realized_ledger(chain_db, plan, nodes)
    assert ledger["imputed_expense_total"] == pytest.approx(
        trit.required_qty * 2.5 + ice.required_qty * 0.5
    )

    # A tagged ice purchase — the entry, its transaction line, and the
    # tag naming the type.
    entry = _row(next(_entry_seq), -(ice.required_qty * 0.5), reason="Ice buy")
    chain_db.add_all(
        [
            entry,
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=9503,
                journal_ref_id=entry.entry_id,
                type_id=4102,
                is_buy=True,
                quantity=ice.required_qty,
                unit_price=0.5,
                client_id=None,
                date=entry.date,
            ),
            WalletEntryTag(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                entry_id=entry.entry_id,
                plan_id=plan.id,
                state="tagged",
                kind="expense",
                note="Ice buy",
            ),
        ]
    )
    await chain_db.commit()

    ledger = await realized_ledger(chain_db, plan, nodes)
    # The ice's realized tag replaced its imputation; the tritanium
    # keeps its ask-walk estimate; the expense_total carries both
    # halves.
    assert ledger["imputed_expense_total"] == pytest.approx(
        trit.required_qty * 2.5
    )
    assert ledger["tagged_expense_total"] == pytest.approx(
        ice.required_qty * 0.5
    )
    assert ledger["expense_total"] == pytest.approx(
        ledger["tagged_expense_total"] + ledger["imputed_expense_total"]
    )


@respx.mock
async def test_a_tagged_ore_purchase_nets_the_refined_yield(chain_db):  # noqa: F811
    """#555's follow-on, the ore half: a tag naming a COMPRESSED ORE
    covers the minerals its refined yield produces at the plan's own
    pinned context — the fixture's 62.10% NPC-station rate (Reprocessing
    5, Simple-family 4, Efficiency absent) over Compressed Veldspar's
    400 tritanium per 100 units. The covered share leaves the imputed
    demand; the remainder keeps its ask-walk estimate."""
    from tests.test_plans_routes import _seed_ore_world

    plan = await _export(chain_db)
    plan.market_json = json.dumps(
        {"id": 1, "kind": "region", "name": "The Forge", "region_id": 10000002}
    )
    await _seed_ore_world(chain_db)
    chain_db.add_all(
        [
            MarketOrder(
                order_id=9501,
                region_id=10000002,
                type_id=34,
                system_id=30000142,
                location_id=60003760,
                is_buy_order=False,
                price=2.5,
                volume_remain=100_000_000,
                volume_total=100_000_000,
                min_volume=1,
                range="region",
                issued=utc_now() - timedelta(days=1),
                duration=90,
            ),
        ]
    )
    trit = (
        (
            await chain_db.execute(
                select(BuildPlanMaterial).where(
                    BuildPlanMaterial.plan_id == plan.id,
                    BuildPlanMaterial.type_id == 34,
                )
            )
        )
        .scalar_one()
    )
    nodes = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )
    # A tagged 100-unit Compressed Veldspar purchase: the yield covers
    # int(100 × 400 × 0.621 / 100) = 248 tritanium.
    entry = _row(next(_entry_seq), -1_000_000.0, reason="Ore buy")
    chain_db.add_all(
        [
            entry,
            WalletTransaction(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                transaction_id=9502,
                journal_ref_id=entry.entry_id,
                type_id=62516,
                is_buy=True,
                quantity=100,
                unit_price=10_000.0,
                client_id=None,
                date=entry.date,
            ),
            WalletEntryTag(
                owner_type="corporation",
                owner_id=CORP,
                division=1,
                entry_id=entry.entry_id,
                plan_id=plan.id,
                state="tagged",
                kind="expense",
                note="Ore buy",
            ),
        ]
    )
    await chain_db.commit()

    ledger = await realized_ledger(chain_db, plan, nodes)
    assert ledger["imputed_expense_total"] == pytest.approx(
        (trit.required_qty - 248) * 2.5
    )
