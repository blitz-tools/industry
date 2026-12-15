"""#330's slice 2: the sync-now POSTs spawn their pass as a background
task — fire-and-forget on the app's loop, strong-referenced on
app.state so it can never be garbage-collected mid-flight and it
OUTLIVES the request that spawned it (leaving the page never cancels
a pass; only process shutdown does, where the per-kind session
hygiene rolls the open transaction back and the next tick converges).
Each pass runs on its own session with its own client and resolver —
never the request's — and the shared sync locks serialize it against
the background ticks exactly as the inline pass did.

The pages' churn overlay polls sync_running(app) until the pass
lands, then reloads once so the state surfaces read the fresh world.
The most recent pass's outcome rides app.state for that final reload
(single-user semantics — the dev deployment; concurrent passes
serialize on the lock anyway).
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)


def spawn_sync(
    app, work: Callable[[], Awaitable[str | None]], *, carry_outcome: bool = False
) -> None:
    """Run `work` as a tracked background task, recording its outcome
    (a state string or None) on app.state for the churn overlay's
    final reload. `carry_outcome` marks whether the overlay should
    thread the outcome into that reload's query (the plan detail's
    one-shot sync notice is the one surface with that contract)."""
    tasks: set[asyncio.Task] = getattr(app.state, "sync_tasks", set())
    app.state.sync_tasks = tasks
    app.state.sync_outcome_carry = carry_outcome

    async def tracked() -> None:
        try:
            app.state.sync_outcome = await work()
        except Exception:
            logger.exception("background sync failed")
            app.state.sync_outcome = "error"

    task = asyncio.create_task(tracked())
    tasks.add(task)
    task.add_done_callback(tasks.discard)


def sync_running(app) -> bool:
    """Whether a spawned sync pass is still in flight."""
    return bool(getattr(app.state, "sync_tasks", None))


def sync_carry_outcome(app) -> bool:
    return bool(getattr(app.state, "sync_outcome_carry", False))
