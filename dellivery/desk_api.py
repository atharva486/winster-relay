"""Authenticated, same-origin access to the pilot operations desk."""

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field
from datetime import date
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, FastAPI, Request, Response
from pydantic import BaseModel, Field

from dellivery.conversations import ConversationError
from dellivery.customer_chat import CustomerChat
from dellivery.desk import Desk

COOKIE = "winster_desk"
SESSION_SECONDS = 8 * 60 * 60


@dataclass(frozen=True)
class DeskAccess:
    operator: str
    password: str = field(repr=False)
    secure_cookie: bool = True

    def __post_init__(self) -> None:
        if not self.operator.strip() or not self.password:
            raise ValueError("Desk operator and password are required")


class Login(BaseModel):
    operator: str = Field(min_length=1, max_length=128)
    password: str = Field(min_length=1, max_length=1024)


class Reply(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


Slot = Literal["morning", "afternoon", "evening"]


class RequestRevision(BaseModel):
    requested_date: date | None = None
    requested_slot: Slot | None = None
    expected_revision: int | None = Field(default=None, ge=1)


class RequestDecision(BaseModel):
    status: Literal["approved", "rejected", "cancelled"]
    outcome: str | None = Field(default=None, max_length=1000)
    evidence: str | None = Field(default=None, max_length=1000)
    updated_date: date | None = None
    updated_slot: Slot | None = None
    expected_revision: int | None = Field(default=None, ge=1)


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


def attach_desk(app: FastAPI, desk: Desk, access: DeskAccess, chat: CustomerChat | None = None) -> None:
    router = APIRouter(prefix="/api/desk")

    async def operator(request: Request, *, mutate: bool = False) -> str:
        token = request.cookies.get(COOKIE)
        if not token:
            raise ConversationError(401)
        async with desk.connection() as conn:
            session = await (await conn.execute(
                """
                SELECT operator_name, csrf_digest FROM desk_sessions
                WHERE token_digest = %s AND tenant_id = %s AND expires_at > clock_timestamp()
                """,
                (_digest(token), desk.tenant_id),
            )).fetchone()
        if session is None:
            raise ConversationError(401)
        name, csrf = session
        if mutate and not hmac.compare_digest(csrf, _digest(request.headers.get("X-CSRF-Token", ""))):
            raise ConversationError(403)
        return name

    @router.post("/login")
    async def login(body: Login, response: Response):
        valid_operator = hmac.compare_digest(_digest(body.operator), _digest(access.operator))
        valid_password = hmac.compare_digest(_digest(body.password), _digest(access.password))
        if not valid_operator or not valid_password:
            raise ConversationError(401)
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        async with desk.connection() as conn, conn.transaction():
            await conn.execute("DELETE FROM desk_sessions WHERE expires_at <= clock_timestamp()")
            await conn.execute(
                """
                INSERT INTO desk_sessions VALUES
                    (%s, %s, %s, %s, clock_timestamp() + %s * INTERVAL '1 second')
                """,
                (_digest(token), desk.tenant_id, access.operator, _digest(csrf), SESSION_SECONDS),
            )
        response.set_cookie(
            COOKIE, token, max_age=SESSION_SECONDS, httponly=True, secure=access.secure_cookie,
            samesite="strict", path="/api/desk",
        )
        response.headers["Cache-Control"] = "no-store"
        return {"operator": access.operator, "csrf_token": csrf}

    @router.post("/logout", status_code=204)
    async def logout(request: Request):
        await operator(request, mutate=True)
        async with desk.connection() as conn, conn.transaction():
            await conn.execute(
                "DELETE FROM desk_sessions WHERE token_digest = %s AND tenant_id = %s",
                (_digest(request.cookies[COOKIE]), desk.tenant_id),
            )
        response = Response(status_code=204)
        response.delete_cookie(COOKIE, path="/api/desk")
        return response

    @router.get("/cases")
    async def cases(
        request: Request, response: Response, brand: str | None = None, reason: str | None = None,
        language: str | None = None, status: str | None = None,
        owner: str | None = None, cursor: str | None = None,
    ):
        await operator(request)
        response.headers["Cache-Control"] = "no-store"
        return await desk.cases(brand=brand, reason=reason, language=language, status=status, owner=owner, cursor=cursor)

    @router.get("/cases/{conversation_id}")
    async def timeline(request: Request, conversation_id: UUID, response: Response):
        await operator(request)
        response.headers["Cache-Control"] = "no-store"
        return await desk.timeline(conversation_id)

    @router.get("/metrics")
    async def metrics(request: Request, response: Response):
        await operator(request)
        response.headers["Cache-Control"] = "no-store"
        return await desk.metrics()

    @router.post("/cases/{conversation_id}/takeover")
    async def takeover(request: Request, conversation_id: UUID):
        return await desk.takeover(conversation_id, await operator(request, mutate=True))

    @router.post("/cases/{conversation_id}/messages", status_code=204)
    async def reply(request: Request, conversation_id: UUID, body: Reply):
        await desk.reply(conversation_id, await operator(request, mutate=True), body.text)
        return Response(status_code=204)

    @router.post("/cases/{conversation_id}/request")
    async def revise_request(request: Request, conversation_id: UUID, body: RequestRevision, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return await desk.revise_request(
            conversation_id, await operator(request, mutate=True),
            requested_date=body.requested_date, requested_slot=body.requested_slot,
            expected_revision=body.expected_revision,
        )

    @router.post("/cases/{conversation_id}/request/decision")
    async def progress_request(request: Request, conversation_id: UUID, body: RequestDecision, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return await desk.progress_request(
            conversation_id, await operator(request, mutate=True), status=body.status,
            outcome=body.outcome, evidence=body.evidence,
            updated_date=body.updated_date, updated_slot=body.updated_slot,
            expected_revision=body.expected_revision,
        )

    if chat is not None:
        @router.post("/cases/{conversation_id}/chat-link")
        async def chat_link(request: Request, conversation_id: UUID, response: Response):
            await operator(request, mutate=True)
            response.headers["Cache-Control"] = "no-store"
            return {"token": await chat.issue(desk.tenant_id, conversation_id)}

    app.include_router(router)
