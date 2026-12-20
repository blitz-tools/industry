# Structures

The facility registry under **Industry → Structures**: where industry
happens, and what multiplies. Every planner calculation is per-facility —
material and time bonuses from the fitted rigs and the hull, tax on
install cost — so the registry is the user-state side of that math (the
SDE and market syncs supply the rest).

The page is a **panel grid** of statically-shaped panels — fixed
22rem tracks, every section an explicit height, the rig block always
three rows and the registrations block always five, so every panel
renders one constant shape. A **filter bar** above the grid narrows
it by system, structure type, and registered activity — the options
carry the registry's own census with counts, the selection rides the
URL (shareable) and remembers in the session (a return visit lands
back on the last view), and unknown or stale values self-heal to
All. Each panel is the fitting-window read — an oversized hull icon
with the fitted rig slots stacked beneath it and the live
calibration budget (`300 / 400 · 3 / 3 slots`) — above an information
box: the system with its security class (and the `fw` chip when the
synced war list carries the system), one row per activity
registration with its tax and default badges, and a per-family
coverage list.

## Registrations, not structures

A structure registers **per activity** (manufacturing, copying,
invention, reactions, refining): an engineering complex can host
manufacturing and copying at once, so its panel lists both rows.
Structure-level facts — name, type, system, the supercapital-assembly
capability, the fitted rig set — live on the structure; the
per-activity dials — tax, the default flag — live on the registration.

Exactly **one default per activity** is enforced (setting a new default
demotes the previous one; unchecking leaves the activity default-less).
The planner pre-selects the default and the build plan can override per
job.

## Fitted rigs and the per-family bill

The registry mirrors the in-game fitting window: at most **three rig
slots** against a **400-point calibration budget** (t1 items cost 100,
t2 150, the Thukker faction 100), and every rig is **size-matched** to
its hull — M → Raitaru/Athanor, L → Azbel/Tatara, XL → Sotiyo. One rig
item carries **both** the ME and TE effect (the M-Set splits them into
two items), and every rig fact — family, tier, effect bases,
calibration, and the per-rig security modifiers — decodes from the SDE
at read time, so a CCP balance pass is a re-import, never a code
change.

Rigs bill **per product family**: ships, drones, the two component
families, and the three reactor classes. A family no fitted rig
covers gets **no discount** — the bill errs high, never short — and
the panel's coverage strip names every family the structure's
registered activities bill, covered (with the security-scaled percent)
or not. An uncovered family distinguishes *not fitted* from
*structurally impossible* (a Sotiyo can never cover drones — no XL
drone rig exists) on the tooltip.

The **Thukker faction** variants bill the t1 value (their dogma carries
the t1 base; the extra −3.7 attribute does not apply to manufacturing
ME — verified against a live install quote).

The **reprocessing rig** is a real slot item too (#436's review
fold-in): the Monitor sets (Tatara's L-Set, the Sotiyo-sized XL) and
the M-Set grading processors (Athanor) appear in the picker's
**Reprocessing** group, take a genuine slot and calibration, and the
Ore panel derives its yield tier from the fitted item — the curated
tier selector is gone, and a refinery's panel counts its real fit.

The **lab family** is complete (the Raitaru scan): the M-Set splits
copy, invention, and research into separate Accelerator items, the
L-Set carries the same splits as Optimization items, and the XL-Set
merges them (Laboratory Optimization). The copy and invention TE
**bill** — copy job times multiply the rig's TE beside the hull and
skill factors, and the invention plan's per-attempt windows do the
same (the wiring the synced job history verified: six invention jobs
at the fitted Sotiyo read exactly `a8 × attempts × hull × skill ×
0.62`, and the copy model's old 0.465 constant decomposes as
`0.75 × 0.62` — the rig absorbed, so the rig-free copy base is
0.75); the research and cost variants are record-only (the planner
does not model research jobs or the cost-optimization effects —
they fit, decode, and display, never bill).

## Service modules

Every player structure carries a second slot type the registry
records: **service modules** — no calibration, and a service *enables*
capability rather than discounting it. The catalog mirrors the
fitting window's own set, filtered per item to the hulls it fits: the
engineering services (Manufacturing Plant, Invention Lab, Research
Labs, the Capital and Supercapital Shipyards) on engineering
complexes; the reactor services (Composite / Hybrid / Biochemical)
and the Reprocessing Facility — which carries the 50% reprocessing
base itself — on refineries; the Moon Drill on refineries; and the
citadel and FLEX services (Market Hub, Cloning Center, cynosural
infrastructure) on any Upwell hull.

The three reactor services gate which reaction classes can install
at a refinery at all — a class without its service reads **no
service** on the coverage strip (distinct from *no rig*), and a
refinery hull without the Reprocessing Facility service is not a
reprocessing facility: it drops out of the Ore tab's refinery list
and the surfaces fall back to the NPC-station context. The defense
slots (high / medium / low) are deliberately out of the registry —
nothing the planner multiplies.

## Tax dials and the offices rate

Beside the per-activity registration rates, the game sets some taxes
per family or per lab activity — the **tax dials**:

- **Manufacturing (Capitals)** — capital-ship manufacturing jobs
  (capital components build at the standard manufacturing rate); an
  unset dial falls back to the manufacturing registration's rate.
- **Composite / Hybrid / Biochemical Reactions** — each reaction
  class bills its own dial; unset falls back to the reactions rate.
- **Material / Time Efficiency Research** — record-only: the planner
  does not model research jobs, but the rates live here for the
  day it does.

The planner resolves a node's install tax as **dial, else the
activity's registration rate** — the same per-family principle as the
rigs. The **Corporation Offices rate** (Ƶ/month) stores beside them:
a record-only field for future monthly-expense tracking against the
hangars; nothing consumes it yet.

## Systems and security

Pick a solar system from the type-ahead — **every system in New
Eden**, read from the SDE mirror (the sync footprint no longer
limits the list; the save resolves the picked system's name and
security class through ESI). The security class derives at save time
and is stored on the structure; the hand-set control only exists
for registrations without a system, where rig effectiveness still
needs a class.

The **supercapital assembly** flag is validated, not trusted:
engineering complexes in nullsec systems only. Community documentation
additionally points at sovereignty plus the *Supercapital Construction
Facilities* infrastructure-hub upgrade — an unconfirmed pin; the flag
gates the final hull job only, never the component builds.

## The edit dialog

Add and edit open a **pop-over dialog** (the same in-app dialog chrome
as the delete confirmations) that saves the whole structure at once:

- **Identity** — name, structure type, the system type-ahead with its
  derived security chips.
- **The fitting editor** — three slot selects filtered to the hull's
  size class and grouped by family, with the calibration budget shown
  live (an over-budget fit blocks the save, as do size mismatches and
  duplicate items).
- **The registration matrix** — one row per activity: check to
  register, uncheck to remove; each row carries its own tax and
  default flag. A save with nothing checked is rejected — deleting the
  structure is the panel's explicit ✕. The reprocessing rigs live in
  the fitting editor above (a real slot item, like in-game).

Existing plans never move: their exported facility pins froze at
export, so registry edits only change what the *next* export computes.

## Import from sync

Player structures the asset sync has observed (blueprint, material, and
job locations) that aren't registered yet appear as import suggestions —
importing pre-fills the name and system; activity, type, rigs, and tax
still need a decision. Market hubs (structures with no industry lines)
are not distinguishable in the data and stay importable, but belong to
the market manager, not this registry. Restricted sightings (no rostered
character can dock) stay listed until a sync resolves them.

## What the planner multiplies

The reference card on the page shows the lookup layer the planner reads —
hull bonuses, the fitted rigs' per-family bases scaled by their own
security modifiers, the fitting budget, tax plus the system cost index.
Values decode from the SDE mirror and live ESI dogma; provenance lives
in `app/facilities.py`, and a CCP balance pass is a re-import, never a
code change.
