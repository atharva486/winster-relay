import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from dellivery.quota import PostgresQuota

MIGRATION = Path(__file__).resolve().parents[1] / "migrations" / "001_tms_quota.sql"


def test_shared_postgres_quota_reserves_capacity_and_expires_old_requests():
    dsn = os.getenv("DELLIVERY_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set DELLIVERY_TEST_DATABASE_URL to run the PostgreSQL integration test")

    schema = "quota_test_" + uuid4().hex

    @asynccontextmanager
    async def connection():
        async with await psycopg.AsyncConnection.connect(
            dsn, options=f"-c search_path={schema}", autocommit=True
        ) as conn:
            yield conn

    async def run():
        key = b"tenant-key-digest"
        async with connection() as conn:
            await conn.execute(f"CREATE SCHEMA {schema}")
            try:
                await conn.execute(MIGRATION.read_text())
                workers = [PostgresQuota(connection), PostgresQuota(connection)]
                reservations = await asyncio.gather(*(
                    workers[i % 2]._reserve(key, background=True) for i in range(14)
                ))
                assert reservations.count(0) == 10
                assert all(0 < delay <= 60 for delay in reservations if delay)

                reservations = await asyncio.gather(*(
                    workers[i % 2]._reserve(key, background=False) for i in range(24)
                ))
                assert reservations.count(0) == 20
                assert all(0 < delay <= 60 for delay in reservations if delay)

                assert await workers[0]._reserve(b"separate-key", background=True) == 0
                await conn.execute(
                    "UPDATE tms_quota_requests "
                    "SET reserved_at = clock_timestamp() - INTERVAL '61 seconds' "
                    "WHERE key_digest = %s",
                    (key,),
                )
                await workers[0].acquire(key, background=True)
                row = await (await conn.execute(
                    "SELECT count(*) FROM tms_quota_requests WHERE key_digest = %s", (key,)
                )).fetchone()
                assert row == (1,)
            finally:
                await conn.execute(f"DROP SCHEMA {schema} CASCADE")

    asyncio.run(run())
