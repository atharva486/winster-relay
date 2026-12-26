"""Application wiring for the local simulator or the Dellivery sandbox."""

import asyncio
import base64
import hashlib
import hmac
import logging
import os
from contextlib import asynccontextmanager, nullcontext, suppress
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import httpx
import psycopg
import uvicorn
from cryptography.fernet import Fernet
from psycopg_pool import AsyncConnectionPool

from dellivery.actions import dispatch_one
from dellivery.api import create_app
from dellivery.brands import parse_brand_policies
from dellivery.conversations import Conversations
from dellivery.customer_chat import CustomerChat
from dellivery.desk import Desk
from dellivery.desk_api import DeskAccess
from dellivery.intake import IntakeError, NdrEvent
from dellivery.interpretation import BookingInterpreter, GeminiBookingInterpreter
from dellivery.quota import PostgresQuota
from dellivery.sandbox import SANDBOX_URL, SandboxGateway
from dellivery.tms import Page, TmsError, TmsRejected, TmsTransport

ROOT = Path(__file__).resolve().parents[1]
DEMO_KEY = "winster-demo-ops"
EVAL_KEY = "winster-demo-eval"
SHIPMENTS = {
    "DEMO-NORTH": ("Hearth & Hill", "CUSTOMER_NOT_REACHABLE", "hinglish", "9000000101"),
    "DEMO-LANGUAGE-SWITCH": ("Hearth & Hill", "CUSTOMER_NOT_REACHABLE", "hinglish", "9000000105"),
    "DEMO-CONFIRM-EN": ("Hearth & Hill", "CUSTOMER_NOT_REACHABLE", "hinglish", "9000000106"),
    "DEMO-CONFIRM-HINGLISH": ("Studio Finch", "COD_NOT_READY", "en", "9000000107"),
    "DEMO-TEXTING": ("Studio Finch", "CUSTOMER_NOT_REACHABLE", "en", "9000000108"),
    "DEMO-MIXED-LANGUAGE": ("Monsoon Goods", "CUSTOMER_NOT_REACHABLE", "hi", "9000000109"),
    "DEMO-SOUTH": ("Monsoon Goods", "ADDRESS_ISSUE", "ta", "9000000102"),
    "DEMO-CASH": ("Studio Finch", "COD_NOT_READY", "en", "9000000103"),
    "DEMO-RETURN": ("Hearth & Hill", "CUSTOMER_REFUSED", "hi", "9000000104"),
    "DEMO-ADDRESS-PARTIAL": ("Monsoon Goods", "ADDRESS_ISSUE", "en", "9000000110"),
    "DEMO-ADDRESS-PIN": ("Monsoon Goods", "ADDRESS_ISSUE", "hi", "9000000111"),
    "DEMO-TIME-MENU": ("Studio Finch", "CUSTOMER_NOT_REACHABLE", "ta", "9000000112"),
    "DEMO-CHANGE-REQUEST": ("Hearth & Hill", "CUSTOMER_NOT_REACHABLE", "hinglish", "9000000113"),
}
LOG = logging.getLogger("winster.demo")


class DemoGateway:
    replay_window_seconds = 120

    def __init__(self, connection) -> None:
        self.connection = connection
        self.quota = PostgresQuota(connection)
        self.seed_time = datetime.now(UTC) - timedelta(hours=1)

    async def find_ndr(self, awb, api_key) -> NdrEvent | None:
        self.check_key(api_key)
        if awb not in SHIPMENTS:
            return None
        brand, reason, language, phone = SHIPMENTS[awb]
        return NdrEvent.from_pilot({
            "awb": awb, "ndr_id": "demo-" + awb, "brand": brand, "reason_code": reason,
            "attempt_no": 1, "attempted_at": self.seed_time.isoformat(), "courier_remark": "Demo fixture",
            "payment_mode": "COD", "cod_amount": 799,
            "customer": {"preferred_language": language, "phone": phone}, "address": {},
        })

    async def pin_serviceable(self, api_key, pincode):
        self.check_key(api_key)
        async with self.transport(api_key) as transport:
            response = await transport.read(f"/demo/pincodes/{pincode}")
            return response.json()["serviceable"]

    async def send(self, api_key, kind, write, *, previously_dispatched, authorize):
        self.check_key(api_key)
        async with self.transport(api_key) as transport:
            await transport.write(
                "POST", f"/demo/shipments/{kind}", write,
                previously_dispatched=previously_dispatched, authorize=authorize,
            )

    @asynccontextmanager
    async def transport(self, key):
        async with httpx.AsyncClient(
            base_url="https://simulator.invalid", transport=httpx.MockTransport(partial(self.receive, api_key=key))
        ) as client:
            yield TmsTransport(
                client, api_key=key, quota_secret=b"winster-synthetic-quota-key", acquire=self.quota.acquire,
            )

    async def receive(self, request, *, api_key):
        name = request.url.path.rsplit("/", 1)[-1]
        if request.method == "GET":
            return httpx.Response(200, json={"serviceable": name in {"110016", "400021", "560038", "600020", "641012"}})
        key = request.headers["Idempotency-Key"]
        digest = hashlib.sha256(request.content).digest()
        tenant_digest = hashlib.sha256(api_key.encode()).digest()
        async with self.connection() as conn, conn.transaction():
            inserted = await (await conn.execute(
                """
                INSERT INTO demo_tms_bookings (idempotency_key, kind, body_digest, api_key_digest)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT DO NOTHING RETURNING idempotency_key
                """,
                (key, name, digest, tenant_digest),
            )).fetchone()
            if inserted is None:
                original = await (await conn.execute(
                    "SELECT kind, body_digest, api_key_digest FROM demo_tms_bookings WHERE idempotency_key = %s", (key,)
                )).fetchone()
                if original[:2] != (name, digest) or original[2] not in (None, tenant_digest):
                    return httpx.Response(409)
        if inserted and name == "reattempt":
            raise httpx.ReadError("Simulated lost response after booking", request=request)
        return httpx.Response(200, json={"accepted": True})

    @staticmethod
    def check_key(key):
        if key not in {DEMO_KEY, EVAL_KEY}:
            raise TmsRejected(401)


async def migrate(connection):
    async with connection() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('winster-demo-migrations', 0))")
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS demo_schema_migrations (
                filename text PRIMARY KEY, checksum bytea NOT NULL
            )
        """)
        for path in sorted((ROOT / "migrations").glob("*.sql")):
            contents = path.read_bytes()
            checksum = hashlib.sha256(contents).digest()
            row = await (await conn.execute(
                "SELECT checksum FROM demo_schema_migrations WHERE filename = %s", (path.name,)
            )).fetchone()
            if row is not None:
                if row[0] != checksum:
                    raise RuntimeError("An applied migration was edited")
                continue
            await conn.execute(contents.decode())
            await conn.execute("INSERT INTO demo_schema_migrations VALUES (%s, %s)", (path.name, checksum))
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS demo_tms_bookings (
                idempotency_key text PRIMARY KEY, kind text NOT NULL, body_digest bytea NOT NULL,
                api_key_digest bytea
            )
        """)
        await conn.execute("ALTER TABLE demo_tms_bookings ADD COLUMN IF NOT EXISTS api_key_digest bytea")
        await conn.execute("CREATE INDEX IF NOT EXISTS demo_tms_bookings_tenant ON demo_tms_bookings (api_key_digest)")


def build_demo():
    dsn = os.environ["WINSTER_DEMO_DATABASE_URL"]
    password = os.environ["WINSTER_DEMO_PASSWORD"]
    operator = os.environ.get("WINSTER_DEMO_OPERATOR", "Fatima").strip()
    secret = os.environ["WINSTER_DEMO_SECRET"].encode()
    if len(secret) < 32:
        raise ValueError("WINSTER_DEMO_SECRET needs at least 32 bytes")

    pool = AsyncConnectionPool(dsn, min_size=4, max_size=16, timeout=5, kwargs={"autocommit": True}, open=False)
    connection = pool.connection
    cipher = Fernet(base64.urlsafe_b64encode(hmac.digest(secret, b"demo-encryption", "sha256")))
    operational_key = os.environ.get("WINSTER_SANDBOX_API_KEY")
    sandbox_client = None
    gateway = DemoGateway(connection)
    poll_since = None
    if operational_key:
        if operational_key in {DEMO_KEY, EVAL_KEY}:
            raise ValueError("A sandbox tenant key is required")
        since = os.environ.get("WINSTER_NDR_SINCE")
        if since:
            poll_since = datetime.fromisoformat(since)
            if poll_since.utcoffset() is None:
                raise ValueError("WINSTER_NDR_SINCE must include a timezone")
        sandbox_client = httpx.AsyncClient(base_url=SANDBOX_URL, trust_env=False)
        gateway = SandboxGateway(
            sandbox_client, hmac.digest(secret, b"sandbox-quota", "sha256"),
            PostgresQuota(connection).acquire, replay_window_seconds=30,
        )
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip() or os.environ.get("gemini_api_key", "").strip()
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    model_client = interpreter = None
    if gemini_key:
        model_client = httpx.AsyncClient(
            base_url="https://generativelanguage.googleapis.com",
            headers={"x-goog-api-key": gemini_key}, trust_env=False,
        )
        interpreter = GeminiBookingInterpreter(
            model_client, os.environ.get("WINSTER_GEMINI_MODEL", "gemini-3.5-flash-lite"),
        )
    elif openai_key:
        model_client = httpx.AsyncClient(
            base_url="https://api.openai.com", headers={"Authorization": f"Bearer {openai_key}"}, trust_env=False,
        )
        interpreter = BookingInterpreter(model_client, os.environ.get("WINSTER_OPENAI_MODEL", "gpt-4.1-mini"))
    service = Conversations(
        connection, cipher, hmac.digest(secret, b"demo-identity", "sha256"), gateway,
        brands=parse_brand_policies(os.getenv("WINSTER_BRAND_POLICIES")),
        interpreter=interpreter,
    )
    operator_tenant = service.tenant_for_key(operational_key or DEMO_KEY)
    desk = Desk(service, operator_tenant)
    app = create_app(
        service, enable_eval=None if sandbox_client else False,
        desk_config=(desk, DeskAccess(operator, password, secure_cookie=bool(sandbox_client))),
        chat=CustomerChat(service), frontend=ROOT / "frontend" / "dist",
    )

    async def follow_ups():
        while True:
            try:
                await desk.sweep_followups()
                for _ in range(10):
                    if not await dispatch_one(service.actions, service._send):
                        break
            except psycopg.OperationalError as exc:
                LOG.warning("Demo worker will retry after %s", type(exc).__name__)
            await asyncio.sleep(5)

    async def poll_feed():
        async def fetch(cursor):
            page = await gateway.fetch_page(operational_key, cursor)
            return Page(tuple(event for event in page.items if event.attempted_at >= poll_since), page.next_cursor)

        while True:
            try:
                await service.poll_ndrs(operational_key, fetch)
            except (TmsError, IntakeError, psycopg.OperationalError) as exc:
                LOG.warning("NDR poll will retry after %s", type(exc).__name__)
            await asyncio.sleep(60)

    @asynccontextmanager
    async def lifespan(_app):
        async with pool, (sandbox_client or nullcontext()), (model_client or nullcontext()):
            await pool.wait(timeout=15)
            await migrate(connection)
            async with connection() as conn:
                tenants = await (await conn.execute("SELECT id FROM conversation_tenants")).fetchall()
            allowed = {service.tenant_for_key(key) for key in (DEMO_KEY, EVAL_KEY)}
            if sandbox_client:
                if any(tenant in allowed for (tenant,) in tenants):
                    raise RuntimeError("Use a separate database for the live sandbox")
                async with connection() as conn, conn.transaction():
                    await service._register_tenant(conn, operator_tenant, operational_key, False)
            else:
                if any(tenant not in allowed for (tenant,) in tenants):
                    raise RuntimeError("Use a separate database for the demo and keep its encryption secret stable")
                for awb in SHIPMENTS:
                    await service.start(awb, DEMO_KEY)
            tasks = [asyncio.create_task(follow_ups())]
            if poll_since is not None:
                tasks.append(asyncio.create_task(poll_feed()))
            try:
                yield
            finally:
                for task in tasks:
                    task.cancel()
                for task in tasks:
                    with suppress(asyncio.CancelledError):
                        await task

    app.router.lifespan_context = lifespan
    return app


if __name__ == "__main__":
    uvicorn.run(build_demo(), host="127.0.0.1", port=8765, access_log=False)
