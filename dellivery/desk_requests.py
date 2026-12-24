"""Confirmed-booking change requests under workflow policies Section 4.

A desk request is a review record, never an automatic TMS amendment. It links to
one tenant/incident, keeps the TMS-acknowledged slot visible, and is classified
against the midnight IST calendar cutoff at the start of the booked date.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID

from psycopg import errors

from dellivery.errors import ConversationError
from dellivery.scheduling import IST, contains, normalize, parse_slot

SLOTS = ("morning", "afternoon", "evening")
OPEN_STATUS = "pending"

DESK_PHRASES = (
    "delivery desk", "talk to the desk", "speak to the desk", "talk to a person",
    "speak to a person", "talk to an agent", "speak to an agent", "human agent",
    "customer service", "delivery team", "supervisor", "operator",
    "डिलीवरी टीम", "डिलीवरी डेस्क", "குழுவிடம்", "விநியோகக் குழு",
)
CHANGE_PHRASES = (
    "change", "changed", "moving", "move", "reschedule", "shift", "postpone",
    "swap", "different day", "different slot", "another day", "another slot",
    "not tomorrow", "instead", "badalna", "badlo", "badal", "badal ke",
    "bdlo", "badaliye", "बदल", "बदलें", "बदलना", "मूव", "मार्क",
    "மாற்ற", "மாற்று", "மாறி", "வேறு நாள்", "வேறு நேரம்",
)


def is_desk_request(text: str) -> bool:
    normalized = normalize(text)
    return contains(normalized, DESK_PHRASES)


def is_change_request(text: str) -> bool:
    normalized = normalize(text)
    return contains(normalized, CHANGE_PHRASES)


def classify_review(original_date: date, timestamp: datetime) -> tuple[str, int]:
    """Return (review_kind, priority) using the IST calendar date of the request."""
    request_date = timestamp.astimezone(IST).date()
    if request_date < original_date:
        return "standard", 0
    if request_date == original_date:
        return "same_day", 2
    return "missed_window", 1


def requested_replacement(text: str, today: date, pending_clock=None) -> tuple[date | None, str | None]:
    """Extract a proposed replacement day/slot from free text without changing it."""
    details = parse_slot(normalize(text), today, pending_clock)
    return details.day, details.slot


@dataclass(frozen=True)
class DeskRequest:
    id: UUID
    tenant_id: UUID
    incident_id: UUID
    shipment_id: UUID
    request_revision: int
    original_date: date
    original_slot: str
    requested_date: date | None
    requested_slot: str | None
    request_timestamp: datetime
    review_kind: str
    priority: int
    owner_name: str | None
    status: str
    outcome: str | None
    evidence: str | None
    updated_date: date | None
    updated_slot: str | None


REQUEST_COLUMNS = (
    "id, tenant_id, incident_id, shipment_id, request_revision, original_date, original_slot, "
    "requested_date, requested_slot, request_timestamp, review_kind, priority, owner_name, "
    "status, outcome, evidence, updated_date, updated_slot"
)


REQUEST_FIELDS = tuple(DeskRequest.__annotations__)


def _row_to_request(row) -> DeskRequest:
    if isinstance(row, dict):
        return DeskRequest(**{field: row[field] for field in REQUEST_FIELDS})
    return DeskRequest(**dict(zip(REQUEST_FIELDS, row)))


class DeskRequests:
    def __init__(self, connection: Callable, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self.connection = connection
        self.clock = clock

    @staticmethod
    async def _event(conn, tenant: UUID, incident: UUID, event: str, operator: str | None = None) -> None:
        await conn.execute(
            """
            INSERT INTO desk_events (conversation_id, event, operator_name)
            SELECT c.id, %s, %s FROM conversations c
            WHERE c.tenant_id = %s AND c.incident_id = %s
            """,
            (event, operator, tenant, incident),
        )

    async def get_open(self, conn, tenant: UUID, incident: UUID) -> DeskRequest | None:
        row = await (await conn.execute(
            f"SELECT {REQUEST_COLUMNS} FROM desk_requests "
            "WHERE tenant_id = %s AND incident_id = %s AND status = %s FOR UPDATE",
            (tenant, incident, OPEN_STATUS),
        )).fetchone()
        return None if row is None else _row_to_request(row)

    async def create_or_revise(
        self, conn, *, tenant: UUID, incident: UUID, shipment: UUID,
        original_date: date, original_slot: str,
        requested_date: date | None = None, requested_slot: str | None = None,
    ) -> DeskRequest:
        """Create one open request, or atomically revise the current one.

        An identical retry returns the same request. A revised replacement bumps
        request_revision; concurrent inserts are serialized by the partial unique index.
        """
        timestamp = self.clock()
        review_kind, priority = classify_review(original_date, timestamp)
        current = await self.get_open(conn, tenant, incident)
        if current is None:
            try:
                async with conn.transaction():
                    inserted = await (await conn.execute(
                        f"""
                        INSERT INTO desk_requests (
                            id, tenant_id, incident_id, shipment_id, original_date, original_slot,
                            requested_date, requested_slot, request_timestamp, review_kind, priority
                        ) VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        RETURNING {REQUEST_COLUMNS}
                        """,
                        (tenant, incident, shipment, original_date, original_slot,
                         requested_date, requested_slot, timestamp, review_kind, priority),
                    )).fetchone()
                    request = _row_to_request(inserted)
                    await self._event(conn, tenant, incident, "desk_request_created")
                    return request
            except errors.UniqueViolation as exc:
                if exc.diag.constraint_name != "desk_requests_one_open_per_incident":
                    raise
                current = await self.get_open(conn, tenant, incident)
                if current is None:
                    raise

        if (current.requested_date, current.requested_slot) == (requested_date, requested_slot):
            return current
        return await self.revise(conn, current, requested_date=requested_date, requested_slot=requested_slot)

    async def revise(
        self, conn, request: DeskRequest, *,
        requested_date: date | None, requested_slot: str | None,
        expected_revision: int | None = None,
    ) -> DeskRequest:
        """Apply a replacement against the current request revision.

        A stale revision reloads the latest request before another edit.
        """
        for _ in range(2):
            if (request.requested_date, request.requested_slot) == (requested_date, requested_slot):
                return request
            revision = expected_revision if expected_revision is not None else request.request_revision
            if revision != request.request_revision:
                latest = await self.get_open(conn, request.tenant_id, request.incident_id)
                if latest is None:
                    raise ConversationError(409)
                request = latest
                if (request.requested_date, request.requested_slot) == (requested_date, requested_slot):
                    return request
                revision = request.request_revision
            timestamp = self.clock()
            review_kind, priority = classify_review(request.original_date, timestamp)
            row = await (await conn.execute(
                f"""
                UPDATE desk_requests
                SET requested_date = %s, requested_slot = %s, request_revision = request_revision + 1,
                    request_timestamp = %s, review_kind = %s, priority = %s
                WHERE id = %s AND status = %s AND request_revision = %s
                RETURNING {REQUEST_COLUMNS}
                """,
                (requested_date, requested_slot, timestamp, review_kind, priority,
                 request.id, OPEN_STATUS, revision),
            )).fetchone()
            if row is not None:
                await self._event(conn, request.tenant_id, request.incident_id, "desk_request_revised")
                return _row_to_request(row)
            latest = await self.get_open(conn, request.tenant_id, request.incident_id)
            if latest is None or latest.request_revision == request.request_revision:
                raise ConversationError(409)
            request = latest
        raise ConversationError(409)

    async def close(
        self, conn, request: DeskRequest, *, status: str, outcome: str | None = None,
        evidence: str | None = None, updated_date: date | None = None,
        updated_slot: str | None = None, expected_revision: int | None = None,
        operator: str | None = None,
    ) -> DeskRequest:
        """Close a request when dispatch confirms a change or records that it could not be made."""
        if expected_revision is not None and expected_revision != request.request_revision:
            raise ConversationError(409)
        row = await (await conn.execute(
            f"""
            UPDATE desk_requests
            SET status = %s, outcome = %s, evidence = %s, updated_date = %s, updated_slot = %s,
                owner_name = coalesce(%s, owner_name)
            WHERE id = %s AND status = %s AND request_revision = %s
            RETURNING {REQUEST_COLUMNS}
            """,
            (status, outcome, evidence, updated_date, updated_slot, operator,
             request.id, OPEN_STATUS, request.request_revision),
        )).fetchone()
        if row is None:
            raise ConversationError(409)
        await self._event(conn, request.tenant_id, request.incident_id, f"desk_request_{status}", operator)
        return _row_to_request(row)
