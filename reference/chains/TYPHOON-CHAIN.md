# The Typhoon chain — full reference

The completely expanded production chain for the **Typhoon** (T1
battleship, type 644, blueprint 998) at target quantity ×1 — the
worked example M5's chain resolution gets checked against — plus the
×100 work-distribution models that M9's job assignment gets checked
against (v1: slot-spread; v2: time-balanced with copy/reaction BPO (Blueprint Original)
constraints, target-count timelines, and BPO obtainment
recommendations). This file exists because the full expansions are
too heavy for `MILESTONES.md` or `TODO.md`, but the detail matters:
batch sizes, per-run product quantities, shared intermediates, the
raw-material totals, and the slot-distribution shape all inform the
resolver's and assignment engine's design.

Provenance: read directly from the live SDE (Static Data Export) mirror (`sde_*` tables,
release 2026-11-13) on 2026-11-16; the v2 model's time basis
re-derived at live inputs on 2026-12-04 (dogma-verified skill
multipliers, the synced blueprints table's held counts, live slot
ceilings — see the v2 section). Expansion rule: for each required
type, find its producing blueprint (manufacturing = activity 1,
reactions = activity 11), compute runs = ⌈needed ÷ product-per-run⌉,
multiply inputs by runs, recurse; types with no producing blueprint
are `[raw]` terminators. Re-run the same queries after each SDE
release if the numbers drift.

Conventions: `x<N>` is the quantity required at that node (already
multiplied up to the target count); `(N runs, P/run)` is the run
count with the recipe's product-per-run; `[raw]` marks a
non-buildable terminator.

## Per-branch tree (Typhoon ×1)

The recipe view — every branch shown, shared intermediates repeated
under each parent. 177 nodes.

```text
- Typhoon x1 [manufacturing] (1 run)
  - Core Temperature Regulator x1 [manufacturing] (1 run)
    - Chiral Structures x100  [raw]
    - Water x100  [raw]
    - Pressurized Oxidizers x500 [reaction] (3 runs, 200/run)
      - Carbon Polymers x600 [reaction] (3 runs, 200/run)
        - Helium Fuel Block x15 [manufacturing] (1 run, 40/run)
          - Robotics x1  [raw]
          - Enriched Uranium x4  [raw]
          - Mechanical Parts x4  [raw]
          - Coolant x9  [raw]
          - Strontium Clathrates x20  [raw]
          - Oxygen x22  [raw]
          - Heavy Water x170  [raw]
          - Liquid Ozone x350  [raw]
          - Helium Isotopes x450  [raw]
        - Hydrocarbons x300  [raw]
        - Silicates x300  [raw]
      - Sulfuric Acid x600 [reaction] (3 runs, 200/run)
        - Nitrogen Fuel Block x15 [manufacturing] (1 run, 40/run)
          - Robotics x1  [raw]
          - Enriched Uranium x4  [raw]
          - Mechanical Parts x4  [raw]
          - Coolant x9  [raw]
          - Strontium Clathrates x20  [raw]
          - Oxygen x22  [raw]
          - Heavy Water x170  [raw]
          - Liquid Ozone x350  [raw]
          - Nitrogen Isotopes x450  [raw]
        - Atmospheric Gases x300  [raw]
        - Evaporite Deposits x300  [raw]
      - Oxy-Organic Solvents x3 [reaction] (1 run, 10/run)
        - Oxygen Fuel Block x5 [manufacturing] (1 run, 40/run)
          - Robotics x1  [raw]
          - Enriched Uranium x4  [raw]
          - Mechanical Parts x4  [raw]
          - Coolant x9  [raw]
          - Strontium Clathrates x20  [raw]
          - Oxygen x22  [raw]
          - Heavy Water x170  [raw]
          - Liquid Ozone x350  [raw]
          - Oxygen Isotopes x450  [raw]
        - Hydrocarbons x2,000  [raw]
        - Atmospheric Gases x2,000  [raw]
    - Reinforced Carbon Fiber x500 [reaction] (3 runs, 200/run)
      - Carbon Fiber x600 [reaction] (3 runs, 200/run)
        - Hydrogen Fuel Block x15 [manufacturing] (1 run, 40/run)
          - Robotics x1  [raw]
          - Enriched Uranium x4  [raw]
          - Mechanical Parts x4  [raw]
          - Coolant x9  [raw]
          - Strontium Clathrates x20  [raw]
          - Oxygen x22  [raw]
          - Heavy Water x170  [raw]
          - Liquid Ozone x350  [raw]
          - Hydrogen Isotopes x450  [raw]
        - Hydrocarbons x300  [raw]
        - Evaporite Deposits x300  [raw]
      - Oxy-Organic Solvents x3 [reaction] (1 run, 10/run)
        - Oxygen Fuel Block x5 [manufacturing] (1 run, 40/run)
          - Robotics x1  [raw]
          - Enriched Uranium x4  [raw]
          - Mechanical Parts x4  [raw]
          - Coolant x9  [raw]
          - Strontium Clathrates x20  [raw]
          - Oxygen x22  [raw]
          - Heavy Water x170  [raw]
          - Liquid Ozone x350  [raw]
          - Oxygen Isotopes x450  [raw]
        - Hydrocarbons x2,000  [raw]
        - Atmospheric Gases x2,000  [raw]
      - Thermosetting Polymer x600 [reaction] (3 runs, 200/run)
        - Oxygen Fuel Block x15 [manufacturing] (1 run, 40/run)
          - Robotics x1  [raw]
          - Enriched Uranium x4  [raw]
          - Mechanical Parts x4  [raw]
          - Coolant x9  [raw]
          - Strontium Clathrates x20  [raw]
          - Oxygen x22  [raw]
          - Heavy Water x170  [raw]
          - Liquid Ozone x350  [raw]
          - Oxygen Isotopes x450  [raw]
        - Atmospheric Gases x300  [raw]
        - Silicates x300  [raw]
  - Life Support Backup Unit x75 [manufacturing] (25 runs, 3/run)
    - Test Cultures x200  [raw]
    - Viral Agent x200  [raw]
    - Reinforced Carbon Fiber x250 [reaction] (2 runs, 200/run)
      - Carbon Fiber x400 [reaction] (2 runs, 200/run)
        - Hydrogen Fuel Block x10 [manufacturing] (1 run, 40/run)
          - Robotics x1  [raw]
          - Enriched Uranium x4  [raw]
          - Mechanical Parts x4  [raw]
          - Coolant x9  [raw]
          - Strontium Clathrates x20  [raw]
          - Oxygen x22  [raw]
          - Heavy Water x170  [raw]
          - Liquid Ozone x350  [raw]
          - Hydrogen Isotopes x450  [raw]
        - Hydrocarbons x200  [raw]
        - Evaporite Deposits x200  [raw]
      - Oxy-Organic Solvents x2 [reaction] (1 run, 10/run)
        - Oxygen Fuel Block x5 [manufacturing] (1 run, 40/run)
          - Robotics x1  [raw]
          - Enriched Uranium x4  [raw]
          - Mechanical Parts x4  [raw]
          - Coolant x9  [raw]
          - Strontium Clathrates x20  [raw]
          - Oxygen x22  [raw]
          - Heavy Water x170  [raw]
          - Liquid Ozone x350  [raw]
          - Oxygen Isotopes x450  [raw]
        - Hydrocarbons x2,000  [raw]
        - Atmospheric Gases x2,000  [raw]
      - Thermosetting Polymer x400 [reaction] (2 runs, 200/run)
        - Oxygen Fuel Block x10 [manufacturing] (1 run, 40/run)
          - Robotics x1  [raw]
          - Enriched Uranium x4  [raw]
          - Mechanical Parts x4  [raw]
          - Coolant x9  [raw]
          - Strontium Clathrates x20  [raw]
          - Oxygen x22  [raw]
          - Heavy Water x170  [raw]
          - Liquid Ozone x350  [raw]
          - Oxygen Isotopes x450  [raw]
        - Atmospheric Gases x200  [raw]
        - Silicates x200  [raw]
  - Auto-Integrity Preservation Seal x150 [manufacturing] (50 runs, 3/run)
    - Supertensile Plastics x200  [raw]
    - Nanites x200  [raw]
    - Reinforced Carbon Fiber x500 [reaction] (3 runs, 200/run)
      - Carbon Fiber x600 [reaction] (3 runs, 200/run)
        - Hydrogen Fuel Block x15 [manufacturing] (1 run, 40/run)
          - Robotics x1  [raw]
          - Enriched Uranium x4  [raw]
          - Mechanical Parts x4  [raw]
          - Coolant x9  [raw]
          - Strontium Clathrates x20  [raw]
          - Oxygen x22  [raw]
          - Heavy Water x170  [raw]
          - Liquid Ozone x350  [raw]
          - Hydrogen Isotopes x450  [raw]
        - Hydrocarbons x300  [raw]
        - Evaporite Deposits x300  [raw]
      - Oxy-Organic Solvents x3 [reaction] (1 run, 10/run)
        - Oxygen Fuel Block x5 [manufacturing] (1 run, 40/run)
          - Robotics x1  [raw]
          - Enriched Uranium x4  [raw]
          - Mechanical Parts x4  [raw]
          - Coolant x9  [raw]
          - Strontium Clathrates x20  [raw]
          - Oxygen x22  [raw]
          - Heavy Water x170  [raw]
          - Liquid Ozone x350  [raw]
          - Oxygen Isotopes x450  [raw]
        - Hydrocarbons x2,000  [raw]
        - Atmospheric Gases x2,000  [raw]
      - Thermosetting Polymer x600 [reaction] (3 runs, 200/run)
        - Oxygen Fuel Block x15 [manufacturing] (1 run, 40/run)
          - Robotics x1  [raw]
          - Enriched Uranium x4  [raw]
          - Mechanical Parts x4  [raw]
          - Coolant x9  [raw]
          - Strontium Clathrates x20  [raw]
          - Oxygen x22  [raw]
          - Heavy Water x170  [raw]
          - Liquid Ozone x350  [raw]
          - Oxygen Isotopes x450  [raw]
        - Atmospheric Gases x300  [raw]
        - Silicates x300  [raw]
  - Megacyte x1,950  [raw]
  - Zydrine x3,900  [raw]
  - Nocxium x15,600  [raw]
  - Isogen x130,000  [raw]
  - Mexallon x390,000  [raw]
  - Pyerite x2,600,000  [raw]
  - Tritanium x5,200,000  [raw]
```

## Aggregated phases (shared intermediates merged)

What M5's shared-quantity aggregation produces: same-type
requirements merge per phase, then round runs once — not per parent.
Phases count up in build order (decided 2026-11-18): raw-material
terminators sit at phase 0, the deepest buildable layer (fuel blocks)
is phase 1, the target is the highest number.

| Phase | Node | Qty | Activity | Runs |
|---|---|---|---|---|
| 5 | Typhoon | 1 | manufacturing | 1 |
| 4 | Core Temperature Regulator | 1 | manufacturing | 1 |
| 4 | Life Support Backup Unit | 75 | manufacturing | 25 |
| 4 | Auto-Integrity Preservation Seal | 150 | manufacturing | 50 |
| 3 | Pressurized Oxidizers | 500 | reaction | 3 |
| 3 | Reinforced Carbon Fiber | 1,250 | reaction | 7 |
| 2 | Carbon Polymers | 600 | reaction | 3 |
| 2 | Sulfuric Acid | 600 | reaction | 3 |
| 2 | Oxy-Organic Solvents | 10 | reaction | 1 |
| 2 | Carbon Fiber | 1,400 | reaction | 7 |
| 2 | Thermosetting Polymer | 1,400 | reaction | 7 |
| 1 | Helium Fuel Block | 15 | manufacturing | 1 |
| 1 | Nitrogen Fuel Block | 15 | manufacturing | 1 |
| 1 | Oxygen Fuel Block | 40 | manufacturing | 1 |
| 1 | Hydrogen Fuel Block | 35 | manufacturing | 1 |

**Aggregation savings** (per-branch → aggregated run counts):
Reinforced Carbon Fiber 3+2+3 = 8 → **7** runs; Carbon Fiber
600+400+600 → 1,400 = **7** runs (8 per-branch); Oxy-Organic
Solvents 3+2+3 = 8 needed → **10 = 1 run** (3 per-branch); Hydrogen
Fuel Block 40 → 35; Oxygen Fuel Block 50 → 40. This is the
per-phase-rounds-once payoff, and the same lever the M9
BPC (Blueprint Copy)/slot-splitting math pulls in the other direction.

## Raw-material acquisition table (Typhoon ×1)

All terminators summed across the whole chain — what to obtain, by
category and in-game mechanic. Reprocessing, PI (Planetary Industry), and ice products
are inputs to *acquire*, not plan: the chain planner stops here.

| Minerals | Qty | | Moon materials | Qty |
|---|---|---|---|---|
| Tritanium | 5,200,000 | | Hydrocarbons | 3,000 |
| Pyerite | 2,600,000 | | Atmospheric Gases | 3,000 |
| Mexallon | 390,000 | | Silicates | 1,000 |
| Isogen | 130,000 | | Evaporite Deposits | 1,000 |
| Nocxium | 15,600 | | | |
| Zydrine | 3,900 | | | |
| Megacyte | 1,950 | | | |

| PI commodities | Qty | | Ice products | Qty |
|---|---|---|---|---|
| Test Cultures | 200 | | Liquid Ozone | 1,400 |
| Viral Agent | 200 | | Heavy Water | 680 |
| Supertensile Plastics | 200 | | Helium Isotopes | 450 |
| Nanites | 200 | | Nitrogen Isotopes | 450 |
| Chiral Structures | 100 | | Oxygen Isotopes | 450 |
| Water | 100 | | Hydrogen Isotopes | 450 |
| Coolant | 36 | | Oxygen | 88 |
| Enriched Uranium | 16 | | Strontium Clathrates | 80 |
| Mechanical Parts | 16 | | | |
| Robotics | 4 | | | |

## Mechanics the expansion established

- **Reactions produce in batches**: most reaction formulas yield
  200/run (Oxy-Organic Solvents 10/run) — run counts stay small
  while quantities run large. Ceil-rounding shows up as overage
  (3 runs × 200 = 600 produced for 500 needed).
- **Component recipes yield 3/run** (Life Support Backup Unit,
  Auto-Integrity Preservation Seal): 75 units = 25 runs, 150 = 50.
  Per-run product quantity is real input to the run math.
- **Fuel blocks are the deepest manufacturing** (40/run) and feed
  the bottom reactions — activities interleave by dependency, not
  by phase type. The resolver cannot assume "manufacturing above,
  reactions below."
- **Four raw-material categories**: minerals, moon materials, PI
  commodities, ice products. The acquisition table groups by them
  because each maps to a different in-game acquisition mechanic.
- **Fuel-block inputs repeat verbatim** across isotopes — the four
  fuel-block recipes differ only in isotope type (and PI mix is
  constant: Robotics 1, Enriched Uranium 4, Mechanical Parts 4,
  Coolant 9, Strontium 20, Oxygen 22, Heavy Water 170, Liquid
  Ozone 350 per 40 blocks).

## Later: reprocessing efficiency (noted, not planned)

At some point the acquisition table wants a yield layer:
reprocessing compressed veldspar (etc.) into minerals, computed
from character skills, implants, and structure bonuses (reprocessing
rigs, faction-warfare system bonus, security status). Deliberately
out of the chain planner — parked in MILESTONES' Later tracks; this
table is the input it would calculate against.

## Work-distribution model — Typhoon ×100 (logic proof-out, 2026-11-16)

The M9-side reference: how 100 Typhoons distribute across the blitz
and blitz holdings slot pool. Computed from the live mirror and the
live roster (corp 98830898: Octavia Arbitrage, schlepzrage,
theblitzrage I; no active jobs at modeling time). **Model rules**,
stated so they can be challenged:

- Each commodity's runs spread across the full eligible slot pool —
  one BPC per slot, run count = even split with the remainder
  distributed round-robin across characters. `n×r` notation = the
  BPC mix a character holds.
- Commodities within a phase share the slots sequentially (waves);
  slot count per commodity is `min(runs, pool)`.
- Quantities are recomputed from scratch at ×100 — not scaled from
  the ×1 table — so ceil-rounding overage shrinks (Oxy-Organic
  Solvents 875 vs a naive 1,000; Oxygen Fuel Block 3,565 vs 4,000).
  M5's round-once-at-target-quantity principle, visible in numbers.
- **Assumptions**: max skills (10 slots per character per activity),
  ideal BPCs at whatever run count the split wants, all raw
  materials on hand, no efficiency weighting. One open flag:
  reactions are modeled with their own 10-slot pool — the actual
  skill→slot mapping is M9's confirm-from-dogma task, and if
  reactions share manufacturing slots, phases 2/3 merge into the
  same 30-slot pool and the wave counts combine.

```text
========================================================================
TYPHOON x100 — WORK DISTRIBUTION MODEL (logic proof-out)
========================================================================
Pool: blitz and blitz holdings (98830898)
  Octavia Arbitrage    10 manufacturing slots / 10 reaction slots
  schlepzrage          10 manufacturing slots / 10 reaction slots
  theblitzrage I       10 manufacturing slots / 10 reaction slots
Active jobs: none. Assumptions: max skills, ideal BPCs at preferred
run counts, all raw materials on hand, no efficiency weighting.

------------------------------------------------------------------------
PHASE 1 — MANUFACTURING  total 233 runs (120 jobs = 4 full waves + remainder)
------------------------------------------------------------------------
  Nitrogen Fuel Block      1,250 units ->  32 runs  [2 BPC x2 runs, 28 BPC x1 runs]
      Octavia Arbitrage   10 jobs     11 runs  (1x2, 9x1)
      schlepzrage         10 jobs     11 runs  (1x2, 9x1)
      theblitzrage I      10 jobs     10 runs  (10x1)
  Hydrogen Fuel Block      3,125 units ->  79 runs  [19 BPC x3 runs, 11 BPC x2 runs]
      Octavia Arbitrage   10 jobs     27 runs  (7x3, 3x2)
      schlepzrage         10 jobs     26 runs  (6x3, 4x2)
      theblitzrage I      10 jobs     26 runs  (6x3, 4x2)
  Helium Fuel Block        1,250 units ->  32 runs  [2 BPC x2 runs, 28 BPC x1 runs]
      Octavia Arbitrage   10 jobs     11 runs  (1x2, 9x1)
      schlepzrage         10 jobs     11 runs  (1x2, 9x1)
      theblitzrage I      10 jobs     10 runs  (10x1)
  Oxygen Fuel Block        3,565 units ->  90 runs  [30 BPC x3 runs]
      Octavia Arbitrage   10 jobs     30 runs  (10x3)
      schlepzrage         10 jobs     30 runs  (10x3)
      theblitzrage I      10 jobs     30 runs  (10x3)

------------------------------------------------------------------------
PHASE 2 — REACTION       total 1,838 runs (150 jobs = 5 full waves + remainder)
------------------------------------------------------------------------
  Carbon Polymers        50,000 units -> 250 runs  [10 BPC x9 runs, 20 BPC x8 runs]
      Octavia Arbitrage   10 jobs     84 runs  (4x9, 6x8)
      schlepzrage         10 jobs     83 runs  (3x9, 7x8)
      theblitzrage I      10 jobs     83 runs  (3x9, 7x8)
  Sulfuric Acid          50,000 units -> 250 runs  [10 BPC x9 runs, 20 BPC x8 runs]
      Octavia Arbitrage   10 jobs     84 runs  (4x9, 6x8)
      schlepzrage         10 jobs     83 runs  (3x9, 7x8)
      theblitzrage I      10 jobs     83 runs  (3x9, 7x8)
  Carbon Fiber          125,000 units -> 625 runs  [25 BPC x21 runs, 5 BPC x20 runs]
      Octavia Arbitrage   10 jobs    209 runs  (9x21, 1x20)
      schlepzrage         10 jobs    208 runs  (8x21, 2x20)
      theblitzrage I      10 jobs    208 runs  (8x21, 2x20)
  Oxy-Organic Solvents      875 units ->  88 runs  [28 BPC x3 runs, 2 BPC x2 runs]
      Octavia Arbitrage   10 jobs     30 runs  (10x3)
      schlepzrage         10 jobs     29 runs  (9x3, 1x2)
      theblitzrage I      10 jobs     29 runs  (9x3, 1x2)
  Thermosetting Polymer 125,000 units -> 625 runs  [25 BPC x21 runs, 5 BPC x20 runs]
      Octavia Arbitrage   10 jobs    209 runs  (9x21, 1x20)
      schlepzrage         10 jobs    208 runs  (8x21, 2x20)
      theblitzrage I      10 jobs    208 runs  (8x21, 2x20)

------------------------------------------------------------------------
PHASE 3 — REACTION       total   875 runs (60 jobs = 2 full waves + remainder)
------------------------------------------------------------------------
  Pressurized Oxidizers  50,000 units -> 250 runs  [10 BPC x9 runs, 20 BPC x8 runs]
      Octavia Arbitrage   10 jobs     84 runs  (4x9, 6x8)
      schlepzrage         10 jobs     83 runs  (3x9, 7x8)
      theblitzrage I      10 jobs     83 runs  (3x9, 7x8)
  Reinforced Carbon Fib 125,000 units -> 625 runs  [25 BPC x21 runs, 5 BPC x20 runs]
      Octavia Arbitrage   10 jobs    209 runs  (9x21, 1x20)
      schlepzrage         10 jobs    208 runs  (8x21, 2x20)
      theblitzrage I      10 jobs    208 runs  (8x21, 2x20)

------------------------------------------------------------------------
PHASE 4 — MANUFACTURING  total 7,600 runs (90 jobs = 3 full waves + remainder)
------------------------------------------------------------------------
  Auto-Integrity Preserv 15,000 units -> 5,000 runs  [20 BPC x167 runs, 10 BPC x166 runs]
      Octavia Arbitrage   10 jobs  1,667 runs  (7x167, 3x166)
      schlepzrage         10 jobs  1,667 runs  (7x167, 3x166)
      theblitzrage I      10 jobs  1,666 runs  (6x167, 4x166)
  Core Temperature Regu    100 units ->   100 runs  [10 BPC x4 runs, 20 BPC x3 runs]
      Octavia Arbitrage   10 jobs     34 runs  (4x4, 6x3)
      schlepzrage         10 jobs     33 runs  (3x4, 7x3)
      theblitzrage I      10 jobs     33 runs  (3x4, 7x3)
  Life Support Backup U  7,500 units -> 2,500 runs  [10 BPC x84 runs, 20 BPC x83 runs]
      Octavia Arbitrage   10 jobs    834 runs  (4x84, 6x83)
      schlepzrage         10 jobs    833 runs  (3x84, 7x83)
      theblitzrage I      10 jobs    833 runs  (3x84, 7x83)

------------------------------------------------------------------------
PHASE 5 — MANUFACTURING  total   100 runs (30 jobs = 1 full wave)
------------------------------------------------------------------------
  Typhoon                  100 units ->   100 runs  [10 BPC x4 runs, 20 BPC x3 runs]
      Octavia Arbitrage   10 jobs     34 runs  (4x4, 6x3)
      schlepzrage         10 jobs     33 runs  (3x4, 7x3)
      theblitzrage I      10 jobs     33 runs  (3x4, 7x3)

========================================================================
PER-CHARACTER TOTALS (slots reused across phases — sequential waves)
========================================================================
  Octavia Arbitrage   manufacturing:  80 jobs /  2,648 runs   reaction:  70 jobs /  909 runs
  schlepzrage         manufacturing:  80 jobs /  2,644 runs   reaction:  70 jobs /  902 runs
  theblitzrage I      manufacturing:  80 jobs /  2,641 runs   reaction:  70 jobs /  902 runs
```

What the model demonstrates for M9's design: the even-split
round-robin produces near-identical per-character loads (within a
run or two); the BPC mixes per commodity are the "preferred run
count" outputs the copy-planning recommendation would produce; wave
counts (4/5/2/3/1) are how a phase's jobs serialize on the shared
slot pool; and the throughput end of the slider is exactly this —
all slots filled, run counts whatever the split yields, no
efficiency weighting.

## Time-balanced model v2 (2026-11-17; re-derived at live inputs 2026-12-04)

Re-balances v1 for **time**: jobs sized so each phase's jobs end
approximately together (deliverable at one login), 6-hour login
windows, and the real BPO constraints. **Re-derived 2026-12-04 at
live inputs** (the 9c corrections): manufacturing ×0.68 (Industry 5 ×
Advanced Industry 5, dogma-confirmed); reactions ×0.80 (Reactions 5,
dogma 2660 — the M4 "no skill reduces them" pin corrected) at the
live-closed facility (Tatara hull ×0.75 × T2 reactor rig lowsec
×0.76), giving **1.368h/run** on every Typhoon-phase formula (3.0h
SDE base — matching the clean 1-run live jobs); reaction concurrency
is the **blueprints held** (the corporation holds 2 of each formula,
1 Oxy-Organic Solvents — never 1-per-character); the slot pool reads
the live ceilings (30 manufacturing). Copy times stay unadjusted (the
9d dogma question); manufacturing times stay skills-only (the
rig-tier decomposition is resolved — #436's fitted-rig registry, the
per-family walk — with these durations the deliberate pinned
scenario).
BPC run counts respect `maxProductionLimit` (Typhoon 10, CTR — Core
Temperature Regulator — 40, components/fuel blocks 200).

| Phase | Activity | Duration | Job shape |
|---|---|---|---|
| 1 — fuel blocks | mfg | ≈0.5h (1 window) | 16–30 BPCs of 2–3 runs each |
| 2 — reactions | rxn | 428h = 72 windows = 17.8d | 2 BPO jobs per formula (125+125 on the 250-run, **313+312 on the 625-run**, 88 on the single-original OOS) |
| 3 — reactions | rxn | 428h = 17.8d | same BPO-bound shape |
| 4 — components | mfg | ≈3.8d | AIPS — Auto-Integrity Preservation Seal — 30 BPCs ×≈167 (56.8h), LSBU — Life Support Backup Unit — 30 ×≈84 (28.6h), CTR 25 ×4 (6.0h) |
| 5 — Typhoons | mfg | 13.6h | 25 BPCs ×4 runs |

**Copy pipeline** (parallel from chain start, sequential per BPO):

| commodity | BPCs | run counts | copy hours | ready |
|---|---|---|---|---|
| Auto-Integrity Preservation Seal | 30 | 20×167, 10×166 | 2,000 | 83.3d |
| Life Support Backup Unit | 30 | 10×84, 20×83 | 1,000 | 41.7d |
| Typhoon | 25 | 25×4 | 400 | 16.7d |
| Core Temperature Regulator | 25 | 25×4 | 178 | 7.4d |
| Oxygen/Hydrogen/Helium/Nitrogen fuel blocks | 30/27/16/16 | 2–3 each | 6–18 | <1d |

**Findings**: chain ≈ 87.7 days pure-copy; the single AIPS BPO's copy
queue (5,000 runs × 24 min = 2,000h) is the critical path; the
reaction phases (35.7d combined — the corrections partly cancel:
faster per run, fewer concurrent jobs) finish 46.8 days early and
wait; manufacturing slots run ≈5% utilized (3,081 slot-hours over
2,104 pool-hours × 30 slots) — never the constraint. The
end-together sizing needs only ≈7 logins across the whole chain.
Pipelining (partial reaction deliveries, BPCs building as they
arrive) is deliberately excluded to keep phases deliver-together.

## Copy-vs-direct decision rule

Per commodity with R runs, copy time t_c/run, skilled build time
t_b/run, inputs arriving at T_in (the dead zone):

1. **Queue fits the dead zone (R·t_c ≤ T_in): copy everything** —
   copying converts BPO time that couldn't build anyway into
   parallel capacity. No diminishing return inside the dead zone.
2. **Queue overflows (R·t_c > T_in) and t_b < t_c: switch to direct
   at exactly T_in** — copy full-bore until inputs exist, then build
   direct for the remainder (each post-T_in copy-hour yields 1/t_c
   runs where a build-hour yields 1/t_b).
3. **t_b ≥ t_c (low skills): never switch** — copying is per-hour
   better. Break-even multiplier = t_c/t_base (0.80 for AIPS:
   Industry 5 alone lands exactly on it).

AIPS at ×100 (live inputs): pure copy finishes day ≈83; **hybrid
(copy to the reaction line at day 36.5, then direct) day ≈77**; pure
direct day ≈107 — the trap is that
direct building can't start before RCF (Reinforced Carbon Fiber) inputs exist, so the BPO
idles. Copying's real value is monetizing BPO dead time, not slot
parallelism. Useful BPO count = ceil(R·t_c / T_in) — beyond that,
BPOs idle.

## Target-count scaling & timelines

All quantities are linear in N, so ratios never move: AIPS copy
queue ÷ reaction line = 2.3 at every N (the 2026-12-04 re-derivation
widened it from 1.6 — reactions sped up, the copy queue didn't); slot
utilization ≈5% at every N. There is **no slot-based ideal target
count** — 100 is not too large for 30 slots (they idle regardless);
it is too large for one AIPS BPO and for an 88-day deadline. The AIPS
overflow is proportional at every N (≈0.45 days of dead wait per
Typhoon — sub-day below N ≈ 2, the dominant chain term by N ≈ 20);
there is no fits/doesn't-fit threshold, and target count is purely a
deadline choice:

| horizon | pure copy | hybrid | 2 AIPS BPOs |
|---|---|---|---|
| 7d | 7 | 8 | 15 |
| 14d | 15 | 18 | 30 |
| 30d | 34 | 38 | 65 |
| 60d | 68 | 78 | 130 |
| 90d | 102 | 117 | 195 |

Timelines (pure-copy strategy, verbatim model output; `#` copy, `m`
manufacturing/reaction phase rows, `.` dead zone):

```text
Typhoon x10 — end 8.9d (0.89 d/unit, pool 30 slots)
  dead zone before phase 1               |.                                                       |    0.0 ->    0.1d
  phase 1 mfg                            |m                                                       |    0.1 ->    0.1d
  copy Nitrogen Fuel Block               |#                                                       |    0.0 ->    0.0d
  copy Hydrogen Fuel Block               |#                                                       |    0.0 ->    0.1d
  copy Helium Fuel Block                 |#                                                       |    0.0 ->    0.0d
  copy Oxygen Fuel Block                 |#                                                       |    0.0 ->    0.1d
  phase 2 rxn                            |mmmmmmmmmmmm                                            |    0.1 ->    1.9d
  phase 3 rxn                            |mmmmmmmmmmm                                             |    1.9 ->    3.7d
  dead zone before phase 4               |.............................                           |    3.7 ->    8.3d
  phase 4 mfg                            |mmm                                                     |    8.3 ->    8.7d
  copy Auto-Integrity Preservation Seal  |####################################################    |    0.0 ->    8.3d
  copy Core Temperature Regulator        |####                                                    |    0.0 ->    0.7d
  copy Life Support Backup Unit          |##########################                              |    0.0 ->    4.2d
  phase 5 mfg                            |m                                                       |    8.7 ->    8.9d
  copy Typhoon                           |##########                                              |    0.0 ->    1.7d

Typhoon x25 — end 21.9d (0.88 d/unit, pool 30 slots)
  dead zone before phase 1               |.                                                       |    0.0 ->    0.2d
  phase 1 mfg                            |m                                                       |    0.2 ->    0.2d
  copy Nitrogen Fuel Block               |#                                                       |    0.0 ->    0.1d
  copy Hydrogen Fuel Block               |#                                                       |    0.0 ->    0.2d
  copy Helium Fuel Block                 |#                                                       |    0.0 ->    0.1d
  copy Oxygen Fuel Block                 |#                                                       |    0.0 ->    0.2d
  phase 2 rxn                            |mmmmmmmmmmmm                                            |    0.2 ->    4.7d
  phase 3 rxn                            |mmmmmmmmmmm                                             |    4.7 ->    9.2d
  dead zone before phase 4               |..............................                          |    9.2 ->   20.8d
  phase 4 mfg                            |mm                                                      |   20.8 ->   21.8d
  copy Auto-Integrity Preservation Seal  |#####################################################   |    0.0 ->   20.8d
  copy Core Temperature Regulator        |####                                                    |    0.0 ->    1.9d
  copy Life Support Backup Unit          |##########################                              |    0.0 ->   10.4d
  phase 5 mfg                            |m                                                       |   21.8 ->   21.9d
  copy Typhoon                           |##########                                              |    0.0 ->    4.2d

Typhoon x50 — end 43.8d (0.88 d/unit, pool 30 slots)
  dead zone before phase 1               |.                                                       |    0.0 ->    0.4d
  phase 1 mfg                            |m                                                       |    0.4 ->    0.4d
  copy Nitrogen Fuel Block               |#                                                       |    0.0 ->    0.1d
  copy Hydrogen Fuel Block               |#                                                       |    0.0 ->    0.3d
  copy Helium Fuel Block                 |#                                                       |    0.0 ->    0.1d
  copy Oxygen Fuel Block                 |#                                                       |    0.0 ->    0.4d
  phase 2 rxn                            |mmmmmmmmmmm                                             |    0.4 ->    9.4d
  phase 3 rxn                            |mmmmmmmmmmmm                                            |    9.4 ->   18.3d
  dead zone before phase 4               |..............................                          |   18.3 ->   41.7d
  phase 4 mfg                            |mm                                                      |   41.7 ->   43.5d
  copy Auto-Integrity Preservation Seal  |#####################################################   |    0.0 ->   41.7d
  copy Core Temperature Regulator        |####                                                    |    0.0 ->    3.7d
  copy Life Support Backup Unit          |##########################                              |    0.0 ->   20.8d
  phase 5 mfg                            |m                                                       |   43.5 ->   43.8d
  copy Typhoon                           |##########                                              |    0.0 ->    8.3d

Typhoon x100 — end 87.7d (0.88 d/unit, pool 30 slots)
  dead zone before phase 1               |.                                                       |    0.0 ->    0.8d
  phase 1 mfg                            |m                                                       |    0.8 ->    0.8d
  copy Nitrogen Fuel Block               |#                                                       |    0.0 ->    0.3d
  copy Hydrogen Fuel Block               |#                                                       |    0.0 ->    0.7d
  copy Helium Fuel Block                 |#                                                       |    0.0 ->    0.3d
  copy Oxygen Fuel Block                 |#                                                       |    0.0 ->    0.8d
  phase 2 rxn                            |mmmmmmmmmmm                                             |    0.8 ->   18.6d
  phase 3 rxn                            |mmmmmmmmmmmm                                            |   18.6 ->   36.5d
  dead zone before phase 4               |..............................                          |   36.5 ->   83.3d
  phase 4 mfg                            |mm                                                      |   83.3 ->   87.1d
  copy Auto-Integrity Preservation Seal  |#####################################################   |    0.0 ->   83.3d
  copy Core Temperature Regulator        |####                                                    |    0.0 ->    7.4d
  copy Life Support Backup Unit          |##########################                              |    0.0 ->   41.7d
  phase 5 mfg                            |m                                                       |   87.1 ->   87.7d
  copy Typhoon                           |##########                                              |    0.0 ->   16.7d
```

| N | end | d/Typhoon | reactions done | AIPS copy | dead wait | copy÷T_in |
|---|---|---|---|---|---|---|
| 3 | 2.8d | 0.92 | 1.2d | 2.5d | 1.3d | 2.13 |
| 10 | 8.9d | 0.89 | 3.7d | 8.3d | 4.6d | 2.23 |
| 25 | 21.9d | 0.88 | 9.2d | 20.8d | 11.6d | 2.26 |
| 50 | 43.8d | 0.88 | 18.3d | 41.7d | 23.4d | 2.28 |
| 100 | 87.7d | 0.88 | 36.5d | 83.3d | 46.8d | 2.28 |
| 200 | 175.2d | 0.88 | 72.9d | 166.7d | 93.8d | 2.29 |

## BPO obtainment recommendations

The inverse question — given a target (or deadline), which BPOs to
acquire. Rules are closed-form and **scale-invariant**: minimum
useful BPOs per commodity = ceil(queue rate ÷ dead-zone rate), which
does not grow with N.

- **Trigger**: the AIPS queue overflows the reaction line at every N
  (sub-day below N ≈ 2 — the dead wait runs ≈0.45 d/Typhoon); a
  ≈1-day dead-wait tolerance puts the practical trigger near
  **N ≈ 2 Typhoons** — from there up, "acquire a second AIPS BPO" is
  the standing recommendation.
- **Ceiling**: BPOs eventually saturate slots (≈36 for AIPS at 30
  slots); between the minimum and the ceiling, extras idle.
- **Ladder** (un-gating one resource exposes the next; rates at the
  2026-12-04 live inputs — 2 rxn BPOs per formula held, reactions at
  1.368h/run):

| rung | assets | chain rate | gated by |
|---|---|---|---|
| today | 1 AIPS BPO, 2 rxn BPOs/formula (1 OOS) | 0.88 d/N | AIPS copying |
| +1 AIPS BPO | 2 AIPS | 0.46 d/N | LSBU copying (41.7d) just over the reaction line (36.5d) — still the best single purchase |
| +1 rxn BPO/formula (4 held), AIPS→4, LSBU→2 | | 0.25 d/N | the copy queues (20.8d) vs doubled reactions (18.7d) |
| beyond | stagger formulas, more of everything | →0.04–0.1 d/N | manufacturing slots / wave quantization |

## Deterministic feasibility

Every computation in this document is closed-form arithmetic over
the SDE mirror plus the synced `skills`/`blueprints` tables — chain
resolution is a graph walk, rates are linear in N, scheduling is
even-split + ceil quantization, and the recommendation rules are
divisions. No LLM is involved at runtime; these numbers are golden
test values for the calculators. **The executable versions live in
`reference/`** (`chain_expand.py`, `timeline_model.py`, plus a
formula reference in `reference/README.md`) — they regenerate this
document's values and are the spec M4/M5/M9/M12 graduate into the
app. Skill multipliers are computed per character from the synced
`skills` table there, never taken as a global constant (the 0.68 /
0.80 here are the max-skills scenarios). The formerly unpinned
inputs are pinned: the skill→time multipliers (dogma-verified
2026-11-23; reactions corrected 2026-12-04) and the reaction
BPO-lock semantics (held counts from the synced blueprints table).
Still open: whether copying takes the Advanced Industry reduction
(9d). The manufacturing rig-tier decomposition this doc flagged open
is RESOLVED (#436, 2026-12-19): the registry now records the fitted
rig set, the app bills it per product family (the Typhoon — a ship —
reads the Sotiyo's XL-Set Ship Manufacturing Efficiency I, the
components read the Thukker, both at the t1 value — the golden
quantities unchanged), and these durations stay skills-only as the
deliberate pinned scenario.
