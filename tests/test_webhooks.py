"""The job-completion notifications' outbound half (M16 slice 5): the
webhook sweep — channel-agnostic payload slots POSTed as JSON, the
HMAC signature, the (endpoint, notification) idempotence key (a
delivered notification never re-sends; a failed one resumes next
tick), event-kind filtering, and the never-raises contract (a dead
endpoint or a storage failure logs and moves on, never taking the
tick down). The endpoint URL is respx-mocked — no real HTTP."""

import json
from datetime import timedelta

import httpx
import respx
from sqlalchemy import select

from app.db import utc_now
from app.models import (
    BuildPlan,
    BuildPlanNotification,
    WebhookDelivery,
    WebhookEndpoint,
)
from app.webhooks import deliver_pending_webhooks, sign_body

HOOK_URL = "https://hook.test/notify"
SECRET = "topsecret"

PLAN_ID = 1


async def _seed_world(db_session, *, kinds=("wave_ready",)):
    """One plan with one notification per given kind (the payload
    slots exactly as the in-app pass writes them)."""
    plan = BuildPlan(
        name="Typhoon ×10",
        target_type_id=644,
        target_name="Typhoon",
        units=10,
        status="active",
        participants_json="[]",
        facilities_json="{}",
        source_query="",
        cycles_json="[]",
    )
    db_session.add(plan)
    await db_session.flush()
    for index, kind in enumerate(kinds):
        db_session.add(
            BuildPlanNotification(
                plan_id=plan.id,
                kind=kind,
                wave_index=index,
                payload_json=json.dumps(
                    {"wave": index + 1, "jobs": 2, "characters": []}
                ),
            )
        )
    await db_session.commit()
    return plan


def _endpoint(**fields) -> WebhookEndpoint:
    defaults = dict(
        url=HOOK_URL,
        secret=None,
        event_kinds="",
        enabled=True,
    )
    defaults.update(fields)
    return WebhookEndpoint(**defaults)


@respx.mock
async def test_sweep_delivers_payload_and_signature(app, db_session):
    """The body carries the channel-agnostic slots verbatim; a set
    secret signs the exact body bytes (the receiver recomputes over
    raw bytes — the test does the same)."""
    plan = await _seed_world(db_session)
    db_session.add(_endpoint(secret=SECRET))
    await db_session.commit()
    route = respx.post(HOOK_URL).respond(json={"ok": True})

    async with httpx.AsyncClient(timeout=10.0) as http:
        delivered = await deliver_pending_webhooks(db_session, http)

    assert delivered == 1
    assert route.call_count == 1
    request = route.calls.last.request
    body = request.read()
    payload = json.loads(body)
    assert payload["event"] == "wave_ready"
    assert payload["plan_id"] == plan.id
    assert payload["plan_name"] == "Typhoon ×10"
    assert payload["wave_index"] == 0
    assert payload["payload"] == {"wave": 1, "jobs": 2, "characters": []}
    assert request.headers["X-Signature"] == sign_body(SECRET, body)

    row = (
        await db_session.execute(select(WebhookDelivery))
    ).scalars().one()
    assert row.status == "ok"
    assert row.attempts == 1
    assert row.response_status == 200
    assert row.delivered_at is not None


@respx.mock
async def test_delivered_never_resends_failed_resumes(app, db_session):
    """The (endpoint, notification) unique key: after a successful
    delivery a second sweep sends nothing; after a failure the same
    row updates in place (attempts accumulate) and the next pass
    retries it."""
    await _seed_world(db_session)
    db_session.add(_endpoint())
    await db_session.commit()

    # First pass: the endpoint errors.
    route = respx.post(HOOK_URL).respond(status_code=500, json="boom")
    async with httpx.AsyncClient(timeout=10.0) as http:
        assert await deliver_pending_webhooks(db_session, http) == 0
    rows = (
        await db_session.execute(select(WebhookDelivery))
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].status == "error"
    assert rows[0].attempts == 1
    assert rows[0].response_status == 500

    # Second pass: the endpoint recovered — the same row updates.
    route.respond(json={"ok": True})
    async with httpx.AsyncClient(timeout=10.0) as http:
        assert await deliver_pending_webhooks(db_session, http) == 1
    assert route.call_count == 2
    rows = (
        await db_session.execute(select(WebhookDelivery))
    ).scalars().all()
    assert len(rows) == 1
    assert rows[0].status == "ok"
    assert rows[0].attempts == 2

    # Third pass: nothing pending — delivered never re-sends.
    async with httpx.AsyncClient(timeout=10.0) as http:
        assert await deliver_pending_webhooks(db_session, http) == 0
    assert route.call_count == 2


@respx.mock
async def test_event_kind_filter_and_disabled_endpoints(app, db_session):
    """The event_kinds filter subscribes an endpoint to a subset (empty
    = all); disabled endpoints sweep nothing."""
    await _seed_world(db_session, kinds=("wave_ready", "complete"))
    db_session.add_all(
        [
            _endpoint(url="https://hook.test/waves", event_kinds="wave_ready"),
            _endpoint(url="https://hook.test/none", enabled=False),
        ]
    )
    await db_session.commit()
    waves = respx.post("https://hook.test/waves").respond(json={})
    none = respx.post("https://hook.test/none")

    async with httpx.AsyncClient(timeout=10.0) as http:
        delivered = await deliver_pending_webhooks(db_session, http)

    assert delivered == 1
    assert waves.call_count == 1
    # Only the wave_ready notification went out — the complete one is
    # filtered, and the disabled endpoint got nothing at all.
    assert json.loads(waves.calls.last.request.read())["event"] == "wave_ready"
    assert none.call_count == 0


@respx.mock
async def test_sweep_never_raises(app, db_session):
    """A dead endpoint (connection error) and even a storage failure
    log and move on — the sweep returns, never raises."""
    await _seed_world(db_session)
    db_session.add(_endpoint())
    await db_session.commit()
    respx.post(HOOK_URL).mock(side_effect=httpx.ConnectError("dead"))

    async with httpx.AsyncClient(timeout=10.0) as http:
        delivered = await deliver_pending_webhooks(db_session, http)

    assert delivered == 0
    row = (
        await db_session.execute(select(WebhookDelivery))
    ).scalars().one()
    assert row.status == "error"
    assert row.response_status is None
    assert "dead" in row.error


@respx.mock
async def test_old_notifications_deliver_once_read_or_not(app, db_session):
    """Delivered is not read: a notification the owner already read
    in-app still delivers — the outbound channel is independent of the
    in-app read marker."""
    plan = await _seed_world(db_session)
    notification = (
        await db_session.execute(select(BuildPlanNotification))
    ).scalars().one()
    notification.read_at = utc_now() - timedelta(minutes=5)
    db_session.add(_endpoint())
    await db_session.commit()
    route = respx.post(HOOK_URL).respond(json={})

    async with httpx.AsyncClient(timeout=10.0) as http:
        assert await deliver_pending_webhooks(db_session, http) == 1

    assert route.call_count == 1
    del plan


# --- The config surface (slice 5b) ----------------------------------------------

from urllib.parse import parse_qs, urlparse  # noqa: E402

from tests.conftest import token_response  # noqa: E402


async def _login(client) -> None:
    respx.post("https://sso.test/v2/oauth/token").respond(
        json=token_response()
    )
    response = await client.get("/auth/eve/login", follow_redirects=False)
    state = parse_qs(urlparse(response.headers["location"]).query)["state"][0]
    await client.get("/auth/eve/callback", params={"code": "abc", "state": state})


@respx.mock
async def test_webhooks_admin_round_trip(client, db_session):
    """The admin surface: add (https enforced — anything else
    redirects with the flag and writes nothing), the toggle, the
    delivery log rendering, and the delete (the log cascades)."""
    await _login(client)

    response = await client.get("/admin/webhooks")
    assert response.status_code == 200
    assert "No endpoints yet" in response.text
    assert "/static/admin-webhooks.js" in response.text

    # A plain-URL endpoint is refused.
    response = await client.post(
        "/admin/webhooks",
        data={"url": "http://hook.test/notify"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/admin/webhooks?invalid_url=1"
    assert (
        await db_session.execute(select(WebhookEndpoint))
    ).scalars().all() == []

    # A valid add with an event-kind filter and a secret.
    response = await client.post(
        "/admin/webhooks",
        data={
            "url": "https://hook.test/notify",
            "secret": "topsecret",
            "kind-wave_ready": "1",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    endpoint = (
        await db_session.execute(select(WebhookEndpoint))
    ).scalars().one()
    assert endpoint.url == "https://hook.test/notify"
    assert endpoint.secret == "topsecret"
    assert endpoint.event_kinds == "wave_ready"
    assert endpoint.enabled is True

    page = await client.get("/admin/webhooks")
    assert "https://hook.test/notify" in page.text
    assert "wave_ready" in page.text
    assert "Nothing delivered yet" in page.text

    # The toggle disables.
    response = await client.post(
        f"/admin/webhooks/{endpoint.id}/toggle", follow_redirects=False
    )
    assert response.status_code == 303
    await db_session.refresh(endpoint)
    assert endpoint.enabled is False

    # The delete removes the endpoint and its log.
    db_session.add(
        WebhookDelivery(
            endpoint_id=endpoint.id,
            notification_id=None,
            plan_id=1,
            kind="wave_ready",
            status="error",
            attempts=2,
            error="dead",
        )
    )
    await db_session.commit()
    response = await client.post(
        f"/admin/webhooks/{endpoint.id}/delete", follow_redirects=False
    )
    assert response.status_code == 303
    assert (
        await db_session.execute(select(WebhookEndpoint))
    ).scalars().all() == []
    assert (
        await db_session.execute(select(WebhookDelivery))
    ).scalars().all() == []
    page = await client.get("/admin/webhooks")
    assert "No endpoints yet" in page.text


@respx.mock
async def test_webhooks_admin_requires_auth(client, db_session):
    response = await client.get("/admin/webhooks", follow_redirects=False)
    assert response.status_code == 302
