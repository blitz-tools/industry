"""Asset sync tests: multi-page snapshot pull, container-chain parent
resolution, universe resolution inside the sync, outcome recording
(reauth / no-scope / error), replace semantics, and the never-raising
background tick."""

from datetime import UTC, timedelta

import httpx
import respx
from sqlalchemy import select

from app.db import utc_now
from app.esi.assets import (
    KIND_CHAR_JOBS,
    jobs_sync_tick,
    sync_all_characters,
    sync_tick,
)
from app.esi.client import ESIClient
from app.esi.universe import UniverseResolver
from app.models import (
    Asset,
    AssetSync,
    Character,
    DataSync,
    IndustryJob,
    UniverseCategory,
    UniverseGroup,
    UniverseLocation,
    UniverseRegion,
    UniverseType,
)
from tests.conftest import TEST_SETTINGS

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"
STATION_URL = "https://esi.test/latest/universe/stations/60003743/"
SYSTEM_URL = "https://esi.test/latest/universe/systems/30000142/"
CONSTELLATION_URL = "https://esi.test/latest/universe/constellations/20000020/"
REGION_URL = "https://esi.test/latest/universe/regions/10000016/"
TYPE_1230_URL = "https://esi.test/latest/universe/types/1230/"
TYPE_1231_URL = "https://esi.test/latest/universe/types/1231/"
GROUP_18_URL = "https://esi.test/latest/universe/groups/18/"
GROUP_26_URL = "https://esi.test/latest/universe/groups/26/"
CATEGORY_4_URL = "https://esi.test/latest/universe/categories/4/"
CATEGORY_6_URL = "https://esi.test/latest/universe/categories/6/"

PAST_EXPIRES = "Thu, 01 Jan 2026 00:00:00 GMT"
FUTURE_EXPIRES = "Wed, 31 Dec 2031 00:00:00 GMT"

WITH_ASSETS = "publicData esi-wallet.read_character_wallet.v1 esi-assets.read_assets.v1"

STATION_ID = 60003743
CONTAINER_ITEM_ID = 3


def _make_esi(app, db_session) -> ESIClient:
    return ESIClient(
        app.state.http,
        TEST_SETTINGS,
        db_session,
        clock=app.state.esi_clock,
        limiter=app.state.esi_limiter,
        jitter=lambda: 0.0,
    )


def _make_resolver(db_session, esi) -> UniverseResolver:
    return UniverseResolver(db_session, esi, settings=TEST_SETTINGS)


async def _seed_character(
    db_session,
    character_id: int = 1234,
    name: str = "Test Pilot",
    scopes: str = WITH_ASSETS,
    fresh_token: bool = True,
) -> Character:
    character = Character(
        character_id=character_id,
        name=name,
        owner_hash=f"owner-{character_id}",
        scopes=scopes,
        access_token=f"tok-{character_id}",
        access_token_expires_at=utc_now()
        + (timedelta(minutes=30) if fresh_token else -timedelta(minutes=5)),
        refresh_token=f"R-{character_id}",
    )
    db_session.add(character)
    await db_session.commit()
    return character


def _assets_url(character_id: int) -> str:
    return f"https://esi.test/latest/characters/{character_id}/assets/"


def _mock_assets(character_id: int, pages: list[list[dict]], **extra_headers):
    return respx.get(_assets_url(character_id)).mock(
        side_effect=[
            httpx.Response(
                200,
                json=page,
                headers={"X-Pages": str(len(pages)), **extra_headers},
            )
            for page in pages
        ]
    )


def _mock_universe() -> None:
    respx.get(STATION_URL).respond(
        json={"name": "Jita IV - Moon 4 - Caldari Navy Assembly Plant",
              "system_id": 30000142}
    )
    respx.get(SYSTEM_URL).respond(json={"name": "Jita", "constellation_id": 20000020})
    respx.get(CONSTELLATION_URL).respond(json={"region_id": 10000016})
    respx.get(REGION_URL).respond(json={"name": "The Forge"})
    respx.get(TYPE_1230_URL).respond(
        json={"name": "Veldspar", "volume": 0.1, "group_id": 18}
    )
    respx.get(TYPE_1231_URL).respond(
        json={"name": "Iteron Mark V", "volume": 24500.0, "group_id": 26}
    )
    respx.get(GROUP_18_URL).respond(
        json={"name": "Mineral", "category_id": 4}
    )
    respx.get(GROUP_26_URL).respond(
        json={"name": "Industrial", "category_id": 6}
    )
    respx.get(CATEGORY_4_URL).respond(json={"name": "Material"})
    respx.get(CATEGORY_6_URL).respond(json={"name": "Ship"})
    # The per-character pass ends with the wallet kind (2026-12-12):
    # public sheet, its corporation, then the balance. WITH_ASSETS
    # carries the wallet scope, so every full-pass test needs these.
    respx.get("https://esi.test/latest/characters/1234/").respond(
        json={"corporation_id": 98000001}
    )
    respx.get("https://esi.test/latest/corporations/98000001/").respond(
        json={"name": "Federal Freight"}
    )
    respx.get("https://esi.test/latest/characters/1234/wallet/").respond(json=10.0)


def _hangar_item(item_id: int, type_id: int, quantity: int = 1) -> dict:
    return {
        "item_id": item_id,
        "type_id": type_id,
        "quantity": quantity,
        "location_id": STATION_ID,
        "location_flag": "Hangar",
        "location_type": "station",
        "is_singleton": False,
    }


@respx.mock
async def test_sync_pulls_pages_resolves_parents_and_universe(app, db_session):
    character = await _seed_character(db_session)
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    _mock_assets(
        character.character_id,
        [
            [_hangar_item(1, 1230, 500), _hangar_item(2, 1231)],
            # A container ship in the station, and an item inside it.
            [
                _hangar_item(CONTAINER_ITEM_ID, 1231),
                {
                    **_hangar_item(4, 1230, 50),
                    "location_id": CONTAINER_ITEM_ID,
                    "location_type": "item",
                    "location_flag": "Cargo",
                },
            ],
        ],
    )
    _mock_universe()

    outcomes = await sync_all_characters(db_session, esi, [character], resolver=resolver)

    assert outcomes[0].status == "synced"
    assert outcomes[0].item_count == 4

    rows = {
        row.item_id: row
        for row in (await db_session.execute(select(Asset))).scalars()
    }
    assert set(rows) == {1, 2, CONTAINER_ITEM_ID, 4}
    # Everything rolls up to the station, including the container's contents.
    assert all(row.parent_location_id == STATION_ID for row in rows.values())
    assert rows[4].location_id == CONTAINER_ITEM_ID  # raw location preserved

    # Universe resolution ran inside the sync.
    assert (await db_session.get(UniverseType, 1230)).name == "Veldspar"
    station = await db_session.get(UniverseLocation, STATION_ID)
    assert station.system_id == 30000142
    assert (await db_session.get(UniverseRegion, 10000016)).name == "The Forge"
    # Groups and their categories resolve too (they drive the type filter).
    assert (await db_session.get(UniverseGroup, 18)).name == "Mineral"
    assert (await db_session.get(UniverseCategory, 4)).name == "Material"
    assert (await db_session.get(UniverseCategory, 6)).name == "Ship"

    sync_row = await db_session.get(AssetSync, ("character", character.character_id))
    assert sync_row.status == "ok"


@respx.mock
async def test_sync_backfills_groups_for_stored_types(app, db_session):
    """Types resolved before groups existed still get their category: the
    group ids are read from stored UniverseType rows, not just fresh
    fetches."""
    character = await _seed_character(db_session)
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    db_session.add(
        UniverseType(type_id=1230, name="Veldspar", volume=0.1, group_id=18)
    )
    await db_session.commit()
    _mock_assets(character.character_id, [[_hangar_item(1, 1230, 500)]])
    _mock_universe()  # type fetch skipped (stored); group still fetched

    outcomes = await sync_all_characters(db_session, esi, [character], resolver=resolver)

    assert outcomes[0].status == "synced"
    group = await db_session.get(UniverseGroup, 18)
    assert group.name == "Mineral" and group.category_id == 4
    assert (await db_session.get(UniverseCategory, 4)).name == "Material"


@respx.mock
async def test_resync_replaces_snapshot(app, db_session):
    character = await _seed_character(db_session)
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    _mock_universe()
    # First sync: one page holding item 1. Second sync (cache expired): the
    # snapshot has changed — item 1 is gone, item 2 arrived.
    route = respx.get(_assets_url(character.character_id)).mock(
        side_effect=[
            httpx.Response(
                200, json=[_hangar_item(1, 1230, 500)], headers={"X-Pages": "1"}
            ),
            httpx.Response(
                200, json=[_hangar_item(2, 1231)], headers={"X-Pages": "1"}
            ),
        ]
    )

    await sync_all_characters(db_session, esi, [character], resolver=resolver)
    await sync_all_characters(db_session, esi, [character], resolver=resolver)

    assert route.call_count == 2
    rows = {
        row.item_id for row in (await db_session.execute(select(Asset))).scalars()
    }
    assert rows == {2}


@respx.mock
async def test_fresh_window_resync_is_zero_http(app, db_session):
    """ESI's Expires window is compliance, not optimization: a repeat sync
    within it makes no requests at all (X-Pages survives via the cache)."""
    character = await _seed_character(db_session)
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    _mock_universe()
    route = _mock_assets(
        character.character_id,
        [[_hangar_item(1, 1230, 500)], [_hangar_item(2, 1231)]],
        Expires=FUTURE_EXPIRES,
    )

    await sync_all_characters(db_session, esi, [character], resolver=resolver)
    await sync_all_characters(db_session, esi, [character], resolver=resolver)

    assert route.call_count == 2  # exactly the first pass's two pages


@respx.mock
async def test_reauth_recorded_snapshot_and_siblings_retained(app, db_session):
    expired = await _seed_character(db_session, 1234, "Alpha Pilot", fresh_token=False)
    healthy = await _seed_character(db_session, 5678, "Bravo Pilot")
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    respx.post(SSO_TOKEN_URL).respond(
        status_code=400, json={"error": "invalid_grant"}
    )
    _mock_universe()
    bravo_route = _mock_assets(healthy.character_id, [[_hangar_item(9, 1230, 10)]])
    # The healthy character's wallet kind (same pass, 2026-12-12).
    respx.get("https://esi.test/latest/characters/5678/").respond(
        json={"corporation_id": 98000001}
    )
    respx.get("https://esi.test/latest/characters/5678/wallet/").respond(json=5.0)

    outcomes = await sync_all_characters(
        db_session, esi, [expired, healthy], resolver=resolver
    )

    # Each character's first outcome is its assets kind (the pass syncs
    # blueprints, skills, and jobs after — all reauth-skipped here).
    by_id = {}
    for outcome in outcomes:
        by_id.setdefault(outcome.owner_id, outcome)
    assert by_id[1234].status == "reauth"
    assert by_id[5678].status == "synced"
    assert bravo_route.call_count == 1

    owner_ids = {
        row.owner_id for row in (await db_session.execute(select(Asset))).scalars()
    }
    assert owner_ids == {5678}

    alpha_sync = await db_session.get(AssetSync, ("character", 1234))
    assert alpha_sync.status == "reauth"


@respx.mock
async def test_no_scope_character_is_skipped(app, db_session):
    character = await _seed_character(db_session, scopes="publicData")
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    route = _mock_assets(character.character_id, [[_hangar_item(1, 1230)]])

    outcomes = await sync_all_characters(db_session, esi, [character], resolver=resolver)

    assert outcomes[0].status == "no-scope"
    assert route.call_count == 0  # a scopeless call is a guaranteed 403
    sync_row = await db_session.get(AssetSync, ("character", 1234))
    assert sync_row.status == "no-scope"
    assert (await db_session.execute(select(Asset))).scalars().first() is None


@respx.mock
async def test_container_cycle_terminates(app, db_session):
    character = await _seed_character(db_session)
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    _mock_universe()
    # Two containers referencing each other; the walk must not hang.
    _mock_assets(
        character.character_id,
        [
            [
                {
                    **_hangar_item(10, 1231),
                    "location_id": 11,
                    "location_type": "item",
                },
                {
                    **_hangar_item(11, 1231),
                    "location_id": 10,
                    "location_type": "item",
                },
            ]
        ],
    )

    outcomes = await sync_all_characters(db_session, esi, [character], resolver=resolver)

    assert outcomes[0].status == "synced"
    rows = list((await db_session.execute(select(Asset))).scalars())
    assert len(rows) == 2
    assert {row.parent_location_id for row in rows} == {10, 11}


@respx.mock
async def test_sync_tick_survives_esi_failure(app, db_session):
    """The background loop must never die: a hard ESI error is recorded,
    not raised."""
    character = await _seed_character(db_session)
    respx.get(_assets_url(character.character_id)).respond(
        status_code=500, json="esi broke"
    )

    await sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)

    sync_row = await db_session.get(AssetSync, ("character", 1234))
    assert sync_row is not None
    assert sync_row.status == "error"
    assert "500" in sync_row.detail


# --- The jobs fast path (#338) -------------------------------------------------------


WITH_JOBS = "publicData esi-industry.read_character_jobs.v1"


def _job_row(job_id: int, **overrides) -> dict:
    row = {
        "job_id": job_id,
        "installer_id": 1234,
        "activity_id": 1,
        "blueprint_type_id": 1230,
        "runs": 10,
        "successful_runs": None,
        "status": "active",
        "start_date": "2026-12-14T12:00:00Z",
        "end_date": "2026-12-15T12:00:00Z",
        "completed_date": None,
        "station_id": STATION_ID,
    }
    row.update(overrides)
    return row


def _mock_jobs(character_id: int, jobs: list[dict]):
    return respx.get(
        f"https://esi.test/latest/characters/{character_id}/industry/jobs/",
        params={"include_completed": "true"},
    ).respond(json=jobs, headers={"X-Pages": "1"})


@respx.mock
async def test_jobs_only_pass_narrows_the_kinds(app, db_session):
    """#338: `kinds` narrows the character pass to char-jobs — the
    fast path's mechanism. Only the jobs route is mocked, so any other
    kind's fetch raises respx's no-route error: the narrowing proves
    itself by construction. The jobs rows land with the completed
    history parsed, and no other kind records anything."""
    character = await _seed_character(db_session, scopes=WITH_JOBS)
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    _mock_jobs(
        character.character_id,
        [
            _job_row(1),
            _job_row(
                2,
                status="delivered",
                successful_runs=10,
                completed_date="2026-12-14T13:00:00Z",
            ),
        ],
    )

    outcomes = await sync_all_characters(
        db_session, esi, [character], resolver=resolver, kinds=(KIND_CHAR_JOBS,)
    )

    assert [outcome.status for outcome in outcomes] == ["synced"]
    jobs = (await db_session.execute(select(IndustryJob))).scalars().all()
    assert sorted(job.job_id for job in jobs) == [1, 2]
    delivered = next(job for job in jobs if job.job_id == 2)
    assert delivered.completed_date is not None
    sync = await db_session.get(DataSync, ("char-jobs", "character", 1234))
    assert sync.status == "ok"
    # The heavyweight kinds never ran: no AssetSync row, and char-jobs
    # is the only character data_syncs row.
    assert await db_session.get(AssetSync, ("character", 1234)) is None
    kinds_ran = set(
        (
            await db_session.execute(
                select(DataSync.kind).where(DataSync.owner_type == "character")
            )
        ).scalars()
    )
    assert kinds_ran == {"char-jobs"}


@respx.mock
async def test_jobs_sync_tick_runs_the_fast_path(app, db_session):
    """The #338 tick: char-jobs (+ corp-jobs when a main is selected)
    on its own session, every other kind untouched. No main is seeded
    here, so the corporation half reads None — the character half
    alone proves the tick; only the jobs route is mocked."""
    character = await _seed_character(db_session, scopes=WITH_JOBS)
    _mock_jobs(character.character_id, [_job_row(7)])

    await jobs_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)

    jobs = (await db_session.execute(select(IndustryJob))).scalars().all()
    assert [job.job_id for job in jobs] == [7]
    sync = await db_session.get(DataSync, ("char-jobs", "character", 1234))
    assert sync.status == "ok"
    assert await db_session.get(AssetSync, ("character", 1234)) is None


@respx.mock
async def test_jobs_sync_tick_survives_esi_failure(app, db_session):
    """The fast loop shares the never-raise contract: a hard ESI error
    is recorded on the jobs kind, the tick returns."""
    character = await _seed_character(db_session, scopes=WITH_JOBS)
    respx.get(
        f"https://esi.test/latest/characters/{character.character_id}/industry/jobs/",
        params={"include_completed": "true"},
    ).respond(status_code=500, json="esi broke")

    await jobs_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)

    sync = await db_session.get(DataSync, ("char-jobs", "character", 1234))
    assert sync.status == "error"
    assert "500" in sync.detail


@respx.mock
async def test_dangling_item_location_resolves_as_structure(app, db_session):
    """Structure-hangar contents can arrive with location_type "item"
    naming the structure itself — an id that is never an asset row, so no
    snapshot hop exists. The sync resolves the dangling id like any
    untyped location id (see UniverseResolver.resolve_location_ids), so
    the structure names on the assets and blueprints pages instead of
    reading "Location #id"."""
    structure_id = 1022167642188
    character = await _seed_character(
        db_session, scopes=f"{WITH_ASSETS} esi-universe.read_structures.v1"
    )
    esi = _make_esi(app, db_session)
    resolver = _make_resolver(db_session, esi)
    _mock_universe()
    respx.get(
        f"https://esi.test/latest/universe/structures/{structure_id}/"
    ).respond(json={"name": "Amamake - Fort Amamake", "solar_system_id": 30002537})
    respx.get("https://esi.test/latest/universe/systems/30002537/").respond(
        json={"name": "Amamake", "constellation_id": 20000020}
    )
    _mock_assets(
        character.character_id,
        [
            [
                {
                    "item_id": 50,
                    "type_id": 1230,
                    "quantity": 10,
                    "location_id": structure_id,
                    "location_flag": "Hangar",
                    "location_type": "item",  # the ESI quirk under test
                    "is_singleton": False,
                }
            ]
        ],
    )

    await sync_all_characters(db_session, esi, [character], resolver=resolver)

    location = await db_session.get(UniverseLocation, structure_id)
    assert location is not None
    assert location.name == "Amamake - Fort Amamake"
    assert location.system_id == 30002537
    # The asset row keeps its raw location (there is no hop); the panel
    # names through the resolved location row.
    asset = (await db_session.execute(select(Asset))).scalars().one()
    assert asset.parent_location_id == structure_id


@respx.mock
async def test_jobs_sync_tick_claims_and_activates(app, db_session):
    """The plan-12 find (2026-12-26): the observation drives its
    consumer — the tick's tail correlates the freshly synced job and
    activates a never-activated draft on the spot, never a full
    materialization tick later. The claim and the activation land in
    the same tick as the sync."""
    import json as _json
    from datetime import datetime

    from app.models import BuildPlan, BuildPlanJob, BuildPlanNode

    character = await _seed_character(db_session, scopes=WITH_JOBS)
    _mock_jobs(character.character_id, [_job_row(7)])
    plan = BuildPlan(
        name="Fast-path plan",
        target_type_id=1230,
        target_name="Test Product",
        units=10,
        status="draft",
        corporation_id=None,
        participants_json=_json.dumps([]),
        facilities_json="{}",
        source_query="",
        cycles_json="[]",
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    db_session.add(plan)
    await db_session.flush()
    db_session.add(
        BuildPlanNode(
            plan_id=plan.id,
            phase=1,
            type_id=1230,
            name="Test Node",
            qty=10,
            runs=10,
            jobs=1,
            activity_id=1,
            blueprint_type_id=1230,
            products_per_run=1,
            me=0,
            te=0,
            materials_json=_json.dumps([]),
            job_seconds=1800.0,
            total_seconds=1800.0,
            install_json="{}",
            skills_json="[]",
        )
    )
    await db_session.commit()

    await jobs_sync_tick(app.state.session_factory, app.state.http, TEST_SETTINGS)

    # The claim and the activation: the same tick as the sync.
    claim = (await db_session.execute(select(BuildPlanJob))).scalar_one()
    assert claim.plan_id == plan.id and claim.job_id == 7
    fresh = (
        await db_session.execute(
            select(BuildPlan)
            .where(BuildPlan.id == plan.id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert fresh.status == "active" and fresh.activated_at is not None
