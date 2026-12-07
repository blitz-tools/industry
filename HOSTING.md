# Hosting migration — assessment & roadmap

The plan of record for moving the planner from a single-user local
application to a hosted, multi-account service — assessed 2026-12-06 after a
full exploration of the codebase (auth, data model, sync layer, deployment,
CI (Continuous Integration)). This document is the platform track's roadmap:
each slice carries a status marker so progress is trackable as work lands
in-line with feature milestones, the same way `MILESTONES.md` tracks them.
When a slice is picked up, file its GitHub issue and update the marker here;
when a phase completes, record the completion in `MILESTONES.md` as usual.

**Delivery posture (owner decision, 2026-12-06)**: the migration is real but
**not started** — it proceeds in chunks alongside feature work, and the app
**remains a local application for personal use throughout**. Nothing in
Phases 0–3 changes the local single-user experience (one account, backfilled
from the existing data). Hosting (Phase 4) and opening the service to other
account holders are separate, deliberate decisions at the end, not
consequences of the earlier phases.

**Relationship to parked issues**: this track subsumes the platform issues —
issue #192 (deployment upgrade procedure) is Phase 0, #195 (local user
accounts + admin menu) is Phases 1–3, #194 (managed release updates) is
Phase 5 — and it is the recorded unblock for M14 (capsuleer bidding).

Status legend: **parked** (not started) · **active** · ✅ **complete**.

## Goal

A hosted multi-account service (DigitalOcean-class platform) where each
account manages its own characters, corporations, and rosters — invisible
across accounts — with its own `main` character (the director whose larger
ESI (EVE Swagger Interface) scope set covers corporation-only data such as
wallets and jobs). Shared resources — the SDE (Static Data Export) mirror,
world-state syncs, market data, observability — stay single-copy and
administrator-managed, never duplicated per account.

### Owner decisions of record (2026-12-06)

- **Scale target**: 10–100 accounts.
- **Login**: EVE SSO (Single Sign-On) is the login — the first SSO login
  creates the account; characters link in-app. Local email/password is a
  deferred optional admin break-glass, not a launch requirement.
- **Onboarding**: invite-only at first (admin creates/approves); open
  registration behind a config flag, default off.
- **Delivery**: incremental slices in-line with feature work; local/personal
  until a deliberate cutover.

## No-regret slices

These deliver standalone value to the *local* application and can land at
any time, in any order, without committing to hosting:

- **0.1–0.5 (Phase 0)** — health endpoint, startup schema gate, release
  pipeline, runbook, version discipline: pure operational wins for the dev
  deployment (and they close #192).
- **1.3** — auth middleware replacing the 73 inline route guards: a cleanup
  on its own merits.
- **1.6** — ESI token encryption at rest: worthwhile even single-user.

## Current state (2026-12-06 exploration)

### What already maps well to multi-account

- **Owner-keyed sync layer**: `assets`/`blueprints`/`skills`/
  `industry_jobs` etc. already key on (`owner_type`, `owner_id`); the sync
  engine and `UniverseResolver` are owner-agnostic (`app/esi/assets.py`,
  `app/esi/universe.py`). Tenancy attaches at the character→account
  boundary, not in the sync layer — the hard part of a multi-tenant data
  model is already solved.
- **Multi-character roster already works** — any number of characters across
  EVE accounts, per-corporation grouping on `/characters`
  (`app/routes/auth.py:67-77`, `app/routes/web.py`).
- **Main/director concept exists**: `characters.is_main` plus the
  Director/CEO role gate (`app/esi/roles.py`); corporation syncs already run
  through the main's token (`_sync_corporation_locked`,
  `app/esi/assets.py:1050`).
- **The three-layer data model matches the shared/private split exactly**
  (per MILESTONES "Architecture: three data layers"): SDE mirror (`sde_*`,
  drop-and-recreate per release, `app/sde.py`), public world state
  (owner=public), user state.
- **Admin surfaces exist** (`/admin/sde`, `/admin/sync` observability,
  `/admin/webhooks`) — they need an admin gate, not a rebuild.
- **Operational hardening exists**: read-only maintenance mode
  (`.db-maintenance` marker), ETag-cached ESI client with rate-limit
  telemetry, expand-contract migration discipline (recent migrations already
  follow it).

### What blocks multi-account

1. **No accounts, no RBAC (Role-Based Access Control)** — the
   `is_authenticated` boolean (`app/deps.py:51`) is the only gate; 73 inline
   guards across 11 route files, everything reachable including `/admin/*`.
   No CSRF (Cross-Site Request Forgery) protection beyond same-site=lax
   cookies.
2. **`is_main` is a global singleton** — 17 call sites across routes, syncs,
   scheduler, planner, and capability must become per-account.
3. **No tenancy column anywhere** — 44 tables; the user-state tables
   (`structures`, `sync_hubs`, `build_plans` + 8 child tables,
   `webhook_endpoints`, `wallet_divisions`, `wallet_entry_tags`,
   `corp_loyalty`, `capability_snapshots`, …) are global single-owner rows.
4. **Plaintext ESI tokens** on `characters` rows; cookie sessions signed by
   `secret_key`.
5. **Single-process invariants** — per-character token-refresh locks, the
   module-level ESI limiter, sync locks (`app/esi/client.py:54-61` etc.).
   One uvicorn worker is load-bearing (acceptable — it matches the
   deployment model; horizontal scaling is explicitly deferred).
6. **SQLite** — the WAL (Write-Ahead Logging) + busy-timeout hardening in
   `app/db.py` exists precisely because of write contention with *one*
   user; the live database is ~1.45 GB and is the system of record.
7. **Background sync model is deployment-global** — four asyncio loops in
   the lifespan; no per-account cadence or fairness; ESI rate limits are per
   *application* (client id), shared across all accounts.
8. **SSO callback and base URL default to localhost**; one ESI application
   registration per callback URL.
9. **No release/deploy pipeline** — no tags, releases, deploy step, health
   endpoint, or metrics export.

## Feasibility verdict — migrate, don't rewrite

**The current codebase is viable to migrate, and migration is decisively
cheaper than a rewrite.** The hard part of a multi-tenant data model
(owner-keyed syncs) is already solved; the remaining costs are concentrated
and mechanical (tenancy columns, a boolean gate swapped for account auth,
per-account main resolution). The ESI layer (ETag cache, limiter,
rotation-safe refresh, maintenance mode) and the planning domain (scheduler,
waves, invention, capability) embody months of hardening against real ESI
behavior — recreating them is the majority of the product; tenancy is the
minority. Estimated total: **~3.5–5 months of focused effort** across six
phases, protected by the 857-test suite.

## Database evaluation — PostgreSQL hosted; SQLite stays dev/test

**Recommendation: managed PostgreSQL for the hosted deployment; SQLite
remains the dev/test database; the app becomes dual-dialect, tested on
both.**

- **Why**: SQLite's single-writer model already shows contention at one
  user (world-sync snapshot passes hold the write lock for seconds — the
  WAL/busy-timeout settings in `app/db.py` exist because of it). At 10–100
  accounts (ETag cache writes on every ESI response, per-account syncs,
  plan refreshes) that becomes latency and 500s. PostgreSQL brings real
  write concurrency, `pg_dump` backups without the maintenance-marker
  ritual, PITR (Point-In-Time Recovery), and the swap path is already
  prepared (`alembic/env.py:23` notes the driver swap; `make_engine`
  isolates the SQLite pragmas behind a URL check).
- **Honest costs** (sized in Phase 4): a dialect audit — the
  `sqlite_where` partial unique indexes on `structures`/
  `structure_registrations`/`sync_hubs` need `postgresql_where`
  counterparts; `sqlite_stats` in the admin page; every migration checked
  for SQLite-isms; a PostgreSQL CI lane; and a one-shot migration of the
  owner's 1.45 GB database (COPY table-by-table, skip `esi_cache`/`sde_*`,
  sequence fixups).

## Account & RBAC design

### Tables (expand-contract migrations)

```text
accounts:     id, display_name, is_admin (bool), status, created_at/updated_at,
              main_character_id (FK characters, nullable)   # replaces is_main
invites:      id, code (unique), note, created_at, expires_at,
              used_at, used_by_account_id
characters:   + account_id (FK, nullable → NOT NULL after backfill)
```

**Login→account mapping via character link, not `owner_hash`** — the roster
intentionally supports characters from multiple EVE accounts, so
`owner_hash` would break that. In the SSO callback (`app/routes/auth.py:80-125`):

1. Character exists with `account_id` → resume that account.
2. Character unknown, session holds `account_id` → link (the existing
   add-character flow).
3. Character unknown, no session → account creation: valid `?invite=CODE`,
   or the bootstrap rule (accounts table empty → first account
   `is_admin=true`, per #195), or the `open_registration` flag (default
   off).

Sessions change from `session["authenticated"]=True` to
`session["account_id"]`. Signed-cookie sessions stay.

### RBAC: two roles (admin, account) → `accounts.is_admin` boolean

No framework, no role column — one boolean checked in one dependency. Add
roles only when a third one exists.

### Route guards → middleware (replaces the 73 inline guards)

1. **Auth middleware** in `app/main.py`: everything outside an allowlist
   (`/`, `/auth/*`, `/static/*`, `/healthz`, favicon) requires
   `session["account_id"]`, else redirect to `/`.
2. **`CurrentAccount` dependency** in `app/deps.py` (loads the Account,
   404 if disabled) — carries `main_character_id` and scopes queries.
3. **Delete the 73 inline guards** — a mechanical scripted pass plus
   review.
4. **CSRF**: an Origin/Referer check middleware for mutating methods (host
   must match `base_url`), keeping SameSite=Lax. Zero template changes —
   avoids touching every form in the Jinja2 UI.

### Token encryption at rest

Fernet (`cryptography`) with `token_encryption_key` in Settings; helpers in
a new `app/crypto.py`; encrypt/decrypt at `app/routes/auth.py:39-64`
(upsert) and `app/esi/client.py:501` (refresh). Required in production,
optional in dev (unset = plaintext + warning) so the dev container and
existing tests don't break. One-shot re-encryption script for the live
database.

### Tenancy: which tables get `account_id`

**Per-account** (add the FK, scope every query):

- `characters` (the anchor).
- `build_plans` — the 8 child tables inherit via `plan_id` FK; no new
  column.
- `structures` + `structure_registrations` (unique constraints become
  per-account).
- `webhook_endpoints` (+ deliveries via FK), `wallet_divisions`,
  `wallet_entry_tags`, `corp_loyalty` (+ distributions),
  `capability_snapshots` (+ matches via FK).
- **Corporation-synced owner-keyed rows** (`assets`, `blueprints`,
  `industry_jobs`, `data_syncs`, `wallet_balances`, `wallet_journal`,
  `wallet_journal_syncs`): stamp a nullable indexed `account_id` at sync
  time. Without it, two accounts with Directors in the *same* corporation
  would overwrite each other's rows and share journal-backfill state. The
  sync layer gains one `account_id=` parameter — a contained change.
- `skill_queues`, `character_loyalty`, `asset_names` inherit via
  `characters.account_id`; no new column.

**Shared, admin-managed (no `account_id`)**: `sde_*`/`sde_meta`,
`universe_*`, `cost_indices`, `market_prices`, `contracts`/
`contract_items`, `market_orders`, `market_history` (+ syncs), `lp_offers`,
`esi_cache` (keyed by character; one account per character),
`rate_limit_observations`, `sync_runs`. **`sync_hubs` moves from user state
to admin-shared** — the enabled set drives the global world-sync loops, so
it must be single-copy; accounts select from the enabled hubs in their
plans (planner behavior unchanged, now over the admin's set). Per-account
hub preferences are a deferred table if ever wanted.

### Per-account main (the `is_main` refactor)

`accounts.main_character_id` replaces `characters.is_main` (expand-contract:
add + backfill from the current main, drop in a later release). New
`app/tenancy.py`:

- `get_main_character(db, account)` — route contexts (drop-in at
  `routes/corp.py:102`, `routes/planner.py:561,769`,
  `routes/training.py:102,209`, `routes/capability.py:235,280`,
  `routes/web.py:235-238,332-348`).
- `iter_accounts_with_mains(db)` — loop/background contexts wrap in
  per-account iteration (`scheduler.py:944,1020`, `plans.py:468`,
  `capability.py:451`, `esi/assets.py:1056`, `esi/world.py:706`,
  `planner.py:1050`) — the L-sized blast radius.
- `account_owner_filter(account)` — roster ∪ main's-corporation owner
  scoping for queries.

Set-main (`routes/web.py:332-348`) becomes account-scoped.

## Per-account sync fairness

- **Asset/character sync loop**: still one loop over all characters
  app-wide (ETag fresh-windows keep most ticks 304); add jittered
  per-character due times and a global concurrency semaphore (2–4). The
  module-level ESI limiter already enforces the shared per-application
  error budget — fairness comes from scheduling, not the limiter.
- **World syncs**: unchanged (single copy). Structure-market scope-holder
  rotation selects holders across all accounts, LRU (Least Recently Used)
  first — simpler than per-account rotation and honors single-copy.
- **Plans refresh loop**: iterates all accounts' plans.
- **Honest ceiling**: ESI limits are per client id; at ~100 active accounts
  the cadence may need lengthening or a second ESI application
  registration (deferred).

## Deployment architecture (for the eventual cutover)

**Single DigitalOcean Droplet (2 vCPU / 4 GB) + production compose profile,
DO Managed PostgreSQL, and Caddy.**

- Droplet over App Platform: the single-process invariants require exactly
  one long-lived worker; compose matches the existing Dockerfile contract;
  no autoscaling needed for a server-rendered Jinja2 app at this scale.
- **Caddy** for reverse proxy + Let's Encrypt TLS (Transport Layer
  Security) — automatic issuance and renewal, a ~6-line Caddyfile, no
  certbot timers. `BASE_URL` = the https URL (already drives the secure
  cookie flag, `app/main.py:97`).
- Managed PostgreSQL over VPC (Virtual Private Cloud);
  `DATABASE_URL=postgresql+asyncpg://…`.
- A new `/healthz` (database ping, maintenance state, version) feeding
  uptime monitoring.
- Secrets: `.env` on the droplet (chmod 600, documented in the runbook) —
  `SECRET_KEY`, `TOKEN_ENCRYPTION_KEY`, ESI client id/secret/callback,
  `DATABASE_URL`.
- **A new ESI application registration** for the hosted domain (callback
  must match byte-for-byte, `app/config.py:38`); the localhost registration
  keeps working for dev.
- Backups: managed daily snapshots + PITR, weekly `pg_dump` to DO Spaces,
  and a practiced restore drill.

## Release/upgrade pipeline (closes #192, #194)

1. Real semver in `pyproject.toml`, surfaced in `/healthz` + the admin
   menu.
2. GitHub Actions on tag `v*`: build the existing production Dockerfile
   stage → push to GHCR (GitHub Container Registry) → GitHub Release.
3. `compose.prod.yml`: caddy + web (image pinned
   `ghcr.io/…/industry:vX.Y.Z`, never `latest`). The existing
   `docker-compose.yml` stays as the simple self-host SQLite profile.
4. **Startup schema gate (#192)**: compare the database's
   `alembic_version` against the code head — dev: banner; production: log
   and exit non-zero. The container command becomes
   `alembic upgrade head` → gate → serve.
5. **Release runbook (#192)**: stop → `pg_dump` → edit pin → `up -d` →
   `/healthz` verify; rollback = previous pin + restored dump only if a
   contract migration ran. Expand-contract keeps single-release rollback
   safe.
6. **Managed updates (#194)**: `scripts/upgrade.sh` (check latest release,
   backup, pull, up, health-check, auto-rollback on failed healthz) + an
   admin "Upgrade" page riding the existing background-task spawn pattern.
7. Zero-downtime is **not targeted** — single worker + startup migration
   means a controlled seconds-long outage per release, exactly as #192
   records.

## Phased plan

Sizes: S <1 day · M 1–3 days · L 1–2 weeks · XL >2 weeks. Phases 2–3 can
partially overlap; within a phase, dependencies run downward.

### Phase 0 — Groundwork, no behavior change · ~1 week

| Slice | Size | Status |
|---|---|---|
| 0.1 `/healthz` endpoint | S | ✅ complete (2026-12-07 — version, schema-gate revisions, maintenance flag, DB ping; 503 when the gate is pending) |
| 0.2 Startup schema gate (#192) — `app/schema_gate.py` + tests | M | ✅ complete (2026-12-07 — dev 503 banner naming the fix, tick skips, production startup exit; TTL re-check heals without a restart; `docs/development/upgrades.md` carries the runbook) |
| 0.3 Release pipeline: tags → GHCR → Releases; `compose.prod.yml` skeleton | M | parked |
| 0.4 Release runbook doc | S | ✅ complete (2026-12-07 — `docs/development/upgrades.md`) |
| 0.5 Version discipline (semver, shown in admin) | S | ✅ complete (2026-12-07 — the package version surfaces in /healthz and the sidebar footer; per-release bumps ride the release-pipeline slice 0.3) |

### Phase 1 — Accounts & auth · ~2–3 weeks

| Slice | Size | Status |
|---|---|---|
| 1.1 `accounts` + `invites` tables, models, migration | M | parked |
| 1.2 SSO callback → account mapping; `session["account_id"]` — extend `tests/test_auth_callback.py` heavily (riskiest auth change) | M | parked |
| 1.3 Auth middleware + `CurrentAccount` dependency; remove the 73 inline guards | M | parked |
| 1.4 Invite flow UI + first-account-is-admin bootstrap | M | parked |
| 1.5 CSRF Origin-check middleware | S | parked |
| 1.6 Token encryption at rest (Fernet, `app/crypto.py`, re-encrypt script) | M | parked |
| 1.7 Rewrite `docs/admin/security.md` (the single-tenant model must not survive) | S | parked |

### Phase 2 — Tenancy · ~4–6 weeks (highest risk)

| Slice | Size | Status |
|---|---|---|
| 2.1 `characters.account_id` + backfill (existing live data → account #1) | M | parked |
| 2.2 `accounts.main_character_id` + `app/tenancy.py`; convert the 17 `is_main` sites | **L — flagged risky** | parked |
| 2.3a `build_plans` family + plans/planner route scoping | M | parked |
| 2.3b `structures` + registrations scoping (per-account uniques) | M | parked |
| 2.3c Wallet divisions/tags, corp loyalty scoping | M | parked |
| 2.3d Capability snapshots/matches scoping | M | parked |
| 2.3e Webhook endpoints/deliveries scoping | S | parked |
| 2.4 Corporation-data account stamping (sync layer gains an account param) | **L — flagged risky** | parked |
| 2.5 Roster/forget/list-query scoping sweep + `account_owner_filter` | M | parked |
| 2.6 Multi-account fixtures + cross-account isolation tests | M | parked |

### Phase 3 — Admin & shared resources (#195) · ~2 weeks

| Slice | Size | Status |
|---|---|---|
| 3.1 Admin gate on `/admin/*` + admin menu | M | parked |
| 3.2 Account management page (list, disable, invites) | M | parked |
| 3.3 `sync_hubs` → admin-shared; plans select from enabled hubs | M | parked |
| 3.4 `open_registration` config flag (default off) | S | parked |
| 3.5 Verify SDE/observability pages are admin-gated, cross-account-safe | S | parked |

### Phase 4 — Hosting (PostgreSQL + DigitalOcean) · ~3–4 weeks

| Slice | Size | Status |
|---|---|---|
| 4.1 Dialect audit + fixes (partial indexes, `sqlite_stats`, migrations) | **L — flagged risky** | parked |
| 4.2 PostgreSQL CI lane (`TEST_DATABASE_URL` + service container) | M | parked |
| 4.3 SQLite→PostgreSQL migration tool for the 1.45 GB database (rehearse against a copy first) | **L — flagged risky** | parked |
| 4.4 `compose.prod.yml` full: caddy + web + managed PostgreSQL + secrets docs | M | parked |
| 4.5 Provision droplet, DNS, new ESI application registration, cutover | M | parked |
| 4.6 Backups + restore drill | M | parked |
| 4.7 Uptime monitoring on `/healthz` | S | parked |

### Phase 5 — Release automation & hardening · ~2–3 weeks

| Slice | Size | Status |
|---|---|---|
| 5.1 Managed updates (#194): `scripts/upgrade.sh` + admin trigger + auto-rollback | L | parked |
| 5.2 Sync fairness: jittered scheduling, concurrency semaphore | M | parked |
| 5.3 Structure-market holder selection, app-wide LRU | S | parked |
| 5.4 Per-account rate-limit/sync telemetry views for the admin | M | parked |

**Risky slices and mitigations**: 2.2 (blast radius — the call-site shapes
are uniform and the 857-test suite covers them), 2.4/2.5 (a missed query =
a cross-account leak — dedicated isolation tests in 2.6), 4.1/4.3 (dialect
parity + the one-shot data migration — the PostgreSQL CI lane and
rehearsing 4.3 against a copy).

## Explicit deferrals

Open registration (the flag ships off) · email/password accounts (#195
break-glass) · multi-worker/horizontal scaling · the OTEL (OpenTelemetry)
remainder (#193) · billing/quotas · multiple ESI application registrations
(rate-limit sharding) · server-side session store, double-submit CSRF
tokens, RBAC frameworks · per-account market hub preferences.

## Tests and dev workflow

- `tests/conftest.py` gains an account factory (two accounts × rosters ×
  plans); **cross-account isolation tests** become a first-class pattern:
  account B's data never renders for account A; direct-ID access 404s.
- New tests: the SSO→account mapping matrix, middleware allowlist, schema
  gate, backfill migrations, token-encryption round-trip, CSRF.
- PostgreSQL lane: the full suite + migration cycle against a CI PostgreSQL
  container; in-memory SQLite stays the fast default.
- **Dev container unchanged**: `compose.dev.yml` keeps bind-mount + SQLite;
  the local database survives Phase 2 via in-place alembic backfills
  (2.1/2.2); Phase 4's PostgreSQL cutover affects only the hosted
  deployment.

## Verification (per phase, when implemented)

- Every slice: `podman compose -f compose.dev.yml run --rm dev pytest`
  green (857-test suite; CI runs ruff + pytest + migration cycle).
- Phase 1: manual SSO login matrix on the dev deployment (existing
  character resumes the account; new character links; invite code;
  first-account bootstrap; disabled account rejected).
- Phase 2: two-account isolation check on dev — account B's plans/assets/
  corporation pages never render for account A; direct URL access 404s.
- Phase 4: rehearse the SQLite→PostgreSQL migration against a copy of the
  live 1.45 GB database; the Typhoon golden chain renders identically on
  the hosted deployment; `/healthz` green; restore drill passes.
- Phase 5: deliberate rollback test — upgrade to a release, verify, roll
  back to the previous pin, verify again.
