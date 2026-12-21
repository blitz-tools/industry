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

### The board (updated 2026-12-20)

- [Waves & installs](https://github.com/blitz-tools/industry/milestone/1)
  — *current focus* — #284, #216, #299, #442, #443, #419, #418, #420, #411, #333
- [Buy-side & haul logistics](https://github.com/blitz-tools/industry/milestone/7)
  — #413, #303, #307, #310
- [Platform & operations](https://github.com/blitz-tools/industry/milestone/4)
  — #186, #193, #194, #195, #196, #311, #342
- [Planning surfaces](https://github.com/blitz-tools/industry/milestone/6)
  — #187, #198, #277, #438
- [Small polish](https://github.com/blitz-tools/industry/milestone/3)
  — #201, #202, #409, #456, #457, #458
- [Ledger & reconciliation](https://github.com/blitz-tools/industry/milestone/5)
  — #318
- [Scale sweep](https://github.com/blitz-tools/industry/milestone/2)
  — #406
- Unassigned — [#410](https://github.com/blitz-tools/industry/issues/410)
  (the context sweep; consumes the landed record below)

### Waves & installs (current focus)

- [#284](https://github.com/blitz.tools/industry/issues/284) —
  The pipelining design call: cross-phase slot fill, per-edge
  eligibility (open, design-first — #266's F3/F4 findings and data;
  constrained by #325's landed delivered-fact gate)
- [#216](https://github.com/blitz-tools/industry/issues/216) —
  Delivery alignment and material attribution (follow-up to #212;
  slices 1–3 landed via PRs #214/#215/#222 — named containers, the
  exclusive container claim, delivery alignment. Remaining: the
  owner's in-game soak, then slice 4 — the material attribution
  boundary, design-first)
- [#299](https://github.com/blitz-tools/industry/issues/299) —
  The live pipeline walk-through (open, size L — the M16 owner
  validation: a real plan in game through the wallet ledger, buys
  in Hek and sells in Rens under a ~40m outlay cap; commodity
  re-checked against the real local books the same day, Hammerhead
  II the lead. Plan 3's pre-flight pass, 2026-12-18, caught the
  wave-scheduling findings filed as #418/#419/#420 and was
  abandoned pre-install, claims released; their fixes landed
  same-day via PR #421, so the recorded gate (#418/#419 plus
  the #420 scoping) is satisfied: plan 4, the re-run under the
  same scenario lock, is unblocked and the owner's next action)
- [#442](https://github.com/blitz.tools/industry/issues/442) —
  Wire the lab-family invention TE (**landed 2026-12-20, PR #452** —
  both invention surfaces display `a8 × hull × skill × rig` per
  attempt instead of raw SDE a8; the boundary itself resolved without
  a quote earlier the same day: the six synced invention jobs are the
  live proof — every one reads exactly a8 × attempts × hull × skill ×
  0.62, the XL Lab Optimization's decoded −38% at lowsec — and the
  rig's official description names copying, so the copy constant
  decodes as 0.465 = 0.75 × 0.62 (absorbed), the rig-free base #450's
  refactor wired. The earlier "quote" numbers from the session were
  manufacturing times — they verify the app's manufacturing math to
  the second)
- [#443](https://github.com/blitz.tools/industry/issues/443) —
  The walk-side service gate: unserviced reaction classes force the
  purchase path (**landed 2026-12-20, PR #449** — the gate in
  `chain_plan`'s enrichment, the distinct `service-gated` state with
  the class named, the deal dropping gated nodes, the
  fresh-services un-gate on refresh, the skill-gate pattern
  throughout; no live impact today: the owner's refineries fit all
  three)
- [#419](https://github.com/blitz.tools/industry/issues/419) —
  Copy jobs bypass the blueprint job-lock (**landed 2026-12-18,
  PR #421** — the lock domains unified: every track drawing on an
  original locks by the blueprint type (`lock_type_id`), copy and
  direct share the domain, and the build placement seeds its
  occupancy with the copy track's entries. Live-verified on the
  recreated plan 3: the node's copy holds the BPO in W1, the
  invention copy waits to W3, the direct build waits its release)
- [#418](https://github.com/blitz.tools/industry/issues/418) —
  The copy-plan engine's shape/supply mismatch (**landed
  2026-12-18, PR #421** — the provision's BPC split merges at the
  source's maxProductionLimit (count = ceil(copy_runs /
  copy_mpl), each BPC the largest runnable size), mirroring the
  direct side's merge rule. Live-verified: the PAU node reads 2
  jobs — 8 direct on the BPO plus one 12-run BPC — where it read
  fourteen)
- [#420](https://github.com/blitz.tools/industry/issues/420) —
  The wave model never schedules invention (**the scoped fix
  landed 2026-12-18, PR #421** — invention-source copies carry
  `gate_phase`, the phase whose builds consume the invented BPCs:
  the copies keep their deadline ordering on the copy track, but
  a slow queue now pushes the consuming builds, never the
  reverse. Scheduling the attempts themselves stays with #284's
  design call)
- [#411](https://github.com/blitz.tools/industry/issues/411) —
  Invention inputs bill the worst case (**complete 2026-12-19** —
  the completion record on the issue: the ceiling bill
  (`invention_ceiling_bill`), the decryptor/relic per-attempt
  join, the acquisition-line carve-out, and the post-settle
  un-clamped meters (`invention_current_bill`), all live-verified
  on the #299 run; the issue stays open by owner choice until a
  pinned-decryptor scenario verifies that branch live)
- [#333](https://github.com/blitz.tools/industry/issues/333) —
  Wave installs over-parallelize invention-sourced nodes (**landed
  in three slices, 2026-12-14/18 — PRs #334/#415/#422**: the
  minimal-jobs copy-bound sizing (#334 — 2×10 against seven 10-run
  BPCs, the slot pool out of the copy-bound branch); the decryptor
  pin for the plan's life and the redeal pass (#415 — the deal
  re-derives from the BPC pool on the tick after
  invention_loop_pass, zero-credited-claims guarded, the bill
  following the deal per #378's per-job rounding, the deal_redealt
  notification with the shortfall vocabulary); and the unbacked-job
  wave gate (#422 — per-tile BPC backing, the invention-pending
  flavor, the headless walk). The exclusion-persistence caveat
  resolved by construction in the re-deal)

### Buy-side & haul logistics

- [#413](https://github.com/blitz.tools/industry/issues/413) —
  Hint hangars / the buffer (open, size L — **the buffer core landed
  2026-12-20, PR #455**: the per-plan selector staging (`buf` refs,
  mutually exclusive with counting), the where-to-find hints on the
  raw rows and the invention inputs — never counted on any meter,
  the office-subsumption both directions, and the export pin's dict
  shape. Remaining — **the Move verdict** (the owner's 2026-12-20
  direction, recorded on the issue): the third per-item acquisition
  option beside Build/Purchase, composed like #211's actionable
  verdicts — a line the buffer holds gains a Move chip; the marked
  line leaves the buy bill and joins the move list, and the imputed
  ask-walk cost line prices it so the realized P&L never reads moved
  materials as free. The marking IS the declared move — the
  mechanism this issue left open, resolved)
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

- [#187](https://github.com/blitz-tools/industry/issues/187) —
  Blueprint → plan chip — deep-link a blueprint into the planner
- [#198](https://github.com/blitz-tools/industry/issues/198) —
  Plan-of-Plans overview — Gantt across every plan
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

- [#456](https://github.com/blitz.tools/industry/issues/456),
  [#457](https://github.com/blitz.tools/industry/issues/457),
  [#458](https://github.com/blitz.tools/industry/issues/458) —
  The save-for-the-end UI pass (open, size S each, **owner direction
  2026-12-20: hold until the current queue clears** — the #413 buffer
  slice 2 and the #299 plan-4 verification): #456 the Markets
  selectors' drop panels clip their content — the fix is the #252
  cost-basis precedent's family in the owner's table form (a 1x2
  table filling the cell width with padding, so the panel derives
  from the row's real width); #457 the Distribution chips stretch to
  the `.phase-tools` row height (no `align-items` — the flex default
  grows them; they should be static); #458 the Market — build vs buy
  panel's selector chips share #456's clipping (the Cost basis
  selector's long labels and the Buy at / Sell at twins). One fix
  pass covers all three.
- [#201](https://github.com/blitz.tools/industry/issues/201) —
  Paused skill queues on the roster — wording revisit
- [#202](https://github.com/blitz-tools/industry/issues/202) —
  Corporation filter on the Character Roster
- [#409](https://github.com/blitz-tools/industry/issues/409) —
  Delete for retired records — the archived panel's records have
  no removal path (size S, priority: low by owner direction — the
  destroy machinery exists and is tested; the open question is the
  gate: delete from archived, and whether finished joins it)

### Ledger & reconciliation

- [#318](https://github.com/blitz-tools/industry/issues/318) —
  Multi-select tagging + recommended tags (open, size L — the
  matching basis landed via PR #320's `wallet_transactions` join,
  verified live against the run's purchases; remaining scope is
  the bulk-tagging surface and the suggestion UI)

### Scale sweep

- [#406](https://github.com/blitz-tools/industry/issues/406) —
  The scale sweep: bound and test every unbounded surface — the
  markets-to-target lesson, generalized (the audit names the
  analytics per-plan realized table, the plans page's working list
  and archived panel, and the per-item realized table; the ask: a
  scale-test module seeding synthetic high volume with per-surface
  bounded-contract assertions, plus the every-list-surface-names-
  its-bound convention recorded in docs/development/)

### Landed / closed (the pre-sweep record)

The completed-issue record, carried from the 2026-12-07 migration
batches and number-ordered. Its durable decisions live in
MILESTONES.md or on the issues themselves; the context sweep
([#410](https://github.com/blitz-tools/industry/issues/410))
consumes this section — content graduates to its durable home or
goes.

- [#185](https://github.com/blitz-tools/industry/issues/185) —
  Navbar height on 1080p — scrolling or dynamic padding
  (**landed 2026-12-07, PR #206**: the sidebar compressed to fit —
  the nav scroll region)
- [#189](https://github.com/blitz-tools/industry/issues/189) —
  Split market selections — a buy-side market beside the sell-side
  market (**complete 2026-12-07, PRs #208/#209**: the buy-side
  market's backend, then the selector surfaces)
- [#190](https://github.com/blitz-tools/industry/issues/190) —
  Sell-rate prediction + recommended run count per market
  *(complete — 2026-12-16, PR #371; the M12-ranking velocity feed
  stays the named follow-on)*
- [#191](https://github.com/blitz-tools/industry/issues/191) —
  Post-completion logistics workflow — where completed builds should
  go
  *(complete — 2026-12-17, superseded: both dependencies landed
  (#189 the buy/sell split, #190 via PR #371) and the
  destination-ranking ask landed as the analytics Markets-to-target
  section plus the per-plan relist suggestion (#362's closing
  record); the post-completion surface itself was redefined
  by #387's money-forward Market tab. The one residual — the
  transport-leg recommendation — moved to #310 as the sell-side
  freight leg of the haul story)*
- [#192](https://github.com/blitz-tools/industry/issues/192) —
  Deployment upgrade procedure — startup schema gate + release
  runbook (**landed 2026-12-07, PR #210**: the startup schema gate,
  the release runbook, and /healthz)
- [#197](https://github.com/blitz-tools/industry/issues/197) —
  Workflow documentation screenshot pass
  *(closed 2026-12-17 without the pass, owner direction: screenshots
  aren't the workflow — the user guide stays text-only, the eight
  pending-figure placeholders and the intro's pass promise removed;
  PR and issue evidence reads as text updates too, recorded in
  docs/development/workflow.md)*
- [#199](https://github.com/blitz-tools/industry/issues/199) —
  Session persistence for region/category filters (**landed
  2026-12-17, PR #402**: the filters persist across visits, like
  the characters)
- [#200](https://github.com/blitz-tools/industry/issues/200) —
  Assets-page re-auth deep links (**landed 2026-12-15, PR #345**:
  safe_next accepts relative paths — open-redirect guarded — and
  the assets page's Re-Auth affordance carries the filters
  verbatim)
- [#203](https://github.com/blitz-tools/industry/issues/203) —
  Proactive ladder surfacing on the plans list (**landed 2026-12-15**:
  the ▲ N d badge beside a plan's name — the BPO ladder's top rung at
  the plan's own count, pricing-free, maintained by the refresh
  against the current pool, linking the capability report)
- [#211](https://github.com/blitz-tools/industry/issues/211) —
  Buy-verdict bulk chips on the calculated plan page (pre-render
  sourcing) (**landed 2026-12-15**: the Market panel's verdict rows
  carry their authoritative Build/Purchase chips as URL state, the
  bulk Apply/Reset chips flip the set, the acquisition amendment and
  the deal exclusion mirror the detail's marking semantics —
  `apply_sourcing_amendments` over the resolved chain — and the
  markings pin into the snapshot at export)
- [#225](https://github.com/blitz-tools/industry/issues/225) —
  Hangar-level material sources (named divisions, per-hangar selection,
  containers nested — the design settled in the #216 soak; **landed
  2026-12-08 with the plan-display revisit, PRs #228/#231**)
- [#226](https://github.com/blitz-tools/industry/issues/226) —
  Error-handling sweep: long-lived ORM objects across mid-fetch rollbacks
  (**fixed in PR #291, 2026-12-11** — the PR #218 hazard class swept:
  CharacterSync snapshots at every sync-flow read, the route holders'
  warm ids/re-loads, and the self-diagnosing guard — which dual-registers
  StatementError because the ORM loader wraps the greenlet error and
  Starlette never walks `__cause__`; the client's residual token reads
  are the guard's case until retry semantics are called)
- [#236](https://github.com/blitz-tools/industry/issues/236) —
  Dedicated invention facility pin (**fixed in PR #289, 2026-12-11** —
  the pickup finding: the pin was end-to-end since M3/M6, the gap was
  the consumers — the setup sheet reads the invention pin first, and
  invention claims its own staging-home kind, `inv`)
- [#244](https://github.com/blitz-tools/industry/issues/244) —
  Per-facility staging homes and facility-aware material locations
  (one exclusive home per facility; the Raw materials tab names where
  each material stages and which container tracks it, per facility —
  filed from the 2026-12-08 review round; design-first; **landed
  2026-12-08/09 in five slices — PRs #246/#247/#249/#250/#251: the
  claims map + migration, the per-kind selector, the division-nesting
  fix (#248), the Raw materials routing, and the per-facility
  where-from surfaces. Visual/verbosity refinements follow under
  their own issue**)
- [#248](https://github.com/blitz-tools/industry/issues/248) —
  Material sources selector nests containers under the wrong division
  row (the slice-2 review find; **fixed in PR #249, 2026-12-09**)
- [#266](https://github.com/blitz-tools/industry/issues/266) —
  Trailing copy waves: the wave-anatomy investigation's issue of
  record (**closed complete 2026-12-11** — the corrected copy
  mechanic resolved it: a copy job is job runs × runs per copy
  producing multiple BPCs; the arc landed through PRs
  #278/#279/#280/#281 plus Slice A in **#283**; the full findings,
  Gantt renders, and window sweeps live in its comments; its
  remainders re-homed to #284 and #282)
- [#270](https://github.com/blitz-tools/industry/issues/270) —
  The rare low-market-volume ore class
  (**landed 2026-12-10, PR #273**: the class composes into the mix
  and the basis, excluded by default since the same-day follow-up)
- [#276](https://github.com/blitz-tools/industry/issues/276) —
  Set Hydra Reprocessing's real tax rates
  *(closed by owner direction 2026-12-15, nothing landed: the real
  rates wait until the system next matters — either the
  reprocessing-system registration comes out of the app for now, or
  a broader sweep of the region's facilities carries the registry at
  once; the dev registry's remaining rows were corrected when the
  issue was filed)*
- [#282](https://github.com/blitz-tools/industry/issues/282) —
  Mass T2 ammo planning overflows the invention confidence math
  (**fixed in PR #286, 2026-12-11** — the owner's pickup call kept the
  tail exact at every scale: comb-sum below attempts 1000, a
  mode-anchored log-space walk above, and the attempts search
  brackets then bisects; the 5,972 mass golden derived by 60-digit
  Decimal summation)
- [#292](https://github.com/blitz-tools/industry/issues/292) —
  The fw-systems family's `/v2/fw/systems/` is 404 upstream
  (**CLOSED via PR #296, 2026-12-13**: the FW rework re-versioned the
  route upstream — the app's composite /latest/v2/fw/systems/ 404s;
  the family now requests the versionless /fw/systems/, verified
  end-to-end live: 160 systems snapshotted)
- [#294](https://github.com/blitz-tools/industry/issues/294) —
  The SDE pipeline moves to sde.evetech.net (**landed 2026-12-15 in
  two slices — PRs #354/#355**: the adapter layer reshaping the new
  source's JSON records into the unchanged mirror contract, then the
  pipeline swap — the manifest gate with per-table sha256 version
  tracking, the selective streaming import, the atomic staging swap.
  Live-validated against the dev database: every table's counts match
  the zip-era mirror exactly. The ESI /universe fallback thinning is
  the recorded follow-up, not part of the migration)
- [#298](https://github.com/blitz-tools/industry/issues/298) —
  Three of the five seed hubs pointed at the wrong regions
  (**fixed 2026-12-13, PR #300**: the Rens/Hek/Dodixie books were
  actually Placid/Kador/Everyshore since M15's first commit; the
  literals corrected with a canonical-id regression pin, the dev
  DB's bad rows re-pointed and its misfiled books purged same-day,
  and the first true local order books landed 21:15 UTC)
- [#301](https://github.com/blitz-tools/industry/issues/301) —
  The Material sources panel resets its own scroll on every
  selection (**fixed 2026-12-13, PR #302**: the centered 90vh panel
  scrolls internally over the long source list, and the self-apply
  swap's rebuilt panel reopened at scrollTop 0; the panel's scroll
  now rides the msPanelReopen handoff — mid-list picks stay put,
  reproduced before/after with headless chromium against the dev
  deployment)
- [#305](https://github.com/blitz-tools/industry/issues/305) —
  The rendering overlay (**fixed same-session 2026-12-14**: swaps
  sometimes land in slow windows with no signal the click landed;
  a fixed bottom-center "Rendering…" chip with the live elapsed
  count now rides every swapMain fetch and the sourcing POSTs,
  role=status, counter aria-hidden, spinner respecting
  prefers-reduced-motion, validated with a throttled fetch in
  headless chromium)
- [#309](https://github.com/blitz-tools/industry/issues/309) —
  Orders-sync write-phase contention spikes page renders 3-7×
  (**CLOSED via PR #341, 2026-12-15**: the stall was the open
  region transaction — reproduced live at 3.3s fetches against a
  0.54s baseline in ~40s bursts, never the WAL's idle residue. The
  chunked in-place replace — per-chunk commits with a pacing
  checkpoint, the settled trade of a partially-updated book on
  mid-region failure, self-healing next cadence — plus pre/post-
  family WAL checkpoints took the write-window median to baseline
  (0.51s) and the post-family residue to 4MB. The accepted
  boundary: ~⅓ of samples spiking 2-4.4s, the pass's I/O floor
  (~800MB of WAL append + copy per cadence) — moved only by a
  write-volume reduction, filed as #342 with the PostgreSQL
  question)
- [#314](https://github.com/blitz-tools/industry/issues/314) —
  Purchase-marking kills its subtree silently, and locked/dead
  chips read as broken toggles
  *(complete — 2026-12-17, PRs #322/#401: the dead chips naming the
  revival path (#322), the marking action speaking its consequence —
  the kill/revive counts as a one-shot notice on both the fetch path
  and the 303 landing — and the locked chip carrying its reason
  inline (the lock glyph + the unlock path). The market tab's
  dead-rows-greying ask was superseded by #375's stronger treatment:
  the necessity walk drops their moot verdicts entirely)*
- [#316](https://github.com/blitz-tools/industry/issues/316) —
  Staging-home claims lost from URL state before save
  *(complete — 2026-12-15, PR #351: the approved autosave — the
  session backs the claims through the URL-fragility class,
  `home=none` is the explicit release, and the save speaks (the
  redirect carries the claim count plus per-drop reasons, rendered
  as the detail's one-shot notice). The detail-side claims editor
  stays the named remainder — reopen or file when that UI pass comes
  up)*
- [#317](https://github.com/blitz-tools/industry/issues/317) —
  Wallet tagging reset the screen to the top (**CLOSED via PR
  #319, 2026-12-14**: row anchors `entry-<division>-<id>`, back
  targets carrying the whole view state, and an anchor-first parse
  fixing a latent bug that had broken every unfiltered anchor since
  M16)
- [#325](https://github.com/blitz-tools/industry/issues/325) —
  Observation-gated wave advance — the wave line moves only on
  sync-observed job completions, never on wall-clock projection;
  the waiting state renders the human-gated dead time as a
  first-class "I'm waiting" surface.
  **Landed 2026-12-14 in three slices — PRs #336/#337/#340**: the
  delivered-fact gate reusing `landed_waves` (one derivation behind
  the wave line, the `wave_ready` notification, and the market
  drift), the line riding the observed job windows with the bar
  shape fixed and its wait surfaces (the muted line, the waiting
  caption, the pager's landed / in flight / work done / open /
  gated vocabulary with the credited counts), and the retrospective
  wait ledger on the completed plan's wall tile — validated
  headless against the live run. Constrains #284's per-edge gating
  design; the M9 re-arm loop is the existing observation-driven
  precedent
- [#332](https://github.com/blitz-tools/industry/issues/332) —
  Material quantities rounded once per node; the game rounds per
  run (**CLOSED via PR #334, 2026-12-14**: the per-run factor
  rounds half-up floored at 1/run, then × runs — the live pin,
  Guidance Systems 60 for 20 runs where round-once read 56, the
  owner four short at install; rig/hull proven real by exact TE
  calibration on invention job 683314306)
- [#338](https://github.com/blitz-tools/industry/issues/338) —
  The jobs fast-path sync loop (**landed 2026-12-14, PR #339**:
  char-jobs + corp-jobs in their own 5-minute loop beside the
  30-minute assets pass — ESI edge-caches the jobs routes ~5 min,
  so the cadence asks exactly as often as the answer can change;
  the kinds narrowing threaded through the character pass, the
  full pass kept as belt-and-braces behind the ETag 304s. #325's
  observation clock: worst-case gate latency ~35 min → ~10)
- [#362](https://github.com/blitz-tools/industry/issues/362) —
  Market analytics dashboard — realized P&L over time and per plan
  *(complete — 2026-12-16, PRs #366–#368, #372, #373 and the
  markets-to-target comparison closing the issue: the dashboard's
  Markets to target section, live listings plus completed outputs
  compared across every enabled hub, best-paying first)*
- [#363](https://github.com/blitz-tools/industry/issues/363) —
  Per-item profitability — which items earn and burn ISK across plans
  *(complete — 2026-12-16, PR #372; the attribution rule settled at
  pickup and recorded in the M17 section; the capability-report feed
  stays the named follow-on)*
- [#365](https://github.com/blitz-tools/industry/issues/365) —
  Plan market listings — burn-down tracking on the Market tab
  *(complete — 2026-12-16, PRs #369/#370: the corp-orders sync kind,
  the listings & burn-down block, the realized sell rate)*
- [#378](https://github.com/blitz-tools/industry/issues/378) —
  Bill materials per the dealt job sizes — the per-job rounding's
  split dependency, governed by the Profit/Balanced/Throughput
  posture (the owner's free-parallelism + BPC caveat on the issue);
  the correctness bar: every input number 100% correct through a
  work plan
  *(complete — 2026-12-16, PRs #381/#382: the shape-selection
  calculator with the posture thresholds, the converge-at-export
  billing, the Balanced position gone real, and the fresh-activation
  ledger render the first live run hit — the record and the live
  validation in MILESTONES' material-rounding entry)*
- [#387](https://github.com/blitz-tools/industry/issues/387) —
  The sales state: build completion → realized P&L → archived, and
  the completed-plan detail restructured around the ledger (the
  settled chain draft → active → sales → finished → archived with
  complete as an ACTION, not a state; the green completed wave bar;
  the Market tab default from sales; split-target sell tracking;
  abandon from sales releases the tags, never from finished; the
  manual-only archive and the closed-by-default archived panel —
  design fully settled on the issue, 2026-12-16).
  *(complete — 2026-12-17, PRs #391/#393: the state machine with
  complete as the action and sold-out → finished automatic, the
  realized wave bar with the tracking-era surfaces hidden, the
  money-forward Market-tab-first detail, the realization projection
  with the panel-background burn-downs and the likely-related offers,
  and — slice 5 — the plans page's closed-by-default archived panel
  replacing the show/hide toggle, with the archived net's final
  marker on the analytics rows; live-validated on the dev deployment
  through the full chain, plan 1 archived and plan 2 sold out)*
- [#394](https://github.com/blitz-tools/industry/issues/394) —
  The fee association becomes a durable capture — the install half
  stops going dark at completion (the live claims join left at
  completion and the division baseline dismissed mechanical expenses;
  diagnosed live on plan 2, direction of record on the issue)
  *(complete — 2026-12-17, PR #396: the build_plan_fees capture riding
  the claims pass, the baseline leaving the fee gate while the
  division opt-in stands, every read following the record, migration
  0051; plan 2's twelve fee rows back-filled on the dev deployment —
  the "trivial" path the owner named, 1,322,310 Ƶ)*
- [#395](https://github.com/blitz-tools/industry/issues/395) —
  Job completion reads 100% from sales, and the plans list tracks
  units sold (the completion is a declaration, not an observation —
  the ESI lag never sees products that move straight to market)
  *(complete — 2026-12-17, PR #397: the completion stamp riding every
  active → sales transition with migration 0052 carrying it to the
  existing records, and the plans list's units-sold bar on the
  burn-down's own wallet-transactions basis)*
- [#436](https://github.com/blitz.tools/industry/issues/436) —
  The facility registry rebuild — fitted rig sets, the
  fitting-window panel grid, and the per-family demand walk
  *(complete — 2026-12-19/20, PRs #439/#440 and the #441
  follow-up, gate 4 approved 2026-12-20; closes #434. The registry
  mirrors the fitting window: the fitted rig set (structure_rigs,
  migrations 0053–0057 — the single-tier me_rig/te_rig model and
  the curated refinery_rig column are gone), the full
  service-module catalog (hull-filtered; the reactor services gate
  reaction classes, the Reprocessing Facility carries the 50% re
  base), the tax dials (per-family and per-lab rates beside the
  registration standards, the walk resolving dial ?? registration
  rate), and the record-only Corporation Offices rate. The demand
  walk bills per product family — ship / drone / the two component
  families, reactions by class — everything else reads no discount
  (the bill errs high; a Sotiyo can never cover drones, capitals
  need the L-Set rig). Exported plans keep their pinned snapshots
  verbatim; new exports freeze the decoded rig set. The decisions
  of record live in MILESTONES' planner-facilities entry; the
  follow-ups are issues #438 (per-family facility
  recommendation), #442 (the lab-TE wiring, on a live copy quote),
  and #443 (the walk-side service gate). The system type-ahead
  suggests every
  system in the SDE mirror — the Auner find, PR #441)*

---

*(Documentation site landed 2026-11-17 under `docs/`, deployed to
GitHub Pages by the `Docs` workflow; README links to the site. The
site is Zensical (not Material for MkDocs — see the `docs/` dependency
group and the CI `Lint docs & config` job). Keep pages near the code
they document and update them alongside milestone work so they drift
slowly.)*
