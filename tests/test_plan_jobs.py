"""The jobs-across-plans view (owner direction 2026-12-25, the plan-9
R.A.M. investigation's follow-on): every synced job with where it
syncs — its stored claim or its unclaimed state — and the candidate
plans that could have matched, each with the gate that kept the claim.
The pure twin of the correlation walk that reports instead of
deciding, and the route that renders it."""

from datetime import timedelta

import pytest
import respx
from sqlalchemy import select

from app.db import utc_now
from app.models import BuildPlan, BuildPlanJob, BuildPlanNode, IndustryJob
from app.plans import (
    JobClaim,
    PlanNodeRef,
    PlanRef,
    job_sync_rows,
    refresh_job_claims,
)
from tests.conftest import token_response
from tests.test_planner_plan import MAIN, planner_db  # noqa: F401 (fixture)

SSO_TOKEN_URL = "https://sso.test/v2/oauth/token"

TYPHOON = 644
TYPHOON_BP = 998
TRITANIUM = 34


def _job(job_id, *, blueprint=TYPHOON_BP, activity=1, status="active",
         start=None, station=60003760):
    return IndustryJob(
        owner_type="corporation",
        owner_id=98000001,
        job_id=job_id,
        installer_id=MAIN,
        activity_id=activity,
        blueprint_type_id=blueprint,
        runs=1,
        status=status,
        start_date=start or utc_now(),
        end_date=None,
        station_id=station,
    )


def _plan_ref(plan_id, created_at, nodes, status=""):
    return PlanRef(
        plan_id=plan_id,
        created_at=created_at,
        nodes=tuple(nodes),
        status=status,
    )


def _node_ref(node_id, blueprint=TYPHOON_BP, activity=1, location=None):
    return PlanNodeRef(
        node_id=node_id,
        phase=1,
        blueprint_type_id=blueprint,
        activity_id=activity,
        facility_location_id=location,
    )


def test_job_sync_rows_report_the_gates():
    """The pure read: a claimed job carries its claim plus the other
    matching plan gated 'claimed' (the one-claim rule); an unclaimed
    job's candidates gate on the export-date alignment and the pinned
    facility; a job nothing could match carries no candidates; the
    invariant case (every gate passing, no claim) reads as an empty
    gate — the loud flag."""
    now = utc_now()
    old_plan = _plan_ref(3, now - timedelta(days=10), [_node_ref(31)])
    new_plan = _plan_ref(9, now, [_node_ref(91)])
    elsewhere_plan = _plan_ref(
        11, now - timedelta(days=20), [_node_ref(111, location=999)]
    )
    plans = [old_plan, new_plan, elsewhere_plan]

    # A claimed job: the walk gives it to the oldest plan; the newer
    # plan's matching node gates 'claimed'.
    claimed_job = _job(1, start=now)
    claims = {
        ("corporation", 98000001, 1): JobClaim(
            plan_id=3, node_id=31, owner_type="corporation",
            owner_id=98000001, job_id=1,
        )
    }
    rows = {
        (r.owner_type, r.owner_id, r.job_id): r
        for r in job_sync_rows(plans, [claimed_job], claims)
    }
    row = rows[("corporation", 98000001, 1)]
    assert row.claim is not None and row.claim.plan_id == 3
    gates = {(c.plan_id, c.node_id): c.gate for c in row.candidates}
    assert gates == {
        (3, 31): "claim",
        (9, 91): "claimed",
        (11, 111): "location",
    }

    # An unclaimed job predating the newest plan: the date gate.
    early_job = _job(2, start=now - timedelta(days=5))
    rows = {
        (r.owner_type, r.owner_id, r.job_id): r
        for r in job_sync_rows(plans, [early_job], {})
    }
    row = rows[("corporation", 98000001, 2)]
    assert row.claim is None
    gates = {(c.plan_id, c.node_id): c.gate for c in row.candidates}
    assert gates == {
        (3, 31): "",  # the invariant: every gate passes, no claim
        (9, 91): "date",
        (11, 111): "location",
    }

    # A location-mismatched job: the facility gate (loose nodes — no
    # pinned location — match anywhere, so only node 111 gates).
    far_job = _job(3, start=now, station=555555)
    rows = {
        (r.owner_type, r.owner_id, r.job_id): r
        for r in job_sync_rows(plans, [far_job], {})
    }
    row = rows[("corporation", 98000001, 3)]
    gates = {(c.plan_id, c.node_id): c.gate for c in row.candidates}
    assert gates == {
        (3, 31): "",
        (9, 91): "",
        (11, 111): "location",
    }

    # A job nothing matches: no candidates.
    alien_job = _job(4, blueprint=42)
    rows = {
        (r.owner_type, r.owner_id, r.job_id): r
        for r in job_sync_rows(plans, [alien_job], {})
    }
    assert rows[("corporation", 98000001, 4)].candidates == ()

    # A TERMINAL plan's delivered work reads as that effort's own —
    # the gate is "terminal", never the invariant flag or a miss.
    done_plan = _plan_ref(
        7,
        now - timedelta(days=30),
        [_node_ref(71)],
        status="sales",
    )
    plans = [*plans, done_plan]
    rows = {
        (r.owner_type, r.owner_id, r.job_id): r
        for r in job_sync_rows(plans, [early_job], {})
    }
    row = rows[("corporation", 98000001, 2)]
    gates = {(c.plan_id, c.node_id): c.gate for c in row.candidates}
    assert gates[(7, 71)] == "terminal"

    # Terminal statuses never read.
    cancelled = _job(5, status="cancelled")
    assert job_sync_rows(plans, [cancelled], {}) == []


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_the_jobs_page_renders_the_syncs(client, db_session):
    """End to end: two plans building the same blueprint — the older
    plan claims the job; the page names the claim, the gated
    candidate on the newer plan, and the R.A.M.-style unclaimed
    research job (an activity no plan node carries) reading 'No plan
    builds this'."""
    import json

    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    from urllib.parse import parse_qs, urlparse

    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})

    now = utc_now()
    old_plan = BuildPlan(
        name="Old Plan", target_type_id=TYPHOON, target_name="Typhoon",
        units=1, status="active", corporation_id=98000001,
        participants_json=json.dumps([{"character_id": MAIN, "name": "Test Pilot"}]),
        facilities_json=json.dumps({}), source_query="", cycles_json="[]",
        created_at=now - timedelta(days=5),
        activated_at=now - timedelta(days=4),
    )
    new_plan = BuildPlan(
        name="New Plan", target_type_id=TYPHOON, target_name="Typhoon",
        units=1, status="active", corporation_id=98000001,
        participants_json=json.dumps([{"character_id": MAIN, "name": "Test Pilot"}]),
        facilities_json=json.dumps({}), source_query="", cycles_json="[]",
        created_at=now - timedelta(days=3),
        activated_at=now - timedelta(days=2),
    )
    done_plan = BuildPlan(
        name="Done Plan", target_type_id=TYPHOON, target_name="Typhoon",
        units=1, status="sales", corporation_id=98000001,
        participants_json=json.dumps([{"character_id": MAIN, "name": "Test Pilot"}]),
        facilities_json=json.dumps({}), source_query="", cycles_json="[]",
        created_at=now - timedelta(days=20),
        activated_at=now - timedelta(days=19),
        completed_at=now - timedelta(days=6),
    )
    db_session.add_all([old_plan, new_plan, done_plan])
    await db_session.flush()
    install_json = json.dumps(
        {"total": None, "base_value": None, "system_index": None,
         "priced_types": 0, "missing_types": 0}
    )
    def _node(plan_id):
        return BuildPlanNode(
            plan_id=plan_id, phase=1, type_id=TYPHOON, name="Typhoon",
            qty=1, runs=1, jobs=1, activity_id=1,
            blueprint_type_id=TYPHOON_BP, products_per_run=1,
            is_target=True, me=0, te=0, job_seconds=3600, total_seconds=3600,
            install_json=install_json, skills_json="[]",
            materials_json=json.dumps(
                [{"type_id": TRITANIUM, "required_qty": 100, "name": "Tritanium"}]
            ),
            sourcing="build",
        )
    node_a = _node(old_plan.id)
    node_b = _node(new_plan.id)
    node_c = _node(done_plan.id)
    db_session.add_all([node_a, node_b, node_c])
    await db_session.flush()
    # The stored claim: the older plan holds the job.
    db_session.add(
        IndustryJob(
            owner_type="corporation", owner_id=98000001, job_id=77,
            installer_id=MAIN, activity_id=1,
            blueprint_type_id=TYPHOON_BP, runs=1, status="active",
            start_date=now - timedelta(days=1), end_date=None,
            station_id=60003760,
        )
    )
    db_session.add(
        IndustryJob(
            owner_type="corporation", owner_id=98000001, job_id=78,
            installer_id=MAIN, activity_id=3,
            blueprint_type_id=TYPHOON_BP, runs=1, status="active",
            start_date=now, end_date=None, station_id=60003760,
        )
    )
    db_session.add(
        BuildPlanJob(
            plan_id=old_plan.id, node_id=node_a.id, owner_type="corporation",
            owner_id=98000001, job_id=77,
        )
    )
    await db_session.commit()

    response = await client.get("/plans/jobs")
    assert response.status_code == 200
    page = response.text
    assert 'href="/plans/jobs"' in page  # the nav carries the page
    # The claimed job: the claim link and the gated candidate on the
    # newer plan; the completed effort reads as its own work.
    assert "Old Plan" in page
    assert "New Plan" in page
    assert "Typhoon (phase 1)" in page
    assert "claimed by an older plan" in page
    assert "Done Plan — built by this campaign (sales)" in page
    # The research job: an activity no plan node carries.
    assert "No plan builds this" in page


@pytest.mark.usefixtures("planner_db")
async def test_the_jobs_page_requires_auth(client):
    response = await client.get("/plans/jobs", follow_redirects=False)
    assert response.status_code == 302


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_the_link_chip_pins_a_pre_export_job(client, db_session):
    """#561's manual link, end to end (the plan-17 find): a job that
    predates the plan's export never clears the date gate — the view
    names the gate and offers the Link chip; the pin lands, survives
    the next correlation passes, reads as manual with its unlink, and
    the unlink removes it (a matcher claim would just re-claim; the
    pre-export job stays unclaimed, as the gate says)."""
    import json
    from urllib.parse import parse_qs, urlparse

    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})

    now = utc_now()
    plan = BuildPlan(
        name="Pinned Plan", target_type_id=TYPHOON, target_name="Typhoon",
        units=1, status="active", corporation_id=98000001,
        participants_json=json.dumps([{"character_id": MAIN, "name": "Test Pilot"}]),
        facilities_json=json.dumps({}), source_query="", cycles_json="[]",
        created_at=now - timedelta(hours=1),
        activated_at=now - timedelta(minutes=50),
    )
    db_session.add(plan)
    await db_session.flush()
    node = BuildPlanNode(
        plan_id=plan.id, phase=1, type_id=TYPHOON, name="Typhoon",
        qty=1, runs=1, jobs=1, activity_id=1,
        blueprint_type_id=TYPHOON_BP, products_per_run=1,
        is_target=True, me=0, te=0, job_seconds=3600, total_seconds=3600,
        install_json=json.dumps(
            {"total": None, "base_value": None, "system_index": None,
             "priced_types": 0, "missing_types": 0}
        ),
        skills_json="[]",
        materials_json=json.dumps(
            [{"type_id": TRITANIUM, "required_qty": 100, "name": "Tritanium"}]
        ),
        sourcing="build",
    )
    db_session.add(node)
    # The pre-export job: started before the plan existed — the date
    # gate rejects it by design, delivered in-game.
    job = _job(501, status="delivered", start=now - timedelta(hours=2))
    job.successful_runs = 1
    db_session.add(job)
    await db_session.commit()

    # The view names the gate and offers the chip.
    page = await client.get("/plans/jobs")
    assert page.status_code == 200
    assert "predates its export" in page.text
    assert 'action="/plans/jobs/link"' in page.text
    assert "pinned" not in page.text

    # The link lands: the pinned claim, the notice, the manual marker.
    response = await client.post(
        "/plans/jobs/link",
        data={
            "owner_type": "corporation",
            "owner_id": 98000001,
            "job_id": 501,
            "plan_id": plan.id,
            "node_id": node.id,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("/plans/jobs?linked=1")
    claim = (
        await db_session.execute(
            select(BuildPlanJob).where(BuildPlanJob.job_id == 501)
        )
    ).scalar_one()
    assert claim.pinned and claim.plan_id == plan.id and claim.node_id == node.id
    page = await client.get("/plans/jobs")
    assert "pinned · unlink" in page.text
    assert 'action="/plans/jobs/unlink"' in page.text

    # The correlation pass keeps the pin (the matcher never re-decides
    # the job) — and the pass's own return carries it as a claim.
    claims = await refresh_job_claims(db_session)
    await db_session.commit()
    assert (claim.plan_id, claim.node_id, claim.job_id) in {
        (c.plan_id, c.node_id, c.job_id) for c in claims
    }
    claim = (
        await db_session.execute(
            select(BuildPlanJob).where(BuildPlanJob.job_id == 501)
        )
    ).scalar_one()
    assert claim.pinned

    # The unlink removes the pin; the pre-export job stays unclaimed
    # (the gate's own verdict — nothing re-claims it).
    response = await client.post(
        "/plans/jobs/unlink",
        data={
            "owner_type": "corporation",
            "owner_id": 98000001,
            "job_id": 501,
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].endswith("/plans/jobs?unlinked=1")
    await db_session.flush()
    assert (
        await db_session.execute(
            select(BuildPlanJob).where(BuildPlanJob.job_id == 501)
        )
    ).scalar_one_or_none() is None


@pytest.mark.usefixtures("planner_db")
@respx.mock
async def test_the_link_route_rejects_what_it_must(client, db_session):
    """The link overrides GATES, never identity or state: a terminal
    plan, a mismatched blueprint, an already-claimed job, a cancelled
    job, and garbage forms all read as misses — a redirect, nothing
    written."""
    import json
    from urllib.parse import parse_qs, urlparse

    respx.post(SSO_TOKEN_URL).respond(json=token_response())
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})

    now = utc_now()
    def _plan(name, status, created):
        return BuildPlan(
            name=name, target_type_id=TYPHOON, target_name="Typhoon",
            units=1, status=status, corporation_id=98000001,
            participants_json=json.dumps(
                [{"character_id": MAIN, "name": "Test Pilot"}]
            ),
            facilities_json=json.dumps({}), source_query="", cycles_json="[]",
            created_at=created,
            activated_at=created + timedelta(hours=1),
            **({"completed_at": now - timedelta(days=1)} if status == "sales" else {}),
        )
    working = _plan("Working", "active", now - timedelta(hours=2))
    terminal = _plan("Terminal", "sales", now - timedelta(days=10))
    db_session.add_all([working, terminal])
    await db_session.flush()
    install_json = json.dumps(
        {"total": None, "base_value": None, "system_index": None,
         "priced_types": 0, "missing_types": 0}
    )
    def _node(plan_id, blueprint=TYPHOON_BP, activity=1, phase=1):
        return BuildPlanNode(
            plan_id=plan_id, phase=phase, type_id=TYPHOON, name="Typhoon",
            qty=1, runs=1, jobs=1, activity_id=activity,
            blueprint_type_id=blueprint, products_per_run=1,
            is_target=phase == 1, me=0, te=0, job_seconds=3600, total_seconds=3600,
            install_json=install_json, skills_json="[]",
            materials_json=json.dumps(
                [{"type_id": TRITANIUM, "required_qty": 100, "name": "Tritanium"}]
            ),
            sourcing="build",
        )
    working_node = _node(working.id)
    terminal_node = _node(terminal.id)
    other_bp_node = _node(working.id, blueprint=12345, phase=2)
    db_session.add_all([working_node, terminal_node, other_bp_node])
    # A pre-export job (delivered), its cancelled twin, and one the
    # matcher already claimed.
    pre_export = _job(601, status="delivered", start=now - timedelta(hours=3))
    pre_export.successful_runs = 1
    cancelled = _job(602, status="cancelled", start=now - timedelta(hours=3))
    claimed = _job(603, status="delivered", start=now + timedelta(minutes=5))
    claimed.successful_runs = 1
    db_session.add_all([pre_export, cancelled, claimed])
    await db_session.flush()
    db_session.add(
        BuildPlanJob(
            plan_id=working.id, node_id=working_node.id, owner_type="corporation",
            owner_id=98000001, job_id=603,
        )
    )
    await db_session.commit()

    def post(job_id, plan_id, node_id):
        return client.post(
            "/plans/jobs/link",
            data={
                "owner_type": "corporation",
                "owner_id": 98000001,
                "job_id": job_id,
                "plan_id": plan_id,
                "node_id": node_id,
            },
            follow_redirects=False,
        )

    async def assert_miss(response):
        # The miss reads as the plain redirect — no notice, nothing
        # written.
        assert response.status_code == 303
        assert response.headers["location"] == "/plans/jobs"

    # A terminal plan never takes a pin.
    await assert_miss(await post(601, terminal.id, terminal_node.id))
    # A blueprint the node does not carry is identity, not a gate.
    await assert_miss(await post(601, working.id, other_bp_node.id))
    # A cancelled job never links (#216's rule: its materials re-enter
    # the missing set).
    await assert_miss(await post(602, working.id, working_node.id))
    # A job already claimed stays the matcher's (moving is out of v1).
    await assert_miss(await post(603, working.id, working_node.id))
    # Garbage forms redirect, never error.
    assert (
        await client.post(
            "/plans/jobs/link", data={"owner_type": "bogus"},
            follow_redirects=False,
        )
    ).status_code == 303
    assert (
        await client.post(
            "/plans/jobs/link",
            data={"owner_type": "corporation", "owner_id": "x", "job_id": "y",
                  "plan_id": "z", "node_id": "w"},
            follow_redirects=False,
        )
    ).status_code == 303

    rows = (
        (
            await db_session.execute(
                select(BuildPlanJob).where(BuildPlanJob.pinned)
            )
        )
        .scalars()
        .all()
    )
    assert rows == []
    # The matcher's own claim stands untouched.
    assert (
        await db_session.execute(
            select(BuildPlanJob).where(BuildPlanJob.job_id == 603)
        )
    ).scalar_one() is not None
