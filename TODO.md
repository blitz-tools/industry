# TODO / Roadmap

Small items and future ideas live as GitHub issues — one issue per
item, domain-labeled, each carrying its full context (the why, the
relevant code, and known prerequisites) so a fresh session can pick it
up without re-deriving the design. Migrated out of this file
2026-12-07; new work is filed as an issue, not appended here.

What stays in this file: the shared groundwork those issues assume,
and the index below.

Groundwork that already exists and applies broadly:

- **Owner-keyed schema**: `characters` / `assets` rows carry
  `owner_type`/`owner_id`; the asset sync and `UniverseResolver`
  (`app/esi/universe.py`, `app/esi/assets.py`) are owner-agnostic, so
  corporation data reuses them unchanged.
- **ESI (EVE Swagger Interface) client**: ETag-cached GETs with
  per-character token refresh
  (`app/esi/client.py`). Scope-gated calls only — scopeless calls are
  guaranteed 403s and burn ESI's error-limit budget.
- **Registered portal scopes** (see `.env.example` `ESI_SCOPES`): character
  and corporation variants of assets, blueprints, industry jobs, market
  orders, wallets, projects, skills, skill queue, location, plus
  loyalty, contracts, and corporation divisions (the wallet-division
  names, added with M16).
- **Synced industry data** (M1 + M2, PRs #12–#17): the owner-keyed
  `blueprints`, `skills`, and `industry_jobs` tables hold both sides —
  corporation (main's corp) and every registered character — refreshed
  by the background sync with per-kind status in `data_syncs`. The
  planner's owned-blueprint overlay, skill math, and job correlation
  are plain DB joins now, no new fetching.
- **Location naming**: `UniverseResolver.resolve_location_ids`
  (`app/esi/universe.py`) names any location id that arrives without a
  usable type — blueprint locations, job stations, dangling item ids —
  classifying by id range (stations < 10¹² answer on the public
  stations endpoint; structures/office containers on the scoped
  structures endpoint) and parking unresolvable ids as restricted. Any
  new surface that shows a Location should resolve through it at sync
  time; renders stay pure `universe_locations` joins.
- **Assets page purity rule**: page renders never touch ESI; everything
  resolves through the background sync into DB tables first.
- **UI patterns to reuse**: collapsible rows/cards with sync-state rings
  (assets toolbar), notification boxes (`CardIssue`), in-place content
  swaps (`swapAssetsPage` in `app/static/app.js`), remembered open/closed
  state via localStorage (`corp-rows.js`), compact icon buttons for
  row/card-level actions (`.icon-button` in `app/static/style.css` —
  preferred over boxed text buttons for repeated item-level actions;
  page-level actions keep the boxed style).
- **Issue sizing (t-shirt labels, 2026-12-11)**: every open issue
  carries a `size: S/M/L/XL` label — S fits a spare moment (~20
  minutes), M a short session (~an hour), L a single session (up to 3
  slices, 1–4 hours total), XL a booked multi-session window (a
  planning component, multiple deliverables, slices or sub-issues
  with context-clear break points). If the time anchors don't read
  immediately, the slice-count mapping is the same signal: S is no
  slices, M one, L two or three, XL four-plus or explicitly
  multi-session. Conventions: the label sizes the work REMAINING at
  sizing time (a mostly-landed issue sizes its rest, not its
  history); design-first issues size the recorded shape and re-size
  at pickup once the design call settles; an XL parent keeps XL while
  its slices carry their own sizes; and size is orthogonal to queue
  order — the owner's sorting stays the priority signal, the size
  says what fits the next spare window versus what needs a booked
  session.

---

## Issue index

Open work is grouped into GitHub milestones (2026-12-17) so each area
of code or workflow moves as a unit. The milestone says what travels
together, not what's next — the owner's queue order stays the priority
signal, and the size labels say what fits the window. Labels carry the
domain; each issue holds its full context.

### The board (updated 2026-12-25)

- [Waves & installs](https://github.com/blitz-tools/industry/milestone/1)
  — *current focus* — #284, #216, #299, #411
- [Buy-side & haul logistics](https://github.com/blitz-tools/industry/milestone/7)
  — #498, #413, #303, #307, #310
- [Platform & operations](https://github.com/blitz-tools/industry/milestone/4)
  — #186, #193, #194, #195, #196, #311, #342
- [Planning surfaces](https://github.com/blitz-tools/industry/milestone/6)
  — #187, #198, #277, #438
- [Small polish](https://github.com/blitz-tools/industry/milestone/3)
  — #201, #202, #409, #513
- [Ledger & reconciliation](https://github.com/blitz-tools/industry/milestone/5)
  — #318, #480
- [Scale sweep](https://github.com/blitz-tools/industry/milestone/2)
  — #406
- Unassigned — [#410](https://github.com/blitz-tools/industry/issues/410)
  (the context sweep; the TODO record consumed 2026-12-20 — the
  MILESTONES distillation remains its open half)

### Waves & installs (current focus)

- [#284](https://github.com/blitz.tools/industry/issues/284) —
  The pipelining design call: cross-phase slot fill, per-edge
  eligibility (open, design-first — #266's F3/F4 findings and data;
  constrained by #325's landed delivered-fact gate)
- [#216](https://github.com/blitz-tools/industry/issues/216) —
  Delivery alignment and material attribution (follow-up to #212;
  slices 1–3 landed via PRs #214/#215/#222. Remaining: the owner's
  in-game soak, then slice 4 — the material attribution boundary,
  design-first)
- [#299](https://github.com/blitz-tools/industry/issues/299) —
  The live pipeline walk-through (open, size L — the M16 owner
  validation: a real plan in game through the wallet ledger, buys
  in Hek and sells in Rens under a ~40m outlay cap. The ×40
  Hammerhead II scenario, the scaled stage table, the pre-flight
  checklist, and the plan-3 findings record all live on the issue
  — the run is in flight: plan 7 active, the 5/5/5 invention attempt
  split installed, the copy-wave legibility and the batch alignment
  landed beneath it, PRs #472/#473)
- [#411](https://github.com/blitz.tools/industry/issues/411) —
  Invention inputs bill the worst case (open by owner choice — the
  completion record on the issue: all four scope items landed and
  live-verified; the toggle waits on a pinned-decryptor scenario's
  live verification)

### Buy-side & haul logistics

- [#498](https://github.com/blitz.tools/industry/issues/498) —
  The combined bill (open, size L — the plan-of-plans buy side:
  stacked demand across every ACTIVE plan, one sourced walk over
  the stacked totals, haul trips grouped by hub with the per-plan
  split riding each line. Stands up the plan-of-plans overview
  page #198's Gantt joins; the scope calls — active-only, one
  page, stack-and-flag — recorded on the issue, 2026-12-24)
- [#413](https://github.com/blitz.tools/industry/issues/413) —
  Hint hangars / the buffer (open, size L — the buffer core and the
  node-level Move verdict landed 2026-12-20, PRs #455/#462/#464/#465,
  and the type-keyed half — the raw-line and invention-input Move
  chips, keyed per type, with the one move list the ledger bills —
  landed 2026-12-21: the staging, the never-count hints, the mv
  markings, the bulk sweep, and the export exclusions, the records on
  the issue and in MILESTONES. Remaining: the owner's live soak of
  the full move workflow)
- [#303](https://github.com/blitz-tools/industry/issues/303) —
  Buy-side depth awareness (open, design-first, size L — the
  buy-market pin is binary today; when a line's requirement exceeds
  the pinned market's sell-side volume, flag it and list
  alternate-hub fills with their extra cost, steering the builder
  at setup time. The sell-side mirror of #190; the Graviton-physics
  datacore wall from the live-run setup — 7 sell units in Hek vs 50
  needed — is the seed case on the issue)
- [#307](https://github.com/blitz-tools/industry/issues/307) —
  The raw materials page's buy destination + sourcing-mode chip
  (open, size M — the first field feedback of the live run: name
  the target location to travel to, and carry a computed
  ask-walk/buy-orders chip from the #303 depth math; ask-walk
  means bring the hauler, buy-orders means shuttle the market alt.
  Rides #211's chip surface; "ask walk" reuses the M12 basis
  picker's term)
- [#310](https://github.com/blitz-tools/industry/issues/310) —
  Haul planning (open, design-first, size L — the buy bill's total
  m³ plus a computed ship suggestion from the characters' synced
  inventories, the owner's Prowler-lowsec vs DST-highsec tiers; the
  freight half of #307's ship-choice story, and — added 2026-12-17
  from the #191 close-out — the sell-side leg: the finished
  product's destination haul, build location → the
  markets-to-target hub, the same m³-then-ship computation. First
  slice — the m³ column and visible-rows totals on both
  raw-materials tables — landed same-session)

### Platform & operations

- [#186](https://github.com/blitz-tools/industry/issues/186) —
  Least-privilege ESI scope refinement
- [#193](https://github.com/blitz-tools/industry/issues/193) —
  Observability remainder — query response times, exporter, OTEL
- [#194](https://github.com/blitz-tools/industry/issues/194) —
  Managed release updates — pull from GitHub Releases, migrate in
  place
- [#195](https://github.com/blitz-tools/industry/issues/195) —
  Local user accounts + admin menu — *the M14 unblock*
- [#196](https://github.com/blitz-tools/industry/issues/196) —
  Licensing & legal notices — CCP + open source
- [#311](https://github.com/blitz-tools/industry/issues/311) —
  Blue/green dev deployment (open, backlog, size XL — the rendered
  app always runs landed code while the working branch stages in
  parallel; data migrates continuously between them, stressing
  inline upgrade at per-change granularity below #294's
  per-release cutover. Seeded by the mid-edit 500 the owner hit
  during live testing)
- [#342](https://github.com/blitz-tools/industry/issues/342) —
  The orders replace's write-volume floor (open, design-first,
  size M — #309's accepted boundary: ~⅓ of write-window samples
  spiking 2-4.4s, the pass's ~800MB/cadence I/O floor. Lever 1:
  the diff-based replace (skip unchanged rows — bounded by Jita's
  real churn, measurable cheaply). Lever 2, the design gate:
  PostgreSQL — the SaaS migration's engine anyway — likely erases
  the reader contention outright but turns the wholesale replace
  into dead-tuple churn, making the diff lever MORE important
  under MVCC. The pickup call: build on SQLite now, or land the
  write path once on the engine that stays)

### Planning surfaces

- [#187](https://github.com/blitz.tools/industry/issues/187) —
  Blueprint → plan chip (open — the chip landed 2026-12-21 on both
  surfaces the issue names, the blueprints pages and the planner's
  owned-copies overlay: a BPC loads at its max target, a BPO at 1;
  the companion price/skill-plan chips wait on M15's market data
  and M13's calculator per the issue)
- [#198](https://github.com/blitz-tools/industry/issues/198) —
  Plan-of-Plans overview — Gantt across every plan (open, size L
  at the 2026-12-24 rescope — waves and phases per active campaign
  on one shared now-axis, landing into the overview page #498
  stands up)
- [#277](https://github.com/blitz-tools/industry/issues/277) —
  EFT fit import → the multi-plan campaign builder (open,
  design-first; pairs with #198's plan-of-plans page carrying the
  Gantt)
- [#438](https://github.com/blitz.tools/industry/issues/438) —
  Per-family facility recommendation — flag the coverage mismatch on
  the planner's facility selectors (open, size M — the owner's idea
  from the #436 review rounds: when the selected facility leaves a
  family the chain builds uncovered, say so at selection time and
  name the best alternative. Rides the registry's per-family
  coverage data; the registry-rebuild substrate)

### Small polish

- [#201](https://github.com/blitz.tools/industry/issues/201) —
  Paused skill queues on the roster — wording revisit
- [#202](https://github.com/blitz-tools/industry/issues/202) —
  Corporation filter on the Character Roster (open — the simpler
  filter landed 2026-12-21: multi-select URL-state chips across the
  top, session-remembered so the roster's own actions keep the
  selection; the sections variant — grouped panels under the
  filter — stays the issue's recorded follow-up, the owner's call)
- [#409](https://github.com/blitz-tools/industry/issues/409) —
  Delete for retired records — the archived panel's records have
  no removal path (size S, priority: low by owner direction — the
  destroy machinery exists and is tested; the open question is the
  gate: delete from archived, and whether finished joins it)
- [#513](https://github.com/blitz.tools/industry/issues/513) —
  The saved plan's Blueprints tab should carry the invention
  source (size S — the buildability-read arc's one named
  remainder: the entry tier and the calculated plan state the
  source's status up front, PR #512; the export surface's roster
  reads every required blueprint live, but the source is not one
  of them)

### Ledger & reconciliation

- [#318](https://github.com/blitz-tools/industry/issues/318) —
  Multi-select tagging + recommended tags (open, size L — the
  matching basis landed via PR #320's `wallet_transactions` join,
  verified live against the run's purchases; remaining scope is
  the bulk-tagging surface and the suggestion UI)
- [#480](https://github.com/blitz-tools/industry/issues/480) —
  Contract↔plan association (open, size M, owner direction
  2026-12-22 — an "associate contract" action on the plan detail:
  the contract's revenue journal entries attribute ISK to the plan
  and units derive from its `contract_items`, joining the plan-owned
  sold count beside market sales. The tag-first half landed first as
  PR #479; this is the contract half of the same association story)

### Scale sweep

- [#406](https://github.com/blitz-tools/industry/issues/406) —
  The scale sweep: bound and test every unbounded surface — the
  markets-to-target lesson, generalized (the audit names the
  analytics per-plan realized table, the plans page's working list
  and archived panel, and the per-item realized table; the ask: a
  scale-test module seeding synthetic high volume with per-surface
  bounded-contract assertions, plus the every-list-surface-names-
  its-bound convention recorded in docs/development/)

### Landed / closed

*(Consumed 2026-12-20 — the #410 TODO pass: the completed-issue
record graduated. Every decision of record lives in MILESTONES.md;
every issue's full story — the findings, the evidence, the landing
PRs — stays on the issue itself, and the PRs keep their own
history. GitHub is the archive; this file is the queue.)*

*(Documentation site landed 2026-11-17 under `docs/`, deployed to
GitHub Pages by the `Docs` workflow; README links to the site. The
site is Zensical (not Material for MkDocs — see the `docs/` dependency
group and the CI `Lint docs & config` job). Keep pages near the code
they document and update them alongside milestone work so they drift
slowly.)*
