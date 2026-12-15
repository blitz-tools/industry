# SDE data

Blueprint recipes — materials, products, required skills, activity
durations — live in the EVE **Static Data Export** (SDE), not ESI. ESI
cannot answer "what does this blueprint build from"; it supplies what the
SDE can't: which blueprints you own, who you are (skills), what's
installed (jobs), and where things sit (assets). The application mirrors
the SDE locally so recipe queries are plain database joins.

## The source and the gate

The mirror loads from CCP's **SDE-over-HTTP API** at
`sde.evetech.net` (a stable base URL, `sde_base_url`). Its `/latest/`
endpoint is a **manifest** pinning the exact release — build number,
release date, and one entry per table, each carrying a sha256
`version` that changes only when that table's data changes. A check
fetches the manifest (one small request) and compares the stored
per-table versions: **unchanged tables skip download entirely** — map
data rarely changes, where a re-release once meant re-fetching a
141 MiB monolith to rebuild everything.

Changed tables stream as JSON Lines (gzip transfer, no auth) through
the adapter layer (`app/sde_rows.py`) into the same `sde_*` mirror
tables the queries have always read — the serving contract is
unchanged; only the source moved. Staging happens in a temporary
database, so the live file's write transaction is the short final
swap; a failure leaves the previous mirror intact, and the mirror
never mixes releases (a new release re-derives the whole set
together).

There is no application-side migration and no ORM involved — the
import owns its tables.

The initial import on a fresh deployment is the administrator's call:

```sh
podman compose -f compose.dev.yml run --rm dev python -m app.sde import
podman compose -f compose.dev.yml run --rm dev python -m app.sde info
```

(Any Docker-compatible compose runtime works too, as does plain `uv run`
outside a container.)

## Automatic maintenance

A background loop polls hourly but performs a real check at most once
every 24 hours (a persisted gate, so restarts don't reset it). The
check compares the manifest's per-table versions; changed tables
stream and rebuild selectively. The loop only **maintains an existing
mirror**: it never performs the initial import on a fresh deployment.

## Admin page

**Admin → SDE Data** in the application shows the last check, last
import, current release, outcome, and table counts, plus the controls:

- **Import now** — forced full re-import, behind a confirm dialog.
- **Check now** — the cheap manifest-only check, without downloading.
- **Pause automatic imports** — persisted across re-imports.
- **Stop current import** — cooperative cancel between stream lines;
  the previous mirror stays intact.
