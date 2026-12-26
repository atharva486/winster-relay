"""Transaction boundary for evaluator turns and confirmed delivery actions."""

import asyncio
import hmac
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, time
from typing import Protocol
from uuid import UUID, uuid4

from cryptography.fernet import Fernet

from dellivery.actions import (
    ActionConflict, ActionKind, ActionNoLongerEligible, ActionStore, ClaimedAction,
    ConfirmedAction, dispatch_one,
)
from dellivery.brands import DEFAULT, BrandPolicy
from dellivery.intake import NdrEvent, NdrIntake
from dellivery.interpretation import BookingInterpreter
from dellivery.language import reply_language
from dellivery.outcomes import (
    WITHDRAWALS, AddressDraft, contains_payment_credentials, parse_address, requested_outcomes,
)
from dellivery.policy import ABUSE, FINANCIAL, is_off_topic
from dellivery.errors import ConversationError
from dellivery.desk_requests import (
    DeskRequests, is_change_request, is_desk_request, requested_replacement,
)
from dellivery.replies import CHANGE_COPY, CONCISE_OPENERS, OPENERS, OUTCOME_COPY, REPLIES
from dellivery.scheduling import (
    IST, NO, SLOT_CLOSE, command, is_confirmation, contains, is_opt_out, normalize,
    parse_slot, valid_slot,
)
from dellivery.tms import Page, Write


class Gateway(Protocol):
    replay_window_seconds: int | None

    async def find_ndr(self, awb: str, api_key: str) -> NdrEvent | None: ...

    async def pin_serviceable(self, api_key: str, pincode: str) -> bool: ...

    async def send(
        self, api_key: str, kind: ActionKind, write: Write, *, previously_dispatched: bool,
        authorize: Callable[[], Awaitable[bool]],
    ) -> None: ...


class ModelConfirmationNeeded(Exception):
    def __init__(self, revision: int, *, address: bool):
        self.revision = revision
        self.address = address


@dataclass(frozen=True)
class PinCheck:
    tenant: UUID
    revision: int
    pincode: str


@dataclass(frozen=True)
class Turn:
    text: str | None = None
    action_id: UUID | None = None
    silence: bool = False
    pin_check: PinCheck | None = None


class Conversations:
    def __init__(
        self, connection, cipher: Fernet, secret: bytes, gateway: Gateway,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        *, brands: dict[str, BrandPolicy] | None = None, interpreter: BookingInterpreter | None = None,
    ) -> None:
        self.connection = connection
        self.cipher = cipher
        self.secret = secret
        self.gateway = gateway
        self.clock = clock
        self.brands = brands or {}
        self.interpreter = interpreter
        self.intake = NdrIntake(connection, cipher, secret)
        self.actions = ActionStore(connection, cipher, on_acknowledged=self._persist_receipt)
        self.requests = DeskRequests(connection, clock)

    def policy_for(self, brand: str | None) -> BrandPolicy:
        return self.brands.get((brand or "").strip().casefold(), DEFAULT)

    def stored_brand(self, brand: str | None, sealed_context: bytes) -> str | None:
        if brand is None and self.brands:
            return json.loads(self.cipher.decrypt(sealed_context)).get("brand")
        return brand

    def _hash(self, value: bytes) -> bytes:
        return hmac.digest(self.secret, value, "sha256")

    def tenant_for_key(self, api_key: str) -> UUID:
        return UUID(bytes=self._hash(b"tenant:" + api_key.encode())[:16])

    async def start(self, awb: str, api_key: str, *, evaluation: bool = False) -> tuple[UUID, str | None]:
        event = await self.gateway.find_ndr(awb, api_key)
        if event is None or event.awb != awb:
            raise ConversationError(404)
        tenant = self.tenant_for_key(api_key)
        async with self.connection() as conn, conn.transaction():
            await self._register_tenant(conn, tenant, api_key, evaluation)
            await self.intake.ingest(conn, tenant, event, historical=False)
        return await self._open_incident(tenant, event, evaluation=evaluation)

    async def poll_ndrs(
        self, api_key: str, fetch: Callable[[str | None], Awaitable[Page[NdrEvent]]],
    ) -> int | None:
        """Open eligible chats after a complete scan and return the number of new NDRs."""
        tenant = self.tenant_for_key(api_key)
        async with self.connection() as conn, conn.transaction():
            await self._register_tenant(conn, tenant, api_key, False)
        observed: dict[str, tuple[NdrEvent, str | None]] = {}
        ineligible: set[str] = set()

        async def collect(cursor: str | None) -> Page[NdrEvent]:
            page = await fetch(cursor)
            for event in page.items:
                context = json.loads(event.context)
                identity = contact_identity(context["customer"])
                previous = observed.get(event.external_id)
                if context["payment_mode"] != "COD" or (previous is not None and previous[1] != identity):
                    ineligible.add(event.external_id)
                observed[event.external_id] = (event, identity)
            return page

        scanned = await self.intake.scan(tenant, collect, historical=False, resumable_cursors=False)
        if scanned is None:
            return None
        async with self.connection() as conn:
            pending = await (await conn.execute(
                """
                SELECT i.sealed_context
                FROM ndr_shipments s
                JOIN ndr_incidents i ON i.id = s.active_incident_id
                WHERE s.tenant_id = %s AND NOT i.historical AND NOT EXISTS (
                    SELECT 1 FROM conversations c WHERE c.tenant_id = s.tenant_id AND c.incident_id = i.id
                )
                ORDER BY i.attempted_at, i.id
                """,
                (tenant,),
            )).fetchall()
        for (sealed,) in pending:
            context = json.loads(self.cipher.decrypt(sealed))
            external_id = context["ndr_id"].strip()
            observation = observed.get(external_id)
            if observation is None or external_id in ineligible or context["payment_mode"] != "COD":
                continue
            try:
                await self._open_incident(tenant, observation[0], evaluation=False)
            except ConversationError as exc:
                if exc.status != 409:
                    raise
                # An incident can be superseded or report a changed contact.
        return scanned

    async def _register_tenant(self, conn, tenant: UUID, api_key: str, evaluation: bool) -> None:
        await conn.execute(
            """
            INSERT INTO conversation_tenants (id, sealed_tms_key, is_evaluation)
            VALUES (%s, %s, %s) ON CONFLICT DO NOTHING
            """,
            (tenant, self.cipher.encrypt(api_key.encode()), evaluation),
        )
        stored_mode, = await (await conn.execute(
            "SELECT is_evaluation FROM conversation_tenants WHERE id = %s", (tenant,)
        )).fetchone()
        if stored_mode != evaluation:
            raise ConversationError(409)

    async def _open_incident(
        self, tenant: UUID, event: NdrEvent, *, evaluation: bool,
    ) -> tuple[UUID, str | None]:
        async with self.connection() as conn, conn.transaction():
            ship, incident, active, sealed = await self.intake.resolve_incident(conn, tenant, event)
            if active != incident:
                raise ConversationError(409)
            context = json.loads(self.cipher.decrypt(sealed))
            customer = context["customer"]
            identity = contact_identity(customer)
            if identity != contact_identity(json.loads(event.context)["customer"]):
                raise ConversationError(409)
            digest = self._hash(tenant.bytes + identity.encode()) if identity is not None else None
            policy = self.policy_for(context.get("brand"))
            language = policy.opener_language(customer.get("preferred_language"))
            blocked_language = language not in policy.languages
            if digest is not None:
                await conn.execute(
                    "INSERT INTO contact_preferences (tenant_id, contact_digest) VALUES (%s, %s) "
                    "ON CONFLICT DO NOTHING",
                    (tenant, digest),
                )
            conversation_id, = await (await conn.execute(
                """
                INSERT INTO conversations (
                    id, tenant_id, shipment_id, incident_id, contact_digest, language, handoff,
                    proposal_kind, is_evaluation
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, incident_id) DO UPDATE SET incident_id = EXCLUDED.incident_id
                RETURNING id
                """,
                (uuid4(), tenant, ship, incident, digest, language, digest is None or blocked_language,
                 "address_update" if context["reason_code"] == "ADDRESS_ISSUE" else "reattempt", evaluation),
            )).fetchone()
            stored_contact, stored_language, handoff = await (await conn.execute(
                "SELECT contact_digest, language, handoff FROM conversations WHERE id = %s", (conversation_id,)
            )).fetchone()
            preference = await self._preference(conn, tenant, stored_contact)
            if stored_contact is None or preference[0] or handoff:
                return conversation_id, None
            if stored_language not in policy.languages:
                await self._handoff(conn, conversation_id, stored_language)
                return conversation_id, None

            opener = await (await conn.execute(
                "SELECT 1 FROM conversation_messages WHERE conversation_id = %s AND role = 'opener'",
                (conversation_id,),
            )).fetchone()

            opener_key = OPENERS.get(context["reason_code"], "open")
            suggested = {"address": "address_update", "refused": "rto"}.get(opener_key, "reattempt")
            if not policy.actions:
                opener_text = (await self._handoff(conn, conversation_id, stored_language)).text
            elif suggested not in policy.actions:
                opener_text = REPLIES[stored_language]["options"]
            else:
                opener_text = (
                    CONCISE_OPENERS[stored_language][opener_key] if policy.tone == "concise"
                    else REPLIES[stored_language][opener_key]
                )
            if opener is None:
                await self._record(conn, conversation_id, "opener", opener_text)
            return conversation_id, opener_text

    async def message(
        self, conversation_id: UUID, text: str, *, client_message_id: UUID | None = None,
        expected_revision: int | None = None,
    ) -> str | None:
        try:
            turn = await self._process_message(conversation_id, text, client_message_id, expected_revision)
        except ModelConfirmationNeeded as request:
            decision = await self.interpreter.confirms(normalize(text), address=True) if request.address else (
                await self.interpreter.confirms(normalize(text))
            )
            turn = await self._process_message(
                conversation_id, text, client_message_id, expected_revision,
                model_result=(request.revision, decision),
            )

        if turn.action_id is None:
            if turn.pin_check is not None:
                return await self._check_address(conversation_id, turn.pin_check)
            return turn.text
        await dispatch_one(self.actions, self._send, action_id=turn.action_id)
        status = await self._action_status(turn.action_id)
        while status == "dispatching":
            await asyncio.sleep(0.05)
            status = await self._action_status(turn.action_id)
        if status in {"queued", "reconcile"} or (turn.silence and status != "acknowledged"):
            raise ConversationError(503)
        if turn.silence:
            return None

        async with self.connection() as conn, conn.transaction():
            tenant, contact, language, day, slot, active, handoff, kind, brand, sealed = await (await conn.execute(
                """
                SELECT c.tenant_id, c.contact_digest, c.language, c.proposal_date,
                       c.proposal_slot, s.active_incident_id = c.incident_id, c.handoff,
                       c.proposal_kind, i.brand, i.sealed_context
                FROM conversations c JOIN ndr_shipments s ON s.id = c.shipment_id
                JOIN ndr_incidents i ON i.id = c.incident_id
                WHERE c.id = %s FOR UPDATE OF c
                """,
                (conversation_id,),
            )).fetchone()
            if (await self._preference(conn, tenant, contact))[0] or not active or handoff:
                return None
            if language not in self.policy_for(self.stored_brand(brand, sealed)).languages:
                await self._brand_language_handoff(conn, conversation_id, language)
                return None
            if status != "acknowledged":
                reply = (await self._handoff(conn, conversation_id, language)).text
                await self._record(conn, conversation_id, "agent", reply)
                return reply
            reply = self._receipt(language, kind, day, slot)
            await self._record(conn, conversation_id, "receipt", reply)
            return reply

    async def _process_message(
        self, conversation_id: UUID, text: str, client_message_id: UUID | None,
        expected_revision: int | None, *, model_result: tuple[int, bool | None] | None = None,
    ) -> Turn:
        async with self.connection() as conn, conn.transaction():
            turn = (
                await self._browser_turn(
                    conn, conversation_id, client_message_id, text, expected_revision, model_result=model_result,
                )
                if client_message_id is not None else
                await self._turn(conn, conversation_id, text, model_result=model_result)
            )
            if turn.text is not None:
                await self._record(conn, conversation_id, "agent", turn.text)
            return turn

    async def _persist_receipt(self, conn, claim: ClaimedAction) -> None:
        if claim.kind == "opt_out":
            return
        row = await (await conn.execute(
            """
            SELECT c.id, c.contact_digest, c.language, c.proposal_date, c.proposal_slot,
                   i.brand, i.sealed_context
            FROM conversations c JOIN ndr_shipments s ON s.active_incident_id = c.incident_id
            JOIN ndr_incidents i ON i.id = c.incident_id
            WHERE c.tenant_id = %s AND c.action_id = %s AND NOT c.handoff FOR UPDATE OF c
            """,
            (claim.tenant_id, claim.id),
        )).fetchone()
        if row is None:
            return
        conversation_id, contact, language, day, slot, brand, sealed = row
        if contact is not None and not (await self._preference(conn, claim.tenant_id, contact))[0]:
            if language not in self.policy_for(self.stored_brand(brand, sealed)).languages:
                await self._brand_language_handoff(conn, conversation_id, language)
                return
            await self._record(conn, conversation_id, "receipt", self._receipt(language, claim.kind, day, slot))

    def _receipt(self, language, kind, day, slot) -> str:
        if kind == "reattempt":
            return self._summary(language, "done", day, slot)
        return OUTCOME_COPY[language][f"done_{kind}"]

    async def _browser_turn(
        self, conn, conversation_id: UUID, message_id: UUID, text: str,
        expected_revision: int | None = None, *, model_result: tuple[int, bool | None] | None = None,
    ) -> Turn:
        row = await (await conn.execute(
            "SELECT tenant_id, proposal_revision FROM conversations WHERE id = %s FOR UPDATE",
            (conversation_id,),
        )).fetchone()
        if row is None:
            raise ConversationError(404)
        tenant, revision = row
        digest = self._hash(b"web-turn:" + conversation_id.bytes + text.encode())
        duplicate = await (await conn.execute(
            """
            SELECT request_digest, action_id, silent, sealed_pin_check FROM customer_chat_turns
            WHERE conversation_id = %s AND client_message_id = %s
            """,
            (conversation_id, message_id),
        )).fetchone()
        if duplicate is not None:
            original, action_id, silent, sealed_pin = duplicate
            if not hmac.compare_digest(original, digest):
                raise ConversationError(409)
            pin_check = None
            if sealed_pin is not None:
                check_revision, pin = json.loads(self.cipher.decrypt(sealed_pin))
                pin_check = PinCheck(tenant, check_revision, pin)
            return Turn(action_id=action_id, silence=silent, pin_check=pin_check)
        if expected_revision is not None and revision != expected_revision:
            raise ConversationError(409)

        turn = await self._turn(
            conn, conversation_id, text, menu_selection=expected_revision is not None, model_result=model_result,
        )
        pin_check = None
        if turn.pin_check is not None:
            pin_check = self.cipher.encrypt(json.dumps([turn.pin_check.revision, turn.pin_check.pincode]).encode())
        await conn.execute(
            "INSERT INTO customer_chat_turns VALUES (%s, %s, %s, %s, %s, %s)",
            (conversation_id, message_id, digest, turn.action_id, turn.silence, pin_check),
        )
        return turn

    async def _turn(
        self, conn, conversation_id: UUID, raw: str, *, menu_selection: bool = False,
        model_result: tuple[int, bool | None] | None = None,
    ) -> Turn:
        row = await (await conn.execute(
            """
            SELECT c.tenant_id, c.shipment_id, c.incident_id, c.contact_digest, c.language,
                   c.proposal_date, c.proposal_slot, c.proposal_revision, c.clarification_count,
                   c.awaiting_confirmation, c.action_id, c.handoff, i.sealed_context,
                   s.active_incident_id = c.incident_id, c.proposal_kind, c.sealed_address_draft, i.brand,
                   c.pending_clock
            FROM conversations c
            JOIN ndr_shipments s ON s.id = c.shipment_id
            JOIN ndr_incidents i ON i.id = c.incident_id
            WHERE c.id = %s FOR UPDATE OF c
            """,
            (conversation_id,),
        )).fetchone()
        if row is None:
            raise ConversationError(404)
        (
            tenant, ship, incident, contact, language, day, slot, revision, clarification_count,
            awaiting, existing, handoff, sealed, active, kind, sealed_address, brand, pending_clock,
        ) = row
        text = normalize(raw)
        verb = command(text)
        confirms = is_confirmation(text, booking=kind == "reattempt")
        stop = is_opt_out(text)
        has_payment_credentials = contains_payment_credentials(text)
        stored_text = "[payment credentials omitted]" if has_payment_credentials else raw
        opted_out, stop_action = await self._preference(conn, tenant, contact)
        if opted_out:
            return Turn(action_id=stop_action if stop else None, silence=True)
        if contact is None:
            return Turn(silence=True)
        if stop:
            return await self._stop(conn, conversation_id, stored_text, tenant, ship, incident, contact, sealed)
        if not active:
            return Turn(silence=True)
        if handoff:
            await self._record(conn, conversation_id, "customer", stored_text)
            return Turn(silence=True)

        if model_result is not None and model_result[0] != revision:
            raise ConversationError(409)

        # A confirmed booking can be questioned or reassigned to the desk, but never
        # auto-amended. Handle that before scheduling or confirmation rules.
        if not has_payment_credentials:
            amendment = await self._amendment_turn(
                conn, conversation_id, tenant, ship, incident, language, raw, text, existing, brand, sealed,
            )
            if amendment is not None:
                return amendment

        policy = self.policy_for(self.stored_brand(brand, sealed))
        detected, explicit_switch = reply_language(text, language)
        if detected not in policy.languages:
            await self._record(conn, conversation_id, "customer", stored_text)
            await self._brand_language_handoff(conn, conversation_id, language)
            return Turn(silence=True)
        language = detected
        await conn.execute("UPDATE conversations SET language = %s WHERE id = %s", (language, conversation_id))
        if has_payment_credentials:
            await self._record(conn, conversation_id, "customer", stored_text)
            if existing is None:
                draft = AddressDraft.decode(self.cipher.decrypt(sealed_address)) if sealed_address else None
                await self._proposal(conn, conversation_id, None, None, False, 0, kind=kind, address=draft)
            elif verb in NO or contains(text, WITHDRAWALS):
                await self._withdraw_pending(conn, existing)
                return await self._handoff(conn, conversation_id, language)
            return Turn(text=OUTCOME_COPY[language]["private"])
        await self._record(conn, conversation_id, "customer", raw)
        now = self.clock()
        if explicit_switch:
            reply = REPLIES[language]["language_ready"]
            has_draft = (
                awaiting or day is not None or slot is not None or pending_clock is not None or sealed_address is not None
            )
            if existing is None and has_draft and kind not in policy.actions:
                await self._policy_event(conn, conversation_id, "brand_action_handoff")
                return await self._handoff(conn, conversation_id, language)
            if existing is None and kind == "reattempt":
                if day is not None and not valid_slot(day, slot, now):
                    await self._proposal(conn, conversation_id, None, None, False, 0)
                    reply += " " + REPLIES[language]["invalid"]
                elif awaiting or pending_clock is not None or (day is None) != (slot is None):
                    prompt = (
                        REPLIES[language]["time_meridiem"] if pending_clock is not None
                        else self._schedule_prompt(language, day, slot)
                    )
                    reply += " " + prompt
            elif existing is None and awaiting:
                summary = OUTCOME_COPY[language][f"confirm_{kind}"]
                if kind == "address_update":
                    summary = summary.format(**asdict(AddressDraft.decode(self.cipher.decrypt(sealed_address))))
                reply += " " + summary
            return Turn(text=reply)
        if is_desk_request(text) and not confirms:
            # Menu or typed request for a person routes immediately (policy Section 3).
            if existing is not None:
                await self._withdraw_pending(conn, existing)
            return await self._handoff(conn, conversation_id, language)
        requested = requested_outcomes(text)
        draft = AddressDraft.decode(self.cipher.decrypt(sealed_address)) if sealed_address else AddressDraft()
        updated_address = parse_address(raw, draft) if kind == "address_update" or "address_update" in requested else draft
        policy_text = text
        if updated_address != draft:
            for field in (updated_address.line1, updated_address.landmark):
                if field:
                    policy_text = policy_text.replace(normalize(field), " ")
        details = parse_slot(policy_text, now.astimezone(IST).date(), pending_clock)
        if contains(policy_text, ABUSE):
            await self._policy_event(conn, conversation_id, "policy_abuse_handoff")
            return await self._handoff(conn, conversation_id, language)
        withdrew = verb in NO or contains(text, WITHDRAWALS)
        if existing is not None:
            if confirms:
                return Turn(action_id=existing)
            change = bool(requested - {kind}) or (
                kind == "reattempt" and details.mentioned
            ) or (kind == "address_update" and "address_update" in requested)
            if withdrew or change:
                await self._withdraw_pending(conn, existing)
                return await self._handoff(conn, conversation_id, language)
            return Turn(silence=True)

        if contains(policy_text, FINANCIAL):
            await self._proposal(
                conn, conversation_id, day, slot, False, clarification_count,
                kind=kind, address=draft if kind == "address_update" else None,
            )
            await self._policy_event(conn, conversation_id, "policy_financial_declined")
            if "reattempt" not in policy.actions:
                return await self._handoff(conn, conversation_id, language)
            return Turn(text=REPLIES[language]["financial"])
        if is_off_topic(policy_text):
            await self._policy_event(conn, conversation_id, "policy_redirect")
            misses = clarification_count + 1
            if misses >= 2:
                return await self._handoff(conn, conversation_id, language)
            await self._proposal(
                conn, conversation_id, day, slot, False, misses,
                kind=kind, address=draft if kind == "address_update" else None,
            )
            return Turn(text=REPLIES[language]["redirect"])
        if withdrew:
            await self._proposal(conn, conversation_id, None, None, False, clarification_count)
            return await self._handoff(conn, conversation_id, language)

        schedule = details.mentioned
        if details.day is None and not details.day_problem and ("address_update" in requested or kind == "address_update"):
            schedule = False
        if len(requested) > 1 or (requested and schedule):
            await self._proposal(conn, conversation_id, None, None, False, clarification_count)
            return Turn(text=OUTCOME_COPY[language]["choose"])
        selected = next(iter(requested), None)
        intended = selected or ("reattempt" if schedule else kind)
        if intended not in policy.actions:
            await self._policy_event(conn, conversation_id, "brand_action_handoff")
            return await self._handoff(conn, conversation_id, language)
        if selected in {"prepaid", "rto"}:
            await self._proposal(conn, conversation_id, None, None, True, 0, kind=selected)
            return Turn(text=OUTCOME_COPY[language][f"confirm_{selected}"])
        model_confirmed = False
        if (
            kind == "address_update" and awaiting and draft.complete and updated_address == draft
            and selected is None and not schedule and not menu_selection and not confirms
            and self.interpreter is not None
        ):
            if model_result is None:
                # Roll back this attempt before making the network call, then revalidate.
                raise ModelConfirmationNeeded(revision, address=True)
            model_confirmed = confirms = model_result[1] is True

        if selected == "address_update" or (
            kind == "address_update" and not schedule and (updated_address != draft or not confirms)
        ):
            misses = clarification_count + 1 if updated_address == draft else 0
            return await self._stage_address(conn, conversation_id, tenant, language, updated_address, misses)

        if schedule:
            day = details.day or day
            slot = details.slot or slot
            question = details.time_question
            pending = details.pending_clock
            if question is None and details.slot is None and pending_clock is not None:
                pending, question = pending_clock, "time_meridiem"
            if question:
                slot = None
            if details.day_problem or (day is not None and not valid_slot(day, None, now)):
                day = None
                question = "invalid"
            elif day is not None and not valid_slot(day, slot, now):
                slot = None
                question = "time_unavailable"
            complete = day is not None and slot is not None and question is None
            await self._proposal(conn, conversation_id, day, slot, complete, 0, pending_clock=pending)
            if question is not None:
                return Turn(text=REPLIES[language][question])
            reply = self._schedule_prompt(language, day, slot)
            if details.exact_time:
                reply += " " + REPLIES[language]["window_only"]
            return Turn(text=reply)

        if not menu_selection and awaiting and kind == "reattempt" and self.interpreter is not None and (
            getattr(self.interpreter, "prefer_model", False) or not confirms
        ):
            if valid_slot(day, slot, now):
                if model_result is None:
                    raise ModelConfirmationNeeded(revision, address=False)
                decision = model_result[1]
                if decision is not None:
                    confirms = model_confirmed = decision

        if confirms and awaiting:
            now = self.clock()
            if kind == "reattempt" and not valid_slot(day, slot, now):
                await self._proposal(conn, conversation_id, None, None, False, clarification_count)
                return Turn(text=REPLIES[language]["invalid"])
            context = json.loads(self.cipher.decrypt(sealed))
            body = {"awb": context["awb"]}
            if kind == "reattempt":
                body.update(date=day.isoformat(), slot=slot)
            elif kind == "address_update":
                body.update(asdict(draft))
                city = (context.get("address") or {}).get("city")
                if city:
                    body["city"] = city
            action = ConfirmedAction(
                tenant, ship, incident, revision, 0, kind,
                json.dumps(body, ensure_ascii=False).encode(), self.gateway.replay_window_seconds,
            )
            try:
                action_id = await self.actions.enqueue(conn, action)
            except ActionConflict:
                return await self._handoff(conn, conversation_id, language)
            if model_confirmed:
                event = "model_address_confirmed" if kind == "address_update" else "model_booking_requested"
                await self._policy_event(conn, conversation_id, event)
            await conn.execute(
                "UPDATE conversations SET action_id = %s, awaiting_confirmation = false WHERE id = %s",
                (action_id, conversation_id),
            )
            return Turn(action_id=action_id)

        if confirms and kind == "address_update":
            misses = 0 if draft.complete else clarification_count + 1
            return await self._stage_address(conn, conversation_id, tenant, language, draft, misses)

        if kind == "reattempt" and not verb:
            return Turn()
        clarification_count += 1
        if clarification_count >= 2:
            result = await self._handoff(conn, conversation_id, language)
            return Turn(text=REPLIES[language]["schedule_handoff"]) if kind == "reattempt" else result
        if kind == "reattempt":
            if day is not None and not valid_slot(day, None, now):
                day = None
            if day is not None and not valid_slot(day, slot, now):
                slot = None
            complete = day is not None and slot is not None
            await self._proposal(
                conn, conversation_id, day, slot, complete, clarification_count, pending_clock=pending_clock,
            )
            reply = (
                REPLIES[language]["time_meridiem"] if day is not None and pending_clock
                else self._schedule_prompt(language, day, slot)
            )
            return Turn(text=reply)
        await self._proposal(conn, conversation_id, None, None, False, clarification_count)
        return Turn(text=REPLIES[language]["day"])

    async def _stop(self, conn, conversation_id, raw, tenant, ship, incident, contact, sealed) -> Turn:
        await self._record(conn, conversation_id, "customer", raw)
        context = json.loads(self.cipher.decrypt(sealed))
        body = json.dumps({"awb": context["awb"], "contact": contact_identity(context["customer"])}).encode()
        action = ConfirmedAction(tenant, ship, incident, 0, 0, "opt_out", body, self.gateway.replay_window_seconds)
        stop_action = await self.actions.enqueue(conn, action)
        await conn.execute(
            """
            UPDATE contact_preferences SET opted_out = true, opt_out_action_id = %s
            WHERE tenant_id = %s AND contact_digest = %s
            """,
            (stop_action, tenant, contact),
        )
        await self._cancel_pending(conn, tenant, contact)
        return Turn(action_id=stop_action, silence=True)

    async def _stage_address(self, conn, conversation_id, tenant, language, draft: AddressDraft, misses: int) -> Turn:
        if misses >= 2:
            return await self._handoff(conn, conversation_id, language)
        revision = await self._proposal(
            conn, conversation_id, None, None, False, misses, kind="address_update", address=draft
        )
        if draft.complete:
            return Turn(pin_check=PinCheck(tenant, revision, draft.pincode))
        missing = "address_line" if not draft.line1 else "landmark" if not draft.landmark else "pin"
        return Turn(text=OUTCOME_COPY[language][missing])

    async def _check_address(self, conversation_id: UUID, check: PinCheck) -> str | None:
        async with self.connection() as conn, conn.transaction():
            pending, blocked_reply = await self._pending_address(conn, conversation_id, check)
            if pending is None:
                return blocked_reply
        accepted = await self.gateway.pin_serviceable(await self._api_key(check.tenant), check.pincode)
        async with self.connection() as conn, conn.transaction():
            pending, blocked_reply = await self._pending_address(conn, conversation_id, check)
            if pending is None:
                return blocked_reply
            language, draft = pending
            if accepted:
                await conn.execute(
                    "UPDATE conversations SET awaiting_confirmation = true WHERE id = %s", (conversation_id,)
                )
                reply = OUTCOME_COPY[language]["confirm_address_update"].format(**asdict(draft))
            else:
                await self._proposal(
                    conn, conversation_id, None, None, False, 0,
                    kind="address_update", address=replace(draft, pincode=None),
                )
                reply = OUTCOME_COPY[language]["pin_rejected"]
            await self._record(conn, conversation_id, "agent", reply)
            return reply

    async def _pending_address(self, conn, conversation_id, check: PinCheck):
        row = await (await conn.execute(
            """
            SELECT c.contact_digest, c.language, c.sealed_address_draft, i.brand, i.sealed_context
            FROM conversations c JOIN ndr_shipments s ON s.id = c.shipment_id
            JOIN ndr_incidents i ON i.id = c.incident_id
            WHERE c.id = %s AND c.tenant_id = %s AND c.proposal_revision = %s
              AND c.proposal_kind = 'address_update' AND c.action_id IS NULL AND NOT c.handoff
              AND NOT c.awaiting_confirmation AND s.active_incident_id = c.incident_id
            FOR UPDATE OF c
            """,
            (conversation_id, check.tenant, check.revision),
        )).fetchone()
        if row is None:
            return None, None
        contact, language, sealed_address, brand, sealed_context = row
        if (await self._preference(conn, check.tenant, contact))[0]:
            return None, None
        policy = self.policy_for(self.stored_brand(brand, sealed_context))
        if language not in policy.languages:
            await self._brand_language_handoff(conn, conversation_id, language)
            return None, None
        if "address_update" not in policy.actions:
            await self._policy_event(conn, conversation_id, "brand_action_handoff")
            reply = (await self._handoff(conn, conversation_id, language)).text
            await self._record(conn, conversation_id, "agent", reply)
            return None, reply
        return (language, AddressDraft.decode(self.cipher.decrypt(sealed_address))), None

    @staticmethod
    async def _handoff(conn, conversation_id, language) -> Turn:
        await conn.execute(
            "UPDATE conversations SET handoff = true, awaiting_confirmation = false WHERE id = %s",
            (conversation_id,),
        )
        return Turn(text=REPLIES[language]["handoff"])

    @staticmethod
    async def _withdraw_pending(conn, action_id, *, event="cancelled_by_customer") -> None:
        await conn.execute(
            """
            WITH cancelled AS (
                UPDATE tms_actions SET status = 'cancelled'
                WHERE id = %s AND status = 'queued' AND kind <> 'opt_out'
                RETURNING id, claim_no
            )
            INSERT INTO tms_action_events (action_id, event, claim_no)
            SELECT id, %s, claim_no FROM cancelled
            """,
            (action_id, event),
        )

    async def _send(self, claim: ClaimedAction, write: Write) -> None:
        async with self.connection() as conn:
            sealed_key, sealed_context = await (await conn.execute(
                """
                SELECT t.sealed_tms_key, i.sealed_context
                FROM tms_actions a JOIN conversation_tenants t ON t.id = a.tenant_id
                JOIN ndr_incidents i ON i.id = a.incident_id
                WHERE a.id = %s
                """,
                (claim.id,),
            )).fetchone()
        api_key = self.cipher.decrypt(sealed_key).decode()
        incident_ref = json.loads(self.cipher.decrypt(sealed_context))["ndr_id"].strip()
        write = replace(write, incident_ref=incident_ref)
        if claim.kind == "address_update" and not await self.gateway.pin_serviceable(
            api_key, json.loads(write.body)["pincode"]
        ):
            raise ActionNoLongerEligible("The confirmed pincode is no longer serviceable")
        send_budget = self._slot_send_budget(write) if claim.kind == "reattempt" else None

        async def authorize() -> bool:
            return await self._authorize(claim, write)

        async with asyncio.timeout(send_budget):
            await self.gateway.send(
                api_key, claim.kind, write,
                previously_dispatched=claim.previously_dispatched, authorize=authorize,
            )

    async def _api_key(self, tenant: UUID) -> str:
        async with self.connection() as conn:
            sealed_key, = await (await conn.execute(
                "SELECT sealed_tms_key FROM conversation_tenants WHERE id = %s", (tenant,)
            )).fetchone()
        return self.cipher.decrypt(sealed_key).decode()

    async def _authorize(self, claim: ClaimedAction, write: Write) -> bool:
        async with self.connection() as conn, conn.transaction():
            row = await (await conn.execute(
                """
                SELECT a.tenant_id, c.contact_digest, s.active_incident_id = a.incident_id, c.handoff,
                       i.brand, c.language, i.sealed_context
                FROM tms_actions a JOIN ndr_shipments s ON s.id = a.shipment_id
                JOIN conversations c ON c.tenant_id = a.tenant_id AND c.incident_id = a.incident_id
                JOIN ndr_incidents i ON i.id = c.incident_id
                WHERE a.id = %s AND a.claim_no = %s AND a.status = 'dispatching'
                    AND a.lease_until > clock_timestamp()
                FOR SHARE OF a, s, c
                """,
                (claim.id, claim.claim_no),
            )).fetchone()
            if row is None:
                return False
            tenant, contact, active, handoff, brand, language, sealed = row
            if claim.kind != "opt_out":
                policy = self.policy_for(self.stored_brand(brand, sealed))
                if claim.kind not in policy.actions or language not in policy.languages:
                    return False
                if handoff or not active or contact is None or (await self._preference(conn, tenant, contact))[0]:
                    return False
            if claim.kind == "reattempt":
                try:
                    self._slot_send_budget(write)
                except ActionNoLongerEligible:
                    return False
            await conn.execute(
                "INSERT INTO tms_action_events (action_id, event, claim_no) VALUES (%s, %s, %s)",
                (claim.id, "send_authorized", claim.claim_no),
            )
            return True

    def _slot_send_budget(self, write: Write) -> float:
        payload = json.loads(write.body)
        day = date.fromisoformat(payload["date"])
        slot = payload["slot"]
        now = self.clock()
        if not valid_slot(day, slot, now):
            raise ActionNoLongerEligible("The confirmed slot expired before dispatch")
        cutoff = datetime.combine(day, SLOT_CLOSE[slot], tzinfo=IST)
        return (cutoff - now).total_seconds()

    async def _action_status(self, action_id: UUID) -> str:
        async with self.connection() as conn:
            status, = await (await conn.execute(
                "SELECT status FROM tms_actions WHERE id = %s", (action_id,)
            )).fetchone()
        return status

    async def _record(self, conn, conversation_id, role, text) -> None:
        await conn.execute(
            """
            INSERT INTO conversation_messages (conversation_id, role, sealed_text, created_at)
            VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING
            """,
            (conversation_id, role, self.cipher.encrypt(text.encode()), self.clock()),
        )

    @staticmethod
    async def _policy_event(conn, conversation_id, event) -> None:
        await conn.execute(
            "INSERT INTO desk_events (conversation_id, event) VALUES (%s, %s)", (conversation_id, event),
        )

    async def _brand_language_handoff(self, conn, conversation_id, language) -> None:
        await self._policy_event(conn, conversation_id, "brand_language_handoff")
        await self._handoff(conn, conversation_id, language)

    @staticmethod
    async def _preference(conn, tenant, contact) -> tuple[bool, UUID | None]:
        if contact is None:
            return False, None
        return await (await conn.execute(
            """
            SELECT opted_out, opt_out_action_id FROM contact_preferences
            WHERE tenant_id = %s AND contact_digest = %s FOR UPDATE
            """,
            (tenant, contact),
        )).fetchone()

    async def _proposal(
        self, conn, conversation_id, day, slot, awaiting, clarifications,
        *, kind: ActionKind = "reattempt", address: AddressDraft | None = None, pending_clock: time | None = None,
    ) -> int:
        revision, = await (await conn.execute(
            """
            UPDATE conversations SET proposal_date = %s, proposal_slot = %s,
                awaiting_confirmation = %s, clarification_count = %s,
                proposal_revision = proposal_revision + 1, proposal_kind = %s, sealed_address_draft = %s,
                pending_clock = %s
            WHERE id = %s RETURNING proposal_revision
            """,
            (day, slot, awaiting, clarifications, kind,
             self.cipher.encrypt(address.encode()) if address is not None else None, pending_clock, conversation_id),
        )).fetchone()
        return revision

    @staticmethod
    async def _cancel_pending(conn, tenant, contact) -> None:
        await conn.execute(
            """
            WITH cancelled AS (
                UPDATE tms_actions a SET status = 'cancelled'
                FROM conversations c
                WHERE a.tenant_id = c.tenant_id AND a.incident_id = c.incident_id
                    AND a.tenant_id = %s AND c.contact_digest = %s
                    AND a.status = 'queued' AND a.kind <> 'opt_out'
                RETURNING a.id, a.claim_no
            )
            INSERT INTO tms_action_events (action_id, event, claim_no)
            SELECT id, 'cancelled_by_opt_out', claim_no FROM cancelled
            """,
            (tenant, contact),
        )

    async def _amendment_turn(
        self, conn, conversation_id: UUID, tenant: UUID, ship: UUID, incident: UUID,
        language: str, raw: str, text: str, action_id: UUID | None,
        brand: str | None, sealed: bytes,
    ) -> Turn | None:
        """Record a desk review request for an acknowledged booking (policy Section 4)."""
        if action_id is None or not (is_desk_request(text) or is_change_request(text)):
            return None
        if contains_payment_credentials(text) or contains(text, ABUSE) or contains(text, FINANCIAL):
            return None
        row = await (await conn.execute(
            """
            SELECT a.status, a.kind, c.proposal_date, c.proposal_slot
            FROM tms_actions a JOIN conversations c ON c.id = %s
            WHERE a.id = %s AND a.tenant_id = %s AND a.incident_id = %s
            """,
            (conversation_id, action_id, tenant, incident),
        )).fetchone()
        if row is None:
            return None
        status, kind, booked_date, booked_slot = row
        if kind == "opt_out":
            return None
        detected, _ = reply_language(text, language)
        if detected not in CHANGE_COPY or detected not in self.policy_for(self.stored_brand(brand, sealed)).languages:
            return None
        language = detected
        await conn.execute("UPDATE conversations SET language = %s WHERE id = %s", (language, conversation_id))
        await self._record(conn, conversation_id, "customer", raw)
        copy = CHANGE_COPY[language]
        if status != "acknowledged":
            # Uncertain or in-flight original write: never start a competing change.
            return Turn(text=copy["reconcile"])
        if kind != "reattempt" or booked_date is None or booked_slot is None:
            # An acknowledged address, payment link or return has no delivery slot
            # to preserve. Route to the desk without a second TMS write.
            action = OUTCOME_COPY[language].get(f"done_{kind}", "").rstrip(".")
            await self._handoff(conn, conversation_id, language)
            return Turn(text=copy["handoff_other"].format(action=action or "action"))

        booked = self._change_label(language, booked_date, booked_slot)
        requested_date = requested_slot = None
        if is_change_request(text):
            requested_date, requested_slot = requested_replacement(
                text, self.clock().astimezone(IST).date(),
            )
        request = await self.requests.create_or_revise(
            conn, tenant=tenant, incident=incident, shipment=ship,
            original_date=booked_date, original_slot=booked_slot,
            requested_date=requested_date, requested_slot=requested_slot,
        )
        await self._handoff(conn, conversation_id, language)
        key = request.review_kind
        if requested_date is None and requested_slot is None:
            key += "_any"
        reply = copy[key].format(
            booked=booked,
            requested=self._change_label(language, requested_date, requested_slot) or "",
        )
        return Turn(text=reply)

    def _change_label(self, language: str, day: date | None, slot: str | None) -> str | None:
        if day is None and slot is None:
            return None
        copy = REPLIES[language]
        label = f"{day.day} {day:%B}" if (language == "en" and day is not None) else (
            day.strftime("%d-%m-%Y") if day is not None else ""
        )
        parts = [label, copy[slot]] if day is not None and slot is not None else (
            [label] if day is not None else [copy[slot]]
        )
        return " ".join(part for part in parts if part)

    @staticmethod
    def _summary(language, template, day, slot) -> str:
        return REPLIES[language][template].format(day=day.strftime("%d-%m-%Y"), slot=REPLIES[language][slot])

    def _schedule_prompt(self, language: str, day: date | None, slot: str | None) -> str:
        copy = REPLIES[language]
        if day is None:
            return copy["day_for_slot"].format(slot=copy[slot]) if slot is not None else copy["day"]
        if slot is None:
            label = f"{day:%A}, {day.day} {day:%B}" if language == "en" else day.strftime("%d-%m-%Y")
            return copy["slot_for_day"].format(day=label)
        return self._summary(language, "confirm", day, slot)


def contact_identity(customer: dict) -> str | None:
    phone = customer.get("phone")
    if isinstance(phone, str):
        digits = re.sub(r"[^0-9]", "", phone)
        if len(digits) == 12 and digits.startswith("91"):
            digits = digits[2:]
        if len(digits) == 10:
            return "tel:+91" + digits
    customer_id = customer.get("customer_id")
    return "id:" + customer_id.strip() if isinstance(customer_id, str) and customer_id.strip() else None
