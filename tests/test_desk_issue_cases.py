"""Concrete address and time desk issue cases, including server-driven menus."""

import asyncio
import json
from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet
from psycopg.rows import dict_row

from dellivery.api import create_app
from dellivery.conversations import ConversationError, Conversations
from dellivery.customer_chat import CustomerChat
from dellivery.desk import Desk
from dellivery.desk_api import DeskAccess
from dellivery.intake import NdrEvent
from dellivery.replies import MENU_COPY, OUTCOME_COPY, REPLIES
from dellivery.tms import TmsDispatchBlocked

KEY = "issue-cases-tenant"
NOW = datetime(2026, 12, 21, 4, tzinfo=UTC)  # Monday 21 Dec, 09:30 IST
SERVICEABLE = {"110016", "400021", "560038", "600020", "641012"}


class IssueGateway:
    replay_window_seconds = 120

    def __init__(self, reason="CUSTOMER_NOT_REACHABLE", language="en", phone="9999900000"):
        self.reason = reason
        self.language = language
        self.phone = phone
        self.writes = []
        self.pin_checks = []

    async def find_ndr(self, awb, api_key):
        return NdrEvent.from_pilot({
            "awb": awb, "ndr_id": "ndr-" + awb, "brand": "Fixture",
            "reason_code": self.reason, "attempt_no": 1,
            "attempted_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
            "courier_remark": "Issue case", "payment_mode": "COD", "cod_amount": 799,
            "customer": {"phone": self.phone, "preferred_language": self.language},
            "address": {},
        })

    async def pin_serviceable(self, api_key, pincode):
        self.pin_checks.append(pincode)
        return pincode in SERVICEABLE

    async def send(self, api_key, kind, write, *, previously_dispatched, authorize):
        if not await authorize():
            raise TmsDispatchBlocked("issue fixture blocked this send")
        self.writes.append((kind, json.loads(write.body)))


class NoModel:
    def confirms(self, text, **kwargs):
        raise AssertionError("Menus and local rules must not call the model interpreter")


def build(connect, *, reason="CUSTOMER_NOT_REACHABLE", language="en", phone="9999900000", now=NOW):
    gateway = IssueGateway(reason, language, phone)
    clock = [now]
    service = Conversations(
        connect, Fernet(Fernet.generate_key()), b"issue-cases-secret", gateway,
        lambda: clock[0], interpreter=NoModel(),
    )
    desk = Desk(service, service.tenant_for_key(KEY))
    return gateway, service, desk, clock


async def web_chat(service, desk, case):
    chat = CustomerChat(service)
    token = await chat.issue(desk.tenant_id, case)
    app = create_app(service, chat=chat)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test")
    return chat, client, {"Authorization": f"Bearer {token}"}


async def send_option(client, auth, option):
    response = await client.post("/api/chat/messages", headers=auth, json={
        "text": option["text"], "client_message_id": str(uuid4()),
        "proposal_revision": option["revision"],
    })
    assert response.status_code == 204, (response.text, option)
    return (await client.get("/api/chat/state", headers=auth)).json()


async def desk_row(desk, case):
    rows = (await desk.cases())["cases"]
    return next(row for row in rows if row["id"] == str(case))


# ---------------------------------------------------------------- Address cases


def test_address_case_1_opener_offers_route_menu_and_immediate_desk_handoff(database):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect, reason="ADDRESS_ISSUE", language="ta")
            case, opener = await service.start("addr-menu", KEY)
            assert "முகவரி" in opener
            chat, client, auth = await web_chat(service, desk, case)
            async with client:
                state = (await client.get("/api/chat/state", headers=auth)).json()
                assert [option["intent"] for option in state["options"]] == ["desk"]
                assert state["options"][0]["text"] == MENU_COPY["ta"]["desk"]
                assert state["can_reply"] and not state["handoff"] and gateway.writes == []
                after = await send_option(client, auth, state["options"][0])
                assert after["handoff"] and after["options"] == []
                assert (await desk_row(desk, case))["status"] == "handoff"
                assert gateway.writes == []
    asyncio.run(run())


@pytest.mark.parametrize("landmark_reply", ["near Library", "um its near Library"])
def test_address_case_2_partial_address_stepwise_then_menu_confirmation(database, landmark_reply):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect, reason="ADDRESS_ISSUE")
            case, opener = await service.start("addr-partial", KEY)
            assert "trouble finding your address" in opener
            assert "landmark" in await service.message(case, "Flat 14, Example Lane")
            assert "six-digit pincode" in await service.message(case, landmark_reply)
            summary = await service.message(case, "pincode 600020")
            assert summary == "Please confirm this delivery address: Flat 14, Example Lane, near Library, PIN 600020."
            chat, client, auth = await web_chat(service, desk, case)
            async with client:
                state = (await client.get("/api/chat/state", headers=auth)).json()
                assert [option["intent"] for option in state["options"]] == ["confirm", "desk"]
                await send_option(client, auth, state["options"][0])
            assert gateway.writes == [("address_update", {
                "awb": "addr-partial", "line1": "Flat 14, Example Lane",
                "landmark": "Library", "pincode": "600020",
            })]
            assert gateway.pin_checks == ["600020", "600020"]
    asyncio.run(run())


def test_address_case_3_unserviceable_pin_keeps_line1_and_landmark(database):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect, reason="ADDRESS_ISSUE")
            case, _ = await service.start("addr-pin", KEY)
            rejected = await service.message(
                case, "Flat 14, Example Lane, near Library, pincode 999999",
            )
            assert "isn't serviceable" in rejected
            chat, client, auth = await web_chat(service, desk, case)
            async with client:
                state = (await client.get("/api/chat/state", headers=auth)).json()
                assert [option["intent"] for option in state["options"]] == ["desk"]
                summary = await service.message(case, "pincode 600020")
            assert summary == "Please confirm this delivery address: Flat 14, Example Lane, near Library, PIN 600020."
            assert await service.message(case, "Yes, confirm") == "Your delivery address was updated."
            assert gateway.pin_checks == ["999999", "600020", "600020"]
            assert len(gateway.writes) == 1 and gateway.writes[0][0] == "address_update"
            assert gateway.writes[0][1]["pincode"] == "600020"
    asyncio.run(run())


@pytest.mark.parametrize(("language", "address", "line1", "landmark", "confirm"), [
    ("ta", "Flat 014, Example Lane, Library அருகில், பின்கோடு 600020",
     "Flat 014, Example Lane", "Library", "ஆமாம், உறுதி செய்யுங்கள்."),
    ("hi", "फ्लैट 014, लेक रोड, लाइब्रेरी के पास, पिनकोड 600020",
     "फ्लैट 014, लेक रोड", "लाइब्रेरी", "जी हाँ, कर दीजिए।"),
])
def test_address_case_4_leading_zero_flat_and_localized_address(database, language, address, line1, landmark, confirm):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect, reason="ADDRESS_ISSUE", language=language)
            case, _ = await service.start(f"addr-local-{language}", KEY)
            summary = await service.message(case, address)
            assert line1 in summary and landmark in summary and "600020" in summary
            receipt = await service.message(case, confirm)
            assert receipt == OUTCOME_COPY[language]["done_address_update"]
            assert len(gateway.writes) == 1 and gateway.writes[0][0] == "address_update"
            assert gateway.writes[0][1]["line1"] == line1
            assert gateway.writes[0][1]["landmark"] == landmark
            assert gateway.writes[0][1]["pincode"] == "600020"
    asyncio.run(run())


def test_address_case_5_payment_credentials_are_redacted_without_a_write(database):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect, reason="ADDRESS_ISSUE")
            case, _ = await service.start("addr-private", KEY)
            reply = await service.message(case, "Flat 14, Example Lane, near Library, 600020, OTP 123456")
            assert "keep OTPs" in reply
            assert gateway.writes == [] and gateway.pin_checks == []
            async with connect() as conn:
                stored = await (await conn.execute(
                    "SELECT sealed_text FROM conversation_messages WHERE conversation_id = %s AND role = 'customer'",
                    (case,),
                )).fetchone()
            assert service.cipher.decrypt(stored[0]).decode() == "[payment credentials omitted]"
    asyncio.run(run())


def test_address_case_6_two_unhelpful_address_replies_route_to_desk(database):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect, reason="ADDRESS_ISSUE")
            case, _ = await service.start("addr-unhelpful", KEY)
            assert "house or flat number" in await service.message(case, "wrong")
            assert "flag this for the delivery desk" in await service.message(case, "still wrong")
            chat, client, auth = await web_chat(service, desk, case)
            async with client:
                state = (await client.get("/api/chat/state", headers=auth)).json()
                assert state["handoff"] and state["options"] == []
            assert (await desk_row(desk, case))["status"] == "handoff"
            assert gateway.writes == []
    asyncio.run(run())


def test_address_case_7_change_after_acknowledged_address_update_hands_off_without_second_write(database):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect, reason="ADDRESS_ISSUE")
            case, _ = await service.start("addr-ack-change", KEY)
            await service.message(case, "Flat 14, Example Lane, near Library, pincode 600020")
            assert await service.message(case, "Yes, confirm") == "Your delivery address was updated."
            await service.message(case, "Move to 23 December morning, OTP 123456")
            timeline = await desk.timeline(case)
            assert not any("123456" in str(event) for event in timeline["events"])
            reply = await service.message(case, "Move to 23 December morning")
            assert reply is not None and "already confirmed" in reply and "delivery desk" in reply
            assert len(gateway.writes) == 1 and gateway.writes[0][0] == "address_update"
            row = await desk_row(desk, case)
            assert row["status"] == "handoff" and row["desk_request_id"] is None
            chat, client, auth = await web_chat(service, desk, case)
            async with client:
                handoff_state = (await client.get("/api/chat/state", headers=auth)).json()
                assert handoff_state["handoff"] and handoff_state["options"] == []
                await desk.takeover(case, "Fatima")
                await desk.reply(case, "Fatima", "I can check the delivery change.")
    asyncio.run(run())


# -------------------------------------------------------------------- Time cases


@pytest.mark.parametrize("language", ["en", "hinglish", "hi", "ta"])
def test_time_case_1_reason_based_date_and_slot_menus_in_four_languages(database, language):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect, language=language)
            case, opener = await service.start(f"menu-{language}", KEY)
            assert opener == REPLIES[language]["open"]
            chat, client, auth = await web_chat(service, desk, case)
            async with client:
                state = (await client.get("/api/chat/state", headers=auth)).json()
                dates = [option for option in state["options"] if option["intent"] == "date"]
                assert [option["text"] for option in dates] == [
                    "2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24",
                ]
                assert state["options"][-1]["text"] == MENU_COPY[language]["desk"]
                assert "9999900000" not in json.dumps(state["options"])
                state = await send_option(client, auth, dates[1])
                slots = [option for option in state["options"] if option["intent"] == "slot"]
                assert [option["text"] for option in slots] == [
                    REPLIES[language]["morning"], REPLIES[language]["afternoon"], REPLIES[language]["evening"],
                ]
                state = await send_option(client, auth, slots[2])
                assert state["options"][0]["intent"] == "confirm"
                assert state["options"][0]["text"] == MENU_COPY[language]["confirm"]
                stale = dict(state["options"][0], revision=1)
                response = await client.post("/api/chat/messages", headers=auth, json={
                    "text": stale["text"], "client_message_id": str(uuid4()),
                    "proposal_revision": stale["revision"],
                })
                assert response.status_code == 409
                state = await send_option(client, auth, state["options"][0])
                assert any(entry["event"] == "receipt" for entry in state["messages"])
            assert gateway.writes == [("reattempt", {
                "awb": f"menu-{language}", "date": "2026-12-22", "slot": "evening",
            })]
    asyncio.run(run())


def test_time_case_2_revised_proposal_invalidates_previous_menu(database):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect)
            case, _ = await service.start("menu-revision", KEY)
            assert "confirm a delivery re-attempt on 22-12-2026 in the evening" in await service.message(
                case, "Tomorrow evening",
            )
            chat, client, auth = await web_chat(service, desk, case)
            async with client:
                state = (await client.get("/api/chat/state", headers=auth)).json()
                alternatives = [option for option in state["options"] if option["intent"] in {"date", "slot"}]
                assert alternatives and all(option["revision"] == 1 for option in state["options"])
                chosen = alternatives[0]
                state = await send_option(client, auth, chosen)
                confirm = next(option for option in state["options"] if option["intent"] == "confirm")
                assert confirm["revision"] == 2 and "22-12-2026 in the morning" in " ".join(
                    entry["text"] for entry in state["messages"] if entry["event"] == "agent"
                )
                response = await client.post("/api/chat/messages", headers=auth, json={
                    "text": confirm["text"], "client_message_id": str(uuid4()),
                    "proposal_revision": 1,
                })
                assert response.status_code == 409
                state = await send_option(client, auth, confirm)
                assert any(entry["event"] == "receipt" for entry in state["messages"])
            assert len(gateway.writes) == 1 and gateway.writes[0][0] == "reattempt"
            assert gateway.writes[0][1]["date"] in chosen["text"]
    asyncio.run(run())


def test_time_case_3_sunday_out_of_window_and_elapsed_slots_are_not_offered(database):
    async def run():
        async with database() as connect:
            gateway, service, desk, clock = build(connect, now=datetime(2026, 12, 21, 12, tzinfo=UTC))
            # 17:30 IST: every slot on 21 December has closed.
            case, _ = await service.start("menu-elapsed", KEY)
            assert "That time isn't available" in await service.message(case, "today morning")
            assert "Please choose one available slot" in await service.message(case, "Sunday")
            assert "Please choose one available slot" in await service.message(case, "30 December")
            chat, client, auth = await web_chat(service, desk, case)
            async with client:
                state = (await client.get("/api/chat/state", headers=auth)).json()
                dates = [option["text"] for option in state["options"] if option["intent"] == "date"]
                assert dates == ["2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"]
                today_slots = await send_option(client, auth, state["options"][0])
                assert [option["text"] for option in today_slots["options"] if option["intent"] == "slot"] == [
                    "evening",
                ]
                next_day = dict(
                    next(option for option in state["options"] if option["text"] == "2026-12-22"),
                    revision=today_slots["options"][0]["revision"],
                )
                future_slots = await send_option(client, auth, next_day)
                assert [option["text"] for option in future_slots["options"] if option["intent"] == "slot"] == [
                    "morning", "afternoon", "evening",
                ]
            assert gateway.writes == []
    asyncio.run(run())


def test_time_case_4_hard_cutoff_clears_previous_slot_and_stale_confirmation(database):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect)
            case, _ = await service.start("hard-time", KEY)
            assert "any time in that window" in await service.message(case, "tomorrow around 6pm")
            assert "isn't available" in await service.message(case, "actually after 6pm only")
            assert "Would morning, afternoon, or evening" in await service.message(case, "yes")
            assert "confirm a delivery re-attempt on 22-12-2026 in the evening" in await service.message(
                case, "evening is fine",
            )
            assert await service.message(case, "Yes, confirm") == (
                "The delivery re-attempt is scheduled for 22-12-2026 in the evening."
            )
            assert gateway.writes == [("reattempt", {
                "awb": "hard-time", "date": "2026-12-22", "slot": "evening",
            })]
    asyncio.run(run())


def test_time_case_5_ambiguous_clock_offers_am_pm_menu_and_window_caveat(database):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect, language="hi")
            case, _ = await service.start("clock-menu", KEY)
            assert "सुबह का समय है या शाम का" in await service.message(case, "कल ६ बजे")
            chat, client, auth = await web_chat(service, desk, case)
            async with client:
                state = (await client.get("/api/chat/state", headers=auth)).json()
                assert [option["text"] for option in state["options"] if option["intent"] == "meridiem"] == [
                    "am", "pm",
                ]
                state = await send_option(client, auth, state["options"][1])
                assert "शाम" in " ".join(entry["text"] for entry in state["messages"])
                assert "गारंटी नहीं" in " ".join(entry["text"] for entry in state["messages"])
                confirm = next(option for option in state["options"] if option["intent"] == "confirm")
                state = await send_option(client, auth, confirm)
                assert any(entry["event"] == "receipt" for entry in state["messages"])
            assert gateway.writes == [("reattempt", {
                "awb": "clock-menu", "date": "2026-12-22", "slot": "evening",
            })]
    asyncio.run(run())


@pytest.mark.parametrize(("change_at", "review_kind", "priority", "copy_fragment"), [
    (datetime(2026, 12, 21, 18, 1, tzinfo=UTC), "standard", 0, "delivery desk will check"),
    (datetime(2026, 12, 21, 18, 30, tzinfo=UTC), "same_day", 2, "same-day change request"),
    (datetime(2026, 12, 23, 4, tzinfo=UTC), "missed_window", 1, "has passed"),
])
def test_time_cases_6_to_8_midnight_cutoff_creates_one_standard_same_day_or_missed_request(
    database, change_at, review_kind, priority, copy_fragment,
):
    async def run():
        async with database() as connect:
            gateway, service, desk, clock = build(connect)
            clock[0] = datetime(2026, 12, 21, 15, tzinfo=UTC)
            case, _ = await service.start("cutoff-case", KEY)
            assert await service.message(case, "Tomorrow evening") is not None
            assert await service.message(case, "Yes") == (
                "The delivery re-attempt is scheduled for 22-12-2026 in the evening."
            )
            clock[0] = change_at
            reply = await service.message(case, "Move to 23 December morning")
            assert reply is not None and "22 December evening" in reply and copy_fragment in reply
            assert len(gateway.writes) == 1 and gateway.writes[0][0] == "reattempt"
            async with connect() as conn, conn.cursor(row_factory=dict_row) as cur:
                await cur.execute("SELECT * FROM desk_requests")
                requests = await cur.fetchall()
            assert len(requests) == 1
            row = requests[0]
            assert row["review_kind"] == review_kind and row["priority"] == priority
            assert row["original_date"] == date(2026, 12, 22) and row["original_slot"] == "evening"
            assert row["requested_date"] == date(2026, 12, 23) and row["requested_slot"] == "morning"
            assert row["status"] == "pending" and row["request_revision"] == 1
            desk_case = await desk_row(desk, case)
            assert desk_case["status"] == "resolved_with_desk_request"
            assert desk_case["original_date"] == date(2026, 12, 22) and desk_case["original_slot"] == "evening"
            chat, client, auth = await web_chat(service, desk, case)
            async with client:
                state = (await client.get("/api/chat/state", headers=auth)).json()
                assert state["options"] == [] and state["handoff"] and state["can_reply"]
    asyncio.run(run())


def test_time_case_9_stop_after_open_desk_request_suppresses_chat_link_and_progress(database):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect)
            case, _ = await service.start("change-stop", KEY)
            await service.message(case, "Tomorrow evening")
            await service.message(case, "Yes")
            await service.message(case, "Move to 23 December morning")
            assert await service.message(case, "STOP") is None
            assert (await desk_row(desk, case))["status"] == "suppressed"
            chat = CustomerChat(service)
            with pytest.raises(ConversationError) as blocked:
                await chat.issue(desk.tenant_id, case)
            assert blocked.value.status == 409
            assert await service.message(case, "Yes") is None
            assert [kind for kind, _ in gateway.writes] == ["reattempt", "opt_out"]
    asyncio.run(run())


def test_time_case_10_reconcile_blocks_competing_change_and_menus(database):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect)
            case, _ = await service.start("change-reconcile", KEY)
            await service.message(case, "Tomorrow evening")
            await service.message(case, "Yes")
            async with connect() as conn:
                await conn.execute(
                    "UPDATE tms_actions SET status = 'reconcile' WHERE id = (SELECT action_id FROM conversations WHERE id = %s)",
                    (case,),
                )
            reply = await service.message(case, "Move to 23 December morning")
            assert reply is not None and "still being checked with Dellivery" in reply
            async with connect() as conn:
                assert (await (await conn.execute("SELECT count(*) FROM desk_requests")).fetchone())[0] == 0
            assert (await desk_row(desk, case))["status"] == "write_pending"
            chat, client, auth = await web_chat(service, desk, case)
            async with client:
                assert (await client.get("/api/chat/state", headers=auth)).json()["options"] == []
            assert [kind for kind, _ in gateway.writes] == ["reattempt"]
    asyncio.run(run())


def test_time_case_11_desk_requests_are_tenant_isolated(database):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect)
            case, _ = await service.start("tenant-one", KEY)
            await service.message(case, "Tomorrow evening")
            await service.message(case, "Yes")
            await service.message(case, "Move to 23 December morning")
            other_key = "issue-other-tenant"
            other = Conversations(connect, service.cipher, service.secret, gateway, lambda: NOW, interpreter=NoModel())
            other_case, _ = await other.start("tenant-two", other_key)
            await other.message(other_case, "Tomorrow evening")
            await other.message(other_case, "Yes")
            await other.message(other_case, "Move to 23 December morning")
            async with connect() as conn:
                counts = await (await conn.execute(
                    "SELECT tenant_id, count(*) FROM desk_requests GROUP BY tenant_id"
                )).fetchall()
            assert len(counts) == 2 and all(count == 1 for _, count in counts)
            assert [row["id"] for row in (await desk.cases())["cases"]] == [str(case)]
            with pytest.raises(ConversationError) as hidden:
                await desk.timeline(other_case)
            assert hidden.value.status == 404
    asyncio.run(run())


@pytest.mark.parametrize(("reason", "intent", "menu_text", "confirm_copy"), [
    ("COD_NOT_READY", "action", "Pay online", "online payment link"),
    ("CUSTOMER_REFUSED", "action", "Return the parcel", "returned to the sender"),
])
def test_time_case_12_reason_specific_action_menus_use_the_same_confirmation_path(
    database, reason, intent, menu_text, confirm_copy,
):
    async def run():
        async with database() as connect:
            gateway, service, desk, _ = build(connect, reason=reason)
            case, _ = await service.start(f"reason-{reason}", KEY)
            chat, client, auth = await web_chat(service, desk, case)
            async with client:
                state = (await client.get("/api/chat/state", headers=auth)).json()
                action = next(option for option in state["options"] if option["intent"] == intent)
                assert action["text"] == menu_text
                state = await send_option(client, auth, action)
                assert confirm_copy in " ".join(
                    entry["text"] for entry in state["messages"] if entry["event"] == "agent"
                )
                confirm = next(option for option in state["options"] if option["intent"] == "confirm")
                state = await send_option(client, auth, confirm)
                assert any(entry["event"] == "receipt" for entry in state["messages"])
            assert len(gateway.writes) == 1
            assert gateway.writes[0][0] == ("prepaid" if reason == "COD_NOT_READY" else "rto")
    asyncio.run(run())


def test_gemini_confirms_pending_address_using_only_the_reply(database):
    from dellivery.interpretation import GeminiBookingInterpreter

    async def run():
        prompts = []

        def provider(request):
            payload = json.loads(request.content)
            assert payload["contents"] == [{"role": "user", "parts": [{"text": "that would be great thanks"}]}]
            assert "confirm_delivery_address" in payload["systemInstruction"]["parts"][0]["text"]
            prompts.append(payload)
            return httpx.Response(200, json={"candidates": [{
                "finishReason": "STOP", "content": {"parts": [
                    {"functionCall": {"name": "confirm_delivery_address"}},
                ]},
            }]})

        async with database() as connect, httpx.AsyncClient(
            base_url="https://model.invalid", transport=httpx.MockTransport(provider),
        ) as client:
            gateway, service, _, _ = build(connect, reason="ADDRESS_ISSUE")
            service.interpreter = GeminiBookingInterpreter(client, "fixture")
            case, _ = await service.start("addr-gemini", KEY)
            assert "landmark" in await service.message(case, "Flat 14, Example Lane")
            assert "six-digit pincode" in await service.message(case, "um its near Library")
            assert "Please confirm" in await service.message(case, "600020")
            assert not prompts and not gateway.writes
            await service.message(case, "that would be great thanks")
            assert len(prompts) == 1
            assert gateway.writes == [("address_update", {
                "awb": "addr-gemini", "line1": "Flat 14, Example Lane",
                "landmark": "Library", "pincode": "600020",
            })]

    asyncio.run(run())


def test_stop_completes_while_address_confirmation_model_is_waiting(database):
    async def run():
        entered = asyncio.Event()
        release = asyncio.Event()

        class WaitingModel:
            async def confirms(self, text, *, address=False):
                assert address
                entered.set()
                await release.wait()
                return True

        async with database() as connect:
            gateway, service, _, _ = build(connect, reason="ADDRESS_ISSUE")
            service.interpreter = WaitingModel()
            case, _ = await service.start("addr-model-stop", KEY)
            await service.message(case, "Flat 14, Example Lane, near Library, 600020")
            waiting = asyncio.create_task(service.message(case, "that would be great thanks"))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                await asyncio.wait_for(service.message(case, "STOP"), 2)
            finally:
                release.set()
                await waiting
            assert [kind for kind, _ in gateway.writes] == ["opt_out"]

    asyncio.run(run())
