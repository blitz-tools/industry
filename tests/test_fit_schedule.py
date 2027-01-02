"""The group scheduler's tests (#277 slice 4): ONE wave system for the
sum of the fit group's member plans — the union's jobs placed against
the shared slot ceilings and blueprint locks, phase-serial over the
union's phase keys, the pool reads excluding every member at once, and
the cache contract (a member's eager invalidation drops the group via
the membership the entry carries)."""


import respx
from sqlalchemy import select

from app.industry import character_slots
from app.models import BuildPlan, FitPlan
from app.scheduler import (
    _fit_schedule_cache,
    invalidate_plan_schedule,
    schedule_fit_plan,
    schedule_plan,
)
from tests.test_fit_entry import (  # noqa: F401
    GUNS,
    QUAKE,
    THRASHER,
    _export_group,
    _fit_db,
    _login,
)
from tests.test_planner_plan import planner_db  # noqa: F401 (fixture)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"

ACTIVITY_POOLS = {1: "manufacturing", 11: "reactions"}


def _ceiling_violations(schedule, ceilings) -> int:
    """Waves whose concurrently-installed jobs exceed a character's
    slot ceiling in that activity's pool — the placement's core
    contract, checked over the UNION (members share the pools)."""
    violations = 0
    for wave in schedule.waves:
        counts: dict[tuple[int, str], int] = {}
        for entry in wave.jobs:
            pool = ACTIVITY_POOLS.get(entry.activity_id)
            if pool is None:
                continue
            key = (entry.character_id, pool)
            counts[key] = counts.get(key, 0) + 1
        for (character_id, pool), count in counts.items():
            ceiling = ceilings.get(character_id, {}).get(pool, 0)
            if count > ceiling:
                violations += 1
    return violations


@respx.mock
async def test_group_schedule_places_the_union(client, planner_db):  # noqa: F811
    """The sum's schedule: every member's dealt jobs place (nothing
    unscheduled), every placed job carries its member tag, and the
    shared slot ceilings hold over the union — members' jobs queue on
    the same characters' slots like one plan's would."""
    await _fit_db(planner_db)
    await _login(client)
    await _export_group(client)
    group = (await planner_db.execute(select(FitPlan))).scalars().one()
    members = (
        (
            await planner_db.execute(
                select(BuildPlan).where(BuildPlan.fit_plan_id == group.id)
            )
        )
        .scalars()
        .all()
    )
    assert len(members) == 3

    schedule = await schedule_fit_plan(planner_db, group=group)
    assert schedule.unscheduled == ()
    assert schedule.waves

    # Every member's jobs are placed and tagged with their plan.
    plan_ids = {
        entry.plan_id
        for wave in schedule.waves
        for entry in wave.jobs
        if entry.plan_id is not None
    }
    assert plan_ids == {member.id for member in members}

    # The shared ceilings hold over the union.
    character_ids = sorted({e.character_id for w in schedule.waves for e in w.jobs})
    slots = await character_slots(planner_db, character_ids)
    ceilings = {
        character_id: {pool: budget.available for pool, budget in budgets.items()}
        for character_id, budgets in slots.items()
    }
    assert _ceiling_violations(schedule, ceilings) == 0

    # Each member's slice reads from the union — the merged waves hold
    # every member's first install.
    member_waves: dict[int, set[int]] = {}
    for wave in schedule.waves:
        for entry in wave.jobs:
            if entry.plan_id is not None:
                member_waves.setdefault(entry.plan_id, set()).add(wave.index)
    assert set(member_waves) == {member.id for member in members}


@respx.mock
async def test_group_schedule_cache_drops_on_member_invalidation(
    client, planner_db  # noqa: F811
):
    """The cache contract: the group entry carries its member ids, so
    any member's eager invalidation (the mutating routes' own call)
    drops the merged schedule — the next read re-derives against the
    mutated member, never serves the stale union."""
    await _fit_db(planner_db)
    await _login(client)
    await _export_group(client)
    group = (await planner_db.execute(select(FitPlan))).scalars().one()
    members = (
        (
            await planner_db.execute(
                select(BuildPlan).where(BuildPlan.fit_plan_id == group.id)
            )
        )
        .scalars()
        .all()
    )

    first = await schedule_fit_plan(planner_db, group=group)
    assert _fit_schedule_cache
    cached = await schedule_fit_plan(planner_db, group=group)
    assert cached is first

    # A member's mutation drops the group — the route-level call knows
    # nothing about the group; the membership is the reverse index.
    invalidate_plan_schedule(members[0].id)
    assert (group.id, 0) not in _fit_schedule_cache
    second = await schedule_fit_plan(planner_db, group=group)
    assert second is not first


@respx.mock
async def test_group_schedule_shares_the_pool_read(client, planner_db):  # noqa: F811
    """The exclusion set: the pool reads exclude every member at once,
    so the union's copy provisions and invention demands net the
    shared source-BPC/BPO pools once — a member's own claims stay
    visible to the group exactly as a plan's stay visible to itself
    (the fit world's members hold no originals, so the union places
    the dealt jobs without provisions; the invariant is the read
    scope, proven by the members' schedules matching their slices)."""
    await _fit_db(planner_db)
    await _login(client)
    await _export_group(client)
    group = (await planner_db.execute(select(FitPlan))).scalars().one()
    members = (
        (
            await planner_db.execute(
                select(BuildPlan).where(BuildPlan.fit_plan_id == group.id)
            )
        )
        .scalars()
        .all()
    )

    merged = await schedule_fit_plan(planner_db, group=group)
    # Each member's own schedule places the same jobs it contributes
    # to the union — the member page and the group read agree on WHAT
    # installs, even when contention moves the WHEN.
    for member in members:
        own = await schedule_plan(planner_db, plan=member)
        member_jobs = sum(
            1
            for wave in merged.waves
            for entry in wave.jobs
            if entry.plan_id == member.id
        )
        own_jobs = sum(len(wave.jobs) for wave in own.waves)
        assert member_jobs == own_jobs
