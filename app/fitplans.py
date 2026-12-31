"""Issue #277 — the fit plan's group entity and batch export: one EFT
fit decomposed into member build plans tied together for the merged
surfaces (the fit page's bill and waves, the member rollup).

The storage decision of record (2026-12-30, on the issue): members are
ordinary single-target plans created through the SAME export core the
single-target Render rides (`export_plan_core` — resolve → converge
(#378) → snapshot → refresh → reading), so every per-plan surface
(lifecycle, sell-down, presence, contract association, market
economics) works unchanged; the fit's merge lives at the query layer.
The group pins the origin — the EFT text, the fit count, skip-ship —
and the decomposition of record at export, so the fit surfaces never
re-decompose against a moved SDE.

Market-only rows and a skipped hull never become plans (the owner's
scope calls); unresolvable names flag into the pinned decomposition,
never drop silently. The export takes the REVIEW's final
decomposition (per-row count overrides included) — the caller
decomposes, the owner edits, the export pins what actually exported.
Claims stay per-member: the existing cross-plan exclusivity applies
unchanged (an earlier member's flushed claim reads live for the next
member's guard), and V1's entry sends no home claims — the review
surface's call, settled at slice 3.
"""

import json
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .eft import FitDecomposition, FitTarget
from .facilities import ACTIVITIES, default_facilities
from .markets import CostBasis, HubRow
from .models import Character, FitPlan
from .plans import PlanExport, export_plan_core
from .scheduler import WINDOW_HOURS


def default_fit_group_name(dec: FitDecomposition) -> str:
    """The group's default name: "{Ship} — {fit name} ×N fits" (the
    header alone when the fit carries no name)."""
    head = dec.ship_type_name
    if dec.fit_name:
        head = f"{head} — {dec.fit_name}"
    return f"{head} ×{dec.fit_count:,} fits"


def _target_payload(target: FitTarget) -> dict:
    return {
        "type_id": target.type_id,
        "name": target.name,
        "blueprint_name": target.blueprint_name,
        "per_fit_qty": target.per_fit_qty,
        "count": target.count,
        "is_ship": target.is_ship,
        "acquire_via": target.acquire_via,
    }


def decomposition_payload(dec: FitDecomposition) -> dict:
    """The decomposition of record's JSON shape (the group row pins it;
    the fit surfaces read it, never a re-decomposition)."""
    return {
        "ship_type_name": dec.ship_type_name,
        "fit_name": dec.fit_name,
        "fit_count": dec.fit_count,
        "skip_ship": dec.skip_ship,
        "targets": [_target_payload(t) for t in dec.targets],
        "skipped": [_target_payload(t) for t in dec.skipped],
        "market_only": [_target_payload(t) for t in dec.market_only],
        "unknown": list(dec.unknown),
    }


def apply_review_choices(
    dec: FitDecomposition, planned: set[int], counts: dict[int, int]
) -> FitDecomposition:
    """The review's Build checkboxes and count overrides applied to a
    fresh decomposition, in place: unchecked targets move to `skipped`
    (the hull's checkbox is the skip-ship control — same semantics,
    hoisted placement), counts override the per-fit × N pre-fill, and
    the hull's skip state records on `skip_ship`. The reshaped
    decomposition is what the export pins — `targets` create member
    plans, `skipped` and `market_only` join the acquisition set."""
    targets: list[FitTarget] = []
    skipped: list[FitTarget] = []
    for target in dec.targets:
        target.count = max(1, counts.get(target.type_id, target.count))
        (targets if target.type_id in planned else skipped).append(target)
    dec.targets = targets
    dec.skipped = skipped
    dec.skip_ship = any(t.is_ship for t in skipped)
    dec.ship = next((t for t in targets + skipped if t.is_ship), None)
    return dec


@dataclass
class FitPlanExport:
    """The batch export's outcome: the group, its member exports, and
    the targets that failed to resolve (flagged, never dropped — the
    group's pinned decomposition keeps them for the surfaces)."""

    group: FitPlan
    members: list[PlanExport]
    failed_targets: list[FitTarget]


async def export_fit_plan(
    db: AsyncSession,
    *,
    fit_text: str,
    decomposition: FitDecomposition,
    name: str | None = None,
    participants: list[int] | None = None,
    chosen: dict[str, object | None] | None = None,
    defaults: dict | None = None,
    me: int | None = None,
    te: int | None = None,
    decryptor: str | None = None,
    conf: float | None = None,
    material_sources: list[str] | None = None,
    buffer_sources: list[str] | None = None,
    assignment_mode: str = "throughput",
    exclusions: dict[tuple[int, int], set[int]] | None = None,
    window_hours: int = WINDOW_HOURS,
    market: HubRow | None = None,
    market_default: HubRow | None = None,
    buy_market: HubRow | None = None,
    cost_basis: CostBasis | None = None,
) -> FitPlanExport | None:
    """Create the fit group and one member plan per buildable target,
    one transaction (the CALLER commits). The planner inputs apply
    group-wide — one pool, one facility set, one market pin per
    member, exactly what the single-target export would pin. None when
    the fit holds no buildable targets (nothing to plan). Members
    whose resolve fails land in `failed_targets` and never block the
    rest."""
    if not decomposition.targets:
        return None
    if defaults is None:
        defaults = await default_facilities(db)
    if chosen is None:
        # The registry defaults — the entry (slice 3) passes its
        # explicit state; the engine alone defaults.
        chosen = {activity: defaults.get(activity) for activity in ACTIVITIES}
    main_corporation_id = (
        await db.execute(select(Character.corporation_id).where(Character.is_main))
    ).scalar_one_or_none()
    group = FitPlan(
        name=name or default_fit_group_name(decomposition),
        fit_name=decomposition.fit_name,
        ship_type_id=(decomposition.ship.type_id if decomposition.ship else None),
        ship_name=decomposition.ship_type_name,
        fit_count=decomposition.fit_count,
        skip_ship=decomposition.skip_ship,
        fit_text=fit_text,
        corporation_id=main_corporation_id,
        decomposition_json=json.dumps(decomposition_payload(decomposition)),
    )
    db.add(group)
    await db.flush()
    members: list[PlanExport] = []
    failed: list[FitTarget] = []
    for target in decomposition.targets:
        result = await export_plan_core(
            db,
            target_type_id=target.type_id,
            units=target.count,
            participants=participants,
            chosen=chosen,
            defaults=defaults,
            me=me,
            te=te,
            decryptor=decryptor,
            conf=conf,
            material_sources=material_sources,
            buffer_sources=buffer_sources,
            assignment_mode=assignment_mode,
            exclusions=exclusions,
            window_hours=window_hours,
            market=market,
            market_default=market_default,
            buy_market=buy_market,
            cost_basis=cost_basis,
            name=f"{target.name} ×{target.count:,}",
        )
        if result is None:
            failed.append(target)
            continue
        result.plan.fit_plan_id = group.id
        members.append(result)
        # Flushed so the next member's claims guard reads this one's
        # claims live (the existing cross-plan exclusivity, unchanged).
        await db.flush()
    return FitPlanExport(group=group, members=members, failed_targets=failed)
