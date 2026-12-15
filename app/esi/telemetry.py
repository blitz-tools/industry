"""ESI observability telemetry (M15): rate-control header observations
and sync-run history, persisted for the Admin > Observability page.

Storage follows the band's mirror philosophy: rows carry what the server
said, verbatim — the X-Ratelimit floating-window family (Group/Limit/
Remaining/Used) and the legacy error-limit family (Remain/Reset), either
or both per response — plus the client-side correlation keys (path,
owner). Interpretation (headroom percentages, window sums, staleness)
lives in this module's query functions, never in the writers. Record
shapes stay OTel-convention-friendly: one row is one HTTP observation
with attributes (group, path, owner, status) and measurements.

Two ESI-docs facts the derivations honor (developers.eveonline.com,
rate-limiting): X-Ratelimit-Limit is a compound "max/window" string
("150/15m"), and X-Ratelimit-Used is the single request's token cost
(2XX=2, 3XX=1, 4XX=5 with 429 exempt, 5XX=0) — never cumulative. The
server's own Remaining against the parsed max is the headroom number;
the trailing-window sum of Used is an app-side cross-check only.

Never-raise contract: recording and pruning swallow their failures (a
poisoned shared session is rolled back so the sync's own writes
survive). Single-process like the sync locks and the default limiter.

Local storage only; Prometheus/Loki/Thanos export and OpenTelemetry
tracing are future work (TODO.md).
"""

import contextlib
import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx
from sqlalchemy import Integer, cast, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import commit_retrying_locked, utc_now
from ..models import RateLimitObservation, SyncRun
from .limiter import header_float, header_int

logger = logging.getLogger(__name__)

# Retention: rate windows are minutes long, so a week is ample trend;
# sync-run history wants a month of cadence to eyeball. Not Settings —
# nothing deployment-tunable about either.
RATE_LIMIT_RETENTION_DAYS = 7
SYNC_RUN_RETENTION_DAYS = 30

# "150/15m" — max tokens, window size (m = minutes, h = hours).
_RATE_LIMIT_RE = re.compile(r"^(\d+)/(\d+)([mh])$")


def monotonic_start() -> int:
    """Start a duration measurement (monotonic, immune to wall-clock
    jumps). Durations are operational facts, not app-time logic — the
    injectable Clock stays out of it."""
    return time.monotonic_ns()


def elapsed_ms(start_ns: int) -> int:
    return (time.monotonic_ns() - start_ns) // 1_000_000


async def record_rate_limit(
    db: AsyncSession,
    response: httpx.Response,
    *,
    path: str,
    owner_id: int,
) -> None:
    """Append one verbatim rate-control observation for an ESI response.

    Skips responses that said nothing rate-related (all six values
    absent). Never raises; commits immediately like ETagCache.store —
    nothing else is pending on the shared session mid-fetch.
    """
    group = response.headers.get("X-Ratelimit-Group")
    rate_limit = response.headers.get("X-Ratelimit-Limit")
    rate_remaining = header_int(response, "X-Ratelimit-Remaining")
    rate_used = header_int(response, "X-Ratelimit-Used")
    error_remain = header_int(response, "X-Esi-Error-Limit-Remain")
    error_reset = header_float(response, "X-Esi-Error-Limit-Reset")
    if (
        group is None
        and rate_limit is None
        and rate_remaining is None
        and rate_used is None
        and error_remain is None
        and error_reset is None
    ):
        return

    async def write() -> None:
        db.add(
            RateLimitObservation(
                observed_at=utc_now(),
                status_code=response.status_code,
                group=group,
                rate_limit=rate_limit,
                rate_remaining=rate_remaining,
                rate_used=rate_used,
                error_limit_remain=error_remain,
                error_limit_reset=error_reset,
                path=path,
                owner_id=owner_id,
            )
        )

    # Locked retries first (the snapshot-upgrade flavor — see
    # commit_retrying_locked); anything else falls to the log.
    if not await commit_retrying_locked(db, write):
        logger.warning("rate-limit telemetry recording failed")
        with contextlib.suppress(Exception):
            await db.rollback()


async def record_sync_run(
    db: AsyncSession,
    *,
    kind: str,
    owner_type: str,
    owner_id: int,
    status: str,
    duration_ms: int | None = None,
    item_count: int | None = None,
    detail: str | None = None,
) -> None:
    """Append one sync-run history row. `started_at` anchors on the run's
    start (finish derives); error runs that end as fast as they began
    still carry a meaningful timestamp. Never raises."""
    started_at = utc_now()
    if duration_ms is not None:
        started_at -= timedelta(milliseconds=duration_ms)

    async def write() -> None:
        db.add(
            SyncRun(
                kind=kind,
                owner_type=owner_type,
                owner_id=owner_id,
                status=status,
                duration_ms=duration_ms,
                item_count=item_count,
                detail=detail,
                started_at=started_at,
            )
        )

    # Locked retries first (the snapshot-upgrade flavor — see
    # commit_retrying_locked); anything else falls to the log.
    if not await commit_retrying_locked(db, write):
        logger.warning("sync-run telemetry recording failed")
        with contextlib.suppress(Exception):
            await db.rollback()


async def prune_telemetry(db: AsyncSession) -> None:
    """Delete observations and runs past their retention windows.
    Never raises; rides the world tick (which runs unconditionally,
    unlike the roster-gated character tick)."""
    try:
        rate_cutoff = utc_now() - timedelta(days=RATE_LIMIT_RETENTION_DAYS)
        run_cutoff = utc_now() - timedelta(days=SYNC_RUN_RETENTION_DAYS)
        await db.execute(
            delete(RateLimitObservation).where(
                RateLimitObservation.observed_at < rate_cutoff
            )
        )
        await db.execute(delete(SyncRun).where(SyncRun.started_at < run_cutoff))
        await db.commit()
    except Exception:
        logger.warning("telemetry pruning failed", exc_info=True)
        with contextlib.suppress(Exception):
            await db.rollback()


async def latest_sync_runs(
    db: AsyncSession,
    *,
    owner_type: str | None = None,
    kinds: Sequence[str] | None = None,
) -> list[SyncRun]:
    """Latest run per (kind, owner_type, owner_id) — the Observability
    page's family rows, SQL-side (#326): ROW_NUMBER() over the
    (kind, owner) partition ordered by started_at, id — the
    ix_sync_runs_kind_owner index serves the partitioning. The
    full-table Python fold loaded every retained row per render
    (~140k rows, ~1.2 s measured); the windowed query reads the
    handful of winners. The filters are the subset rule's mechanism:
    page-filtered views (the markets sync panel, later) pass their own
    kind list; the central page passes nothing."""
    window = select(
        SyncRun.id.label("sid"),
        func.row_number()
        .over(
            partition_by=(SyncRun.kind, SyncRun.owner_type, SyncRun.owner_id),
            order_by=(SyncRun.started_at.desc(), SyncRun.id.desc()),
        )
        .label("rn"),
    )
    if owner_type is not None:
        window = window.where(SyncRun.owner_type == owner_type)
    if kinds is not None:
        window = window.where(SyncRun.kind.in_(kinds))
    latest = window.subquery()
    query = (
        select(SyncRun)
        .join(latest, SyncRun.id == latest.c.sid)
        .where(latest.c.rn == 1)
        .order_by(SyncRun.owner_type, SyncRun.owner_id, SyncRun.kind)
    )
    return list((await db.execute(query)).scalars().all())


def parse_rate_limit(value: str | None) -> tuple[int, timedelta] | None:
    """ESI's compound limit string "150/15m" to (max tokens, window).
    Tolerant like header_int: a malformed value never breaks a render."""
    if value is None:
        return None
    match = _RATE_LIMIT_RE.match(value.strip())
    if match is None:
        return None
    max_tokens = int(match.group(1))
    size = int(match.group(2))
    window = (
        timedelta(minutes=size) if match.group(3) == "m" else timedelta(hours=size)
    )
    return max_tokens, window


@dataclass
class RateGroupHeadroom:
    """One rate group's derived headroom, from its latest observation."""

    group: str
    # The verbatim "150/15m" string the server sent.
    limit_raw: str | None
    max_tokens: int | None
    window: timedelta | None
    remaining: int | None
    # The gate number: 100 * (max - remaining) / max, from the latest
    # observation — the server maintains the floating window and the
    # bucket holds only this app's traffic, so Remaining is
    # authoritative. None when the limit is missing or unparseable.
    pct_used: float | None
    # Cross-check: tokens this app burned in the trailing window (sum
    # of per-request Used). App-side bookkeeping, never the gate number
    # — a mismatch between the two is itself signal.
    window_used: int | None
    observed_at: datetime


async def rate_group_headroom(db: AsyncSession) -> list[RateGroupHeadroom]:
    """Headroom per X-Ratelimit-Group: the latest observation's parsed
    limit and remaining, plus the trailing-window Used sum — SQL-side
    (#326): ROW_NUMBER() picks each group's latest row (the
    ix_rlo_group_observed index serves the partitioning) and the
    window sums read one small indexed range per group (the window is
    the group's own parsed size). The full-table Python fold loaded
    every grouped observation per render (~2.1 s measured) and walked
    it once per group for the sums."""
    window = (
        select(
            RateLimitObservation.id.label("oid"),
            func.row_number()
            .over(
                partition_by=RateLimitObservation.group,
                order_by=(
                    RateLimitObservation.observed_at.desc(),
                    RateLimitObservation.id.desc(),
                ),
            )
            .label("rn"),
        )
        .where(RateLimitObservation.group.is_not(None))
    )
    latest = window.subquery()
    query = (
        select(RateLimitObservation)
        .join(latest, RateLimitObservation.id == latest.c.oid)
        .where(latest.c.rn == 1)
        .order_by(RateLimitObservation.group)
    )
    observations = (await db.execute(query)).scalars().all()
    now = utc_now()
    result = []
    for obs in observations:
        parsed = parse_rate_limit(obs.rate_limit)
        max_tokens = parsed[0] if parsed is not None else None
        window = parsed[1] if parsed is not None else None
        pct_used = None
        if max_tokens and obs.rate_remaining is not None:
            used = max(0, max_tokens - obs.rate_remaining)
            pct_used = round(100 * used / max_tokens, 1)
        window_used = None
        if window is not None:
            window_used = (
                await db.execute(
                    select(
                        func.coalesce(
                            func.sum(RateLimitObservation.rate_used), 0
                        )
                    ).where(
                        RateLimitObservation.group == obs.group,
                        RateLimitObservation.observed_at >= now - window,
                    )
                )
            ).scalar_one()
        result.append(
            RateGroupHeadroom(
                group=obs.group,
                limit_raw=obs.rate_limit,
                max_tokens=max_tokens,
                window=window,
                remaining=obs.rate_remaining,
                pct_used=pct_used,
                window_used=window_used,
                observed_at=obs.observed_at,
            )
        )
    return sorted(result, key=lambda headroom: headroom.group)


async def latest_error_limit(db: AsyncSession) -> RateLimitObservation | None:
    """The latest observation carrying the legacy error-limit remainder
    (that budget is global, not per group)."""
    return (
        await db.execute(
            select(RateLimitObservation)
            .where(RateLimitObservation.error_limit_remain.is_not(None))
            .order_by(
                RateLimitObservation.observed_at.desc(),
                RateLimitObservation.id.desc(),
            )
            .limit(1)
        )
    ).scalar_one_or_none()


# The history feeds' bucket (#326): 30 minutes over the 7-day
# retention ≈ 336 points per series — the sparklines render a bounded
# few hundred coordinates instead of one per observation (the
# measured 6.5 MB fragment was mostly 240k-point polylines). Each
# bucket keeps its WORST reading (min remaining = max used within the
# bucket) — the operational reading the meter's trend wants.
HISTORY_BUCKET_SECONDS = 1800


async def rate_group_history(
    db: AsyncSession,
) -> dict[str, list[tuple[datetime, float]]]:
    """Per group, (bucket start, percent of window used) over the
    retained window — bucketed SQL-side (#326): GROUP BY (group,
    rate_limit, bucket) with MIN(remaining) per bucket, the buckets
    bounded to a few hundred points. Interpretation runs per bucket
    (grouping by the raw limit string too — the server can change a
    group's limit between windows, and the bucket keeps its own);
    buckets whose limit doesn't parse simply don't chart, same as
    before."""
    now = utc_now()
    cutoff = now - timedelta(days=RATE_LIMIT_RETENTION_DAYS)
    bucket_expr = cast(
        (func.julianday(RateLimitObservation.observed_at) - func.julianday(cutoff))
        * 86400.0
        / HISTORY_BUCKET_SECONDS,
        Integer,
    )
    rows = (
        await db.execute(
            select(
                RateLimitObservation.group,
                RateLimitObservation.rate_limit,
                bucket_expr.label("bucket"),
                func.min(RateLimitObservation.rate_remaining).label("min_remaining"),
            )
            .where(
                RateLimitObservation.group.is_not(None),
                RateLimitObservation.rate_limit.is_not(None),
                RateLimitObservation.rate_remaining.is_not(None),
                RateLimitObservation.observed_at >= cutoff,
            )
            .group_by(
                RateLimitObservation.group,
                RateLimitObservation.rate_limit,
                bucket_expr,
            )
            .order_by(RateLimitObservation.group, bucket_expr)
        )
    ).all()
    history: dict[str, list[tuple[datetime, float]]] = {}
    for group, rate_limit, bucket, min_remaining in rows:
        parsed = parse_rate_limit(rate_limit)
        if parsed is None or not parsed[0]:
            continue
        max_tokens = parsed[0]
        used = max(0, max_tokens - min_remaining)
        history.setdefault(group, []).append(
            (
                cutoff + timedelta(seconds=bucket * HISTORY_BUCKET_SECONDS),
                round(100 * used / max_tokens, 1),
            )
        )
    return history


async def error_limit_history(db: AsyncSession) -> list[tuple[datetime, float]]:
    """(bucket start, percent of the documented error budget used) over
    the retained window — bucketed SQL-side like the group history
    (#326), each bucket keeping its WORST reading (min remainder = max
    consumed). The budget meter's sparkline feed."""
    now = utc_now()
    cutoff = now - timedelta(days=RATE_LIMIT_RETENTION_DAYS)
    bucket_expr = cast(
        (func.julianday(RateLimitObservation.observed_at) - func.julianday(cutoff))
        * 86400.0
        / HISTORY_BUCKET_SECONDS,
        Integer,
    )
    rows = (
        await db.execute(
            select(
                bucket_expr.label("bucket"),
                func.min(RateLimitObservation.error_limit_remain).label(
                    "min_remain"
                ),
            )
            .where(
                RateLimitObservation.error_limit_remain.is_not(None),
                RateLimitObservation.observed_at >= cutoff,
            )
            .group_by(bucket_expr)
            .order_by(bucket_expr)
        )
    ).all()
    return [
        (
            cutoff + timedelta(seconds=bucket * HISTORY_BUCKET_SECONDS),
            round(
                100
                * max(0, ERROR_LIMIT_BUDGET - min_remain)
                / ERROR_LIMIT_BUDGET,
                1,
            ),
        )
        for bucket, min_remain in rows
    ]


async def sync_duration_history(
    db: AsyncSession,
    *,
    owner_type: str | None = None,
    kinds: Sequence[str] | None = None,
    since: datetime | None = None,
) -> dict[str, list[tuple[datetime, float]]]:
    """Per kind, (started_at, duration in seconds) across the retained
    run history — the durations chart's feed. Same filters as
    latest_sync_runs (the subset rule's kind list), plus an optional
    `since` cutoff so a chart can bound its window below the 30-day
    retention (the Observability durations chart shows three days)."""
    query = select(SyncRun).where(SyncRun.duration_ms.is_not(None))
    if owner_type is not None:
        query = query.where(SyncRun.owner_type == owner_type)
    if kinds is not None:
        query = query.where(SyncRun.kind.in_(kinds))
    if since is not None:
        query = query.where(SyncRun.started_at >= since)
    runs = (
        await db.execute(query.order_by(SyncRun.started_at, SyncRun.id))
    ).scalars().all()
    history: dict[str, list[tuple[datetime, float]]] = {}
    for run in runs:
        history.setdefault(run.kind, []).append(
            (run.started_at, run.duration_ms / 1000)
        )
    return history


# The legacy error budget's documented size: at most 100 non-2xx/3xx
# responses per minute (ESI Best Practices). The server states the
# remainder but never the maximum, so this is the query layer's one
# documented-constant derivation.
ERROR_LIMIT_BUDGET = 100

# Meter thresholds (the markets mockup's headroom-gate classes): warn at
# 60% of window, low at 85%. Shared by every meter-rendering surface —
# the Observability page and the page-filtered subsets (the markets sync
# panel) — so the classes can't drift between them.
METER_WARN_PCT = 60
METER_LOW_PCT = 85


def meter_class(pct: float | None) -> str:
    """Meter-fill class for a percent-of-window value: "" | "warn" | "low"."""
    if pct is None:
        return ""
    if pct >= METER_LOW_PCT:
        return "low"
    if pct >= METER_WARN_PCT:
        return "warn"
    return ""


def error_limit_pct_used(observation: RateLimitObservation | None) -> float | None:
    """Percentage of the legacy error budget consumed (100 = breached,
    the 420 penalty). None without an observation of that family."""
    if observation is None or observation.error_limit_remain is None:
        return None
    consumed = max(0, ERROR_LIMIT_BUDGET - observation.error_limit_remain)
    return round(100 * consumed / ERROR_LIMIT_BUDGET, 1)
