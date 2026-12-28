"""The automatic job association (#394's durable capture): industry
fee entries carry the Job ID in context_id, and the join —
journal ⋈ industry_jobs ⋈ the CURRENT build_plan_jobs claims —
attributes actual install cost per plan. The capture pass (riding the
claims pass) writes that association as the plan's expense record, so
it outlives the claims' own departure at completion: the live join
went dark exactly when the money-forward surfaces needed it (#394's
diagnosis), and the captured row is the fix. The output-location
signal (owner direction 2026-12-23, the live plan-7 case) rides the
same pass: the job's own synced delivery into a plan's claimed home
container outranks the claim walk — it may re-attribute a capture the
walk mis-attributed, and it captures fee entries whose claims
departed before the wallet sync landed them (the late-landing
window). The walk itself never moves a capture. Real exported plans
over the golden chain (nodes carry install_json, claims come from the
real matcher), so the claims-pass pairing is proven through the real
refresh path."""

import json
from datetime import timedelta

import pytest
import respx

from app.db import utc_now
from app.models import (
    BuildPlan,
    CorpMarketOrder,
    WalletDivision,
    WalletJournal,
    WalletTransaction,
)
from app.plans import refresh_job_claims
from app.wallet import (
    capture_plan_fees,
    job_fee_entries,
    observed_market_rates,
    plan_install_actuals,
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
    REACTION_BP,
    _export,
    _job,
    _node,
)

# Journal entry ids per test world (unique across the file).
_entry_seq = iter(range(700_000, 800_000))


def _fee(
    job_id: int | None,
    amount: float,
    *,
    ref_type: str = "manufacturing",
    division: int = 1,
    days_ago: float = 1,
) -> WalletJournal:
    """A fee-shaped journal row: context_id carries the Job ID."""
    return WalletJournal(
        owner_type="corporation",
        owner_id=CORP,
        division=division,
        entry_id=next(_entry_seq),
        date=utc_now() - timedelta(days=days_ago),
        ref_type=ref_type,
        description="fee",
        reason=None,
        amount=amount,
        balance=0.0,
        context_id=job_id,
        first_party_id=CORP,
        second_party_id=None,
    )


async def _seed_divisions(
    db, *, reconcile: bool = True, baseline_days_ago: float | None = None
) -> None:
    db.add(
        WalletDivision(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            name=None,
            reconcile=reconcile,
            baseline_at=(
                utc_now() - timedelta(days=baseline_days_ago)
                if baseline_days_ago is not None
                else None
            ),
        )
    )
    # Division 2: never reconciled (the opt-in stays off for it).
    db.add(
        WalletDivision(
            owner_type="corporation",
            owner_id=CORP,
            division=2,
            name=None,
            reconcile=False,
            baseline_at=None,
        )
    )
    await db.flush()


async def _export_and_claim_two_nodes(db):
    """A plan over the golden chain with two claimed nodes: one
    manufacturing (fuel blocks) and one reaction (carbide), each with
    its synced industry job claimed by the real matcher."""
    plan = await _export(db)
    fuel_job = _job(blueprint_type_id=FUEL_BP, activity_id=1)
    reaction_job = _job(blueprint_type_id=REACTION_BP, activity_id=9)
    db.add_all([fuel_job, reaction_job])
    await refresh_job_claims(db)
    await db.commit()
    fuel = await _node(db, plan.id, FUEL)
    carbide = await _node(db, plan.id, CARBIDE)
    return plan, fuel, carbide, fuel_job, reaction_job


async def test_fees_attribute_per_plan_and_node(chain_db):  # noqa: F811
    plan, fuel, carbide, fuel_job, reaction_job = (
        await _export_and_claim_two_nodes(chain_db)
    )
    await _seed_divisions(chain_db)
    # The live fee-pair shape: manufacturing + industry_job_tax sharing
    # the Job ID; the reaction job's fee; and a same-job fee in the
    # unreconciled division 2 (the opt-in gate excludes it).
    chain_db.add_all(
        [
            _fee(fuel_job.job_id, -100.0, ref_type="manufacturing"),
            _fee(fuel_job.job_id, -10.0, ref_type="industry_job_tax"),
            _fee(reaction_job.job_id, -25.0, ref_type="industry_job_tax"),
            _fee(fuel_job.job_id, -999.0, division=2),
        ]
    )
    await chain_db.commit()
    await capture_plan_fees(chain_db)
    await chain_db.commit()

    actuals = await plan_install_actuals(chain_db, plan)

    assert actuals["claimed_jobs"] == 2
    assert actuals["entry_count"] == 3
    assert actuals["fee_jobs"] == 2
    assert actuals["actual_total"] == 135.0
    assert actuals["per_node"][fuel.id] == {
        "actual": 110.0,
        "jobs": 1,
        "entries": 2,
    }
    assert actuals["per_node"][carbide.id] == {
        "actual": 25.0,
        "jobs": 1,
        "entries": 1,
    }

    entries = await job_fee_entries(chain_db, CORP)
    assert len(entries) == 3
    assert {row.plan_id for row in entries} == {plan.id}
    assert {row.job_id for row in entries} == {fuel_job.job_id, reaction_job.job_id}


async def test_association_requires_the_division_opt_in(chain_db):  # noqa: F811
    """Association is never required (owner direction): with the
    division's reconcile flag off, fees and claims both exist but
    nothing associates."""
    plan, fuel, carbide, fuel_job, reaction_job = (
        await _export_and_claim_two_nodes(chain_db)
    )
    await _seed_divisions(chain_db, reconcile=False)
    chain_db.add_all(
        [
            _fee(fuel_job.job_id, -100.0),
            _fee(reaction_job.job_id, -25.0, ref_type="industry_job_tax"),
        ]
    )
    await chain_db.commit()
    await capture_plan_fees(chain_db)
    await chain_db.commit()

    actuals = await plan_install_actuals(chain_db, plan)

    assert actuals["claimed_jobs"] == 2  # claims exist…
    assert actuals["actual_total"] == 0.0  # …but associate nothing
    assert actuals["entry_count"] == 0
    assert actuals["per_node"] == {}
    assert await job_fee_entries(chain_db, CORP) == []


async def test_baseline_never_gates_fee_association(chain_db):  # noqa: F811
    """#394's wallet/reconcile fix: the per-division baseline cutoff
    keeps dismissing history on the CURATED surfaces, but a fee that
    joins a claimed job is a mechanical expense — never curation
    noise — so the capture takes entries on both sides of the cutoff
    without deleting or moving anything."""
    plan, fuel, carbide, fuel_job, reaction_job = (
        await _export_and_claim_two_nodes(chain_db)
    )
    # Baseline two days back: under the old live join the 3-day-old
    # fee was history; the capture takes both.
    await _seed_divisions(chain_db, baseline_days_ago=2)
    chain_db.add_all(
        [
            _fee(fuel_job.job_id, -100.0, days_ago=3),
            _fee(fuel_job.job_id, -10.0, ref_type="industry_job_tax", days_ago=1),
        ]
    )
    await chain_db.commit()
    await capture_plan_fees(chain_db)
    await chain_db.commit()

    actuals = await plan_install_actuals(chain_db, plan)

    assert actuals["entry_count"] == 2
    assert actuals["actual_total"] == 110.0


async def test_capture_is_the_record_not_the_claim(chain_db):  # noqa: F811
    """The durable association's invariance (#394, owner direction
    2026-12-17): the capture lands the fee against the plan whose
    claim joined it, once — a claim that later moves re-associates
    nothing, because the job executed against the plan that claimed it
    at capture time. The live join moved fees with claims; the record
    stays."""
    older = await _export(chain_db)
    newer = await _export(chain_db)
    older.created_at = older.created_at - timedelta(days=1)
    job = _job(blueprint_type_id=FUEL_BP, activity_id=1)
    chain_db.add(job)
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    await _seed_divisions(chain_db)
    chain_db.add(_fee(job.job_id, -100.0))
    await chain_db.commit()
    await capture_plan_fees(chain_db)
    await chain_db.commit()

    # The one-claim rule gives the job to the older plan; the capture
    # records the fee against it.
    before = await plan_install_actuals(chain_db, older)
    assert before["actual_total"] == 100.0
    assert (await plan_install_actuals(chain_db, newer))["actual_total"] == 0.0

    # Abandon the older plan and re-run the real rewrite: the claim
    # moves to the live plan, the captured record does not — the job
    # executed against the plan that claimed it.
    older.status = "abandoned"
    await refresh_job_claims(chain_db)
    await chain_db.commit()

    assert (await plan_install_actuals(chain_db, older))["actual_total"] == 100.0
    after = await plan_install_actuals(chain_db, newer)
    assert after["actual_total"] == 0.0
    entries = await job_fee_entries(chain_db, CORP)
    assert len(entries) == 1 and entries[0].plan_id == older.id


async def test_output_location_outranks_the_walk(chain_db):  # noqa: F811
    """The durable signal (owner direction 2026-12-23, the live
    plan-7 case): two plans of the same target type share the
    one-claim walk, so a job matching both lands on the OLDER plan —
    but its output_location_id names the YOUNGER plan's claimed home
    container, and the output location outranks the walk: the capture
    attributes to the plan the job delivered into, re-attributing the
    capture the walk had already written."""
    older = await _export(chain_db)
    newer = await _export(chain_db)
    older.created_at = utc_now() - timedelta(days=2)
    newer.created_at = utc_now() - timedelta(days=1)
    older.owned_containers_json = json.dumps({"manufacturing": 111})
    newer.owned_containers_json = json.dumps({"manufacturing": 222})
    await chain_db.commit()
    # Matches both plans (started after both exports): the walk gives
    # it to the older plan. The job's own delivery fact says newer.
    job = _job(
        blueprint_type_id=FUEL_BP,
        activity_id=1,
        status="delivered",
        start_date=utc_now() - timedelta(hours=12),
        output_location_id=222,
    )
    chain_db.add(job)
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    await _seed_divisions(chain_db)
    chain_db.add(_fee(job.job_id, -100.0))
    await chain_db.commit()

    # The walk alone captures for the older plan — the record-not-
    # the-claim shape.
    await capture_plan_fees(chain_db)
    await chain_db.commit()
    assert (await plan_install_actuals(chain_db, older))["actual_total"] == 100.0
    assert (await plan_install_actuals(chain_db, newer))["actual_total"] == 0.0

    # The full pass carries the output-location attribution: the
    # capture moves to the plan the job delivered into.
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    assert (await plan_install_actuals(chain_db, older))["actual_total"] == 0.0
    assert (await plan_install_actuals(chain_db, newer))["actual_total"] == 100.0
    entries = await job_fee_entries(chain_db, CORP)
    assert len(entries) == 1 and entries[0].plan_id == newer.id


async def test_output_location_captures_after_completion(chain_db):  # noqa: F811
    """The late-landing window (live 2026-12-23: the wallet sync
    backfilled ~23h of fee entries after a restart, by which time the
    jobs had delivered and the plan had left draft/active): a
    claimless fee entry still attributes through the output-location
    signal — the plan's snapshot outlives its claim, so the fee lands
    against the plan the job ran for, terminal state or not."""
    plan = await _export(chain_db)
    plan.created_at = utc_now() - timedelta(days=2)
    plan.status = "sales"
    plan.completed_at = utc_now()
    plan.owned_containers_json = json.dumps({"manufacturing": 333})
    await chain_db.commit()
    job = _job(
        blueprint_type_id=FUEL_BP,
        activity_id=1,
        status="delivered",
        start_date=utc_now() - timedelta(days=1),
        output_location_id=333,
    )
    chain_db.add(job)
    await _seed_divisions(chain_db)
    chain_db.add(_fee(job.job_id, -80.0))
    await chain_db.commit()

    await refresh_job_claims(chain_db)
    await chain_db.commit()

    actuals = await plan_install_actuals(chain_db, plan)
    assert actuals["actual_total"] == 80.0
    assert actuals["fee_jobs"] == 1


async def test_pre_export_delivery_never_attributes(chain_db):  # noqa: F811
    """The window filter: a job that started BEFORE the plan's export
    belongs to a previous effort even when it delivered into the
    container the plan later claimed — the walk's own rule, kept for
    the signal."""
    plan = await _export(chain_db)
    plan.created_at = utc_now() - timedelta(days=1)
    plan.owned_containers_json = json.dumps({"manufacturing": 444})
    await chain_db.commit()
    job = _job(
        blueprint_type_id=FUEL_BP,
        activity_id=1,
        status="delivered",
        start_date=utc_now() - timedelta(days=2),
        output_location_id=444,
    )
    chain_db.add(job)
    await _seed_divisions(chain_db)
    chain_db.add(_fee(job.job_id, -60.0))
    await chain_db.commit()

    await refresh_job_claims(chain_db)
    await chain_db.commit()

    assert await job_fee_entries(chain_db, CORP) == []


async def test_non_fee_and_unclaimed_contexts_stay_out(chain_db):  # noqa: F811
    """The pre-filter and the join gate: a donation citing a claimed
    job's id never associates (ref_type), a fee for an unclaimed job
    joins no claim, and a fee citing an unknown id joins no job."""
    plan, fuel, carbide, fuel_job, reaction_job = (
        await _export_and_claim_two_nodes(chain_db)
    )
    unclaimed = _job(blueprint_type_id=FUEL_BP, activity_id=1)
    # Same blueprint and activity as the claimed one — but installed
    # before the plan was exported, so the matcher never claims it.
    unclaimed.start_date = plan.created_at - timedelta(days=30)
    chain_db.add(unclaimed)
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    await _seed_divisions(chain_db)
    chain_db.add_all(
        [
            _fee(
                fuel_job.job_id,
                -5_000_000.0,
                ref_type="player_donation",
            ),
            _fee(unclaimed.job_id, -100.0),
            _fee(424_242_424, -50.0),
        ]
    )
    await chain_db.commit()
    await capture_plan_fees(chain_db)
    await chain_db.commit()

    assert await job_fee_entries(chain_db, CORP) == []
    actuals = await plan_install_actuals(chain_db, plan)
    assert actuals["claimed_jobs"] == 2
    assert actuals["actual_total"] == 0.0


async def test_capture_survives_completion(chain_db):  # noqa: F811
    """#394's headline: the fee association outlives the claims' own
    departure. The claims pass correlates draft/active plans only and
    its diff-rewrite drops the rest — the live join went dark at
    completion exactly when the money-forward surfaces needed it. The
    captured record keeps reading: sales, finished, and archived plans
    all carry the install costs their jobs actually cost."""
    plan, fuel, carbide, fuel_job, reaction_job = (
        await _export_and_claim_two_nodes(chain_db)
    )
    await _seed_divisions(chain_db)
    chain_db.add_all(
        [
            _fee(fuel_job.job_id, -100.0, ref_type="manufacturing"),
            _fee(fuel_job.job_id, -10.0, ref_type="industry_job_tax"),
            _fee(reaction_job.job_id, -25.0, ref_type="industry_job_tax"),
        ]
    )
    await chain_db.commit()
    await capture_plan_fees(chain_db)
    await chain_db.commit()

    # Completion: the claims leave on the next pass…
    plan.status = "sales"
    plan.completed_at = utc_now()
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    from sqlalchemy import select

    from app.models import BuildPlanJob, BuildPlanNode

    leftover = (
        await chain_db.execute(
            select(BuildPlanJob).where(BuildPlanJob.plan_id == plan.id)
        )
    ).scalars().all()
    assert leftover == []

    # …and the captured record still composes the ledger's install
    # half, terminal state or not.
    actuals = await plan_install_actuals(chain_db, plan)
    assert actuals["actual_total"] == 135.0
    assert actuals["fee_jobs"] == 2
    assert actuals["claimed_jobs"] == 2  # the captured record, not the live claims
    from app.wallet import realized_ledger

    nodes = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )
    ledger = await realized_ledger(chain_db, plan, list(nodes))
    assert ledger["install_actual"] == 135.0
    assert ledger["net_realized"] == -135.0


async def test_capture_is_idempotent(chain_db):  # noqa: F811
    """The capture pass runs every claims pass; only the delta
    writes. Re-running against an unchanged world adds nothing — the
    #329 WAL-churn lesson applied to the new table."""
    from sqlalchemy import select

    from app.models import BuildPlanFee

    plan, fuel, carbide, fuel_job, reaction_job = (
        await _export_and_claim_two_nodes(chain_db)
    )
    await _seed_divisions(chain_db)
    chain_db.add_all(
        [
            _fee(fuel_job.job_id, -100.0, ref_type="manufacturing"),
            _fee(fuel_job.job_id, -10.0, ref_type="industry_job_tax"),
        ]
    )
    await chain_db.commit()

    first = await capture_plan_fees(chain_db)
    await chain_db.commit()
    again = await capture_plan_fees(chain_db)
    await chain_db.commit()

    assert first == 2
    assert again == 0
    rows = (
        (
            await chain_db.execute(
                select(BuildPlanFee).where(BuildPlanFee.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(rows) == 2


@respx.mock
async def test_the_ledger_itemizes_the_captured_fees(client, chain_db):  # noqa: F811
    """#548 (the owner's ledger-items find): the captured fees render
    as the realized ledger's ITEMIZED install costs — the automatic
    association beside the curated tags, the install-actual tile's own
    line items, with no untag action (the capture is the record,
    never a tag)."""
    from tests.test_plans_routes import _export, _login

    await _login(client)
    plan_id = await _export(client)
    fuel_job = _job(blueprint_type_id=FUEL_BP, activity_id=1)
    chain_db.add(fuel_job)
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    await _seed_divisions(chain_db)
    chain_db.add_all(
        [
            _fee(fuel_job.job_id, -100.0),
            _fee(fuel_job.job_id, -10.0, ref_type="industry_job_tax"),
        ]
    )
    await chain_db.commit()
    await capture_plan_fees(chain_db)
    await chain_db.commit()

    from app.wallet import realized_ledger

    plan = await chain_db.get(BuildPlan, plan_id)
    read = await realized_ledger(chain_db, plan, [])
    assert len(read["fees"]) == 2
    assert all(
        row["fee"] and row["job_id"] == fuel_job.job_id for row in read["fees"]
    )
    assert read["install_actual"] == 110.0  # the tile's own itemization

    page = (
        await client.get(f"/plans/{plan_id}", params={"tab": "market"})
    ).text
    assert page.count("<td>Install fee</td>") == 2
    assert f"job {fuel_job.job_id}" in page
    # The capture is the record: no untag action rides the fee rows.
    assert page.count('title="Remove the tag"') == 0


@respx.mock
async def test_plan_detail_install_tile_shows_actuals(client, chain_db):  # noqa: F811
    """The Market panel's install tile: the estimate stands until fees
    land, then the actual clause counts up (n of m jobs' fees) and the
    value flips once every claimed job's fees are recorded."""
    from tests.test_plans_routes import _export, _login

    await _login(client)
    plan_id = await _export(client)
    # Two claimed jobs (the matcher's FUEL and reaction nodes), one
    # fee recorded — the partial clause.
    fuel_job = _job(blueprint_type_id=FUEL_BP, activity_id=1)
    reaction_job = _job(blueprint_type_id=REACTION_BP, activity_id=9)
    chain_db.add_all([fuel_job, reaction_job])
    await refresh_job_claims(chain_db)
    await chain_db.commit()
    await _seed_divisions(chain_db)
    chain_db.add(_fee(fuel_job.job_id, -100.0))
    await chain_db.commit()
    await capture_plan_fees(chain_db)
    await chain_db.commit()

    response = await client.get(f"/plans/{plan_id}", params={"tab": "market"})

    assert response.status_code == 200
    assert "jobs' fees" in response.text
    assert "100.00 Ƶ" in response.text
    assert "1 of 2" in response.text

    # The second job's fee lands: complete — the tile names the actual.
    chain_db.add(
        _fee(reaction_job.job_id, -25.0, ref_type="industry_job_tax")
    )
    await chain_db.commit()
    await capture_plan_fees(chain_db)
    await chain_db.commit()

    response = await client.get(f"/plans/{plan_id}", params={"tab": "market"})

    assert response.status_code == 200
    assert "every claimed job's fees recorded" in response.text
    assert "125.00 Ƶ" in response.text


async def test_observed_market_rates_reads_the_wallets_own_record(chain_db):  # noqa: F811
    """The observed drag (owner direction 2026-12-23): located sales
    pair with their per-sale tax on division + timestamp; live orders
    pair with their placement fee stamps — unlocated history stays out
    (never a guessed location), and a stamp shared by two orders
    never guesses. Both rates read from the wallet's own record."""
    station = 60005686
    await _seed_divisions(chain_db)
    now = utc_now()

    def _entry(ref_type: str, amount: float, date, *, division: int = 1):
        return WalletJournal(
            owner_type="corporation",
            owner_id=CORP,
            division=division,
            entry_id=next(_entry_seq),
            date=date,
            ref_type=ref_type,
            description="fee",
            reason=None,
            amount=amount,
            balance=0.0,
            context_id=None,
            first_party_id=CORP,
            second_party_id=None,
        )

    def _order(order_id: int, issued, *, price: float, volume: int = 10):
        return CorpMarketOrder(
            owner_type="corporation",
            owner_id=CORP,
            order_id=order_id,
            region_id=10000002,
            type_id=FUEL,
            location_id=station,
            is_buy_order=False,
            price=price,
            volume_remain=volume,
            volume_total=volume,
            min_volume=1,
            escrow=None,
            range="station",
            issued=issued,
            duration=90,
            issued_by=1234,
            wallet_division=1,
        )

    def _tx(tx_id: int, date, *, quantity: int, unit_price: float, location):
        return WalletTransaction(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            transaction_id=tx_id,
            journal_ref_id=None,
            type_id=FUEL,
            is_buy=False,
            quantity=quantity,
            unit_price=unit_price,
            client_id=9000001,
            date=date,
            location_id=location,
        )

    sale_date = now - timedelta(days=1)
    chain_db.add_all(
        [
            # A located sale (10M proceeds) with its 3.375% tax pair…
            _tx(
                700_600_001,
                sale_date,
                quantity=10,
                unit_price=1_000_000.0,
                location=station,
            ),
            _entry("transaction_tax", -337_500.0, sale_date),
            # …and unlocated history whose tax stays out of the rate.
            _tx(
                700_600_002,
                now - timedelta(days=2),
                quantity=5,
                unit_price=1_000_000.0,
                location=None,
            ),
            _entry("transaction_tax", -168_750.0, now - timedelta(days=2)),
            # A live order (11M value) with its placement fee pair…
            _order(710_000_001, now - timedelta(days=3), price=1_100_000.0),
            _entry("brokers_fee", -7_700.0, now - timedelta(days=3)),
            _entry("market_provider_tax", -5_500.0, now - timedelta(days=3)),
            # …and two orders sharing one fee stamp — never a guess.
            _order(710_000_002, now - timedelta(days=4), price=900_000.0),
            _order(710_000_003, now - timedelta(days=4), price=800_000.0),
            _entry("brokers_fee", -6_600.0, now - timedelta(days=4)),
            _entry("market_provider_tax", -4_400.0, now - timedelta(days=4)),
        ]
    )
    await chain_db.commit()

    rates = await observed_market_rates(chain_db, CORP, station, FUEL)

    assert rates.sale_rate == pytest.approx(337_500.0 / 10_000_000.0)
    assert rates.listing_rate == pytest.approx(13_200.0 / 11_000_000.0)
