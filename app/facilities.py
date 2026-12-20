"""Facility registry data layer (M3): the structure/registration
constants the planner multiplies against, security classification, and
the registry's read/validate helpers.

The multiplier values are DATA, pinned with provenance — a CCP balance
pass is a table edit here, never a code change elsewhere:

- Hull bonuses: live ESI dogma 2026-11-23 (strEngTimeBonus /
  strEngMatBonus / strEngCostBonus on Raitaru/Azbel/Sotiyo;
  strReactionTimeMultiplier on the Tatara; the Athanor carries no
  reaction-time bonus).
- Rig base values: live ESI dogma 2026-11-23 (attributeEngRigMatBonus
  −2.0/−2.4, attributeEngRigTimeBonus −20/−24; refinery
  RefRigMatBonus/RefRigTimeBonus identical; the Invention Accelerator
  rigs carry the same time values).
- Security scaling of rig effectiveness: live ESI dogma attributes
  2355/2356/2357 (hiSecModifier/lowSecModifier/nullSecModifier),
  cross-confirmed by everef's database and fuzzwork's calculator.
  Engineering-complex rigs scale ×1.0/×1.9/×2.1; refinery reactor rigs
  scale ×1.0 low / ×1.1 null and carry no highsec modifier (reactions
  cannot run in highsec). The family split was caught on re-verification
  — a first pass applying the EC factors to reactor rigs was wrong.

**Superseded by the fitted-rig decode (#436, 2026-12-19)**: the single-tier
rig fields above model a generic rig the game does not have. ME coverage
is per family (Ship / Drone and Fighter / Equipment / Ammunition /
Advanced Component / Basic Capital Component / Structure — each with
Material and Time variants), a structure fits at most 3 rigs, and ONE
rig item carries BOTH the ME and TE bases (the M-Set splits them into
separate items; L/XL merge them). The registry now records the FITTED
RIG SET (structure_rigs: SDE type ids) and every rig fact — family,
size, tier, effect bases, calibration, and the security modifiers,
which read PER RIG ITEM (the Thukker faction variants scale
×0.1/×1.9/×0.1, not the standard ×1.0/×1.9/×2.1) — decodes from the
SDE mirror at read time. The single-tier constants below survive for
one reader: pre-#436 plan pins, whose exported tier strings must keep
resolving exactly as exported. The two structural discoveries recorded
for M4 (2026-11-23) stand: structure rigs are per material category
(now the decode's family table), and supercapital construction stays
a structure-level curated flag.

Two structural discoveries recorded for M4 (2026-11-23): structure rigs
are **per material category** ("Basic Large Ship", "Equipment",
"Advanced Component", … each with Material/Time variants) — the
registry's single-tier rig fields are a deliberate simplification; and
**supercapital construction requires sovereignty plus the
"Supercapital Construction Facilities" infrastructure-hub upgrade**
(two independent sources) — stronger than the nullsec-only working
assumption; the capability flag stays structure-level and curated.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from sqlalchemy import bindparam, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .esi.client import ESIClient
from .models import (
    FwSystem,
    Structure,
    StructureRegistration,
    StructureRig,
    StructureService,
    StructureTax,
    UniverseLocation,
)

# --- Registry vocabulary ----------------------------------------------------

# Keys are stored; labels display. Sizes: Raitaru/Athanor medium,
# Azbel/Tatara large, Sotiyo x-large.
STRUCTURE_TYPES: dict[str, str] = {
    "station": "NPC station",
    "raitaru": "Raitaru (medium EC)",
    "azbel": "Azbel (large EC)",
    "sotiyo": "Sotiyo (x-large EC)",
    "athanor": "Athanor (medium refinery)",
    "tatara": "Tatara (large refinery)",
}

ENGINEERING_COMPLEXES = frozenset({"raitaru", "azbel", "sotiyo"})

# Copying joined the spec's three-activity enum (decided at
# implementation, 2026-11-23): the planner's Plan-facilities section
# gives copying its own selector defaulting to the invention default,
# so a distinct registration lets copy jobs point elsewhere without
# affecting invention. Reactions are structure-only — no NPC stations.
ACTIVITIES: tuple[str, ...] = ("manufacturing", "copying", "invention", "reactions")

ACTIVITY_LABELS: dict[str, str] = {
    "manufacturing": "Manufacturing",
    "copying": "Copying",
    "invention": "Invention",
    "reactions": "Reactions",
}

ACTIVITY_STRUCTURE_TYPES: dict[str, tuple[str, ...]] = {
    "manufacturing": ("station", "raitaru", "azbel", "sotiyo"),
    "copying": ("station", "raitaru", "azbel", "sotiyo"),
    "invention": ("station", "raitaru", "azbel", "sotiyo"),
    "reactions": ("athanor", "tatara"),
}

RIG_TIERS: dict[str, str] = {"none": "No rig", "t1": "T1", "t2": "T2"}

# Which rig fields an activity uses. Manufacturing and reactions carry
# both (material + time); invention's time rig is the Invention
# Accelerator; copying has no rig effect in the data.
ACTIVITY_RIG_FIELDS: dict[str, tuple[str, ...]] = {
    "manufacturing": ("me", "te"),
    "reactions": ("me", "te"),
    "invention": ("te",),
    "copying": (),
}

# The registry page's own activity spelling: the planner's four plus
# REFINING, the #188 Ore panel's registration row (#188 refinement,
# the 2026-12-10 owner direction: the default refining facility is
# configured here — its registration's default flag — and the Ore tab
# reads it as its refinery pick). Planner surfaces NEVER iterate this:
# they iterate ACTIVITIES, so refining never gains a facility picker,
# a pin, or a planner URL param; the Ore surfaces read the refining
# default through `default_refinery` below. Hostable on every Upwell
# hull (the 2026-12-20 owner find: the Reprocessing Facility service
# fits ECs too — Eram - Forge's Raitaru has one — so an EC with the
# service is a reprocessing facility; the save validates the service
# is fitted, and only the hull YIELD bonus is refinery territory).
REFINING_ACTIVITY = "refining"
REGISTRY_ACTIVITIES: tuple[str, ...] = (*ACTIVITIES, REFINING_ACTIVITY)
ACTIVITY_LABELS[REFINING_ACTIVITY] = "Refining"
ACTIVITY_STRUCTURE_TYPES[REFINING_ACTIVITY] = (
    "station", "raitaru", "azbel", "sotiyo", "athanor", "tatara",
)
ACTIVITY_RIG_FIELDS[REFINING_ACTIVITY] = ()

SECURITY_CLASSES: dict[str, str] = {
    "high": "highsec",
    "low": "lowsec",
    "null": "nullsec",
}


def classify_security(security_status: float) -> str:
    """ESI's numeric system security → the class rigs and facility
    rules care about (highsec 0.5+, lowsec above 0, nullsec at 0.0 and
    below — wormholes classify as nullsec)."""
    if security_status >= 0.5:
        return "high"
    if security_status > 0:
        return "low"
    return "null"


# --- Multipliers (the lookup layer M4 reads) ---------------------------------

# Hull bonuses as multipliers (0.85 = −15%), pinned per module docstring.
HULL_BONUSES: dict[str, dict[str, float]] = {
    "station": {},
    "raitaru": {"time": 0.85, "material": 0.99, "cost": 0.97},
    "azbel": {"time": 0.80, "material": 0.99, "cost": 0.96},
    "sotiyo": {"time": 0.70, "material": 0.99, "cost": 0.95},
    "athanor": {},
    "tatara": {"reaction_time": 0.75},
}

# Faction Warfare space drops every industry job's GROSS cost 30% —
# pinned from the owner's live in-game panels at Amamake (Police
# Weapons Facility, Police Refinery), 2026-12-10: gross = EIV × index
# × (1−FW) × hull cost role. The taxes (facility tax + the SCC
# surcharge) read EIV directly and never see this bonus. Membership
# is DERIVED, never curated: fw_system_ids reads the synced
# /fw/systems/ snapshot (app.esi.world's family), so a war-front
# flip re-reads on the next sync.
FACTION_WARFARE_COST_BONUS = 0.30

# The SCC (Secure Commerce Commission) surcharge — 4% of every job's
# EIV, at every facility including NPC stations (the same 2026-12-10
# panels; the Algos hand-check: taxes 80,579 = EIV 1,696,391 ×
# (0.75% facility tax + 4% SCC), exact).
SCC_SURCHARGE = 0.04

# LEGACY (pre-#436 pins only): the single-tier rig model's base
# reductions in percent, before security scaling — read solely by
# effective_rig_percent for exported plan pins. The live registry
# reads per-item bases from the SDE (the decode below).
RIG_BASE_PERCENT: dict[tuple[str, str], dict[str, float]] = {
    ("manufacturing", "me"): {"t1": 2.0, "t2": 2.4},
    ("manufacturing", "te"): {"t1": 20.0, "t2": 24.0},
    ("invention", "te"): {"t1": 20.0, "t2": 24.0},
    ("reactions", "me"): {"t1": 2.0, "t2": 2.4},
    ("reactions", "te"): {"t1": 20.0, "t2": 24.0},
}

# LEGACY (pre-#436 pins only): the single-tier model's per-ACTIVITY
# security scaling — it cannot express the Thukker faction's
# ×0.1/×1.9/×0.1, which is why the live read is per RIG ITEM (dogma
# 2355/2356/2357, the decode below).
SECURITY_RIG_FACTOR: dict[str, dict[str, float]] = {
    "manufacturing": {"high": 1.0, "low": 1.9, "null": 2.1},
    "copying": {},
    "invention": {"high": 1.0, "low": 1.9, "null": 2.1},
    "reactions": {"low": 1.0, "null": 1.1},
}


def effective_rig_percent(activity: str, field: str, tier: str, security: str) -> float:
    """LEGACY (pre-#436 plan pins only): a single-tier rig's reduction
    at a security class (base × the activity's security factor). The
    live registry reads the fitted-rig decode below — this arithmetic
    survives so an exported pin's tier strings keep billing exactly as
    they did at export."""
    base = RIG_BASE_PERCENT.get((activity, field), {}).get(tier, 0.0)
    if not base:
        return 0.0
    factor = SECURITY_RIG_FACTOR.get(activity, {}).get(security, 1.0)
    return base * factor


# --- The fitted rig set (#436) ------------------------------------------------
#
# The registry mirrors the fitting window: at most three rigs against a
# 400-point calibration budget, size-matched to the hull. Every fact
# about a rig item decodes from the SDE mirror at read time — a CCP
# balance pass is an SDE re-import, never a code change here.

# Dogma attribute ids (the mirror lacks the attribute-name and
# market-group-applicability tables — decode by id, verified against
# live rows 2026-12-19; see the module docstring for provenance).
RIG_DOGMA_ME = 2594  # engineering/lab rigs' ME base (−2 t1 / −2.4 t2)
RIG_DOGMA_TE = 2593  # the same rigs' TE base (−20 t1 / −24 t2)
REACTOR_DOGMA_ME = 2714  # refinery reactor rigs' ME base (RefRigMatBonus)
REACTOR_DOGMA_TE = 2713  # reactor TE base (RefRigTimeBonus)
RIG_DOGMA_REFINING = 717  # refiningYieldMultiplier (0.51/0.53 — the
#                         additive +1%/+3% over the 50% base that the
#                         Ore tab's yield math pins, app/refinery.py)
RIG_DOGMA_CALIBRATION = 1153  # 100 t1 / 150 t2 / 100 Thukker
RIG_DOGMA_SECURITY = {"high": 2355, "low": 2356, "null": 2357}
RIG_DOGMA_META = 1692  # 4 = the Thukker faction variants

# The fitting budget (dogma 1132 capacity / 1137 slots — uniform across
# every industry hull, verified 2026-12-19).
RIG_CALIBRATION_CAPACITY = 400
RIG_SLOT_COUNT = 3

# Rig size class → the structure types it fits (the {M|L|XL}-Set name
# prefix; the Thukker variants share their size class). NPC stations
# fit no rigs.
RIG_SIZES: dict[str, tuple[str, ...]] = {
    "M": ("raitaru", "athanor"),
    "L": ("azbel", "tatara"),
    "XL": ("sotiyo",),
}


def structure_rig_size(structure_type: str) -> str | None:
    """The hull's rig size class ("M" | "L" | "XL"); None for NPC
    stations (no fitting window)."""
    for size, types in RIG_SIZES.items():
        if structure_type in types:
            return size
    return None


# The hull type ids for the image server (the panel grid's oversized
# structure icons; verified against the mirror 2026-12-19). NPC
# stations have no type render and use the empty-icon span.
STRUCTURE_TYPE_IDS: dict[str, int] = {
    "raitaru": 35825,
    "azbel": 35826,
    "sotiyo": 35827,
    "athanor": 35835,
    "tatara": 35836,
}

# The full service-module catalog (the fitting window's other slot
# type — no calibration; a service ENABLES capability rather than
# discounting it; verified against the mirror 2026-12-19/20 from the
# owner's fitting-window reads). Every item carries its own HULL
# list — the game is more permissive than the SDE's group split (the
# 2026-12-20 owner find: the Reprocessing Facility fits engineering
# complexes too — the Eram - Forge Raitaru has one installed), so
# the category names the SDE group while the hull list owns the
# filter.
SERVICE_CATALOG: dict[int, dict] = {
    # Structure Engineering Service Module (ECs).
    35877: {"label": "Supercapital Shipyard", "short": "scap yard",
            "category": "engineering", "hulls": ("raitaru", "azbel", "sotiyo")},
    35878: {"label": "Manufacturing Plant", "short": "mfg plant",
            "category": "engineering", "hulls": ("raitaru", "azbel", "sotiyo")},
    35881: {"label": "Capital Shipyard", "short": "cap yard",
            "category": "engineering", "hulls": ("raitaru", "azbel", "sotiyo")},
    35886: {"label": "Invention Lab", "short": "inv lab",
            "category": "engineering", "hulls": ("raitaru", "azbel", "sotiyo")},
    35891: {"label": "Research Lab", "short": "research lab",
            "category": "engineering", "hulls": ("raitaru", "azbel", "sotiyo")},
    45550: {"label": "Hyasyoda Research Lab", "short": "hyasyoda",
            "category": "engineering", "hulls": ("raitaru", "azbel", "sotiyo")},
    # Structure Resource Processing Service Module.
    45537: {"label": "Composite Reactor", "short": "comp",
            "category": "processing", "hulls": ("athanor", "tatara")},
    45538: {"label": "Hybrid Reactor", "short": "hybrid",
            "category": "processing", "hulls": ("athanor", "tatara")},
    45539: {"label": "Biochemical Reactor", "short": "bio",
            "category": "processing", "hulls": ("athanor", "tatara")},
    # The Reprocessing Facility fits EVERY Upwell hull (the owner's
    # Raitaru find — the 50% base rides the service module, so an EC
    # with it fitted IS a reprocessing facility; only the hull YIELD
    # bonus is refinery territory).
    35899: {"label": "Reprocessing Facility", "short": "reproc",
            "category": "processing",
            "hulls": ("raitaru", "azbel", "sotiyo", "athanor", "tatara")},
    # Structure Moon Drilling Service Module (refineries).
    45009: {"label": "Moon Drill", "short": "moon drill",
            "category": "moon", "hulls": ("athanor", "tatara")},
    # Structure Citadel Service Module (any Upwell hull).
    35892: {"label": "Market Hub", "short": "market",
            "category": "citadel",
            "hulls": ("raitaru", "azbel", "sotiyo", "athanor", "tatara")},
    35894: {"label": "Cloning Center", "short": "cloning",
            "category": "citadel",
            "hulls": ("raitaru", "azbel", "sotiyo", "athanor", "tatara")},
    # Structure FLEX Service Module (any Upwell hull, sov-dependent).
    35913: {"label": "Conduit Generator", "short": "conduit",
            "category": "flex",
            "hulls": ("raitaru", "azbel", "sotiyo", "athanor", "tatara")},
    35912: {"label": "Cynosural Field Generator", "short": "cyano gen",
            "category": "flex",
            "hulls": ("raitaru", "azbel", "sotiyo", "athanor", "tatara")},
    35914: {"label": "Cynosural System Jammer", "short": "cyano jam",
            "category": "flex",
            "hulls": ("raitaru", "azbel", "sotiyo", "athanor", "tatara")},
    # The automated moon drill (also FLEX-slot — the comprehensive
    # 2026-12-20 sweep caught it missing from the catalog).
    82941: {"label": "Metenox Moon Drill", "short": "metenox",
            "category": "flex", "hulls": ("athanor", "tatara")},
}
REPROCESSING_SERVICE = 35899
# Which reaction class each reactor service permits.
REACTOR_SERVICE_BY_CLASS: dict[int, str] = {
    45537: "reactor-composite",
    45538: "reactor-hybrid",
    45539: "reactor-biochemical",
}


def reactor_classes_serviced(services: Sequence[int]) -> set[str]:
    """The reaction classes a fitted service set permits to install
    (#443's walk-side gate): the class keys REACTOR_SERVICE_BY_CLASS
    names for the services present. The registry's coverage strip and
    the planner's demand walk read the same set — an unserviced class
    cannot install at the structure at all, no matter its rigs."""
    return {
        reaction_class
        for service in services
        if (reaction_class := REACTOR_SERVICE_BY_CLASS.get(service)) is not None
    }
# The tax DIAL vocabulary (#436's tax-granularity rounds): the game
# sets some taxes per family or per lab activity, beside the standard
# per-activity rates the registrations carry. Dials key a per-
# structure table; an unset dial falls back to its activity's
# registration rate (the standard dial) — except the research dials,
# which have no registration (record-only: the planner does not
# model ME/TE research jobs).
TAX_DIALS: dict[str, dict] = {
    "mfg_capitals": {
        "label": "Manufacturing (Capitals)",
        "short": "capitals",
        "hulls": ("raitaru", "azbel", "sotiyo"),
        "fallback": "manufacturing",
        "hint": "capital-ship manufacturing jobs; empty = the "
                "manufacturing rate",
    },
    "me_research": {
        "label": "Material Efficiency Research",
        "short": "ME research",
        "hulls": ("raitaru", "azbel", "sotiyo"),
        "fallback": None,  # record-only: no registration, no planner math
        "hint": "record-only — the planner does not model research jobs",
    },
    "te_research": {
        "label": "Time Efficiency Research",
        "short": "TE research",
        "hulls": ("raitaru", "azbel", "sotiyo"),
        "fallback": None,
        "hint": "record-only — the planner does not model research jobs",
    },
    "rxn_composite": {
        "label": "Composite Reactions",
        "short": "comp",
        "hulls": ("athanor", "tatara"),
        "fallback": "reactions",
        "hint": "composite reaction jobs; empty = the reactions rate",
    },
    "rxn_hybrid": {
        "label": "Hybrid Reactions",
        "short": "hybrid",
        "hulls": ("athanor", "tatara"),
        "fallback": "reactions",
        "hint": "hybrid reaction jobs; empty = the reactions rate",
    },
    "rxn_biochemical": {
        "label": "Biochemical Reactions",
        "short": "bio",
        "hulls": ("athanor", "tatara"),
        "fallback": "reactions",
        "hint": "biochemical reaction jobs; empty = the reactions rate",
    },
}

# Family decode: exact match on the normalized name core — everything
# between the `Standup {size}-Set ` prefix and the trailing tier
# marker, with the Thukker prefix stripped and the M-Set's ME/TE item
# split folded onto one key (the dogma says which effect an item
# carries: 2594 vs 2593). The lab family is size-split in the names —
# XL-Set Laboratory Optimization, L-Set Invention Optimization, M-Set
# Invention Accelerator — all TE-only and all mapping here. Combat,
# moon-drilling, grading, and cost-optimization sets match nothing and
# stay out of the registry's vocabulary: the registry records the
# industry fit the planner multiplies.
_RIG_FAMILY_BY_CORE: dict[str, str] = {
    "Ship Manufacturing Efficiency": "ship",
    "Basic Small Ship Manufacturing Efficiency": "ship-small",
    "Basic Medium Ship Manufacturing Efficiency": "ship-medium",
    "Basic Large Ship Manufacturing Efficiency": "ship-large",
    "Advanced Small Ship Manufacturing Efficiency": "ship-advanced-small",
    "Advanced Medium Ship Manufacturing Efficiency": "ship-advanced-medium",
    "Advanced Large Ship Manufacturing Efficiency": "ship-advanced-large",
    "Capital Ship Manufacturing Efficiency": "ship-capital",
    "Drone and Fighter Manufacturing Efficiency": "drone",
    "Equipment and Consumable Manufacturing Efficiency": "equipment",
    "Equipment Manufacturing Efficiency": "equipment",
    "Ammunition Manufacturing Efficiency": "ammunition",
    "Structure and Component Manufacturing Efficiency": "structure-component",
    "Advanced Component Manufacturing Efficiency": "component-advanced",
    "Basic Capital Component Manufacturing Efficiency": "component-capital",
    "Structure Manufacturing Efficiency": "structure",
    "Laboratory Optimization": "lab",
    "Invention Optimization": "lab-invention",
    "Invention Accelerator": "lab-invention",
    # The lab family's remainder (the 2026-12-20 Raitaru scan): the
    # M-Set splits copy / research into separate Accelerator items,
    # the L-Set carries the same splits as Optimization items, and
    # the cost variants carry no time bases (record-only — the
    # planner does not model research jobs or the cost-optimization
    # effects; they decode, fit, and display, never bill). The copy
    # rigs join #442's boundary family; the original sweep missed
    # them because their names contain "Blueprint" (the BPO filter
    # was too broad).
    "Blueprint Copy Accelerator": "lab-copy",
    "Blueprint Copy Optimization": "lab-copy",
    "ME Research Accelerator": "lab-me-research",
    "ME Research Optimization": "lab-me-research",
    "TE Research Accelerator": "lab-te-research",
    "TE Research Optimization": "lab-te-research",
    "Blueprint Copy Cost Optimization": "lab-copy-cost",
    "Invention Cost Optimization": "lab-invention-cost",
    "ME Research Cost Optimization": "lab-me-research-cost",
    "TE Research Cost Optimization": "lab-te-research-cost",
    "Reactor Efficiency": "reactor",
    "Composite Reactor Efficiency": "reactor-composite",
    "Hybrid Reactor Efficiency": "reactor-hybrid",
    "Biochemical Reactor Efficiency": "reactor-biochemical",
    # The reprocessing rigs (#436's fold-in): real slot items carrying
    # calibration and their own security modifiers (×1.0/×1.06/×1.12).
    # The M-Set splits by ore type — asteroid, ice, and moon all
    # decode (the app's ore catalog is asteroid ore; the per-ore-type
    # applicability is a live-verification boundary like the ship
    # splits — the comprehensive 2026-12-20 sweep caught the ice
    # variant missing from this table).
    "Reprocessing Monitor": "reprocessing",
    "Asteroid Ore Grading Processor": "reprocessing",
    "Ice Grading Processor": "reprocessing",
    "Moon Ore Grading Processor": "reprocessing",
}

# What each rig family bills — the WALK-TRUSTED set (#436's rule: the
# bill errs high, never short). Ship covers category Ship FLAT (the
# issue's recorded rule — the size/tech sub-split boundaries verify
# live before they narrow; nobody fits a split set today), with
# capital ships the one carve-out: they classify separately and only
# the Capital Ship rig covers them (the XL-Set Ship rig's capital
# boundary is an unverified edge — capitals bill undiscounted until
# quoted). Decoded but untrusted: equipment, ammunition, and the
# structure family — each verifies live against an in-game quote
# before it bills. The family keys on the product side
# (app/industry.py's classification) ship / drone / component-* /
# reactor-*; the lab families are time-only and key by activity
# (copy / invention).
RIG_FAMILY_COVERAGE: dict[str, frozenset[str]] = {
    "ship": frozenset({"ship"}),
    "ship-small": frozenset({"ship"}),
    "ship-medium": frozenset({"ship"}),
    "ship-large": frozenset({"ship"}),
    "ship-advanced-small": frozenset({"ship"}),
    "ship-advanced-medium": frozenset({"ship"}),
    "ship-advanced-large": frozenset({"ship"}),
    "ship-capital": frozenset({"ship-capital"}),
    "drone": frozenset({"drone"}),
    # The component families are live-verified: the PAU twelve-point
    # series and the Thukker AIPS quote (35/35/86 — the exact 6/7
    # factor) both bill at the Sotiyo's Structure-and-Component fit.
    "component-advanced": frozenset({"component-advanced"}),
    "component-capital": frozenset({"component-capital"}),
    "structure-component": frozenset({"component-advanced", "component-capital"}),
    "equipment": frozenset(),
    "ammunition": frozenset(),
    "structure": frozenset(),
    # Lab: the XL Laboratory Optimization covers copy and invention
    # time; the M/L invention rigs cover invention only; the copy
    # rigs (M Blueprint Copy Accelerator, L Blueprint Copy
    # Optimization — the 2026-12-20 Raitaru scan) cover copying.
    # WIRED (#442's resolution, 2026-12-20): copy times bill through
    # these families — planner.copy_time_seconds's rig term reads
    # them live. The proof: six synced invention jobs at the fitted
    # Sotiyo all read exactly a8 × attempts × hull × skill × 0.62
    # (the decoded −38% at lowsec), and the old 0.465 copy constant
    # decomposes as 0.75 × 0.62 — the rig absorbed into the
    # measurement, so the rig-free copy base is 0.75. The invention
    # windows read the same families (#442's same-session wiring);
    # the research and cost variants cover nothing — record-only.
    "lab": frozenset({"copy", "invention"}),
    "lab-invention": frozenset({"invention"}),
    "lab-copy": frozenset({"copy"}),
    "lab-me-research": frozenset(),
    "lab-te-research": frozenset(),
    "lab-copy-cost": frozenset(),
    "lab-invention-cost": frozenset(),
    "lab-me-research-cost": frozenset(),
    "lab-te-research-cost": frozenset(),
    # Reactors: the Tatara's L-Set covers every reactor class; the
    # Athanor's M-Set splits composite / hybrid / biochemical.
    "reactor": frozenset(
        {"reactor-composite", "reactor-hybrid", "reactor-biochemical"}
    ),
    "reactor-composite": frozenset({"reactor-composite"}),
    "reactor-hybrid": frozenset({"reactor-hybrid"}),
    "reactor-biochemical": frozenset({"reactor-biochemical"}),
    # The reprocessing rigs (#436's fold-in): real slot items — they
    # occupy a fitting slot and calibrate against the same budget —
    # but never bill the ME/TE walk. Their yield effect is the Ore
    # tab's read (RefineryRow.refinery_rig derives the tier from the
    # fitted item; app/refinery.py's formula is unchanged).
    "reprocessing": frozenset(),
}


# The fit label (the 2026-12-20 owner direction): the rig's FULL game
# name minus the "Standup " prefix — the compressed family labels
# collapsed distinct rigs into near-identical reads ("Capital
# Component I" vs "Capital Ship I"), which read as missing rigs
# against an in-game scan. Interim until the owner settles the
# display vocabulary; the panel's rig rows ellipsize to one line and
# carry the full name on the title.


@dataclass(frozen=True)
class RigFit:
    """One decoded rig item: everything the registry display, the
    picker, and the per-family demand walk need, read from the SDE."""

    type_id: int
    name: str
    # Key into RIG_FAMILY_COVERAGE.
    family: str
    # "M" | "L" | "XL" — which hulls the rig fits (RIG_SIZES).
    size: str
    # "t1" | "t2" — the Thukker faction maps t1 (the resolved gate-1
    # mapping: 2594 reads −2, the 2653 −3.7 attribute does not apply).
    tier: str
    faction: bool
    # Effect bases in percent, positive; 0 = the item carries no such
    # effect (the M-Set splits ME and TE across two items).
    me_base: float
    te_base: float
    calibration: int
    # Security class → the rig's OWN modifier (dogma 2355/2356/2357 —
    # the Thukker ×0.1/×1.9/×0.1, standard ×1.0/×1.9/×2.1, reactors
    # ×1.0 low/×1.1 null with no highsec row, reprocessing
    # ×1.0/×1.06/×1.12). A class the rig has no modifier for is
    # absent, never assumed.
    security: dict[str, float]
    # The reprocessing rigs' additive yield bonus over the 50% base
    # (dogma 717: 0.51/0.53 → +0.01/+0.03) — display and the Ore
    # tab's tier derivation; never bills the ME/TE walk.
    refine_base: float = 0.0

    def effective_percent(self, field: str, security_class: str) -> float:
        """The effect's security-scaled percent at a class: base × the
        rig's own modifier; no base or no modifier for the class
        reads 0."""
        base = self.me_base if field == "me" else self.te_base
        if not base:
            return 0.0
        factor = self.security.get(security_class)
        return base * factor if factor is not None else 0.0

    @property
    def label(self) -> str:
        """The fit label (the panel grid's rig read and the picker's
        option text): the rig's FULL game name minus the "Standup "
        prefix — e.g. "XL-Set Ship Manufacturing Efficiency I",
        "L-Set Thukker Advanced Component Manufacturing Efficiency".
        The full name (with the prefix) rides the row titles; see the
        comment above _decode_rig_name for the 2026-12-20 owner
        direction."""
        return (
            self.name[len("Standup "):]
            if self.name.startswith("Standup ")
            else self.name
        )


def _decode_rig_name(type_id: int, name: str) -> tuple[str, str, str, str, bool] | None:
    """(name, family, size, tier, faction) for one Standup industry
    set, or None for everything outside the vocabulary (blueprints,
    combat/moon/grading/cost sets, renamed future items)."""
    match = re.fullmatch(r"Standup (M|L|XL)-Set (.+)", name)
    if match is None:
        return None
    size, core = match.group(1), match.group(2)
    faction = core.startswith("Thukker ")
    if faction:
        core = core[len("Thukker "):]
    tier = "t1"
    if core.endswith(" II"):
        tier = "t2"
        core = core[: -len(" II")]
    elif core.endswith(" I"):
        core = core[: -len(" I")]
    # Fold the M-Set's ME/TE item split onto one family key.
    core = core.replace(" Material Efficiency", " Efficiency").replace(
        " Time Efficiency", " Efficiency"
    )
    family = _RIG_FAMILY_BY_CORE.get(core)
    if family is None:
        return None
    return name, family, size, tier, faction


async def rig_universe(db: AsyncSession) -> dict[int, RigFit]:
    """Every industry-relevant Standup rig in the SDE mirror, decoded.
    One name read over the {M|L|XL}-Set families, one dogma read for
    the matched items (bases, calibration, security modifiers) — the
    universe is bounded (~90 items) and only moves when the SDE
    re-imports."""
    name_rows = (
        await db.execute(
            text(
                "SELECT typeID, typeName FROM sde_invTypes"
                " WHERE typeName LIKE 'Standup M-Set %'"
                "    OR typeName LIKE 'Standup L-Set %'"
                "    OR typeName LIKE 'Standup XL-Set %'"
            )
        )
    ).all()
    decoded: dict[int, tuple[str, str, str, str, bool]] = {}
    for type_id, name in name_rows:
        parsed = _decode_rig_name(type_id, name)
        if parsed is not None:
            decoded[type_id] = parsed
    fits: dict[int, RigFit] = {}
    if not decoded:
        return fits
    attribute_ids = (
        RIG_DOGMA_ME,
        RIG_DOGMA_TE,
        REACTOR_DOGMA_ME,
        REACTOR_DOGMA_TE,
        RIG_DOGMA_REFINING,
        RIG_DOGMA_CALIBRATION,
        *RIG_DOGMA_SECURITY.values(),
    )
    attr_rows = (
        await db.execute(
            text(
                "SELECT typeID, attributeID, COALESCE(valueFloat, valueInt) AS value"
                " FROM sde_dgmTypeAttributes"
                " WHERE typeID IN :type_ids AND attributeID IN :attribute_ids"
            ).bindparams(
                bindparam("type_ids", expanding=True),
                bindparam("attribute_ids", expanding=True),
            ),
            {"type_ids": list(decoded), "attribute_ids": list(attribute_ids)},
        )
    ).all()
    dogma: dict[int, dict[int, float]] = {}
    for type_id, attribute_id, value in attr_rows:
        dogma.setdefault(type_id, {})[attribute_id] = float(value)
    for type_id, (name, family, size, tier, faction) in decoded.items():
        facts = dogma.get(type_id, {})
        reactor = family.startswith("reactor")
        me_attr = REACTOR_DOGMA_ME if reactor else RIG_DOGMA_ME
        te_attr = REACTOR_DOGMA_TE if reactor else RIG_DOGMA_TE
        fits[type_id] = RigFit(
            type_id=type_id,
            name=name,
            family=family,
            size=size,
            tier=("t1" if faction else tier),
            faction=faction,
            me_base=abs(facts.get(me_attr, 0.0)),
            te_base=abs(facts.get(te_attr, 0.0)),
            calibration=int(facts.get(RIG_DOGMA_CALIBRATION, 0)),
            security={
                security_class: facts[attribute_id]
                for security_class, attribute_id in RIG_DOGMA_SECURITY.items()
                if attribute_id in facts
            },
            refine_base=round(
                max(0.0, facts.get(RIG_DOGMA_REFINING, 0.0) - 0.5), 4
            ),
        )
    return fits


def family_factors(
    rigs: Sequence[RigFit], security_class: str | None
) -> dict[str, tuple[float, float]]:
    """Product family → (ME percent, TE percent) from the fitted
    covering rigs at a security class — the demand walk's per-family
    lookup. A family no fitted rig covers reads absent (the caller's
    .get default is 0 — the conservative direction); two rigs covering
    one family never stack, the strongest wins (defensive: the trusted
    coverage set has no real overlap)."""
    out: dict[str, tuple[float, float]] = {}
    for fit in rigs:
        for family in RIG_FAMILY_COVERAGE.get(fit.family, ()):
            me = fit.effective_percent("me", security_class or "")
            te = fit.effective_percent("te", security_class or "")
            previous = out.get(family, (0.0, 0.0))
            out[family] = (max(previous[0], me), max(previous[1], te))
    return out


def lab_te_percent(
    rigs: Sequence[RigFit], security_class: str | None, activity: str
) -> float:
    """The fitted lab-family rig's TE percent for one lab activity
    ("copy" | "invention") at a structure — the wired lab terms
    (#450/#442): the copy rig term in planner.copy_time_seconds and
    the invention window's rig multiplier read here off the facility's
    live registration. The lab families key by activity
    (RIG_FAMILY_COVERAGE: "lab" covers both, "lab-copy"/
    "lab-invention" their own); a facility with no covering rig reads
    0 — the conservative direction, and the honest drift answer for
    hand-built rows and facility-less plans."""
    return family_factors(rigs, security_class).get(activity, (0.0, 0.0))[1]


async def fitted_rigs(
    db: AsyncSession, structure_ids: Sequence[int]
) -> dict[int, list[RigFit]]:
    """The fitted rig set per structure (position-ordered), decoded
    against the SDE universe. A rig the mirror no longer knows (removed
    from the game, SDE re-import pending) drops out of the read — the
    row stays for the registry UI to surface as an unknown item."""
    if not structure_ids:
        return {}
    universe = await rig_universe(db)
    rows = (
        await db.execute(
            select(StructureRig)
            .where(StructureRig.structure_id.in_(structure_ids))
            .order_by(StructureRig.position, StructureRig.id)
        )
    ).scalars().all()
    out: dict[int, list[RigFit]] = {structure_id: [] for structure_id in structure_ids}
    for rig in rows:
        fit = universe.get(rig.rig_type_id)
        if fit is not None:
            out.setdefault(rig.structure_id, []).append(fit)
    return out


async def fitted_services(
    db: AsyncSession, structure_ids: Sequence[int]
) -> dict[int, list[int]]:
    """The fitted service modules per structure (position-ordered
    type ids) — the fitting window's other slot type. Only the
    catalog's items resolve here (SERVICE_CATALOG); unknown rows stay
    in the table and simply don't read."""
    if not structure_ids:
        return {}
    rows = (
        await db.execute(
            select(StructureService)
            .where(StructureService.structure_id.in_(structure_ids))
            .order_by(StructureService.position, StructureService.id)
        )
    ).scalars().all()
    out: dict[int, list[int]] = {structure_id: [] for structure_id in structure_ids}
    for service in rows:
        if service.service_type_id in SERVICE_CATALOG:
            out.setdefault(service.structure_id, []).append(
                service.service_type_id
            )
    return out


async def tax_dials(
    db: AsyncSession, structure_ids: Sequence[int]
) -> dict[int, dict[str, float | None]]:
    """The per-structure tax dials (keyed by TAX_DIALS' vocabulary) —
    the game's family- and lab-level tax rates that ride beside the
    registrations' standard per-activity rates."""
    if not structure_ids:
        return {}
    rows = (
        await db.execute(
            select(StructureTax).where(
                StructureTax.structure_id.in_(structure_ids)
            )
        )
    ).scalars().all()
    out: dict[int, dict[str, float | None]] = {
        structure_id: {} for structure_id in structure_ids
    }
    for row in rows:
        if row.tax_key in TAX_DIALS:
            out.setdefault(row.structure_id, {})[row.tax_key] = row.tax_rate
    return out



# --- Registry reads -----------------------------------------------------------


@dataclass
class RegistrationRow:
    """One registry row: a structure's registration for an activity,
    with the structure-level facts denormalized for the grouped
    table."""

    registration_id: int
    structure_id: int
    activity: str
    structure_name: str
    structure_type: str
    # Denormalized for the planner's join-free reads (cost index lookups).
    system_id: int | None
    system_name: str | None
    security_class: str | None
    # The structure's fitted rig set (#436), decoded from the SDE —
    # rigs are a structure-level physical fact (one fitting window,
    # one calibration budget), denormalized onto every registration
    # row of the structure. The per-family demand walk reads it via
    # family_factors; tax and the default flag stay per-activity.
    rigs: list[RigFit]
    tax_rate: float | None
    is_default: bool
    supercapital_assembly: bool
    # Faction Warfare membership, DERIVED from the synced /fw/systems/
    # snapshot (never a curated flag): the −30% gross job-cost bonus
    # (FACTION_WARFARE_COST_BONUS) applies to every activity the
    # structure registers while its system sits in the war.
    fw_space: bool
    # The structure's tax dials (#436's tax-granularity rounds): the
    # game's family- and lab-level rates that ride beside this
    # registration's standard rate. The walk resolves a node's tax as
    # dial ?? registration rate. Defaults empty (no dials set — the
    # standard rates apply), so hand-built rows keep working.
    dials: dict[str, float | None] = field(default_factory=dict)
    # The structure's fitted SERVICE modules' type ids (#443): the
    # reactor services gate which reaction classes can install at the
    # facility at all, so the demand walk reads the set beside the
    # rigs. Same structure-level denormalization; services never gate
    # the other activities (labs and plants install by default).
    # Defaults empty (hand-built rows keep working; the gate reads no
    # services — the honest drift answer).
    services: list[int] = field(default_factory=list)


@dataclass
class ImportCandidate:
    """A player structure the asset sync has observed but that isn't
    registered (the import card). Restricted sightings stay listed but
    carry no usable name or system."""

    location_id: int
    name: str | None
    system_name: str | None
    restricted: bool


async def fw_system_ids(db: AsyncSession) -> set[int]:
    """The systems currently in Faction Warfare — the synced
    /fw/systems/ snapshot's key set (app.esi.world's family). The
    −30% gross job-cost bonus (FACTION_WARFARE_COST_BONUS) keys on
    this, derived at read time: a war-front flip re-reads on the next
    sync, and a system the list drops simply loses the bonus."""
    rows = await db.execute(select(FwSystem.system_id))
    return set(rows.scalars())


async def registration_rows(db: AsyncSession) -> list[RegistrationRow]:
    """Every registration with its structure, name-ordered within each
    activity group. The FW badge is derived here (fw_system_ids) —
    membership is a synced fact, never a stored flag."""
    fw_ids = await fw_system_ids(db)
    rows = (
        await db.execute(
            select(StructureRegistration, Structure)
            .join(Structure, Structure.id == StructureRegistration.structure_id)
            .order_by(
                StructureRegistration.activity,
                Structure.name,
                Structure.id,
            )
        )
    ).all()
    structure_ids = sorted({structure.id for _registration, structure in rows})
    rigs_by_structure = await fitted_rigs(db, structure_ids)
    dials_by_structure = await tax_dials(db, structure_ids)
    services_by_structure = await fitted_services(db, structure_ids)
    return [
        RegistrationRow(
            registration_id=registration.id,
            structure_id=structure.id,
            activity=registration.activity,
            structure_name=structure.name,
            structure_type=structure.structure_type,
            system_id=structure.system_id,
            system_name=structure.system_name,
            security_class=structure.security_class,
            rigs=rigs_by_structure.get(structure.id, []),
            services=services_by_structure.get(structure.id, []),
            dials=dials_by_structure.get(structure.id, {}),
            tax_rate=registration.tax_rate,
            is_default=registration.is_default,
            supercapital_assembly=structure.supercapital_assembly,
            fw_space=structure.system_id in fw_ids,
        )
        for registration, structure in rows
    ]


async def activity_registrations(
    db: AsyncSession, activity: str
) -> list[RegistrationRow]:
    """Every registration for one activity, name-ordered — the planner's
    per-activity facility selector list. The FW badge is derived here
    (fw_system_ids), the same read registration_rows carries."""
    fw_ids = await fw_system_ids(db)
    rows = (
        await db.execute(
            select(StructureRegistration, Structure)
            .join(Structure, Structure.id == StructureRegistration.structure_id)
            .where(StructureRegistration.activity == activity)
            .order_by(Structure.name, Structure.id)
        )
    ).all()
    structure_ids = sorted({structure.id for _registration, structure in rows})
    rigs_by_structure = await fitted_rigs(db, structure_ids)
    dials_by_structure = await tax_dials(db, structure_ids)
    services_by_structure = await fitted_services(db, structure_ids)
    return [
        RegistrationRow(
            registration_id=registration.id,
            structure_id=structure.id,
            activity=registration.activity,
            structure_name=structure.name,
            structure_type=structure.structure_type,
            system_id=structure.system_id,
            system_name=structure.system_name,
            security_class=structure.security_class,
            rigs=rigs_by_structure.get(structure.id, []),
            services=services_by_structure.get(structure.id, []),
            dials=dials_by_structure.get(structure.id, {}),
            tax_rate=registration.tax_rate,
            is_default=registration.is_default,
            supercapital_assembly=structure.supercapital_assembly,
            fw_space=structure.system_id in fw_ids,
        )
        for registration, structure in rows
    ]


async def default_facilities(db: AsyncSession) -> dict[str, RegistrationRow | None]:
    """The planner's per-activity facility default: the activity's
    `is_default` registration, else its first registration by id (a
    registry with defaults unset still resolves something), else None.
    Copying falls back to the invention default when it has no own
    registration — the recorded 2026-11-22 decision (copy jobs may run
    elsewhere with the BPCs transported, so the two can diverge per
    plan, but copying rarely earns a dedicated registration)."""
    rows = await registration_rows(db)
    by_activity: dict[str, list[RegistrationRow]] = {}
    for row in rows:
        by_activity.setdefault(row.activity, []).append(row)
    defaults: dict[str, RegistrationRow | None] = {}
    for activity in ACTIVITIES:
        candidates = by_activity.get(activity, [])
        default = next((row for row in candidates if row.is_default), None)
        if default is None and candidates:
            # registration_rows orders by name; the fallback picks the
            # lowest registration id for stability.
            default = min(candidates, key=lambda row: row.registration_id)
        defaults[activity] = default
    if defaults.get("copying") is None:
        defaults["copying"] = defaults.get("invention")
    return defaults


@dataclass
class RefineryRow:
    """One registry structure able to host reprocessing (#188's Ore
    panel pick, denormalized): the yield-relevant facts — structure
    type (hull bonus), security class (rig scaling), and the
    reprocessing rig TIER, derived from the structure's FITTED set
    (#436's fold-in: the reprocessing rig is a real slot item, so the
    registry row reads the fitted item's tier; the curated column is
    gone). "none" when nothing reprocessing-family is fitted; None
    for NPC stations (no fitting window)."""

    id: int
    name: str
    structure_type: str
    security_class: str | None
    refinery_rig: str | None


def _fitted_refinery_tier(rigs: list[RigFit]) -> str | None:
    """The fitted reprocessing rig's tier — the Ore tab's rig input.
    None when nothing reprocessing-family is fitted."""
    for fit in rigs:
        if fit.family == "reprocessing":
            return fit.tier
    return None


async def refinery_rows(db: AsyncSession) -> list[RefineryRow]:
    """Every registered structure that can refine, name-ordered: NPC
    stations (native reprocessing), and ANY Upwell hull with the
    Reprocessing Facility service fitted (the 2026-12-20 owner find:
    the service fits ECs too — Eram - Forge's Raitaru has one — and
    the 50% base rides the service module, dogma 717 = 0.5; only the
    hull YIELD bonus is refinery territory, app/refinery.py). Without
    the service the structure cannot reprocess and drops out here —
    the same conservative fall-back the unflagged registry takes. The
    rig tier derives from each structure's fitted reprocessing rig."""
    rows = (
        await db.execute(
            select(
                Structure.id,
                Structure.name,
                Structure.structure_type,
                Structure.security_class,
            ).order_by(Structure.name)
        )
    ).all()
    refinery_ids = [row.id for row in rows if row.structure_type != "station"]
    rigs_by_structure = await fitted_rigs(db, refinery_ids)
    services_by_structure = await fitted_services(db, refinery_ids)
    out: list[RefineryRow] = []
    for id, name, structure_type, security_class in rows:
        if structure_type != "station" and (
            REPROCESSING_SERVICE
            not in services_by_structure.get(id, [])
        ):
            continue  # no reprocessing service fitted: not a refinery
        out.append(
            RefineryRow(
                id=id,
                name=name,
                structure_type=structure_type,
                security_class=security_class,
                refinery_rig=(
                    None
                    if structure_type == "station"
                    else (
                        _fitted_refinery_tier(rigs_by_structure.get(id, []))
                        or "none"
                    )
                ),
            )
        )
    return out


async def default_refinery(db: AsyncSession) -> RefineryRow | None:
    """The registry's default refining facility (the 2026-12-10 owner
    direction): the REFINING registration flagged default on the
    Structures page, joined to its structure — exactly one via the
    registration table's per-activity partial unique index. None when
    no default is flagged: the Ore surfaces fall back to the
    NPC-station context, and an unflagged registry never changes the
    panel behind the owner's back. Deliberately flag-only — no
    first-registration fallback (default_facilities' planner
    convenience would move yield context silently)."""
    row = (
        await db.execute(
            select(
                Structure.id,
                Structure.name,
                Structure.structure_type,
                Structure.security_class,
            )
            .join(
                StructureRegistration,
                StructureRegistration.structure_id == Structure.id,
            )
            .where(
                StructureRegistration.activity == REFINING_ACTIVITY,
                StructureRegistration.is_default,
                Structure.structure_type.in_(
                    ACTIVITY_STRUCTURE_TYPES[REFINING_ACTIVITY]
                ),
            )
            .order_by(Structure.id)
        )
    ).first()
    if row is None:
        return None
    id, name, structure_type, security_class = row
    rigs = (
        (await fitted_rigs(db, [id])).get(id, [])
        if structure_type != "station"
        else []
    )
    if structure_type != "station":
        services = (await fitted_services(db, [id])).get(id, [])
        if REPROCESSING_SERVICE not in services:
            return None  # no reprocessing service: not a refinery
    return RefineryRow(
        id=id,
        name=name,
        structure_type=structure_type,
        security_class=security_class,
        refinery_rig=None if structure_type == "station" else (
            _fitted_refinery_tier(rigs) or "none"
        ),
    )


async def import_candidates(db: AsyncSession) -> list[ImportCandidate]:
    """Seen-in-sync structures not yet registered. Structures without
    industry lines (market hubs) are indistinguishable in the data —
    they stay importable; the owner decides what registers (market hubs
    belong to the M15 market manager, not here)."""
    structure_rows = (
        await db.execute(
            select(UniverseLocation)
            .where(UniverseLocation.kind == "structure")
            .order_by(UniverseLocation.name)
        )
    ).scalars().all()
    registered = set(
        (
            await db.execute(
                select(Structure.location_id).where(Structure.location_id.is_not(None))
            )
        ).scalars()
    )
    system_rows = (
        await db.execute(
            select(UniverseLocation.location_id, UniverseLocation.name).where(
                UniverseLocation.kind == "solar_system"
            )
        )
    ).all()
    system_names = dict(system_rows)
    candidates: list[ImportCandidate] = []
    for location in structure_rows:
        if location.location_id in registered:
            continue
        candidates.append(
            ImportCandidate(
                location_id=location.location_id,
                name=None if location.restricted else location.name,
                system_name=system_names.get(location.system_id)
                if location.system_id
                else None,
                restricted=location.restricted,
            )
        )
    return candidates


async def system_suggestions(
    db: AsyncSession, query: str, *, limit: int = 25
) -> list[dict]:
    """Type-ahead over EVERY solar system in New Eden, read from the
    SDE mirror's mapSolarSystems (the 2026-12-20 owner find: the
    Auner system was absent — #330's slice had based the suggestions
    on universe_locations, the ~56 systems the syncs had resolved, so
    any system outside the synced footprint was unsuggestable; the
    mirror knows all ~8,500). DB-pure as before — zero ESI where the
    old per-candidate fetch issued up to 25 serial calls per request
    when cold. A mirror row with no security (never happens in
    practice) degrades to None: the chip stays unselected. Each
    suggestion carries the classified security so the form can select
    the matching chip on pick — the mockup's "security 0.3 · lowsec"
    row."""
    pattern = f"{query.strip()}%"
    rows = (
        await db.execute(
            text(
                "SELECT solarSystemID, solarSystemName, security"
                " FROM sde_mapSolarSystems"
                " WHERE solarSystemName LIKE :pattern"
                " ORDER BY solarSystemName LIMIT :limit"
            ),
            {"pattern": pattern, "limit": limit},
        )
    ).all()
    suggestions = []
    for system_id, name, security in rows:
        security_status = float(security) if security is not None else None
        suggestions.append(
            {
                "system_id": system_id,
                "name": name,
                "security_status": security_status,
                "security_class": (
                    classify_security(security_status)
                    if security_status is not None
                    else None
                ),
            }
        )
    return suggestions


async def resolve_system(
    db: AsyncSession, esi: ESIClient, system_id: int
) -> tuple[str | None, str | None] | None:
    """(name, security_class) for a system id: ESI's system endpoint
    (public, ETag-cached) first, the local universe_locations row as
    fallback when ESI is unreachable (the local row has no security —
    the class then stays unset). None when neither source knows the
    id."""
    try:
        body = await esi.get_public(f"/universe/systems/{system_id}/")
    except Exception:
        body = None
    if body is not None and body.get("name"):
        return body["name"], classify_security(float(body.get("security_status", 0.0)))
    local = (
        await db.execute(
            select(UniverseLocation).where(
                UniverseLocation.location_id == system_id,
                UniverseLocation.kind == "solar_system",
            )
        )
    ).scalar_one_or_none()
    if local is not None:
        return local.name, None
    return None
