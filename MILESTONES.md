# Milestones — Industry Planner

The build-out plan for the industry planner, derived from `TODO.md` (which
stays the surface for small items and ideas). Each milestone carries its
goal, scope, and a validation step, so a session can pick one up and go.
Order matters within a track, not across all of them — dependencies are
called out explicitly.

Validation case throughout: the **Typhoon** (T1 battleship) blueprint. The
chain it produces (ship → components → reaction intermediates → moon
materials, PI (Planetary Industry) commodities, and minerals) is familiar ground and
exercises phases, blueprint availability, and asset measurement.
Correction (2026-11-16, confirmed against the live mirror): the chain
**does require reactions** (though not invention) — the components take
reaction products (Pressurized Oxidizers, Reinforced Carbon Fiber)
whose own recipes are a further reaction layer consuming fuel blocks
(manufacturing) and moon materials. Reactions commonly sit in the
early, deep portions of even T1 chains, which is why reaction
resolution is part of M5's initial scope rather than a later
extension. Invention arrives only with T2 targets; T3's interface
with it is to-be-determined (M8).

## End goal (clarified 2026-11-16)

A **work-distribution planner** for a single corporation and its
registered characters, building target products as efficiently as
possible — reduced material inputs with maximum time efficiency.

Input a target build and quantity; the system reverses the product
chain to raw-material inputs, then builds up every chain layer,
distributing the work across the corporation's characters based on
skill availability for each blueprint and chunking it across available
build slots so the components the next stage needs complete as fast as
possible. The parallelism mechanism is **BPC (Blueprint Copy) copies**:
the planner recommends how many copies to make from owned BPOs
(Blueprint Originals) and each one's run
count, so jobs install simultaneously across slots — a single
max-run job is always the most material-efficient but slowest, so
more slots are bought at a material cost. A **profit-vs-throughput
control** (plan-level, **three positions**, 2026-11-18) sets the
plan's posture: **profit** concentrates work on the builders and job
splits whose skills and run counts reduce input-material requirements
(most profit per build, everything in-corp); **balanced** farms chain
portions out to friends at below-market rates — the same wall-time
win as purchasing at lower cost; **throughput** purchases whatever
shortens wall time and fills every available slot to produce as many
final targets as possible in the shortest time.

The system closes the loop on the roster itself. Capability analysis
matches the corp's synced skills and owned blueprints against the
buildable catalog — recommending end products the corporation is
positioned to produce, and identifying per-target gaps (missing
skills, missing blueprints). Those gaps have three responses, which
is where the roadmap forks (equal-weight alternatives, owner's call
at pickup): **train** (per-character skill plans toward a target's
maximum efficiency), **farm out** (bid chain portions to friends as
paid contracts), or **pick a better target**.

---

## Status (updated 2026-12-08)

| Milestone | State |
|---|---|
| M1 — main character & corporation pool | ✅ **Complete** (PRs #12–#14) |
| M2 — SDE foundation & blueprint catalog | ✅ **Complete** (PRs #15–#17 + #85, 2026-11-22/23) |
| Mockup program | ✅ **Complete — 13 of 13** (2026-11-22): ten chain sets (Typhoon → Ragnarok) + the refinement pass + three surfaces (structures M3, markets M15, capability M12); the 2026-11-22 conventions (facilities/markets selection, market panels, wave paging, Ƶ, static scaffolding, variable-content marking) cover every page |
| M3 — structure manager | ✅ **Complete** (PR #86) — registry, multipliers pinned from live dogma, Build Planner nav (2026-11-23) |
| M4 — planner: single-BP calc | ✅ **Complete** (PR #88) — depth-1 planner + build plan, M15 sync slice soaking |
| M5 — chain resolution | ✅ **Complete** (2026-11-24) — recursive resolver + phase view, ten-anchor diff proof + census parity |
| M6 — build plans | ✅ **Complete** (PRs #90–#105, 2026-11-24/25) — all nine slices: schema, material sources, export + Plans list/detail, job correlation, refresh tick + active surface, Purchase⇄Build markings + multibuy, LP acquisition node + roster eligibility; plus the owner-directed Plans-list bulk management, ISK-tile/phase polish, and (riding behind, #106) the roster per-corporation panel refactor |
| M8 — invention & T2/T3 chains | ✅ **Complete — 2026-12-01, three PRs** (#124 the pins + EV math + mirror reads; #125 the resolver overlays; #126 the calculated-plan surfaces + the review round) — the pickup decisions pinned (base ME/TE 2/4, sibling by-products mutually exclusive, decryptor fixed per plan); both validation anchors hold (a live T2 ship plan — the Sabre, rendered and exported on the dev deployment — and the T3 relic chain in the golden tests). The mid-flight retry loop (batch re-arm counted from synced jobs) **landed 2026-12-05 as M9's lifecycle slice 2 (PR #154)**. Remaining open data-table entries: the T3 grade-set ME/TE and skills-modify-probability |
| M10 — market analysis | ✅ **Complete — 2026-12-02/05, PRs #128–#129 + M9's tail** (#128 the order-book/history reads and the pure verdict engine; #129 the Market panel on both plan surfaces — the calculated page and the rendered plan, the latter via the market + invention export pins, with the Apply-buy-verdicts / Reset-to-Build bulk actions). The active-plan lifecycle variant deferred as M9-adjacent **landed 2026-12-04/05 with M9's tail** (PR #150: input cost tracking only cleared purchases, sell re-checks at wave boundaries, the settled-verdicts ledger; plus the 2026-12-04 profit-semantics correction — the estimate counts the TOTAL bill). The material-cost-override open item (buy orders, the Jita split, corp purchase rates) resolved 2026-12-02 as M12's slice 0: the Market panel's cost-basis control, landed with M12. Explicit per-type rates stay a deferred polish |
| M11+ | M12 **complete — 2026-12-03, six slices, PRs #131–#138** (slice 5 — the Est. margin ranking with the market + cost-basis pickers — merged as PR #138, closing the milestone; the settle decisions and golden values recorded in the M12 section). M9 **complete — 2026-12-05** (picked up 2026-12-03 after M12's completion; **9a complete 2026-12-04** — all three slices; **9b complete 2026-12-04** — PRs #143–#144 plus the #145/#146 retunes; **9c complete 2026-12-04** — PR #148 the scheduler core + the Reactions-skill correction, PR #149 the wave surfaces + the cleanup rounds; **the lifecycle variant complete 2026-12-04/05** — slice 1 the boundary events, notifications, sell re-checks, the settled-verdicts ledger landed as PR #150, slice 2 the invention retry-loop batch re-arm landed 2026-12-05 as PR #154; **9e the three-position slider landed 2026-12-05 as PR #157**, closing the milestone — see the 9e record and the deferred-items ledger). M13 **complete — 2026-12-06, PRs #163–#169** (the skill-queue sync family + the /training skill planner — queue-aware per-character plans, the efficiency ranking with the validation of record at both anchors, the Flat/Distributed model, the prerequisite train order with baseline training times, three review rounds; the completion record and deferred-items ledger live in the M13 section). M16 **complete — 2026-12-07, PRs #172–#182** (the wallet journal & realized cost accounting — corp wallet sync + browser, the derived job association with the opt-in per-division reconciliation and baseline dismissal, the flow chart, the curated tags + the realized ledger on the plan detail, the corp-LP curated balance + distribution, the notifications' webhook outbound; the completion record and deferred-validation note live in the M16 section). M11 free-floating; **the next fork is the owner's: M14 (capsuleer bidding — still blocked on the multi-user platform track) vs M11 (the chain DAG)** |
| M15 — world-state syncs | ✅ **Complete — 2026-12-01, all families landed** — the framework slice + the two light families (cost indices, market prices) soaking hourly since 2026-11-23 (landed with M4, PR #88); **the observability telemetry slice landed 2026-11-25 (PR #110** — rate-limit observations + sync-run history persisted, the central Admin > Observability page, first real headroom read recorded in the M15 status note**)**; **sync_hubs + the market manager landed 2026-11-30 (PR #112)** — the five trade hubs seeded (The Forge enabled alone), custom region hubs + player-structure markets with CRUD, the "Market" nav group; **observability is admin-level (owner direction 2026-11-30, from review)**: the Markets page carries no observability panels and its user-facing wording states what is enabled/disabled, never why (the staged-rollout/headroom vocabulary stays internal) — Admin > Observability carried each family as a pending row until it landed and holds a **Market hubs** panel listing every registered hub with its enabled/scope state (the sync-side view; per-hub sync columns joined as the hub-riding families landed; owner direction: durable panels, not milestone-framed ones — the expansion-candidates framing was dropped); **the public-contracts family landed 2026-12-01** — the per-region listing sync over the enabled hub set with items-once contents, absence-based pruning, and the M6-deferred contract-match fallbacks riding along (the Tier-1 peek, the plan-time availability windows, the acquire-via pins for the relic/salvage families); live-verified endpoint facts recorded in the M15 section; **the orders & history family landed 2026-12-01** — the streamed snapshot-replace order book and the append-only batched history with per-family cadence (orders 6h to start, tuned against the panel), live-verified facts recorded in the M15 section; **the player-structure markets family landed 2026-12-01** — the band's one character-scoped source, per-structure owner rows with scope-holder rotation and 403/404 parking, orders into market_orders with region NULL; **the LP store offers family landed 2026-12-01** — the fuzzwork lpstore CSVs snapshot-replaced weekly into lp_offers / lp_offer_requirements with the plans-side consumption swapped off M6's curated LP_OFFERS pin (a store change is no longer a code edit; completion-plan item 4 closed) — the band's six families all soak on the dev deployment, The Forge alone enabled per the staged rollout |
| Plan-display revisit | ✅ **Complete — 2026-12-08, PRs #228–#233** (the #216-soak follow-up + issue #225: hangar division names synced, the location-path resolver, the Blueprints-tab full roster with live status, per-division source selection with default-measure-nothing, source chips + stacked stock lines, and the wave/invention setup sheets — the decisions of record live in the plan-display revisit section) |
| M17 — realized P&L analytics & the plan record lifecycle | ✅ **Complete — 2026-12-16** (the lifecycle — manual Mark complete, the archived retirement, the wallet glyph/dialog consistency fix — plus the full analytics program: the dashboard's shell, totals tiles, per-plan realized rows with drill-down and server-side sorting, the plan-attributed P&L over-time chart, the one-implementation journal rows, the corp-orders sync kind with the Market tab's listings & burn-down block (#365), the sell-rate → target-quantity suggestion on the planner entry (#190), per-item profitability with the owner-settled attribution rule (#363), and the dashboard's current-orders table + relist suggestion (#362's remainders — the markets-to-target suggestion stays the named remainder on the issue); PRs #364/#366–#373) |

**Pick up at**: **the queue reset (owner direction 2026-12-30): the
soak holds — open items with no further development requirements —
are closed** — the live-run arc closed with it: #299's plan-7
walkthrough is complete as the owner's validation of record
(findings already live as their own issues; anything further gets
its own), #411 closed per its completion record with the
pinned-decryptor hold satisfied, and #410 the context sweep closed
(the owner returns to it with another sweep if necessary).
Anything identified is addressed separately. #216 closed
2026-12-25 — the consumed term (PR #515) with the cancel-return
verify confirmed: consumed at job start, nothing returned. **The multi-plan arc opened 2026-12-24** (the session
after the Opportunities screen landed): #498 — the combined bill,
stacked demand across every active plan resolved by one sourced
walk and grouped into haul trips — stands up the plan-of-plans
overview page, with #198 rescoped the same day to land the
waves-and-phases Gantt into it; the owner's scope calls
(active-plans-only, one overview page, stack-and-flag) live on the
issues. **The arc's two halves are both landed (PR #535 the bill,
PR #536 the Gantt, 2026-12-26/27)**: the Pickups tab carries the
timeline at the top and the bill beneath — the per-character lane
cut (#198's original framing) and the campaign entity (#277)
remain the named follow-ons. **The fit plan arc opened 2026-12-30**
(the session after the queue reset): #277 reworked from its
one-plan-per-part campaign shape to **multi-plan storage + a fit
group + query-layer composition** — the EFT fit input decomposes
to one member plan per buildable item, and the fit page delivers
the merged bill (the #498 engine scoped to the group) and the
group scheduler's waves-for-the-sum; the owner's scope calls (one
fit × N, market-only flagged and excluded, skip-ship dropped
entirely, design-first) live on the issue, and the campaign entity
above is its backbone rather than a follow-on. **The design pass
landed 2026-12-31** (PR #576 — `planner-fit.html` + `fit-plan.html`
against the Typhoon reference set, the owner's two review calls —
the per-item skip checkbox and the acquisition set — applied same
day): the settled shapes are the decisions list's fit plan entry,
and slices 3–5 build against them (slice 4's composition notes live
on the issue). **The buildability-read arc landed 2026-12-25 (PR #512,
approved same-day)**: the Opportunities screen's blueprint slice
(`bp=owned|missing` URL-state chips, an active slice implying the
near-miss rows), the now-vs-ideal Plan chips (the BPC run shortfall
read at the Plan chip's own count — pool vs needed in the plan-time
runs-short vocabulary, the pool-covered count a chip beside the
pace, the achievable bound verified against the walk and degrading
to zero rather than over-promising), the skill-only near-misses'
Train chip into /training, and the invention source as a chain
requirement (the M12 definition of record source-refined — a T2
invention consumes source-BPC runs, so the source, ideally the BPO,
gates the in-pool path; a source held nowhere is a merged blueprint
gap on the source; the planner's Blueprints tier and the calculated
plan's Required blueprints state the source's status up front — and
the saved plan's Blueprints tab carries the same row, closing #513
2026-12-25: one shared `invention_source_views` implementation
behind all three surfaces, the roster's own live-status convention,
the selected source's resolved location path). **The buffer/Move-verdict arc is complete**
(2026-12-20/21, PRs #455/#462/#464/#465/#467/#469): the staging,
the never-count hints, the node-level verdict with its bulk sweep
and export exclusions, and the type-keyed half — the raw lines and
invention inputs, one move list the ledger bills as-if-purchased —
the records in the material-sources entry below. The 2026-12-21
polish batch: #202's roster filter (PR #470), #187's plan chip
(PR #471), and the UI pass #456/#457/#458 (PR #474). The longer fork
remains the owner's: **M14 (capsuleer bidding & contracts — still
blocked on the multi-user platform track) vs M11 (the chain DAG,
free-floating)** — the platform track (local accounts, admin menu)
is the only unblock for M14; M11 needs nothing. The M17 record: the
lifecycle (manual
complete, archived, the one-implementation journal rows) and the
analytics program landed across PRs #364/#366–#373 — the dashboard
(shell, tiles, sortable per-plan rows, the P&L chart, per-item
realized, current orders), #365's corp-orders sync kind and the
Market tab's listings & burn-down block, #190's sell-through
suggestion beside the planner's target stepper, and #363's per-item
attribution rule (transactions join → node tag → target fallback;
expenses never fall back). The one named remainder: #362's
markets-to-target suggestion. The M17 section holds the decisions
and validation of record. **The facility registry rebuild (#436)
landed 2026-12-20** — PRs #439/#440/#441, gate 4 approved
same-day; the registry now mirrors the fitting window (fitted rig
sets, service modules, tax dials) and the demand walk bills per
product family, the decisions of record in the planner-facilities
entry below. M13 is
complete — 2026-12-06, PRs #163–#169 (the
skill-queue sync family, the /training skill planner with
queue-aware per-character plans, the efficiency ranking, the
Flat/Distributed model, the prerequisite train order with baseline
training times, and three review rounds; the completion record and
deferred-items ledger live in the M13 section; the fork decisions
and both anchors' validation of record are recorded there too). M12 is
complete (2026-12-03, six slices, PRs #131–#138). M10's core is
complete (2026-12-02, PRs #128–#129 —
build-vs-buy verdicts and target profitability on both plan surfaces,
prices live reads at the selected or pinned market; the active-plan
lifecycle variant landed with M9's tail). The
M15 band soaks on the dev deployment with The Forge alone enabled —
hub expansion is the owner's toggle call against Admin >
Observability's headroom panel.

**Order of operations** (refined 2026-11-22, final pre-implementation
evaluation; **near-term order re-decided 2026-12-01** — see the re-order
note): the spine holds (M2 → M4 → M5 → M6 → M9) with three
refinements the completed design program makes possible:

- **M3 lands immediately after (or alongside) M2**: it is
  independent (user-state registry, no catalog dependency), fully
  designed through the revised schema, small, and carries the nav
  change — removing a dependency from M4's critical path.
- **M15 starts early and soaks deliberately**: kick off the
  framework slice + The Forge seed right after M3, so the sync band
  accumulates rate-limit history and freshness data *while M4/M5/M6
  are built* — cost indices, contract fallbacks, and prices arrive
  soaked, and the headroom gate has real expansion history. The
  remaining families land alongside their consumers per the
  recorded deferral.
- **M8 parallels M6/M9** (off M5); **M11 free-floating** after
  M5/M6; **M10 after M15's soak**; **M12 the fork point**; the
  M13/M14 choice stays with the product owner at pickup; **M16
  late**.
The 2026-11-22 TODO fold-in dissolved the planner-track TODO
sections into their owning milestones (M6 carries the triaged
five-item scope; the skill planner generalization moved to M13);
since 2026-12-07 the platform track and smaller items live as
domain-labeled GitHub issues, with TODO.md holding the shared
groundwork and the issue index.

**Near-term re-order (2026-12-01, owner decision from the milestone
evaluation session): M8 → M10 → M12, with M9 after M12 is underway** —
superseding the "M9 follows the band, with M8 paralleling" position
above. The recorded rationale:

- **M8 before M9**: the recorded design makes invention a parallel
  branch whose attempts *are* waves (the Panther batch is wave 1; the
  Trimark retry re-arm is a scheduled-with-cause wave), whose BPC pool
  sizing is `min(attempt budget, invention slot pool)`, and whose copy
  layer needs per-destination run earmarking — every one an M8 concept
  M9's wave composition, allocation input model, and copy planning must
  encode. Landing M9 first against T1-only chains means designing the
  scheduler without probabilistic nodes, then reworking it.
- **M12 does not gate on M9**: the graph's M12 edges are M8
  (full-chain matching), M10 (profitability ranking), and M6 (done) —
  capability + margin, not schedule. M9 is a fidelity amplifier for
  M12 and the substrate for the M13/M14 fork, not a gate.
- **M10 alongside/after M8**: pure query layer + one panel over the
  soaked M15 tables, zero open sync questions; its engine slices touch
  disjoint files from M8's late surface slices, so overlap is safe. Two
  M12-facing acceptance criteria recorded for M10 at pickup: the
  profitability function must be **per-target reusable** (M12 ranks the
  catalog by it), and catalog-scale lazy resolution is M12's own
  performance slice to own.
- **M9 lands sub-ordered after M12 starts**: 9a slot math (+ the
  asset_names rider) → 9b allocation → 9c waves → 9d copy & BPC
  planning → 9e the three-position slider and capsuleer views.

**The mockup program's output** (2026-11-19 → 2026-11-21): ten chain
reference documents (`reference/chains/`, Typhoon through Ragnarok)
serving as M5's acceptance suite; ten mockup sets (`design/`)
carrying the binding UI conventions; the whole-catalog census
(`reference/CENSUS.md` — phase depth bounded at 7, 51 producer-graph
cycles making M5's defensive cycle detection provably necessary); and
the faction-commodity investigation (TODO.md — LP store offer catalog,
loyalty scope registered and live-verified, corp-LP modeling). The
chain program deposited design decisions across M5/M6/M8/M9 (retry
semantics, copy sizing and destinations, merged-campaign arithmetic,
commodity-first targeting, the participants section, residue
accounting) — each recorded in MILESTONES' decisions and open
questions below, with the chain docs as their proof.

Live anchors for a fresh session: schlepzrage is the main (Director,
corp 98830898, all corp data synced); SDE release 2026-11-20 mirrored
(53,925+ types) and self-maintaining. All eight characters sync
blueprints, skills, jobs, and **loyalty points** (the
`esi-characters.read_loyalty.v1` scope registered 2026-11-21 and
re-authed roster-wide; the contracts read scopes are also registered).
The chain reference library reads end to end through the mirror
(Typhoon 998→644 through Ragnarok 23774→23773), so the catalog's
recipe joins have ten validated shapes to test against, not one.
Two things worth knowing before the catalog work: the skills table
carries **trained vs active** level separately (active includes
implants/boosters — M4's time math should pick deliberately), and
`UniverseResolver.resolve_location_ids` is the ready-made primitive
for naming any location id that arrives without a type (the M6 jobs
correlation and any future Location column want it).

### Dependency graph (milestone level)

Arrows read "is a dependency of" — the arrow's target needs the
source. The mockup gate (the 2026-11-19 convention) completed
2026-11-22 at 13 of 13 sets — ten chain sets plus the structures,
markets, and capability surfaces — and is dropped from the graph;
the implementation track below is cleared to run.

```mermaid
flowchart TD
    M1["M1 ✅ Corp pool<br/>main char, Director gate,<br/>owner-keyed syncs"]
    M2["M2 ✅ SDE + catalog<br/>verbatim mirror, admin self-update,<br/>char/corp syncs, catalog query layer"]
    M3["M3 ✅ Structure manager<br/>user-state facility registry:<br/>activity, type, rigs, security, tax"]
    M15["M15 ✅ World-state syncs<br/>all six families landed & soaking:<br/>contracts, orders & history,<br/>structure markets, LP offers"]
    M4["M4 ✅ Planner: single-BP calc<br/>materials, time, install cost,<br/>facility + skill multipliers"]
    M5["M5 ✅ Chain resolution<br/>recursive BOM explosion → phases,<br/>test-first against ten chain anchors"]
    M6["M6 ✅ Build plans<br/>export, correlation, refresh tick,<br/>active surface, markings + multibuy,<br/>bulk management, LP node + roster flag"]
    M8["M8 ✅ Invention T2/T3<br/>decryptor + grade + sibling dispatch,<br/>expected-value math, retry loops"]
    M9["M9 ✅ Job orchestration<br/>slots, skills, waves,<br/>work distribution, copy & BPC planning,<br/>the three-position slider"]
    M10["M10 ✅ Market analysis<br/>build-vs-buy verdicts,<br/>target profitability,<br/>the active-plan lifecycle variant"]
    M11["M11 DAG viz<br/>interactive node-graph view<br/>(presentation only, free-floating)"]
    M12["M12 ✅ Capability analysis<br/>what should we build:<br/>ranked recs + per-target gaps,<br/>BPO ladder, LP portfolio"]
    M13["M13 ✅ Skill gap + training<br/>skill-queue sync, the /training planner,<br/>efficiency ranking, distribution model,<br/>prerequisite train order"]
    M14["M14 Capsuleer bidding<br/>contract farming + bids,<br/>blocked on the multi-user platform track"]
    M16["M16 ✅ Wallet accounting<br/>corp journal sync, job-tagged costs,<br/>realized P&L, corp LP, webhooks"]

    M1 --> M2
    M2 -->|"catalog query layer"| M4
    M3 -->|"facility defaults"| M4
    M3 -->|"recorded placement"| M15
    M15 -->|"cost indices"| M4
    M15 -->|"prices, contracts"| M10
    M4 --> M5
    M5 --> M6
    M5 --> M8
    M6 --> M9
    M5 -->|"chain costs"| M10
    M10 -->|"profitability ranking"| M12
    M8 -->|"full-chain matching"| M12
    M6 -->|"plan data"| M12
    M12 -->|"fork — equal weight"| M13
    M12 -->|"fork — equal weight"| M14
    M10 --> M14
    M5 --> M11
    M6 --> M11
    M6 -->|"plan + job records"| M16
    M15 -->|"contract records"| M16
```

Notes on the graph:

- **The spine** (recorded critical path, 2026-11-19 review): M2
  catalog → M4 → M5 → M6 → M9. M8 branches off M5 (the invention
  resolver extends the chain resolver; it can land in parallel with
  M6/M9). M11 is presentation-only and sequenced freely after M5/M6.
  **Re-ordered 2026-12-01** (see the near-term re-order note above):
  M8 → M10 → M12 → M9 — M8's resolver output is an input M9's
  scheduler consumes (build M9 on the final chain shape, not a T1-only
  one), and M12's graph edges do not include M9.
- **M15's position** (recorded 2026-11-19): after M3, as one cohesive
  sync band; consumption is deferred to each consuming milestone and
  the pre-consumer gap is a deliberate soak test. Cost indices feed
  M4's install-cost math; market data feeds M10; contracts feed M6's
  fallbacks and M12's capability matching; LP store offers feed the
  faction acquisition layer (M6).
- **The fork** (M13/M14): deliberately unsequenced against each
  other — the product owner decides at pickup. **Decided and executed
  2026-12-06: M13 picked over M14 and complete** (PRs #163–#169);
  M14 remains, blocked on the multi-user platform track. M10 is a
  dependency of M14 only (bidding needs prices); M13 carried no M10
  dependency (skill analysis is price-free — borne out by the
  landed milestone). **M16 picked 2026-12-06 and complete
  2026-12-07** (PRs #172–#182) — the fork now narrows to M14
  (platform-blocked) vs M11 (free-floating).
- **M16** (added 2026-11-22): a late milestone near the end of the
  program, after the fork — wallet journal sync plus the
  job-association layer turning entries into realized costs and
  returns per plan. Depends on M6 (the plans and job records
  entries associate against) and M15 (contract records).
  **Complete — 2026-12-07** (see the M16 section's completion
  record).
- **M7** is absent — folded into M5 (2026-11-16).

---

## Architecture: three data layers

Every planner feature is a join across exactly these layers. Keeping the
split crisp is what lets T2/T3 and reactions arrive later as *data and
resolver extensions* instead of schema rewrites.

| Layer | Source | Nature | Examples |
|---|---|---|---|
| **Static (recipes)** | EVE SDE, imported | Write-once per EVE release | blueprint → materials, products, required skills, activity durations, invention probabilities |
| **Dynamic (world state)** | ESI (EVE Swagger Interface), ETag-cached sync | Refreshed in background | owned blueprints (ME (Material Efficiency)/TE (Time Efficiency)/runs), skills, industry jobs, assets, cost indices, market prices, public contracts, regional & player-structure orders/history, LP store offers (M15) |
| **User state** | This app | User-managed CRUD | main character, structures, build plans, job assignments |

Two consequences worth stating outright:

- **ESI cannot answer "what does this blueprint build from."** The
  production chain lives in the SDE (`industryBlueprints` as the
  registry, `industryActivityMaterials`, `industryActivityProducts`,
  `industryActivitySkills`). ESI supplies what the SDE can't: which
  blueprints you own, who you are (skills), what's installed (jobs),
  where things sit (assets), and what it costs (indices, later prices).
- **The schema models all industry activities from day one** —
  manufacturing, copying, invention, reactions, and T3 reverse
  engineering — via a generic activity dimension. V1 *resolves* the
  T1 manufacturing + reaction chain (reactions included per the
  revised v1-scope decision); invention/T2 and T3 land incrementally
  without migrations that retrofit activity types.

### Decisions already made

- **SDE source**: managed import command — CCP's SDE-over-HTTP API
  (sde.evetech.net, #294: the `/latest/` manifest pins the exact
  release with per-table sha256 versions; changed tables stream as
  JSON Lines through the adapter layer into the same mirror tables —
  unchanged tables skip download entirely). Re-run per release;
  nothing checked into git. Landed 2026-11-16 with the admin
  self-update; re-sourced 2026-12-15. The LP offers family followed
  the same day (#358: the store list from
  `npcCorporations.lpOfferTables`, the offers from ESI's public
  loyalty route) — the app's data is now first-party end to end.
- **V1 chain scope** (revised 2026-11-16): T1 manufacturing **and
  reactions** — even the Typhoon validation chain carries two reaction
  layers, so reactions resolve with the initial chain (M5) rather than
  as a later extension; invention/T2 and T3 follow. Schema supports
  all from the start.
- **Market pricing**: landed — M15's world-state syncs (2026-12-01)
  plus M10's build-vs-buy verdicts and target profitability
  (2026-12-02). The planner computes materials, time, and install cost
  from tax + system cost index; build-vs-buy and profitability read
  the market pipeline.
- **Visualization**: phase-grouped expandable views first (reusing the
  assets-page collapsible-row patterns); interactive node-graph DAG is
  its own follow-up milestone.
- **Reference implementation** (2026-11-17): proof-out scripts in
  `reference/` — chain expansion (M5), the time-balanced
  scheduling/timeline model with per-character skill multipliers
  (M4/M9), and BPO obtainment recommendations (M12) — regenerate
  `reference/chains/TYPHOON-CHAIN.md`'s golden values and are the executable spec the
  milestones graduate into the app. See `reference/README.md` for the
  formula reference and flagged assumptions.
- **Stage-state model** (2026-11-18, from the mockup iteration —
  `design/typhoon/` is the visual spec): five node states — Missing
  inputs, Ready to build, In progress, Ready to deliver, Stage complete
  ("In progress" fills the spec's gap between Ready to build and Ready
  to deliver) — carried by the state chip, with the gating reason (BPC
  copy progress, a waiting upstream phase) as secondary text + meter
  beside the chip. Phase summaries roll up from children (worst child
  wins); nodes marked Purchase drop out of the phase state and percent
  and count toward the acquisition side instead. Purchase ⇄ Build is
  node-level in the data model (purchase decisions are per-commodity)
  with a phase-level bulk toggle recovering stage-level ergonomics.
  Pre-calculation purchase intent is deliberately rejected
  (2026-11-18): the marking flow lives on the calculated plan — the
  same node-marking mechanism M14's farming reuses — so
  calculation-time inputs stay minimal.
  (M5/M6.)
- **Next-up assignment** (2026-11-18): each queued job is assigned to
  exactly one character — the spec's definite "the next job that should
  be executed in this slot" — and slot queues show the next job plus at
  most one "then", with a "+N more" count when the backlog runs deeper.
  (M9.)
- **Blueprint availability is plan-time** (2026-11-18): required-
  blueprint status (Missing / Owned) renders at build-plan time only;
  once a plan is active the blueprint set is considered immutable, so
  the active view omits the section. Purchasing removes the node's
  inputs from the raw-material math — the commodity itself is what
  gets acquired. **Missing-blueprint default (refined 2026-11-18,
  from the Charon chain)**: acquire BPCs off contract and backfill
  what the plan requires — owning a BPO for every component fails
  economy-of-scale (a fully-researched BPO costs isk; an unresearched
  one costs isk plus research time; BPCs cost far less but must be
  costed and availability-checked per plan, which needs contract /
  market data). Buying the commodity outright remains the alternative;
  BPC vs commodity vs BPO is an economy-of-scale call the isk math
  (M10) and the BPO-recommendation ladder (M12) inform. **Contract
  matching (2026-11-18)**: the availability check matches contracts
  whose contents are exactly the wanted item — a contract that merely
  includes the Charon BPC among other items is not a match, so the
  plan never prices unwanted bundled items. Whether same-type
  multiples (several identical BPCs in one contract) qualify is an
  implementation-time call. **Scan scope (2026-11-19, refined)**:
  contract searches default to the standard NPC trade-hub regions
  (The Forge, Domain, Heimatar, Metropolis, Sinq Laison) — where BPC
  contracts actually list. (The rollout is staged — The Forge first —
  per the market-data region policy.) Region stays display metadata on results,
  never a filter. ESI's public-contracts endpoint is per-region by
  construction and has **no item-level search** (the listing carries
  no contents), so candidates pre-filter on contract type
  `item_exchange` plus a tight volume band (a BPC contract is ~0.1
  m³) before the per-contract items call. **No price filtering** —
  below-market BPCs are finds, not noise. An all-region sweep
  remains possible but is not the default. **BPC selection
  bias (2026-11-18)**: when
  several contracts satisfy a missing blueprint, the
  profit-vs-throughput slider picks which — profit biases toward the
  highest ME (cost), throughput toward the highest TE (wall time),
  balanced toward the best combination (max on both ideally, else
  the highest average). Verified against live ESI: the public
  contract-items response carries `is_blueprint_copy`,
  `material_efficiency`, `time_efficiency`, and `runs` per BPC, so
  the bias needs no data source beyond the contracts sync.
  **Three acquisition paths, not two (2026-11-19, from the Panther
  chain)**: invented (T2 ship/module BPCs — the invention layer),
  contracted (BPCs off the public-contract market), and **NPC-seeded
  market originals** (T2 component BPOs have no producer in the SDE —
  they are cheap NPC-sold originals, so the contract-backfill default
  does not apply to them; the planner buys them on the market like
  any commodity). (M5/M6/M12; the sync itself is M15.)
- **World-state syncs land as one band** (2026-11-19; LP store
  offers added 2026-11-21): the remaining public-data sync
  families — cost indices, public contracts, global market prices,
  regional orders/history, **LP store offers** (the fuzzwork
  lpstore dataset: lpOffers + lpOfferRequirements CSVs / JSON API,
  31,952 offers across 181 store corporations, keyed by
  `corporation_id` — the join key the loyalty balances already
  carry; surfaced by the faction-commodity investigation) —
  implement together in M15
  as one cohesive set of functions and schema, rather than piecemeal
  across the milestones that consume them: one converged sync
  workflow, not the same pattern re-implemented per milestone. The
  framework decisions (a public-endpoint sync category with no scopes
  or role gates, per-family cadence and pruning, a shared rate-limit
  budget, one status view) are made deliberately once; schemas
  verbatim-mirror their payloads per the SDE lesson, so data lands
  statically and interpretation stays with the consuming query layer.
  Implementation does not imply consumption — each milestone reads
  the data when its surfaces need it, and the gap is a deliberate
  soak test: sync observability (status, rate limits, staleness) is
  pulled forward from the platform track to land with the band, and
  cadence/API-access tuning happens against real-world sync runs.
  Regional orders/history initially stayed with M10 (the parked
  region-choice question) and folded into the band the same day the
  market-data region policy resolved it — as the heaviest slice, with
  a staged rollout (The Forge alone first) so the soak test measures
  one region's headroom before coverage grows. Player-structure
  markets (the Amamake home structure's market module) ride along as
  the band's one character-scoped source, gated per the landed
  per-kind pattern. The landed character/corp syncs are not
  retrofitted onto the generalized framework. (M3/M10/M15.)
- **Market-data region policy** (2026-11-19): regional market data
  (orders, history, public contracts) syncs a user-managed hub set —
  the target default is the five NPC trade-hub regions (The Forge,
  Domain, Heimatar, Metropolis, Sinq Laison), one region-set concept
  across the world-state band, sharing its rate-limit budget. **The
  rollout is staged: the hub set starts with The Forge alone** —
  measure one region's rate-limit headroom before expanding
  coverage; a single region may already brush the limits. The set is
  **user-extensible in two directions**: additional public regions
  (custom region hubs, e.g. null-bloc markets), and
  **player-structure markets the roster can access** — the
  motivating case is the corp's own Amamake structure (5 Times Nearly
  Winners) with a market module. Structure markets sync through the
  character-scoped `/markets/structures/{structure_id}/` (a scoped
  sync kind riding the landed scope-gating pattern, not the public
  category); public contracts listed at that structure already arrive
  via the Metropolis region scan. Price lookups default to The Forge
  (Jita, the liquidity reference; M14's bid pricing already assumes
  it) with a plan-time selector among synced hubs — the corp builds
  and delivers in Amamake (Metropolis), so Jita-vs-local is a real
  per-plan choice. System-level hubs inside a synced region (Amamake
  itself) are a query-layer filter over that region's orders (the
  endpoint carries `system_id`), never extra sync scope. Full daily
  history is retained (append-only, one row per type per region per
  day); windowing is a query-layer concern, never a sync-shape
  decision. Region stays selection metadata on planner results, never
  a sync-scope change; an all-region sweep remains possible but is
  not the default. (M10/M15.)
- **Skill gate (2026-11-19)**: build planning checks each blueprint
  for usability as well as availability — at least one character in
  the pool holding the activity's required skills
  (`sde_activity_skills`: manufacture, react, invent). A blueprint
  with no skilled character forces its node to the purchase path
  (market or farming) regardless of BPC availability, and contract
  searches for it are skipped as unnecessary. The calculated plan
  marks these nodes distinctly — skill-gated, not blueprint-gated —
  so the acquisition story explains why purchase is forced.
  (M4/M5/M9; eligibility was already M9's assignment input — this
  makes it a plan-time gate. Live check 2026-11-19: the roster passes
  the Charon chain — Octavia holds Capital Ship Construction.)
  **Waves and job alignment respect the same eligibility (2026-11-19)**:
  a wave's install requests only go to characters holding the job's
  required skills, and single-holder skills serialize that work onto
  one character regardless of free slots — the wave view makes the
  bottleneck visible (e.g. every Capital-Ship-Construction job in a
  Charon plan lands on Octavia alone). **Plan calculations weight
  durations by assignee (2026-11-19)**: job alignment feeds the time
  model — each job's duration uses its assigned character's skill
  multiplier, so who runs what changes the chain-end estimate. The
  scheduler assigns eligibility-first, then optimizes: the
  throughput end puts jobs on the fastest eligible characters, the
  efficiency end runs the skill-weighted distribution; single-holder
  skills serialize both the jobs and the multiplier. The reference
  model's single-multiplier runs remain scenarios, not the app's
  behavior.
- **Planner requirement overview** (2026-11-19): pre-calculation shows
  the full per-unit chain in three collapsible tiers — blueprints
  (owned/missing status with a contract-backfill peek on missing),
  intermediates (grouped by phase, per-unit quantities), raw
  terminators (by category, with coverage standouts) — quantities
  tracking the target stepper live. Calculate schedules (phases,
  waves, allocation, copy plan); the chain itself resolves at
  selection. Direct-inputs-only was rejected: it is
  recipe-dependent-inconsistent (the Typhoon takes minerals directly,
  the Charon takes none). The tier list is open-ended — invention
  inputs join as their own tier when M8 chains arrive, kept simple at
  the overview level: the source-BPC → invented-BPC relationship
  (Typhoon BPC → Panther BPC) and nothing more. The rich invention
  math — decryptor selection, success rate per decryptor, decryptor
  inventory vs purchase — lands on the calculated plan (M8 pickup).
  (M4.)
- **Phase numbering** (2026-11-18): phases count up in build order —
  raw-material terminators at phase 0, a node's phase = 1 + max(its
  inputs' phases), target at the highest number — so phase and wave
  numbers both increase toward completion (waves are temporal install
  batches, phases are dependency layers; progress moves both counters
  the same direction). The mockups, the reference scripts, and
  `reference/chains/TYPHOON-CHAIN.md` all use the ascending
  convention (the reference renumber landed 2026-11-18 alongside the
  first new chain document). (M5.)
- **Copy-vs-direct presentation** (2026-11-18): the planner applies the
  copy-vs-direct rule (`reference/chains/TYPHOON-CHAIN.md`) in its
  wave composition but does not surface the calculation as dedicated
  UI — the wave job
  requests are the surface: an early wave requests the blueprint copies
  later phases need, and a later wave's job request simply uses the BPO
  directly where a copy was unnecessary. (M9.)
- **Purchase-vs-copy crossover** (2026-11-18, from the ×10 simulation):
  purchasing a node (or phase) wins on wall time whenever procurement
  lead time < the node's copy-queue overflow + build time. For the
  Typhoon chain the AIPS (Auto-Integrity Preservation Seal) copy
  queue ÷ reaction dead zone = 1.56 at
  every target count, so the copy pipeline is the constraint at any N
  — there is no scale at which copying catches up, and purchasing
  phase 4 collapses phases 1–3 out of the math entirely (their
  outputs lose their only consumers). The time side is closed-form;
  whether to pay is the slider's job (the isk side needs M10). The
  waves carry the outcome — no dedicated UI, per the copy-vs-direct
  presentation decision above.
  **The collapse reaches every derived surface (2026-12-16, the plan-2
  find)**: the acquisition table and the tree's greyed rows always
  followed `necessary_nodes`, but the scheduler still placed dead
  nodes' jobs (gating on inputs that would never exist — "the waves
  have me building carbon polymers"), the Market tab still priced
  their moot build-vs-buy verdicts, and the Blueprints tab still
  required their formulas. Now the one walk gates them all (owner
  direction 2026-12-16: "anything that doesn't need to be purchased
  because a later purchase will supersede it should be hidden"): dead
  nodes never schedule, never render a verdict row, never require a
  blueprint, and the tree renders them compact — name, quantity, and
  the why (the revival path rides the tooltip) — with no run/job
  data, meters, or chips; fully-dead phases drop their build/purchase
  split and bulk toggle. `necessary_nodes` lives in app/industry.py
  for the shared import (plans re-exports it), degrading to
  everything-necessary when the target carries no buildable demand
  edges — necessity can't be judged without a graph, and real work is
  never silently dropped.
- **Invention is a parallel branch, not a phase** (2026-11-19, from
  the Panther chain): the invented BPC gates only the final build
  node, so attempts install in wave 1 alongside the deepest-phase
  jobs (the wave-membership rule already allows this — waves mix
  phases and activities). Attempts batch across BPCs per the
  blueprint job-lock: wall time is one invention-duration window per
  batch with confidence by batch size (10 BPCs → 92% at the Panther's
  22%), trading datacores for wall time the same way copy-vs-direct
  trades material efficiency. A **fixed decryptor per plan** keeps
  material quantities deterministic while invention is in flight —
  deferring the choice would shift the bill ≈1% per ME point with the
  outcome (an argument for the fixed-choice side of the M8
  fixed-vs-EV question). The practical gate is datacore acquisition,
  not scheduling. Worked numbers: `reference/chains/PANTHER-CHAIN.md`'s
  parallel-invention-branch section. (M8/M9.)
- **Corp access and material distribution** (2026-11-19, from the
  Panther mockup work): jobs install from hangars the installer can
  access — corp-affiliation is a real eligibility dimension alongside
  skills and slots. Plan participation defaults to the corp's members;
  out-of-corp roster characters join only when explicitly included
  (a per-plan "request access" choice), and their jobs need a
  **distribution step** — an in-game contract or station trade moving
  the materials and blueprints to somewhere they can install from —
  which is itself a plan item with procurement lead, informed by M15's
  contract/market data. Live grounding: blitzrage, the roster's only
  invention-skill holder, is out-of-corp (1413715023 vs the main's
  98830898) — every invented-blueprint plan routes its critical jobs
  through an out-of-corp character. (M4/M9.)
- **Unresolvable paths force an acquisition fallback** (2026-11-19):
  extends the skill gate — when the participant pool cannot cover an
  activity (e.g. no inventor for the target blueprint's invention),
  that acquisition path is unresolvable in-plan and falls back to
  contract/market purchase, surfaced **distinctly from
  blueprint-missing** (the gating reason reads "no eligible
  character," not "no blueprint") with remediation actions: include
  the out-of-corp skill holder (adding the distribution step) or
  purchase instead. (M4/M5.)
- **Slider is three positions, not a continuous bias** (2026-11-18):
  **profit** (left — build in-corp at maximum efficiency), **balanced**
  (middle — farming: farm chain portions to friends at below-market
  rates; the same wall-time win as purchasing at lower cost), and
  **throughput** (right — purchase whatever shortens wall time). Three
  discrete plan postures; supersedes the two-ended continuous-slider
  wording in the end goal and M9. (M9/M14.)
- **The planner renders computed states, never editorial prose**
  (2026-11-19, from the mockup-framing review): every piece of
  narrative content in a mockup decomposes into exactly one of three
  buckets — (a) **computed rules** over data the system holds (chain
  resolution, stock/skill/ownership joins, expected-value arithmetic,
  eligibility and distribution rules — the `reference/` scripts are
  the proof these are mechanical), (b) **scheduled syncs** (wave
  decomposition from M9, prices from M10/M15 — mockup values for
  these are flagged illustrative), or (c) **curated pin tables** with
  verification paths (acquisition-path classification such as
  NPC-seeded vs drop-sourced, decryptor modifiers, T3 ME/TE — never
  inferred, checked against M15's market/contract data where
  possible). Editorial voice and cross-chain superlatives are
  wireframe-only scaffolding (`.anno` boxes) and never ship: the app
  presents the numbers and states consistently and the human draws
  the conclusion. Consequence for process: every mockup section names
  its bucket, so "is this feature actually buildable?" is checkable
  at design time — a section with no bucket is a design bug.
  **Extension — no scenario-composed sentences, on any surface**
  (2026-11-22, from the M15 sync-panel review, extending this
  decision beyond the planner): UI text is **static scaffolding with
  computed values in slots** — fixed labels, state badges
  (blocked / ready / pending / scope-needed / estimate-stale),
  structured fields, table rows. A sentence whose *structure* would
  change per scenario (which candidate gets named, which remediation
  lever exists, whether a gate is blocked) is infeasible to build
  into general application code and must decompose into badge +
  fields + static help text, with remediations as links/actions
  rather than narrated. Fixed-template sentences with value slots
  ("input {X} + install {Y} against sell {Z}") are fine — the
  template is static, only the slot values are computed. The
  2026-11-22 design sweep applied this across the mockups (the
  markets headroom card became candidate rows; active market
  readouts and settled ledger lines became fixed-slot fields).
- **The planner targets commodities, not blueprints** (2026-11-20,
  from the planner-entry review): search and target selection are the
  **built commodity + unit count** — the defining request is "10
  Trimark IIs" or "500,000 Rage missiles", never "run blueprint X N
  times". The producer blueprint is a **derived input** the planner
  identifies alongside materials and skills: run math
  (⌈units ÷ products-per-run⌉) is computed, never asked, which removes
  the run-count/unit-count ambiguity the blueprint-first framing
  carried. Edge cases to design at M4: commodities with no producing
  blueprint (raw materials, NPC goods) answer "market only" — a
  feature, since buy-vs-build starts from the commodity; the rare
  multi-producer commodity needs a disambiguation picker; "Match From
  Inventory" filters to products buildable from owned blueprints.
  Applied across every set's planner pages (the binding convention's
  zero-re-orientation rule); build-plan pages were already
  commodity-framed in their headers.
- **The planner selects its participant pool at plan time**
  (2026-11-20, from the planner-entry review): pool selection is a
  planner input, not a post-calculation switch — a **Plan
  participants** section on the planner set before Calculate,
  because eligibility depends on it: skill gates, wave allocation,
  and the stock meters all resolve against the pool. The
  **corporation follows the main character** (set on the Roster —
  changing the corp target means changing the main; no planner-side
  selector) and scopes the shared material pool plus the member
  set; **corp members default to all included** with per-member
  toggles (exclusion is the exception, not the default), while
  characters in **other corporations** are included per plan with
  the distribution step as their inclusion cost. The build-plan
  header's pool picker remains as the what-if re-run control.
  Consequences: pool-relative eligibility claims surface on the
  planner itself (the Rage chain's "every gate held" is true only
  with blitzrage — The Dark Tribe — included; a corp-only pool
  breaks it exactly as the Panther's scoped scenario showed, and
  the Trimark's build gate sits entirely outside the corp, held
  only by chlorokitties / Dark Tribe characters); the
  panther-scoped page's participants markup was promoted to the
  standard flow as the section's shape. The roster spans three
  corporations (blitz and blitz holdings · chlorokitties · The Dark
  Tribe) — the grouping renders per-corporation. Open item
  (TODO.md): per-character **assignment eligibility** — today all
  rostered characters are in scope (the owner's own accounts); a
  Roster-side flag will gate which other-corporation characters are
  valid for inclusion at all, with the corp/other-corp segregation
  staying regardless (distribution procedures differ).
- **The planner selects its facilities at plan time**
  (2026-11-22, from the Typhoon reference set): a **Plan facilities**
  section sits beside Plan participants, before Calculate — one
  selector per activity (manufacturing / copying / invention /
  reactions), each listing the structures registered for that
  activity and arriving pre-selected on the registry default.
  Overrides are plan-scoped (never written back); the build plan can
  still override per job. Everything multiplies against these:
  material requirements (ME rig), job durations (TE rig + hull),
  install cost (system cost index × facility tax — index syncs at
  M15). **Copying is its own selector** defaulting to the invention
  facility's default — copy jobs may run in a separate location with
  BPCs transported to the build site, so copying and invention can
  diverge per plan. Landed on the Typhoon reference set; fans out to
  the other sets with each chain's real facility usage.
  **Rigs bill per product family (#436, 2026-12-19)**: the registry
  records the structure's FITTED RIG SET (≤ 3 slots, 400 calibration,
  size-matched; one rig item carries both ME and TE bases; every rig
  fact — family, tier, effect bases, calibration, and the per-rig
  security modifiers, the Thukker faction's ×0.1/×1.9/×0.1 included —
  decodes from the SDE at read time), and the demand walk classifies
  each node (ship / drone / the two component families; reactions by
  their formula's reactor class) and applies only the fitted rig
  covering it. A family no fitted rig covers — or a node that
  classifies to nothing — bills undiscounted: the bill errs high,
  never short (the live run's Hammerhead lesson: a Sotiyo can never
  cover drones, no XL drone rig exists). The single-tier me_rig/te_rig
  model is gone (migration 0054); exported plans keep their pinned
  snapshot behavior verbatim, and new exports freeze the decoded rig
  set so an SDE re-balance never moves an old plan. The registry page
  is a statically-shaped panel grid (the fitting-window read — fixed
  tracks, fixed section heights, count-padded blocks; the 2026-12-19
  review round) with a pop-over editor — the whole structure in one
  save. **Recorded boundary — RESOLVED for copying (#450,
  2026-12-20)**: the lab-family copy TE now BILLS. The six synced
  invention jobs at the fitted Sotiyo are the live proof — every
  one reads exactly `a8 × attempts × hull × skill × 0.62` (the
  rig's decoded −38% at lowsec), and the copy model's old 0.465
  constant decomposes as `0.75 × 0.62`: the rig was ABSORBED into
  the measurement, never absent, so the rig-free copy base is
  0.75. The same decode retired the mpl-keyed copy factor
  entirely — the copy model is licensed-runs-keyed (`copy_time =
  a5 × 0.75 × licensed × BPCs × hull × skill × (1 − lab_rig_te)`,
  linear in total copy runs), the old table reading exactly the
  measurement jobs' licensed settings (0.595 × 0.465 × {2, 10,
  25}) and staying on as the historical record. **The invention
  windows landed with it (#442, same day)**: both surfaces — the
  calculated page's Invention plan Window column and the detail's
  invention-loop label — display `a8 × hull × skill × rig` per
  attempt (the facility resolved invention pin → copying fallback →
  manufacturing, mirroring the setup sheet's name chain; the pool's
  best invention multiplier, the copy readout's own convention),
  never raw SDE a8 (~2.7× reality at the live fit).
  The ship family covers category Ship
  flat; the size/tech split boundaries (and capital ships, equipment,
  ammunition, structures) verify live before they bill.
  **The reprocessing rig folds into the fitted set** (the 2026-12-19
  review round, migration 0055): it is a real slot item in-game — the
  Monitor sets and the M-Set grading processors carry calibration and
  their own security modifiers (×1.0/×1.06/×1.12; dogma 717 the
  +1%/+3% additive over the 50% base) — so the picker offers it under
  its own group, the Ore tab derives its tier from the fitted item
  (`RefineryRow.refinery_rig`, same field, now derived), and the
  curated `structures.refinery_rig` column is gone.
  **The service slots join the registry** (the owner's fitting-window
  read, 2026-12-19/20, migrations 0056/0057): `structure_services`
  stores the fitted service modules — the full catalog (engineering,
  processing, moon-drill, citadel, FLEX), hull-filtered to the
  fitting window's own set. The three reactor services gate which
  reaction classes can install at a refinery, and the Reprocessing
  Facility service carries the 50% base itself (dogma 717 = 0.5 on
  the module). A refinery hull without the reprocessing service is
  not a reprocessing facility (it drops from the Ore surfaces), and
  the coverage strip reads an unserviced class "no service" —
  distinct from "no rig". **The tax dials** (migration 0057): the
  game sets some taxes per family or per lab activity —
  `structure_taxes` keys them (Manufacturing Capitals, the three
  reaction classes, ME/TE research — record-only) with the
  registration rates as the standard dials and the walk resolving a
  node's tax as dial ?? registration rate; the Sotiyo's reported
  values confirmed the mapping (its registrations already read
  0.75/1/1). **The Corporation Offices rate** stores beside them —
  record-only, for future monthly-expense tracking. The real Police
  Refinery fit the owner reported — Reactor Efficiency II +
  Reprocessing Monitor II, both T2 — replaced the stale curated t1
  (the #434 lesson recurring: the Ore tab's rig tier reads t2/+3%
  now, and the Tatara's reaction discounts are T2: −2.4% ME / −24%
  TE in lowsec). **The walk-side feasibility gate landed 2026-12-20
  (#443)**: an unserviced reaction class at the plan's reactions
  facility gates its nodes the way the skill gate does — a distinct
  `service-gated` state naming the class ("no composite reactor
  service at the pinned facility"), remediation by changing the
  facility or purchasing the output, never a dead node (the
  necessity walk keeps it alive), never dealt or waved (the deal
  drops it, so no assignment rows exist), and the refresh re-reading
  the pinned structure's CURRENT services so a later-fitted module
  un-gates without a re-plan — the skill gate's fresh-read rule.
  Unclassifiable formulas never gate (the walk judges only what it
  can classify); the capitals tax dial covers capital SHIPS only
  (shipyard jobs — capital components build at the standard rate), a
  live-verified boundary; the defense slots (high/medium/low) are
  deliberately out — nothing the planner multiplies.
  **The post-merge review rounds (2026-12-20, PRs #445/#446)**: the
  Reprocessing Facility service fits engineering complexes too (the
  Eram - Forge Raitaru find — the 50% base rides the service module
  on any Upwell hull; only the hull YIELD bonus is refinery
  territory, and ECs read none; refining registers on ECs
  service-gated); the lab family completed (the Raitaru scan — the
  copy Accelerators/Optimizations cover copy time and join #442's
  boundary, the research accelerators and cost variants are
  record-only: the planner models activities 1/5/8/11, research
  never); and the panel grid gained a filter bar (system / type /
  activity, the assets-page #399 pattern — census-counted options,
  URL + session state). The rig labels read the full game names
  minus "Standup", and the picker offers every decodable rig
  exactly once (a family→group mapping bug had silently dropped the
  split families — the owner's Azbel scan caught the Capital Ship
  rig absent).
- **The planner selects a sell-side market** (2026-11-22): a
  market-location selector (trade hubs + player markets) on the
  planner sets the estimated sell price and the profit readout on
  the build plan; buy-side build-vs-buy verdicts read the same
  market's prices. The build plan gains a **Market panel** rolling
  up the Purchase ⇄ Build chips into per-commodity verdicts with
  plan totals and estimated profit — this **revises the 2026-11-21
  at-milestone evaluation**: the panel's *shape* is now mocked on
  the chain sets (illustrative figures), while the verdict
  arithmetic still lands at M10 against M15's real synced prices.
  On active plans the readout runs: input cost tracks only cleared
  purchases, sell price re-checks at wave boundaries, and negative
  profits render symmetrically (pink). **Verdicts are recommendations;
  the Purchase ⇄ Build chips are authoritative** — a verdict never
  flips a chip (the owner can build through a Buy recommendation when
  the margin is inside logistics-preference range). **The verdict
  table lists open decisions only** (2026-11-22): a build-verdict row
  retires when its jobs install, a buy-verdict row when its purchase
  clears; settled rows roll into a realized ledger (actuals vs
  estimate, feeding the running profit). Plan activation (first job
  install, Draft → Active) changes where numbers come from —
  estimates gain actuals — never what's listed; the per-commodity
  commitment clock governs listing. **Value format**: totals read
  `<total> Ƶ (<per-item> Ƶ)` — total first, per-item in parens —
  and **Ƶ (U+01B5) replaces "isk"** as the currency symbol
  throughout the mockups and the app.
- **The market manager is a registry, sibling to the structures
  registry** (2026-11-22): the M15 sync-panel surface manages the
  market list — the five trade hubs included by default and each
  **disableable**, custom and player-structure markets addable with
  full edit/delete. The planner's sell-side selector reads the
  manager's enabled set, the same way the facilities section reads
  the Structures registry. Division of record: **industry
  facilities in the structure manager, markets in the market
  manager** — a Keepstar market hub (the corp's "5 times nearly AT
  winners") never registers as an industry facility.
- **Supercapital assembly is security-gated, and the registry
  validates it** (2026-11-22): confirmed that no Amamake (lowsec)
  facility can hold the capability; the working assumption —
  **supercapital production requires a player-owned structure in
  nullsec** — is a pin needing confirmation from CCP structure docs
  at implementation. The structure manager **validates the flag
  against system security** rather than trusting it (a supercap
  flag on a highsec/lowsec system fails validation); no registered
  structure holds it today, so Hel/Ragnarok plans surface it as an
  acquisition gap on the final hull job. (M3; surfaced by
  HEL-CHAIN / RAGNAROK-CHAIN.)
- **Nav structure: Industry today, a Market parent later**
  (2026-11-23, owner direction): the planner-track nav group is
  **Industry** (Structures · Planner · Plans at M6 — fanned out to
  the mockup sidebars the same day). When the market surfaces
  arrive, they get **their own "Market" parent header** (the M15
  sync panel / market manager, M10's analysis surfaces) rather than
  nesting under Industry — the markets mockup already carries a
  flat Markets link as its placeholder.
- **The fit plan: one EFT fit, N member plans, one merged view**
  (#277's design pass, approved 2026-12-31): the fit-import is a
  **mode on the planner entry** — the paste box replaces the search
  box, the decomposition review replaces the single target card, and
  the plan inputs (participants, facilities, market) stay the same
  form applied group-wide; per-member staging-home claims are
  deliberately not offered at entry (members are drafts; claims live
  on each member's detail page, the cross-plan exclusivity guard
  unchanged). The decomposition review: one row per distinct item,
  columns **Build** (checkbox — the per-item skip control, the
  hull's hoisted beside the fit name) / Target / Producer
  (commodity-first sub-line) / Per fit / **Count** (editable
  steppers pre-filled at per-fit × N) / classification chip;
  market-only rows group beneath with **Market** / **LP store**
  chips — never buildable, never planned. **Skip semantics**
  (unchecked): untracked from an inputs perspective (no member plan,
  no chain, no build-bill lines) but still counted in the fit's
  completion set — the item joins the fit page's **acquisition
  set** with its count, acquire-via chip, and cheapest covering
  market (the same hub walk the build bill uses; LP lines carry
  their synced offer economics with the market alt beside them).
  Market lines ride the haul trips by hub; LP lines redeem at the
  offer stations, never a market haul. Skips reverse at re-run (the
  pinned decomposition keeps the choice; the group re-run fans out
  the changed membership) — no inline un-skip in V1. **The fit page
  owns the merged view** — the group wave bar (one wave system for
  the sum), the member rollup (each member's slice of the merged
  waves), the stacked bill (one need per type, the per-member split
  beside the total, the shared-source overlap flag), haul trips, and
  the acquisition set; member detail pages keep their own surfaces
  unchanged — no forked per-member read of the merged schedule.
  **The plans list renders the group row**: members nested under
  their fit with the rollup and the group bulk actions (Approve /
  Activate / Complete all — #538's machinery scoped to the
  membership); plain plans interleave; per-plan row actions survive.
  The fit page's economics are deliberately omitted (per-member
  Market panels keep theirs; the fit page stays operational: bill,
  trips, waves, rollup). Reference set:
  `design/typhoon/planner-fit.html` + `fit-plan.html`, the
  [NVY] Arty Thrasher standing case. (#277, slices 3–5.)

---

## M1 — Main character & corporation pool — ✅ COMPLETE (PRs #12–#14, 2026-11-15/16)

*Landed as planned, plus more: the corp blueprints and industry jobs
syncs originally sketched for M2 landed here (PR #14), and the
structures scope arrived early (see below).*

**Landed as**

- `Character.is_main` (migration 0006), roster "Set as main" (icon
  button) + Main badge; `is_authenticated` remains the only access gate.
- Role gating (`app/esi/roles.py`): Director/CEO check via
  `/characters/{id}/roles/`, scope-gated, every failure renders an
  explanatory state on `/corp` (the overview); sub-pages redirect there
  until the gate passes.
- `sync_corporation` (`app/esi/assets.py`): ONE role gate, then three
  kinds — assets, blueprints, jobs — each with its own scope check and
  recorded outcome (`asset_syncs` for assets, `data_syncs` for the rest;
  the per-kind sync-status pattern future kinds reuse). Runs in the
  background tick and the pages' Sync now.
- `/corp/assets` browser (owner-parameterized view layer, region/type
  filters, no owner column); `/corp/blueprints` (bp/bpc icons,
  Original/Copy badges, ME/TE; ESI `quantity` is a sentinel −2/−1/1 and
  never renders; locations resolve via the **asset-snapshot hop** —
  blueprints report their location as the office ITEM id); `/corp/jobs`
  (active by default, `?all=1` history; installer names via tracked
  characters). Wallets remains a stub (deliberate — M16 picks it up,
  2026-11-22).
- **Office shape learned from live data** (diverged from the original
  `location_flag = "Office"` sketch): offices are type-27 "Office"
  markers (flag `OfficeFolder`/`Office`) whose contents share an
  item-typed container id that is never an asset row. Markers are hidden
  from corp tables/counts; office contents render inside a nested
  "Office" expander; marker-only offices stay listed; the Offices box is
  a static header + note.
- `esi-universe.read_structures.v1` registered + resolver scope-gating:
  only scope-holding characters are tried for structures (a scopeless
  401 never parks and would burn error budget), 404s park like 403s,
  office containers resolve as structures. Live: all four offices
  resolved to their Amamake/Lirerim structures.

**Validation**: passed live — Director main confirmed, 175 corp assets,
129 blueprints, 229 jobs (2 active), offices resolved.

---

**Scope**

- `Character.is_main` flag; "Set as main" action on roster cards, "Main"
  badge. Switching mains switches the targeted corp; old corp data stays
  in the DB, untargeted.
- Corp resolution from the main's `corporation_id` (already persisted).
- ~~Portal prerequisite~~ **Done (2026-11-15)**:
  `esi-characters.read_corporation_roles.v1` is registered on the
  developer portal. Without it, `/characters/{id}/roles/` is a
  guaranteed 403. Remaining follow-through at implementation: the scope
  is in the app's requested set (`.env.example`), and existing
  characters must re-authorize once to actually hold it.
- Role gating: main must hold Director or CEO; otherwise an explanatory
  state (same philosophy as restricted-structure parking — no burning
  the ESI error budget on known 403s).
- Corporation syncs, reusing the owner-agnostic layer unchanged: corp
  assets, corp blueprints, corp industry jobs.
- **Office derivation**: rented offices appear in corp assets as items
  with `location_flag = "Office"`; surface them as the corporate
  inventory locations (the shared pool that corporate build plans draw
  from).

**Schema sketch**

- `characters.is_main` (boolean; single-user app today, one flag
  suffices).
- Synced corp data needs no new tables — `assets`, `asset_syncs` are
  already owner-keyed. New synced tables introduced here (see M2 note on
  the sync family): `blueprints`, `industry_jobs`, keyed
  `owner_type`/`owner_id` like `assets`.

**Validation**: set a Director character as main; corp assets render
under the Corporation section; office stations list; a non-Director main
shows the explanatory role state instead of error spam.

---

## M2 — SDE foundation & blueprint catalog — ✅ COMPLETE (PR #85, 2026-11-22/23)

*The foundation half landed **differently** than sketched (PRs #15–#16),
the character-side syncs followed (PR #17), and the catalog query layer
closed it out (2026-11-22) — read the "landed as" notes; they supersede
the original scope where they conflict.*

**Landed as (PRs #15–#16, 2026-11-16)**

- **The `sde_*` namespace is a verbatim mirror, not app-schema tables.**
  No alembic migration, no ORM models: `app/sde.py` owns the namespace
  wholesale (`DROP` + `CREATE TABLE AS SELECT` per table in one
  transaction), so a dump schema change can never break the import.
  Same columns, same rows, duplicates included. **Interpreting the data
  (blueprint→product joins, skill dedup, activity labels) belongs to the
  consuming query layer, never the import** — an explicit product-owner
  correction from review.
- The YAML-era dump has **no `invBlueprintTypes`**: the registry is
  `industryBlueprints` (typeID, maxProductionLimit); the blueprint→
  product mapping comes from the activity-1 products join at query time.
  Mirrored tables: invTypes, invGroups, invCategories,
  industryBlueprints, ramActivities, industryActivity(+Materials/
  Products/Skills/Probabilities) — 53,925 types, 5,135 blueprints at
  release 2026-11-13.
- Source: fuzzwork's stable-URL gzipped dump
  (`latest-sqlite.db.gz`, ~141 MiB) + `.md5sum` sidecar. `python -m
  app.sde import` (md5 check first, `--file`, `info`).
- **Admin section** (Admin → SDE Data, `app/routes/admin.py`): status
  surface (last check/import/release/outcome/counts) plus Import now
  (forced full re-import, confirm dialog), Check now (cheap md5-only
  check), Pause automatic imports (persisted in `sde_meta.paused`,
  survives re-imports), Stop current import (cooperative cancel between
  download chunks). The background `sde_check_loop` polls hourly, checks
  at most once per 24h (persisted gate), **only maintains an existing
  mirror** — the initial import on a fresh deployment is the admin's
  call — and drop-and-reimports on a changed hash (no diffing).
- Validation passed: the Typhoon recipe reads end to end through the
  mirror (blueprint 998 → ship 644, three buildable components flagged
  for chain continuation, Industry 1, 5.0h base time).

**Landed as (PR #17, 2026-11-16) — the character-side data syncs**

- **Three new per-character kinds** ride the existing per-character
  pass: blueprints, skills, and industry jobs, each with its own scope
  gate and `data_syncs` record (`char-blueprints` / `char-skills` /
  `char-jobs`). A dead refresh token short-circuits the remaining kinds
  — each would only re-attempt the same dead refresh and record the
  same reauth.
- **Character industry jobs landed here**, not with M6 (where they were
  sketched): the plumbing is identical to the other character kinds and
  the owner-keyed `industry_jobs` table already existed, so M6's job
  correlation now has both sides. Character jobs include history, same
  as the corp kind.
- `skills` table (migration 0008): skill_id, trained level, active
  level (implants/boosters — what gameplay math sees), skillpoints.
  Total SP is derived (summed), matching ESI's `total_sp`.
- Skill and blueprint type names resolve at sync time through the
  existing universe resolver (write-once cache, best-effort) — the same
  pattern asset syncs use; pages stay DB-pure.
- **Pages under the Character nav**: `/blueprints`, `/skills`,
  `/jobs` — owner-parameterized versions of the corporation queries
  (`BlueprintRow`/`JobRow` gained `owner_name`; the corp functions are
  now thin single-owner wrappers). `?char=` filter (an unknown id means
  every character), a shared `POST /character/sync` Sync now, and the
  skills page's overview-cards → per-character-sheet split. ESI's
  quantity sentinels never render here either.
- **Generic untyped-location resolution**
  (`UniverseResolver.resolve_location_ids`), from a live-data discovery:
  ESI reports some structure-hangar contents with `location_type "item"`
  naming the structure itself — an id no snapshot can hop, so those
  locations read "Location #id" on every page. Location ids that arrive
  without a usable type (these danglers, blueprint locations) now
  classify by id range — stations below 10¹² answer on the public
  stations endpoint, structures/office containers above it on the scoped
  structures endpoint (the M1 office-container discovery holds there
  too) — and resolve or park like any other location. The asset sync
  resolves dangling item ids through it, and both blueprint kinds
  resolve locations their owner's snapshot can't hop (hop-able ids keep
  naming via their parent, so a parked placeholder can never mask a
  parent's real name). Validated live: five previously-unnamed
  structures resolved across the roster, two parked restricted (no
  docking access anywhere).

**Landed as (M2 catalog remainder, 2026-11-22/23)**

- **The catalog query layer lives in `app/industry.py`** (per AGENTS.md
  routing) as raw SQL over the verbatim mirror — still no ORM models
  for `sde_*`; every dump interpretation sits in one section:
  `search_catalog` (the planner's commodity-first autocomplete row:
  built product, derived producer blueprint, group, products/run, max
  production limit, pool-wide owned original/copy counts; prefix-first
  ordering; `owned_only` for the planner's Match From Inventory),
  `commodity_recipe` (producer, per-run materials flagged **buildable**
  — the M5 chain-continuation signal, deduped skills, activity
  duration, max production limit, owned overlay), and
  `owned_blueprints_for_type` (every copy across the whole pool with
  synced ME/TE/runs — M4's pre-fill source; owner names through the
  tracked characters + universe corporation cache, locations through
  the blueprints-page asset hop).
- **Catalog membership = census parity**: distinct products of
  activities 1 and 11, no published filter. **The catalog's size is
  dynamic** — whatever the current SDE release holds
  (`reference/CENSUS.md` pins per-release counts as evidence, never as
  spec); the planner search sub-line renders the live count at query
  time, never a constant.
- **Name merge rule (decided at consumption, as recorded)**: the SDE
  name is authoritative wherever the mirror holds the type;
  `universe_types` only names ids the dump lacks (orphan product rows,
  release lag). `universe_types` is write-once, so preferring it would
  pin names at first-sync time — live evidence: its one differing name
  carries a trailing space the SDE lacks. The ESI-synced-id pages
  (blueprints, jobs, skills) keep their universe-only resolution.
- **Producer choice prefers published blueprints** (first-by-rowid
  within preference): the reference model's plain first-row rule picks
  unpublished CCP test artifacts where they sit first (Tungsten
  Carbide's "Test Reaction Blueprint" — five products on the current
  release), and some products' only producers are unpublished (the
  fallback keeps them). All ten chain anchors have a single published
  producer, so the golden values are unaffected — **M5's resolver
  adopts the same rule**.
- Validation: `tests/test_catalog.py` (10 cases seeded with the mirror's
  real quirks — the test artifact first-by-rowid, duplicate skill rows,
  invention-only products excluded from the catalog, orphan product
  naming) plus a live run against the dev mirror: all ten chain
  anchors' producers match the golden values; the Typhoon recipe reads
  end to end (10 materials with the 3 buildable components flagged,
  Industry 1, 5.000 h, max 10 runs/job) with the owned overlay joining
  the live 10-BPC pool at Amamake with synced ME/TE. (The earlier
  character syncs had validated live already: all characters synced the
  three kinds ok — 1,099 skills with game-accurate skillpoints, 754
  blueprints with ME/TE, 44 jobs — and the dangling-structure location
  fix confirmed against real data.)
- **The proof is a CI workflow** (2026-11-23, per product direction):
  `tests/functional/test_catalog_sde.py` runs the proof as a functional
  test — golden-source parity on the ten anchors plus the edge-case
  invariants (census membership parity with both counts computed at run
  time, prefer-published on every multi-producer product,
  invention-only and raw rejection, name-merge, search behavior, and a
  duplicate-material-row canary) — gated on `SDE_PROOF_DB`, so plain
  `pytest` stays hermetic.
  `.github/workflows/catalog-proof.yml` runs it against the fuzzwork
  dump (on demand, weekly on main so SDE-release quirks fail loudly
  instead of silently changing behavior, and on PRs touching the
  catalog layer or its golden source). **The dump is cached, not
  fetched per run** (2026-11-23, per product direction — don't lean on
  fuzzwork): each run reads only the ~200-byte `.md5sum` sidecar and
  downloads the archive only when the release changed;
  `actions/cache` keyed on that checksum holds the gunzipped dump
  (PRs restore the cache the weekly main run keeps warm, and a
  fuzzwork outage degrades to the most recent cached dump — a
  stale-release proof beats a failed run; LFS, release assets, and a
  ghcr.io fixture image were evaluated and rejected — quota/history
  cost, a second publisher workflow, and the dump stays internal to
  Actions storage, avoiding the CCP-redistribution question; ghcr
  remains the escalation path if digest-pinned fixture releases are
  ever wanted). Pointing `SDE_PROOF_DB` at the dev deployment's database
  runs the identical proof against live data. Validated both ways
  (fresh-mirror import
  through the real CLI, and the live deployment — 28 checks each). The
  proof caught one real defect before landing: nameless orphan
  products (no `sde_invTypes` row, no `universe_types` row) were
  silently dropped by SQL's NULL-LIKE semantics — the catalog now
  falls back to `#<id>` naming like every other read, keeping search
  enumeration exactly at the census membership.

---

## M3 — Structure manager — ✅ COMPLETE (PR #86, 2026-11-23)

*Where industry happens changes materials, time, and cost — this is the
user-state facility registry the planner multiplies against. Scope note
(2026-11-19): the cost-index sync moved to M15's world-state band, so
M3 is now purely the user-state registry (it consumed world data; it
never belonged to that layer).*

**Scope**

- "Structures" admin page, CRUD per the TODO spec: activity
  (manufacturing/invention/reactions), structure name, structure type
  (NPC station; Raitaru/Azbel/Sotiyo for engineering complexes; Athanor/
  Tatara when activity = reactions — pin whether biochemical
  reaction formulas need a distinct facility class, the historical
  drug-lab array, or refinery reaction slots cover them: surfaced by
  `reference/chains/CRASH-CHAIN.md`, 2026-11-20; also pin the
  **supercapital assembly capability** — supercarriers and titans
  build only in structures with it: surfaced by
  `reference/chains/HEL-CHAIN.md`, 2026-11-21), ME rig (none/T1/T2), TE rig,
  system security (high/low/null), solar system (type-ahead against
  `universe_locations`/ESI), tax rate, default-per-activity checkbox.
- Rig/security multipliers: confirm exact values from CCP structure
  docs at implementation time; keep them in one lookup table so balance
  changes are data edits, not code.

**Surface mockup landed** (`design/structures/`, 2026-11-22): the
registry table, add/edit form, and multiplier reference card, with
these positions proposed against the TODO spec — registrations are
**per structure × activity** (one EC can register for manufacturing
and invention; rigs and the default flag live on the registration),
**security derives from the selected system** (ESI `security_status`;
manual only when no system is set), setting a new default **demotes**
the previous one, and the asset sync's structure sightings become an
**import card** pre-filling the form. Both facility-class pins are
carried (supercapital assembly as a security-validated capability flag —
no registered structure holds it today, and market hubs such as the
corporation's Keepstar route to the market manager, not this registry;
biochemical reactions left as the open question), plus
one new boundary question: **copying is absent from the activity
enum** (manufacturing / invention / reactions) while the M9 copy layer
needs a copy-facility default — decide whether Copying joins the enum
or rides the invention registration.

**Schema sketch** (revised 2026-11-22 against the surface mockup's
positions — the earlier flat one-row-per-registration sketch survives
only in git history):

- `structures` (user CRUD, one row per structure): `name` (free text,
  display), `structure_type` (NPC station / Raitaru / Azbel / Sotiyo /
  Athanor / Tatara), `system_id` (nullable — registrations without a
  system still need a security class for rig effectiveness),
  `security_class` (high/low/null — **derived from `system_id`** via the
  ESI universe lookup, stored denormalized so planner queries stay
  join-free; hand-set only when `system_id` is null),
  `supercapital_assembly` (capability flag — **structure-level**, the
  Hel/Ragnarok pin: it must not duplicate across one structure's
  registrations), `location_id` (nullable pointer to
  `universe_locations` — the import card's sync tie).
- `structure_registrations` (one row per structure × activity):
  `structure_id` FK, `activity` (manufacturing / invention / reactions —
  the Copying question below may extend the enum), `me_rig` / `te_rig`
  (rig tiers; **rigs are physical structure fittings recorded on the
  registration because each activity's relevant rig differs** — ME/TE
  for manufacturing, reaction rigs for reactions, none for
  invention/copying — so per-registration placement loses nothing),
  `tax_rate` (industry tax is a per-activity dial in structure
  settings, hence registration-level), `is_default`.
- Constraints: `UNIQUE(structure_id, activity)` — no duplicate
  registrations; `UNIQUE(activity) WHERE is_default` (partial index) —
  exactly one default per activity, the enforced invariant.
- Why split over flat: name/type/system/capability are structure-level
  facts that would duplicate across a multi-registration structure's
  rows in a flat table, inviting inconsistent edits; the split costs
  one join and nothing else. Rigs and tax stay per-registration for
  the reasons above.

**Landed as (2026-11-23)**

- **Migration 0009 + `app/facilities.py` + `app/routes/structures.py` +
  the page** (`templates/structures.html` + `static/structures.js`,
  under a new **Build Planner** nav group — the M4 planner's future
  home). The form is the mockup's single-form design in three states:
  creating a structure, editing a registration, and registering a
  further activity on an existing structure are one POST. Page renders
  stay DB-pure; the system lookup (ESI
  `/universe/systems/{id}/`, public and ETag-cached) happens at save
  time, with a `universe_locations` fallback naming the system when
  ESI is unreachable (the security class then takes the hand-set
  value).
- **Multiplier values pinned with provenance** (`app/facilities.py`,
  2026-11-23): hulls from live ESI dogma — Raitaru ×0.85 time / ×0.99
  material / ×0.97 cost, Azbel ×0.80/×0.99/×0.96, Sotiyo
  ×0.70/×0.99/×0.95, and a discovered **Tatara reaction-time ×0.75**
  (Athanor: none); rigs from live ESI dogma — ME T1 2.0% / T2 2.4%, TE
  T1 20% / T2 24% (identical base values on the refinery and Invention
  Accelerator rigs); **rig security scaling from live ESI dogma
  attributes 2355/2356/2357** (hiSecModifier/lowSecModifier/
  nullSecModifier — cross-confirmed by everef's database and fuzzwork's
  calculator): **engineering-complex rigs ×1.0/×1.9/×2.1, refinery
  reactor rigs ×1.0 low / ×1.1 null with no highsec modifier**
  (reactions cannot run in highsec — the family split was caught on
  re-verification; a first pass applying the EC factors to reactor
  rigs was wrong). **Both mockup sketch values were wrong**: hulls are
  15/20/30% (not 15/30/50%) and the EC security scaling is 1.0/1.9/2.1
  (not 0.9/1.0/1.1).
- **Copying joined the activity enum** (the open question, decided at
  implementation): the planner's Plan-facilities section gives copying
  its own selector defaulting to the invention default, so a distinct
  registration lets copy jobs point elsewhere without touching
  invention. Rig relevance: manufacturing and reactions use both rig
  fields, invention's time field is the Invention Accelerator, copying
  has no rig effect in the data.
- **Two structural discoveries recorded for M4**: structure rigs are
  **per material category** ("Basic Large Ship", "Equipment",
  "Advanced Component", …, each with Material/Time variants) — the
  registry's single-tier rig fields are a deliberate simplification
  the planner's per-job resolution will need to qualify; and
  **supercapital construction requires sovereignty plus the
  "Supercapital Construction Facilities" infrastructure-hub upgrade**
  (two independent sources) — the flag stays structure-level, curated,
  and validated (nullsec ECs only at save; a high/low system or no
  system rejects it).
- The system type-ahead is **local-only**: ESI's `/search/` route is
  gone (404), so suggestions come from `universe_locations` — systems
  outside the synced footprint can't be picked until a sync observes
  them (recorded limitation; M15 or a universe sync can extend it).
  The import card lists seen-but-unregistered structures (restricted
  sightings stay listed, disabled); market hubs are not
  distinguishable in the data and stay importable — the owner decides
  what registers. The biochemical-reactions facility-class pin stays
  open.
- **Review-series refinements (2026-11-23, twelve product-owner
  rounds on the live page)**: the form matches the mockup's measured
  layout (field order, 84rem content width — the app was 72rem,
  which collapsed the mockup's 4-column grid to 3; the shared
  component library ported from mockups.css with `.muted`, card
  stacking, `.card-sub`, `.sync-source`, `.page-header .actions` +
  `button.primary` — several used classes had no styles at all); the
  activity/security chips are toggleable radios with style syncing
  (the server-rendered `selected` class must move with the checked
  radio); the type-ahead suggestions carry each system's security
  (ESI per candidate) and picking locks the security chips to the
  derived class; the add/edit panel hides until Add/Edit/Import asks
  for it; **all navigation and saves swap `<main>` in place** (the
  assets-page pattern — `initStructuresPage` re-binds after every
  swap; the browser `confirm()` popup replaced by a native
  `<dialog>`); multi-activity structures are discoverable (registry
  rows cross-link a structure's other registrations + a "+ activity"
  control; the form's chips mark registered activities with ✓). **Two
  real bugs the rounds caught**: the Edit links' `?structure=` param
  never bound (the route read `structure_id` — Edit silently
  reloaded a blank form), and **default promotion crashed when the
  promoted registration's primary key sorted before the demoted
  one's** — SQLAlchemy batches same-table updates into one
  executemany ordered by id, so the promotion could land first and
  momentarily create two defaults (partial-unique violation); the fix
  is a flush barrier between demotion and promotion, pinned by a
  lower-id-promotion regression test. Jinja gotcha recorded: content
  between blocks in a child template is silently dropped (the dialog
  vanished until moved inside the content block).
- Validation: `tests/test_structures.py` (22 cases — the recorded
  scenario end to end, default demotion including the lower-id
  promotion crash, the partial-unique enforcement at the storage
  layer, supercap validation, refinery gating, the ESI-failure
  fallback, the local type-ahead with security enrichment, the import
  card and prefill, registration-vs-structure deletes, the panel
  visibility and param binding, two-decimal tax); every interaction
  flow additionally verified end-to-end in headless Chrome (the
  text-based visual validation pattern — layout measurements against
  the mockup, chip toggling, type-ahead, in-place swaps, the delete
  dialog); migration 0009 applied to the dev deployment; full suite
  178 passed.

**Validation**: create an Azbel with T1 ME/T1 TE rigs in a known null
system; register the same Azbel for invention (second registration,
rigs not relevant); exactly one default per activity is enforced, and
setting a new default demotes the previous one. ✅ (covered as tests —
`test_create_structure_with_registration`,
`test_second_registration_same_structure`, `test_default_demotion`,
`test_partial_unique_enforces_one_default`)

---

## M15 — World-state data syncs (public industry & market data) — ✅ COMPLETE (2026-12-01: all six families landed and soaking on the dev deployment)

**Cadence retune (2026-12-04, owner-directed from ESI cache-timer
findings)**: the pull rates realigned to each endpoint's cache timer,
with one reviewed pushback that the owner accepted — **regional
orders at 15 minutes, not the 5-minute cache timer** (ESI serves
changed data at every expiry in a hub, so polling AT the timer is a
full Forge sweep every 5 minutes: ~21% of the 12k/15m rate window
sustained plus a ~100k-row snapshot rewrite per pass; 15 minutes
keeps the book at most ~20 minutes old for a third of that). The
**world tick dropped 60 → 5 minutes** — safe because the ETag layer
already implements the "respect Expires, never fire early" rule
(fresh-window hits make zero HTTP calls, expiry revalidates with
If-None-Match, 304s are free on both rate-control systems), so the
slow-cache families' extra ticks are near-free. **History gained an
explicit 60-minute family cadence** (it was every-tick; at a 5-minute
tick that would hammer pointless 304 revalidations — the 750-type
batch and 20h type-due keep the daily cycle unchanged). Structure
markets ride the 5-minute tick as before (small books); the light
families and contracts revalidate per tick; LP offers stay weekly;
static types stay demand-resolved (effectively the weekly/patch
behavior). **Staleness is now per-family** (Admin > Observability's
fresh/stale chips): fresh = last successful sync within **2× the
family's target cadence** — orders 30 min, structure and the light
families 2× the tick, history 48 h, LP two weeks — replacing the
one-size 2×-tick window, so one missed tick or an in-flight error
retry never reads stale. Deferred (owner decision): a
character-orders family at 20 minutes (the cross-reference-own-orders
trick from the findings) — a trading-tool pattern with no consumer in
the planner; revisit if own-order surfaces ever land.

**Operational hardening (2026-12-04, three fixes after a live roster
crash)**: (1) **SQLite WAL + busy_timeout** — `/characters` 500ed
with `database is locked` (the roster's per-card ESI-cache writes
colliding with the world sync's snapshot replaces: the orders book's
~100k-row delete+insert pass holds the write lock for seconds, and in
rollback-journal mode a hot journal blocks reads too, with writers
failing past sqlite3's 5s default — the M12 slice-3 operational
lesson, amplified by this band's 5-minute tick). `make_engine`'s
connect hook now sets `journal_mode=WAL` (readers never block on the
sync's writes) and `busy_timeout=30000` (writers queue instead of
raising) beside `foreign_keys=ON`; the app and the test fixtures
share the factory, so both carry the pragmas. Pinned by
`tests/test_db.py` including the collision itself (a second
connection's write blocks on a held write transaction and succeeds
once the holder commits). Deliberately NOT applied to the three
non-factory connection paths (alembic's engine, the SDE import's raw
sqlite3, the reference scripts): WAL is a database-file property so
they get the reader-blocking fix automatically, while the busy-timeout
half stays off the admin paths whose discipline is "run them against a
quiet app" (the release runbook). (2) **Read-only maintenance mode** —
a `.db-maintenance` marker file (the `.dev-reload-paused` shape:
touch to enable, remove to resume, checked live with no restart)
holds the database for administrative work while the app keeps
serving: every background tick (character sync, world sync, plans
refresh, the SDE check) skips, the ESI layer serves whatever the
cache holds — expired entries included; expired data beats a locked
database — with zero HTTP and zero cache/telemetry writes (a cache
miss degrades to the caller's no-data path), and mutating requests
answer 503 from an HTTP middleware (reads pass; WAL keeps them
lock-free). Every page carries a fixed banner explaining the state.
Pinned by `tests/test_maintenance.py` (the live toggle, the banner,
the 503 gate, the forced world/character ticks touching nothing, and
stale cache serving through a real page render). (3) **The
corporation-jobs `station_id` NULLs closed** (verified live against
the endpoint): the corporation jobs endpoint returns `facility_id`,
never `station_id` — the character endpoint returns `station_id` — so
every corp-synced job row read NULL while the character rows carried
the structure id. `_job_values` maps both keys; the corp-jobs test
payload carries the real corporation shape (its old fake `station_id`
key is exactly why the drift went unnoticed); the live rows backfill
on the next corp sync (corp jobs ride the corp page's sync routes,
not the world tick).

*Numbered out of sequence on purpose: M-numbers are stable references
across the docs, mockups, and merged history, so this late number sits
with the data-sync track it belongs to. Sequencing refined 2026-11-22:
the framework slice starts right after M3 and soaks while M4/M5/M6
build — the pre-consumer gap is the deliberate soak test. **Status at
the 2026-11-25 re-pickup**: that slice landed with M4 (PR #88) — the
public-sync category (`app/esi/world.py`: per-kind `data_syncs` rows
under the "public" owner, never-raises hourly tick with its own loop,
ETag-cached snapshot replaces) plus the two light families, cost
indices (32,910 rows) and market prices (16,116 rows), both ok on the
dev deployment's live soak. M4's install cost consumes them today.
"The Forge seed" below never ran — hub seeding arrives with the
sync_hubs slice, the band's remaining work. The M5/M6 backfill tables
and the contract-backfill peek shipped WITHOUT contract data (the M6
folded-scope triage deferred contract-match fallbacks until this band
lands them), and M6's LP surfaces read the curated `LP_OFFERS` pin
until the lpstore family replaces it. **Owner direction 2026-11-25:
finish the band now** — the soak window did its job, and the next
consumers (M9's BPC selection bias, M10's market analysis, the
M6-deferred fallbacks) want the data.*

*Origin: scoped 2026-11-19 to the public-contracts sync alone; widened
the same day into the cohesive world-state band. The remaining
public-data sync families implement together, as one set of functions
and schema, so the framework decisions — a public-endpoint sync
category, per-family cadence, pruning, rate-limit budget, status
surface — are made deliberately once instead of piecemeal across
consuming milestones. Implementation does not imply consumption: each
milestone reads the data when its surfaces need it, and the landed
character/corp syncs are not retrofitted onto the generalized
framework.*

**Scope**

- **The public-world-data sync category** (the framework slice, landed
  first): public endpoints with no character scopes or role gates,
  unlike the roster kinds (player-structure markets below are the one
  scoped exception, riding the landed gating pattern); per-family
  refresh cadence; pruning/expiry semantics; a `data_syncs` record
  and one admin-visible status view for all public kinds; a deliberate
  rate-limit budget across families. Runs in the background tick like
  the other sync kinds.
- **Cost indices** (moved from M3): sync public `/industry/systems/`
  into `cost_indices` — the M4 install-cost input.
- **Public contracts** (the original M15 scope; **landed 2026-12-01**,
  with the M6-deferred contract-match fallbacks riding along). The
  plan-time contract-availability window cannot hit ESI live — the
  public-contracts endpoint is per-region by construction with no
  item-level search (the listing carries no contents — verified live
  2026-11-18), so a live scan is a cold sweep of every listing plus
  per-contract items calls (the slowness observed 2026-11-19). The
  sync pays that cost once in the background:
  - Per-region listing sync: `/contracts/public/{region_id}/` into
    `contracts`, over the hub set per the scan-scope decision —
    staged rollout starts with The Forge alone, the five-hub set as
    the expansion target; an all-region sweep remains possible but is
    not the default. Region stays display metadata on planner
    results, never a filter. **Live-verified at landing (2026-12-01)**:
    the listing is paginated (X-Pages; The Forge ≈ 35 pages × 1,000
    rows) and carries **no status field** — it returns a region's open
    contracts only, so the schema sketch's `status` column became
    presence-based semantics: presence is the outstanding signal,
    listing absence prunes (the "update contract status"
    revalidation), and `date_expired` is query-layer metadata.
  - Candidate pre-filter before any items call: contract type
    `item_exchange` plus the tight volume band (a BPC contract is
    ≈ 0.1 m³; live-measured: a single BPC is 0.01 m³, so the landed
    band is ≤ 1.0 m³, covering every BPC pack shape while skipping
    hauling and module bundles). No price filtering — below-market
    BPCs are finds, not noise.
  - Items fetch once per candidate: item-exchange contents are
    immutable once issued, so `/contracts/public/items/{contract_id}/`
    runs a single time per contract into `contract_items` — carrying
    `is_blueprint_copy`, `runs`, `material_efficiency`,
    `time_efficiency`, the fields the BPC selection bias consumes
    (live-verified: lines key on `record_id`, so same-type multiples
    stay separate rows, and carry `is_included` — a line requested in
    exchange is part of the contents and breaks an exact match;
    `is_blueprint_copy` itself arrives only on BPC lines, the first
    cold sweep's KeyError lesson — a non-ESI failure now records as
    the family's error instead of only hitting the log).
    Expired/finished contracts prune so the tables describe the live
    market.
- **Global market prices** (moved from M10): cached `/markets/prices/`
  (global adjusted/average) into `market_prices`.
- **Regional market orders & history** (folded in 2026-11-19 when the
  market-data region policy resolved the parked region choice — the
  band's heaviest slice; **landed 2026-12-01**): sync
  `/markets/{region_id}/orders/` and `/markets/{region_id}/history/`
  for the synced hub set, full daily history retained append-only.
  The regional order book is the heaviest family in the app — large
  payloads, continuous churn, frequent full 200s even under ETag
  revalidation — so it runs at a deliberately conservative cadence
  tuned against the rate-limit panel, and **the rollout is staged:
  The Forge alone first** — measured headroom gates each expansion.
  **Landed shape (live-verified 2026-12-01)**: The Forge's book is
  ~418 pages × 1,000 rows on the `market-order` rate group at
  12000/15m (a full sweep ≈ 7% of one window — the conservative
  cadence, 6h to start, is a churn/storage throttle, not a rate
  safety valve); pages stream and convert to insert tuples as they
  land; orders carry no `expires` field (ESI sends duration + issued;
  expiry is derived in query layers) so the schema sketch's `expires`
  column became `duration`; history is per region × type (up to ~14
  months of daily candles, daily volume exceeding int32 on
  high-volume types), append-only on the (region, type, date) key,
  fetched in bounded batches (750 due types per pass, oldest marker
  first) scheduled by the `market_history_syncs` marker rows — a
  data-derived newest-date schedule would let stopped types crowd out
  active ones. A history 404/400 is an answer, not an outage:
  unpublished types ("Expired … Booster" items) 404, and
  published-but-excluded types (the Alliance Tournament backgrounds,
  which carry lingering orders yet 400 "Type not tradable on
  market!") — both mark and move on (the first two live soak family
  errors, fixed same day). Per-family cadence is the tick's schedule
  check against each kind's `data_syncs.synced_at`; the admin Sync-now
  button forces all families.
- **Player-structure markets** (the band's one character-scoped
  source; **landed 2026-12-01**): sync
  `/markets/structures/{structure_id}/` for structures on the hub
  list that the roster can access — the motivating case is the corp's
  Amamake structure (5 Times Nearly Winners) with a market module,
  where the corp will also seed public contracts (those arrive via
  the region scan — no extra contracts work). Requires
  `esi-markets.structure_markets.v1` registered on the portal plus
  one re-auth; only scope-holding characters are tried, and 403/404
  park per the landed pattern. **Landed shape**: per-structure
  data_syncs rows under a "structure" owner (owner_id = the hub's
  location_id — the per-hub last-run/rows shape the Market hubs
  panel reads); the scope-holder rotation tries the main first and
  passes each 403 to the next holder; a structure nobody can access
  parks as an error with a 6h retry cadence (403s burn the
  error-limit budget); rows land in `market_orders` with region_id
  NULL (ESI order ids are game-global, so one table holds both the
  regional and structure sources — migration 0017 made region_id
  nullable; the structures route also omits system_id — live-verified
  from the first Keepstar sync's ETag-cached pages, 2026-12-01 — so
  structure rows carry NULL there too, migration 0018, and the
  structure's system is derivable via universe_locations; a
  payload-shape bug in the row conversion records as that structure's
  error, never a dead tick); a hub that disables or leaves the
  registry drops entirely, the region prune's twin.
- **Observability** (pulled forward from the platform later-track,
  lands with the band): the admin sync-status view plus ESI
  rate-limit and error-budget monitoring — per-group window usage
  recorded from the X-Ratelimit headers the ESILimiter already sees,
  per-family sync duration, and staleness per table. The standing
  requirement: the app never rides its rate limits — the panel exists
  to answer that question continuously while the band soaks.
  **Status note (2026-11-25)**: the soak so far validates fetch
  correctness, ETag revalidation, and snapshot stability — NOT
  rate-limit headroom, because the usage recording doesn't exist yet
  (the ESILimiter throttles defensively in memory only, and /admin/sync
  shows the two light families' status). The telemetry lands with this
  band's completion, before any region expansion decision relies on
  it. **Landed same day (the telemetry-first slice)**: per-response
  rate-limit observations and per-kind sync-run history persisted
  verbatim (migration 0013; the one stored dataset under the subset
  rule, every public/character/corporation kind appending), and the
  central **Admin > Observability** page grown from `/admin/sync` —
  per-owner expanding panels, headroom meters with over-time
  sparklines, sync-duration charts (server-rendered SVG, no client
  deps), and SQLite health. The ESILimiter's automatic backoff is
  unchanged: telemetry observes, never throttles. **First real headroom
  read (dev deployment, 2026-11-25)**: every X-Ratelimit group at ≤
  0.7% of window (char-wallet the tightest bucket, 150/15m), all
  observations 304 revalidations costing 1 token; the legacy
  error-limit budget the most-consumed at ~16% (universe-resolution
  403/404s — the scope-gate discipline's exact burn). Family order
  decisions gate on these numbers from here.
  **Central page + subset rule** (2026-11-22; **market panels removed
  2026-11-30, owner direction from the sync_hubs review**: observability
  data is an admin-level interface — the Markets page carries no
  observability panels, not even subsets; the structures page's
  sync-source lines stay. **User-facing pages never point at admin
  surfaces** — no "see Admin > …" links in page content, because a
  future multi-user/account system will carry RBAC over what each
  account can see, and content-level admin pointers would leak):
  **Admin > Observability** holds all available observability data
  centrally — each M15 family rode a pending row until it landed, and
  the headroom panel is the staged-rollout gate for hub expansion; the
  checks are
  never duplicated — one stored dataset, the central page
  authoritative. Panels are durable, not milestone-framed (2026-11-30,
  owner direction from the sync_hubs review): the Market hubs panel
  lists every registered hub with its enabled/scope state — the
  sync-side view the families consume — rather than "next expansion
  candidates"; per-hub sync columns join when those families land, and
  no panel renders placeholder columns for unlanded work. The
  durations chart's window is bounded (2026-11-30, owner direction:
  not all-time) — 3 days by default via a `since` cutoff on
  sync_duration_history, tunable later. **Storage**
  (2026-11-22): local by default, exportable to third-party storage
  domains — Prometheus, Loki, Thanos, or other open-source
  observability applications. **Code tracing for debugging** is
  future work on the same stack: OpenTelemetry where possible,
  extending the metrics note to request/job spans (TODO.md carries
  the item).
  Storage-format note (2026-11-19): consider OpenTelemetry
  conventions for the telemetry records so over-time views and
  graphing for API tuning consume them naturally — zero-code Python
  instrumentation
  (<https://opentelemetry.io/docs/zero-code/python/>); the uv
  bootstrap caveat is documented at
  <https://opentelemetry.io/docs/zero-code/python/troubleshooting/#bootstrap-using-uv>.

**Completion plan (owner decisions, 2026-11-25 — the band's finish is
directed ahead of M9/M10)**:

1. **Telemetry first**: the observability slice lands alone before any
   new family — per-group X-Ratelimit usage recording (the headers the
   ESILimiter already sees, persisted), per-family sync durations,
   staleness per table, and the central **Admin > Observability** page
   (growing `/admin/sync`). Then the real headroom numbers are read
   off the live deployment and **the family order is decided from
   data**, not assumption. **All sync kinds join the one dataset**
   (owner decision 2026-11-25): the character and corporation kinds'
   status and durations record alongside the public families —
   separate data points and a separate display treatment where the
   shapes differ, combined where the data reads better together; the
   goal is to track as much as reasonably possible, one stored
   dataset under the subset rule.
2. **sync_hubs + the market manager** (the design/markets mockup is
   the surface spec) before the families that need a hub set.
3. **Sync-only**: the consuming surfaces — the planner's sell-side
   market selector, M6's deferred contract-match acquisition
   fallbacks, M9's BPC selection bias, M10's analysis — land with
   their owning milestones once the data exists (the recorded
   "implementation does not imply consumption" principle holds).
4. **The LP store offers family is in this band** (the fuzzwork
   dataset, outside the ESI rate budget): the plans-side consumption
   swaps from M6's curated `LP_OFFERS` pin to the synced table, so a
   store change stops being a code edit. **Landed 2026-12-01**: the
   lpOffers + lpOfferRequirements CSVs (live-verified — the TFI
   variants match the recorded pin exactly; akCost mirrored verbatim,
   semantics unrecorded) snapshot-replace weekly into lp_offers /
   lp_offer_requirements through the shared ETag-cached client at
   absolute URLs (an empty dump never replaces the tables); the
   plans side reads the synced tables (lp_offer_types /
   lp_offers_for / lp_acquisition), the offer label derives from the
   dataset's quantity ("Single" / "N-pack"), and requirement names
   resolve through the SDE-authoritative type_names read. Runs per
   LP BPC stays pinned at 1 (the dataset lacks run counts).
5. **Player-structure markets scope registered now** (owner direction):
   `esi-markets.structure_markets.v1` joins the portal + `.env`
   scope set ahead of the family's slice, so its landing has no
   external dependency — the early re-auth cycle is the point.

- ETag-cached GETs through the existing ESI client (`esi_cache`) for
  every family: cold sweeps happen once, later ticks revalidate with
  If-None-Match and are near-free — the mechanism that keeps the
  planning window fast.
- **Schema philosophy**: verbatim-mirror the payloads (the SDE
  lesson — interpretation belongs to the consuming query layer, never
  the sync), so the band never guesses a consumer's queries.
- The planner never calls ESI on the request path — contract
  availability, install cost, and price lookups read these tables
  only (page-render purity holds).

**Schema sketch**

- `contracts` (synced public data): contract_id, region_id, type,
  volume, price, issuer_id, date_issued, date_expired, status.
- `contract_items` (synced): contract_id, type_id, quantity,
  is_blueprint_copy, runs, material_efficiency, time_efficiency.
- `cost_indices` (synced): system_id, activity, cost_index.
- `market_prices` (synced): type_id, adjusted_price, average_price.
- `market_orders` (synced): region_id, order_id, type_id, system_id,
  location_id, is_buy_order, price, volume_remain, issued, expires.
- `market_history` (synced): region_id, type_id, date, average,
  highest, lowest, order_count, volume.
- `sync_hubs` (user state — the band's one piece of it): the synced
  market sources — seeded with The Forge alone (staged rollout),
  extensible with custom region hubs and accessed player structures.
  **The market manager** (2026-11-22 direction; the sync-panel surface
  is its UI): the five trade hubs are included by default and each
  **disableable** without deletion, and custom / player markets carry
  full CRUD (add, edit, delete). The planner's sell-side market
  selector reads the enabled set — the same registry→selector pattern
  as the structure manager's facilities.

**Validation**: a sweep against live ESI lands the real The Forge
Charon contract (2026-11-19: ten 1-run ME 10 / TE 20 BPCs at 300M)
with its BPC fields intact; the cost-index lookup returns a known
system's manufacturing index; `market_prices` carries both price
fields for a sampled type; the rate-limit panel shows per-group
headroom with The Forge alone live — the gate for adding the next
region; once Metropolis joins the hub set, an Amamake system filter
over its orders returns local prices and the 5 Times Nearly Winners
structure market syncs through its scoped source; history appends
one row per type per region per day without rewriting; an immediate
second sweep revalidates on ETags (304s, seconds not minutes); the
admin status view shows every public kind with its rate-limit usage;
the planner's contract-availability query for the Charon Blueprint
answers entirely from the DB.

---

## M4 — Planner: single-blueprint calculation — ✅ COMPLETE (PR #88, 2026-11-23)

*The calculator core, before any chaining. One blueprint, one activity,
real numbers. This and M5 are the substrate the M9 distribution engine
consumes — the per-node skill and time math decided here is what the
assignment weighting later multiplies against.*

**Scope** (original; the landed-as notes below supersede where they
conflict — the 2026-11-20 commodity-first decision reshaped the entry
after this text was written)

- Planner entry: search + select a blueprint — from owned blueprints
  (pre-filled ME/TE from the `blueprints` table) or from the SDE catalog
  (manual ME/TE entry for BPOs you'd train up to).
- Inputs: number of runs, ME/TE, facility (structure-manager default
  for the activity, overridable). Run count is bounded by the
  blueprint's max production limit (SDE
  `industryBlueprints.maxProductionLimit`) — in practice around 30
  days of output per job, the game's job-duration ceiling. **Run
  math divides required units by products-per-run** (SDE
  `industryActivityProducts.quantity` — components yield 3/run,
  fuel blocks 40/run); runs = ⌈units ÷ products-per-run⌉.
- Outputs per material: base quantity → adjusted for blueprint ME,
  facility/rig material bonuses, security multipliers (SDE math:
  rounding is round-half-up at the end of the multiplier chain — pin
  exact formula behavior with tests against known values.
  **Superseded 2026-12-16, the material-rounding rule of record**: the
  game rounds PER JOB — `max(job_runs, ceil(job_runs × base ×
  (1−ME/100) × hull × (1−rig/100)))`, summed over the node's jobs —
  pinned live on plan 2's PAU at the Sotiyo (the owner's twelve-point
  series: CC 27/266/665/1329, Fullerides 10/95/236/472 at
  1/10/25/50 runs, the base-1 fibers at the run count — every point
  exact at the compound factor 6/7 = 0.9 × 0.99 × 0.962; live
  re-verified: the calculated PAU ×50 reads 1,329/472/50). The
  [#332-era](https://github.com/blitz-tools/industry/issues/332)
  per-run rounding is retired — its 60-for-20-runs pin reproduces as
  per-job ceil WITHOUT the rig's discount
  (2 × ceil(10 × 3 × 0.98 × 0.99) = 60), the right number for the
  wrong reason: the rig wasn't in that quote.)
  **Extended 2026-12-16 (#378) — the bill follows the dealt shape,
  posture-governed**: the per-node bill sums the per-job roundings
  over exactly the job sizes the DEAL deals (`job_sizes` overrides
  the even max-production-limit split, threaded through
  `resolve_chain` as per-node `ChainAdjustments.job_splits`), so the
  acquisition rows, wave install sheets, stock meters, and multibuy
  all bill the shape the install sheets name — the drift of record:
  plan 2's PAU (mpl 4000, runs 50) dealt ten 5-run jobs, which the
  game bills 1,330 CC / 480 Fullerides / 50 HSF while the even-split
  bill read 1,329/472/50 (the acquisition shorted CC by 1 and
  Fullerides by 8 at install). The DEALT shape follows the plan's
  Profit/Balanced/Throughput posture through a computable
  profit-loss threshold (`app/shapes.py`, the owner's two-round
  direction of record on
  [#378](https://github.com/blitz-tools/industry/issues/378)):
  per slot-bound node (an original held — reactions are BPO-bound
  and copy-pool nodes are physics-bound, neither has shape freedom),
  enumerate the candidates from the fewest jobs the mpl allows to
  the pool-fill parallelism and pick the most parallel whose extra
  upfront costs (per-job rounding deltas priced at the buy-side
  quotes the profit readout walked, plus new BPCs beyond the owned
  originals at copy install cost — the blueprint's adjusted price
  as the EIV basis, a modeled figure pending a live copy-job panel
  check) stay within the threshold of the plan's profit — Profit 0%
  (free parallelism only: no extra inputs AND no new copies),
  Balanced ≤ 5% (settings-tunable, `balanced_profit_loss`;
  comfortably above sync-to-sync market drift, still a small slice
  of margin — validate against real plans before pinning),
  Throughput unconstrained (the pool-fill shape, byte-identical to
  the pre-#378 sizing). Unmeasurable costs or denominators degrade
  to free-only, never a guess; the fewest-jobs baseline always
  stands. The export CONVERGES (resolve → deal → re-resolve billing
  the dealt shapes → re-deal, until the deal repeats the billed
  shapes — the ±1-unit circularity settles in one extra pass in
  practice, the cap `CONVERGE_MAX_PASSES` = 4 freezes the tail):
  the calculated page keeps the even-split pre-deal bill (its deal
  is a live suggestion), the plan of record bills the converged
  shape, and the two never disagree at install. The invariant sweep
  (`test_dealt_shape_never_reads_below_the_single_job_bill`)
  extends split-superadditivity to the explicit ragged shapes, so
  billing the dealt shape is always safe to compute. The Balanced
  slider position went real with this (a threshold posture, dealt
  round-robin; M14's capsuleer bidding stays its own follow-on) —
  the M9 9e staged-disabled span retired.
  **Live validation (2026-12-16, the dev deployment, plan 2's own
  chain)**: two fresh exports of the Hammerhead II ×50 state (the
  owner's plan 2 untouched — validation siblings, abandoned after
  the read) converged in one extra pass each and passed the
  bill/deal agreement check over every dealt node (0 mismatches,
  20 dealt nodes). Under Profit the PAU dealt one 50-run job and
  the snapshot bills 1,329 CC / 472 Fullerides / 50 HSF — exactly
  the in-game 50-run install quote; under Throughput the live
  roster's thirty slots dealt 25×2 and the snapshot bills
  1,350/475/50 — 25 × the per-job quote (a 2-run job reads
  54/19/2, the 5-run oracle 133/48/5 both reproduced by the rule);
  the Hammerhead II node's copy-bound 5×10 matched its even split
  on both, the aligned case. The Balanced threshold against the
  REAL plan: the parallel shape's extra upfront ≈ 4.8k ISK against
  the plan's 28.29M estimated profit ≈ 0.017% — accepted, so
  Balanced equals Throughput here (the 5% constant is not the
  binding constraint on a healthy-margin plan; the copy install
  reads 0 ISK because CCP publishes adjusted_price 0 for the
  blueprint's EIV — the modeled figure's live check stays open).
  Riding fix: the scheduler's CALCULATED-side copy track read
  `recipe_headers` with blueprint type ids against its
  product-id-keyed CTE — an empty dict on every plan, so the
  calculated page's copy layer never provisioned (the persisted
  side read product ids and worked); now product-keyed, and
  `build_shape_inputs`'s copy facts read the same way.
- Outputs overall: production time (activity duration × TE × rig time
  bonus × skill modifiers from the character running it — character
  selector feeds the skills table), install cost (base input value ×
  system cost index + structure tax).
- **Copy-time math**: per-run copy time (SDE activity 5) for any
  blueprint — the input M9's copy planning and M12's BPO
  recommendations multiply against. Copy time is typically ~80% of
  base build time per run, which is what makes copying a parallelism
  lever with sharp diminishing returns.
- **Skill→time multipliers live in a data table here** (like the rig
  multipliers): which skills reduce which activities' time, whether
  copying is affected, pinned from dogma/CCP docs at implementation.
  The time-balanced model in `reference/chains/TYPHOON-CHAIN.md` (built on a ×0.68
  manufacturing assumption) is the golden-value check.
- Character skills matter here: Industry (time), Advanced Industry
  (time), facility-relevant skills. Slot-count skills and
  remote-range skills are consumed in M9, not here.

**Validation**: a known Typhoon BPO at ME 10 in a defined Azbel
reproduces hand-checkable material counts, time, and install cost
against in-game numbers.

**Landed as (PR #88, 2026-11-23)**

- **Scope calls settled at pickup**: the requirement tiers resolve at
  **depth-1** (the selected commodity's direct inputs — producer
  blueprint, buildable inputs as intermediates, terminator inputs as
  raw; M5's resolver deepens the same tiers); Calculate navigates to a
  **minimal build-plan page** (build-plan.html's vocabulary at
  depth-1 — page-header, stat tiles, phase-row/node-row tree, required
  blueprints, adjusted materials, per-participant time, copy-time
  readout; wave bar / copy plan / market panel / job allocation are
  their own milestones'); the **M15 framework slice + the two light
  families** (cost indices, market prices) landed so install cost
  computes real numbers; the **sell-side market selector is omitted**
  until M15's market manager exists.
- **The calculation engine is `app/planner.py`** — a pure section
  (run/job math, the material and time multiplier chains, install
  cost, copy time, skill multipliers, blueprint selection; hermetic
  golden-value tests) plus the `depth1_plan` orchestrator both pages
  consume. Query reads split by ownership: registry reads in
  `app/facilities.py` (`activity_registrations`, `default_facilities`
  — copying falls back to the invention default), SDE/world/skill
  reads in `app/industry.py` (`active_skill_levels`,
  `adjusted_prices`, `cost_index`, `material_categories`,
  `catalog_size`, `commodity_recipe.copy_duration_seconds`).
- **Skill→time mapping pinned from live ESI dogma (2026-11-23)**,
  correcting the reference model's unverified assumption: Industry
  (3380, dogma attribute 440 `manufacturingTimeBonus`) −4%/level
  manufacturing only; Advanced Industry (**3388** — not 22242, which
  is Capital Ship Construction; dogma attribute 1961
  `advancedIndustrySkillIndustryJobTimeBonus`) −3%/level on ALL
  industry job times (manufacturing, copying, invention, TE/ME
  research — reactions untouched). Multiplicative stacking confirmed:
  Industry 5 + AI 5 = 0.68, the reference's max-skills scenario.
  **Active** skill levels (implants/boosters) are the deliberate pick.
  The reference model's "copy times unadjusted" was wrong — copying
  carries the AI bonus per its dogma effects.
- **Blueprint selection: originals first** (unlimited runs), then best
  ME, ties → TE; BPC-only pools surface the **run-coverage shortfall**
  (Σ BPC runs vs required runs). The full multi-copy policy stays
  parked at M5. ME/TE URL overrides exist for hand-checking the math
  (no mockup control — derived-from-best-owned is the UI behavior).
- **The planner is stateless in URL params** (nothing persists until
  M6): `target`, `qty` (server-clamped), `owned` (Match From
  Inventory), `me`/`te` (absent = derived), `p` (absent = the main's
  corp members; present-even-empty = an explicit pool — links never
  serialize the default set), per-activity registration ids (absent =
  the registry default, so a registry edit re-resolves honestly).
  Invalid targets redirect to the bare planner. Out-of-corp roster
  characters render as individual Include rows (the promoted
  Panther-set shape).
- **M15 framework slice (`app/esi/world.py`)**: the public-endpoint
  sync category (no scopes or role gates — status only ok/error,
  keyed on the "public" owner), ETag-cached, snapshot-replace-last,
  its own `world_sync_loop` (the character tick early-returns on an
  empty roster — public data must sync regardless; hourly by default).
  `/industry/systems/` (5,485 systems × 6 verbatim activity strings —
  the enum pinned live: `copying, invention, manufacturing, reaction,
  researching_*`) and `/markets/prices/` (16,234 types; average_price
  absent on ~2k — columns nullable, consumers degrade). Both landed
  **soaking live** on the dev deployment. `GET /admin/sync` is the
  status surface (the seed of M15's Observability page).
- **Raw-material classification** via sde_invGroups/invCategories
  with a name-list fallback for the SDE's known misfilings (Morphite),
  labels pinned against the live mirror — M5-shared query work
  (category → the mockup's tier-3 labels).
- **Flagged for the owner's in-game hand-check** (the M4 exit
  criterion): the install-cost formula bills the **un-ME-adjusted**
  base quantities (Σ base × adjusted price × index × EC hull cost
  bonus × (1 + tax)) per community documentation — if the in-game
  Typhoon number disagrees, the fix is one line in `app/planner.py`;
  job-time rounding to the second at the end of the chain; possible
  SCC surcharge not modeled (not in the milestone formula either).
- **Owner review adjustments (2026-11-23, first pass)**: the
  mockups' `.var` cyan highlight is **mockup-only** and never ships —
  the app does not visually mark computed values (recorded in
  ui-conventions); autocomplete rows render as full-width rows
  without button chrome (they are `<button>`s for keyboard
  navigation, which had picked up the generic green button border and
  shrink-to-fit widths); the Plan-facilities panel uses an even-width
  grid variant (`.form-grid.even`) rather than the registry form's
  proportional columns; the nav group renamed **"Build Planner" →
  "Industry"** with order Structures · Planner (owner direction),
  fanned out to every mockup sidebar the same day.
- Validation: `tests/test_planner_math.py` (16 golden-value cases —
  the multiplier chains, round-half-up at the chain's end, the
  run-coverage and selection rules), `tests/test_planner_plan.py`
  (13 — the orchestrator over the catalog fixture extended with
  facilities/skills/world data: tier split, default pool, gates,
  copying fallback, unowned defaults), `tests/test_planner_routes.py`
  (12 — auth gates, search feed, URL-state semantics),
  `tests/test_world_sync.py` (5 — cold pull, ETag revalidation, error
  preservation, never-raising tick, admin surface); full suite 224
  passed; migration 0010 up/down/up clean; live soak verified against
  real ESI.

---

## M5 — Planner: full chain resolution & phase view — ✅ COMPLETE (PR #89, 2026-11-24)

*Build note (revised 2026-11-22): the reference-chain test harness
and the whole-catalog `--all` census — validating this
implementation against `reference/chain_expand.py`'s golden outputs,
then against every buildable product per SDE release — are **in-scope
validation tooling for this milestone** (promoted from may-build in
the TODO fold-in): test-first against the ten chain anchors.*

*The recursive BOM explosion — the heart of the system. Turns one
blueprint into an ordered set of production phases. This is the
reverse-then-rebuild of the end goal: raw-material inputs on one end,
the layered chain the distribution engine schedules on the other.*

**Scope**

- Chain resolution: walk the target's manufacturing inputs; any input
  that *is* a blueprint product recurses. Compute phase depth per node —
  **phases count up in build order** (decided 2026-11-18): raw-material
  terminators sit at phase 0, a node's phase is 1 + max(its inputs'
  phases), and the target lands at the highest phase number. Detect and
  break blueprint cycles — **provably necessary** (whole-catalog census,
  2026-11-21: 51 cycles exist in the mfg+reaction producer graph, almost
  all self-referential structure arrays — see
  `reference/CENSUS.md`; a naive resolver infinite-loops on any
  structure-targeted plan).
- **Validation toolset** (assembled by the chain program,
  2026-11-19 → 2026-11-21): **ten chain reference documents**
  (`reference/chains/` — Typhoon, Charon, Panther, Jackdaw, Trimark,
  Rage, Crash, Hel, TFI, Ragnarok) are the golden-value acceptance
  suite; `reference/CENSUS.md` holds the structural findings (depth
  bounded at 7; the cycle census); and the **test harness +
  whole-catalog `--all` census** are recorded may-build validation
  tools (TODO.md) — M5 gets built test-first against these anchors,
  not developed blind and validated after. The reference
  implementation (`reference/chain_expand.py`) is the executable
  spec; its outputs regenerate every chain document verbatim.
- **Chains generate dynamically at plan time** (clarified 2026-11-19):
  the resolver builds every chain from the selected target and count on
  each calculation — nothing enumerates or ships chains ahead of
  selection (the requirement overview resolves at selection per the
  planner-overview decision). The `reference/chains/` documents are
  validation anchors — golden values the resolver gets checked against —
  never pre-generated inputs to the planner.
- **Reaction resolution in the initial chain** (moved here from M7,
  2026-11-16): the resolver walks reaction formulas (SDE activity 11)
  exactly like manufacturing — any reaction input that is itself a
  product recurses, whatever the activity. The Typhoon chain exercises
  this for real: its components take reaction intermediates
  (Pressurized Oxidizers, Reinforced Carbon Fiber) whose own recipes
  are a further reaction layer consuming fuel blocks (manufacturing)
  and moon materials. Reaction-capable facilities and rigs are
  already modeled by M3's structure manager.
- **Chain terminators classified**: not every input is buildable —
  the Typhoon chain bottoms out in minerals, moon materials, and PI
  commodities (Chiral Structures, Test Cultures, … — reactions in
  particular commonly take planetary inputs). Terminators are leaf
  nodes; the resolver must recognize them rather than treat "no
  blueprint found" as an error. Planning deliberately stops at the
  raw material input: *how* it's obtained — reprocessed ore (we plan
  tritanium, never veldspar), planetary industry, moon mining, or
  market purchase — is out of scope for the build planner. (A later
  track adds reprocessing yield math on top of the acquisition table
  — see Later tracks.)
- Shared-quantity aggregation: the same intermediate type required by
  multiple parents merges into one node with summed requirements, then
  rounds *its* runs/materials once — per-phase, not per-parent.
- Phase-grouped view: expandable tree per phase, node rows showing
  required qty, activity, and the blueprint involved — the assets-page
  collapsible patterns. **Tree shape of record** (confirmed
  2026-11-16): the root is the target build item with its count;
  every branch's input requirements multiply up to meet that count;
  the final branches are raw material inputs. Each node carries its
  quantity (multiplied to the target count), its activity, and — via
  the overlays below — blueprint ownership and asset availability.
  The fully expanded Typhoon chain — every branch, no elision, plus
  the aggregated phases and raw-material totals — lives in
  `reference/chains/TYPHOON-CHAIN.md` (too heavy to inline here; it's the reference
  output M5's implementation gets checked against).
- **Blueprint availability overlay**: per node, whether a usable
  blueprint is owned (char + corp, from the `blueprints` table — with
  runs ≥ 0 for copies, ME/TE for originals) and where it sits; missing
  blueprints called out distinctly.
- **Asset availability per node**: required vs. on-hand, measured
  against the selected inventory pool — personal (characters in the
  plan) and/or corporate (main's corp offices, from M1). Per-type
  aggregation patterns already exist (`structure_page`).
- Chain-level output: total materials per phase, total time, total
  install cost.
- **Chain timeline view**: a linear (Gantt-style) rendering of the
  resolved chain parameterized by target count — phase bars, copy
  pipelines, and the dead zones where builds wait on inputs or BPCs
  (the `reference/chains/TYPHOON-CHAIN.md` timelines as an app surface). Durations
  come from M4's time math; the view makes the gating resource
  visible at a glance.
- **Raw-material acquisition table**: the chain's terminators summed
  across all components into one totals table, grouped by category —
  minerals, moon materials, PI commodities, ice products — so the
  planner knows exactly what to obtain and via which in-game mechanic
  (market, planetary industry, mining, reprocessing). The Typhoon ×1
  version is in `reference/chains/TYPHOON-CHAIN.md`.

**Validation**: the Typhoon chain resolves to the expected phases
(components → reaction intermediates → second reaction layer +
fuel blocks → minerals, moon materials, and PI commodities — user
confirms phase structure and quantities), blueprint availability
matches what's actually owned, and a corp-pool measurement sees office
inventory.

**Landed as (2026-11-24)**

- **Scope calls settled at pickup** (owner decisions): the
  Purchase⇄Build chips and purchase math → **M6** (marking lives on
  the persisted plan); the chain timeline (Gantt) view → **M9** (it
  needs the scheduling model; the chain-flow strip covers at-a-glance
  ordering); **fresh-plan stage states are computed at M5** (pure
  functions of ownership, skills, dependencies, and stock — the
  running/deliver/complete active states stay M6); **blueprint
  selection settles as best-single + shortfall** (M4's rule per node,
  BPC-only run-coverage surfaced; pool-aware splitting is M9's) —
  resolving the open question parked here; **recurring commodities
  stay per-phase** (golden parity; merged campaigns are M9's);
  **skill-gate marking is in** (the distinct "no skilled character"
  gating reason, per the M4/M5 decision of record). The first review
  round (2026-11-24) added three more calls: **phase display names are
  the modal invGroups name** among the phase's buildables (not a
  commodity from the list); the acquisition **view toggle keeps the
  viewport** (`data-keep-scroll` on the link — swapping must not bounce
  a reader deep in the page back to the top); and **the coverage
  measurement defaults to the corp office hangars only** —
  `pool_on_hand(include_personal=...)` opts into participants' personal
  hangars, the false-positive guard for out-of-corp participants who
  are job-allocation positions rather than material sources (no UI
  control yet; it awaits a mockup).
- **The resolver is pure and lives in `app/planner.py`**:
  `resolve_chain(target, units, catalog, adjustments, cyclic)` —
  level-by-level BFS from the target (the executable spec's
  `aggregated_phases`, generalized): same-type demands merge within a
  level, runs round once per merged occurrence, **never across
  levels** (the node unit is (type, phase) — Charon's PO at phases 3
  and 4 rounds 1 + 88, not a merged 89). Phases ascend in build order
  (the final all-terminal level is phase 0, target in `phases[-1]`);
  terminators can sit above phase 0 (the Typhoon's direct minerals,
  phase 4). **Cycle cutting is mandatory and implemented**: a material
  on a producer-graph cycle (Tarjan SCC over the catalog closure)
  already expanded at or above the consumer's level is a back-edge —
  a flagged terminal row recorded in `ChainResult.cycles`, never
  recursed, never counted as a raw to acquire; non-cyclic recurrence
  is never cut (cyclic status tells them apart). `ChainAdjustments`
  carries per-type ME and per-activity facility factors so the walk's
  quantities are the real (adjusted) plan — empty adjustments is
  exactly the golden unadjusted walk the diff harness runs. The SDE
  bounds depth at 7 for published targets; nothing assumes a ceiling.
- **Bulk reads in `app/industry.py`** (one new section:
  `recipe_headers`, `activity_materials`, `activity_skills`,
  `type_names`, `owned_blueprints_for_types`, `pool_on_hand`): the
  single-commodity reads' ~5-queries-per-type shape was unacceptable
  for an 82-buildable Ragnarok chain — the whole chain now resolves in
  ~25 queries (a Ragnarok render is sub-second, DB-pure). Producer
  choice is the same prefer-published `_PRODUCER_CTE` rule everywhere.
  `pool_on_hand` measures the selected participants' personal assets
  plus the main corporation's **office hangars** (the office-marker
  parent join, `corporation_offices`' pattern — corp assets outside
  offices never count; the fallback-pool question stays parked at M6).
- **`chain_plan` replaces `depth1_plan` outright** (both pages consume
  it; the M4 tests migrated onto the target node's calc): catalog →
  walk → per-node enrichment — selection and ME/TE per node (overrides
  on the target only), materials at each node's OWN activity facility
  (mfg rig ≠ reaction rig), time at the best gate-holding participant,
  install cost per node, pool-stock coverage — plus chain-level
  participant rows (multipliers per activity, nodes gated, solo serial
  time) and the target's copy-time readout.
- **Two M4 corrections found by the migration** (both pinned by
  updated tests): copy time now uses the **copying** skill map
  (Advanced Industry only, 0.85 at level 5) — M4's depth-1 readout
  applied the manufacturing multiplier (0.68) against its own
  docstring; and `install_cost` on a recipe with no materials bills
  **zero**, not missing-price-data.
- **Surfaces** (mockup CSS ported verbatim — `.meter` family,
  `.chain-flow`, `.node-gating`; no `.var`, no `.phase-bulk`/`.stage-chip`
  — those are M6's): `/planner`'s three tiers deepen to the full chain
  (every buildable node's blueprint, intermediates grouped by phase,
  full-chain terminators by category); `/planner/plan` gains the
  chain-flow strip, the flat phase tree (buildable nodes only — the
  raw story is the acquisition table) with computed stage states and
  static-slot gating text ("waiting on phase N", "no skilled character
  in the pool", "blueprint not owned"), chain-wide required
  blueprints (summary + exceptions-only table with BPC shortfalls),
  and the raw-material acquisition table — category group-rows,
  Required/Available/Coverage meter/Acquire via (a curated pin table
  per category; prices stay out until M15), **gaps-only default** with
  the "Show all N types" toggle (`all` param, absence-means-default;
  the toggle is a plain link riding the existing swapMain wiring).
- **Validation tooling, built test-first** (the M5 build note's
  promoted scope): `reference/chain_expand.py --json` (structured
  chain output — phases ascending, type ids, raw totals, cycle cuts —
  the diff harness's golden source) and `--all` (the whole-catalog
  census, CENSUS.md's regeneration tool). `tests/functional/
  test_chain_sde.py` (SDE_PROOF_DB-gated, riding catalog-proof.yml,
  which now triggers on `app/planner.py` too): **ten-anchor chain
  diff** at ×1 and ×10 — the app resolver's unadjusted walk vs
  chain_expand's JSON, phase by phase, row by row, plus raw totals and
  cycle cuts — and **whole-catalog census parity**: every one of the
  5,014 products resolves over one shared catalog, cyclic-type
  membership matches the reference census exactly, and every cut-free
  chain's depth matches the memoized reference walk (>90% of the
  catalog; chains touching cycles compare membership only — the two
  implementations order cycle entry differently, and the anchors pin
  the cut semantics hermetically). Validated against the dev
  deployment's live mirror: 49 functional checks green (28 catalog +
  21 chain).
- **CENSUS.md regenerated via `--all`** with a correction: the
  committed tool (walking with the M5 rule — prefer-published
  producers, activities 1/11 only) puts the bulk of the catalog at
  depth 1 (2,612 products — independently confirmed by SQL), where the
  original uncommitted session script's histogram had ~800; the
  headline findings are unchanged (ceiling 7, the same 29 ship-on-ship
  nesters, 51 cycles).
- Validation: `tests/test_planner_chain.py` (16 pure-resolver cases —
  ascending phases, the Typhoon doc's merge-within-phase golden
  arithmetic, recurring-commodity level split, mixed activities,
  self-loop and two-node cycles, adjusted walk) + 7 orchestrator cases
  over a miniature golden chain fixture (per-node facilities, gates,
  install, coverage, stage states, participants, copy time);
  `tests/test_catalog.py` +6 bulk-read cases (incl. the office-hangar
  pool measurement); `tests/test_planner_plan.py` migrated (7 cases);
  `tests/test_planner_routes.py` +3 (chain surfaces, acquisition
  toggle, deepened tiers); full suite **249 passed** hermetic.

---

## M6 — Build plans: export, track, complete — ✅ COMPLETE (PRs #90–#105, 2026-11-24/25)

*Persists a resolved chain as a living document and measures it against
reality over time.*

**Scope**

- Export from the planner: snapshot the resolved chain (nodes, phases,
  quantities, facility choices, the ME/TE and runs inputs) into
  `build_plans` / `build_plan_nodes`, **including the schedule** —
  login-window length, job waves, BPC run counts, and copy-pipeline
  state at export time. The snapshot is the plan of
  record; re-running the planner makes a *new* plan, it doesn't mutate
  an old one.
- "Build Plans" section: list + detail views, personal and corporate
  plans (corporate = main's corp as the inventory pool).
- Progress tracking: node-level required / available / delivered
  against the plan's inventory pool, refreshed from asset syncs
  (page-render purity rule holds: views read DB only).
- **Industry-job correlation**: match `industry_jobs` (char + corp,
  synced from M1/M2) to plan nodes by blueprint + output type +
  location; show installed jobs on their nodes, and pull completion
  status from job state. (Heuristic matching is fine — the endpoint
  has no plan reference; over-precision isn't worth it.)
- Plan states: draft → active → complete (build nodes delivered,
  purchased nodes in the pool) / abandoned.
- **Folded scope (2026-11-22 triage — the five accumulated items,
  resolved)**: station-container plan bucketing (**v1** — feasible,
  zero data-layer change, core to concurrent plans);
  contract-match fallbacks in acquisition (**landed 2026-12-01 with
  M15's contracts family** — the Tier-1 peek, the plan-time
  availability windows on the calculated plan and the draft detail,
  and the exact-contents matching rules against the synced tables);
  per-character assignment eligibility, Roster-side
  flag (**v1** — participants depend on it); the multibuy export
  (**v1** — small, self-contained, M16's upstream); the LP
  acquisition node (**split** — currency balances + offer variants
  in v1, the TFI-designed surfaces; the corp-LP curated workflow
  deferred to M16); the skill-plan calculator (**deferred to M13** —
  it is the fork branch). Also carries the plan home. **The plan home
  is its own "Plans" section under the Industry nav group**
  (supersedes the earlier "Corporation → Jobs grows into the plan
  home" direction, re-decided 2026-11-23: plans span personal and
  corporate pools while the Corporation nav is corp-scoped, and the
  Jobs pages are ESI mirrors of installed jobs — the plan/join story
  renders on the plan detail's nodes, so Corporation → Jobs stays a
  pure mirror view). The nav lands with M6's first page: Industry →
  Structures · Planner · **Plans** (flat children for now; deeper
  nesting under Planner only if more Planner children emerge). These
  widen M6's surface without changing the dependency structure.
- **Material sources — the coverage pool becomes an explicit source
  set** (owner direction, 2026-11-24, from the personal-stock review):
  one **Material sources** section on the planner holds every
  material-source selection in one place — **corp office hangars per
  location**, **personal hangars per character per location** ("stock
  is one place" is explicitly rejected as an assumption), and **station
  containers inside corp hangars** — as a multi-selector with
  **source-from-all as the default** (absence-means-default). The
  acquisition table gains a **per-location breakdown** so where stock
  sits is always visible (selected sources measured; the rest visible
  as moving logistics toward the working facilities). This subsumes the
  station-container bucketing item above (containers are one source
  kind) and supersedes the per-character personal-stock chips. The
  coverage default stays **corp-side only** — every office hangar and
  container in them counts, personal hangars out of scope until chipped
  in per location (the M5 review's false-positive guard stands);
  selection rides the `src` URL param (repeatable source refs,
  present-even-empty sentinel). The read is `material_source_stock` —
  one MaterialSource per office / container / personal hangar at a
  location, buckets disjoint (office = loose content; container
  contents belong to their container), only sources holding measured
  types enumerated. Lands as its own PR **before the export PR**, so
  the plan snapshot bakes the source set in once.
  *(Superseded 2026-12-08 by the plan-display revisit — issue #225's
  default-measure-nothing and per-division selection; see the
  plan-display revisit section.)*
  *(Extended 2026-12-20 by #413's buffer — the staged hint layer: a
  source ref stages as a BUFFER beside the counted selection (`buf`
  params, mutually exclusive — a ref carried in both lists reads
  buffer only), measuring its stock for where-to-find hints that
  NEVER count toward any requirement surface (the raw rows and the
  invention inputs alike). The office-subsumption runs both
  directions: a buffered office subsumes its divisions' hints, and a
  buffered division under a counted office never hints. The export
  pin upgrades sources_json to the dict shape
  (`{"counted": …, "buffer": …}`) only when a buffer is staged —
  buffer-less plans keep the legacy plain-list shape. The move into
  a counted source stays the single satisfying event; the imputed
  ask-walk cost line for moved-in materials is the remaining slice.)*
  *(Extended the same day — the BPC pool joins the exclusivity model,
  the owner's plan-4 live find: blueprints sitting in a container
  another LIVE plan exclusively claims read as not-this-plan's — the
  claim IS the allocation — at every pool read (chain_plan's
  selection/coverage/capacities, the refresh's fresh gate, the
  detail's gate and roster, the Build-all lock, the redeal pass, and
  the scheduler's originals/source-BPC pools). A claim releases on
  complete/abandoned and the pool recovers on the next read; the
  fork's origin keeps its own claims visible. The same find exposed
  the copy-bound split's trailing-job bug: a pool-wide shortfall now
  rides trailing jobs AT THE max production limit — never one
  oversized job, which could not install and mis-billed the per-job
  rounding (the 119-instead-of-120 GS/Robotics/Morphite read on a
  40-run Hammerhead II target dealt [10, 10, 20] against 10-run
  BPCs).)*
  *(Extended the same day, slice 2 — the Move verdict landed: the
  Reverse chain's node rows carry the third acquisition action beside
  the deal. `mv=<type_id>.<phase>` marks a node satisfied from the
  staged buffer — the demand collapse, deal skip, and acquisition
  line mirror the purchase marking exactly, but the line rides its
  own flavor (never a purchase line, the multibuy excludes it, the
  buffer hint names where the stock sits). The chip offers when the
  buffer covers the node's output; the partial case reads the held
  count. The plan bills the move at the buy market's ask walk —
  as-if-purchased — through both the estimate (the raw-gap pricing)
  and the realized ledger's `imputed_expense_total` line (no wallet
  entry tags a container move; a future buffer ledger reconciles
  actual stock costs). Necessity, the scheduler, and the economics
  treat a moved node as acquired: its inputs never bill, its verdict
  row renders no build-vs-buy, nothing installs.)*
   *(Extended 2026-12-21, slice 2's type-keyed half — the raw lines and
   invention inputs join the one vocabulary: every requirement surface
   carries the same satisfy-from-the-warehouse action, keyed per TYPE
   (`mv=<type_id>`, the dotless sibling of the node markings' shape —
   raw terminators and invention inputs are never (type, phase) nodes,
   and the recorded design call makes the marking answer "where does
   THIS line's requirement come from"). The marking is a FLAVOR on the
   acquisition row, never a collapse: the requirement and its meters
   never move; the multibuy and both invention-input exports exclude
   it; the Market panel's raw-gap rows read the move flavor so no
   surface says "buy this" for a line nothing buys. The invention
   chips compose with #411's ceiling bill — the coverage test reads
   the ceiling row (the haul target), and the marking SURVIVES every
   recompute including `rebill_invention_bill`'s walk, until released.
   The realized ledger's imputed line walks the ONE move list — the
   acquisition rows' MOVE_ACQUIRE flavor (a node's collapsed line, a
   raw line's flagged row, an invention input's flagged row) — never a
   per-surface re-derivation. The chip offers at full buffer coverage
   on every surface; partial reads the where-to-find hint.)*
- **Export slice** (landed 2026-11-24, PR 5 of the M6 sequence): POST
  /plans re-resolves the chain DB-pure and snapshots it as a new draft
  plan — participants and facilities pinned at export, per-node
  calc/materials/skills JSON, acquisition rows from the chain
  terminators, the copy readout, and `source_query` (the Re-run
  target). The materialized columns (state, available) initialize from
  the export-time measurement — the same values the planner page
  showed — until the refresh tick owns them. **Fork rule**: a fresh
  export never touches sibling plans (concurrent same-target plans
  stay possible); auto-abandon applies only to the explicit Re-run
  path (`from_plan` marks that one plan abandoned + superseded).
  Schema consequence (migration 0012): `build_plans.sources_json`
  (null = corp-side default; JSON refs = the explicit set,
  present-even-empty sentinel) replaces 0011's
  `include_personal_stock` bool, and `build_plan_containers` folds
  into it — a container is one source kind among the refs. The Plans
  section (Industry → Structures · Planner · Plans) ships with the
  list and a read-only draft detail (the correlation and refresh
  slices have since landed — below). The shared planner-state
  helpers (participant/source
  parsing, facility resolution, URL serialization) moved from the
  planner routes into `app/plans.py` — the domain layer both routers
  and the snapshot writer consume.
- **Re-plan vs Branch vs Copy plan** (owner direction, 2026-11-24
  review): three distinct buttons off a plan detail, because they
  answer different questions. **Re-plan** (⟳, purple) goes all the way
  back to the planner ENTRY with the plan's state — the target is
  adjustable there, and saving from the visit supersedes the source
  plan (the fork rule above). **Branch plan** (⎇, yellow) also goes to
  the entry with the setup loaded but carries NO fork — the same
  planning setup (target, count, participants, facilities, sources)
  adjusted in full and saved as a new sibling plan; git semantics,
  deliberately: a branch diverges and keeps its origin, superseding is
  Re-plan's job. **Copy plan** (⧉, blue) lands on the calculated page
  with the same context and NO fork — the quick path, sources
  adjustable only, the container-bucketing workflow's front door (same
  chain, different material-source locations). Render plan (▤)
  highlights green. **Why targets are immutable on a calculated plan**
  (the recorded rationale): the target is a planning-phase input in
  all cases — a saved/calculated chain is never edited in place,
  because spreading a build's job distribution across multiple jobs
  introduces an inherent material-input offset against the single-run
  quantities (per-job material rounding), and re-aligning inputs to a
  changed target is exactly the waves-and-alignment math M9 owns.
  Changing the target therefore means re-planning from the entry, not
  patching the calculation.
- **Progress slices** (landed 2026-11-25, PRs 6–7 of the sequence):
  **Job correlation** — `correlate_jobs`, pure in `app/plans.py`: a
  job claims a node on blueprint type plus the ESI→SDE activity
  reconciliation `{1: 1, 9: 11, 11: 11}` (live-verified against corp
  jobs — ESI reports reactions under 9, the SDE files them under 11),
  a location filter only when the pinned facility resolved to a
  sighting location (hand-entered structures match loosely), a
  recency floor at plan creation (pre-export installs belong to a
  previous effort), cancelled/reverted excluded, and **one claim per
  job globally** (plans walk oldest-first — the concurrent-plan
  false-positive guard). False positives accepted by design; no
  un-match UI in v1 — **superseded 2026-12-28, #561's PINNED
  CLAIMS**: the jobs view's Link chip writes a manual claim the
  diff-rewrite preserves and the matcher never re-decides (its fresh
  claims drop any job a pin holds — the human outranks the
  heuristic). The link overrides GATES, never identity: the node
  must carry the job's blueprint and reconciled activity, the job
  must be claimable, the plan working, the job unclaimed (moving a
  live claim stays the matcher's). The unlink removes a pin only —
  delivery is sticky, so an unlink un-claims without un-delivering.
  Abandonment clears a plan's claims outright, pins included; a pin
  survives completion as the durable association. The plan-17 find
  drove it: a job starting 6.6 seconds before the plan's export
  never clears the date gate, yet the work is that plan's — linked
  by hand, the node reads delivered 12 of 12 and the wave lands.
  **The refresh tick** — `refresh_plans_tick`
  materializes each non-abandoned plan in its own session (never
  raises; 5-minute background loop): availability re-measured against
  the pinned source set, delivery = min(qty, Σ successful_runs ×
  products_per_run) over correlated delivered jobs (**sticky** —
  never lowered, so a complete plan stays complete after its claims
  leave the correlation pool), running/deliver/complete stage states,
  and the state machine: draft→active on first correlation or the
  manual Activate button (the heuristic-miss counterweight),
  active→complete when every node is delivered, abandoned only by
  owner action or the Re-plan fork. **Gating re-derives from fresh
  world state** (owner decision 2026-11-25, reversing the earlier
  export-pinned draft): blueprint-missing reads pool blueprint
  existence, skill-gated reads the pinned participants' current skill
  levels — gating is a measured readiness fact, not a planning input,
  so a later-acquired BPO or trained skill un-gates without a
  re-plan; the calc snapshot stays pinned (mid-flight acquisitions
  with different ME/TE don't re-derive planned math — that's
  Re-plan/M9). Surfaces: live stage chips with time-to-delivery,
  matched-jobs summaries on the nodes, the refreshed/assets-synced/
  jobs-correlated meta line, Activate/Abandon (native dialog), and
  the list page's progress meter.
- **Markings slice** (landed 2026-11-25, PR 8 of the sequence, revised
  in owner review): Purchase⇄Build chips on every node row (real
  `<button>`s per the a11y TODO, `aria-pressed`, POST
  /plans/{id}/sourcing) and Purchase-all / Build-all phase-bulk
  toggles — the one in-place amendment a plan allows; structural
  changes stay Re-plan's. The acquisition math amends **by recompute**
  over the **necessity set** (`necessary_nodes`: backward
  reachability from the target through build-marked nodes' snapshotted
  demands — a purchase-marked node is acquired, not built, so the walk
  never continues through it): raw required = the still-needed build
  nodes' demands, purchase lines carry the needed purchase-marked
  occurrences' combined qty, so un-marking is symmetric and repeated
  markings idempotent. **Purchasing a later-phase node turns
  everything only it consumed unnecessary** — greyed (dashed) in the
  phase tree and the reverse-chain strip, raw demands gone, never
  blocking completion; suppliers **shared** with still-built nodes
  keep their full planned quantities in v1 (full re-derivation is
  M9's never-a-local-patch rule), surfaced on the page and in the
  docs. **The chip lock consults the fresh gate** (PR 7's
  re-derivation): a node whose blueprint the pool no longer holds
  renders a disabled Purchase chip and rejects Build markings —
  missing blueprint forces Purchase; Purchase markings still land
  (the Purchase-all workflow). Purchased nodes drop from phase
  rollups ("N build · M purchased"), track pool availability instead
  of delivery (complete when available ≥ qty), and carry the 4rem
  gating meter; stock-gap gating gained its meter (input coverage
  under materialized availability). Marking chips keep the page in
  place: a scripted in-place POST swap (viewport fixed, phase
  expanded/collapsed state restored, history at the final detail
  URL), with the native 303 anchor as the no-script fallback (all
  phase rows expanded by default — amended 2026-11-25, the first-two
  open default was never a decision of record). **Multibuy export**: the header's ↗ opens an on-page
  dialog (the unsaved-guard shape) holding the whole shopping list in
  a large fixed-width text box with a Copy button — one `Item
  Name<TAB>Quantity` line per short acquisition row (raw gaps against
  the amended requirement plus purchase lines), name-sorted; GET
  /plans/{id}/multibuy serves the same body as a text/plain
  attachment (the no-script fallback). **Naming** (owner review): the
  planner's ⭳ Save
  plan became **Render plan (▤)** — "export" is reserved for taking
  data out of the tool (the multibuy ↗). The asset_names companion
  (container custom names + ESIClient.post) stayed out — the
  milestone's one loose end.
- **Plans-list bulk management** (owner-directed 2026-11-25, after
  the markings PR): checkbox selection on the list with a bulk bar and
  a header select-all — **Activate** (drafts; one claims pass +
  synchronous refresh, matching the detail page's), **Deactivate**
  (active; see the state-machine revision below), **Abandon**
  (drafts + active, claims cleared immediately), **Delete**
  (abandoned only, PERMANENT — the snapshot rows cascade away). Each action applies to the applicable subset of
  the selection, so mixed selections are safe; abandon/delete confirm
  through on-page dialogs (the bar buttons are real submits carrying
  data-confirm, so the no-script path works and the dialog confirms
  re-submit without it). **Enabling prerequisite**: `make_engine` now
  sets `PRAGMA foreign_keys=ON` per SQLite connection — the models'
  ON DELETE rules (snapshot CASCADE, superseded-by SET NULL) were dead
  DDL without it; the test fixtures route through the same factory so
  enforcement can't drift.
- **Activation is owner-reversible** (owner decision 2026-11-25,
  resolving the PR 7 open pin "consider whether auto-activate should
  also be reversible"): **Deactivate** (active→draft) exists on the
  detail header and the bulk bar — the correlation false-positive
  escape hatch. The enabling rule change: the tick's draft→active
  auto-flip fires only for NEVER-activated plans (`activated_at` is
  null), so owner control is sticky after the first activation — a
  deactivated plan stays draft while its jobs still correlate, until
  activated again. `activated_at` keeps its value through deactivate
  (it is the never-activated marker, not a current-state flag).
- **LP acquisition slice** (PR 9 of the sequence, 2026-11-25, revised
  in owner review): when the target's blueprint is LP-store-only and
  the pool holds none, the phase-tree gating reads **"BPCs — LP
  front"** (a display flavor of blueprint-missing — the state
  machine's reason, the chip lock, and the fresh gate are unchanged;
  the blocker is a currency the plan must earn, not a contract-market
  purchase), and an **LP acquisition** table joins both the calculated
  page and the plan detail below the raw-materials table: one row per
  OFFER corporation (a store nobody has earned at still renders, at
  zero — the shortfall from nothing is the acquisition front's story),
  each carrying the pooled participants' balance with its
  per-character breakdown, the best pinned offer variant as the path
  (LP + ISK + item requirements, purchases rounded up to the needed
  BPC count — the target's run count, at the pinned 1 run per LP
  BPC), and sufficient / short-N-LP status. **Wrong-currency rows stay
  hidden in v1** (owner review 2026-11-25): LP does not convert
  between corporations, and with live balances all zero a no-offer row
  is noise, not wealth — they return when there is a real balance
  story to show (the per-character zero-balance breakdown polish
  defers with them). Lead time is "—" in v1 (the earn rate is
  gameplay, not synced data), and corporation-held LP has no ESI route
  at all — the curated corp balance and the distribution workflow are
  M16. The offers are a curated pin, `LP_OFFERS` in `app/plans.py`
  (the TFI investigation's live Tribal Liberation Force variants; a
  store change is a code edit until M15 syncs the loyalty-store
  dataset); the balances read live `character_loyalty` for the plan's
  pinned participants — page-render purity holds. **Roster
  assignment-eligibility flag** rides the same slice: one meta line
  per roster card — "holds the skill gates for N of M active-plan
  nodes" — SCOPED to each plan's pinned participants (owner review
  2026-11-25: the pool is resolved at export, so a non-participant
  cannot be assigned regardless of skills — their cards read "not in
  an active plan's pool", with "no active plans" when none exist),
  computed DB-pure from the active plans' `skills_json` snapshots
  against current skill levels; no schema change. The card also
  carries a **participation block** below the metadata (owner review
  addition): one linked row per active plan the character was pinned
  into — the target's commodity icon beside the plan name, through to
  the plan detail. **Concurrent-fix
  companion**: the roster's parallel cards share corporation-name
  fetches, and the ETag cache's and `universe_corporations`'
  get-then-insert writes raced on the shared key (a latent 500 on
  multi-corp-member rosters, surfaced by the new tests) — both writes
  are single atomic SQLite upserts now. The optional `asset_names`
  companion (container custom names + `ESIClient.post`) stayed out
  again and is recorded in TODO as the milestone's one loose end.

**Schema sketch**

- `build_plans`: id, name, target type_id, runs, params snapshot
  (JSON), pool (personal/corp), status, timestamps.
- `build_plan_nodes`: plan_id, phase, type_id, activity, required qty,
  blueprint ref, produced/available/delivered (materialized by sync for
  cheap page renders).

**Validation** (the scenario of record; status at close, 2026-11-25):
export a Typhoon plan, install one component job in-game, watch the
job appear on its node, the node flip to In progress, and phase
progress move on delivery. The machinery is live-verified on the dev
deployment across the milestone: the 9/11 activity map against 26
live corp reaction jobs (PR #97's matcher), the refresh tick soaking
clean on live plans (draft/active/abandoned paths, the recency floor
holding at zero false claims), and PR 9's LP + roster surfaces
against live loyalty (TFI ×1: "BPCs — LP front" gating, TLF short
100,000 LP at the pinned Single variant; participants-only
eligibility 15/15 across the active Typhoon plan's pool). The
in-game install→correlate→deliver leg runs at the owner's next real
build — the scenario stands as that session's acceptance check. The
container-names leg is N/A in v1 (the asset_names companion deferred
to TODO).

---

## M7 — Reactions — folded into M5 (2026-11-16)

*Revised when the validation chain was checked against the live
mirror: the Typhoon chain itself requires two reaction layers, so
reaction resolution belongs to the initial chain (M5), not a post-M6
extension. Reactions commonly occupy the early, deep portions of even
T1 product chains. This section stays as a record of the original
plan.*

What the fold means concretely: the M5 resolver treats reaction
formulas (SDE activity 11) like any other blueprint product and
recurses through them; reaction-capable facilities/rigs were already
in M3's structure manager; reaction skills feed M4's time math like
any other skill modifier. Nothing of the original scope survives as
separate work — the activity-generic schema from M2 absorbed it as
designed.

---

## M8 — Invention & T2/T3 chains — ✅ COMPLETE (2026-12-01)

*Full-chain ambition: any buildable thing resolvable end-to-end.*

**Landed status (2026-12-01, PRs #124–#126)**: built test-first
against the four chain references in three slices — the pins and pure
EV math over the mirror reads (`app/invention.py`: the decryptor
table with item ids, the binomial confidence and attempts-to-buy
math, `sde_industryActivityProbabilities` reads); the resolver
integration (`chain_plan`'s invention overlays — run-pool arithmetic,
the fixed-decryptor ME/TE projection pinned into the walk, T3
best-grade choice); and the calculated-plan surfaces (the Invention
plan section, decryptor/confidence URL-state chips, the Invented
blueprint group, node badges and gating). The review round's
decisions of record: **the T1-input highlight is the full transitive
closure** under the T1 root, shared inputs included (a shared row
shrinks rather than vanishes when the T1 input is purchased — the
legend says so; 589 of 1201 invention products consume their T1 item,
recipe-specific, not ship-specific); **the phase tree renders
all-open by default** on the calculated page, matching the
rendered-plan view; **in-place swaps carry the reader's open-row
state** (re-rendered defaults moved the content under the restored
pixel offset — reproduced in headless Chrome and fixed); decryptor
chips carry hover tooltips (the applied p and projected BPC
ME/TE/runs) and read green when owned stock covers their own attempt
count. V1 simplification of record: a mixed BPC pool computes the
whole bill at the owned copies' ME/TE with the overlay modeling only
the top-up at projected stats.

**Pickup note (2026-12-01, decisions settled at pickup)**: Build
test-first against the four chain references (M5's pattern). The
pickup decisions are pinned: invented-BPC base ME/TE is **2/4** (the
Rage live-BPC reconciliation; −4/−4 community docs are stale);
sibling-product invention is **by-product with mutually exclusive
outcomes** — one attempt lands at most one product, the target's
success probability is its own SDE row unaffected by siblings, and a
sibling landing on a target-failure attempt is usable/sellable output
that surfaces as expected by-product, never a silent miss; the
decryptor UX is **fixed per plan** for v1 (the recorded ≈1%/ME-point
argument; EV comparison is later polish). T3 grade-set ME/TE and
skills-modify-probability ride as data-table entries. The pulled-forward
pre-slice — the planner's **sell-side market selector** reading the
market manager's enabled set (M10's slice 1) — landed with PR #123.

**Scope**

- Invention resolution: T2/T3 blueprint copies as invention *products*
  of their T1/T3 relic counterparts — `sde_activity_probabilities`,
  decryptor selection (yield modifiers: ME/TE/runs/probability), and
  expected-value math (probabilistic runs: "runs needed" computed with
  success probability, presented as expected + confidence range).
  **Extensively de-risked by the chain program** (2026-11-19 →
  2026-11-21): four chain references (Panther, Jackdaw, Trimark,
  Rage) established the SDE shapes, the three dispatch flavors
  (single-source T2 with decryptors · multi-source T3 grades ·
  T2 alternative products/siblings), the live-BPC reconciliation
  (base ME/TE evidence toward 2/4, not the assumed −4/−4), and the
  retry-loop semantics with residue accounting (the 2026-11-20
  decisions of record). The M8 pins are consolidated in the open
  questions below.
- T3 reverse engineering from ancient relics (same activity family in
  the SDE; loaded since M2). **Substantially designed by the chain
  program** (updated 2026-11-21 from the original "to-be-determined"):
  the Jackdaw chain reference established the complete SDE shape —
  the relic item itself carries activity 8 (no source blueprint),
  relic grades set both probability and BPC runs per success (the
  activity-8 product quantity, 20/10/3 for small hull sections),
  recipes are multi-product (one per racial output), and there is no
  job-lock (each attempt consumes its relic). The Rage chain added
  **alternative-product invention** (sibling BPCs on the same recipe
  at their own probabilities — by-product-or-miss semantics, pinned
  at M8). The Trimark chain added **multi-success binomial planning**
  (ten successes at 34% — the confidence-vs-attempts surface) and the
  retry-loop's owner-decision points. What remains genuinely
  undetermined at pickup: the M8 pins list (base ME/TE, T3
  grade-set ME/TE, sibling roll semantics, whether skill levels
  modify probability) and the decryptor-choice UX (fixed per plan vs
  comparing EVs in the planner).
- Chain view gains probabilistic nodes: an invention node shows the
  underlying copies required and the decryptor choice (T2) or the
  relic grade and attempts-to-buy confidence (T3).
- ~~Subsystem/hull interdependencies for T3 ships (hull + subsystems
  planned together as one target set).~~ Corrected 2026-11-19:
  subsystems are independent products — no hull's material list
  includes them, so there is no chain interdependency to model.
  Multi-target planning (several deliverables in one plan) remains a
  possible target-set UI feature, not a chain mechanic; drop it from
  scope unless a product need appears.

**Validation**: a T2 ship (e.g. a Panther, since the Typhoon chain is
known — its T2 variant) resolves from moon reactions through component
invention through manufacturing to the ship, with the Typhoon-chain
knowledge as the sanity anchor. A T3 ship (the Jackdaw —
`reference/chains/JACKDAW-CHAIN.md`) resolves from relic invention
through polymer reactions and Sleeper salvage through hybrid tech
components to the ship.

---

## M9 — Job orchestration: slots, skills, capsuleers — ✅ COMPLETE (2026-12-03 → 2026-12-05, PRs #143–#157)

*The coordination layer: who installs what, when, from where — the
work-distribution core of the end goal. A logic proof-out of the
target behavior — Typhoon ×100 spread across the live corp roster's
slots, with model rules and assumptions — is in `reference/chains/TYPHOON-CHAIN.md`.*

**Pickup note (2026-12-03, decisions settled at pickup; the first
golden values verified from SDE dogma + ESI live reads + the live job
history)**: M9 builds in the recorded 9a–9e sub-order across ~10–12
slices — **9a** the slot-math foundation (three slices: the skill→slot
data table + per-character ceilings + live occupancy; the eligibility
layer — required skills, the roster "available for plan assignment"
flag, out-of-corp participation, remote-install range flags; the
asset_names companion, the authenticated post variant of
`post_public`), **9b** allocation (the pure assignment engine, then
the user-editable surface), **9c** waves (the scheduler core, then the
real wave surfaces — the plan_detail wave bar stops being
illustrative, wave paging goes real, the per-character install-next
lists), **9d** copy & BPC planning (the copy-vs-direct engine, then
M8's copy earmarks), **9e** the three-position slider. The settled
decisions:

- **Pipelining stays open — v1 ships serial waves**: the eligibility
  gate remains "phase complete"; wave paging's Early start control
  already delivers the owner-facing manual pipelining; the reference
  model shows the Typhoon critical path is the AIPS copy queue, not
  wave boundaries. Revisit with post-M9 evidence from a chain where
  wave boundaries (not BPO copy queues) gate the schedule.
- **The M6-deferred active-plan lifecycle variant stays its own
  slice, sequenced after 9c's wave output** (it consumes real wave
  boundaries); whether it rides M9's tail or follows immediately is
  decided when it's next up.
- **Window length = 6h, a plan parameter** — golden values computed
  at 6h matching the recorded proof-outs; editable per plan.
- The proactive ladder-surfacing TODO stays standalone (not folded
  into M9's surfaces).

**Slot math — the first golden values (2026-12-03)**: dogma read via
ESI `/universe/types` + `/dogma/attributes` cross-checked against the
SDE mirror's skill descriptions; live values from the dev deployment's
synced tables (pool 98830898: Octavia Arbitrage, schlepzrage,
theblitzrage I). The skill→slot mapping lands as an app data table
beside the rig multipliers (the `HULL_BONUSES` pattern), golden-tested:

- **Three separate slot pools, dogma-confirmed** — the reference's
  open flag resolves as modeled (reactions never share manufacturing
  slots): manufacturing = attribute 450 `manufacturingSlotBonus`
  (Mass Production 3387, Advanced Mass Production 24625, +1
  slot/level each); research = 471 `laboratorySlotsBonus` (Laboratory
  Operation 3406, Advanced Laboratory Operation 24624); reaction =
  2661 `reactionSlotBonus` (Mass Reactions 45748, Advanced Mass
  Reactions 45749) — each pool with its own remote-range skill
  (Remote Reactions 45750 completes the trio).
- **Base = 1 slot per pool** — live-proven: all three pool members
  peaked at 10 concurrent manufacturing jobs (2026-09-12) at Mass
  Production 5 + Advanced Mass Production 4. Ceiling = 1 + skills:
  **10 per pool per character live** (all three members hold
  identical profiles — the Mass/Laboratory families at 5, the
  Advanced families at 4), 11 at true max skills. The reference's
  "10 slots at max skills" was right in number, wrong in derivation.
- **Time multipliers dogma-confirmed**: manufacturing
  ×(1−0.04·Industry)×(1−0.03·Advanced Industry) = **0.68 live** (the
  reference's flagged value verified); reaction
  ×(1−0.04·Reactions) = **0.80 live** — the reference's "reaction and
  copy times unadjusted" assumption is corrected; research
  ×(1−0.03·Advanced Industry) = 0.85 (whether copying also takes the
  Advanced Industry reduction is open — the copy-duration formula
  pins in 9d: **RESOLVED 2026-12-05 at 9d pickup, and the model was
  WRONG, not just unconfirmed** — see the 9d pickup note below the
  slot-math record).
- **Remote ranges** (5 jumps/level, max 25): Supply Chain Management
  24268 manufacturing, Scientific Networking 24270 research, Remote
  Reactions 45750 reactions. Live: SCM 4/4/4 = 20 jumps; SciNet
  4/4/3 = 20/20/15; Remote Reactions 3/4/3 = 15/20/15 — the
  flag-don't-silently-assign rule has real per-character deltas.
- **Live occupancy**: zero active jobs at pickup — ceilings fully
  free; the historical 10-concurrent peaks are the
  occupancy-subtraction validation.
- **Blueprint job-lock validated on the live history**: every
  reaction formula's max concurrent ≤ BPOs held (Carbon Polymers 2/2
  and Sulfuric Acid 2/2, RCF 2/2 three times; the crisp case —
  Oxy-Organic Solvents held at 1 BPO: five jobs across two
  installers, never once overlapping). **The reference's "one BPO per
  formula per character" (3 concurrent) is corrected: the corporation
  holds 2 of each Typhoon-phase formula, 1 OOS — live concurrency 2
  (OOS 1)**; blueprint counts are read from the synced blueprints
  table, never assumed per-character.
- SDE base times: all seven Typhoon-phase reaction formulas 3.0h/run;
  maxProductionLimit — Typhoon 10, CTR 40, AIPS/LSBU/fuel blocks 200,
  formulas 1000 (the reference's pins hold).
- **The reaction time model closes exactly on live data**: 3.0h ×
  0.80 (Reactions 5) × 0.75 (Tatara hull) × 0.76 (T2 reactor TE rig,
  lowsec — Amamake's Police Refinery) = **1.368h/run**, matching the
  clean 1-run live jobs (1.371h, 1.377h); longer jobs read 1.4–1.55h
  (pause contamination — one OOS 1-run job took 60.8h).
  Hand-derived preview at live inputs: phase 2/3's 625-run formulas
  at the live 2-BPO concurrency ≈ 428h ≈ 17.8d each (vs the
  reference's 627h / 26.2d at 3-concurrent unadjusted — the
  corrections partly cancel); 9c's scheduler golden-re-derives the
  ×100 time-balanced model at live inputs.
- **Manufacturing time decomposition flagged open for 9c**: live
  per-run observations (AIPS ≈ 0.137–0.140h on the TE-16 BPO, LSBU
  ≈ 0.121h on the TE-20, CTR 1-run 0.58h) don't close against
  skills 0.68 × TE × Sotiyo hull 0.70 × any single rig tier with the
  held copies' known TEs — pin the facility's rig tier and the exact
  formula against a controlled live install. Riding finding: the
  synced jobs' NULL `station_id` on activity-1/9 rows obscures
  facility attribution (a sync gap to close — ESI returns the
  structure id).
- **CSC (Capital Ship Construction)**: held at 1 by Octavia
  Arbitrage, the sole holder; the Hel hull requires 4 — the
  eligibility-flag case of record.
- Validation-roster note: the pool's three members carry identical
  slot/skill profiles — the "two registered characters of differing
  skills" criterion needs an out-of-pool character (the roster spans
  three corporations; blitzrage at 1413715023 is the recorded
  out-of-corp distribution case) or a seeded test sheet.

**The 9d pickup note (2026-12-05; slice 1 landed as PR #155)**: three settle
decisions at pickup (all as recommended): the copy-vs-direct engine
arrives **scheduler-integrated** (copy jobs become first-class
schedulable work — the assignment engine provisions them per the rule,
the scheduler places them in early waves, and the chain end finally
counts the copy critical path); the per-node copy recommendations read
as **wave job requests plus an extended copy readout** (the 2026-11-18
no-dedicated-verdict-UI decision holds — no Copy plan section); and
the copy-duration formula pins **from the live job history first**.
**The verification found the model WRONG, not just unconfirmed — the
M4 copy math's live-pin of record (2026-12-05)**: the synced job
history at Amamake's Police Weapons Facility (the Sotiyo, AI-5
installers, 22 copy jobs over three months) shows the live per-run
copy time is the SDE activity-5 duration × a factor that scales with
`maxProductionLimit` — exactly constant per mpl group across seven
blueprints (k(40)/k(20) = 5.0, k(200)/k(40) = 2.5, to four digits) —
NOT the flat per-run base every reachable source assumes (EVE Uni's
"80% of build time" matches the SDE's internal a5 = 0.8 × a1 relation
but is contradicted 3–7× by the live data; eveBPOs, eve-ref, and
every open-source implementation checked use the flat base, none
live-validated). The multiplier EXCEEDS 1 for mpl ≥ 40, so no
skill/structure/rig bonus (all reductions) can reconcile it — the SDE
a5 time is not the per-run base the live game uses, or an
mpl-scaling factor exists that no reachable source documents. The pin
lands as `COPY_TIME_MPL_FACTORS` in `app/industry.py` (the live-pin
convention — the observed multipliers {20: 0.553347, 40: 2.766750,
200: 6.916875} at the Sotiyo × AI-5 basis, normalized through it so
the factor composes with facility and skill multipliers), linear
interpolation between pins, CLAMPING outside the pinned range (below
mpl 20 the trend is unknown — the pin already reads below the SDE
base), and the None-limit degrade to 1.0. `copy_time_seconds` applies
it; the model reproduces every clean live observation exactly (CTR-10
177,072s twice, AIPS/LSBU-10 99,603s, Thrasher-20 79,682s, LSBU-7
69,722s — test-pinned as the evidence). **Controlled one-run installs
on the pool's other mpl values (Thorax 10, shuttle 30, covert cyno
50, station container 100, Mjolnir HAM 300 — five BPOs at the Police
Weapons Facility) extend the table; a single Caldari Shuttle
observation (mpl 30, unknown structure) reads as a plateau with the
mpl-20 group but stays out of the pin until the controlled install
replaces it.** The reference model's copy times remain SDE-flat
("copy times stay unadjusted" — its copy-queue ratios understate
mpl-200 copy time ~2.5×; regenerating the reference goldens is
reference-session work once the curve completes). Standing note: the
observation history carries pause contamination (Amamake structure
outages — some jobs read long, and ESI's end−start for paused jobs
extends), which is why the pin reads only the reproducible minimum
per-run values.

**The copy-vs-direct engine (2026-12-05, landed with the pin as
PR #155 — `app/copyplan.py` + the scheduler's copy track; the
live-review round caught a missing GROUP BY in the originals count
— one arbitrary type read the total, the rest zero — fixed and
regression-tested with two candidate types)**: the rule of record
implemented pure (`provision_copy`: fits → copy everything; overflow
with faster builds → hybrid, copying until T_in and building the
remainder direct; copying per-hour better → copy everything, the
phase waiting out its copies), the BPC split riding the assignment
engine's suggestion (the recorded hook — each dealt job becomes one
BPC of its run size, the copy job riding the consuming character's
research slot and copying skill; the hybrid boundary cuts mid-job).
**The scheduler's copy track**: copy jobs (activity 5) run CONCURRENT
with the build phases from hour 0 — research slots never contend with
manufacturing or reaction pools — one copy job per BPO at a time
(`lock_scope` separates a type's copy domain from its direct-build
domain, so a hybrid node's copies never contend with its direct
builds); each build phase's start waits out its nodes' copy queues;
copy installs sharing a build wave's install point MERGE into it (the
recorded vocabulary — wave 1 is fuel-block jobs AND the copy jobs for
later phases), copies at unused points become their own interleaved
waves, and the bar's phase spans stay build-only (copies read through
the pager and the lead-time readout, never the serial timeline).
**Two-pass orchestration** on both surfaces: pass one places the
build-only calendar (the dead zones = the phase starts), the
provision reads them, pass two places build + copy jobs; originals
read live from the synced blueprints table over the plan's
corporation and participants (a mid-flight sale degrades a node to
its dealt jobs, never errors), and copy times flow through the
live-pinned mpl factor. **Direct builds now model the BPO lock**
(the milestone's job-lock rule, previously reactions-only): a direct
node's jobs serialize at its originals count — the phase-1 shape
(zero dead zone, faster builds) goes all-direct and serializes
honestly. The lifecycle guard: copy runs never count as delivered
build runs (`cumulative_runs` skips activity 5). Surfaces: the copy
job renders as an install tile (Science slots, the Copy — name), and
the copy-plan table (verdict, BPC count with the size mix, copy/direct
runs, total copy time and the queue's wall time) renders in the Wave
installs section. Thirteen tests (`tests/test_copyplan.py`); suite
751.

**The copy earmarks (9d slice 2 — M8's Copy → Invention destination,
landed 2026-12-05 as PR #156)**: three settle decisions at pickup
(all as recommended): the invention-source provisioning nets the
owned T1 BPC pool against each overlay's attempt budget (the Rage
98-of-100 shape — measured inventory, never assumed away; the M8
"from-zero" note was the reference mockups' modeling stance, not the
app's); the invention copies ride the copy track UNGATED (invention
attempts are the owner's in-game installs — a modeled deadline would
be fiction; the readout shows the lead time); and a shared BPO's
merged queue orders DEADLINE-FIRST (the ungated destination can
never starve a gated one on the lock — the Panther case's Typhoon
BPO feeding both invention attempts and the hull build). **The
machinery**: `invention_copy_demand` (pure, in copyplan.py — the
netting, the M8 sizing with BPC count = min(remaining attempts, the
participants' free research budgets as the invention slot pool), the
even split capped by the source's max production limit); the
scheduler's `_invention_demands`/`_invention_copy_jobs` (the owned
BPC RUNS read — summed, not counted — plus the source copy facts and
BPO counts over the plan's owner scope; the copy jobs ride the
concurrent track at the `INVENTION_DEADLINE_PHASE` sentinel, locking
the shared BPOs in the copy scope so both destinations merge their
queues, distributed round-robin over the participants with free
research budgets); both orchestrators thread it (the calculated side
from `invention_overlays`, the persisted side from the
`invention_json` pin). **The surfaces**: the copy-plan table gains a
Destination column with invention rows (shortfall only — a covered
budget reads on the Invention surfaces, never as a zero-copy table
row), the pager's copy waves read "copy track" instead of a bogus
phase, and the invention sections' source lines (the calculated
page's Invention plan table and the detail's Invention tab) read the
provision — pool runs, the copy split with BPC mix, lead time, or
"covered, nothing to copy". Six tests; suite 758. Live-validated on
the owner's Thermal/Trimark II plans (9/10): the 130-run rig-BPC
pool covers the 35-attempt budget, both tabs rendering the covered
clause — the shortfall path is test-pinned (12 attempts against a
10-run pool copying 2 in one BPC).

**Rule 0 — the owned-BPC pool nets the copy demand (2026-12-23, the
owner's plan-9 find; `app/copyplan.py`, the scheduler's copy layer,
and the wave/roster surfaces)**: the manufacturing copy track never
consulted the owned-BPC pool — the earmark rule above was the
invention sources' alone, and `bpc_capacities_for` deliberately
returned None for original-held nodes ("the copy track owns
parallelism"), so a plan holding BOTH Algos BPOs and covering Algos
BPCs still scheduled a copy wave to create a BPC that already sat in
a counted division hangar (plan 9: a 5.5h copy wave against a
10-run BPC in CorpSAG5, the chain end 11.4h for a 5.9h build). The
fix generalizes the invention-overlay rule to manufacturing — **rule
0, ahead of rules 1–3: every run the pool covers backs a BPC-backed
build against the pool's physical shapes and never enters the copy
queue; a covering pool copies nothing (the verdict reads POOL, no
copy wave exists); a partial pool covers first and only the
REMAINDER runs the copy-vs-direct arithmetic; pool + copy + direct
always partition the demand**. The pool read is the family every
blueprint pool already uses — owner scope (the corporation plus
participants) minus other live plans' claimed containers, #212's
"the claim IS the allocation" — kept as per-copy CAPACITIES (runs
per owned copy, largest first), never a run sum, so pool-backed
builds size against the copies that actually exist
(`copy_bound_sizes`' walk inlined into the pure layer: one job per
touched BPC, clamped by the product's build maxProductionLimit and
the BPC's licensed runs, partially consumed BPCs banking their
residual). Deliberately NOT source-scoped: the counted/buffer split
governs the MATERIAL requirement surfaces, never the blueprint pool
— the BPO read (`_original_counts`), the invention-source pool, and
the fresh gate are all owner-scoped, and the manufacturing pool
joins them (a BPC anywhere in the owner scope backs the build; the
division hangar the plan counts is where the stock happens to sit,
and the surfaces SAY so — see below). **The shared-source guard**:
a blueprint type feeding both a manufacturing copyable node and an
invention overlay draws the invention program's claim FIRST (its
demands' own netting claims the pool up to their attempt ceiling),
the manufacturing netting seeing the remainder — the burn walks the
capacities SMALLEST FIRST (one run per attempt; the 1-run BPCs are
invention fodder, the large copies stay whole for build jobs sized
by capacity). **The per-type allocation**: a recurring type's nodes
draw the pool in PHASE order (the earliest phase builds first and
consumes the copies first), each provision reporting `pool_leftover`
as the ledger's remainder. Surfaces — the identification the find
asked for: the copy-plan table gains a **Pool runs** column and the
**pool** verdict badge; the install tile reads "builds from a N-run
BPC — owned stock · stored at {path}" (the sourced copy's live
location — a new `pool_bp_paths` map over the roster's
largest-owned-copy read, never the selected original's path); the
plan detail's node badge adds **"BPC ×N runs — pool-backed"** with
the same sourced-copy path beside the BPO; the Blueprints roster's
original-held rows carry the copies' runs in Best-owned and the
sourced copy's path beneath the selected original's; and the
calculated page's blueprint line reads "pool N BPC runs in stock —
the plan backs from these before copying" (`NodeCalculation.
owned_copy_runs`, None for BPC-only nodes where `bpc_pool_runs`
already carries the sum and the runs-short gate owns its None
semantics). The pinned math never moves — the ME/TE and material
bills stay export-pinned by design; the pool changes only WHICH
blueprint the jobs run against. Nothing for the owner to mark at
campaign creation: the netting is automatic at render, the same
fresh-read philosophy as the fresh gate. Verified live on plan 9
(the copy wave gone, one wave, chain end 5.9h) and test-pinned
(`tests/test_copyplan.py`: the pure rule's five shapes, the
shared-source burn, the persisted-side full/partial provisions, the
four-surface render).

**9e — the profit-vs-throughput slider (M9's closing slice,
2026-12-05, landed as PR #157)**: four settle decisions at pickup, all
as recommended:
the balanced position renders **staged-disabled** per the
Est.-margin-chip precedent (an M14 badge, no link — farming at
below-market rates is capsuleer-bidding territory, and the
9b-recorded rule stands: balanced is a market concern, never an
assignment shape); the control is the **chip row** (Profit / Balanced
/ Throughput, in the milestone's slider order) replacing the
Throughput/Efficiency mode chips in the chain's tools strip — the
chips ARE the slider's ends, one control over one state, native links
with the no-JS fallback and the mode planner-state machinery
unchanged; the pin keeps the **engine vocabulary** (the ends pin as
efficiency/throughput in `build_plans.assignment_mode` and the `mode`
URL param — no migration, every existing plan stays valid; the
balanced value joins when M14 makes it real); and **M9's closure
records land in the slice** (this record, the status flip, the
deferred ledger below). The vocabulary lives as `MODE_LABELS` /
`mode_label` in `app/assignment.py` (efficiency → Profit); the
calculated page renders the middle position as a disabled span with
the M14 badge between the two working links; the detail's pinned line
reads the slider name ("Pinned at export under the Profit
distribution"). **The validation criterion of record — the slider's
two ends demonstrably move the same node's work — is pinned as a
seeded route test** (`test_slider_ends_move_the_same_nodes_work`):
Corp Mate gains the Typhoon's level-3 stand-in gate, so the fixture
carries two registered characters of DIFFERING skills (Industry 5 +
Advanced Industry 5 vs Industry 5 alone), and at qty 1 the Typhoon is
a single-job node whose round-robin cursor arrives odd (the fuel
block's one job plus the CPG's two) — the throughput end deals it to
Corp Mate, the efficiency end concentrates it on Test Pilot: the same
node's work, moved by the control alone. **The live roster cannot
demonstrate the criterion** — every available member, blitzrage
included (the recorded out-of-corp case, 1634367930), carries the
identical Industry 5 + Advanced Industry 5 manufacturing profile, so
the weights are equal (0.68 across the board) and the seeded sheet is
the pin the 9a roster-constraint note anticipated; the live
calculated page renders the control and both ends cleanly (Typhoon
×10 over the default pool, read-only). Two tests riding the surface
suite (the three-position render with the staged-disabled middle, the
ends-move validation); suite 760. **M9's remaining validation
criteria were met by the earlier slices** — slots and required skills
respected per node (9a/9b), the blueprint job-lock (9b's engine +
9c's scheduler cap), the BPC count and run-count sanity with copy
lead time visible (9d), and the remote-install flag (9a slice 2's
never-silently-assigned rule).

**M9's deferred-items ledger (closing the milestone)**: the balanced
position (M14's capsuleer bidding — the slider's middle is
staged-disabled with the vocabulary ready; **superseded 2026-12-16,
#378**: the middle went real as a profit-loss threshold posture —
see the M4 material-rounding entry's extension — while M14's
capsuleer bidding stays its own follow-on); per-stage slider control
(a possible later refinement — one slider for the whole chain in v1,
the 2026-11-18 decision); pipelining (stays open — revisit with
post-M9 evidence from a chain where wave boundaries, not BPO copy
queues, gate the schedule); the five controlled copy installs
extending `COPY_TIME_MPL_FACTORS` whenever they run, with the
reference model's copy goldens regenerating once the curve completes
(reference-session work); and the job-completion notifications'
outbound half (landed with M16's slices 5a/5b, PRs #181/#182 — the
generic-webhook channel).

**Slice 1 — the slot-math data table + ceilings + live occupancy
(built 2026-12-03 on the m9-slice1b-slot-table branch)**: the
skill→slot mapping lands in `app/industry.py` as `SLOT_POOLS` (a
frozen `SlotPool` per family — slot-bonus attribute, granting skill
pair, remote-range skill, base 1 — the `HULL_BONUSES` pattern: a CCP
balance pass is a table edit) with `ACTIVITY_SLOT_POOLS` mapping
synced-job ESI activity ids to pools (both reaction ids 9 and 11;
every id in `ACTIVITY_LABELS` covered, test-pinned so a new activity
can never silently drop occupancy). The reads: `slot_ceilings`
(pure, from active skill levels — base 1 plus one slot per granting
level; sheetless characters read base, never error),
`remote_range_jumps` (pure, 5/level capped 25, level 0 same-system),
`slot_occupancy` (grouped by installer × pool over
`ACTIVE_JOB_STATUSES` — active/paused/ready; job slots are always
the installer's, so corp-owned jobs count against the installing
character and no owner filter applies), and the `character_slots`
orchestrator returning per-character × pool `SlotBudget`s (ceiling,
occupied, `available` floored at 0 — the skill-extraction edge).
Eleven golden tests (`tests/test_slot_math.py`): the verbatim
dogma-pinned table, the live pool profile (10/10/10), base-1 and
true-max-11, remote ranges, per-status activity grouping, the
unmapped-activity and empty-roster edges, and the end-to-end budget
including over-subscription. Live-validated on the dev roster:
10/10/10 ceilings at zero occupancy, remote ranges Octavia 20/15/15
· schlepzrage 20/20/20 · theblitzrage I 20/20/15 — exactly the
pickup's hand-verified values. **Flagged for 9c (not this slice)**:
`planner.py`'s M4 pin "reactions are absent (no skill reduces them)"
is wrong — the Reactions skill (45746, dogma 2660
`reactionTimeBonus` −4%/level, ×0.80 live) applies, proven by the
1.368h/run live close; the correction changes schedule math and its
goldens (chain-plan node times, the ladder's reference-mirroring
basis), so it lands with 9c's golden re-derivation at live inputs.

**Slice 2 — the eligibility layer (built 2026-12-03 on the
m9-slice2-eligibility branch)**: who can install what, and from
where. Two data-layer decisions settled at slice start: the
remote-range substrate is built in full now (**the SDE mirror gains
`mapSolarSystems` + `mapSolarSystemJumps`** — verbatim mirror rule,
re-imported at the current release: 8,490 systems, 13,982 symmetric
system-pair edges; NOT `mapJumps`, which pairs stargates, not
systems — the dump-shape discovery of the slice — and each
character's current system persists via a new scope-gated
`char-location` sync kind on the per-character pass, the
esi-location scope already registered and held), and the roster flag
is an **opt-out defaulting on** (today every rostered character is
offered; the toggle is the exclusion for alts — migration 0024 adds
`characters.available_for_assignment` + `current_system_id`). The
engine, `app/assignment.py` (the module 9b's assignment engine
grows in): `skill_gaps` (pure — the skills_json gate shape against
active levels, the underleveled-holder state distinct from
no-holder), `RemoteReach` (same-system / in-range / out-of-range /
location-unknown / unreachable — the flag vocabulary), and the
`assignment_eligibility` orchestrator (per character: gaps, slot
budgets from slice 1, the roster flag, corp membership against the
plan's corporation, and remote reach per facility system keyed by
slot pool — one BFS per distinct facility system). **The
never-silently-assigned pin is test-enforced**: corp membership and
remote reach carry flags, never gates — `qualifies()` checks skills,
the roster flag, and a free slot in the named pool; an
out-of-range character still qualifies, the surface decides. Map
reads in `app/industry.py`: `system_names`, `jump_distances` (BFS,
undirected over the system-jump edges, None = unreachable — wormhole
space is absent from the table). The roster surface: an Assignment
meta line + a toggle icon button per card (the set-main pattern).
Thirteen new tests (9 in `tests/test_assignment.py`, the
location-sync and toggle routes extending the character-data and
main-character files, the fake dump gaining the map tables).
Dev DB: migration 0024 applied; mirror re-imported with the map
tables. **The review round (2026-12-04, owner directions)**: the
toggle icon names the STATE (revised after seeing the action-named
glyph live) — green check while available, red slash while excluded,
colored at rest (`.assignment-toggle[data-available]`; the title
still names the click's action); and **the sluggish toggle was
diagnosed and fixed**: the flip itself is a ~15ms write, but the
native POST's 303 re-renders the whole roster, whose per-card live
ESI metadata (wallet/location/training, ETag fresh-windows) costs
seconds once the window expires (measured: 3.4s cold render, 49ms
warm, 15ms POST with redirects off) — the fetch path
(`roster.js` + `X-Requested-With`) now returns JSON and updates the
card in place, the native POST staying as the no-JS fallback.
Fetch toggles measure 15–22ms after idle.

**Slice 3 — the asset_names companion (built 2026-12-04 on the
m9-slice3-asset-names branch)**: container custom names, closing 9a.
`ESIClient.post` is `post_public`'s authenticated twin (the
`get`/`get_public` pairing, over a shared `_post_core`: token, limiter,
rate-limit telemetry — never-ride-limits covers POSTs — no ETag cache,
no retry loop; callers own degradation). The pass itself,
`_sync_asset_names` in `app/esi/assets.py`, rides both asset snapshot
replaces (each character's own, and the corp's with the main's token)
as a best-effort leg after the snapshot write — a failed name fetch
keeps the previous names (the `AssetName` design; zero consumers until
9b/9c's install lists join `Asset.location_id`/`parent_location_id` =
container item_id, the station-container bucketing note). Candidates
are singleton items of the container families — `RENAMABLE_GROUPS`,
the four SDE groups (Cargo Container, Secure Cargo Container, Audit
Log Secure Container — the 2026 SDE release folded the station
container types into it — Freight Container), matched by group name
through the universe mirror (the `HULL_BONUSES` pattern: a CCP group
reshuffle is a table edit; unresolved types drop out until the
resolver lands them). **Ships stay out of scope deliberately**: every
held ship is a singleton candidate and unnamed ones outnumber named
ones enough to burn the fallback budget every pass. The wholesale-404
gotcha (PR #52): a batch containing any never-named id fails whole
with "Invalid IDs in the request" — the pass falls back per item,
capped at 25 requests per pass (the error-budget discipline: every 404
counts), memoizing never-named ids in-process so steady state asks
only about ids that answer (the trade-off: a memoized id renamed
in-game goes stale until process restart). Names orphaned by a fresh
snapshot are pruned regardless of fetch outcome (items no longer held
can never join anything); names are free text persisted verbatim.
Eight tests (`tests/test_asset_names.py`): the client POST contract,
candidate filtering (stacked, ship, and unresolved-type items never
asked), the fallback + memo, the cap, prune-vs-keep, and the corp
variant. Live-validated on the dev deployment: 27 names across three
characters spanning all four families, verbatim free text (one
container's name is the empty string), and steady state is exactly one
request per character per pass with zero 404s — every held singleton
container is custom-named, so the fallback path is soak-covered by the
tests alone. Corp side: no containers held today, so no corp rows yet.

**9b slice 1 — the pure allocation engine (built 2026-12-04 on the
m9-9b-allocation branch)**: the suggested split of a chain's jobs
across participating capsuleers, in `app/assignment.py` beside the
eligibility layer. **Two settle decisions at slice start**: the
engine owns job sizing (the v2 reference rule — slot-bound activities
fill the eligible pool in one wave: k = min(maxProductionLimit,
⌈runs/pool⌉), jobs = ⌈runs/k⌉; the reaction pool is BPO-bound:
jobs = min(blueprints held, runs)), and the efficiency mode is
per-node weights (weight = 1 ÷ skill time multiplier, largest-remainder
apportionment, sized jobs chunk-taken in weight order — the fastest
builder takes the largest jobs). Modes: `throughput` (the baseline —
even-split round-robin, one dealing cursor through the chain so
remainders spread) and `efficiency` (9e's slider ends; "balanced" is
a market concern, never an assignment shape). Manufacturing stays
slot-bound even when few blueprints are held — the copy layer (9d)
provisions BPCs against the suggestion; blueprint counts are read
from the synced table (the plan corporation's plus the participants'
holdings; every row = one concurrent job), never assumed
per-character. Per-node eligibility is skills + the roster flag
(slice 2's never-silently-assigned rule carries); unassigned nodes
surface, never drop. The orchestrator `suggest_allocation` reads
active skills (weights and gates), slot ceilings (the pool), and the
blueprint counts; `allocate` is pure over `AssignmentNode`s —
constructible from both a live ChainNode and a persisted plan node
(slice 2's surface picks its substrate). Reaction times read flat
1.0 until 9c's correction (the recorded riding item — weights are
uniform on the live roster anyway). Eleven tests
(`tests/test_allocation.py`), anchored by **the Typhoon ×100 spread
re-derived at live inputs**: 212 jobs — mfg 67/67/65 jobs at
2,646/2,648/2,639 runs (near-identical loads, the anchor's finding),
reaction 4/4/5 jobs at 876/1,062/775 runs (runs honestly uneven —
the reference's even ~904 came from modeling reactions as copyable;
the BPO-bound correction is the point), AIPS 30 jobs dealt
1,667/1,667/1,666, a 625-run formula at 2 originals = two jobs
313+312 on two characters. **Live-validated**: the same ×100 node
inputs over the real pool (schlepzrage, Octavia Arbitrage,
theblitzrage I) reproduce the golden exactly — live 10/10/10
ceilings, 2 originals per formula and 1 Oxy-Organic Solvents read
from the synced blueprints table.

**9b slice 2 — the user-editable assignment surface (built 2026-12-04
on the m9-9b-surface branch)**: the suggestion rendered and editable
before export. **Two settle decisions at slice start, both as
recommended**: the tuned assignments **persist at export** (migration
0025: `build_plans.assignment_mode` + `build_plan_assignments` — one
row per node × character with jobs, runs, and the run-size mix, so
the plan of record says who builds what and 9c's install lists read
it directly; the plan detail renders them pinned and read-only, a
Re-run re-derives the whole set), and the edit mechanics are
**per-node character chips** plus the plan-level mode control
(Throughput / Efficiency) — toggling a chip re-deals that node's jobs
among the included characters; pinning a node to one character =
excluding the rest. The state is URL params (`mode`, one `deal` param
per exclusion, `type_id.phase-character_id`) riding the established
planner-state machinery: the chips' native hrefs are the no-JS
fallback, `assignment.js` + the `GET /planner/allocation` fragment
route swap the section in place (pushState + the export form's hidden
mode/deal inputs updated), and the export POST carries the same pairs
into the snapshot. The section sits on the calculated plan page after
Time, and on the plan detail (both draft and active — a pinned fact,
not a plan-time computation). Eligibility flags compose slice 2's
vocabulary on the chips: an out-of-corp participant carries the
distribution-step marker, an out-of-range or unlocated one their
remote verdict — flags, never gates (the never-silently-assigned
rule); ineligible characters render inert chips with their gap count.
The engine grew `exclusions` (per-node, keyed by the (type, phase)
node unit) and `chain_assignment_nodes` (a ChainResult → engine-nodes
builder sharing chain_plan's activity-skills read). Eight tests in
`tests/test_assignment_surface.py` (state parsing, the section, the
native-link re-deal, the fragment JSON, the out-of-corp flag, the
export snapshot, the pinned detail) plus two exclusion tests in
`tests/test_allocation.py`; the planner fixtures gained the mirrored
map tables (the eligibility read needs them on every plan-page
render). **Fixture discovery of record**: the miniature chain's
corp-mate fails the Typhoon's level-3 stand-in gate — the exclusion
tests ride the CPG node, the one both pool members gate onto.

**The review round (2026-12-04, owner-caught live, both fixed with
regression tests)**: (1) **the export crashed** — migration 0025
initially omitted the TimestampMixin's `created_at`/`updated_at`
columns (and typed `plan_id` BigInteger where the model reads
Integer): every hermetic test passed because the fixtures build
their schema from the MODELS, never the migrations — the drift class
only fires on the migration-built live DB. Fixed in the migration
(the dev DB downgraded/re-upgraded; the crashed export's transaction
had rolled back, so nothing was lost), and pinned by a new
**migration-vs-model parity test** (`tests/test_migrations.py`:
runs the real alembic chain against a scratch SQLite database and
compares every table's columns at SQLite type affinity — it caught
the BigInteger drift immediately; defaults compare loose, migrations
carry server defaults for in-place adds). (2) **the Market panel's
raw rows rendered `#<id>`** — a pre-existing M10 gap (RawGapCost
carries no name; the panel hardcoded the placeholder), exposed while
reviewing the new section: the raw rows now join the chain
terminators' names (one stale test assumption corrected — the
covered ice product was "hidden" on the gaps-only page only because
its Market-panel row was nameless).

**9c slice 1 — the scheduler core (built 2026-12-04 on the
m9-9c-scheduler branch)**: when the assigned jobs install — the
time-placement twin of the assignment engine's who. **Three settle
decisions at slice start**: waves are **computed on render** from the
pinned assignments (the owner's call, as recommended — a pure
function of `build_plan_assignments` + node times + slot budgets +
the window, so they stay consistent as the synced world drifts; no
snapshot table, no migration — a Re-run re-derives everything
anyway); the **manufacturing time decomposition flag stands** (the
scheduler consumes chain_plan's node times whatever basis produced
them; the rig-tier pin waits for a controlled live install); and the
scheduler lives in a **new module, `app/scheduler.py`** (assignment's
who and the scheduler's when are separate concerns, mirroring the
reference's model()/schedule() split). The pure core, `schedule_waves`:
**serial phases in v1** (the pickup pin — pipelining stays open), a
phase's installs at **window boundaries** (phases snap up to the 6h
grid; dead zones emerge as the gaps), per-character FIFO queues in
dealt order installing as **slot budgets** allow at each grid point,
completions freeing slots at their **exact end times** (a job running
past a boundary holds its slot — the golden's phase-4 waves land at
882/906/912, not 882/888/894), and the **blueprint job-lock**
enforced per node across characters (the engine's dealt count IS the
lock; the cap keeps hand-amended inputs honest). Jobs with no pool or
no budget surface on `unscheduled`, never dropped, never hanging the
loop. Outputs: `Wave` (one grid point's install batch, globally
numbered — the pager's W1..Wn), per-character `install_lists` in
install order (the install-next source), and `PhaseSpan`s with
segment shares + per-wave job counts (the wave bar's decomposition).
`NodeCalculation` gained `per_run_seconds` (one run at the facility,
un-skilled — each assignee's multiplier applies at their own jobs;
default 0 on the export's snapshot-rebuild path, which carries no
time basis). The builders: `allocation_jobs` (calculated side —
ChainAllocation × per-run × multipliers) and the orchestrators
`schedule_chain` / `schedule_plan` (the persisted side re-derives
per-run time from the SDE mirror + the export's pinned facility
facts, durations at the participants' CURRENT skills and live slot
budgets — computed-on-render's whole point; purchased nodes drop out
of the calendar).

**The riding Reactions-skill correction landed here** (the M4 pin
"reactions are absent" was wrong): Reactions 45746, dogma 2660
`reactionTimeBonus` −4%/level (×0.80 live), added to
`ACTIVITY_SKILL_MAPPING` — closing 3.0h × 0.80 × 0.75 Tatara × 0.76
T2 rig = **1.368h/run** on the clean 1-run live jobs. The blast
radius moved together: chain_plan's reaction node times, the
bpo_ladder's time basis (reaction runs now skill-multiplied too,
`rxn_multiplier` beside `mfg_multiplier`), the assignment engine's
reaction weights (uniform on the live roster — every member holds
Reactions 5), and the reference re-derivation. **The Typhoon ×100
time-balanced model is golden-re-derived at live inputs**
(`reference/timeline_model.py` now reads live slot ceilings, the
synced per-formula BPO counts, and the live-closed reaction facility
factors; TYPHOON-CHAIN.md's v2 section, timelines, horizon, and BPO
ladder regenerated): pool 30 slots, reaction concurrency 2 per
formula (1 Oxy-Organic Solvents), reactions 1.368h/run, mfg 0.68 —
**the 625-run formulas at 2-BPO concurrency read 313 × 1.368h =
428.2h ≈ 17.8d per reaction phase** (the pickup's hand-preview,
exact); the chain ends 87.7d pure-copy (the AIPS copy queue remains
the critical path); the reaction phases finish 46.8d early (the
corrections partly cancel — faster per run, fewer concurrent jobs);
the copy÷reaction-line ratio widened 1.6 → 2.3 (reactions sped up,
the copy queue didn't), moving the second-AIPS-BPO trigger to
N ≈ 2 and re-rating the ladder rungs 0.88 / 0.46 / 0.25 d/N.

Twelve tests (`tests/test_scheduler.py`): the pure semantics (pool
spill to later waves, slots held past boundaries, the job-lock, grid
snapping with dead zones, install lists, unschedulable surfacing),
the **Typhoon ×100 golden waves** (the 9b golden spread placed on the
calendar: waves 3/1/1/3/1, reaction phases spanning 428.184h, the
phase-4 slot-blocking, install lists 71/71/70), the builder, and
both orchestrators. Suite stands at 654. **Live-validated on the dev
deployment**: the roster has grown to eight since pickup (four new
sheetless members at base ceilings — live reality, surfaced
correctly), 42 waves / 313 jobs, reaction phases one wave each, zero
unscheduled; the divergences from the reference goldens all trace to
live inputs — the corp's researched BPOs (ME shrinks runs: Carbon
Fiber 481 vs the raw 625; TE shrinks per-run: ~1.46h vs 1.368h) and
copies staying unscheduled until 9d (build-only chain end 42.1d vs
the reference's copy-gated 87.7d). **Flagged for slice 2**: the
surfaces — the real wave bar (the now-line invariant, data tones),
wave paging with the Early start control, and the per-character
install lists, inside the collapsible-section layout and the chip
vocabulary. (The NULL station_id riding finding and the SQLite WAL
hardening that the same day fixed a live roster crash landed as their
own operational PR — see the M15 section's operational-hardening
note; the roster's availability toggles were applied live by exact
ids at the owner's direction, the five non-blitz-and-blitz-holdings
characters off.)

**9c slice 2 — the wave surfaces (built 2026-12-04 on the
m9-9c-surfaces branch)**: the scheduler's output on both plan surfaces
— the plan detail's bar stops being illustrative and renders the real
decomposition, wave paging goes real, and the per-character install
lists render from the pinned assignments. **Four settle decisions at
slice start, all as recommended**: (1) the **now-line anchors on
`activated_at`** — the plan activates when its first job installs,
which is wave 1 at hour 0, so wall-clock elapsed since activation IS
the schedule's now (drafts read day 0; drift between the model and
actually-installed jobs shows as the now-line running past or ahead of
the wave fills — the information the bar should surface); (2) the **6h
window is a persisted plan parameter** (migration 0026,
`build_plans.window_hours` server-default 6 — the assignment_mode
precedent: a `win` URL param on the calculated page's chip row, only
non-default values serializing, riding the export so the plan of
record's wave grid is a fact of the plan, not of the viewer;
`schedule_plan` reads the pinned column, the argument overrides for
what-ifs); (3) **early start is derived, never a control** — a future
wave's job whose node the refresh materialized ready reads *eligible
for early start*, a node already running reads *pre-started* (the sync
saw the install); the mockup's button predates the correlation
machinery and is dropped — the in-game install IS the action; (4)
**purchases renumber honestly** — the M6 amend rule stands, the
schedule re-derives on render, and the pager (view-only `wave` URL
state) defaults to the time-anchored current wave so a stale page
number lands on the current wave after a re-derivation, never a
dangling reference. The surfaces, `app/wave_views.py` (the
presentation twin of scheduler.py) + the shared `_waves.html` macros:
the **wave bar** above the sections on both pages (phase segments
sized by their share of the chain end, hatched dead zones in the gaps,
the containing segment filled to now, the now-line — the fill edge and
the now-line coincide by construction, both derived from one now
against one timeline; a now inside a dead zone renders no current
segment), the **Wave installs section** (the `‹ Wave ## ›` pager with
the current wave default and past/current/future meta, per-character
install cards — the paged wave's job tiles grouped by slot pool with
live budget lines from `character_slots`, the next-up queue from the
install lists showing next/then/+N, the derived early-start states,
and the unschedulable surfaced with honest reasons: no pool, no free
slot, or not a plan participant), and the **window chips** on the
calculated page (4/6/8/12 h, the mode-control precedent). The 9b fetch
path grew with it: the allocation fragment re-derives the wave
surfaces and returns them as their own HTML, so a chip re-deal swaps
the bar and section in place — the schedule shown is always the deal
shown. Purchased nodes drop out of the calendar (slice 1's filter) and
pre-9b plans — no assignment rows — render no wave surfaces at all,
computed-on-render's honest empty state. **One deliberate mockup
deviation, flagged for review**: the bar segments at PHASE
granularity, not the mockups' W1..Wn — the reference's illustration
was the one-wave-per-phase case, and a live plan's reaction phases
span many waves (the live ×100 reads 42), so the phase spans carry the
wave counts in their titles and the pager owns wave granularity; the
legend renders as a native `<details>` under the bar (no JS), and the
next-up queue is a list under a card's tiles rather than inside idle
slot tiles. Twenty-three tests (`tests/test_wave_surface.py`): the
pure builders (segments/dead zones/shares, the now-line-fill
coincidence, the dead-zone now, current-wave derivation, pager
clamping and ride-along, cards and queue tails, the derived
early-start states, unscheduled reasons, the empty state), the window
parameter (state serialization, export persistence, the 8h-grid golden
over `schedule_chain`, `schedule_plan` at the pinned window), and both
routes (the calculated page's sections and chips, the fragment's wave
payload, the detail's real waves, the activation-anchored now-line at
a hand-derivable schedule, paging, the empty pre-9b plan, the derived
early-start states live). Suite stands at 686. **Live-validated read-only
on the dev deployment**: the calculated path over the real pool
(Typhoon ×100, three available characters) reads 217 jobs / 8 waves /
4.7d at the registry defaults with clean dead zones and 10/10 live
budgets, and the fill-edge/now-line coincidence closes exactly; every
existing dev plan is a pre-9b export, so the detail's empty state is
what renders until one is re-exported (migration 0026 backfilled
`window_hours` 6 across all six — the plans listing confirms).

**The review round (2026-12-04, owner directions, all landed)**: (1)
**the now-line re-anchors at each phase's observed start** —
`anchored_now_hours` (wave_views) maps wall clock to schedule hours
PIECEWISE: 1:1 from `activated_at`, then 1:1 from each phase's
earliest correlated job start, so a phase that began late shifts the
timeline after it instead of the line sliding linearly along the
model (a missed phase start reads as the line running into the next
phase's span; a later phase's observation can never run the clock
backwards; phases with no observation inherit the previous anchor).
(2) **the plan detail's Job allocation section dropped** (the owner's
duplication call, as recommended): the phase tree and the install
cards carry the who-builds-what, so what survives moves into the Wave
installs section — the distribution mode in the meta line and an
unassigned table (nodes with no eligible builder at export never
wave); unassigned surfaces only when the export ran the assignment
engine at all (assignment rows exist — a pre-9b plan has no rows
because it predates the engine, never because nobody was eligible).
The calculated page keeps both sections: the allocation chips are the
editing surface. (3) The wave legend moved down (the now-caption
overlapped the tab). (4) The drop-panels size to their content
(`width: max-content` — the cost-basis options' descriptive text was
wrapping hard at the 18rem floor). (5) The Time sections' meta lines
now name the solo-serial reading ("one character building alone,
never the distributed timeline") and point at the wave bar for the
plan's wall time — the two numbers can no longer be mistaken for each
other. Test discovery of record: a correlated ACTIVE job on the
fixture's budget-1 character eats the reaction slot at the
computed-on-render occupancy read, shrinking the schedule — the
re-anchor test's observed job is DELIVERED (a delivered job holds no
slot). Suite 688.

**The second review round (2026-12-04, owner directions, all landed)**:
(1) the wave bar's terminal **"100%" dropped** (it crowded the last
phase label) and the now-caption reads the **day alone** ("day 1.6",
no "now" prefix — the yellow dashed line says now, and the bare label
keeps the left-edge caption clear of the sidebar). (2) **The overview
tile carries the wall time**: "Wall time, wave-scheduled · the plan as
designed" — the wave schedule's chain end (participants + waves at
current skills and live slots), replacing the solo-serial chain time
as the headline number on both plan surfaces; a plan with no
assignment to schedule keeps the labeled "Chain time, serial"
fallback. (3) **The drop-panels hardened for wide font renderings**:
options render one line (`white-space: nowrap`, so the panel's
max-content sizing is exact — a wider font widens the panel instead
of wrapping the row) and the cap rose to 40rem (the buy-order input
row was still wrapping at the 32rem cap on the owner's rendering;
verified by headless-Chrome measurement under simulated wide glyphs).
(4) **The dead-time question answered, no code needed**: starting the
next phase inside a dead zone does NOT confuse the system — the
schedule is a model computed on render (nothing persisted to drift),
the early install arrives via job correlation, the round-1 re-anchor
mechanism maps the timeline from the phase's OBSERVED start (an early
start reads as the now-line sitting ahead in the next phase's span —
the mirror of the late read), the future wave's tiles read
pre-started, and the early job's slot occupancy rides the
computed-on-render budgets so the re-derivation accounts for it; wave
renumbering after the re-derivation lands on the current-wave default
(the settled pager rule). (5) **Plan job-completion notifications
added to TODO** (the owner's direction): the nudge that a window's
deliveries landed so the next installs go in — data basis exists (the
refresh tick's correlation + the wave schedule's install lists);
pickup calls are the delivery channel, per-character vs per-plan
scoping, and the quiet rules. Suite 688.

**The ordering round (2026-12-04, owner direction)**: the plan detail's
sections reordered as the EXECUTION story — Reverse chain (what's being
built, live states) → **Wave installs** (what to install now and next —
moved up beside the chain, open by default: the working section)
→ Raw materials — acquisition (what still needs acquiring; stepped
back to closed, its count line still informing) → the draft-only
support sections (Required blueprints, Time) → Market → LP. The wave
bar stays above the sections. The calculated page keeps its
planning-story order (allocation editing before its schedule preview)
— there is nothing executing there yet. The section-order and defaults
are test-pinned.

**The planner workflow review (2026-12-04, owner direction — both
planning pages reordered against their stated stories)**: the ENTRY
page (`/planner`) tells the feasibility story — **1 · Find a target →
2 · Target build → 3 · Requirements** (the three tiers, MOVED UP ahead
of the setup controls, with the owned-copies table folded in as its
final sub-block: what the target takes, what's missing, what the pool
holds) **→ 4 · Plan setup** (participants, facilities, sell-side
market, material sources — the editable planning inputs, one card) →
Calculate. The tiers lead because the page's job is "does this target
make sense, and what would we need" — the setup controls follow. The
CALCULATED page (`/planner/plan`) tells the tuning story: tiles and
the wave bar, a new **plan-setup summary line** under the tiles
(facilities, participants, material sources, and market in one read —
the owner's "understanding build locations, participants, sources
before committing"; the entry is one click away for adjustments — this
filled a real gap: the page never surfaced its own planning inputs),
then Reverse chain → Invention plan → **Time** (participants
eligibility, moved up to explain the chips that follow) → **Job
allocation → Wave installs** (the deal and its schedule, the editable
surfaces) → Raw materials → Required blueprints → Market → LP.
Defaults unchanged there (chain + acquisition open — the page is
visited once per plan, not worked daily like the detail's waves).
Both orders are test-pinned. **Flagged, not built**: the entry page
carries no aggregate input-COST readout (BPC contract peeks aside, the
"does it make sense" number is the calculated page's Market panel
after Calculate — a from-zero estimate at entry would need the market
math pre-calculation), and skill-gap surfacing at entry is
target-gate-only (per-node gaps and training recommendations are the
capability report's / M13's).

**The workflow-bar round (2026-12-04, owner directions, both landed)**:
(1) the **planning-journey position bar** — `‹_workflow_bar.html›`'s
macro, hollow dots joined by lines with the current position filled
cyan and a one-line readout at the right end: *Planner → Build plan →
Plan of record*. It rides the entry page (position 1, "find a target,
review its requirements, set the plan setup") and the calculated page
(position 2, "tune the deal and schedule, then Render plan"); the
rendered plan deliberately carries none — it IS the final position,
and a Re-run/Branch simply re-enters the journey at the page it lands
on. `aria-current="step"` marks the position for assistive tech.
(2) the **facility field hints split to two lines by design**
(identity · security on the first, rigs · tax on the second) — the
single-line hint sat right at the grid column's edge and crammed on
wider font renderings; the deliberate break keeps every line
comfortably short at any column width (verified by headless-Chrome
measurement at narrow and wide viewports). Suite 688.

**The deal-fold round (2026-12-04, owner direction — the calculated
page's final shape)**: the **Job allocation section dissolved into the
Reverse chain's node rows** — each node row's second line is the deal
(the per-node character chips, the dealt assignment lines, and the
unassigned badge for nodes no eligible builder covers), the
**distribution mode chips and a live wall-time readout** sit in the
chain's tools strip beside Collapse all (flipping Throughput /
Efficiency shows the new wall time beside the control), and the
**per-character rollup moved into the participants table** (retitled
Time → Participants on both plan surfaces; mfg/reaction jobs · runs
columns beside the eligibility reads). The chips are plain native
links riding planner.js's existing in-main swap — same page, kept
scroll, the unsaved-plan guard passes same-pathname links — so every
re-deal re-renders the whole page state and the wall-time tile, the
Participants loads, and the export form always agree; the special-
purpose allocation fragment route, `_allocation_section.html`, and
`assignment.js` are deleted. **The Wave installs section left the
calculated page** (rendered-plan-only — the owner's call: install
cards are execution output), while **the wave bar STAYS as tuning
feedback** with the window chips in its header, gaining a **24h chip**
for once-a-day logins (WINDOW_CHOICES 4/6/8/12/24). Test discovery of
record: the old out-of-corp chip-flag assertion matched the deleted
section's help text, never a rendered flag (the fixture's out-of-corp
character fails every node gate, so their chip renders inert) — the
flag precedence is now pinned at the unit level
(`test_assignment_flag_precedence`) and the route test asserts the
honest rendered vocabulary. **The scale guard rode the same round**
(the owner's busyness concern): the chips that ARE the deal stay
inline, but the participants NOT in a node's split (excluded or
ineligible) collapse behind a native **"+N more" disclosure** past an
inline threshold of three (`INLINE_OTHER_CHIPS` in the planner routes;
the assigned set is naturally bounded by the node's job count, the
not-assigned set grows with the roster) — a large roster never wraps
every node row into walls of chips, and small pools render exactly as
before. **The bar-legibility round rode it** (the owner's catch, at
Caracal Navy Issue ×3 / 4h windows — a chain whose phases are each
shorter than one window, so dead zones own 80% of the timeline and
phase 1 renders 0.95% wide): (1) **tick labels center under their
segments** — a hairline phase's nowrap label used to overflow
rightward over the dead zone's tick, so "P1" read as the dead segment
beside it (the hover confusion); (2) the **phase tint rose 0.07 →
0.12** — against the app's dark background the mockup's faint cyan
vanished beside the strong dead-zone hatch, so phases didn't read as
filled blocks; (3) the **legend's current swatch carries the partial
fill** — the mockup's own documented seg-fill reuse, never implemented
— so current reads distinct from ahead (on the calculated page
nothing is ever current at day 0; the vocabulary matters on the
detail). The proportional widths are untouched — a min-width fudge
would break the now-line/fill-edge coincidence. **The continuous
window rode it** (the owner's short-build direction): **`win=0` is the
continuous mode** — no login grid, installs go in the moment slots
free. The scheduler's placement advances completion-event to
completion-event instead of window-boundary to window-boundary
(`_snap_up` passes through, the tick advance jumps to the next freeing
end time; a remaining queue is always blocked by a running job so the
event always exists), phases start exactly where the previous ended
(zero dead zones), and the wall time collapses to the work itself —
the CNI ×3 case that prompted it reads 14.27h at 4h windows vs
**3.25h continuous** (7.6h of window-waiting gone). The chip row gains
the **continuous** chip (labeled, never "0 h"; per-chip hovers
explain the semantics), the bar title reads "continuous",
`parse_window_hours` accepts 0–48, and the falsy-zero trap is fixed
and pinned (`plan.window_hours or default` read 6 for a persisted 0 —
`schedule_plan` now checks None explicitly). Waves become event
batches (more of them, each smaller). **The readouts round rode it**
(owner directions): (1) **Est. ISK per wall-hour** — a summary tile on
both plan surfaces (the calculated page's from-zero profit ÷ the
wave-scheduled wall time; the rendered plan's running estimate ÷ its
wall time — each page's own profit semantics), green/pink by sign,
"waiting on prices or a schedule" when either input is missing; (2)
the **wall-time tile carries the work/dead split** ("Wall time,
wave-scheduled — work 3.3 h + dead 0 d · target job …", dead = the
inter-phase gaps, zero in continuous mode) with the split also in the
tuning strip readout's hover; (3) the **wave bar's phase separators
fixed** (the owner's clarified catch): they were 1px of BACKGROUND
color, invisible wherever same-tint segments sat adjacent — worst in
continuous mode, where no dead zones break the phases up and the bar
read as one block — now the track border's own muted tone (--faint).
**The profit-semantics correction rode it** (the owner's 2026-12-04
call, SUPERSEDING M10's shortfall-counted running estimate — not
counting materials already held inflated the estimate; found live on
the CNI plan: 17M Tritanium and 43M Pyerite on hand hid ~35M of input
value against a 119.7M sell): `ChainEconomics` gains
`raw_total_cost`/`input_total_cost` (every raw requirement at FULL
need — only the raw loop was ever stock-affected, so both numbers come
out of one walk) and **the profit counts the TOTAL bill** — sell −
total inputs − install (the percentile range too). The detail's Market
panel shows BOTH: "Input cost, remaining" (the stock-credited
shopping read, what's still to acquire — the old number, now named)
and "Input cost, total" (the from-zero bill, which the profit counts);
the panel meta and totals line spell the equation. The calculated
page is unchanged in effect (its walk was already from-zero, so
remaining == total there). The burn-down ledger remains M16's — what
we hold reconciles against the books there. Suite 690. **The
verdict-chip height fix closed the round** (the owner's catch, plan
8's Dysporite — the locked Purchase chip on an unnecessary row
rendered 32px against the stage-chip's 21): the chip-vocabulary round
introduced `.verdict-chip` without joining the chip-scale
`height: auto` opt-out from the global `button { height: 2rem }`
control-height rule — one list entry, and the Market panel's doubled
verdict chips fixed with it. Found by measurement (the
crafted-session headless harness — the computed-style diff isolated
the global rule; the first theory, Chrome's inline-block button
strut, was wrong and reverted). Suite 690.

**The lifecycle variant, slice 1 — the boundary events (built
2026-12-04 on the m9-lifecycle-slice1 branch)**: the M6-deferred
active-plan slice, picked up as M9's tail rider per the recorded
pickup decision (the wave output it consumes just landed; plans 7/8
are executing live; boundary triggers are threshold crossings on a
re-derived schedule, so 9d landing later shifts boundaries without
invalidating the trigger design). **Two settle decisions at slice
start, both as recommended**: ONE boundary event drives every
consumer — the notification nudge, the sell re-check reading, and
(slice 2's) the retry re-arm — and the notification rides IN this
slice as an in-app first cut (no outbound channel exists today;
email/Discord/Slack stays a later pickup). The scope pin that
survived the profit-semantics supersession: the estimate counts the
TOTAL bill — input-cost burn-down as purchases clear is NOT here
(wallet reconciliation is M16's ledger); what's in is sell re-checks
at wave boundaries, the settled-verdicts ledger, the retry-loop
re-arm (slice 2), and the notifications. **The boundary semantics
against computed-on-render waves**: no snapshot, no persisted "wave
N fired" row — the trigger is a threshold crossing of the REFRESHED
WORLD against the DERIVED SCHEDULE (`app/lifecycle.py`'s `landed_waves`:
a wave's deliveries have landed when the materialized node delivery
covers every job installed through the wave, cumulative runs ×
products-per-run — the cumulative rule means an undelivered earlier
node blocks later waves from reading landed, which is what the
next-installs nudge claims). The pass rides the refresh tick's
per-plan transaction (the tick's sixth step, `prior_status` captured
before the refresh so the completion notice fires on the
active→complete TRANSITION, never retroactively for plans that
completed before the variant landed). **Quiet rules** (the TODO
item's recorded pickup calls): one notification per plan per landed
wave — the unique constraint IS the rule — only the LATEST landed
wave notifies when several land between ticks (never historical
noise), and wave renumbering after a re-derivation can only
re-notify a number, never duplicate one. **The surfaces**:
migration 0027 (`build_plan_notifications` + `build_plan_market_readings`);
the notification boxes on the plan detail (the maintenance-banner's
advisory yellow, static scaffolding with payload slots — the wave,
its job count, whose jobs they were, the next install point — and a
per-box dismiss icon button whose POST marks `read_at`, the facts
staying queryable); the unread-count badge on the plans listing;
**the sell re-check** — the at-calculation pin written at export
(`record_calculation_reading` after the synchronous refresh, so the
pin's availability basis matches the detail's day-0 running
estimate) and the boundary reading riding each event (the same
`_plan_economics` walk the Market panel runs, nothing written when
nothing prices — an all-NULL reading is noise); the Market panel's
sell tile carries the drift against the pin ("since calculation:
±N%"), the profit tile the pin and **the next re-check** (the first
unlanded wave's delivery, the same delivered-vs-scheduled
derivation); **the settled-verdicts ledger** — the verdict table
lists OPEN decisions only, a build-verdict row retiring when its
jobs install (running reads the observed start, delivered the
observed end, both as day-labels from activation), a purchase row
when the commodity sits in the pool, the settled rows rolling into
the "Settled since calculation" line below the table instead of
disappearing (render-derived, never persisted — the mockup's
retirement rule; the wallet-priced "arriving day N" facts are M16's).
Nineteen tests (`tests/test_lifecycle.py`): the pure derivation
(cumulative runs, the landed threshold in product units, the
blocking rule, next-recheck), the pass (the nudge's payload, the
dedupe, the latest-wave-only quiet rule, the draft skip, the
completion transition once), the readings (the boundary write when
prices exist, nothing when they don't, the export pin), and the
surfaces (render + dismiss, the completion notice, the listing
badge, the grouped counts, the drift clauses, the degrade
convention, the ledger's retirement facts, the settled line, and the
live-found capped threshold — plan 8's fuel blocks exposed it: a
single-run node whose batch exceeds its requirement (qty 15 at 40
products per run) can never meet a raw runs × products threshold
because the refresh caps delivered at qty, so `landed_waves` applies
the SAME cap — min(qty, cumulative runs × products-per-run) — the
node's obligation through a wave. Suite
710. **Live-validated on the dev deployment** (migration
0027 applied, the additive two-table precedent), first read-only —
every plan surface 200 with clean tick logs — then, at the owner's
direction, **with a real staged row set on plan 8** (Tachyon II
×10, continuous window): the plan activated through its own route
with a coherent timeline (activation 15 minutes after export), a
REAL synced industry job on the tungsten-carbide formula (the one
blueprint unique to plan 8 among the correlation pool's older draft
plans — shared fuel-block blueprints would misclaim into plans 5/6,
the oldest-plan-first walk), and wave 1's fuel-node delivery
materialized directly (the sticky column the tick preserves). The
real machinery did the rest: the claim materialized the carbide
node running, `lifecycle_pass` wrote the wave-1 notification with
its real payload (4 jobs across the three blitz characters, next
installs W2), the boundary reading and the at-calculation pin
recorded the live Tachyon II book (floor ask 5.927M, profit
+10.09M), and the detail renders every new surface — the
notification box with the per-character lines and the dismiss
button, the listing's "1 new" badge, the sell tile's "since
calculation: +0.0%" drift, the profit tile's "at calculation:
10.09M" and "next re-check: W2 delivery" (wave 2 left outstanding
on purpose so the clause has a wave to point at), and the settled
line rolling five retired rows (four fuel blocks built, the carbide
running since its observed start) out of the open-verdicts table.
The wave bar's now-line reads 100% — the plan activated hours ago
against a 1.5h model, the honest drift signal. Wave 2 landing (one
materialization away) demonstrates the quiet rule's second side.

**The first review round (2026-12-05, owner directions on the staged
visuals, all landed)**: (1) **the dismiss ✕ scales to the header's
glyph band** — U+2715 advances only 12px at the shared 1.25rem
against the header glyphs' 15.5–25.8px (measured, headless Chrome),
so the notice's button carries its own fixed 1.65rem (the ✕ lands at
15.8px, the ↗/◱ band) with `line-height: 1` keeping the bigger em
from growing the 32px button's line box. (2) **The listing's unread
marker is a DOT, not a text badge** — an untitled right-edge column
(`notify-col`), one yellow dot per plan with unread events, the
count riding the hover title (never the cell — the number is a
tooltip fact, the dot is the signal). (3) **The notification's
roster characters underline** — the who-line's names lift out of the
muted counts (yellow, 1px underline at 3px offset) so who has jobs
coming up reads at a glance. Suite 710. **A second real staged event
rode the round** (the owner's direction — a second dot on the
listing): plan 7 (CNI ×3, the other 9b export) activated through its
own route with the same staging pattern — wave 1's fuel-node delivery
materialized (shared blueprints again), the real pass writing the
wave-1 notification (2 jobs, theblitzrage I + schlepzrage, next
installs W2) — and the owner's own live click on plan 8's dismiss
button validated the dismissal end-to-end (read_at set, box and dot
gone, the facts staying queryable).

**The lifecycle variant, slice 2 — the invention retry-loop batch
re-arm (landed 2026-12-05 as PR #154)**: the loop the 2026-11-20
semantics of record describe,
counted from synced jobs — `app/invention_loop.py` is the whole
feature (the pure arithmetic, the tick's pass, the owner's actions,
the surfaces' view), riding the refresh tick's per-plan transaction
right after `lifecycle_pass` (a re-arm and the deliveries that caused
it commit together). **Four settle decisions at slice start, all as
recommended**: (1) a batch settles when every one of its jobs is
terminal (ESI delivered or cancelled — a failed attempt still
delivers with `successful_runs` 0, and a cancelled job counts zero
without blocking); (2) the budget ceiling is the export-time attempt
purchase × 2 (one full memoryless re-arm fits inside; deeper
under-delivery surfaces the owner decision — extend / escalate
decryptor / buy BPCs / descope, never auto-escalated; EXTENSION needs
no stored flag: the armed row beyond the ceiling IS the record, so a
further shortfall after an extension is a new decision); (3) the
decision renders in the plan detail's new Invention tab (where the
facts it weighs live), the exhaustion event riding the slice-1
notification boxes as the nudge; (4) the re-arm presents as invention
batch cards in a dedicated group on the Wave installs tab — the
pending re-arm a scheduled-with-cause, cancellable card — while the
build wave numbering stays pure (it drives `landed_waves` boundary
events and notification dedupe, so activity-8 jobs never join it).
**The ledger** (migration 0028, two tables):
`build_plan_invention_batches` holds one row per batch — sequence 1
is the export purchase (created lazily at the loop's first pass on an
ACTIVE plan; drafts never execute), 2+ are re-arms and
owner-installed batches. A row's jobs are the synced attempts
(activity 8 against the overlay's source BPC or relic, started at or
after the plan's export — both owner sides, completed history
included) that started at or after its `armed_at` boundary; a
settled row's job set is FROZEN (`job_keys_json`), so installs
outside any open proposal (after a cancel, between ticks, sync-lag
stragglers) open their own batch instead of reopening history —
reality is the ledger, proposals are advisory (`attempts` vs
`attempts_installed`). `build_plan_invention_state` holds the halt
per invented blueprint: a declined re-arm (the ✕ on the wave card —
resumable via Re-arm now), or a descope / buy-BPCs decision of
record (terminal for the loop; resume refuses them — a Re-run fork is
their path). Everything else derives from the jobs on every read
(the computed-on-render rule). **The loop's mechanics**: attribution
is oldest-plan-first like `correlate_jobs` (an older non-terminal plan
with the same invention source owns the attempts) and deliberately
carries NO location filter — the invention facility pin is advisory,
and a missed success would double-spend attempts (the exact runaway
the loop prevents) while a foreign job's successes read on the batch
card for the owner to halt on. The re-arm check fires only at the
memoryless checkpoint (nothing in flight — re-arming mid-batch
double-spends) with no open proposal and no halt, sizing the
remaining need at the confidence target with the SAME binomial the
export purchase used (`attempts_for_confidence` re-run unchanged);
a pending re-arm whose target was met another way (a straggler
success) withdraws. Escalation (the exhaustion prompt's choice)
re-sizes at the best-probability decryptor the plan's pin is not
(Optimized Attainment for an unpinned plan; never for relic grades),
the batch row carrying the decryptor and its runs-per-success —
escalated batches bank at their own rate. **Residue both
directions**: surplus BPC runs bank (successes × runs-per-success
against the shortfall, the over-delivery line rendering "≈N surplus
runs banked for future plans, never this target's") and stranded
materials (the overlay's provisioned inputs minus what consumed
attempts used) stay plan-visible when the loop halts short. **The
surfaces**: the Invention tab (per overlay: the facts line with the
p_eff base→effective breakdown and the decryptor's modifiers per the
display decision of record, the batch ledger table with per-job rows
— installer, runs, status, the synced successes — the progress line
with banked/remaining/budget, and the decision row when exhausted);
the Wave installs tab's Invention group (one tile per batch with the
batch confidence P(≥ target) at install, the pending re-arm's
cancellable card — batch 1's pending purchase renders WITHOUT the ✕,
it is the purchase, not a re-arm — and exhausted/halted pointers to
the Invention tab); the two notification kinds (`invention_rearm`
keyed to the ledger row's id — every arm event notifies exactly
once; `invention_decision` keyed to the blueprint type id — one
exhaustion nudge per blueprint, the decision row itself rendering
from the derivation until the owner acts). The export-pin loader
grew Optional-dataclass reconstruction (`_load_dataclass` through
`X | None` unions — `invented`/`decryptor`/`facts` were loading as
dicts). Twenty-three tests (`tests/test_invention_loop.py`): the
pure arithmetic (the memoryless re-arm, the ceiling, the escalation
candidate, residue both directions), the attribution (boundary rule,
frozen history, overflow), the pass (the lazy purchase, settle-and-
rearm with cause, the in-flight block, cancelled-jobs-at-zero, the
draft/complete skips, exhaustion at the ceiling with the ≤ boundary
arming and the quiet rules, oldest-plan attribution, owner-installed
batches, the withdrawal), the actions (cancel/resume, extend past the
ceiling and the re-block after, escalate's re-sizing, buy/descope as
decisions of record, the no-op guards), and the surfaces (the tab,
the cards, the decision row, the notification boxes, the routes'
land-where-you-acted). Suite 736. The migration cycle
(0027 → 0028 → 0027 → 0028) verified against a scratch copy of the
dev DB.

*(Extended 2026-12-21, #468 — the batch cards' ALIGNMENT read: the
pending batch carries the suggested split across the pool's eligible
installers — the overlay's activity-8 skill gate over the pinned
participants, each with their FREE research slots (the same pool the
copy jobs occupy, live-read against current scheduling) —
capacity-weighted by the copy track's round-robin: equal budgets
split evenly, an already-scheduled installer caps below even and the
freest take the remainder. GUIDANCE, never an assignment — the loop
stays installer-agnostic exactly as recorded above; the card answers
"who can install, how many each can take" the way the build install
cards answer "who builds what". Landed as PR #473, seeded by the
plan-7 live run's find.)*

**Scope**

- Job-slot math per character per activity, from synced skills
  (manufacturing: Mass Production family; science jobs: Laboratory
  Operation family; reactions: reaction skills) — confirm exact
  skill → slot mapping from SDE dogma/CCP docs at implementation and
  keep it in a data table like the rig multipliers.
- Live slot occupancy: subtract synced `industry_jobs` (char + corp)
  from each character's slot ceiling per activity.
- **Blueprint job-lock**: a blueprint (original or copy) supports
  exactly one active job — concurrency per commodity is
  min(slot pool, blueprint count), never slots alone. With one BPO
  per reaction formula per character, a formula runs at most 3
  concurrent jobs however many reaction slots are free; copying is
  likewise one job per BPO. Slot math multiplies against blueprint
  availability (the structural discovery of the `reference/chains/TYPHOON-CHAIN.md`
  time-balanced model: reactions and copying are BPO-bound, slots
  idle).
- **Login-window alignment**: jobs sized to end together at window
  boundaries (the deliver-together objective) — even-split run
  counts, window length a plan parameter (the proof-outs used 6h).
  Fewer, larger jobs trade install frequency against end-time
  spread; the sizing rule is the v2 model's.
- **Efficiency-weighted per-phase job assignment**: for each phase, a
  suggested split of its nodes' jobs across participating capsuleers.
  Eligibility first (required skills from `sde_activity_skills`,
  slots available), then a weighted distribution: characters whose
  skill sets build a given component more efficiently get higher
  weight for that component's nodes. Suggestions are user-editable
  before export.
- **Profit-vs-throughput control**: the plan-level slider, **three
  positions** (2026-11-18) — **profit**: efficiency-weighted
  assignment, concentrate work on the builders whose skills reduce
  input materials, everything in-corp; **balanced**: farming — farm
  chain portions out to friends at below-market rates; **throughput**:
  purchase whatever shortens wall time and fill every available build
  slot to minimize time-to-completion of what the next stage needs.
  One slider for the whole chain to start; per-stage control is a
  possible later refinement.
- **Copy & BPC planning**: the mechanism for parallel installation —
  the planner recommends how many BPCs to copy from the owned BPOs
  and each copy's run count, so the jobs spread across multiple slots
  and characters. The tradeoffs are modeled explicitly:
  - A single job at maximum runs is always the most
    material-efficient way to produce a commodity, but takes the
    longest; splitting across more slots/characters means more jobs
    with fewer runs each, and per-job material rounding (M4's math)
    erodes efficiency as the split grows.
  - Copy time is a real cost in the schedule — copies must finish
    before any manufacturing job installs, and copy jobs themselves
    consume science slots from the same characters' budgets.
  - Diminishing returns apply: 30 one-run BPCs will not beat 3
    ten-run BPCs once copy time is counted. The recommendation finds
    the balance point, informed by the slider.
  - **Copy-vs-direct is a timed, skill-dependent decision** (rule
    and worked example in `reference/chains/TYPHOON-CHAIN.md`): copy while
    input-starved (the dead zone before a phase's inputs exist);
    build direct from the BPO once inputs flow, if the runner's
    skilled build time beats copy time per run (break-even
    multiplier ≈ 0.8 for the T1 components). Low-skill characters
    should keep copying; max-skill characters should switch — an
    efficiency weighting the assignment engine encodes.
    **Seesaw edge case** (2026-11-18, from the ×10 simulation):
    purchasing upstream shrinks T_in, evaporating the dead zone that
    makes copying free — an upstream purchase can flip the
    copy-vs-direct verdict for downstream nodes (the overflow grows
    as the dead zone shrinks). Every Purchase ⇄ Build toggle is
    therefore a full chain re-derivation, never a local patch.
  - Run counts are bounded: each blueprint carries a maximum run
    limit (SDE `industryBlueprints.maxProductionLimit`) — large, in
    practice capping a single job around 30 days of output, since
    jobs generally cannot last longer than that. Multiple BPOs of
    the same type may exist, each with its own ME/TE, so a split can
    draw across several originals (see the M5 blueprint-selection
    open question).
- Remote installation ranges: Supply Chain Management (manufacturing)
  / Scientific Networking (research-family) skill levels vs. job
  location — flag jobs a character can't install remotely and where
  they'd need to be.
- Per-character job lists: "what you should install next" per phase —
  the capsuleer-facing view of the plan.

**Validation**: with two registered characters of differing skills,
phase assignment respects slots and required skills, and the slider's
two ends demonstrably move the same node's work (efficiency end: the
more-skilled builder; throughput end: both); blueprint job-lock is
respected (a formula held as one BPO per character never exceeds 3
concurrent jobs); for a known split, the recommended BPC count and
run counts are sane with copy lead time visible in the schedule; a
character without the remote-install skill for the facility's system
gets flagged, not silently assigned.

---

## M10 — Market analysis: build-vs-buy & profitability — ✅ COMPLETE (2026-12-02 core; the M9-adjacent lifecycle variant landed 2026-12-04/05)

**Landed status (2026-12-02, PRs #128–#129)**: the first slice landed
the order-book/history reads (`market_orders` and `market_history`'s
first consumers — `hub_buy_quotes`'s volume-weighted walk, the ask
floor, the 5th–95th percentile history bracket) and the pure verdict
engine (`app/analysis.py`'s `chain_economics` — isolated per-node
verdicts, the verdict-following walk, invention inputs on the build
side), golden-tested against the miniature chain. The second landed
the Market panel on both plan surfaces: the calculated page's four
tiles + verdict table + picker (the Typhoon reference set's mocked
shape) and the rendered plan's running estimate over the SNAPSHOT
(migration 0020 pins the sell-side market's identity and the invention
overlays at export, so a T2 plan's cost carries its datacores,
decryptors, and relics through the snapshot; the Purchase⇄Build chip
states are authoritative in the walk). The owner review round added
the Apply-buy-verdicts / Reset-to-Build bulk actions (riding the
sourcing route's in-place swap), stacked per-location stock lines, and
the planner Intermediates tier in the Raw-materials shape (phase
groups, category counts, largest requirement — runs and per-node
quantities wait for Calculate). Player-market hubs read their
location-scoped books (no history bracket). **The active-plan
lifecycle variant, deferred at landing as M9-adjacent, is complete —
it rode M9's tail 2026-12-04/05 as the lifecycle slices (PR #150:
input cost tracking only cleared purchases, sell re-checks at wave
boundaries, the settled-verdicts ledger; PR #154: the invention
retry-loop re-arm), plus the 2026-12-04 profit-semantics correction
(the running estimate counts the TOTAL bill — see the M9 section's
readouts round). The mockup program's full spec lives on the chain
sets' active pages. The material-cost-override open item
resolved as M12's slice 0 (the cost-basis control, below) — the gate
before M12's ranking consumes the profitability function is clear.

**Pickup note (2026-12-02, decisions settled at pickup)**: built in
three slices — the market reads + pure verdict math, the calculated
plan's Market panel (the four tiles, the verdict table, the totals
line, per the Typhoon reference set's mocked shape), then the
active-plan "running estimate" variant on the plan detail (its own
slice, deferred until the first two land). The pickup pins: the
estimated sell price is the selected hub's **lowest ask** (the side a
patient seller lists against); buy-side prices are **volume-weighted**
— the hub's sell orders walk ascending until the need is covered, the
whole book weighted and flagged short when its depth can't cover (a
bulk need at the floor order's volume is fiction). The input cost
follows the recommended strategy recursively (a buy verdict spends
its buy cost and cuts its subtree), with quotes read at full-chain
quantities as a documented v1 simplification. **Stock splits by
surface (owner direction 2026-12-02, the draft-stage review): the
calculated page prices raw terminators at their FULL walked need —
from zero, answering "at what rates can we expect to build this
within a profit" — pool stock shows in the acquisition table but
never credits the market math; the rendered plan's running estimate
counts only the gap over MATERIALIZED stock (the plan of record
acquiring against its own rows). True reconciliation of held
materials against the books is M16's ledger — until then the draft
rates stay from-zero and the sourcing of materials stays out of the
profit question. M12's catalog ranking consumes the from-zero basis.**
**The target is the one
exception (owner direction 2026-12-02, the Caracal review catch): it
always builds** — its own buy verdict is a cheaper-to-buy FLAG, never
spend in the walk, so the profit readout is build economics
(inputs + install against the finished product's sell value) and can
never degenerate into an end-product flip (buy the product, sell the
product). The flag's presentation settled the same day (the follow-up
review): **the target never renders as a verdict-table row** — the
table holds sourcing decisions, and the target is what the plan
produces — and the cheaper-to-buy fact renders as a labeled flag line
under the tiles that carries its own reconciliation (a full-market
build vs buying, against a readout that counts only the stock gap —
pool stock is sunk). The rendered plan's bulk apply-buy-verdicts
correspondingly never marks the target Purchase. The profitability
function is per-target reusable (M12's catalog ranking calls it;
catalog-scale lazy resolution stays M12's slice).

- Analysis only — every price pipeline (global prices, regional
  orders/history) syncs in M15's world-state band; the region policy
  is decided (2026-11-19: five NPC hub regions plus custom hubs, The
  Forge default, plan-time region selector among synced regions), so
  this milestone has no open sync questions. What remains here is the
  consumption: build-vs-buy per node and per material, and target
  profitability, over M15's local tables.
- Build-vs-buy per node and per material: compare chain-adjusted build
  cost against market buy; mark nodes where buying beats building.
- Target profitability: product sale value (market sell) vs. full
  chain cost.
- **Material cost overrides — resolved (2026-12-02, landed as M12's
  slice 0)**: the verdict math priced buys at the hub's walked sell
  orders, but real acquisition often differs — buy orders placed
  below the ask and waited on, the Jita buy/sell split, or
  corporation purchase programs (e.g. buying from capsuleers at 90%
  of Jita sell). The Market panel now carries a **cost-basis
  control** on both plan surfaces: ask walk (the default), the
  hub's bid/ask split (top bid and floor ask, midpoint — a type
  with no bid side keeps its walk), a custom percentage of the
  walk (90 default), or a **filed buy order** (owner addition
  2026-12-02: the top bid plus the margin it takes to head the
  queue — the rate a placed buy order needs to fill, 5% default —
  capped at the floor ask so a filed order never prices above
  instant fill). It re-prices every buy side — verdict
  comparisons, raw gaps, invention inputs — while the sell side
  stays the lowest-ask pin; it is a **view state** on both surfaces
  (query param, never pinned at export — the rendered plan's
  bulk-apply form carries the viewed basis so the action flips what
  the viewer sees). Explicit per-type rates stay deferred (the
  open item's "or explicit rates" half). The gate before M12's
  ranking consumption is now clear.

## M11 — Interactive chain DAG

- Node-graph view of the resolved chain (SVG/JS), layered by phase,
  alongside (not replacing) the phase-grouped views. Hover for node
  detail, click through to node rows. Reuses plan data; presentation
  only.

---

## The post-core fork

Once M12 lands, the roadmap forks into two **equal-weight
alternatives** — external distribution (M13) or in-corp efficiency
gains (M14). They are deliberately not sequenced against each other;
the product owner decides at pickup which is the higher priority.
M10's market pricing is a dependency of M14 only.

## M12 — Capability analysis & recommended end products — ✅ COMPLETE (2026-12-03)

*The fork-point substrate: what this corporation is actually
positioned to build, and what it's missing.*

**Pickup note (2026-12-02, decisions settled at pickup)**: the
build order is **slice 0 — the M10 cost-basis control** (landed: ask
walk / bid-ask split / custom percentage of the walk, a view state on
both plan surfaces — see M10's resolved open item), then the
capability match engine (pure, per-target lazy: per-node blueprint /
skill / LP / facility checks → buildability class + typed gap list,
golden values the ten chain targets' live positions), then the
catalog-scale pass + the ranked surface (the Capability page with
pool and market pickers, the fixed buildability grouping, the
Fewest-gaps sort), then the per-target gap report with the
acquisition-detail panel, then the BPO obtainment ladder with the LP
portfolio card. The four settled decisions:

- **Margin ranking consumes the profitability function through the
  cost-basis control** (overrides first — the recorded gate honored);
  the mockup's staged-disabled Est. margin chip retires when the
  ranking lands, priced at the capability page's chosen basis.
- **Invention counts as an in-pool path**: a T2/T3 blueprint with no
  owned copy but a valid invention recipe is buildable in-pool
  (chain_plan already overlays it); blueprint gaps cover only types
  with neither owned blueprints nor an invention path, and invention
  science skills count under the skills gap. The mocked pre-M8 gap
  counts (Panther 33, Hel 35) re-derive from the live match — the
  golden values are the live positions, not the mockup figures.
  **Source-refined (owner direction 2026-12-25)**: the T2 invention
  path requires its source blueprint held with a usable path (an
  original, ideally, or a ≥1-run copy — invention consumes source-BPC
  runs, so invention from nothing is not a path); a source held
  nowhere leaves a blueprint gap on the source itself, flipping the
  target out of producible. Relic grades (T3) carry no source
  blueprint — item stock stays out of the existence-level match. The
  planner's requirement overview states the source's owned/missing
  status up front (the Blueprints tier and the calculated plan's
  Required blueprints both carry an invention-sources group), never
  leaving it to the full render's copy plan.
- **Full-catalog batch from day one**: one shared catalog walk over
  all 5,014 buildable products (the census-proven shape;
  resolve_chain's precomputed-cyclic parameter exists for exactly
  this), bulk blueprint/skill reads, results cached in a DB snapshot
  refreshed on demand; the ranked table pages over it.
- **Existence-level matching**: the match evaluates at 1 unit — a
  gap means the pool holds no path at all (no blueprint of any kind,
  no holder at level, no LP balance, no facility). Counts are
  quantity-independent, so the golden values are stable; BPC-run
  sufficiency stays plan-time. The ladder's days-saved renders per
  selected target at a chosen count (default: the target's last plan
  quantity, else 10).

**Slice 1 landed (2026-12-02)**: the capability match engine — pure
and per-target lazy (`app/capability.py`: the resolved chain walked
at 1 unit, per-node blueprint / skill / LP / facility checks →
buildability class + typed gap list; pool-relative, the default pool
the main's corporation members mirroring chain_plan; the
shared-catalog/`cyclic` parameters thread through for the
catalog-scale pass). Three definitions of record settled at slice
time (pinned by `tests/test_capability.py` and the module docstring):

- **The blueprint-path ladder**: a usable owned copy (an original or
  a BPC with ≥1 remaining run — a spent copy is not a path) → a valid
  invention recipe (in-pool per the pickup decision; its science
  skills count under the skills gap; the source BPC is plan-time
  acquisition detail, matching chain_plan's overlay convention) → a
  synced LP offer the pooled balance covers at 1 unit (≥ an offer's
  lp_cost; the gap otherwise carries the cheapest offer) → else a
  blueprint gap.
- **The facility gap**: stations host every manufacturing node except
  the supercapital classes — a gap fires iff a reactions node has no
  registered refinery, or a Supercarrier/Titan-group product has no
  registered manufacturing facility carrying supercapital assembly.
  The product side is a curated invGroup-name set
  (`SUPERCAPITAL_GROUP_NAMES`), the mirror of the registry's curated
  structure-level flag.
- **The class rule**: a facility gap blocks (structural —
  acquire/train/earn cannot close it); any blueprint/skill/LP gap is
  partial (the fork's remediations); none is producible.

Golden values: the ten chain targets' live positions on the dev
deployment, default pool (blitz and blitz holdings) — the Typhoon
producible end to end (M12's validation criterion); the Charon
partial at blueprints 18 (8 blueprints + 10 formulas — the mocked
count re-deriving exactly) beside skills 5; the Hel and Ragnarok
blocked (blueprints 35/38, facility 1 — the hull, no registered
supercapital assembly), with the Hel's Capital Ship Construction
required 4, held 1 by Octavia, re-deriving the underleveled-holder
worked example; the TFI partial on the LP gap alone — 100k LP at the
Tribal Liberation Force against a zero balance (the cheapest single
offer at 1 unit; the mockup's 200k was the ×10 demo's 10-pack). The
live positions supersede the mockup figures wherever they drift: the
reaction-science gates are held by nobody in the default pool today
(only out-of-corp blitzrage, at 4), Panther reads 32 blueprints —
the Panther Blueprint itself invention-covered since M8 — and the
Rage set's pool-relative footnote no longer derives (its 11 missing
blueprint types are owned by nobody in the whole sync).

**Slice 2 landed (2026-12-02)**: the catalog-scale pass + the ranked
Capability surface. The batch (`match_catalog`): one shared
bulk-read catalog over the whole buildable catalog (the census
membership rule), one cyclic precompute, the pool facts read once
catalog-wide, every target through the pure match — measured at
~1.7s for 5,014 products against the live mirror, so a first visit
computes synchronously inside the request and a Refresh re-runs it.
The result lands in a DB snapshot (migration 0021) keyed by the pool
composition (the main's corporation plus the sorted participant ids
— an explicit selection of exactly the corp's members is the same
pool), replaced wholesale per refresh, never updated incrementally;
each row carries the buildability class, the per-type gap counts,
and the typed gap lists as JSON (the gap-report slice's input, so
the report never re-walks). The surface (`/capability`, the
design/capability mockup's spec): the **pool picker** — the main's
corporation (default), the full roster, or an explicit per-character
chip selection (the pool-relative footnote's scenario, generalized);
the **ranked table** with the fixed buildability grouping
(producible / partial / blocked) and the **Fewest-gaps** within-group
sort (total gaps ascending, then name), paged at 50; the **Est.
margin chip staged-disabled** — margin ranking is its own slice
(settled at pickup: it needs this page's cost-basis control and a
batch-scale pricing decision), and the **market picker lands with
it** (nothing else on this page consumes a market). Producible rows
link **Plan →** to the planner with the target prefilled; the gap
report's Report link waits for its slice. Live at the default pool:
113 producible · 4,887 partial · 14 blocked (the supercapitals).

**Slice 3 landed (2026-12-02)**: the per-target gap report with the
acquisition-detail panel — the fork substrate both M13 and M14
respond to. **The report re-matches its target live** (match_target,
~0.3s live — settled at pickup over reading the snapshot: the FULL
skill surface renders, held states beside gaps, and an acquisition
since the last snapshot refresh shows closed; the ranked table stays
the cached snapshot, and the slice-2 note that the report would read
gap_json is revised accordingly — the JSON stays on the rows as the
match's recorded shape). The surface
(`/capability/report/{target}`, Report → from the ranked table's
gapped rows): grouped rows (Blueprints / Formulas / Loyalty /
Facility / Skills) with gap badges, per-type detail, and remediations
— **Acquire ▾ opens the acquisition-detail panel** via `?acquire=`
(URL state, one at a time, the no-JS path): the exact-contents
contract matches with per-listing runs/ME/TE/price/region (the
contract_backfill matching rules — a type-mixing pack is a bundle,
never a match), the type's sell orders from the synced books (the
NPC-seeded formulas' market path — a real read, not a curated pin),
and the LP store's best variant per store against the pooled balance
(lp_acquisition). Buy-the-commodity and the BPO-original ladder rung
defer (the margin and ladder slices). **Train/Farm render
staged-disabled with M13/M14 badges** (the fork made visible, not yet
clickable); the facility rows' remediation links the structures
registry (the fix lives there). One action everywhere: **Open in
planner** — the 2026-11-18 no-pre-calculation-purchase-intent rule
intact. Live: the Charon report re-derives the mockup's shape exactly
(8 manufacturing blueprints + 10 reaction formulas = the mocked 18;
the CSC held-at-1 row); the Hel carries Facility 1 with the
supercapital reason; the Charon Blueprint panel reads 71 live Forge
listings; the TFI's LP panel shows the TLF path with the 100k
shortfall.

**Slice 3's owner-review round (2026-12-03, all landed in the slice)**:
five directions from the live review —

- **The security fix** (code-scanning alert #6): the refresh POST's
  redirect and every surface URL are built from the RESOLVED
  participant ids, never the raw `chars` param (the PR #19
  taint-break rule; junk and unknown ids drop, pinned by a
  regression test).
- **The zero-LP rule**: an LP offer counts as an in-pool path only
  when it costs LP (lp_cost ≥ 1) and the balance covers it — the
  fuzzwork dataset's 680 zero-LP rows are item/ISK-priced trades
  (pirate-ship BPCs against nexus chips), not currency-gated paths,
  so those types read as gaps with the offers visible in the report's
  acquisition panel. The default pool's producible count corrected
  113 → 42 (41 owned-blueprint + 1 via invention; the 71 flipped
  types are the pirate/faction ships and item-priced families, now
  LP-gated or blueprint gaps).
- **The via-invention marker** (migration 0022): producible rows whose
  chains build from invention-sourced blueprints carry "· via
  invention" beside the badge — "producible" never reads as "we hold
  the blueprints" (the settled in-pool path stays the settled path).
- **Group filtering + the numbered pager**: the footer's counts and
  the table's group-row captions filter the table to one buildability
  group (the grouping itself stays fixed); the pager carries a
  windowed numbered page set (first/last anchored, ellipses) beside
  prev/next.
- **Scroll preservation**: same-page navigation on /capability
  (paging, the group filter, the character chips) swaps `<main>` in
  place — the viewport never bounces to the top (the planner's
  swapMain pattern, in capability.js); cross-page links navigate
  natively.

**Slice 4 landed (2026-12-03)**: the BPO obtainment ladder with the
LP portfolio card. **The ladder** (`app/bpo_ladder.py` — the
print_bpo math graduated from reference/timeline_model.py): a card on
the per-target gap report at `?count=` (default: the target's last
plan quantity, else 10 — `default_target_count`), one rung per
copyable manufacturing blueprint in the chain. Per rung: minimum
useful BPOs (⌈copy-queue rate ÷ input-ready rate⌉, the rates fitted
linearly from serial-phase schedules at N and 2N — scale-invariant,
so the golden values are stable), the one-BPO target-count trigger,
the slot-saturation ceiling (⌈pool slots × copy time ÷ run time⌉),
days-saved (the full-schedule chain-end delta from ONE more BPO at
the chosen count — the count-dependent field, hence the count input;
an explicit count rides the acquire links so a panel doesn't reset
it), and a priority badge (days-saved per cost, tiered in thirds).
Reactions never rung (no copy activity — originals throughout), and
recurring commodities merge per blueprint type taking the binding
occurrence. Three definitions settled with the owner at slice start:
**cost basis** — the synced market's lowest sell order degrading to
the SDE mirror's invTypes.basePrice, then None (contracts stay in
the acquisition panel; the mockup's "BPO original: not seeded for
this type" on the Charon Blueprint was wrong — the live Forge books
carry six standing orders at exactly the 2B basePrice); **placement**
— the report card per the pickup note (the snapshot carries no chain
data, so a pool-wide ladder would re-resolve every gapped target's
chain); **days-saved semantics** — the value of the BPO after the
baseline count max(1, owned originals): the SECOND BPO's value for an
unowned type (the first is the min-useful acquisition itself; BPC-run
sufficiency stays plan-time, so a held BPC pool never suppresses a
rung), rungs to acquire = min useful − owned originals. The time
basis is the reference model's, kept aligned so the chain docs'
goldens reproduce: manufacturing × the pool's best skill multiplier
(0.68 live — all three corp members at max skills), reaction and
copy times unadjusted (the flagged-open dogma pin). Goldens: the
Typhoon ×10 chain end **8.85d** with the +1 AIPS BPO rung (min
useful 2, one BPO covers no count, saves **3.0d**, cost **150M Ƶ**
— six sell orders at exactly basePrice, ceiling 36), beside CTR/
LSBU/Typhoon-BP rungs at min useful 1 and fuel blocks lead-only —
byte-for-byte the reference model's output; the Charon ×10 chain end
**150.69d** with the Charon Blueprint rung (min useful 2, acquire 2,
saves **42.3d** at **2.0B Ƶ** each). **The LP portfolio card** on
/capability (`lp_portfolio`): the picker pool's LIVE balances per
corporation (settled over roster-wide — the same pooled-balance scope
the match's LP gate and lp_acquisition read), annotated **wanted**
(the snapshot's LP-gapped types whose cheapest path runs through the
store — the wanted set reads the snapshot, the balances read live)
vs **wrong-currency** (wealth at a store nothing wants — its own
state per the TFI set's story, never an error); zero-balance
corporations nothing wants stay hidden (the lp_acquisition v1 noise
rule). Live today the card reads one row — Caldari Navy at 0,
wanted by 10 LP-gated types: the roster's LP (the mockup's 632k
Paragon wrong-currency demo among it) sits in CORPORATION wallets
ESI cannot read (issue #1350 — corp LP un-fetchable; the curated
corp balance + distribution workflow is the M16-adjacent note), so
every character-held balance syncs 0 as of 2026-12-03 and the
wrong-currency state is live-latent until LP moves to a character
the loyalty sync sees. The fixture's
sde_invTypes slice gained the basePrice column (real dump values)
for the cost fallback's tests.

**Slice 4's owner-review round (2026-12-03, all landed in the
slice)**: six directions from the live review —

- **The report links from every ranked row** (producible included):
  the ladder is an efficiency surface for covered targets too, and
  its report was reachable only by direct URL for them. The plan
  detail gains a capability-report icon link beside the export
  button (the report's count default already reads the target's last
  plan); flagging efficiency gains proactively on the plans LIST is
  recorded in TODO (needs a cheap per-plan summary).
- **Small-count degeneracy fixed** (the count-1 direction + the
  Sabre report's 500): a single copy run never splits across BPOs —
  the copy stream is ⌈runs ÷ BPOs⌉ per BPO, min useful caps at the
  occurrence's run count, and the trigger floors at the largest
  count demanding one run — so the Charon at count 1 reads its floor
  (min 1, nothing to acquire, no days-saved claim) instead of
  recommending a second BPO for a one-off. The crash's root: a
  SATURATED input-ready line (the deeper phase pinned on its
  job-lock — rate 0, fixed positive, common at small counts) hit a
  zero division in the rate form; it now reads against the constant.
  The ×10 goldens are unchanged; the Charon ×1 chain end 25.69d
  corroborates CHARON-CHAIN's 25.7d pure-copy figure.
- **The report page joins the swap-in-place surface** (capability.js
  now loads there): Acquire panels, the count form, and the pool
  picker all swap `<main>` in place instead of reloading — the pool
  select's native form submit was the "screen redraws" — and an
  opened panel scrolls into view (centered) instead of leaving the
  viewport wherever the clicked row sat.
- **A loading state for in-place swaps**: while a swap's fetch is
  pending the main dims under a "Loading…" chip — the pool-change
  first-visit catalog match takes seconds, and the wait must read
  as loading, not a dead page (the efficiency alternative —
  backgrounding the first compute — stays open; the recorded
  synchronous-first-visit design is unchanged).
- **Column hygiene**: numeric table cells never wrap
  (`.asset-table .num` nowrap), the ladder's costs render compact
  (2.00 B Ƶ, exact figure in the tooltip), the skill rows' Train/
  Farm + M13/M14 chips stack vertically, and the gap rows' detail
  wording tightened (compact ISK, shorter phrases).
- **The LP portfolio names its holders**: each row breaks the pooled
  balance down per participant (largest first) — with the
  roster-wide picker spanning corporations, who holds the currency
  is part of the story (hidden at zero balances).

**Slice 4's second review pass (2026-12-03, all landed in the
slice)**: four more directions —

- **The acquisition panel drops its "Open in planner" button**: it
  opened the TARGET's planner (the header chip's job), which read as
  if it planned the clicked blueprint's line — the panel is now pure
  availability disclosure, no action. The matched-listing rows drop
  their "N line(s)" prefix (the count referenced the contract's item
  lines — meaningless for exact-contents matches).
- **Invention- and LP-path blueprints never rung** (the Sabre BPO's
  50B Ƶ catch — a real player-listed sell order and a nonsense
  recommendation): a blueprint whose recorded acquisition path is a
  valid invention recipe or a synced LP offer is excluded from the
  ladder entirely; the BPO market only prices types it actually
  acquires. The TFI Blueprint's 750M basePrice rung (fictional — the
  LP store is its path) fell to the same rule.
- **Capability slots under Structures** in the Industry nav group
  (Structure setup → find capabilities → open in planner → plans —
  the natural setup progression), fanned to the capability mockup's
  sidebar.

**Slice 4's invention tree (2026-12-03, settled with the owner over
the Sabre's excluded 50B rung)**: invention-path blueprints don't
vanish from the ladder — they render as INDENTED CHILDREN under their
source BPO's row: the datacore bill per attempt (named, at the
settled cost basis), the base probability × runs per success, and the
closed-form **cost per expected invented-BPC run** (datacore bill ÷
probability × runs — count-independent, like the card's other
closed-form fields). Estimates are BASE values throughout (the
owner's call): decryptor-free probability, because the decryptor
choice is plan-time (M8's rule) — the child line says so. Two shapes,
visually distinct (the owner's second call): a source that is ALSO a
chain input (the Sabre's Thrasher hull — the source BPO rungs
normally and carries the child) vs a source the chain never touches
(the T2-ammo shape — the T1 BPC is consumed by invention, not built
from), which gets its own `source_only` row reading "copy source for
invention — not a chain input", priced at the settled basis with NO
dead-zone claims. Relic sources (T3 — the relic item itself carries
activity 8, no source blueprint) don't tree; their path is the relic
market. Live: the Sabre report's Thrasher row (8.73M Ƶ) carries
"→ invents Sabre Blueprint — 4× Minmatar Starship Engineering + 4×
High Energy Physics per attempt · 30% × 1 run · ≈2.39M Ƶ per
expected run."

**Slice 5 — the Est. margin ranking (landed 2026-12-03, merged as
PR #138 — the milestone's closing slice)**: the
mockup's staged-disabled chip retires — Est. margin becomes the active
within-group sort beside Fewest gaps, the market picker and the
cost-basis control land on the Capability page (nothing else there
consumes a market), and the "not yet present" badges are gone. Three
decisions settled with the owner at slice start:

- **Where margin computes — snapshot columns, the key re-extended**:
  margins land as columns on the snapshot's match rows, and the
  snapshot key grows from pool composition to **pool + market +
  basis** (migration 0023; the old snapshots are cleared — a cache
  re-key, the first visit per pool recomputes). Market and basis are
  view state that SELECTS the key: changing either reads (or, on a
  first visit, computes) that key's snapshot — the same
  synchronous-first-visit + loading-state design pool changes already
  use — and the sort is DB-side (margin DESC, unpriced last, then
  name) within the fixed buildability grouping. The alternatives
  (per-view recompute of all ~5,000 margins on every page turn; live
  pricing of only the rendered 50 rows, which cannot rank beyond the
  visible page) were rejected at settle: a ranking needs global
  margins.
- **The pricing basis — ONE RUN of the target's blueprint**: every
  target prices at exactly one run of its own blueprint (units = its
  products per run — a ship 1, a 3/run component 3, a 100/run ammo
  type 100), the output count rendered beside the margin ("3/run")
  wherever it exceeds 1. A per-unit × count shortcut does not exist
  in this math (runs round per blueprint, install amortizes per job,
  quotes walk the book's depth, verdicts flip with quantity), and a
  fixed target count understates every products-per-run > 1 type —
  the 10-unit batch settled first was revised to the run basis on the
  owner's catch. The chain BELOW the target keeps the resolver's real
  per-blueprint run rounding (8 needed at 3/run → 3 runs, the residue
  billed honestly) — pinned by an explicit run-count golden and by
  the agreement anchor itself.
- **The degrade — the install-cost convention**: margin None with an
  unpriced count whenever any side is unpriceable (no ask for the
  target at the hub, a demand type with no book, a degraded install)
  — never a guessed number, sorted last within the group. The history
  bracket stays off the ranking (the point estimate only; the bracket
  is the Market panel's story).

**The acceptance anchor — the two surfaces agree**: the batch
(`app/margins.py`'s `catalog_margins`, run inside the snapshot
refresh) prices each target through chain_plan's exact default
semantics (best owned blueprint's ME, decryptor-free invention
overlays at the default confidence, the registry's default
facilities, install at their system indices, from zero) and the
SHARED pure quote walk (`walk_buy_quotes`, extracted from
hub_buy_quotes so both surfaces walk identically; the hub's whole
book read once — `hub_order_book` — then walked per chain in
memory), so a capability margin equals `chain_plan_economics` at the
same target, count (units = ppr), market, and basis bit-for-bit —
pinned by tests/test_margins.py's agreement goldens (the Typhoon at
ppr 1 and the CPG as a target at ppr 3, ask and split bases), and
verified live (2026-12-03, default pool, The Forge, ask basis):
**the Typhoon +9.82%** (sell 149.9M Ƶ, inputs 125.4M, install 9.7M)
and **the TFI +30.43%** (sell 400M Ƶ, inputs 260.2M, install 18.1M)
— both equal to the calculated planner page's number at units=1 to
delta 0.0, 4,057 of 4,994 rows priced (the rest degrade honestly on
missing books). The pass is pool-independent by design (the
economics reads mirror chain_plan's unscoped owned-blueprint read —
agreement rules; the match itself stays pool-scoped and at 1 unit,
its landed goldens untouched).

Live observations for the review round: (a) the whole refresh
measures **~12s** today — ~8s of it the shared catalog build (a
pre-existing drift from slice 2's recorded ~1.7s, not this slice's
pass, which adds ~4s; the SCC precompute MUST thread through —
without it each resolve recomputes the catalog-wide pass and the
refresh runs 65s), covered by the swap-in-place loading state per
the recorded synchronous-first-visit design; (b) the top of the
margin sort reads **+100% on the special-edition hulls** (Gnosis,
Sunesis, Praxis, Immolator…) — real mirror data, not an artifact:
CCP publishes those blueprints with empty or 1×-Tritanium material
lists, so one run genuinely prices at ~zero input against a real
Forge ask.

**The review round (2026-12-03, owner directions, all landed in the
slice)**: (1) **the special-edition rows are color-coded, explained,
and demoted** — a `margin_stub` flag marks a **sell-side-only
margin**: the mirror publishes no real bill for the target's
blueprint (an empty or ≤2-unit placeholder list — CCP's 1×
Tritanium stub; 263 catalog products, 91 with Forge asks), rendered
dimmed and dotted with the why in the tooltip and a legend line in
the footer, and the Est. margin sort ranks them **below every real
margin** (the owner's call: a ranking of buildable products leads
with buildable products; a three-tier order — real margins
descending, stubs, unpriced last — because a stub-flag-first key
would rank unpriced rows above stubs). The detection is the BILL's
shape, deliberately not a price fraction: a real tiny bill at a
collector price (the faction shuttles at ~+99.9%) is NOT a stub —
the bill and the margin are real, only the BPC is rare — and a
price threshold would flip with the market. (2) The refresh cost
and the dev-DB migration steps were acknowledged as recorded. (3)
**The gap report's Train/Farm chips dropped their M13/M14 badges**
(owner direction: the boxes read as clutter once the hover explains)
— disabled with a "Not yet implemented" hover note carrying what
each will do: Train = a per-character training plan closing the
skill gap, ranked by impact on the target build; Farm = farming the
node out as a paid contract slice of the plan another capsuleer
bids on and delivers. (4) **The numbered pager became a decade-jump
ladder** (the session's final direction): beside the current page's
fine steps (±2) and the first/last anchors, every 10th page of the
HALF the viewer is in — the first half's decades up to the middle
(10…50 of 100) while browsing the front, the back half's (60…90) once
the middle is reached, so any page sits within five steps of a chip
and the middle jump swaps in the back half's ladder rather than
re-showing the front's; the decade chips flank the current window on
either side mid-half. The step doubles on very long tables (10 → 20 →
40 …) to cap the chip count; tables of ≤ 9 pages still list every
page. Pinned by direct `_pager_window` unit goldens at pages 1/23/50/
73 of 100, verified live at the same positions.

**Scope**

- **Catalog-wide capability match**: the corp's registered characters
  (synced `skills`) and owned blueprints (`blueprints`, char + corp)
  joined against the buildable catalog — per product, whether every
  chain layer is producible in-corp, and if not, exactly which
  intermediates are blocked and why (missing skills, missing
  blueprints). The match resolves lazily against the recipe graph,
  per target on demand — never by pre-expanding the catalog's chains
  (chains generate at plan time; see M5's clarification).
- **Recommended end products**: ranked suggestions of what the
  corporation should produce — fully buildable targets first, and
  partially buildable ones with their gaps surfaced (a target whose
  intermediates can't be built in-corp may not make sense to produce
  internally, or may be a farming candidate — see the fork).
- **Per-target gap report**: for any selected target, the node-level
  list of missing skills (who could train them) and missing
  blueprints — the same gap list both fork branches respond to
  (train, farm out) and the input the end-goal loop closes on.
- **Blueprint asset gap analysis** (noted 2026-11-17; rules and
  worked example in `reference/chains/TYPHOON-CHAIN.md`): BPO obtainment
  recommendations from the chain resolver's phase math plus the
  synced `blueprints` table — per commodity, minimum useful BPOs =
  ceil(copy-queue rate ÷ input-dead-zone rate), the target-count
  trigger where the queue starts overflowing the dead zone, the
  slot-saturation ceiling, and the acquisition ladder with
  days-saved per rung. All closed-form and scale-invariant in the
  target count; cost-checked against market pricing (M10) once that
  exists, so recommendations read as "this BPO buys N days."

**Validation**: against the live roster, a fully-covered T1 target
(e.g. the Typhoon chain) reports producible end to end; a target with
a known gap (e.g. freighter-capable character without the
intermediate-component skills or blueprints) reports exactly the
blocked intermediates and the reason.

**Surface mockup landed** (`design/capability/`, 2026-11-22 — the
mockup program's final piece, 13 of 13): ranked end products with a
**fixed buildability grouping** (producible / partial / blocked) and
the **composed sort selector** — Fewest gaps active, Est. margin
staged-disabled until M15 (the same not-yet-present treatment as the
cost index). Gap counts render as fields per gap type (skills /
blueprints / LP / facility); every gap type carries its remediation
link (acquire / train / farm — the fork made clickable); skill rows
hold the no-holder and underleveled-holder states; the LP portfolio
is an input with wrong-currency wealth as its own gap type. The BPO
obtainment ladder and per-target gap report complete the fork
substrate. **Acquire opens an acquisition-detail panel, never a
transaction** — path-specific matched listings from the synced
tables, alternatives, and one action (Open in planner), keeping the
2026-11-18 no-pre-calculation-purchase-intent rule intact. Demo
data: the ten chain targets' real positions.

## M13 — Fork branch: skill gap analysis & training recommendations — ✅ COMPLETE (2026-12-06, PRs #163–#169)

*In-corp efficiency gains: close the gaps the M12 report finds by
training the roster toward the target.*

**Picked at the fork 2026-12-06** (the owner's call, over M14 —
capsuleer bidding stays blocked on the multi-user platform track).
**Pickup decisions the same day**: the Skill Planner is a **standalone
page** (`/training`, Industry nav group) reusing the planner's target
search and the gap report's pool vocabulary — not a planner mode; the
multi-character optimizer is **per-character plans first** (the
earliest-satisfaction cross-character split defers to a later slice,
after the empirical efficiency mapping has run); the training
recommendations are **queue-aware against a new synced skill-queue
table** (the scope was already registered roster-wide; the milestone
text's "skill queue data already synced" assumed a table that did not
exist — slice 1 adds it as the `char-skill-queue` kind riding the
per-character pass); and the gap report's Train chips **activate in
slice 1** (they deep-link `/training?target=&skill=` with the pool
intact).

**Scope**

- Per-character skill plans for a selected target build: the gap
  between current synced skills and the chain's requirements
  (eligibility) plus the skills that carry efficiency gains
  (material/time), ranked by impact on the target's overall
  efficiency.
- Training recommendations presented per character (what to train,
  toward which node's requirement or efficiency gain), working from
  the M12 gap report.
- **Skill Planner generalization** (folded in 2026-11-22 from TODO):
  the calculator's logic stands alone as a planner-shaped surface —
  target commodity + available characters → a skill queue across
  characters with the industry side's balancing (parallelism,
  requirements split for earliest satisfaction). Decide at design
  time how much surface it shares with the build planner (target
  picker, participants section) — possibly a mode of the planner
  rather than a separate page.
- **Skill→efficiency mapping is resolved empirically here**: once the
  efficiency math exists, attempting a complex build (T3 destroyer,
  Carrier chain) self-answers which skills carry efficiencies worth
  training — validation targets, not pre-research. T1 skill gains
  are time reduction only; T3 components and advanced reactions have
  material gains.

**Validation**: run the analysis against a complex chain (T3
destroyer or Carrier) with the live roster; the recommendations
surface the skills with real efficiency impact for that chain, and
training-path suggestions are sane against the skill queue data
already synced.

**Validation of record (2026-12-06, both anchors, live roster, dev
deployment)** — the queue family synced all 8 characters (158 queued
steps) on its first pass. **Jackdaw (34828, partial, 6 pool skill
gaps)**: every corp member surfaces the Sleeper Encryption Methods
gap (0→1 — the recorded no-holder state) beside the invention
science set; schlepzrage's queued Advanced Small Ship Construction
reads **training-short** (queued to 4, required 5) — the queue-aware
state working on live data. **Hel (22852, blocked, 10 pool skill
gaps)**: Octavia's Capital Ship Construction reads training-short
(queued to 3, required 4 — the recorded gap-report customer, now
mid-training); the science-skill wall the Hel chain carries reads
per character with queue heads sane (Capacitor Systems Operation → 5,
Cybernetics → 4, Jump Drive Operation → 5). **The efficiency ranking
answered the milestone's empirical question**: both anchors return
ZERO time gains — every field-leading gate-holder is already at
Industry 5 / Advanced Industry 5 / Reactions 5, and the chain math
carries no skill term on materials, so T1 gains being time-only is
confirmed by the attempt itself. The live efficiency story for this
roster is eligibility-dominated (gaps and training-short rows), with
throughput (more maxed holders) the multi-character optimizer's
domain, not the serial-time ranking's — the deferred slice's
justification, recorded.

**Review round 2026-12-06 (owner directions, landed)**: the
**multi-character distribution model** — the deferred slice's core
idea, promoted by review — lives on the skill planner as the Flat /
Distributed chip pair: distributed assigns each pool-gap skill ONE
suggested trainer (already-training first, then the queue
progressing partway, then the closest holder; ties name-broken), the
work-distribution idea applied to skills. Live at both anchors the
split lands naturally (schlepzrage takes the construction line their
queue already walks; Octavia the science line, where the shared
Science prerequisite amortizes on one trainer). The **prerequisite
train order** rides the dogma mirror (`dgmTypeAttributes` added to
MIRROR_TABLES — the prereq pairs live-verified against ESI's dogma
endpoint: 182/183/184 = requiredSkill1/2/3 refs, 277/278/279 their
levels; the classic 182/183-as-pair mapping does not match the dump):
each character card carries an ordered prerequisite-first training
sequence through their unheld requirements, steps naming what they
unlock. Also landed from the same round: the BPO ladder's cost total,
the gap report's Farm chip REMOVED (farming is plan-node marking per
M14's scope, not a per-skill-row remedy), and the search boxes
left-justify (a `<button>`'s user-agent `justify-content: center` was
centering badge-less autocomplete rows) with every catalog match
returned (cap 200, stated) and the dropdown scrolling.

**Review round 2 (2026-12-06, owner directions, landed)**: the
character plans render as **tabs** (the plan page's pattern — every
card in the DOM, non-selected `hidden`; the strip scrolls horizontally
when the roster outgrows it; the `char` param rides every same-page
control). The **train order shows on every character card** (not only
where prerequisites bite), each step carrying a **baseline
training-time estimate** — SP per ESI's dogma formula (250 × rank ×
sqrt(32)^(level−1), rank = attribute 275 from the mirror) over 30
SP/min at base attributes 20/20, no implants/boosters/remap, the
baseline stated on every surface that renders a time — with a
**wave-style bar** sizing each step's share of the character's total.
The **gap report's skill rows** carry the same estimate (the best
holder's walk to the requirement, from untrained when nobody holds
it) with the pool total on the group row. The skill planner's header
dropped its ranked-products back chip — the ranked page has no path
there (the gap report's Train chips are the entry); the report's own
back chip carries the origin context (`back=training`).

**Completion record (2026-12-06)**: the milestone closed over two
slices, three review rounds, and the back-chip fix. The PR set is
PRs #163–#165, #167, #168, and #169 — the recreation of PR #166,
which auto-closed when its stacked base branch was deleted (#169
carries the same head). The
character tabs
carry every card in the DOM with non-selected panels `hidden`
(`.card[hidden]` — the flex-vs-UA-hidden lesson's third occurrence,
fixed and verified by computed-style check). **Deferred items** (not
blockers, recorded for their future pickups): the distributed model's
assignment heuristic is v1 (training > queued > closest,
name-broken; earliest-satisfaction weighting across characters and
shared-prereq amortization beyond the one-holder-per-gate rule are
the natural deepening), the blueprint→plan chip's companion shares
TODO's surface pickup call, and per-character base attributes (the
`/characters/{id}/attributes/` endpoint reads under the registered
skills scope) would sharpen the baseline training-time estimates.

## M14 — Fork branch: capsuleer bidding & contract farming

*External distribution: farm chain portions out to friends as paid
contracts. Depends on M6 (plans), M10 (market pricing), M12 (the gap
report says what to farm), and the multi-user platform track
(issue
[#195](https://github.com/blitz-tools/industry/issues/195) — local
user accounts + admin menu) —
other capsuleers must be able to log in. Farming is the plan-level
slider's balanced middle position (2026-11-18): the same wall-time win
as purchasing components, at below-market cost — the framing that
connects this fork branch to the posture control in the end goal.*

**Scope**

- **Marking plan nodes for farming**: within one build plan, the
  planner marks what "we" build vs what gets farmed out — on
  complicated chains some layers make more sense to farm than others.
  Bid requests are slices of a plan, not separate artifacts.
- **Publish a request**: target output, quantity, the hangar where
  the providing blueprints sit, and a delivery window.
- **Delivery window**: an adjustable human-manageable floor delivery
  time *plus* the actual build time (e.g. 2 days + 1 hour of build,
  or 2 days + 2 days of build) — balanced so the planner isn't
  waiting indefinitely but the producer has realistic hours to
  produce and deliver. Not a percentage multiplier (those misbehave
  at the extremes).
- **Bid pricing**: defaults derived from market rates at the input
  hub (e.g. Jita) — starting point is the buy rate, often a
  buy/sell "split" rate; user-adjustable. The planner's edge is
  acquiring inputs below market sell.
- **No efficiency math**: efficiency is the bidder's problem; the
  system only prices and tracks.
- **Accept → deliver → paid**: a capsuleer accepts a portion of the
  chain in-app, delivers via in-game contract at the pre-agreed
  rate, and is paid on contract completion. The app tracks contract
  state only — isk settlement happens in-game; this is a
  record/tracking layer, not a payment layer.
- **Farming may need its own plan shape** (owner note, M6 schema review
  2026-11-24): contracting a phase out is more than a node marking —
  a farmed phase removes its jobs from the wave calculator's
  allocation, shifts responsibility for the input materials onto the
  farming agent, and may hand off an earlier phase's output to the
  agent through in-game contracts or other transfer mechanics. Whether
  that is a plan type, a phase state, or a marking extension is a
  design question for this milestone's pickup; the M6 schema (sourcing
  as the single mutable marking, everything else frozen at export) was
  reviewed against this future and does not block it.

**Validation**: publish a one-stage request from a Typhoon plan with
a blueprint in a corp hangar, have a second account claim and produce
it, and see delivery reflected on the plan node and the payout
recorded.

---

## M16 — Wallet journal & realized cost accounting — ✅ COMPLETE (2026-12-07, PRs #172–#182)

*(Product direction 2026-11-22: a late milestone near
the end of the program, after the M12–M14 fork. The goal is an
accurate picture of actual costs and returns per job and per plan —
wallet entries associated with the jobs and plans that caused them.)*

**Investigated live 2026-11-22** (blitz and blitz holdings, corp
98830898, Director token): `/corporations/{id}/wallets/` returns
per-division balances keyed by **division number only** — names need
`esi-corporations.read_divisions.v1` (not yet registered; live 401
confirmed; division 1 = Master by game rule, the rest are
corp-renamed — the corp's Industry division was identified by
journal content as division 5). `/wallets/{division}/journal/`
returns full entries (amount, running balance, ref_type,
description, first/second party, context_id) **including the
player-provided comment in `reason`** — verified with live examples
('Reimburse rental fee', 'Jump Freighter Skill Training', 'Module
purchase Jita to Indy acct'). The journal scope
(`esi-wallets.read_corporation_wallets.v1`) is already registered
and held.

**Scope**

- **Corp wallet sync** (the M1 stub grows up): per-division
  balances + journal on the landed per-kind sync pattern
  (paginated backwards, ETag-cached, incremental by entry id);
  division names via **esi-corporations.read_divisions.v1** — add
  to the portal, then `.env`/`.env.example` (requested scopes stay
  a subset of registered — portal first), then re-auth.
- **Automatic job association**: industry fee entries carry the
  **Job ID** in `context_id` (verified live: manufacturing and
  industry_job_tax pairs citing the same job — e.g. Job 679488396,
  a −57.6M build fee plus a −4.1M facility tax paid to Oblivion
  Watch, a third-party structure owner, exactly the tax the
  structure registry models). A direct join with the synced
  `industry_jobs` table gives **actual install cost per job** —
  the cost oracle validating M4's calculated estimates.
- **Curated association — the tagging flow**: expenses that carry
  no reference (multibuy purchases, material contracts, blueprint
  purchases, other outstanding items) associate to a job/plan
  through explicit user tagging on wallet entries and contracts —
  the multibuy-export → contract → tag-the-expense loop (the TODO
  multibuy item is this flow's upstream half). Player `reason`
  comments pre-fill the tag suggestion where present.
- **Revenue side**: contract and market sales of plan outputs
  associate to the plan the same way — realized returns, not just
  costs.
- **Realized P&L**: per-job and per-plan actual costs and returns,
  feeding the Market panel's realized ledger on active plans —
  actuals replace estimates as they land, closing the loop the
  running-profit readout opens (2026-11-22 market-panel design).
- Character wallet journals (`esi-wallet.read_character_wallet.v1`,
  already registered) are a possible extension for out-of-corp
  participant expenses (the distribution step) — decide at pickup.
- **Corp-LP curated balance + distribution workflow** (folded in
  2026-11-22 from M6's triage): the TLF militia balance has no ESI
  route, so the curated user-state entry and the
  distribute-to-characters workflow land here with the wallet work
  they naturally belong to. **Upstream tracker (noted 2026-11-25)**:
  [esi/esi-issues#1350](https://github.com/esi/esi-issues/issues/1350)
  is the open feature request for corporation-level loyalty points —
  confirmed impossible from ESI today. If it resolves, corp LP
  balances become a direct sync and the curated entry retires (the
  in-game distribution step stays a workflow either way — withdrawing
  corp LP to characters is gameplay, not an API).
- **Job-completion notifications' outbound half** (folded 2026-12-06
  from TODO at M9's close): the in-app cut landed with M9's lifecycle
  slice 1 (the boxes, the unread dot, the payload slots deliberately
  written for any future channel to read); email / webhook /
  Discord/Slack delivery is an owner pickup call that naturally rides
  this milestone's realized-cost work (the wallet journal is the
  realized-cost side of the same deliveries).

**Validation**: tag a material-contract expense against a Typhoon
plan's job; the industry fees join automatically; the plan's
realized ledger shows actual vs estimated install cost plus the
tagged expense; a recorded sale shows the realized return.

### Completion record (2026-12-07)

**Complete — picked up 2026-12-06 at the post-M13 fork (the owner's
call over M14-platform-blocked and M11-free-floating), landed
2026-12-07 as PRs #172–#182.**

The slices:

- **1a/1b (#172/#173)** — the corp wallet sync (balances snapshot;
  the append-only, incremental-by-entry-id journal with the adaptive
  backfill window and page-cap resume; batched party-name resolution)
  and the `/corp/wallets` browser (division cards with the
  divisions-scope names and numbered/Master fallbacks, the filtered
  journal table with counterparty/reason/Job columns).
- **2a/2b (#174/#175)** — the DERIVED job association: fee entries
  (context_id = Job ID) join industry_jobs and the CURRENT
  build_plan_jobs claims live — never stored, so fees follow claim
  rewrites automatically (the claim-rewrite invariance is tested
  through the real refresh path). Association is **opt-in per
  division** (owner direction) with the per-division baseline cutoff
  dismissing history; the browser carries the reconciliation config,
  and the Market panel's install tile counts actual against
  estimate, flipping when every claimed job's fees are recorded.
- **2c (#176, owner-directed)** — the flow chart: mirrored
  revenue/expense columns around zero with the net line, a 90-day
  default window (review-adjusted), a validated dark-mode palette,
  crosshair + keyboard-focusable hit lanes with per-period tooltips.
- **3a/3b (#177/#178)** — the curated tags: one reversible review row
  per entry (tag to a plan / dismiss; un-tag and un-dismiss are the
  same delete), the **realized ledger** on the plan detail's Market
  panel composing the automatic and curated halves (net realized =
  revenue − install actual − tagged expenses), and the tag dialog
  (the departure-guard overlay — review rounds: result-anchored
  redirects, the compact one-row form with standard controls, the
  overlay itself, distinct buttons).
- **4 (#179)** — the corp-LP curated balance + distribution (folded
  from M6's triage; esi-issues#1350 retirement seam documented):
  `/corp/lp` with the issuer picker and distribution trail, the LP
  acquisition panels joining the "Corporation (curated)" line.
- **5a/5b (#181/#182)** — the notifications' webhook outbound (folded
  from TODO at M9's close): generic webhooks (Discord/Slack ingest
  the same shape), HMAC-signed bodies, idempotent delivery rows with
  next-tick retry, the post-commit sweep at the plans-refresh tick,
  and the `/admin/webhooks` config surface with the delivery log.
  (#180 was the stacked-PR casualty of the base-branch-deletion
  trap — recreated as #181, same head.)

**Owner decisions of record**: the 1-year backfill depth with the
per-entry dismissal and per-division selection mechanisms; tagging on
both surfaces; the generic-webhook channel; character wallet
journals deferred (the out-of-corp distribution-step expenses stay
out of M16); association opt-in per division, never required.

**Live findings of record** (the first sync against the corp): the
manufacturing fee's ref_type is `manufacturing` (fee pairs:
manufacturing + industry_job_tax sharing the Job ID in context_id);
context_id is not always a job id (the join is the gate); ESI's
journal window is itself bounded (~3 weeks served — the append-only
table is essential, ESI prunes what we keep); the journal scope's
spelling is `esi-wallet.read_corporation_wallets.v1` (the singular
service token — this section's original text carried the plural
typo); current fees flow through division 1 (Master) as well as the
Industry division 5.

**Validation of record — deferred by the owner (2026-12-06)**: no
live project has run through the ledger yet; the owner will run a
real plan and reconcile its expenses and returns once one is
in flight, executing the validation paragraph above against the live
ledger. The fee-pair join, the tagging round trips, and the ledger
composition are covered by the test suite (the golden-chain exports
with real claims and fee pairs) in the meantime.

**Riding fix of record**: the transient `/corp/wallets` 500s
debugged to SQLite's snapshot-upgrade lock (a request-path telemetry
write against the tick's write window) leaving a wedged pooled
connection — `commit_retrying_locked` (rollback-and-retry for the
locked flavor) now covers the request-path ESI writers; WAL +
busy_timeout were already on from 2026-12-04.

**Deferred items**: character wallet journals (the distribution-step
expenses — revisit with the platform track); node-level tag
attribution (the API accepts node_id, no UI picker in v1); the
chart's other candidate graphs (balance over time per division);
the owner's further webhook testing (noted 2026-12-07 — later).

---

## M17 — Realized P&L analytics & the plan record lifecycle

*(Product direction 2026-12-15, from the live tagging validation: the
first real plan — Hammerhead II ×20 — ran through the wallet tagging
flow, and the owner's follow-on wants. Two halves: the lifecycle
vocabulary that keeps a finished plan's record alive and taggable, and
the analytics surfaces the accumulated ledger data makes possible.)*

**The live find that opened it (2026-12-15)**: the first plan was
ABANDONED when the work finished — the only manual terminal action —
which deleted its job claims (the ledger's automatic fee half) and,
with it the only plan, dropped the wallets tag dialog's picker to
empty while the tag glyphs kept rendering (a dead button — fixed the
same day: the glyph and the dialog now render on the same condition,
`taggable_plans`, with a note naming the zero-plans state). The
`complete` status already existed (the tick's pool-observed
auto-completion), already released container claims, already froze
job claims in place, and already stayed in the tag picker — the gap
was a MANUAL path to it and a retirement state after tagging wraps.

**Scope**

- **Mark complete (landed 2026-12-15)**: the owner's manual close-out
  for work the pool observation missed — the product can leave the
  container between ticks, so the auto-completion never sees it
  delivered. Detail button (terminal, confirms through the abandon
  pattern's dialog) + list bulk action; fires the same complete
  notification the tick would; keeps the record and its job claims
  (the abandon contrast), releases the plan's containers, and the
  plan keeps accepting wallet tags — taxes, fees, and sale income
  keep landing on its ledger.
- **Archived (landed 2026-12-15)**: the ledger's retirement —
  completed, every wallet entry tagged, the P&L realized. Complete
  is the only entry state (unfinished work abandons); the plan
  leaves the working list (a `?show=archived` toggle reaches it) and
  the tag picker, every row stays. Reversible: Unarchive returns it
  to complete, so a premature archive never dead-ends the tagging
  workflow. `archived_at` stamps the current state (cleared on
  unarchive).
- **Market analytics dashboard** *(first slice landed 2026-12-15 —
  the shell, the totals tiles, the per-plan realized rows with
  drill-down, and the wallet flow chart migrated from /corp/wallets;
  the second slice the same day: the **plan-attributed P&L
  over-time chart** — `realized_pl_series`, the ledger's two halves
  (claimed fees + tags, archived and abandoned records included,
  dismissed never) bucketed through the shared `_flow_series`
  windowing, rendering beside the wallet lens with the chart script
  generalized to bind every chart block; growth continues as #362)*:
  a dedicated surface under the Market nav group (owner direction
  2026-12-15: the Markets pages hold the market definitions, so the
  market-facing analytics live beside them) — realized P&L over time
  and per plan, built from the accumulated ledger data (fees via the
  live claims join, curated tags, journal entry dates as the time
  axis), with room to grow into the owner's fuller dashboard vision:
  comparisons, current buy/sell order tracking, markets-to-target
  suggestions, and sell-price suggestions for completed commodities.
  The per-plan/aggregate split settled 2026-12-15: **per-plan
  realized P&L lives in the plan's own Market tab** (the realized
  ledger's figures promoted to stat tiles — the dense one-line
  readout gave way; the dashboard links in, it never duplicates),
  and the aggregate page lists each plan's realized numbers with
  **drill-down into the plan** from its rows. The wallets page keeps
  balances, journal, and reconciliation — the flow chart's home
  moved with the analytics (the page's chart markup, its route
  compute, and its route test all migrated).
  *#362's remainders landed 2026-12-15/16: the **per-plan rows sort
  server-side** (the jobs/journal pattern — whitelisted keys, natural
  first directions, unknown values dropping silently back to the
  newest-first default; the composed-dict rows sort Python-side,
  stable), the **current-orders table** rides #365's corp-orders sync
  (buy and sell side by side, sells first, the derived expiry, the
  wallet division), and the **relist suggestion** (#362's
  sell-price-suggestion expansion) renders on a completed plan's
  presence block — the pricing facts at the plan's pinned market
  (floor ask, the 30-day 5th–95th percentile range where the hub is
  a region, the realized average per unit), fixed-template slots, the
  price staying the owner's. Live: the Hammerhead plan's block reads
  "floor ask 1,065,000 Ƶ · realized average 1,050,000 Ƶ per unit" at
  the pinned Amamake market; the dashboard reads the live books (the
  booster sell at Amamake, four mineral buys at Hek). The
  **markets-to-target suggestion** landed last (2026-12-16, closing
  the issue): the dashboard's **Markets to target** section — the
  commodities we're positioned to sell (live sell listings plus
  complete/archived plans' outputs, deduped, the context badges
  naming the stock) compared across every enabled hub: the floor ask
  a listing prices against, the 30-day traded pace, the book's
  saturation (days to clear), and the 5th–95th percentile range —
  best-paying first, unpriced books last, the sort itself the
  suggestion (computed states, never editorial prose). Structure
  hubs read their books but not their candles (history is
  region-keyed, the #190 precedent). Live read of record: the
  Hammerhead II compares **Amamake 1.17M ask (no candles) · Rens
  899K · Hek 859K (31.9-day book!) · Dodixie 835K · Jita 810K at
  3,360/day (2.5-day book)** — margin vs velocity in one table; the
  booster's own Amamake listing (21.9M) reads below Dodixie's 29.8M
  and Amarr's 27.8M asks. The hub set had grown to all five seeds
  plus Amamake, so the comparison carries six rows live.*
- **Plan market listings & burn-down** *(recorded as issue #365)*:
  the plan's Market tab tracks the plan's actual market presence —
  our live listings (a new corp-orders sync kind; the scope is
  registered but unsynced) and the burn-down of the output against
  realized sales (the synced wallet transactions — the ground truth
  already flowing). Yields the **realized sell rate** that feeds
  issue #190's target-quantity recommendations (the owner's worked
  example: 20 sold in 5 hours → 4/hour → a 3-day target is
  24 × 3 × 4 = 288) and the aggregate page's sell-rate columns.
  *The sync kind landed 2026-12-15 (first M17-remainder PR):
  `corp-market-orders`, the `/corporations/{id}/orders/` route under
  the registered `esi-markets.read_corporation_orders.v1` scope,
  riding the corporation pass as its seventh kind — owner-keyed,
  ETag-cached, snapshot-replaced (the route returns only open
  orders, so the table is the current presence, never history; the
  sold half's history lives in `wallet_transactions`). Live-verified
  route facts (5 live rows): the corp route DOES carry `region_id`
  (the structure-markets route doesn't), carries `issued_by` and
  `wallet_division` (corp-route-only fields), and **SELL rows omit
  `is_buy_order`, `escrow`, and `min_volume` entirely** — the
  buy-only fields drop out server-side, so a missing `is_buy_order`
  key IS the sell answer and the buy-only columns read NULL. Order
  ids are game-global (the public book's id space); the table lives
  beside `market_orders` as its owner-keyed, ownership-attributing
  twin. The live validation case: the completed Hammerhead plan's
  actual sell order (type 10152, 24 of 25 remaining) landed in the
  table on the first pass — the burn-down block's listed half.*
  *The Market tab's block landed with it (app/presence.py): the
  **Listings & burn-down** section beside the realized ledger —
  stat tiles (sold since the plan exported, listed now, the realized
  sell rate, the clears-in projection), the burn-down curve
  (cumulative sold over time against the plan's output count as the
  flat reference line — the charts module's server-rendered SVG, no
  client dependencies), and the live listings table (price,
  remaining, location, age, the derived expiry). Association
  discipline: sales join on the pinned target type only, bounded at
  the plan's export (this campaign, never the type's whole history);
  buys, materials, and incidental sales stay out. The rate divides
  the sold total by the span between the first and last sale (the
  owner's worked example's shape), and `sell_rate()` is deliberately
  its own read — #190's target quantities and #362's dashboard
  columns compose it next. Live validation of record: the Hammerhead
  plan renders **20 of 20 sold in 4.1 h → 4.9/hour, 21.00M Ƶ
  proceeds, sold out** — the owner's exact worked-example shape, the
  first real campaign through the block.*
  *#190's target-count suggestion landed with it
  (`sell_through_view`, the planner entry's Target build section):
  the realized rate (a 30-day window — a year-old burst is not the
  current pace) composed with the market's own velocity (the M15
  history candles, averaged over the window's candle count) and the
  book's saturation context (the outstanding sell volume at the
  selected hub against the traded pace — "a full book lengthens the
  sell horizon"). The suggestion follows the owner's worked example
  exactly — realized 4.88/h → 117.6/day → a 3-day horizon suggests
  353 — and is **advisory only, never auto-applied**: the count stays
  the owner's input, rendered beside the stepper with the basis named
  (the realized rate when sales history exists; the market's
  full-pace ceiling, flagged as a ceiling to discount, when it
  doesn't). History is region-keyed: a player market's book reads,
  its candles can't. Live validation: the Hammerhead planner entry
  reads realized 117.6/day · market 3,360/day at The Forge (28-day
  avg) · book 8,533 (≈2.5 days at market pace) → 353 for 3 days. The
  velocity read's M12-ranking feed (margin × velocity as the ranked
  recs' second sort key) stays #190's named follow-on.*
- **Per-item profitability** *(recorded as issue #363 — design-first)*:
  type-level gains/losses across plans — which items earn ISK and
  which burn it, feeding future build decisions. Needs an
  attribution rule first (node-level tags: `WalletEntryTag.node_id`
  exists with no picker in v1 — M16's deferred item, now load-bearing
  for this). *Settled at pickup (owner decisions 2026-12-15, the
  design call the issue asked for) and landed the same day: revenue
  attributes **transactions join → node tag → target-type fallback**
  (the market record names the sold type — the strongest signal, no
  tagging burden; a curated node pin stands in where no transaction
  matches; the plan's target type catches the residue, e.g. contract
  sales of the output), and **expenses never fall back to the target
  type** (the poison rule: unsignaled costs roll into a plan-level
  unattributed bucket on the table's footer, never a type's row).
  Costs attribute through the claims join (each fee's job claims a
  node; the node carries the type) — the automatic half was already
  type-clean. A multi-line entry splits across its lines by value
  (`_line_share`), never by count. The surface is the analytics
  dashboard's **Per-item realized** table (earns-first order, the
  burns at the bottom): Item · Sold · Revenue · Fees · Expenses ·
  Net · Plans. The view reads type-level FLOWS — the target's revenue
  row and its inputs' cost rows are separate lines; the per-plan rows
  remain the product-level P&L. Live validation: the Hammerhead
  campaign renders +21.00M on the Hammerhead II (20 sold) against
  fourteen material/component rows carrying their attributed costs
  (Dysprosium −5.39M, Robotics −4.32M, …) and a 950K unattributed
  footer across 7 entries — the owner's "which items we gain and lose
  isk from" reading exactly. The capability report's feed (#203's
  ladder) is the named follow-on. `_entry_transactions` split into
  `_entry_transaction_lines` (the type-id core) + a naming wrapper —
  one join, four surfaces, still no drift.*

**Owner decisions of record (2026-12-15)**: manual complete covers
the tick-latency miss (both draft and active may be completed by
hand); completed plans keep receiving tags (the realized ledger's
revenue side is post-completion market activity — taxes, fees,
income); archive is complete-only and reversible; abandoned plans
keep Delete as their cleanup path (archive is not a second way to
hide unfinished work); the analytics home is the Market nav group;
**a completed plan's record freezes** (the tick passes over it —
nothing re-measures a finished plan against the drifting pool) and
**its released containers never read as live associations** (the
Home chips, the multibuy staging hint, and the chain meta-line's
stage-per-facility clause render only while draft/active; the claims
stay on the row as the snapshot record); the sell-side transactions
join falls back to a division + timestamp + amount match (ESI points
a sale's journal reference at a journal row that never exists —
live-verified, 5 of 79 dangled; unique matches only, never a guess),
and the ledger's rows carry the reference type and counterparty
beside the item × quantity; **every journal-row surface shares one
implementation** (owner direction 2026-12-15): the wallet browser,
the realized ledger, and the tagging offers render the same row
facts — division labels (the corp's own names, resolving identically
everywhere), ref type, description, item lines, counterparty —
through shared query helpers and a shared Jinja cell-macro file, so
a column or join change lands everywhere at once.

**Validation of record (2026-12-15)**: the lifecycle landed against
the live deployment — the flipped Hammerhead plan (the one-off data
fix: abandoned→complete, keeping its 17 tags; the fee half stays
empty, the abandon deleted those claims) renders the realized
ledger, accepts tags from the wallets glyph (picker:
"Hammerhead II ×20 (complete)"), and round-trips
archive→unarchive. Headless-Chrome verified the surfaces; the full
test suite (1073) passed with the lifecycle routes, bulk actions,
claims survival, and picker exclusion covered.

**Open questions (park, decide at pickup)**: the dashboard's first
slice order (P&L over time vs per plan); whether the per-item
attribution rule is node-level tags or an allocation default; when
the market-facing expansions (order tracking, targeting, price
suggestions) join the dashboard; how the listings' burn-down curve
associates sales to plans beyond the pinned target type (the
attribution discipline the ledger's tagging flow uses).

---

## The sales-state round (#387, 2026-12-16/17)

The M17 lifecycle grew its post-build half — the owner's settled
chain (design of record on issue #387, the progress comments):

```text
draft → active → (complete: the ACTION) → sales → (sold out)
      → finished → (manual only) → archived
```

PRs #391/#393 landed the state machine and the archived panel;
PRs #396/#397 the durable fee capture and the completion
declaration; PRs #404/#405 the analytics restructure and the UI
consistency sweep.
**What superseded the M17-era records above:**

- **Archive's entry state is `finished`** — sold out, automatic on
  the wallet-transactions join (the sold_out notification), never
  "complete": complete is an ACTION, not a state. The
  `?show=archived` toggle retired with the **closed-by-default
  archived panel** beneath the working list (remembered per
  browser); Unarchive returns a plan to `finished`. An archived
  row's net reads **final** on the analytics page (its tags
  finished before the archive and `tag_entry` refuses retired
  plans).
- **Delete reaches the archived panel (issue #409, owner decision
  2026-12-25)**: the retirement chain keeps exactly one destructive
  exit per terminal state — `abandoned → deleted` and
  `archived → deleted` — with finished passing through archive
  first. The snapshot rows and the plan's tagged wallet entries
  cascade with the row (the FK rules); the record's analytics
  history goes with it — delete means delete, the cleanup path for
  retired records that no longer need to exist (the owner's
  Hammerhead test record was the seed case).
- **The sales state gains a manual finish (issue #518, 2026-12-25 —
  the plan-7 find)**: "Sales shows no glyph" is superseded — sold
  out still finishes the plan automatically, but the attribution
  reads only market transactions, so contract sales or a shortfall
  would hang the record in sales forever. The glyph's sales branch
  is the ✓'s twin (confirm dialog, the complete pattern), running
  the tick's sold-out transition exactly — `finish_sales_plan`,
  extracted from `sold_out_pass` and shared by both paths: the
  `finished_at` stamp, the `sold_out` notification carrying the
  join's honest counts plus a `manual` flag, so the surfaces read
  identically whichever path fired.
- **The observation clock drives its consumer (issue #524-adjacent,
  the plan-12 find, 2026-12-26)**: the correlation pass and the
  draft activation ride the jobs sync tick itself
  (`activate_claimed_drafts` beside `refresh_job_claims` in the
  tick's tail) — a fresh install claims and activates in seconds,
  never a full materialization tick later. The find: a Deuce job
  installed :37, synced :41 (the 5-minute jobs fast path), claimed
  and activated :43 (the NEXT 5-minute refresh tick) — two
  independent cadences in series, a 6.5-minute designed lag that the
  Jobs view's empty-gate note rendered as a matcher miss during the
  :41–:43 window. The gates all passed when the pass finally ran;
  the matcher was never wrong, its input was just late. With the
  consumer on the observation, the empty-gate note means what it
  was designed to mean again — a genuinely stuck state, never a
  pipeline-in-flight one. The sticky activation rule holds
  (never-activated drafts only); the materialized surfaces (meters,
  delivery, lifecycle) stay on the refresh tick's cadence.
- **Contract sales join the sold count (issue #480, 2026-12-26 —
  the plan-7 case's named follow-on)**: the association lives ON
  the plan — `build_plans.contract_id`, no FK by design (the synced
  listings prune on completion; the association outlives the row),
  with `contract_units` snapshotting the target type's quantity at
  association so the count never decays. The attribution reads the
  corp journal's positive `contract_price_payment_corp` entries
  (`context_id` names the contract — the live-verified shape)
  inside the plan's own bounds, composing as one synthetic sale
  row in `plan_sell_rate` — the bar, the burn-down, and the
  sold-out pass all read it beside market sales by construction.
  The picker: the corp's live item-exchange contracts whose
  included contents carry the target type; the Market tab carries
  the association block with the associate/clear action. The
  sold-out freeze holds — payments after the stamp belong to the
  ledger's tagging, never the bar.
- **The campaign-where (issue #494, 2026-12-26 — #490's named
  follow-on)**: the analytics dashboard's per-plan rows gain the
  traded **where** — spent per buy location, earned per sell
  location, aggregated from `wallet_transactions.location_id` over
  the tag-first association (the shared two-stage
  `_entry_transaction_rows` join — primary on the escrow
  journal_ref_id, the sell-side fallback on
  division+timestamp+amount — now carrying the location so every
  attribution surface reads one join). The tag-first rule owns it:
  an untagged trade never lands in a campaign's where, never a
  guess; NULL locations (pre-#458 history) read the unnamed bucket.
- **The campaign listing read (issue #530, 2026-12-26 — the Traded
  where column's second half, the owner's review verdict on #494)**:
  the column becomes the campaign's **Market** — the listed
  market(s) when the corporation's own sell orders are up (the
  corp-market-orders family, #365's own-orders sync), the **ideal
  market** when nothing is listed (#190's `sale_recommendation`
  engine: the highest floor ask across the enabled hubs, #490's
  decision of record — best ask, depth and velocity beside it, the
  judgment stays the owner's). This deliberately crosses #485's
  realized-first split — the owner's direction, recorded on the
  issue. The where-history (#494's landed read) rides the row's
  hover for the record.
- **The facility coverage chips (issue #438, 2026-12-26 — the
  owner's idea from the #436 rounds)**: the planner's per-activity
  facility selector flags the coverage mismatch at selection time —
  when the selection leaves a family the chain builds uncovered,
  the chip names the best alternative among the activity's other
  registrations (the strongest ME at its own security class) or
  states the structural verdict: no rig of the facility's size
  class covers the family anywhere (the Sotiyo/drones shape —
  derived from the SDE rig universe, not curated). The families
  ride #436's own walk classifications; the coverage reads the
  same `family_factors` the demand walk bills with; stations and
  no-selections never chip (the registry baseline). The
  pre-calculation mirror of the multiplies readout, before
  Calculate.
- **The blueprint chips' price companion (issue #187's remainder,
  2026-12-26)**: every plan chip on the blueprints pages carries the
  default hub's estimate — the per-unit sell (one run of the
  blueprint, the run's sell value ÷ its products per run) and the
  margin against the cheapest-ask input walk, one `catalog_margins`
  pass per page (M12's batch engine — the same read the Est. margin
  ranking uses). `MarginOutcome` gained the absolute
  `sell_value`/`profit` fields; `default_market_hub` (markets.py)
  resolves the Opportunities default for any consumer. The unpriced
  degrade keeps the honest absence; stub bills carry their flag on
  the tooltip. With the skill companion (PR #522), the issue's
  two-chip remainder is complete.
- **The combined bill complete (issue #498, 2026-12-26 — the
  multi-plan arc's buy side)**: the Hauling screen's Pickups tab
  gains the issue's four named features — the where-else
  alternatives (the other covering hubs beside each trip line,
  depth warnings excluded), the trip destinations (the ordered
  union of the lines' staging structures on the trip header), the
  overlap flag (two active plans counting the same pinned source
  against the same type read a `shared source` badge — flagged,
  never re-allocated; unpinned plans never flag), and the mode
  verdict (#307's ask-walk / buy-orders chip per trip, from the
  short-line count). The stacked demand map, the sourced walk, the
  per-plan split, and the trips themselves landed with PRs 509,
  510, 507, and 504; the #216 consumed term rides the gaps. (The
  overlap flag's pair intersection crashed on the first pinned
  pair — `read_source_pin` hands back a list, the flag assumed a
  set; fixed 2026-12-27 with the set form on both sides, PR #536.)
- **The waves-and-phases Gantt (issue #198, 2026-12-27 — the
  plan-of-plans overview's timeline half, PR #536)**: every ACTIVE
  campaign's schedule on one shared calendar axis, at the top of the
  Pickups tab — one row per plan, the wave bar's own shapes composed
  across rows (phase segments in the bar's tones, hatched dead zones,
  the wave installs as inner hairlines, phase + wave numbers riding
  the segments), and ONE shared now-line crossing every row at the
  same wall-clock point. The settle decisions live on the issue's
  pickup comment: phase segments with wave ticks (the bar's own
  granularity), CALENDAR dates as the shared zero (`activated_at`
  anchors hour 0, each observed wave install re-anchors its point
  through #325's per-wave re-anchoring — affine between knots, the
  modeled rate beyond the last), and the copy-track tail clipped to
  the build timeline (named on the row's hover, never blank axis). A
  row's fill edge is its own observed line, so the gap between it
  and the shared line is the plan's wait — visible at a glance, the
  read the per-plan bar can only caption. The one-claim correlation
  governs unchanged (each row reads its own pinned jobs through
  `plan_observation`); the 30-second live fragment rides the
  wave-live pattern (`wave-live.js` generalized to the container's
  `data-src`), the fetch-target contract intact. `app/gantt.py` is
  the shared-axis builder; the stacking scenario's projection
  (four weekly iterations) is the tests' fixture shape, and the
  first real row was plan 13 on the dev deployment.
- **The approved plan state (issue #538, 2026-12-27 — the lifecycle
  split: demand visibility decoupled from the clock)**: a new
  `approved` state between draft and active. Activation had been
  doing two jobs at once — the only "this plan is settled" signal
  (the demand joins the pickup bill) AND the clock (`activated_at`,
  the observation's zero anchor). The approved state splits them:
  Approve (✓, the draft's preferred glyph with ▶ direct activation
  still beside it — approval is never a gate) settles the plan, and
  its input demand rides the Hauling pickup bill and the Route
  tab's pickup half while the clock stays unstamped; Activate
  (manual, or the claimed-install auto-flip — the never-activated
  sticky rule widened to the state) stamps the clock when the
  materials reach their home locations; Unapprove (↩) is the way
  back to draft. The Gantt and the deliveries' still-building read
  stay ACTIVE-only (an approved plan carries no calendar anchor);
  every mutable gate and claim-visibility read keys on the new
  `WORKING_STATUSES` set (draft, approved, active); abandon applies
  from approved as from draft; the badge reads cyan (in motion,
  gathering — distinct from active's green); the bulk bar carries
  **Approve** (the owner's multi-select ask — drafts settle in one
  shot, the primary chip) beside its Activate, which lifts approved
  plans with drafts.
- **The pickup markings (issue #540, 2026-12-27 — the double-buy
  bridge)**: the Hauling bill's trip lines carry a picked-up count —
  the shopping state between buying an item and the sync measuring
  its arrival. The settle decisions live on the issue: a per-line
  QUANTITY (the input prefills with the remaining — one click marks
  the whole line, an edit covers the partial buys at short books),
  struck-in-place rendering (the trip keeps its shape; the walked
  ISK/m³ net to the remaining share, the mode verdict's short count
  with them), and a server-side per-type table (`hauling_pickups`,
  migration 0061) that prunes itself when the type leaves the bill —
  the marking is the bridge, never the record. The marking POST
  clamps to the line's current need and lands at the acted row
  (#523's anchor lesson); the netting applies to the pickups, the
  anchored comparison, and the Route tab's manifest alike.
- **The per-plan derivation cache (#540's round-trip fix, #329's
  pattern generalized)**: the owner's find — the marking round trip
  took seconds. The profile: `_hauling_demands` (1.7s — the demands
  walk: materials, consumed maps, ore recomposition, invention
  inputs) ran TWICE per marking click (the POST's validation and the
  redirect's render), and the page render paid it on every visit.
  The fix generalizes the schedule cache's machinery into a
  per-plan derivation cache in the scheduler (keyed (kind, plan,
  generation), `cached_derivation`/`store_derivation`): the tick's
  bump clears wholesale, a mutating route's
  `invalidate_plan_schedule` drops the plan's derivations beside its
  schedule, and the jobs sync's claims pass clears derivations alone
  (`clear_derivations` — the claims feed the consumed term; the
  schedules read none of it, so the generation stands). The ore
  pin's route gained the invalidation it had been missing (a #503
  pin recomposes the bill). The marking POST validates against the
  cached walk (~4ms) and the landed page renders from it — the
  round trip dropped from 4–8s to ~0.5s.
- **The workflow view (2026-12-27, #538's follow-on — the owner's
  Jira-style ask)**: the plan lifecycle's transitions live as data
  (`BULK_ACTION_SOURCES`, each bulk action's source statuses) and
  the Plans list's bulk bar renders FROM the map — every row's
  checkbox carries its plan's status, every chip its source set,
  and the page script offers only the transitions the selection
  can actually take, the inapplicable chips carrying [hidden]
  (nothing selected: the hint stands alone — the workflow panel
  needs a context). The map is the contract: the bulk route
  validates against it (the applicable-subset rule as data, the
  if-chain's conditions no longer a parallel that can drift), and
  the chips are only the view — with scripting off, every chip
  submits and the server holds the rule. The owner's first-pass
  find rode the same lesson as #497: the global button styling
  outranks both the UA stylesheet's hidden handling AND its
  disabled grey-out, so the author rule (`.bulk-bar [hidden]
  { display: none }`) must say the hiding itself — a disabled chip
  wearing full custom colors read as "nothing changed".
  Unapprove and Finish join the bar beside their detail twins
  (#518's manual close-out gains its bulk form — the sold-out
  transition runs exactly, the manual flag riding the
  notification), so every defined transition is reachable from the
  list; Finish confirms through its own dialog, the reversible
  transitions never confirm.
- **The plan Market tab's tagging offers (issue #542, 2026-12-27 —
  the window floor, pagination, and the partial tier)**: the offers
  were a GLOBAL recent-10 — every plan's tab showed every campaign's
  purchases, a wall of "matches X's bill" badges, a 10-row cliff,
  and no guidance for mixed baskets. The settle decisions on the
  issue: the offers start at the plan's **approved_at** stamp
  (migration 0062 — the Approve actions stamp it, Unapprove clears
  it, existing rows and direct-activated plans coalesce to
  created_at), no ceiling (a completed plan still offers its
  post-completion stragglers — the #520 hazard warnings live on
  that panel); the window paginates (20 a page, the shared windowed
  pager riding the tab state); a **partial tier** reads mixed
  baskets ("N of M lines in this plan's bill", the cyan hint tone —
  in-window only, never beside a full match or the post-completion
  warning); and the destination badge rewords to **another
  campaign's buy → {name}** (the arrow naming the destination). The
  buy-match hints' own windows key on the approval floor the same
  way.
- **The ready-to-build flag (issue #544, 2026-12-27 — the owner's
  backlog ask)**: the plans list's rows carry the readiness read for
  the gathering and building states — a green **ready to build**
  badge when every raw line is measured-covered (no gaps: the waves
  can schedule), a **N missing** badge naming the count when types
  still gap. The read IS the hauling bill's own demand derivation
  (the multibuy gap composition), shared through the per-tick
  derivation cache — the badge and the pickup bill can never
  disagree. Approved and active only; the wave-level granularity
  (first-wave ready, the next-wave-blocked flag) is the named
  follow-on on the issue.
- **A missing blueprint names where it belongs (issue #545,
  2026-12-27 — the owner's plan-16 find)**: the plan's target
  blueprint (a faction BPC, no invention activity) read Missing with
  a bare dash where its location belonged — and the owner's flow
  exposed the Refresh gap: the button synced assets ALONE, so a
  freshly-moved blueprint stayed invisible until the blueprints
  sync's own tick. The roster's missing rows and the wave-setup
  sheets now name the destination — **not in the pool — stage it at
  {the facility the job installs from}** — and the Refresh syncs
  the corp's and the main's blueprints beside the assets (the plan
  page's live reads all read the pool). The live investigation
  stands on the issue: the synced pool genuinely held no such
  blueprint anywhere, corp or character — the gate read honestly.
- **The ledger items associated against a plan (issue #548,
  2026-12-28 — the owner's plan-16 find)**: the auto-captured fees
  itemize as the realized ledger's rows (kind "Install fee", the
  entry's own facts, the job's id on the note cell, NO untag action —
  the capture is the record) beside the curated tags, so an untagged
  plan's automatic association reads as items instead of tile
  totals alone; and the offers' full-match rows carry the quiet
  green tint (the likely-related sales rows' own styling) — the
  which-are-related signal back after #547's badge removal killed
  the chips, row shading instead of repetition.
- **The ore-composed plan's minerals bill as-if-purchased (issue
  #550, 2026-12-28 — the owner's rule)**: buying compressed ore for
  the campaigns means the minerals return from refining — the shared
  purchase can't tag per-plan (the stacked bill buys it across
  campaigns) and the refined minerals carry no wallet entry of
  their own. The per-plan attribution lands at the consumption side:
  an ore-composed plan's raw-mineral rows join the realized ledger's
  imputed walk (#413's buffer convention extended) — the full
  requirement at the pinned buy market's ask walk. Raw-composed
  plans never impute (ordinary purchases, the tags' own account);
  move-marked rows stay the move walk's (the explicit marking wins,
  never double-counted). The ore purchase itself stays untagged —
  the imputed lines are the attribution.
- **Claimed BPC runs leave the Opportunities pool (issue #552,
  2026-12-28 — the owner's rule)**: once a BPC set is fully
  associated with an active or approved plan (or consumed), it is
  not a new-build opportunity — the campaigns in flight are
  building it. The scan nets the working-status plans' blueprint
  demands off both its pool reads (the existence set through
  match_catalog → build_pool_facts → usable_blueprint_types, and the
  row-level owned_map — the runs-short chip's pool and the selected
  ME), so a fully-claimed type reads a blueprint gap (a near-miss
  behind the toggle, the missing slice's own). Originals never
  claim (a BPO always builds more); drafts and post-build plans
  never claim; the capability census stays unclaimed (its read is
  what the corp is positioned to produce, campaigns or not); the
  invention-source claims are the named follow-on.
- **The Auto pin resolves the imputed line (issue #555, 2026-12-28
  — the owner's analytics gap find)**: the imputed cost line (#413's
  buffer moves, #550's ore-composed minerals) read ZERO on every
  current plan — all carry the AUTO buy-market pin, and the walk
  only resolved a specific hub. The Auto pin now rides the
  multi-hub cheapest ask walk (#490's engine, the pickup bill's
  own), a specific hub keeps its book, and the zeroed floor stands
  only when nothing resolves. The verified decomposition (live):
  every campaign's realized fees + tagged + imputed ≈ the pin's
  input+install estimate — the cost side of the analytics gap
  closed; the remainder is the revenue side (the sell-down's
  tagging proceeds). No double-count: the tagged entries are the
  faction items, the minerals ride the imputed line.
- **The realized overrides the estimate (issue #557, 2026-12-28 —
  the owner's rule, riding #555's approval)**: a tag naming a mineral
  covers that type's quantity (the imputed demand nets per type,
  required − tagged, clamped at zero); a tag naming a compressed ore
  covers the minerals its refined yield produces at the plan's own
  pinned context (the Ore tab's own refiner/rig/security/implant
  reads). The imputation steps aside for whatever the tags actually
  cover — never double-counting, never a free input either. Tags
  naming anything else cover nothing here (not the imputed line's
  subject).
- **The ore composition nets the consumed term (issue #563, 2026-12-28
  — the plan-18 find)**: every raw composition reads `gap = required
  − consumed − available` (#216 slice 4), but the ORE composition
  never got the term — `ore_panel_view`'s basis solved `required −
  available`, so an ore-composed mid-execution plan read a PHANTOM
  ore bill on three surfaces (the Ore tab, the buy export's
  replacement mode, the combined bill's per-plan stack — the
  plans-list readiness badge and the Pickups tab) while its minerals
  read covered: plan 18's chip said "4 missing" with all jobs matched
  and nothing short anywhere else. The term now threads into the
  panel's own gap basis and all three callers pass it — the panel is
  the one source — so the ore bill solves for the REMAINING mineral
  need, and a fully-consumed plan reads no ore at all (the panel
  hides with its tab; the export composes the raw mode's netting —
  nothing). The `unmet` honest floors and degrade paths stand
  unchanged.
- **Raw materials account everywhere (issue #565, 2026-12-28 — the
  owner's no-matter-what rule)**: the analytics rows' expenses read
  tagged-only, so plans whose materials were never tagged (refined
  from the shared compressed-ore purchase, pulled from buffer) read
  **0.00 ISK** while the imputed line sat beside them in the net —
  the row didn't add up. The rule supersedes #550's carve-out
  ("a raw-composed plan never imputes"): EVERY plan's raw rows
  (non-move-marked, non-purchase-line) impute at the ask walk,
  composition-independent — raw materials account no matter what,
  the tags making it accurate (the realized overriding the estimate
  per type, #557 generalized beyond minerals: a tag naming an
  imputed type covers its quantity; a compressed-ore tag covers its
  refined yield as before) and the ask-walk average standing in for
  the share they don't. Move-marked rows keep their own walk (#413);
  purchase lines stay the tags' account. The ledger gains
  `expense_total` (tagged + imputed) and every expenses surface reads
  it — the analytics rows and totals tile, the sort, the plan's
  realized-ledger tile — and the sell-down projections (the
  potential net, the break-even date, the recovery curve) carry the
  same basis. **The plan names its break-even** (the owner's second
  ask, refined 2026-12-28 by the definition of record): the Market
  panel's summary tiles read the per-item **floor sell rate** — what
  the output can LIST FOR, at the station the campaign lists at
  (the pinned sell market; an Auto pin resolves to the recommended
  sale location), so the build pays for itself with zero profit or
  loss once that station's taxes are paid. The basis is the
  LEDGER's own accounting — install (the captured fees, the pinned
  estimate before any land) + expenses (tagged + inferred); the
  taxes are the station's OBSERVED rates (the wallet's record:
  sale levy + listing levy, never CCP's formulas), and the floor is
  basis ÷ units over (1 − drag). A region hub or an unobserved book
  reads the NET floor with the degrade named; buffer pulls bill
  as-if-purchased (#413), and the tile degrades to "waiting on the
  ledger's basis" only when nothing composes.
- **The fee association is a durable capture** (`build_plan_fees`,
  issue #394): M16 2b's claim-join invariance — fees follow claim
  rewrites automatically, nothing stored — is superseded. The
  capture pass rides the claims pass, writes once, and the record
  outlives the claims' own departure at completion; the
  per-division **baseline no longer gates fee association** (a
  claimed job's fee is mechanical expense, never curation noise —
  the division opt-in stands).
- **The completion is a declaration** (#395): the build record
  stamps complete at every active → sales transition (delivered at
  qty, stage complete — observed delivery or not, the ESI-lag
  rationale; migration 0052 carried it to existing records), and
  the plans list's post-build rows track the **sell-down** (units
  sold against the target, the burn-down's own basis).
- **The charts lock to the last 30 days** (M16 2c's 90-day default
  superseded), always scaled to the full window (sparse data
  zero-filled at its true position); the wallet flow renders on
  BOTH the analytics dashboard and the wallets page (one shared
  macro); the per-item / current-orders / markets-to-target
  sections fold into closed panels; and the markets-to-target list
  bounds itself — the plan half reads the last 30 days of
  deliveries, one linked chip per commodity drilling into the
  `?target=` filtered per-plan view with a clear control.
- **The UI vocabulary unified**: every expanding panel wears the
  phase-panel card (white headers); the capability table sorts per
  column header (the jobs/journal pattern); the dropdowns follow
  the backdrop rule (grey-backed on the black page, black-backed on
  grey panels); the main view locks its 84rem target width (narrower
  windows scroll); and the documentation screenshot pass was
  dropped — the user guide stays text-only, PR and issue evidence
  reads as text updates (#197). The plan detail's summary tiles
  read as a **2×4 grid** (owner direction 2026-12-28): the row had
  grown to eight tiles and the single line squished them — four
  columns give every tile its width, the post-build P&L completing
  the square; the generic auto-fit stands everywhere else.

**Filed follow-on**: #406 — the scale sweep (bound and test every
unbounded surface; the markets-to-target lesson generalized).

---

## Plan-display revisit (2026-12-08, PRs #228–#233)

The design session following the #216 soak's flag that PR #224's
where-from visibility was "functional but not obvious enough"
(multi-source inputs and locations inadequately addressed). The owner
widened it in-session to three problems — where-from visibility, the
blueprint roster, and the wave job setup sheets — and folded
issue #225's hangar-sources rework in (the selector and the
rendered source display are one conversation). The owner's rationale
of record: the
operation now aligns **multiple plans against specific containers in
hangars** for component tracking, so per-plan sources stay explicit
and single-pool confusion is designed out ("we're being more
intentional about how we're running the plans now").

**Decisions of record:**

- **The location-path vocabulary** — one resolver, one format,
  everywhere a place renders: `Structure · Div n (name) · Container`,
  outermost first. Division names persist from the already-fetched
  divisions payload's hangar half (`hangar_divisions`, PR #228);
  container chains walk the owner's asset snapshot (container contents
  excluded from loose buckets at the source, so divisions and offices
  never mis-attribute — PR #229/#231).
- **The Blueprints tab is a full roster** (PR #230), reversing the
  mockup-era "summary line plus exceptions beats 15 green rows"
  rationale: every build node with live status (BPO / BPC only / Runs
  short / Missing) and full location depth, status-grouped. Purchase-
  sourced nodes drop out. The tab renders for **active plans too** —
  tracking blueprints to completion is exactly when it matters;
  Participants stays draft-only.
- **Default = measure nothing** (PR #231, issue #225's settled design,
  superseding M6's source-from-all default): an unpinned plan reads
  the full requirement as the gap. The selector regroups per structure
  — office row (all its hangars at once; selecting it subsumes its
  divisions, never double-counting), named divisions, containers
  nested under their hangar, personal hangars — with "Measure nothing"
  the checked-by-default clear-all row. Legacy test/validation plans
  were deleted rather than migrated (nothing active; plan 18 kept as
  the current surface).
- **The where-from surfaces share the vocabulary** (PR #232): source
  chips (tinted kind tag + label, path on hover) on the materials
  intro and the wave installs overview; stacked `qty  path` stock
  lines per material row (replacing the run-on from-line); the
  chain-tab blueprint badges split into badge (kind + owner, warn tone
  when runs-short) + muted path chip, live-read.
- **Wave install tiles carry setup sheets** (PR #233): an
  always-visible how-to-configure block — the selected blueprint's
  live location path, input/output as the claimed home container's
  full path (copying reads input —). The per-card `output →` one-liner
  is superseded. Invention batch cards carry the same sheet plus the
  run-in structure (copying pin → manufacturing fallback — a dedicated
  invention facility pin is the filed follow-up) and the decryptor's
  yield line.
- **Verification surface**: a fresh plan against the __002 container
  (the older plans predate current configurations — not
  representative).

**Deferred:** per-node input/output container assignment (v1 renders
from plan-level pins; the materials stock lines show physical reality
against the expectation); the dedicated invention facility pin (filed
from this session).

## The consumed term (#216 slice 4, 2026-12-25)

The delivery-alignment arc's closing slice, designed and landed in
one session over the owner's soak verdict. The mid-execution find
drove the scope: once jobs install, their consumed inputs read as a
permanent false missing (EVE consumes at installation, the synced
assets lose them, and the coverage math read required − available
forever — the plan's own completed work counted against it). The
approved shape — **job-driven consumption accounting: the installed
job IS the consumption fact** — over both recorded alternatives:
time-window stock-delta (fragile — the observed 30-minute ESI
propagation lag, cross-division moves, overlapping windows; it
reconstructs what the app already knows) and journal-extension
(manual, and the wallet journal's industry entries carry ISK events,
not material lines).

**The term**: `consumed[type] = Σ claimed jobs' runs × per-run
inputs` — runs-proportional against the node's own ME-adjusted bill
(exact at integer boundaries; internal consistency over external
exactness), claimed runs capped at the node's. The invention half
composes the same way: installed attempts (the batch ledger's
`attempts_installed`) × per-attempt inputs via the same
`overlay_input_demands` basis the ceiling bill reads. Derived per
render from the live `BuildPlanJob` correlations — **no schema
change**, never persisted, the #325 obligation grid untouched
(redeal.py's stability rule holds by construction). This is the
input-side mirror of #325's delivered-fact gate: outputs *landed*
gate downstream readiness; inputs *consumed* retire from the
acquisition story.

**The gap math gains one term** — `gap = required − consumed −
available` (floored) — across the acquisition table (gap, meter, and
pct read the satisfied share; `on_hand` stays physical, the consumed
count a muted readout beside the meter), the multibuy and buy-gaps
compositions (raw mode, the ore-replacement mode, the combined
bill's per-plan stack), the invention-input rows, and the stock-gap
gating meter (consumed counts as progress; stock covers only the
remaining need). A consumed quantity never re-enters a buy list.

**Cancel semantics** (the implementation's refinement of the design
note, the soak-verified fact): the term reads CLAIMABLE_STATUSES
only — the same statuses the claims carry — so a cancelled job drops
its claim on the next correlation pass and its consumption drops with
it: its materials genuinely re-enter the missing set, because the
plan must re-acquire them to redo the work. **Verified in-game
(owner, 2026-12-25): a cancelled job does not return its materials —
consumed at job start** — the claim-status behavior is the recorded
fact, not a hedge. **Out-of-app installs stay invisible by design**
(owner direction): an uncorrelated install surfaces only as a stock
change — the honest read of an install the app did not recommend.

**The installed-wave floor** (issue #559, owner direction
2026-12-28 — the plan-17 find): the claims are the wrong sole basis
for "this work already consumed its inputs". A pre-export install
(a job starting seconds before the plan's export never clears the
matcher's date gate) and a delivered job aged out of ESI's sync
window both leave a permanent phantom gap — plan 17's live read:
every mineral "not found" in stock with a quarter of the bill
tracked for work that had already run. On an ACTIVE plan with
identified jobs, the term now floors at the wave model's obligation
through the **frontier wave** — the highest wave the credited jobs
reach, placed by the same cumulative per-node bookkeeping
`credit_wave_jobs` applies (observation-anchored, never the model's
clock; no credited jobs, no floor). Waves install serially under
the delivered-fact gate, so a credited job in wave N means
everything through N installed and the game escrowed those inputs at
install: completed waves and everything "used prior to the start of
the current wave" consume, up to and including the current jobs —
the whole demand through the frontier reads delivered and leaves
every tracking surface (the acquisition table, the multibuy, the
stacked bill, the readiness badge, the stock-gap meter). Copy
entries never count (a copied run consumes nothing). The floor is
claims-independent — a node whose wave installed around credited
work consumes even when the matcher never claimed its jobs — and
`max`es with the claims' share so early-started work beyond the
frontier keeps its own consumption. The cancel carve-out holds
the #216 rule beneath it: cancelled jobs matching the plan's build
nodes (blueprint, reconciled activity, the export-date gate — no
facility-location gate, the subtraction erring toward tracking)
subtract their runs from the floor, so a redo's materials re-enter
the missing set. Drafts and post-build plans keep the claims-only
term — the floor is the active plan's execution read, and the
sticky rule keeps a deactivated plan's tracking honest. No schema
change; render-time only; the #325 obligation grid untouched.

**Soak verdict of record** (owner, 2026-12-25): station containers
are the proven working path (2–3 soaks, claims release on completion
and abandonment); the locked-audit-log-container pin closed as moot;
move-time sufficiency checking against the app's target counts is the
established workflow — no new pre-install surface wanted; and the
cancel-return verify closed the arc — consumed at job start, nothing
returned.

**Deferred**: the realized-ledger feed (consumption costing for
per-item profitability — consumed materials are internal transfers
with no cash event; M16/M17 handle the ISK events).

## Later tracks (from TODO, not re-planned here)

- **Reprocessing & acquisition efficiency** (noted 2026-11-16;
  direction extended 2026-12-02; shape settled 2026-12-09):
  extends M5's raw-material acquisition table from "what to obtain"
  into "how much ore/ice to process for it" — yield math for
  reprocessing compressed veldspar et al. from character skills,
  implants, and structure bonuses (rigs, security status; the
  faction-warfare bonus is cut — the 2026-12-09 planning pass found
  no such term in the current in-game formula). Deliberately out of
  the chain planner, which stops at the raw material input; the
  planning pass (issue #188, milestones approved 2026-12-09) settled
  the surface: an **Ore panel on the plan detail page** against the
  acquisition table first — a standalone calculator page is a later
  track. Natural pairing with
  M13's skill recommendations (Reprocessing skill family). **The
  2026-12-02 extension (owner, from the cost-basis review): an ORE
  PURCHASE CALCULATOR** — buy compressed ore at market, refine with
  the roster's skills, and source the minerals that way instead of
  mineral buy orders, "which should give better overhead values."
  Reference code exists — **Triff.tools** (the owner's prior ore
  calculator; reviewed in the 2026-12-09 planning pass on #188 —
  GPL-3.0-or-later, credited by name and license wherever the
  implementing code pins its constants and approaches, per the
  2026-12-09 license review; the central credit record is
  THIRD_PARTY_NOTICES.md). Integration point now concrete: the
  Market panel's cost-basis control is where an ore-refine basis would slot —
  mineral terminators priced at the cheaper of the market basis and
  the compressed-ore path (ore cost ÷ character yield), feeding the
  from-zero readout and M12's ranking the same way the other bases
  do.
- **Platform / administration**: local user accounts, admin menu,
  observability. Becomes a prerequisite once more than one human uses
  the app (and a hard one for M14's bidding). The sync-observability
  slice (sync status, rate limits, staleness) is pulled forward out
  of here into M15's world-state band (2026-11-19) — the rest of the
  track stays put, now tracked as GitHub issues (see TODO.md's
  index). **The hosted multi-account end-state of this track is now
  assessed and planned (2026-12-06) in `HOSTING.md`** — a phased,
  slice-tracked roadmap (feasibility verdict, PostgreSQL and RBAC
  evaluations, six phases, ~3.5–5 months) migrating toward a hosted
  service while the app remains local/personal until a deliberate
  cutover; issues #192/#194/#195 and M14's unblock fold into it.
- **CI Node 20 deprecation bump** (cleared 2026-11-17, PR #24) and the
  smaller items — live as GitHub issues (migrated from `TODO.md`
  2026-12-07; see its index).

---

## Open questions (park, decide at milestone pickup)

*(Audited 2026-12-06 at M9's close: every entry below now carries its
resolution or its parking spot — the section reads as history plus two
live parks, not an open list.)*

- Catalog merge rule details (SDE name vs. `universe_types` resolved
  name) — **resolved at M2 (2026-11-23): SDE authoritative,
  `universe_types` only names ids the dump lacks** (write-once
  universe rows would pin stale names); the `#<id>` fallback covers
  orphan products.
- One plan, multiple facilities: does a plan pin every node's facility
  at export, or re-pick facilities as the plan progresses? — **resolved
  at M6 (2026-11-24): pinned at export** (`facilities_json`, the
  registry-edit-never-moves-a-plan rule); adjustments are a Re-run
  fork.
- Blueprint selection policy when several copies/BPOs exist — BPOs
  may be duplicated, each with its own ME/TE, alongside copies of
  varying runs (best ME? most runs? user pick?) — **resolved at
  M5/M8 (2026-11-24/12-01): the resolver prefers published producers,
  the owned-blueprint overlay reads the synced pool** (originals by
  best ME; a mixed BPC pool computes the bill at owned ME/TE with the
  invention overlay modeling only the top-up — M8's v1 simplification
  of record).
- Can corporate plans draw from members' personal inventories as a
  fallback pool, or strictly the corp offices? — **resolved at M6
  (2026-11-24): material sources** — corp offices by default, personal
  hangars opt in per character per location.
- Invention: fixed decryptor choice per plan vs. comparing decryptor
  EVs in the planner UI — **resolved at M8 pickup (2026-12-01): fixed
  per plan for v1** (the ≈1%/ME-point argument); EV comparison stays
  later polish.
- Skill→efficiency mapping (which skills carry material vs time
  gains, per activity) — resolved *empirically* at M13 by targeting a
  complex build (T3 destroyer, Carrier) once the efficiency math
  exists, not by pre-research. T1 = time reduction only; T3
  components and advanced reactions have material gains.
- T3 production mechanics: how subsystems, relics, and reverse
  engineering actually interface with the invention family — **resolved
  at M8 pickup (2026-12-01)**: the chain program established the SDE
  shapes (the relic carries activity 8; grades set probability and
  runs per success; multi-product recipes; no job-lock) and M8 landed
  against them — the Jackdaw golden test is the validation.
- Pipelining semantics (clarified 2026-11-19): **scheduling on the
  dependency graph instead of the wave boundaries, in both
  directions** — a job associated with a future wave can be pulled
  into an earlier wave when its specific inputs become available
  before the current wave's job set completes, and a job can run past
  its wave's fixed end, delivering into later waves on partial
  deliveries (reaction chunks feeding early builds; BPCs building as
  they finish copying) — distinct from **wave parallelism**, which
  installs independent jobs together and is already handled (waves
  mix phases and activities by eligibility; branches with no in-chain
  producer, like invention, run alongside everything). What
  pipelining changes is the **eligibility gate**: today a job is
  eligible when its phase's inputs are fully delivered (T_in = the
  deeper phase's scheduled end); pipelining gates per edge instead
  ("this job's inputs exist"), and wave membership becomes an
  install-time grouping, not a gate. Costs: chunked job sizing (a
  25-run job splitting 10+15 pays per-job rounding and fights the
  even-split deliver-together objective), a finer progress story
  (phase percent blurs when the next phase starts early — M6's
  required/available/delivered needs chunk granularity); payoff:
  every dead zone shrinks. The hybrid copy strategy is the one
  hand-built pipelined edge. The `reference/chains/TYPHOON-CHAIN.md`
  proof-outs are deliberately serial. **Decided at M9 pickup
  (2026-12-03): v1 ships serial-only** — the eligibility gate stays
  "phase complete"; wave paging's Early start control remains the
  owner-facing manual pipelining; the question reopens with post-M9
  evidence from a chain where wave boundaries (not BPO copy queues)
  gate the schedule. See `reference/GLOSSARY.md`'s pipelining entry.
  **Wave paging — pipelining's UI preview** (2026-11-22, landed on the
  Typhoon reference set): the job-allocation section pages through
  waves (`‹ Wave ## ›`) — historical, current, future — with the
  current wave always the default view until it completes. Future
  waves render per-job readiness: a job whose inputs arrived early
  shows eligible with an **Early start** control (a per-job owner
  choice, never automatic — the owner views a future wave and starts
  what's available), and early-started jobs appear in that future
  wave as pre-started, counted in the plan. This delivers
  pipelining's owner-facing mechanics without pipelining the
  scheduler: the serial wave model stands until the M9 decision,
  while early starts accumulate against the plan regardless.
- Recurring commodities across phases (surfaced by
  `reference/chains/CHARON-CHAIN.md`, 2026-11-18): the same type can
  appear in multiple phases when its consumers sit at different
  depths (Charon: fuel blocks at phases 1–3, PO/RCF at 3–4; Crash
  chain: Nitrogen Fuel Block at three levels, Water at two). Build
  one merged campaign at the earliest need, or per-phase campaigns?
  Merged is simplest but ties up inputs early; per-phase is
  pipelining-adjacent — and the Crash chain (2026-11-20) priced the
  question: level-split run rounding bought 40 extra Nitrogen blocks
  against the merged campaign at ×100 (47 vs 46 fuel-block runs).
  The Hel chain (2026-11-21) makes it definitional: all four
  fuel-block types recur at three levels each and six reaction
  products at two, against a 10,478-run reaction layer — per-phase
  campaigns would duplicate thousands of runs. — **resolved in
  practice by M5/M9 (2026-11-24/12-04): the resolver emits per-phase
  nodes for recurring types and the serial-wave v1 scheduler consumes
  them per phase**; a merged-campaign optimization reopens only with
  pipelining, if ever.
- Invention pins (surfaced by `reference/chains/PANTHER-CHAIN.md`,
  2026-11-19; extended by `TRIMARK-CHAIN.md` / `RAGE-CHAIN.md`,
  2026-11-20; **settled at M8 pickup, 2026-12-01**): the invented-BPC
  base ME/TE is pinned **2/4** (owner decision, from the Rage
  live-BPC reconciliation: base + Attainment reproduces the owned
  ammo BPCs' 14 runs / ME 1 / TE 8 exactly, while the owned rig BPCs
  at 2 runs / ME 0 / TE 0 match no decryptor row from any candidate
  base; the −4/−4 community-doc value is stale). BPC runs per success
  come from the SDE activity-8 product quantity (1 ships/rigs, 10 T2
  ammo — with the rig counterexample above). **Alternative-product
  semantics pinned**: sibling successes are by-products (usable,
  sellable — the roster's 8,595 Javelin missiles are the live
  precedent), outcomes are mutually exclusive (at most one product
  per attempt; the target's probability is its own row), so siblings
  ride on target-failure attempts in the EV math. Still open as
  data-table entries: whether skill levels modify invention
  probability (assumed not, post-Crius) and the T3 grade-set ME/TE.
  Decryptor modifiers themselves ARE pinned (live ESI dogma,
  2026-11-19, carried in `reference/chain_expand.py`'s `DECRYPTORS`).
  — M8.
- Mixed-activity phases (surfaced by `CHARON-CHAIN.md`): phases that
  mix manufacturing and reaction items schedule through the
  slot-hour formula in the reference model (the BPO-bound reaction
  branch only triggers for all-reaction phases). Refine for mixed
  phases. — **resolved at 9c (2026-12-04): the app scheduler places
  jobs per node against its activity's slot pool** (BPO-bound
  reactions via the blueprint job-lock, manufacturing via the pool),
  never branching on phase composition — mixed phases schedule
  natively.
- Availability meters beyond material stock (surfaced by
  `TRIMARK-CHAIN.md` / `RAGE-CHAIN.md`, 2026-11-20): (a) **run-pool
  arithmetic** — plan run-need vs owned invented-BPC runs of the
  right type, summed across copies, with the shortfall routed to the
  invention layer at a confidence target (the Rage chain's 98/100
  edge); (b) **invention-input sufficiency** — source-BPC runs vs
  attempts bought, an availability check rather than a schedule when
  pre-stocked (the Trimark chain's 130-run corp inventory); (c)
  **deterministic over-delivery** — reaction batch minimums and
  multi-run invention successes produce surplus-expected quantities
  that belong in the same expected-plus-confidence presentation as
  probabilistic inputs, or the plan rounds targets up to batch size.
  — **resolved by M8/M9 (2026-12-01/05): the invention overlays carry
  the run-pool arithmetic, 9d slice 2's earmarks the input netting,
  and the lifecycle loop's residue both directions (banked surplus +
  stranded materials) the over-delivery presentation.**
- Copy-layer sizing (surfaced by `TRIMARK-CHAIN.md` /
  `RAGE-CHAIN.md`, 2026-11-20, per product direction): T2 plans model
  copying their invention inputs from BPOs — BPC count is the
  invention-parallelism knob (job-lock: one attempt per BPC at a
  time), copy wall-clock is split-invariant (total runs × copy rate ÷
  BPO count), so the sizing rule is BPC count = min(attempt budget,
  invention slot pool), runs per BPC = ⌈budget ÷ count⌉. Design
  consequences: (a) the copy phase can own the wall-clock (Trimark:
  18 h BPO-bound vs 6.5 h invention at full parallelism), making BPO
  count a bottleneck asset; (b) the copy→invention hand-off is the
  cheapest pipelining edge in the model (completed copies can start
  inventing immediately — no material dependency); (c) max
  parallelism commits the full attempt budget before any success
  information, so staging trades wall-clock for early-stop savings;
  (d) owned source-BPC runs remain an availability overlay that can
  zero the phase. — **resolved at 9d (2026-12-05):
  `invention_copy_demand` implements the sizing rule (BPC count =
  min(remaining attempts, free research budgets), even split capped
  by the source's mpl) and the copy track models the BPO-bound
  queue.**
- Copy destinations: **Copy → Invention vs Copy → Manufacturing**
  (surfaced by `TRIMARK-CHAIN.md` / `RAGE-CHAIN.md`, 2026-11-20, per
  product direction; `PANTHER-CHAIN.md`'s BPC-pool note is the live
  example). The copy phase is one activity with two consumption
  use-cases, and the next consumer of the copied runs determines
  which: **invention** copies are structurally mandatory (invention
  consumes BPC runs — BPOs cannot be invention sources; 1 run per
  attempt, burned on failure; budget = attempts bought at a
  confidence target), while **manufacturing** copies are an economic
  option over the BPO's job-lock (copy-vs-direct, break-even, slot
  ceiling, min-BPOs — the Typhoon analysis; runs consumed
  deterministically into units, budget = run-need). The chain's
  structure picks the mix: pure invention-destination when the source
  BPO's product isn't itself built (Trimark, Rage — T2 BPCs
  additionally cannot be copied, so their manufacturing has no copy
  option at all), pure manufacturing-destination in T1 chains
  (Typhoon, Charon), and **both in one copy wave** when the invention
  source's T1 product is also a build input (Panther: the Typhoon BPC
  pool's 52 runs feed 10 invention attempts and the hull build's 1
  run). The copy wave itself is destination-blind — the destination
  lives in the run earmark, not the job. Design consequences:
  (a) the same BPO's copy queue must merge both demands (the M12
  min-BPO analysis sums them); (b) copied runs need per-destination
  earmarking so one destination can't silently eat the other's
  budget; (c) the BPC-count sizing rule applies per destination with
  different budgets — attempt budget vs run-need. — **resolved at
  9d (2026-12-05): the earmarks net the owned pool per destination
  and a shared BPO's merged queue orders DEADLINE-FIRST, so the
  ungated invention destination can never starve a gated build.**
- Invention under-delivery and retry semantics (surfaced by the
  Trimark II / Rage chains, 2026-11-20, per product direction): the
  invention layer's output is probabilistic, so the plan needs
  closed-loop semantics rather than a one-shot phase. Design:
  (a) **the target is the requirement and never silently shrinks** —
  under-delivery is a retry condition, not a target update (an
  elastic/market target that follows availability is a target-type
  distinction to model at M6, not an invention-layer behavior);
  (b) invention runs as a **replenishment loop** — attempts in
  batches (one wave's BPC pool), successes checked against target
  after each batch, next batch re-armed sized to the remaining need
  at the confidence target (the binomial is memoryless — same
  recomputation), the re-arm presenting as a scheduled-with-cause,
  cancellable wave; success detection is a join over the synced
  `industry_jobs` table (both sides, completed history included);
  (c) **budget ceiling with an owner decision at exhaustion** —
  extend budget, escalate decryptor, buy BPCs, or descope; never
  auto-escalate spend (unbounded retry is a cost runaway);
  (d) **residue is tracked in both directions** (term per product
  owner): surplus BPCs from over-delivery are banked as plan-visible
  inventory for future plans and never inflate the current target
  (surplus is an asset, not a debt to consume); provisioned-but-
  unconsumed materials from under-delivery stay visible against the
  plan until it completes or is descoped — they don't silently
  return to the shared pool (disposition ties into plan-scoped
  bucketing); expected residue is a function of the chosen
  confidence and belongs on the plan surface; (e) **display**:
  invention job cards carry p_eff with the base→effective breakdown
  and the decryptor's modifiers (p ×mult, ME/TE/runs) — decryptor
  choice is per-attempt, so retries can escalate as a loop policy;
  wave/phase cards carry batch size, P(≥ remaining target in batch),
  and cumulative successes/attempts progress; (f) the
  invention→manufacturing edge is **pipelining-eligible with
  probabilistic partial delivery** — per-unit manufacturing can
  start on whatever BPCs exist (each job needs only its own BPC +
  materials); v1 keeps phases serial, the second natural pipelining
  candidate after the copy→invention hand-off. — **resolved by M9's
  lifecycle variant (2026-12-04/05, PRs #150/#154): the retry loop,
  the residue ledger, the p_eff display, and the exhaustion decisions
  all landed as recorded here; the invention→mfg pipelining edge
  stays parked with pipelining.**
- Plan re-planning semantics: mid-flight adjustments (add runs, swap a
  facility) — amend in place vs. fork a new plan — **resolved at M6
  (2026-11-24): small in-place markings amend (the Purchase⇄Build
  chip, sourcing as the single mutable marking); anything touching
  the calculation is a fork (Re-plan supersedes / Branch siblings /
  Copy concurrent).**
