"""M9 assignment-eligibility tests (slice 2): the skill-gap verdicts,
the remote-reach vocabulary over the mirrored map tables (BFS jump
distances), and the orchestrator's never-silently-assigned pins —
remote reach and corp membership carry flags, never gates. The map
slice seeds a small gate graph: a facility system, a one-jump and a
two-jump neighbor, and an island with no gate path."""

from datetime import timedelta

import pytest_asyncio
from sqlalchemy import text

from app.assignment import (
    AssignmentEligibility,
    RemoteReach,
    SkillGap,
    assignment_eligibility,
    skill_gaps,
)
from app.db import utc_now
from app.industry import jump_distances, system_names
from app.models import Character, Skill

CHAR_A = 2111111111  # in-corp, skilled, located one jump out
CHAR_B = 2222222222  # out-of-corp, sheetless, unlocated, flag off
CORP = 98800001
OTHER_CORP = 14100002

FACILITY_SYSTEM = 30000001  # "Facility"
ONE_JUMP = 30000002  # "One Jump"
TWO_JUMP = 30000003  # "Two Jump"
ISLAND = 30000004  # "Island" — no gate path

MAP_DDL = (
    "CREATE TABLE sde_mapSolarSystems (solarSystemID INTEGER PRIMARY KEY,"
    " solarSystemName TEXT)",
    "CREATE TABLE sde_mapSolarSystemJumps (fromRegionID INTEGER,"
    " fromConstellationID INTEGER, fromSolarSystemID INTEGER,"
    " toSolarSystemID INTEGER, toConstellationID INTEGER,"
    " toRegionID INTEGER)",
)

MAP_ROWS = {
    "sde_mapSolarSystems": [
        (FACILITY_SYSTEM, "Facility"),
        (ONE_JUMP, "One Jump"),
        (TWO_JUMP, "Two Jump"),
        (ISLAND, "Island"),
    ],
    # The dump lists each connection both ways; the seeds mirror that
    # (the BFS never depends on it — the graph builds undirected).
    "sde_mapSolarSystemJumps": [
        (10000001, 20000001, FACILITY_SYSTEM, ONE_JUMP, 20000001, 10000001),
        (10000001, 20000001, ONE_JUMP, FACILITY_SYSTEM, 20000001, 10000001),
        (10000001, 20000001, ONE_JUMP, TWO_JUMP, 20000001, 10000001),
        (10000001, 20000001, TWO_JUMP, ONE_JUMP, 20000001, 10000001),
    ],
}


@pytest_asyncio.fixture
async def map_db(db_session):
    for ddl in MAP_DDL:
        await db_session.execute(text(ddl))
    for table, rows in MAP_ROWS.items():
        columns = range(len(rows[0]))
        marks = ", ".join(f":c{i}" for i in columns)
        await db_session.execute(
            text(f"INSERT INTO {table} VALUES ({marks})"),
            [{f"c{i}": value for i, value in enumerate(row)} for row in rows],
        )
    yield db_session


def _character(character_id: int, **fields) -> Character:
    defaults = dict(
        character_id=character_id,
        name=f"Pilot {character_id}",
        owner_hash=f"owner-{character_id}",
        scopes="publicData",
        access_token="tok",
        access_token_expires_at=utc_now() + timedelta(minutes=30),
        refresh_token="R",
        corporation_id=CORP,
        current_system_id=ONE_JUMP,
    )
    defaults.update(fields)
    return Character(**defaults)


def _skill(character_id: int, skill_id: int, level: int) -> Skill:
    return Skill(
        owner_type="character",
        owner_id=character_id,
        skill_id=skill_id,
        trained_skill_level=level,
        active_skill_level=level,
        skillpoints_in_skill=1000,
    )


# CHAR_A's sheet: the Typhoon manufacturing gate at 5, SCM 4 (range 20).
CHAR_A_SHEET = {3380: 5, 24268: 4}
TYPHOON_GATE = [{"skill_id": 3380, "level": 1}]


# --- The map reads ----------------------------------------------------------


async def test_jump_distances_walk_the_gates(map_db):
    distances = await jump_distances(
        map_db, FACILITY_SYSTEM, [FACILITY_SYSTEM, ONE_JUMP, TWO_JUMP, ISLAND]
    )
    assert distances == {
        FACILITY_SYSTEM: 0,
        ONE_JUMP: 1,
        TWO_JUMP: 2,
        ISLAND: None,  # no gate path reads unreachable, never infinite
    }


async def test_jump_distances_empty_and_none_targets(map_db):
    assert await jump_distances(map_db, FACILITY_SYSTEM, []) == {}
    # None locations (never-synced characters) are simply not targets.
    assert await jump_distances(map_db, FACILITY_SYSTEM, [None]) == {}


async def test_system_names_read_the_mirror(map_db):
    names = await system_names(map_db, [FACILITY_SYSTEM, TWO_JUMP, 99999999])
    assert names == {FACILITY_SYSTEM: "Facility", TWO_JUMP: "Two Jump"}


# --- The pure verdicts ------------------------------------------------------


def test_skill_gaps_hold_underlevel_and_untrained():
    levels = {3380: 5, 3387: 4}
    assert skill_gaps(levels, TYPHOON_GATE) == ()
    # Underleveled holder (4 of 5) and no-holder (0 of 1), sorted by id.
    assert skill_gaps(levels, [{"skill_id": 3387, "level": 5},
                               {"skill_id": 3388, "level": 1}]) == (
        SkillGap(skill_id=3387, required=5, held=4),
        SkillGap(skill_id=3388, required=1, held=0),
    )


def test_remote_reach_verdicts():
    def reach(**fields):
        defaults = dict(
            facility_system_id=FACILITY_SYSTEM,
            facility_system_name="Facility",
            system_id=ONE_JUMP,
            system_name="One Jump",
            jumps=1,
            range_jumps=20,
        )
        defaults.update(fields)
        return RemoteReach(**defaults)

    assert reach().verdict == "in-range"
    assert reach().installable
    assert reach(jumps=0).verdict == "same-system"
    assert reach(jumps=20).verdict == "in-range"  # the boundary holds
    assert reach(jumps=21).verdict == "out-of-range"
    assert not reach(jumps=21).installable
    assert reach(system_id=None, jumps=None).verdict == "location-unknown"
    assert not reach(system_id=None, jumps=None).installable
    assert reach(jumps=None).verdict == "unreachable"


def test_qualifies_gates_skills_flag_and_slots():
    def view(**fields):
        defaults = dict(
            character_id=CHAR_A,
            skill_gaps=(),
            slots={"manufacturing": None, "research": None, "reaction": None},
            assignment_available=True,
            in_corp=True,
            remote={},
        )
        defaults.update(fields)
        return AssignmentEligibility(**defaults)

    from app.industry import SlotBudget

    assert view(
        slots={"manufacturing": SlotBudget(10, 2)}
    ).qualifies("manufacturing")
    # A full pool fails the per-node check; other pools stay out of it.
    assert not view(
        slots={"manufacturing": SlotBudget(10, 10)}
    ).qualifies("manufacturing")
    # The roster flag gates everything.
    assert not view(assignment_available=False).qualifies("manufacturing")
    # Skill gaps gate everything.
    assert not view(
        skill_gaps=(SkillGap(skill_id=3380, required=1, held=0),)
    ).qualifies()


# --- The orchestrator ------------------------------------------------------


async def test_assignment_eligibility_end_to_end(map_db, db_session):
    db_session.add_all([
        _character(CHAR_A),
        _character(
            CHAR_B,
            corporation_id=OTHER_CORP,
            current_system_id=None,
            available_for_assignment=False,
        ),
        *(_skill(CHAR_A, skill_id, level)
          for skill_id, level in CHAR_A_SHEET.items()),
    ])
    await db_session.commit()

    views = await assignment_eligibility(
        map_db,
        [CHAR_A, CHAR_B],
        TYPHOON_GATE,
        plan_corporation_id=CORP,
        facility_systems={"manufacturing": FACILITY_SYSTEM},
    )

    # In-corp, skilled, flagged on, one jump out with a 20-jump range.
    a = views[CHAR_A]
    assert a.skill_gaps == ()
    assert a.in_corp
    assert a.assignment_available
    assert a.qualifies("manufacturing")
    assert a.remote["manufacturing"] == RemoteReach(
        facility_system_id=FACILITY_SYSTEM,
        facility_system_name="Facility",
        system_id=ONE_JUMP,
        system_name="One Jump",
        jumps=1,
        range_jumps=20,
    )
    assert a.remote["manufacturing"].verdict == "in-range"

    # Out-of-corp, sheetless, unlocated, flag off: every state surfaced,
    # never silently dropped — and never silently assigned either.
    b = views[CHAR_B]
    assert b.skill_gaps == (
        SkillGap(skill_id=3380, required=1, held=0),
    )
    assert b.in_corp is False
    assert not b.assignment_available
    assert not b.qualifies()
    assert b.remote["manufacturing"].verdict == "location-unknown"


async def test_remote_flags_never_gate_eligibility(map_db, db_session):
    """The never-silently-assigned pin: a character beyond remote range
    (or on the unreachable island) still qualifies — the flag carries
    where they would need to be; the surface decides, not the gate."""
    db_session.add_all([
        _character(CHAR_A, current_system_id=TWO_JUMP),
        _skill(CHAR_A, 3380, 5),
        # SCM untrained: range 0, same-system only.
    ])
    await db_session.commit()

    views = await assignment_eligibility(
        map_db,
        [CHAR_A],
        TYPHOON_GATE,
        facility_systems={"manufacturing": FACILITY_SYSTEM},
    )
    reach = views[CHAR_A].remote["manufacturing"]
    assert reach.verdict == "out-of-range"
    assert reach.range_jumps == 0
    assert not reach.installable
    assert views[CHAR_A].qualifies("manufacturing")


async def test_unknown_pool_keys_and_empty_roster(map_db, db_session):
    db_session.add(_character(CHAR_A))
    await db_session.commit()
    views = await assignment_eligibility(
        map_db,
        [CHAR_A],
        TYPHOON_GATE,
        facility_systems={"not-a-pool": FACILITY_SYSTEM},
    )
    assert views[CHAR_A].remote == {}
    assert views[CHAR_A].in_corp is None  # no plan corporation given
    assert await assignment_eligibility(map_db, [], TYPHOON_GATE) == {}
