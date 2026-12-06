"""M13's training analysis: per-character skill plans toward a target
build.

The gap report (M12) names the pool-level skill surface — one row per
required skill at the max level any chain node demands, with the pool's
best holder. This module splits that surface per character: the gap
between one character's synced skills and the chain's requirements,
read beside their synced skill queue (a queued step that reaches a
requirement is "training" with a finish date, not a gap — the
queue-awareness the skill-queue sync family exists for). The
efficiency half (skills ranked by impact on the target's overall
efficiency, beyond eligibility) is the milestone's second slice; this
module owns the eligibility half.
"""

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .capability import CapabilityMatch
from .db import utc_now
from .esi.assets import KIND_CHAR_SKILL_QUEUE, OWNER_CHARACTER
from .industry import active_skill_levels, skill_queue_steps, type_names
from .models import Character, DataSync

# The row states, in render order (the actionable set first). Static
# scaffolding vocabulary — the surface renders these, never composes
# sentences about them.
STATE_GAP = "gap"
STATE_TRAINING = "training"
STATE_TRAINING_SHORT = "training-short"
STATE_HELD = "held"

_STATE_ORDER = {
    STATE_GAP: 0,
    STATE_TRAINING_SHORT: 1,
    STATE_TRAINING: 2,
    STATE_HELD: 3,
}


@dataclass(frozen=True)
class QueueStep:
    """One synced queue entry relevant to a row: the level it trains to
    and when it lands (None = paused — an Omega-lapsed queue holds
    entries with no finish date)."""

    skill_id: int
    finished_level: int
    queue_position: int
    finish_date: datetime | None


@dataclass(frozen=True)
class TrainingRow:
    """One required skill against one character: the level demanded by
    the chain, the level they hold, and where their queue stands
    against it. `state` is the four-way read above; `queued_to` /
    `queue_finishes` carry the queue position when one exists."""

    skill_id: int
    name: str
    required_level: int
    node_names: tuple[str, ...]
    held_level: int
    queued_to: int | None
    queue_finishes: datetime | None
    state: str


@dataclass(frozen=True)
class CharacterTraining:
    """One character's plan toward the target: their queue's current
    head (what is training right now, name included), the per-skill
    rows, and the held count (the requirement surface's satisfied
    share). `queue_synced` False means no recorded queue sync — an
    unknown queue, never an empty one."""

    character_id: int
    name: str
    queue_synced: bool
    now_training_name: str | None
    now_training_step: QueueStep | None
    now_training_paused: bool
    rows: list[TrainingRow]
    held_count: int


def _queue_reach(
    steps: list, held: int, required: int
) -> tuple[int | None, datetime | None]:
    """(queued_to, finish_date) for one skill's queue steps against one
    requirement: the EARLIEST step that reaches the requirement when
    one exists (the requirement is met when that step lands), else the
    furthest step past what is held (the training-short read). None
    when the queue holds nothing for the skill beyond the held level."""
    ahead = [
        step for step in steps if step.finished_level > held
    ]
    if not ahead:
        return None, None
    reaching = [step for step in ahead if step.finished_level >= required]
    if reaching:
        step = min(reaching, key=lambda s: s.queue_position)
        return step.finished_level, step.finish_date
    step = max(ahead, key=lambda s: s.queue_position)
    return step.finished_level, step.finish_date


async def _queue_synced(db: AsyncSession, character_ids: list[int]) -> set[int]:
    """Character ids with a recorded successful queue sync — the
    honesty read that separates an empty queue from an unknown one."""
    if not character_ids:
        return set()
    rows = (
        await db.execute(
            select(DataSync.owner_id).where(
                DataSync.kind == KIND_CHAR_SKILL_QUEUE,
                DataSync.owner_type == OWNER_CHARACTER,
                DataSync.owner_id.in_(character_ids),
                DataSync.status == "ok",
            )
        )
    ).scalars()
    return set(rows)


def _current_step(steps: list) -> QueueStep | None:
    """The queue's head: the first step with a future finish date (the
    skill in progress, or the next up when paused), else the first
    entry — mirroring the dashboard's live read's rule against the
    synced table."""
    now = utc_now()
    with_dates = sorted(
        (step for step in steps if step.finish_date is not None),
        key=lambda s: s.queue_position,
    )
    for step in with_dates:
        if step.finish_date > now:
            return _step_view(step)
    if with_dates:
        return None  # every dated step already landed
    steps = sorted(steps, key=lambda s: s.queue_position)
    return _step_view(steps[0]) if steps else None


def _step_view(step) -> QueueStep:
    return QueueStep(
        skill_id=step.skill_id,
        finished_level=step.finished_level,
        queue_position=step.queue_position,
        finish_date=step.finish_date,
    )


async def character_training(
    db: AsyncSession,
    match: CapabilityMatch,
    characters: list[Character],
) -> list[CharacterTraining]:
    """The per-character plans for one target's match: each pool
    character's required-skill surface (the match's skill_states — max
    level per skill, node names attached) against their active levels
    and synced queue. Rows sort by state (gaps first) then name; held
    rows stay in the list for the count, and the render shows the
    non-held set."""
    character_ids = [character.character_id for character in characters]
    levels = await active_skill_levels(db, character_ids)
    steps = await skill_queue_steps(db, character_ids)
    synced = await _queue_synced(db, character_ids)

    # Queue steps may name skills the requirement surface doesn't (the
    # head of the queue is usually unrelated to this target) — one
    # names read covers them.
    required_names = {state.skill_id: state.name for state in match.skill_states}
    unnamed = {
        step.skill_id
        for queue in steps.values()
        for step in queue
        if step.skill_id not in required_names
    }
    extra_names = await type_names(db, sorted(unnamed)) if unnamed else {}

    views: list[CharacterTraining] = []
    for character in characters:
        cid = character.character_id
        sheet = levels.get(cid, {})
        queue = steps.get(cid, [])
        by_skill: dict[int, list] = {}
        for step in queue:
            by_skill.setdefault(step.skill_id, []).append(step)

        rows: list[TrainingRow] = []
        for state in match.skill_states:
            held = sheet.get(state.skill_id, 0)
            queued_to, finishes = _queue_reach(
                by_skill.get(state.skill_id, []), held, state.required_level
            )
            if held >= state.required_level:
                row_state = STATE_HELD
            elif queued_to is not None and queued_to >= state.required_level:
                row_state = STATE_TRAINING
            elif queued_to is not None:
                row_state = STATE_TRAINING_SHORT
            else:
                row_state = STATE_GAP
            rows.append(
                TrainingRow(
                    skill_id=state.skill_id,
                    name=state.name,
                    required_level=state.required_level,
                    node_names=state.node_names,
                    held_level=held,
                    queued_to=queued_to,
                    queue_finishes=finishes,
                    state=row_state,
                )
            )
        rows.sort(
            key=lambda row: (
                _STATE_ORDER[row.state],
                row.name,
            )
        )

        head = _current_step(queue) if queue else None
        head_name = None
        head_paused = False
        if head is not None:
            head_name = required_names.get(
                head.skill_id
            ) or extra_names.get(head.skill_id)
            head_paused = head.finish_date is None
        views.append(
            CharacterTraining(
                character_id=cid,
                name=character.name,
                queue_synced=cid in synced,
                now_training_name=head_name,
                now_training_step=head,
                now_training_paused=head_paused,
                rows=rows,
                held_count=sum(
                    1 for row in rows if row.state == STATE_HELD
                ),
            )
        )
    return views
