# Mockup iteration notes

Working notes for design passes on these mockups. Settled decisions
graduate to `MILESTONES.md` ("Decisions already made") and are removed
here — this document shrinks as it is consumed; it is not an archive.
Line references are point-in-time and drift as files are edited —
locate by feature if a line is stale.

## Original spec (from the prompting session)

Distilled below. If a question ever comes up about exactly what the
original spec said, the full prompt is preserved verbatim in
`ORIGINAL-PROMPT.md` (optional reading — this section is the working
reference).

Two pages: the **build planner** (search → select → target count) and the
**build plan** (the calculated result). Key requirements as specified:

- Search box with autocomplete: all matching blueprints as you type, icon
  beside each match. "Match From Inventory" button filters to owned only.
- After selection: overview of components/materials with required counts,
  updating live as target count changes. Multiple copies of the same
  blueprint shown as an overlay with location, ME (Material Efficiency)
  and TE (Time Efficiency) per BPO (Blueprint Original)/BPC (Blueprint
  Copy).
- "Calculate" at the bottom executes the plan: raw material requirements,
  blueprint copy requirements (BPC count + run counts), job allocation
  overview, and a visual reverse product chain indicator.
- Raw materials list: target count, available count, percentage, and a thin
  horizontal bar (e.g. 5.3M tritanium required, half available → 50% bar).
- Required blueprints listed with Missing / Owned chips.
- Job allocation: characters and their job slots, each slot showing the
  blueprint to use, job type (**reaction, copy, invention, or manufacture**),
  the structure to run it in, and the run count. In-progress jobs show status
  and time-to-delivery. **"Next up" shows *the next job that should be
  executed in this slot* once delivery completes** (definite, singular).
- The product chain is **live-modifiable**: stages can be marked "Purchase"
  via a chip that toggles back to "Build". The spec said "identify build
  *stages* that they want to mark as purchase" — stage-level wording.
- Stage state vocabulary (exactly four, as specified):
  1. **Missing inputs** — materials or components not yet available
  2. **Ready to build** — inputs available AND a job slot is free AND the
     blueprint copy/original is available
  3. **Ready to Deliver** — the jobs satisfying the stage are completed and
     ready to deliver
  4. **Stage Complete** — all outputs delivered from the stage
- No market data (out of scope; pricing is M10).

Implementation notes already settled: blueprint types return 400 on the
plain icon endpoint, so icons use the bp/bpc render variants (matching the
app's `type_icon_url`); all image URLs across the pages verified HTTP 200.

## Review outcome — settled

2026-11-17 pass:

- **"In progress" (cyan) stays as a fifth stage state.** The spec's four
  states jump from "Ready to build" to "Ready to Deliver" with nothing for
  the executing phase. This is a genuine spec gap, now filled.
- **Next-up hints on idle slots stay in the fresh plan too** (extension
  beyond spec, judged more useful than only-after-delivery).
- **`.activity-tag.inv` (invention) stays in the CSS** — invention is a
  spec'd job type; the Typhoon chain simply has no invention nodes.
- Everything else matches spec: Match From Inventory, live target recompute,
  owned-copies overlay, material meters, required-blueprint chips, two-page
  split. No iteration needed there.

2026-11-18 product-owner calls (applied to the mockups same day; the
milestone-affecting vocabulary graduated to `MILESTONES.md`):

- **State model**: the chip carries the spec state; the gating reason
  (BPC copy progress, waiting upstream) renders as secondary text + meter
  beside it. Phase summaries roll up worst-child; purchased nodes drop out
  of phase state/percent and count toward acquisition.
- **Purchase scope**: node-level data model + phase-level bulk toggle
  ("Purchase all" on phase rows and the fresh plan's chain strip).
- **Next-up**: one owner per queued job — queued jobs are labeled per BPC;
  LSBU (Life Support Backup Unit) jobs read "LSBU BPC 1 × 125 runs" on
  schlepzrage, "BPC 2" on Octavia; queue depth is next + one "then" + a
  "+N more" count.
- **Blueprint availability is plan-time**: the active page omitting the
  Required blueprints section is the intended behavior — the blueprint
  set is considered immutable once a plan is active. A missing
  blueprint at plan time forces the node to Purchase (chip locked, no
  Build option), and purchasing removes the node's inputs from the
  raw-material math (the commodity itself is acquired instead). →
  graduated to `MILESTONES.md`.
- **Phase numbering**: phases now count up in build order (fuel blocks =
  phase 1 → target = phase 5), so phase and wave numbers increase
  together toward completion — waves are temporal install batches,
  phases are dependency layers, and progress moves both counters the
  same direction. → graduated to `MILESTONES.md`; the reference
  models + `reference/chains/TYPHOON-CHAIN.md` renumber landed
  2026-11-18.
- **Copy-vs-direct**: no dedicated UI — the planner accounts for the
  rule in wave composition, and the wave job requests are the surface
  (an early wave requests the copies later phases need; a later wave
  uses the BPO directly where a copy was unnecessary). → graduated to
  `MILESTONES.md`.

Polish bundle applied 2026-11-18: `slot ready` borders on the four fresh
manufacturing slots; sentence-case stage states; standing tint on the
Purchase chip so interactive chips read differently from outline-only
state pills; job splits in `node-runs` in both views; copy-plan no-copy
rows moved to a footnote with best-ME wording ("10 runs from the best-ME
BPCs, ME 10 / TE 20"); acquisition table defaults to gaps only with a
"Show all 29 types" toggle and a "blocks CTR builds" callout (CTR — Core
Temperature Regulator) on Chiral
Structures; required blueprints collapsed to a summary line plus
exceptions (Typhoon BPC-only, off-location Hydrogen BPO).

Also fixed while in there: the fresh plan's "25 types" stat tile — the
`reference/chains/TYPHOON-CHAIN.md` terminator table has 29 types (7 minerals + 4 moon +
10 PI (Planetary Industry) + 8 ice), so the tile now reads 29.

## Fit-plan pass (2026-12-30, #277 slice 0b)

Proposed against the reference set: `planner-fit.html` (the entry
mode) and `fit-plan.html` (the fit page), using the standing case
(the [NVY] Arty Thrasher fit ×10) with the live mirror's real
classification. Everything composes the established component
vocabulary — no new CSS classes beyond a monospace paste-box style.

Applied to the pages (proposals, awaiting the owner's review —
graduate to MILESTONES.md on sign-off):

- **The entry is a mode on the planner page**: the paste box replaces
  the search box, the decomposition review replaces the single
  target card, and the plan inputs (participants, facilities,
  market) are the SAME form applied group-wide — mocked collapsed to
  summary rows to say so explicitly. Per-member staging-home claims
  are deliberately NOT offered at entry (members are drafts; claims
  live on each member's detail page as today).
- **The decomposition review's shape**: one row per distinct item
  (7 gun lines = one target of 7), columns Build (checkbox — the
  skip control) / Target / Producer (commodity-first sub-line) /
  Per fit / Count (a stepper — editable overrides pre-filled at
  per-fit × N) / classification chip. Market-only rows group beneath
  with **Market** / **LP store** chips and no steppers — flagged,
  excluded, still visible for the completeness story.
- **The fit page owns the merged view; member pages keep their own**:
  the fit page composes the group wave bar (one wave system for the
  sum — member-tagged jobs, shared slots and locks, each member's
  phases its own dependency distances), the member rollup (status +
  its slice of the merged waves), the stacked bill (#498's engine
  scoped to the group: one stacked need per type, the per-member
  split beside the total, the **shared source** overlap badge,
  invention ceiling lines composed across the five invented
  members), haul trips with mode chips, and the **acquisition set**
  (the not-built completion story: skipped buildables + market-only
  rows, cheapest covering market per line, LP offer economics with
  the market alt, market lines riding the trips by hub). Member
  detail pages are unchanged — no forked per-member read of the
  merged schedule, the slice column is the only place the two views
  meet.
- **The plans-list group row**: members nest under their fit with
  the group line carrying the rollup and the group bulk actions
  (Approve / Activate / Complete all — #538's machinery scoped to
  the membership); plain plans interleave unchanged; per-plan row
  actions survive.

Owner review round (same day, two calls — applied to the pages):

- **The Build checkbox is the skip control** — on every buildable
  row, the hull's included (a hoisted Build hull checkbox beside the
  fit name; the chip is retired). Unchecked = skipped: untracked from
  an inputs perspective (no member plan, no chain, no build-bill
  lines), still counted in the fit's completion set with its count
  intact. The standing case demos the state with the paste (cheap to
  buy) and the RF round (the LP front not worth it) skipped —
  9 members, 2 skipped.
- **The acquisition set** (replacing the "not planned" section):
  skipped buildables + market-only rows render together as the fit's
  not-built completion set — each line with its count, acquire-via
  chip, and **cheapest covering market** (the same hub walk the build
  bill uses; the LP lines name their offer economics with the market
  alt beside them). Market lines join the haul trips by hub (Trip
  chips per row — the Jita set rides Trip 1, the webifiers' cheaper
  Hek book stands as its own Trip 3); LP lines redeem at the offer
  stations, never a market haul.

## Open

Fit-plan pass, awaiting the owner's next review (updated 2026-12-30
after the checkbox round):

- **Entry placement** — mocked as a mode on `/planner`; a dedicated
  route is the alternative. The mockup's shape works either way.
- **Per-row count overrides** — steppers on every buildable row;
  simpler alternatives (fit-count only, or overrides only on the
  ship/ammo rows) trade flexibility for a shorter table. (The count
  steppers also serve the acquisition set's skipped rows — the
  quantity is the buy quantity.)
- **The fit page's economics** — deliberately omitted: per-member
  estimated sell/profit stay on each member's Market panel; the fit
  page's readouts are operational (bill, trips, waves, rollup). A
  composed economics summary is the follow-on if wanted.
- **The group wave bar's dead zones** — the merged bar keeps the
  per-plan bar's hatched vocabulary; the merged dead zones
  (invention retry windows gating later members) read on hover.
  Whether the group bar also carries per-member lane ticks (the
  #198 Gantt's row vocabulary) is a composition question for slice 4's
  surfaces.
- **Group deletion / abandonment semantics** — members outlive their
  group (the no-FK pin); whether an explicit "disband group" action
  exists or groups retire when their last member finishes is
  unsettled. The plans-list mockup proposes no disband action.
- **Skip reversibility** — the mockup's re-run story keeps the pinned
  decomposition (a skipped item re-checks at re-run and the fan-out
  adds its member); confirm re-run is the only path, or whether the
  fit page offers an inline un-skip.
