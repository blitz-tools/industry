"""Pure planner-engine tests (M4): run/job math, the material and time
multiplier chains, install cost, copy time, skill multipliers, and
blueprint selection — hermetic, no DB. Golden values hand-computed
against the pinned multiplier tables (app/facilities.py, live ESI
dogma 2026-11-23) and the reference model's max-skills scenario
(Industry 5 + Advanced Industry 5 = 0.68 — a scenario, not a constant)."""

import pytest

from app.assignment import job_sizes
from app.facilities import RegistrationRow, RigFit
from app.industry import BlueprintRow
from app.planner import (
    adjusted_material_quantity,
    bpc_pool_runs,
    copy_time_seconds,
    install_cost,
    invention_attempt_seconds,
    job_count,
    job_time_seconds,
    pinned_family_factors,
    round_half_up,
    runs_for_units,
    select_blueprint,
    skill_time_multiplier,
)

# Industry 3380 / Advanced Industry 3388 / Reactions 45746 (the
# dogma-pinned skill ids).
INDUSTRY = 3380
ADVANCED_INDUSTRY = 3388
REACTIONS = 45746


def _registration(
    *,
    activity="manufacturing",
    structure_type="azbel",
    security_class="low",
    rigs=None,
    dials=None,
    tax_rate=0.005,
    registration_id=1,
) -> RegistrationRow:
    return RegistrationRow(
        registration_id=registration_id,
        structure_id=1,
        activity=activity,
        structure_name="Test Facility",
        structure_type=structure_type,
        system_id=30002510,
        system_name="Test System",
        security_class=security_class,
        rigs=rigs or [],
        dials=dials or {},
        tax_rate=tax_rate,
        is_default=True,
        supercapital_assembly=False,
        fw_space=False,
    )


def _fit(
    *,
    family="ship",
    me_base=2.0,
    te_base=20.0,
    security=None,
    type_id=37180,
    size="XL",
    tier="t1",
    faction=False,
    calibration=100,
    name="Standup XL-Set Ship Manufacturing Efficiency I",
) -> RigFit:
    """One decoded rig item — the frozen-facts shape a #436 pin
    carries and the walk's family lookups read."""
    return RigFit(
        type_id=type_id,
        name=name,
        family=family,
        size=size,
        tier=tier,
        faction=faction,
        me_base=me_base,
        te_base=te_base,
        calibration=calibration,
        security=security if security is not None else {
            "high": 1.0, "low": 1.9, "null": 2.1,
        },
    )


def _blueprint(
    item_id,
    *,
    me=0,
    te=0,
    runs=-1,
) -> BlueprintRow:
    return BlueprintRow(
        item_id=item_id,
        type_id=998,
        type_name="Typhoon Blueprint",
        icon_kind="bp" if runs == -1 else "bpc",
        material_efficiency=me,
        time_efficiency=te,
        runs=runs,
        location_name="Somewhere",
        location_flag="CorpSAG2",
        owner_name="Someone",
    )


# --- Run and job math -------------------------------------------------------


def test_runs_for_units_products_per_run():
    assert runs_for_units(10, 1) == 10  # ships: 1/run
    assert runs_for_units(750, 3) == 250  # components: 3/run
    assert runs_for_units(1000, 40) == 25  # fuel blocks: 40/run
    assert runs_for_units(1, 3) == 1
    assert runs_for_units(7, 3) == 3  # ceil, not round


def test_job_count_bounded_by_max_production_limit():
    assert job_count(10, 10) == 1
    assert job_count(11, 10) == 2  # the remainder is its own job
    assert job_count(500, 200) == 3
    assert job_count(25, None) == 1  # no limit row: a single job
    assert job_count(0, 10) == 0


def test_round_half_up_at_chain_end():
    assert round_half_up(2.5) == 3
    assert round_half_up(2.4999) == 2
    assert round_half_up(47.5) == 48
    assert round_half_up(0.4) == 0


def test_material_rule_invariants_across_the_shape_space():
    """The systematic safeguard (owner direction 2026-12-16: "accurate
    every time without me coming back"): the per-job rule's invariants
    hold across the whole shape space — every base, run count, and
    factor combination the catalog can produce — so a regression in
    the rounding rule fails here even where no live pin exists. The
    bases come from the SDE mirror (27,947 material rows over 5,057
    blueprints, 4,788 of them the base-1 floor shape); the factors
    are the synced ME × the dogma-pinned hull/rig chain; the RULE is
    the twelve-point PAU series (the test of record above)."""
    import math
    from decimal import Decimal

    def _factor(me: int, hull: float, rig: float) -> Decimal:
        # The app's exact Decimal chain (float arithmetic drifts by
        # ~1e-16 and breaks the closed-form oracle at large bases).
        return (
            (Decimal("1") - Decimal(me) / 100)
            * Decimal(str(hull))
            * (Decimal("1") - Decimal(str(rig)) / 100)
        )

    bases = [1, 2, 3, 4, 5, 10, 11, 27, 31, 55, 100, 8_000_000]
    factors = [
        (0, 1.0, 0.0),      # NPC station, ME 0: factor exactly 1
        (0, 0.99, 0.0),     # EC hull only
        (10, 0.99, 0.0),    # ME 10 + hull
        (10, 0.99, 3.8),    # the Sotiyo pin: 6/7
        (10, 0.99, 4.56),   # T2 rig lowsec
        (2, 0.99, 3.8),     # the #332 shape
    ]
    for me, hull, rig in factors:
        factor = _factor(me, hull, rig)
        for base in bases:
            prev = 0
            for runs in (1, 2, 3, 7, 10, 25, 50, 157):
                got = adjusted_material_quantity(
                    base, runs, me_percent=me, hull_material=hull,
                    rig_me_percent=rig,
                )
                # (a) The one-per-run floor.
                assert got >= runs
                # (b) Never above the undiscounted bill.
                assert got <= base * runs
                # (c) Monotone in runs.
                assert got >= prev, (base, runs, me, hull, rig)
                prev = got
                # (d) At factor 1 the bill is exact.
                if factor == Decimal("1"):
                    assert got == base * runs
                # (e) Single-job shape (an mpl that covers): the closed form.
                single = adjusted_material_quantity(
                    base, runs, me_percent=me, hull_material=hull,
                    rig_me_percent=rig, max_production_limit=runs * 10,
                )
                closed = max(
                    runs, math.ceil(Decimal(base) * runs * factor)
                )
                assert single == closed, (base, runs, me, hull, rig)
            # (f) Splitting never reduces the bill: a ragged job split
            # reads at or above the single-job ceil (more jobs, more
            # per-job roundings) — the acquisition never under-covers
            # a finer install shape.
            for runs in (10, 50):
                whole = adjusted_material_quantity(
                    base, runs, me_percent=me, hull_material=hull,
                    rig_me_percent=rig, max_production_limit=runs * 10,
                )
                ragged = adjusted_material_quantity(
                    base, runs, me_percent=me, hull_material=hull,
                    rig_me_percent=rig, max_production_limit=3,
                )
                assert ragged >= whole


# --- Skill multipliers (dogma-pinned) ----------------------------------------


def test_skill_multiplier_manufacturing_stacks_multiplicatively():
    # Industry 5 (−20%) × Advanced Industry 5 (−15%) = 0.68 — the
    # reference model's max-skills scenario, confirmed by dogma.
    assert skill_time_multiplier(
        "manufacturing", {INDUSTRY: 5, ADVANCED_INDUSTRY: 5}
    ) == pytest.approx(0.68)
    assert skill_time_multiplier(
        "manufacturing", {ADVANCED_INDUSTRY: 1}
    ) == pytest.approx(0.97)
    assert skill_time_multiplier("manufacturing", {}) == 1.0


def test_skill_multiplier_activity_scopes():
    # Industry is manufacturing-only; copying carries Advanced Industry
    # alone; reactions carry the Reactions skill alone (dogma 2660,
    # −4%/level — the 2026-12-04 correction; ×0.80 live at Reactions 5,
    # closing 3.0h × 0.80 × 0.75 Tatara × 0.76 T2 rig = 1.368h/run).
    assert skill_time_multiplier("copying", {INDUSTRY: 5}) == 1.0
    assert skill_time_multiplier("copying", {ADVANCED_INDUSTRY: 5}) == pytest.approx(0.85)
    assert (
        skill_time_multiplier("reactions", {INDUSTRY: 5, ADVANCED_INDUSTRY: 5}) == 1.0
    )
    assert skill_time_multiplier("reactions", {REACTIONS: 5}) == pytest.approx(0.80)
    assert skill_time_multiplier("reactions", {REACTIONS: 3}) == pytest.approx(0.88)
    assert skill_time_multiplier("reactions", {}) == 1.0


# --- Rig factors (#436: per family, per rig item) -------------------------------


def test_family_factors_per_family_and_security():
    """family_factors: only the fitted rig's COVERED families bill, at
    the rig's own security modifiers — the Hammerhead lesson encoded
    (a Sotiyo can cover ships and components, never drones), and the
    Thukker's ×0.1/×1.9/×0.1 reads per item (never the standard
    ×1.0/×1.9/×2.1)."""
    from app.facilities import family_factors

    ship = _fit(family="ship")  # the XL-Set Ship ME I decode
    thukker = _fit(
        family="structure-component",
        type_id=45548,
        security={"high": 0.1, "low": 1.9, "null": 0.1},
        faction=True,
    )
    lab = _fit(family="lab", type_id=37183, me_base=0.0)

    # The owner's verified Sotiyo fit at Amamake (lowsec).
    factors = family_factors([ship, thukker, lab], "low")
    assert factors["ship"] == (pytest.approx(3.8), pytest.approx(38.0))
    # The Thukker maps t1 (−2 × 1.9 = 3.8) — gate 1's resolved quote.
    assert factors["component-advanced"] == (pytest.approx(3.8), pytest.approx(38.0))
    assert factors["component-capital"] == (pytest.approx(3.8), pytest.approx(38.0))
    # Drones never appear: no XL drone rig exists, so no key at all —
    # the walk's .get default (0) is the full-price bill.
    assert "drone" not in factors
    # The lab families decode for display; the walk applies no
    # material discount through them (me_base 0).
    assert factors["copy"] == (0.0, pytest.approx(38.0))

    # The same fit in highsec: the Thukker collapses to ×0.1.
    factors_high = family_factors([ship, thukker], "high")
    assert factors_high["ship"] == (pytest.approx(2.0), pytest.approx(20.0))
    assert factors_high["component-advanced"] == (
        pytest.approx(0.2),
        pytest.approx(2.0),
    )
    # A security class the rig has no modifier for (reactor rigs carry
    # no hisec row) reads 0, never assumed.
    reactor = _fit(
        family="reactor",
        type_id=46496,
        security={"low": 1.0, "null": 1.1},
    )
    factors_reactor = family_factors([reactor], "high")
    assert factors_reactor["reactor-composite"] == (0.0, 0.0)
    assert family_factors([reactor], "low")["reactor-composite"] == (
        pytest.approx(2.0),
        pytest.approx(20.0),
    )
    # Untrusted families decode but cover nothing; the ship sub-splits
    # cover ships flat (the issue's rule — split-boundary verification
    # is the named follow-up).
    assert family_factors([_fit(family="equipment")], "low") == {}
    assert family_factors([_fit(family="ammunition")], "low") == {}
    assert family_factors([_fit(family="structure")], "low") == {}
    assert family_factors([_fit(family="ship-small")], "low")["ship"] == (
        pytest.approx(3.8),
        pytest.approx(38.0),
    )
    assert family_factors([], "low") == {}


def test_rig_fit_label():
    """The fit label (the 2026-12-20 owner direction): the FULL game
    name minus the "Standup " prefix — the compressed labels
    collapsed distinct rigs into near-identical reads, which read as
    missing rigs against an in-game scan."""
    assert _fit().label == "XL-Set Ship Manufacturing Efficiency I"
    # The M-Set ME/TE split items carry their effect in the name.
    assert _fit(
        family="ammunition", me_base=2.0, te_base=0.0, size="M",
        type_id=37158,
        name="Standup M-Set Ammunition Manufacturing Material Efficiency I",
    ).label == "M-Set Ammunition Manufacturing Material Efficiency I"
    assert _fit(
        family="ammunition", me_base=0.0, te_base=20.0, size="M",
        type_id=37150,
        name="Standup M-Set Ammunition Manufacturing Time Efficiency I",
    ).label == "M-Set Ammunition Manufacturing Time Efficiency I"
    # A name without the prefix passes through unchanged.
    assert _fit(name="Custom Rig").label == "Custom Rig"


def test_node_tax_rate_resolves_dials_per_family():
    """#436's tax-granularity rounds: a node's install tax reads its
    family's dial when the structure sets one (capital-ship
    manufacturing, the reaction classes), else the activity
    registration's standard rate; NPC-set (None) and no facility
    read None."""
    from app.planner import node_tax_rate

    facility = _registration(
        tax_rate=0.0075,
        dials={"mfg_capitals": 0.015, "rxn_composite": 0.0075},
    )
    # A capital-ship node: the dial wins.
    assert node_tax_rate(facility, "ship-capital") == pytest.approx(0.015)
    # A standard ship: the registration's rate.
    assert node_tax_rate(facility, "ship") == pytest.approx(0.0075)
    # A reaction class with the dial set, and one without (the
    # fallback).
    assert node_tax_rate(facility, "reactor-composite") == pytest.approx(0.0075)
    assert node_tax_rate(facility, "reactor-hybrid") == pytest.approx(0.0075)
    facility.dials = {"rxn_hybrid": 0.02}
    assert node_tax_rate(facility, "reactor-hybrid") == pytest.approx(0.02)
    assert node_tax_rate(facility, "reactor-composite") == pytest.approx(0.0075)
    # Unset dial keys read the standard rate; no facility reads None.
    assert node_tax_rate(None, "ship") is None
    npc = _registration(tax_rate=None)
    assert node_tax_rate(npc, "ship-capital") is None
    # Capital COMPONENTS stay on the standard rate (the shipyard's
    # dial covers capital SHIPS — the recorded boundary).
    assert node_tax_rate(facility, "component-capital") == pytest.approx(0.0075)


def test_pinned_family_factors_new_and_legacy_shapes():
    """The pin reader: new-shape pins carry the frozen rig set (family
    map + a 0 default for unclassified nodes — the conservative walk);
    legacy single-tier pins keep their exported generic as the DEFAULT
    for every node, classified or not, exactly as exported."""
    security = {"high": 1.0, "low": 1.9, "null": 2.1}
    new_pin = {
        "structure_type": "sotiyo",
        "security_class": "low",
        "rigs": [
            {
                "type_id": 37180,
                "name": "Standup XL-Set Ship Manufacturing Efficiency I",
                "family": "ship",
                "size": "XL",
                "tier": "t1",
                "faction": False,
                "me_base": 2.0,
                "te_base": 20.0,
                "calibration": 100,
                "security": dict(security),
            }
        ],
    }
    family_map, default = pinned_family_factors(new_pin, "manufacturing")
    assert family_map["ship"] == (pytest.approx(3.8), pytest.approx(38.0))
    assert default == (0.0, 0.0)  # unclassified nodes: no discount

    # A fitted-but-uncovered family reads absent → the caller's 0.
    assert family_map.get("drone", default) == (0.0, 0.0)

    # An empty fitted set is a valid new-shape pin (cleared fits).
    family_map, default = pinned_family_factors(
        {"rigs": [], "security_class": "low"}, "manufacturing"
    )
    assert family_map == {} and default == (0.0, 0.0)

    # Legacy: one generic tier for EVERY node (the exported behavior).
    legacy_pin = {
        "structure_type": "sotiyo",
        "security_class": "low",
        "me_rig": "t1",
        "te_rig": "t1",
    }
    family_map, default = pinned_family_factors(legacy_pin, "manufacturing")
    assert family_map == {}
    assert default == (pytest.approx(3.8), pytest.approx(38.0))
    # ...and the legacy reactions tables (reactor ×1.0 low) read their
    # own values, keyed by the passed activity.
    _family_map, default = pinned_family_factors(legacy_pin, "reactions")
    assert default == (pytest.approx(2.0), pytest.approx(20.0))

    # An unpinned shape (a pre-pin export) reads station baselines.
    family_map, default = pinned_family_factors(None, "manufacturing")
    assert family_map == {} and default == (0.0, 0.0)


# --- Material chain -----------------------------------------------------------


def test_material_chain_me_hull_rig():
    # Typhoon tritanium at ME 10, an Azbel (×0.99), no rig: 8M × 10
    # runs × 0.90 × 0.99 = 71,280,000 exactly.
    assert (
        adjusted_material_quantity(
            8_000_000, 10, me_percent=10, hull_material=0.99, rig_me_percent=0.0
        )
        == 71_280_000
    )
    # With a T1 ME rig in lowsec (3.8%): × 0.962.
    assert (
        adjusted_material_quantity(
            8_000_000, 10, me_percent=10, hull_material=0.99, rig_me_percent=3.8
        )
        == 68_571_360
    )
    # A smaller input rounding per job (the #332 supersession): 55 × 10
    # runs × 0.9 × 0.99 × 0.962 = 471.43 → 472 (per-job ceil; the
    # #332-era per-run rounding read 470, round-once-per-node 471).
    assert (
        adjusted_material_quantity(
            55, 10, me_percent=10, hull_material=0.99, rig_me_percent=3.8
        )
        == 472
    )
    # The #332 pin re-read (Guidance Systems, two 10-run jobs at ME 2
    # on the same Sotiyo): per-job ceil at the full chain reads 56 —
    # one 20-run job or two 10-run jobs (2 × ceil(30 × 0.9333324) =
    # 2 × 28) — and the 60 the game charged reproduces as per-job ceil
    # WITHOUT the rig's discount (2 × ceil(10 × 3 × 0.98 × 0.99) =
    # 2 × 30 = 60). The per-run "fix" that landed 60 was the right
    # number for the wrong reason: the rig wasn't in that quote.
    assert (
        adjusted_material_quantity(
            3, 20, me_percent=2, hull_material=0.99, rig_me_percent=3.8
        )
        == 56
    )
    assert (
        adjusted_material_quantity(
            3, 20, me_percent=2, hull_material=0.99, rig_me_percent=3.8,
            max_production_limit=10,
        )
        == 56
    )
    assert (
        adjusted_material_quantity(
            3, 20, me_percent=2, hull_material=0.99, rig_me_percent=0.0,
            max_production_limit=10,
        )
        == 60
    )


def test_material_rounds_per_job_the_pau_series():
    """The validation of record (the owner's 2026-12-16 series, plan
    2's Particle Accelerator Unit at ME 10 on the Amamake Sotiyo —
    ×0.99 hull, ×0.962 T1 rig lowsec, the compound factor exactly
    6/7): the game rounds PER JOB — ceil once over the job's whole
    bill — with a one-per-run floor. Twelve points, exact."""
    kw = dict(me_percent=10, hull_material=0.99, rig_me_percent=3.8)
    # Crystalline Carbonide (base 31): ceil(runs × 31 × 6/7).
    assert adjusted_material_quantity(31, 1, **kw) == 27
    assert adjusted_material_quantity(31, 10, **kw) == 266
    assert adjusted_material_quantity(31, 25, **kw) == 665
    assert adjusted_material_quantity(31, 50, **kw) == 1329
    # Fullerides (base 11): ceil(runs × 11 × 6/7).
    assert adjusted_material_quantity(11, 1, **kw) == 10
    assert adjusted_material_quantity(11, 10, **kw) == 95
    assert adjusted_material_quantity(11, 25, **kw) == 236
    assert adjusted_material_quantity(11, 50, **kw) == 472
    # Hypersynaptic Fibers (base 1): the one-per-run floor holds the
    # run count — the discount never lands (the app's per-run
    # rounding read the same 50 here and still does).
    assert adjusted_material_quantity(1, 1, **kw) == 1
    assert adjusted_material_quantity(1, 10, **kw) == 10
    assert adjusted_material_quantity(1, 25, **kw) == 25
    assert adjusted_material_quantity(1, 50, **kw) == 50


def test_the_thukker_aips_quote_the_resolved_gate():
    """#436's gate 1, resolved live 2026-12-19: the owner quoted an
    Auto-Integrity Preservation Seal job at the fitted Sotiyo — 10
    runs on a ME 10 / TE 20 BPO → 35 Supertensile Plastics / 35
    Nanites / 86 Reinforced Carbon Fiber. The exact −2 mapping (the
    Thukker's dogma 2594, mapped at the t1 value; the 2653 −3.7
    attribute does NOT apply to manufacturing ME): 0.9 × 0.99 ×
    0.962 = 6/7, so ceil(40 × 6/7) = 35 and ceil(100 × 6/7) = 86 —
    the −3.7 mapping (0.9297 factor) reads 34/34/83, refuted, and
    the no-hull counterfactual reads Carbon Fiber 87, refuted (the
    86 pins the Sotiyo hull too)."""
    kw = dict(me_percent=10, hull_material=0.99, rig_me_percent=3.8)
    # The Thukker family_factors entry IS the −2 mapping at lowsec
    # (the decode, not a hand-typed percent).
    thukker = _fit(
        family="structure-component",
        type_id=45548,
        security={"high": 0.1, "low": 1.9, "null": 0.1},
        faction=True,
    )
    from app.facilities import family_factors

    factors = family_factors([thukker], "low")
    assert factors["component-advanced"][0] == pytest.approx(3.8)
    kw = dict(me_percent=10, hull_material=0.99,
              rig_me_percent=factors["component-advanced"][0])
    # The quote, exact: the AIPS's 4/run inputs (Supertensile
    # Plastics, Nanites) bill 4 × 10 × 6/7 = 34.29 → 35, the 10/run
    # Carbon Fiber 10 × 10 × 6/7 = 85.71 → 86.
    assert adjusted_material_quantity(4, 10, **kw) == 35
    assert adjusted_material_quantity(10, 10, **kw) == 86
    # The refuted −3.7 mapping: 34/34/83, never what the walk bills.
    assert adjusted_material_quantity(
        4, 10, me_percent=10, hull_material=0.99, rig_me_percent=7.03
    ) == 34
    assert adjusted_material_quantity(
        10, 10, me_percent=10, hull_material=0.99, rig_me_percent=7.03
    ) == 83


def test_material_bills_the_dealt_job_sizes():
    """The dealt-shape override (#378): the bill sums the per-job
    roundings over exactly the jobs the deal deals — the plan 2 PAU
    drift of record. The node (BPO ME 10/TE 20, mpl 4000, runs 50)
    dealt ten 5-run jobs: the game bills 1,330 Crystalline Carbonide
    and 480 Fullerides at install, while the even-split bill read
    1,329/472 — the acquisition shorted CC by 1 and Fullerides by 8.
    The in-game oracle: a 5-run PAU job at the Sotiyo quotes
    133 CC / 48 F / 5 HSF; ten of them bill 1,330/480/50."""
    kw = dict(me_percent=10, hull_material=0.99, rig_me_percent=3.8)
    # The dealt shape bills its per-job sums.
    assert adjusted_material_quantity(31, 50, job_sizes=[5] * 10, **kw) == 1330
    assert adjusted_material_quantity(11, 50, job_sizes=[5] * 10, **kw) == 480
    assert adjusted_material_quantity(1, 50, job_sizes=[5] * 10, **kw) == 50
    # The even split (mpl 4000 → one 50-run job) still reads the
    # single-job bill when no shape is given — the pre-deal fallback.
    assert (
        adjusted_material_quantity(31, 50, max_production_limit=4000, **kw) == 1329
    )
    assert (
        adjusted_material_quantity(11, 50, max_production_limit=4000, **kw) == 472
    )
    # The FREE parallel shape of record: seven jobs (8,7,7,7,7,7,7)
    # sum exactly the single-job bill — the 7-run jobs land on whole
    # numbers (7 × 6/7 = 6) and the one 8-run job's +0.43 matches the
    # single-job rounding's own +0.43. Efficiency without profit loss.
    assert (
        adjusted_material_quantity(31, 50, job_sizes=[8, 7, 7, 7, 7, 7, 7], **kw)
        == 1329
    )
    assert (
        adjusted_material_quantity(11, 50, job_sizes=[8, 7, 7, 7, 7, 7, 7], **kw)
        == 472
    )
    # A ragged shape beyond the free point: eight jobs (7,7,6,6,6,6,6,6)
    # bill +3 CC / +2 F over the single-job bill.
    assert (
        adjusted_material_quantity(31, 50, job_sizes=[7, 7, 6, 6, 6, 6, 6, 6], **kw)
        == 1332
    )
    assert (
        adjusted_material_quantity(11, 50, job_sizes=[7, 7, 6, 6, 6, 6, 6, 6], **kw)
        == 474
    )
    # Sizes that trail the runs bill what they cover (the convergence
    # loop re-deals over the re-resolved chain, so the stable pass
    # never carries one; the guard keeps the arithmetic honest).
    assert adjusted_material_quantity(31, 50, job_sizes=[5] * 9, **kw) == 1197


def test_dealt_shape_never_reads_below_the_single_job_bill():
    """The split-superadditivity invariant (PR #379's sweep) extended
    to the explicit job_sizes path: whatever ragged shape the deal
    deals, the per-job roundings never sum below the single-job
    ceil — the acquisition never under-covers a finer install shape,
    so billing the dealt shape is always safe to compute."""
    kw = dict(me_percent=10, hull_material=0.99, rig_me_percent=3.8)
    for base in (1, 3, 11, 31, 100):
        for runs in (10, 50):
            single = adjusted_material_quantity(
                base, runs, max_production_limit=runs * 10, **kw
            )
            for jobs in range(2, 11):
                sizes = job_sizes(runs, jobs)
                ragged = adjusted_material_quantity(
                    base, runs, job_sizes=sizes, **kw
                )
                assert ragged >= single, (base, runs, jobs)
                # The floor survives the split too.
                assert ragged >= runs


def test_material_chain_rounds_half_up():
    # 50 × 0.95 (ME 5) at a station, no rig = 47.5 → 48.
    assert (
        adjusted_material_quantity(
            50, 1, me_percent=5, hull_material=1.0, rig_me_percent=0.0
        )
        == 48
    )


def test_material_floor_is_runs():
    # ME can never push a consumable below one per run.
    assert (
        adjusted_material_quantity(
            1, 10, me_percent=10, hull_material=1.0, rig_me_percent=0.0
        )
        == 10
    )


# --- Time chain ---------------------------------------------------------------


def test_time_chain_te_hull_rig_skills():
    # Typhoon (5 h/run) × 10 runs at TE 20, an Azbel (×0.80 hull), a T1
    # TE rig in lowsec (20 × 1.9 = 38%), max skills (0.68):
    # 180,000 × 0.8 × 0.8 × 0.62 × 0.68 = 48,568.32 → 48,568 s.
    assert (
        job_time_seconds(
            18_000,
            10,
            te_percent=20,
            structure_type="azbel",
            activity_key="manufacturing",
            rig_te_percent=38.0,
            skill_multiplier=0.68,
        )
        == 48_568
    )


def test_time_chain_tatara_reaction_time():
    # Reactions read the refinery's reaction_time (Tatara ×0.75) and the
    # Reactions skill's multiplier (×0.80 at level 5 — the live-closed
    # model: 3.0h × 0.80 × 0.75 × 0.76 T2 rig = 1.368h/run).
    assert (
        job_time_seconds(
            1000,
            1,
            te_percent=0,
            structure_type="tatara",
            activity_key="reactions",
            rig_te_percent=0.0,
        )
        == 750
    )
    assert (
        job_time_seconds(
            10_800,
            1,
            te_percent=0,
            structure_type="tatara",
            activity_key="reactions",
            rig_te_percent=24.0,
            skill_multiplier=0.80,
        )
        == 4925  # 10,800 × 0.75 × 0.76 × 0.80 = 4,924.8 → 4,925 s
    )
    # The Athanor carries no reaction-time bonus.
    assert (
        job_time_seconds(
            1000,
            1,
            te_percent=0,
            structure_type="athanor",
            activity_key="reactions",
            rig_te_percent=0.0,
        )
        == 1000
    )


def test_copy_time_hull_skills_and_rig():
    """Copy time (#450's licensed-keyed model): the SDE activity-5
    duration × 0.75 (the rig-free base) × runs × hull time × skill ×
    the lab rig term — never an mpl factor, never blueprint TE. 4
    h/run × 10 runs at an Azbel with AI 5 (0.85), no lab rig:
    14,400 × 0.75 × 10 × 0.80 × 0.85 = 73,440. The same job with a
    −38% lab rig reads × 0.62 = 45,532.8 → 45,533."""
    assert (
        copy_time_seconds(14_400, 10, structure_type="azbel", skill_multiplier=0.85)
        == 73_440
    )
    assert (
        copy_time_seconds(
            14_400,
            10,
            structure_type="azbel",
            skill_multiplier=0.85,
            lab_rig_te_percent=38.0,
        )
        == 45_533
    )


def test_copy_time_has_no_mpl_term():
    """The mpl-keyed table's headline error, gone: per-run copy time
    no longer reads the blueprint's maxProductionLimit at all — the
    old model billed mpl-20 blueprints at 0.93 × a5 × basis, mpl-40
    at 4.65 ×, mpl-200 at 11.625 × (the decoded licensed settings of
    the measurement jobs, clamped); the licensed-keyed model bills
    every blueprint's run at the same 0.75 × hull × skill × rig. A
    1-run copy of the mpl-300 Hammerhead and a 1-run copy of the
    mpl-40 CTR cost the same per run (the old table read them 2.5×
    apart)."""
    hammerhead = copy_time_seconds(
        480, 1, structure_type="sotiyo", skill_multiplier=0.85, lab_rig_te_percent=38.0
    )
    ctr = copy_time_seconds(
        6_400, 1, structure_type="sotiyo", skill_multiplier=0.85, lab_rig_te_percent=38.0
    )
    assert hammerhead == 133  # 480 × 0.465 × 0.595 = 132.804 → 133
    assert ctr == 1_771  # 6,400 × 0.465 × 0.595 = 1,770.72 → 1,771
    # Linear in total runs — the licensed × BPC-count collapse: the
    # signature's `runs` is their product, so the BPC split is a
    # placement choice, never a time choice (the live-history pins
    # below cover licensed 1 through 40 through the one constant).


def test_copy_time_mpl_factors_decode():
    """The historical table's decode (#450, from the synced BPC
    licensed runs): COPY_TIME_MPL_FACTORS reads 0.595 × 0.465 ×
    {2, 10, 25} — the observation basis (Sotiyo 0.70 × AI-5 0.85)
    times the rig-absorbed constant times the measurement jobs'
    licensed settings (Thrasher at 2, CTR/CPG at 10, AIPS/LSBU at
    25), exact to the pins' 6-decimal storage. The table stays as the
    old model's record; nothing reads it."""
    from app.industry import COPY_FACTOR_BASIS, COPY_TIME_MPL_FACTORS

    assert COPY_FACTOR_BASIS == pytest.approx(0.70 * 0.85)
    for mpl, licensed in ((20, 2), (40, 10), (200, 25)):
        assert COPY_TIME_MPL_FACTORS[mpl] == pytest.approx(
            COPY_FACTOR_BASIS * 0.465 * licensed, abs=1e-5
        )


def test_copy_time_reproduces_the_live_history():
    """The synced-job decode as tests (#450): every clean copy job at
    the fitted Sotiyo (hull 0.70, AI-5 0.85, the XL-Set Laboratory
    Optimization I's −38% at lowsec — the 0.465-effective constant,
    both terms of #442's resolution) reproduces exactly through the
    licensed-keyed model: the Sep–Nov jobs at their decoded licensed
    settings AND the December 1-licensed jobs the old table could
    never express (22 of 23 jobs; the one outlier is an NPC-station
    shuttle copy with unclear settings)."""
    live = {
        # (a5, total copy runs): observed total seconds
        (6_400, 100): 177_072,  # CTR, 10 BPCs @ 10 licensed
        (6_400, 40): 70_829,  # CTR, 1 BPC @ 40 licensed
        (1_440, 250): 99_603,  # AIPS/LSBU, 10 BPCs @ 25 licensed
        (1_440, 175): 69_722,  # LSBU, 7 BPCs @ 25 licensed
        (7_200, 40): 79_682,  # Thrasher, 20 BPCs @ 2 licensed
        (1_200, 10): 3_320,  # Station Container, 10 BPCs @ 1 licensed
        (720, 1): 199,  # Scourge Torpedo, 1 BPC @ 1 licensed
        (480, 6): 797,  # Hammerhead I, 6 BPCs @ 1 licensed
    }
    for (a5, runs), observed in live.items():
        assert (
            copy_time_seconds(
                a5,
                runs,
                structure_type="sotiyo",
                skill_multiplier=0.85,
                lab_rig_te_percent=38.0,
            )
            == observed
        ), f"live observation a5={a5} runs={runs}"


def test_copy_time_raitaru_prediction():
    """The portability the split base + rig term buys (#442's
    resolution): a Raitaru (hull 0.85) with the M-Set Blueprint Copy
    Accelerator I at highsec (−20%) reads 0.75 × 0.80 = 0.60 — the
    predicted 1-BPC 10-licensed CTR quote, 27,744s. A prediction, not
    a measurement: the confirming in-game quote lands whenever
    convenient and never gates (the ground rule — decoded constants
    are the measurements)."""
    assert (
        copy_time_seconds(
            6_400,
            10,
            structure_type="raitaru",
            skill_multiplier=0.85,
            lab_rig_te_percent=20.0,
        )
        == 27_744
    )


def test_invention_attempt_reproduces_the_synced_jobs():
    """#442's live pins: every synced invention job at the fitted Sotiyo
    (hull 0.70, AI-5 installers, the XL-Set Laboratory Optimization
    I's −38% at lowsec) reads exactly a8 × attempts × 0.62 through the
    windowed model — the Algos job 682479849 (96,000 × 2 = 70,828
    observed; per-attempt 35,414), the Hammerhead job 683314306
    (15,900 × 8 = 46,923 observed against the model's 46,924 — the
    game's own floor edge at .08), and the four Hammerhead 1-attempt
    jobs (5,865–5,866 observed against the model's 5,866 — the .51
    rounding edge). Six jobs, two blueprints, four decimals."""
    algos = invention_attempt_seconds(
        96_000,
        structure_type="sotiyo",
        skill_multiplier=0.85,
        lab_rig_te_percent=38.0,
    )
    assert algos == 35_414  # × 2 attempts = 70,828, the observed window
    hammerhead = invention_attempt_seconds(
        15_900,
        structure_type="sotiyo",
        skill_multiplier=0.85,
        lab_rig_te_percent=38.0,
    )
    assert hammerhead == 5_866
    # The station baseline and the rig-free read: no lab rig, no
    # hull bonus — the components compose independently.
    assert (
        invention_attempt_seconds(15_900, structure_type="station")
        == 15_900
    )
    assert (
        invention_attempt_seconds(
            15_900, structure_type="station", lab_rig_te_percent=38.0
        )
        == 9_858
    )  # 15,900 × 0.62 = 9,858


# --- Install cost (the EIV composition, pinned 2026-12-10) ----------------------


def test_install_cost_the_algos_hand_check():
    """The pin of record (the owner's live in-game panel, an Algos job
    at Amamake - Police Weapons Facility, 2026-12-10): EIV 1,696,391,
    index 9.32%, FW −30%, Sotiyo role −5%, tax 0.75%, SCC 4% → gross
    105,127, taxes 80,579, total 185,706. Taxes read EIV directly —
    80,579 = 1,696,391 × 4.75% exactly — never the bonused gross. The
    ±1 tolerances are the panel's own display rounding (the index
    reads 9.32% at 2dp; the composition itself is exact)."""
    cost = install_cost(
        {34: 1_696_391},
        {34: 1.0},
        system_index=0.09319,
        structure_type="sotiyo",
        tax_rate=0.0075,
        fw_space=True,
    )
    assert cost.base_value == pytest.approx(1_696_391)
    assert cost.gross == pytest.approx(105_127, abs=1.0)
    assert cost.taxes == pytest.approx(80_579, abs=1.0)
    assert cost.total == pytest.approx(185_706, abs=1.0)


def test_install_cost_full_chain():
    # The EIV bills the UN-adjusted quantities: 8M tritanium × 10 runs
    # × 2.7 Ƶ + 55 CPG × 10 × 100 Ƶ = 216,055,000. Gross = EIV × index
    # 0.0046 × Azbel cost 0.96 = 954,098.88 (no FW flag at this
    # structure); taxes = EIV × (0.5% + 4% SCC) = 9,722,475 — the SCC
    # dwarfs a quiet system's index cost, exactly the in-game shape.
    cost = install_cost(
        {34: 80_000_000, 20410: 550},
        {34: 2.7, 20410: 100.0},
        system_index=0.0046,
        structure_type="azbel",
        tax_rate=0.005,
    )
    assert cost.base_value == pytest.approx(216_055_000)
    assert cost.gross == pytest.approx(954_098.88)
    assert cost.taxes == pytest.approx(9_722_475.0)
    assert cost.total == pytest.approx(10_676_573.88)
    assert cost.priced_types == 2 and cost.missing_types == 0


def test_install_cost_degrades_on_missing_inputs():
    # An unpriced material forces total=None but reports the partial
    # base value and the missing count.
    cost = install_cost(
        {34: 100, 20410: 550},
        {34: 2.7},
        system_index=0.0046,
        structure_type="azbel",
        tax_rate=0.005,
    )
    assert cost.total is None
    assert cost.missing_types == 1 and cost.priced_types == 1
    assert cost.base_value == pytest.approx(270.0)

    # No synced index for the system: same degradation.
    cost = install_cost(
        {34: 100}, {34: 2.7}, system_index=None, structure_type="azbel", tax_rate=None
    )
    assert cost.total is None and cost.system_index is None

    # An NPC-set tax (None) reads 0 — and the SCC keeps applying there:
    # gross = 200 × 0.01 = 2, taxes = 200 × 4% = 8, total 10.
    cost = install_cost(
        {34: 100},
        {34: 2.0},
        system_index=0.01,
        structure_type="station",
        tax_rate=None,
    )
    assert cost.gross == pytest.approx(2.0)
    assert cost.taxes == pytest.approx(8.0)
    assert cost.total == pytest.approx(10.0)

    # A recipe with no materials bills zero, not missing data (the chain
    # walk can hit empty material lists on SDE quirks).
    cost = install_cost({}, {}, system_index=0.01, structure_type="station",
                        tax_rate=None)
    assert cost.total == 0.0 and cost.missing_types == 0


# --- Blueprint selection ---------------------------------------------------------


def test_select_blueprint_originals_first():
    bpo_me8 = _blueprint(1, me=8, te=20, runs=-1)
    bpc_me10 = _blueprint(2, me=10, te=20, runs=25)
    # An original wins over a higher-ME copy: unlimited runs.
    assert select_blueprint([bpc_me10, bpo_me8]) is bpo_me8
    # Among originals, best ME, ties → TE.
    assert select_blueprint([bpo_me8, _blueprint(3, me=10, te=0, runs=-1)]) .item_id == 3
    # Copies only: best ME, ties → TE, then item id.
    assert select_blueprint([bpc_me10, _blueprint(4, me=10, te=24, runs=9)]).item_id == 4


def test_bpc_pool_runs_sums_copies():
    owned = [
        _blueprint(1, runs=-1),  # originals never count
        _blueprint(2, runs=9),
        _blueprint(3, runs=15),
    ]
    assert bpc_pool_runs(owned) == 24
    assert bpc_pool_runs([]) == 0
