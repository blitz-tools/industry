"""Capability section (M12's ranked surface): what this pool is
positioned to build.

The design/capability mockup is the spec: the pool picker (the main's
corporation by default, the full roster, or an explicit character
selection — the pool-relative footnote's scenario), the ranked
end-products table with the FIXED buildability grouping (producible /
partial / blocked) and the composed sort selector — Fewest gaps or
Est. margin (the margin slice: the percent return on one run of each
target's blueprint, at the page's chosen market and cost basis — the
same number the planner's Market panel shows at that count). The
market picker and the cost-basis control land with the margins: the
margins are the only thing on this page consuming a market.

Page renders read the DB snapshot (the catalog-scale match + margin
pass cached per pool AND pricing identity — market and basis are view
state that selects the key; a first visit at a new key computes it
synchronously, ~2s live). No ESI anywhere — the match joins synced
skills, blueprints, loyalty, and the registry against the SDE mirror;
the margins read the synced order book.
"""

import json
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from ..bpo_ladder import bpo_ladder_for_target, default_target_count
from ..capability import (
    BLOCKED,
    CAPABILITY_SORT_KEYS,
    PARTIAL,
    PRODUCIBLE,
    SORT_GAPS,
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
from ..industry import header_sort_links, parse_sort_params, skill_ranks
from ..markets import (
    buy_market_state,
    cost_basis_label,
    cost_basis_pairs,
    hub_label,
    market_state,
    parse_cost_basis,
)
from ..models import Character, UniverseCorporation
from ..paging import pager_window
from ..plans import lp_acquisition
from ..templates import format_isk_compact, templates
from ..training import training_seconds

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
    """The pool's query string, carried by the report links — built
    from the RESOLVED participant ids (validated against the tracked
    roster), never the raw `chars` param: every URL the surface emits
    or redirects to carries server-derived values only (the PR #19
    taint-break rule; code-scanning alert #6)."""
    if pool == POOL_CUSTOM:
        chars = ",".join(str(i) for i in sorted(participants or []))
        return f"pool={POOL_CUSTOM}&chars={chars}"
    if pool == POOL_ROSTER:
        return f"pool={POOL_ROSTER}"
    return ""


def _view_pairs(
    *,
    pool: str | None,
    participants: list[int] | None,
    group: str | None,
    market_chosen,
    market_default,
    basis,
    sort: str | None,
    sort_desc: bool = False,
    buy_market_chosen=None,
) -> list[tuple[str, str]]:
    """The page's view state as param pairs — pool (None: no pool
    params, the character chips' shared base), group filter, market
    override (only when it differs from the default — the state_pairs
    absence-means-default rule), the buy-side override (issue #189 —
    only when it differs from the SELL choice; absent means follow
    sell), cost basis (only when non-ask), and the sort (only when it
    differs from the default — fewest gaps ascending)."""
    pairs: list[tuple[str, str]] = []
    if pool == POOL_ROSTER:
        pairs.append(("pool", POOL_ROSTER))
    elif pool == POOL_CUSTOM:
        pairs.append(("pool", POOL_CUSTOM))
        pairs.append(
            ("chars", ",".join(str(i) for i in sorted(participants or [])))
        )
    if group:
        pairs.append(("group", group))
    if market_chosen is not None and (
        market_default is None or market_chosen.id != market_default.id
    ):
        pairs.append(("mkt", str(market_chosen.id)))
    if (
        buy_market_chosen is not None
        and market_chosen is not None
        and buy_market_chosen.id != market_chosen.id
    ):
        pairs.append(("bmkt", str(buy_market_chosen.id)))
    pairs.extend(cost_basis_pairs(basis))
    if sort is not None and (sort != SORT_GAPS or sort_desc):
        pairs.append(("sort", sort))
        if sort_desc:
            pairs.append(("dir", "desc"))
    return pairs


def _view_qs(
    pool: str,
    participants: list[int] | None,
    group: str | None,
    market_chosen,
    market_default,
    basis,
    sort: str | None,
    sort_desc: bool = False,
    buy_market_chosen=None,
) -> str:
    """The full view state as a query string — carried by the paging
    links, the group counts, the sort headers, and the refresh
    redirect, so every same-page control preserves what the viewer
    chose."""
    return urlencode(
        _view_pairs(
            pool=pool, participants=participants, group=group,
            market_chosen=market_chosen, market_default=market_default,
            basis=basis, sort=sort, sort_desc=sort_desc,
            buy_market_chosen=buy_market_chosen,
        )
    )


def _pager_window(page: int, pages: int, span: int = 2) -> list:
    """The shared windowed pager (app/paging.py — moved out at the
    2026-12-06 generalization so every paginated table renders the
    same chip set); kept as the thin alias the capability views call."""
    return pager_window(page, pages, span)


@router.get("/capability")
async def capability_page(
    request: Request,
    db: DbDep,
    pool: str = POOL_CORP,
    chars: str | None = None,
    group: str | None = None,
    page: int = 1,
):
    """The ranked end-products page. The snapshot read is keyed by the
    pool AND the viewed market + cost basis (the margin slice's
    compute-site decision); a first visit at a new key computes it.
    `group` narrows the table to one buildability group (the footer's
    count links — the grouping itself stays fixed; None is the full
    table). The table sorts per column header (owner direction
    2026-12-17, the jobs/journal pattern): product, gaps, and est.
    margin, each flippable — fewest gaps ascending is the default.
    Buildability never sorts (the fixed axis). The market and basis
    arrive as `mkt` / `basis` / `pct` query params — market_state's
    and parse_cost_basis's absence-means-default semantics."""
    if not is_authenticated(request):
        return _login()
    if pool not in (POOL_CORP, POOL_ROSTER, POOL_CUSTOM):
        pool = POOL_CORP
    if group not in (None, PRODUCIBLE, PARTIAL, BLOCKED):
        group = None
    sort, sort_desc = parse_sort_params(
        request.query_params, CAPABILITY_SORT_KEYS
    )
    sort = sort or SORT_GAPS
    participants = await _participants(db, pool, chars)
    market_hubs, market_chosen, market_default = await market_state(
        db, request.query_params, auto_default=False
    )
    buy_market_chosen = await buy_market_state(
        db, request.query_params, market_chosen, auto_default=False
    )
    cost_basis = parse_cost_basis(request.query_params)

    snapshot = await ensure_capability_snapshot(
        db,
        participants=participants,
        hub=market_chosen,
        basis=cost_basis,
        buy_hub=buy_market_chosen,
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
    # out of the selection (links, so the no-script path works). The
    # chips carry the market/basis/sort view — a pool change must not
    # silently re-price the table back to the default market.
    chip_base = urlencode(
        _view_pairs(
            pool=None, participants=None, group=None,
            market_chosen=market_chosen, market_default=market_default,
            basis=cost_basis, sort=sort, sort_desc=sort_desc,
            buy_market_chosen=buy_market_chosen,
        )
    )
    selected_ids = sorted(selected)
    chips = []
    for character in roster:
        if character.character_id in selected:
            toggled = [
                cid for cid in selected_ids if cid != character.character_id
            ]
        else:
            toggled = selected_ids + [character.character_id]
        chip_chars = ",".join(str(cid) for cid in sorted(toggled))
        chip_qs = (
            f"chars={chip_chars}&{chip_base}"
            if chip_base
            else f"chars={chip_chars}"
        )
        chips.append(
            {
                "name": character.name,
                "included": character.character_id in selected,
                "chars": chars,
                "href": f"/capability?pool=custom&{chip_qs}",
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
            sort=sort,
            sort_desc=sort_desc,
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
                    "margin": row.margin_percent,
                    "margin_unpriced": row.margin_unpriced,
                    "margin_output": row.margin_output,
                    "margin_stub": row.margin_stub,
                }
            )

    pool_qs = _pool_qs(pool, participants)
    view_qs = _view_qs(
        pool, participants, group, market_chosen, market_default,
        cost_basis, sort, sort_desc, buy_market_chosen=buy_market_chosen,
    )
    # The sortable headers' URLs (the jobs/journal pattern): the
    # carried view minus the sort itself (each header carries its
    # own), so a sort never drops the pool/market/basis state.
    sort_links = header_sort_links(
        "/capability",
        CAPABILITY_SORT_KEYS,
        sort,
        sort_desc,
        [
            pair
            for pair in _view_pairs(
                pool=pool, participants=participants, group=group,
                market_chosen=market_chosen, market_default=market_default,
                basis=cost_basis, sort=None,
                buy_market_chosen=buy_market_chosen,
            )
        ],
    )
    # The pager's windowed page numbers: the current page with two
    # neighbours either side, anchored by first and last with ellipses.
    page_numbers = _pager_window(used_page, pages)
    # The group captions' and footer's toggle links: one URL per
    # buildability group (filtered), plus the unfiltered table's.
    def _page_url(group_key: str | None) -> str:
        qs = _view_qs(
            pool, participants, group_key, market_chosen, market_default,
            cost_basis, sort, sort_desc, buy_market_chosen=buy_market_chosen,
        )
        return f"/capability?{qs}" if qs else "/capability"

    group_urls = {
        key: _page_url(None if group == key else key)
        for key in (PRODUCIBLE, PARTIAL, BLOCKED)
    }
    all_groups_url = _page_url(None)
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
            "group_urls": group_urls,
            "all_groups_url": all_groups_url,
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
            # The margin slice's view state: the market picker's
            # options (labelled per hub_label), the chosen market and
            # basis, and the sort's chip URLs.
            "market_options": [
                {"id": hub.id, "label": hub_label(hub)}
                for hub in market_hubs
            ],
            "market_chosen_id": (
                market_chosen.id if market_chosen is not None else None
            ),
            "buy_market_chosen_id": (
                buy_market_chosen.id
                if buy_market_chosen is not None
                and market_chosen is not None
                and buy_market_chosen.id != market_chosen.id
                else None
            ),
            "market_chosen_label": (
                hub_label(market_chosen) if market_chosen is not None else None
            ),
            "cost_basis": cost_basis,
            "cost_basis_label": cost_basis_label(cost_basis),
            "sort": sort,
            "sort_desc": sort_desc,
            "sort_links": sort_links,
            "sort_labels": {
                "name": "product name",
                "gaps": "fewest gaps",
                "margin": "estimated margin (per run)",
            },
        },
    )


@router.post("/capability/refresh")
async def capability_refresh(
    request: Request,
    db: DbDep,
    pool: str = POOL_CORP,
    chars: str | None = None,
    group: str | None = None,
):
    """Re-run the pool's catalog-scale match and margin pass — the
    snapshot's on-demand refresh (a roster change, a blueprint
    acquisition, a registry edit, a book move). The view params ride
    the form's action query; the redirect restores the exact view the
    refresh was clicked from (the per-column sort included)."""
    if not is_authenticated(request):
        return _login()
    if pool not in (POOL_CORP, POOL_ROSTER, POOL_CUSTOM):
        pool = POOL_CORP
    if group not in (None, PRODUCIBLE, PARTIAL, BLOCKED):
        group = None
    sort, sort_desc = parse_sort_params(
        request.query_params, CAPABILITY_SORT_KEYS
    )
    sort = sort or SORT_GAPS
    participants = await _participants(db, pool, chars)
    _hubs, market_chosen, _default = await market_state(
        db, request.query_params, auto_default=False
    )
    buy_market_chosen = await buy_market_state(
        db, request.query_params, market_chosen, auto_default=False
    )
    basis = parse_cost_basis(request.query_params)
    await refresh_capability_snapshot(
        db,
        participants=participants,
        hub=market_chosen,
        basis=basis,
        buy_hub=buy_market_chosen,
    )
    target = "/capability"
    qs = _view_qs(
        pool, participants, group, market_chosen, _default, basis, sort,
        sort_desc, buy_market_chosen=buy_market_chosen,
    )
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
    back: str | None = None,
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

    # The skill rows' training-time estimates: the best holder's walk
    # from their level to the requirement (from untrained when nobody
    # holds it), at the stated baseline — ranks from the dogma mirror.
    skill_ranks_view = await skill_ranks(
        db, [state.skill_id for state in match.skill_states]
    )
    skill_rows = [
        {
            "skill_id": state.skill_id,
            "name": state.name,
            "required_level": state.required_level,
            "held": (
                f"held: {state.best_holder_name}"
                f" (level {state.best_holder_level})"
                if state.best_holder_name
                else "no holder"
            ),
            "train_days": training_seconds(
                skill_ranks_view.get(state.skill_id, 1.0),
                state.best_holder_level,
                state.required_level,
            )
            / 86400,
            "is_gap": state.is_gap,
        }
        for state in match.skill_states
    ]
    skill_train_total = sum(row["train_days"] for row in skill_rows)

    pool_qs = _pool_qs(pool, participants)
    # The acquire links' param set: the pool state plus an explicit
    # count, so opening a panel doesn't reset the ladder to the default
    # count. The back context rides too, so the header chip keeps
    # pointing where the visit came from across panel and count
    # navigation.
    from_training = back == "training"
    report_parts = [pool_qs] if pool_qs else []
    if from_training:
        report_parts.append("back=training")
    if count is not None:
        report_parts.append(f"count={count}")
    report_qs = "&".join(report_parts)
    # The header's back chip: the ranked list by default, the skill
    # planner when that's where the visit came from (target and pool
    # carried back).
    if from_training:
        back_url = f"/training?target={target_type_id}"
        if pool_qs:
            back_url += f"&{pool_qs}"
        back_label = "← Skill planner"
    else:
        back_url = "/capability" + (f"?{pool_qs}" if pool_qs else "")
        back_label = "← Ranked products"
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
            "back_url": back_url,
            "back_label": back_label,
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
            "skill_train_total": skill_train_total,
            "contracts_synced": synced,
            "ladder": ladder,
            "count": ladder.units if ladder is not None else default_count,
            "count_is_default": count is None,
            "count_from_plan": from_plan,
        },
    )
