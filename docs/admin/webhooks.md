# Webhooks

The **Admin → Webhooks** page configures outbound delivery of the plan
notifications — wave deliveries landed, plan complete, invention
re-arms and budget decisions — to generic webhook endpoints. Discord
and Slack webhook ingest both work with the same shape.

## Endpoints

An endpoint is an **https URL** (plain URLs are refused — a webhook
ships notification payloads, and an unencrypted destination would send
them in the clear), an optional **secret** (signs each body with
`X-Signature`, a hex HMAC-SHA256 of the exact body bytes — recompute
over the raw body, never a re-serialized copy), and an **event
filter** (check the kinds to subscribe to; none checked means all
events).

Each POST body carries the event's channel-agnostic payload slots as
JSON: `event` (the kind), `plan_id`, `plan_name`, `wave_index`, and
`payload` (the same slots the in-app notification boxes render).

Delivery runs after each background refresh tick. A failed delivery
retries on the next tick; a delivered notification never re-sends.
**Delivered is separate from read** — the in-app notification boxes
and their read markers are unaffected by outbound delivery.

Disabling an endpoint pauses its sweep (the delivery log stays);
deleting removes the endpoint and its log.

## The delivery log

The page's lower table lists the most recent deliveries — endpoint,
event, plan, status (with the HTTP response code), and the attempt
count. A failing endpoint's last error rides the status badge's
tooltip.
