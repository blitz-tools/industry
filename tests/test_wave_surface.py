"""M9 9c slice 2 tests: the wave surfaces. The plan detail's wave bar
renders the scheduler's real decomposition (phase segments with hatched
dead zones, the line coinciding with the current fill edge), the wave
line driven by the #325 observation read (the delivered-fact gate, the
observed job windows, the wait states — never the wall clock), wave
paging goes real (the pager pages the
scheduler's waves, the observation's open wave the default,
re-derivations
renumber honestly), the per-character install lists render (the paged
wave's tiles plus the next-up queue), the early-start states derive
from materialized readiness and correlation (never a persisted
control), the 6h window is a persisted plan parameter (planner state
riding the export, migration 0026), and the calculated page carries the
same sections (the 9b precedent — it stays projection, day 0)."""

import json
import math
import re
from dataclasses import replace
from datetime import datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
import respx
from sqlalchemy import select

from app.models import AssetName, BuildPlan, BuildPlanAssignment, BuildPlanNode
from app.plans import parse_window_hours
from app.scheduler import (
    InstallEntry,
    PhaseSpan,
    SchedJob,
    Wave,
    WaveSchedule,
    bump_schedule_generation,
    invalidate_plan_schedule,
    schedule_chain,
    schedule_plan,
    schedule_waves,
)
from app.templates import format_duration
from app.wave_views import (
    WINDOW_CHOICES,
    WaveObservation,
    WaveObserved,
    credit_wave_jobs,
    current_wave_index,
    frontier_consumed_runs,
    parse_wave_page,
    wave_observation,
    wave_surface_view,
)
from tests.conftest import token_response
from tests.test_planner_chain import (  # noqa: F401  (fixture)
    CARBIDE,
    FUEL,
    TYPHOON,
    chain_db,
)
from tests.test_planner_plan import (  # noqa: F401  (fixture)
    MAIN,
    planner_db,
)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
MATE = 5678
# A character the roster never held — the not-in-roster display edge.
GHOST = 4242

CEILINGS_MAIN = {MAIN: {"manufacturing": 1, "research": 1, "reaction": 1}}


def _job(
    character_id: int,
    type_id: int,
    phase: int,
    runs: int,
    hours: float,
    *,
    activity_id: int = 1,
    name: str | None = "Widget",
    job_lock: int | None = None,
) -> SchedJob:
    return SchedJob(
        character_id=character_id,
        type_id=type_id,
        phase=phase,
        activity_id=activity_id,
        runs=runs,
        hours=hours,
        name=name,
        job_lock=job_lock,
    )


def _characters(*ids: int) -> list[dict]:
    names = {MAIN: "Test Pilot", MATE: "Corp Mate", GHOST: "Ghost"}
    return [{"character_id": cid, "name": names.get(cid, f"#{cid}")} for cid in ids]


async def _view(db, schedule, **overrides):  # noqa: ANN001
    """wave_surface_view with the calculated-page defaults (day 0, the
    current wave, no node state) — the pure-builder test harness."""
    params = dict(
        schedule=schedule,
        characters=_characters(MAIN, MATE),
        node_views={},
        phase_names={},
        facility_labels={},
        now_hours=0.0,
        wave_page=None,
        pager_base="/plans/9",
    )
    params.update(overrides)
    return await wave_surface_view(db, **params)


async def test_the_bar_whispers_early_start(chain_db):  # noqa: F811
    """The early-start glyph (the live run's bar ask, 2026-12-18): a
    future wave whose node's inputs are materialized-ready carries the
    triangle above its phase segment — the same eligibility the tile
    reads as "Eligible for early start" — with the jobs in the hover.
    A node NOT ready, or a wave already current, carries nothing."""
    schedule = schedule_waves(
        [
            _job(MAIN, 10, 1, 1, 4.0, name="Fuel"),
            _job(MAIN, 11, 2, 1, 4.0, name="Hull"),
        ],
        ceilings={MAIN: {"manufacturing": 1, "reaction": 1}},
        window_hours=4,
    )
    view = await _view(
        chain_db,
        schedule,
        node_views={
            (11, 2): {"state": "ready", "gating": None, "deliver_in": None},
            (10, 1): {"state": "missing", "gating": None, "deliver_in": None},
        },
    )
    eligible = [
        seg for seg in view["bar"]["segments"] if seg.get("early_title")
    ]
    # Exactly the phase-2 segment: its future wave's node is ready;
    # phase 1's node is missing (and its wave is current anyway).
    assert len(eligible) == 1
    assert "Hull ×1" in eligible[0]["early_title"]
    assert "Early start possible" in eligible[0]["early_title"]
    # The realized read never whispers — the build is done.
    done = await _view(
        chain_db,
        schedule,
        realized=True,
        node_views={
            (11, 2): {"state": "ready", "gating": None, "deliver_in": None},
        },
    )
    assert not [
        seg for seg in done["bar"]["segments"] if seg.get("early_title")
    ]


# --- The wave bar -----------------------------------------------------------------------


async def test_bar_segments_dead_zones_and_shares(chain_db):  # noqa: F811
    """The bar decomposes the schedule into phase segments with hatched
    dead zones between them (a phase ending mid-window waits for the
    next grid point), widths the segments' shares of the chain end, and
    the titles carry the phase facts: name, day span, jobs, waves."""
    # Phase 1: two 4h jobs on one budget-1 slot → W1 @0, W2 @6 (the
    # slot frees at 4 but installs wait for the grid), ends 10h.
    # Phase 2: one 2h job, snapped to the 12h grid → dead 10→12.
    schedule = schedule_waves(
        [
            _job(MAIN, 10, 1, 1, 4.0, name="Fuel"),
            _job(MAIN, 10, 1, 1, 4.0, name="Fuel"),
            _job(MAIN, 20, 2, 1, 2.0, name="Hull"),
        ],
        ceilings=CEILINGS_MAIN,
    )
    assert schedule.end_hours == pytest.approx(14.0)

    view = await _view(chain_db, schedule, phase_names={1: "Fuel blocks", 2: "Hulls"})

    segments = view["bar"]["segments"]
    assert [seg["kind"] for seg in segments] == ["ahead", "dead", "ahead"]
    assert [seg["width"] for seg in segments] == pytest.approx(
        [10 / 14 * 100, 2 / 14 * 100, 2 / 14 * 100]
    )
    assert "Fuel blocks" in segments[0]["title"]
    assert "2 jobs" in segments[0]["title"] and "W1–W2" in segments[0]["title"]
    assert "Dead" in segments[1]["title"] and "0.1 d" in segments[1]["title"]
    assert "Hulls" in segments[2]["title"]
    # The tick row mirrors the segments (dead zones read blank); no
    # terminal 100% — the owner's review call: it crowded the last
    # phase label.
    ticks = view["bar"]["ticks"]
    assert [tick["label"] for tick in ticks] == ["P1", "", "P2"]
    assert set(ticks[0]) == {"width", "label"}


async def test_now_line_coincides_with_the_fill_edge(chain_db):  # noqa: F811
    """The design invariant: the current segment's fill edge and the
    now-line are the same point — both derive from one now value
    against one timeline, so they coincide by construction."""
    schedule = schedule_waves(
        [
            _job(MAIN, 10, 1, 1, 4.0),
            _job(MAIN, 10, 1, 1, 4.0),
            _job(MAIN, 20, 2, 1, 2.0),
        ],
        ceilings=CEILINGS_MAIN,
    )
    now = 13.0  # inside phase 2 (12–14h)
    view = await _view(chain_db, schedule, now_hours=now)

    bar = view["bar"]
    current = next(seg for seg in bar["segments"] if seg["kind"] == "current")
    assert current["fill"] == pytest.approx(50.0)  # (13−12) / (14−12)
    # The fill edge: whole widths up to the current segment, its fill
    # inside it, nothing after — the now-line sits exactly there.
    edge = 0.0
    for seg in bar["segments"]:
        if seg["kind"] == "current":
            edge += seg["width"] * seg["fill"] / 100.0
            break
        edge += seg["width"]
    assert bar["now"]["left"] == pytest.approx(now / schedule.end_hours * 100)
    assert bar["now"]["left"] == pytest.approx(edge, rel=1e-3)
    # The caption reads the day alone — the "now" prefix dropped at
    # the owner's review (it collided with the sidebar at the left
    # edge; the yellow line says "now" already).
    assert bar["now"]["caption"] == f"day {now / 24:.1f}"
    # The progress title reads the same clock.
    assert f"day {now / 24:.1f}" in view["progress_label"]
    assert f"{int(now / schedule.end_hours * 100)}%" in view["progress_label"]


async def test_now_line_in_a_dead_zone_renders_without_a_current_segment(
    chain_db,  # noqa: F811
):
    """Now can land between phases (everything delivered, the next
    installs at the next boundary): the now-line sits inside the dead
    segment and no segment claims to be current."""
    schedule = schedule_waves(
        [
            _job(MAIN, 10, 1, 1, 4.0),
            _job(MAIN, 20, 2, 1, 2.0),
        ],
        ceilings=CEILINGS_MAIN,
    )
    # Phase 1 ends at 4h; phase 2 snaps to 6h. now = 5h is dead time.
    view = await _view(chain_db, schedule, now_hours=5.0)

    assert all(seg["kind"] != "current" for seg in view["bar"]["segments"])
    assert view["bar"]["now"]["left"] == pytest.approx(5 / 8 * 100)


async def test_done_segments_render_solid(chain_db):  # noqa: F811
    """A phase fully before now renders done (no fill child); a now
    at the chain end (a complete plan) renders everything done."""
    schedule = schedule_waves(
        [
            _job(MAIN, 10, 1, 1, 4.0),
            _job(MAIN, 20, 2, 1, 2.0),
        ],
        ceilings=CEILINGS_MAIN,
    )  # phase 1 [0, 4], dead 4→6, phase 2 [6, 8]
    view = await _view(chain_db, schedule, now_hours=8.0)
    assert [seg["kind"] for seg in view["bar"]["segments"]] == ["done", "dead", "done"]
    # A fresh plan (now == start) reads ahead, not current — the
    # mockup's day-0 view.
    view = await _view(chain_db, schedule, now_hours=0.0)
    assert [seg["kind"] for seg in view["bar"]["segments"]] == ["ahead", "dead", "ahead"]


async def test_realized_bar_reads_delivered_across_the_track(chain_db):  # noqa: F811
    """#387 slice 2: from sales onward the whole track reads as
    delivered — every phase segment done (the green tone rides the
    container class), the dead zone keeping its kind for the CSS to
    green, the now-line parked at the chain end with no wait states,
    and the tracking-era install surfaces (the pager, cards,
    unscheduled, copy rows — the Wave installs tab's content) gone
    with their tab."""
    schedule = schedule_waves(
        [
            _job(MAIN, 10, 1, 1, 4.0),
            _job(MAIN, 10, 1, 1, 4.0),
            _job(MAIN, 20, 2, 1, 2.0),
        ],
        ceilings=CEILINGS_MAIN,
    )  # phase 1 [0, 10], dead 10→12, phase 2 [12, 14]
    # now sits mid-work — the realized read parks at the end anyway.
    view = await _view(chain_db, schedule, now_hours=3.0, realized=True)

    bar = view["bar"]
    assert bar["realized"] is True
    kinds = [seg["kind"] for seg in bar["segments"]]
    assert kinds == ["done", "dead", "done"]
    assert all(seg["fill"] is None for seg in bar["segments"])
    # The line parks at the chain end, the caption the end day.
    assert bar["now"]["left"] == pytest.approx(100.0)
    assert bar["now"]["caption"] == f"day {schedule.end_hours / 24:.1f}"
    # No wait states — the tracking-era vocabulary never renders.
    assert "state" not in bar["now"]
    assert "wait_title" not in bar["now"]
    assert view["progress_label"] == f"delivered · {schedule.end_hours / 24:.1f} d"
    # The install surfaces are gone with their tab.
    assert view["pager"] is None
    assert view["cards"] == []
    assert view["unscheduled"] == []
    assert view["copy_rows"] == []
    assert view["unassigned"] == []
    # The wall-tile keys the summary row reads still carry.
    assert view["work_label"] and view["end_label"]


async def test_realized_bar_ignores_a_waiting_observation(chain_db):  # noqa: F811
    """A waiting observation (observed work done, the next wave never
    installed — the #325 dead-time read) never renders for a realized
    plan: the build is DONE, the muted waiting line and its caption
    are tracking-era."""
    from app.db import utc_now

    schedule = schedule_waves(
        [
            _job(MAIN, 10, 1, 1, 4.0),
            _job(MAIN, 20, 2, 1, 2.0),
        ],
        ceilings=CEILINGS_MAIN,
    )
    observation = WaveObservation(
        landed=frozenset({1}),
        open_index=2,
        line_hours=4.0,
        state="waiting",
        waiting_since=utc_now(),
        waves={},
    )
    view = await _view(
        chain_db, schedule, now_hours=4.0, observation=observation, realized=True
    )
    bar = view["bar"]
    assert bar["realized"] is True
    assert "state" not in bar["now"]
    assert "waiting" not in bar["now"]["caption"]
    assert bar["now"]["left"] == pytest.approx(100.0)
    # The tracking read (the same observation, not realized) keeps the
    # wait state — the contrast pin.
    view = await _view(
        chain_db, schedule, now_hours=4.0, observation=observation
    )
    assert view["bar"]["now"]["state"] == "waiting"


# --- Current wave and the pager ---------------------------------------------------------


def test_current_wave_derivation():
    """The current wave is the last wave installed at or before now —
    the pager's default and the bar's clock. Before the first install
    it reads wave 1; past the end, the last wave."""
    schedule = SimpleNamespace(
        waves=[
            SimpleNamespace(index=1, install_hours=0.0),
            SimpleNamespace(index=2, install_hours=6.0),
            SimpleNamespace(index=3, install_hours=12.0),
        ]
    )
    assert current_wave_index(schedule, 0.0) == 1
    assert current_wave_index(schedule, 5.9) == 1
    assert current_wave_index(schedule, 6.0) == 2
    assert current_wave_index(schedule, 13.0) == 3
    assert current_wave_index(schedule, 99.0) == 3
    assert current_wave_index(SimpleNamespace(waves=[]), 5.0) == 0


def test_parse_wave_page():
    """The pager's view param: a positive int pages; garbage, zero, and
    negatives fall back to the current wave (the default)."""

    class Params:
        def __init__(self, value):
            self.value = value

        def get(self, key, default=""):
            return self.value if key == "wave" else default

    assert parse_wave_page(Params("3")) == 3
    assert parse_wave_page(Params("")) is None
    assert parse_wave_page(Params("bogus")) is None
    assert parse_wave_page(Params("0")) is None
    assert parse_wave_page(Params("-2")) is None


# --- #325: the observation-gated wave line -------------------------------------------


def _obs_entry(type_id, phase, runs, *, activity_id=1):
    """A schedulable entry as the crediting read sees it."""
    return SimpleNamespace(
        character_id=MAIN,
        type_id=type_id,
        phase=phase,
        activity_id=activity_id,
        runs=runs,
    )


def _obs_wave(index, install, end, jobs=()):
    """One wave as the observation read sees it."""
    return SimpleNamespace(
        index=index, install_hours=install, end_hours=end, jobs=list(jobs)
    )


def _obs_job(runs, status, start, *, end=None, completed=None):
    """A claimed industry job as the observation read sees it."""
    return SimpleNamespace(
        runs=runs,
        status=status,
        start_date=start,
        end_date=end,
        completed_date=completed,
    )


def test_credit_wave_jobs_counts_straddles_and_overinstalls():
    """The #325 crediting: claimed jobs credit to waves by cumulative
    per-node runs — the landed_waves bookkeeping — with statuses
    counted, completed_date the preferred actual end, copy entries
    outside the claimable denominator, a straddling job counted once
    in its begin wave, and an over-install riding the key's last
    wave."""
    start = datetime(2026, 12, 14, 12, 0)
    schedule = SimpleNamespace(
        waves=[
            # W1 carries a copy rider — never claimable, so it stays
            # outside the denominator.
            _obs_wave(
                1,
                0.0,
                4.0,
                [_obs_entry(101, 1, 2), _obs_entry(303, 1, 10, activity_id=5)],
            ),
            _obs_wave(2, 6.0, 10.0, [_obs_entry(101, 1, 2)]),
            _obs_wave(3, 12.0, 13.0, [_obs_entry(202, 2, 4)]),
        ]
    )
    jobs = {
        (101, 1): [
            _obs_job(
                2,
                "delivered",
                start,
                completed=start + timedelta(hours=2),
            ),
            _obs_job(
                2,
                "active",
                start + timedelta(hours=6),
                end=start + timedelta(hours=7),
            ),
        ],
        (202, 2): [
            _obs_job(
                4,
                "ready",
                start + timedelta(hours=12),
                end=start + timedelta(hours=13),
            ),
        ],
    }
    credited = credit_wave_jobs(schedule, jobs)
    assert credited[1].entries == 1  # the copy rider reads outside
    assert credited[1].credited == 1
    assert credited[1].delivered == 1
    assert credited[1].running == 0
    # completed_date wins over end_date (None here) for the actual end.
    assert credited[1].last_end == start + timedelta(hours=2)
    assert credited[2].running == 1
    assert credited[2].last_end == start + timedelta(hours=7)
    assert credited[3].ready == 1
    assert credited[3].first_start == start + timedelta(hours=12)

    # A straddling job (4 runs across W1+W2's 101 obligation) counts
    # once, in its begin wave.
    straddle = _obs_job(
        4, "active", start, end=start + timedelta(hours=3)
    )
    credited = credit_wave_jobs(schedule, {(101, 1): [straddle]})
    assert credited[1].credited == 1
    assert credited[2].credited == 0

    # A claimed run past the model's expectation (an off-app
    # over-install) rides the key's last wave; a claim with no
    # scheduled entry credits nothing.
    over = [
        _obs_job(10, "active", start, end=start + timedelta(hours=3)),
        _obs_job(5, "active", start, end=start + timedelta(hours=3)),
    ]
    credited = credit_wave_jobs(schedule, {(101, 1): over, (999, 1): over})
    assert credited[1].credited == 1
    assert credited[2].credited == 1
    assert all(row.credited == 0 for index, row in credited.items() if index == 3)


def test_frontier_consumed_runs_covers_the_installed_waves():
    """The installed-wave floor (#559): the cumulative model runs
    through the FRONTIER wave — the highest wave the credited jobs
    reach — per node key, copy entries excluded, everything past the
    frontier left alone, and nothing at all without credited work
    (observation-anchored, never the model's clock)."""
    start = datetime(2026, 12, 28, 12, 0)
    schedule = SimpleNamespace(
        waves=[
            # W1: a copy rider (never counts) beside two build entries.
            _obs_wave(
                1,
                0.0,
                4.0,
                [
                    _obs_entry(101, 1, 5),
                    _obs_entry(101, 1, 5),
                    _obs_entry(303, 1, 10, activity_id=5),
                ],
            ),
            _obs_wave(2, 6.0, 10.0, [_obs_entry(101, 1, 2)]),
            _obs_wave(3, 12.0, 13.0, [_obs_entry(202, 2, 4)]),
        ]
    )

    # No credited jobs anywhere: no floor, whatever the model clocks.
    assert frontier_consumed_runs(schedule, {}) == {}

    # The plan-17 shape: claimed jobs under-cover W1 (9 of 12 runs on
    # the key) yet the wave installed — the floor carries the key's
    # FULL obligation through the frontier, and W3's key (a later
    # wave, no credited work) reads nothing.
    floor = frontier_consumed_runs(
        schedule,
        {
            (101, 1): [
                _obs_job(
                    5,
                    "delivered",
                    start,
                    completed=start + timedelta(hours=2),
                ),
                _obs_job(
                    4,
                    "delivered",
                    start + timedelta(minutes=1),
                    completed=start + timedelta(hours=3),
                ),
            ]
        },
    )
    assert floor == {(101, 1): 10}  # W1's two build entries; the copy stays out

    # A credited job in W3 makes the frontier 3: everything through it
    # — W1's and W2's obligations on 101, W3's on 202 — reads consumed.
    floor = frontier_consumed_runs(
        schedule,
        {
            (101, 1): [
                _obs_job(
                    5,
                    "delivered",
                    start,
                    completed=start + timedelta(hours=2),
                )
            ],
            (202, 2): [
                _obs_job(
                    4,
                    "active",
                    start + timedelta(hours=12),
                    end=start + timedelta(hours=13),
                )
            ],
        },
    )
    assert floor == {(101, 1): 12, (202, 2): 4}

    # Nothing waves: nothing floors.
    assert frontier_consumed_runs(SimpleNamespace(waves=[]), {}) == {}


def test_wave_observation_line_rides_the_open_wave():
    """The #325 line: it rides the open wave's observed windows
    (affine onto the modeled segment), holds at the modeled end once
    they close, sits at the install point when nothing is installed
    there, and lands at the end when every wave has landed — the
    crossing only ever the gate's, never the clock's."""
    now = datetime(2026, 12, 14, 12, 0)
    schedule = SimpleNamespace(
        waves=[
            _obs_wave(1, 0.0, 4.0, [_obs_entry(101, 1, 2)]),
            _obs_wave(2, 6.0, 10.0, [_obs_entry(202, 2, 2)]),
            _obs_wave(3, 12.0, 13.0, [_obs_entry(303, 3, 1)]),
        ]
    )
    jobs = {
        (101, 1): [
            _obs_job(
                2,
                "delivered",
                now - timedelta(hours=6),
                completed=now - timedelta(hours=5),
            )
        ],
        (202, 2): [
            _obs_job(
                2,
                "active",
                now - timedelta(hours=1),
                end=now + timedelta(hours=3),
            )
        ],
    }

    # W1 landed, W2 open with a running job: the line maps the
    # observed span [now-1h, now+3h] affinely onto [6, 10] — a
    # quarter through.
    obs = wave_observation(
        schedule, jobs_by_key=jobs, landed=frozenset({1}), now=now
    )
    assert obs.open_index == 2
    assert obs.state == "running"
    assert obs.line_hours == pytest.approx(7.0)

    # The observed windows closed: hold at the modeled end, anchored
    # on the actual completion.
    obs = wave_observation(
        schedule,
        jobs_by_key=jobs,
        landed=frozenset({1}),
        now=now + timedelta(hours=5),
    )
    assert obs.state == "waiting"
    assert obs.line_hours == 10.0
    assert obs.waiting_since == now + timedelta(hours=3)

    # Nothing installed in the open wave: the line sits at its
    # install point, waiting on the owner, anchored on the prior
    # wave's work end.
    obs = wave_observation(
        schedule,
        jobs_by_key={(101, 1): jobs[(101, 1)]},
        landed=frozenset({1}),
        now=now,
    )
    assert obs.open_index == 2
    assert obs.state == "waiting"
    assert obs.line_hours == 6.0
    assert obs.waiting_since == now - timedelta(hours=5)

    # The gate opens W3 (W2 landed): W3 uninstalled, the line at its
    # install point, the anchor still the latest observed end.
    obs = wave_observation(
        schedule, jobs_by_key=jobs, landed=frozenset({1, 2}), now=now
    )
    assert obs.open_index == 3
    assert obs.state == "waiting"
    assert obs.line_hours == 12.0
    assert obs.waiting_since == now + timedelta(hours=3)

    # Every wave landed: the line at the last wave's end, anchored on
    # the latest actual completion.
    obs = wave_observation(
        schedule, jobs_by_key=jobs, landed=frozenset({1, 2, 3}), now=now
    )
    assert obs.open_index == 0
    assert obs.line_hours == 13.0
    assert obs.state == "waiting"

    # No observation at all: an active plan's line waits at day 0 —
    # the clock never moves it.
    obs = wave_observation(schedule, jobs_by_key={}, landed=frozenset(), now=now)
    assert obs.open_index == 1
    assert obs.state == "waiting"
    assert obs.line_hours == 0.0
    assert obs.waiting_since is None


async def test_pager_defaults_to_the_open_wave(chain_db):  # noqa: F811
    """The observation's open wave (the first unlanded — settle
    decision 2) is the pager's default; the paged wave's credited
    progress rides the pager; the bar's now-line carries the wait
    state and its observed anchors. Earlier waves read past, later
    ones future — the gate, never the clock, moves the default."""
    schedule = schedule_waves(
        [
            _job(MAIN, 10, 1, 1, 4.0),
            _job(MAIN, 10, 1, 1, 4.0),
            _job(MAIN, 20, 2, 1, 2.0),
        ],
        ceilings=CEILINGS_MAIN,
    )  # W1 @0, W2 @6 (phase 1), W3 @12 (phase 2)
    waiting_since = datetime(2026, 12, 14, 9, 0)
    observation = WaveObservation(
        landed=frozenset({1, 2}),
        open_index=3,
        line_hours=12.0,
        state="waiting",
        waiting_since=waiting_since,
        waves={
            1: WaveObserved(1, 1, 1, 1, 0, 0, None, None),
            2: WaveObserved(2, 1, 1, 1, 0, 0, None, None),
            3: WaveObserved(3, 1, 0, 0, 0, 0, None, None),
        },
    )
    view = await _view(
        chain_db, schedule, now_hours=12.0, observation=observation
    )
    assert view["pager"]["index"] == 3
    assert view["pager"]["current"] == 3
    assert view["pager"]["meta"] == "current"
    # The current-wave chip reads pressed on the open wave itself.
    assert view["pager"]["current_chip"] == {
        "href": "/plans/9?wave=3",
        "is_current": True,
    }
    # W3 is open with nothing installed: the counts read honestly.
    assert view["pager"]["observed"] == {
        "expected": 1,
        "credited": 0,
        "delivered": 0,
        "running": 0,
        "ready": 0,
    }
    assert view["bar"]["now"]["state"] == "waiting"
    assert view["bar"]["now"]["waiting_since"] == waiting_since
    # The surfaces' composed reads: the state line, the counts, the
    # caption's wait, and the hover's anchor.
    assert view["pager"]["state_line"] == "open — installs now, waiting on you"
    assert view["pager"]["progress_label"] == "0 of 1 delivered · 1 not installed"
    assert view["bar"]["now"]["caption"].startswith("day 0.5 · waiting ")
    assert (
        view["bar"]["now"]["wait_title"]
        == "waiting since 09:00 — the last actual completion observed"
    )
    # A landed wave pages as past; an open-ward page as current.
    view = await _view(
        chain_db,
        schedule,
        now_hours=12.0,
        wave_page=2,
        observation=observation,
    )
    assert view["pager"]["meta"] == "past"
    assert view["pager"]["current_chip"] == {
        "href": "/plans/9?wave=3",
        "is_current": False,
    }
    assert view["pager"]["observed"]["delivered"] == 1
    assert view["pager"]["state_line"] == "landed — deliveries confirmed"
    assert view["pager"]["progress_label"] == "1 of 1 delivered"

    # All landed: the pager defaults to the last wave.
    observation = replace(
        observation, landed=frozenset({1, 2, 3}), open_index=0, line_hours=13.0
    )
    view = await _view(
        chain_db, schedule, now_hours=13.0, observation=observation
    )
    assert view["pager"]["index"] == 3
    assert view["pager"]["meta"] == "current"
    assert view["pager"]["state_line"] == "landed — deliveries confirmed"

    # A gated page names the wave it waits on; in-flight and
    # ready-pickup reads compose from the credited counts.
    observation = replace(
        observation,
        landed=frozenset({1}),
        open_index=2,
        line_hours=8.0,
        state="running",
        waiting_since=None,
        waves={
            1: WaveObserved(1, 1, 1, 1, 0, 0, None, None),
            2: WaveObserved(2, 2, 2, 1, 1, 0, None, None),
            3: WaveObserved(3, 1, 1, 0, 0, 1, None, None),
        },
    )
    view = await _view(chain_db, schedule, now_hours=8.0, observation=observation)
    assert view["pager"]["state_line"] == "in flight — 1 job running"
    assert view["pager"]["progress_label"] == "1 of 2 delivered · 1 running"
    view = await _view(
        chain_db, schedule, now_hours=8.0, wave_page=3, observation=observation
    )
    assert view["pager"]["state_line"] == "gated — waiting on wave 2"
    # Ready pickups read as the actionable wait; the projection keeps
    # the 9c vocabulary when no observation rides the view.
    observation = replace(
        observation,
        waves={
            1: WaveObserved(1, 1, 1, 1, 0, 0, None, None),
            2: WaveObserved(2, 2, 2, 1, 0, 1, None, None),
            3: WaveObserved(3, 1, 1, 0, 0, 1, None, None),
        },
    )
    view = await _view(chain_db, schedule, now_hours=8.0, observation=observation)
    assert view["pager"]["state_line"] == "work done — 1 ready, deliver in-game"
    view = await _view(chain_db, schedule, now_hours=7.0)
    assert view["pager"]["state_line"] == "current — installs now"
    assert view["pager"]["progress_label"] is None
    assert "waiting" not in view["bar"]["now"]["caption"]


async def test_pager_defaults_to_current_and_clamps(chain_db):  # noqa: F811
    """The pager pages the scheduler's waves: absent or out-of-range
    pages fall back to the CURRENT wave (the settled default — after a
    re-derivation renumbers, a stale page lands on the current wave,
    never a 404); a valid page shows that wave, past or future. The
    links ride the given base URL."""
    schedule = schedule_waves(
        [
            _job(MAIN, 10, 1, 1, 4.0),
            _job(MAIN, 10, 1, 1, 4.0),
            _job(MAIN, 20, 2, 1, 2.0),
        ],
        ceilings=CEILINGS_MAIN,
    )  # W1 @0, W2 @6 (phase 1), W3 @12 (phase 2)

    view = await _view(chain_db, schedule, now_hours=7.0)
    assert view["pager"]["index"] == 2  # current
    assert view["pager"]["count"] == 3
    assert view["pager"]["current"] == 2
    assert view["pager"]["meta"] == "current"
    assert view["pager"]["prev"]["href"] == "/plans/9?wave=1"
    assert view["pager"]["next"]["href"] == "/plans/9?wave=3"
    assert view["pager"]["current_chip"] == {
        "href": "/plans/9?wave=2",
        "is_current": True,
    }

    # Out of range falls back to the current wave, never errors.
    view = await _view(chain_db, schedule, now_hours=7.0, wave_page=99)
    assert view["pager"]["index"] == 2

    view = await _view(chain_db, schedule, now_hours=7.0, wave_page=1)
    assert view["pager"]["index"] == 1
    assert view["pager"]["meta"] == "past"
    assert view["pager"]["prev"] is None
    # Paged away from the current wave, the chip is the jump back.
    assert view["pager"]["current_chip"] == {
        "href": "/plans/9?wave=2",
        "is_current": False,
    }

    view = await _view(chain_db, schedule, now_hours=7.0, wave_page=3)
    assert view["pager"]["index"] == 3
    assert view["pager"]["meta"] == "future"
    assert view["pager"]["next"] is None

    # The base URL's existing query rides every pager link.
    view = await _view(
        chain_db, schedule, now_hours=7.0, pager_base="/plans/9?all=1"
    )
    assert view["pager"]["prev"]["href"] == "/plans/9?all=1&wave=1"
    assert view["pager"]["current_chip"]["href"] == "/plans/9?all=1&wave=2"


# --- The per-character install cards ----------------------------------------------------


async def test_install_cards_tiles_and_queue(chain_db):  # noqa: F811
    """The paged wave renders one card per scheduled character: the
    wave's job tiles grouped by slot pool, and the next-up queue from
    the install list (next, then, and a count for anything deeper)."""
    # MAIN: budget 1 → four serial 4h jobs (W1–W4). MATE: one short
    # job riding W1.
    schedule = schedule_waves(
        [
            _job(MAIN, 10, 1, 3, 4.0, name="Fuel Block"),
            _job(MAIN, 10, 1, 3, 4.0, name="Fuel Block"),
            _job(MAIN, 10, 1, 3, 4.0, name="Fuel Block"),
            _job(MAIN, 10, 1, 3, 4.0, name="Fuel Block"),
            _job(MATE, 30, 1, 2, 1.0, name="Generator"),
        ],
        ceilings={
            MAIN: {"manufacturing": 1, "research": 1, "reaction": 1},
            MATE: {"manufacturing": 10, "research": 10, "reaction": 10},
        },
    )
    assert [wave.index for wave in schedule.waves] == [1, 2, 3, 4]

    view = await _view(
        chain_db, schedule, facility_labels={"manufacturing": "Test Azbel"}
    )

    cards = {card["name"]: card for card in view["cards"]}
    assert set(cards) == {"Test Pilot", "Corp Mate"}

    pilot = cards["Test Pilot"]
    # One pool group (manufacturing), one tile in wave 1.
    assert len(pilot["groups"]) == 1
    assert pilot["groups"][0]["label"] == "Manufacturing slots"
    tiles = pilot["groups"][0]["tiles"]
    assert len(tiles) == 1
    tile = tiles[0]
    assert tile["name"] == "Fuel Block"
    assert tile["runs"] == 3
    assert tile["duration"] == format_duration(int(4.0 * 3600))
    assert tile["facility"] == "Test Azbel"
    # The queue tail: the install list's next two entries plus a count.
    assert [q["label"] for q in pilot["queue"]] == ["next up", "then", "+1 more"]
    assert "Fuel Block" in pilot["queue"][0]["text"]
    assert "W2" in pilot["queue"][0]["text"]

    mate = cards["Corp Mate"]
    assert len(mate["groups"][0]["tiles"]) == 1
    assert mate["groups"][0]["tiles"][0]["name"] == "Generator"
    assert mate["queue"] == []

    # The live slot line reads the roster's budgets (the fixture's
    # Test Pilot holds no slot skills: 1 per pool, none in use).
    assert "1 manufacturing" in pilot["slots_line"]
    assert "0 in use" in pilot["slots_line"]


async def test_build_tiles_name_the_blueprint_kind(chain_db):  # noqa: F811
    """The BPC-vs-BPO legibility (the live run's plan-3 find,
    2026-12-18): a hybrid node's jobs split between a copied BPC and
    the original BPO — the tile's blueprint field names WHICH one the
    job runs against. The BPC-backed build carries no lock (a BPC is
    a consumed input) and links the copy wave that produced it; the
    direct build names the original and its location. The old field
    showed the BPO's location on both, so a hybrid node's two jobs
    read as the same ask — the wave-5 "17 runs" looked unbacked by any
    copy."""
    schedule = schedule_waves(
        [
            # The builds copy: one 3-run BPC off the original, riding
            # the copy track from hour 0. The lock domain is the
            # BLUEPRINT type (1010) — always distinct from the product
            # (10), the production shape: a BPC build's lock check
            # falls back to its PRODUCT type and must never collide
            # with the BPO's queue.
            SchedJob(
                character_id=MAIN,
                type_id=10,
                phase=2,
                activity_id=5,
                runs=3,
                hours=2.8,
                name="Copy — Widget (builds)",
                job_lock=1,
                lock_type_id=1010,
                job_runs=1,
                runs_per_copy=3,
            ),
            # The BPC-backed build: unlocked — the BPC is consumed.
            SchedJob(
                character_id=MAIN,
                type_id=10,
                phase=2,
                activity_id=1,
                runs=3,
                hours=0.2,
                name="Widget",
                bpc_runs=3,
            ),
            # The direct build: the original under the job-lock,
            # waiting out the copy queue's end.
            SchedJob(
                character_id=MAIN,
                type_id=10,
                phase=2,
                activity_id=1,
                runs=17,
                hours=0.7,
                name="Widget",
                job_lock=1,
                lock_type_id=1010,
            ),
        ],
        ceilings={MAIN: {"manufacturing": 2, "research": 1}},
    )
    # The copy installs at hour 0 (its own wave); both builds follow
    # its delivery at 2.8h.
    assert [wave.index for wave in schedule.waves] == [1, 2]
    assert schedule.waves[0].is_copy

    view = await _view(
        chain_db,
        schedule,
        wave_page=2,
        bp_paths={10: "Test Station · Div 4 (BPOs)"},
    )
    tiles = view["cards"][0]["groups"][0]["tiles"]
    by_runs = {tile["runs"]: tile for tile in tiles}
    assert sorted(by_runs) == [3, 17]

    # The BPC-backed build names its BPC and the copy wave behind it —
    # never the BPO's location (that path is not its blueprint).
    bpc = by_runs[3]
    assert bpc["setup"]["bp_kind"] == "bpc"
    assert bpc["setup"]["bpc_runs"] == 3
    assert bpc["setup"]["copy_wave"] == 1
    assert bpc["setup"]["copy_href"] == "/plans/9?wave=1"
    assert bpc["setup"]["bp_path"] is None

    # The direct build names the original it runs against (the station
    # hoists to the tile's facility line, the path keeps the tail).
    direct = by_runs[17]
    assert direct["setup"]["bp_kind"] == "bpo"
    assert direct["setup"]["bp_path"] == "Div 4 (BPOs)"
    assert direct["facility"] == "Test Station"
    assert direct["setup"]["bpc_runs"] is None
    assert direct["setup"]["copy_wave"] is None


async def test_early_start_states_derive_from_readiness(chain_db):  # noqa: F811
    """The settle decision: early start is DERIVED, never a control —
    a future wave's job whose node's inputs are materialized-ready
    reads eligible for early start; a node already running reads
    pre-started (the sync saw the install). Current-wave jobs read the
    plain install vocabulary, past waves the delivered one."""
    schedule = schedule_waves(
        [
            _job(MAIN, 10, 1, 1, 4.0, name="Fuel"),
            _job(MAIN, 20, 2, 1, 2.0, name="Hull"),
        ],
        ceilings=CEILINGS_MAIN,
    )  # W1 fuel @0, W2 hull @6
    node_views = {
        (10, 1): {"state": "ready", "gating": None, "deliver_in": None},
        (20, 2): {"state": "ready", "gating": None, "deliver_in": None},
    }

    # Wave 1 current at now=1: the plain ready state.
    view = await _view(chain_db, schedule, node_views=node_views, now_hours=1.0)
    tile = view["cards"][0]["groups"][0]["tiles"][0]
    assert tile["state_class"] == "ready"
    assert tile["status"] == "Ready to install"

    # Wave 2 is future: ready inputs read eligible for early start.
    view = await _view(
        chain_db, schedule, node_views=node_views, now_hours=1.0, wave_page=2
    )
    tile = view["cards"][0]["groups"][0]["tiles"][0]
    assert tile["state_class"] == "ready"
    assert "Eligible for early start" in tile["status"]

    # A running node in a future wave reads pre-started.
    node_views[(20, 2)]["state"] = "running"
    view = await _view(
        chain_db, schedule, node_views=node_views, now_hours=1.0, wave_page=2
    )
    tile = view["cards"][0]["groups"][0]["tiles"][0]
    assert tile["state_class"] == "running"
    assert "pre-started" in tile["status"]

    # A past wave reads installed, never early-start vocabulary.
    node_views[(20, 2)]["state"] = "ready"
    view = await _view(
        chain_db, schedule, node_views=node_views, now_hours=9.0, wave_page=1
    )
    tile = view["cards"][0]["groups"][0]["tiles"][0]
    assert tile["state_class"] == "done"


async def test_unscheduled_jobs_surface_with_reasons(chain_db):  # noqa: F811
    """Jobs the pure core could not place surface on the section with
    an honest reason (no slot pool for the activity, no free slot in
    the pool, or the character left the roster) — never silently
    dropped."""
    schedule = schedule_waves(
        [
            _job(MAIN, 10, 1, 1, 1.0),  # schedules (W1)
            _job(MAIN, 11, 1, 1, 1.0, activity_id=11),  # zero reaction budget
            _job(GHOST, 12, 1, 1, 1.0),  # never in the ceilings
            _job(MAIN, 13, 1, 1, 1.0, activity_id=42),  # no slot pool
        ],
        ceilings={MAIN: {"manufacturing": 1, "research": 1, "reaction": 0}},
    )
    assert len(schedule.unscheduled) == 3

    view = await _view(chain_db, schedule)
    assert len(view["unscheduled"]) == 3
    joined = " ".join(row["reason"] for row in view["unscheduled"])
    assert "reaction slot" in joined  # the budget-0 job
    assert "participant" in joined  # the ghost character
    assert "slot pool" in joined  # the unmapped activity


async def test_view_renders_nothing_without_waves(chain_db):  # noqa: F811
    """A schedule with nothing placed and nothing unschedulable (a
    pre-9b plan with no assignment rows) renders no surfaces — the
    honest empty state, never an empty bar."""
    empty = schedule_waves([], ceilings=CEILINGS_MAIN)
    assert await _view(chain_db, empty) is None

    # Unschedulable-only still surfaces (never silently dropped).
    only_unscheduled = schedule_waves(
        [_job(GHOST, 10, 1, 1, 1.0)], ceilings=CEILINGS_MAIN
    )
    view = await _view(chain_db, only_unscheduled)
    assert view is not None
    assert view["bar"] is None
    assert view["unscheduled"]


# --- The 6h window as a plan parameter --------------------------------------------------


async def test_schedule_chain_honors_the_window(chain_db):  # noqa: F811
    """The window is the scheduler's grid: 8h windows snap every
    install to the 8h grid (the proof-outs' 6h is the default, not a
    constant)."""
    from app.assignment import chain_assignment_nodes, suggest_allocation
    from app.planner import chain_plan
    from tests.test_planner_chain import _facilities

    plan = await chain_plan(
        chain_db,
        target_type_id=TYPHOON,
        units=10,
        facilities=await _facilities(chain_db),
    )
    nodes = await chain_assignment_nodes(chain_db, plan.chain)
    allocation = await suggest_allocation(chain_db, nodes=nodes, character_ids=[MAIN])
    result = await schedule_chain(
        chain_db, plan=plan, allocation=allocation, window_hours=8.0
    )
    assert result.window_hours == 8.0
    assert result.waves, "no waves placed"
    for wave in result.waves:
        assert wave.install_hours == pytest.approx(
            round(wave.install_hours / 8.0) * 8.0
        ), "install not on the 8h grid"


def test_window_choices():
    """The chip row's curated set: the continuous mode (0h) through the
    once-a-day 24h, the 6h proof-out default among them."""
    assert WINDOW_CHOICES == (0, 4, 6, 8, 12, 24)
    assert 6 in WINDOW_CHOICES


def test_parse_window_hours():
    """`win` accepts the continuous 0 and the 0–48 range; anything
    else falls back to the proof-outs' 6h (the server stays
    authoritative over link construction)."""

    class Params:
        def __init__(self, value):
            self.value = value

        def get(self, key, default=""):
            return self.value if key == "win" else default

    assert parse_window_hours(Params("0")) == 0
    assert parse_window_hours(Params("24")) == 24
    assert parse_window_hours(Params("48")) == 48
    assert parse_window_hours(Params("49")) == 6
    assert parse_window_hours(Params("")) == 6
    assert parse_window_hours(Params("bogus")) == 6


def test_zero_window_is_continuous():
    """The owner's short-build direction: a 0h window is the continuous
    mode — no login grid. Installs go in the moment slots free (each
    completion is the next install point), phases start exactly where
    the previous ended (no dead zones), and the wall time collapses to
    the work itself."""
    # Two serial 4h jobs on a budget-1 slot: back-to-back, ending 8h
    # (the 6h grid would read 10h — the second install waits for a
    # login that never needs to happen).
    schedule = schedule_waves(
        [_job(MAIN, 10, 1, 1, 4.0), _job(MAIN, 10, 1, 1, 4.0)],
        ceilings=CEILINGS_MAIN,
        window_hours=0.0,
    )
    assert [wave.install_hours for wave in schedule.waves] == [0.0, 4.0]
    assert schedule.end_hours == pytest.approx(8.0)

    # Three serial jobs: one wave per completion event.
    schedule = schedule_waves(
        [_job(MAIN, 10, 1, 1, 4.0) for _ in range(3)],
        ceilings=CEILINGS_MAIN,
        window_hours=0.0,
    )
    assert [wave.install_hours for wave in schedule.waves] == [0.0, 4.0, 8.0]
    assert schedule.end_hours == pytest.approx(12.0)

    # A second phase starts exactly at the first's end — no snap-up,
    # no dead zone, the bar renders pure phase segments.
    schedule = schedule_waves(
        [_job(MAIN, 10, 1, 1, 1.0), _job(MAIN, 20, 2, 1, 2.0)],
        ceilings=CEILINGS_MAIN,
        window_hours=0.0,
    )
    assert schedule.phases[0].end_hours == pytest.approx(1.0)
    assert schedule.phases[1].start_hours == pytest.approx(1.0)
    assert schedule.end_hours == pytest.approx(3.0)


# --- The calculated page's sections -----------------------------------------------------


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


@respx.mock
async def test_calculated_page_renders_wave_sections(client, chain_db):  # noqa: F811
    """The calculated page keeps the wave BAR as tuning feedback (the
    owner's call: the window chips ride it, and wall time / phase
    spans visibly respond to the deal), while the Wave installs
    section is the rendered plan's execution output — absent here."""
    await _login(client)
    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert response.status_code == 200
    text = response.text

    assert 'class="wave-track"' in text
    assert 'id="wave-installs"' not in text
    assert "Wave installs" not in text
    # Day 0: the now-line at the left edge.
    assert 'class="now-line"' in text
    # The legend's current swatch carries the partial fill (the
    # mockup's documented seg-fill reuse — current reads distinct from
    # ahead, never the same plain tint).
    assert 'swatch current"><span class="seg-fill"' in text
    # The overview tile carries the wall time (the 2026-12-16 brevity
    # pass: the label reads "Wall time", the work/dead split and the
    # target-job detail ride the tile hover) with the ISK-per-wall-hour
    # readout beside it.
    assert ">Wall time</p>" in text
    assert "work " in text and "+ dead" in text  # the hover detail
    assert "ISK per wall-hour" in text
    # The planning-journey position bar: position 2, the readout
    # naming the commit action.
    assert "workflow-bar" in text
    assert "2 of 3 — tune the deal and schedule, then Render plan" in text
    # The plan-setup summary line (the workflow-review call): build
    # locations, participants, sources, and market in one read, with
    # the entry one click away.
    assert "Plan setup —" in text
    assert "participant" in text
    assert "adjust on the planner entry" in text
    # The window chips render as planner state (URL-param mechanics,
    # the mode-control precedent) with the default selected — up to
    # the once-a-day 24h.
    assert 'data-win="4"' in text and 'data-win="12"' in text
    assert 'data-win="24"' in text
    assert 'win-chip selected" data-win="6"' in text


@respx.mock
async def test_window_rides_state_into_the_export(client, chain_db, db_session):  # noqa: F811
    """A non-default window serializes into the URL state and the
    export form, and the export persists it on the plan of record
    (migration 0026's column) — the plan's wave grid is a fact of the
    plan, not of the viewer."""
    await _login(client)
    response = await client.get(
        "/planner/plan", params={"target": 644, "qty": 10, "win": 8}
    )
    assert response.status_code == 200
    assert '<input type="hidden" name="win" value="8">' in response.text
    assert 'win-chip selected" data-win="8"' in response.text

    response = await client.post(
        "/plans",
        data={"target": 644, "qty": 10, "win": 8},
        follow_redirects=False,
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1])
    plan = await db_session.get(BuildPlan, plan_id)
    assert plan.window_hours == 8

    # The rendered plan's schedule computes at the pinned window.
    result = await schedule_plan(db_session, plan=plan)
    assert result.window_hours == 8.0
    for wave in result.waves:
        assert wave.install_hours == pytest.approx(
            round(wave.install_hours / 8.0) * 8.0
        ), "persisted window not applied"


@respx.mock
async def test_continuous_window_rides_and_persists(client, chain_db, db_session):  # noqa: F811
    """The continuous mode end-to-end: the chip reads selected, the
    export form carries win=0, the export PERSISTS 0 (the falsy-zero
    trap — `plan.window_hours or default` would read 6), and the
    rendered plan's schedule runs with no grid (phases back-to-back,
    no dead zones)."""
    await _login(client)
    response = await client.get(
        "/planner/plan", params={"target": 644, "qty": 10, "win": 0}
    )
    assert response.status_code == 200
    text = response.text
    assert 'win-chip selected" data-win="0"' in text
    assert '<input type="hidden" name="win" value="0">' in text
    # The bar title names the mode, never "0 h windows".
    assert "continuous" in text

    response = await client.post(
        "/plans",
        data={"target": 644, "qty": 10, "win": 0},
        follow_redirects=False,
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1])
    plan = await db_session.get(BuildPlan, plan_id)
    assert plan.window_hours == 0

    result = await schedule_plan(db_session, plan=plan)
    assert result.window_hours == 0.0
    # No grid: every phase starts where the previous ended.
    for earlier, later in zip(result.phases, result.phases[1:], strict=False):
        assert later.start_hours == pytest.approx(earlier.end_hours)
    assert all(wave.install_hours >= 0 for wave in result.waves)


@respx.mock
async def test_default_window_absent_from_state(client, chain_db, db_session):  # noqa: F811
    """Absence-means-default: the 6h proof-out window never serializes
    (links stay honest when the default changes), and the export
    persists 6."""
    await _login(client)
    response = await client.get("/planner/plan", params={"target": 644, "qty": 10})
    assert 'name="win"' not in response.text

    response = await client.post(
        "/plans", data={"target": 644, "qty": 10}, follow_redirects=False
    )
    assert response.status_code == 303
    plan_id = int(response.headers["location"].rsplit("/", 1)[1])
    plan = await db_session.get(BuildPlan, plan_id)
    assert plan.window_hours == 6


# --- The plan detail's surfaces ---------------------------------------------------------


async def _manual_plan(db, *, with_assignments=True) -> int:
    """A persisted plan with hand-pinned node facts and assignments —
    the schedule reads exactly (per-run times from the SDE mirror at
    the pinned facilities, MAIN's live 0.68 manufacturing multiplier,
    budget 1 per pool), so the waves are derivable by hand:

    - fuel: two 1-run jobs (1,200s × Azbel 0.80 × 0.68 ≈ 0.181h each)
      on the budget-1 slot → W1 @0, W2 @6; phase 1 ends 6.181h
    - carbide: two 2-run jobs (2 × 1,800s × Tatara 0.75 = 0.75h each)
      → phase 2 snaps to 12h → W3 @12, W4 @18; chain end 18.75h
    - a purchased node whose assignments must never wave
    """
    facilities = {
        "manufacturing": {
            "structure_type": "azbel",
            "structure_name": "Test Azbel",
            "te_rig": "none",
            "security_class": "low",
        },
        "reactions": {
            "structure_type": "tatara",
            "structure_name": "Test Tatara",
            "te_rig": "none",
            "security_class": "low",
        },
    }
    plan = BuildPlan(
        name="Wave surface fixture",
        target_type_id=TYPHOON,
        target_name="Typhoon",
        units=10,
        status="draft",
        corporation_id=98000001,
        participants_json=json.dumps(
            [
                {
                    "character_id": MAIN,
                    "name": "Test Pilot",
                    "multipliers": {"manufacturing": 1.0, "reactions": 1.0},
                    "holds_target_gate": True,
                    "missing_target_skills": [],
                    "nodes_gated": 0,
                    "gated_total_seconds": 0,
                }
            ]
        ),
        facilities_json=json.dumps(facilities),
        sources_json=None,
        source_query="",
        cycles_json="[]",
    )
    db.add(plan)
    await db.flush()

    def node(type_id, phase, activity_id, runs, jobs, name):
        row = BuildPlanNode(
            plan_id=plan.id,
            phase=phase,
            type_id=type_id,
            name=name,
            group_name=None,
            qty=runs,
            runs=runs,
            jobs=jobs,
            activity_id=activity_id,
            blueprint_type_id=type_id,
            blueprint_name=f"{name} Blueprint",
            products_per_run=1,
            max_production_limit=None,
            is_target=False,
            me=0,
            te=0,
            has_original=True,
            bpc_pool_runs=None,
            blueprint_owner_name=None,
            blueprint_location_name=None,
            job_seconds=0,
            total_seconds=0,
            install_json=json.dumps(
                {
                    "total": None,
                    "base_value": None,
                    "system_index": None,
                    "priced_types": 0,
                    "missing_types": 0,
                }
            ),
            holds_gate=True,
            skills_json="[]",
            materials_json="[]",
            sourcing="build",
            state="missing",
        )
        db.add(row)
        return row

    fuel = node(FUEL, 1, 1, 2, 2, "Test Fuel Block")
    carbide = node(CARBIDE, 2, 11, 4, 2, "Tungsten Carbide")
    purchased = node(999, 1, 1, 5, 1, "Purchased Thing")
    purchased.sourcing = "purchase"
    # The target: unassigned (nothing waves for it), but the detail's
    # market view walks the snapshot chain to it.
    target = node(TYPHOON, 3, 1, 1, 1, "Typhoon")
    target.is_target = True
    await db.flush()

    if with_assignments:

        def assignment(row, runs, sizes):
            db.add(
                BuildPlanAssignment(
                    plan_id=plan.id,
                    node_id=row.id,
                    character_id=MAIN,
                    jobs=len(sizes),
                    runs=runs,
                    run_sizes_json=json.dumps(sizes),
                )
            )

        assignment(fuel, 2, [1, 1])
        assignment(carbide, 4, [2, 2])
        assignment(purchased, 5, [5])
    await db.commit()
    return plan.id


def _wave_section(text: str) -> str:
    """The Wave installs tab panel's slice of the page — bounded at
    the next panel so the market and acquisition tables below (which
    name the same nodes) never leak into the assertions."""
    tail = text.split('id="wave-installs"', 1)[1]
    return tail.split('id="plan-tab-materials"', 1)[0]


@respx.mock
async def test_detail_renders_real_waves(client, chain_db):  # noqa: F811
    """The plan detail's wave bar renders the scheduler's real
    decomposition — segment widths from the phase spans, the dead zone
    between phases hatched, the pager's waves the scheduler's — and a
    purchased node's jobs never appear."""
    await _login(client)
    plan_id = await _manual_plan(chain_db)

    response = await client.get(f"/plans/{plan_id}")
    assert response.status_code == 200
    text = response.text

    assert 'class="wave-track"' in text
    assert 'id="wave-installs"' in text
    # The rendered plan is the workflow's final position — no bar.
    assert "workflow-bar" not in text
    # Phase 1 spans [0, 6.181] of the 18.75h chain ≈ 33.0%.
    assert re.search(r'class="wave-seg[^"]*" style="width: 3[23]\.\d+%', text)
    # The dead zone 6.181→12 hatches ≈ 31.0%.
    assert re.search(r'class="wave-seg dead" style="width: 3[01]\.\d+%', text)
    # Draft plan: day 0, the pager defaults to wave 1.
    assert re.search(r'class="wave-pager-label">Wave 1</span>', text)
    # The purchased node never waves.
    section = _wave_section(text)
    assert "Purchased Thing" not in section
    assert "Test Fuel Block" in section
    # The pinned assignment facts ride the section (the owner's review
    # call: the detail's Job allocation section dropped): the mode in
    # the meta, and the unassigned target node surfaced — it never
    # waves.
    assert "Pinned at export under the Throughput distribution" in section
    assert "1 node unassigned" in section
    assert "Typhoon" in section
    # The pinned window reads in the bar title.
    assert "6 h windows" in text
    # The overview tile carries the wall time (the schedule's chain
    # end, 18.75h ≈ 0.8 d; the 2026-12-16 brevity pass: the label
    # reads "Wall time", the work/dead split rides the tile hover)
    # with the ISK-per-wall-hour tile beside it (waiting: this
    # fixture pins no market).
    assert ">Wall time</p>" in text
    assert "work " in text and "+ dead" in text  # the hover detail
    assert "ISK per wall-hour" in text


@respx.mock
async def test_wave_bar_fragment_contract(client, chain_db, db_session):  # noqa: F811
    """The live bar fragment endpoint (owner direction 2026-12-16): the
    fetch-target rule (401 HTML on auth failure, 404 on an unknown
    plan — never a redirect the fetch would follow into the bar), and
    the fragment is ONLY the bar macro's markup — the same macro and
    view shape the page renders, so the in-place swap is
    byte-compatible. A DRAFT reads its static projection with no live
    chip; an ACTIVE plan carries the chip (the toggle) and the
    observation's wait read."""
    from app.db import utc_now

    plan_id = await _manual_plan(chain_db)

    # The auth gate: 401 HTML, never a redirect the fetch would follow.
    response = await client.get(f"/plans/{plan_id}/waves/bar")
    assert response.status_code == 401
    assert "Not authorized" in response.text

    await _login(client)
    # An unknown plan: 404 HTML.
    response = await client.get("/plans/99999/waves/bar")
    assert response.status_code == 404

    # A draft: the bar markup alone — the projection, no live chip, no
    # page chrome (the swap region's content, nothing else).
    response = await client.get(f"/plans/{plan_id}/waves/bar")
    assert response.status_code == 200
    assert 'class="wave-track"' in response.text
    assert 'class="chip-button wave-live"' not in response.text
    assert "<main" not in response.text
    assert "plan-tabs" not in response.text

    # An active plan: the chip mounts and the observation's wait read
    # rides the now-line (nothing installed — waiting on the owner).
    plan = await db_session.get(BuildPlan, plan_id)
    plan.status = "active"
    plan.activated_at = utc_now()
    await db_session.commit()
    response = await client.get(f"/plans/{plan_id}/waves/bar")
    assert response.status_code == 200
    assert 'class="chip-button wave-live"' in response.text
    assert "waiting" in response.text

    # A plan past the build (#387 slice 2): the same realized read the
    # page renders — the green track, the line parked, no live chip
    # (the fetch only runs while active, but a direct hit stays
    # coherent with the page's bar).
    plan = await db_session.get(BuildPlan, plan_id)
    plan.status = "sales"
    plan.completed_at = utc_now()
    await db_session.commit()
    response = await client.get(f"/plans/{plan_id}/waves/bar")
    assert response.status_code == 200
    assert 'class="wave-bar realized"' in response.text
    assert "Wave progress — delivered" in response.text
    assert 'class="chip-button wave-live"' not in response.text
    assert "waiting" not in response.text


@respx.mock
async def test_detail_mounts_the_live_bar_only_while_active(client, chain_db, db_session):  # noqa: F811
    """The detail's live wiring: the swap container with the plan id,
    the chip, and the script — mounted only while the plan is ACTIVE
    (drafts read their static projection, plans past the build read
    the realized track; the script's init no-ops without the chip)."""
    from app.db import utc_now

    await _login(client)
    plan_id = await _manual_plan(chain_db)

    # Draft: the container + script, no chip (nothing to poll).
    text = (await client.get(f"/plans/{plan_id}")).text
    assert f'id="wave-bar-live" data-plan="{plan_id}"' in text
    assert "wave-live.js" in text
    assert 'class="chip-button wave-live"' not in text

    # Active: the chip mounts in the bar's header.
    plan = await db_session.get(BuildPlan, plan_id)
    plan.status = "active"
    plan.activated_at = utc_now()
    await db_session.commit()
    text = (await client.get(f"/plans/{plan_id}")).text
    assert 'class="chip-button wave-live"' in text


@respx.mock
async def test_detail_install_cards_carry_the_output_expectation(
    client, chain_db, db_session  # noqa: F811
):
    """Issue #216 slice 3, reworked by the plan-display setup sheets: a
    plan holding a container claim renders the expectation on every
    install tile's setup block (the output field) — the synced
    container name at render (the item id is the association; when the
    asset row can't walk, the name still renders) — and a plan without
    a claim reads the field as —."""
    await _login(client)
    plan_id = await _manual_plan(chain_db)
    plan = await db_session.get(BuildPlan, plan_id)
    # A copy-facility pin rides the plan (the invention setup sheet's
    # structure resolution reads it — a dict, never attribute access;
    # the live plan-18 crash was exactly this shape).
    plan.copy_facility_json = json.dumps(
        {
            "structure_type": "azbel",
            "structure_name": "Test Azbel",
            "te_rig": "none",
            "security_class": "low",
        }
    )
    # The plan-wide claim (every facility kind agreeing — the legacy
    # #212 shape): the setup sheets read the single home.
    plan.owned_containers_json = json.dumps(
        {"manufacturing": 9200, "reactions": 9200}
    )
    db_session.add(
        AssetName(
            owner_type="corporation",
            owner_id=98000001,
            item_id=9200,
            name="__typhoon build",
        )
    )
    await db_session.commit()

    response = await client.get(f"/plans/{plan_id}")
    assert response.status_code == 200
    section = _wave_section(response.text)
    # The setup sheet renders on the tiles, the output field carrying
    # the claimed container (the per-card "output →" line's successor).
    assert 'class="slot-setup"' in section
    assert 'class="setup-label">output</span>__typhoon build' in section

    # The claim released: the output field reads —.
    plan.owned_containers_json = None
    await db_session.commit()
    response = await client.get(f"/plans/{plan_id}")
    assert response.status_code == 200
    # The claim released: no output expectation renders (this fixture's
    # nodes carry no live blueprint paths, so the setup block hides
    # entirely).
    assert 'class="setup-label">output' not in _wave_section(response.text)


@respx.mock
async def test_detail_line_waits_without_observation(client, chain_db, db_session):  # noqa: F811
    """#325: an active plan with no observed installs keeps the line
    at day 0 — the clock never moves it, the pager stays on wave 1
    (the open wave), and the fresh-plan day-0 read stays ahead (the
    line and the fill edge coincide at 0)."""
    from app.db import utc_now

    await _login(client)
    plan_id = await _manual_plan(chain_db)
    plan = await db_session.get(BuildPlan, plan_id)
    plan.status = "active"
    plan.activated_at = utc_now() - timedelta(hours=3)
    await db_session.commit()

    response = await client.get(f"/plans/{plan_id}")
    assert response.status_code == 200
    text = response.text

    # 3h of wall clock moved nothing: the line waits at day 0.
    assert re.search(r'class="now-line waiting" style="left: 0\.0%', text)
    assert "day 0.0 · waiting" in text
    assert re.search(r'class="wave-pager-label">Wave 1</span>', text)
    assert "open — installs now, waiting on you" in text
    assert 'class="wave-seg current"' not in text


@respx.mock
async def test_detail_line_rides_observed_windows(
    client, chain_db, db_session  # noqa: F811
):
    """The #325 line, live: wave 1 and 2's fuel deliveries landed (the
    delivered-fact gate opens wave 3), and a running carbide job —
    observed through the claims — carries the line through wave 3's
    modeled segment by its actual window: half through the job reads
    hour 12.375 of the 18.75h chain. The job installs under a
    non-participant so the live slot read keeps the schedule intact."""
    from app.db import utc_now
    from app.models import BuildPlanJob, BuildPlanNode, IndustryJob

    await _login(client)
    plan_id = await _manual_plan(chain_db)
    plan = await db_session.get(BuildPlan, plan_id)
    plan.status = "active"
    plan.activated_at = utc_now() - timedelta(hours=2)
    await db_session.commit()

    now = utc_now()
    fuel = (
        (
            await db_session.execute(
                select(BuildPlanNode).where(
                    BuildPlanNode.plan_id == plan_id,
                    BuildPlanNode.type_id == FUEL,
                )
            )
        )
        .scalars()
        .one()
    )
    carbide = (
        (
            await db_session.execute(
                select(BuildPlanNode).where(
                    BuildPlanNode.plan_id == plan_id,
                    BuildPlanNode.type_id == CARBIDE,
                )
            )
        )
        .scalars()
        .one()
    )
    # The gate's delivered facts: both fuel units in the pool (the
    # tick would derive this from the claims; the render reads the
    # materialized column — the fixture pins it directly).
    fuel.delivered_qty = 2
    await db_session.flush()

    def claim(node, job_id, **fields):
        chain_db.add(
            IndustryJob(
                owner_type="corporation",
                owner_id=98000001,
                job_id=job_id,
                installer_id=fields.pop("installer_id", MAIN),
                activity_id=fields.pop("activity_id"),
                blueprint_type_id=fields.pop("blueprint_type_id"),
                **fields,
            )
        )
        chain_db.add(
            BuildPlanJob(
                plan_id=plan_id,
                node_id=node.id,
                owner_type="corporation",
                owner_id=98000001,
                job_id=job_id,
            )
        )

    # Two delivered fuel jobs (no slot held) — wave 1 and 2 land.
    claim(
        fuel,
        990_001,
        activity_id=1,
        blueprint_type_id=FUEL,
        runs=1,
        successful_runs=1,
        status="delivered",
        start_date=now - timedelta(hours=2),
        end_date=None,
        completed_date=now - timedelta(minutes=115),
        station_id=None,
    )
    claim(
        fuel,
        990_002,
        activity_id=1,
        blueprint_type_id=FUEL,
        runs=1,
        successful_runs=1,
        status="delivered",
        start_date=now - timedelta(minutes=100),
        end_date=None,
        completed_date=now - timedelta(minutes=90),
        station_id=None,
    )
    # The open wave's running job: installed half an hour ago, ending
    # half an hour from now — half through wave 3's modeled span
    # [12, 12.75] reads hour 12.375 (66.0% of the 18.75h chain).
    claim(
        carbide,
        990_003,
        installer_id=MATE,
        activity_id=11,
        blueprint_type_id=CARBIDE,
        runs=2,
        successful_runs=None,
        status="active",
        start_date=now - timedelta(minutes=30),
        end_date=now + timedelta(minutes=30),
        completed_date=None,
        station_id=None,
    )
    await chain_db.commit()

    response = await client.get(f"/plans/{plan_id}")
    assert response.status_code == 200
    text = response.text

    assert re.search(r'class="now-line running" style="left: 66\.0%', text)
    assert re.search(r'class="wave-pager-label">Wave 3</span>', text)
    assert 'class="wave-seg current"' in text
    assert "day 0.5 of" in text
    # The pager reads the gate: wave 3 is open with its job running.
    assert "in flight — 1 job running" in text
    assert "0 of 1 delivered · 1 running" in text


@respx.mock
async def test_detail_line_holds_when_observed_windows_close(
    client, chain_db, db_session  # noqa: F811
):
    """Once the open wave's observed windows close (the job
    delivered, completed_date an hour ago) the line holds at the
    wave's modeled end — hour 12.75 of the 18.75h chain — waiting on
    the sync-confirmed gate, never creeping past it on the clock."""
    from app.db import utc_now
    from app.models import BuildPlanJob, BuildPlanNode, IndustryJob

    await _login(client)
    plan_id = await _manual_plan(chain_db)
    plan = await db_session.get(BuildPlan, plan_id)
    plan.status = "active"
    plan.activated_at = utc_now() - timedelta(hours=2)
    await db_session.commit()

    now = utc_now()
    fuel = (
        (
            await db_session.execute(
                select(BuildPlanNode).where(
                    BuildPlanNode.plan_id == plan_id,
                    BuildPlanNode.type_id == FUEL,
                )
            )
        )
        .scalars()
        .one()
    )
    carbide = (
        (
            await db_session.execute(
                select(BuildPlanNode).where(
                    BuildPlanNode.plan_id == plan_id,
                    BuildPlanNode.type_id == CARBIDE,
                )
            )
        )
        .scalars()
        .one()
    )
    fuel.delivered_qty = 2
    carbide.running_qty = 0
    await db_session.flush()

    def claim(node, job_id, **fields):
        chain_db.add(
            IndustryJob(
                owner_type="corporation",
                owner_id=98000001,
                job_id=job_id,
                installer_id=fields.pop("installer_id", MAIN),
                activity_id=fields.pop("activity_id"),
                blueprint_type_id=fields.pop("blueprint_type_id"),
                **fields,
            )
        )
        chain_db.add(
            BuildPlanJob(
                plan_id=plan_id,
                node_id=node.id,
                owner_type="corporation",
                owner_id=98000001,
                job_id=job_id,
            )
        )

    claim(
        fuel,
        990_001,
        activity_id=1,
        blueprint_type_id=FUEL,
        runs=1,
        successful_runs=1,
        status="delivered",
        start_date=now - timedelta(hours=2),
        end_date=None,
        completed_date=now - timedelta(minutes=115),
        station_id=None,
    )
    claim(
        fuel,
        990_002,
        activity_id=1,
        blueprint_type_id=FUEL,
        runs=1,
        successful_runs=1,
        status="delivered",
        start_date=now - timedelta(minutes=100),
        end_date=None,
        completed_date=now - timedelta(minutes=90),
        station_id=None,
    )
    # Wave 3's job delivered an hour ago: its window is closed, so
    # the line holds at wave 3's modeled end — the gate (carbide's
    # materialized delivery) has NOT opened wave 4, so the line
    # waits there rather than moving on.
    claim(
        carbide,
        990_003,
        activity_id=11,
        blueprint_type_id=CARBIDE,
        runs=2,
        successful_runs=2,
        status="delivered",
        start_date=now - timedelta(minutes=90),
        end_date=None,
        completed_date=now - timedelta(minutes=60),
        station_id=None,
    )
    await chain_db.commit()

    response = await client.get(f"/plans/{plan_id}")
    assert response.status_code == 200
    text = response.text

    assert re.search(r'class="now-line waiting" style="left: 68\.0%', text)
    # The caption names the wait from the observed anchor; the pager
    # reads the closed window against the gate.
    assert re.search(r"day 0\.5 · waiting ", text)
    assert "waiting since " in text
    assert re.search(r'class="wave-pager-label">Wave 3</span>', text)
    assert "work done — awaiting delivery confirmation" in text


@respx.mock
async def test_detail_wave_paging(client, chain_db):  # noqa: F811
    """?wave=N pages the scheduler's waves — a future wave renders its
    own jobs (view-only foresight), and the pager's links ride the
    page's other view params."""
    await _login(client)
    plan_id = await _manual_plan(chain_db)

    response = await client.get(f"/plans/{plan_id}", params={"wave": 3, "all": 1})
    assert response.status_code == 200
    text = response.text

    assert re.search(r'class="wave-pager-label">Wave 3</span>', text)
    section = _wave_section(text)
    assert "Tungsten Carbide" in section
    assert "Test Fuel Block" not in section
    # The pager's own links keep the all=1 view param.
    assert "all=1&amp;wave=2" in text or "all=1&wave=2" in text


@respx.mock
async def test_detail_without_assignments_renders_no_waves(client, chain_db):  # noqa: F811
    """A plan exported before 9b (no assignment rows) renders no wave
    surfaces and no unassigned noise — computed-on-render's honest
    empty state (no rows means the export predated the assignment
    engine, never that nobody was eligible); the page itself is
    untouched."""
    await _login(client)
    plan_id = await _manual_plan(chain_db, with_assignments=False)

    response = await client.get(f"/plans/{plan_id}")
    assert response.status_code == 200
    text = response.text
    assert 'class="wave-track"' not in text
    assert 'id="wave-installs"' not in text
    assert "unassigned" not in text
    # No schedule → the overview tile keeps the solo serial read (the
    # honest fallback, labeled as such).
    assert "Chain time, serial" in text
    assert "Raw materials" in text  # the page's other sections stand


@respx.mock
async def test_detail_early_start_derivation(client, chain_db, db_session):  # noqa: F811
    """The derived early-start states on the detail: a future wave's
    job whose node the refresh materialized ready reads eligible for
    early start; a running node reads pre-started. No control, no
    persistence — the states fall out of materialized readiness."""
    from app.db import utc_now

    await _login(client)
    plan_id = await _manual_plan(chain_db)
    # Carbide (phase 2, waves 3–4) ready: its inputs sit in the pool.
    rows = (
        (
            await db_session.execute(
                select(BuildPlanNode).where(
                    BuildPlanNode.plan_id == plan_id,
                    BuildPlanNode.type_id == CARBIDE,
                )
            )
        )
        .scalars()
        .all()
    )
    rows[0].state = "ready"
    plan = await db_session.get(BuildPlan, plan_id)
    plan.status = "active"
    plan.activated_at = utc_now() - timedelta(hours=3)  # now = 3h: waves 3+ future
    await db_session.commit()

    response = await client.get(f"/plans/{plan_id}", params={"wave": 3})
    assert response.status_code == 200
    section = _wave_section(response.text)
    assert "Eligible for early start" in section

    # A running node in the future wave reads pre-started.
    rows[0].state = "running"
    await db_session.commit()
    response = await client.get(f"/plans/{plan_id}", params={"wave": 3})
    section = _wave_section(response.text)
    assert "pre-started" in section


# --- The install-list math the surfaces consume -----------------------------------------


def test_install_lists_remain_per_character_and_ordered():
    """Slice 1's contract, re-pinned from the surface's side: the
    install lists are per character in install order — the queue tail
    and the cards both read them directly."""
    jobs = [
        _job(MAIN, 10, 1, 1, 4.0),
        _job(MAIN, 10, 1, 1, 4.0),
        _job(MATE, 20, 1, 1, 1.0),
    ]
    schedule = schedule_waves(
        jobs,
        ceilings={
            MAIN: {"manufacturing": 1, "research": 1, "reaction": 1},
            MATE: {"manufacturing": 10, "research": 10, "reaction": 10},
        },
    )
    assert set(schedule.install_lists) == {MAIN, MATE}
    assert [entry.wave for entry in schedule.install_lists[MAIN]] == [1, 2]
    assert all(
        isinstance(entry, InstallEntry)
        for entries in schedule.install_lists.values()
        for entry in entries
    )
    assert math.isclose(
        schedule.install_lists[MAIN][0].end_hours,
        schedule.install_lists[MAIN][0].install_hours + 4.0,
    )


async def test_bar_denominates_on_the_build_timeline_not_the_copy_tail(chain_db):  # noqa: F811
    """A T2 chain's copy ladder runs one copy per window past every
    build phase, and the schedule-wide end_hours spans that tail (the
    owner's plan-5 catch, 2026-12-09: the bar read the schedule end as
    its denominator and the copy tail left the track more than half
    blank). The bar is the serial build timeline by the scheduler's
    own contract — copies never join a phase span — so the denominator
    is the last phase span's end, and the segments fill the track
    exactly however far the copy waves run."""
    build_job = InstallEntry(
        character_id=MAIN,
        type_id=10,
        phase=1,
        activity_id=1,
        runs=1,
        hours=6.0,
        name="Hull",
        wave=1,
        install_hours=0.0,
        end_hours=6.0,
    )
    schedule = WaveSchedule(
        window_hours=4.0,
        phases=(
            PhaseSpan(
                phase=1, start_hours=0.0, end_hours=6.0, jobs=1, waves=(1,), share=1.0
            ),
        ),
        waves=(
            Wave(index=1, phase=1, install_hours=0.0, end_hours=6.0, jobs=(build_job,)),
            # The copy ladder's trailing waves: one per window, each a
            # copy (phase sentinel 1000000000 per the merge contract),
            # running far past every build span.
            *(
                Wave(
                    index=i,
                    phase=1000000000,
                    install_hours=8.0 + 4.0 * (i - 2),
                    end_hours=10.0 + 4.0 * (i - 2),
                    jobs=(build_job,),
                    is_copy=True,
                )
                for i in range(2, 8)
            ),
        ),
        install_lists={MAIN: (build_job,)},
        unscheduled=(),
        end_hours=30.0,  # the copy tail's end — far past the build
    )
    view = await _view(chain_db, schedule)
    segments = view["bar"]["segments"]
    assert len(segments) == 1
    assert segments[0]["width"] == pytest.approx(100.0)
    assert view["bar"]["now"]["left"] == pytest.approx(0.0)


def test_copy_cap_note_text_and_absence():
    """The more-BPOs call-out (2026-12-11, the owner's direction): a
    copy program the ~30-day job ceiling split reads its extra-job
    count and the fitting BPO count; a program that fits carries no
    note at all."""
    from app.wave_views import copy_cap_note

    assert copy_cap_note(0, 0) is None
    assert copy_cap_note(0, 2) is None  # fits under the cap, BPOs or not
    note = copy_cap_note(1, 2)
    assert note == (
        "oversized for one 30-day job: split into 2 jobs — "
        "2 BPOs would carry it in one queue each"
    )
    note = copy_cap_note(3, 4)
    assert "split into 4 jobs" in note and "4 BPOs" in note


async def test_wall_readout_denominates_on_the_build_timeline(chain_db):  # noqa: F811
    """#266's Slice A: the wall-time tile (and every isk-per-wall-hour
    it feeds) reads the BUILD timeline — the last phase span's end,
    the bar's rule — never schedule.end_hours, which an ungated copy
    release can trail past every phase (the advisory rides the
    copy-plan table beside it, not the wall)."""
    schedule = schedule_waves(
        [
            _job(MAIN, 10, 1, 1, 1.0, name="Hull"),
            _job(
                MAIN, 11, 10**9, 1, 50.0, activity_id=5,
                name="Copy — Source Blueprint (invention)",
                job_lock=1,
            ),
        ],
        ceilings=CEILINGS_MAIN,
        window_hours=6,
    )
    # The schedule itself spans the trailing copy release…
    assert schedule.end_hours == pytest.approx(50.0)
    # …but the wall readout stops at the build.
    view = await _view(chain_db, schedule)
    assert view["end_hours"] == pytest.approx(1.0)
    assert view["end_label"] == "0.0 d"
    assert view["dead_hours"] == pytest.approx(0.0)


# --- #325 slice 4: the retrospective wait ledger -------------------------------------


def test_observed_wall_unions_clamps_and_degrades():
    """The retrospective wait ledger's arithmetic: overlapping and
    parallel windows UNION (work never double-counts), windows clamp
    to the span, completed_date is the preferred observed end, a job
    without a start contributes nothing, and the missing or inverted
    anchors degrade to None — never a guessed number."""
    from app.wave_views import observed_wall

    act = datetime(2026, 12, 14, 12, 0)
    done = act + timedelta(hours=6)

    def job(start, *, end=None, completed=None):
        return SimpleNamespace(
            start_date=start, end_date=end, completed_date=completed
        )

    # Two overlapping windows [12:00, 14:00] ∪ [13:00, 15:00] = 3h
    # work; the 6h span leaves 3h wait.
    wall = observed_wall(
        [
            job(act, completed=act + timedelta(hours=2)),
            job(act + timedelta(hours=1), end=act + timedelta(hours=3)),
        ],
        activated_at=act,
        completed_at=done,
    )
    assert wall.span_seconds == 6 * 3600
    assert wall.work_seconds == 3 * 3600
    assert wall.wait_seconds == 3 * 3600

    # A pre-activation start clamps into the span; a startless job
    # contributes nothing.
    wall = observed_wall(
        [
            job(act - timedelta(hours=1), completed=act + timedelta(hours=1)),
            SimpleNamespace(start_date=None, end_date=None, completed_date=None),
        ],
        activated_at=act,
        completed_at=done,
    )
    assert wall.work_seconds == 3600
    assert wall.wait_seconds == 5 * 3600

    # Missing or inverted anchors degrade to None.
    assert observed_wall([], activated_at=act, completed_at=None) is None
    assert observed_wall([], activated_at=done, completed_at=act) is None


@respx.mock
async def test_detail_renders_the_retrospective_wait_ledger(
    client, chain_db, db_session  # noqa: F811
):
    """A sales plan's wall tile carries the observed split beside
    the modeled one: the union of the claimed windows as work, the
    gaps as wait — 'Actual — work 2 h + wait 7 h over 9 h wall' for
    two 1h jobs inside a 9h activation-to-completion span."""
    from app.db import utc_now
    from app.models import BuildPlanJob, BuildPlanNode, IndustryJob

    await _login(client)
    plan_id = await _manual_plan(chain_db)
    plan = await db_session.get(BuildPlan, plan_id)
    plan.status = "sales"
    plan.activated_at = utc_now() - timedelta(hours=10)
    plan.completed_at = utc_now() - timedelta(hours=1)
    await db_session.commit()

    now = utc_now()
    fuel = (
        (
            await db_session.execute(
                select(BuildPlanNode).where(
                    BuildPlanNode.plan_id == plan_id,
                    BuildPlanNode.type_id == FUEL,
                )
            )
        )
        .scalars()
        .one()
    )

    def claim(job_id, start, completed):
        chain_db.add(
            IndustryJob(
                owner_type="corporation",
                owner_id=98000001,
                job_id=job_id,
                installer_id=MAIN,
                activity_id=1,
                blueprint_type_id=FUEL,
                runs=1,
                successful_runs=1,
                status="delivered",
                start_date=start,
                end_date=None,
                completed_date=completed,
                station_id=None,
            )
        )
        chain_db.add(
            BuildPlanJob(
                plan_id=plan_id,
                node_id=fuel.id,
                owner_type="corporation",
                owner_id=98000001,
                job_id=job_id,
            )
        )

    # Two 1h jobs — at activation and 5h in — inside the 9h span:
    # work 2h, wait 7h.
    claim(990_001, now - timedelta(hours=10), now - timedelta(hours=9))
    claim(990_002, now - timedelta(hours=5), now - timedelta(hours=4))
    await chain_db.commit()

    response = await client.get(f"/plans/{plan_id}")
    assert response.status_code == 200
    assert (
        "actual — work 2 h + wait 7 h over 9 h wall (activation → completion)"
        in response.text
    )


# --- The render cache (#329, finding 1) -------------------------------------------------


def _derivation_spy(monkeypatch) -> list[int]:
    """Count `_derive_plan_schedule` calls (the uncached body), keyed
    by plan id — the cache's observable: how many full placements a
    sequence of reads actually paid for."""
    import app.scheduler as scheduler

    calls: list[int] = []
    real = scheduler._derive_plan_schedule

    async def spy(db, *, plan, effective_window):
        calls.append(plan.id)
        return await real(db, plan=plan, effective_window=effective_window)

    monkeypatch.setattr(scheduler, "_derive_plan_schedule", spy)
    return calls


@respx.mock
async def test_renders_share_one_schedule_per_generation(
    client, chain_db, monkeypatch  # noqa: F811
):
    """#329's finding 1: every GET of the plan page used to re-derive
    the full two-pass placement. One derivation per plan per tick
    generation now — repeated renders share it, and the tick's
    generation bump re-derives against the world the tick just
    materialized (the module docstring's reconciliation of the settle
    decision: bounded staleness one tick, the cadence the
    computed-on-render rule was protecting)."""
    await _login(client)
    plan_id = await _manual_plan(chain_db)
    await chain_db.commit()
    calls = _derivation_spy(monkeypatch)

    for _ in range(3):
        response = await client.get(f"/plans/{plan_id}")
        assert response.status_code == 200
    assert calls == [plan_id]  # three renders, one derivation

    bump_schedule_generation()
    await client.get(f"/plans/{plan_id}")
    assert calls == [plan_id, plan_id]  # the new generation re-derives


@respx.mock
async def test_marking_invalidates_the_cached_schedule(
    client, chain_db, monkeypatch  # noqa: F811
):
    """The marking POST's eager invalidation: the render that follows
    re-derives, so the calendar the owner lands on reads the marking —
    the carbide phase marked Purchase leaves the calendar and wave 2
    becomes the last wave, never the pre-marking cache's four."""
    await _login(client)
    plan_id = await _manual_plan(chain_db)
    await chain_db.commit()
    calls = _derivation_spy(monkeypatch)

    text = (await client.get(f"/plans/{plan_id}", params={"wave": 2})).text
    assert re.search(r'class="wave-pager-label">Wave 2</span>', text)
    assert 'title="No later wave"' not in text  # W3/W4 still exist
    assert calls == [plan_id]

    response = await client.post(
        f"/plans/{plan_id}/sourcing",
        data={"sourcing": "purchase", "phase": 2},
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert calls == [plan_id, plan_id]  # the landing render re-derived

    text = (await client.get(f"/plans/{plan_id}", params={"wave": 2})).text
    assert re.search(r'class="wave-pager-label">Wave 2</span>', text)
    assert 'title="No later wave"' in text  # the calendar lost a phase
    assert calls == [plan_id, plan_id]  # still one generation, one entry


async def test_what_if_windows_bypass_the_cache(chain_db):  # noqa: F811
    """The explicit-window what-if reads never touch the cache — never
    served from it, never stored into it — and the plan's pinned-window
    read caches independently beside them."""
    plan_id = await _manual_plan(chain_db)
    await chain_db.commit()
    plan = await chain_db.get(BuildPlan, plan_id)

    continuous = await schedule_plan(chain_db, plan=plan, window_hours=0.0)
    again = await schedule_plan(chain_db, plan=plan, window_hours=0.0)
    assert continuous is not again  # every what-if read derives
    assert continuous.window_hours == 0.0

    pinned = await schedule_plan(chain_db, plan=plan)
    reread = await schedule_plan(chain_db, plan=plan)
    assert pinned is reread  # the pinned window caches
    assert pinned.window_hours == 6.0  # never answered a what-if window


async def test_invalidation_is_per_plan(chain_db):  # noqa: F811
    """The eager drop is the plan's own entry, never a sibling's — two
    plans sharing a generation keep independent cache entries."""
    first_id = await _manual_plan(chain_db)
    second_id = await _manual_plan(chain_db)
    await chain_db.commit()
    first = await chain_db.get(BuildPlan, first_id)
    second = await chain_db.get(BuildPlan, second_id)

    one = await schedule_plan(chain_db, plan=first)
    two = await schedule_plan(chain_db, plan=second)
    invalidate_plan_schedule(first_id)

    assert await schedule_plan(chain_db, plan=second) is two
    assert await schedule_plan(chain_db, plan=first) is not one
