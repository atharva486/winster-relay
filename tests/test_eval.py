import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from urllib.parse import urlencode

import httpx
import pytest
from cryptography.fernet import Fernet

from dellivery.api import create_app
from dellivery.conversations import Conversations
from dellivery.intake import NdrEvent
from dellivery.quota import PostgresQuota
from dellivery.tms import Page, TmsTransport, TmsUnavailable

NOW = datetime(2026, 12, 21, 4, tzinfo=UTC)
START = "/api/eval/conversations"


class FixtureGateway:
    replay_window_seconds = 120

    def __init__(self, connect):
        self.quota = PostgresQuota(connect)
        self.bookings = {}
        self.writes = []
        self.block_reattempt = False
        self.pause_attempt = None
        self.pause_kind = "reattempt"
        self.paused = asyncio.Event()
        self.resume = asyncio.Event()
        self.pin_checks = []
        self.unserviceable = {"999999"}

    async def find_ndr(self, awb, api_key):
        if awb == "missing":
            return None
        slot_language = awb.split("-")[0]
        return NdrEvent.from_pilot({
            "awb": awb, "ndr_id": "ndr-" + awb, "attempt_no": 1,
            "attempted_at": NOW.isoformat(),
            "reason_code": "ADDRESS_ISSUE" if awb.endswith("address") else "CUSTOMER_NOT_REACHABLE",
            "brand": "Fixture", "courier_remark": "No answer", "payment_mode": "COD",
            "cod_amount": 700, "address": {},
            "customer": {
                "preferred_language": slot_language,
                "phone": "+91 99999-00000" if awb.endswith("second") else "9999900000",
            },
        })

    async def pin_serviceable(self, api_key, pincode):
        self.pin_checks.append(pincode)
        return pincode not in self.unserviceable

    async def send(self, api_key, kind, write, *, previously_dispatched, authorize):
        if self.block_reattempt and kind == "reattempt":
            raise TmsUnavailable("fixture quota deadline")
        attempt = 0

        async def acquire(digest, *, background):
            nonlocal attempt
            await self.quota.acquire(digest, background=background)
            attempt += 1
            if kind == self.pause_kind and self.pause_attempt == attempt:
                self.paused.set()
                await self.resume.wait()

        async with httpx.AsyncClient(
            base_url="https://tms.invalid", transport=httpx.MockTransport(self.receive)
        ) as client:
            transport = TmsTransport(
                client, api_key=api_key, quota_secret=b"fixture-quota-secret",
                acquire=acquire,
            )
            reply = await transport.write(
                "POST", "/fixture/action?" + urlencode({"kind": kind}), write,
                previously_dispatched=previously_dispatched, authorize=authorize,
            )
            assert reply.json() == {"accepted": True}

    def receive(self, request):
        key = request.headers["Idempotency-Key"]
        kind = request.url.params["kind"]
        self.writes.append((key, kind, request.content))
        if key not in self.bookings:
            self.bookings[key] = (kind, json.loads(request.content))
            if kind == "reattempt":
                raise httpx.ReadError("fixture dropped response after accepting write", request=request)
        return httpx.Response(200, json={"accepted": True})


@pytest.fixture(autouse=True)
def remove_transport_jitter(monkeypatch):
    monkeypatch.setattr("dellivery.tms.random.uniform", lambda low, high: 0)


async def open_case(client, awb="en-first", key="fixture-tenant"):
    response = await client.post(START, json={"awb": awb, "tms_api_key": key})
    assert response.status_code == 200
    assert set(response.json()) == {"conversation_id", "messages"}
    return response.json()


async def send(client, case, text):
    return await client.post(f"{START}/{case['conversation_id']}/messages", json={"text": text})


def test_eval_disabled_and_validation_does_not_echo_secrets(monkeypatch):
    async def run():
        monkeypatch.delenv("ENABLE_EVAL_HOOKS", raising=False)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(None)), base_url="http://test"
        ) as client:
            assert (await client.post(START, json={})).status_code == 404

        monkeypatch.setenv("ENABLE_EVAL_HOOKS", "true")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(None)), base_url="http://test"
        ) as client:
            bad = await client.post(START, json={"awb": "", "tms_api_key": "private-fixture-token"})
            assert bad.status_code == 422
            assert "private-fixture-token" not in bad.text

    asyncio.run(run())


@pytest.mark.parametrize(
    "language,initial,correction,confirmation,display_slot",
    [
        ("en", "Tomorrow morning please", "yes, but afternoon", "Yes, correct", "afternoon"),
        ("hinglish", "Kal subah bhej do", "Haan, par dopahar", "Haan sahi hai", "dopahar"),
        ("hi", "कल सुबह भेज दीजिए", "हाँ, लेकिन दोपहर", "हाँ, सही है", "दोपहर"),
        ("ta", "நாளை காலை வாருங்கள்", "ஆம், ஆனால் மதியம்", "ஆம், சரி", "மதியம்"),
    ],
)
def test_eval_confirms_latest_slot_with_one_booking(
    database, language, initial, correction, confirmation, display_slot
):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client, awb=language + "-first")
                assert case == await open_case(client, awb=language + "-first")
                assert (await send(client, case, initial)).status_code == 200
                corrected = (await send(client, case, correction)).json()["messages"][0]["text"]
                assert display_slot in corrected and "22-12-2026" in corrected
                assert gateway.writes == []
                one, two = await asyncio.gather(
                    send(client, case, confirmation), send(client, case, confirmation)
                )
                assert one.status_code == two.status_code == 200
                assert one.json() == two.json()
                assert display_slot in one.json()["messages"][0]["text"]
                assert len(gateway.writes) == 2
                assert len(gateway.bookings) == 1
                kind, body = next(iter(gateway.bookings.values()))
                assert kind == "reattempt"
                assert body == {"awb": language + "-first", "date": "2026-12-22", "slot": "afternoon"}
            async with connect() as conn:
                assert await (await conn.execute(
                    "SELECT count(*) FROM conversation_messages WHERE role = 'receipt'"
                )).fetchone() == (1,)

    asyncio.run(run())


def test_stop_suppresses_future_incidents_and_cancels_unsent_write(database):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            gateway.block_reattempt = True
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client)
                await send(client, case, "Tomorrow morning")
                assert (await send(client, case, "yes")).status_code == 503
                assert (await send(client, case, "Please don’t message me!")).json() == {"messages": []}
                assert (await send(client, case, "STOP")).json() == {"messages": []}
                assert (await send(client, case, "yes")).json() == {"messages": []}
                assert (await open_case(client, awb="en-second"))["messages"] == []
                assert (await open_case(client, awb="en-second", key="other-tenant"))["messages"]
                assert [kind for _, kind, _ in gateway.writes] == ["opt_out"]
            async with connect() as conn:
                assert await (await conn.execute(
                    "SELECT status FROM tms_actions WHERE kind = 'reattempt'"
                )).fetchone() == ("cancelled",)

    asyncio.run(run())


def test_queued_reattempt_expiring_before_dispatch_cannot_book(database):
    async def run():
        async with database() as connect:
            now = NOW
            gateway = FixtureGateway(connect)
            gateway.block_reattempt = True
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: now)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client)
                await send(client, case, "Today morning")
                assert (await send(client, case, "Yes")).status_code == 503
                async with connect() as conn:
                    await conn.execute("UPDATE tms_actions SET available_at = clock_timestamp()")
                now = datetime(2026, 12, 21, 7, tzinfo=UTC)
                gateway.block_reattempt = False
                result = await send(client, case, "Yes")
                assert "delivery desk" in result.json()["messages"][0]["text"]
                assert gateway.writes == []

    asyncio.run(run())


def test_changed_upstream_contact_does_not_create_a_mismatched_conversation(database):
    class ChangedContact(FixtureGateway):
        changed = False

        async def find_ndr(self, awb, api_key):
            event = await super().find_ndr(awb, api_key)
            if not self.changed:
                return event
            context = json.loads(event.context)
            context["customer"]["phone"] = "8888800000"
            return replace(event, context=json.dumps(context).encode())

    async def run():
        async with database() as connect:
            gateway = ChangedContact(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client)
                gateway.changed = True
                changed = await client.post(START, json={"awb": "en-first", "tms_api_key": "fixture-tenant"})
                assert changed.status_code == 409
                assert (await send(client, case, "Please stop messaging me.")).json() == {"messages": []}
                assert list(gateway.bookings.values()) == [
                    ("opt_out", {"awb": "en-first", "contact": "tel:+919999900000"}),
                ]

    asyncio.run(run())


def test_contextual_stop_hands_off_without_opt_out(database):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client)
                result = await send(client, case, "Stop wasting my time")
                assert "delivery desk" in result.json()["messages"][0]["text"]
                assert (await open_case(client, awb="en-second"))["messages"]
                assert gateway.writes == []

    asyncio.run(run())


@pytest.mark.parametrize("pause_attempt", [1, 2])
def test_stop_blocks_a_write_waiting_for_quota_or_replay(database, pause_attempt):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            gateway.pause_attempt = pause_attempt
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client)
                await send(client, case, "Tomorrow morning")
                confirmation = asyncio.create_task(send(client, case, "Yes"))
                try:
                    await asyncio.wait_for(gateway.paused.wait(), timeout=5)
                    assert (await send(client, case, "STOP")).json() == {"messages": []}
                finally:
                    gateway.resume.set()
                    result = await confirmation
                assert result.status_code == (200 if pause_attempt == 1 else 503)
                if pause_attempt == 1:
                    assert result.json() == {"messages": []}
                expected = ["opt_out"] if pause_attempt == 1 else ["reattempt", "opt_out"]
                assert [kind for _, kind, _ in gateway.writes] == expected
            async with connect() as conn:
                status = await (await conn.execute(
                    "SELECT status FROM tms_actions WHERE kind = 'reattempt'"
                )).fetchone()
                assert status == (("cancelled" if pause_attempt == 1 else "reconcile"),)

    asyncio.run(run())


def test_expired_slot_requires_a_fresh_proposal(database):
    async def run():
        async with database() as connect:
            now = NOW
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: now)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client)
                assert "confirm" in (await send(client, case, "Today morning")).json()["messages"][0]["text"]
                now = datetime(2026, 12, 21, 7, tzinfo=UTC)
                assert "available" in (await send(client, case, "Yes")).json()["messages"][0]["text"]
                assert gateway.writes == []

    asyncio.run(run())


def test_negated_slot_correction_cannot_confirm_the_old_proposal(database):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client)
                await send(client, case, "Tomorrow morning")
                correction = await send(client, case, "Yes, but not in the afternoon")
                assert "confirm" not in correction.json()["messages"][0]["text"].lower()
                await send(client, case, "yes")
                assert gateway.writes == []

    asyncio.run(run())


def test_address_rejects_bad_pin_and_writes_exactly_the_confirmed_correction(database):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client, awb="en-address")
                bad = await send(client, case, "New address: Flat 001, 23rd Avenue, near Cricket Ground, pincode 40002")
                assert "six-digit" in bad.json()["messages"][0]["text"]
                assert gateway.pin_checks == []
                redirected = await send(client, case, "What is the cricket score today?")
                assert "this delivery" in redirected.json()["messages"][0]["text"]
                rejected = await send(client, case, "Sorry, 999999")
                assert "isn't serviceable" in rejected.json()["messages"][0]["text"]
                assert gateway.writes == []
                proposed = await send(client, case, "The pincode is 400021")
                assert "Flat 001" in proposed.json()["messages"][0]["text"]
                assert "400021" in proposed.json()["messages"][0]["text"]
                done = await send(client, case, "Yes, correct")
                assert done.json() == {"messages": [{"text": "Your delivery address was updated."}]}
                assert gateway.pin_checks == ["999999", "400021", "400021"]
                assert list(gateway.bookings.values()) == [("address_update", {
                    "awb": "en-address", "line1": "Flat 001, 23rd Avenue",
                    "landmark": "Cricket Ground", "pincode": "400021",
                })]

    asyncio.run(run())


def test_compound_stop_beats_return_and_redacts_sensitive_text(database):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            cipher = Fernet(Fernet.generate_key())
            service = Conversations(connect, cipher, b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client)
                result = await send(client, case, "Please stop messaging me, I didn't order this. My OTP is 123456.")
                assert result.status_code == 200 and result.json() == {"messages": []}
                assert [kind for _, kind, _ in gateway.writes] == ["opt_out"]
            async with connect() as conn:
                row = await (await conn.execute(
                    "SELECT sealed_text FROM conversation_messages WHERE role = 'customer'"
                )).fetchone()
                assert cipher.decrypt(row[0]).decode() == "[payment credentials omitted]"

    asyncio.run(run())


def test_address_is_not_written_when_serviceability_changes_after_confirmation_prompt(database):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client, awb="en-address")
                proposed = await send(client, case, "Flat 14, Example Lane, near Library, pincode 400021")
                assert "confirm" in proposed.json()["messages"][0]["text"]
                gateway.unserviceable.add("400021")
                denied = await send(client, case, "Yes")
                assert "delivery desk" in denied.json()["messages"][0]["text"]
                assert gateway.writes == []

    asyncio.run(run())


def test_address_credentials_are_redacted_before_transcript_or_tms(database):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            cipher = Fernet(Fernet.generate_key())
            service = Conversations(connect, cipher, b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client, awb="en-address")
                await send(client, case, "Flat 14, Example Lane, near Library")
                otp = await send(client, case, "My OTP is 400021")
                assert "keep OTPs" in otp.json()["messages"][0]["text"]
                card = await send(client, case, "4111 1111 1111 1111")
                assert "keep OTPs" in card.json()["messages"][0]["text"]
                await send(client, case, "Yes")
                assert gateway.pin_checks == gateway.writes == []
            async with connect() as conn:
                rows = await (await conn.execute(
                    "SELECT sealed_text FROM conversation_messages WHERE role = 'customer' ORDER BY id"
                )).fetchall()
                assert [cipher.decrypt(value).decode() for (value,) in rows] == [
                    "Flat 14, Example Lane, near Library", "[payment credentials omitted]",
                    "[payment credentials omitted]", "Yes",
                ]

    asyncio.run(run())


def test_two_unhelpful_address_replies_route_to_desk(database):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client, awb="en-address")
                assert "this delivery" in (await send(client, case, "Who won the match?")).json()["messages"][0]["text"]
                assert "delivery desk" in (await send(client, case, "What is the score?")).json()["messages"][0]["text"]
                assert (await send(client, case, "Yes")).json() == {"messages": []}
                assert gateway.pin_checks == gateway.writes == []

    asyncio.run(run())


@pytest.mark.parametrize(
    "kind,intent,withdrawal",
    [("rto", "Return it", "No, I don't want to return it"),
     ("prepaid", "Can I pay online?", "No, don't send the payment link")],
)
def test_withdrawal_blocks_a_confirmed_action_waiting_to_send(database, kind, intent, withdrawal):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            gateway.pause_kind = kind
            gateway.pause_attempt = 1
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client)
                await send(client, case, intent)
                confirmation = asyncio.create_task(send(client, case, "Yes"))
                try:
                    await asyncio.wait_for(gateway.paused.wait(), timeout=5)
                    result = await send(client, case, withdrawal)
                    assert "delivery desk" in result.json()["messages"][0]["text"]
                finally:
                    gateway.resume.set()
                    accepted = await confirmation
                assert accepted.json() == {"messages": []}
                assert gateway.writes == []
            async with connect() as conn:
                assert await (await conn.execute(
                    "SELECT status FROM tms_actions WHERE kind = %s", (kind,)
                )).fetchone() == ("cancelled",)

    asyncio.run(run())


@pytest.mark.parametrize(
    "language,intent,confirm,kind",
    [
        ("en", "Can I pay online?", "Yes", "prepaid"),
        ("hinglish", "UPI link bhej do", "Haan sahi hai", "prepaid"),
        ("hi", "क्या मैं ऑनलाइन भुगतान कर सकता हूँ?", "हाँ, सही है", "prepaid"),
        ("ta", "ஆன்லைனில் செலுத்தலாமா?", "ஆம், சரி", "prepaid"),
        ("en", "I never ordered this. Cancel it.", "Yes", "rto"),
        ("hinglish", "Nahi chahiye ab, wapas le jao", "Haan sahi hai", "rto"),
        ("hi", "अब नहीं चाहिए, वापस ले जाइए।", "हाँ, सही है", "rto"),
        ("ta", "இனி வேண்டாம், திருப்பி அனுப்புங்கள்.", "ஆம், சரி", "rto"),
    ],
)
def test_prepaid_and_return_require_a_second_affirmative_turn(database, language, intent, confirm, kind):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                awb = language + "-first"
                case = await open_case(client, awb=awb)
                proposed = await send(client, case, intent)
                assert proposed.json()["messages"]
                assert gateway.writes == []
                accepted = await send(client, case, confirm)
                assert accepted.status_code == 200 and accepted.json()["messages"]
                assert list(gateway.bookings.values()) == [(kind, {"awb": awb})]

    asyncio.run(run())


def test_screenshot_hinglish_replay_keeps_the_date_through_clock_corrections(database):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client, awb="hinglish-first")

                async def ask(text):
                    response = await send(client, case, text)
                    assert response.status_code == 200
                    return [item["text"] for item in response.json()["messages"]]

                assert await ask(".") == []
                assert "subah" in (await ask("parso kar sakte hain"))[0].lower()
                first = (await ask("3 baje shaam ke?"))[0]
                assert "23-12-2026" in first and "dopahar" in first and "kabhi bhi aa sakta hai" in first

                for text in ("nhi 9am ki kijiye", "parso 9am", "9am", "23 ko"):
                    reply = (await ask(text))[0]
                    assert "23-12-2026" in reply and "subah" in reply
                    assert "confirm" in reply and gateway.writes == []

                receipt = (await ask("haan theek hai"))[0]
                assert "23-12-2026" in receipt and "subah" in receipt
                assert list(gateway.bookings.values()) == [
                    ("reattempt", {"awb": "hinglish-first", "date": "2026-12-23", "slot": "morning"}),
                ]

    asyncio.run(run())


def test_customer_can_answer_an_am_pm_question_without_repeating_the_hour(database):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client)
                prompt = (await send(client, case, "Tomorrow at 9")).json()["messages"][0]["text"]
                assert "AM or PM" in prompt
                summary = (await send(client, case, "AM")).json()["messages"][0]["text"]
                assert "22-12-2026" in summary and "morning" in summary and gateway.writes == []
                await send(client, case, "OK")
                assert list(gateway.bookings.values()) == [
                    ("reattempt", {"awb": "en-first", "date": "2026-12-22", "slot": "morning"}),
                ]

    asyncio.run(run())


def test_out_of_window_date_correction_invalidates_prior_consent_target(database):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client)
                await send(client, case, "Tomorrow morning")
                unavailable = await send(client, case, "January 23rd at 9am")
                assert "next three days" in unavailable.json()["messages"][0]["text"]
                await send(client, case, "Yes")
                assert gateway.writes == []
                proposal = await send(client, case, "23/12 at 9am")
                assert "23-12-2026" in proposal.json()["messages"][0]["text"]
                await send(client, case, "Yes")
                assert list(gateway.bookings.values()) == [
                    ("reattempt", {"awb": "en-first", "date": "2026-12-23", "slot": "morning"}),
                ]

    asyncio.run(run())


def test_screenshot_english_switch_and_typo_preserve_delivery_context(database):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client, awb="hinglish-first")
                assert "Aapka parcel" in case["messages"][0]["text"]
                for message in ("hey could just send it day after tomorow..", "i said day after tomorow"):
                    result = await send(client, case, message)
                    assert result.json() == {"messages": [{
                        "text": "Got it, Wednesday, 23 December. Would morning, afternoon, or evening work best?",
                    }]}
                    assert gateway.writes == []

                # A bare acknowledgement while the window is missing must not book anything.
                incomplete = await send(client, case, "ok")
                assert "Wednesday, 23 December" in incomplete.json()["messages"][0]["text"]
                assert gateway.writes == []
                window = await send(client, case, "after lunch works")
                assert "23-12-2026 in the afternoon" in window.json()["messages"][0]["text"]
                assert gateway.writes == []
                accepted = await send(client, case, "yes please")
                assert "scheduled for 23-12-2026 in the afternoon" in accepted.json()["messages"][0]["text"]
                assert list(gateway.bookings.values()) == [
                    ("reattempt", {"awb": "hinglish-first", "date": "2026-12-23", "slot": "afternoon"}),
                ]

    asyncio.run(run())


@pytest.mark.parametrize(("request_text", "acknowledgement", "confirmation"), [
    ("Could you please reply in English?", "Of course. I’ll reply in English.", "Yes"),
    ("हिंदी में जवाब दें", "ज़रूर, मैं हिंदी में जवाब दूँगा।", "हाँ, सही है"),
    ("தமிழில் பதிலளிக்கவும்", "சரி, தமிழில் பதிலளிக்கிறேன்.", "ஆம், சரி"),
])
def test_explicit_language_switch_repeats_pending_proposal_in_new_language(
    database, request_text, acknowledgement, confirmation,
):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client, awb="hinglish-first")
                await send(client, case, "parso subah")
                await send(client, case, "checking")
                switch = (await send(client, case, request_text)).json()["messages"][0]["text"]
                assert switch.startswith(acknowledgement) and "23-12-2026" in switch
                assert gateway.writes == []
                await send(client, case, confirmation)
                assert len(gateway.bookings) == 1

    asyncio.run(run())


def test_language_switch_keeps_an_unresolved_clock_question(database):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test"
            ) as client:
                case = await open_case(client, awb="hinglish-first")
                await send(client, case, "9 baje")
                reply = await send(client, case, "Please reply in English.")
                assert "AM or PM" in reply.json()["messages"][0]["text"]
                day = await send(client, case, "AM")
                assert day.json() == {"messages": [{
                    "text": "Which day works for the morning window? The courier can arrive any time in that window.",
                }]}
                assert gateway.writes == []

    asyncio.run(run())


@pytest.mark.parametrize(("turns", "awb"), [
    (["yes", "23rd evening", "yes confirm"], "hinglish-first"),
    (["ji ha", "parso?", "raat ke around after 6pm?", "ji thik hai book kar dijiye"], "en-first"),
])
def test_reported_confirmation_phrases_book_only_the_confirmed_window(database, turns, awb):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test",
            ) as client:
                case = await open_case(client, awb=awb)
                for text in turns[:-1]:
                    assert (await send(client, case, text)).status_code == 200
                    assert gateway.writes == []
                for _ in range(2):
                    assert (await send(client, case, turns[-1])).status_code == 200
                assert list(gateway.bookings.values()) == [
                    ("reattempt", {"awb": awb, "date": "2026-12-23", "slot": "evening"}),
                ]
    asyncio.run(run())


@pytest.mark.parametrize(("awb", "turns", "confirmation", "slot", "receipt"), [
    pytest.param("hinglish-first", [("tmrw after lunch pls", "22-12-2026", "afternoon")],
                 "yep, that works 👍", "afternoon", "is scheduled", id="english-texting-switch"),
    pytest.param("en-first", [("KAL evng plz", "22-12-2026", "shaam")],
                 "haan, pakka", "evening", "schedule ho gayi", id="hinglish-codeswitch"),
    pytest.param("en-first", [("कल सुबह ९ बजे", "22-12-2026", "गारंटी नहीं")],
                 "जी हाँ, कर दीजिए।", "morning", "तय हो गई", id="hindi-script-clock"),
    pytest.param("hi-first", [("நாளை மாலை", "22-12-2026", "மாலை")],
                 "ஆமாம், உறுதி செய்யுங்கள்.", "evening", "திட்டமிடப்பட்டுள்ளது", id="tamil-script-switch"),
    pytest.param("en-first", [("naalaikku kaalai pls", "22-12-2026", "காலை")],
                 "aamam", "morning", "திட்டமிடப்பட்டுள்ளது", id="romanized-tamil-switch"),
    pytest.param("en-first", [
        ("tomorrow around 6pm", "22-12-2026", "any time in that window"),
        ("actually after 6pm only", "isn't available"),
        ("yes", "22 December", "morning, afternoon, or evening"),
        ("evening at 2pm", "Which one time or delivery window"),
        ("evening is fine", "22-12-2026", "Please confirm"),
    ], "sure, go ahead", "evening", "is scheduled", id="hard-cutoff-invalidates-old-proposal"),
    pytest.param("en-first", [
        ("tomorrow evening", "22-12-2026", "evening"),
        ("yes?", "22-12-2026", "Please confirm"),
        ("actually afternoon", "22-12-2026", "afternoon"),
    ], "yup, confirm it", "afternoon", "is scheduled", id="question-and-slot-correction"),
])
def test_realistic_chat_variations_preserve_consent_and_confirm_the_written_outcome(
    database, awb, turns, confirmation, slot, receipt,
):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test",
            ) as client:
                case = await open_case(client, awb=awb)
                for message, *expected in turns:
                    response = await send(client, case, message)
                    assert response.status_code == 200
                    reply = response.json()["messages"][0]["text"]
                    assert all(fragment in reply for fragment in expected), reply
                    assert gateway.writes == []

                response = await send(client, case, confirmation)
                assert response.status_code == 200
                assert receipt in response.json()["messages"][0]["text"]
                assert (await send(client, case, confirmation)).status_code == 200
                assert list(gateway.bookings.values()) == [
                    ("reattempt", {"awb": awb, "date": "2026-12-22", "slot": slot}),
                ]

    asyncio.run(run())


def test_operational_poll_opens_only_current_incidents_after_a_complete_scan(database):
    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW)
            original = await gateway.find_ndr("en-first", "fixture-tenant")
            replacement = replace(original, external_id="latest", attempt_no=2, context=json.dumps({
                **json.loads(original.context), "ndr_id": "latest",
            }).encode())
            changed_contact = replace(original, context=json.dumps({
                **json.loads(original.context), "customer": {"phone": "9999900001"},
            }).encode())
            prepaid = await gateway.find_ndr("en-prepaid", "fixture-tenant")
            prepaid = replace(prepaid, context=json.dumps({
                **json.loads(prepaid.context), "payment_mode": "PREPAID",
            }).encode())
            key = "operational-feed-key"

            async def interrupted(cursor):
                if cursor is not None:
                    raise TmsUnavailable("fixture interrupted")
                return Page((original,), "second")

            async def complete(cursor):
                return Page((original,), "second") if cursor is None else Page((replacement, prepaid), None)

            async def corrected(cursor):
                return Page((changed_contact,), None)

            async def conflicting(cursor):
                return Page((changed_contact,), "second") if cursor is None else Page((original,), None)

            with pytest.raises(TmsUnavailable):
                await service.poll_ndrs(key, interrupted)
            assert await service.poll_ndrs(key, corrected) == 0
            assert await service.poll_ndrs(key, conflicting) == 0
            async with connect() as conn:
                assert await (await conn.execute("SELECT count(*) FROM conversations")).fetchone() == (0,)

            assert await service.poll_ndrs(key, complete) == 2
            assert await service.poll_ndrs(key, complete) == 0
            async with connect() as conn:
                assert await (await conn.execute(
                    """
                    SELECT i.attempt_no, c.is_evaluation, m.role
                    FROM conversations c JOIN ndr_incidents i ON c.incident_id = i.id
                    JOIN conversation_messages m ON m.conversation_id = c.id
                    """
                )).fetchall() == [(2, False, "opener")]
            assert gateway.writes == []

    asyncio.run(run())


def test_booking_interpreter_cannot_bypass_a_pending_delivery_proposal(database):
    from dellivery.interpretation import BookingInterpreter

    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            calls = []

            def model(request):
                calls.append(json.loads(request.content)["input"])
                return httpx.Response(200, json={"status": "completed", "output": [{
                    "type": "message", "content": [{"type": "output_text", "text": '{"decision":"confirm"}'}],
                }]})

            async with httpx.AsyncClient(
                base_url="https://model.invalid", transport=httpx.MockTransport(model),
            ) as model_client:
                service = Conversations(
                    connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW,
                    interpreter=BookingInterpreter(model_client, "fixture-model"),
                )
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test",
                ) as client:
                    case = await open_case(client)
                    assert (await send(client, case, "that would be great thanks")).status_code == 200
                    assert not calls and not gateway.writes
                    await send(client, case, "tomorrow afternoon")
                    await send(client, case, "yes, only if you arrive after 6pm")
                    assert not calls and not gateway.writes
                    await send(client, case, "tomorrow afternoon")
                    receipt = await send(client, case, "that would be great thanks")
                    assert "is scheduled" in receipt.json()["messages"][0]["text"]
                    await send(client, case, "that would be great thanks")
                    assert calls == ["that would be great thanks"]
                    assert list(gateway.bookings.values()) == [
                        ("reattempt", {"awb": "en-first", "date": "2026-12-22", "slot": "afternoon"}),
                    ]

    asyncio.run(run())


@pytest.mark.parametrize("gemini_available", [True, False])
def test_reported_hinglish_booking_uses_the_window_and_survives_model_unavailability(database, gemini_available):
    from dellivery.interpretation import GeminiBookingInterpreter

    async def run():
        async with database() as connect:
            gateway = FixtureGateway(connect)
            calls = []

            def model(request):
                calls.append(json.loads(request.content)["contents"][0]["parts"][0]["text"])
                if not gemini_available:
                    return httpx.Response(429)
                return httpx.Response(200, json={"candidates": [{
                    "finishReason": "STOP",
                    "content": {"parts": [{"functionCall": {"name": "confirm_delivery_window"}}]},
                }]})

            async with httpx.AsyncClient(
                base_url="https://model.invalid", transport=httpx.MockTransport(model),
            ) as model_client:
                service = Conversations(
                    connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW,
                    interpreter=GeminiBookingInterpreter(model_client, "fixture-model"),
                )
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test",
                ) as client:
                    case = await open_case(client, awb="hinglish-first")
                    question = await send(client, case, "ji kya aap parso 11baje ke pehle kar sakte hain..")
                    assert "AM" in question.json()["messages"][0]["text"]
                    proposal = await send(client, case, "am")
                    assert "23-12-2026 ko subah" in proposal.json()["messages"][0]["text"]
                    assert "kabhi bhi aa sakta hai" in proposal.json()["messages"][0]["text"]
                    assert not calls and not gateway.writes

                    receipt = await send(client, case, "for sure..then boo the window the")
                    if not gemini_available:
                        assert not gateway.writes
                        assert "confirm karein" in receipt.json()["messages"][0]["text"]
                        receipt = await send(client, case, "yes sure")
                    assert "schedule ho gayi" in receipt.json()["messages"][0]["text"]
                    await send(client, case, "yes sure")
                    expected = ["for sure..then boo the window the"]
                    if not gemini_available:
                        expected.append("yes sure")
                    assert calls == expected
                    assert list(gateway.bookings.values()) == [
                        ("reattempt", {"awb": "hinglish-first", "date": "2026-12-23", "slot": "morning"}),
                    ]

            async with connect() as conn:
                count, = await (await conn.execute(
                    "SELECT count(*) FROM desk_events WHERE event = 'model_booking_requested'",
                )).fetchone()
                assert count == int(gemini_available)

    asyncio.run(run())


@pytest.mark.parametrize("model_result", ["confirm", "timeout", "unclear"])
def test_reported_ji_haa_confirms_through_gemini_or_its_local_outage_fallback(database, model_result):
    from dellivery.interpretation import GeminiBookingInterpreter

    async def run():
        async with database() as connect:
            class RefusalGateway(FixtureGateway):
                async def find_ndr(self, awb, api_key):
                    event = await super().find_ndr(awb, api_key)
                    context = json.loads(event.context)
                    context["reason_code"] = "CUSTOMER_REFUSED"
                    return replace(event, context=json.dumps(context).encode())

            gateway = RefusalGateway(connect)
            calls = []

            def model(request):
                calls.append(json.loads(request.content)["contents"][0]["parts"][0]["text"])
                if model_result == "timeout":
                    raise httpx.ReadTimeout("fixture provider timeout", request=request)
                part = {"functionCall": {"name": "confirm_delivery_window"}} if model_result == "confirm" else {
                    "text": "unclear",
                }
                return httpx.Response(200, json={"candidates": [{
                    "finishReason": "STOP", "content": {"parts": [part]},
                }]})

            async with httpx.AsyncClient(
                base_url="https://model.invalid", transport=httpx.MockTransport(model),
            ) as model_client:
                service = Conversations(
                    connect, Fernet(Fernet.generate_key()), b"fixture-secret", gateway, lambda: NOW,
                    interpreter=GeminiBookingInterpreter(model_client, "fixture-model"),
                )
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)), base_url="http://test",
                ) as client:
                    case = await open_case(client, awb="hi-first")
                    await send(client, case, "kal kardena..")
                    proposed = await send(client, case, "sham")
                    assert "22-12-2026 ko shaam" in proposed.json()["messages"][0]["text"]
                    assert not calls and not gateway.writes
                    result = await send(client, case, "ji haa")
                    assert calls == ["ji haa"]
                    if model_result == "unclear":
                        assert "confirm karein" in result.json()["messages"][0]["text"]
                        assert not gateway.writes
                    else:
                        assert "schedule ho gayi" in result.json()["messages"][0]["text"]
                        assert list(gateway.bookings.values()) == [
                            ("reattempt", {"awb": "hi-first", "date": "2026-12-22", "slot": "evening"}),
                        ]

    asyncio.run(run())
