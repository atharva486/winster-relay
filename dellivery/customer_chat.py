"""Expiring private inbox links and their same-origin API."""

import asyncio
import hashlib
import secrets
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

from dellivery.conversations import ConversationError, Conversations
from dellivery.menus import MenuState, as_option_dicts, menu_options


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


class ChatMessage(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    client_message_id: UUID
    proposal_revision: int | None = Field(default=None, ge=0)


class CustomerChat:
    def __init__(self, conversations: Conversations) -> None:
        self.conversations = conversations
        self.connection = conversations.connection

    async def issue(self, tenant: UUID, case: UUID) -> str:
        token = secrets.token_urlsafe(32)
        async with self.connection() as conn, conn.transaction():
            row = await (await conn.execute(
                """
                SELECT c.contact_digest, c.is_evaluation, s.active_incident_id = c.incident_id,
                       a.status, dr.status AS request_status, c.handoff
                FROM conversations c JOIN ndr_shipments s ON s.id = c.shipment_id
                LEFT JOIN tms_actions a ON a.id = c.action_id
                LEFT JOIN desk_requests dr ON dr.tenant_id = c.tenant_id
                    AND dr.incident_id = c.incident_id AND dr.status = 'pending'
                WHERE c.tenant_id = %s AND c.id = %s FOR SHARE OF s, c
                """,
                (tenant, case),
            )).fetchone()
            if row is None:
                raise ConversationError(404)
            contact, evaluation, active, action_status, request_status, handoff = row
            if (
                contact is None or evaluation or not active
                or (action_status == "acknowledged" and request_status != "pending" and not handoff)
            ):
                raise ConversationError(409)
            if (await self.conversations._preference(conn, tenant, contact))[0]:
                raise ConversationError(409)
            await conn.execute(
                """
                INSERT INTO customer_chat_links VALUES (%s, %s, clock_timestamp() + INTERVAL '72 hours')
                ON CONFLICT (conversation_id) DO UPDATE
                SET token_digest = EXCLUDED.token_digest, expires_at = EXCLUDED.expires_at
                """,
                (case, _digest(token)),
            )
        return token

    async def state(self, token: str) -> dict:
        async with self.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            row = await self._resolve(conn, cur, token)
            case = row["id"]
            if row["chat_opened_at"] is None and not row["opted_out"]:
                await conn.execute(
                    """UPDATE conversations SET chat_opened_at = clock_timestamp()
                       WHERE id = %s AND chat_opened_at IS NULL""",
                    (case,),
                )
            await cur.execute(
                """
                SELECT role AS event, created_at AS time, id::text AS sequence, sealed_text
                FROM conversation_messages WHERE conversation_id = %s ORDER BY id
                """,
                (case,),
            )
            messages = await cur.fetchall()
        for message in messages:
            message["text"] = self.conversations.cipher.decrypt(message.pop("sealed_text")).decode()
        conversations = self.conversations
        policy = conversations.policy_for(conversations.stored_brand(row["brand"], row["sealed_context"]))
        options = menu_options(MenuState(
            language=row["language"],
            reason_code=row["reason_code"],
            kind=row["proposal_kind"],
            day=row["proposal_date"],
            slot=row["proposal_slot"],
            revision=row["proposal_revision"],
            awaiting=row["awaiting_confirmation"],
            action_status=row["action_status"],
            pending_clock=row["pending_clock"],
            handoff=row["handoff"],
            opted_out=row["opted_out"],
            owner_name=row["owner_name"],
            active=row["active"],
            evaluation=row["is_evaluation"],
            policy=policy,
            now=conversations.clock(),
        ))
        return {
            "messages": messages, "can_reply": not row["opted_out"], "language": row["language"],
            "operator": row["owner_name"], "handoff": row["handoff"],
            "options": as_option_dicts(options),
        }

    async def send(self, token: str, message: ChatMessage) -> None:
        async with self.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            row = await self._resolve(conn, cur, token)
        await self.conversations.message(
            row["id"], message.text,
            client_message_id=message.client_message_id,
            expected_revision=message.proposal_revision,
        )

    @staticmethod
    async def _resolve(conn, cur, token: str) -> dict:
        if len(token) != 43:
            raise ConversationError(404)
        await cur.execute(
            """
            SELECT c.id, c.language, c.owner_name, p.opted_out, c.handoff, c.chat_opened_at,
                   c.proposal_kind, c.proposal_date, c.proposal_slot, c.proposal_revision,
                   c.awaiting_confirmation, c.pending_clock, c.is_evaluation,
                   i.brand, i.sealed_context, i.reason_code,
                   s.active_incident_id = c.incident_id AS active, a.status AS action_status
            FROM customer_chat_links l JOIN conversations c ON c.id = l.conversation_id
            JOIN ndr_shipments s ON s.active_incident_id = c.incident_id
            JOIN ndr_incidents i ON i.id = c.incident_id
            JOIN contact_preferences p ON p.tenant_id = c.tenant_id AND p.contact_digest = c.contact_digest
            LEFT JOIN tms_actions a ON a.id = c.action_id
            WHERE l.token_digest = %s AND l.expires_at > clock_timestamp() AND NOT c.is_evaluation
            """,
            (_digest(token),),
        )
        row = await cur.fetchone()
        if row is None:
            raise ConversationError(404)
        return row


def attach_customer_chat(app: FastAPI, chat: CustomerChat) -> None:
    def token(request: Request) -> str:
        authorization = request.headers.get("Authorization", "")
        scheme, _, value = authorization.partition(" ")
        return value if scheme.lower() == "bearer" else ""

    @app.get("/api/chat/state")
    async def state(request: Request, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return await chat.state(token(request))

    @app.post("/api/chat/messages", status_code=204)
    async def send(request: Request, body: ChatMessage):
        if not body.text.strip():
            raise ConversationError(422)
        async with asyncio.timeout(30):
            await chat.send(token(request), body)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})


def attach_frontend(app: FastAPI, frontend: Path) -> None:
    app.mount("/assets", StaticFiles(directory=frontend / "assets"), name="web-assets")

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(
            frontend / "index.html",
            headers={
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
            },
        )
