"""The skill planner (M13 slice 1): the /training surface and the
analysis under it. The eligibility half only — per-character required-
skill reads against synced sheets and synced queues (the
training/queued-short/gap states, the queue's head line, the
not-synced honesty read), the pool vocabulary shared with the gap
report, the Train chips' focus param, and the gap report's now-live
Train links. The planner_db fixture seeds the world; SSO login drives
the shared callback."""

from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
import respx

from app.db import utc_now
from app.models import DataSync, SkillQueue
from tests.conftest import token_response
from tests.test_planner_plan import (  # noqa: F401  (fixture)
    CORP_MEMBER,
    MAIN,
    OUT_OF_CORP,
    planner_db,
)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
TYPHOON = 644  # the fixture's catalog product (Typhoon Blueprint 998)
INDUSTRY = 3380  # required level 1
ADVANCED_INDUSTRY = 22242  # required level 3 (the gap-maker)

QUEUE_KIND = "char-skill-queue"


async def _login(client):
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


def _queue_row(
    character_id: int,
    skill_id: int,
    finished_level: int,
    *,
    position: int = 0,
    finish: timedelta | None = timedelta(days=2),
) -> SkillQueue:
    now = utc_now()
    return SkillQueue(
        character_id=character_id,
        skill_id=skill_id,
        finished_level=finished_level,
        queue_position=position,
        start_date=now - timedelta(days=1),
        finish_date=now + finish if finish is not None else None,
        level_start_sp=1000,
        level_end_sp=2000,
    )


async def _seed_queues(db):
    """MAIN: a queue past every requirement (the head line's subject).
    OUT_OF_CORP: a queue that reaches the requirement (the training
    state). CORP_MEMBER: nothing — no rows AND no sync record, the
    not-synced read."""
    db.add_all(
        [
            _queue_row(MAIN, ADVANCED_INDUSTRY, 4, position=0),
            _queue_row(OUT_OF_CORP, ADVANCED_INDUSTRY, 3, position=0),
        ]
    )
    for character_id in (MAIN, OUT_OF_CORP):
        db.add(
            DataSync(
                kind=QUEUE_KIND,
                owner_type="character",
                owner_id=character_id,
                status="ok",
                synced_at=utc_now(),
            )
        )
    await db.commit()


# --- The queue-reach read (pure) -----------------------------------------------


class _Step:
    """The SkillQueue shape _queue_reach reads (position, level, date)."""

    def __init__(self, level, position=0, finish=None):
        self.skill_id = ADVANCED_INDUSTRY
        self.finished_level = level
        self.queue_position = position
        self.finish_date = finish


def _queue_reach(steps, held, required):
    from app.training import _queue_reach

    return _queue_reach(steps, held, required)


def test_queue_reach_reaching_step_is_the_earliest():
    """A queue training past the requirement names the first step that
    REACHES it (level 4 of a 4-and-5 queue), not the queue's end — the
    requirement is met when that step lands."""
    from datetime import datetime

    early, late = datetime(2026, 12, 8), datetime(2026, 12, 20)
    steps = [
        _Step(4, position=0, finish=early),
        _Step(5, position=1, finish=late),
    ]
    queued_to, finishes = _queue_reach(steps, held=2, required=4)
    assert queued_to == 4
    assert finishes == early


def test_queue_reach_short_names_the_furthest_step():
    """A queue that stops below the requirement names how far it gets —
    the training-short read, never a silent gap."""
    from datetime import datetime

    finish = datetime(2026, 12, 8)
    steps = [_Step(3, position=0, finish=finish)]
    queued_to, reaches = _queue_reach(steps, held=1, required=4)
    assert queued_to == 3
    assert reaches == finish


def test_queue_reach_nothing_ahead_is_none():
    assert _queue_reach([], held=0, required=4) == (None, None)
    # Steps at or below the held level are behind the character, not
    # ahead of them.
    assert _queue_reach([_Step(2, finish=None)], held=3, required=4) == (None, None)


def test_queue_reach_paused_step_carries_no_date():
    """A paused queue's entries have no finish date — the read still
    names the level, the date stays None."""
    steps = [_Step(4, position=0, finish=None)]
    queued_to, finishes = _queue_reach(steps, held=0, required=4)
    assert queued_to == 4
    assert finishes is None


# --- The surface ----------------------------------------------------------------


@respx.mock
async def test_training_requires_auth(client):
    response = await client.get("/training", follow_redirects=False)
    assert response.status_code == 302


@respx.mock
async def test_training_without_target_renders_the_picker(client, planner_db):  # noqa: F811
    await _login(client)

    response = await client.get("/training")

    assert response.status_code == 200
    assert "Skill Planner" in response.text
    assert 'id="target-search"' in response.text
    assert "No target selected" in response.text


@respx.mock
async def test_training_invalid_target_bounces(client, planner_db):  # noqa: F811
    await _login(client)

    response = await client.get("/training?target=999999", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == "/training"


@respx.mock
async def test_training_per_character_states(client, planner_db):  # noqa: F811
    await _login(client)
    await _seed_queues(planner_db)

    response = await client.get(f"/training?target={TYPHOON}")

    assert response.status_code == 200
    # The pool summary: two required skills, two characters in pool.
    assert "2 required skills" in response.text
    assert "2 characters in pool" in response.text

    # MAIN: every requirement held (22242 at 3 meets the level-3
    # requirement), with the queue's head line naming what trains now.
    assert "now training: Advanced Industry → 4" in response.text
    assert "2 of 2 requirements held" in response.text
    assert "No requirements beyond this character's skills." in response.text

    # CORP_MEMBER: the 22242 gap reads with the not-synced queue note
    # (no rows, no sync record — an unknown queue, never an empty one).
    assert "queue not synced" in response.text
    assert "1 of 2 requirements held" in response.text
    assert ">gap<" in response.text

    # OUT_OF_CORP is outside the corp-default pool.
    assert "Outsider" not in response.text


@respx.mock
async def test_training_roster_pool_and_training_state(client, planner_db):  # noqa: F811
    await _login(client)
    await _seed_queues(planner_db)

    response = await client.get(f"/training?target={TYPHOON}&pool=roster")

    assert response.status_code == 200
    assert "3 characters in pool" in response.text
    # OUT_OF_CORP: the queued step reaches the requirement — training
    # with its finish date, not a gap.
    assert ">training<" in response.text
    assert "queue empty" not in response.text


@respx.mock
async def test_training_focus_skill_orders_rows(client, planner_db):  # noqa: F811
    await _login(client)
    await _seed_queues(planner_db)

    response = await client.get(
        f"/training?target={TYPHOON}&skill={ADVANCED_INDUSTRY}"
    )

    assert response.status_code == 200
    assert "focused: Advanced Industry" in response.text
    # The focused skill's row leads Corp Mate's table (the state order
    # holds behind the focus boundary): the gap row for 22242 comes
    # before the held Industry row's summary line.
    card = response.text.split("Corp Mate", 1)[1]
    gap_at = card.find(">gap<")
    held_line_at = card.find("requirement already held")
    assert 0 < gap_at < held_line_at


@respx.mock
async def test_gap_report_train_chips_link_the_surface(client, planner_db):  # noqa: F811
    await _login(client)

    response = await client.get(f"/capability/report/{TYPHOON}")

    assert response.status_code == 200
    # The formerly staged-disabled Train chips are live links into the
    # skill planner, the gap's skill focused (the Farm chip is gone
    # entirely — the 2026-12-06 review round).
    assert (
        f'href="/training?target={TYPHOON}&amp;skill={ADVANCED_INDUSTRY}"'
        in response.text
    )
    assert "arrives with the skill-analysis milestone" not in response.text
    assert "Farm" not in response.text


# --- The efficiency ranking (slice 2) -------------------------------------------


@respx.mock
async def test_efficiency_ranking_measures_gate_holders(client, planner_db):  # noqa: F811
    """A training step saves time only where its character holds the
    node's gate AND would head the field at the bumped level: the main
    at Industry 4 heads the field (their bump wins), the corp-mate
    outside the gate gains nothing."""
    from sqlalchemy import select as sa_select

    from app.models import Skill

    await _login(client)
    # Drop the main's Industry to 4 (the fixture seeds 5): the field
    # leader with headroom — the ranking's subject.
    row = (
        (
            await planner_db.execute(
                sa_select(Skill).where(
                    Skill.owner_id == MAIN, Skill.skill_id == INDUSTRY
                )
            )
        )
        .scalars()
        .one()
    )
    row.trained_skill_level = 4
    row.active_skill_level = 4
    await planner_db.commit()

    response = await client.get(f"/training?target={TYPHOON}")

    assert response.status_code == 200
    # The ranking card renders at the default count (no plan for the
    # target: 10) with the chain's serial time.
    assert "Efficiency gains" in response.text
    assert 'value="10"' in response.text
    # The main's Industry 4 → 5 row: level column, days, one node.
    assert "Industry" in response.text
    assert "4 → 5" in response.text
    assert " d" in response.text
    assert "No training step improves" not in response.text
    # The corp-mate fails the 22242 gate — no gains table on their card
    # (the eligibility half owns them until the gate closes). The slice
    # anchors on the card header: the tab strip names every character
    # first.
    corp_card = response.text.split("<h2>Corp Mate</h2>", 1)[1]
    assert "Beyond eligibility" not in corp_card


@respx.mock
async def test_efficiency_ranking_empty_at_saturated_field(client, planner_db):  # noqa: F811
    """Every gate-holder at the field-leading multiplier or level 5:
    the ranking states that no step moves the chain, never a blank."""
    await _login(client)

    response = await client.get(f"/training?target={TYPHOON}")

    assert response.status_code == 200
    assert "No training step improves this chain's time" in response.text


@respx.mock
async def test_efficiency_ranking_count_param(client, planner_db):  # noqa: F811
    """The visited count rides the URL — the ranking measures against
    a different quantity without resetting the pool."""
    await _login(client)

    response = await client.get(f"/training?target={TYPHOON}&count=3")

    assert response.status_code == 200
    assert 'value="3"' in response.text
    assert "at count 3" in response.text


# --- The distribution model + train order (review round, 2026-12-06) -------------


@respx.mock
async def test_distributed_model_assigns_one_trainer(client, planner_db):  # noqa: F811
    """A pool-gap skill (nobody in the pool holds it) gets ONE
    suggested trainer — the flat model's every-character plans collapse
    to a split. The main holding everything means the corp pool has no
    gaps; a solo corp-mate pool makes 22242 the gap."""
    await _login(client)
    await _seed_queues(planner_db)

    # The corp pool: the main holds every requirement — no gaps to
    # assign, stated never blank.
    response = await client.get(
        f"/training?target={TYPHOON}&model=distributed"
    )
    assert response.status_code == 200
    assert "No pool gaps" in response.text

    # A solo pool: the 22242 gap assigns to the only member (closest —
    # nobody holds or queues it), and their card carries the assigned
    # badge with the train order beneath.
    response = await client.get(
        f"/training?target={TYPHOON}&pool=custom&chars={CORP_MEMBER}"
        "&model=distributed"
    )
    assert response.status_code == 200
    assert "Skill distribution" in response.text
    assert "Corp Mate" in response.text
    assert "closest" in response.text
    assert 'class="badge owned">assigned' in response.text


@respx.mock
async def test_distributed_model_delegates_to_the_queue(client, planner_db):  # noqa: F811
    """The soonest satisfaction wins: a character whose queue already
    reaches the requirement takes the assignment over a closer
    non-trainer (training basis, ETA in hand)."""
    await _login(client)
    await _seed_queues(planner_db)

    # Roster pool minus the main: the outsider queues 22242 to 3 (the
    # requirement) while the corp-mate holds nothing — the outsider
    # takes it on the training basis.
    response = await client.get(
        f"/training?target={TYPHOON}&pool=custom&chars={CORP_MEMBER},"
        f"{OUT_OF_CORP}&model=distributed"
    )
    assert response.status_code == 200
    assert ">training<" in response.text
    assert "Outsider" in response.text
    # The corp-mate's row for the delegated skill points at the
    # assignee.
    assert "→ Outsider" in response.text


@respx.mock
async def test_train_order_walks_prerequisites(client, planner_db):  # noqa: F811
    """The order is prerequisite-first: the fixture's Advanced
    Industry stand-in (22242, required 3) declares Industry (3380) at
    2 — a character holding neither trains Industry to 2 first (the
    max of the target's own level-1 gate and the prerequisite's 2),
    then the stand-in to 3."""
    await _login(client)

    response = await client.get(
        f"/training?target={TYPHOON}&pool=roster"
    )
    assert response.status_code == 200
    # The outsider holds neither skill: their card carries the order.
    # (The slice anchors on the card header — the tab strip names
    # every character first.)
    card = response.text.split("<h2>Outsider</h2>", 1)[1]
    assert "Train order" in card
    assert "Industry" in card
    assert "0 → 2" in card
    assert "prerequisite for Advanced Industry" in card
    assert "Advanced Industry" in card
    assert "0 → 3" in card
    # Industry's step precedes the stand-in's (a valid sequence), and
    # each step carries its baseline training-time estimate.
    assert card.find("0 → 2") < card.find("0 → 3")
    assert "≈" in card and " d" in card
    # The order shows on EVERY character's card (2026-12-06 review
    # direction) — the corp-mate's prerequisites are all held (Industry
    # 5), so their order is the bare requirement with no prerequisite
    # steps.
    corp_card = (
        response.text.split("<h2>Corp Mate</h2>", 1)[1].split("<h2>", 1)[0]
    )
    assert "Train order" in corp_card
    assert "prerequisite for" not in corp_card


@respx.mock
async def test_gap_report_back_chip_returns_to_training(client, planner_db):  # noqa: F811
    """The skill planner's Gap report link carries the back context:
    the report's header chip returns to /training (target and pool
    carried) instead of the ranked list, and the context survives
    opening an acquisition panel. Without it, the chip still returns
    to the ranked products."""
    await _login(client)

    # The skill planner's link carries the context.
    page = await client.get(f"/training?target={TYPHOON}")
    assert f"/capability/report/{TYPHOON}?back=training" in page.text

    # The report's back chip flips to the skill planner.
    response = await client.get(
        f"/capability/report/{TYPHOON}?back=training&pool=roster"
    )
    assert response.status_code == 200
    assert "← Skill planner" in response.text
    assert f'href="/training?target={TYPHOON}&amp;pool=roster"' in response.text
    assert "← Ranked products" not in response.text
    # The context rides the panel links (report_qs).
    assert "back=training" in response.text

    # The default visit keeps the ranked-list chip.
    response = await client.get(f"/capability/report/{TYPHOON}")
    assert response.status_code == 200
    assert "← Ranked products" in response.text
    assert 'href="/capability"' in response.text
    assert "← Skill planner" not in response.text


# --- Tabs, training times (review round 2) ---------------------------------------


def test_training_seconds_matches_the_sp_table():
    """The baseline estimate reproduces the known SP table: a rank-1
    skill to 5 is 256,000 SP → 256000 / 30 SP/min ≈ 5.93 d; steps
    between levels take the difference; rank multiplies linearly."""
    from app.training import training_seconds

    # 0 → 5 at rank 1: 256,000 SP at 30 SP/min.
    assert training_seconds(1.0, 0, 5) == pytest.approx(
        256000 / 30 * 60, rel=1e-6
    )
    # 0 → 1 is the 250 SP floor.
    assert training_seconds(1.0, 0, 1) == pytest.approx(
        250 / 30 * 60, rel=1e-6
    )
    # 1 → 2 is the difference (1414 − 250).
    assert training_seconds(1.0, 1, 2) == pytest.approx(
        (1414.213562373095 - 250) / 30 * 60, rel=1e-6
    )
    # Rank scales linearly; a no-op step reads zero.
    assert training_seconds(14.0, 0, 4) == pytest.approx(
        14 * training_seconds(1.0, 0, 4), rel=1e-9
    )
    assert training_seconds(1.0, 3, 3) == 0.0


@respx.mock
async def test_character_tabs_select_and_carry_state(client, planner_db):  # noqa: F811
    """Every character card renders with the non-selected ones hidden
    (the plan page's tab pattern); the `char` param selects; an
    unknown id falls back to the first card; the tab links carry the
    view state."""
    await _login(client)

    response = await client.get(f"/training?target={TYPHOON}")

    assert response.status_code == 200
    # The corp pool's two cards, main first; the main selected by
    # default, the corp-mate hidden.
    assert '<h2>Test Pilot</h2>' in response.text
    assert 'aria-label="Character plans"' in response.text
    assert '<section class="card" hidden>' in response.text
    # Selecting the corp-mate hides the main's card instead.
    response = await client.get(
        f"/training?target={TYPHOON}&char={CORP_MEMBER}"
    )
    assert response.status_code == 200
    main_card = response.text.split('<h2>Test Pilot</h2>', 1)[0]
    assert '<section class="card" hidden>' in main_card
    # The tab link carries the target (a model or pool switch keeps
    # the selection).
    assert f"/training?target={TYPHOON}&amp;char={MAIN}" in response.text
    # An unknown id falls back to the first card.
    response = await client.get(f"/training?target={TYPHOON}&char=99")
    assert '<h2>Test Pilot</h2>' in response.text


@respx.mock
async def test_gap_report_training_times(client, planner_db):  # noqa: F811
    """The gap report's skill rows carry the baseline training-time
    estimate (best holder → required, from untrained when nobody
    holds it) with the pool total on the group row."""
    await _login(client)

    response = await client.get(f"/capability/report/{TYPHOON}")

    assert response.status_code == 200
    # The group row total and the per-row estimates, baseline stated.
    assert "d to close at best holders" in response.text
    assert "base attributes, no implants or boosters" in response.text
    assert "≈" in response.text and " d" in response.text


@respx.mock
async def test_training_header_has_no_ranked_products_chip(client, planner_db):  # noqa: F811
    """The ranked-products back chip is gone from the skill planner —
    the ranked page has no path here (the gap report's Train chips are
    the entry); the Gap report chip stays."""
    await _login(client)

    response = await client.get(f"/training?target={TYPHOON}")

    assert response.status_code == 200
    assert "← Ranked products" not in response.text
    assert "Gap report →" in response.text
