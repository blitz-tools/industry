"""The job-completion notifications' outbound half (M16 slice 5):
generic webhook delivery of the payload slots the in-app pass wrote
deliberately channel-agnostic (lifecycle_pass / invention_loop_pass) —
Discord and Slack both ingest plain webhooks, so one implementation
covers them.

The sweep runs POST-COMMIT at the plans-refresh tick site, in its own
session, and never raises: a rolled-back plan never sends, and a dead
endpoint never blocks the loop (one bounded-timeout attempt per
notification per pass; failures resume next tick through the delivery
row — the (endpoint, notification) unique constraint is the
idempotence key, so a delivered notification never re-sends).
Delivered is not read: the in-app read_at stays the in-app concern.
Bodies carry the channel-agnostic slots verbatim; a set secret signs
the body with X-Signature (hex HMAC-SHA256)."""

import hashlib
import hmac
import json
import logging

import httpx
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .db import utc_now
from .models import (
    BuildPlan,
    BuildPlanNotification,
    WebhookDelivery,
    WebhookEndpoint,
)

logger = logging.getLogger(__name__)

# One pass's per-endpoint budget: pending notifications beyond it
# wait for the next tick (the sweep is bounded work, never a backlog
# drain that could stall the loop).
MAX_DELIVERIES_PER_PASS = 20


def sign_body(secret: str, body: bytes) -> str:
    """The X-Signature value: hex HMAC-SHA256 of the exact body
    bytes (the receiver recomputes over the raw body, never a
    re-serialized copy)."""
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _event_kinds(endpoint: WebhookEndpoint) -> set[str]:
    return set(endpoint.event_kinds.split())


async def deliver_pending_webhooks(db: AsyncSession, http: httpx.AsyncClient) -> int:
    """Sweep the plan notifications to every enabled endpoint. Returns
    the count delivered ok this pass. Never raises — every failure
    (network, endpoint, storage) logs and moves on."""
    delivered = 0
    try:
        endpoints = (
            (
                await db.execute(
                    select(WebhookEndpoint).where(
                        WebhookEndpoint.enabled.is_(True)
                    )
                )
            )
            .scalars()
            .all()
        )
        for endpoint in endpoints:
            kinds = _event_kinds(endpoint)
            pending = (
                (
                    await db.execute(
                        select(BuildPlanNotification, BuildPlan.name)
                        .join(
                            BuildPlan, BuildPlan.id == BuildPlanNotification.plan_id
                        )
                        .outerjoin(
                            WebhookDelivery,
                            and_(
                                WebhookDelivery.endpoint_id == endpoint.id,
                                WebhookDelivery.notification_id
                                == BuildPlanNotification.id,
                                WebhookDelivery.status == "ok",
                            ),
                        )
                        .where(
                            WebhookDelivery.id.is_(None),
                            # The endpoint's lifetime window (the live
                            # run's find, 2026-12-19): a notification
                            # created before the endpoint existed
                            # never ships to it — there was no
                            # endpoint to consume it, so it is
                            # considered delivered to /dev/null (the
                            # in-app notice stays the record). Adding
                            # or re-enabling an endpoint never replays
                            # history: only notifications born inside
                            # the endpoint's window ever deliver.
                            BuildPlanNotification.created_at
                            >= endpoint.created_at,
                        )
                        .order_by(BuildPlanNotification.id)
                        .limit(MAX_DELIVERIES_PER_PASS)
                    )
                )
                .unique()
                .all()
            )
            for notification, plan_name in pending:
                if kinds and notification.kind not in kinds:
                    continue
                payload = {
                    "event": notification.kind,
                    "plan_id": notification.plan_id,
                    "plan_name": plan_name,
                    "wave_index": notification.wave_index,
                    "payload": json.loads(notification.payload_json),
                }
                body = json.dumps(payload).encode()
                headers = {"Content-Type": "application/json"}
                if endpoint.secret:
                    headers["X-Signature"] = sign_body(endpoint.secret, body)
                try:
                    response = await http.post(
                        endpoint.url, content=body, headers=headers
                    )
                    ok = response.status_code < 400
                    response_status = response.status_code
                    error = None if ok else response.text[:500]
                except httpx.HTTPError as exc:
                    ok = False
                    response_status = None
                    error = str(exc)[:500]
                await _record_delivery(
                    db,
                    endpoint_id=endpoint.id,
                    notification_id=notification.id,
                    plan_id=notification.plan_id,
                    kind=notification.kind,
                    ok=ok,
                    response_status=response_status,
                    error=error,
                )
                if ok:
                    delivered += 1
        await db.commit()
    except Exception:  # noqa: BLE001 — the sweep never takes the tick down
        logger.exception("webhook sweep failed")
        await db.rollback()
    return delivered


async def _record_delivery(
    db: AsyncSession,
    *,
    endpoint_id: int,
    notification_id: int,
    plan_id: int,
    kind: str,
    ok: bool,
    response_status: int | None,
    error: str | None,
) -> None:
    """Upsert the delivery row: the (endpoint, notification) unique
    constraint makes this idempotent — an error row from a previous
    pass updates in place (attempts accumulate), a delivered row is
    never revisited (the sweep's outer join already excluded it)."""
    row = (
        await db.execute(
            select(WebhookDelivery).where(
                WebhookDelivery.endpoint_id == endpoint_id,
                WebhookDelivery.notification_id == notification_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        row = WebhookDelivery(
            endpoint_id=endpoint_id,
            notification_id=notification_id,
            plan_id=plan_id,
            kind=kind,
            attempts=0,
        )
        db.add(row)
    row.attempts += 1
    row.status = "ok" if ok else "error"
    row.response_status = response_status
    row.error = error
    if ok:
        row.delivered_at = utc_now()
    await db.flush()
