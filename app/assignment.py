"""M9's assignment-eligibility layer (slice 2): who can install what,
and from where. Pure verdicts over the slice-1 slot math — the 9b
assignment engine and the 9c scheduler consume these; nothing here
assigns work, it gates and flags.

The vocabulary of record (MILESTONES.md M9): eligibility is skills
first (required levels from the SDE activity-skills mirror or a plan
node's snapshotted gates), then slots, then the roster's
available-for-assignment flag (the opt-out — today every rostered
character is offered). Corporation membership and remote-install
reach never gate eligibility: an out-of-corp participant carries the
distribution step, and a character outside remote range of the
facility is FLAGGED with where they would need to be — never
silently assigned, never silently dropped.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .industry import (
    SLOT_POOLS,
    SlotBudget,
    active_skill_levels,
    character_slots,
    jump_distances,
    remote_range_jumps,
    system_names,
)
from .models import Character


@dataclass(frozen=True)
class SkillGap:
    """One unmet skill requirement: the level required against the
    level actually held (0 when not trained at all) — the
    underleveled-holder state, distinct from no-holder."""

    skill_id: int
    required: int
    held: int


@dataclass(frozen=True)
class RemoteReach:
    """One character's remote-install position against one facility
    system: where they are, how many gates away that is, and the range
    their family's remote skill grants (0 = same-system only)."""

    facility_system_id: int
    facility_system_name: str | None
    system_id: int | None  # synced current system; None = never synced
    system_name: str | None
    jumps: int | None  # None: location unknown or no gate path
    range_jumps: int

    @property
    def verdict(self) -> str:
        """same-system | in-range | out-of-range | location-unknown |
        unreachable — the flag vocabulary (static scaffolding; the
        surface renders these, never composes sentences)."""
        if self.system_id is None:
            return "location-unknown"
        if self.jumps is None:
            return "unreachable"
        if self.jumps == 0:
            return "same-system"
        return "in-range" if self.jumps <= self.range_jumps else "out-of-range"

    @property
    def installable(self) -> bool:
        """Whether a job installs without travel: same system always
        works, anything within range works, everything else is the
        flag (travel to within range, or install from where they are
        is impossible)."""
        return self.verdict in ("same-system", "in-range")


@dataclass(frozen=True)
class AssignmentEligibility:
    """One character's position against an install context: the skill
    gates in question, their per-pool slot budgets, the roster flag,
    corp membership against the plan's corporation, and the remote
    reach per facility system in scope (keyed by slot-pool family)."""

    character_id: int
    skill_gaps: tuple[SkillGap, ...]
    slots: dict[str, SlotBudget]
    assignment_available: bool
    in_corp: bool | None  # None: no plan corporation to compare against
    remote: dict[str, RemoteReach]

    @property
    def skills_hold(self) -> bool:
        return not self.skill_gaps

    def qualifies(self, pool: str | None = None) -> bool:
        """The per-node eligibility the 9b suggestions filter on:
        skills held and the roster flag on, plus a free slot in the
        named pool when the node's activity is known. Corp membership
        and remote reach stay flags, never gates."""
        if self.skill_gaps or not self.assignment_available:
            return False
        if pool is not None:
            return self.slots[pool].available > 0
        return True


def skill_gaps(
    levels: Mapping[int, int], requirements: list[dict]
) -> tuple[SkillGap, ...]:
    """The unmet requirements from a skills_json-shaped gate list
    ({skill_id, level} rows — plan nodes' snapshots and the mirror's
    recipe reads both produce it) against one character's active
    levels. An empty tuple: every gate holds."""
    gaps = [
        SkillGap(
            skill_id=requirement["skill_id"],
            required=requirement["level"],
            held=levels.get(requirement["skill_id"], 0),
        )
        for requirement in requirements
        if levels.get(requirement["skill_id"], 0) < requirement["level"]
    ]
    return tuple(sorted(gaps, key=lambda gap: gap.skill_id))


async def assignment_eligibility(
    db: AsyncSession,
    character_ids: list[int],
    requirements: list[dict],
    *,
    plan_corporation_id: int | None = None,
    facility_systems: Mapping[str, int] | None = None,
) -> dict[int, AssignmentEligibility]:
    """The M9 eligibility read for a roster slice against one install
    context: the skill gates (requirements), the plan's corporation
    (out-of-corp participants carry the distribution step), and the
    facility systems in scope keyed by slot-pool family (each gains a
    RemoteReach verdict from the character's synced location and
    family remote skill). Characters with no synced sheet read base
    slots and every gate unheld — surfaced, never assumed eligible."""
    if not character_ids:
        return {}
    levels = await active_skill_levels(db, character_ids)
    slots = await character_slots(db, character_ids)
    characters = (
        (
            await db.execute(
                select(Character).where(
                    Character.character_id.in_(character_ids)
                )
            )
        )
        .scalars()
        .all()
    )
    by_id = {character.character_id: character for character in characters}

    facilities = dict(facility_systems or {})
    # One BFS per distinct facility system covers every character's
    # location; names resolve in one read for facilities and locations.
    distances: dict[int, dict[int, int | None]] = {}
    location_ids = [
        character.current_system_id
        for character in characters
        if character.current_system_id is not None
    ]
    for system_id in set(facilities.values()):
        distances[system_id] = await jump_distances(
            db, system_id, location_ids
        )
    names = await system_names(
        db,
        list(set(facilities.values()))
        + [character.current_system_id for character in characters],
    )

    views: dict[int, AssignmentEligibility] = {}
    for character_id in character_ids:
        character = by_id.get(character_id)
        sheet = levels.get(character_id, {})
        remote: dict[str, RemoteReach] = {}
        for pool_key, facility_system_id in facilities.items():
            if pool_key not in SLOT_POOLS:
                continue
            location = character.current_system_id if character else None
            jumps = (
                distances[facility_system_id].get(location)
                if location is not None
                else None
            )
            remote[pool_key] = RemoteReach(
                facility_system_id=facility_system_id,
                facility_system_name=names.get(facility_system_id),
                system_id=location,
                system_name=names.get(location) if location else None,
                jumps=jumps,
                range_jumps=remote_range_jumps(pool_key, sheet),
            )
        views[character_id] = AssignmentEligibility(
            character_id=character_id,
            skill_gaps=skill_gaps(sheet, requirements),
            slots=slots[character_id],
            assignment_available=(
                character.available_for_assignment if character else False
            ),
            in_corp=(
                None
                if plan_corporation_id is None or character is None
                else character.corporation_id == plan_corporation_id
            ),
            remote=remote,
        )
    return views
