"""Structures registry tests (M3): the split schema's constraints, the
CRUD save path (create/edit/further-registration are one form), default
demotion, the validated supercapital capability, the import card, and
the local system type-ahead. ESI's system lookup is mocked with respx
(save-time resolution, never at render)."""

from urllib.parse import parse_qs, urlparse

import pytest
import pytest_asyncio
import respx
from httpx import Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.models import (
    FwSystem,
    Structure,
    StructureRegistration,
    StructureRig,
    StructureService,
    StructureTax,
    UniverseLocation,
)
from tests.conftest import token_response

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
AMAMAKE = {"name": "Amamake", "security_status": 0.3}
DEEP_SYSTEM = {"name": "UUA-F4", "security_status": -0.6}


async def _login(client):
    """Authenticate through the mocked SSO flow (call inside a respx
    context); returns the session-carrying client."""
    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})
    return client


def seed_system(db_session, location_id=30004482, name="Amamake"):
    db_session.add(
        UniverseLocation(
            location_id=location_id, kind="solar_system", name=name
        )
    )


async def _ensure_map_table(db_session):
    """The SDE import's mapSolarSystems shape, created on demand like
    the jump-graph fixtures — the mirror join's security source
    (#330's slice)."""
    from sqlalchemy import text

    await db_session.execute(
        text(
            "CREATE TABLE IF NOT EXISTS sde_mapSolarSystems"
            " (solarSystemID INTEGER PRIMARY KEY, solarSystemName TEXT,"
            " security REAL)"
        )
    )


@pytest_asyncio.fixture(autouse=True)
async def _rig_decode_tables(db_session):
    """#436: the fitted-rig read queries the SDE mirror
    (sde_invTypes/sde_dgmTypeAttributes) on every registry render.
    The structures tests' DB carries no mirror, so the decode's two
    tables exist here empty — an empty universe reads as no fitted
    rigs, which is exactly what these fixtures seed."""
    from sqlalchemy import text

    for ddl in (
        "CREATE TABLE IF NOT EXISTS sde_invTypes"
        " (typeID INTEGER PRIMARY KEY, typeName TEXT, volume REAL,"
        " packagedVolume REAL, groupID INTEGER, published INTEGER,"
        " basePrice REAL)",
        "CREATE TABLE IF NOT EXISTS sde_dgmTypeAttributes"
        " (typeID INTEGER, attributeID INTEGER, valueInt INTEGER,"
        " valueFloat REAL)",
    ):
        await db_session.execute(text(ddl))


async def seed_map_system(db_session, system_id, name, security):
    """One sde_mapSolarSystems row."""
    from sqlalchemy import text

    await _ensure_map_table(db_session)
    await db_session.execute(
        text(
            "INSERT OR REPLACE INTO sde_mapSolarSystems"
            " VALUES (:sid, :name, :security)"
        ),
        {"sid": system_id, "name": name, "security": security},
    )
    await db_session.commit()


async def seed_structure(db_session, **overrides) -> Structure:
    structure = Structure(
        name=overrides.pop("name", "Test Azbel"),
        structure_type=overrides.pop("structure_type", "azbel"),
        system_id=overrides.pop("system_id", 30004482),
        system_name=overrides.pop("system_name", "Amamake"),
        security_class=overrides.pop("security_class", "low"),
        **overrides,
    )
    db_session.add(structure)
    await db_session.flush()
    return structure


def form_for(structure=None, activities=("manufacturing",), **fields) -> dict:
    """The whole-structure save's payload (#436): identity plus the
    registration matrix — one (activity, tax, default) triple per
    CHECKED activity; unchecked activities don't post and their
    registrations delete."""
    data = {
        "name": "Amamake - Police Weapons Facility",
        "structure_type": "azbel",
        "system_id": "30004482",
        "refinery_rig": "none",
    }
    for activity in activities:
        data[f"activity_{activity}"] = "on"
        data[f"tax_{activity}"] = "0.5%"
        data[f"default_{activity}"] = "on"
    if structure is not None:
        data["structure_id"] = str(structure.id)
        data["name"] = structure.name
        data["structure_type"] = structure.structure_type
        data["system_id"] = str(structure.system_id or "")
    data.update(fields)
    return data


async def seed_rig_item(
    db_session, type_id, name, *, me=2.0, te=20.0, calibration=100,
    security=(1.0, 1.9, 2.1), faction=False,
):
    """One Standup rig in the SDE mirror — the decode's raw material
    (name + dogma rows; the reactor rigs carry no hisec modifier)."""
    from sqlalchemy import text

    rows = [
        (type_id, 1153, calibration, None),
        (type_id, 2594, -me, None),
        (type_id, 2593, -te, None),
    ]
    attribute_security = {2355: security[0], 2356: security[1], 2357: security[2]}
    for attribute_id, value in attribute_security.items():
        rows.append(
            (type_id, attribute_id, None, value)
            if value is not None else None
        )
    rows = [row for row in rows if row is not None]
    if faction:
        rows.append((type_id, 1692, 4, None))
    await db_session.execute(
        text("INSERT OR REPLACE INTO sde_invTypes VALUES"
             " (:t, :n, 0.01, 0.01, 999, 1, NULL)"),
        {"t": type_id, "n": name},
    )
    marks = ", ".join(f"(:t, :a{i}, :i{i}, :f{i})" for i in range(len(rows)))
    params = {"t": type_id}
    for i, (_t, attribute, value_int, value_float) in enumerate(rows):
        params[f"a{i}"] = attribute
        params[f"i{i}"] = value_int
        params[f"f{i}"] = value_float
    await db_session.execute(
        text(f"INSERT OR REPLACE INTO sde_dgmTypeAttributes VALUES {marks}"),
        params,
    )
    await db_session.commit()


async def test_create_structure_with_registration(app, client, db_session):
    """The M3 validation scenario, part 1: an Azbel in a known system
    creates with its registration (the matrix's checked activity),
    security derived from ESI at save time, one default, no rigs
    fitted."""
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await (await _login(client)).post(
            "/structures", data=form_for()
        )
    assert response.status_code == 303, response.text
    structure = (
        await db_session.execute(select(Structure))
    ).scalar_one()
    assert structure.name == "Amamake - Police Weapons Facility"
    assert structure.structure_type == "azbel"
    assert structure.system_id == 30004482
    assert structure.system_name == "Amamake"
    assert structure.security_class == "low"
    assert not structure.supercapital_assembly
    registration = (
        await db_session.execute(select(StructureRegistration))
    ).scalar_one()
    assert registration.activity == "manufacturing"
    assert registration.tax_rate == pytest.approx(0.005)
    assert registration.is_default
    # No rig slots posted: the fitted set is empty (the panel renders
    # three dashed slots and a 0/400 budget).
    rigs = (
        await db_session.execute(select(StructureRig))
    ).scalars().all()
    assert rigs == []


async def test_second_registration_same_structure(app, client, db_session):
    """The M3 validation scenario, part 2: the matrix save carries the
    structure's WHOLE registration set — posting manufacturing and
    invention together leaves both registered on one structure."""
    structure = await seed_structure(db_session)
    db_session.add(
        StructureRegistration(
            structure_id=structure.id, activity="manufacturing", is_default=True
        )
    )
    await db_session.commit()

    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await (await _login(client)).post(
            "/structures",
            data=form_for(
                structure,
                activities=("manufacturing", "invention"),
            ),
        )
    assert response.status_code == 303, response.text
    registrations = (
        await db_session.execute(select(StructureRegistration))
    ).scalars().all()
    assert {r.activity for r in registrations} == {"manufacturing", "invention"}
    assert len({r.structure_id for r in registrations}) == 1


async def test_default_demotion(app, client, db_session):
    """Setting a new default in a group demotes the previous one —
    exactly one default per activity after the swap."""
    first = await seed_structure(db_session, name="First")
    second = await seed_structure(db_session, name="Second")
    db_session.add_all([
        StructureRegistration(
            structure_id=first.id, activity="manufacturing", is_default=True
        ),
        StructureRegistration(
            structure_id=second.id, activity="manufacturing", is_default=False
        ),
    ])
    await db_session.commit()

    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await (await _login(client)).post(
            "/structures",
            data=form_for(second, name="Second"),
        )
    assert response.status_code == 303, response.text
    defaults = (
        await db_session.execute(
            select(StructureRegistration).where(
                StructureRegistration.activity == "manufacturing",
                StructureRegistration.is_default,
            )
        )
    ).scalars().all()
    assert len(defaults) == 1
    assert defaults[0].structure_id == second.id


async def test_partial_unique_enforces_one_default(db_session):
    """The partial unique index itself: two defaults on one activity
    cannot coexist at the storage layer."""
    structure = await seed_structure(db_session)
    other = await seed_structure(db_session, name="Other")
    db_session.add(
        StructureRegistration(structure_id=structure.id, activity="copying",
                              is_default=True)
    )
    await db_session.flush()
    db_session.add(
        StructureRegistration(structure_id=other.id, activity="copying",
                              is_default=True)
    )
    with pytest.raises(IntegrityError):
        await db_session.flush()


async def test_supercapital_requires_nullsec(app, client):
    """The capability is validated, not trusted: a supercap flag on a
    lowsec system fails; the same flag on nullsec saves."""
    with respx.mock:
        low = respx.get(
            "https://esi.test/latest/universe/systems/30004482/"
        ).respond(json=AMAMAKE)
        response = await (await _login(client)).post(
            "/structures",
            data=form_for(supercapital_assembly="on"),
        )
        assert response.status_code == 422
        assert "nullsec" in response.text

        low.mock(return_value=Response(200, json=DEEP_SYSTEM))
        response = await (await _login(client)).post(
            "/structures",
            data=form_for(
                supercapital_assembly="on",
                name="Deep Null Sotiyo",
                structure_type="sotiyo",
            ),
        )
        assert response.status_code == 303, response.text


async def test_supercapital_requires_ec_and_system(app, client):
    with respx.mock:
        # No system selected at all: the flag cannot be validated.
        response = await (await _login(client)).post(
            "/structures",
            data=form_for(supercapital_assembly="on", system_id="",
                          security_class=""),
        )
        assert response.status_code == 422
        # A refinery (reactions) cannot host the capability either way.
        response = await (await _login(client)).post(
            "/structures",
            data=form_for(
                supercapital_assembly="on",
                activities=("reactions",),
                structure_type="tatara",
                system_id="",
                security_class="null",
            ),
        )
        assert response.status_code == 422
        assert "engineering-complex" in response.text


async def test_fw_membership_derives_from_the_synced_war_list(app, client, db_session):
    """FW status is a synced fact, never a curated flag (the 2026-12-10
    job-cost pin): a structure whose system sits in the /fw/systems/
    snapshot (app.esi.world's family) reads the short brown `fw` chip
    BESIDE its security class — a system fact, with the −30% job-cost
    detail on the tooltip — and there is no form field; the chip
    follows the war front on the next sync. A structure outside the
    list carries no chip."""
    db_session.add(
        FwSystem(
            system_id=30004482,
            owner_faction_id=500002,
            occupier_faction_id=500002,
            contested="uncontested",
            victory_points=0,
            victory_points_threshold=75000,
        )
    )
    await db_session.commit()
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await (await _login(client)).post(
            "/structures", data=form_for()
        )
    assert response.status_code == 303, response.text

    html = (await client.get("/structures")).text
    assert 'class="badge fw"' in html
    assert "gross cost −30%" in html  # the tooltip carries the detail
    assert 'name="fw_space"' not in html  # no curation field anywhere

    # A structure whose system the war list does not carry: no chip.
    other = await seed_structure(
        db_session,
        name="Jita - Market Umbrella",
        system_id=30000142,
        system_name="Jita",
        security_class="high",
    )
    db_session.add(
        StructureRegistration(
            structure_id=other.id, activity="manufacturing", is_default=False
        )
    )
    await db_session.commit()
    html = (await client.get("/structures")).text
    assert html.count('class="badge fw"') == 1


async def test_reactions_only_in_refineries(app, client):
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await (await _login(client)).post(
            "/structures", data=form_for(activities=("reactions",))
        )
        assert response.status_code == 422
        assert "cannot host" in response.text

        response = await (await _login(client)).post(
            "/structures",
            data=form_for(
                activities=("reactions",), structure_type="tatara"
            ),
        )
        assert response.status_code == 303, response.text


async def test_esi_failure_falls_back_to_local_system(app, client, db_session):
    """ESI unreachable at save time: the local universe_locations row
    names the system; the security class stays unset (hand-set applies
    on a retry)."""
    seed_system(db_session)
    await db_session.commit()
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            status_code=500
        )
        response = await (await _login(client)).post(
            "/structures",
            data=form_for(system_id="30004482", security_class="low"),
        )
    assert response.status_code == 303, response.text
    structure = (
        await db_session.execute(select(Structure))
    ).scalar_one()
    assert structure.system_name == "Amamake"
    assert structure.security_class == "low"  # hand-set fallback


async def test_unknown_system_rejected(app, client):
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/99999/").respond(
            status_code=404
        )
        response = await (await _login(client)).post(
            "/structures", data=form_for(system_id="99999")
        )
    assert response.status_code == 422
    assert "could not be resolved" in response.text


@respx.mock
@respx.mock
async def test_system_typeahead_reads_the_full_mirror(app, client, db_session):
    """The type-ahead suggests EVERY system in the SDE mirror — not
    just the ones the syncs have resolved (the 2026-12-20 owner find:
    Auner was absent because #330's slice based the suggestions on
    universe_locations, the synced footprint). The security comes
    from the mirror; zero ESI calls (proven by the absence of mocks).
    Auner itself is the regression pin: a system nothing has ever
    synced still suggests with its full-precision security."""
    # Nothing seeds universe_locations for Auner — the point.
    await seed_map_system(db_session, 30002059, "Auner", 0.407542)
    await seed_map_system(db_session, 30004482, "Amamake", 0.3)
    await seed_map_system(db_session, 30002053, "Hek", 0.7)
    await db_session.commit()

    response = await (await _login(client)).get(
        "/structures/systems/search", params={"q": "au"}
    )
    assert response.status_code == 200
    (system,) = response.json()["systems"]
    assert system["system_id"] == 30002059
    assert system["name"] == "Auner"
    assert system["security_status"] == pytest.approx(0.407542)
    assert system["security_class"] == "low"

    response = await (await _login(client)).get(
        "/structures/systems/search", params={"q": "am"}
    )
    systems = response.json()["systems"]
    assert [s["name"] for s in systems] == ["Amamake"]
    assert systems[0]["security_class"] == "low"
    assert systems[0]["security_status"] == pytest.approx(0.3)


@respx.mock
async def test_registry_page_groups_and_import_card(app, client, db_session):
    """The page renders grouped by activity, and sync sightings that
    aren't registered become import candidates."""
    structure = await seed_structure(db_session)
    db_session.add(
        StructureRegistration(structure_id=structure.id,
                              activity="manufacturing", is_default=True)
    )
    db_session.add_all([
        UniverseLocation(
            location_id=10**12 + 1, kind="structure",
            name="Lirerim - Chlorohus", system_id=30004482,
        ),
        UniverseLocation(
            location_id=10**12 + 2, kind="structure", name=None,
            restricted=True,
        ),
        # Already registered: the seed structure's sighting is absent.
        UniverseLocation(location_id=10**12 + 3, kind="structure",
                         name="Registered One"),
    ])
    db_session.add(Structure(name="Registered One", structure_type="station",
                             location_id=10**12 + 3))
    await db_session.commit()

    response = await (await _login(client)).get("/structures")
    assert response.status_code == 200
    body = response.text
    assert "manufacturing" in body
    assert "1 registration" in body
    assert "Lirerim - Chlorohus" in body
    # Registered sightings don't re-import: the import card's region
    # excludes them (the panel grid legitimately shows the registered
    # structure itself).
    import_card = body.split("Seen in asset sync", 1)[1]
    assert "Registered One" not in import_card
    assert "Structure #1000000000002" in body  # restricted stays listed


@respx.mock
async def test_import_prefills_form(app, client, db_session):
    db_session.add_all([
        UniverseLocation(
            location_id=10**12 + 1, kind="structure",
            name="Lirerim - Chlorohus", system_id=30004482,
        ),
        UniverseLocation(
            location_id=30004482, kind="solar_system", name="Amamake"
        ),
    ])
    await db_session.commit()
    respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
        json={"name": "Amamake", "security_status": 0.3}
    )
    response = await (await _login(client)).get(
        "/structures", params={"import": 10**12 + 1}
    )
    assert response.status_code == 200
    assert "Lirerim - Chlorohus" in response.text
    # The imported system's security selects its chip (resolved through
    # the cached ESI client at prefill).
    import re as re_mod

    assert re_mod.search(
        r'name="security_class" value="low"[\s\S]{0,80}?checked', response.text
    )
    # The sighting's location id rides the form as the import tie.
    assert 'name="location_id" value="1000000000001"' in response.text


@respx.mock
async def test_unchecking_removes_the_registration(app, client, db_session):
    """The matrix save is the WHOLE registration set: a save that
    leaves copying unchecked deletes its registration and keeps the
    rest (the per-registration delete endpoint is gone with the flat
    form — unchecking is the removal path)."""
    structure = await seed_structure(db_session)
    keep = StructureRegistration(structure_id=structure.id,
                                 activity="manufacturing")
    drop = StructureRegistration(structure_id=structure.id, activity="copying")
    db_session.add_all([keep, drop])
    await db_session.commit()

    response = await (await _login(client)).post(
        "/structures",
        data=form_for(structure, activities=("manufacturing",)),
    )
    assert response.status_code == 303, response.text
    remaining = (
        await db_session.execute(select(StructureRegistration))
    ).scalars().all()
    assert [r.activity for r in remaining] == ["manufacturing"]
    assert (
        await db_session.execute(select(Structure))
    ).scalar_one() is not None


@respx.mock
async def test_no_activities_checked_rejects_the_save(app, client, db_session):
    """A save with every activity unchecked is a validation error, not
    a silent structure removal — deleting the structure is the panel's
    explicit ✕."""
    structure = await seed_structure(db_session)
    db_session.add(
        StructureRegistration(structure_id=structure.id, activity="manufacturing")
    )
    await db_session.commit()

    response = await (await _login(client)).post(
        "/structures", data=form_for(structure, activities=())
    )
    assert response.status_code == 422
    assert "at least one activity" in response.text
    assert (
        await db_session.execute(select(StructureRegistration))
    ).scalars().all()  # nothing deleted


@respx.mock
async def test_deleting_the_structure_removes_everything(app, client, db_session):
    """The panel's ✕: the structure, its registrations, and its fitted
    rig set all go together."""
    structure = await seed_structure(db_session)
    db_session.add_all([
        StructureRegistration(structure_id=structure.id, activity="reactions"),
        StructureRig(structure_id=structure.id, rig_type_id=46496, position=0),
    ])
    await db_session.commit()

    response = await (await _login(client)).post(
        f"/structures/{structure.id}/delete"
    )
    assert response.status_code == 303
    assert (await db_session.execute(select(Structure))).scalars().all() == []
    assert (
        await db_session.execute(select(StructureRegistration))
    ).scalars().all() == []
    assert (await db_session.execute(select(StructureRig))).scalars().all() == []


async def test_unauthenticated_redirects(client):
    response = await client.post("/structures", data=form_for())
    assert response.status_code in (302, 303)
    response = await client.get("/structures")
    assert response.status_code == 302


def test_effective_rig_percent_by_family():
    """Rig security scaling is per rig family (live ESI dogma 2355-2357):
    engineering-complex rigs ×1.0/×1.9/×2.1, refinery reactor rigs
    ×1.0 low / ×1.1 null with no highsec factor."""
    from app.facilities import effective_rig_percent

    # EC rigs (manufacturing, invention).
    assert effective_rig_percent(
        "manufacturing", "me", "t2", "null"
    ) == pytest.approx(2.4 * 2.1)
    assert effective_rig_percent(
        "invention", "te", "t1", "low"
    ) == pytest.approx(20.0 * 1.9)
    assert effective_rig_percent(
        "manufacturing", "me", "t1", "high"
    ) == pytest.approx(2.0)
    # Reactor rigs scale differently.
    assert effective_rig_percent(
        "reactions", "me", "t2", "null"
    ) == pytest.approx(2.4 * 1.1)
    assert effective_rig_percent(
        "reactions", "te", "t1", "low"
    ) == pytest.approx(20.0)
    # Copying has no rig effect; a class with no factor for the family
    # (hisec reactions — impossible in practice) defaults to unscaled.
    assert effective_rig_percent("copying", "te", "t1", "low") == 0.0
    assert effective_rig_percent(
        "reactions", "me", "t1", "high"
    ) == pytest.approx(2.0)


@respx.mock
async def test_add_form_defaults_and_markup(app, client):
    """The blank add dialog's script contract: the data attributes
    render as single-quoted parseable JSON (double quotes inside a
    double-quoted attribute broke the HTML and killed the script),
    the tax fields are percent number inputs, the rig picker carries
    every slot with its calibration, and no field renders a bare
    None. The registry page's activity list includes REFINING (the
    #188 Ore panel's default-refinery registration — planner surfaces
    never see it)."""
    import json as jsonlib
    import re

    client = await _login(client)
    response = await client.get("/structures", params={"form": "add"})
    assert response.status_code == 200
    text = response.text
    # Single-quoted, parseable JSON attributes.
    match = re.search(r"data-activity-types='([^']*)'", text)
    assert match, "activity-types attribute must be single-quoted"
    assert sorted(jsonlib.loads(match.group(1))) == [
        "copying", "invention", "manufacturing", "reactions", "refining"
    ]
    assert re.search(r"data-activity-labels='([^']*)'", text)
    # Tax as percent number inputs; the rig slots' selects; no bare
    # None anywhere.
    assert re.search(r'type="number" name="tax_manufacturing"', text)
    assert 'name="slot_0"' in text and 'name="slot_2"' in text
    assert 'data-calibration-capacity="400"' in text
    assert 'value="None"' not in text


@respx.mock
async def test_dialog_closed_by_default_and_opened_on_request(app, client, db_session):
    """The edit dialog opens only when a link asks for it (?form=add,
    a panel's Edit link, or an import). The Edit link's query param is
    `structure` — it must bind: an earlier name mismatch (the route
    read `structure_id`) left Edit silently reloading a blank form."""
    structure = await seed_structure(db_session)
    db_session.add(
        StructureRegistration(structure_id=structure.id, activity="manufacturing")
    )
    await db_session.commit()
    client = await _login(client)

    default = await client.get("/structures")
    assert 'data-open="0"' in default.text

    add = await client.get("/structures", params={"form": "add"})
    assert 'data-open="1"' in add.text

    edit = await client.get(
        "/structures",
        params={"structure": structure.id, "form": "edit"},
    )
    assert 'data-open="1"' in edit.text
    # The edit dialog is populated — the param bound and the structure
    # loaded.
    assert f'value="{structure.name}"' in edit.text


@respx.mock
async def test_edit_dialog_carries_the_whole_matrix(app, client, db_session):
    """Multi-activity structures are one dialog: the edit state checks
    every registered activity (with its tax and default) and leaves
    the unregistered ones free — the flat form's activity-chip dance
    and the "+ activity" cross-link are gone."""
    import re as re_mod

    structure = await seed_structure(db_session)
    db_session.add(
        StructureRegistration(structure_id=structure.id, activity="manufacturing")
    )
    await db_session.commit()
    client = await _login(client)

    form = await client.get(
        "/structures", params={"structure": structure.id, "form": "edit"}
    )
    assert 'data-open="1"' in form.text
    # The registered activity arrives checked; an unregistered one
    # does not.
    assert re_mod.search(
        r'name="activity_manufacturing"[^>]*checked', form.text)
    assert not re_mod.search(
        r'name="activity_copying"[^>]*checked', form.text)


@respx.mock
async def test_default_promotion_lower_id_does_not_crash(app, client, db_session):
    """The owner's crash: promoting a registration whose primary key
    sorts BEFORE the current default's. SQLAlchemy batches same-table
    updates into one executemany ordered by id, so the promotion landed
    first, momentarily created two defaults, and tripped the partial
    unique index. The demotion must flush before the promotion."""
    first = await seed_structure(db_session, name="Alpha Tatara",
                                 structure_type="tatara")
    second = await seed_structure(db_session, name="Beta Athanor",
                                  structure_type="athanor")
    db_session.add_all([
        StructureRegistration(structure_id=first.id, activity="reactions"),
        StructureRegistration(structure_id=second.id, activity="reactions",
                              is_default=True),
    ])
    await db_session.commit()
    # first.id < second.id: the promotion sorts before the demotion.
    assert first.id < second.id

    respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
        json=AMAMAKE
    )
    response = await (await _login(client)).post(
        "/structures",
        data=form_for(first, name="Alpha Tatara", structure_type="tatara",
                      activities=("reactions",)),
    )
    assert response.status_code == 303, response.text
    defaults = (
        await db_session.execute(
            select(StructureRegistration).where(
                StructureRegistration.activity == "reactions",
                StructureRegistration.is_default,
            )
        )
    ).scalars().all()
    assert len(defaults) == 1
    assert defaults[0].structure_id == first.id


@respx.mock
async def test_tax_rate_two_decimal_places(app, client, db_session):
    """Tax accepts two decimals (step 0.01) and displays without padding
    zeros: 0.25% stores 0.0025 and renders back as 0.25%."""
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await (await _login(client)).post(
            "/structures", data=form_for(tax_manufacturing="0.25%")
        )
    assert response.status_code == 303, response.text
    registration = (
        await db_session.execute(select(StructureRegistration))
    ).scalar_one()
    assert registration.tax_rate == pytest.approx(0.0025)

    page = await (await _login(client)).get("/structures")
    assert "0.25%" in page.text
    # The edit dialog echoes the value without padding zeros.
    form = await (await _login(client)).get(
        "/structures",
        params={"structure": registration.structure_id, "form": "edit"},
    )
    assert 'value="0.25"' in form.text



async def test_refining_registration_default(app, client, db_session):
    """The registry's refining registration (#188's Ore panel, the
    2026-12-10 owner direction): a refinery hull registers for
    REFINING with the Default flag — the flag the Ore tab reads as its
    default refinery — and exactly-one-default demotion works across
    refining registrations like any other activity. Un-flagging leaves
    refining default-less (flag-only: `default_refinery` is None, so
    the Ore surfaces fall back to the NPC-station context, never a
    silent first-registration fallback). The reads are column-tuple
    selects — fresh truth from the committed rows, never the test
    session's identity map."""
    first = await seed_structure(
        db_session,
        name="Amamake - First Refinery",
        structure_type="athanor",
    )
    second = await seed_structure(
        db_session,
        name="Amamake - Second Refinery",
        structure_type="tatara",
    )
    await db_session.commit()

    async def _refining_defaults() -> dict[int, bool]:
        rows = (
            await db_session.execute(
                select(
                    StructureRegistration.structure_id,
                    StructureRegistration.is_default,
                ).where(StructureRegistration.activity == "refining")
            )
        ).all()
        return {structure_id: flag for structure_id, flag in rows}

    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await (
            await _login(client)
        ).post(
            "/structures",
            data=form_for(
                first,
                activities=("refining",),
                structure_type="athanor",
                service_35899="on",
            ),
        )
    assert response.status_code == 303, response.text
    assert await _refining_defaults() == {first.id: True}

    # A new refining default demotes the first — exactly one default.
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await client.post(
            "/structures",
            data=form_for(
                second,
                activities=("refining",),
                structure_type="tatara",
                service_35899="on",
            ),
        )
    assert response.status_code == 303, response.text
    assert await _refining_defaults() == {first.id: False, second.id: True}

    # Un-flagging leaves refining default-less (flag-only, the Ore
    # fallback stays honest).
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await client.post(
            "/structures",
            data=form_for(
                second,
                activities=("refining",),
                structure_type="tatara",
                default_refining="",
                service_35899="on",
            ),
        )
    assert response.status_code == 303, response.text
    assert await _refining_defaults() == {first.id: False, second.id: False}


@respx.mock
async def test_unchanged_system_edit_skips_esi(app, client, db_session):
    """The save-latency fix (the 2026-12-10 owner report): the form
    round-trips system_id on every edit, and re-resolving an UNCHANGED
    system paid a live ESI round trip per save — slow enough to invite
    the double-click that duplicated a facility. An unchanged edit now
    skips the resolver entirely (the route stays uncalled) and keeps
    the row's stored name and class."""
    structure = await seed_structure(db_session)
    await db_session.commit()
    resolve_route = respx.get(
        "https://esi.test/latest/universe/systems/30004482/"
    ).respond(json=AMAMAKE)
    client = await _login(client)
    response = await client.post(
        "/structures", data=form_for(structure, structure_type="azbel")
    )
    assert response.status_code == 303, response.text
    assert resolve_route.call_count == 0
    rows = (
        await db_session.execute(
            select(Structure.system_name, Structure.security_class).where(
                Structure.id == structure.id
            )
        )
    ).all()
    assert rows == [("Amamake", "low")]


@respx.mock
async def test_second_edit_of_nullsec_system_still_passes_supercap(
    app, client, db_session
):
    """The resolved-skip must not break the supercapital pin: a nullsec
    EC's routine re-save keeps its stored class (the unchanged system
    never re-resolves), so the nullsec validation still passes."""
    structure = await seed_structure(
        db_session,
        structure_type="sotiyo",
        system_id=30004482,
        security_class="null",
        supercapital_assembly=True,
    )
    db_session.add(
        StructureRegistration(
            structure_id=structure.id, activity="manufacturing", is_default=True
        )
    )
    await db_session.commit()
    resolve_route = respx.get(
        "https://esi.test/latest/universe/systems/30004482/"
    ).respond(json=AMAMAKE)
    client = await _login(client)
    response = await client.post(
        "/structures",
        data=form_for(
            structure,
            structure_type="sotiyo",
            security_class="null",
            supercapital_assembly="on",
        ),
    )
    assert response.status_code == 303, response.text
    assert resolve_route.call_count == 0
    flags = (
        await db_session.execute(
            select(Structure.supercapital_assembly).where(
                Structure.id == structure.id
            )
        )
    ).scalars().all()
    assert flags == [True]


@respx.mock
async def test_double_submit_create_adopts_the_existing_facility(
    app, client, db_session
):
    """The double-submit guard, server side (the 2026-12-10 owner
    report: an impatient second Save during the slow first save created
    a duplicate facility row): a CREATE whose exact facility already
    exists — same name, same system (or the same import sighting) — is
    the second click of the same save, never a second physical
    structure. The save re-targets the existing row, so the duplicate
    lands an idempotent EDIT: one structure, one registration, and the
    second click's flag state settles on the same row. Facility-level
    identity only — a registration for another ACTIVITY is never a
    duplicate (the owner's rule), and those ride the structure_id edit
    path."""
    resolve_route = respx.get(
        "https://esi.test/latest/universe/systems/30004482/"
    ).respond(json=AMAMAKE)
    client = await _login(client)
    first = form_for()
    # The first click: a plain create, default UNSET.
    first["default_manufacturing"] = ""
    response = await client.post("/structures", data=first)
    assert response.status_code == 303, response.text
    assert resolve_route.call_count == 1
    # The second click: the same form data, default NOW set.
    second = dict(first)
    second["default_manufacturing"] = "on"
    response = await client.post("/structures", data=second)
    assert response.status_code == 303, response.text
    # The adopted row carries the same system — no re-resolve.
    assert resolve_route.call_count == 1
    # Exactly one facility; the registration carries the second click's
    # flag state — read as column tuples (fresh truth, not the
    # identity map).
    structure_rows = (
        await db_session.execute(
            select(Structure.id, Structure.name).order_by(Structure.id)
        )
    ).all()
    assert structure_rows == [
        (structure_rows[0][0], "Amamake - Police Weapons Facility")
    ]
    registrations = (
        await db_session.execute(
            select(
                StructureRegistration.structure_id,
                StructureRegistration.activity,
                StructureRegistration.is_default,
            )
        )
    ).all()
    assert registrations == [(structure_rows[0][0], "manufacturing", True)]


# --- #436 slice 2: the fitted-rig save and the panel grid -----------------------


async def _seed_sotiyo_rigs(db_session):
    """The owner's verified fit as SDE rows (the structures tests'
    empty mirror gets just the three XL items)."""
    await seed_rig_item(
        db_session, 37180, "Standup XL-Set Ship Manufacturing Efficiency I"
    )
    await seed_rig_item(
        db_session,
        45548,
        "Standup XL-Set Thukker Structure and Component Manufacturing Efficiency",
        security=(0.1, 1.9, 0.1),
        faction=True,
    )
    await seed_rig_item(
        db_session,
        37183,
        "Standup XL-Set Laboratory Optimization I",
        me=0.0,
    )


def test_picker_options_group_every_family():
    """The owner's in-game Azbel scan (2026-12-20) caught a broken
    family→group mapping: every split family (ship-capital,
    ship-small, lab-invention, the reactor classes) silently dropped
    out of the picker — the Capital Ship rig was absent from the
    options. Every decodable rig must appear exactly once, in its
    proper optgroup."""
    from app.facilities import RigFit
    from app.routes.structures import _picker_options

    universe = {}
    fixtures = [
        # (type_id, name, family, group)
        (37180, "Standup XL-Set Ship Manufacturing Efficiency I",
         "ship", "Ships"),
        (37173, "Standup L-Set Capital Ship Manufacturing Efficiency I",
         "ship-capital", "Ships"),
        (37166, "Standup L-Set Basic Large Ship Manufacturing Efficiency I",
         "ship-large", "Ships"),
        (43712, "Standup L-Set Drone and Fighter Manufacturing Efficiency I",
         "drone", "Drones & Fighters"),
        (37183, "Standup XL-Set Laboratory Optimization I", "lab", "Laboratory"),
        (43880, "Standup M-Set Invention Accelerator I",
         "lab-invention", "Laboratory"),
        (46496, "Standup L-Set Reactor Efficiency I", "reactor", "Reactors"),
        (46486, "Standup M-Set Composite Reactor Material Efficiency I",
         "reactor-composite", "Reactors"),
        (46639, "Standup L-Set Reprocessing Monitor I",
         "reprocessing", "Reprocessing"),
        (37178, "Standup XL-Set Equipment and Consumable Manufacturing Efficiency I",
         "equipment", "Equipment"),
        (43720, "Standup L-Set Structure Manufacturing Efficiency I",
         "structure", "Structures"),
    ]
    security = {"high": 1.0, "low": 1.9, "null": 2.1}
    for type_id, name, family, _group in fixtures:
        universe[type_id] = RigFit(
            type_id=type_id,
            name=name,
            family=family,
            size=name.split(" ")[1].removesuffix("-Set"),
            tier="t1",
            faction=False,
            me_base=2.0,
            te_base=20.0,
            calibration=100,
            security=dict(security),
        )
    options = _picker_options(universe)
    # Every fixture appears exactly once, under its proper group.
    seen: dict[int, str] = {}
    for group in options:
        for option in group["options"]:
            assert option["type_id"] not in seen, "duplicate option"
            seen[option["type_id"]] = group["label"]
    assert set(seen) == {type_id for type_id, *_ in fixtures}
    for type_id, _name, _family, group in fixtures:
        assert seen[type_id] == group, (type_id, seen[type_id], group)
    # The group labels come out in the declared order.
    assert [g["label"] for g in options] == [
        label for label in (
            "Ships", "Drones & Fighters", "Equipment", "Structures",
            "Laboratory", "Reactors", "Reprocessing",
        )
    ]


def test_the_strip_covers_every_walk_family():
    """The comprehensive 2026-12-20 sweep's invariant: every walk
    family the planner classifies has a coverage-strip row for its
    activity — the capital-ships family (capital ship groups) had
    none, so a Sotiyo building capitals never saw its (structurally
    impossible) coverage read."""
    from app.facilities import RIG_FAMILY_COVERAGE
    from app.routes.structures import _COVERAGE_ROWS, _STRIP_FAMILIES

    strip = {f for fams in _STRIP_FAMILIES.values() for f in fams}
    walk = {f for cov in RIG_FAMILY_COVERAGE.values() for f in cov}
    # copy/invention render as the special lab rows, not family rows.
    walk -= {"copy", "invention"}
    assert walk <= strip, sorted(walk - strip)
    # The block fits the deepest read: manufacturing families plus
    # the two lab rows (copy and invention accelerators at differing
    # tiers) for ECs; reaction classes plus reprocessing for
    # refineries.
    deepest = max(
        len(_STRIP_FAMILIES["manufacturing"]) + 2,
        len(_STRIP_FAMILIES["reactions"]) + 1,
    )
    assert _COVERAGE_ROWS >= deepest


@respx.mock
async def test_save_fits_the_rig_set(app, client, db_session):
    """The fitting editor's save: three slot selects land as the
    structure's fitted set in slot order, and the panel renders the
    fitting-window read — the rig labels, the live calibration budget
    (300/400 · 3/3), and the per-family coverage strip (the Thukker
    mapped t1 at lowsec: ships and components −3.8%; drones read 'no
    rig' with the structurally-impossible marker — no XL drone rig
    exists)."""
    await _seed_sotiyo_rigs(db_session)
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await (await _login(client)).post(
            "/structures",
            data=form_for(
                structure_type="sotiyo",
                activities=("manufacturing", "copying", "invention"),
                slot_0="37180",
                slot_1="45548",
                slot_2="37183",
            ),
        )
    assert response.status_code == 303, response.text
    rigs = (
        await db_session.execute(
            select(StructureRig.rig_type_id, StructureRig.position)
            .order_by(StructureRig.position)
        )
    ).all()
    assert rigs == [(37180, 0), (45548, 1), (37183, 2)]

    page = (await (await _login(client)).get("/structures")).text
    # The fit read: hull icon, rig labels, budget.
    assert "types/35827/icon" in page  # the Sotiyo render
    assert "XL-Set Ship Manufacturing Efficiency I" in page
    assert (
        "XL-Set Thukker Structure and Component Manufacturing"
        " Efficiency" in page
    )
    assert "XL-Set Laboratory Optimization I" in page
    assert "300 / 400" in page
    assert "3 / 3 slots" in page
    # The coverage list (the long-form label/value interface): both
    # component families and ships covered at the t1 lowsec value;
    # drones structurally impossible at XL. Each row is
    # <label><value>, so the pairs assert element-by-element.
    import re as re_mod

    assert re_mod.search(
        r'class="coverage-label">ships</span>'
        r'[\s\S]{0,80}?class="coverage-value">−3\.8%</span>', page)
    assert re_mod.search(
        r'class="coverage-label">advanced components</span>'
        r'[\s\S]{0,80}?class="coverage-value">−3\.8%</span>', page)
    assert re_mod.search(
        r'class="coverage-label">capital components</span>'
        r'[\s\S]{0,80}?class="coverage-value">−3\.8%</span>', page)
    assert re_mod.search(
        r'class="coverage-label">drones</span>'
        r'[\s\S]{0,80}?class="coverage-value">no rig</span>', page)
    assert "no drones rig exists at this structure size" in page
    # The lab row reads its decoded TE.
    assert re_mod.search(
        r'class="coverage-label">copying / invention</span>'
        r'[\s\S]{0,80}?class="coverage-value">TE −38\.0%</span>', page)


@respx.mock
async def test_rig_fit_validations(app, client, db_session):
    """The fit rules, enforced server-side against the SDE decode:
    the size class must match the hull (an XL rig never fits an
    Azbel), the calibration budget is hard (three T2 items at 150
    exceed 400), and the same item cannot fill two slots."""
    await _seed_sotiyo_rigs(db_session)
    await seed_rig_item(
        db_session, 46497, "Standup L-Set Reactor Efficiency II",
        me=2.4, te=24.0, calibration=150, security=(None, 1.0, 1.1),
    )
    client = await _login(client)

    # Size mismatch: the XL ship rig on an Azbel.
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await client.post(
            "/structures",
            data=form_for(structure_type="azbel", slot_0="37180"),
        )
    assert response.status_code == 422
    assert "does not fit" in response.text

    # Over budget: three distinct XL T2 items — 3 × 150 = 450 > 400.
    await seed_rig_item(
        db_session, 37181,
        "Standup XL-Set Ship Manufacturing Efficiency II",
        me=2.4, te=24.0, calibration=150,
    )
    await seed_rig_item(
        db_session, 37179,
        "Standup XL-Set Equipment and Consumable Manufacturing Efficiency II",
        me=2.4, te=24.0, calibration=150,
    )
    await seed_rig_item(
        db_session, 43705,
        "Standup XL-Set Structure and Component Manufacturing Efficiency II",
        me=2.4, te=24.0, calibration=150,
    )
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await client.post(
            "/structures",
            data=form_for(
                structure_type="sotiyo",
                slot_0="37181",
                slot_1="37179",
                slot_2="43705",
            ),
        )
    assert response.status_code == 422
    assert "450 calibration" in response.text

    # The same item twice (two different slots): the dedup rule.
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await client.post(
            "/structures",
            data=form_for(structure_type="sotiyo", slot_0="37180", slot_1="37180"),
        )
    assert response.status_code == 422
    assert "fitted twice" in response.text

    # A valid Tatara fit with the T2 reactor rig saves within budget.
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await client.post(
            "/structures",
            data=form_for(
                structure_type="tatara",
                activities=("reactions",),
                slot_0="46497",
            ),
        )
    assert response.status_code == 303, response.text


async def test_refit_replaces_the_rig_set(app, client, db_session):
    """Editing a fitted structure replaces the whole set: the old rows
    go, the new slots land in order, and an emptied slot count drops."""
    await _seed_sotiyo_rigs(db_session)
    structure = await seed_structure(
        db_session, name="Amamake - Police Weapons Facility",
        structure_type="sotiyo",
    )
    db_session.add_all([
        StructureRig(structure_id=structure.id, rig_type_id=37180, position=0),
        StructureRig(structure_id=structure.id, rig_type_id=45548, position=1),
        StructureRig(structure_id=structure.id, rig_type_id=37183, position=2),
    ])
    await db_session.commit()

    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await (await _login(client)).post(
            "/structures",
            data=form_for(
                structure,
                structure_type="sotiyo",
                slot_0="37180",
                slot_1="45548",
            ),
        )
    assert response.status_code == 303, response.text
    rigs = (
        await db_session.execute(
            select(StructureRig.rig_type_id, StructureRig.position)
            .order_by(StructureRig.position)
        )
    ).all()
    assert rigs == [(37180, 0), (45548, 1)]


@respx.mock
async def test_tax_dials_and_offices_save(app, client, db_session):
    """The tax-dial and offices fields save (#436's tax-granularity
    rounds): the keyed percent inputs land as structure_taxes rows
    (empty = unset, the registration-rate fallback), the offices
    rate lands as the record-only ISK/month column, and the edit
    dialog echoes both back."""
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await (await _login(client)).post(
            "/structures",
            data=form_for(
                structure_type="sotiyo",
                activities=("manufacturing",),
                tax_dial_mfg_capitals="1.5%",
                tax_dial_me_research="1",
                tax_dial_te_research="",
                office_rate="25000000",
            ),
        )
    assert response.status_code == 303, response.text
    structure = (
        await db_session.execute(select(Structure))
    ).scalar_one()
    dials = {
        row.tax_key: row.tax_rate
        for row in (
            await db_session.execute(select(StructureTax))
        ).scalars()
    }
    assert dials["mfg_capitals"] == pytest.approx(0.015)
    assert dials["me_research"] == pytest.approx(0.01)
    assert dials["te_research"] is None  # empty = unset
    assert structure.office_rate == pytest.approx(25_000_000)

    # The edit dialog echoes the values back.
    form = await (await _login(client)).get(
        "/structures", params={"structure": structure.id, "form": "edit"}
    )
    assert 'value="1.5"' in form.text
    assert 'value="1"' in form.text
    assert 'value="25000000"' in form.text


@respx.mock
async def test_the_raitaru_reprocessing_path(app, client, db_session):
    """The 2026-12-20 owner find, end to end: the Reprocessing
    Facility service fits ENGINEERING COMPLEXES (Eram - Forge's
    Raitaru has one installed). The selector offers it on a Raitaru,
    the save accepts a refining registration with the service fitted
    (and rejects it without), the EC joins the Ore tab's refinery
    list with NO hull yield bonus (only the refineries carry the
    +2%/+5.5% trait), and the grading-processor rig bills its tier.
    """
    import re as re_mod

    client = await _login(client)
    # The edit dialog on a Raitaru offers the Reprocessing Facility.
    page = await client.get(
        "/structures", params={"structure": (await seed_structure(
            db_session, name="Eram - Forge", structure_type="raitaru",
        )).id, "form": "edit"}
    )
    options = re_mod.findall(
        r'<label class="form-check service-option" data-hulls="([^"]+)">'
        r'[\s\S]{0,120}?name="service_(\d+)"', page.text
    )
    hulls_by_service = {service: hulls for hulls, service in options}
    assert "35899" in hulls_by_service, "the Reprocessing Facility option is missing"
    assert "raitaru" in hulls_by_service["35899"]

    # A refining registration without the service: rejected.
    with respx.mock:
        respx.get("https://esi.test/latest/universe/systems/30004482/").respond(
            json=AMAMAKE
        )
        response = await client.post(
            "/structures",
            data=form_for(
                structure_type="raitaru", activities=("refining",),
            ),
        )
    assert response.status_code == 422
    assert "Reprocessing Facility" in response.text

    # With the service: accepted, and the structure reads as a
    # refinery — no hull bonus (the EC reads 0 beside the Athanor's
    # +2%), rig tier from the fitted grading processor.
    structure = await seed_structure(
        db_session, name="Eram - Forge", structure_type="raitaru",
        system_id=30004482, system_name="Amamake", security_class="low",
    )
    await seed_rig_item(
        db_session, 46633, "Standup M-Set Asteroid Ore Grading Processor I",
    )
    db_session.add_all([
        StructureService(
            structure_id=structure.id, service_type_id=35899, position=0
        ),
        StructureRig(structure_id=structure.id, rig_type_id=46633, position=0),
        StructureRegistration(
            structure_id=structure.id, activity="refining", is_default=True
        ),
    ])
    await db_session.commit()

    from app.facilities import default_refinery, refinery_rows

    refineries = {row.name: row for row in await refinery_rows(db_session)}
    eram = refineries["Eram - Forge"]
    assert eram.structure_type == "raitaru"
    assert eram.refinery_rig == "t1"
    assert (await default_refinery(db_session)).name == "Eram - Forge"

    from app.refinery import refine_rate

    rate = refine_rate(
        reprocessing=5, efficiency=5, ore_skill=4, rig="t1",
        implant="none", security="low", structure_type="raitaru",
    )
    station_rate = refine_rate(
        reprocessing=5, efficiency=5, ore_skill=4, rig="none",
        implant="none", security="high", structure_type="station",
    )
    athanor_rate = refine_rate(
        reprocessing=5, efficiency=5, ore_skill=4, rig="t1",
        implant="none", security="low", structure_type="athanor",
    )
    # The EC reads above the station (rig + security scaling) and
    # below the Athanor (no hull bonus).
    assert station_rate < rate < athanor_rate


@respx.mock
async def test_the_grid_filter(app, client, db_session):
    """The grid filter (the #399/#402 pattern): three selects over the
    registry's own census — system, type, activity — riding query
    params when present, remembered in the session otherwise, with
    unknown or stale values self-healing to All. The 2026-12-20 owner
    ask (a dozen structures across seven systems needed narrowing)."""
    client = await _login(client)
    amamake = await seed_structure(db_session, name="A - Amamake EC",
                                   structure_type="azbel")
    hek = await seed_structure(db_session, name="B - Hek Raitaru",
                               structure_type="raitaru",
                               system_id=30002053, system_name="Hek",
                               security_class="high")
    db_session.add_all([
        StructureRegistration(structure_id=amamake.id,
                              activity="manufacturing", is_default=True),
        StructureRegistration(structure_id=hek.id, activity="copying"),
    ])
    await db_session.commit()

    # Unfiltered: both panels, the census in the options.
    page = await client.get("/structures")
    assert "A - Amamake EC" in page.text and "B - Hek Raitaru" in page.text
    assert "All systems (2)" in page.text
    assert "Amamake (1)" in page.text and "Hek (1)" in page.text
    assert "Azbel (large EC) (1)" in page.text
    assert "Manufacturing (1)" in page.text and "Copying (1)" in page.text
    assert "clear filters" not in page.text

    # A system filter narrows the grid; the session remembers it.
    page = await client.get("/structures", params={"system": amamake.system_id})
    assert "A - Amamake EC" in page.text
    assert "B - Hek Raitaru" not in page.text
    assert "clear filters" in page.text
    page = await client.get("/structures")  # no params: session restores
    assert "B - Hek Raitaru" not in page.text

    # An explicit empty param clears (present-as-empty beats session).
    page = await client.get("/structures", params={"system": ""})
    assert "B - Hek Raitaru" in page.text

    # A type filter; combined with system.
    page = await client.get("/structures", params={"type": "raitaru"})
    assert "B - Hek Raitaru" in page.text
    assert "A - Amamake EC" not in page.text
    page = await client.get(
        "/structures",
        params={"system": amamake.system_id, "type": "raitaru"},
    )
    assert "No structures match the current filters" in page.text
    assert "clear all filters" in page.text

    # The activity filter keeps structures registered for it — with
    # the other dimensions explicitly emptied (each dimension
    # remembers in the session independently, so an absent param
    # restores its last value; the explicit empty is the "All").
    page = await client.get(
        "/structures",
        params={"system": "", "type": "", "activity": "copying"},
    )
    assert "B - Hek Raitaru" in page.text
    assert "A - Amamake EC" not in page.text

    # Unknown values self-heal to All (and store "all" back).
    page = await client.get(
        "/structures", params={"system": "999999", "type": "", "activity": ""}
    )
    assert "A - Amamake EC" in page.text and "B - Hek Raitaru" in page.text
    page = await client.get("/structures")
    assert "A - Amamake EC" in page.text and "B - Hek Raitaru" in page.text


@respx.mock
async def test_unfitted_panel_reads_the_empty_fit(app, client, db_session):
    """An unfitted structure renders the empty fitting window — three
    dashed slots, a 0/400 budget — and its registrations still read
    (the coverage strip names every walk family 'no rig', the
    not-fitted marker, never the impossible one — the L-sized hull
    CAN fit ship and drone rigs, they just aren't)."""
    await seed_rig_item(
        db_session, 37166,
        "Standup L-Set Basic Large Ship Manufacturing Efficiency I",
    )
    await seed_rig_item(
        db_session, 43712,
        "Standup L-Set Drone and Fighter Manufacturing Efficiency I",
    )
    structure = await seed_structure(db_session)
    db_session.add(
        StructureRegistration(structure_id=structure.id, activity="manufacturing")
    )
    await db_session.commit()

    page = (await (await _login(client)).get("/structures")).text
    assert "0 / 400" in page
    assert "0 / 3 slots" in page
    assert "no service modules" in page
    assert "no covering rig fitted" in page
    # The impossible marker never reads for a hull that CAN fit a rig.
    assert "no drones rig exists" not in page
