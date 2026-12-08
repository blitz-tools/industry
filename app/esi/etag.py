"""DB-backed ESI response cache: ETag revalidation and Expires fresh windows.

CCP's ETag best practices: store the ETag with the body independent of cache
timers (expired data is revalidated with the old ETag, not dropped), and do
not re-request before the Expires header allows — circumventing ESI caching
is a bannable offense, so the fresh window is compliance, not optimization.
"""

import contextlib
import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any

from sqlalchemy import delete
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import commit_retrying_locked
from ..models import EsiCache
from .clock import Clock

# Cached rows older than this are pruned opportunistically on store().
CACHE_TTL_DAYS = 14

# Response headers worth persisting alongside the body (lowercase names).
# X-Pages lets get_paginated iterate a list endpoint even when every page
# is served from the fresh window (no HTTP, no live headers).
PERSISTED_HEADERS = ("x-pages",)


def filter_persisted(headers: Any) -> dict[str, str]:
    """Subset of a headers mapping (case-insensitive .get, e.g.
    httpx.Headers) worth storing with a cache entry."""
    return {name: headers.get(name) for name in PERSISTED_HEADERS if headers.get(name)}


def stored_headers(entry: EsiCache) -> dict[str, str]:
    """Deserialized persisted headers; {} when none were stored."""
    if not entry.headers_json:
        return {}
    try:
        return json.loads(entry.headers_json)
    except (TypeError, ValueError):
        return {}


def canonical_params(params: dict[str, Any] | None) -> str:
    """Deterministic serialization for cache keys — never str(params)."""
    return json.dumps(params or {}, sort_keys=True, separators=(",", ":"))


def make_key(character_id: int, path: str, params: dict[str, Any] | None) -> str:
    """Cache key: sha256 of character + path + canonical params.

    character_id is included explicitly (it also appears in authenticated
    paths) so unauthenticated routes key correctly too.
    """
    material = f"{character_id}\n{path}\n{canonical_params(params)}"
    return hashlib.sha256(material.encode()).hexdigest()


def parse_http_date(value: str | None) -> datetime | None:
    """Parse an HTTP date header to naive UTC; None for missing/garbage."""
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed
    return parsed.astimezone(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class CacheEntry:
    """One cache row's read state, detached from the ORM instance.

    The shared session commits and rolls back mid-fetch (rate-limit
    telemetry, token refresh, the store itself), and a rollback
    expires every loaded instance regardless of expire_on_commit —
    a later attribute read then lazy-loads outside greenlet context
    (the live 2026-12-08 /corp/assets 500). All reads happen once,
    here, while the row is warm; nothing downstream touches the ORM.
    """

    body: str
    etag: str | None
    expires_at: datetime | None
    last_modified: datetime | None
    headers: dict[str, str]


class ETagCache:
    def __init__(self, db: AsyncSession, clock: Clock):
        self._db = db
        self._clock = clock

    async def get(self, key: str) -> CacheEntry | None:
        row = await self._db.get(EsiCache, key)
        if row is None:
            return None
        return CacheEntry(
            body=row.body,
            etag=row.etag,
            expires_at=row.expires_at,
            last_modified=row.last_modified,
            headers=stored_headers(row),
        )

    async def store(
        self,
        key: str,
        *,
        character_id: int,
        path: str,
        body: str,
        etag: str | None,
        expires_at: datetime | None,
        last_modified: datetime | None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Upsert a cache entry and prune stale rows. The write is one
        atomic upsert, not get-then-insert: concurrent readers store the
        same key in parallel (the roster's cards resolve corp mates
        concurrently and share one corporation-name fetch), and a lost
        insert race must not fail the render — the cache is disposable
        and either writer's entry is correct."""
        values = {
            "key": key,
            "character_id": character_id,
            "path": path,
            "params_json": canonical_params(params),
            "body": body,
            "etag": etag,
            "expires_at": expires_at,
            "last_modified": last_modified,
            "headers_json": json.dumps(headers) if headers else None,
        }

        async def write() -> None:
            await self._db.execute(
                sqlite_insert(EsiCache)
                .values(**values)
                .on_conflict_do_update(
                    index_elements=[EsiCache.key],
                    set_={**values, "updated_at": self._clock.now()},
                )
            )

        # Locked retries (the snapshot-upgrade flavor — see
        # commit_retrying_locked); the cache is disposable by contract,
        # so any other failure just skips the caching — the next fetch
        # re-fetches. Never propagates a lock into the caller's request.
        if not await commit_retrying_locked(self._db, write):
            with contextlib.suppress(Exception):
                await self._db.rollback()
            return

        # Opportunistic housekeeping keeps the table bounded; disposable data.
        cutoff = self._clock.now() - timedelta(days=CACHE_TTL_DAYS)
        await self._db.execute(delete(EsiCache).where(EsiCache.updated_at < cutoff))
        await self._db.commit()

    def is_fresh(self, entry: CacheEntry) -> bool:
        """True while the server's Expires window still covers us."""
        return entry.expires_at is not None and entry.expires_at > self._clock.now()


async def purge_character(db: AsyncSession, character_id: int) -> None:
    """Drop all cached rows for a character (e.g. after an owner transfer)."""
    await db.execute(delete(EsiCache).where(EsiCache.character_id == character_id))
    await db.commit()
