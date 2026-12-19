"""Admin section: SDE data status and controls, Observability.

The SDE mirror is administrator-controlled: a background loop checks
the sde.evetech.net manifest at most once per configured interval and
rebuilds the changed tables on change — but only once an initial
import exists and while imports are not paused (see app/sde.py). This
page is the control surface: the initial Import now, the
interval-bypassing Check now, pause/resume of the automation, and a
stop for a running import. Single-user app today: the session gate is
the only access control (local accounts are a TODO platform item).

Admin > Observability (M15) is the central view of the one stored
telemetry dataset: every sync kind's latest run — public, character,
and corporation families, with status, duration, and staleness — plus
per-group ESI rate-limit headroom. Specific pages show page-filtered
subsets of the same dataset (the markets sync panel when it lands); the
checks are never duplicated. Grown in place from the framework slice's
sync-status page, so the route path stays /admin/sync.
"""

import asyncio
import json
import logging
import sqlite3
from datetime import timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from markupsafe import Markup
from sqlalchemy import func, select

from ..charts import SERIES_HUES, chart_data, line_chart, sparkline
from ..db import sqlite_stats, utc_now
from ..deps import DbDep, is_authenticated
from ..esi.assets import (
    KIND_CHAR_ASSETS,
    KIND_CHAR_BLUEPRINTS,
    KIND_CHAR_JOBS,
    KIND_CHAR_LOYALTY,
    KIND_CHAR_SKILLS,
    KIND_CORP_ASSETS,
    KIND_CORP_BLUEPRINTS,
    KIND_CORP_JOBS,
    OWNER_CHARACTER,
    OWNER_CORPORATION,
)
from ..esi.telemetry import (
    ERROR_LIMIT_BUDGET,
    error_limit_history,
    error_limit_pct_used,
    latest_error_limit,
    latest_sync_runs,
    meter_class,
    rate_group_headroom,
    rate_group_history,
    sync_duration_history,
)
from ..esi.world import (
    KIND_COST_INDICES,
    KIND_FW_SYSTEMS,
    KIND_HISTORY,
    KIND_LP_OFFERS,
    KIND_MARKET_PRICES,
    KIND_ORDERS,
    KIND_PUBLIC_CONTRACTS,
    KIND_STRUCTURE_MARKETS,
    ORDERS_CADENCE_MINUTES,
    OWNER_STRUCTURE,
    PUBLIC_OWNER_ID,
    PUBLIC_OWNER_TYPE,
    public_sync_rows,
    world_sync_tick,
)
from ..markets import (
    KIND_STRUCTURE,
    MARKETS_SCOPE,
    hub_rows,
    structure_scope_held,
)
from ..models import (
    Character,
    Contract,
    CostIndex,
    DataSync,
    FwSystem,
    LpOffer,
    MarketHistory,
    MarketOrder,
    MarketPrice,
    WebhookDelivery,
    WebhookEndpoint,
)
from ..sde import (
    check_and_import,
    ensure_sde_meta,
    import_exists,
    import_in_progress,
    is_paused,
    request_cancel,
    resolve_db_path,
    sde_info,
    set_paused,
)
from ..templates import templates
from ..webhooks import sign_body

router = APIRouter()

logger = logging.getLogger(__name__)


def _db_path(request: Request):
    return resolve_db_path(request.app.state.settings.database_url)


def _spawn(request: Request, force: bool) -> None:
    """Run the check/import in a worker thread (a changed release means a
    multi-minute download); the task reference keeps it alive."""
    settings = request.app.state.settings
    db_path = _db_path(request)

    async def run() -> None:
        await asyncio.to_thread(
            check_and_import,
            db_path,
            base_url=settings.sde_base_url,
            user_agent=settings.esi_user_agent,
            force=force,
        )

    request.app.state.sde_check_task = asyncio.create_task(run())


@router.get("/admin/sde")
async def admin_sde_page(request: Request):
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)

    db_path = _db_path(request)
    # Normalizes a pre-check-era sde_meta so the fields read cleanly.
    # A locked database degrades instead of crashing the page (the
    # 2026-12-12 incident: a wedged write lock 500ed every load):
    # sde_info tolerates the older shapes, so the page renders and the
    # normalization simply happens on a later visit.
    if db_path.exists():
        try:
            ensure_sde_meta(db_path)
        except sqlite3.OperationalError:
            logger.warning("sde_meta normalization deferred — database locked")
    meta, counts = sde_info(db_path)
    return templates.TemplateResponse(
        request,
        "admin_sde.html",
        {
            "authenticated": True,
            "active": "admin-sde",
            "meta": meta,
            "counts": counts,
            "in_progress": import_in_progress(),
            "has_import": import_exists(db_path),
            "paused": is_paused(db_path),
            "check_interval_hours": request.app.state.settings.sde_check_interval_hours,
        },
    )


@router.post("/admin/sde/check")
async def admin_sde_check(request: Request):
    """Check now: same engine as the background loop, bypassing only the
    interval gate (the manifest comparison still applies — an unchanged
    release reports up-to-date, it does not re-import)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    _spawn(request, force=False)
    return RedirectResponse("/admin/sde", status_code=303)


@router.post("/admin/sde/import")
async def admin_sde_import(request: Request):
    """Import now: a full download and re-import regardless of the stored
    manifest versions — the administrator's trigger for the initial
    import on a fresh deployment, or a manual refresh."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    if import_in_progress():
        return RedirectResponse("/admin/sde", status_code=303)
    _spawn(request, force=True)
    return RedirectResponse("/admin/sde", status_code=303)


@router.post("/admin/sde/pause")
async def admin_sde_pause(request: Request):
    """Toggle the pause on automatic imports (manual buttons still
    work)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    db_path = _db_path(request)
    set_paused(db_path, not is_paused(db_path))
    return RedirectResponse("/admin/sde", status_code=303)


@router.post("/admin/sde/stop")
async def admin_sde_stop(request: Request):
    """Stop the running check/import at the next boundary (checked
    between download chunks — lands within seconds)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    request_cancel()
    return RedirectResponse("/admin/sde", status_code=303)


# Per-family staleness (the 2026-12-04 cadence retune): fresh = last
# successful sync within 2× the family's target cadence — one missed
# tick or an in-flight error retry never reads stale. Families not
# listed (the light families and structure rows) use the default 2×
# the tick.
_FAMILY_FRESH_AFTER = {
    KIND_ORDERS: timedelta(minutes=2 * ORDERS_CADENCE_MINUTES),
    KIND_HISTORY: timedelta(hours=48),
    KIND_LP_OFFERS: timedelta(days=14),
}

# Public world-state syncs: family display metadata for the status page.
_SYNC_FAMILIES = {
    KIND_COST_INDICES: {
        "label": "Cost indices",
        "source": "/industry/systems/ · every system × activity",
    },
    KIND_MARKET_PRICES: {
        "label": "Market prices",
        "source": "/markets/prices/ · global adjusted/average per type",
    },
    KIND_PUBLIC_CONTRACTS: {
        "label": "Public contracts",
        "source": "/contracts/public/{region_id}/ · per enabled hub, items once",
    },
    KIND_ORDERS: {
        "label": "Orders",
        "source": "/markets/{region_id}/orders/ · per enabled hub, snapshot-replace",
    },
    KIND_HISTORY: {
        "label": "History",
        "source": "/markets/{region_id}/history/ · per type, append-only daily",
    },
    KIND_LP_OFFERS: {
        "label": "LP store offers",
        "source": (
            "ESI loyalty stores · public route, store list from the SDE mirror"
        ),
    },
    # The fw-systems family (2026-12-10) is APPENDED, never inserted —
    # the sync-durations chart assigns hues by this dict's order, and
    # the original six keep their colors and validated adjacencies
    # (color follows the entity; charts.SERIES_HUES' seventh slot).
    KIND_FW_SYSTEMS: {
        "label": "FW systems",
        "source": "/fw/systems/ · the war's membership list, snapshot-replace",
    },
}

# The live families' row-count tables (the status page's count column).
_SYNC_TABLES = {
    KIND_COST_INDICES: CostIndex,
    KIND_MARKET_PRICES: MarketPrice,
    KIND_FW_SYSTEMS: FwSystem,
    KIND_PUBLIC_CONTRACTS: Contract,
    KIND_ORDERS: MarketOrder,
    KIND_HISTORY: MarketHistory,
    KIND_LP_OFFERS: LpOffer,
}

# The band's unlanded public families (M15): listed as pending rows so
# the central view shows the whole band, never just what exists today.
# Each kind moves to app/esi/world.py when its family lands. Owner
# direction 2026-11-30: observability is admin-level — the pending rows
# and the hub-expansion gate render here, not on the Markets page.
_PENDING_FAMILIES = ()

# Character and corporation kinds (the sync_runs dataset's other
# sections): label + source for the per-owner rows.
_KIND_META = {
    KIND_CHAR_ASSETS: ("Assets", "/characters/{id}/assets/"),
    KIND_CHAR_BLUEPRINTS: ("Blueprints", "/characters/{id}/blueprints/"),
    KIND_CHAR_SKILLS: ("Skills", "/characters/{id}/skills/"),
    KIND_CHAR_LOYALTY: ("Loyalty", "/characters/{id}/loyalty/points/"),
    KIND_CHAR_JOBS: ("Jobs", "/characters/{id}/industry/jobs/"),
    KIND_CORP_ASSETS: ("Assets", "/corporations/{id}/assets/"),
    KIND_CORP_BLUEPRINTS: ("Blueprints", "/corporations/{id}/blueprints/"),
    KIND_CORP_JOBS: ("Jobs", "/corporations/{id}/industry/jobs/"),
    KIND_STRUCTURE_MARKETS: ("Orders", "/markets/structures/{id}/"),
}

# Stored statuses → display chip (class, label). Storage stays verbatim
# (public kinds say "ok", character/corp kinds "synced"); only the chip
# normalizes.
_STATUS_CHIP = {
    "ok": ("ok", "ok"),
    "synced": ("ok", "ok"),
    "error": ("failed", "error"),
    "reauth": ("failed", "reauth"),
    "no-scope": ("warn", "no-scope"),
    "no-roles": ("warn", "no-roles"),
    "never": ("warn", "never"),
}

# Meter thresholds live in app.esi.telemetry now (meter_class) — shared
# with the page-filtered subset views so the classes can't drift.

_FRESH_STATUSES = ("ok", "synced")

# The durations chart's window (owner direction 2026-11-30): 3 days for
# now — a future control can make it user-tunable; the horizon stays
# inside the rate-observation retention either way.
_DURATIONS_WINDOW_DAYS = 3

# Worst-status-first for an owner panel's summary chip (an owner is as
# bad as its worst kind; unknown statuses rank with the gates).
_STATUS_SEVERITY = {"error": 0, "reauth": 1, "no-roles": 2, "no-scope": 3, "ok": 4}


def _chip(status: str) -> tuple[str, str]:
    return _STATUS_CHIP.get(status, ("warn", status))


def _window_label(window) -> str | None:
    if window is None:
        return None
    minutes = int(window.total_seconds() // 60)
    return f"{minutes}m" if minutes < 60 else f"{minutes // 60}h"


def _format_bytes(value: int | None) -> str:
    if value is None:
        return "—"
    if value < 1024 * 1024:
        return f"{value / 1024:.0f} KB"
    if value < 1024 * 1024 * 1024:
        return f"{value / 1024 / 1024:.1f} MB"
    return f"{value / 1024 / 1024 / 1024:.2f} GB"


async def _observability_data(db: DbDep, settings, *, include_stats: bool = True) -> dict:
    """The observability page's whole render context (DB-pure like
    every render): every sync kind's latest run (status, duration,
    staleness) across the public, character, and corporation sections,
    plus per-group ESI rate-limit headroom and the legacy error-limit
    budget. Shared by the page route and the periodic-redraw fragment
    (the panels route) so both render the same panels — except
    `include_stats` (#326): the SQLite health block is page-load
    data, so the 30-second poll skips the 53-table COUNT sweep and
    the page renders it once per visit."""
    world_fresh_after = timedelta(minutes=2 * settings.world_sync_interval_minutes)
    assets_fresh_after = timedelta(minutes=2 * settings.assets_sync_interval_minutes)
    now = utc_now()

    runs = await latest_sync_runs(db)
    run_by_key = {(run.kind, run.owner_type, run.owner_id): run for run in runs}

    # Public families: last outcome + live row counts (pre-slice rows
    # fall back to their data_syncs timestamp).
    rows = await public_sync_rows(db)
    by_kind = {row.kind: row for row in rows}
    families = []
    for kind, meta in _SYNC_FAMILIES.items():
        sync = by_kind.get(kind)
        run = run_by_key.get((kind, PUBLIC_OWNER_TYPE, PUBLIC_OWNER_ID))
        count = (
            await db.execute(select(func.count()).select_from(_SYNC_TABLES[kind]))
        ).scalar_one()
        status = sync.status if sync else "never"
        last_attempt = (run.started_at if run else None) or (
            sync.synced_at if sync else None
        )
        families.append(
            {
                "kind": kind,
                "label": meta["label"],
                "source": meta["source"],
                "status": status,
                "chip": _chip(status),
                "detail": sync.detail if sync else None,
                "count": count,
                "duration_ms": run.duration_ms if run else None,
                "last_attempt": last_attempt,
                "fresh": (
                    status in _FRESH_STATUSES
                    and last_attempt is not None
                    and last_attempt
                    >= now - _FAMILY_FRESH_AFTER.get(kind, world_fresh_after)
                ),
            }
        )
    # The unlanded families ride the same table as pending rows — their
    # cadences are design intent, not facts, so they render "—".
    for kind, label, source in _PENDING_FAMILIES:
        families.append(
            {
                "kind": kind,
                "label": label,
                "source": source,
                "status": "pending",
                "chip": ("warn", "pending"),
                "detail": None,
                "count": None,
                "duration_ms": None,
                "last_attempt": None,
                "fresh": False,
            }
        )

    # Character and corporation kinds: per-owner rows from the one
    # dataset, joined to character names for the labels.
    names = {
        character.character_id: character.name
        for character in (await db.execute(select(Character).order_by(Character.name)))
        .scalars()
        .all()
    }

    def _owner_row(run):
        status = run.status
        if run.owner_type == OWNER_CHARACTER:
            owner = names.get(run.owner_id, f"character {run.owner_id}")
        elif run.owner_type == OWNER_STRUCTURE:
            owner = structure_names.get(run.owner_id, f"structure {run.owner_id}")
        else:
            owner = f"corporation {run.owner_id}"
        label, source = _KIND_META.get(run.kind, (run.kind, ""))
        # Structure rows are world-band (hourly cadence), not roster
        # syncs — their freshness window is the world one.
        fresh_after = (
            world_fresh_after if run.owner_type == OWNER_STRUCTURE else assets_fresh_after
        )
        return {
            "kind": run.kind,
            "label": label,
            "source": source,
            "owner": owner,
            "status": status,
            "chip": _chip(status),
            "detail": run.detail,
            "duration_ms": run.duration_ms,
            "last_attempt": run.started_at,
            "fresh": (status in _FRESH_STATUSES and run.started_at >= now - fresh_after),
        }

    def _owner_groups(owner_type: str) -> list[dict]:
        """One expanding panel per owner (the roster's corp-row
        presentation): the summary carries the aggregate — kind count,
        worst-status chip, latest attempt — and the panel holds the
        per-kind rows."""
        by_owner: dict[int, list] = {}
        for run in runs:
            if run.owner_type == owner_type:
                by_owner.setdefault(run.owner_id, []).append(run)
        groups = []
        for owner_id, owner_runs in by_owner.items():
            rows = [
                _owner_row(run) for run in sorted(owner_runs, key=lambda run: run.kind)
            ]
            worst = min(rows, key=lambda row: _STATUS_SEVERITY.get(row["status"], 2))
            groups.append(
                {
                    "owner": rows[0]["owner"],
                    "owner_ref": f"{owner_type}-{owner_id}",
                    "count": len(rows),
                    "chip": worst["chip"],
                    "last_attempt": max(row["last_attempt"] for row in rows),
                    "rows": rows,
                }
            )
        return groups

    # The market hubs read ONCE per render (#326): the structure names
    # here and the sync band's hub rows below both consumed a
    # hub_rows() call — each re-running ensure_seed_hubs.
    hubs = await hub_rows(db)
    # Structure-market rows name their hub (the registry's copy).
    structure_names = {
        hub.location_id: hub.name
        for hub in hubs
        if hub.kind == KIND_STRUCTURE and hub.location_id
    }
    character_groups = _owner_groups(OWNER_CHARACTER)
    corp_groups = _owner_groups(OWNER_CORPORATION)
    structure_groups = _owner_groups(OWNER_STRUCTURE)

    # Rate-limit headroom: the server's Remaining against the parsed max
    # (the gate number), plus the app's own trailing-window sum as a
    # cross-check. The legacy error budget gets the same meter treatment
    # (its remainder is the budget the universe-resolution 403/404s burn).
    # Each meter cell carries a sparkline of its budget over time (the
    # retained observation history — the trend beside the position).
    group_history = await rate_group_history(db)
    headroom = []
    for group in await rate_group_headroom(db):
        headroom.append(
            {
                "group": group.group,
                "limit_raw": group.limit_raw,
                "max_tokens": group.max_tokens,
                "remaining": group.remaining,
                "pct_used": group.pct_used,
                "window_label": _window_label(group.window),
                "window_used": group.window_used,
                "meter_class": meter_class(group.pct_used),
                "observed_at": group.observed_at,
                "spark": Markup(sparkline(group_history.get(group.group, []), unit="%")),
            }
        )
    error_limit = await latest_error_limit(db)
    error_limit_pct = error_limit_pct_used(error_limit)
    error_spark = Markup(sparkline(await error_limit_history(db), unit="%"))

    # Sync durations over time (the public families): one line per kind,
    # hues assigned in the fixed family order (color follows the entity),
    # with a JSON twin feeding the crosshair tooltip and a table-view
    # twin for the values. The window is _DURATIONS_WINDOW_DAYS — not
    # all-time (owner direction 2026-11-30).
    public_kinds = list(_SYNC_FAMILIES)
    durations = await sync_duration_history(
        db,
        owner_type=PUBLIC_OWNER_TYPE,
        kinds=public_kinds,
        since=now - timedelta(days=_DURATIONS_WINDOW_DAYS),
    )
    duration_series = [
        {
            "name": _SYNC_FAMILIES[kind]["label"],
            "hue": SERIES_HUES[slot],
            "points": durations[kind],
        }
        for slot, kind in enumerate(public_kinds)
        if durations.get(kind)
    ]
    duration_chart = Markup(
        line_chart(
            duration_series,
            y_unit=" s",
            value_format="{:.2f}",
            x_label="run time",
            y_label="duration (s)",
        )
    )
    duration_chart_json = json.dumps(
        chart_data(duration_series, y_unit=" s", value_format="{:.2f}")
    )
    duration_rows = sorted(
        (
            {"label": _SYNC_FAMILIES[kind]["label"], "at": at, "seconds": secs}
            for kind, points in durations.items()
            for at, secs in points
        ),
        key=lambda row: row["at"],
        reverse=True,
    )[:24]

    # SQLite health: storage usage and row counts, read at render time —
    # page loads only (#326): the 53-table COUNT sweep is health data,
    # not per-poll data; the panels fragment skips it.
    database = None
    if include_stats:
        stats = await sqlite_stats(db, settings.database_url)
        database = {
            "storage": _format_bytes(stats["file_bytes"]),
            "used": _format_bytes(stats["used_bytes"]),
            "reclaimable": _format_bytes(stats["free_bytes"]),
            "wal": _format_bytes(stats["wal_bytes"]),
            "journal_mode": stats["journal_mode"],
            "total_rows": stats["total_rows"],
            "tables": stats["tables"],
        }

    return {
        "families": families,
        "character_groups": character_groups,
        "corp_groups": corp_groups,
        "structure_groups": structure_groups,
        "headroom": headroom,
            # The sync band's input set, sync-side view: every market
            # hub with its enabled/scope state, plus the contracts
            # family's per-hub rows (one pass covers every enabled hub,
            # so the last run is shared; structure hubs carry none —
            # contracts arrive via the region scan).
            "market_hubs": hubs,
            "hub_contract_counts": dict(
                (
                    await db.execute(
                        select(Contract.region_id, func.count()).group_by(
                            Contract.region_id
                        )
                    )
                ).all()
            ),
            "hub_contracts_last": next(
                (
                    row["last_attempt"]
                    for row in families
                    if row["kind"] == KIND_PUBLIC_CONTRACTS
                ),
                None,
            ),
            # The orders/history per-hub counts (the market-data column;
            # history counts TYPES covered, one row per type per day).
            "hub_order_counts": dict(
                (
                    await db.execute(
                        select(MarketOrder.region_id, func.count()).group_by(
                            MarketOrder.region_id
                        )
                    )
                ).all()
            ),
            "hub_history_types": dict(
                (
                    await db.execute(
                        select(
                            MarketHistory.region_id,
                            func.count(func.distinct(MarketHistory.type_id)),
                        ).group_by(MarketHistory.region_id)
                    )
                ).all()
            ),
            # The scoped structure-markets rows (region NULL, keyed on
            # the structure's location), with each hub's last attempt.
            "hub_structure_counts": dict(
                (
                    await db.execute(
                        select(MarketOrder.location_id, func.count())
                        .where(MarketOrder.region_id.is_(None))
                        .group_by(MarketOrder.location_id)
                    )
                ).all()
            ),
            "hub_structure_last": dict(
                (
                    await db.execute(
                        select(DataSync.owner_id, DataSync.synced_at).where(
                            DataSync.kind == KIND_STRUCTURE_MARKETS,
                            DataSync.owner_type == OWNER_STRUCTURE,
                        )
                    )
                ).all()
            ),
            "hub_market_data_last": next(
                (
                    row["last_attempt"]
                    for row in families
                    if row["kind"] in (KIND_ORDERS, KIND_HISTORY)
                ),
                None,
            ),
            "market_scope_held": await structure_scope_held(db),
            "markets_scope": MARKETS_SCOPE,
            "error_limit": error_limit,
            "error_limit_pct": error_limit_pct,
            "error_limit_budget": ERROR_LIMIT_BUDGET,
            "error_meter_class": meter_class(error_limit_pct),
            "error_spark": error_spark,
            "duration_chart": duration_chart,
            "duration_chart_json": duration_chart_json,
            "duration_series": duration_series,
            "duration_rows": duration_rows,
            "durations_window_days": _DURATIONS_WINDOW_DAYS,
            "database": database,
            "interval_minutes": settings.world_sync_interval_minutes,
            "assets_interval_minutes": settings.assets_sync_interval_minutes,
        }


@router.get("/admin/sync")
async def admin_sync_page(request: Request, db: DbDep):
    """Observability: the central page over the one stored telemetry
    dataset. The panels below the header live in their own partial and
    redraw in place on a timer (observability.js fetching the fragment
    route below) — no full page refresh, no scroll jump, the admin's
    open/closed owner panels remembered across redraws through the
    localStorage convention."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    context = await _observability_data(db, request.app.state.settings)
    return templates.TemplateResponse(
        request,
        "admin_observability.html",
        {
            "authenticated": True,
            "active": "admin-observability",
            **context,
        },
    )


@router.get("/admin/sync/panels")
async def admin_sync_panels(request: Request, db: DbDep):
    """The observability panels as a bare fragment — the periodic
    redraw's fetch target (same data builder as the page, the same
    fetch-target contract as the asset fragments: 401 HTML on auth
    failure, never a redirect the fetch would follow). The SQLite
    health block is page-load data (#326): the 30-second poll skips
    its 53-table COUNT sweep — the card lives in the page wrapper
    outside the swapped region."""
    if not is_authenticated(request):
        return HTMLResponse(
            "<p class='warn'>Not authorized — reload the page to sign in.</p>",
            status_code=401,
        )
    context = await _observability_data(
        db, request.app.state.settings, include_stats=False
    )
    return templates.TemplateResponse(request, "_obs_panels.html", context)


@router.post("/admin/sync/run")
async def admin_sync_run(request: Request):
    """Sync now: one public-sync pass in the background (every family,
    same engine as the loop, cadence checks bypassed — ETags make an
    early revalidation cheap)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    app = request.app

    async def run() -> None:
        await world_sync_tick(
            app.state.session_factory,
            app.state.http,
            app.state.settings,
            force=True,
        )

    app.state.world_sync_task = asyncio.create_task(run())
    return RedirectResponse("/admin/sync", status_code=303)


# --- Webhooks (M16 slice 5b) ----------------------------------------------------

# The notification kinds an endpoint can subscribe to (empty selection
# = all). Mirrors the writers' vocabulary: lifecycle_pass's wave_ready,
# complete, and sold_out (#387's sell-down boundary),
# invention_loop_pass's invention_rearm and invention_decision.
WEBHOOK_EVENT_KINDS = (
    "wave_ready",
    "complete",
    "sold_out",
    "invention_rearm",
    "invention_decision",
)


@router.get("/admin/webhooks")
async def admin_webhooks_page(request: Request, db: DbDep):
    """The outbound webhooks' config surface: the endpoints (URL,
    secret set, event filter, enable toggle), the add form (https
    enforced — a plain-URL webhook would ship notification payloads
    in the clear), and the delivery log below."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=302)

    endpoints = (
        (await db.execute(select(WebhookEndpoint).order_by(WebhookEndpoint.id)))
        .scalars()
        .all()
    )
    deliveries = (
        (
            await db.execute(
                select(WebhookDelivery, WebhookEndpoint.url)
                .join(WebhookEndpoint, WebhookEndpoint.id == WebhookDelivery.endpoint_id)
                .order_by(WebhookDelivery.id.desc())
                .limit(50)
            )
        )
        .unique()
        .all()
    )
    test_result = None
    if request.query_params.get("test_ok") is not None:
        test_result = {
            "ok": request.query_params.get("test_ok") == "1",
            "url": request.query_params.get("test_url") or "",
            "status": request.query_params.get("test_status") or None,
            "error": request.query_params.get("test_error") or None,
        }
    return templates.TemplateResponse(
        request,
        "admin_webhooks.html",
        {
            "authenticated": True,
            "active": "admin-webhooks",
            "endpoints": endpoints,
            "deliveries": deliveries,
            "event_kinds": WEBHOOK_EVENT_KINDS,
            "invalid_url": request.query_params.get("invalid_url") == "1",
            "test_result": test_result,
        },
    )


@router.post("/admin/webhooks")
async def admin_webhooks_add(request: Request, db: DbDep):
    """Add an endpoint. https only — a webhook ships notification
    payloads (plan names, delivery facts) and a plain-URL destination
    would send them in the clear; anything else redirects with the
    flag, nothing written."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)

    form = await request.form()
    url = str(form.get("url") or "").strip()
    if not url.startswith("https://"):
        return RedirectResponse("/admin/webhooks?invalid_url=1", status_code=303)
    secret = str(form.get("secret") or "").strip() or None
    kinds = " ".join(
        kind
        for kind in WEBHOOK_EVENT_KINDS
        if form.get(f"kind-{kind}") == "1"
    )
    db.add(
        WebhookEndpoint(
            url=url,
            secret=secret,
            event_kinds=kinds,
            enabled=True,
        )
    )
    await db.commit()
    return RedirectResponse("/admin/webhooks", status_code=303)


@router.post("/admin/webhooks/{endpoint_id}/toggle")
async def admin_webhooks_toggle(request: Request, db: DbDep, endpoint_id: int):
    """Enable/disable an endpoint — a disabled endpoint sweeps
    nothing (its delivered history stays)."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)

    endpoint = await db.get(WebhookEndpoint, endpoint_id)
    if endpoint is not None:
        endpoint.enabled = not endpoint.enabled
        await db.commit()
    return RedirectResponse("/admin/webhooks", status_code=303)


@router.post("/admin/webhooks/{endpoint_id}/edit")
async def admin_webhooks_edit(request: Request, db: DbDep, endpoint_id: int):
    """Edit an endpoint: the URL (https enforced as at add — anything
    else redirects with the flag and writes nothing), the event
    filter, and the secret. The dialog never round-trips the stored
    secret: a blank field keeps it, the explicit clear checkbox
    removes it."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)

    endpoint = await db.get(WebhookEndpoint, endpoint_id)
    if endpoint is None:
        return RedirectResponse("/admin/webhooks", status_code=303)
    form = await request.form()
    url = str(form.get("url") or "").strip()
    if not url.startswith("https://"):
        return RedirectResponse("/admin/webhooks?invalid_url=1", status_code=303)
    endpoint.url = url
    if form.get("remove_secret") == "1":
        endpoint.secret = None
    else:
        secret = str(form.get("secret") or "").strip()
        if secret:
            endpoint.secret = secret
    endpoint.event_kinds = " ".join(
        kind for kind in WEBHOOK_EVENT_KINDS if form.get(f"kind-{kind}") == "1"
    )
    await db.commit()
    return RedirectResponse("/admin/webhooks", status_code=303)


@router.post("/admin/webhooks/{endpoint_id}/test")
async def admin_webhooks_test(request: Request, db: DbDep, endpoint_id: int):
    """Send one test delivery on demand: the exact wire shape a sweep
    sends — the JSON body, the X-Signature header when a secret is
    set — carrying a `test` event. Nothing touches the delivery log;
    the result rides the redirect back to the page's banner, so a dead
    endpoint (a 400 naming what the receiver wants, a typo'd secret,
    a missing key parameter) reads at a glance instead of nineteen
    silent retries."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)

    endpoint = await db.get(WebhookEndpoint, endpoint_id)
    if endpoint is None:
        return RedirectResponse("/admin/webhooks", status_code=303)
    payload = {
        "event": "test",
        "plan_id": None,
        "plan_name": None,
        "wave_index": None,
        "payload": {
            "note": (
                "soliton webhook test — your receiver accepted the "
                "exact wire shape of a real delivery"
            )
        },
    }
    body = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if endpoint.secret:
        headers["X-Signature"] = sign_body(endpoint.secret, body)
    ok, status, error = False, None, None
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(
                endpoint.url, content=body, headers=headers
            )
        ok = response.status_code < 400
        status = response.status_code
        error = None if ok else (response.text or "")[:300]
    except httpx.HTTPError as exc:
        error = str(exc)[:300]
    params = urlencode(
        {
            "test_url": endpoint.url,
            "test_status": "" if status is None else str(status),
            "test_ok": "1" if ok else "0",
            "test_error": error or "",
        }
    )
    return RedirectResponse(f"/admin/webhooks?{params}", status_code=303)


@router.post("/admin/webhooks/{endpoint_id}/delete")
async def admin_webhooks_delete(request: Request, db: DbDep, endpoint_id: int):
    """Delete an endpoint and its delivery log (CASCADE). Confirm
    dialog on the page — the log goes with it."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)

    endpoint = await db.get(WebhookEndpoint, endpoint_id)
    if endpoint is not None:
        await db.delete(endpoint)
        await db.commit()
    return RedirectResponse("/admin/webhooks", status_code=303)
