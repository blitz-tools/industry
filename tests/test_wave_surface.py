"""M9 9c slice 2 tests: the wave surfaces. The plan detail's wave bar
renders the scheduler's real decomposition (phase segments with hatched
dead zones, the now-line anchored on activation time and coinciding
with the current fill edge), wave paging goes real (the pager pages the
scheduler's waves, the current wave the default, re-derivations
renumber honestly), the per-character install lists render (the paged
wave's tiles plus the next-up queue), the early-start states derive
from materialized readiness and correlation (never a persisted
control), the 6h window is a persisted plan parameter (planner state
riding the export, migration 0026), and the calculated page carries the
same sections (the 9b precedent)."""

import json
import math
import re
from datetime import timedelta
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
    schedule_chain,
    schedule_plan,
    schedule_waves,
)
from app.templates import format_duration
from app.wave_views import (
    WINDOW_CHOICES,
    current_wave_index,
    parse_wave_page,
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


def test_anchored_now_re_anchors_at_observed_phase_starts():
    """The owner's review direction: activation anchors hour 0, and
    each phase's earliest correlated job start RE-ANCHORS the timeline
    — a phase that began late shifts everything after it, so the
    now-line tracks what actually happened instead of sliding linearly
    along the model."""
    from datetime import datetime as dt

    from app.wave_views import anchored_now_hours

    schedule = schedule_waves(
        [_job(MAIN, 10, 1, 1, 4.0), _job(MAIN, 20, 2, 1, 2.0)],
        ceilings=CEILINGS_MAIN,
    )  # phase 1 [0, 4], dead 4→6, phase 2 [6, 8]
    activated = dt(2026, 12, 1, 12, 0)
    now = dt(2026, 12, 1, 21, 0)  # 9h after activation

    # No observations: linear from activation.
    assert (
        anchored_now_hours(
            schedule, activated_at=activated, phase_starts={}, now=now
        )
        == pytest.approx(9.0)
    )

    # Phase 2 started 2h late (modeled hour 6 = 18:00; observed 20:00):
    # the timeline re-anchors, so 21:00 reads hour 6 + 1 = 7 — not 9.
    assert anchored_now_hours(
        schedule,
        activated_at=activated,
        phase_starts={2: dt(2026, 12, 1, 20, 0)},
        now=now,
    ) == pytest.approx(7.0)

    # An early phase-2 start compresses: observed 17:00 → 6 + 4 = 10
    # (past the modeled end — the drift shows, honestly).
    assert anchored_now_hours(
        schedule,
        activated_at=activated,
        phase_starts={2: dt(2026, 12, 1, 17, 0)},
        now=now,
    ) == pytest.approx(10.0)

    # Phase 1's own observed start refines the base anchor.
    assert anchored_now_hours(
        schedule,
        activated_at=activated,
        phase_starts={1: dt(2026, 12, 1, 14, 0)},
        now=now,
    ) == pytest.approx(7.0)

    # A later phase's observation can never run the clock backwards:
    # phase 2 "observed" before activation drops, leaving the linear
    # read.
    assert anchored_now_hours(
        schedule,
        activated_at=activated,
        phase_starts={2: dt(2026, 12, 1, 11, 0)},
        now=now,
    ) == pytest.approx(9.0)

    # Now before activation reads day 0.
    assert (
        anchored_now_hours(
            schedule,
            activated_at=activated,
            phase_starts={},
            now=dt(2026, 12, 1, 10, 0),
        )
        == 0.0
    )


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

    # Out of range falls back to the current wave, never errors.
    view = await _view(chain_db, schedule, now_hours=7.0, wave_page=99)
    assert view["pager"]["index"] == 2

    view = await _view(chain_db, schedule, now_hours=7.0, wave_page=1)
    assert view["pager"]["index"] == 1
    assert view["pager"]["meta"] == "past"
    assert view["pager"]["prev"] is None

    view = await _view(chain_db, schedule, now_hours=7.0, wave_page=3)
    assert view["pager"]["index"] == 3
    assert view["pager"]["meta"] == "future"
    assert view["pager"]["next"] is None

    # The base URL's existing query rides every pager link.
    view = await _view(
        chain_db, schedule, now_hours=7.0, pager_base="/plans/9?all=1"
    )
    assert view["pager"]["prev"]["href"] == "/plans/9?all=1&wave=1"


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
    # The overview tile carries the wall time — the plan as designed
    # (participants + waves), not the solo serial chain (the owner's
    # review call) — with the work/dead split and the ISK-per-wall-hour
    # readout beside it.
    assert "Wall time, wave-scheduled — work" in text
    assert "+ dead" in text
    assert "Est. ISK per wall-hour" in text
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
    # end, 18.75h ≈ 0.8 d) with the work/dead split, and the
    # ISK-per-wall-hour tile beside it (waiting: this fixture pins no
    # market).
    assert "Wall time, wave-scheduled — work" in text
    assert "+ dead" in text
    assert "Est. ISK per wall-hour" in text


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
async def test_detail_now_line_anchors_on_activation(client, chain_db, db_session):  # noqa: F811
    """The settle decision: activated_at anchors chain start — an
    active plan's now-line sits at wall-clock elapsed since activation,
    the current wave follows it, and the current segment's fill edge
    coincides (the bar's invariant)."""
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

    # now = 3h of the 18.75h chain ≈ 16.0%, inside phase 1.
    assert re.search(r'class="now-line" style="left: 1[56]\.\d+%', text)
    assert re.search(r'class="wave-pager-label">Wave 1</span>', text)
    assert 'class="wave-seg current"' in text
    # The current segment carries a partial fill.
    assert re.search(r'class="seg-fill" style="width: \d+\.\d+%', text)
    # The progress title reads the same clock.
    assert "day 0.1 of" in text


@respx.mock
async def test_detail_now_line_re_anchors_on_phase_starts(
    client, chain_db, db_session  # noqa: F811
):
    """The review refinement, live: a phase that began late — its
    first correlated job installed after the modeled start —
    re-anchors the timeline, so the now-line and the current fill
    follow the observed start rather than linear time from
    activation."""
    from app.db import utc_now
    from app.models import BuildPlanJob, IndustryJob

    await _login(client)
    plan_id = await _manual_plan(chain_db)
    plan = await db_session.get(BuildPlan, plan_id)
    plan.status = "active"
    plan.activated_at = utc_now() - timedelta(hours=15)
    await db_session.commit()

    # A correlated phase-2 job (the carbide, modeled to start at
    # activation + 12h) installed 2h late — observed 1h ago, since
    # delivered (a delivered job holds no slot, so the live occupancy
    # read leaves the schedule intact).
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
    chain_db.add(
        IndustryJob(
            owner_type="corporation",
            owner_id=98000001,
            job_id=990_001,
            installer_id=MAIN,
            activity_id=11,
            blueprint_type_id=CARBIDE,
            runs=2,
            successful_runs=2,
            status="delivered",
            start_date=utc_now() - timedelta(hours=1),
            end_date=None,
            completed_date=utc_now() - timedelta(minutes=30),
            station_id=None,
        )
    )
    chain_db.add(
        BuildPlanJob(
            plan_id=plan_id,
            node_id=carbide.id,
            owner_type="corporation",
            owner_id=98000001,
            job_id=990_001,
        )
    )
    await chain_db.commit()

    response = await client.get(f"/plans/{plan_id}")
    assert response.status_code == 200
    text = response.text

    # now reads hour 13 of the 18.75h chain ≈ 69.3% (a linear read
    # from activation would say 15h ≈ 80% — the 2h-late phase start
    # shifted the timeline).
    assert re.search(r'class="now-line" style="left: 69\.\d+%', text)
    assert 'class="wave-seg current"' in text
    # Phase 2's fill counts from its observed start: (13−12)/6.75 ≈ 15%.
    assert re.search(r'class="seg-fill" style="width: 1[45]\.\d+%', text)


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
