"""M9 9c slice 2: the wave surfaces' view builders — the presentation
twin of app/scheduler.py. The scheduler places jobs on the calendar;
this module shapes its WaveSchedule for render: the wave bar (phase
segments with hatched dead zones, segment shares of the chain end, the
now-line), the pager (the scheduler's globally-numbered waves, the
current wave the default), and the per-character install cards (the
paged wave's job tiles plus the next-up queue from the install lists).

Settle decisions of record (2026-12-04, slice start):

- The now-line anchors on `activated_at` — the plan activates when its
  first job installs, which is wave 1 at hour 0 — and RE-ANCHORS at
  each phase's observed start (the owner's 2026-12-04 review
  refinement): wall clock maps to schedule hours piecewise, so a phase
  that began late shifts the timeline after it rather than the line
  sliding linearly along the model. Drafts read day 0. Drift between
  the model and actually-installed jobs shows as the now-line running
  past or ahead of the wave fills — exactly the information the bar
  should surface.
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
  (view-only URL state) defaults to the time-anchored current wave.

The bar's invariant: the current segment's fill edge and the now-line
are the same point — both derive from one now value against one
timeline, so they coincide by construction (data tones cyan, dead
zones hatched, per design/README.md's wave-bar conventions).
"""

from collections.abc import Mapping, Sequence
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from .assignment import size_mix
from .industry import ACTIVITY_SLOT_POOLS, character_slots
from .scheduler import WaveSchedule
from .templates import format_duration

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


def anchored_now_hours(
    schedule: WaveSchedule,
    *,
    activated_at: datetime,
    phase_starts: Mapping[int, datetime],
    now: datetime,
) -> float:
    """The schedule's now, anchored on activation and RE-ANCHORED at
    each phase's observed start (the owner's 2026-12-04 review
    direction): wall clock maps to schedule hours piecewise — 1:1 from
    `activated_at`, then 1:1 from each phase's earliest correlated job
    start — so a phase that began late shifts the timeline after it
    instead of the now-line sliding linearly along the model (a missed
    phase start reads as the line running into the next phase's span).
    `phase_starts` maps phase → earliest observed job start; phases
    with no observation inherit the previous anchor and run 1:1 from
    there. A later phase's observation can never run the clock
    backwards."""

    # The anchor points, by schedule position: activation at hour 0,
    # then each observed phase start at its modeled start hour.
    anchors = [(activated_at, 0.0)]
    for span in schedule.phases:
        observed = phase_starts.get(span.phase)
        if observed is not None:
            anchors.append((observed, span.start_hours))
    anchors.sort(key=lambda point: point[1])
    points: list[tuple[datetime, float]] = []
    latest: datetime | None = None
    for wall, hours in anchors:
        if latest is not None and wall < latest:
            continue
        points.append((wall, hours))
        latest = wall

    if now <= points[0][0]:
        return 0.0
    anchor_wall, anchor_hours = points[0]
    for wall, hours in points:
        if now >= wall:
            anchor_wall, anchor_hours = wall, hours
        else:
            break
    return anchor_hours + (now - anchor_wall).total_seconds() / 3600


def _pager_href(base: str, wave: int) -> str:
    """One pager link: the page's existing query rides, the wave param
    appends (the cost-basis ride-along rule)."""
    return f"{base}{'&' if '?' in base else '?'}wave={wave}"


def _tile_state(
    entry,
    node_view: Mapping | None,
    now_hours: float,
) -> tuple[str, str, str | None]:
    """One install tile's state: the CSS class, the status line, and
    the countdown (a running job's time-to-delivery, when the
    correlation read has one). Node state wins where the refresh
    materialized it (running/delivered reality beats the model's
    clock); past waves read installed; a ready node in a future wave
    reads eligible for early start (the derived settle decision).
    Copy tiles (activity 5) never read the node views — a copy job's
    readiness is its own (the BPC exists when the copy delivers)."""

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


def _bar_view(
    schedule: WaveSchedule, now_hours: float, phase_names: Mapping[int, str]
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
    than half blank (plan 5, the owner's 2026-12-10 catch)."""
    end = max((span.end_hours for span in schedule.phases), default=0.0)
    if end <= 0 or not schedule.phases:
        return None
    now = min(max(now_hours, 0.0), end)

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
    home_paths: Mapping[str, str | None] | None = None,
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
    None when nothing
    waves, nothing is unschedulable, and nothing is unassigned — the
    honest empty state (a pre-9b plan with no assignment rows)."""

    unassigned = list(unassigned) if unassigned else []
    if not schedule.waves and not schedule.unscheduled and not unassigned:
        return None

    # The wall readout denominates on the BUILD timeline — the last
    # phase span's end, the bar's rule, never schedule.end_hours —
    # #266's Slice A: that value spans a trailing copy release too
    # (ungated advisories land off-grid past every phase), which once
    # stretched the wall tile and every isk-per-wall-hour division it
    # fed. The copy program reads on the copy-plan table beside it.
    end = max(
        (span.end_hours for span in schedule.phases),
        default=schedule.end_hours,
    )
    now = min(max(now_hours, 0.0), end) if end > 0 else 0.0
    bar = _bar_view(schedule, now_hours, phase_names)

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
        current = current_wave_index(schedule, now)
        page = (
            wave_page
            if wave_page is not None and 1 <= wave_page <= count
            else current
        )
        wave = schedule.waves[page - 1]
        prev_wave = schedule.waves[page - 2] if page > 1 else None
        next_wave = schedule.waves[page] if page < count else None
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
            "wave": {
                "phase": wave.phase,
                "phase_label": (
                    "copy track" if wave.is_copy else f"phase {wave.phase}"
                ),
                "install_label": day_label(wave.install_hours),
                "end_label": day_label(wave.end_hours),
                "jobs": len(wave.jobs),
            },
        }

        # The install cards: one per scheduled participant, the paged
        # wave's tiles grouped by slot pool plus the next-up queue.
        wave_jobs: dict[int, list] = {}
        for entry in wave.jobs:
            wave_jobs.setdefault(entry.character_id, []).append(entry)

        def _tile_home(pool: str) -> str | None:
            """The tile's home path (issue #244): its slot pool's
            claimed container. The research pool's tiles are copy
            jobs, which ride manufacturing's home (no copying claim
            ask; invention's own claim, #236, renders on its loop
            batch cards, not on waves)."""
            if pool in ("manufacturing", "reaction"):
                return (home_paths or {}).get(pool)
            return (home_paths or {}).get("manufacturing")

        for row in characters:
            cid = row["character_id"]
            install_list = schedule.install_lists.get(cid)
            if install_list is None:
                continue
            groups: dict[str, list[dict]] = {}
            for entry in wave_jobs.get(cid, ()):
                pool = ACTIVITY_SLOT_POOLS.get(entry.activity_id, "")
                state_class, status, countdown = _tile_state(
                    entry, node_views.get((entry.type_id, entry.phase)), now
                )
                groups.setdefault(pool, []).append(
                    {
                        "type_id": entry.type_id,
                        "name": entry.name or f"#{entry.type_id}",
                        "runs": entry.runs,
                        "duration": format_duration(int(entry.hours * 3600)),
                        "facility": facility_labels.get(pool),
                        "activity_id": entry.activity_id,
                        # The setup sheet (the plan-display design
                        # session): exactly how to configure the
                        # install — the selected blueprint's live
                        # location path, and the input/output
                        # expectation (the tile's pool's claimed home
                        # container, per facility — issue #244; copying
                        # consumes only the BPO, so its input reads —).
                        "setup": {
                            "bp_path": (
                                bp_paths.get(entry.type_id) if bp_paths else None
                            ),
                            "in_path": (
                                None
                                if entry.activity_id == 5
                                else _tile_home(pool)
                            ),
                            "out_path": _tile_home(pool),
                        },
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
    # the shared queue's per-destination split).
    copy_rows = [
        {
            "name": provision.name or f"#{provision.type_id}",
            "destination": None,
            "verdict": provision.verdict,
            "copy_runs": provision.copy_runs,
            "direct_runs": provision.direct_runs,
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
        "window_hours": schedule.window_hours,
        "window_label": window_label(schedule.window_hours),
        "end_hours": end,
        "end_label": f"{end / 24:.1f} d",
        "work_hours": work_hours,
        "work_label": format_duration(int(work_hours * 3600)),
        "dead_hours": dead_hours,
        "dead_label": format_duration(int(dead_hours * 3600)),
        "progress_label": (
            f"{day_label(now)} of {end / 24:.1f} d"
            f" · {int(now / end * 100) if end > 0 else 0}%"
        ),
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
