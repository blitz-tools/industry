"""Capability section (M12's ranked surface): what this pool is
positioned to build.

The design/capability mockup is the spec: the pool picker (the main's
corporation by default, the full roster, or an explicit character
selection — the pool-relative footnote's scenario), the ranked
end-products table with the FIXED buildability grouping (producible /
partial / blocked) and the composed sort selector (Fewest gaps active;
Est. margin staged-disabled until the margin slice — it needs this
page's cost-basis control and batch-scale pricing, settled as its own
slice). The market picker lands with the margin work: nothing else on
this page consumes a market.

Page renders read the DB snapshot (the catalog-scale match cached per
pool, refreshed on demand); a first visit computes it synchronously
(~2s live). No ESI anywhere — the match joins synced skills,
blueprints, loyalty, and the registry against the SDE mirror.
"""

import json

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from ..bpo_ladder import bpo_ladder_for_target, default_target_count
from ..capability import (
    BLOCKED,
    PARTIAL,
    PRODUCIBLE,
    contract_listings,
    contracts_synced,
    ensure_capability_snapshot,
    lp_portfolio,
    match_target,
    paged_matches,
    refresh_capability_snapshot,
    type_sell_summary,
)
from ..deps import DbDep, is_authenticated
from ..models import Character, UniverseCorporation
from ..plans import lp_acquisition
from ..templates import format_isk_compact, templates

router = APIRouter()

POOL_CORP = "corp"
POOL_ROSTER = "roster"
POOL_CUSTOM = "custom"

# The fixed grouping's captions (the mockup's wording, static
# scaffolding — the counts ride the group row as a field).
GROUP_CAPTIONS = {
    PRODUCIBLE: "Producible — every chain layer buildable in pool",
    PARTIAL: "Partial — buildable with gaps surfaced",
    BLOCKED: "Blocked — a chain layer has no in-pool path",
}

# The stage-state badge class per buildability (the plans surfaces'
# vocabulary: ready / deliver / missing).
GROUP_BADGES = {PRODUCIBLE: "ready", PARTIAL: "deliver", BLOCKED: "missing"}


def _login() -> RedirectResponse:
    return RedirectResponse("/", status_code=302)


async def _participants(
    db: DbDep, pool: str, chars: str | None
) -> list[int] | None:
    """The pool param's participant resolution: None (the corp
    default) unless the mode says otherwise. Custom selections keep
    only tracked ids — an unknown id in the URL is dropped, never an
    error."""
    if pool == POOL_ROSTER:
        return [
            row[0]
            for row in (
                await db.execute(
                    select(Character.character_id).order_by(Character.name)
                )
            ).all()
        ]
    if pool == POOL_CUSTOM and chars:
        tracked = set(
            (
                await db.execute(select(Character.character_id))
            ).scalars()
        )
        selected = []
        for part in chars.split(","):
            try:
                character_id = int(part)
            except ValueError:
                continue
            if character_id in tracked and character_id not in selected:
                selected.append(character_id)
        return selected
    return None


def _pool_qs(pool: str, participants: list[int] | None) -> str:
    """The pool's query string, carried by paging links, the report
    links, and the refresh redirect — built from the RESOLVED
    participant ids (validated against the tracked roster), never the
    raw `chars` param: every URL the surface emits or redirects to
    carries server-derived values only (the PR #19 taint-break rule;
    code-scanning alert #6)."""
    if pool == POOL_CUSTOM:
        chars = ",".join(str(i) for i in sorted(participants or []))
        return f"pool={POOL_CUSTOM}&chars={chars}"
    if pool == POOL_ROSTER:
        return f"pool={POOL_ROSTER}"
    return ""


def _pager_window(page: int, pages: int, span: int = 2) -> list:
    """The numbered pager's page set: the current page with `span`
    neighbours, anchored by first and last, "…" markers for the gaps.
    The jump-between-pages control (owner direction 2026-12-03)."""
    if pages <= 9:
        return list(range(1, pages + 1))
    numbers = {1, pages, page}
    for offset in range(1, span + 1):
        numbers.add(min(pages, page + offset))
        numbers.add(max(1, page - offset))
    window: list = []
    previous = 0
    for number in sorted(numbers):
        if number - previous > 1:
            window.append("…")
        window.append(number)
        previous = number
    return window


@router.get("/capability")
async def capability_page(
    request: Request,
    db: DbDep,
    pool: str = POOL_CORP,
    chars: str | None = None,
    group: str | None = None,
    page: int = 1,
):
    """The ranked end-products page. The snapshot read is the pool's
    own (keyed by composition); a first visit computes it. `group`
    narrows the table to one buildability group (the footer's count
    links — the grouping itself stays fixed; None is the full table)."""
    if not is_authenticated(request):
        return _login()
    if pool not in (POOL_CORP, POOL_ROSTER, POOL_CUSTOM):
        pool = POOL_CORP
    if group not in (None, PRODUCIBLE, PARTIAL, BLOCKED):
        group = None
    participants = await _participants(db, pool, chars)

    snapshot = await ensure_capability_snapshot(
        db, participants=participants
    )
    roster = (
        (
            await db.execute(
                select(Character).order_by(
                    Character.is_main.desc(), Character.name
                )
            )
        )
        .scalars()
        .all()
    )
    selected = set(participants or [])

    # The pool picker's custom chip row: each character toggles in and
    # out of the selection (links, so the no-script path works).
    selected_ids = sorted(selected)
    chips = []
    for character in roster:
        if character.character_id in selected:
            toggled = [
                cid for cid in selected_ids if cid != character.character_id
            ]
        else:
            toggled = selected_ids + [character.character_id]
        chips.append(
            {
                "name": character.name,
                "included": character.character_id in selected,
                "chars": ",".join(str(cid) for cid in sorted(toggled)),
            }
        )

    corp_name = None
    main = next((c for c in roster if c.is_main), None)
    if main is not None and main.corporation_id is not None:
        corp_name = (
            await db.execute(
                select(UniverseCorporation.name).where(
                    UniverseCorporation.corporation_id == main.corporation_id
                )
            )
        ).scalar_one_or_none()

    counts = (
        json.loads(snapshot.class_counts_json) if snapshot is not None else {}
    )
    rows = []
    used_page = pages = 1
    if snapshot is not None:
        match_rows, used_page, pages = await paged_matches(
            db,
            snapshot,
            page=page,
            page_size=request.app.state.settings.capability_page_size,
            buildability=group,
        )
        for row in match_rows:
            gaps = []
            if row.skill_gaps:
                gaps.append(("skills", row.skill_gaps))
            if row.blueprint_gaps:
                gaps.append(("blueprints", row.blueprint_gaps))
            if row.lp_gaps:
                gaps.append(("lp", row.lp_gaps))
            if row.facility_gaps:
                gaps.append(("facility", row.facility_gaps))
            rows.append(
                {
                    "type_id": row.target_type_id,
                    "name": row.target_name,
                    "buildability": row.buildability,
                    "gaps": gaps,
                    "plan_url": (
                        f"/planner?target={row.target_type_id}"
                        if row.buildability == PRODUCIBLE
                        else None
                    ),
                    # The report links from EVERY row (2026-12-03
                    # direction): the BPO ladder is an efficiency
                    # surface for producible targets too — hiding it
                    # behind a direct URL wastes the gain.
                    "report_url": f"/capability/report/{row.target_type_id}",
                    "via_invention": row.via_invention,
                }
            )

    pool_qs = _pool_qs(pool, participants)
    group_qs = f"&group={group}" if group else ""
    view_qs = f"{pool_qs}{group_qs}".lstrip("&")
    # The pager's windowed page numbers: the current page with two
    # neighbours either side, anchored by first and last with ellipses.
    page_numbers = _pager_window(used_page, pages)
    lp_rows = await lp_portfolio(db, snapshot, participants=participants)
    return templates.TemplateResponse(
        request,
        "capability.html",
        {
            "authenticated": True,
            "active": "capability",
            "snapshot": snapshot,
            "rows": rows,
            "page": used_page,
            "pages": pages,
            "page_numbers": page_numbers,
            "group": group,
            "view_qs": view_qs,
            "counts": counts,
            "group_captions": GROUP_CAPTIONS,
            "group_badges": GROUP_BADGES,
            "pool_mode": pool,
            "pool_qs": pool_qs,
            "lp_rows": lp_rows,
            "chars_param": (
                ",".join(str(i) for i in sorted(participants or []))
                if pool == POOL_CUSTOM
                else ""
            ),
            "chips": chips,
            "corp_name": corp_name,
        },
    )


@router.post("/capability/refresh")
async def capability_refresh(
    request: Request,
    db: DbDep,
    pool: str = POOL_CORP,
    chars: str | None = None,
):
    """Re-run the pool's catalog-scale match — the snapshot's on-demand
    refresh (a roster change, a blueprint acquisition, a registry
    edit). The pool params ride the form's action query; the redirect
    restores them."""
    if not is_authenticated(request):
        return _login()
    if pool not in (POOL_CORP, POOL_ROSTER, POOL_CUSTOM):
        pool = POOL_CORP
    participants = await _participants(db, pool, chars)
    await refresh_capability_snapshot(db, participants=participants)
    target = "/capability"
    qs = _pool_qs(pool, participants)
    return RedirectResponse(
        f"{target}?{qs}" if qs else target, status_code=303
    )


FACILITY_REASONS = {
    "reactions": "no registered refinery — reactions are structure-only",
    "supercapital": "no registered supercapital assembly facility",
}


@router.get("/capability/report/{target_type_id}")
async def capability_report(
    request: Request,
    db: DbDep,
    target_type_id: int,
    pool: str = POOL_CORP,
    chars: str | None = None,
    acquire: int | None = None,
    count: int | None = None,
):
    """The per-target gap report: the fork substrate both M13 (train)
    and M14 (farm out) respond to. The match re-runs LIVE (always
    current — an acquisition since the last snapshot refresh shows
    closed) and renders the full skill surface (held states beside
    gaps). The acquisition-detail panel opens per row via ?acquire=
    (URL state, one at a time — the no-JS path) and reads the synced
    tables: exact-contents contract listings, the type's sell orders
    (the NPC-seeded formulas' market path), and the LP store's offer
    variants against the pooled balance. One action: Open in planner —
    acquisition decisions are plan-time. The BPO obtainment ladder
    rides `?count=` (default: the target's last plan quantity, else 10)
    — days-saved is the one count-dependent field, so the count is the
    card's chosen input."""
    if not is_authenticated(request):
        return _login()
    if pool not in (POOL_CORP, POOL_ROSTER, POOL_CUSTOM):
        pool = POOL_CORP
    participants = await _participants(db, pool, chars)
    match = await match_target(db, target_type_id, participants=participants)
    if match is None:
        return RedirectResponse("/capability", status_code=302)
    default_count, from_plan = await default_target_count(
        db, target_type_id
    )
    ladder = await bpo_ladder_for_target(
        db,
        target_type_id,
        count=count if count is not None else default_count,
        participants=participants,
    )

    synced = await contracts_synced(db)

    async def _acquire_rows(gaps, *, group_label):
        """One acquisition group's view rows: the summary line plus the
        panel payload when ?acquire= names this row."""
        view = []
        for gap in gaps:
            listings = (
                await contract_listings(db, gap.blueprint_type_id)
                if synced
                else []
            )
            sell = await type_sell_summary(db, gap.blueprint_type_id)
            open_panel = acquire == gap.blueprint_type_id
            # LP offers surface in a blueprint gap's panel too (the
            # zero-LP item trades' visibility — the type is not
            # currency-gated, but the store is an acquisition path).
            lp_view = (
                await lp_acquisition(
                    db, gap.blueprint_type_id, participants or [], 1
                )
                if open_panel
                else None
            )
            if not synced:
                summary = "contract market not scanned"
            elif listings:
                lowest = listings[0].price
                summary = (
                    f"{len(listings)} listing"
                    f"{'s' if len(listings) != 1 else ''}"
                    f" · from {format_isk_compact(lowest)}"
                )
            else:
                summary = "no exact-contents contracts"
            if sell.order_count:
                plural = "s" if sell.order_count != 1 else ""
                summary += (
                    f" · {sell.order_count} sell order{plural}"
                    f" from {format_isk_compact(sell.lowest_price)}"
                )
            view.append(
                {
                    "blueprint_type_id": gap.blueprint_type_id,
                    "name": gap.name,
                    "node_names": gap.node_names,
                    "summary": summary,
                    "group_label": group_label,
                    "open": open_panel,
                    "listings": listings if open_panel else [],
                    "sell": sell if open_panel else None,
                    "lp": lp_view,
                }
            )
        return view

    blueprint_rows = await _acquire_rows(
        [gap for gap in match.blueprint_gaps if gap.activity_id == 1],
        group_label="blueprint",
    )
    formula_rows = await _acquire_rows(
        [gap for gap in match.blueprint_gaps if gap.activity_id == 11],
        group_label="formula",
    )

    lp_rows = []
    for gap in match.lp_gaps:
        open_panel = acquire == gap.blueprint_type_id
        lp_view = (
            await lp_acquisition(
                db, gap.blueprint_type_id, participants or [], 1
            )
            if open_panel
            else None
        )
        lp_rows.append(
            {
                "blueprint_type_id": gap.blueprint_type_id,
                "name": gap.name,
                "node_names": gap.node_names,
                "detail": (
                    f"{gap.lp_cost:,} LP at {gap.corporation_name}"
                    f" · balance {gap.balance:,}"
                ),
                "open": open_panel,
                "lp": lp_view,
            }
        )

    facility_rows = [
        {
            "name": gap.name,
            "node_names": gap.node_names,
            "detail": FACILITY_REASONS.get(
                gap.requirement, gap.requirement
            ),
        }
        for gap in match.facility_gaps
    ]

    skill_rows = [
        {
            "name": state.name,
            "required_level": state.required_level,
            "held": (
                f"held: {state.best_holder_name}"
                f" (level {state.best_holder_level})"
                if state.best_holder_name
                else "no holder"
            ),
            "is_gap": state.is_gap,
        }
        for state in match.skill_states
    ]

    pool_qs = _pool_qs(pool, participants)
    # The acquire links' param set: the pool state plus an explicit
    # count, so opening a panel doesn't reset the ladder to the default
    # count.
    report_parts = [pool_qs] if pool_qs else []
    if count is not None:
        report_parts.append(f"count={count}")
    report_qs = "&".join(report_parts)
    return templates.TemplateResponse(
        request,
        "capability_report.html",
        {
            "authenticated": True,
            "active": "capability",
            "match": match,
            "pool_mode": pool,
            "pool_qs": pool_qs,
            "report_qs": report_qs,
            "chars_param": (
                ",".join(str(i) for i in sorted(participants or []))
                if pool == POOL_CUSTOM
                else ""
            ),
            "blueprint_rows": blueprint_rows,
            "formula_rows": formula_rows,
            "lp_rows": lp_rows,
            "facility_rows": facility_rows,
            "skill_rows": skill_rows,
            "contracts_synced": synced,
            "ladder": ladder,
            "count": ladder.units if ladder is not None else default_count,
            "count_is_default": count is None,
            "count_from_plan": from_plan,
        },
    )
