"""Structures section (M3, rebuilt #436): the facility registry the
planner multiplies against.

One page renders the registry as a PANEL GRID — one panel per
structure, the fitting-window read (an oversized hull icon, the
fitted rig slots, the live calibration budget) above an information
box (system/security, the per-activity registrations with their tax
and default badges, the per-family coverage strip). Add/edit lives in
a pop-over dialog (the delete-dialog pattern): the whole structure in
one save — identity, the fitted rig set (three slot selects filtered
to the hull's size class, grouped by family, the 400-calibration
budget shown live), and the registration matrix (an activity checkbox
with its own tax and default flag per row). Saves are server-rendered
form posts with redirects; the system type-ahead is the one JSON
endpoint. Page renders stay DB-pure — ESI (the system lookup) happens
at save time only, through the cached public client.
"""

from dataclasses import dataclass, field

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy import select

from ..deps import DbDep, EsiDep, is_authenticated
from ..facilities import (
    ACTIVITY_LABELS,
    ACTIVITY_STRUCTURE_TYPES,
    ENGINEERING_COMPLEXES,
    REFINING_ACTIVITY,
    REGISTRY_ACTIVITIES,
    REPROCESSING_SERVICE,
    RIG_CALIBRATION_CAPACITY,
    RIG_FAMILY_COVERAGE,
    RIG_SLOT_COUNT,
    SERVICE_CATALOG,
    STRUCTURE_TYPE_IDS,
    STRUCTURE_TYPES,
    TAX_DIALS,
    RigFit,
    family_factors,
    fitted_rigs,
    fitted_services,
    fw_system_ids,
    import_candidates,
    reactor_classes_serviced,
    registration_rows,
    resolve_system,
    rig_universe,
    structure_rig_size,
    system_suggestions,
    tax_dials,
)
from ..models import (
    Structure,
    StructureRegistration,
    StructureRig,
    StructureService,
    StructureTax,
    UniverseLocation,
)
from ..templates import templates

router = APIRouter()

# The multiplier reference card: static rows from the facilities data
# (values pinned with provenance in app/facilities.py).
_MULTIPLIER_ROWS = [
    (
        "Engineering-complex hull",
        "job time on jobs run in the structure",
        "Raitaru ×0.85 · Azbel ×0.80 · Sotiyo ×0.70 · material ×0.99 all · "
        "job cost ×0.97/×0.96/×0.95",
    ),
    (
        "Refinery hull",
        "reaction time",
        "Tatara ×0.75 · Athanor no reaction-time bonus",
    ),
    (
        "Fitted ME rig × security",
        "material consumption per product family (manufacturing, reactions)",
        "base −2.0/−2.4 (t1/t2; the Thukker faction −2, mapped t1) × the "
        "rig's own modifier — standard ×1.0/×1.9/×2.1 hi/lo/null, Thukker "
        "×0.1/×1.9/×0.1, reactor rigs ×1.0 low/×1.1 null; coverage is "
        "per family (ship / drone / component, composite/hybrid/"
        "biochemical reactors), a family no fitted rig covers gets no "
        "discount",
    ),
    (
        "Fitted TE rig × security",
        "job time per product family (manufacturing, reactions)",
        "base −20/−24, the same per-rig security scaling; the lab "
        "families bill copy/invention TE too (#450/#442's wiring: "
        "copy_time_seconds's rig term and the invention windows read "
        "them, live-pinned by the synced job history)",
    ),
    (
        "Fitting budget",
        "which rigs a structure can host",
        "3 rig slots · 400 calibration (t1 100 / t2 150 / Thukker 100) · "
        "size-matched: M → Raitaru/Athanor, L → Azbel/Tatara, XL → Sotiyo",
    ),
    (
        "Tax + cost index",
        "install cost",
        "base × (1 + tax) × system cost index — indices sync at M15",
    ),
]

# The rig picker's optgroup order and labels — families roll up to
# their display group (the ship size/tech splits share "Ships").
_RIG_GROUP_ORDER: tuple[tuple[str, str], ...] = (
    ("ship", "Ships"),
    ("drone", "Drones & Fighters"),
    ("equipment", "Equipment"),
    ("ammunition", "Ammunition"),
    ("component-advanced", "Advanced Components"),
    ("component-capital", "Capital Components"),
    ("structure-component", "Structure & Component"),
    ("structure", "Structures"),
    ("lab", "Laboratory"),
    ("reactor", "Reactors"),
    ("reprocessing", "Reprocessing"),
)
# The family→group rollup (the picker's optgroups). Built from an
# explicit per-group mapping — a naive comprehension over the inner
# dict's KEYS maps every family to the last group, silently dropping
# every split family (ship-capital, ship-small, lab-invention, the
# reactor classes) from the picker: the owner's in-game Azbel scan
# caught it (the Capital Ship rig was absent from the options).
_RIG_GROUP_FAMILIES: dict[str, tuple[str, ...]] = {
    "ship": (
        "ship", "ship-small", "ship-medium", "ship-large",
        "ship-advanced-small", "ship-advanced-medium",
        "ship-advanced-large", "ship-capital",
    ),
    "drone": ("drone",),
    "equipment": ("equipment",),
    "ammunition": ("ammunition",),
    "component-advanced": ("component-advanced",),
    "component-capital": ("component-capital",),
    "structure-component": ("structure-component",),
    "structure": ("structure",),
    "lab": (
        "lab", "lab-invention", "lab-copy", "lab-me-research",
        "lab-te-research", "lab-copy-cost", "lab-invention-cost",
        "lab-me-research-cost", "lab-te-research-cost",
    ),
    "reactor": (
        "reactor", "reactor-composite", "reactor-hybrid",
        "reactor-biochemical",
    ),
    "reprocessing": ("reprocessing",),
}
_RIG_GROUP_BY_FAMILY: dict[str, str] = {
    family: group
    for group, families in _RIG_GROUP_FAMILIES.items()
    for family in families
}

# The coverage list's family labels — long forms (the 2026-12-20
# owner direction: consistent full names, no abbreviations); the
# planner readouts share the vocabulary.
_FAMILY_LABELS = {
    "ship": "ships",
    "ship-capital": "capital ships",
    "drone": "drones",
    "component-advanced": "advanced components",
    "component-capital": "capital components",
    "reactor-composite": "composite reactions",
    "reactor-hybrid": "hybrid reactions",
    "reactor-biochemical": "biochemical reactions",
}
_STRIP_FAMILIES: dict[str, tuple[str, ...]] = {
    "manufacturing": (
        "ship", "ship-capital", "drone",
        "component-advanced", "component-capital",
    ),
    "reactions": ("reactor-composite", "reactor-hybrid", "reactor-biochemical"),
}
# The coverage list is a FIXED seven-row block (label left, value
# right; empty rows pad the shape): five manufacturing families plus
# the two lab rows (copy and invention accelerators with differing
# tiers) is the deepest case, three reaction classes plus the
# reprocessing line the other — never both (ECs host no reactions,
# refineries host no manufacturing). The capital-ships row joined at
# the 2026-12-20 comprehensive sweep: it is a walk family (capital
# ship groups) the strip never showed — a Sotiyo can never cover
# them (no XL capital rig), an Azbel can (the L-Set Capital Ship
# rig, the owner's scan).
_COVERAGE_ROWS = 7

# The services line's compact labels come from SERVICE_CATALOG's
# "short" fields (the dialog's checkboxes keep the full module names;
# the panel line fits the static coverage budget with the short
# forms — the full list rides the title).


@dataclass
class _Panel:
    """One grid panel: the structure with its registrations, fitted
    rigs, fitted services, and the derived coverage list."""

    structure: Structure
    registrations: list
    rigs: list[RigFit]
    calibration: int
    # The coverage list (the 2026-12-20 owner direction: consistent
    # long-form label/value rows): one row per walk family the
    # structure's registered activities bill, plus the lab-family TE
    # and reprocessing yield rows. Padded to _COVERAGE_ROWS by the
    # template so every panel is one constant shape.
    coverage: list[dict]
    # The fitted service modules' type ids (#436's review rounds) —
    # the fitting window's other slot type.
    services: list[int] = field(default_factory=list)
    # Their display labels (full names), position-ordered — the fit
    # block's services line.
    service_labels: list[str] = field(default_factory=list)
    # Faction Warfare membership, DERIVED from the synced snapshot
    # (the same read registration_rows carries — the panel reads it
    # for structures with no registrations too).
    fw_space: bool = False


def _login() -> RedirectResponse:
    return RedirectResponse("/", status_code=302)


def _tax_fraction(raw: str) -> float | None:
    """'0.5' or '0.5%' (percent) → 0.005; empty → None (NPC-set)."""
    raw = (raw or "").strip().rstrip("%").strip()
    if not raw:
        return None
    value = float(raw) / 100.0
    if not 0.0 <= value <= 1.0:
        raise ValueError("tax out of range")
    return value


async def _form_structure(
    db: DbDep, structure_id: int | None
) -> Structure | None:
    if structure_id is None:
        return None
    return (
        await db.execute(select(Structure).where(Structure.id == structure_id))
    ).scalar_one_or_none()


def _picker_options(universe: dict[int, RigFit]) -> list[dict]:
    """The rig picker's optgroups: display group → the universe's
    items, name-ordered inside each group. Every item carries its size
    class and calibration so the client filters to the picked hull and
    keeps the budget live. Every decodable rig appears exactly once —
    the regression test pins the split families (ship-capital,
    lab-invention, the reactor classes) that a broken group mapping
    silently dropped."""
    grouped: dict[str, list[RigFit]] = {}
    for fit in sorted(universe.values(), key=lambda fit: fit.name):
        group = _RIG_GROUP_BY_FAMILY.get(fit.family, fit.family)
        grouped.setdefault(group, []).append(fit)
    return [
        {
            "group": group,
            "label": label,
            "options": [
                {
                    "type_id": fit.type_id,
                    "name": fit.name,
                    "label": f"{fit.label} · {fit.calibration}",
                    "size": fit.size,
                    "calibration": fit.calibration,
                }
                for fit in grouped.get(group, [])
            ],
        }
        for group, label in _RIG_GROUP_ORDER
        if grouped.get(group)
    ]


def _coverage_strip(
    structure: Structure,
    registrations: list,
    rigs: list[RigFit],
    services: list[int],
    universe: dict[int, RigFit],
) -> list[dict]:
    """The panel's coverage list (the 2026-12-20 owner direction: a
    consistent label/value interface in long forms): one row per
    walk family the structure's registered activities bill, plus the
    lab-family TE and reprocessing yield lines. An uncovered family
    distinguishes 'not fitted' from 'no rig exists at this size' (a
    Sotiyo can never cover drones) via the universe scan; a reaction
    class without its service module reads 'no service' — the class
    cannot install there at all, and #443's demand walk gates such
    nodes service-gated at plan time (the strip and the walk read the
    same serviced set)."""
    factors = family_factors(rigs, structure.security_class)
    activities = {row.activity for row in registrations}
    serviced_classes = reactor_classes_serviced(services)
    # What any rig of each size class could ever cover.
    possible: dict[tuple[str, str], bool] = {}
    for fit in universe.values():
        for family in RIG_FAMILY_COVERAGE.get(fit.family, ()):
            possible[(fit.size, family)] = True
    size = structure_rig_size(structure.structure_type) or ""
    rows: list[dict] = []
    for activity, families in _STRIP_FAMILIES.items():
        if activity not in activities:
            continue
        for family in families:
            me = factors.get(family, (0.0, 0.0))[0]
            serviced = family not in (
                "reactor-composite",
                "reactor-hybrid",
                "reactor-biochemical",
            ) or family in serviced_classes
            state = "covered" if me > 0 else (
                "no-service" if not serviced else "no-rig"
            )
            value = (
                f"−{me:.1f}%" if me > 0
                else ("no service" if not serviced else "no rig")
            )
            rows.append(
                {
                    "label": _FAMILY_LABELS.get(family, family),
                    "value": value,
                    "state": state,
                    "impossible": me <= 0
                    and not possible.get((size, family), False),
                    "title": (
                        f"no {_FAMILY_LABELS.get(family, family)} rig exists at "
                        "this structure size — coverage is structurally "
                        "impossible"
                        if me <= 0 and not possible.get((size, family), False)
                        else (
                            f"no {family} service module fitted — that "
                            "reaction class cannot install here, and the "
                            "planner's demand walk gates its nodes "
                            "service-gated until the facility changes or "
                            "the output is purchased"
                            if not serviced
                            else (
                                "the fitted covering rig at this security "
                                f"class: −{me:.1f}% material"
                                if me > 0
                                else "no covering rig fitted — the bill "
                                "reads full"
                            )
                        )
                    ),
                }
            )
    # The lab rows (copy / invention TE), per activity (the 2026-12-20
    # Raitaru scan completed the family: the copy accelerators cover
    # copying, the invention accelerators invention, and the XL
    # Laboratory Optimization covers both). Each row gates on its
    # activity's registration; equal TEs merge into one row. #442's
    # resolution made the families live: copy and invention times bill
    # them (planner.copy_time_seconds's rig term, the invention
    # windows).
    if activities & {"copying", "invention"}:
        lab_title = (
            "the lab-family rig's TE — live in the copy and invention "
            "math (the synced job history pins it: copy 0.75 × the rig, "
            "invention a8 × the rig)"
        )
        copy_te: float | None = None
        invention_te: float | None = None
        for fit in rigs:
            te = fit.effective_percent("te", structure.security_class or "")
            if not te:
                continue
            if fit.family == "lab":
                copy_te = te
                invention_te = te
            elif fit.family == "lab-copy":
                copy_te = te
            elif fit.family == "lab-invention":
                invention_te = te
        show_copy = "copying" in activities and copy_te is not None
        show_invention = "invention" in activities and invention_te is not None
        if (
            show_copy
            and show_invention
            and copy_te == invention_te
        ):
            rows.append(
                {
                    "label": "copying / invention",
                    "value": f"TE −{copy_te:.1f}%",
                    "state": "covered",
                    "impossible": False,
                    "title": lab_title,
                }
            )
        else:
            if show_copy:
                rows.append(
                    {
                        "label": "copying",
                        "value": f"TE −{copy_te:.1f}%",
                        "state": "covered",
                        "impossible": False,
                        "title": lab_title,
                    }
                )
            if show_invention:
                rows.append(
                    {
                        "label": "invention",
                        "value": f"TE −{invention_te:.1f}%",
                        "state": "covered",
                        "impossible": False,
                        "title": lab_title,
                    }
                )
    if "refining" in activities:
        for fit in rigs:
            if fit.family == "reprocessing" and fit.refine_base:
                rows.append(
                    {
                        "label": "reprocessing",
                        "value": f"+{fit.refine_base * 100:.1f}%",
                        "state": "covered",
                        "impossible": False,
                        "title": (
                            f"{fit.name} — the fitted reprocessing rig's "
                            "additive yield bonus, the Ore tab's read"
                        ),
                    }
                )
                break
    return rows


async def _build_panels(db, rows) -> list[_Panel]:
    """The grid panels from the registration rows — the one builder the
    page render and the 422 error re-render share, so a failed save
    shows the same grid the page did."""
    by_structure: dict[int, list] = {}
    for row in rows:
        by_structure.setdefault(row.structure_id, []).append(row)
    fw_ids = await fw_system_ids(db)
    universe = await rig_universe(db)
    services_by_structure = await fitted_services(
        db, sorted({row.structure_id for row in rows})
    )
    panels: list[_Panel] = []
    for structure in (
        await db.execute(select(Structure).order_by(Structure.name))
    ).scalars():
        registrations = by_structure.get(structure.id, [])
        rigs = registrations[0].rigs if registrations else (
            await fitted_rigs(db, [structure.id])
        ).get(structure.id, [])
        services = services_by_structure.get(structure.id, [])
        coverage = _coverage_strip(
            structure, registrations, rigs, services, universe
        )
        panels.append(
            _Panel(
                structure=structure,
                registrations=registrations,
                rigs=rigs,
                calibration=sum(fit.calibration for fit in rigs),
                coverage=coverage,
                services=services,
                service_labels=[
                    SERVICE_CATALOG.get(service, {}).get("label", str(service))
                    for service in services
                ],
                fw_space=structure.system_id in fw_ids,
            )
        )
    return panels


def _grid_filter(
    request: Request, panels: list[_Panel]
) -> tuple[list[_Panel], dict]:
    """The grid's filter bar (the #399/#402 pattern): URL params when
    present (an empty string IS present — "All"), the session
    otherwise, every choice stores back, and unknown or stale values
    self-heal to All (a deleted structure's system drops its filter).
    Returns the filtered panels and the render state (selections +
    option censuses with counts, derived from the UNFILTERED set so
    the options stay the full registry census)."""
    census = panels

    def _raw(key: str, session_key: str) -> str | None:
        raw = request.query_params.get(key)
        if raw is None:
            raw = request.session.get(session_key)
        return raw

    raw_system = _raw("system", "structures_system")
    raw_type = _raw("type", "structures_type")
    raw_activity = _raw("activity", "structures_activity")

    known_systems = {
        p.structure.system_id
        for p in census
        if p.structure.system_id is not None
    }
    system = (
        int(raw_system)
        if raw_system is not None and str(raw_system).isdigit()
        and int(raw_system) in known_systems
        else None
    )
    known_types = {p.structure.structure_type for p in census}
    structure_type = (
        str(raw_type)
        if raw_type in STRUCTURE_TYPES and raw_type in known_types
        else None
    ) if raw_type is not None else None
    known_activities = {
        row.activity for p in census for row in p.registrations
    }
    activity = (
        str(raw_activity)
        if raw_activity in REGISTRY_ACTIVITIES
        and raw_activity in known_activities
        else None
    ) if raw_activity is not None else None

    # Store back — the validated value, so a stale session entry
    # self-heals to "all" on the next render.
    request.session["structures_system"] = (
        str(system) if system is not None else "all"
    )
    request.session["structures_type"] = structure_type or "all"
    request.session["structures_activity"] = activity or "all"

    # The option censuses (from the unfiltered set, ordered).
    system_counts: dict[int, dict] = {}
    for p in census:
        if p.structure.system_id is None:
            continue
        entry = system_counts.setdefault(
            p.structure.system_id,
            {"id": p.structure.system_id, "name": p.structure.system_name,
             "count": 0},
        )
        entry["count"] += 1
    system_options = sorted(
        system_counts.values(), key=lambda entry: entry["name"] or ""
    )
    type_counts: dict[str, int] = {}
    for p in census:
        type_counts[p.structure.structure_type] = (
            type_counts.get(p.structure.structure_type, 0) + 1
        )
    type_options = [
        {"key": key, "label": STRUCTURE_TYPES[key],
         "count": type_counts[key]}
        for key in STRUCTURE_TYPES
        if key in type_counts
    ]
    activity_counts: dict[str, int] = {}
    for p in census:
        for row in p.registrations:
            activity_counts[row.activity] = (
                activity_counts.get(row.activity, 0) + 1
            )
    activity_options = [
        {"key": key, "label": ACTIVITY_LABELS[key],
         "count": activity_counts[key]}
        for key in REGISTRY_ACTIVITIES
        if key in activity_counts
    ]

    filtered = list(panels)
    if system is not None:
        filtered = [
            p for p in filtered if p.structure.system_id == system
        ]
    if structure_type is not None:
        filtered = [
            p for p in filtered
            if p.structure.structure_type == structure_type
        ]
    if activity is not None:
        filtered = [
            p for p in filtered
            if any(row.activity == activity for row in p.registrations)
        ]
    return filtered, {
        "system": system,
        "type": structure_type,
        "activity": activity,
        "active": bool(system or structure_type or activity),
        "system_options": system_options,
        "type_options": type_options,
        "activity_options": activity_options,
        "total": len(census),
    }


async def _page_context(
    request: Request,
    db: DbDep,
    esi: EsiDep,
    structure_id: int | None,
    import_location: int | None,
) -> dict:
    """The registry page's render state: the panel grid, the import
    card, the multiplier reference, and the edit dialog's state (a
    structure being edited, an import prefill, or the blank add form)
    plus the rig picker's options."""
    rows = await registration_rows(db)
    panels = await _build_panels(db, rows)
    panels, filters = _grid_filter(request, panels)

    # The dialog's edit state: ?structure=<id>&form=edit selects the
    # structure to edit; ?form=add (or an import) opens it blank.
    form_structure = await _form_structure(db, structure_id)
    form_registrations: dict[str, StructureRegistration | None] = {}
    if form_structure is not None:
        for registration in (
            await db.execute(
                select(StructureRegistration).where(
                    StructureRegistration.structure_id == form_structure.id
                )
            )
        ).scalars():
            form_registrations[registration.activity] = registration
    imported = None
    imported_system_name = None
    if import_location is not None and form_structure is None:
        imported = (
            await db.execute(
                select(UniverseLocation).where(
                    UniverseLocation.location_id == import_location
                )
            )
        ).scalar_one_or_none()
        if imported is not None and imported.system_id is not None:
            imported_system_name = (
                await db.execute(
                    select(UniverseLocation.name).where(
                        UniverseLocation.location_id == imported.system_id,
                        UniverseLocation.kind == "solar_system",
                    )
                )
            ).scalar_one_or_none()
    form_system_name = (
        (form_structure.system_name if form_structure else None)
        or imported_system_name
        or ""
    )
    form_security_class = form_structure.security_class if form_structure else None
    if form_structure is None and imported is not None and imported.system_id:
        resolved_import = await resolve_system(db, esi, imported.system_id)
        if resolved_import is not None:
            form_security_class = resolved_import[1]
    form_rig_ids = ["", "", ""]
    universe = await rig_universe(db)
    if form_structure is not None:
        for rig in (
            await db.execute(
                select(StructureRig)
                .where(StructureRig.structure_id == form_structure.id)
                .order_by(StructureRig.position, StructureRig.id)
            )
        ).scalars():
            if rig.position < 3:
                form_rig_ids[rig.position] = str(rig.rig_type_id)
    form_services: list[int] = []
    # Raw display strings (percent for the dials, plain ISK for the
    # offices rate) — the dialog's number inputs re-display verbatim,
    # and the error path echoes submitted strings into the same shape.
    form_dials: dict[str, str] = {}
    form_office_rate: str = ""
    if form_structure is not None:
        form_services = (await fitted_services(db, [form_structure.id])).get(
            form_structure.id, []
        )
        raw_dials = (await tax_dials(db, [form_structure.id])).get(
            form_structure.id, {}
        )
        form_dials = {
            tax_key: (
                f"{(rate or 0.0) * 100:.2f}".rstrip("0").rstrip(".")
                if rate is not None
                else ""
            )
            for tax_key, rate in raw_dials.items()
        }
        if form_structure.office_rate is not None:
            form_office_rate = (
                f"{form_structure.office_rate:,.2f}"
                .rstrip("0")
                .rstrip(".")
                .replace(",", "")
            )

    show_form = (
        request.query_params.get("form") in ("add", "edit")
        or form_structure is not None
        or imported is not None
    )
    return {
        "authenticated": True,
        "active": "structures",
        "panels": panels,
        "counts": {
            "registrations": sum(len(p.registrations) for p in panels),
            "structures": len(panels),
        },
        "filters": filters,
        "import_candidates": await import_candidates(db),
        "multiplier_rows": _MULTIPLIER_ROWS,
        "show_form": show_form,
        "form_structure": form_structure,
        "form_registrations": form_registrations,
        "form_rig_ids": form_rig_ids,
        "form_services": form_services,
        "form_dials": form_dials,
        "form_office_rate": form_office_rate,
        "service_catalog": SERVICE_CATALOG,
        "tax_dials": TAX_DIALS,
        "imported": imported,
        "form_system_name": form_system_name,
        "form_security_class": form_security_class,
        "structure_types": STRUCTURE_TYPES,
        "structure_icon_ids": STRUCTURE_TYPE_IDS,
        "activity_types": ACTIVITY_STRUCTURE_TYPES,
        "activities": REGISTRY_ACTIVITIES,
        "activity_labels": ACTIVITY_LABELS,
        "rig_options": _picker_options(universe),
        "calibration_capacity": RIG_CALIBRATION_CAPACITY,
        "slot_count": RIG_SLOT_COUNT,
    }


@router.get("/structures")
async def structures_page(
    request: Request,
    db: DbDep,
    esi: EsiDep,
    structure: int | None = None,
):
    """The registry page. The import prefill resolves the sighting's
    system security through the cached ESI client — an action-triggered
    render (the Import chip was just clicked), like the roster's
    metadata fetches, not a passive page load."""
    if not is_authenticated(request):
        return _login()
    # The import card links with ?import=<location id> ("import" is a
    # reserved word, so it can't be a parameter name).
    import_raw = request.query_params.get("import", "")
    import_location = int(import_raw) if import_raw.isdigit() else None
    context = await _page_context(request, db, esi, structure, import_location)
    return templates.TemplateResponse(request, "structures.html", context)


@router.get("/structures/systems/search")
async def structures_systems_search(request: Request, db: DbDep, q: str = ""):
    """The type-ahead fetch target — DB-pure (#330's slice): the
    suggestions read the resolved locations and the SDE mirror, never
    live ESI, so a cold-cache keystroke costs one local query instead
    of up to 25 serial ESI calls."""
    if not is_authenticated(request):
        return JSONResponse({"systems": []}, status_code=403)
    return JSONResponse({"systems": await system_suggestions(db, q)})


@router.post("/structures")
async def structures_save(request: Request, db: DbDep, esi: EsiDep):
    """The whole-structure save (#436): identity, the fitted rig set,
    and the registration matrix in one post. Creating, editing, and
    importing are the same handler in different states; unchecking an
    activity removes its registration."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    form = await request.form()

    errors: list[str] = []
    name = (form.get("name", "") or "").strip()
    if not name:
        errors.append("A structure name is required.")
    structure_type = form.get("structure_type", "")
    if structure_type not in STRUCTURE_TYPES:
        errors.append("Pick a structure type.")

    # --- The fitted rig set -------------------------------------------------
    rig_ids: list[int] = []
    if structure_type in STRUCTURE_TYPES and structure_type != "station":
        seen: set[int] = set()
        for slot in range(RIG_SLOT_COUNT):
            raw = (form.get(f"slot_{slot}", "") or "").strip()
            if not raw:
                continue
            if not raw.isdigit():
                errors.append("Pick rigs from the list.")
                break
            rig_type_id = int(raw)
            if rig_type_id in seen:
                errors.append("The same rig is fitted twice.")
                break
            seen.add(rig_type_id)
            rig_ids.append(rig_type_id)
        universe = await rig_universe(db)
        size = structure_rig_size(structure_type)
        calibration_total = 0
        for rig_type_id in rig_ids:
            fit = universe.get(rig_type_id)
            if fit is None:
                errors.append("Pick rigs from the list.")
                break
            if size is not None and fit.size != size:
                errors.append(
                    f"{fit.name} does not fit a "
                    f"{STRUCTURE_TYPES[structure_type].split(' (')[0]}."
                )
            calibration_total += fit.calibration
        if calibration_total > RIG_CALIBRATION_CAPACITY:
            errors.append(
                f"The fit costs {calibration_total} calibration — the "
                f"budget is {RIG_CALIBRATION_CAPACITY}."
            )
    else:
        universe = {}

    # --- The registration matrix --------------------------------------------
    checked: dict[str, dict] = {}
    # The refining registration requires the Reprocessing Facility
    # service on Upwell hulls (the 2026-12-20 owner find: the service
    # fits ECs too, and the 50% base rides it — a refining
    # registration without the service is a default flag the Ore
    # surfaces would silently drop). Stations are exempt (native).
    refining_service_checked = (
        form.get(f"service_{REPROCESSING_SERVICE}") == "on"
    )
    for activity in REGISTRY_ACTIVITIES:
        if form.get(f"activity_{activity}") != "on":
            continue
        if structure_type in STRUCTURE_TYPES and structure_type not in (
            ACTIVITY_STRUCTURE_TYPES[activity]
        ):
            errors.append(
                f"{STRUCTURE_TYPES[structure_type]} cannot host "
                f"{ACTIVITY_LABELS[activity].lower()} jobs."
            )
            continue
        if (
            activity == REFINING_ACTIVITY
            and structure_type not in ("station",)
            and structure_type in STRUCTURE_TYPES
            and not refining_service_checked
        ):
            errors.append(
                "Registering refining requires the Reprocessing Facility "
                "service module — fit it in the service list above, or use "
                "an NPC station."
            )
            continue
        try:
            tax_rate = _tax_fraction(form.get(f"tax_{activity}", ""))
        except ValueError:
            errors.append(
                f"The {ACTIVITY_LABELS[activity].lower()} tax must be a "
                "percentage between 0 and 100."
            )
            tax_rate = None
        checked[activity] = {
            "tax_rate": tax_rate,
            "is_default": form.get(f"default_{activity}") == "on",
        }
    if not checked and not errors:
        errors.append(
            "Register at least one activity — or delete the structure instead."
        )

    # The tax dials (keyed percent inputs; empty = unset, the
    # registration-rate fallback applies). Parsed here so a bad value
    # renders in the dialog with the rest of the errors.
    dial_rates: dict[str, float | None] = {}
    for tax_key, dial in TAX_DIALS.items():
        raw = (form.get(f"tax_dial_{tax_key}", "") or "").strip().rstrip("%").strip()
        if not raw:
            dial_rates[tax_key] = None
            continue
        try:
            value = float(raw) / 100.0
        except ValueError:
            errors.append(
                f"The {dial['label']} tax must be a percentage."
            )
            continue
        if not 0.0 <= value <= 1.0:
            errors.append(
                f"The {dial['label']} tax must be a percentage between 0 and 100."
            )
            continue
        dial_rates[tax_key] = value
    # The Corporation Offices rate: ISK per month, record-only (the
    # 2026-12-20 owner ask — future monthly-expense tracking, nothing
    # consumes it yet). Empty = unset.
    office_raw = (form.get("office_rate", "") or "").strip().replace(",", "")
    office_rate: float | None
    if office_raw:
        try:
            office_rate = float(office_raw)
        except ValueError:
            office_rate = None
            errors.append(
                "The Corporation Offices rate must be a number (ISK per month)."
            )
    else:
        office_rate = None

    # System: a selected id wins (ESI resolves name + security at save
    # time); without one, a hand-set class applies.
    system_id = (form.get("system_id", "") or "").strip()
    security_class = form.get("security_class", "") or None
    if security_class not in (None, "high", "low", "null"):
        errors.append("Pick a security class.")

    supercap = form.get("supercapital_assembly") == "on"
    location_id = (form.get("location_id", "") or "").strip()
    location_id = int(location_id) if location_id.isdigit() else None
    structure_row_id = (form.get("structure_id", "") or "").strip()
    structure_row_id = int(structure_row_id) if structure_row_id.isdigit() else None

    structure = await _form_structure(db, structure_row_id)
    if structure_row_id is not None and structure is None:
        errors.append("That structure no longer exists.")

    if structure is None:
        # The double-submit adoption (the 2026-12-10 owner report: an
        # impatient second Save during a slow first save created a
        # duplicate facility): a CREATE whose exact facility row
        # already exists — the same import sighting, or the same name
        # in the same system — is the second click of the same save,
        # never a second physical structure, so the save re-targets
        # the existing row and lands idempotent.
        adopted: Structure | None = None
        if location_id is not None:
            adopted = (
                await db.execute(
                    select(Structure).where(Structure.location_id == location_id)
                )
            ).scalar_one_or_none()
        if adopted is None:
            match_system = int(system_id) if system_id.isdigit() else None
            adopted = (
                await db.execute(
                    select(Structure).where(
                        Structure.name == name,
                        Structure.system_id == match_system,
                    )
                )
            ).scalar_one_or_none()
        structure = adopted

    resolved: tuple[str | None, str | None] | None = None
    if system_id.isdigit():
        # Resolve ONLY when the system changed: the form round-trips
        # system_id on every edit, and re-resolving an unchanged
        # system paid a live ESI round trip every save — the save was
        # slow enough to invite the double-click above (2026-12-10).
        prior_system = structure.system_id if structure is not None else None
        if int(system_id) != prior_system:
            resolved = await resolve_system(db, esi, int(system_id))
            if resolved is None:
                errors.append(
                    "That system could not be resolved — pick one from the list."
                )

    # The capability is validated, not trusted: engineering complexes
    # in nullsec systems only. The security the save will store: the
    # selected system's class when one is RESOLVED, else the HAND-SET
    # class — and an unchanged edit falls back to the row's stored
    # class, so an existing nullsec EC never trips the pin on a
    # routine re-save.
    effective_security = resolved[1] if resolved is not None else security_class
    if effective_security is None and structure is not None:
        effective_security = structure.security_class
    if supercap and not errors:
        if structure_type not in ENGINEERING_COMPLEXES:
            errors.append(
                "Supercapital assembly is an engineering-complex capability."
            )
        elif effective_security != "null":
            errors.append(
                "Supercapital assembly requires a nullsec system (unconfirmed "
                "pin — CCP docs point at sov + the Supercapital Construction "
                "Facilities upgrade)."
            )

    if errors:
        rows = await registration_rows(db)
        all_panels = await _build_panels(db, rows)
        # The POST carries no filter params, so the session restores
        # the last view — the failed save re-renders the grid the
        # owner was looking at.
        panels, filters = _grid_filter(request, all_panels)
        universe_all = await rig_universe(db)
        return templates.TemplateResponse(
            request,
            "structures.html",
            {
                "authenticated": True,
                "active": "structures",
                "panels": panels,
                "counts": {
                    "registrations": sum(len(p.registrations) for p in panels),
                    "structures": len(panels),
                },
                "filters": filters,
                "import_candidates": await import_candidates(db),
                "multiplier_rows": _MULTIPLIER_ROWS,
                "show_form": True,  # errors render inside the dialog
                "form_structure": structure,
                "form_registrations": {},
                # Echo the submitted rig slots back into the selects.
                "form_rig_ids": [
                    (form.get(f"slot_{slot}", "") or "").strip()
                    for slot in range(RIG_SLOT_COUNT)
                ],
                # Echo the submitted services back into the checkboxes.
                "form_services": [
                    int(service_type_id)
                    for service_type_id in SERVICE_CATALOG
                    if form.get(f"service_{service_type_id}") == "on"
                ],
                # Echo the dials (raw strings — the template's number
                # inputs re-display them verbatim).
                "form_dials": {
                    tax_key: (form.get(f"tax_dial_{tax_key}", "") or "")
                    for tax_key in TAX_DIALS
                },
                "form_office_rate": (form.get("office_rate", "") or ""),
                "imported": None,
                "form_system_name": (form.get("system_name", "") or ""),
                "form_security_class": security_class,
                "structure_types": STRUCTURE_TYPES,
                "structure_icon_ids": STRUCTURE_TYPE_IDS,
                "activity_types": ACTIVITY_STRUCTURE_TYPES,
                "activities": REGISTRY_ACTIVITIES,
                "activity_labels": ACTIVITY_LABELS,
                "rig_options": _picker_options(universe_all),
                "calibration_capacity": RIG_CALIBRATION_CAPACITY,
                "slot_count": RIG_SLOT_COUNT,
                "service_catalog": SERVICE_CATALOG,
                        "tax_dials": TAX_DIALS,
                "form_errors": errors,
                # Echo the submitted values back into the form.
                "form_values": {
                    "name": name,
                    "structure_type": structure_type,
                    "activities": {
                        activity: (
                            form.get(f"activity_{activity}") == "on",
                            form.get(f"tax_{activity}", "") or "",
                            form.get(f"default_{activity}") == "on",
                        )
                        for activity in REGISTRY_ACTIVITIES
                    },
                    "system_id": system_id,
                    "supercapital_assembly": supercap,
                    "security_class": security_class or "",
                    "services": {
                        service_type_id: (
                            form.get(f"service_{service_type_id}") == "on"
                        )
                        for service_type_id in SERVICE_CATALOG
                    },
                    "dials": {
                        tax_key: (form.get(f"tax_dial_{tax_key}", "") or "")
                        for tax_key in TAX_DIALS
                    },
                    "office_rate": (form.get("office_rate", "") or ""),
                },
            },
            status_code=422,
        )

    # Structure create-or-update.
    if structure is None:
        structure = Structure(
            name=name,
            structure_type=structure_type,
            location_id=location_id,
        )
        db.add(structure)
        await db.flush()
    else:
        structure.name = name
        structure.structure_type = structure_type
        if location_id is not None:
            structure.location_id = location_id
    if resolved is not None:
        structure.system_id = int(system_id)
        structure.system_name = resolved[0]
        # ESI classifies; when it was unreachable and only the local
        # row named the system, the hand-set class applies.
        structure.security_class = resolved[1] or security_class
    elif not system_id.isdigit():
        structure.system_id = None
        structure.system_name = None
        structure.security_class = security_class
    structure.supercapital_assembly = supercap

    # The fitted rig set: replace-all in slot order.
    for rig in (
        await db.execute(
            select(StructureRig).where(StructureRig.structure_id == structure.id)
        )
    ).scalars():
        await db.delete(rig)
    await db.flush()
    for position, rig_type_id in enumerate(rig_ids):
        db.add(
            StructureRig(
                structure_id=structure.id, rig_type_id=rig_type_id, position=position
            )
        )

    # The fitted service modules: replace-all from the checkboxes.
    # The catalog is the fitting window's own set (SERVICE_CATALOG);
    # anything else the form posts is ignored, never stored.
    service_ids = [
        service_type_id
        for service_type_id in SERVICE_CATALOG
        if form.get(f"service_{service_type_id}") == "on"
    ]
    for service in (
        await db.execute(
            select(StructureService).where(
                StructureService.structure_id == structure.id
            )
        )
    ).scalars():
        await db.delete(service)
    await db.flush()
    for position, service_type_id in enumerate(service_ids):
        db.add(
            StructureService(
                structure_id=structure.id,
                service_type_id=service_type_id,
                position=position,
            )
        )

    # The tax dials: replace-all from the parsed inputs (an unset
    # dial stores NULL — the registration-rate fallback applies).
    for dial in (
        await db.execute(
            select(StructureTax).where(StructureTax.structure_id == structure.id)
        )
    ).scalars():
        await db.delete(dial)
    await db.flush()
    for tax_key, rate in dial_rates.items():
        db.add(
            StructureTax(
                structure_id=structure.id,
                tax_key=tax_key,
                tax_rate=rate,
            )
        )

    structure.office_rate = office_rate

    # The registration matrix: checked activities create-or-update,
    # unchecked ones delete. Default demotion keeps its flush barrier
    # — SQLAlchemy batches same-table updates into one executemany
    # ordered by primary key, so a promotion landing before its
    # demotion momentarily creates two defaults and trips the partial
    # unique index; the flush between them is the barrier.
    existing = {
        registration.activity: registration
        for registration in (
            await db.execute(
                select(StructureRegistration).where(
                    StructureRegistration.structure_id == structure.id
                )
            )
        ).scalars()
    }
    for activity in REGISTRY_ACTIVITIES:
        registration = existing.get(activity)
        if activity not in checked:
            if registration is not None:
                await db.delete(registration)
            continue
        if registration is None:
            registration = StructureRegistration(
                structure_id=structure.id, activity=activity
            )
            db.add(registration)
        registration.tax_rate = checked[activity]["tax_rate"]
        registration.is_default = False
        if checked[activity]["is_default"]:
            others = (
                await db.execute(
                    select(StructureRegistration).where(
                        StructureRegistration.activity == activity,
                        StructureRegistration.id != registration.id,
                        StructureRegistration.is_default,
                    )
                )
            ).scalars().all()
            for other in others:
                other.is_default = False
            await db.flush()
            registration.is_default = True

    await db.commit()
    return RedirectResponse("/structures", status_code=303)


@router.post("/structures/{structure_id}/delete")
async def structures_delete(request: Request, db: DbDep, structure_id: int):
    """Delete a structure and its registrations (cascade) — the rig
    set and the refinery tier go with it."""
    if not is_authenticated(request):
        return RedirectResponse("/", status_code=303)
    structure = (
        await db.execute(select(Structure).where(Structure.id == structure_id))
    ).scalar_one_or_none()
    if structure is not None:
        await db.delete(structure)
        await db.commit()
    return RedirectResponse("/structures", status_code=303)
