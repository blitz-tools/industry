# Upgrades and the schema gate

How a release moves the database schema, and how the app protects
itself when code and schema disagree. The schema gate (issue #192)
is the enforcement half; the runbook below is the operator half.

## The schema gate

The app must never serve code that's ahead of — or rolled back
against — the database schema. At startup (and re-checked every few
seconds while serving), the gate compares the database's
`alembic_version` row against the code's alembic script head
(`app/schema_gate.py`):

- **Dev (`DEV_AUTO_RELOAD`)**: while the database lags, every request
  answers a 503 naming the exact fix command, and the background sync
  loops (assets, world, plans refresh) skip their ticks. The notice
  clears within seconds of running the migration — no restart. The
  gate never auto-migrates: auto-apply would execute mid-edit,
  unreviewed migration files from the working tree.
- **Production**: a mismatched schema fails startup with a clear log
  line (the process exits non-zero) — deploy tooling sees a failed
  step, not a sick app.
- **Rolled-back deployments** (database newer than the code) are
  gated the same way, with a rollback-specific message — never serve
  that state.
- A database with no `alembic_version` table (built by `create_all`
  rather than migrations) reads as OK: no version row is not lag.

Why this exists: the dev deployment's auto-reload swaps code the
moment a file is saved while `industry.db` migrates only on the
manual `alembic upgrade head`. That window used to surface as
cascading `no such column` tick errors — and once (2026-12-07) as
wedged write transactions, `database is locked`, and pool exhaustion
that took the site down until a container restart. The gate turns
the window into one explicit notice, and the tick skips prevent the
cascade.

`GET /healthz` reports the gate as JSON (plus the app version, the
maintenance flag, and a database ping) — 200 when healthy, 503 when
the gate is pending or the database is unreachable.

## The dev-deployment lag window

Best practice for migration-carrying work: **write and apply the
migration to the dev database *before* saving the model edit** —
the window opens the moment `models.py` is saved, not at commit or
merge:

```sh
# Apply the current branch's migrations to the dev DB (post-merge
# it's a no-op):
podman exec industry_dev_1 /opt/venv/bin/alembic upgrade head
```

If the gate's 503 appears anyway, run that command — the app heals
within seconds. If tick errors persist *after* the migration is
applied (wedged transactions from the pre-gate era), restart the
container: `podman restart industry_dev_1` converges everything
(including a WAL checkpoint on clean shutdown).

## The release upgrade runbook

For a deployment upgrade between releases — the production
procedure. SQLite's single-writer model means a release is a
controlled seconds-long outage; the same procedure shape carries to
Postgres if hosted scale-out ever demands it.

1. **Stop** the app (so no traffic and no background ticks share the
   database — the SQLite "database is locked" class is exactly this
   overlap). For lighter work that only reads, the read-only
   maintenance marker (`.db-maintenance`) pauses every write path
   while pages keep serving, so backups and imports need no stop at
   all.
2. **Backup** the database:
   `sqlite3 industry.db ".backup industry-$(date +%Y%m%d).db"`.
3. **Migrate** against the stopped app: `alembic upgrade head`. CI's
   migration cycle (up → downgrade base → up) has already proven the
   scripts both ways.
4. **Start** the app — the schema gate verifies schema == head at
   startup and fails loudly if not.
5. **Verify**: `GET /healthz` returns 200 with the expected version,
   and a canary page renders (e.g. the dashboard).
6. **Rollback** (if needed): the previous image plus the restored
   backup — the restore is only required when a *contract* migration
   ran (see below); for expand-only releases the previous code runs
   fine against the new schema.

### Migration discipline: expand-contract

A release's migrations only **add** schema — new tables,
nullable-ize, new indexes. Drops and renames wait a release after
the code stops using them. This keeps the previous release's code
runnable against the new schema during the rollback window. (Recent
migrations already follow this shape.) CI runs the
up/down/up cycle per release as the pre-merge pre-flight.

## Release pipeline (planned)

Versioned GitHub Releases, a published container image, and a
managed in-place update flow are the next platform slice (HOSTING.md
Phase 0.3) — until then, releases are source checkouts and this
runbook.
