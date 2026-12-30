"""M9 9c slice 2: the wave surfaces' view builders — the presentation
twin of app/scheduler.py. The scheduler places jobs on the calendar;
this module shapes its WaveSchedule for render: the wave bar (phase
segments with hatched dead zones, segment shares of the chain end, the
now-line), the pager (the scheduler's globally-numbered waves, the
current wave the default), and the per-character install cards (the
paged wave's job tiles plus the next-up queue from the install lists).
The #325 observation layer lives here too: the wave line's read (the
gate, the windows, the wait) as pure functions over the schedule and
the claimed jobs, plus the observation clock's stamp.

Settle decisions of record (2026-12-04, slice start; the wave-line
bullet superseded 2026-12-14 by #325):

- The wave line's driver is OBSERVATION (issue #325, owner direction
  2026-12-14): a wave's successors open only on sync-confirmed
  completions — the delivered-fact gate `landed_waves` derives (app/
  lifecycle.py), the same boundary the wave_ready notification reads —
  and the line rides the observed jobs' actual windows in between:
  each wave's first observed start anchors its modeled install point,
  the actual work span maps affinely onto the modeled segment, and
  the line holds at the modeled end once the observed windows close
  (the human-gated dead time renders from the observed anchors —
  never live drift math, which would only amplify sync latency).
  Wall clock moves the line only through work that actually exists.
  This supersedes the 2026-12-04 activation anchor with per-phase
  re-anchoring (the ancestor of the per-wave mapping); drafts and the
  calculated page stay pure projection — day 0, nothing observed.
- The 6h login window is a PERSISTED plan parameter (migration 0026,
  the assignment_mode precedent): planner state riding the export, so
  the plan of record's wave grid is a fact of the plan, not of the
  viewer. WINDOW_CHOICES is the chip row's curated set.
- Early start is DERIVED, never a control: a future wave's job whose
  node's inputs are materialized-ready reads eligible for early start,
  a node already running reads pre-started (the sync saw the install).
  The in-game install is the action; there is no button to build.
- Purchases amend and the wave model owns re-derivation: the schedule
  recomputes on render, wave numbers renumber honestly, and the pager
  (view-only URL state) defaults to the observation's open wave — the
  first unlanded — for active plans, the time-anchored current wave
  for projections.
- The installed-wave floor rides the SAME crediting bookkeeping
  (issue #559, owner direction 2026-12-28):
  `frontier_consumed_runs` feeds the consumed term (#216) the wave
  model's obligation through the frontier wave — the highest wave the
  credited jobs reach — so an active plan's already-installed work
  consumes its inputs whether or not a claim survived (a pre-export
  install, a job aged out of the sync window). Observation-anchored
  like everything else here: no credited jobs, no floor — the model's
  clock never advances consumption on its own.

The bar's invariant: the current segment's fill edge and the now-line
are the same point — both derive from one now value against one
timeline, so they coincide by construction (data tones cyan, dead
zones hatched, per design/README.md's wave-bar conventions). The
observation read keeps the invariant by feeding the line's observed
position through the same now.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .assignment import size_mix
from .db import utc_now
from .esi.assets import (
    KIND_CHAR_JOBS,
    KIND_CORP_JOBS,
    OWNER_CHARACTER,
    OWNER_CORPORATION,
)
from .industry import ACTIVITY_SLOT_POOLS, character_slots
from .models import DataSync, IndustryJob
from .scheduler import WaveSchedule
from .templates import format_age, format_duration

# The window chips' curated set — the continuous mode (0h: no grid,
# installs the moment slots free — the short-build answer to
# window-dominated dead time) through the once-a-day 24h. The parser
# accepts any 0–48h a hand-built link carries; the server stays
# authoritative.
WINDOW_CHOICES = (0, 4, 6, 8, 12, 24)


def window_label(hours: float) -> str:
    """The window's display form: 'continuous' when there is no grid,
    'N h windows' otherwise."""
    return "continuous" if hours <= 0 else f"{hours:g} h windows"


def copy_cap_note(splits: int, bpos_for_cap: int) -> str | None:
    """The more-BPOs call-out (the 2026-12-11 owner direction): a copy
    program the ~30-day job ceiling split reads its extra-job count
    and the BPO count that would fit every job under the cap — static
    scaffolding with the two computed slots, nothing that arrives
    under the cap."""
    if not splits:
        return None
    return (
        f"oversized for one 30-day job: split into {splits + 1} jobs — "
        f"{bpos_for_cap} BPOs would carry it in one queue each"
    )


def window_chip_title(hours: int) -> str:
    """One window chip's hover: what the choice means for installs."""
    if hours <= 0:
        return (
            "Continuous — no login grid: installs go in the moment "
            "slots free (you are online through the build); the wall "
            "time is the work itself."
        )
    return (
        f"Installs snap to the {hours}-hour grid — deliveries land "
        "and the next installs go in at window boundaries."
    )

# Time-math tolerance (the scheduler's): a now exactly on a segment
# edge belongs to the earlier verdict, never a phantom sliver.
_EPSILON = 1e-9

# The install cards' pool groups, in display order.
_POOL_LABELS = {
    "manufacturing": "Manufacturing slots",
    "reaction": "Reaction slots",
    "research": "Science slots",
}


def parse_wave_page(params) -> int | None:
    """The pager's view param (`wave`, 1-based against the schedule's
    global numbering): a positive int pages; absence, zero, and garbage
    fall back to the current wave (the default)."""
    raw = (params.get("wave", "") or "").strip()
    if raw.isdigit() and int(raw) >= 1:
        return int(raw)
    return None


def day_label(hours: float) -> str:
    """Hours-from-chain-start as the bar's day-scale label."""
    return f"day {hours / 24:.1f}"


def current_wave_index(schedule: WaveSchedule, now_hours: float) -> int:
    """The last wave installed at or before now — the pager's default
    and the bar's clock. 0 when nothing waves."""
    current = 0
    for wave in schedule.waves:
        if wave.install_hours <= now_hours + _EPSILON:
            current = wave.index
        else:
            break
    return current or (schedule.waves[0].index if schedule.waves else 0)


# --- The observation read (#325: the gate, the windows, the wait) ------------------


@dataclass(frozen=True)
class WaveObserved:
    """One wave's state from the credited claims: the claimable job
    entries it holds (copy jobs never correlate — the matcher's
    ACTIVITY_RECONCILE maps only manufacturing and reactions — so
    they read outside these counts; the gate skips them already),
    the claimed jobs credited to it by cumulative per-node runs (the
    same bookkeeping `landed_waves`' thresholds use, bridging
    node-level claims to entry-level waves), their status counts,
    and the observed time windows the line rides — the earliest
    start and the latest actual end."""

    index: int
    entries: int
    credited: int
    delivered: int
    running: int
    ready: int
    first_start: datetime | None
    last_end: datetime | None


@dataclass(frozen=True)
class WaveObservation:
    """The wave line's observation read (issue #325, owner direction
    2026-12-14): the line NEVER advances on wall clock — a wave's
    successors open only when the sync confirms completion (the
    delivered-fact gate `landed_waves` derives, the same boundary the
    wave_ready notification reads), and the line rides the open
    wave's observed job windows in between. `open_index` is the first
    unlanded wave (0 when every wave landed or nothing waves) — the
    pager's default; `line_hours` is the line's position in schedule
    hours — the wave's install point when nothing is installed
    there, the affine read of its observed span against the modeled
    segment while work executes, the modeled end once the observed
    windows close; `state` is "running" (observed work executing) or
    "waiting" (observed work done, the next wave not installed — the
    human-gated dead time, anchored by `waiting_since`, the latest
    actual completion at or below the open wave); `waves` carries
    each wave's WaveObserved for the pager's progress read;
    `synced_at` is the observation clock's stamp (the caller threads
    it in — the derivation is pure, never a DB read)."""

    landed: frozenset[int]
    open_index: int
    line_hours: float
    state: str
    waiting_since: datetime | None
    waves: Mapping[int, WaveObserved]
    synced_at: datetime | None = None


def _job_observed_end(job) -> datetime | None:
    """A claimed job's actual end: the measured completion first
    (`completed_date` — synced since the M2 jobs sync, first read
    here), then the duration the game itself fixed at install
    (`end_date` — ground truth against the scheduler's modeled
    hours), then the observed start as the last-resort degrade."""
    return job.completed_date or job.end_date or job.start_date


def credit_wave_jobs(
    schedule: WaveSchedule,
    jobs_by_key: Mapping[tuple[int, int], Sequence],
) -> dict[int, WaveObserved]:
    """PURE: credit each claimed job to its wave by cumulative
    per-node runs — the same bookkeeping `landed_waves`' thresholds
    use, bridging node-level claims (the correlation's unit) to
    entry-level waves (the scheduler's). A job lands in the wave
    whose obligation range contains its first claimed run: a job
    straddling waves counts once, in its begin wave (the honest
    fallback where counts read ambiguous is obligation phrasing,
    never a guessed split); claimed runs past the model's
    expectation (an off-app over-install) ride the key's last wave;
    a claim whose key holds no scheduled entry credits nothing
    (purchased nodes left the calendar). Copy entries (activity 5)
    stay outside the claimable denominator — they never claim, so a
    wave made purely of copies reads zero everything. Statuses:
    delivered counts delivered, active/paused count running, ready
    counts ready — cancelled jobs never claim (the matcher drops
    them)."""

    entries_by_wave: dict[int, int] = {}
    expected: dict[tuple[int, int], dict[int, int]] = {}
    for wave in schedule.waves:
        claimable = 0
        for entry in wave.jobs:
            if entry.activity_id == 5:
                continue  # copies never correlate (ACTIVITY_RECONCILE)
            claimable += 1
            by_key = expected.setdefault((entry.type_id, entry.phase), {})
            by_key[wave.index] = by_key.get(wave.index, 0) + entry.runs
        entries_by_wave[wave.index] = claimable

    counts: dict[int, dict] = {
        index: {
            "credited": 0,
            "delivered": 0,
            "running": 0,
            "ready": 0,
            "first_start": None,
            "last_end": None,
        }
        for index in entries_by_wave
    }
    for key, jobs in jobs_by_key.items():
        by_wave = expected.get(key)
        if not by_wave or not jobs:
            continue
        ordered = sorted(
            (job for job in jobs if job.start_date is not None),
            key=lambda job: job.start_date,
        )
        indices = sorted(by_wave)
        cumulative: list[tuple[int, int]] = []
        total = 0
        for index in indices:
            total += by_wave[index]
            cumulative.append((index, total))
        placed = 0
        for job in ordered:
            # The wave whose obligation range contains the job's
            # first claimed run; past every threshold (an off-app
            # over-install) the key's last wave carries it.
            target = cumulative[-1][0]
            for index, threshold in cumulative:
                if placed < threshold:
                    target = index
                    break
            placed += job.runs or 0
            slot = counts[target]
            slot["credited"] += 1
            if job.status == "delivered":
                slot["delivered"] += 1
            elif job.status in ("active", "paused"):
                slot["running"] += 1
            elif job.status == "ready":
                slot["ready"] += 1
            if slot["first_start"] is None or job.start_date < slot["first_start"]:
                slot["first_start"] = job.start_date
            end = _job_observed_end(job)
            if end is not None and (
                slot["last_end"] is None or end > slot["last_end"]
            ):
                slot["last_end"] = end
    return {
        index: WaveObserved(
            index=index,
            entries=entries_by_wave[index],
            credited=slot["credited"],
            delivered=slot["delivered"],
            running=slot["running"],
            ready=slot["ready"],
            first_start=slot["first_start"],
            last_end=slot["last_end"],
        )
        for index, slot in counts.items()
    }


def frontier_consumed_runs(
    schedule: WaveSchedule,
    jobs_by_key: Mapping[tuple[int, int], Sequence],
) -> dict[tuple[int, int], int]:
    """The wave model's installed obligation per node key (#559, the
    consumed term's floor): the cumulative model runs through the
    FRONTIER wave — the highest wave the plan's identified jobs credit
    to, placed by the same cumulative per-node bookkeeping
    `credit_wave_jobs` applies (observation-anchored, never the
    model's clock — the #325 settle decision holds: no credited jobs,
    no floor). Waves install serially under the delivered-fact gate
    (the app's own install guidance opens a wave's sheet only after
    its predecessor lands), so a credited job anywhere in wave N means
    everything through N installed — and the game escrowed those
    inputs at install (verified in-game 2026-12-25: consumed at job
    start, nothing returned). The returned runs are the FLOOR, not the
    consumption itself: the caller nets cancelled work out of it and
    lifts each node's consumed term up to it, so materials the
    already-installed waves required stop reading as a false missing
    — the plan-17 find (a pre-export job unclaimable by the matcher's
    date gate left a quarter of the bill tracked forever). Copy
    entries (activity 5) never count — the `cumulative_runs`
    convention: a copied run is a BPC coming into existence, not a
    build run consuming inputs. Empty when nothing waves or no
    credited work reaches any wave. PURE."""
    credited = credit_wave_jobs(schedule, jobs_by_key)
    frontier = max(
        (index for index, observed in credited.items() if observed.credited > 0),
        default=0,
    )
    if frontier <= 0:
        return {}
    runs: dict[tuple[int, int], int] = {}
    for wave in schedule.waves:
        if wave.index > frontier:
            break
        for entry in wave.jobs:
            if entry.activity_id == 5:
                continue
            key = (entry.type_id, entry.phase)
            runs[key] = runs.get(key, 0) + entry.runs
    return runs


def _latest_end(
    observed: Mapping[int, WaveObserved], ceiling: int
) -> datetime | None:
    """The latest actual end among the observed waves at or below
    `ceiling` — the waiting caption's anchor (the gate-opening work
    end, then the open wave's own close)."""
    ends = [
        row.last_end
        for index, row in observed.items()
        if index <= ceiling and row.last_end is not None
    ]
    return max(ends) if ends else None


def wave_observation(
    schedule: WaveSchedule,
    *,
    jobs_by_key: Mapping[tuple[int, int], Sequence],
    landed: frozenset[int],
    now: datetime,
) -> WaveObservation:
    """PURE: assemble the wave line's read — the per-wave crediting,
    the open wave (the first unlanded), and the line's position and
    state. The line rides the OPEN wave's observed windows only:
    waves install serially under the gate (the app's own install
    guidance opens a wave's sheet only after its predecessor lands),
    so an off-app parallel install reads on the credited counts
    without moving the line — the gate is the precedence, never the
    clock. All-landed reads the line at the last wave's end,
    waiting, anchored on the latest actual completion."""

    credited = credit_wave_jobs(schedule, jobs_by_key)
    waves_by_index = {wave.index: wave for wave in schedule.waves}
    if not waves_by_index:
        return WaveObservation(landed, 0, 0.0, "waiting", None, credited)
    open_index = min(
        (index for index in waves_by_index if index not in landed),
        default=0,
    )
    if not open_index:
        last = max(waves_by_index.values(), key=lambda wave: wave.index)
        return WaveObservation(
            landed,
            0,
            last.end_hours,
            "waiting",
            _latest_end(credited, last.index),
            credited,
        )
    wave = waves_by_index[open_index]
    anchor = _latest_end(credited, open_index)
    observed = credited.get(open_index)
    if observed is None or observed.credited == 0 or observed.first_start is None:
        # Nothing installed in the open wave: the line sits at its
        # install point, waiting on the owner.
        return WaveObservation(
            landed, open_index, wave.install_hours, "waiting", anchor, credited
        )
    last_end = observed.last_end or observed.first_start
    if now >= last_end:
        # The observed windows closed: hold at the modeled end and
        # anchor the wait on the actual completion.
        return WaveObservation(
            landed, open_index, wave.end_hours, "waiting", anchor, credited
        )
    span = (last_end - observed.first_start).total_seconds()
    if span <= 0:
        return WaveObservation(
            landed, open_index, wave.install_hours, "running", None, credited
        )
    fraction = (now - observed.first_start).total_seconds() / span
    fraction = min(max(fraction, 0.0), 1.0)
    line = wave.install_hours + fraction * (wave.end_hours - wave.install_hours)
    return WaveObservation(landed, open_index, line, "running", None, credited)


def _wait_label(waiting_since: datetime | None) -> str:
    """The waiting caption's elapsed read, from the observed anchor —
    a static fact at render (format_age's freshness form), never live
    drift math: the app names what it observed and when."""
    if waiting_since is None:
        return "waiting"
    age = format_age(waiting_since)
    if age == "just now":
        return "waiting just now"
    return f"waiting {age.removesuffix(' ago')}"


def _wait_title(
    waiting_since: datetime | None, synced_at: datetime | None
) -> str | None:
    """The waiting read's hover: the observed anchor's clock time and
    the observation clock's stamp (#309's tick latency visible as dead
    time). None when nothing observed."""
    parts = []
    if waiting_since is not None:
        parts.append(
            f"waiting since {waiting_since:%H:%M}"
            " — the last actual completion observed"
        )
    if synced_at is not None:
        parts.append(f"last jobs sync {format_age(synced_at)}")
    return " · ".join(parts) or None


async def last_jobs_sync(
    db: AsyncSession,
    *,
    participant_ids: Sequence[int],
    corporation_id: int | None,
) -> datetime | None:
    """The observation clock's stamp (#325): the OLDEST synced_at
    among the jobs-sync rows the plan's observation depends on — each
    participant's char-jobs row and the corporation's corp-jobs row
    (a job can run on either side) — naming the freshest moment the
    whole basis is known consistent; #309's tick latency reads here
    as visible dead time. None when any side has never synced (the
    basis is not yet whole, never overstated)."""

    expected_keys: list[tuple[str, int]] = [
        (OWNER_CHARACTER, cid) for cid in participant_ids
    ]
    if corporation_id is not None:
        expected_keys.append((OWNER_CORPORATION, corporation_id))
    if not expected_keys:
        return None
    conditions = []
    for owner_type, owner_id in expected_keys:
        kind = KIND_CORP_JOBS if owner_type == OWNER_CORPORATION else KIND_CHAR_JOBS
        conditions.append(
            (DataSync.kind == kind)
            & (DataSync.owner_type == owner_type)
            & (DataSync.owner_id == owner_id)
        )
    rows = (
        await db.execute(select(DataSync.owner_type, DataSync.owner_id,
                                 DataSync.synced_at).where(or_(*conditions)))
    ).all()
    if len(rows) < len(expected_keys):
        return None  # a side has never synced — the basis is not whole
    return min(row[2] for row in rows)


# --- The retrospective wait ledger (#325 slice 4) ------------------------------------


@dataclass(frozen=True)
class ObservedWall:
    """The end-of-run wall decomposition: the observed span
    (activation → completion) against the union of the claimed jobs'
    actual windows — work time the union covers, wait time everything
    else (the human-gated gaps the schedule followed rather than
    led). The observed sibling of the wall tile's modeled work/dead
    split."""

    span_seconds: int
    work_seconds: int
    wait_seconds: int


def observed_wall(
    jobs: Sequence,
    *,
    activated_at: datetime | None,
    completed_at: datetime | None,
) -> ObservedWall | None:
    """PURE: the retrospective wait ledger's arithmetic. Each claimed
    job contributes its actual window — [start_date, the observed end
    (completed_date, else end_date — the duration the game fixed at
    install)] — clamped to the span; overlapping and parallel jobs
    UNION, so work time never double-counts. Wait is the span minus
    the work: every gap where nothing observed was executing, the
    dead time the wave line's waiting states named live. None when
    the anchors are missing or inverted — never a guessed number."""

    if activated_at is None or completed_at is None:
        return None
    if completed_at <= activated_at:
        return None
    windows: list[tuple[datetime, datetime]] = []
    for job in jobs:
        if job.start_date is None:
            continue
        end = _job_observed_end(job)
        if end is None or end <= job.start_date:
            continue
        start = max(job.start_date, activated_at)
        end = min(end, completed_at)
        if end > start:
            windows.append((start, end))
    # The union: sort by start and merge the overlaps.
    windows.sort()
    merged: list[list[datetime]] = []
    for start, end in windows:
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    work = sum(int((end - start).total_seconds()) for start, end in merged)
    span = int((completed_at - activated_at).total_seconds())
    return ObservedWall(
        span_seconds=span,
        work_seconds=work,
        wait_seconds=max(0, span - work),
    )


def _pager_href(base: str, wave: int) -> str:
    """One pager link: the page's existing query rides, the wave param
    appends (the cost-basis ride-along rule)."""
    return f"{base}{'&' if '?' in base else '?'}wave={wave}"


def _tile_state(
    entry,
    node_view: Mapping | None,
    now_hours: float,
    backed: bool | None = None,
) -> tuple[str, str, str | None]:
    """One install tile's state: the CSS class, the status line, and
    the countdown (a running job's time-to-delivery, when the
    correlation read has one). Node state wins where the refresh
    materialized it (running/delivered reality beats the model's
    clock); past waves read installed; a ready node in a future wave
    reads eligible for early start (the derived settle decision).
    Copy tiles (activity 5) never read the node views — a copy job's
    readiness is its own (the BPC exists when the copy delivers).

    `backed` (#333 slice 2) is the per-tile BPC supply verdict for a
    copy-bound node: True/False when the node's pool backs (or
    trails) this job's cumulative runs, None when the node isn't
    copy-bound. An unbacked job is NEVER executable — the tile waits
    on the loop's supply, the honest wall the installer would
    otherwise hit in-game (the live plan-3 finding)."""

    future = entry.install_hours > now_hours + _EPSILON
    past = entry.end_hours <= now_hours + _EPSILON
    if entry.activity_id == 5:
        node_view = None
    if node_view is not None:
        state = node_view.get("state")
        if state == "complete":
            return "done", "delivered", None
        if state == "deliver":
            return "deliverable", "ready — deliver in-game", None
        if state == "running":
            countdown = (
                format_duration(int(node_view["deliver_in"]))
                if node_view.get("deliver_in") is not None
                else None
            )
            if future:
                return "running", "pre-started — early start taken", countdown
            return "running", "running", countdown
    if past:
        return "done", f"installed {day_label(entry.install_hours)}", None
    if backed is False and node_view is not None:
        pool = node_view.get("bpc_pool_runs")
        return (
            "",
            f"waiting on BPC supply — pool holds {pool:,} of the "
            "node's runs"
            if pool is not None
            else "waiting on BPC supply",
            None,
        )
    if node_view is None:
        if future:
            return "", f"installs at wave start ({day_label(entry.install_hours)})", None
        return "", "Ready to install", None
    if node_view.get("state") == "ready":
        if future:
            return "ready", "Eligible for early start — inputs ready", None
        return "ready", "Ready to install", None
    # missing inputs (or an unknown state): the gating line says what.
    return "", node_view.get("gating") or "waiting on inputs", None


def _lock_free(
    schedule: WaveSchedule, entry, now_hours: float
) -> bool:
    """One copy job's BPO is free at `now` — no scheduled job on the
    same lock domain straddles the clock (the model's own
    serialization: the prior job on that original has ended, so the
    early install is physically possible). The live run's bar ask
    (2026-12-18): the wave-3 invention copy with the wave-1 node copy
    finished reads eligible, exactly as a node-backed job with its
    inputs materialized does."""
    if entry.lock_type_id is None:
        return False
    for wave in schedule.waves:
        for other in wave.jobs:
            if (
                other.lock_type_id == entry.lock_type_id
                and other is not entry
                and other.install_hours <= now_hours + _EPSILON
                < other.end_hours
            ):
                return False
    return True


def _bar_view(
    schedule: WaveSchedule,
    now_hours: float,
    phase_names: Mapping[int, str],
    *,
    realized: bool = False,
    node_views: Mapping[tuple[int, int], Mapping] | None = None,
) -> dict | None:
    """The bar: one segment per phase (width = the span's share of the
    chain end), hatched dead segments in the gaps (a phase ending
    mid-window waits for the next grid point), the containing segment
    filled to now, and the now-line at now's share of the whole
    timeline — the same point as the fill edge, by construction.

    The denominator is the BUILD timeline — the last phase span's end,
    never schedule.end_hours: that value spans the copy waves' tail
    too (copies never join a phase span; the bar is the serial build
    timeline by the scheduler's own contract), and a T2 chain's copy
    ladder — one copy per window past every build — left the bar more
    than half blank (plan 5, the owner's 2026-12-10 catch).

    `realized` (#387 slice 2) parks the read at the end: every phase
    segment reads done — the whole track delivered — with the
    now-line at 100%. The tracking-era tones wait for the CSS
    override (.wave-bar.realized greens the track)."""
    end = max((span.end_hours for span in schedule.phases), default=0.0)
    if end <= 0 or not schedule.phases:
        return None
    now = end if realized else min(max(now_hours, 0.0), end)

    # The early-start glyphs (the live run's bar ask, 2026-12-18): a
    # future wave whose node's inputs are materialized-ready can start
    # before its window — the tile reads "Eligible for early start";
    # the bar whispers it too, one triangle above the phase segment
    # with the eligible jobs in the hover. Copy jobs key on their own
    # rule — the BPO lock domain free at now (the model's
    # serialization says the prior job ended) — and glyph the phase
    # span CONTAINING their install point (the copy track never joins
    # a phase span; the bar is the build timeline by contract).
    early_by_phase: dict[int, list[str]] = {}
    if not realized:
        spans = list(schedule.phases)

        def _containing_phase(hours: float) -> int | None:
            for span in spans:
                if span.start_hours - _EPSILON <= hours < span.end_hours:
                    return span.phase
            return None

        for wave in schedule.waves:
            if wave.install_hours <= now + _EPSILON:
                continue  # early start is a future-wave read
            for entry in wave.jobs:
                if entry.activity_id == 5:
                    if _lock_free(schedule, entry, now):
                        seg_phase = _containing_phase(entry.install_hours)
                        if seg_phase is not None:
                            label = (
                                f"{entry.name or f'#{entry.type_id}'}"
                                f" ×{entry.runs}"
                            )
                            early_by_phase.setdefault(seg_phase, []).append(
                                f"{label} — W{wave.index}"
                            )
                    continue
                nv = (node_views or {}).get((entry.type_id, entry.phase))
                if (nv or {}).get("state") == "ready":
                    label = f"{entry.name or f'#{entry.type_id}'} ×{entry.runs}"
                    early_by_phase.setdefault(wave.phase, []).append(
                        f"{label} — W{wave.index}"
                    )

    segments: list[dict] = []
    ticks: list[dict] = []
    prev_end = 0.0
    for span in schedule.phases:
        if span.start_hours > prev_end + _EPSILON:
            dead_hours = span.start_hours - prev_end
            width = dead_hours / end * 100
            segments.append(
                {
                    "kind": "dead",
                    "width": width,
                    "fill": None,
                    "title": (
                        f"Dead {dead_hours / 24:.1f} d — phase {span.phase} "
                        f"installs at the next window boundary"
                    ),
                }
            )
            ticks.append({"width": width, "label": ""})
        width = (span.end_hours - span.start_hours) / end * 100
        if width > _EPSILON:
            if span.end_hours <= now + _EPSILON:
                kind, fill = "done", None
            elif span.start_hours < now - _EPSILON:
                # Strictly inside: the fresh-plan case (now == start)
                # reads ahead, matching the mockup's day-0 view.
                kind = "current"
                fill = (now - span.start_hours) / (span.end_hours - span.start_hours)
                fill = min(max(fill, 0.0), 1.0) * 100
            else:
                kind, fill = "ahead", None
            waves = span.waves
            wave_note = (
                f"W{waves[0]}" if len(waves) <= 1 else f"W{waves[0]}–W{waves[-1]}"
            )
            name = f" — {phase_names[span.phase]}" if phase_names.get(span.phase) else ""
            span_label = (
                f"{day_label(span.start_hours)}"
                f"–{day_label(span.end_hours)[4:]}"
            )
            segments.append(
                {
                    "kind": kind,
                    "width": width,
                    "fill": fill,
                    "title": (
                        f"Phase {span.phase}{name} · {span_label} · "
                        f"{span.jobs} job{'s' if span.jobs != 1 else ''}"
                        f" · {wave_note}"
                    ),
                    "early_title": (
                        "Early start possible — "
                        + "; ".join(early_by_phase.get(span.phase, ()))
                        if early_by_phase.get(span.phase)
                        else None
                    ),
                }
            )
            ticks.append({"width": width, "label": f"P{span.phase}"})
        prev_end = max(prev_end, span.end_hours)
    if not segments:
        return None
    return {
        "segments": segments,
        "ticks": ticks,
        "now": {
            "left": now / end * 100,
            "caption": day_label(now),
        },
    }


def bar_surface(
    schedule: WaveSchedule,
    *,
    now_hours: float,
    phase_names: Mapping[int, str],
    observation: "WaveObservation | None",
    realized: bool = False,
    node_views: Mapping[tuple[int, int], Mapping] | None = None,
) -> dict | None:
    """The bar's own view state — the live-refresh fragment's surface
    (the wave surfaces' bar half, one derivation for both): the
    segments/ticks/now-line with #325's wait states, the work/dead
    split, and the position label. None when the schedule has no bar.

    `realized` (#387 slice 2) is the post-build read — from sales
    onward the whole track reads as delivered (green, the CSS class
    carrying the tone) with the line parked at the end and no wait
    states: the observation's waiting vocabulary is tracking-era and
    never renders for a plan whose build is done.

    The wall readout denominates on the BUILD timeline — the last
    phase span's end, never schedule.end_hours: that value spans the
    copy waves' tail too (copies never join a phase span; the bar is
    the serial build timeline by the scheduler's own contract), and a
    T2 chain's copy ladder — one copy per window past every build —
    left the bar more than half blank (plan 5, the owner's
    2026-12-10 catch). `bar` is None when the schedule has no phases
    — the wall-tile keys still read (an unschedulable-only view
    renders its list with no bar), and the live fragment reads the
    None as its nothing-to-swap signal."""
    end = max(
        (span.end_hours for span in schedule.phases),
        default=schedule.end_hours,
    )
    now = min(max(now_hours, 0.0), end) if end > 0 else 0.0
    bar = _bar_view(
        schedule,
        now_hours,
        phase_names,
        realized=realized,
        node_views=node_views,
    )
    if bar is not None:
        if realized:
            bar["realized"] = True
        elif observation is not None:
            # The wait reads (#325, slice 3's surfaces): the line's state
            # rides its class (muted while waiting), the caption names the
            # wait from the observed anchor, and the hover carries the
            # sync stamp — static facts, never live drift math.
            bar["now"]["state"] = observation.state
            if observation.state == "waiting":
                bar["now"]["caption"] = (
                    f"{bar['now']['caption']} · {_wait_label(observation.waiting_since)}"
                )
            bar["now"]["wait_title"] = _wait_title(
                observation.waiting_since, observation.synced_at
            )
            bar["now"]["waiting_since"] = observation.waiting_since
            bar["now"]["synced_at"] = observation.synced_at

    # The work/dead split (the owner's 2026-12-04 direction): dead time
    # is the gap between consecutive phases (window-boundary waiting —
    # zero in the continuous mode), work is everything else. The
    # wall-time tile carries it so the window choice shows its cost.
    dead_hours = 0.0
    for earlier, later in zip(
        schedule.phases, schedule.phases[1:], strict=False
    ):
        if later.start_hours > earlier.end_hours:
            dead_hours += later.start_hours - earlier.end_hours
    work_hours = max(0.0, end - dead_hours)
    return {
        "bar": bar,
        "window_hours": schedule.window_hours,
        "window_label": window_label(schedule.window_hours),
        "end_hours": end,
        "end_label": f"{end / 24:.1f} d",
        "work_hours": work_hours,
        "work_label": format_duration(int(work_hours * 3600)),
        "dead_hours": dead_hours,
        "dead_label": format_duration(int(dead_hours * 3600)),
        "progress_label": (
            f"delivered · {end / 24:.1f} d"
            if realized
            else (
                f"{day_label(now)} of {end / 24:.1f} d"
                f" · {int(now / end * 100) if end > 0 else 0}%"
            )
        ),
    }


async def plan_observation(
    db: AsyncSession,
    *,
    plan,
    nodes,
    job_views: Mapping[int, Mapping],
    schedule: WaveSchedule,
) -> "tuple[float, WaveObservation | None]":
    """The observation read the detail's wave surfaces and the live bar
    fragment share (#325 + the live refresh): the projection read
    (day 0, nothing observed) for drafts and never-activated plans,
    the observed line otherwise — the line never advances on wall
    clock, it crosses waves only on the sync-confirmed delivered facts
    and rides the open wave's observed job windows in between, holding
    at its modeled end once they close. Returns (line_hours,
    observation) — the surfaces' now_hours is the line's own
    position."""

    if plan.status == "draft" or plan.activated_at is None or not schedule.waves:
        return 0.0, None
    # The cycle break (lifecycle imports this module's day_label), the
    # bpo_ladder pattern: the gate read is local to the one function
    # that composes it.
    from .lifecycle import landed_waves

    observed_nodes = [node for node in nodes if node.sourcing == "build"]
    landed = landed_waves(
        schedule,
        {
            (node.type_id, node.phase): node.delivered_qty
            for node in observed_nodes
        },
        {
            (node.type_id, node.phase): node.products_per_run
            for node in observed_nodes
        },
        {(node.type_id, node.phase): node.qty for node in observed_nodes},
    )
    observation = replace(
        wave_observation(
            schedule,
            jobs_by_key={
                (node.type_id, node.phase): job_views.get(node.id, {}).get(
                    "jobs", []
                )
                for node in observed_nodes
            },
            landed=frozenset(landed),
            now=utc_now(),
        ),
        synced_at=await last_jobs_sync(
            db,
            participant_ids=[
                row["character_id"] for row in json.loads(plan.participants_json)
            ],
            corporation_id=plan.corporation_id,
        ),
    )
    return observation.line_hours, observation


def _short_path(path: str | None, station: str | None) -> str | None:
    """The path's hangar·container tail (the live review's verbosity
    call, 2026-12-18): every job executes at its tile's facility, so
    the station renders once and the from/to lines carry only the
    division and container. A path at a DIFFERENT station keeps its
    full form — the exception reads honestly, never a silent
    ambiguity."""
    if not path or not station:
        return path
    if path.startswith(station):
        tail = path[len(station):].lstrip(" ·")
        return tail or station
    return path


async def active_copy_progress(
    db: AsyncSession,
    blueprint_type_ids: Sequence[int],
    installer_ids: Sequence[int],
) -> dict[int, dict]:
    """#299's in-progress read for the copy waves (the owner's
    plan-7 find, 2026-12-21): the synced ACTIVE copy jobs on the given
    blueprint types, installed by the given installers — the in-flight
    work that makes a copy wave's remaining count a LIVE read, never a
    fresh install instruction. Keyed by blueprint type: the total runs
    in flight, the job count, and the earliest delivery as a duration
    from now. The count a tile would ask is hidden while work runs
    (the duplicate-install guard: coming back to a shrinking number
    must never read as a forgotten install); the remaining need
    re-derives when the delivery lands and the pool jumps."""
    if not blueprint_type_ids or not installer_ids:
        return {}
    rows = (
        (
            await db.execute(
                select(IndustryJob).where(
                    IndustryJob.activity_id == 5,
                    IndustryJob.blueprint_type_id.in_(list(blueprint_type_ids)),
                    IndustryJob.installer_id.in_(list(installer_ids)),
                    IndustryJob.status == "active",
                )
            )
        )
        .scalars()
        .all()
    )
    now = utc_now()
    progress: dict[int, dict] = {}
    for job in rows:
        entry = progress.setdefault(
            job.blueprint_type_id,
            {"runs": 0, "jobs": 0, "delivers_in": None, "_end_at": None},
        )
        entry["runs"] += job.runs or 0
        entry["jobs"] += 1
        if job.end_date is not None:
            end = job.end_date if job.end_date > now else now
            if entry["_end_at"] is None or end < entry["_end_at"]:
                entry["_end_at"] = end
    for entry in progress.values():
        end_at = entry.pop("_end_at", None)
        if end_at is not None:
            entry["delivers_in"] = format_duration(
                int((end_at - now).total_seconds())
            )
    return progress


async def wave_surface_view(
    db: AsyncSession,
    *,
    schedule: WaveSchedule,
    characters: Sequence[Mapping],
    node_views: Mapping[tuple[int, int], Mapping],
    phase_names: Mapping[int, str],
    facility_labels: Mapping[str, str],
    now_hours: float,
    wave_page: int | None = None,
    pager_base: str = "",
    window_chips: Sequence[Mapping] | None = None,
    assignment_mode: str | None = None,
    unassigned: Sequence[Mapping] | None = None,
    source_labels: Sequence[str] | None = None,
    sources: Sequence[Mapping] | None = None,
    bp_paths: Mapping[int, str] | None = None,
    pool_bp_paths: Mapping[int, str] | None = None,
    home_paths: Mapping[str, str | None] | None = None,
    observation: WaveObservation | None = None,
    realized: bool = False,
    copy_progress: Mapping[int, Mapping] | None = None,
) -> dict | None:
    """Both plan surfaces' wave render state: the bar (above the
    sections, per the mockup layout), the pager and per-character
    install cards (the Wave installs section), and the unschedulable
    jobs with honest reasons. `characters` is the participant list
    (id + name); `node_views` keys by the (type_id, phase) node unit
    carrying the surface's own readiness read (the detail's materialized
    node state and correlated delivery times; the calculated page's
    chain gating); `pager_base` is the page URL whose query the pager
    rides. `assignment_mode` (already the slider-position label, M9 9e —
    Profit/Throughput, never the raw engine mode)/`unassigned` carry the
    pinned assignment
    facts the DETAIL's section inherits (the owner's 2026-12-04 review
    call — its Job allocation section dropped; the mode and the
    unassigned nodes, which never wave, live here). `home_paths`
    (issue #244) keys each slot pool's claimed container's full path
    (manufacturing, reaction) — every tile's setup sheet reads its own
    pool's home for the input/output expectation. The research pool's
    tiles are copy jobs, which keep riding manufacturing's home
    (copying has no claim ask); invention runs as loop batches, its
    own claim (issue #236) rendering on the batch cards, never on
    waves.
    `source_labels` (the where-from QOL, 2026-12-08) names the counted
    material sources on the section's meta line — where the jobs'
    inputs stage from, beside where the output lands.
    `observation` (#325) supersedes the wall clock as the line's
    driver — the caller passes its `line_hours` as `now_hours` — and
    the pager defaults to its open wave (the first unlanded, settle
    decision 2), the paged wave's credited progress riding the pager
    and the wait state plus its observed anchors riding the bar's
    now-line. None keeps the projected read (drafts, the calculated
    page).
    `realized` (#387 slice 2) is the post-build read: the realized
    bar alone — the pager, cards, unscheduled, and copy readouts are
    tracking-era surfaces that hide from sales onward (the Wave
    installs tab is gone), so their computation goes with them.
    `copy_progress` (#299's plan-7 find) keys the ACTIVE copy jobs by
    blueprint type (active_copy_progress's read): a copy tile whose
    blueprint has work in flight renders the in-progress note instead
    of its install ask — the count never reads as a forgotten
    install while the job runs. None keeps the plain ask.
    `pool_bp_paths` (rule 0, the owner's plan-9 find 2026-12-23) keys
    the PRODUCT types whose builds back from owned BPC stock to the
    sourced copy's live location path — a pool-backed build tile
    names where its BPC sits, never the selected original's path.
    None when
    nothing waves, nothing is unschedulable, and nothing is
    unassigned — the honest empty state (a pre-9b plan with no
    assignment rows)."""

    unassigned = list(unassigned) if unassigned else []
    if not schedule.waves and not schedule.unscheduled and not unassigned:
        return None

    # The bar's own state (bar_surface — one derivation shared with the
    # live-refresh fragment), the wall tile's split riding beside it.
    # A schedule with no phases carries the tile keys with bar=None —
    # the pager/cards/unscheduled below still render (the honest
    # empty state's rule).
    state = bar_surface(
        schedule,
        now_hours=now_hours,
        phase_names=phase_names,
        observation=observation,
        realized=realized,
        node_views=node_views,
    )
    bar = state["bar"]
    end = state["end_hours"]
    now = min(max(now_hours, 0.0), end) if end > 0 else 0.0

    if realized:
        # The post-build read (#387 slice 2): the bar alone — the
        # pager, install cards, unscheduled, copy readout, and the
        # slot-budget query they feed are tracking-era surfaces (the
        # Wave installs tab hides from sales onward).
        return {
            "window_hours": state["window_hours"],
            "window_label": state["window_label"],
            "end_hours": state["end_hours"],
            "end_label": state["end_label"],
            "work_hours": state["work_hours"],
            "work_label": state["work_label"],
            "dead_hours": state["dead_hours"],
            "dead_label": state["dead_label"],
            "progress_label": state["progress_label"],
            "bar": bar,
            "pager": None,
            "cards": [],
            "unscheduled": [],
            "copy_rows": [],
            "inventions_by_blueprint": {},
            "assignment_mode": assignment_mode,
            "unassigned": [],
            "total_jobs": sum(len(wave.jobs) for wave in schedule.waves),
            "window_chips": list(window_chips) if window_chips else None,
            "source_labels": list(source_labels) if source_labels else None,
            "sources": list(sources) if sources else None,
        }

    # Live slot budgets: the cards' header lines and the unscheduled
    # reasons both read them (one character_slots pass over everyone
    # the schedule names).
    named_ids = {row["character_id"] for row in characters}
    slot_ids = named_ids | set(schedule.install_lists)
    slots = await character_slots(db, sorted(slot_ids)) if slot_ids else {}

    pager = None
    cards: list[dict] = []
    if schedule.waves:
        count = len(schedule.waves)
        # The observation's open wave is the pager's default (#325,
        # settle decision 2) — the first unlanded wave, the sheet the
        # plan is waiting on; all-landed pages the last wave. Without
        # an observation (drafts, the calculated page) the projected
        # current wave stays the default.
        current = (
            (observation.open_index or count)
            if observation is not None
            else current_wave_index(schedule, now)
        )
        page = (
            wave_page
            if wave_page is not None and 1 <= wave_page <= count
            else current
        )
        wave = schedule.waves[page - 1]
        prev_wave = schedule.waves[page - 2] if page > 1 else None
        next_wave = schedule.waves[page] if page < count else None
        paged_observed = (
            observation.waves.get(wave.index) if observation is not None else None
        )
        # The pager's state read (#325, slice 3's surfaces): the
        # observation reads the gate — landed / in flight / work done
        # / open / gated — while the projection keeps the 9c
        # vocabulary. The paged wave's credited progress composes the
        # counts line beside it.
        if observation is not None:
            if wave.index in observation.landed:
                state_line = "landed — deliveries confirmed"
            elif wave.index == observation.open_index:
                if paged_observed is not None and paged_observed.running > 0:
                    state_line = (
                        f"in flight — {paged_observed.running} job"
                        f"{'s' if paged_observed.running != 1 else ''} running"
                    )
                elif (
                    paged_observed is not None
                    and paged_observed.ready > 0
                    and paged_observed.entries > 0
                    and paged_observed.credited >= paged_observed.entries
                ):
                    state_line = (
                        f"work done — {paged_observed.ready} ready, deliver in-game"
                    )
                elif (
                    paged_observed is not None
                    and paged_observed.entries > 0
                    and paged_observed.credited >= paged_observed.entries
                ):
                    state_line = "work done — awaiting delivery confirmation"
                else:
                    state_line = "open — installs now, waiting on you"
            else:
                state_line = f"gated — waiting on wave {observation.open_index}"
        else:
            state_line = (
                "current — installs now"
                if page == current
                else "past — what installed and when"
                if page < current
                else "future — not the plan's current wave"
            )
        progress_label = None
        if paged_observed is not None and paged_observed.entries > 0:
            parts = [f"{paged_observed.delivered} of {paged_observed.entries} delivered"]
            if paged_observed.running:
                parts.append(f"{paged_observed.running} running")
            if paged_observed.ready:
                parts.append(f"{paged_observed.ready} ready — deliver in-game")
            missing = paged_observed.entries - paged_observed.credited
            if missing > 0:
                parts.append(f"{missing} not installed")
            progress_label = " · ".join(parts)
        pager = {
            "index": page,
            "count": count,
            "label": f"Wave {page}",
            "current": current,
            "meta": (
                "past"
                if page < current
                else "current" if page == current else "future"
            ),
            "prev": (
                {
                    "href": _pager_href(pager_base, page - 1),
                    "title": (
                        f"Wave {page - 1} — "
                        f"{day_label(prev_wave.install_hours)}"
                        f" · {len(prev_wave.jobs)} jobs"
                    ),
                }
                if prev_wave is not None
                else None
            ),
            "next": (
                {
                    "href": _pager_href(pager_base, page + 1),
                    "title": (
                        f"Wave {page + 1} — "
                        f"{day_label(next_wave.install_hours)}"
                        f" · {len(next_wave.jobs)} jobs"
                    ),
                }
                if next_wave is not None
                else None
            ),
            # The current-wave chip (the live run's navigation ask,
            # 2026-12-18): paging deep into the waves left no way back
            # to the wave the plan is waiting on — the chip jumps
            # there, and reads pressed when the paged wave already IS
            # the current one, so the affordance never appears and
            # disappears mid-paging (the default view when no wave is
            # selected stays exactly this wave).
            "current_chip": (
                {
                    "href": _pager_href(pager_base, current),
                    "is_current": page == current,
                }
                if current
                else None
            ),
            "wave": {
                "phase": wave.phase,
                "phase_label": (
                    "copy track" if wave.is_copy else f"phase {wave.phase}"
                ),
                "install_label": day_label(wave.install_hours),
                "end_label": day_label(wave.end_hours),
                "jobs": len(wave.jobs),
            },
            # The paged wave's credited progress (#325): the pager's
            # counts line — expected claimable entries against the
            # credited jobs by status. None in the projected read.
            "observed": (
                {
                    "expected": paged_observed.entries,
                    "credited": paged_observed.credited,
                    "delivered": paged_observed.delivered,
                    "running": paged_observed.running,
                    "ready": paged_observed.ready,
                }
                if paged_observed is not None
                else None
            ),
            # The state read (#325): the observation's gate
            # vocabulary, the 9c projection strings otherwise.
            "state_line": state_line,
            # The counts line (#325): "3 of 5 delivered · 2 running ·
            # 1 not installed" — None in the projected read and for
            # waves with no claimable entries (pure copy waves).
            "progress_label": progress_label,
        }

        # The install cards: one per scheduled participant, the paged
        # wave's tiles grouped by slot pool plus the next-up queue.
        wave_jobs: dict[int, list] = {}
        for entry in wave.jobs:
            wave_jobs.setdefault(entry.character_id, []).append(entry)

        # The per-tile BPC backing (#333 slice 2): one cumulative
        # walk over the node's entries in schedule order — a
        # copy-bound node's pool (the redeal pass's maintained fact)
        # backs the jobs whose cumulative runs it covers; the first
        # job past the pool is the unbacked tail the wave gates.
        # Entries of nodes without a pool fact carry None (never
        # gated here — their own state machine owns the gating).
        backing: dict[int, bool | None] = {}
        cumulative: dict[tuple[int, int], int] = {}
        for sched_wave in schedule.waves:
            for entry in sched_wave.jobs:
                node_view = node_views.get((entry.type_id, entry.phase))
                pool = (node_view or {}).get("bpc_pool_runs")
                if entry.activity_id != 5 and pool is not None:
                    key = (entry.type_id, entry.phase)
                    cumulative[key] = cumulative.get(key, 0) + entry.runs
                    backing[id(entry)] = cumulative[key] <= pool
                else:
                    backing[id(entry)] = None

        def _tile_home(pool: str) -> str | None:
            """The tile's home path (issue #244): its slot pool's
            claimed container. The research pool's tiles are copy
            jobs, which ride manufacturing's home (no copying claim
            ask; invention's own claim, #236, renders on its loop
            batch cards, not on waves)."""
            if pool in ("manufacturing", "reaction"):
                return (home_paths or {}).get(pool)
            return (home_paths or {}).get("manufacturing")

        # The builds-copy wave per (product, phase): the BPC build
        # tile's link back to the copy job that produced its BPC (the
        # live run's BPC-vs-BPO legibility ask, 2026-12-18 — a build
        # against a copied BPC names its provenance, so a hybrid
        # node's two jobs never read as the same ask). Invention
        # copies are excluded: their consumer is the Invention tab,
        # never a build tile. The first wave wins — a multi-job copy
        # queue anchors where it starts.
        copy_waves: dict[tuple[int, int], int] = {}
        for sched_wave in schedule.waves:
            for entry in sched_wave.jobs:
                if entry.activity_id == 5 and "(invention)" not in (
                    entry.name or ""
                ):
                    copy_waves.setdefault(
                        (entry.type_id, entry.phase), sched_wave.index
                    )

        # The tile's paths (the verbosity call's hoist) compute
        # per-entry, inside the tile loop below.
        for row in characters:
            cid = row["character_id"]
            install_list = schedule.install_lists.get(cid)
            if install_list is None:
                continue
            groups: dict[str, list[dict]] = {}
            for entry in wave_jobs.get(cid, ()):
                pool = ACTIVITY_SLOT_POOLS.get(entry.activity_id, "")
                state_class, status, countdown = _tile_state(
                    entry,
                    node_views.get((entry.type_id, entry.phase)),
                    now,
                    backed=backing.get(id(entry)),
                )
                # The tile's paths (the verbosity call's hoist): every
                # job on the tile executes at one station, so the
                # paths' COMMON leading segment renders once (the
                # standalone facility line) and the from/to fields
                # carry only the hangar·container tail. Paths at mixed
                # stations keep their full form — the exception reads
                # honestly, never a silent ambiguity.
                # A BPC-backed build runs against its copied BPC, never
                # the original — the BPO's path is not its blueprint
                # location (the tile names the BPC and the copy wave
                # that produced it instead). Rule 0's pool-backed
                # twin: the owned copy's own path — the sourced BPC
                # the provision identified, never the selected
                # original's (an original-held node's bp_paths entry
                # reads the BPO).
                if entry.bpc_runs:
                    raw_bp = None
                elif entry.pool_runs:
                    raw_bp = (pool_bp_paths or {}).get(entry.type_id)
                else:
                    raw_bp = (
                        bp_paths.get(entry.type_id) if bp_paths else None
                    )
                raw_in = None if entry.activity_id == 5 else _tile_home(pool)
                raw_out = _tile_home(pool)
                # #299's in-progress read (the plan-7 find): a copy
                # tile whose blueprint has ACTIVE synced work reads
                # its progress, never its ask — the remaining count is
                # a live need that re-derives when the delivery lands,
                # never an instruction to install again.
                entry_progress = (
                    (copy_progress or {}).get(entry.lock_type_id)
                    if entry.activity_id == 5 and entry.lock_type_id
                    else None
                )
                present = [p for p in (raw_bp, raw_in, raw_out) if p]
                firsts = {p.split(" · ")[0] for p in present}
                common_station = (
                    next(iter(firsts)) if len(firsts) == 1 else None
                )
                if common_station:
                    raw_bp = _short_path(raw_bp, common_station)
                    raw_in = _short_path(raw_in, common_station)
                    raw_out = _short_path(raw_out, common_station)
                groups.setdefault(pool, []).append(
                    {
                        "type_id": entry.type_id,
                        "name": entry.name or f"#{entry.type_id}",
                        "runs": entry.runs,
                        "duration": format_duration(int(entry.hours * 3600)),
                        "facility": common_station or facility_labels.get(pool),
                        "activity_id": entry.activity_id,
                        # The blueprint identity (the live run's
                        # panel-filter ask): the tile names the
                        # PRODUCT; the industry panel filters by the
                        # BLUEPRINT's name and group — both ride here
                        # so the installer finds the formula in-game.
                        "blueprint_name": (
                            node_views.get((entry.type_id, entry.phase)) or {}
                        ).get("blueprint_name"),
                        "product_group": (
                            node_views.get((entry.type_id, entry.phase)) or {}
                        ).get("product_group"),
                        "job_runs": entry.job_runs,
                        "runs_per_copy": entry.runs_per_copy,
                        # #299's in-progress state: the synced active
                        # copy work on this tile's blueprint — the ask
                        # hides while it runs (the duplicate-install
                        # guard the owner directed).
                        "copy_in_progress": dict(entry_progress)
                        if entry_progress
                        else None,
                        # The invention-copy distinction (the live
                        # run's conflation find): a muted-orange
                        # background and a link to the batch panel —
                        # the tile feeding the ATTEMPTS never reads as
                        # the node's own (builds) copy of the same
                        # blueprint.
                        "copy_for_invention": bool(
                            entry.activity_id == 5
                            and "(invention)" in (entry.name or "")
                        ),
                        "invention_href": (
                            pager_base
                            + ("&" if "?" in pager_base else "?")
                            + "tab=invention"
                        )
                        if pager_base
                        else None,
                        # The setup sheet (the plan-display design
                        # session): exactly how to configure the
                        # install — the selected blueprint's live
                        # location path, and the input/output
                        # expectation (the tile's pool's claimed home
                        # container, per facility — issue #244; copying
                        # consumes only the BPO, so its input reads —).
                        # The live review's clarity ask (2026-12-18):
                        # copy tiles name their purpose — the node
                        # copies feed the node's builds, the invention
                        # copies feed the attempts — so two copy jobs
                        # of one blueprint never read as the same ask.
                        # The station renders once (the tile's
                        # facility); the from/to paths carry only the
                        # hangar·container tail.
                        # #545 (the owner's plan-16 find): a blueprint
                        # missing from the pool NAMES ITS DESTINATION —
                        # the facility the job runs from — instead of
                        # the bare "—", so "where do I put it" reads
                        # off the tile itself.
                        "setup": {
                            "bp_path": raw_bp,
                            # #545: the missing-blueprint degrade names
                            # the destination — the facility the job
                            # runs from (the tile's own station-aware
                            # label).
                            "bp_facility": (
                                common_station or facility_labels.get(pool)
                            ),
                            "in_path": raw_in,
                            "out_path": raw_out,
                            "copy_purpose": (
                                "the invention attempts' BPCs"
                                if "(invention)" in (entry.name or "")
                                else "this node's build BPCs"
                                if entry.activity_id == 5
                                else None
                            ),
                            # The blueprint kind (the live run's
                            # BPC-vs-BPO find, 2026-12-18): a BPC-
                            # backed build — the copy provision's
                            # delivery, no BPO lock — names the BPC
                            # and the copy wave that produced it; a
                            # locked build names the original it runs
                            # direct on. Rule 0's third shape (the
                            # owner's plan-9 find, 2026-12-23): a
                            # pool-backed build names the BPC AND its
                            # owned-stock provenance — never a copy
                            # wave (none exists). The unlocked fourth
                            # shape (invention-supplied T2 builds)
                            # keeps "stored at —": its state line
                            # owns the BPC-supply story, and no copy
                            # wave ever produced its blueprints.
                            "bp_kind": (
                                "bpc"
                                if entry.bpc_runs
                                else "pool"
                                if entry.pool_runs
                                else "bpo"
                                if entry.activity_id == 1
                                and entry.lock_type_id
                                else None
                            ),
                            "bpc_runs": entry.bpc_runs or entry.pool_runs,
                            "copy_wave": (
                                copy_waves.get((entry.type_id, entry.phase))
                                if entry.bpc_runs
                                else None
                            ),
                            "copy_href": (
                                _pager_href(
                                    pager_base,
                                    copy_waves[(entry.type_id, entry.phase)],
                                )
                                if entry.bpc_runs
                                and pager_base
                                and (entry.type_id, entry.phase) in copy_waves
                                else None
                            ),
                        },
                        "icon_type_id": entry.icon_type_id,
                        "icon_kind": entry.icon_kind,
                        "state_class": state_class,
                        "status": status,
                        "countdown": countdown,
                    }
                )
            remaining = [entry for entry in install_list if entry.wave > page]
            queue = [
                {
                    "label": "next up" if index == 0 else "then",
                    "text": (
                        f"{entry.name or entry.type_id} ×{entry.runs} runs — "
                        f"W{entry.wave}, {day_label(entry.install_hours)}"
                    ),
                }
                for index, entry in enumerate(remaining[:2])
            ]
            if len(remaining) > 2:
                queue.append(
                    {
                        "label": f"+{len(remaining) - 2} more",
                        "text": (
                            f"{len(remaining) - 2} job"
                            f"{'s' if len(remaining) - 2 != 1 else ''}"
                            " in later waves"
                        ),
                    }
                )
            budgets = slots.get(cid, {})
            mfg = budgets.get("manufacturing")
            rxn = budgets.get("reaction")
            occupied = (mfg.occupied if mfg else 0) + (rxn.occupied if rxn else 0)
            slots_line = (
                None
                if mfg is None and rxn is None
                else (
                    f"{mfg.ceiling if mfg else 0} manufacturing · "
                    f"{rxn.ceiling if rxn else 0} reaction slots"
                    f" — {occupied} in use"
                )
            )
            cards.append(
                {
                    "character_id": cid,
                    "name": row["name"],
                    "slots_line": slots_line,
                    "groups": [
                        {"label": _POOL_LABELS.get(pool, pool), "tiles": tiles}
                        for pool, tiles in sorted(
                            groups.items(),
                            key=lambda item: list(_POOL_LABELS).index(item[0])
                            if item[0] in _POOL_LABELS
                            else len(_POOL_LABELS),
                        )
                    ],
                    "queue": queue,
                }
            )

    # The unschedulable, with honest reasons (never silently dropped):
    # no pool for the activity, no free slot in the pool (or none at
    # schedule time — the live budget has since drifted), or a
    # character the plan no longer counts among its participants.
    unscheduled: list[dict] = []
    for job in schedule.unscheduled:
        pool = ACTIVITY_SLOT_POOLS.get(job.activity_id)
        if pool is None:
            reason = f"activity {job.activity_id} holds no slot pool"
        elif job.character_id not in named_ids:
            reason = "not a plan participant"
        else:
            budget = slots.get(job.character_id, {}).get(pool)
            if budget is not None and budget.available <= 0:
                reason = f"no free {pool} slot"
            else:
                reason = f"no free {pool} slot at schedule time"
        unscheduled.append(
            {
                "name": job.name or f"#{job.type_id}",
                "runs": job.runs,
                "reason": reason,
            }
        )

    # The copy plan (9d): per provisioned node the verdict, the BPC
    # split, the lead time — the extended copy readout the settle
    # decision added beside the wave job requests — the 30-day job
    # cap call-out where the ceiling split a program (2026-12-11,
    # the owner's more-BPOs direction), plus the
    # invention-destination rows (9d slice 2: the earmarks — the
    # source-BPC pool netting against each overlay's attempt budget,
    # the shared queue's per-destination split). Rule 0 adds the
    # pool column (the owner's plan-9 find 2026-12-23): the runs the
    # owned-BPC pool backs — the sourced-BPC identification, never a
    # copy program's output.
    copy_rows = [
        {
            "name": provision.name or f"#{provision.type_id}",
            "destination": None,
            "verdict": provision.verdict,
            "copy_runs": provision.copy_runs,
            "direct_runs": provision.direct_runs,
            "pool_runs": provision.pool_runs,
            "bpc_count": len(provision.bpcs),
            "bpc_mix": size_mix([runs for _character, runs in provision.bpcs]),
            "lead_label": format_duration(provision.copy_seconds_total),
            "queue_label": format_duration(int(provision.copy_hours * 3600)),
            "cap_note": copy_cap_note(
                provision.job_cap_splits, provision.bpos_for_cap
            ),
        }
        for provision in getattr(schedule, "copies", ())
    ]
    # Invention-destination rows surface only when the pool falls
    # short (a covered budget reads on the Invention surfaces — a
    # zero-copy table row is noise).
    copy_rows.extend(
        {
            "name": demand.source_name or f"#{demand.source_type_id}",
            "destination": demand.blueprint_name,
            "verdict": "invention",
            "copy_runs": demand.copy_runs,
            "direct_runs": 0,
            "pool_runs": 0,
            "bpc_count": len(demand.bpcs),
            "bpc_mix": size_mix(demand.bpcs),
            "lead_label": format_duration(demand.copy_seconds_total),
            "queue_label": None,
            "cap_note": copy_cap_note(
                demand.job_cap_splits, demand.bpos_for_cap
            ),
        }
        for demand in getattr(schedule, "inventions", ())
        if demand.copy_runs > 0
    )

    # The invention demands keyed by their (invented) blueprint — the
    # invention sections' source-line readout (the calculated page's
    # Invention plan table and the detail's Invention tab), threaded
    # from the schedule so the copy readout and the invention readout
    # never disagree.
    inventions_by_blueprint = {
        demand.blueprint_type_id: {
            "pool_runs": demand.pool_runs,
            "copy_runs": demand.copy_runs,
            "bpc_count": len(demand.bpcs),
            "bpc_mix": size_mix(demand.bpcs),
            "lead_label": format_duration(demand.copy_seconds_total),
            "cap_note": copy_cap_note(
                demand.job_cap_splits, demand.bpos_for_cap
            ),
        }
        for demand in getattr(schedule, "inventions", ())
    }

    return {
        "window_hours": state["window_hours"],
        "window_label": state["window_label"],
        "end_hours": state["end_hours"],
        "end_label": state["end_label"],
        "work_hours": state["work_hours"],
        "work_label": state["work_label"],
        "dead_hours": state["dead_hours"],
        "dead_label": state["dead_label"],
        "progress_label": state["progress_label"],
        "bar": bar,
        "pager": pager,
        "cards": cards,
        "unscheduled": unscheduled,
        "copy_rows": copy_rows,
        "inventions_by_blueprint": inventions_by_blueprint,
        "assignment_mode": assignment_mode,
        "unassigned": unassigned,
        "total_jobs": sum(len(wave.jobs) for wave in schedule.waves),
        "window_chips": list(window_chips) if window_chips else None,
        "source_labels": list(source_labels) if source_labels else None,
        "sources": list(sources) if sources else None,
    }
