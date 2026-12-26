# Restarting the dev container

The runbook for standing the dev deployment back up after a reboot or
any other full stop: the machine restarted, the container exited, and
the app should be running again. Written to be followed exactly —
every command, its expected result, and where to branch when the
result differs.

This page covers the **dev container** (`compose.dev.yml`). First-time
setup — `.env`, the EVE SSO application registration, the first `up` —
lives in [getting started](getting-started.md). The self-host
production profile restarts with plain `podman compose up -d`; see
[installation](../admin/installation.md). Release upgrades that carry
migrations have their own runbook in [upgrades](upgrades.md).

Run everything from the repository root: the directory containing
`compose.dev.yml`. `docker compose` works anywhere `podman compose`
appears below — substitute as needed.

## Preconditions

Three quick checks before starting; each is one command:

**1. The working directory is the repository root.**

```sh
ls compose.dev.yml
```

**2. `.env` exists.**

```sh
ls .env
```

If it is missing, `up` fails with an env-file error — do the one-time
setup in [getting started](getting-started.md) first.

**3. A compose-capable container runtime is installed.**

```sh
podman --version
```

Nothing else must be true up front: a missing image is built by the
first `up`, and pending database migrations surface during
verification below, with a one-command fix.

## Start

```sh
podman compose -f compose.dev.yml up -d dev
```

The container is named `industry_dev_1`. After a reboot it sits in
`Exited` state; `up` starts it in place, keeping its environment and
logs. On a fresh checkout, `up` creates and starts it, building the
image first when it does not exist. The `-d` flag detaches: the
command returns once the container is up.

## The dev app runs the working tree

The container bind-mounts the repository at `/app` and runs uvicorn
with `--reload`, so **the app always serves the checked-out working
tree** — edits, branch switches, and pulls go live within seconds,
and open browsers auto-refresh themselves (`DEV_AUTO_RELOAD`, via
`app/static/dev-reload.js`). The standard practice: keep the latest
working branch checked out while a session is delivering, so the
owner verifies efforts against the branch as they land — never a
stale checkout, and never waiting for a merge. The database is the
same file across branches, so branch movement never loses state; a
branch that adds a migration shows the schema-gate banner until it
is applied (the failure-modes table below).

Two controls while developing:

- **Hold browser reloads**: `touch .dev-reload-paused` — browsers
  hold while the marker exists; remove it and the next poll reloads.
- **Code or dependency changes don't take effect?** Python reloads on
  file change; `pyproject.toml`/`uv.lock` changes need the image
  rebuilt (the failure-modes table).

## Verify

**1. The container is Up.**

```sh
podman ps --format '{{.Names}}\t{{.Status}}'
```

Expected: `industry_dev_1` with an `Up` status. If
`podman ps -a` shows it as `Exited` instead, it crashed at startup —
find out why with `podman logs industry_dev_1`, fix per
[failure modes](#failure-modes), and start again.

**2. The health endpoint answers HTTP 200.**

```sh
curl http://localhost:8000/healthz
```

Expected JSON — the shape is what matters; the version and the
revision numbers move with the code:

```json
{"status":"ok","version":"0.1.0","schema":{"ok":true,"database":"0057","code":"0057"},"maintenance":false,"database":"up"}
```

- `schema.ok` — the schema gate's verdict; `database` and `code` are
  the alembic revisions and must match.
- `maintenance` — the read-only maintenance mode flag; `true` means
  the `.db-maintenance` marker exists at the repo root.
- `database` — a live database ping; `"down"` means unreachable.

**3. A page renders.**

```sh
curl -o /dev/null -w '%{http_code}\n' http://localhost:8000/
```

Expected: `200` (the sign-in page for a logged-out browser). The app
is now serving at <http://localhost:8000>.

All three checks pass — done.

## Failure modes

Each row pairs a symptom with its fix:

| Symptom | Fix |
|---|---|
| Every page (and `/healthz`) returns 503 naming "Database schema is behind the code" | A migration is pending. Apply it: `podman exec industry_dev_1 /opt/venv/bin/alembic upgrade head`. The notice clears within seconds — no restart. |
| The app hangs outright after a code change (`/healthz` times out) | The auto-reloader can wedge mid-restart — rapid successive file changes leave the old process stuck on "Waiting for connections to close", and a held connection blocks the new one. Restart the container: `podman restart industry_dev_1` converges wedged transactions — then apply any pending migration as above (the reloader never runs migrations; a branch carrying one wedges or 503s until it is applied) and verify `/healthz`. |
| 503 naming "Database schema is AHEAD of the code" | The checkout is older than the database — update the code rather than serving this state. See [upgrades](upgrades.md). |
| `/healthz` reports `"maintenance":true` unexpectedly | Remove the `.db-maintenance` marker at the repo root to resume writes. |
| `/healthz` reports `"database":"down"` | Inspect `podman logs industry_dev_1`. |
| `curl` gets connection refused | The container is not serving. Check `podman ps -a`; an `Exited` entry means it stopped or crashed — `podman logs industry_dev_1` says why. |
| `.env` changed but the app still reads the old values | `env_file` values are baked into the container at creation. Recreate it: `podman compose -f compose.dev.yml up -d --force-recreate dev` — bind mounts keep the code and database, so recreation is safe. |
| `pyproject.toml` or `uv.lock` changed | Dependencies live in the image, so rebuild it and start again: `podman compose -f compose.dev.yml build dev`, then `up -d dev` as above. |
| Background sync tick errors persist after the migration was applied | Restart the container: `podman restart industry_dev_1` — it converges wedged transactions and WAL-checkpoints the database on clean shutdown. |

## Stop

```sh
podman stop industry_dev_1
```

A clean stop that keeps the container and its baked environment, so
the next `up -d dev` is a fast in-place start. The database is a file
at the repo root (`industry.db`), bind-mounted into the container —
stopping, restarting, or recreating the container never touches it.
