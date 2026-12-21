import asyncio
import json
from dataclasses import replace

import pytest
from cryptography.fernet import Fernet

from dellivery.brands import parse_brand_policies
from dellivery.conversations import Conversations
from dellivery.desk import Desk
from test_desk import Gateway, KEY, NOW


def test_invalid_brand_policy_cannot_disable_tenant_opt_out():
    with pytest.raises(ValueError, match="unsupported"):
        parse_brand_policies('{"Fixture":{"actions":["opt_out"]}}')


def test_brand_tone_and_disabled_action_still_allow_stop(database):
    async def run():
        async with database() as connect:
            gateway = Gateway()
            service = Conversations(
                connect, Fernet(Fernet.generate_key()), b"brand-test", gateway, lambda: NOW,
                brands=parse_brand_policies(
                    '{"Fixture":{"tone":"concise","actions":["reattempt","address_update"],"languages":["en"]}}'
                ),
            )
            case, opener = await service.start("fixture-awb", KEY)
            assert opener == "Delivery missed. What day and slot work?"
            assert "delivery desk" in await service.message(case, "Can I pay online?")
            assert gateway.writes == []
            assert await service.message(case, "STOP") is None
            assert [kind for kind, _ in gateway.writes] == ["opt_out"]

    asyncio.run(run())


def test_brand_languages_prevent_a_new_automated_message(database):
    async def run():
        async with database() as connect:
            gateway = Gateway()
            service = Conversations(
                connect, Fernet(Fernet.generate_key()), b"brand-test", gateway, lambda: NOW,
                brands=parse_brand_policies('{"Fixture":{"languages":["en"]}}'),
            )
            case, _ = await service.start("fixture-awb", KEY)
            assert await service.message(case, "நாளை காலை வாருங்கள்") is None
            async with connect() as conn:
                row = await (await conn.execute(
                    "SELECT language, handoff FROM conversations WHERE id = %s", (case,)
                )).fetchone()
                assert row == ("en", True)
            assert gateway.writes == []

    asyncio.run(run())


def test_current_brand_actions_are_checked_again_before_transmission(database):
    async def run():
        async with database() as connect:
            gateway = Gateway()
            gateway.pause = True
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"brand-test", gateway, lambda: NOW)
            case, _ = await service.start("fixture-awb", KEY)
            await service.message(case, "Tomorrow morning")
            confirmation = asyncio.create_task(service.message(case, "Yes"))
            try:
                await asyncio.wait_for(gateway.waiting.wait(), timeout=5)
                service.brands = parse_brand_policies('{"Fixture":{"actions":["rto"]}}')
            finally:
                gateway.release.set()
                reply = await confirmation
            assert "delivery desk" in reply
            assert gateway.writes == []

    asyncio.run(run())


@pytest.mark.parametrize("settings", ['{"actions":["rto"]}', '{"languages":["ta"]}'])
def test_pin_lookup_does_not_publish_a_proposal_disallowed_while_waiting(database, settings):
    class SlowPin(Gateway):
        async def pin_serviceable(self, key, pincode):
            self.waiting.set()
            await self.release.wait()
            return True

    async def run():
        async with database() as connect:
            gateway = SlowPin()
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"brand-test", gateway, lambda: NOW)
            case, _ = await service.start("fixture-awb", KEY)
            entering_address = asyncio.create_task(service.message(
                case, "New address: Flat 8, Example Lane, near Library, pincode 400021",
            ))
            try:
                await asyncio.wait_for(gateway.waiting.wait(), timeout=5)
                service.brands = parse_brand_policies('{"Fixture":' + settings + '}')
            finally:
                gateway.release.set()
                reply = await entering_address
            if "languages" in settings:
                assert reply is None
            else:
                assert "delivery desk" in reply
            assert await service.message(case, "Yes") is None
            assert gateway.writes == []

    asyncio.run(run())


def test_booking_ack_does_not_emit_receipt_in_a_newly_disallowed_language(database):
    class SlowAcknowledgement(Gateway):
        async def send(self, key, kind, write, *, previously_dispatched, authorize):
            assert await authorize()
            self.writes.append(kind)
            self.waiting.set()
            await self.release.wait()

    async def run():
        async with database() as connect:
            gateway = SlowAcknowledgement()
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"brand-test", gateway, lambda: NOW)
            case, _ = await service.start("fixture-awb", KEY)
            await service.message(case, "Tomorrow morning")
            confirmation = asyncio.create_task(service.message(case, "Yes"))
            try:
                await asyncio.wait_for(gateway.waiting.wait(), timeout=5)
                service.brands = parse_brand_policies('{"Fixture":{"languages":["ta"]}}')
            finally:
                gateway.release.set()
                assert await confirmation is None
            timeline = await Desk(service, service.tenant_for_key(KEY)).timeline(case)
            assert timeline["case"]["action_status"] == "acknowledged"
            events = [event["event"] for event in timeline["events"]]
            assert "brand_language_handoff" in events and "receipt" not in events
            assert gateway.writes == ["reattempt"]

    asyncio.run(run())


def test_repeated_confirmation_uses_current_allowed_language_and_preserves_original_receipt(database):
    async def run():
        async with database() as connect:
            gateway = Gateway()
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"brand-test", gateway, lambda: NOW)
            case, _ = await service.start("fixture-awb", KEY)
            await service.message(case, "நாளை காலை வாருங்கள்")
            tamil = await service.message(case, "ஆம், சரி")
            assert "திட்டமிடப்பட்டுள்ளது" in tamil
            service.brands = parse_brand_policies('{"Fixture":{"languages":["en"]}}')
            assert await service.message(case, "Yes please") == (
                "The delivery re-attempt is scheduled for 22-12-2026 in the morning."
            )
            events = (await Desk(service, service.tenant_for_key(KEY)).timeline(case))["events"]
            assert [event["text"] for event in events if event["event"] == "receipt"] == [tamil]
            assert len(gateway.writes) == 1

    asyncio.run(run())


def test_duplicate_start_uses_current_allowed_language_and_preserves_original_opener(database):
    class TamilGateway(Gateway):
        async def find_ndr(self, awb, key):
            event = await super().find_ndr(awb, key)
            context = json.loads(event.context)
            context["customer"]["preferred_language"] = "ta"
            return replace(event, context=json.dumps(context).encode())

    async def run():
        async with database() as connect:
            gateway = TamilGateway()
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"brand-test", gateway, lambda: NOW)
            case, tamil = await service.start("fixture-awb", KEY)
            assert "பார்சலை" in tamil
            await service.message(case, "Tomorrow morning please")
            service.brands = parse_brand_policies('{"Fixture":{"languages":["en"]}}')
            repeated, english = await service.start("fixture-awb", KEY)
            assert repeated == case and english.startswith("We couldn't deliver")
            events = (await Desk(service, service.tenant_for_key(KEY)).timeline(case))["events"]
            assert [event["text"] for event in events if event["event"] == "opener"] == [tamil]

    asyncio.run(run())


def test_language_switch_does_not_restate_a_newly_disallowed_proposal(database):
    async def run():
        async with database() as connect:
            gateway = Gateway()
            service = Conversations(connect, Fernet(Fernet.generate_key()), b"brand-test", gateway, lambda: NOW)
            case, _ = await service.start("fixture-awb", KEY)
            assert "confirm" in await service.message(case, "Tomorrow morning")
            service.brands = parse_brand_policies('{"Fixture":{"actions":["rto"]}}')
            reply = await service.message(case, "Please reply in English.")
            assert "delivery desk" in reply and "confirm" not in reply
            assert await service.message(case, "Yes") is None
            assert gateway.writes == []

    asyncio.run(run())
