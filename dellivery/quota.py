"""Request reservations shared by all processes using the same TMS key."""

import asyncio
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import timedelta

from psycopg import AsyncConnection

WINDOW = timedelta(minutes=1)
TOTAL_LIMIT = 30
BACKGROUND_LIMIT = 10


class PostgresQuota:
    def __init__(
        self, connection: Callable[[], AbstractAsyncContextManager[AsyncConnection]]
    ) -> None:
        self._connection = connection

    async def acquire(self, key_digest: bytes, *, background: bool) -> None:
        while (delay := await self._reserve(key_digest, background)) > 0:
            await asyncio.sleep(delay)

    async def _reserve(self, key_digest: bytes, background: bool) -> float:
        async with self._connection() as conn, conn.transaction():
            await conn.execute(
                "INSERT INTO tms_quota_keys VALUES (%s) ON CONFLICT DO NOTHING",
                (key_digest,),
            )
            await conn.execute(
                "SELECT key_digest FROM tms_quota_keys WHERE key_digest = %s FOR UPDATE",
                (key_digest,),
            )
            # Sample the database clock after acquiring the per-key lock.
            now, = await (await conn.execute("SELECT clock_timestamp()")).fetchone()
            await conn.execute(
                "DELETE FROM tms_quota_requests WHERE key_digest = %s AND reserved_at <= %s",
                (key_digest, now - WINDOW),
            )
            total, oldest, background_count, oldest_background = await (
                await conn.execute(
                    """
                    SELECT count(*), min(reserved_at),
                           count(*) FILTER (WHERE background),
                           min(reserved_at) FILTER (WHERE background)
                    FROM tms_quota_requests WHERE key_digest = %s
                    """,
                    (key_digest,),
                )
            ).fetchone()

            blocked_until = now
            if total >= TOTAL_LIMIT:
                blocked_until = max(blocked_until, oldest + WINDOW)
            if background and background_count >= BACKGROUND_LIMIT:
                blocked_until = max(blocked_until, oldest_background + WINDOW)
            if blocked_until > now:
                return (blocked_until - now).total_seconds()

            await conn.execute(
                "INSERT INTO tms_quota_requests VALUES (%s, %s, %s)",
                (key_digest, now, background),
            )
            return 0.0
