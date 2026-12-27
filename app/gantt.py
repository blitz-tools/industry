"""Issue #198 — the plan-of-plans Gantt: every ACTIVE campaign's waves
and phases on one shared calendar axis, landing at the top of the
Hauling screen's Pickups tab (the plan-of-plans overview's timeline
half — #498's combined bill renders beneath, one screen for all
campaigns).

Settle decisions of record (2026-12-27, on the issue's pickup
comment):

- **Phase segments, waves as inner ticks** — the landed wave bar's
  own granularity carries across plans: phase spans hold the tones
  (delivered solid, current filled to the line, ahead light, dead
  zones hatched), the waves' install boundaries render as hairlines
  inside their phase, and the phase and wave numbers ride the segment
  (the bar's own title vocabulary, clipped by width, whole on hover).
- **Calendar dates are the shared zero** — each row sits at its true
  position: `activated_at` anchors hour 0 before anything installs,
  each wave's first observed start re-anchors its install point
  (#325's per-wave re-anchoring — affine between the anchors, the
  modeled rate beyond the last), and the now-line is ONE shared
  wall-clock point crossing every row. A row's fill edge is its own
  observed line, so the gap between the two is the plan's wait — the
  read the per-plan bar can only caption, the Gantt shows.
- **The copy-track tail clips to the build timeline** — a row
  denominates on its last phase span's end exactly the way the bar
  does (plan 5's half-blank catch never repeats at overview scale);
  the copy track's own end rides the row's hover, never the axis.

The one-claim job correlation governs unchanged: each row reads its
own pinned jobs through the same plan_observation the detail's wave
surfaces use, never re-matched. Drafts join on activation (the route
scopes to ACTIVE plans) and the axis follows the rows present.
"""

import math
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from .db import utc_now
from .plans import phase_views, plan_job_views, plan_read
from .scheduler import WaveSchedule, schedule_plan
from .wave_views import (
    WaveObservation,
    _wait_label,
    day_label,
    plan_observation,
    window_label,
)

# The scheduler's tolerance: an edge value belongs to the earlier
# verdict, never a phantom sliver.
_EPSILON = 1e-9

# The date axis's tick grid: whole-day steps at UTC midnights once the
# span passes two days (the stacking scenario reads weekly steps), an
# hour grid under it — always the smallest step that keeps the label
# count readable (≤ 12).
_DAY_STEPS = (1, 2, 4, 7, 14)
_SUBDAY_STEPS = (1, 3, 6, 12)


def calendar_anchors(
    plan, schedule: WaveSchedule, observation: WaveObservation | None
) -> list[tuple[float, datetime]]:
    """The piecewise map's knots (schedule-hours → calendar): hour 0 at
    activation, each OBSERVED wave install re-anchored on its first
    observed start — the per-wave re-anchoring that makes the Gantt's
    calendar real (#325's observed windows). Monotone by construction:
    knots sort by hours and a non-advancing one (off-app parallel
    installs) drops, never folding time backward; the activation knot
    yields to an observed wave-1 anchor at the same point (the
    observed start is the truer chain start)."""
    knots: list[tuple[float, datetime]] = []
    if observation is not None:
        waves_by_index = {wave.index: wave for wave in schedule.waves}
        for index, observed in sorted(observation.waves.items()):
            wave = waves_by_index.get(index)
            if wave is not None and observed.first_start is not None:
                knots.append((wave.install_hours, observed.first_start))
    if plan.activated_at is not None and not any(
        hours <= _EPSILON for hours, _at in knots
    ):
        knots.append((0.0, plan.activated_at))
    knots.sort(key=lambda knot: knot[0])
    kept: list[tuple[float, datetime]] = []
    for hours, at in knots:
        if kept and at <= kept[-1][1]:
            continue
        kept.append((hours, at))
    return kept


def map_hours(anchors: Sequence[tuple[float, datetime]], hours: float) -> datetime:
    """Schedule-hours → calendar through the knots: affine between them,
    the modeled rate (1:1) beyond the last — the observed anchors make
    the past real, the model projects the future. An empty knot list
    (an active plan somehow without an activation stamp) maps from now,
    the honest degrade."""
    if not anchors:
        return utc_now() + timedelta(hours=hours)
    if hours <= anchors[0][0]:
        return anchors[0][1] + timedelta(hours=hours - anchors[0][0])
    for (h0, t0), (h1, t1) in zip(anchors, anchors[1:], strict=False):
        if hours <= h1 + _EPSILON:
            span = h1 - h0
            if span <= _EPSILON:
                return t1
            return t0 + (t1 - t0) * ((hours - h0) / span)
    hours_last, at_last = anchors[-1]
    return at_last + timedelta(hours=hours - hours_last)


def copy_tail_note(schedule: WaveSchedule, build_end: float) -> str | None:
    """The copy track's tail, named on the row's hover when it runs
    past the build timeline — the clip decision's honest companion:
    the row denominates the way the bar does, and the copies' own end
    stays a hover fact, never blank axis."""
    if schedule.end_hours > build_end + _EPSILON:
        return f"copies run to {day_label(schedule.end_hours)}"
    return None


def _tick_label(at: datetime, with_time: bool) -> str:
    """The axis label: month + day, the clock points beside them when
    the grid is sub-day (a short axis's ticks read as times, never
    bare dates)."""
    if with_time:
        return f"{at:%b} {at.day} {at:%H}:{at:%M}"
    return f"{at:%b} {at.day}"


def axis_ticks(start: datetime, end: datetime) -> list[tuple[datetime, str]]:
    """The shared date axis's ticks: UTC-midnight-aligned whole-day
    steps once the span passes two days, an hour grid under it — the
    smallest step holding the label count at ≤ 12, aligned to the hour
    so the labels read as clock points. A span too short for its own
    grid falls back to the axis edges, never an empty axis."""
    span_hours = (end - start).total_seconds() / 3600
    ticks: list[datetime] = []
    if span_hours > 48:
        step_days = next(
            (step for step in _DAY_STEPS if span_hours / (step * 24) <= 12),
            max(1, math.ceil(span_hours / 24 / 12)),
        )
        midnight = start.replace(hour=0, minute=0, second=0, microsecond=0)
        at = midnight if midnight == start else midnight + timedelta(days=1)
        while at <= end:
            ticks.append(at)
            at += timedelta(days=step_days)
        with_time = False
    else:
        step_hours = next(
            (step for step in _SUBDAY_STEPS if span_hours / step <= 12), 12
        )
        hour = start.replace(minute=0, second=0, microsecond=0)
        at = hour if hour == start else hour + timedelta(hours=step_hours)
        while at <= end:
            ticks.append(at)
            at += timedelta(hours=step_hours)
        with_time = True
    if not ticks:
        return [
            (start, _tick_label(start, with_time)),
            (end, _tick_label(end, with_time)),
        ]
    return [(at, _tick_label(at, with_time)) for at in ticks]


def _row_state(
    plan,
    schedule: WaveSchedule,
    observation: WaveObservation | None,
    line_hours: float,
    anchors: Sequence[tuple[float, datetime]],
    names: dict[int, str],
) -> dict:
    """One row's raw state: the phase spans and dead zones in
    schedule-hours with their tones against the observed line, mapped
    through the calendar knots. The axis fractions come later — the
    shared axis needs every row first."""
    build_end = max((span.end_hours for span in schedule.phases), default=0.0)
    spans: list[dict] = []
    prev_end = 0.0
    for span in schedule.phases:
        if span.start_hours > prev_end + _EPSILON:
            spans.append(
                {
                    "kind": "dead",
                    "start_hours": prev_end,
                    "end_hours": span.start_hours,
                    "fill": None,
                    "label": None,
                    "ticks": [],
                    "title": (
                        f"Dead {(span.start_hours - prev_end) / 24:.1f} d — "
                        f"phase {span.phase} installs at the next window boundary"
                    ),
                }
            )
        if span.end_hours - span.start_hours > _EPSILON:
            if span.end_hours <= line_hours + _EPSILON:
                kind, fill = "done", None
            elif span.start_hours < line_hours - _EPSILON:
                kind = "current"
                fill = min(
                    max(
                        (line_hours - span.start_hours)
                        / (span.end_hours - span.start_hours),
                        0.0,
                    ),
                    1.0,
                ) * 100
            else:
                kind, fill = "ahead", None
            wave_note = (
                f"W{span.waves[0]}"
                if len(span.waves) <= 1
                else f"W{span.waves[0]}–W{span.waves[-1]}"
            )
            name = f" — {names[span.phase]}" if names.get(span.phase) else ""
            spans.append(
                {
                    "kind": kind,
                    "fill": fill,
                    "start_hours": span.start_hours,
                    "end_hours": span.end_hours,
                    "label": f"P{span.phase} · {wave_note}",
                    "title": (
                        f"Phase {span.phase}{name} · "
                        f"{day_label(span.start_hours)}"
                        f"–{day_label(span.end_hours)[4:]} · "
                        f"{span.jobs} job{'s' if span.jobs != 1 else ''}"
                        f" · {wave_note}"
                    ),
                    "waves": span.waves,
                }
            )
        prev_end = max(prev_end, span.end_hours)

    # The wave hairlines inside each phase segment (the first wave's
    # install IS the segment's left edge) — the inner tick grid, with
    # the numbers riding the segment label and the hover.
    waves_by_index = {wave.index: wave for wave in schedule.waves}
    for seg in spans:
        seg_start = map_hours(anchors, seg["start_hours"])
        seg_end = map_hours(anchors, seg["end_hours"])
        seg["start_at"] = seg_start
        seg["end_at"] = seg_end
        ticks: list[dict] = []
        seg_seconds = (seg_end - seg_start).total_seconds()
        for index in seg.get("waves", ())[1:]:
            wave = waves_by_index.get(index)
            if wave is None or seg_seconds <= 0:
                continue
            at = map_hours(anchors, wave.install_hours)
            ticks.append(
                {
                    "left": (at - seg_start).total_seconds() / seg_seconds * 100,
                }
            )
        seg["ticks"] = ticks

    # The row's meta line — the bar's own progress vocabulary plus the
    # observation's state, the wait riding the same _wait_label read.
    line = min(max(line_hours, 0.0), build_end) if build_end > 0 else 0.0
    if schedule.phases:
        meta = (
            f"{day_label(line)} of {build_end / 24:.1f} d"
            f" · {int(line / build_end * 100) if build_end > 0 else 0}%"
        )
        if observation is not None:
            if observation.state == "waiting":
                meta += f" · {_wait_label(observation.waiting_since)}"
            elif observation.state == "running":
                meta += " · running"
    else:
        meta = "nothing to schedule"
    start_at = map_hours(anchors, 0.0)
    title = (
        f"Activated {start_at:%b} {start_at.day}"
        f" · {window_label(schedule.window_hours)}"
    )
    note = copy_tail_note(schedule, build_end)
    if note:
        title += f" · {note}"
    return {
        "plan_id": plan.id,
        "label": plan.name,
        "meta": meta,
        "state": observation.state if observation is not None else None,
        "title": title,
        "start_at": start_at,
        "end_at": map_hours(anchors, build_end),
        "spans": spans,
    }


async def gantt_view(db: AsyncSession, plans: Sequence) -> dict | None:
    """The Gantt's render state — one row per ACTIVE plan on the shared
    calendar axis. None when no plans ride (the tab's own empty state
    reads). Rows order by activation, the earliest first, so the axis
    reads top-down as time flows. The axis spans every row's chain
    start to the latest BUILD end (the copy-tail clip), extended to now
    so the shared line always renders inside — one span, one now, one
    point on every row."""
    if not plans:
        return None
    now = utc_now()
    built: list[dict] = []
    for plan in sorted(plans, key=lambda row: (row.activated_at or now, row.id)):
        read = await plan_read(db, plan.id)
        if read is None:
            continue
        plan, nodes, _materials = read
        schedule = await schedule_plan(db, plan=plan)
        job_views = await plan_job_views(db, plan.id)
        line_hours, observation = await plan_observation(
            db, plan=plan, nodes=nodes, job_views=job_views, schedule=schedule
        )
        anchors = calendar_anchors(plan, schedule, observation)
        built.append(
            _row_state(
                plan,
                schedule,
                observation,
                line_hours,
                anchors,
                {view["phase"]: view["name"] for view in phase_views(nodes)},
            )
        )
    if not built:
        return None
    start = min(row["start_at"] for row in built)
    end = max([row["end_at"] for row in built] + [now])
    if end <= start:
        end = start + timedelta(hours=1)
    span = (end - start).total_seconds()

    def fraction(at: datetime) -> float:
        return (at - start).total_seconds() / span * 100

    rows: list[dict] = []
    for row in built:
        segments: list[dict] = []
        for seg in row["spans"]:
            left = fraction(seg["start_at"])
            width = fraction(seg["end_at"]) - left
            if width <= 0.01:
                continue  # a zero-width span never renders a box
            segments.append(
                {
                    "kind": seg["kind"],
                    "left": left,
                    "width": width,
                    "fill": seg["fill"],
                    "label": seg["label"],
                    "title": seg["title"],
                    "ticks": seg["ticks"],
                }
            )
        rows.append(
            {
                "plan_id": row["plan_id"],
                "label": row["label"],
                "meta": row["meta"],
                "state": row["state"],
                "title": row["title"],
                "segments": segments,
            }
        )
    return {
        "rows": rows,
        "now": {"left": fraction(now)},
        "ticks": [
            {"left": fraction(at), "label": text} for at, text in axis_ticks(start, end)
        ],
    }
