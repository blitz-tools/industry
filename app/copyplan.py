"""M9 9d slice 1: the copy-vs-direct engine — the pure provisioning
that turns a node's dealt jobs into BPC copy jobs and direct-build
jobs, per the decision rule of record
(reference/chains/TYPHOON-CHAIN.md §Copy-vs-direct):

1. **Queue fits the dead zone (R·t_c ÷ BPOs ≤ T_in): copy everything**
   — copying converts BPO time that couldn't build anyway into
   parallel capacity. No diminishing return inside the dead zone.
2. **Queue overflows and skilled build beats copy per run
   (t_b < t_c): hybrid** — copy full-bore until inputs exist (T_in),
   then build direct for the remainder.
3. **t_b ≥ t_c: copy everything** — copying is per-hour better, so
   the BPO never switches (the phase waits for its copies when they
   overflow; the honest cost).

`T_in` is the input-arrival dead zone: the node's phase start on the
build-only schedule (serial phases deliver together, so a phase's
inputs exist when the previous phase ends). The scheduler runs
two-pass for exactly this: pass one places the build jobs alone and
yields the phase starts; the provisioning reads them; pass two places
build + copy jobs together.

The BPC split rides the assignment engine's suggestion — the recorded
integration hook ("manufacturing stays slot-bound even when few
blueprints are held — the copy layer provisions BPCs against the
suggestion"): each dealt job becomes one BPC of its run size (the
engine's run cap already bounds sizes by maxProductionLimit). The
copy JOBS batch (the corrected mechanic, owner-verified live
2026-12-11): a copy job takes job runs × runs per copy and produces
job_runs ÷ runs_per_copy SEPARATE BPCs, so one node's same-size BPCs
are one batched job per BPO (and per the ~30-day job ceiling) — the
old model's one-copy-job-per-BPC treated the wave count as the BPC
count and strung the one-copy-per-window ladder of #266's original
report. Batched jobs deliver every BPC at completion; consumer gates
wait for the whole queue either way (the phase reads copy_end, the
max), so placement, walls, and parallelism are unchanged — only the
job and wave counts collapse. The hybrid boundary cuts
mid-job: the boundary BPC carries the remaining copy runs, the jobs
past it build DIRECT from the BPO under the blueprint job-lock (one
direct job per BPO at a time — the lock the hybrid rule's per-hour
arithmetic assumes).

Copy times flow through planner.copy_time_seconds — #450's
licensed-keyed model (a5 × 0.75 × licensed × BPCs × hull × skill ×
the lab rig TE), linear in total copy runs; the BPC split is a
placement choice, never a time choice.

Pure module: the scheduler (app/scheduler.py) builds its SchedJobs
from a provision; nothing here touches the DB or the scheduler's
shapes.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

# The verdict vocabulary (the surfaces' display form).
COPY = "copy"
HYBRID = "hybrid"
DIRECT = "direct"

# The in-game copy-job ceiling: one industry job runs at most ~30
# days, so a batched copy larger than this splits across jobs (the
# scheduler's builders enforce it; the provisions carry the split
# count and the BPO count that would fit every job under the cap —
# the more-BPOs call-out's slots).
COPY_JOB_MAX_HOURS = 720.0


@dataclass(frozen=True)
class CopyNodeInput:
    """One copyable node's provisioning inputs: the deal (character →
    run sizes, the BPC shopping list), the per-run times, the BPOs
    held, and the dead zone. `copy_per_run`/`build_per_run` are HOURS
    per run keyed by character (the copy time at the plan's pinned
    copy facility with that character's skill; the skilled build time
    at the node's facility)."""

    type_id: int
    phase: int
    name: str | None
    runs: int
    max_production_limit: int | None
    bpos: int
    dead_zone_hours: float
    dealt: tuple[tuple[int, tuple[int, ...]], ...]  # (character, run sizes)
    copy_per_run: Mapping[int, float]
    build_per_run: Mapping[int, float]
    # The source blueprint — the physical BPO item, the lock domain
    # (#419) — and its maxProductionLimit: how many runs one copy job
    # can put on a BPC, the BPC merge's cap (#418).
    blueprint_type_id: int = 0
    copy_mpl: int | None = None


@dataclass(frozen=True)
class CopyProvision:
    """One node's verdict and its job split: which dealt jobs became
    BPCs (the copy job rides the consuming character), which build
    direct under the BPO job-lock, and the copy queue's wall time at
    BPO parallelism (the lead time the consuming phase waits out)."""

    type_id: int
    phase: int
    name: str | None
    verdict: str
    copy_runs: int
    direct_runs: int
    bpcs: tuple[tuple[int, int], ...]  # (character, runs) per BPC
    direct: tuple[tuple[int, int], ...]  # (character, runs) per job
    copy_hours: float  # the copy queue's wall time at BPO parallelism
    copy_seconds_total: int
    dead_zone_hours: float
    # The 30-day job ceiling's account (the scheduler's builders fill
    # these): extra jobs the cap forced, and the minimum BPO count at
    # which every class fits under the cap (0 = nothing split — the
    # more-BPOs call-out reads here).
    job_cap_splits: int = 0
    bpos_for_cap: int = 0


def _weighted_per_run(
    dealt: Sequence[tuple[int, tuple[int, ...]]],
    per_run: Mapping[int, float],
    runs: int,
) -> float:
    """The deal-weighted per-run time — the honest basis for the
    rule's per-hour comparison (the actual mix of skills as dealt,
    stable regardless of where the hybrid boundary later cuts)."""
    if runs <= 0:
        return 0.0
    total = sum(
        size * per_run.get(character, 0.0)
        for character, sizes in dealt
        for size in sizes
    )
    return total / runs


def provision_copy(node: CopyNodeInput) -> CopyProvision:
    """The rule of record over one node. The caller builds
    CopyNodeInput only for copyable nodes (an original held, a copy
    duration, a deal); a zero dead zone with faster builds goes
    all-direct — the phase-1 shape: no dead zone to monetize, and
    every copy hour would delay the build it feeds."""
    runs = node.runs
    bpos = max(1, node.bpos)
    t_c = _weighted_per_run(node.dealt, node.copy_per_run, runs)
    t_b = _weighted_per_run(node.dealt, node.build_per_run, runs)

    # The verdict: fits → copy everything; overflow with faster builds
    # → hybrid (copy until T_in, direct for the remainder); copying
    # per-hour better → copy everything even past the dead zone.
    queue_hours = runs * t_c / bpos
    if queue_hours <= node.dead_zone_hours or t_c <= t_b:
        copy_runs = runs
    else:
        copy_runs = min(runs, int(node.dead_zone_hours * bpos / t_c))

    # The BPC split (#418): the copy budget merges into as FEW BPCs as
    # the source's copy limit allows — each BPC at the largest
    # runnable size, count = ceil(copy_runs / copy_mpl), never
    # one-per-dealt-job. The old split walked the dealt jobs and made
    # one BPC each (a pool-fill deal's 20×1 met a one-BPO supply and
    # read as twelve 1-run BPCs: thirteen install actions where two
    # serve — the live plan-3 finding, owner-verified). The consuming
    # parallelism rides the BPC count the mpl leaves, no more; the
    # BPCs deal round-robin over the dealt characters.
    bpcs: list[tuple[int, int]] = []
    direct: list[tuple[int, int]] = []
    if copy_runs > 0:
        limit = node.copy_mpl if node.copy_mpl and node.copy_mpl > 0 else copy_runs
        count = max(1, -(-copy_runs // limit))
        sizes = _even_split(copy_runs, count)
        characters = sorted(
            {character for character, _sizes in node.dealt},
            key=lambda character: (
                node.copy_per_run.get(character, float("inf")),
                character,
            ),
        )
        bpcs = [
            (characters[index % len(characters)], size)
            for index, size in enumerate(sizes)
        ]
    # The remainder builds direct, walking the dealt jobs past the
    # copy budget (the boundary job carries the remainder).
    remaining = copy_runs
    for character, sizes in node.dealt:
        for size in sizes:
            if remaining >= size:
                remaining -= size
            elif remaining > 0:
                direct.append((character, size - remaining))
                remaining = 0
            else:
                direct.append((character, size))

    copy_hours_total = sum(
        size * node.copy_per_run.get(character, 0.0)
        for character, size in bpcs
    )
    verdict = (
        COPY if copy_runs >= runs else DIRECT if copy_runs <= 0 else HYBRID
    )
    return CopyProvision(
        type_id=node.type_id,
        phase=node.phase,
        name=node.name,
        verdict=verdict,
        copy_runs=copy_runs,
        direct_runs=runs - copy_runs,
        bpcs=tuple(bpcs),
        direct=tuple(direct),
        copy_hours=copy_hours_total / bpos,
        copy_seconds_total=int(copy_hours_total * 3600),
        dead_zone_hours=node.dead_zone_hours,
    )


# --- The invention-source demand (9d slice 2: M8's copy earmarks) ------------------


# Invention copies are UNGATED (the pickup settle decision): invention
# attempts are the owner's in-game installs, never a scheduled phase,
# so their copies carry a deadline of +infinity — which the copy
# track's phase-ordered queue reads as "after every gated copy"
# (deadline-first: the ungated destination can never starve a gated
# one on a shared BPO lock).
INVENTION_DEADLINE_PHASE = 10**9


@dataclass(frozen=True)
class InventionCopyDemand:
    """One invention overlay's source-BPC copy demand (the Copy →
    Invention destination): the attempt budget netted against the
    owned T1 BPC pool (the Rage chain's 98-of-100 shape — the pool is
    measured inventory, never assumed away), sized per the M8 rule
    (BPC count = min(remaining attempts, the invention slot pool);
    runs per BPC = the even split, capped by the source blueprint's
    max production limit)."""

    source_type_id: int
    source_name: str | None
    blueprint_type_id: int  # the invented (T2) blueprint — the destination key
    blueprint_name: str | None
    attempts: int
    pool_runs: int
    copy_runs: int
    bpcs: tuple[int, ...]  # runs per BPC, largest first
    copy_seconds_total: int = 0  # filled by the orchestrator (needs t_c)
    # The 30-day job ceiling's account, as CopyProvision carries it —
    # filled by the scheduler's invention builder on the `filled`
    # demands the surfaces read.
    job_cap_splits: int = 0
    bpos_for_cap: int = 0
    # The phase whose builds consume the invented BPCs (#420): the
    # copy jobs gate it — a slow copy queue pushes the consuming
    # builds, never the reverse. Defaults to the deadline sentinel
    # (ungated) when the caller cannot resolve a consumer.
    gate_phase: int = 10**9


def _even_split(runs: int, jobs: int) -> list[int]:
    """Even-split run counts, the remainder riding the first jobs
    (largest first) — assignment.job_sizes' rule, inlined to keep this
    module dependency-free."""
    if jobs <= 0 or runs <= 0:
        return []
    base, extra = divmod(runs, jobs)
    return [base + 1] * extra + [base] * (jobs - extra)


def invention_copy_demand(
    *,
    source_type_id: int,
    source_name: str | None,
    blueprint_type_id: int,
    blueprint_name: str | None,
    attempts: int,
    pool_runs: int,
    slot_pool: int,
    max_production_limit: int | None,
    gate_phase: int = INVENTION_DEADLINE_PHASE,
) -> InventionCopyDemand:
    """The M8 sizing over one overlay's source need. A pool that
    covers the budget copies nothing; the remaining attempts split
    across at most the invention slot pool's worth of BPCs (more
    would idle — invention concurrency is the slot pool, and each
    attempt burns one BPC run), each BPC capped by the source
    blueprint's max production limit."""

    copy_runs = max(0, attempts - max(0, pool_runs))
    count = min(copy_runs, max(0, slot_pool))
    if max_production_limit and max_production_limit > 0:
        count = max(count, math.ceil(copy_runs / max_production_limit))
    count = max(count, 1) if copy_runs else 0
    return InventionCopyDemand(
        source_type_id=source_type_id,
        source_name=source_name,
        blueprint_type_id=blueprint_type_id,
        blueprint_name=blueprint_name,
        attempts=attempts,
        pool_runs=pool_runs,
        copy_runs=copy_runs,
        bpcs=tuple(
            _even_split(copy_runs, count)
        ),
        gate_phase=gate_phase,
    )
