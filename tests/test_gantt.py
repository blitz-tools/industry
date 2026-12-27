"""Issue #198 — the plan-of-plans Gantt: every active campaign's waves
and phases on one shared calendar axis. The pure mapping (the calendar
knots, the piecewise map, the copy-tail note, the date-axis grid), the
row builder's tones against the observed line (the bar's own logic),
and the surfaces: the Pickups tab mounts the Gantt above the bill in
every market state, the live fragment rides the fetch-target contract
(401/204/markup-only), and drafts join on activation only — the axis
follows the rows present."""

import re
from datetime import datetime, timedelta
from types import SimpleNamespace

import respx

from app.db import utc_now
from app.gantt import (
    _row_state,
    axis_ticks,
    calendar_anchors,
    copy_tail_note,
    gantt_view,
    map_hours,
)
from app.models import BuildPlan
from app.scheduler import PhaseSpan, Wave, WaveSchedule
from app.wave_views import WaveObservation, WaveObserved
from tests.test_planner_chain import chain_db  # noqa: F401 (fixture)
from tests.test_planner_plan import planner_db  # noqa: F401 (fixture)
from tests.test_wave_surface import _login, _manual_plan

BASE = datetime(2026, 12, 13, 4, 14, 0)


def _schedule(
    *, phases=(("p1", 0.0, 6.0, (1, 2)),), end_hours=6.0, window_hours=6.0
) -> WaveSchedule:
    """A synthetic schedule: the phases as spans, one wave per install
    point (evenly spaced through the span), nothing unschedulable."""
    spans = []
    waves = []
    for index, (_name, start, end, indices) in enumerate(phases):
        spans.append(
            PhaseSpan(
                phase=index + 1,
                start_hours=start,
                end_hours=end,
                jobs=len(indices),
                waves=indices,
                share=(end - start) / max(end_hours, 1.0),
            )
        )
        step = (end - start) / max(len(indices), 1)
        for position, wave_index in enumerate(indices):
            waves.append(
                Wave(
                    index=wave_index,
                    phase=index + 1,
                    install_hours=start + step * position,
                    end_hours=end,
                    jobs=(),
                )
            )
    return WaveSchedule(
        window_hours=window_hours,
        phases=tuple(spans),
        waves=tuple(waves),
        install_lists={},
        unscheduled=(),
        end_hours=end_hours,
    )


def _observed(index: int, first_start: datetime | None, *, entries: int = 1):
    return WaveObserved(
        index=index,
        entries=entries,
        credited=1 if first_start is not None else 0,
        delivered=0,
        running=1 if first_start is not None else 0,
        ready=0,
        first_start=first_start,
        last_end=None,
    )


def _observation(waves: dict[int, WaveObserved]) -> WaveObservation:
    return WaveObservation(
        landed=frozenset(),
        open_index=min(waves) if waves else 0,
        line_hours=0.0,
        state="waiting",
        waiting_since=None,
        waves=waves,
    )


def _plan(activated_at: datetime | None = BASE):
    return SimpleNamespace(id=7, name="Test plan", activated_at=activated_at)


# --- The calendar knots (#325's per-wave re-anchoring) ------------------------------


def test_anchors_projection_is_activation_alone():
    """Nothing observed: hour 0 anchors on activation — the projection
    map, 1:1 everywhere."""
    schedule = _schedule()
    anchors = calendar_anchors(_plan(), schedule, None)
    assert anchors == [(0.0, BASE)]
    assert map_hours(anchors, 5.0) == BASE + timedelta(hours=5)
    # Before the anchor clips by the same rate, never a clamp.
    assert map_hours(anchors, -1.0) == BASE - timedelta(hours=1)


def test_anchors_prefer_the_observed_chain_start():
    """Wave 1 observed: its first start owns hour 0 — the activation
    stamp yields (the observed start is the truer chain start)."""
    schedule = _schedule()
    start = BASE + timedelta(hours=3)
    anchors = calendar_anchors(
        _plan(), schedule, _observation({1: _observed(1, start)})
    )
    assert anchors == [(0.0, start)]


def test_anchors_reanchor_each_observed_wave_and_drop_nonadvancing():
    """Each observed wave install is a knot — affine between knots, the
    modeled rate beyond the last; a knot that would fold time backward
    (off-app parallel installs) drops, never rewinding the calendar."""
    schedule = _schedule(
        phases=(("p1", 0.0, 6.0, (1, 2)), ("p2", 12.0, 18.0, (3, 4)))
    )
    # The helper spaces wave installs evenly: W1 @0, W2 @3 inside P1.
    first = BASE + timedelta(hours=1)
    second = BASE + timedelta(days=1)
    anchors = calendar_anchors(
        _plan(),
        schedule,
        _observation(
            {
                1: _observed(1, first),
                # Wave 2 installed a day later — the modeled 3-hour gap
                # reads as the human-gated wait between the knots.
                2: _observed(2, second),
                # Wave 3 "observed" before wave 2's start: dropped.
                3: _observed(3, second - timedelta(minutes=5)),
            }
        ),
    )
    assert anchors == [(0.0, first), (3.0, second)]
    # Between the knots: affine — modeled hour 1.5 is the midpoint.
    assert map_hours(anchors, 1.5) == first + (second - first) / 2
    # Beyond the last: the modeled rate, 1:1.
    assert map_hours(anchors, 4.0) == second + timedelta(hours=1)


def test_map_hours_degrades_to_now_without_anchors():
    """An empty knot list (no activation stamp, nothing observed) maps
    from now — the honest degrade, never a crash."""
    at = map_hours([], 2.0)
    drift = (at - utc_now() - timedelta(hours=2)).total_seconds()
    assert -5 < drift <= 0


def test_the_copy_tail_names_itself_beyond_the_build_timeline():
    """The clip decision's companion: the row denominates on the build
    end, and a copy track running past it stays a hover fact."""
    build_only = _schedule(end_hours=6.0)
    assert copy_tail_note(build_only, 6.0) is None
    with_tail = _schedule(end_hours=14.5)
    assert copy_tail_note(with_tail, 6.0) == "copies run to day 0.6"


# --- The shared date axis -----------------------------------------------------------


def test_axis_ticks_day_grid_steps_and_aligns_to_midnights():
    """A multi-day span reads whole-day steps at UTC midnights — the
    smallest step holding ≤ 12 labels (the stacking scenario's month
    reads ~4-day steps)."""
    start = datetime(2026, 12, 13, 4, 0)
    end = datetime(2027, 1, 9, 8, 0)  # 27.2 days
    ticks = axis_ticks(start, end)
    assert 3 <= len(ticks) <= 12
    for at, label in ticks:
        assert at.hour == 0 and at.minute == 0
        assert re.fullmatch(r"[A-Z][a-z]{2} \d{1,2}", label)
    spaced = [ticks[i + 1][0] - ticks[i][0] for i in range(len(ticks) - 1)]
    assert len(set(spaced)) == 1  # an even grid
    assert all(at > start for at, _ in ticks)


def test_axis_ticks_subday_grid_and_the_edge_fallback():
    """A short span reads an hour grid labeled with clock points; a
    span too short for its own grid falls back to the axis edges,
    never an empty axis."""
    start = datetime(2026, 12, 13, 4, 14)
    end = start + timedelta(hours=40)
    ticks = axis_ticks(start, end)
    assert 4 <= len(ticks) <= 12
    for at, label in ticks:
        assert at.minute == 0
        assert re.fullmatch(r"[A-Z][a-z]{2} \d{1,2} \d{2}:\d{2}", label)
    # 42 minutes: no grid point fits — the edges carry the axis.
    ticks = axis_ticks(start, start + timedelta(minutes=42))
    assert [label for _at, label in ticks] == [
        "Dec 13 04:14",
        "Dec 13 04:56",
    ]


# --- The row builder (the bar's own tone logic, keyed on the observed line) ---------


def test_row_state_tones_and_hairlines_against_the_line():
    """The segments read the observed line exactly as the bar does —
    delivered solid, the containing span current-filled, ahead light,
    dead zones hatched — and the wave installs ride as inner hairlines
    with the phase + wave numbers on the segment label."""
    schedule = _schedule(
        phases=(("p1", 0.0, 6.181, (1, 2)), ("p2", 12.0, 18.0, (3, 4)))
    )
    row = _row_state(
        _plan(),
        schedule,
        None,
        line_hours=14.0,
        anchors=[(0.0, BASE)],
        names={1: "Fuel blocks", 2: "Carbides"},
    )
    spans = row["spans"]
    # done: phase 1 delivered; dead: the 6.181→12 gap hatches; current:
    # phase 2 filled to the line — (14 − 12) / 6 = 33.3%.
    assert [seg["kind"] for seg in spans] == ["done", "dead", "current"]
    assert abs(spans[2]["fill"] - 33.33) < 0.2
    assert spans[0]["label"] == "P1 · W1–W2"
    assert spans[2]["label"] == "P2 · W3–W4"
    # The hairlines: phase 1 carries wave 2's install, phase 2 wave 4's.
    assert len(spans[0]["ticks"]) == 1
    assert len(spans[2]["ticks"]) == 1
    # The calendar map rides the anchor 1:1.
    assert row["start_at"] == BASE
    assert row["end_at"] == BASE + timedelta(hours=18)
    assert "6 h windows" in row["title"]
    assert "copies run to" not in row["title"]


def test_row_state_nothing_to_schedule_is_an_honest_note():
    """A plan whose builds all left the calendar (purchased, dead)
    renders its label and meta, never a phantom bar."""
    schedule = _schedule(phases=(), end_hours=0.0)
    row = _row_state(_plan(), schedule, None, 0.0, [(0.0, BASE)], {})
    assert row["spans"] == []
    assert row["meta"] == "nothing to schedule"


# --- The view (the shared axis, one now) ---------------------------------------------


@respx.mock
async def test_gantt_view_places_rows_on_one_shared_axis(chain_db, db_session):  # noqa: F811
    """The active rows share one calendar axis — every row's segments
    positioned by its own activation (nothing observed yet: the
    projection map), the now-line ONE point derived from the same
    clock, and the wait visible as the gap between the fill edge and
    the line. Drafts never ride; the empty roster reads None."""
    plan_id = await _manual_plan(chain_db)
    plan = await db_session.get(BuildPlan, plan_id)
    plan.status = "active"
    plan.activated_at = utc_now() - timedelta(hours=12)
    await db_session.commit()
    draft_id = await _manual_plan(chain_db)

    view = await gantt_view(chain_db, [plan])
    assert view is not None
    assert len(view["rows"]) == 1
    row = view["rows"][0]
    assert row["plan_id"] == plan_id
    assert row["state"] == "waiting"
    assert "waiting" in row["meta"]
    assert "day 0.0 of 0.8 d" in row["meta"]  # the bar's own vocabulary
    # The chain of record: P1 [0, 6.181] + dead + P2 [12, 18.75] over
    # the 18.75h axis — the same shares the plan detail's bar reads.
    kinds = [seg["kind"] for seg in row["segments"]]
    assert kinds == ["ahead", "dead", "ahead"]
    p1, dead, p2 = row["segments"]
    assert abs(p1["left"]) < 0.2
    assert abs(p1["width"] - 32.97) < 0.3
    assert abs(dead["width"] - 31.03) < 0.3
    assert abs(p2["left"] - 64.0) < 0.2
    assert abs(p2["width"] - 36.0) < 0.2
    assert p1["label"] == "P1 · W1–W2"
    assert p2["label"] == "P2 · W3–W4"
    # The shared now: 12h into the 18.75h axis, one point.
    assert abs(view["now"]["left"] - 64.0) < 0.2
    # The date axis: sub-day grid (the span is under two days), every
    # tick a clock point, lefts ascending inside the axis.
    ticks = view["ticks"]
    assert 2 <= len(ticks) <= 14
    pattern = r"[A-Z][a-z]{2} \d{1,2} \d{2}:\d{2}"
    assert all(re.fullmatch(pattern, t["label"]) for t in ticks)
    lefts = [t["left"] for t in ticks]
    assert lefts == sorted(lefts)
    assert all(-0.01 <= left <= 100.01 for left in lefts)
    # The draft never rode.
    assert all(row["plan_id"] != draft_id for row in view["rows"])


async def test_gantt_view_reads_no_plans_as_none(db_session):
    assert await gantt_view(db_session, []) is None


# --- The surfaces (the tab mounts it above the bill; the fragment contract) ---------


@respx.mock
async def test_the_overview_mounts_the_gantt_above_the_bill(
    client, chain_db, db_session  # noqa: F811
):
    """The Pickups tab carries the Gantt at its top — above the market
    chips and every market state (the timeline never depends on the
    walk), the container the live fragment swaps, and the script."""
    await _login(client)
    plan_id = await _manual_plan(chain_db)
    plan = await db_session.get(BuildPlan, plan_id)
    plan.status = "active"
    plan.activated_at = utc_now() - timedelta(hours=12)
    await db_session.commit()

    page = (await client.get("/plans/hauling")).text
    assert 'id="gantt-live"' in page
    assert 'data-src="/plans/hauling/gantt"' in page
    assert "wave-live.js" in page
    assert "Waves &amp; phases" in page
    assert f'href="/plans/{plan_id}"' in page
    assert 'class="now-line"' in page
    assert 'class="wave-seg dead"' in page
    # Above the bill's own controls.
    assert page.index('id="gantt-live"') < page.index("Buy from:")
    # The deliveries tab never carries it.
    deliveries = (await client.get("/plans/hauling", params={"tab": "deliveries"})).text
    assert 'id="gantt-live"' not in deliveries


@respx.mock
async def test_the_gantt_fragment_contract(client, chain_db, db_session):  # noqa: F811
    """The live fragment (the wave-live pattern): 401 HTML on auth
    failure — never a redirect the fetch would follow — 204 when no
    active plans ride, and ONLY the Gantt's markup otherwise (the swap
    region's content, byte-compatible with the page's own render)."""
    plan_id = await _manual_plan(chain_db)

    response = await client.get("/plans/hauling/gantt")
    assert response.status_code == 401
    assert "Not authorized" in response.text

    await _login(client)
    response = await client.get("/plans/hauling/gantt")
    assert response.status_code == 204

    plan = await db_session.get(BuildPlan, plan_id)
    plan.status = "active"
    plan.activated_at = utc_now() - timedelta(hours=12)
    await db_session.commit()
    response = await client.get("/plans/hauling/gantt")
    assert response.status_code == 200
    assert 'class="gantt"' in response.text
    assert 'class="chip-button wave-live"' in response.text
    assert "<main" not in response.text
    assert "plan-tabs" not in response.text
