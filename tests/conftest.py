import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

MIGRATIONS = Path(__file__).resolve().parents[1] / "migrations"


@pytest.fixture
def database():
    dsn = os.getenv("DELLIVERY_TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("Set DELLIVERY_TEST_DATABASE_URL to run PostgreSQL integration tests")
    schema = "ndr_test_" + uuid4().hex

    @asynccontextmanager
    async def connect():
        async with await psycopg.AsyncConnection.connect(
            dsn, options=f"-c search_path={schema}", autocommit=True
        ) as conn:
            yield conn

    @asynccontextmanager
    async def migrated():
        async with connect() as conn:
            await conn.execute(f"CREATE SCHEMA {schema}")
            try:
                for migration in sorted(MIGRATIONS.glob("*.sql")):
                    await conn.execute(migration.read_text())
                yield connect
            finally:
                await conn.execute(f"DROP SCHEMA {schema} CASCADE")

    return migrated
