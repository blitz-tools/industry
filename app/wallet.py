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

The flow chart (slice 2c): revenue/expense/net bucketed over time
(adaptive granularity) with the SVG geometry computed here — the
template renders exactly these slots, never math.

Page renders never touch ESI."""

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .esi.assets import OWNER_CORPORATION
from .models import (
    BuildPlan,
    BuildPlanJob,
    Character,
    IndustryJob,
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
    association surfacing where the ledger reads it)."""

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


async def wallet_journal_page(
    db: AsyncSession,
    corporation_id: int,
    *,
    division: int | None = None,
    direction: str | None = None,
    association: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> tuple[list[JournalRow], int, int]:
    """One page of the corporation's journal, newest first, filtered by
    division, amount direction ("expense" = negative, "revenue" =
    positive), and job association ("job" = context_id joins a synced
    industry job, "unlinked" = it doesn't — the join is the
    association gate). Counterparty, division, and job-context labels
    resolve per page (bounded id lookups, never per-row queries)."""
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
            context_label=(
                context_labels.get(row.context_id)
                if row.context_id is not None
                else None
            ),
        )
        for row in rows
    ]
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


def _fee_claims_query(corporation_id: int):
    """The live three-way association: fee entries from
    reconcile-enabled divisions past their baseline, joined through
    industry_jobs (context_id = job id) to the current plan claims."""
    return (
        select(
            WalletJournal.entry_id,
            WalletJournal.division,
            WalletJournal.date,
            WalletJournal.ref_type,
            WalletJournal.amount,
            IndustryJob.job_id,
            BuildPlanJob.plan_id,
            BuildPlanJob.node_id,
        )
        .join(
            WalletDivision,
            (WalletDivision.owner_type == WalletJournal.owner_type)
            & (WalletDivision.owner_id == WalletJournal.owner_id)
            & (WalletDivision.division == WalletJournal.division),
        )
        .join(
            IndustryJob, IndustryJob.job_id == WalletJournal.context_id
        )
        .join(
            BuildPlanJob,
            (BuildPlanJob.owner_type == IndustryJob.owner_type)
            & (BuildPlanJob.owner_id == IndustryJob.owner_id)
            & (BuildPlanJob.job_id == IndustryJob.job_id),
        )
        .where(
            WalletJournal.owner_type == OWNER_CORPORATION,
            WalletJournal.owner_id == corporation_id,
            WalletJournal.ref_type.in_(JOB_FEE_REF_TYPES),
            WalletDivision.reconcile.is_(True),
            (WalletDivision.baseline_at.is_(None))
            | (WalletJournal.date > WalletDivision.baseline_at),
        )
    )


async def job_fee_entries(
    db: AsyncSession, corporation_id: int
) -> list[JobFeeRow]:
    """Every fee entry whose context_id joins a synced industry job
    claimed by a plan — the automatic association read. Fees for jobs
    no plan claims join nothing and stay out (they surface in the
    browser as job-linked, no plan claim)."""
    rows = (
        await db.execute(
            _fee_claims_query(corporation_id).order_by(
                WalletJournal.date.desc(), WalletJournal.entry_id
            )
        )
    ).all()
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
    """The plan's actual install cost from the wallet: fee entries
    whose jobs the plan currently claims (the derived association —
    a claim moving between plans moves the fees on the next read).
    Amounts are signed expenses, so actual = −Σ amount; the facility
    tax paid to a third-party structure owner counts too (exactly the
    tax the structure registry models). `claimed_jobs` is the plan's
    total claim count — the "n of m jobs' fees recorded" denominator.
    A plan with no corporation (or none reconciled) reads zeroed, never
    None — absence of data and absence of fees render the same."""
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
    if not claimed or corporation_id is None:
        return actuals

    rows = (
        await db.execute(
            _fee_claims_query(corporation_id).where(
                BuildPlanJob.plan_id == plan.id
            )
        )
    ).all()
    per_node: dict[int, dict] = {}
    jobs: set[int] = set()
    total = 0.0
    for row in rows:
        total += row.amount
        jobs.add(row.job_id)
        node = per_node.setdefault(
            row.node_id, {"actual": 0.0, "jobs": set(), "entries": 0}
        )
        node["actual"] += row.amount
        node["jobs"].add(row.job_id)
        node["entries"] += 1
    actuals["actual_total"] = -total
    actuals["entry_count"] = len(rows)
    actuals["fee_jobs"] = len(jobs)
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


async def wallet_flow_series(
    db: AsyncSession,
    corporation_id: int,
    *,
    division: int | None = None,
    window_days: int = 90,
) -> dict | None:
    """Revenue/expense/net bucketed over the journal's recent window
    (90 days by default, measured back from the newest entry — the
    chart is the wallet's raw cash-flow story, never gated by the
    reconciliation opt-in). Daily buckets through a 120-day span,
    weekly through 400, monthly beyond. None when no entries are
    held."""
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
    if not rows:
        return None
    window_start = rows[-1][0].date() - timedelta(days=window_days - 1)
    rows = [row for row in rows if row[0].date() >= window_start]
    if not rows:
        return None
    first, last = rows[0][0].date(), rows[-1][0].date()
    span_days = (last - first).days
    size = "day" if span_days <= 120 else ("week" if span_days <= 400 else "month")
    cells: dict[date, list[float]] = {}
    for entry_date, amount in rows:
        key = _flow_bucket_key(entry_date.date(), size)
        cell = cells.setdefault(key, [0.0, 0.0])
        if amount >= 0:
            cell[0] += amount
        else:
            cell[1] += -amount
    return {
        "size": size,
        "first": first,
        "last": last,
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

    width, height = 800.0, 180.0
    left, right, top, bottom = 52.0, 14.0, 14.0, 28.0
    plot_w = width - left - right
    plot_h = height - top - bottom
    baseline_y = top + plot_h * (max_revenue / total)

    def y_pos(value: float) -> float:
        # Signed: positive above the baseline, negative below.
        return baseline_y - (value / total) * plot_h

    n = len(buckets)
    band = plot_w / n
    bar_w = min(24.0, max(2.0, band - 2.0))  # 2px surface gap between neighbors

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
    x_tick_indexes = sorted(
        {0, n - 1, *(range(0, n, max(1, n // 4)))}
    )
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
        "y_ticks": [
            {"y": baseline_y, "label": "0"},
            {"y": y_pos(tick_top), "label": _axis_isk(tick_top)},
            {"y": y_pos(-tick_bottom), "label": f"-{_axis_isk(tick_bottom)}"},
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
