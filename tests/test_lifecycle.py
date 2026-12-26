"""M9's lifecycle variant, slice 1 tests: the boundary events the
refresh tick derives when a wave's deliveries land (delivered-vs-
scheduled, never a persisted snapshot — the computed-on-render rule),
the in-app notifications they write (one per plan per landed wave, the
latest wave only, terminal completion once), the sell-side re-check
readings (the at-calculation pin at export, the boundary drift trail),
and the settled-verdicts ledger (open decisions retire as reality
resolves, never disappearing silently)."""

import json
import re
from datetime import timedelta

import respx
from sqlalchemy import select

from app.db import utc_now
from app.lifecycle import (
    cumulative_runs,
    finish_sales_plan,
    landed_waves,
    lifecycle_pass,
    market_drift,
    next_recheck_wave,
    record_calculation_reading,
    settled_verdicts,
    sold_out_pass,
    unread_notification_counts,
    unread_notifications,
)
from app.models import (
    BuildPlan,
    BuildPlanJob,
    BuildPlanMarketReading,
    BuildPlanNode,
    BuildPlanNotification,
    IndustryJob,
    MarketOrder,
    WalletEntryTag,
    WalletJournal,
    WalletTransaction,
)
from app.scheduler import SchedJob, schedule_waves
from tests.test_planner_chain import (  # noqa: F401  (fixture)
    CARBIDE,
    FUEL,
    TYPHOON,
    chain_db,
)
from tests.test_planner_plan import MAIN, planner_db  # noqa: F401  (fixture)
from tests.test_wave_surface import _login, _manual_plan

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
FORGE = 10000002
CORP = 98000001
PURCHASED = 999

CEILINGS_MAIN = {MAIN: {"manufacturing": 1, "research": 1, "reaction": 1}}

# Transaction ids unique across the file (the wallet_transactions key is
# owner × transaction_id).
_tx_seq = iter(range(600_000, 700_000))


async def _reload_plan(db, plan_id) -> BuildPlan:
    # populate_existing, not expire_all + get: an expired identity-map
    # instance refreshes through a sync path on async sessions
    # (MissingGreenlet) — a fresh select with populate_existing
    # refreshes the cached row properly.
    return (
        await db.execute(
            select(BuildPlan)
            .where(BuildPlan.id == plan_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


def _schedule():
    """A hand-derivable schedule: node A (phase 1) as three 1-run jobs
    on the budget-1 manufacturing slot — W1 @0, W2 @6, W3 @12 — then
    node B (phase 2, reaction pool) as one 2-run job, phase 2 snapping
    past A's 12.18h end to W4 @18."""
    jobs = [
        SchedJob(
            character_id=MAIN, type_id=101, phase=1, activity_id=1,
            runs=1, hours=0.18,
        ),
        SchedJob(
            character_id=MAIN, type_id=101, phase=1, activity_id=1,
            runs=1, hours=0.18,
        ),
        SchedJob(
            character_id=MAIN, type_id=101, phase=1, activity_id=1,
            runs=1, hours=0.18,
        ),
        SchedJob(
            character_id=MAIN, type_id=202, phase=2, activity_id=11,
            runs=2, hours=1.5,
        ),
    ]
    return schedule_waves(jobs, ceilings=CEILINGS_MAIN, window_hours=6)


async def _node(db, plan_id, type_id) -> BuildPlanNode:
    return (
        (
            await db.execute(
                select(BuildPlanNode).where(
                    BuildPlanNode.plan_id == plan_id,
                    BuildPlanNode.type_id == type_id,
                )
            )
        )
        .scalars()
        .one()
    )


async def _notifications(db, plan_id) -> list[BuildPlanNotification]:
    return (
        (
            await db.execute(
                select(BuildPlanNotification).where(
                    BuildPlanNotification.plan_id == plan_id
                )
            )
        )
        .scalars()
        .all()
    )


async def _readings(db, plan_id) -> list[BuildPlanMarketReading]:
    return (
        (
            await db.execute(
                select(BuildPlanMarketReading).where(
                    BuildPlanMarketReading.plan_id == plan_id
                )
            )
        )
        .scalars()
        .all()
    )


def _ask(order_id, type_id, price) -> MarketOrder:
    return MarketOrder(
        order_id=order_id,
        region_id=FORGE,
        type_id=type_id,
        system_id=30000142,
        location_id=60003760,
        is_buy_order=False,
        price=price,
        volume_remain=10_000,
        volume_total=10_000,
        min_volume=1,
        range="region",
        issued=utc_now(),
        duration=90,
    )


def _synced_job(job_id, *, activity_id, blueprint_type_id, **fields):
    """A synced corp industry job (the correlation tests' shape)."""
    defaults = dict(
        owner_type="corporation",
        owner_id=CORP,
        job_id=job_id,
        installer_id=MAIN,
        activity_id=activity_id,
        blueprint_type_id=blueprint_type_id,
        runs=1,
        successful_runs=None,
        status="active",
        start_date=utc_now() - timedelta(hours=1),
        end_date=None,
        completed_date=None,
        station_id=None,
    )
    defaults.update(fields)
    return IndustryJob(**defaults)


async def _active_plan(db, *, delivered=None) -> BuildPlan:
    """The manual wave fixture as the lifecycle pass sees it: active,
    activation-anchored, with hand-materialized delivery (the pass's
    input contract — the refresh tick wrote those columns)."""
    plan_id = await _manual_plan(db)
    plan = await db.get(BuildPlan, plan_id)
    plan.status = "active"
    plan.activated_at = utc_now() - timedelta(hours=3)
    if delivered:
        for type_id, qty in delivered.items():
            (await _node(db, plan_id, type_id)).delivered_qty = qty
    await db.commit()
    return plan


# --- Pure: the boundary derivation -----------------------------------------------


def test_cumulative_runs_through_each_wave():
    """The delivery threshold: per wave, each node's cumulative
    installed runs through that wave — the wave's own jobs plus every
    earlier wave's."""
    schedule = _schedule()
    assert [wave.index for wave in schedule.waves] == [1, 2, 3, 4]
    cumulative = cumulative_runs(schedule)
    assert cumulative[1] == {(101, 1): 1}
    assert cumulative[2] == {(101, 1): 2}
    assert cumulative[3] == {(101, 1): 3}
    assert cumulative[4] == {(101, 1): 3, (202, 2): 2}


def test_landed_waves_read_the_delivered_facts():
    """A wave is landed when its cumulative runs are delivered, in
    product units — the threshold is cumulative across the whole
    schedule, so an undelivered earlier node blocks later waves from
    reading landed (the nudge claims the plan's work through the wave
    has fully arrived), and nothing delivered lands nothing."""
    schedule = _schedule()
    products = {(101, 1): 1, (202, 2): 1}

    # Nothing delivered: nothing landed.
    assert landed_waves(schedule, {}, products) == set()

    # Node A two products in: waves 1 and 2 landed, wave 3 not.
    assert landed_waves(schedule, {(101, 1): 2}, products) == {1, 2}

    # Everything delivered: all four landed.
    landed = landed_waves(schedule, {(101, 1): 3, (202, 2): 2}, products)
    assert landed == {1, 2, 3, 4}

    # B alone delivered, A never installed: the cumulative threshold
    # blocks every wave — wave 4's landing requires A's runs too.
    assert landed_waves(schedule, {(202, 2): 2}, products) == set()


def test_landed_waves_count_product_units():
    """The threshold multiplies runs by products-per-run: a node
    delivering 40 products per run needs its run count covered, not
    its job count."""
    schedule = _schedule()
    products = {(101, 1): 40, (202, 2): 1}
    # 40 products = exactly wave 1's one run.
    assert landed_waves(schedule, {(101, 1): 40}, products) == {1}
    # 39 products: wave 1 has not landed.
    assert landed_waves(schedule, {(101, 1): 39}, products) == set()


def test_landed_waves_cap_the_threshold_at_the_requirement():
    """The live-found edge (plan 8's fuel blocks): a single-run node
    whose batch exceeds its requirement — qty 15 at 40 products per
    run — is delivered when its REQUIREMENT is satisfied (the
    refresh's own delivered semantics, sticky and capped at qty),
    never when the full 40 land. Uncapped callers keep the raw
    product threshold."""
    schedule = _schedule()
    products = {(101, 1): 40, (202, 2): 1}
    qty = {(101, 1): 15, (202, 2): 2}

    # 15 delivered satisfies the capped obligation (min(40, 15)) — in
    # every wave the node appears in (its obligation is fully met);
    # wave 4 still waits on node B.
    assert landed_waves(schedule, {(101, 1): 15}, products, qty) == {1, 2, 3}
    # Without the requirement map: the raw 40-product threshold.
    assert landed_waves(schedule, {(101, 1): 15}, products) == set()


def test_next_recheck_wave_is_the_first_outstanding():
    """The Market panel's next re-check slot: the first wave not yet
    landed, None when every wave has."""
    schedule = _schedule()
    assert next_recheck_wave(schedule, {1, 2}).index == 3
    assert next_recheck_wave(schedule, {1, 2, 3, 4}) is None
    assert next_recheck_wave(schedule, set()).index == 1


# --- The tick's pass: notifications + readings ------------------------------------


async def test_pass_notifies_the_landed_wave(chain_db):  # noqa: F811
    """Wave 1's delivery (the fuel node's first 1-run job) lands: one
    notification naming the wave, its job count, whose it was, and the
    next install point — the nudge the wave model exists to deliver."""
    plan = await _active_plan(chain_db, delivered={FUEL: 1})
    written = await lifecycle_pass(chain_db, plan=plan, prior_status="draft")
    await chain_db.commit()

    assert [row.kind for row in written] == ["wave_ready"]
    (row,) = await _notifications(chain_db, plan.id)
    assert row.wave_index == 1
    payload = json.loads(row.payload_json)
    assert payload["wave"] == 1
    assert payload["jobs"] == 1
    assert payload["characters"] == [{"name": "Test Pilot", "jobs": 1}]
    assert payload["next"] == {"wave": 2, "day": "day 0.2"}  # W2 installs at 6h
    # No book at the default hub: the notification stands on the
    # delivered facts alone, and no all-NULL reading is written.
    assert await _readings(chain_db, plan.id) == []


async def test_pass_dedupes_across_ticks(chain_db):  # noqa: F811
    """The quiet rule's storage half: a second pass over the same
    delivered facts writes nothing — one notification per plan per
    landed wave."""
    plan = await _active_plan(chain_db, delivered={FUEL: 1})
    await lifecycle_pass(chain_db, plan=plan, prior_status="draft")
    await chain_db.commit()

    written = await lifecycle_pass(chain_db, plan=plan, prior_status="active")
    await chain_db.commit()
    assert written == []
    assert len(await _notifications(chain_db, plan.id)) == 1


async def test_pass_notifies_only_the_latest_wave(chain_db):  # noqa: F811
    """Several waves land between ticks (the app was down, the owner
    was away): ONE notification for the latest — never historical
    noise — with the wave's own facts."""
    plan = await _active_plan(chain_db, delivered={FUEL: 2, CARBIDE: 4})
    written = await lifecycle_pass(chain_db, plan=plan, prior_status="draft")
    await chain_db.commit()

    assert [row.wave_index for row in written] == [4]
    payload = json.loads(written[0].payload_json)
    assert payload["jobs"] == 1  # wave 4: the carbide's second job
    assert payload["next"] is None  # no further waves
    assert len(await _notifications(chain_db, plan.id)) == 1


async def test_pass_skips_drafts(chain_db):  # noqa: F811
    """A draft has nothing executing: no wave events even when the
    delivery columns somehow read (the honest empty state)."""
    plan_id = await _manual_plan(chain_db)
    plan = await chain_db.get(BuildPlan, plan_id)
    (await _node(chain_db, plan_id, FUEL)).delivered_qty = 1
    await chain_db.commit()

    written = await lifecycle_pass(chain_db, plan=plan, prior_status="draft")
    assert written == []


async def test_pass_notifies_completion_on_the_transition(chain_db):  # noqa: F811
    """The terminal notice fires on the active→sales transition (the
    complete action) — once, never retroactively for plans that
    completed before the variant landed."""
    plan = await _active_plan(chain_db)
    plan.status = "sales"
    written = await lifecycle_pass(chain_db, plan=plan, prior_status="active")
    await chain_db.commit()
    assert [row.kind for row in written] == ["complete"]
    payload = json.loads(written[0].payload_json)
    assert payload == {"target": "Typhoon", "units": 10}

    # A pass that sees the plan already past the build writes nothing.
    written = await lifecycle_pass(chain_db, plan=plan, prior_status="sales")
    assert written == []
    assert len(await _notifications(chain_db, plan.id)) == 1


async def test_pass_writes_the_boundary_reading_when_prices_exist(chain_db):  # noqa: F811
    """The sell re-check rides the boundary event: with a book at the
    hub, the reading records the live sell side at the event — the
    drift trail the Market panel deltas against."""
    chain_db.add(_ask(9001, TYPHOON, 75_000_000.0))
    await chain_db.commit()
    plan = await _active_plan(chain_db, delivered={FUEL: 1})

    written = await lifecycle_pass(chain_db, plan=plan, prior_status="draft")
    await chain_db.commit()
    assert [row.kind for row in written] == ["wave_ready"]

    (reading,) = await _readings(chain_db, plan.id)
    assert reading.kind == "boundary"
    assert reading.wave_index == 1
    assert reading.sell_per == 75_000_000.0
    assert reading.sell_value == 75_000_000.0 * 10  # ten Typhoons


# --- The export pin ----------------------------------------------------------------


@respx.mock
async def test_export_pins_the_calculation_reading(client, chain_db):  # noqa: F811
    """The at-calculation pin writes at export, after the synchronous
    refresh, at the default hub — the basis the drift clauses and
    boundary readings delta against."""
    chain_db.add(_ask(9002, TYPHOON, 74_000_000.0))
    await chain_db.commit()
    await _login(client)

    response = await client.post(
        "/plans",
        data={"target": TYPHOON, "qty": 10, "name": "Pin test"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[-1])

    (reading,) = await _readings(chain_db, plan_id)
    assert reading.kind == "calculation"
    assert reading.wave_index is None
    assert reading.sell_per == 74_000_000.0


# --- The sell-down pass (#387) -----------------------------------------------------


def _sale(quantity: int, *, date=None, unit_price: float = 70_000_000.0):
    """One sell-side corp wallet transaction of the plan's target —
    the sold half's ground truth (the market presence's basis)."""
    return WalletTransaction(
        owner_type="corporation",
        owner_id=CORP,
        division=1,
        transaction_id=next(_tx_seq),
        journal_ref_id=None,
        type_id=TYPHOON,
        is_buy=False,
        quantity=quantity,
        unit_price=unit_price,
        client_id=9000001,
        date=date or utc_now(),
    )


async def _sales_plan(db) -> BuildPlan:
    """A SALES plan: the build done, the sell-down tracking."""
    plan_id = await _manual_plan(db)
    plan = await db.get(BuildPlan, plan_id)
    plan.status = "sales"
    plan.completed_at = utc_now() - timedelta(hours=1)
    await db.commit()
    return plan


# Journal entry ids unique across the file.
_entry_seq = iter(range(810_000, 820_000))


def _tagged_sale(quantity: int, plan_id: int, *, date=None):
    """A sale whose journal entry carries a tagged revenue claim to
    the plan — the ledger association the tag-first rule reads: the
    entry's id is the transaction's journal_ref_id, so the ownership
    map's primary join claims it."""
    tx = _sale(quantity, date=date)
    tx.journal_ref_id = next(_entry_seq)
    entry = WalletJournal(
        owner_type="corporation",
        owner_id=CORP,
        division=1,
        entry_id=tx.journal_ref_id,
        date=tx.date,
        ref_type="market_transaction",
        description="Market sale",
        reason=None,
        amount=quantity * tx.unit_price,
        balance=0.0,
        context_id=tx.transaction_id,
        first_party_id=CORP,
        second_party_id=tx.client_id,
    )
    tag = WalletEntryTag(
        owner_type="corporation",
        owner_id=CORP,
        division=1,
        entry_id=entry.entry_id,
        state="tagged",
        plan_id=plan_id,
        node_id=None,
        kind="revenue",
        note=None,
    )
    return [tx, entry, tag]


async def test_sold_out_pass_finishes_on_the_target_count(chain_db):  # noqa: F811
    """Sales → finished is automatic: the sold count against the plan's
    target units (the wallet-transactions join, bounded at export —
    split targets included) reaches the target → the plan finishes and
    the sold_out notification lands, once. Partial sales hold the
    plan in sales."""
    plan = await _sales_plan(chain_db)
    # Seven of ten sold: the plan waits.
    chain_db.add(_sale(4))
    chain_db.add(_sale(3))
    await chain_db.commit()
    written = await sold_out_pass(chain_db, plan)
    await chain_db.commit()
    assert written == []
    plan = await _reload_plan(chain_db, plan.id)
    assert plan.status == "sales" and plan.finished_at is None

    # Sold out — including a split target (4 + 3 + 3 across two
    # markets): finished, with the boundary's facts.
    chain_db.add(_sale(3))
    await chain_db.commit()
    written = await sold_out_pass(chain_db, plan)
    await chain_db.commit()
    assert [row.kind for row in written] == ["sold_out"]
    plan = await _reload_plan(chain_db, plan.id)
    assert plan.status == "finished" and plan.finished_at is not None
    payload = json.loads(written[0].payload_json)
    assert payload["target"] == "Typhoon"
    assert payload["units"] == 10
    assert payload["sold"] == 10
    assert payload["proceeds"] == 700_000_000.0

    # The pass is one-way: a finished plan never re-runs.
    assert await sold_out_pass(chain_db, plan) == []
    assert len(await _notifications(chain_db, plan.id)) == 1


async def test_sold_out_pass_counts_the_plans_own_campaign(chain_db):  # noqa: F811
    """The campaign window (the plan-owned rule): a successor campaign
    of the same type selling through never finishes the predecessor —
    its sales fall outside the predecessor's window, which closes at
    the successor's export — while the predecessor's own sales still
    do, with the boundary's facts reading its own count, never the
    type's additive total."""
    predecessor = await _sales_plan(chain_db)
    predecessor.created_at = utc_now() - timedelta(hours=10)
    predecessor.completed_at = utc_now() - timedelta(hours=9)
    await chain_db.commit()

    # The successor campaign: same corporation and type, exported after
    # the predecessor, already selling.
    successor_id = await _manual_plan(chain_db)
    successor = await chain_db.get(BuildPlan, successor_id)
    successor.status = "sales"
    successor.created_at = utc_now() - timedelta(hours=5)
    successor.completed_at = utc_now() - timedelta(hours=4)
    await chain_db.commit()

    # The successor's twelve sell through — the predecessor stays put
    # (the additive whole-type window finished it here, before).
    chain_db.add(_sale(12, date=utc_now() - timedelta(hours=3)))
    await chain_db.commit()
    assert await sold_out_pass(chain_db, predecessor) == []
    predecessor = await _reload_plan(chain_db, predecessor.id)
    assert predecessor.status == "sales" and predecessor.finished_at is None

    # The predecessor's own ten — inside its own window — finish it,
    # with the count and proceeds reading its campaign alone.
    chain_db.add(_sale(10, date=utc_now() - timedelta(hours=7)))
    await chain_db.commit()
    written = await sold_out_pass(chain_db, predecessor)
    await chain_db.commit()
    assert [row.kind for row in written] == ["sold_out"]
    payload = json.loads(written[0].payload_json)
    assert payload["units"] == 10
    assert payload["sold"] == 10
    assert payload["proceeds"] == 700_000_000.0


async def test_sold_out_pass_reads_the_tag_attribution(chain_db):  # noqa: F811
    """The tag-first rule (owner direction 2026-12-22, the live plan-7
    case): a sale tagged to the PREDECESSOR's campaign never counts
    toward the successor — even inside its window — so a predecessor's
    sell-down cannot finish the successor early; the successor's own
    tagged sales still do."""
    predecessor = await _sales_plan(chain_db)
    predecessor.created_at = utc_now() - timedelta(hours=10)
    predecessor.completed_at = utc_now() - timedelta(hours=9)
    await chain_db.commit()
    successor_id = await _manual_plan(chain_db)
    successor = await chain_db.get(BuildPlan, successor_id)
    successor.status = "sales"
    successor.created_at = utc_now() - timedelta(hours=5)
    successor.completed_at = utc_now() - timedelta(hours=4)
    await chain_db.commit()

    # Ten tagged to the predecessor, inside the successor's window —
    # without the tag the successor (units 10) would finish on them.
    chain_db.add_all(
        _tagged_sale(10, predecessor.id, date=utc_now() - timedelta(hours=3))
    )
    await chain_db.commit()
    assert await sold_out_pass(chain_db, successor) == []
    successor = await _reload_plan(chain_db, successor.id)
    assert successor.status == "sales" and successor.finished_at is None

    # The successor's own ten, tagged to its campaign — the tag counts
    # them: finished, with its own count and proceeds alone.
    chain_db.add_all(_tagged_sale(10, successor.id, date=utc_now() - timedelta(hours=2)))
    await chain_db.commit()
    written = await sold_out_pass(chain_db, successor)
    await chain_db.commit()
    assert [row.kind for row in written] == ["sold_out"]
    payload = json.loads(written[0].payload_json)
    assert payload["sold"] == 10
    assert payload["proceeds"] == 700_000_000.0


async def test_sold_out_pass_skips_non_sales_plans(chain_db):  # noqa: F811
    """The pass reads SALES plans only — a finished or active plan with
    sales on the books stays where it is (the active plan hasn't built
    yet; the finished plan already landed its boundary)."""
    plan_id = await _manual_plan(chain_db)
    plan = await chain_db.get(BuildPlan, plan_id)
    chain_db.add(_sale(20))
    await chain_db.commit()
    assert await sold_out_pass(chain_db, plan) == []
    plan = await _reload_plan(chain_db, plan_id)
    assert plan.status == "draft"


@respx.mock
async def test_detail_renders_the_sold_out_notice(client, chain_db):  # noqa: F811
    """The sold-out notice renders in the lifecycle vocabulary — the
    target, the count, the proceeds, and the final-tagging handoff."""
    await _login(client)
    plan = await _sales_plan(chain_db)
    chain_db.add(_sale(10, unit_price=72_000_000.0))
    await chain_db.commit()
    await sold_out_pass(chain_db, plan)
    await chain_db.commit()

    text = (await client.get(f"/plans/{plan.id}")).text
    assert "Sold out — Typhoon ×10" in text
    assert "10 units sold through the market" in text
    assert "archive when the books are final" in text


# --- The surfaces ------------------------------------------------------------------


@respx.mock
async def test_detail_renders_and_dismisses_notifications(
    client, chain_db  # noqa: F811
):
    """The notification boxes render on the plan detail (static
    scaffolding, payload slots) and the dismiss route marks one read —
    the box goes, the event's facts stay recorded."""
    await _login(client)
    plan = await _active_plan(chain_db, delivered={FUEL: 1})
    await lifecycle_pass(chain_db, plan=plan, prior_status="draft")
    await chain_db.commit()

    text = (await client.get(f"/plans/{plan.id}")).text
    assert "Wave 1 deliveries landed — 1 job complete" in text
    assert "Next installs: wave 2, day 0.2" in text
    # The roster characters underline (the owner's review direction):
    # who has jobs coming up reads at a glance, the counts stay muted.
    assert '<span class="who">Test Pilot</span> — 1 job' in text
    assert f'action="/plans/{plan.id}/notifications/' in text

    (row,) = await _notifications(chain_db, plan.id)
    response = await client.post(
        f"/plans/{plan.id}/notifications/{row.id}/read", follow_redirects=False
    )
    assert response.status_code == 303
    text = (await client.get(f"/plans/{plan.id}")).text
    assert "Wave 1 deliveries landed" not in text
    await chain_db.refresh(row)
    assert row.read_at is not None


@respx.mock
async def test_detail_renders_the_completion_notice(client, chain_db):  # noqa: F811
    """The terminal notice renders in the same vocabulary — the plan's
    own target and count, the sell-down handoff."""
    await _login(client)
    plan = await _active_plan(chain_db)
    plan.status = "sales"
    await lifecycle_pass(chain_db, plan=plan, prior_status="active")
    await chain_db.commit()

    text = (await client.get(f"/plans/{plan.id}")).text
    assert "Build complete — Typhoon ×10" in text


@respx.mock
async def test_plans_listing_carries_the_unread_dot(client, chain_db):  # noqa: F811
    """The plans listing's unread dot (the owner's review direction):
    an untitled right-edge column, one dot per plan with unread
    events — the count rides the hover, never the cell."""
    await _login(client)
    plan = await _active_plan(chain_db, delivered={FUEL: 1})
    await lifecycle_pass(chain_db, plan=plan, prior_status="draft")
    await chain_db.commit()

    text = (await client.get("/plans")).text
    assert '<th class="notify-col" aria-label="Notifications"></th>' in text
    assert re.search(
        r'class="notify-dot" title="1 unread notification —', text
    )
    # No count text in the cell — the dot alone, the number on hover.
    assert not re.search(r'notify-dot[^>]*>\s*\d', text)


async def test_unread_counts_group_per_plan(chain_db):  # noqa: F811
    """The listing's grouped read: unread rows per plan, nothing for
    plans without events."""
    plan = await _active_plan(chain_db, delivered={FUEL: 1})
    await lifecycle_pass(chain_db, plan=plan, prior_status="draft")
    await chain_db.commit()
    other_id = await _manual_plan(chain_db)

    assert await unread_notification_counts(chain_db) == {plan.id: 1}
    assert await unread_notifications(chain_db, other_id) == []


@respx.mock
async def test_detail_market_drift_clauses(client, chain_db):  # noqa: F811
    """The sell re-check's readout: the sell tile carries the drift
    against the at-calculation pin, the profit tile the pin itself and
    the next delivery event to await."""
    await _login(client)
    chain_db.add(_ask(9003, TYPHOON, 75_000_000.0))
    await chain_db.commit()
    plan = await _active_plan(chain_db, delivered={FUEL: 1})
    # Priced installs so the profit (and its at-calculation pin)
    # resolves — the manual fixture's nodes carry no install math.
    priced = json.dumps(
        {
            "total": 1_000_000.0,
            "base_value": 800_000.0,
            "system_index": 0.25,
            "priced_types": 1,
            "missing_types": 0,
        }
    )
    for type_id in (FUEL, CARBIDE, TYPHOON):
        (await _node(chain_db, plan.id, type_id)).install_json = priced
    await chain_db.commit()
    await lifecycle_pass(chain_db, plan=plan, prior_status="draft")
    await chain_db.commit()
    # The at-calculation pin: what the export would have read.
    await record_calculation_reading(chain_db, plan=plan)
    await chain_db.commit()

    text = (await client.get(f"/plans/{plan.id}")).text
    assert "since calculation:" in text
    assert "at calculation:" in text
    assert "next re-check: W2 delivery (day 0.3)" in text


async def test_market_drift_degrades_without_bases(chain_db):  # noqa: F811
    """Every drift slot is None when its basis is missing — no pin, no
    price: the degrade convention, never a guessed number. The next
    re-check still derives from the schedule (nothing delivered: the
    first wave's delivery is the next event)."""
    from app.scheduler import schedule_plan

    plan = await _active_plan(chain_db)
    schedule = await schedule_plan(chain_db, plan=plan)
    nodes = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )
    drift = await market_drift(
        chain_db,
        plan=plan,
        schedule=schedule,
        nodes=nodes,
        current_sell_per=None,
    )
    assert drift["at_sell_per"] is None
    assert drift["at_profit"] is None
    assert drift["sell_drift"] is None
    assert drift["next_wave"] == 1


async def test_market_drift_reads_the_threaded_landed(chain_db):  # noqa: F811
    """#325 slice 4's coherence call: `landed` threads the render's
    one derivation through — the drift's next re-check reads the set
    it is given, never a second computation. An empty set points at
    wave 1 even when the delivered facts would land waves 1–2; a full
    set points past the end (None)."""
    from app.scheduler import schedule_plan

    plan = await _active_plan(chain_db, delivered={FUEL: 2})
    schedule = await schedule_plan(chain_db, plan=plan)
    nodes = (
        (
            await chain_db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )

    # The internal derivation would land waves 1–2 (next: W3); the
    # threaded set wins.
    drift = await market_drift(
        chain_db,
        plan=plan,
        schedule=schedule,
        nodes=nodes,
        current_sell_per=None,
        landed=frozenset(),
    )
    assert drift["next_wave"] == 1
    drift = await market_drift(
        chain_db,
        plan=plan,
        schedule=schedule,
        nodes=nodes,
        current_sell_per=None,
        landed=frozenset({1, 2, 3, 4}),
    )
    assert drift["next_wave"] is None


async def test_settled_verdicts_retire_on_commitment(chain_db):  # noqa: F811
    """The ledger's retirement rule: a build-verdict row retires when
    its jobs install (running reads the observed start, delivered the
    observed end), a purchase row when the commodity sits in the pool —
    and an untouched row stays open."""
    from app.plans import plan_job_views

    plan = await _active_plan(chain_db)
    fuel = await _node(chain_db, plan.id, FUEL)
    carbide = await _node(chain_db, plan.id, CARBIDE)
    purchased = await _node(chain_db, plan.id, PURCHASED)
    # The fuel node is running (its job installed 1h ago); the carbide
    # delivered 30 minutes ago; the purchased node's commodity sits in
    # the pool.
    fuel.state = "running"
    carbide.state = "complete"
    purchased.available_qty = purchased.qty
    finished = utc_now() - timedelta(minutes=30)
    chain_db.add_all(
        [
            _synced_job(990_101, activity_id=1, blueprint_type_id=FUEL),
            _synced_job(
                990_102,
                activity_id=11,
                blueprint_type_id=CARBIDE,
                runs=2,
                successful_runs=2,
                status="delivered",
                end_date=finished,
                completed_date=finished,
            ),
        ]
    )
    await chain_db.flush()
    chain_db.add_all(
        [
            BuildPlanJob(
                plan_id=plan.id,
                node_id=fuel.id,
                owner_type="corporation",
                owner_id=CORP,
                job_id=990_101,
            ),
            BuildPlanJob(
                plan_id=plan.id,
                node_id=carbide.id,
                owner_type="corporation",
                owner_id=CORP,
                job_id=990_102,
            ),
        ]
    )
    await chain_db.commit()

    nodes_by_key = {
        (row.type_id, row.phase): row
        for row in (
            (
                await chain_db.execute(
                    select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
                )
            )
            .scalars()
            .all()
        )
    }
    job_views = await plan_job_views(chain_db, plan.id)
    rows = [
        {"type_id": FUEL, "phase": 1, "name": "Test Fuel Block"},
        {"type_id": CARBIDE, "phase": 2, "name": "Tungsten Carbide"},
        {"type_id": PURCHASED, "phase": 1, "name": "Purchased Thing"},
        {"type_id": TYPHOON, "phase": 3, "name": "Typhoon"},
    ]
    open_rows, settled = settled_verdicts(
        rows, nodes_by_key, job_views, plan.activated_at
    )
    assert [row["name"] for row in open_rows] == ["Typhoon"]
    facts = {row["name"]: row["fact"] for row in settled}
    assert facts["Test Fuel Block"] == "running since day 0.1"
    assert facts["Tungsten Carbide"] == "built, delivered day 0.1"
    assert facts["Purchased Thing"] == "purchased — in the pool"


@respx.mock
async def test_detail_renders_the_settled_line(client, chain_db):  # noqa: F811
    """The detail's Market panel: open decisions only — a running
    node's verdict row leaves the table and its fact joins the settled
    line below it."""
    await _login(client)
    plan = await _active_plan(chain_db)
    fuel = await _node(chain_db, plan.id, FUEL)
    fuel.state = "running"
    chain_db.add(_synced_job(990_201, activity_id=1, blueprint_type_id=FUEL))
    await chain_db.flush()
    chain_db.add(
        BuildPlanJob(
            plan_id=plan.id,
            node_id=fuel.id,
            owner_type="corporation",
            owner_id=CORP,
            job_id=990_201,
        )
    )
    await chain_db.commit()

    text = (await client.get(f"/plans/{plan.id}")).text
    assert "Settled since calculation:" in text
    assert "Test Fuel Block — running since day 0.1" in text


# --- The render cache's tick half (#329, finding 1) ------------------------------------


async def test_lifecycle_pass_shares_the_generation_cache(
    chain_db, monkeypatch  # noqa: F811
):
    """The tick's consumer and the page renders share one cache (#329,
    finding 1): whichever consumer of a generation arrives first
    derives, the others read — the pass no longer re-derives per plan
    per tick behind the renders' backs — and the tick's
    post-materialization bump starts the next generation, so the next
    pass derives against the world that tick just wrote."""
    import app.scheduler as scheduler

    plan = await _active_plan(chain_db, delivered={FUEL: 1})
    calls: list[int] = []
    real = scheduler._derive_plan_schedule

    async def spy(db, *, plan, effective_window):
        calls.append(plan.id)
        return await real(db, plan=plan, effective_window=effective_window)

    monkeypatch.setattr(scheduler, "_derive_plan_schedule", spy)

    await lifecycle_pass(chain_db, plan=plan, prior_status="draft")
    await chain_db.commit()
    assert len(calls) == 1

    # The quiet-rule pass re-reads the same generation's schedule —
    # one derivation, two passes.
    written = await lifecycle_pass(chain_db, plan=plan, prior_status="active")
    await chain_db.commit()
    assert written == []
    assert len(calls) == 1

    # The tick's bump ends the generation: the next pass re-derives.
    scheduler.bump_schedule_generation()
    await lifecycle_pass(chain_db, plan=plan, prior_status="active")
    await chain_db.commit()
    assert len(calls) == 2
    assert len(await _notifications(chain_db, plan.id)) == 1


async def test_finish_sales_plan_carries_the_manual_flag(chain_db):  # noqa: F811
    """#518, the plan-7 find: the shared sales → finished transition's
    manual half — the flag rides the payload so the surfaces read
    which path fired, while the automatic pass's rows stay unflagged.
    The transition itself is the same either way: the stamp, the
    one-way notification guard."""
    plan = await _sales_plan(chain_db)
    chain_db.add_all(_tagged_sale(10, plan.id))
    await chain_db.commit()

    written = await finish_sales_plan(
        chain_db, plan, sold=10, proceeds=700_000_000.0, manual=True
    )
    await chain_db.commit()
    assert [row.kind for row in written] == ["sold_out"]
    plan = await _reload_plan(chain_db, plan.id)
    assert plan.status == "finished" and plan.finished_at is not None
    payload = json.loads(written[0].payload_json)
    assert payload["manual"] is True
    assert payload["sold"] == 10 and payload["units"] == 10

    # The guard: a second write never lands.
    assert await finish_sales_plan(chain_db, plan, sold=10, proceeds=0.0) == []
    assert len(await _notifications(chain_db, plan.id)) == 1

    # The automatic path stays unflagged.
    other = await _sales_plan(chain_db)
    chain_db.add_all(_tagged_sale(10, other.id))
    await chain_db.commit()
    written = await sold_out_pass(chain_db, other)
    await chain_db.commit()
    assert "manual" not in json.loads(written[0].payload_json)


async def test_contract_sale_joins_the_sold_count(chain_db):  # noqa: F811
    """#480 (the plan-7 case's named follow-on): the associated
    contract's completion payment joins the plan-owned sold count as
    the contract half — one synthetic sale row (the snapshotted units
    at the payment's realized average), so the bar, the burn-down,
    and the sold-out pass read it beside market sales by
    construction. The association outlives the pruned listing (no
    contracts row needed); the sold-out freeze holds — a payment
    after the stamp never re-counts."""
    from app.presence import plan_sell_rate

    plan = await _sales_plan(chain_db)
    plan.created_at = utc_now() - timedelta(days=2)
    plan.completed_at = utc_now() - timedelta(days=1)
    plan.contract_id = 239384813
    plan.contract_units = 10
    payment_date = utc_now() - timedelta(hours=12)
    await chain_db.commit()
    chain_db.add(
        WalletJournal(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            entry_id=830_001,
            date=payment_date,
            ref_type="contract_price_payment_corp",
            description="Contract payment",
            reason=None,
            amount=5_000_000.0,
            balance=0.0,
            context_id=239384813,
            first_party_id=9000001,
            second_party_id=CORP,
        )
    )
    # A payment to ANOTHER contract never counts.
    chain_db.add(
        WalletJournal(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            entry_id=830_002,
            date=payment_date,
            ref_type="contract_price_payment_corp",
            description="Contract payment",
            reason=None,
            amount=99_000_000.0,
            balance=0.0,
            context_id=111_222,
            first_party_id=9000001,
            second_party_id=CORP,
        )
    )
    # The corp ACCEPTING (paying) a contract is an expense, never a
    # sale — the direction gates.
    chain_db.add(
        WalletJournal(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            entry_id=830_003,
            date=payment_date,
            ref_type="contract_price_payment_corp",
            description="Contract payment",
            reason=None,
            amount=-42_000_000.0,
            balance=0.0,
            context_id=239384813,
            first_party_id=CORP,
            second_party_id=9000001,
        )
    )
    await chain_db.commit()

    rate = await plan_sell_rate(chain_db, plan)
    assert rate is not None
    assert rate.sold == 10
    assert rate.proceeds == 5_000_000.0
    # One synthetic sale row, at the payment's realized average.
    (sale_date, sale_qty, sale_price) = rate.sales[0]
    assert sale_qty == 10 and sale_price == 500_000.0
    assert sale_date == payment_date

    # The sold-out pass reads the contract half: 10 of 10 units sold
    # finishes the plan — no market sale ever needed.
    written = await sold_out_pass(chain_db, plan)
    await chain_db.commit()
    assert [row.kind for row in written] == ["sold_out"]
    plan = await _reload_plan(chain_db, plan.id)
    assert plan.status == "finished" and plan.finished_at is not None
    payload = json.loads(written[0].payload_json)
    assert payload["sold"] == 10 and payload["proceeds"] == 5_000_000.0

    # The freeze: a later payment never re-counts (the rate is
    # bounded by the stamp) and the pass is one-way.
    chain_db.add(
        WalletJournal(
            owner_type="corporation",
            owner_id=CORP,
            division=1,
            entry_id=830_004,
            date=plan.finished_at + timedelta(hours=1),
            ref_type="contract_price_payment_corp",
            description="Contract payment",
            reason=None,
            amount=5_000_000.0,
            balance=0.0,
            context_id=239384813,
            first_party_id=9000001,
            second_party_id=CORP,
        )
    )
    await chain_db.commit()
    frozen = await plan_sell_rate(chain_db, plan)
    assert frozen.sold == 10  # the straggler stayed out
    assert await sold_out_pass(chain_db, plan) == []
