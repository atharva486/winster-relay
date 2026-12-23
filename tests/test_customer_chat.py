import asyncio
from datetime import timedelta
from uuid import uuid4

import httpx

from dellivery.actions import dispatch_one
from dellivery.api import create_app
from dellivery.customer_chat import CustomerChat
from dellivery.desk_api import DeskAccess
from dellivery.tms import TmsUnavailable
from test_desk import KEY, NOW, build


def test_private_link_reissue_and_browser_retry_are_safe(database):
    async def run():
        async with database() as connect:
            gateway, service, desk = build(connect)
            case, _ = await service.start("fixture-awb", KEY)
            chat = CustomerChat(service)
            app = create_app(service, desk_config=(desk, DeskAccess("Fatima", "fixture-pass")), chat=chat)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://test"
            ) as client:
                url = f"/api/desk/cases/{case}/chat-link"
                assert (await client.post(url)).status_code == 401
                login = await client.post("/api/desk/login", json={"operator": "Fatima", "password": "fixture-pass"})
                csrf = {"X-CSRF-Token": login.json()["csrf_token"]}
                assert (await client.post(url)).status_code == 403
                one = (await client.post(url, headers=csrf)).json()["token"]
                two = (await client.post(url, headers=csrf)).json()["token"]
                assert one != two
                assert (await client.get("/api/chat/state", headers={"Authorization": f"Bearer {one}"})).status_code == 404
                auth = {"Authorization": f"Bearer {two}"}
                assert (await client.get("/api/chat/state", headers=auth)).json()["can_reply"]
                proposal = {"text": "Tomorrow morning", "client_message_id": str(uuid4())}
                confirmation = {"text": "Yes", "client_message_id": str(uuid4())}
                for body in (proposal, proposal, confirmation, confirmation):
                    response = await client.post("/api/chat/messages", json=body, headers=auth)
                    assert response.status_code == 204
                altered = dict(proposal, text="Tomorrow afternoon")
                assert (await client.post("/api/chat/messages", json=altered, headers=auth)).status_code == 409
                result = (await client.get("/api/chat/state", headers=auth)).json()
                assert sum(entry["event"] == "customer" for entry in result["messages"]) == 2
                assert sum(entry["event"] == "receipt" for entry in result["messages"]) == 1
                assert [kind for kind, _ in gateway.writes] == ["reattempt"]

                async with connect() as conn:
                    await conn.execute("UPDATE customer_chat_links SET expires_at = clock_timestamp()")
                assert (await client.get("/api/chat/state", headers=auth)).status_code == 404

    asyncio.run(run())


def test_background_acknowledgement_adds_receipt_without_another_customer_turn(database):
    async def run():
        async with database() as connect:
            gateway, service, desk = build(connect)
            send = gateway.send

            async def unavailable(*_args, **_kwargs):
                raise TmsUnavailable("fixture quota deadline")

            gateway.send = unavailable
            chat = CustomerChat(service)
            case, _ = await service.start("fixture-awb", KEY)
            token = await chat.issue(desk.tenant_id, case)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, chat=chat)), base_url="https://test"
            ) as client:
                auth = {"Authorization": f"Bearer {token}"}
                for text, status in (("Tomorrow morning", 204), ("Yes", 503)):
                    response = await client.post("/api/chat/messages", headers=auth, json={
                        "text": text, "client_message_id": str(uuid4()),
                    })
                    assert response.status_code == status
                before = (await client.get("/api/chat/state", headers=auth)).json()["messages"]
                assert not any(message["event"] == "receipt" for message in before)

                async with connect() as conn:
                    await conn.execute("UPDATE tms_actions SET available_at = clock_timestamp()")
                gateway.send = send
                assert await dispatch_one(service.actions, service._send)
                after = (await client.get("/api/chat/state", headers=auth)).json()["messages"]
                receipts = [message["text"] for message in after if message["event"] == "receipt"]
                assert receipts == ["The delivery re-attempt is scheduled for 22-12-2026 in the morning."]
                assert len(gateway.writes) == 1

    asyncio.run(run())


def test_customer_inbox_receives_operator_reply_without_bot_competition(database):
    async def run():
        async with database() as connect:
            gateway, service, desk = build(connect)
            chat = CustomerChat(service)
            case, _ = await service.start("fixture-awb", KEY)
            token = await chat.issue(desk.tenant_id, case)
            await desk.takeover(case, "Fatima")
            app = create_app(service, chat=chat)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://test"
            ) as client:
                auth = {"Authorization": f"Bearer {token}"}
                response = await client.post("/api/chat/messages", headers=auth, json={
                    "text": "I need help", "client_message_id": str(uuid4()),
                })
                assert response.status_code == 204
                await desk.reply(case, "Fatima", "I can review this delivery.")
                state = (await client.get("/api/chat/state", headers=auth)).json()
                assert state["operator"] == "Fatima" and state["handoff"]
                assert [(m["event"], m["text"]) for m in state["messages"]][1:] == [
                    ("customer", "I need help"), ("operator", "I can review this delivery."),
                ]
                assert gateway.writes == []

    asyncio.run(run())


def test_chat_menu_confirms_only_current_revision_and_can_route_to_desk(database):
    from unittest.mock import AsyncMock

    async def run():
        async with database() as connect:
            gateway, service, desk = build(connect, clock=lambda: NOW + timedelta(hours=6))
            service.interpreter = AsyncMock()
            service.interpreter.prefer_model = True
            chat = CustomerChat(service)
            case, _ = await service.start("fixture-awb", KEY)
            desk_case, _ = await service.start("desk-awb", KEY)
            auth = {"Authorization": f"Bearer {await chat.issue(desk.tenant_id, case)}"}
            desk_auth = {"Authorization": f"Bearer {await chat.issue(desk.tenant_id, desk_case)}"}
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, chat=chat)), base_url="https://test"
            ) as client:
                async def send(headers, text, **fields):
                    return await client.post("/api/chat/messages", headers=headers, json={
                        "text": text, "client_message_id": str(uuid4()), **fields,
                    })

                async def state(headers):
                    return (await client.get("/api/chat/state", headers=headers)).json()

                assert (await state(auth))["menu"]["days"][0] == {
                    "day": "2026-12-21", "slots": ["afternoon", "evening"],
                }
                assert (await send(auth, "2026-12-22 morning")).status_code == 204
                revision = (await state(auth))["menu"]["proposal_revision"]
                assert (await send(auth, "2026-12-22 evening")).status_code == 204
                assert (await send(auth, "Confirm", choice="confirm", revision=revision)).status_code == 409
                assert not gateway.writes
                latest = (await state(auth))["menu"]["proposal_revision"]
                assert (await send(auth, "Confirm", choice="confirm", revision=latest)).status_code == 204
                assert gateway.writes == [
                    ("reattempt", {"awb": "fixture-awb", "date": "2026-12-22", "slot": "evening"}),
                ]
                assert (await send(desk_auth, "Talk to the delivery desk", choice="desk")).status_code == 204
                assert (await state(desk_auth))["handoff"]
                assert (await state(desk_auth))["menu"] is None
                service.interpreter.confirms.assert_not_awaited()

    asyncio.run(run())
