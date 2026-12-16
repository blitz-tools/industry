"""#378's shape-selection calculator tests: the posture-governed job
shape — the candidate enumeration (fewest jobs the mpl allows → the
pool-fill parallelism), the Δinput/Δcopy/Δwall costs, the profit-loss
ratio, and the three positions' thresholds (Profit: free parallelism
only; Balanced: the settings-tunable 5%; Throughput: unconstrained).

The goldens ride the plan 2 PAU facts of record (ME 10 on the Sotiyo,
the compound factor 6/7): Crystalline Carbonide (base 31),
Fullerides (base 11), and the base-1 Hypersynaptic Fibers, at 50 runs
against a 10-slot pool. The PAU's seven-job even split is the free
shape of record — the 7-run jobs land on whole numbers and the
8-run job's rounding matches the single-job bill's own.
"""

import pytest

from app.assignment import ChainAllocation, job_sizes, sized_jobs
from app.config import get_settings
from app.planner import ChainNode, ChainPhase, ChainResult, job_split_overrides
from app.shapes import (
    CONVERGE_MAX_PASSES,
    CopyFacts,
    ShapeInput,
    ShapeMaterial,
    allocation_shapes,
    billed_shapes_match,
    mode_threshold,
    select_shape,
)

CC = 16634       # Crystalline Carbonide
FULLERIDES = 16672
HSF = 16681
PAU = 16683


def _pau_facts(
    *,
    originals: int = 20,
    unit_prices: dict | None = None,
    copy: CopyFacts | None = None,
    max_production_limit: int | None = 4000,
) -> ShapeInput:
    """The plan 2 PAU node's bill facts: ME 10 at the Sotiyo —
    ×0.99 hull × ×0.962 T1 rig lowsec, the compound factor exactly
    6/7 — with the three pinned materials at their SDE bases."""
    return ShapeInput(
        type_id=PAU,
        phase=1,
        max_production_limit=max_production_limit,
        materials=(
            ShapeMaterial(type_id=CC, base_qty=31),
            ShapeMaterial(type_id=FULLERIDES, base_qty=11),
            ShapeMaterial(type_id=HSF, base_qty=1),
        ),
        me_percent=10,
        hull_material=0.99,
        rig_me_percent=3.8,
        originals=originals,
        per_run_seconds=4500.0,
        copy=copy,
        unit_prices=unit_prices or {},
    )


# The threshold table picks the posture.
def test_mode_thresholds():
    assert mode_threshold("throughput") is None
    assert mode_threshold("efficiency") == 0.0
    assert mode_threshold("balanced") == get_settings().balanced_profit_loss
    assert get_settings().balanced_profit_loss == 0.05


def test_throughput_takes_the_pool_fill_unchanged():
    """Throughput is unconstrained: the calculator returns the pool-fill
    shape byte-identical to the legacy sizing rule (no regression on
    the pre-#378 deals — plan 2's PAU dealt 10×5)."""
    facts = _pau_facts(originals=20)
    choice = select_shape(facts, runs=50, pool=10, threshold=None, profit=None)
    assert choice.jobs == sized_jobs(50, 4000, 10) == 10
    assert choice.sizes == tuple(job_sizes(50, 10)) == (5,) * 10
    # The record carries the drift the shape fronts: +1 CC, +8 Fullerides
    # against the fewest-jobs bill.
    assert choice.delta_input_qty == {CC: 1, FULLERIDES: 8}
    assert choice.free is False
    assert choice.profit_loss is None  # unconstrained never prices it


def test_profit_takes_free_parallelism_only():
    """Profit (threshold 0%) takes the most parallel shape whose
    per-job roundings sum to the fewest-jobs bill AND that needs no
    new copies. With originals covering the pool, the PAU's free
    shape is seven jobs; the copies case (one BPO held) drops it to
    the single job — the owner's round-1 BPC caveat."""
    facts = _pau_facts(originals=20)
    choice = select_shape(facts, runs=50, pool=10, threshold=0.0, profit=None)
    assert choice.jobs == 7
    assert choice.sizes == (8, 7, 7, 7, 7, 7, 7)
    assert choice.delta_input_qty == {}
    assert choice.free is True

    # One BPO held: every parallel shape needs new BPCs, so the free
    # set collapses to the fewest-jobs baseline.
    lone = select_shape(
        _pau_facts(originals=1), runs=50, pool=10, threshold=0.0, profit=None
    )
    assert lone.jobs == 1
    assert lone.sizes == (50,)


def test_balanced_spends_within_the_threshold():
    """Balanced (threshold 5%): the most parallel shape whose extra
    upfront cost stays within 5% of the plan's profit. Priced at the
    buy side (CC 700, Fullerides 2,000 — HSF never moves, the floor)
    against a 200k-profit plan: eight jobs cost 3 CC + 2 F = 6,100
    (3.05% — taken), nine cost 3 + 5 = 12,100 (6.05% — declined), so
    the posture deals eight jobs — strictly between Profit's seven and
    Throughput's ten."""
    facts = _pau_facts(
        originals=20,
        unit_prices={CC: 700.0, FULLERIDES: 2000.0, HSF: 1000.0},
    )
    choice = select_shape(
        facts, runs=50, pool=10, threshold=0.05, profit=200_000.0
    )
    assert choice.jobs == 8
    assert choice.sizes == (7, 7, 6, 6, 6, 6, 6, 6)
    assert choice.delta_input_qty == {CC: 3, FULLERIDES: 2}
    assert choice.delta_input_cost == pytest.approx(6_100.0)
    assert choice.profit_loss == pytest.approx(6_100.0 / 200_000.0)
    # The same facts under Profit stay at the free seven; under
    # Throughput they take the ten.
    assert (
        select_shape(facts, runs=50, pool=10, threshold=0.0, profit=200_000.0).jobs
        == 7
    )
    assert (
        select_shape(facts, runs=50, pool=10, threshold=None, profit=200_000.0).jobs
        == 10
    )


def test_unmeasurable_costs_degrade_to_free_only():
    """An unpriced material or a missing copy context on a shape that
    needs new BPCs leaves the profit-loss unmeasurable — a threshold
    posture never spends blind, so it keeps the free shapes only;
    Throughput is unaffected."""
    unpriced = _pau_facts(originals=20, unit_prices={CC: 700.0})
    # The seven-job shape is free (integer test — no prices needed);
    # everything above it prices against a missing Fullerides quote
    # and is declined.
    choice = select_shape(
        unpriced, runs=50, pool=10, threshold=0.05, profit=10**9
    )
    assert choice.jobs == 7

    # A node with no profit to spend against (None, or a plan that
    # doesn't profit): threshold postures keep free parallelism only.
    for profit in (None, 0.0, -5_000.0):
        assert (
            select_shape(
                unpriced,
                runs=50,
                pool=10,
                threshold=0.05,
                profit=profit,
            ).jobs
            == 7
        )
        assert (
            select_shape(
                unpriced, runs=50, pool=10, threshold=None, profit=profit
            ).jobs
            == 10
        )


def test_copy_costs_price_into_the_threshold():
    """The BPC caveat is computable: shapes beyond the originals need
    new BPCs, priced at copy install cost (the blueprint's adjusted
    price as the EIV basis, at the pinned copy facility's context —
    the modeled figure). One PAU BPO held, priced at 5M ISK EIV in a
    3%-index lowsec Sotiyo with the FW bonus: the two-job shape's one
    25-run BPC costs ≈8.37M to install, 4.18% of a 200M-profit plan —
    taken under Balanced; the three-job shape (two BPCs, ≈11.05M,
    5.52%) is declined."""
    facts = _pau_facts(
        originals=1,
        unit_prices={CC: 700.0, FULLERIDES: 2000.0, HSF: 1000.0},
        copy=CopyFacts(
            blueprint_type_id=9999,
            per_run_seconds=900,
            adjusted_price=5_000_000.0,
            system_index=0.03,
            structure_type="sotiyo",
            tax_rate=0.007,
            fw_space=True,
        ),
    )
    choice = select_shape(
        facts, runs=50, pool=10, threshold=0.05, profit=200_000_000.0
    )
    assert choice.jobs == 2
    assert choice.sizes == (25, 25)
    # gross = EIV 5M × 25 runs × 3% index × 0.7 FW × 0.95 Sotiyo cost
    # role; taxes = EIV × 25 × (0.7% tax + 4% SCC).
    assert choice.delta_copy_cost == pytest.approx(8_368_750.0)
    assert choice.delta_input_cost == pytest.approx(700.0)  # +1 CC
    assert choice.profit_loss == pytest.approx(8_369_450.0 / 200_000_000.0)
    # Without the copy context the same shape is unmeasurable — the
    # threshold postures fall back to the single job.
    blind = select_shape(
        _pau_facts(
            originals=1,
            unit_prices={CC: 700.0, FULLERIDES: 2000.0, HSF: 1000.0},
        ),
        runs=50,
        pool=10,
        threshold=0.05,
        profit=200_000_000.0,
    )
    assert blind.jobs == 1


def test_the_wall_readout_trades_time_for_upfront():
    """The node-local span readout: more jobs shrink the build span at
    realized concurrency (the pool-fill shape is a tenth of the
    single-job span at a 10-slot pool), and the copy lead adds the BPO
    queue's tie-up when the shape needs new BPCs. Every choice carries
    the fewest-jobs baseline's span beside its own."""
    facts = _pau_facts(originals=20)
    baseline_span = 50 * 4500 / 3600  # one 50-run job ≈ 62.5 h
    profit = select_shape(facts, runs=50, pool=10, threshold=0.0, profit=None)
    parallel = select_shape(facts, runs=50, pool=10, threshold=None, profit=None)
    assert profit.baseline_wall_hours == pytest.approx(baseline_span)
    # Seven jobs over a 10-slot pool: one round of 50/7 runs ≈ 8.93 h.
    assert profit.wall_hours == pytest.approx((50 / 7) * 4500 / 3600)
    # Ten jobs fill the pool: one round of 5 runs ≈ 6.25 h.
    assert parallel.wall_hours == pytest.approx(6.25)

    copying = _pau_facts(
        originals=1,
        copy=CopyFacts(
            blueprint_type_id=9999,
            per_run_seconds=900,
            adjusted_price=None,
            system_index=None,
            structure_type="sotiyo",
            tax_rate=None,
            fw_space=False,
        ),
    )
    lone = select_shape(copying, runs=50, pool=10, threshold=None, profit=None)
    # The ten 5-run jobs run on nine new BPCs (one original covers the
    # tenth) — the nine smallest jobs' 45 copy runs queue at the single
    # BPO: 45 × 900 s ≈ 11.25 h of lead before the build's 6.25 h.
    assert lone.wall_hours == pytest.approx(6.25 + 11.25)


def test_billed_shapes_match_and_the_level_translation():
    """The convergence vocabulary: the deal's (type, phase)-keyed sizes
    translate into the walk's (type, level) override keys (phase =
    depth−1−level), and the stop test reads a chain's billed shapes
    against a fresh deal — dealt nodes compare against the override or
    the even split; not-dealt nodes match by staying even (a stale
    override is the one mismatch that forces another pass)."""
    # A two-phase chain: phase 0 at level 1, phase 1 at level 0.
    node_low = ChainNode(
        type_id=11, name="low", phase=0, qty=10, runs=10, jobs=2,
        activity_id=1, blueprint_type_id=None, products_per_run=1,
        max_production_limit=None, is_target=False, cycle=False,
    )
    node_top = ChainNode(
        type_id=22, name="top", phase=1, qty=5, runs=5, jobs=1,
        activity_id=1, blueprint_type_id=None, products_per_run=1,
        max_production_limit=None, is_target=True, cycle=False,
    )
    chain = ChainResult(
        target_type_id=22,
        units=5,
        phases=[
            ChainPhase(phase=0, nodes=[node_low]),
            ChainPhase(phase=1, nodes=[node_top]),
        ],
        raw_totals=[],
        cycles=[],
    )
    # The even splits: node_low (5, 5) at 2 jobs, node_top (5,).
    dealt = {(11, 0): (5, 5), (22, 1): (5,)}
    assert billed_shapes_match(chain, dealt) is True
    # A subset matching the even splits still matches (not-dealt nodes
    # stay even by definition).
    assert billed_shapes_match(chain, {(11, 0): (5, 5)}) is True
    # A dealt shape off the even split forces the re-resolve.
    assert billed_shapes_match(chain, {(11, 0): (6, 4)}) is False
    # An override bills its own shape (the pass-2 chain): the match
    # test compares those, never the even split.
    node_low.job_sizes = (6, 4)
    assert billed_shapes_match(chain, {(11, 0): (6, 4), (22, 1): (5,)}) is True
    assert billed_shapes_match(chain, {(11, 0): (5, 5), (22, 1): (5,)}) is False
    # A stale override — the node stopped dealing but the chain still
    # bills its shape — is the one mismatch that never rests.
    assert billed_shapes_match(chain, {(22, 1): (5,)}) is False
    node_low.job_sizes = None

    overrides = job_split_overrides(chain.phases, dealt)
    assert overrides == {(11, 1): (5, 5), (22, 0): (5,)}
    # Keys off the chain's structure drop silently — never a KeyError.
    assert job_split_overrides(chain.phases, {(99, 7): (1,)}) == {}


def test_allocation_shapes_and_the_pass_cap():
    """allocation_shapes reads the deal's per-node multisets (sorted
    descending — the bill sums per job, order never matters), and the
    pass cap is the bounded-loop constant of record."""
    from app.assignment import NodeAssignment, NodeSplit

    allocation = ChainAllocation(
        mode="throughput",
        splits=(
            NodeSplit(
                type_id=11, phase=0, activity_id=1, name=None, runs=10,
                jobs=2, basis="slots",
                assignments=(NodeAssignment(1, 2, 10, (6, 4)),),
            ),
            NodeSplit(
                type_id=22, phase=1, activity_id=1, name=None, runs=0,
                jobs=0, basis="unassigned", assignments=(),
            ),
        ),
        per_character={},
    )
    assert allocation_shapes(allocation) == {(11, 0): (6, 4)}
    assert CONVERGE_MAX_PASSES == 4
