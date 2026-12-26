"""Tenant-scoped desk reads, takeover, operator replies and inbox reminders."""

import base64
import json
from datetime import date, datetime, timedelta
from uuid import UUID

from psycopg.rows import dict_row

from dellivery.conversations import ConversationError, Conversations
from dellivery.desk_requests import SLOTS
from dellivery.outcomes import contains_payment_credentials
from dellivery.policy import FINANCIAL
from dellivery.scheduling import contains, normalize

REMINDER = {
    "en": "Would you like help with your delivery? Reply here when convenient.",
    "hinglish": "Delivery mein madad chahiye? Jab theek lage, yahin reply karein.",
    "hi": "क्या आपको डिलीवरी में मदद चाहिए? सुविधा होने पर यहाँ जवाब दें।",
    "ta": "விநியோகத்தில் உதவி வேண்டுமா? வசதியானபோது இங்கே பதிலளிக்கவும்.",
}
CONCISE_REMINDER = {
    "en": "Need help with this delivery? Reply here.",
    "hinglish": "Delivery ke liye madad chahiye? Yahin reply karein.",
    "hi": "डिलीवरी में मदद चाहिए? यहाँ जवाब दें।",
    "ta": "விநியோகத்தில் உதவி வேண்டுமா? இங்கே பதிலளிக்கவும்.",
}
CLOSED = ("resolved", "suppressed", "superseded")


class Desk:
    def __init__(
        self, conversations: Conversations, tenant_id: UUID, *,
        reminder_after: timedelta = timedelta(hours=2), handoff_after: timedelta = timedelta(hours=24),
    ) -> None:
        if not timedelta(0) < reminder_after < handoff_after:
            raise ValueError("Handoff must follow a positive reminder delay")
        self.conversations = conversations
        self.tenant_id = tenant_id
        self.connection = conversations.connection
        self.requests = conversations.requests
        self.reminder_after = reminder_after
        self.handoff_after = handoff_after

    async def cases(
        self, *, brand=None, reason=None, language=None, status=None, owner=None, cursor=None
    ) -> dict:
        after = _decode_cursor(cursor)
        async with self.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                WITH filtered AS (
                    SELECT *, status = ANY(%(closed)s) AS closed
                    FROM desk_cases
                    WHERE tenant_id = %(tenant)s
                        AND (%(brand)s::text IS NULL OR brand = %(brand)s)
                        AND (%(reason)s::text IS NULL OR reason_code = %(reason)s)
                        AND (%(language)s::text IS NULL OR language = %(language)s)
                        AND (%(status)s::text IS NULL OR status = %(status)s)
                        AND (%(owner)s::text IS NULL OR coalesce(owner_name, '') = %(owner)s)
                )
                SELECT id::text, shipment_id::text, incident_id::text, language, owner_name,
                       brand, reason_code, attempt_no, attempted_at, action_status, status, closed,
                       desk_request_id::text, request_revision, original_date, original_slot,
                       requested_date, requested_slot, request_timestamp, review_kind,
                       request_priority, request_owner, request_status, outcome, evidence,
                       updated_date, updated_slot
                FROM filtered
                WHERE %(after_at)s::timestamptz IS NULL
                   OR (closed, attempted_at, id) > (%(after_closed)s, %(after_at)s, %(after_id)s)
                ORDER BY closed, attempted_at, id LIMIT 51
                """,
                {
                    "tenant": self.tenant_id, "closed": list(CLOSED), "brand": brand, "reason": reason,
                    "language": language, "status": status, "owner": owner,
                    "after_closed": after[0], "after_at": after[1], "after_id": after[2],
                },
            )
            rows = await cur.fetchall()
        next_cursor = _encode_cursor(rows[49]) if len(rows) == 51 else None
        cases = [{key: value for key, value in row.items() if key != "closed"} for row in rows[:50]]
        return {"cases": cases, "next_cursor": next_cursor}

    async def timeline(self, conversation_id: UUID) -> dict:
        async with self.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                "SELECT * FROM desk_cases WHERE tenant_id = %s AND id = %s",
                (self.tenant_id, conversation_id),
            )
            case = await cur.fetchone()
            if case is None:
                raise ConversationError(404)
            await cur.execute(
                """
                SELECT 'ndr' AS event, attempted_at AS time, NULL::text AS actor, NULL::bytea AS sealed_text,
                       NULL::text AS action, id AS incident_id, id::text AS sequence
                FROM ndr_incidents WHERE tenant_id = %s AND shipment_id = %s
                UNION ALL
                SELECT m.role, m.created_at, NULL, m.sealed_text, NULL, c.incident_id, m.id::text
                FROM conversation_messages m JOIN conversations c ON c.id = m.conversation_id
                WHERE c.tenant_id = %s AND c.shipment_id = %s
                UNION ALL
                SELECT e.event, e.occurred_at, NULL, NULL, a.kind, a.incident_id, e.id::text
                FROM tms_action_events e JOIN tms_actions a ON a.id = e.action_id
                WHERE a.tenant_id = %s AND a.shipment_id = %s
                UNION ALL
                SELECT e.event, e.occurred_at, e.operator_name, NULL, NULL, c.incident_id, e.id::text
                FROM desk_events e JOIN conversations c ON c.id = e.conversation_id
                WHERE c.tenant_id = %s AND c.shipment_id = %s
                ORDER BY time, sequence
                """,
                (self.tenant_id, case["shipment_id"]) * 4,
            )
            events = await cur.fetchall()
        for entry in events:
            encrypted = entry.pop("sealed_text")
            if encrypted is not None:
                entry["text"] = self.conversations.cipher.decrypt(encrypted).decode()
        case.pop("tenant_id")
        return {"case": case, "events": events}

    async def metrics(self) -> dict:
        async with self.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT count(*) AS eligible,
                       count(*) FILTER (WHERE opener.at IS NOT NULL) AS chat_ready,
                       count(*) FILTER (WHERE c.chat_opened_at IS NOT NULL) AS chat_opened,
                       count(*) FILTER (WHERE customer.at IS NOT NULL) AS replied,
                       count(*) FILTER (WHERE a.at IS NOT NULL) AS resolved,
                       count(*) FILTER (WHERE a.recovered) AS recovery_actions,
                       percentile_cont(0.5) WITHIN GROUP (
                           ORDER BY extract(epoch FROM a.at - d.attempted_at)
                       ) AS median_resolution_seconds
                FROM desk_cases d JOIN conversations c ON c.id = d.id
                LEFT JOIN LATERAL (
                    SELECT min(created_at) AS at FROM conversation_messages
                    WHERE conversation_id = d.id AND role = 'opener'
                ) opener ON true
                LEFT JOIN LATERAL (
                    SELECT min(created_at) AS at FROM conversation_messages
                    WHERE conversation_id = d.id AND role = 'customer'
                ) customer ON true
                LEFT JOIN LATERAL (
                    SELECT min(e.occurred_at) AS at,
                           bool_or(ta.kind IN ('reattempt', 'address_update', 'prepaid')) AS recovered
                    FROM tms_actions ta JOIN tms_action_events e ON e.action_id = ta.id
                    WHERE ta.tenant_id = d.tenant_id AND ta.incident_id = d.incident_id
                        AND ta.kind <> 'opt_out' AND e.event = 'acknowledged'
                ) a ON true
                WHERE d.tenant_id = %s AND NOT d.historical AND NOT d.is_evaluation
                    AND opener.at IS NOT NULL
                """,
                (self.tenant_id,),
            )
            result = await cur.fetchone()
        eligible = result["eligible"]
        result["cohort"] = "non-evaluation conversations with an opener"
        result["recovery_action_pct"] = 100 * result["recovery_actions"] / eligible if eligible else None
        result["contacted"] = None
        result["verified_rescued_pct"] = None
        return result

    async def takeover(self, conversation_id: UUID, operator: str) -> dict:
        async with self.connection() as conn, conn.transaction():
            (
                owner, revision, contact, active, incident, action_id, action_status,
                request_status, request_id,
            ) = await self._locked_case(conn, conversation_id)
            open_request = request_status in {"pending", "contact_only"}
            if not active or action_status == "acknowledged" and not open_request:
                raise ConversationError(409)
            if owner is not None:
                if owner != operator:
                    raise ConversationError(409)
                return {"owner": owner, "owner_revision": revision}
            if contact is not None and (await self.conversations._preference(conn, self.tenant_id, contact))[0]:
                raise ConversationError(409)
            await conn.execute(
                """
                UPDATE conversations SET owner_name = %s, owner_revision = owner_revision + 1,
                    handoff = true, awaiting_confirmation = false WHERE id = %s
                """,
                (operator, conversation_id),
            )
            if request_id is not None:
                await conn.execute(
                    "UPDATE desk_requests SET owner_name = %s WHERE id = %s AND status = 'pending'",
                    (operator, request_id),
                )
            if action_id is not None:
                await self.conversations._withdraw_pending(conn, action_id, event="cancelled_by_takeover")
            await conn.execute(
                "INSERT INTO desk_events (conversation_id, event, operator_name) VALUES (%s, 'takeover', %s)",
                (conversation_id, operator),
            )
            return {"owner": operator, "owner_revision": revision + 1}

    async def reply(self, conversation_id: UUID, operator: str, text: str) -> None:
        normalized = normalize(text)
        if not normalized or contains_payment_credentials(normalized) or contains(normalized, FINANCIAL):
            raise ConversationError(422)
        async with self.connection() as conn, conn.transaction():
            (
                owner, _, contact, active, _, _, action_status,
                request_status, _,
            ) = await self._locked_case(conn, conversation_id)
            open_request = request_status in {"pending", "contact_only"}
            if (
                owner != operator or not active or contact is None
                or action_status in {"dispatching", "reconcile"}
                or action_status == "acknowledged" and not open_request
            ):
                raise ConversationError(409)
            if (await self.conversations._preference(conn, self.tenant_id, contact))[0]:
                raise ConversationError(409)
            await self.conversations._record(conn, conversation_id, "operator", text)

    async def revise_request(
        self, conversation_id: UUID, operator: str, *,
        requested_date: date | None, requested_slot: str | None,
        expected_revision: int | None = None,
    ) -> dict:
        """Revise the replacement on an open desk request under ownership and STOP guards."""
        if requested_slot is not None and requested_slot not in SLOTS:
            raise ConversationError(422)
        if expected_revision is not None and expected_revision < 1:
            raise ConversationError(422)
        async with self.connection() as conn, conn.transaction():
            (
                owner, _, contact, active, incident, _, action_status,
                request_status, _,
            ) = await self._locked_case(conn, conversation_id)
            await self._guard_request_access(
                conn, operator, contact, active, action_status, request_status, owner,
            )
            request = await self.requests.get_open(conn, self.tenant_id, incident)
            if request is None:
                raise ConversationError(409)
            revised = await self.requests.revise(
                conn, request, requested_date=requested_date, requested_slot=requested_slot,
                expected_revision=expected_revision,
            )
            return {"desk_request": revised}

    async def progress_request(
        self, conversation_id: UUID, operator: str, *, status: str,
        outcome: str | None = None, evidence: str | None = None,
        updated_date: date | None = None, updated_slot: str | None = None,
        expected_revision: int | None = None,
    ) -> dict:
        """Close a desk request after dispatch evidence or a recorded inability to change."""
        if status not in {"approved", "rejected", "cancelled"}:
            raise ConversationError(422)
        if status == "approved" and (
            not evidence or not evidence.strip() or updated_date is None or updated_slot not in SLOTS
        ):
            raise ConversationError(422)
        if status == "rejected" and not outcome:
            raise ConversationError(422)
        if expected_revision is not None and expected_revision < 1:
            raise ConversationError(422)
        async with self.connection() as conn, conn.transaction():
            (
                owner, _, contact, active, incident, _, action_status,
                request_status, _,
            ) = await self._locked_case(conn, conversation_id)
            await self._guard_request_access(
                conn, operator, contact, active, action_status, request_status, owner,
            )
            request = await self.requests.get_open(conn, self.tenant_id, incident)
            if request is None:
                raise ConversationError(409)
            closed = await self.requests.close(
                conn, request, status=status, outcome=outcome, evidence=evidence,
                updated_date=updated_date, updated_slot=updated_slot,
                expected_revision=expected_revision, operator=operator,
            )
            return {"desk_request": closed}

    async def _guard_request_access(
        self, conn, operator: str, contact, active: bool,
        action_status: str | None, request_status: str | None, owner: str | None,
    ) -> None:
        if (
            owner != operator or not active or action_status != "acknowledged"
            or request_status != "pending" or contact is None
        ):
            raise ConversationError(409)
        if (await self.conversations._preference(conn, self.tenant_id, contact))[0]:
            raise ConversationError(409)

    async def _locked_case(self, conn, conversation_id):
        shipment = await (await conn.execute(
            """
            SELECT s.active_incident_id
            FROM ndr_shipments s JOIN conversations c ON c.shipment_id = s.id
            WHERE c.tenant_id = %s AND c.id = %s FOR SHARE OF s
            """,
            (self.tenant_id, conversation_id),
        )).fetchone()
        if shipment is None:
            raise ConversationError(404)
        row = await (await conn.execute(
            """
            SELECT c.owner_name, c.owner_revision, c.contact_digest,
                   c.incident_id = %s, c.incident_id, c.action_id, a.status,
                   COALESCE(dr.status, CASE WHEN c.handoff AND a.kind IN ('address_update', 'prepaid', 'rto')
                                           THEN 'contact_only' END), dr.id
            FROM conversations c
            LEFT JOIN tms_actions a ON a.id = c.action_id
            LEFT JOIN desk_requests dr ON dr.tenant_id = c.tenant_id
                AND dr.incident_id = c.incident_id AND dr.status = 'pending'
            WHERE c.tenant_id = %s AND c.id = %s FOR UPDATE OF c
            """,
            (shipment[0], self.tenant_id, conversation_id),
        )).fetchone()
        if row is None:
            raise ConversationError(404)
        return row

    async def sweep_followups(self) -> dict:
        """Create at most one inbox reminder or hand off expired cases, with no network calls."""
        now = self.conversations.clock()
        counts = {"reminded": 0, "handed_off": 0}
        async with self.connection() as conn, conn.transaction():
            locked, = await (await conn.execute(
                "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
                (f"desk-followups:{self.tenant_id}",),
            )).fetchone()
            if not locked:
                return counts
            candidates = await (await conn.execute(
                """
                WITH tick AS (
                    SELECT %s::timestamptz AS now, %s::interval AS handoff, %s::interval AS reminder
                )
                SELECT c.id, c.language, c.contact_digest, i.brand, i.sealed_context
                FROM conversations c
                JOIN ndr_incidents i ON i.id = c.incident_id
                JOIN ndr_shipments s ON s.active_incident_id = c.incident_id
                JOIN contact_preferences p ON p.tenant_id = c.tenant_id AND p.contact_digest = c.contact_digest
                CROSS JOIN tick
                CROSS JOIN LATERAL (
                    SELECT min(created_at) FILTER (WHERE role = 'opener') AS opener,
                           max(created_at) FILTER (WHERE role = 'customer') AS last_customer,
                           count(*) FILTER (WHERE role = 'reminder') AS reminders
                    FROM conversation_messages WHERE conversation_id = c.id
                ) activity
                WHERE c.tenant_id = %s AND NOT c.handoff AND NOT p.opted_out AND c.action_id IS NULL
                    AND NOT c.is_evaluation AND NOT i.historical AND (
                        coalesce(activity.last_customer, activity.opener) + tick.handoff <= tick.now
                        OR (activity.last_customer IS NULL AND activity.reminders = 0
                            AND activity.opener + tick.reminder <= tick.now)
                    )
                ORDER BY activity.opener, c.id LIMIT 50 FOR UPDATE OF c, s SKIP LOCKED
                """,
                (now, self.handoff_after, self.reminder_after, self.tenant_id),
            )).fetchall()
            for conversation_id, language, contact, brand, sealed in candidates:
                if (await self.conversations._preference(conn, self.tenant_id, contact))[0]:
                    continue
                # A customer message may commit after the candidate statement's snapshot.
                # Re-read activity after locking the conversation before deciding on outreach.
                opener, replied, reminders = await (await conn.execute(
                    """
                    SELECT min(created_at) FILTER (WHERE role = 'opener'),
                           max(created_at) FILTER (WHERE role = 'customer'),
                           count(*) FILTER (WHERE role = 'reminder')
                    FROM conversation_messages m JOIN conversations c ON c.id = m.conversation_id
                    JOIN ndr_shipments s ON s.active_incident_id = c.incident_id
                    WHERE c.id = %s AND NOT c.handoff AND c.action_id IS NULL
                    """,
                    (conversation_id,),
                )).fetchone()
                if opener is None:
                    continue
                policy = self.conversations.policy_for(self.conversations.stored_brand(brand, sealed))
                if language not in policy.languages or (replied or opener) + self.handoff_after <= now:
                    await self.conversations._handoff(conn, conversation_id, language)
                    event = "brand_language_handoff" if language not in policy.languages else "idle_handoff"
                    await conn.execute(
                        "INSERT INTO desk_events (conversation_id, event) VALUES (%s, %s)",
                        (conversation_id, event),
                    )
                    counts["handed_off"] += 1
                elif replied is None and reminders == 0 and opener + self.reminder_after <= now:
                    copy = CONCISE_REMINDER if policy.tone == "concise" else REMINDER
                    await self.conversations._record(conn, conversation_id, "reminder", copy[language])
                    counts["reminded"] += 1
        return counts


def _encode_cursor(row: dict) -> str:
    payload = json.dumps((row["closed"], row["attempted_at"].isoformat(), str(row["id"])))
    return base64.urlsafe_b64encode(payload.encode()).decode()


def _decode_cursor(cursor: str | None) -> tuple:
    if cursor is None:
        return None, None, None
    try:
        closed, value, case_id = json.loads(base64.urlsafe_b64decode(cursor))
        timestamp = datetime.fromisoformat(value)
        if not isinstance(closed, bool) or timestamp.utcoffset() is None:
            raise ValueError
        return closed, timestamp, UUID(case_id)
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise ConversationError(422) from None
