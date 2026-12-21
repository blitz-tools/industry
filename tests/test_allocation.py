"""M9 9b allocation-engine tests (slice 1): the pure assignment engine
— job sizing (pool-fill for slot-bound activities, blueprint-count for
the BPO-bound reaction pool), the two distribution modes (even-split
round-robin throughput baseline; per-node efficiency-weighted
apportionment), per-node eligibility, and the Typhoon ×100 golden
spread re-derived at live inputs (10/10/10 ceilings, 2 originals per
formula, 1 Oxy-Organic Solvents — the corrections the pickup
recorded). Plus the suggest_allocation orchestrator over seeded
skills, roster flags, and the synced blueprints table."""

from datetime import timedelta

import pytest
import pytest_asyncio

from app.assignment import (
    Assignee,
    AssignmentNode,
    CharacterLoad,
    allocate,
    bpo_bound_jobs,
    job_sizes,
    sized_jobs,
    suggest_allocation,
)
from app.db import utc_now
from app.models import Blueprint, Character, Skill

CHAR_A = 1
CHAR_B = 2
CHAR_C = 3
CORP = 98800001

# The live pool profile at pickup: slot families at 5/4 (ceilings 10),
# time skills at 5/5 (manufacturing 0.68). Reaction times read flat 1.0
# until 9c's correction (the recorded riding item), so the golden's
# reaction weighting is uniform — exactly the live roster's shape.
SLOT_SKILLS = {3387: 5, 24625: 4, 3406: 5, 24624: 4, 45748: 5, 45749: 4}
TIME_SKILLS = {3380: 5, 3388: 5}  # Industry 5, Advanced Industry 5


def _assignee(character_id: int, levels: dict | None = None, **fields) -> Assignee:
    sheet = {**SLOT_SKILLS, **TIME_SKILLS, **(levels or {})}
    defaults = dict(
        character_id=character_id,
        ceilings={"manufacturing": 10, "research": 10, "reaction": 10},
        levels=sheet,
        assignment_available=True,
    )
    defaults.update(fields)
    return Assignee(**defaults)


def _node(
    type_id: int,
    phase: int,
    activity_id: int,
    runs: int,
    *,
    mpl: int | None = None,
    blueprint_type_id: int | None = None,
    blueprint_count: int | None = None,
    bpc_capacities: tuple[int, ...] | None = None,
    name: str | None = None,
    requirements: tuple[dict, ...] = (),
) -> AssignmentNode:
    return AssignmentNode(
        type_id=type_id,
        phase=phase,
        activity_id=activity_id,
        runs=runs,
        max_production_limit=mpl,
        blueprint_type_id=blueprint_type_id,
        blueprint_count=blueprint_count,
        bpc_capacities=bpc_capacities,
        name=name,
        requirements=requirements,
    )


LIVE_POOL = [_assignee(CHAR_A), _assignee(CHAR_B), _assignee(CHAR_C)]


# --- Job sizing (the v2 rule at live inputs) ------------------------------------------


def test_sized_jobs_fills_the_pool():
    """Slot-bound sizing: run cap k = min(maxProductionLimit,
    ⌈runs/pool⌉), jobs = ⌈runs/k⌉ — enough jobs to fill the eligible
    pool in one wave, larger when the blueprint's limit binds."""
    assert sized_jobs(5000, 200, 30) == 30  # AIPS ×100: k=167
    assert sized_jobs(2500, 200, 30) == 30  # LSBU ×100: k=84
    assert sized_jobs(100, 40, 30) == 25  # CTR ×100: mpl binds (k=4)
    assert sized_jobs(100, 10, 30) == 25  # Typhoon ×100: k=4
    assert sized_jobs(32, 200, 30) == 16  # a small fuel block: k=2
    assert sized_jobs(90, 200, 30) == 30  # Oxygen blocks: k=3
    # One builder: jobs at the blueprint's own limit, run serially.
    assert sized_jobs(5000, 200, 10) == 25
    # No limit row means a single job; an empty pool assigns nothing.
    assert sized_jobs(5, None, 30) == 5
    assert sized_jobs(5000, 200, 0) == 0
    assert sized_jobs(0, 200, 30) == 0


def test_bpo_bound_jobs_respect_the_job_lock():
    """Reactions are BPO-bound (not copyable): concurrency per formula =
    blueprints held, never slots alone — the counts read from the
    synced table, never assumed per-character."""
    assert bpo_bound_jobs(625, 2) == 2  # the corp's 2 originals
    assert bpo_bound_jobs(88, 1) == 1  # Oxy-Organic Solvents: 1 held
    assert bpo_bound_jobs(250, 5) == 5  # more blueprints than useful
    assert bpo_bound_jobs(100, 0) == 0  # nothing held: nothing assigned


def test_job_sizes_spread_the_remainder():
    """Even-split run counts: the remainder rides the first jobs, sizes
    descending — the end-together objective within one run."""
    assert job_sizes(625, 2) == [313, 312]
    assert job_sizes(2500, 30) == [84] * 10 + [83] * 20
    assert job_sizes(5000, 30) == [167] * 20 + [166] * 10
    assert job_sizes(32, 16) == [2] * 16
    assert job_sizes(88, 1) == [88]


# --- The two distribution modes --------------------------------------------------------


def test_throughput_deals_round_robin_with_a_cursor():
    """The throughput baseline: jobs dealt round-robin over the eligible
    roster, the dealing cursor carrying across nodes so remainders
    spread — per-character totals land within one job."""
    nodes = [_node(10, 1, 1, 33, mpl=200), _node(11, 1, 1, 33, mpl=200)]
    result = allocate(nodes, [_assignee(CHAR_A), _assignee(CHAR_B)])

    by_node = {split.type_id: split for split in result.splits}
    # Pool 20, k=2 → 17 jobs (16×2 runs + 1×1); dealt A,B,A,B,…: A
    # takes 9 jobs (the odd 1-run job lands on A), B 8.
    first = {a.character_id: a for a in by_node[10].assignments}
    assert by_node[10].jobs == 17
    assert (first[CHAR_A].jobs, first[CHAR_A].runs) == (9, 17)
    assert (first[CHAR_B].jobs, first[CHAR_B].runs) == (8, 16)
    # Node two starts where the dealing stopped (B): B 9/17, A 8/16.
    second = {a.character_id: a for a in by_node[11].assignments}
    assert (second[CHAR_B].jobs, second[CHAR_B].runs) == (9, 17)
    assert (second[CHAR_A].jobs, second[CHAR_A].runs) == (8, 16)
    # The chain totals even out.
    assert result.per_character[CHAR_A]["manufacturing"] == CharacterLoad(17, 33)
    assert result.per_character[CHAR_B]["manufacturing"] == CharacterLoad(17, 33)


def test_efficiency_mode_apportions_by_weight():
    """The efficiency mode: weight = 1 ÷ skill time multiplier, jobs
    apportioned by largest remainder, the sized jobs chunk-taken in
    weight order (the fastest builder takes the largest jobs). The
    same node's work demonstrably moves between the modes."""
    nodes = [_node(10, 1, 1, 5000, mpl=200, name="AIPS")]
    skilled = _assignee(CHAR_A)  # mult 0.68
    mid = _assignee(CHAR_B, {3380: 3, 3388: 0})  # mult 0.88
    unskilled = _assignee(CHAR_C, {3380: 0, 3388: 0})  # mult 1.0

    result = allocate(nodes, [skilled, mid, unskilled], mode="efficiency")

    split = result.splits[0]
    assert split.jobs == 30
    by_char = {a.character_id: a for a in split.assignments}
    # Weights 1.4706 / 1.1364 / 1.0 over 30 jobs: quotas 12.23 / 9.45 /
    # 8.32 → floors 12/9/8, the remainder to the largest fraction (B).
    assert by_char[CHAR_A].jobs == 12
    assert by_char[CHAR_B].jobs == 10
    assert by_char[CHAR_C].jobs == 8
    # Chunk-taking in weight order: A takes the 167s, C the 166s.
    assert by_char[CHAR_A].runs == 12 * 167
    assert by_char[CHAR_B].runs == 8 * 167 + 2 * 166
    assert by_char[CHAR_C].runs == 8 * 166

    # The throughput baseline on the same node: everyone equal.
    even = allocate(nodes, [skilled, mid, unskilled], mode="throughput")
    by_char = {a.character_id: a for a in even.splits[0].assignments}
    assert [by_char[c].jobs for c in (CHAR_A, CHAR_B, CHAR_C)] == [10, 10, 10]


def test_eligibility_gates_per_node():
    """Eligibility is per node: skill gaps and the roster flag filter
    the dealing pool; a node nobody qualifies for surfaces unassigned,
    never silently dropped."""
    mfg_gate = ({"skill_id": 3380, "level": 5},)
    rxn_gate = ({"skill_id": 45746, "level": 1},)  # nobody's sheet holds it
    nodes = [
        _node(10, 1, 1, 100, mpl=10, requirements=mfg_gate),
        _node(11, 1, 11, 625, blueprint_count=2, requirements=rxn_gate),
    ]
    holder = _assignee(CHAR_A)
    underleveled = _assignee(CHAR_B, {3380: 3, 3388: 0})
    excluded = _assignee(CHAR_C, assignment_available=False)

    result = allocate(nodes, [holder, underleveled, excluded])

    gated = result.splits[0]
    assert {a.character_id for a in gated.assignments} == {CHAR_A}
    assert gated.jobs == 10  # pool is now one builder's 10 slots
    unheld = result.splits[1]
    assert unheld.jobs == 0
    assert unheld.basis == "unassigned"
    assert unheld.assignments == ()


def test_allocate_edges():
    """No assignees, unknown activity ids, and zero-run nodes all
    degrade to unassigned rows — the engine never raises on an empty
    or partial world."""
    nodes = [
        _node(10, 1, 1, 100, mpl=10),
        _node(11, 1, 99, 100),  # not a slot-pool activity
        _node(12, 1, 1, 0),
    ]
    result = allocate(nodes, [])
    assert [split.jobs for split in result.splits] == [0, 0, 0]
    assert result.per_character == {}
    # An unknown mode is a caller bug, not a degradation.
    with pytest.raises(ValueError):
        allocate(nodes, LIVE_POOL, mode="nonsense")


# --- The Typhoon ×100 golden spread ----------------------------------------------------


def test_golden_typhoon_x100_spread():
    """The reference anchor (TYPHOON-CHAIN.md's work-distribution model)
    re-derived at live inputs: 10/10/10 ceilings, 2 originals per
    formula and 1 Oxy-Organic Solvents (the BPO-bound correction), the
    v2 sizing rule. The even-split round-robin produces near-identical
    manufacturing loads (within three runs); reaction jobs land 4/4/5
    over the BPO-bound formulas, reaction runs honestly uneven (the
    reference's even ~904 came from modeling reactions as copyable)."""
    nodes = [
        # Phase 1 — fuel blocks (manufacturing).
        _node(101, 1, 1, 32, mpl=200, name="Nitrogen Fuel Block"),
        _node(102, 1, 1, 79, mpl=200, name="Hydrogen Fuel Block"),
        _node(103, 1, 1, 32, mpl=200, name="Helium Fuel Block"),
        _node(104, 1, 1, 90, mpl=200, name="Oxygen Fuel Block"),
        # Phase 2 — reactions (BPO-bound).
        _node(201, 2, 11, 250, blueprint_count=2, name="Carbon Polymers"),
        _node(202, 2, 11, 250, blueprint_count=2, name="Sulfuric Acid"),
        _node(203, 2, 11, 625, blueprint_count=2, name="Carbon Fiber"),
        _node(204, 2, 11, 88, blueprint_count=1, name="Oxy-Organic Solvents"),
        _node(205, 2, 11, 625, blueprint_count=2, name="Thermosetting Polymer"),
        # Phase 3 — reactions.
        _node(206, 3, 11, 250, blueprint_count=2, name="Pressurized Oxidizers"),
        _node(207, 3, 11, 625, blueprint_count=2, name="Reinforced Carbon Fiber"),
        # Phase 4 — components (manufacturing).
        _node(301, 4, 1, 5000, mpl=200, name="Auto-Integrity Preservation Seal"),
        _node(302, 4, 1, 100, mpl=40, name="Core Temperature Regulator"),
        _node(303, 4, 1, 2500, mpl=200, name="Life Support Backup Unit"),
        # Phase 5 — the hull.
        _node(401, 5, 1, 100, mpl=10, name="Typhoon"),
    ]

    result = allocate(nodes, LIVE_POOL)

    # Chain totals: 212 jobs / 7,933 mfg runs / 2,713 reaction runs.
    assert sum(split.jobs for split in result.splits) == 212
    mfg = {cid: loads["manufacturing"] for cid, loads in result.per_character.items()}
    assert mfg == {
        CHAR_A: CharacterLoad(67, 2646),
        CHAR_B: CharacterLoad(67, 2648),
        CHAR_C: CharacterLoad(65, 2639),
    }
    rxn = {cid: loads["reaction"] for cid, loads in result.per_character.items()}
    assert rxn == {
        CHAR_A: CharacterLoad(4, 876),
        CHAR_B: CharacterLoad(4, 1062),
        CHAR_C: CharacterLoad(5, 775),
    }

    by_type = {split.type_id: split for split in result.splits}
    # AIPS: 30 jobs sized 20×167 + 10×166, dealt 1,667/1,667/1,666 —
    # the reference's own per-character line.
    aips = {a.character_id: a for a in by_type[301].assignments}
    assert by_type[301].jobs == 30
    assert (aips[CHAR_A].jobs, aips[CHAR_A].runs) == (10, 1667)
    assert (aips[CHAR_B].jobs, aips[CHAR_B].runs) == (10, 1667)
    assert (aips[CHAR_C].jobs, aips[CHAR_C].runs) == (10, 1666)
    assert aips[CHAR_A].run_sizes == (167,) * 7 + (166,) * 3
    # A 625-run formula at 2 originals: two jobs, 313 + 312, two
    # different characters.
    carbon_fiber = {a.character_id: a for a in by_type[203].assignments}
    assert by_type[203].basis == "blueprints"
    assert carbon_fiber[CHAR_A].run_sizes == (313,)
    assert carbon_fiber[CHAR_B].run_sizes == (312,)
    # The single-original formula: one whole job.
    oos = {a.character_id: a for a in by_type[204].assignments}
    assert by_type[204].jobs == 1
    assert oos[CHAR_C].run_sizes == (88,)
    # A small fuel block: 16 jobs of 2, remainder to the first dealer.
    nitrogen = {a.character_id: a for a in by_type[101].assignments}
    assert (nitrogen[CHAR_A].jobs, nitrogen[CHAR_A].runs) == (6, 12)
    assert (nitrogen[CHAR_B].jobs, nitrogen[CHAR_B].runs) == (5, 10)
    assert (nitrogen[CHAR_C].jobs, nitrogen[CHAR_C].runs) == (5, 10)


# --- The orchestrator ------------------------------------------------------------------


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


FORMULA_TYPE = 5001
OOS_TYPE = 5002


@pytest_asyncio.fixture
async def allocation_db(db_session):
    db_session.add_all(
        [
            _character(CHAR_A),
            _character(CHAR_B),
            _character(CHAR_C, available_for_assignment=False),
        ]
    )
    # Sheets: A fully skilled (the live profile), B at Industry 3 with
    # no reaction skills, C sheetless and roster-flagged off.
    db_session.add_all(
        [
            _skill(CHAR_A, skill_id, level)
            for skill_id, level in {**SLOT_SKILLS, **TIME_SKILLS, 45746: 5}.items()
        ]
        + [_skill(CHAR_B, 3387, 5), _skill(CHAR_B, 24625, 4), _skill(CHAR_B, 3380, 3)]
    )
    # The corp's reaction formulas: 2 originals of the main formula,
    # 1 of Oxy-Organic Solvents (the live holdings).
    db_session.add_all(
        [
            Blueprint(
                owner_type="corporation",
                owner_id=CORP,
                item_id=6001,
                type_id=FORMULA_TYPE,
                location_id=60003743,
                location_flag="CorpSAG2",
                quantity=1,
                runs=-1,
                material_efficiency=0,
                time_efficiency=0,
            ),
            Blueprint(
                owner_type="corporation",
                owner_id=CORP,
                item_id=6002,
                type_id=FORMULA_TYPE,
                location_id=60003743,
                location_flag="CorpSAG2",
                quantity=1,
                runs=-1,
                material_efficiency=0,
                time_efficiency=0,
            ),
            Blueprint(
                owner_type="corporation",
                owner_id=CORP,
                item_id=6003,
                type_id=OOS_TYPE,
                location_id=60003743,
                location_flag="CorpSAG2",
                quantity=1,
                runs=-1,
                material_efficiency=0,
                time_efficiency=0,
            ),
        ]
    )
    await db_session.commit()
    return db_session


async def test_suggest_allocation_end_to_end(allocation_db):
    """The orchestrator reads everything the pure engine needs from the
    synced tables — active skill levels (weights and gates), slot
    ceilings (the pool), the roster flag, and the blueprint counts
    (the reaction job-lock) — and returns the same splits the pure
    engine would."""
    nodes = [
        _node(
            301,
            4,
            1,
            5000,
            mpl=200,
            name="AIPS",
            requirements=({"skill_id": 3380, "level": 1},),
        ),
        _node(
            203,
            2,
            11,
            625,
            name="Carbon Fiber",
            blueprint_type_id=FORMULA_TYPE,
            requirements=({"skill_id": 45746, "level": 1},),
        ),
        _node(
            204,
            2,
            11,
            88,
            name="Oxy-Organic Solvents",
            blueprint_type_id=OOS_TYPE,
            requirements=({"skill_id": 45746, "level": 1},),
        ),
    ]

    result = await suggest_allocation(
        allocation_db,
        nodes=nodes,
        character_ids=[CHAR_A, CHAR_B, CHAR_C],
        corporation_id=CORP,
    )

    by_type = {split.type_id: split for split in result.splits}
    # The reaction nodes deal first (phase 2 < 4), leaving the cursor
    # at 3 — so AIPS's 25 jobs (A and B eligible, C roster-flagged
    # off, pool 20, k=200) start dealing at B: B 13, A 12.
    aips = {a.character_id: a for a in by_type[301].assignments}
    assert by_type[301].jobs == 25
    assert (aips[CHAR_A].jobs, aips[CHAR_B].jobs) == (12, 13)
    assert aips[CHAR_A].runs == 12 * 200
    assert aips[CHAR_B].runs == 13 * 200
    # The formula: only A holds Reactions — both BPO jobs to A, the
    # job-lock read from the synced table (2 rows, not assumed).
    assert by_type[203].basis == "blueprints"
    cf = {a.character_id: a for a in by_type[203].assignments}
    assert (cf[CHAR_A].jobs, cf[CHAR_A].runs) == (2, 625)
    assert cf[CHAR_A].run_sizes == (313, 312)
    oos = {a.character_id: a for a in by_type[204].assignments}
    assert (oos[CHAR_A].jobs, oos[CHAR_A].runs) == (1, 88)
    # Rollups: C carries zero rows (flagged off, not silently dropped).
    assert set(result.per_character) == {CHAR_A, CHAR_B, CHAR_C}
    assert result.per_character[CHAR_C]["reaction"] == CharacterLoad(0, 0)
    assert result.per_character[CHAR_B]["reaction"] == CharacterLoad(0, 0)


async def test_suggest_allocation_reads_personal_blueprints_too(allocation_db):
    """Blueprint counts span the plan corporation and the participants
    — a participant's personal original widens the job-lock."""
    allocation_db.add(
        Blueprint(
            owner_type="character",
            owner_id=CHAR_B,
            item_id=6004,
            type_id=OOS_TYPE,
            location_id=60003743,
            location_flag="Hangar",
            quantity=1,
            runs=-1,
            material_efficiency=0,
            time_efficiency=0,
        )
    )
    await allocation_db.commit()
    nodes = [
        _node(
            204,
            2,
            11,
            88,
            name="Oxy-Organic Solvents",
            blueprint_type_id=OOS_TYPE,
            requirements=({"skill_id": 45746, "level": 1},),
        )
    ]

    result = await suggest_allocation(
        allocation_db,
        nodes=nodes,
        character_ids=[CHAR_A, CHAR_B, CHAR_C],
        corporation_id=CORP,
    )

    # B still fails the Reactions gate, so both BPOs deal to A — but
    # the count is read from the pool's holdings (2 rows), proven by
    # the split: without the personal original it would be one job.
    split = result.splits[0]
    assert split.jobs == 2
    assert {a.character_id for a in split.assignments} == {CHAR_A}


async def test_suggest_allocation_empty_roster(allocation_db):
    """An empty roster degrades to unassigned rows, never raises."""
    nodes = [_node(301, 4, 1, 5000, mpl=200, name="AIPS")]
    result = await suggest_allocation(allocation_db, nodes=nodes, character_ids=[])
    assert result.splits[0].jobs == 0
    assert result.per_character == {}
    with pytest.raises(ValueError):
        await suggest_allocation(
            allocation_db, nodes=nodes, character_ids=[CHAR_A], mode="nonsense"
        )


# --- Per-node exclusions (the surface's edit mechanics) -------------------------


def test_allocate_applies_per_node_exclusions():
    """Exclusions key by (type_id, phase) — the surface's per-node
    character toggles: an excluded character leaves that node's dealing
    pool (the jobs re-deal among the rest), everything else untouched.
    Excluding everyone surfaces the node unassigned, never dropped."""
    nodes = [
        _node(10, 1, 1, 100, mpl=10),
        _node(10, 2, 1, 100, mpl=10),  # same type, other phase: unaffected
        _node(11, 1, 1, 100, mpl=10),
    ]
    pair = [_assignee(CHAR_A), _assignee(CHAR_B)]

    result = allocate(
        nodes, pair, exclusions={(10, 1): {CHAR_B}, (11, 1): {CHAR_A, CHAR_B}}
    )

    by_key = {(split.type_id, split.phase): split for split in result.splits}
    # Node (10, 1): one builder left — the pool is their 10 slots, so
    # the 10 mpl-sized jobs all deal to A.
    excluded = by_key[(10, 1)]
    assert {a.character_id for a in excluded.assignments} == {CHAR_A}
    assert excluded.assignments[0].jobs == 10
    # The same type at another phase keeps both builders.
    other_phase = by_key[(10, 2)]
    assert {a.character_id for a in other_phase.assignments} == {CHAR_A, CHAR_B}
    # Excluding everyone surfaces unassigned.
    assert by_key[(11, 1)].jobs == 0
    assert by_key[(11, 1)].basis == "unassigned"
    # Excluding a character who is ineligible anyway is a no-op.
    plain = allocate(
        [_node(11, 1, 1, 100, mpl=10, requirements=({"skill_id": 3380, "level": 5},))],
        [_assignee(CHAR_A), _assignee(CHAR_B, {3380: 3, 3388: 0})],
        exclusions={(11, 1): {CHAR_B}},
    )
    assert {a.character_id for a in plain.splits[0].assignments} == {CHAR_A}


async def test_suggest_allocation_threads_exclusions(allocation_db):
    """The orchestrator applies exclusions after its own reads — the
    surface passes the URL state straight through."""
    nodes = [
        _node(
            203,
            2,
            11,
            625,
            name="Carbon Fiber",
            blueprint_type_id=FORMULA_TYPE,
            requirements=({"skill_id": 45746, "level": 1},),
        )
    ]
    result = await suggest_allocation(
        allocation_db,
        nodes=nodes,
        character_ids=[CHAR_A, CHAR_B],
        corporation_id=CORP,
    )
    # Both BPO jobs deal to A (the only Reactions holder).
    assert {a.character_id for a in result.splits[0].assignments} == {CHAR_A}

    excluded = await suggest_allocation(
        allocation_db,
        nodes=nodes,
        character_ids=[CHAR_A, CHAR_B],
        corporation_id=CORP,
        exclusions={(203, 2): {CHAR_A}},
    )
    # A excluded: nobody eligible — unassigned, never silently reassigned.
    assert excluded.splits[0].jobs == 0
    assert excluded.splits[0].basis == "unassigned"


# --- Copy-bound sizing (issue #219) ----------------------------------------------------


def test_bpc_bound_splits_size_minimal_jobs_first():
    """A copy-backed manufacturing node's deal sizes minimal jobs
    first (issue #333 superseding #219's even split): each job is one
    copy's install sized at the max production limit, so 10 runs
    against three 50-run copies is ONE 10-run job — matching the
    phase plan's honest node row — not the slot pool's 10 one-run
    jobs, and not #219's 4-3-3 spread (the two untouched copies bank
    whole). The lock still states the physical copy count."""
    nodes = [_node(488, 1, 1, 10, mpl=200, bpc_capacities=(50, 50, 50))]
    result = allocate(nodes, LIVE_POOL)

    split = result.splits[0]
    assert split.basis == "blueprints"
    assert split.jobs == 1
    assert split.lock == 3
    sizes = [size for a in split.assignments for size in a.run_sizes]
    assert sizes == [10]
    assert sum(sizes) == 10  # the target never shrinks


def test_bpc_bound_minimal_jobs_match_the_phase_plan():
    """The live plan-1 pin (issue #333): a 20-run target at max
    production limit 10 against seven 10-run invented BPCs deals
    TWO 10-run jobs — the phase plan's shape (ceil(20/10)), consuming
    2 of the 7 copies — never the slot pool's 10 two-run jobs (the
    stale pre-invention deal the wave rendered) and not a 7 × 3
    spread across every copy."""
    nodes = [_node(20, 1, 1, 20, mpl=10, bpc_capacities=(10,) * 7)]
    result = allocate(nodes, LIVE_POOL)

    split = result.splits[0]
    assert split.basis == "blueprints"
    assert split.jobs == 2
    assert split.lock == 7
    sizes = [size for a in split.assignments for size in a.run_sizes]
    assert sizes == [10, 10]
    assert sum(sizes) == 20


def test_bpc_bound_sizes_clamp_per_copy_and_carry_the_shortfall():
    """Sizes clamp to each copy's runs; the shortfall rides one extra
    trailing job (the target never silently shrinks — the runs-short
    gating flags the shortage) while the lock states the physical copy
    count, so the remainder serializes behind a freed copy."""
    nodes = [_node(10, 1, 1, 10, mpl=200, bpc_capacities=(5, 2))]
    result = allocate(nodes, LIVE_POOL)

    split = result.splits[0]
    assert split.jobs == 3  # 5 + 2 + the 3-run remainder
    assert split.lock == 2  # two copies — the remainder waits
    sizes = [size for a in split.assignments for size in a.run_sizes]
    assert sorted(sizes, reverse=True) == [5, 3, 2]


def test_bpc_bound_sizes_respect_the_max_production_limit():
    """The blueprint's own limit clamps each job too — the even split
    gives way, the remainder rides the trailing job."""
    nodes = [_node(10, 1, 1, 10, mpl=4, bpc_capacities=(50, 50))]
    result = allocate(nodes, LIVE_POOL)

    split = result.splits[0]
    sizes = [size for a in split.assignments for size in a.run_sizes]
    assert sorted(sizes, reverse=True) == [4, 4, 2]
    assert split.lock == 2


def test_bpc_bound_shortfall_jobs_never_exceed_the_limit():
    """The owner's live find (2026-12-20, plan 4): a pool-wide
    shortfall rides trailing jobs AT THE LIMIT, never one oversized
    job — 40 runs at maxPL 10 against two 10-run BPCs deals
    [10, 10, 10, 10] (two copy-backed, two flagged-short), never
    [10, 10, 20]: a 20-run job cannot install against 10-run copies,
    and its over-limit size mis-bills the per-job rounding (30+30+59
    instead of 4×30 for base-3 inputs — the 119-instead-of-120 GS
    read)."""
    nodes = [_node(40, 1, 1, 40, mpl=10, bpc_capacities=(10, 10))]
    result = allocate(nodes, LIVE_POOL)

    split = result.splits[0]
    sizes = [size for a in split.assignments for size in a.run_sizes]
    assert sorted(sizes, reverse=True) == [10, 10, 10, 10]
    assert sum(sizes) == 40  # the target never silently shrinks
    assert split.jobs == 4
    assert split.lock == 2  # the physical copy count stands


def test_original_held_nodes_stay_slot_bound():
    """A node with a held original keeps the slot-bound deal — the copy
    track (9d) provisions BPCs against the suggestion, so parallelism
    is extendable there; capping at held blueprints would regress it.
    The chain threads bpc_capacities only for copy-backed nodes."""
    nodes = [_node(10, 1, 1, 10, mpl=200)]
    result = allocate(nodes, LIVE_POOL)

    split = result.splits[0]
    assert split.basis == "slots"
    assert split.lock is None


def test_allocation_jobs_lock_the_copy_count():
    """The scheduler's blueprint job-lock reads the split's lock — the
    copy count for copy-bound manufacturing (never the dealt job count
    when a shortfall remainder past the copies), jobs for reactions,
    nothing for slot-bound splits."""
    from app.scheduler import allocation_jobs

    bpc = [_node(10, 1, 1, 10, mpl=200, bpc_capacities=(5, 2))]
    reaction = [_node(20, 2, 11, 9, blueprint_count=2)]
    slots = [_node(30, 1, 1, 10, mpl=200)]
    allocation = allocate(bpc + reaction + slots, LIVE_POOL)

    jobs = allocation_jobs(
        allocation,
        per_run_seconds={(10, 1): 100.0, (20, 2): 100.0, (30, 1): 100.0},
        multipliers={},
    )
    by_type = {job.type_id: job for job in jobs}
    assert by_type[10].job_lock == 2  # the copies, not the 3 dealt jobs
    assert by_type[20].job_lock == 2  # reactions: the dealt job count
    assert by_type[30].job_lock is None  # slot-bound: no lock
