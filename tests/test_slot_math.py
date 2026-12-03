"""M9 slot-math tests (slice 1): the dogma-pinned skill→slot data
table, per-character ceilings, remote-install ranges, and live
occupancy subtraction over synced industry jobs. Golden values are the
2026-12-03 verification (MILESTONES.md M9 pickup note): slot-bonus
attributes 450/471/2661, base 1 slot per pool, the live pool profile
(Mass families at 5, Advanced families at 4 → 10/10/10 ceilings), and
the ESI activity→pool mapping where reactions report as 9 or 11."""

from datetime import timedelta

from sqlalchemy import select

from app.db import utc_now
from app.industry import (
    ACTIVE_JOB_STATUSES,
    ACTIVITY_LABELS,
    ACTIVITY_SLOT_POOLS,
    SLOT_POOLS,
    SlotBudget,
    SlotPool,
    character_slots,
    remote_range_jumps,
    slot_ceilings,
    slot_occupancy,
)
from app.models import IndustryJob, Skill

CHAR_A = 2111111111
CHAR_B = 2222222222
CORP = 98800001

# The live pool's slot-family profile (2026-12-03 synced sheet): every
# Mass/Laboratory family at 5, every Advanced family at 4.
LIVE_PROFILE = {
    3387: 5,  # Mass Production
    24625: 4,  # Advanced Mass Production
    3406: 5,  # Laboratory Operation
    24624: 4,  # Advanced Laboratory Operation
    45748: 5,  # Mass Reactions
    45749: 4,  # Advanced Mass Reactions
}

# Unique job ids per test — the industry_jobs key is owner × job_id.
_job_seq = iter(range(1, 100_000))


def _job(**fields):
    """A synced industry job one hour from now by default — every
    column overridable."""
    defaults = dict(
        owner_type="character",
        owner_id=CHAR_A,
        job_id=next(_job_seq),
        installer_id=CHAR_A,
        activity_id=1,
        blueprint_type_id=998,
        runs=1,
        successful_runs=None,
        status="active",
        start_date=utc_now() + timedelta(hours=1),
        end_date=None,
        completed_date=None,
        station_id=None,
    )
    defaults.update(fields)
    return IndustryJob(**defaults)


def _skill(character_id: int, skill_id: int, level: int) -> Skill:
    return Skill(
        owner_type="character",
        owner_id=character_id,
        skill_id=skill_id,
        trained_skill_level=level,
        active_skill_level=level,
        skillpoints_in_skill=1000,
    )


async def _add(db, *rows):
    db.add_all(rows)
    await db.commit()


# --- The data table ---------------------------------------------------------


def test_slot_pool_table_is_the_dogma_pinned_golden():
    """The 2026-12-03 verification, verbatim: three pools, their
    slot-bonus attributes, granting skills, and remote-range skills."""
    assert SLOT_POOLS == {
        "manufacturing": SlotPool(
            key="manufacturing",
            slot_attribute_id=450,
            slot_skills=(3387, 24625),
            remote_skill_id=24268,
            base=1,
        ),
        "research": SlotPool(
            key="research",
            slot_attribute_id=471,
            slot_skills=(3406, 24624),
            remote_skill_id=24270,
            base=1,
        ),
        "reaction": SlotPool(
            key="reaction",
            slot_attribute_id=2661,
            slot_skills=(45748, 45749),
            remote_skill_id=45750,
            base=1,
        ),
    }


def test_activity_slot_pools_cover_every_labeled_activity():
    """Every activity id the jobs sync can report is mapped to a pool
    (an unmapped id would silently drop occupancy)."""
    assert set(ACTIVITY_LABELS) <= set(ACTIVITY_SLOT_POOLS)
    assert set(ACTIVITY_SLOT_POOLS.values()) == set(SLOT_POOLS)
    assert ACTIVITY_SLOT_POOLS[1] == "manufacturing"
    assert ACTIVITY_SLOT_POOLS[9] == "reaction"
    assert ACTIVITY_SLOT_POOLS[11] == "reaction"


# --- Ceilings and remote ranges (pure) --------------------------------------


def test_ceilings_at_the_live_pool_profile():
    """The roster's synced sheet: Mass families 5 + Advanced families 4
    → 10 slots per pool (the 2026-09-12 10-concurrent peak sat exactly
    at this manufacturing ceiling, proving the base)."""
    assert slot_ceilings(LIVE_PROFILE) == {
        "manufacturing": 10,
        "research": 10,
        "reaction": 10,
    }


def test_ceilings_base_one_and_true_max_eleven():
    """No slot skills (and no synced sheet at all) still run one job of
    each family; every granting skill at 5 reads 11 — the reference
    model's '10 slots at max skills' was right only by coincidence."""
    assert slot_ceilings({}) == {"manufacturing": 1, "research": 1, "reaction": 1}
    maxed = {skill: 5 for pool in SLOT_POOLS.values() for skill in pool.slot_skills}
    assert slot_ceilings(maxed) == {"manufacturing": 11, "research": 11, "reaction": 11}


def test_ceilings_count_each_granting_skill():
    """Partial levels sum across the pair, not just the first."""
    assert slot_ceilings({3387: 3})["manufacturing"] == 4
    assert slot_ceilings({3387: 2, 24625: 2})["manufacturing"] == 5
    assert slot_ceilings({45748: 5})["reaction"] == 6


def test_remote_ranges_five_jumps_per_level_capped_at_25():
    """Level 0 is same-system only; 5 per level to the 25-jump cap."""
    assert remote_range_jumps("manufacturing", {}) == 0
    assert remote_range_jumps("manufacturing", {24268: 3}) == 15
    assert remote_range_jumps("research", {24270: 4}) == 20
    assert remote_range_jumps("reaction", {45750: 5}) == 25
    # The cap holds even past a reachable level (defensive).
    assert remote_range_jumps("reaction", {45750: 6}) == 25


# --- Occupancy (the DB read) ------------------------------------------------


async def test_occupancy_groups_by_installer_and_pool(db_session):
    """Slot-holding statuses count (active, paused, ready), terminal
    ones never do, both reaction activity ids land in the reaction
    pool, and corporation-owned jobs count against the installer."""
    await _add(
        db_session,
        # CHAR_A: 2 manufacturing (one corp-owned — the installer's
        # slots either way), 1 paused research, 1 ready reaction (id 9).
        _job(),
        _job(owner_type="corporation", owner_id=CORP, activity_id=1),
        _job(activity_id=3, status="paused"),
        _job(activity_id=9, status="ready"),
        # Terminal statuses hold nothing.
        _job(activity_id=1, status="delivered"),
        _job(activity_id=5, status="cancelled"),
        # CHAR_B: one reaction via the alternate activity id 11.
        _job(installer_id=CHAR_B, owner_id=CHAR_B, activity_id=11),
    )
    occupancy = await slot_occupancy(db_session, [CHAR_A, CHAR_B])
    assert occupancy[CHAR_A] == {
        "manufacturing": 2,
        "research": 1,
        "reaction": 1,
    }
    assert occupancy[CHAR_B] == {"manufacturing": 0, "research": 0, "reaction": 1}


async def test_occupancy_skips_unmapped_activities_and_empty_roster(db_session):
    """An activity id outside the map holds no slot (none exist in the
    sync — ramActivities is fully enumerated) and an empty roster
    reads empty, not an error."""
    await _add(db_session, _job(activity_id=42))
    assert await slot_occupancy(db_session, [CHAR_A]) == {
        CHAR_A: {"manufacturing": 0, "research": 0, "reaction": 0}
    }
    assert await slot_occupancy(db_session, []) == {}


# --- The combined read ------------------------------------------------------


async def test_character_slots_ceiling_minus_occupancy(db_session):
    """The M9 read end to end: the live-profile character's ceilings
    against their live jobs, a sheetless character at base, and the
    over-subscription floor (occupancy beyond a base ceiling reads
    available 0, never negative)."""
    await _add(
        db_session,
        *(_skill(CHAR_A, skill_id, level) for skill_id, level in LIVE_PROFILE.items()),
        # CHAR_A: 2 active manufacturing jobs against a 10 ceiling.
        _job(),
        _job(activity_id=1),
        # CHAR_B: no synced sheet (base 1) with 2 reaction jobs
        # installed — the skill-extraction-style over-subscription.
        _job(installer_id=CHAR_B, owner_id=CHAR_B, activity_id=9),
        _job(installer_id=CHAR_B, owner_id=CHAR_B, activity_id=11),
    )
    slots = await character_slots(db_session, [CHAR_A, CHAR_B])
    assert slots[CHAR_A] == {
        "manufacturing": SlotBudget(ceiling=10, occupied=2),
        "research": SlotBudget(ceiling=10, occupied=0),
        "reaction": SlotBudget(ceiling=10, occupied=0),
    }
    assert slots[CHAR_A]["manufacturing"].available == 8
    assert slots[CHAR_B] == {
        "manufacturing": SlotBudget(ceiling=1, occupied=0),
        "research": SlotBudget(ceiling=1, occupied=0),
        "reaction": SlotBudget(ceiling=1, occupied=2),
    }
    assert slots[CHAR_B]["reaction"].available == 0


async def test_character_slots_reads_only_the_requested_roster(db_session):
    """Jobs installed by untracked characters never leak into the
    read (the installer filter is the boundary)."""
    outsider = 3333333333
    await _add(
        db_session,
        _job(installer_id=outsider, owner_id=outsider, activity_id=1),
    )
    slots = await character_slots(db_session, [CHAR_A])
    assert slots[CHAR_A]["manufacturing"] == SlotBudget(ceiling=1, occupied=0)
    # The outsider's job is genuinely in the table — one row, not zero.
    rows = (await db_session.execute(select(IndustryJob))).all()
    assert len(rows) == 1


def test_active_job_statuses_pin_the_slot_holding_set():
    """The occupancy statuses, pinned: a job awaiting delivery still
    holds its slot; delivered/cancelled/reverted never do."""
    assert ACTIVE_JOB_STATUSES == frozenset({"active", "paused", "ready"})
