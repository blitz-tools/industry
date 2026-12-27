"""M9's lifecycle variant, slice 2: the invention retry loop — the
batch re-arm counted from synced jobs.

The semantics of record (MILESTONES' open questions, the 2026-11-20
decisions): the target never silently shrinks — invention under-
delivery is a retry condition. The loop is a replenishment cycle:
attempts install in batches (one wave's BPC pool), successes are
checked against the target after each batch, and the next batch
re-arms sized to the REMAINING need at the confidence target (the
binomial is memoryless — the same `attempts_for_confidence` the export
purchase used, never an escalation). Success detection joins the
synced `industry_jobs` table (activity 8 against the source BPC or
relic, both owner sides, completed history included).

Settle decisions at slice start (2026-12-05, all as recommended):

- **A settled batch is all-terminal**: every one of its jobs ESI
  `delivered` or `cancelled`. A failed invention still delivers with
  `successful_runs` 0 — exactly the under-delivery the loop catches —
  and a cancelled job counts zero successes without blocking (the
  refresh's delivered-only semantics elsewhere).
- **The budget ceiling is the bought attempts × 2**: cumulative
  attempts (installed + the proposal) at which the loop stops and
  surfaces the owner decision — extend, buy BPCs, or descope; spend
  never escalates on its own. Extension needs no stored
  flag: the armed row beyond the ceiling IS the record, so a FURTHER
  shortfall after an extension is a new decision, not a silent one.
- **The decision renders in the plan detail's Invention section**
  (where the facts it weighs live), the exhaustion event riding the
  slice-1 notification boxes as the nudge.
- **The re-arm presents as invention batch cards on the Wave installs
  tab** — a dedicated group beside the install cards, the pending
  re-arm a scheduled-with-cause, cancellable card. The build wave
  numbering stays pure: it drives `landed_waves` boundary events and
  notification dedupe, so activity-8 jobs never join it.

Ledger shape: `build_plan_invention_batches` holds one row per batch —
sequence 1 is the export purchase (created lazily at the loop's first
pass on an active plan), 2+ are re-arms and owner-installed batches. A
row's jobs are the synced attempts that started at or after its
`armed_at` boundary; a settled row's job set is FROZEN, so installs
that happen outside any open proposal (after a cancel, between ticks)
open their own batch instead of reopening history. The loop's halt
state (a declined re-arm, a descope, a buy-BPCs decision) is the
per-blueprint `build_plan_invention_state` row; everything else —
totals, remaining need, exhaustion — derives from the jobs on every
read, the computed-on-render rule.

Residue runs both directions (the product owner's term): surplus BPC
runs from over-delivery BANK for future plans and never inflate this
target; provisioned-but-unconsumed materials stay plan-visible when
the loop halts short, never silently returning to the pool.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .assignment import size_mix
from .db import utc_now
from .industry import active_skill_levels, character_slots, type_names
from .invention import (
    DECRYPTORS,
    INVENTION_BUDGET_FACTOR,
    Decryptor,
    InventionPlan,
    attempts_for_confidence,
    effective_probability,
    invented_blueprint,
    overlay_input_demands,
    probability_at_least,
    successes_for_runs,
)
from .models import (
    BuildPlan,
    BuildPlanInventionBatch,
    BuildPlanInventionState,
    BuildPlanMaterial,
    BuildPlanNode,
    BuildPlanNotification,
    Character,
    IndustryJob,
)
from .planner import (
    invention_attempt_seconds,
    pinned_lab_te_percent,
    skill_time_multiplier,
)
from .plans import (
    WORKING_STATUSES,
    _load_overlays,
    apply_sourcing_math,
    contract_backfill,
)
from .templates import format_duration
from .wave_views import _short_path, day_label

# A batch settles when every job is terminal — the settle decision of
# record. `delivered` carries the outcome (`successful_runs` is 0 when
# every attempt in the job failed); `cancelled` counts zero but never
# blocks the loop.
TERMINAL_JOB_STATUSES = frozenset({"delivered", "cancelled"})

# The owner decisions the exhaustion prompt offers (never
# auto-applied), plus the resumable halt a cancelled re-arm leaves.
# No escalation: re-arms follow the plan's pinned decryptor (owner
# direction 2026-12-17 — one decryptor for the plan's life).
DECISIONS = frozenset({"extend", "buy", "descope", "resume"})


def job_key(job: IndustryJob) -> str:
    """A synced job's identity — the industry_jobs primary key, the
    form a settled batch's frozen job set stores."""
    return f"{job.owner_type}:{job.owner_id}:{job.job_id}"


def batch_boundary(row: BuildPlanInventionBatch) -> datetime:
    """The row's job boundary: attempts starting at or after this
    belong to the batch. Sequence 1's boundary is the plan's export
    (stored on the row at creation); a re-arm's is its arm time; an
    owner-installed batch's is its earliest job's start."""
    return row.armed_at or row.created_at


# --- Pure: batch attribution and the loop's arithmetic ----------------------------


def assign_invention_batches(
    jobs: Sequence[IndustryJob],
    rows: Sequence[BuildPlanInventionBatch],
) -> tuple[dict[int, list[IndustryJob]], list[IndustryJob]]:
    """PURE: map each synced invention job to its batch row. Frozen
    membership first — a settled or cancelled batch is history, its
    materialized facts stand — then the boundary rule: a job belongs to
    the row with the latest boundary at or before its start. A job that
    falls on a closed row by boundary but is not in its frozen set is
    OVERFLOW: an install that happened outside any open proposal (after
    a cancel, between ticks), the pass's cue to open an owner-installed
    batch. Returns (row_id → jobs, overflow)."""

    ordered = sorted(rows, key=lambda row: (batch_boundary(row), row.sequence))
    frozen: dict[int, set[str]] = {
        row.id: set(json.loads(row.job_keys_json or "[]"))
        for row in ordered
        if row.status in ("settled", "cancelled")
    }
    assignment: dict[int, list[IndustryJob]] = {row.id: [] for row in ordered}
    overflow: list[IndustryJob] = []
    for job in sorted(jobs, key=lambda j: j.start_date):
        key = job_key(job)
        if any(key in keys for keys in frozen.values()):
            continue  # already counted in a settled batch's materialized facts
        target: BuildPlanInventionBatch | None = None
        for row in ordered:
            if batch_boundary(row) <= job.start_date:
                target = row
            else:
                break
        if target is not None and target.status in ("pending", "installed"):
            assignment[target.id].append(job)
        else:
            overflow.append(job)
    return assignment, overflow


def batch_successes(jobs: Sequence[IndustryJob]) -> int:
    """A batch's success count: successful runs over delivered jobs —
    the join of record's answer to 'how many BPCs did this batch
    yield'."""
    return sum(
        (job.successful_runs or 0) for job in jobs if job.status == "delivered"
    )


@dataclass(frozen=True)
class LoopTotals:
    """The loop's arithmetic over the synced jobs: attempts and
    successes to date, attempts still in flight, BPC runs banked
    (successes × the batch's runs-per-success — escalated batches bank
    at their own decryptor's rate), and the remaining run shortfall.
    Settled rows read their materialized facts; live rows compute from
    their assigned jobs."""

    attempts_total: int
    in_flight: int
    successes_total: int
    banked_runs: int
    remaining_runs: int


def loop_totals(
    overlay: InventionPlan,
    rows: Sequence[BuildPlanInventionBatch],
    assignment: dict[int, list[IndustryJob]] | None = None,
) -> LoopTotals:
    """See LoopTotals. `assignment` is assign_invention_batches' first
    return; rows absent from it (settled — frozen) read their
    materialized columns."""
    attempts_total = 0
    in_flight = 0
    successes_total = 0
    banked = 0
    for row in rows:
        if row.status == "settled":
            installed = row.attempts_installed or 0
            successes = row.successes or 0
            attempts_total += installed
            successes_total += successes
            banked += successes * row.runs_per_success
            continue
        jobs = (assignment or {}).get(row.id, [])
        attempts_total += sum(job.runs for job in jobs)
        in_flight += sum(
            job.runs for job in jobs if job.status not in TERMINAL_JOB_STATUSES
        )
        successes = batch_successes(jobs)
        successes_total += successes
        banked += successes * row.runs_per_success
    return LoopTotals(
        attempts_total=attempts_total,
        in_flight=in_flight,
        successes_total=successes_total,
        banked_runs=banked,
        remaining_runs=max(0, overlay.shortfall_runs - banked),
    )


@dataclass(frozen=True)
class ReArmProposal:
    """One re-arm's sizing: the attempts bought to the confidence
    target, the successes they cover, and the probability those
    attempts run at — the plan's pin (re-arms follow the same inputs
    the export purchase used, owner direction 2026-12-17)."""

    attempts: int
    successes_target: int
    probability: float
    runs_per_success: int
    decryptor: Decryptor | None


def rearm_proposal(
    overlay: InventionPlan,
    *,
    remaining_runs: int,
) -> ReArmProposal:
    """The memoryless re-arm: the remaining need at the confidence
    target, the SAME binomial the export purchase used (successes ÷
    runs-per-success, attempts to confidence) — and the plan's PINNED
    decryptor, never a different one (owner direction 2026-12-17: one
    decryptor for the plan's life; every BPC the loop mints carries
    the pinned runs/ME/TE, so the projection stays exact, the pool
    stays homogeneous, and the bill's ME basis never shifts under the
    deal). Decryptors apply to T2 invention only (relic grades carry
    their own probability and runs per success)."""

    is_t2 = len(overlay.recipe.sources) == 1
    dec = overlay.decryptor if is_t2 else None
    probability = effective_probability(overlay.source.probability, dec)
    runs_per_success = (
        invented_blueprint(overlay.source.runs_per_success, dec).runs
        if is_t2
        else overlay.runs_per_success
    )
    target = successes_for_runs(remaining_runs, runs_per_success)
    attempts = attempts_for_confidence(target, probability, overlay.confidence)
    return ReArmProposal(
        attempts=attempts,
        successes_target=target,
        probability=probability,
        runs_per_success=runs_per_success,
        decryptor=dec,
    )


def budget_ceiling(overlay: InventionPlan) -> int:
    """The cumulative-attempts ceiling: twice the export-time attempt
    purchase (the settle decision of record)."""
    return overlay.attempts * INVENTION_BUDGET_FACTOR


def invention_current_bill(loops: Mapping[int, "BlueprintLoop"]) -> dict[int, int]:
    """The invention-input bill as it should read NOW (#411): the
    ceiling while the loop is open (the haul target), the actual
    consumed attempts once it closes — target met or owner-halted — so
    the availability meters read provisioned ÷ needed and surplus
    stock reads as an honest over-100% instead of a clamped full bar.
    Pure over the loops read."""
    demands: dict[int, int] = {}
    for loop in loops.values():
        overlay = loop.overlay
        if overlay.attempts <= 0:
            continue
        totals = loop_totals(overlay, loop.rows, loop.assignment)
        closed = (
            totals.remaining_runs == 0 and totals.in_flight == 0
        ) or loop.halted is not None
        attempts = (
            sum(row.attempts_installed or 0 for row in loop.rows)
            if closed
            else overlay.attempts * INVENTION_BUDGET_FACTOR
        )
        for type_id, qty in overlay_input_demands(overlay, attempts).items():
            demands[type_id] = demands.get(type_id, 0) + qty
    return demands


def invention_consumed_demands(
    loops: Mapping[int, "BlueprintLoop"],
) -> dict[int, int]:
    """The invention-input consumed term (#216 slice 4): per-type
    quantities the INSTALLED attempts already consumed — the batch
    ledger's own attempts_installed counts billed at their
    per-attempt inputs (the same overlay_input_demands basis the
    ceiling bill reads). The open loop's ceiling stays the haul
    target (#411); this term retires the installed share so the
    remaining bill reads honest mid-flight. PURE over the loops
    read."""
    consumed: dict[int, int] = {}
    for loop in loops.values():
        installed = sum(row.attempts_installed or 0 for row in loop.rows)
        if installed <= 0:
            continue
        for type_id, qty in overlay_input_demands(loop.overlay, installed).items():
            consumed[type_id] = consumed.get(type_id, 0) + qty
    return consumed


async def invention_consumed(db: AsyncSession, plan: BuildPlan) -> dict[int, int]:
    """A plan's invention-input consumed term over the live loops read
    (#216 slice 4) — render-time only, never persisted."""
    return invention_consumed_demands(await read_loops(db, plan))


async def rebill_invention_bill(db: AsyncSession, plan: BuildPlan) -> None:
    """The bill follows the loop (#411): recompute the acquisition rows
    through the marking amend's own walk, the invention demands at
    their current basis. Idempotent; fires on the loop's transitions —
    a settle, a withdrawn re-arm, a halt or resume — so a quiet tick
    costs nothing and a closed loop's bill stays put. Plans exported
    before the invention rows carry none: the walk recomputes their
    node demands only and adds nothing (invention inputs are never
    purchase lines). The caller commits."""
    loops = await read_loops(db, plan)
    demands = invention_current_bill(loops)
    if not demands:
        return
    nodes = (
        (
            await db.execute(
                select(BuildPlanNode).where(BuildPlanNode.plan_id == plan.id)
            )
        )
        .scalars()
        .all()
    )
    materials = (
        (
            await db.execute(
                select(BuildPlanMaterial).where(
                    BuildPlanMaterial.plan_id == plan.id
                )
            )
        )
        .scalars()
        .all()
    )
    await apply_sourcing_math(
        db, list(nodes), list(materials), invention_demands=demands
    )


def stranded_materials(
    overlay: InventionPlan, attempts_consumed: int
) -> list[tuple[int, int]]:
    """Provisioned-but-unconsumed inputs when the loop halts short: the
    overlay's expected materials for the bought attempts minus what
    the consumed attempts used — residue that stays plan-visible (never
    silently returned to the shared pool). Empty when the overlay
    carries no per-attempt facts."""

    if overlay.facts is None or overlay.attempts <= 0:
        return []
    share = max(0, overlay.attempts - attempts_consumed) / overlay.attempts
    return [
        (type_id, int(quantity * share + 0.5))
        for type_id, quantity in overlay.expected_materials
        if quantity * share >= 0.5
    ]


# --- Reads: the join of record and the per-blueprint loop -------------------------


@dataclass
class BlueprintLoop:
    """One invented blueprint's loop state as every consumer reads it:
    the export overlay, the batch ledger, the halt state, the joined
    jobs, and the pure assignment of jobs to batches."""

    blueprint_type_id: int
    overlay: InventionPlan
    rows: list[BuildPlanInventionBatch]
    state: BuildPlanInventionState | None
    jobs: list[IndustryJob]
    assignment: dict[int, list[IndustryJob]]
    overflow: list[IndustryJob]

    @property
    def pending(self) -> BuildPlanInventionBatch | None:
        """The open re-arm proposal (at most one — the pass never arms
        over a pending batch)."""
        return next((row for row in self.rows if row.status == "pending"), None)

    @property
    def halted(self) -> str | None:
        return self.state.halted if self.state is not None else None


async def _joined_invention_jobs(
    db: AsyncSession, plan: BuildPlan, source_ids: Sequence[int]
) -> dict[int, list[IndustryJob]]:
    """The synced invention attempts this plan owns, keyed by source
    type id: activity 8 against the source BPC or relic, started at or
    after the plan's export — both owner sides, completed history
    included (the join of record). Attribution is oldest-plan-first
    like correlate_jobs: a job an older non-terminal plan with the same
    source already owns is that plan's attempt, never this one's.
    Deliberately NO location filter: the invention facility pin is
    advisory, and a MISSED success would double-spend attempts — the
    exact runaway the loop exists to prevent — while a foreign job's
    successes read on the batch card for the owner to halt on (false
    positives accepted, the correlation precedent's posture)."""

    if not source_ids:
        return {}
    jobs = (
        (
            await db.execute(
                select(IndustryJob).where(
                    IndustryJob.activity_id == 8,
                    IndustryJob.blueprint_type_id.in_(list(source_ids)),
                    IndustryJob.start_date >= plan.created_at,
                )
            )
        )
        .scalars()
        .all()
    )
    # The one-claim rule's invention half: older working plans
    # with the same invention source claim first.
    older_claims: list[tuple[int, datetime]] = []
    for pin, created in (
        await db.execute(
            select(BuildPlan.invention_json, BuildPlan.created_at).where(
                BuildPlan.status.in_(WORKING_STATUSES),
                BuildPlan.id != plan.id,
                BuildPlan.created_at < plan.created_at,
                BuildPlan.invention_json.isnot(None),
            )
        )
    ).all():
        for data in json.loads(pin).values():
            source = data.get("source") or {}
            if source.get("source_type_id") is not None:
                older_claims.append((source["source_type_id"], created))
    owned: dict[int, list[IndustryJob]] = {}
    for job in jobs:
        if any(
            job.blueprint_type_id == source and job.start_date >= created
            for source, created in older_claims
        ):
            continue
        owned.setdefault(job.blueprint_type_id, []).append(job)
    return owned


async def read_loops(db: AsyncSession, plan: BuildPlan) -> dict[int, BlueprintLoop]:
    """Every overlay's loop state for one plan — the pass's, the
    actions', and the view's shared read (side-effect-free: the page's
    render purity rule)."""

    overlays = _load_overlays(plan.invention_json)
    if not overlays:
        return {}
    jobs_by_source = await _joined_invention_jobs(
        db, plan, sorted({o.source.source_type_id for o in overlays.values()})
    )
    batch_rows = (
        (
            await db.execute(
                select(BuildPlanInventionBatch)
                .where(BuildPlanInventionBatch.plan_id == plan.id)
                .order_by(BuildPlanInventionBatch.sequence)
            )
        )
        .scalars()
        .all()
    )
    state_rows = (
        (
            await db.execute(
                select(BuildPlanInventionState).where(
                    BuildPlanInventionState.plan_id == plan.id
                )
            )
        )
        .scalars()
        .all()
    )
    states = {row.blueprint_type_id: row for row in state_rows}
    loops: dict[int, BlueprintLoop] = {}
    for bp_type_id, overlay in overlays.items():
        rows = [row for row in batch_rows if row.blueprint_type_id == bp_type_id]
        jobs = jobs_by_source.get(overlay.source.source_type_id, [])
        assignment, overflow = assign_invention_batches(jobs, rows)
        loops[bp_type_id] = BlueprintLoop(
            blueprint_type_id=bp_type_id,
            overlay=overlay,
            rows=rows,
            state=states.get(bp_type_id),
            jobs=list(jobs),
            assignment=assignment,
            overflow=overflow,
        )
    return loops


async def read_loop(
    db: AsyncSession, plan: BuildPlan, blueprint_type_id: int
) -> BlueprintLoop | None:
    """One blueprint's loop state, None when the plan's overlays do not
    carry the blueprint (the server never trusts form construction)."""

    loops = await read_loops(db, plan)
    return loops.get(blueprint_type_id)


def _next_sequence(rows: Sequence[BuildPlanInventionBatch]) -> int:
    return max((row.sequence for row in rows), default=0) + 1


def _first_batch_row(
    plan: BuildPlan, bp_type_id: int, overlay: InventionPlan
) -> BuildPlanInventionBatch:
    """Sequence 1 — the export purchase, materialized lazily at the
    loop's first pass (drafts never execute; the boundary is the plan's
    export so every post-export attempt is the purchase's)."""
    return BuildPlanInventionBatch(
        plan_id=plan.id,
        blueprint_type_id=bp_type_id,
        sequence=1,
        attempts=overlay.attempts,
        runs_per_success=overlay.runs_per_success,
        successes_target=overlay.successes_needed,
        status="pending",
        armed_at=plan.created_at,
    )


def _arm_cause(rows: Sequence[BuildPlanInventionBatch]) -> str | None:
    """The scheduled-with-cause scaffold: what the last settled batch
    delivered against what it was sized for — the fact that was true at
    arm time, per the slice-1 payload convention."""
    settled = [row for row in rows if row.status == "settled"]
    if not settled:
        return None
    last = max(settled, key=lambda row: row.sequence)
    return (
        f"batch {last.sequence} settled {last.successes or 0} of "
        f"{last.successes_target} successes"
    )


def _arm_row(
    plan: BuildPlan,
    loop: BlueprintLoop,
    proposal: ReArmProposal,
    *,
    cause: str | None,
) -> BuildPlanInventionBatch:
    return BuildPlanInventionBatch(
        plan_id=plan.id,
        blueprint_type_id=loop.blueprint_type_id,
        sequence=_next_sequence(loop.rows),
        attempts=proposal.attempts,
        runs_per_success=proposal.runs_per_success,
        successes_target=proposal.successes_target,
        decryptor=(proposal.decryptor.name if proposal.decryptor else None),
        cause=cause,
        status="pending",
        armed_at=utc_now(),
    )


def _ensure_state(
    db: AsyncSession, plan: BuildPlan, loop: BlueprintLoop
) -> BuildPlanInventionState:
    if loop.state is None:
        loop.state = BuildPlanInventionState(
            plan_id=plan.id,
            blueprint_type_id=loop.blueprint_type_id,
        )
        db.add(loop.state)
    return loop.state


# --- The tick's pass: materialize, settle, re-arm ----------------------------------


async def invention_loop_pass(
    db: AsyncSession, *, plan: BuildPlan
) -> list[BuildPlanNotification]:
    """One loop pass over an ACTIVE plan (the tick's step after the
    lifecycle pass, same transaction — a re-arm and the deliveries that
    caused it commit together): materialize the batch ledger from the
    synced jobs, settle what is terminal, open owner-installed batches
    for installs that happened outside any proposal, withdraw a
    re-arm whose target was met another way, and re-arm what
    under-delivered — the memoryless batch, within the budget ceiling,
    never past it (exhaustion surfaces the owner decision instead).
    Drafts skip (nothing executes); complete plans are done. The
    caller commits."""

    if plan.status != "active":
        return []
    loops = await read_loops(db, plan)
    written: list[BuildPlanNotification] = []
    # #411: a settle or a withdrawn re-arm moves the loop's consumed
    # attempts — the invention-input bill follows once, after the
    # loop's own writes.
    bill_transitioned = False
    now = utc_now()
    for bp_type_id, loop in loops.items():
        # The export purchase materializes lazily — drafts never
        # execute, so sequence 1 waits for the first active pass.
        if not loop.rows:
            first = _first_batch_row(plan, bp_type_id, loop.overlay)
            db.add(first)
            await db.flush()
            loop.rows = [first]
            loop.assignment, loop.overflow = assign_invention_batches(
                loop.jobs, loop.rows
            )

        # Installs outside any open proposal open their own batch —
        # reality is the ledger, proposals are advisory.
        if loop.overflow:
            runs = sum(job.runs for job in loop.overflow)
            implicit = BuildPlanInventionBatch(
                plan_id=plan.id,
                blueprint_type_id=bp_type_id,
                sequence=_next_sequence(loop.rows),
                attempts=runs,
                runs_per_success=loop.overlay.runs_per_success,
                successes_target=0,  # no proposal — the owner sized it
                status="installed",
                attempts_installed=runs,
                armed_at=min(job.start_date for job in loop.overflow),
            )
            db.add(implicit)
            await db.flush()
            loop.rows.append(implicit)
            loop.assignment, loop.overflow = assign_invention_batches(
                loop.jobs, loop.rows
            )

        # The status ladder: pending gains its jobs, installed settles
        # when every job is terminal (the all-terminal settle decision).
        for row in loop.rows:
            jobs = loop.assignment.get(row.id, [])
            if row.status == "pending" and jobs:
                row.status = "installed"
            if row.status == "installed":
                row.attempts_installed = sum(job.runs for job in jobs)
                if jobs and all(
                    job.status in TERMINAL_JOB_STATUSES for job in jobs
                ):
                    row.status = "settled"
                    row.successes = batch_successes(jobs)
                    row.settled_at = now
                    row.job_keys_json = json.dumps([job_key(job) for job in jobs])
                    bill_transitioned = True

        totals = loop_totals(loop.overlay, loop.rows, loop.assignment)
        pending = loop.pending

        # A re-arm whose target was met another way (over-delivery on
        # the installs, BPCs bought) withdraws — the loop's purpose is
        # gone, the card should not linger.
        if (
            pending is not None
            and totals.remaining_runs == 0
            and totals.in_flight == 0
            and not loop.assignment.get(pending.id)
        ):
            pending.status = "cancelled"
            pending.cancelled_at = now
            note = "withdrawn — target met"
            pending.cause = (
                f"{pending.cause} — {note}" if pending.cause else note
            )
            pending = None
            bill_transitioned = True

        # The re-arm check: under-delivered, nothing in flight (the
        # memoryless checkpoint — re-arming mid-batch double-spends),
        # no open proposal, the loop not halted by the owner.
        if (
            totals.remaining_runs > 0
            and totals.in_flight == 0
            and totals.attempts_total > 0
            and pending is None
            and loop.halted is None
        ):
            proposal = rearm_proposal(
                loop.overlay, remaining_runs=totals.remaining_runs
            )
            if totals.attempts_total + proposal.attempts <= budget_ceiling(
                loop.overlay
            ):
                row = _arm_row(
                    plan, loop, proposal, cause=_arm_cause(loop.rows)
                )
                db.add(row)
                await db.flush()
                loop.rows.append(row)
                written.append(
                    BuildPlanNotification(
                        plan_id=plan.id,
                        kind="invention_rearm",
                        wave_index=row.id,
                        payload_json=json.dumps(
                            {
                                "blueprint_id": bp_type_id,
                                "blueprint": _fallback_name(bp_type_id),
                                "batch": row.sequence,
                                "attempts": row.attempts,
                                "cause": row.cause,
                                "successes_target": row.successes_target,
                                "probability": round(proposal.probability, 4),
                                "confidence": round(
                                    probability_at_least(
                                        row.successes_target,
                                        proposal.probability,
                                        row.attempts,
                                    )
                                    * 100,
                                ),
                            }
                        ),
                    )
                )
            else:
                # Exhaustion: the decision prompt's nudge, once per
                # blueprint (the unique constraint IS the quiet rule);
                # the decision row itself renders from the derivation
                # on every pass until the owner acts.
                exists = (
                    await db.execute(
                        select(BuildPlanNotification.id).where(
                            BuildPlanNotification.plan_id == plan.id,
                            BuildPlanNotification.kind == "invention_decision",
                            BuildPlanNotification.wave_index == bp_type_id,
                        )
                    )
                ).scalar_one_or_none()
                if exists is None:
                    written.append(
                        BuildPlanNotification(
                            plan_id=plan.id,
                            kind="invention_decision",
                            wave_index=bp_type_id,
                            payload_json=json.dumps(
                                {
                                    "blueprint_id": bp_type_id,
                                    "blueprint": _fallback_name(bp_type_id),
                                    "spent": totals.attempts_total,
                                    "ceiling": budget_ceiling(loop.overlay),
                                    "remaining_successes": proposal.successes_target,
                                    "needed_attempts": proposal.attempts,
                                }
                            ),
                        )
                    )

    for row in written:
        db.add(row)
    if bill_transitioned:
        await rebill_invention_bill(db, plan)
    if written:
        # The payloads' blueprint names resolve against the mirror in
        # one read (the notification is self-contained at write time).
        name_ids = sorted(
            {json.loads(row.payload_json)["blueprint_id"] for row in written}
        )
        names = await type_names(db, name_ids)
        for row in written:
            payload = json.loads(row.payload_json)
            payload["blueprint"] = names.get(
                payload["blueprint_id"], payload["blueprint"]
            )
            row.payload_json = json.dumps(payload)
    return written


def _fallback_name(type_id: int) -> str:
    return f"#{type_id}"


# --- The owner's actions -----------------------------------------------------------


async def cancel_pending_rearm(
    db: AsyncSession, plan: BuildPlan, blueprint_type_id: int
) -> bool:
    """The ✕ on the re-arm card: decline the proposal and halt the
    loop (resumable — the decision prompt's resume re-engages it). The
    declined row stays in the ledger, cancelled. False when there is
    nothing to decline. The caller commits."""

    loop = await read_loop(db, plan, blueprint_type_id)
    if loop is None or loop.pending is None:
        return False
    pending = loop.pending
    pending.status = "cancelled"
    pending.cancelled_at = utc_now()
    state = _ensure_state(db, plan, loop)
    state.halted = "cancelled"
    state.halted_at = pending.cancelled_at
    # The halt closes the loop: the invention-input bill re-derives to
    # the consumed basis (#411).
    await rebill_invention_bill(db, plan)
    return True


async def decide_loop(
    db: AsyncSession,
    plan: BuildPlan,
    blueprint_type_id: int,
    decision: str,
) -> bool:
    """The exhaustion prompt's choices, plus resume off a cancelled
    halt. Extend arms the blocked proposal beyond the ceiling (the
    armed row IS the extension's record — a further shortfall is a new
    decision); buy and descope halt the loop as decisions of record
    (the remaining need and stranded materials stay plan-visible);
    resume clears a cancelled halt and re-arms within the ceiling.
    False when the blueprint is not the plan's to decide. The caller
    commits."""

    if decision not in DECISIONS:
        return False
    loop = await read_loop(db, plan, blueprint_type_id)
    if loop is None:
        return False
    now = utc_now()

    if decision in ("buy", "descope"):
        state = _ensure_state(db, plan, loop)
        state.halted = decision
        state.halted_at = now
        # The halt closes the loop: the invention-input bill re-derives
        # to the consumed basis (#411).
        await rebill_invention_bill(db, plan)
        return True

    if decision == "resume":
        # Resume re-engages a DECLINED re-arm — the decisions of
        # record (descope, buy) stay made; a fresh Re-run fork is
        # their path, never a quiet reversal.
        if loop.halted not in (None, "cancelled"):
            return True
        if loop.state is not None:
            loop.state.halted = None
            loop.state.halted_at = None
            # The cleared halt re-opens the loop's basis — the bill
            # follows (#411; a still-met target stays at consumed, an
            # open loop returns to the ceiling).
            await rebill_invention_bill(db, plan)

    # The read is pre-materialization (the tick owns status
    # transitions); the arithmetic is the same derivation either way —
    # settled rows read their frozen facts.
    totals = loop_totals(loop.overlay, loop.rows, loop.assignment)
    if totals.remaining_runs <= 0 or loop.pending is not None:
        return True  # nothing to arm — the halt (if any) is cleared

    proposal = rearm_proposal(
        loop.overlay,
        remaining_runs=totals.remaining_runs,
    )
    if decision == "resume" and (
        totals.attempts_total + proposal.attempts > budget_ceiling(loop.overlay)
    ):
        # The halt is cleared and nothing armed — the exhaustion
        # derivation carries the decision from here (resume re-arms
        # WITHIN the ceiling; extension is the past-ceiling choice).
        return True
    cause = _arm_cause(loop.rows)
    if decision == "extend":
        cause = f"budget extended — {cause}" if cause else "budget extended"
    db.add(_arm_row(plan, loop, proposal, cause=cause))
    await db.flush()
    return True


# --- The surfaces' view ------------------------------------------------------------


def attempt_split(attempts: int, eligible: Sequence[Mapping]) -> list[dict] | None:
    """#468's capacity-weighted split: one batch's attempts across the
    eligible installers' FREE research slots — the round-robin the
    copy track uses, one attempt per pass over installers with
    remaining capacity. Equal budgets split evenly (the ideal); a
    character already scheduled caps below even and the freest take
    the remainder (the owner's 2026-12-21 refinement); capacity
    exhausted leaves the rest unassigned (the caller renders the
    shortfall honestly). Guidance, never an assignment — the loop
    correlates installs regardless of who runs them."""
    if not eligible or attempts <= 0:
        return None
    split = {row["character_id"]: 0 for row in eligible}
    remaining = attempts
    while remaining > 0:
        progressed = False
        for row in eligible:
            if remaining == 0:
                break
            if split[row["character_id"]] < row["free"]:
                split[row["character_id"]] += 1
                remaining -= 1
                progressed = True
        if not progressed:
            break
    return [{**row, "attempts": split[row["character_id"]]} for row in eligible]


async def invention_loop_view(
    db: AsyncSession,
    *,
    plan: BuildPlan,
    inventions: Sequence = (),
    structure_name: str | None = None,
    home_path: str | None = None,
    bp_paths: Mapping[int, str] | None = None,
    facility_pin: Mapping | None = None,
) -> dict | None:
    """The plan detail's invention loop readout (the Invention tab and
    the Wave installs tab's batch cards), one entry per overlay:
    the overlay's own facts (p_eff with the base→effective breakdown
    and the decryptor's modifiers — the display decision of record),
    the batch ledger with per-job rows, the budget spent of ceiling,
    banked surplus and remaining need, the pending re-arm, and the
    exhaustion derivation with the decision the prompt offers. None
    when the plan carries no overlays. Side-effect-free (the render
    purity rule): statuses read what the tick materialized; a batch
    whose jobs all delivered between ticks reads installed with its
    jobs' live statuses — honest, never guessed.

    The setup-sheet facts (the plan-display design session):
    `structure_name` is where invention jobs run (the invention
    facility pin, #236 — the caller resolves its own pin first, the
    copying pin as a null-row fallback), `home_path` the invention
    claim's home container full path (input/output expectation — #236:
    invention's own claim kind, none shown when unclaimed), and
    `bp_paths` the live location paths keyed by blueprint type (the
    source BPC's pool). `facility_pin` is that same resolution's PIN
    (#442): the per-attempt window reads the invention facility's
    hull and lab-family rig TE off it — the caller passes
    plans.invention_facility_pin's resolution so the window and the
    structure name never disagree."""

    loops = await read_loops(db, plan)
    if not loops:
        return None
    # #468's alignment read (the owner's plan-7 find, 2026-12-21): the
    # pool's eligible inventors — participants holding the overlay's
    # activity-8 skill set at the required ACTIVE levels — each with
    # their FREE research slots (the same pool the copy jobs occupy,
    # live-read against current scheduling). Keyed by invented
    # blueprint; the batch cards' suggested splits read from it.
    participant_rows = [
        row
        for row in json.loads(plan.participants_json or "[]")
        if isinstance(row, dict) and isinstance(row.get("character_id"), int)
    ]
    eligible_by_bp: dict[int, list[dict]] = {}
    if participant_rows:
        participant_ids = [row["character_id"] for row in participant_rows]
        participant_names = {
            row["character_id"]: row.get("name") or f"#{row['character_id']}"
            for row in participant_rows
        }
        skill_sheets = await active_skill_levels(db, participant_ids)
        slot_budgets = await character_slots(db, participant_ids)
        for bp_type_id, loop in loops.items():
            facts = loop.overlay.facts
            if facts is None or not facts.skills:
                continue
            eligible = []
            for pid in participant_ids:
                sheet = skill_sheets.get(pid, {})
                if not all(
                    sheet.get(skill.skill_id, 0) >= skill.level
                    for skill in facts.skills
                ):
                    continue
                budget = slot_budgets.get(pid, {}).get("research")
                eligible.append(
                    {
                        "character_id": pid,
                        "name": participant_names[pid],
                        "free": budget.available if budget is not None else 0,
                    }
                )
            eligible_by_bp[bp_type_id] = eligible
    # The invention-source copy demands (9d slice 2), keyed by their
    # invented blueprint — the Copy → Invention readout threaded from
    # the schedule (pool netting, BPCs, lead time).
    provisions = {demand.blueprint_type_id: demand for demand in inventions}
    name_ids: set[int] = set()
    for loop in loops.values():
        name_ids.add(loop.blueprint_type_id)
        name_ids.add(loop.overlay.source.source_type_id)
        if loop.overlay.facts is not None:
            name_ids.update(m.type_id for m in loop.overlay.facts.materials)
    names = await type_names(db, sorted(name_ids))
    installer_ids = {
        job.installer_id for loop in loops.values() for job in loop.jobs
    }
    installers = (
        {
            character.character_id: character.name
            for character in (
                await db.execute(
                    select(Character).where(
                        Character.character_id.in_(installer_ids)
                    )
                )
            ).scalars()
        }
        if installer_ids
        else {}
    )
    peeks = (
        await contract_backfill(db, sorted(loops))
    ).get("peeks", {})

    # #442's window: one attempt's duration at the run-in structure —
    # hull × the pool's best invention multiplier × the lab-family rig
    # TE — replacing the raw SDE a8 the label displayed before (~2.7×
    # reality at the live fit). The readout convention is the copy
    # readout's own: the pool's best, never a specific installer (the
    # batch ledger names those).
    participant_ids = [
        row["character_id"] for row in json.loads(plan.participants_json)
    ]
    participant_levels = (
        await active_skill_levels(db, participant_ids)
        if participant_ids
        else {}
    )
    best_invention = min(
        (
            skill_time_multiplier("invention", sheet)
            for sheet in participant_levels.values()
        ),
        default=1.0,
    )
    window_structure = (facility_pin or {}).get("structure_type") or "station"
    window_te = pinned_lab_te_percent(facility_pin, "invention")

    def _window_label(overlay: InventionPlan) -> str | None:
        if overlay.facts is None or not overlay.facts.duration_seconds:
            return None
        return format_duration(
            invention_attempt_seconds(
                overlay.facts.duration_seconds,
                structure_type=window_structure,
                skill_multiplier=best_invention,
                lab_rig_te_percent=window_te,
            )
        )

    def _name(type_id: int | None) -> str:
        return names.get(type_id or 0, f"#{type_id}")

    def _day(when: datetime | None) -> str | None:
        if when is None or plan.activated_at is None:
            return None
        return day_label((when - plan.activated_at).total_seconds() / 3600)

    blueprints: list[dict] = []
    for bp_type_id in sorted(loops):
        loop = loops[bp_type_id]
        overlay = loop.overlay
        is_t3 = len(overlay.recipe.sources) > 1
        totals = loop_totals(overlay, loop.rows, loop.assignment)
        pending = loop.pending
        proposal = (
            rearm_proposal(overlay, remaining_runs=totals.remaining_runs)
            if totals.remaining_runs > 0
            else None
        )
        exhausted = (
            totals.remaining_runs > 0
            and totals.in_flight == 0
            and totals.attempts_total > 0
            and pending is None
            and loop.halted is None
            and proposal is not None
            and totals.attempts_total + proposal.attempts
            > budget_ceiling(overlay)
        )

        # The batch cards: ledger rows, plus the notional sequence-1
        # purchase before the tick ever materializes it (a fresh
        # export reads its proposal, never an empty ledger).
        batch_views: list[dict] = []
        rows = list(loop.rows)
        if not rows:
            rows = [
                BuildPlanInventionBatch(
                    id=0,
                    plan_id=plan.id,
                    blueprint_type_id=bp_type_id,
                    sequence=1,
                    attempts=overlay.attempts,
                    runs_per_success=overlay.runs_per_success,
                    successes_target=overlay.successes_needed,
                    status="pending",
                )
            ]
            assignment: dict[int, list[IndustryJob]] = {0: loop.jobs}
        else:
            assignment = loop.assignment
        for row in rows:
            jobs = assignment.get(row.id, [])
            decryptor = (
                DECRYPTORS.get(row.decryptor)
                if row.decryptor
                else overlay.decryptor
            )
            probability = effective_probability(overlay.source.probability, decryptor)
            batch_views.append(
                {
                    "seq": row.sequence,
                    "status": row.status,
                    # The setup sheet (the plan-display design session):
                    # the decryptor's yield line and the shared facts —
                    # run-in structure, the source BPC's pool path, the
                    # home container's input/output expectation.
                    "setup": {
                        "structure": structure_name,
                        "decryptor_line": (
                            f"{decryptor.name}"
                            f" — ×{decryptor.probability_multiplier:g} p"
                            f" · ME {decryptor.me_modifier:+d}"
                            f" · TE {decryptor.te_modifier:+d}"
                            f" · runs {decryptor.runs_modifier:+d}"
                            if decryptor
                            else None
                        ),
                        "bp_path": _short_path(
                            bp_paths.get(overlay.source.source_type_id)
                            if bp_paths and not is_t3
                            else None,
                            structure_name,
                        ),
                        # The supply connection (the live run's
                        # conflation find): the batch card names the
                        # copied BPC-runs its attempts draw from —
                        # the (invention) copy tile's output — so the
                        # setup never reads against the node's
                        # separate (builds) copy of the same
                        # blueprint.
                        "supply": (
                            f"copy {demand.copy_runs} in {len(demand.bpcs)} "
                            f"BPCs ({size_mix(demand.bpcs)}) — the "
                            "(invention) copy tile's BPCs"
                            if (demand := provisions.get(bp_type_id)) is not None
                            and demand.copy_runs
                            else (
                                f"pool holds {demand.pool_runs} runs"
                                if (demand := provisions.get(bp_type_id)) is not None
                                else None
                            )
                        ),
                        "in_path": _short_path(home_path, structure_name),
                        "out_path": _short_path(home_path, structure_name),
                    },
                    "attempts": row.attempts,
                    # #468's alignment: the pending batch's suggested
                    # split across the pool's eligible installers, by
                    # free research slots — guidance, never an
                    # assignment (settled and installed batches read
                    # their real installers in the jobs list).
                    "alignment": (
                        attempt_split(
                            row.attempts, eligible_by_bp.get(bp_type_id, [])
                        )
                        if row.status == "pending"
                        else None
                    ),
                    "attempts_installed": (
                        row.attempts_installed
                        if row.attempts_installed is not None
                        else (sum(job.runs for job in jobs) if jobs else None)
                    ),
                    "successes": (
                        row.successes
                        if row.successes is not None
                        else batch_successes(jobs)
                    ),
                    "successes_target": row.successes_target,
                    "confidence_pct": (
                        round(
                            probability_at_least(
                                row.successes_target, probability, row.attempts
                            )
                            * 100
                        )
                        if row.successes_target
                        else None
                    ),
                    "probability": probability,
                    "probability_base": overlay.source.probability,
                    "probability_multiplier": (
                        decryptor.probability_multiplier if decryptor else None
                    ),
                    "in_flight": sum(
                        job.runs
                        for job in jobs
                        if job.status not in TERMINAL_JOB_STATUSES
                    ),
                    "decryptor": row.decryptor,
                    "cause": row.cause,
                    "settled_day": _day(row.settled_at),
                    "cancelled_day": _day(row.cancelled_at),
                    "armed_day": _day(row.armed_at),
                    "jobs": [
                        {
                            "installer": installers.get(
                                job.installer_id, f"#{job.installer_id}"
                            ),
                            "runs": job.runs,
                            "status": job.status,
                            "successes": job.successful_runs,
                        }
                        for job in jobs
                    ],
                }
            )

        stranded = (
            stranded_materials(overlay, totals.attempts_total)
            if loop.halted is not None or exhausted
            else []
        )
        blueprints.append(
            {
                "blueprint_type_id": bp_type_id,
                "blueprint_name": _name(bp_type_id),
                "source_name": _name(overlay.source.source_type_id),
                "source_unit": "relic" if is_t3 else "BPC run",
                "source_units": "relics" if is_t3 else "BPC runs",
                "is_t3": is_t3,
                "facts": {
                    "runs_needed": overlay.runs_needed,
                    "owned_pool_runs": overlay.owned_pool_runs,
                    "shortfall_runs": overlay.shortfall_runs,
                    "successes_needed": overlay.successes_needed,
                    "attempts": overlay.attempts,
                    "expected_attempts": overlay.expected_attempts,
                    "confidence_pct": round(overlay.confidence * 100),
                    "base_probability": overlay.source.probability,
                    "probability": overlay.probability,
                    "decryptor": (
                        overlay.decryptor.name if overlay.decryptor else None
                    ),
                    "decryptor_multiplier": (
                        overlay.decryptor.probability_multiplier
                        if overlay.decryptor
                        else None
                    ),
                    "invented": (
                        {
                            "me": overlay.invented.me,
                            "te": overlay.invented.te,
                            "runs": overlay.invented.runs,
                        }
                        if overlay.invented
                        else None
                    ),
                    "window_label": _window_label(overlay),
                    "material_lines": [
                        (_name(type_id), quantity)
                        for type_id, quantity in overlay.expected_materials
                    ],
                },
                "batches": batch_views,
                "pending_seq": pending.sequence if pending is not None else None,
                "totals": {
                    "attempts_total": totals.attempts_total,
                    "in_flight": totals.in_flight,
                    "successes_total": totals.successes_total,
                    "banked_runs": totals.banked_runs,
                    "remaining_runs": totals.remaining_runs,
                    "remaining_successes": (
                        proposal.successes_target if proposal else 0
                    ),
                },
                "budget": {
                    "spent": totals.attempts_total,
                    "ceiling": budget_ceiling(overlay),
                },
                "halted": loop.halted,
                "exhausted": exhausted,
                "blocked_proposal": (
                    {
                        "attempts": proposal.attempts,
                        "successes_target": proposal.successes_target,
                    }
                    if exhausted and proposal is not None
                    else None
                ),
                "stranded": [(_name(type_id), qty) for type_id, qty in stranded],
                "peek": peeks.get(bp_type_id),
                "provision": (
                    {
                        "pool_runs": demand.pool_runs,
                        "copy_runs": demand.copy_runs,
                        "bpc_count": len(demand.bpcs),
                        "bpc_mix": size_mix(demand.bpcs),
                        "lead_label": format_duration(
                            demand.copy_seconds_total
                        ),
                    }
                    if (demand := provisions.get(bp_type_id)) is not None
                    else None
                ),
                "cancel_href": f"/plans/{plan.id}/invention/{bp_type_id}/cancel",
                "decision_href": (
                    f"/plans/{plan.id}/invention/{bp_type_id}/decision"
                ),
            }
        )
    return {
        "blueprints": blueprints,
        "has_batches": any(
            loop.rows
            or loop.jobs
            or loop.pending is not None
            for loop in loops.values()
        ),
    }
