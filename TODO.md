# TODO / Roadmap

Work noted for later, and future ideas. Each item carries enough context
(the "why", the relevant code, and known prerequisites) to start on it in a
fresh session without re-deriving the design. Move items to a short "in
flight" note or just delete them when they land; keep details here rather
than in commit history — this file is the planning surface.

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
  orders, wallets, projects, skills, skill queue, location.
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

---

## In queue

- **Navbar height on 1080p — scrolling or dynamic padding** (owner
  note, 2026-12-06, after the M16 wallet slices): the navbar has grown
  too tall for a 1080p monitor — the Observability section is not
  visible unless already-expanded nav menus are closed up (a valid
  workaround for now). Wanted: a scrolling system for the sidebar
  (its own overflow-y region) or adjusted/dynamic padding so every
  section fits or scrolls into view at 1080p. Pickup after the wallet
  slices complete.
- **Least-privilege scope refinement — audit the ESI scopes non-main
  characters actually need** (owner direction 2026-12-06, from the M16
  wallet work; deferred by owner decision — capture now, build later):
  every corporation-scoped call stands in through the main's token
  behind the Director gate (`_sync_corporation_locked` in
  `app/esi/assets.py` — non-director characters never make corp calls),
  so corp wallet/assets/jobs/blueprints scopes are only ever exercised
  by the main's grant. Today every registered character requests the
  SAME `ESI_SCOPES` list at SSO (one app-wide list; a scope a character
  never uses is still granted). Wanted: a refinement pass sorting the
  scopes by who can use them — the main (Director) holds the corp set;
  plain members need only the character set (assets, skills, jobs,
  blueprints, wallet, location, loyalty, contracts) — and a decision on
  the mechanism (a per-character or per-role scope list at the
  authorize URL, vs. keeping one list and accepting over-grant).
  Considerations: the SSO flow is one-size today (`scopes_param` in
  `app/config.py`, `authorize_url` in `app/esi/sso.py`); changing a
  character's requested list means a re-auth per character; and the
  roster's "Scopes out of sync" detector (`app/routes/web.py`) compares
  against the same app-wide list, so it would need the same per-role
  awareness. Natural pairing: the local-accounts/platform track (that
  track owns per-character identity anyway).
- **Plan job-completion notifications — in-app first cut landed with
  the lifecycle variant's slice 1 (2026-12-04, m9-lifecycle-slice1)**:
  the boundary-event nudge rides the refresh tick (delivered-vs-
  scheduled per wave — `app/lifecycle.py`'s `landed_waves`), renders as
  dismissable boxes on the plan detail plus an unread badge on the
  plans listing, one notification per plan per landed wave (the
  unique constraint is the quiet rule), the latest wave only when
  several land between ticks, and a terminal completion notice on the
  active→complete transition. **What remains here is the outbound
  half** (owner pickup call when wanted): email, webhook, or
  Discord/Slack delivery — the app has no outbound channel today, and
  the in-app pass deliberately writes payload slots that any future
  channel can read. **Folded into M16's scope at M9's close
  (2026-12-06)** — the wallet journal is the realized-cost side of
  the same deliveries; this entry stays as the pointer.
- **Blueprint → plan chip** (owner note, 2026-11-24): from the blueprints
  surfaces, a chip that loads a blueprint into a plan — a **BPC loads at
  its max target** (remaining runs × products-per-run units), a **BPO
  loads at 1 target** (unlimited runs, so the count is the owner's to
  step up). The chip deep-links into the planner with the product
  target and quantity pre-filled (commodity-first; run math is
  computed, never asked). Pickup calls: which surface carries the chip
  (the character/corp blueprints pages, the planner's owned-copies
  overlay, or both) and whether it targets the bare planner or the
  M6 export flow. Once M15's market data lands, the same rows gain
  **estimated price per unit at `<market_hub>` sell** and **estimated
  profit/loss** computed against the hub's buy / split / sell rates
  (M10's build-vs-buy math supplies the verdict shape). A companion
  chip **builds a skill plan for the blueprint** (M13's calculator) or
  states that **all required skills are already held** — the
  eligibility check the planner's skill gate already computes, surfaced
  per blueprint.
- **Ore purchase calculator — compressed ore → refined minerals**
  (owner direction 2026-12-02, from the cost-basis review; the full
  record lives in MILESTONES' Later tracks — reprocessing &
  acquisition efficiency): source minerals by buying COMPRESSED ore
  at market and refining with the roster's skills, instead of mineral
  buy orders — "should give better overhead values." **Start from the
  reference tool at triff.tools** (the owner's prior ore calculator —
  review its code before building; pickup item). **Data gap found
  2026-12-02**: the SDE mirror's curated slice carries NO
  `invTypeMaterials` (ore reprocessing yields) — the import
  (`app/sde.py`) must grow the table from the fuzzwork dump, which
  carries it. **Integration point**: the Market panel's cost-basis
  control (`CostBasis` in `app/markets.py`) — a fifth basis pricing
  mineral terminators at the cheaper of the selected market basis and
  the ore path (compressed-ore cost ÷ character-adjusted yield),
  feeding the from-zero readout and M12's ranking like the other
  bases. Yield math inputs: the Reprocessing skill family + implants
  per character (the synced `skills` table), structure bonuses (rigs,
  faction-warfare system bonus, security status — M3's registry holds
  the facility facts). Natural pairing: M13's Reprocessing skill
  recommendations. Not scheduled — the owner sorts it later.
- **Split market selections — a buy-side market beside the sell-side
  market** (owner direction 2026-12-05): today ONE pinned market
  serves both sides of the estimate — the sell side (the hub's lowest
  ask for the finished product, the profit readout's basis) and the
  buy side (the cost-basis walk pricing material inputs) both read
  the same hub (`market_state` in `app/markets.py`, the `mkt` URL
  param + Sell-side market selector on the planner entry, pinned at
  export as `BuildPlan.market_json`). Wanted: **two independent plan
  inputs** — the sell-side market (where the product is estimated to
  sell, driving profit) and the buy-side market (where materials will
  actually be sourced — commonly a different hub; buy minerals in
  Jita, build and sell elsewhere). Flows through: the planner entry
  gains a second selector; the export pins both (a second JSON column
  or a shape change to the pin — expand-contract discipline); the
  detail's Market panel, the acquisition table's market-floor reads,
  and the multibuy export price at the BUY side while the sell tile
  and profit read the SELL side; M12's margin snapshots (keyed per
  pool + market + basis, `app/capability.py`) grow the second market
  dimension. Data: M15's per-hub orders family already syncs multiple
  hubs (`sync_hubs` staged rollout — The Forge seeded, expansions
  rate-headroom-gated), so no new sync work — a second enabled hub is
  the prerequisite to make the split meaningful.
- **Sell-rate prediction + recommended run count per market** (owner
  direction 2026-12-05): a target can clear the margin bar and still
  be a poor build candidate because it barely sells. Two outputs from
  the same math: (1) a **velocity read** — units-per-day (or -week)
  a target actually trades at a market, from the synced daily candles
  (`market_history`, append-only region × type × day, M15's history
  family) with **saturation** context (outstanding sell volume on the
  book, `market_orders`, against traded volume — a full book
  lengthens the expected sell horizon); surfaced beside margins so a
  profitable-but-slow target reads honestly, and feeding M12's
  ranking (margin × velocity — the ranked-recs surface's natural
  second sort key). (2) a **recommended run count** — given a target
  market and a sell horizon (N days), build approximately what sells
  in that window; a planner-entry suggestion against the target-count
  stepper (advisory, never auto-applied — the count stays the owner's
  input). Windowing is query-layer over the candles (the sync
  shape's rule); pick the look-back window and smoothing at pickup.
  Feeds the logistics workflow below.
- **Post-completion logistics workflow** (owner direction
  2026-12-05): where completed builds should go. After a Plan of
  record reaches `complete`, a workflow that recommends **which
  market to transport the finished product to**, ranked by estimated
  sell price per market and tempered by the sell-rate/saturation
  reads above (the destination with the best price × actual
  absorption, not just the best headline price). Lives on the
  terminal plan's detail surface (today read-only after completion) —
  a logistics section naming destination markets, per-market
  estimated proceeds and expected sell-through horizon, and the
  transport leg itself (build location → destination hub; the actual
  hauling is gameplay, the app recommends). Depends on: the
  buy/sell market split (per-market sell reads), the sell-rate
  prediction (absorption), and naturally pairs with M16's wallet
  journal (realized revenue per destination closing the loop — the
  estimate's counterpart).

*(Documentation site landed 2026-11-17: mkdocs-material under `docs/`,
deployed to GitHub Pages by the `Docs` workflow; README links to the
site. Keep pages near the code they document and update them alongside
milestone work so they drift slowly.)*

---

## Industry planner track

**Folded into the milestones (2026-11-22, final pre-implementation
refinement)**: the planner-track sections that lived here — the
structure-manager, planner, and build-plans specs; the multibuy
export; station-container bucketing; the LP-stores investigation;
the M5 expander harness; contract-match fallbacks; the skill-plan
calculator; assignment eligibility; the navbar refinement — are
absorbed by their owning milestones (M3, M4/M5, M6, M13, M15, M16),
with the M6 five-item triage recorded in MILESTONES.md. This file
now carries the platform track and smaller items only.

## Platform / administration

### Deployment upgrade procedure — the schema-migration gate + runbook

(researched 2026-12-01, after the dev deployment hit the code-vs-schema
race four times in one session; deferred by owner direction — capture
now, build when this item is picked up)

**The problem**: the app must never serve code that's ahead of the
database schema. In dev, the bind-mount auto-reloads working-tree code
(including unmerged branches) while `industry.db` migrates only on the
manual `podman exec industry_dev_1 alembic upgrade head` — so branch
checkouts with migrations produce a window of Internal Server Errors
and per-family tick errors until the migration runs. In a hosted
deployment the same class is a botched release ordering. Until this
item lands, the operational awareness stands: **run the migration
promptly after code with a migration lands on the dev deployment, and
expect transient 500s/tick errors in the gap** (self-healing once
migrated — a container restart converges the startup tick).

**The researched design** (two layers):

1. **Startup schema gate** (code): at lifespan startup, compare the
   DB's `alembic_version` against the code's migration head (alembic's
   `ScriptDirectory` API). Dev (`DEV_AUTO_RELOAD`): set a pending flag;
   a middleware renders an explicit 503 naming the exact fix command;
   all sync loops (world/assets/plans) refuse to tick while pending;
   every reload re-checks. Production: **exit non-zero** at startup
   with a clear log line — deploy tooling sees a failed step, not a
   sick app. Recommendation recorded: the dev gate is a **banner, not
   auto-migration** — auto-apply would execute mid-edit, unreviewed
   migration files from the working tree.
2. **Release upgrade runbook** (docs): **stop → backup
   (`sqlite3 industry.db ".backup …"`) → migrate against the stopped
   app (no serving traffic, no concurrent ticks — the SQLite
   "database is locked" class is exactly this overlap; for lighter
   work, the read-only maintenance marker — `.db-maintenance`, see
   MILESTONES M15's operational-hardening note — pauses every write
   path while pages keep serving, so backup/import work needs no stop
   at all) → start (the
   gate verifies schema == head, fail-loud) → verify (health check +
   canary page), with rollback = previous image + restored backup,
   tested once deliberately.** Standing migration discipline for
   release safety (expand-contract): a release's migrations only ADD
   schema (new tables, nullable-ize, new indexes); drops/renames wait
   a release after the code stops using them — keeps the previous
   release's code runnable against the new schema during the rollback
   window (migrations 0015–0019 already follow this shape). CI's
   "Lint, test & migrations" job is the pre-merge pre-flight and
   stays. Known limitation to record: SQLite single-writer means a
   release is a controlled seconds-long outage; the procedure shape
   carries to Postgres if hosted scale-out ever demands it.

**Deliverables when picked up**: the gate PR (lifespan check +
middleware + loop gating + tests), `docs/development/upgrades.md`
(the runbook), and an operational-rules section covering this
session's lessons (never run ad-hoc sync/migration processes
concurrent with the app; ticks are resumable by design; container
restart = startup-tick convergence).

### Observability — central page, storage, tracing

(direction 2026-11-22, from the M15 sync-panel design; **the page
redraws live — owner direction 2026-12-06**: the panels fetch a bare
fragment (`GET /admin/sync/panels`, the page's own data builder) and
swap in place every 30 seconds — no page refresh, the scroll never
moves, open/closed owner panels survive via their remembered state,
hidden tabs skip the fetch, and a Live/Paused chip (localStorage)
toggles the timer; a failed fetch keeps the last content and flags
the chip pink until the next redraw lands)

- **Admin > Observability** is the central page: all available
  observability data in one place — sync status per family, ESI
  rate-limit and error budgets per route group, sync/job durations,
  staleness per table. Specific pages show a **subset** (the Markets
  sync panel shows its families and rate-limit headroom; the
  structures page its sync-source lines) but the checks are **never
  duplicated** — one stored dataset, page-filtered views, the
  central page authoritative.
- **Storage**: telemetry stored locally by default; exportable to
  third-party storage domains — **Prometheus, Loki, Thanos**, or
  other open-source observability applications. **No coalescing
  layer** (owner decision, 2026-11-25): the append-only
  `rate_limit_observations`/`sync_runs` tables ARE the time series at
  raw resolution (7/30-day retention) — don't build aggregation before
  an exporter exists; add one only if a local over-time view is needed
  first. The eventual exporter maps cleanly onto Prometheus metric
  types (<https://prometheus.io/docs/concepts/metric_types/>):
  **gauges** for per-group remaining/max/percentage-of-window and the
  error-budget remainder (the values float up and down — counters
  would be wrong), **histograms** for per-request token costs and
  sync-run durations (the `_count` series covers run totals).
- **SQLite (database) health** (owner note, 2026-11-25): storage usage,
  response times, and row counts on the central page. Landed with the
  slice: page/file storage (WAL file included) and per-table row
  counts, read live at render (`sqlite_stats` in `app/db.py` — no
  schema, renders stay side-effect-free). Still future: **query
  response times** — instrument via SQLAlchemy engine event hooks
  (`before_cursor_execute`/`after_cursor_execute` in-memory
  accumulators, snapshotted on the background tick like the sync-run
  durations) plus slow-query logging. The headroom signals to watch,
  per SQLite best practice: freelist fraction of the file (a VACUUM
  candidate), WAL growth (checkpoint health), and busy/write-lock
  contention — the app runs concurrent background ticks plus request
  renders against one file, and `journal_mode=WAL` is the standard
  mitigation (today's engine sets only `PRAGMA foreign_keys=ON`;
  switching journal modes is a deployment decision to make
  deliberately).
- **Code tracing for future debugging** (future work): implement
  via **OpenTelemetry (OTEL)** where possible — request/job spans
  extending the metrics conventions M15 already records (zero-code
  Python instrumentation; the uv bootstrap caveat is documented in
  MILESTONES.md's M15 note).

### Managed release updates — pull from GitHub Releases, migrate in place

(owner note, 2026-11-25)

The project will run with releases, and DB migrations are a real portion
of the upgrade effort between them — the schema moves with every
milestone (0013 observability telemetry is the latest), and a deployment
that lags `alembic upgrade head` breaks on the first new-table read
(the dev deployment's 500 on `/admin/sync`, 2026-11-25, was exactly
this). Wanted: a **managed update process** that, after a release is
published, pulls it in and brings the deployment up cleanly in place:

- **Pull from GitHub Releases**: fetch the published release (versioned
  artifacts or tag) — not a git checkout — and stage it beside the
  running deployment (the container image / compose stack is the
  deployment shape to build on; `compose.dev.yml` is today's only
  compose file, so a production compose profile arrives with this).
- **Managed DB migration step**: run `alembic upgrade head` as part of
  the update flow itself, never left to the operator's memory — the
  up/down/up cycle convention (CI-proven per release) is the safety net
  the release process leans on. Migration ordering constraints and
  hand-written-migration notes live with the alembic versions.
- **Clean in-place cutover**: backup the SQLite database before
  migrating, apply the update, restart, and verify with a health check
  (the Observability page's sync-status read is a natural post-update
  verification surface) with a documented rollback path (restore
  backup + previous release).
- Prerequisites to settle first: a release pipeline producing versioned
  GitHub Releases (CI already builds and tests per PR; the release
  artifact shape is the missing piece), a pinned-version production
  deployment target, and a decision on how the updater runs (a small
  update script/command wrapping compose, vs. something like
  watchtower-style automation — start manual-but-managed).

### Local user accounts + admin menu

Today the app is single-user (EVE SSO is the only login; the session just
holds an "authenticated" flag — see `is_authenticated` in `app/deps.py`).
Prerequisite work for anything multi-user:

- Local user accounts; the first account created during install is admin
  level.
- Characters become owned by accounts (migration + ownership checks on
  routes/sync).
- Admin menu (visible when logged in as admin) with sub-sections:
  - **Account management**: add, delete, update, manage accounts.
  - **Dashboard**: total users, character count, active users, logins
    (7 days), new users this week/month, logged-in last 24 h.
  - **Observability / health**: database health (connections, query
    counts, errors), ESI health (requests, errors, 401/403/404 counts,
    error-limit budget), logging levels (info/debug/warning/error).
  - **System settings / controls**.
- Deployment note: an access restriction in front of the app remains
  required wherever it is exposed (SSO-only login today).

### Licensing & legal notices (CCP + open source)

(per product direction, 2026-11-20)

The app uses ESI, EVE SSO, the SDE mirror, and EVE image assets —
all under CCP's Developer License Agreement, which requires
preserving CCP's IP notices. The repo already ships a **GPLv3
LICENSE**; this item aligns everything around it.

1. **CCP proprietary notice — UI footer / About screen** (app base
   template's footer; the mockups' `.sidebar-footer` is the shape):
   - Standard copyright & trademark footer:
     *"© 2014–2026 CCP hf. All rights reserved. "EVE", "EVE Online",
     "CCP", and all related logos and images are trademarks or
     registered trademarks of CCP hf."*
   - Non-affiliation disclaimer alongside it:
     *"soliton is an independent third-party application and is not
     affiliated with, endorsed, or sponsored by CCP hf."*
2. **Open-source repository & distribution notices**:
   - Amend the GPLv3 **LICENSE** (or add a preamble note) stating it
     covers the source code only and grants no open-source rights to
     CCP's copyrighted game data, icons, or trademarks.
   - **Third-party dependency notices** (THIRD_PARTY_NOTICES file or
     an About page): the copyright notices and license texts of the
     open-source dependencies — generated via `pip-licenses`
     (Python); relevant because Docker images and bundled web assets
     are distributed. **Repo-specific**: the app also renders images
     from `images.evetech.net` (community image proxy) — include it
     in the attribution review.
   - **Self-hosting note in README.md**: anyone deploying their own
     public instance with their own EVE SSO client ID must accept
     CCP's Developer License Agreement themselves on the EVE
     Developers Portal — say so explicitly to save contributors
     confusion.
3. **Additional disclosures (if applicable)**:
   - **Privacy policy** (applies — the app stores character IDs,
     refresh tokens, and ESI data): a footer link explaining what
     data is stored, how tokens are secured, and how users revoke
     access or delete their data (the forget/revoke flows already
     exist).
   - **Donation / ad disclaimer**: only if donations or ads are ever
     accepted — voluntary donations must not unlock gated features
     (CCP Developer License FAQ).

---

## Smaller items / ideas

- **Workflow documentation screenshot pass** (owner direction,
  2026-11-24): `docs/user-guide/workflows.md` carries the intended
  workflows with per-section figure slots (marked *pending the
  screenshot pass*); the pass itself needs a capture pipeline — a
  headless-browser script that walks each workflow, highlights the
  active control (an outline overlay injected before capture), and
  writes the figure PNGs into `docs/user-guide/img/` named after the
  slots (planner.target, plan.save, plans.actions, …). **Constraint**:
  captures must run against a seeded demo dataset, never the dev
  deployment — screenshots are published-site material and the dev
  database carries live character and corporation names (the AGENTS.md
  rule). Refresh and expand the set at each milestone as surfaces
  stabilize.
- **Plan-of-Plans overview** (owner note, M6 schema review 2026-11-24):
  a single overview aligning all rostered characters and job
  requirements across every existing plan — a Gantt-chart style of
  upcoming jobs, pre-aligned to the plans the M6 one-claim job
  correlation has pinned jobs to (a job installs against one plan
  only, so the overview reads the pins, never re-matches). Future
  milestone investigation — **M9 closed without it (2026-12-05)**;
  M11's DAG visualization is the remaining natural home, or its own
  pickup. **The stacking scenario of
  record** (owner note, M6 export review 2026-11-24): repeated
  deliveries of the same build on a cadence — e.g. the same weekly
  deliverable planned four times over a one-month horizon, four linear
  iterations of one chain — plus the copy workflow it composes with
  (same build re-planned from a different container input/output
  location in the corp hangars; Copy plan is that workflow's front
  door). Linear stacking of copied plans is the v1 shape; deeper
  dependency between the iterations is M9+ material.
- **Session persistence for region/category filters** — the character
  selection is remembered across page visits (see
  `character_filter_groups` / the `?chars=` sentinels); extend the same
  treatment to the region and category dropdowns if it feels inconsistent
  in use.
- **Assets-page re-auth deep links** — anywhere the UI sends users to
  re-authorize, pass a `?next=` destination (the mechanism exists:
  `VALID_NEXT` in `app/routes/auth.py`) so they land back where they
  started.
- **Paused skill queues on the roster** read "Paused"; an entirely empty
  queue still reads "—" — revisit wording if it confuses.
- **Corporation filter on the Character Roster** — show the corporations
  (with corp icons) as a selector across the top of the roster; selecting
  one or more filters the character cards to those corps. Possibly also
  group the cards into per-corporation sections instead of filtering —
  the two approaches could be combined (sections + a filter that hides
  whole sections). Approach TBD; investigate later. Corp data is already
  in place (`characters.corporation_id`, `universe_corporations` for
  names, and the assets page's corp-row picker in `corp-rows.js` is a
  UI precedent worth reusing).

- **Proactive ladder surfacing on the plans surfaces** (owner idea,
  2026-12-03, at M12 slice 4's review): the plan detail now links the
  target's capability report (the BPO ladder at the plan's count), but
  the inverse — flagging a plan whose chain has a days-saved rung
  (an efficiency gain identified) on the plans LIST, not just the
  detail — needs a cheap per-plan ladder summary (the full re-schedule
  per plan row is too heavy for the list; a candidate is caching the
  top rung's days-saved on the snapshot rows or computing it at
  refresh). The batch-scale pricing decision is now settled (M12
  slice 5, 2026-12-03: catalog-scale compute rides the snapshot
  refresh, keyed per pool + market + basis — the margin pass's
  pattern; a ladder summary could ride the same refresh the same
  way, pricing-free since days-saved needs no market).
