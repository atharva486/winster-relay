"""Durable TMS actions and one bounded dispatch cycle."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

from cryptography.fernet import Fernet, InvalidToken
from psycopg import AsyncConnection, errors
from psycopg.pq import TransactionStatus

from dellivery.tms import TmsDispatchBlocked, TmsRejected, TmsUnavailable, TmsWriteUncertain, Write

ActionKind = Literal["reattempt", "address_update", "prepaid", "rto", "opt_out"]
DispatchOutcome = Literal["acknowledged", "rejected", "reconcile", "queued", "cancelled"]


class ActionConflict(Exception):
    """An existing action must be used or resolved before proceeding."""


class ActionNoLongerEligible(Exception):
    """A local business rule blocks a previously confirmed write."""


@dataclass(frozen=True)
class ConfirmedAction:
    tenant_id: UUID
    shipment_id: UUID
    incident_id: UUID
    proposal_revision: int
    owner_revision: int
    kind: ActionKind
    body: bytes = field(repr=False)
    replay_window_seconds: int | None = None


@dataclass(frozen=True)
class ClaimedAction:
    id: UUID
    tenant_id: UUID
    shipment_id: UUID
    kind: ActionKind
    owner_revision: int
    claim_no: int
    previously_dispatched: bool
    replay_until: datetime | None
    encrypted_body: bytes = field(repr=False)


class ActionStore:
    def __init__(
        self,
        connection: Callable[[], AbstractAsyncContextManager[AsyncConnection]],
        cipher: Fernet,
        *, on_acknowledged: Callable[[AsyncConnection, ClaimedAction], Awaitable[None]] | None = None,
    ) -> None:
        self._connection = connection
        self._cipher = cipher
        self._on_acknowledged = on_acknowledged

    async def enqueue(self, conn: AsyncConnection, action: ConfirmedAction) -> UUID:
        """Call inside the same transaction that records customer confirmation."""
        if conn.info.transaction_status != TransactionStatus.INTRANS:
            raise ValueError("Enqueue actions inside the confirmation transaction")
        action_id = uuid4()
        # A savepoint lets callers handle a conflicting shipment write without aborting
        # the transaction that holds the customer turn.
        try:
            async with conn.transaction():
                inserted = await (await conn.execute(
                    """
                    INSERT INTO tms_actions (
                        id, tenant_id, shipment_id, incident_id, proposal_revision,
                        owner_revision, kind, encrypted_body, replay_window_seconds
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (tenant_id, incident_id, proposal_revision, kind) DO NOTHING
                    RETURNING id
                    """,
                    (
                        action_id, action.tenant_id, action.shipment_id, action.incident_id,
                        action.proposal_revision, action.owner_revision, action.kind,
                        self._cipher.encrypt(action.body), action.replay_window_seconds,
                    ),
                )).fetchone()
                if inserted is not None:
                    await _record_event(conn, action_id, "queued", 0)
                    return action_id
        except errors.UniqueViolation as exc:
            if exc.diag.constraint_name != "tms_actions_one_open_shipment_write":
                raise

        existing = await (await conn.execute(
            """
            SELECT id, shipment_id, owner_revision, encrypted_body, replay_window_seconds
            FROM tms_actions
            WHERE tenant_id = %s AND incident_id = %s AND proposal_revision = %s AND kind = %s
            """,
            (action.tenant_id, action.incident_id, action.proposal_revision, action.kind),
        )).fetchone()
        if existing is None:
            raise ActionConflict("Shipment already has an active TMS action")
        action_id, shipment, owner, encrypted_body, window = existing
        if (
            shipment != action.shipment_id
            or owner != action.owner_revision
            or window != action.replay_window_seconds
            or self._cipher.decrypt(encrypted_body) != action.body
        ):
            raise ActionConflict("An existing confirmation has different action details")
        return action_id

    async def claim(self, action_id: UUID | None = None) -> ClaimedAction | None:
        while True:
            async with self._connection() as conn, conn.transaction():
                row = await (await conn.execute(
                    """
                    WITH candidate AS (
                        SELECT a.id, a.first_dispatched_at IS NOT NULL AS previously_dispatched,
                               CASE
                                   WHEN a.kind = 'opt_out' OR (
                                       s.active_incident_id = a.incident_id AND NOT EXISTS (
                                           SELECT 1 FROM conversations c
                                           LEFT JOIN contact_preferences p ON p.tenant_id = c.tenant_id
                                               AND p.contact_digest = c.contact_digest
                                           WHERE c.tenant_id = a.tenant_id AND c.incident_id = a.incident_id
                                               AND (p.opted_out OR c.handoff)
                                       )
                                   )
                                       THEN 'dispatching'
                                   WHEN a.first_dispatched_at IS NOT NULL THEN 'reconcile'
                                   ELSE 'cancelled'
                               END AS next_status
                        FROM tms_actions AS a
                        JOIN ndr_shipments AS s ON s.tenant_id = a.tenant_id AND s.id = a.shipment_id
                        WHERE (a.status = 'queued' AND a.available_at <= clock_timestamp()
                            OR a.status = 'dispatching' AND a.lease_until <= clock_timestamp())
                            AND (%(id)s::uuid IS NULL OR a.id = %(id)s)
                        ORDER BY (a.kind = 'opt_out') DESC, COALESCE(a.lease_until, a.available_at), a.id
                        LIMIT 1 FOR UPDATE OF a, s SKIP LOCKED
                    )
                    UPDATE tms_actions AS a
                    SET status = candidate.next_status,
                        first_dispatched_at = CASE WHEN candidate.next_status = 'dispatching'
                            THEN COALESCE(a.first_dispatched_at, clock_timestamp())
                            ELSE a.first_dispatched_at END,
                        lease_until = CASE WHEN candidate.next_status = 'dispatching'
                            THEN clock_timestamp() + INTERVAL '45 seconds' END,
                        claim_no = a.claim_no + 1
                    FROM candidate
                    WHERE a.id = candidate.id
                    RETURNING a.status, a.id, a.tenant_id, a.shipment_id, a.kind, a.owner_revision,
                              a.claim_no, candidate.previously_dispatched,
                              a.first_dispatched_at + a.replay_window_seconds * INTERVAL '1 second',
                              a.encrypted_body
                    """,
                    {"id": action_id},
                )).fetchone()
                if row is None:
                    return None
                status, *fields = row
                claim = ClaimedAction(*fields)
                if status == "dispatching":
                    await _record_event(conn, claim.id, status, claim.claim_no)
                    return claim
                await _record_event(conn, claim.id, f"incident_ineligible_{status}", claim.claim_no)

    async def finish(self, claim: ClaimedAction, outcome: DispatchOutcome) -> bool:
        if outcome == "queued" and claim.previously_dispatched:
            raise ValueError("An ambiguous prior dispatch cannot be reset")
        async with self._connection() as conn, conn.transaction():
            result = await conn.execute(
                """
                UPDATE tms_actions
                SET status = %(outcome)s,
                    lease_until = NULL,
                    available_at = clock_timestamp() + INTERVAL '15 seconds',
                    first_dispatched_at = CASE WHEN %(outcome)s = 'queued' THEN NULL
                                               ELSE first_dispatched_at END
                WHERE id = %(id)s AND claim_no = %(claim_no)s AND status = 'dispatching'
                """,
                {"outcome": outcome, "id": claim.id, "claim_no": claim.claim_no},
            )
            if result.rowcount == 0:
                return False
            await _record_event(conn, claim.id, outcome, claim.claim_no)
            if outcome == "acknowledged" and self._on_acknowledged is not None:
                await self._on_acknowledged(conn, claim)
            return True

    def open_write(self, claim: ClaimedAction) -> Write:
        return Write(str(claim.id), self._cipher.decrypt(claim.encrypted_body), claim.replay_until)


async def dispatch_one(
    store: ActionStore,
    send: Callable[[ClaimedAction, Write], Awaitable[None]],
    *, action_id: UUID | None = None,
) -> bool:
    """Send one claim. The adapter returns only after authoritative acknowledgement."""
    claim = await store.claim(action_id)
    if claim is None:
        return False

    outcome: DispatchOutcome
    try:
        timeout = 30.0
        if claim.previously_dispatched:
            if claim.replay_until is None:
                raise TmsWriteUncertain("No verified replay window")
            timeout = min(timeout, (claim.replay_until - datetime.now(UTC)).total_seconds())
            if timeout <= 0:
                raise TmsWriteUncertain("The verified replay window expired")
        async with asyncio.timeout(timeout):
            await send(claim, store.open_write(claim))
        outcome = "acknowledged"
    except (TmsRejected, ActionNoLongerEligible):
        outcome = "reconcile" if claim.previously_dispatched else "rejected"
    except TmsDispatchBlocked:
        outcome = "reconcile" if claim.previously_dispatched else "cancelled"
    except TmsUnavailable:
        outcome = "reconcile" if claim.previously_dispatched else "queued"
    except (TmsWriteUncertain, InvalidToken, TimeoutError):
        outcome = "reconcile"
    await store.finish(claim, outcome)
    return True


async def _record_event(
    conn: AsyncConnection, action_id: UUID, event: str, claim_no: int
) -> None:
    await conn.execute(
        "INSERT INTO tms_action_events (action_id, event, claim_no) VALUES (%s, %s, %s)",
        (action_id, event, claim_no),
    )
