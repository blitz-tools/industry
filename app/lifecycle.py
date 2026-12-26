"""M9's lifecycle variant (the M6-deferred active-plan slice, picked up
2026-12-04 as M9's tail rider): the active plan's boundary events.

Waves are DERIVED, never snapshotted (9c slice 1's settle decision;
its computed-on-render wording superseded 2026-12-15 by #329's
generation-keyed cache — app/scheduler.py's module docstring is the
reconciliation of record), so a boundary event cannot be a persisted
"wave N fired" row keyed to a wave number. The trigger is a threshold
crossing of the REFRESHED WORLD against the DERIVED SCHEDULE: a wave's
deliveries have landed when the refresh tick's materialized node
delivery covers every job the wave installed (cumulative runs through
that wave, counted in product units). One boundary event drives every
consumer (the owner's 2026-12-04 settle decision): the in-app
notification (the nudge that the next installs go in — the wave
model's whole point), the sell-side re-check reading (the drift trail
the Market panel's profit readout deltas against), and — in the slice
that follows — the invention retry-loop re-arm. The settled-verdicts
ledger (verdict retirement) is the render-side sibling: open decisions
retire as reality resolves, never disappearing silently.

Scope pins of record: the estimated profit counts the TOTAL input bill
(the owner's 2026-12-04 profit-semantics call — input-cost burn-down
as purchases clear is NOT here; wallet reconciliation is M16's ledger).
The retry-loop batch re-arm (counted from synced jobs) is the variant's
second slice.

Quiet rules (the TODO item's recorded pickup calls, settled at slice
start): one notification per plan per landed wave — the unique
constraint IS the rule — and only the LATEST landed wave notifies when
several land between ticks (never historical noise). A plan completing
notifies once, terminally. Wave renumbering after a re-derivation (an
amended plan re-derives everything on render) can only re-notify a
number, never duplicate one; the notification's payload carries the
facts that were true when it fired.
"""

import json
from collections.abc import Mapping, Sequence
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .db import utc_now
from .models import (
    BuildPlan,
    BuildPlanMarketReading,
    BuildPlanMaterial,
    BuildPlanNode,
    BuildPlanNotification,
)
from .plans import _plan_economics
from .scheduler import Wave, WaveSchedule, schedule_plan
from .wave_views import day_label

# --- Pure: the boundary derivation (schedule vs refreshed world) -----------------


def cumulative_runs(
    schedule: WaveSchedule,
) -> dict[int, dict[tuple[int, int], int]]:
    """Per wave index (globally numbered), each node's cumulative
    installed runs through that wave — the delivery threshold a wave's
    landing is measured against, in run units keyed by the node unit
    (type, phase). Copy jobs (activity 5, 9d) count for nothing: a
    copied run is a BPC coming into existence, not a build run
    landing."""

    totals: dict[tuple[int, int], int] = {}
    out: dict[int, dict[tuple[int, int], int]] = {}
    for wave in schedule.waves:
        for entry in wave.jobs:
            if entry.activity_id == 5:
                continue
            key = (entry.type_id, entry.phase)
            totals[key] = totals.get(key, 0) + entry.runs
        out[wave.index] = dict(totals)
    return out


def _node_obligation(runs: int, products_per_run: int, qty: int | None) -> int:
    """One node's delivery obligation through a wave: its cumulative
    runs in product units, capped at its requirement when the caller
    knows it — the refresh's own delivered semantics (sticky, capped
    at qty), so a partial-output single-run node reads delivered when
    its requirement is satisfied, not when the full batch lands."""
    uncapped = runs * products_per_run
    return min(uncapped, qty) if qty is not None else uncapped


def landed_waves(
    schedule: WaveSchedule,
    delivered: Mapping[tuple[int, int], int],
    products_per_run: Mapping[tuple[int, int], int],
    node_qty: Mapping[tuple[int, int], int] | None = None,
) -> set[int]:
    """The waves whose deliveries have landed: every job installed
    through the wave is delivered, counted in product units
    (`delivered` is the refresh tick's materialized node delivery —
    sticky and capped at the requirement). The threshold applies the
    SAME cap: a node's obligation through a wave is
    min(qty, cumulative runs × products-per-run) — a single-run
    partial-output node (qty 15 fuel blocks at 40 per run) is
    delivered when its requirement is, not when 40 units land. The
    threshold is CUMULATIVE across the whole schedule, so a node
    whose earlier waves never delivered blocks later waves from
    reading landed — the wave's landing means the plan's work through
    that wave has fully arrived, which is what the next-installs
    nudge claims. The delivered fact, never the model's clock, is the
    trigger; a node with no scheduled entry never gates anything
    (purchased nodes left the calendar). `node_qty` defaults
    uncapped for callers without the requirement (the pure-fixture
    tests' shape)."""

    cumulative = cumulative_runs(schedule)
    landed: set[int] = set()
    for wave in schedule.waves:
        threshold = cumulative[wave.index]
        if all(
            delivered.get(key, 0)
            >= _node_obligation(
                runs,
                products_per_run.get(key, 1),
                node_qty.get(key) if node_qty is not None else None,
            )
            for key, runs in threshold.items()
        ):
            landed.add(wave.index)
    return landed


def next_recheck_wave(
    schedule: WaveSchedule, landed: set[int]
) -> Wave | None:
    """The next delivery event to await: the first wave not yet landed
    (the oldest outstanding delivery — the Market panel's "next
    re-check" slot). None when every wave has landed."""

    for wave in schedule.waves:
        if wave.index not in landed:
            return wave
    return None


def _since_label(activated_at: datetime | None, when: datetime | None) -> str | None:
    """A job observation as "day N.N" from activation — None whenever
    either anchor is missing (a never-activated plan renders facts,
    never invented clocks)."""
    if activated_at is None or when is None:
        return None
    return day_label((when - activated_at).total_seconds() / 3600)


async def _economics_reading(
    db: AsyncSession,
    plan: BuildPlan,
    nodes: Sequence[BuildPlanNode],
    materials: Sequence[BuildPlanMaterial],
    *,
    kind: str,
    wave_index: int | None,
) -> BuildPlanMarketReading | None:
    """One sell-side reading over the plan's live economics (the same
    walk the Market panel runs — chip states authoritative, the
    default cost basis, the total-bill profit). None — nothing
    written — when no market resolves or nothing prices (a hub with
    no book for the plan's types has nothing to delta against; an
    all-NULL reading is noise, never a trail)."""

    computed = await _plan_economics(db, plan, list(nodes), list(materials))
    if computed is None:
        return None
    _chain, economics, _hub, _buy_hub = computed
    if (
        economics.sell_value is None
        and economics.target_ask is None
        and economics.profit is None
    ):
        return None
    row = BuildPlanMarketReading(
        plan_id=plan.id,
        kind=kind,
        wave_index=wave_index,
        sell_value=economics.sell_value,
        sell_per=economics.target_ask,
        profit=economics.profit,
    )
    db.add(row)
    return row


async def _plan_rows(
    db: AsyncSession, plan_id: int
) -> tuple[list[BuildPlanNode], list[BuildPlanMaterial]]:
    """The plan's node and acquisition rows, every sourcing flavor —
    the economics walk wants the purchase-marked nodes too."""

    nodes = (
        (
            await db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan_id)
            )
        )
        .scalars()
        .all()
    )
    materials = (
        (
            await db.execute(
                select(BuildPlanMaterial).where(BuildPlanMaterial.plan_id == plan_id)
            )
        )
        .scalars()
        .all()
    )
    return list(nodes), list(materials)


# --- The tick's consumer: boundary events → notifications + readings --------------


async def lifecycle_pass(
    db: AsyncSession,
    *,
    plan: BuildPlan,
    prior_status: str,
) -> list[BuildPlanNotification]:
    """One lifecycle pass over a freshly refreshed plan (the tick's
    sixth step, same transaction as the materialization so a
    notification and the delivery it names commit together): detect
    the boundary events the refreshed world implies and write their
    consumers. `prior_status` is the status BEFORE this pass's
    refresh_plan — the complete notification fires on the transition
    (active → sales, #387's complete ACTION), never retroactively for
    plans that completed before the variant landed. The caller
    commits."""

    written: list[BuildPlanNotification] = []

    # The terminal notice: active → sales in this very pass (the
    # build's jobs are done — the complete action; the sell-down
    # tracking begins). The existing-row guard is belt-and-braces next
    # to the unique constraint, keeping the pass IntegrityError-free.
    if prior_status == "active" and plan.status == "sales":
        exists = (
            await db.execute(
                select(BuildPlanNotification.id).where(
                    BuildPlanNotification.plan_id == plan.id,
                    BuildPlanNotification.kind == "complete",
                )
            )
        ).scalar_one_or_none()
        if exists is None:
            written.append(
                BuildPlanNotification(
                    plan_id=plan.id,
                    kind="complete",
                    wave_index=0,
                    payload_json=json.dumps(
                        {"target": plan.target_name, "units": plan.units}
                    ),
                )
            )

    # The wave events: only an active plan with a schedule (drafts
    # have nothing executing; a plan past the build — sales onward —
    # has nothing left to install; a
    # pre-9b plan has no assignment rows, so nothing waves — the
    # computed-on-render honest empty state).
    if plan.status == "active":
        nodes, materials = await _plan_rows(db, plan.id)
        schedule = await schedule_plan(db, plan=plan)
        if schedule.waves and nodes:
            delivered = {
                (node.type_id, node.phase): node.delivered_qty
                for node in nodes
                if node.sourcing == "build"
            }
            products = {
                (node.type_id, node.phase): node.products_per_run
                for node in nodes
                if node.sourcing == "build"
            }
            required = {
                (node.type_id, node.phase): node.qty
                for node in nodes
                if node.sourcing == "build"
            }
            landed = landed_waves(schedule, delivered, products, required)

            # The quiet rule: only the LATEST landed wave notifies,
            # and only waves the plan has never been notified for
            # (the unique constraint holds the line even if two ticks
            # race).
            last_notified = (
                await db.execute(
                    select(func.max(BuildPlanNotification.wave_index)).where(
                        BuildPlanNotification.plan_id == plan.id,
                        BuildPlanNotification.kind == "wave_ready",
                    )
                )
            ).scalar()
            event_wave = max(landed) if landed else 0
            if event_wave > (last_notified or 0):
                wave = schedule.waves[event_wave - 1]
                participants = {
                    row["character_id"]: row["name"]
                    for row in json.loads(plan.participants_json)
                }
                per_character: dict[int, int] = {}
                for entry in wave.jobs:
                    per_character[entry.character_id] = (
                        per_character.get(entry.character_id, 0) + 1
                    )
                later = next(
                    (w for w in schedule.waves if w.index == event_wave + 1), None
                )
                written.append(
                    BuildPlanNotification(
                        plan_id=plan.id,
                        kind="wave_ready",
                        wave_index=event_wave,
                        payload_json=json.dumps(
                            {
                                "wave": event_wave,
                                "jobs": len(wave.jobs),
                                "characters": [
                                    {
                                        "name": participants.get(cid, f"#{cid}"),
                                        "jobs": jobs,
                                    }
                                    for cid, jobs in sorted(per_character.items())
                                ],
                                "next": (
                                    {
                                        "wave": later.index,
                                        "day": day_label(later.install_hours),
                                    }
                                    if later is not None
                                    else None
                                ),
                            }
                        ),
                    )
                )
                # The sell re-check rides the same event — the drift
                # trail reads the same live prices the Market panel
                # does. A plan with no resolvable market writes the
                # notification and no reading: the nudge stands on the
                # delivered facts alone.
                await _economics_reading(
                    db,
                    plan,
                    nodes,
                    materials,
                    kind="boundary",
                    wave_index=event_wave,
                )

    for row in written:
        db.add(row)
    return written


async def finish_sales_plan(
    db: AsyncSession,
    plan: BuildPlan,
    *,
    sold: int,
    proceeds: float,
    manual: bool = False,
) -> list[BuildPlanNotification]:
    """The sales → finished transition shared by the tick's sold-out
    pass and the manual finish (#518, the plan-7 find): the status
    flip, the finished_at stamp, and the sold_out notification row
    (the existing-row guard, same as the complete notice: the
    transition is one-way so the pass never re-runs for this plan,
    but two writers racing the same plan keep the IntegrityError
    away). The payload carries the attribution's honest counts plus
    the manual flag, so the surfaces read identically whichever path
    fired. The caller commits."""
    plan.status = "finished"
    plan.finished_at = utc_now()
    written: list[BuildPlanNotification] = []
    exists = (
        await db.execute(
            select(BuildPlanNotification.id).where(
                BuildPlanNotification.plan_id == plan.id,
                BuildPlanNotification.kind == "sold_out",
            )
        )
    ).scalar_one_or_none()
    if exists is None:
        payload = {
            "target": plan.target_name,
            "units": plan.units,
            "sold": sold,
            "proceeds": proceeds,
        }
        if manual:
            payload["manual"] = True
        written.append(
            BuildPlanNotification(
                plan_id=plan.id,
                kind="sold_out",
                wave_index=0,
                payload_json=json.dumps(payload),
            )
        )
    for row in written:
        db.add(row)
    return written


async def sold_out_pass(
    db: AsyncSession, plan: BuildPlan
) -> list[BuildPlanNotification]:
    """One sell-down pass over a SALES plan (#387's tick half, riding
    the refresh tick beside the materialization loop — no
    materialization here, the sales record's world is frozen at
    completion): the sold count against the plan's target units, from
    the market presence's wallet-transactions join (the sold half's
    ground truth — the corporation's sell-side transactions of the
    target type, attributed tag-first: the ledger's revenue tags own
    their sales, the campaign window — its export on the open end,
    the next campaign's export on the close — keeps the untagged
    residue; split targets included: 25+25 at two markets reads as 50
    sold against the single plan, while another campaign's sales —
    tagged or windowed — never count here). Sold out → finished
    (automatic, through finish_sales_plan — the shared transition the
    manual finish also runs), with the sold_out
    notification — final ledger tagging remains; archive is the
    manual step after. The caller commits."""

    written: list[BuildPlanNotification] = []
    if plan.status != "sales":
        return written
    # Local import: presence reads the plans module (the cycle break,
    # the bpo_ladder pattern).
    from .presence import plan_sell_rate

    # The plan-owned count (the tag-first rule): the ledger's revenue
    # tags own their sales, the campaign window keeps the untagged
    # residue — a predecessor's tagged sell-down never finishes this
    # plan early, and this plan's own tagged sales still do.
    rate = await plan_sell_rate(db, plan)
    sold = rate.sold if rate is not None else 0
    if sold < plan.units:
        return written
    return await finish_sales_plan(
        db,
        plan,
        sold=sold,
        proceeds=rate.proceeds if rate is not None else 0.0,
    )


async def record_calculation_reading(
    db: AsyncSession,
    *,
    plan: BuildPlan,
) -> BuildPlanMarketReading | None:
    """The at-calculation pin, written once at export after the
    synchronous refresh (so the pin's availability basis matches the
    detail page's day-0 running estimate — the same walk, the same
    live prices, the default cost basis). None when no market
    resolves. The caller commits."""

    nodes, materials = await _plan_rows(db, plan.id)
    if not nodes:
        return None
    return await _economics_reading(
        db, plan, nodes, materials, kind="calculation", wave_index=None
    )


# --- The surfaces' reads ----------------------------------------------------------


async def unread_notifications(db: AsyncSession, plan_id: int) -> list[dict]:
    """The plan detail's notification boxes: unread events, newest
    first, payload slots parsed for the template (static scaffolding —
    the text is fixed, the values ride in)."""

    rows = (
        (
            await db.execute(
                select(BuildPlanNotification)
                .where(
                    BuildPlanNotification.plan_id == plan_id,
                    BuildPlanNotification.read_at.is_(None),
                )
                .order_by(
                    BuildPlanNotification.created_at.desc(),
                    BuildPlanNotification.id.desc(),
                )
            )
        )
        .scalars()
        .all()
    )
    return [
        {"id": row.id, "kind": row.kind, "payload": json.loads(row.payload_json)}
        for row in rows
    ]


async def unread_notification_counts(db: AsyncSession) -> dict[int, int]:
    """The plans listing's badges: unread counts per plan, one grouped
    query."""

    return {
        plan_id: count
        for plan_id, count in (
            await db.execute(
                select(
                    BuildPlanNotification.plan_id, func.count()
                ).where(BuildPlanNotification.read_at.is_(None)),
            )
        ).all()
    }


async def calculation_reading(
    db: AsyncSession, plan_id: int
) -> BuildPlanMarketReading | None:
    """The plan's at-calculation pin (the export-time reading), for
    the Market panel's drift clauses."""

    return (
        await db.execute(
            select(BuildPlanMarketReading)
            .where(
                BuildPlanMarketReading.plan_id == plan_id,
                BuildPlanMarketReading.kind == "calculation",
            )
            .order_by(
                BuildPlanMarketReading.created_at.desc(),
                BuildPlanMarketReading.id.desc(),
            )
            .limit(1)
        )
    ).scalar_one_or_none()


async def market_drift(
    db: AsyncSession,
    *,
    plan: BuildPlan,
    schedule: WaveSchedule,
    nodes: Sequence[BuildPlanNode],
    current_sell_per: float | None,
    landed: set[int] | frozenset[int] | None = None,
) -> dict:
    """The Market panel's drift clauses (the sell re-check's readout):
    the at-calculation pin's figures, the sell-side drift against the
    current live read, and the next delivery event to await — the
    first wave not yet landed, from the same delivered-vs-scheduled
    derivation the tick's boundary event runs. `landed` (#325 slice
    4's coherence call) threads the render's one derivation through —
    the wave line, the notification, and this readout read one
    boundary; None computes it here (the tick's callers and the
    tests). Every slot is None when its basis is missing (no pin, no
    price, no schedule — the degrade convention, never a guessed
    number)."""

    reading = await calculation_reading(db, plan.id)
    at_sell_per = reading.sell_per if reading is not None else None
    drift = (
        (current_sell_per - at_sell_per) / at_sell_per * 100.0
        if current_sell_per is not None and at_sell_per
        else None
    )
    next_wave: Wave | None = None
    if schedule.waves:
        if landed is None:
            build = [node for node in nodes if node.sourcing == "build"]
            landed = landed_waves(
                schedule,
                {(node.type_id, node.phase): node.delivered_qty for node in build},
                {
                    (node.type_id, node.phase): node.products_per_run
                    for node in build
                },
                {(node.type_id, node.phase): node.qty for node in build},
            )
        next_wave = next_recheck_wave(schedule, landed)
    return {
        "at_sell_per": at_sell_per,
        "at_profit": reading.profit if reading is not None else None,
        "sell_drift": drift,
        "next_wave": next_wave.index if next_wave is not None else None,
        "next_day": day_label(next_wave.end_hours) if next_wave is not None else None,
    }


# --- The settled-verdicts ledger (render-side verdict retirement) ------------------


def settled_verdicts(
    rows: Sequence[Mapping],
    nodes_by_key: Mapping[tuple[int, int], BuildPlanNode],
    job_views: Mapping[int, Mapping],
    activated_at: datetime | None,
) -> tuple[list[dict], list[dict]]:
    """Split the Market panel's verdict rows into open decisions and
    settled entries (the mockup's retirement rule): a build-verdict
    row retires when its jobs install (running or later — the
    commitment is the retirement, not the delivery), a buy-verdict
    row when its purchase arrives in the pool. Settled rows roll into
    the ledger line instead of disappearing; the resolution fact is a
    slot value (static scaffolding — "built, delivered day 0.3",
    never composed prose). Returns (open_rows, settled_entries)."""

    open_rows: list[dict] = []
    settled: list[dict] = []
    for row in rows:
        node = nodes_by_key.get((row["type_id"], row["phase"]))
        if node is None:
            open_rows.append(dict(row))
            continue
        fact: str | None = None
        if node.sourcing == "purchase":
            if node.available_qty >= node.qty:
                fact = "purchased — in the pool"
        elif node.state in ("running", "deliver", "complete"):
            jobs = job_views.get(node.id, {}).get("jobs", [])
            if node.state == "complete":
                when = max(
                    (
                        job.end_date
                        for job in jobs
                        if job.status == "delivered" and job.end_date is not None
                    ),
                    default=None,
                )
                day = _since_label(activated_at, when)
                fact = f"built, delivered {day}" if day else "built, delivered"
            elif node.state == "deliver":
                fact = "built — ready, deliver in-game"
            else:
                when = min(
                    (
                        job.start_date
                        for job in jobs
                        if job.status in ("active", "paused")
                        and job.start_date is not None
                    ),
                    default=None,
                )
                day = _since_label(activated_at, when)
                fact = f"running since {day}" if day else "running"
        if fact is None:
            open_rows.append(dict(row))
        else:
            settled.append({"name": row["name"], "fact": fact})
    return open_rows, settled
