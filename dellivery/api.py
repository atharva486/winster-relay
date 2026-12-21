"""FastAPI entry point for the opt-in evaluator interface."""

import asyncio
import os
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg import OperationalError
from pydantic import BaseModel, ConfigDict, StringConstraints

from dellivery.conversations import ConversationError, Conversations
from dellivery.customer_chat import CustomerChat, attach_customer_chat, attach_frontend
from dellivery.desk import Desk
from dellivery.desk_api import DeskAccess, attach_desk
from dellivery.intake import IntakeError
from dellivery.tms import TmsError

Text = Annotated[str, StringConstraints(min_length=1, max_length=4000, strip_whitespace=True)]


class StartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    awb: Annotated[str, StringConstraints(min_length=1, max_length=128, strip_whitespace=True)]
    tms_api_key: Annotated[str, StringConstraints(min_length=1, max_length=1024)]


class MessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: Text


class Message(BaseModel):
    text: str


class Replies(BaseModel):
    messages: list[Message]


class Started(Replies):
    conversation_id: UUID


def response_messages(text: str | None) -> list[Message]:
    return [] if text is None else [Message(text=text)]


def create_app(
    conversations: Conversations, *, enable_eval: bool | None = None,
    desk_config: tuple[Desk, DeskAccess] | None = None,
    chat: CustomerChat | None = None, frontend: Path | None = None,
) -> FastAPI:
    app = FastAPI(title="Winster Relay")

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, _error):
        # The default validation response echoes invalid inputs, including credentials.
        return JSONResponse(status_code=422, content={"detail": "Invalid request"})

    @app.exception_handler(ConversationError)
    async def conversation_error(_request, error):
        return JSONResponse(status_code=error.status, content={"detail": str(error)})

    @app.exception_handler(TmsError)
    @app.exception_handler(OperationalError)
    @app.exception_handler(TimeoutError)
    async def unavailable(_request, _error):
        return JSONResponse(status_code=503, content={"detail": "Upstream unavailable"})

    @app.exception_handler(IntakeError)
    async def ambiguous_incident(_request, _error):
        return JSONResponse(status_code=409, content={"detail": "Ambiguous incident"})

    if desk_config is not None:
        attach_desk(app, *desk_config, chat)
    if chat is not None:
        attach_customer_chat(app, chat)
    if frontend is not None:
        attach_frontend(app, frontend)
    if enable_eval is None:
        enable_eval = os.getenv("ENABLE_EVAL_HOOKS", "").casefold() in {"1", "true"}
    if not enable_eval:
        return app

    @app.post("/api/eval/conversations")
    async def start(body: StartRequest) -> Started:
        async with asyncio.timeout(30):
            conversation_id, text = await conversations.start(body.awb, body.tms_api_key, evaluation=True)
        return Started(conversation_id=conversation_id, messages=response_messages(text))

    @app.post("/api/eval/conversations/{conversation_id}/messages")
    async def message(conversation_id: UUID, body: MessageRequest) -> Replies:
        async with asyncio.timeout(30):
            text = await conversations.message(conversation_id, body.text)
        return Replies(messages=response_messages(text))

    return app
