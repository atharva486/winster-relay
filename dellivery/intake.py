"""Normalize pilot NDRs and persist bounded, restartable feed scans."""

import hmac
import json
from collections.abc import Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID, uuid4

from cryptography.fernet import Fernet
from psycopg import AsyncConnection

from dellivery.tms import Page, TmsPaginationError, pages


class IntakeError(Exception):
    """A feed record cannot be safely associated with one shipment."""


@dataclass(frozen=True)
class NdrEvent:
    awb: str = field(repr=False)
    external_id: str = field(repr=False)
    attempt_no: int
    attempted_at: datetime
    context: bytes = field(repr=False)

    @classmethod
    def from_pilot(cls, row: Mapping[str, object]) -> "NdrEvent":
        """Decode the supplied fixture schema. The live adapter owns wire mapping."""
        try:
            awb = row["awb"]
            external_id = row["ndr_id"]
            attempt = row["attempt_no"]
            attempted_at = datetime.fromisoformat(row["attempted_at"])
            if (
                not isinstance(awb, str) or not awb.strip()
                or not isinstance(external_id, str) or not external_id.strip()
                or type(attempt) is not int or attempt < 1
                or attempted_at.utcoffset() is None
            ):
                raise ValueError
            context = {
                name: row[name] for name in (
                    "awb", "ndr_id", "brand", "reason_code", "courier_remark",
                    "payment_mode", "cod_amount", "customer", "address",
                )
            }
            return cls(
                awb.strip(), external_id.strip(), attempt, attempted_at,
                json.dumps(context, ensure_ascii=False).encode(),
            )
        except (KeyError, OverflowError, TypeError, ValueError):
            raise IntakeError("Invalid pilot NDR record") from None


class NdrIntake:
    def __init__(
        self,
        connection: Callable[[], AbstractAsyncContextManager[AsyncConnection]],
        cipher: Fernet,
        identity_secret: bytes,
    ) -> None:
        if not identity_secret:
            raise ValueError("An NDR identity secret is required")
        self._connection = connection
        self._cipher = cipher
        self._identity_secret = identity_secret

    def _digest(self, tenant: UUID, kind: bytes, value: str) -> bytes:
        return hmac.digest(
            self._identity_secret, tenant.bytes + kind + value.encode(), "sha256"
        )

    async def resolve_incident(
        self, conn: AsyncConnection, tenant: UUID, event: NdrEvent
    ) -> tuple[UUID, UUID, UUID | None, bytes]:
        return await (await conn.execute(
            """
            SELECT i.shipment_id, i.id, s.active_incident_id, i.sealed_context
            FROM ndr_incidents i JOIN ndr_shipments s ON s.id = i.shipment_id
            WHERE i.tenant_id = %s AND i.ndr_digest = %s
            FOR UPDATE OF s
            """,
            (tenant, self._digest(tenant, b"ndr:", event.external_id)),
        )).fetchone()

    async def ingest(self, conn: AsyncConnection, tenant: UUID, event: NdrEvent, *, historical: bool) -> bool:
        context = json.loads(event.context)
        async with conn.transaction():
            awb = self._digest(tenant, b"awb:", event.awb)
            external_id = self._digest(tenant, b"ndr:", event.external_id)
            await conn.execute(
                """
                INSERT INTO ndr_shipments (id, tenant_id, awb_digest) VALUES (%s, %s, %s)
                ON CONFLICT (tenant_id, awb_digest) DO NOTHING
                """,
                (uuid4(), tenant, awb),
            )
            shipment, = await (await conn.execute(
                """
                SELECT id FROM ndr_shipments
                WHERE tenant_id = %s AND awb_digest = %s FOR UPDATE
                """,
                (tenant, awb),
            )).fetchone()
            incident = uuid4()
            inserted = await (await conn.execute(
                """
                INSERT INTO ndr_incidents
                    (id, tenant_id, shipment_id, ndr_digest, attempt_no, attempted_at,
                     historical, sealed_context, brand, reason_code)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, ndr_digest) DO NOTHING RETURNING id
                """,
                (
                    incident, tenant, shipment, external_id, event.attempt_no,
                    event.attempted_at, historical, self._cipher.encrypt(event.context),
                    context.get("brand"), context.get("reason_code"),
                ),
            )).fetchone()
            if inserted is None:
                existing_shipment, = await (await conn.execute(
                    "SELECT shipment_id FROM ndr_incidents WHERE tenant_id = %s AND ndr_digest = %s",
                    (tenant, external_id),
                )).fetchone()
                if existing_shipment != shipment:
                    raise IntakeError("NDR identity was reported for multiple shipments")
                return False

            latest = await (await conn.execute(
                """
                SELECT id, attempt_no, attempted_at FROM ndr_incidents
                WHERE shipment_id = %s ORDER BY attempt_no DESC, attempted_at DESC LIMIT 2
                """,
                (shipment,),
            )).fetchall()
            # Two distinct events tied for the latest attempt require operator review.
            active = None if len(latest) == 2 and latest[0][1:] == latest[1][1:] else latest[0][0]
            await conn.execute(
                "UPDATE ndr_shipments SET active_incident_id = %s WHERE id = %s",
                (active, shipment),
            )
            return True

    async def scan(
        self,
        tenant: UUID,
        fetch: Callable[[str | None], Awaitable[Page[NdrEvent]]],
        *,
        historical: bool,
        resumable_cursors: bool,
    ) -> int | None:
        """Commit one page at a time. Return None when another scan owns the tenant."""
        async with self._connection() as conn:
            locked = False
            try:
                async with conn.transaction():
                    locked, = await (await conn.execute(
                        "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))",
                        (f"ndr-scan:{tenant}",),
                    )).fetchone()
                if not locked:
                    return None
                return await self._scan(conn, tenant, fetch, historical, resumable_cursors)
            finally:
                if locked:
                    async with conn.transaction():
                        await conn.execute(
                            "SELECT pg_advisory_unlock(hashtextextended(%s, 0))",
                            (f"ndr-scan:{tenant}",),
                        )

    async def _scan(self, conn, tenant, fetch, historical, resumable_cursors) -> int:
        cursor = None
        if resumable_cursors:
            async with conn.transaction():
                saved = await (await conn.execute(
                    "SELECT sealed_cursor FROM ndr_poll_progress WHERE tenant_id = %s AND historical = %s",
                    (tenant, historical),
                )).fetchone()
                if saved and saved[0] is not None:
                    cursor = self._cipher.decrypt(saved[0]).decode()
        else:
            async with conn.transaction():
                await conn.execute(
                    "DELETE FROM ndr_poll_progress WHERE tenant_id = %s AND historical = %s",
                    (tenant, historical),
                )

        count = 0
        try:
            async for page in pages(fetch, start_cursor=cursor):
                async with conn.transaction():
                    for event in page.items:
                        count += await self.ingest(conn, tenant, event, historical=historical)
                    if resumable_cursors:
                        await self._save_cursor(conn, tenant, historical, page.next_cursor)
        except TmsPaginationError:
            if resumable_cursors:
                async with conn.transaction():
                    await self._save_cursor(conn, tenant, historical, None)
            raise
        return count

    async def _save_cursor(self, conn, tenant, historical, cursor) -> None:
        await conn.execute(
            """
            INSERT INTO ndr_poll_progress (tenant_id, historical, sealed_cursor)
            VALUES (%s, %s, %s)
            ON CONFLICT (tenant_id, historical) DO UPDATE SET sealed_cursor = EXCLUDED.sealed_cursor
            """,
            (tenant, historical, self._cipher.encrypt(cursor.encode()) if cursor is not None else None),
        )
