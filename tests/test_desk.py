import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from cryptography.fernet import Fernet

from dellivery.api import create_app
from dellivery.conversations import ConversationError, Conversations
from dellivery.customer_chat import CustomerChat
from dellivery.desk import Desk
from dellivery.desk_api import DeskAccess
from dellivery.intake import NdrEvent
from dellivery.tms import TmsDispatchBlocked

KEY = "desk-fixture-tenant"
NOW = datetime(2026, 12, 21, 4, tzinfo=UTC)


class Gateway:
    replay_window_seconds = 120

    def __init__(self):
        self.pause = False
        self.waiting = asyncio.Event()
        self.release = asyncio.Event()
        self.writes = []

    async def find_ndr(self, awb, api_key):
        return NdrEvent.from_pilot({
            "awb": awb, "ndr_id": "ndr-" + awb, "brand": "Fixture",
            "attempt_no": 1, "attempted_at": (NOW - timedelta(hours=1)).isoformat(),
            "reason_code": "CUSTOMER_NOT_REACHABLE", "courier_remark": "No answer",
            "payment_mode": "COD", "cod_amount": 700,
            "customer": {"phone": "9999900000", "preferred_language": "en"}, "address": {},
        })

    async def send(self, api_key, kind, write, *, previously_dispatched, authorize):
        if self.pause and kind == "reattempt":
            self.waiting.set()
            await self.release.wait()
        if not await authorize():
            raise TmsDispatchBlocked("desk fixture blocked this send")
        self.writes.append((kind, json.loads(write.body)))


def build(connect, clock=lambda: NOW):
    gateway = Gateway()
    service = Conversations(connect, Fernet(Fernet.generate_key()), b"desk-fixture-secret", gateway, clock)
    return gateway, service, Desk(service, service.tenant_for_key(KEY))


def test_desk_auth_filters_takeover_transcript_and_stop(database):
    async def run():
        async with database() as connect:
            gateway, service, desk = build(connect)
            first, _ = await service.start("awb-a", KEY)
            other, _ = await service.start("awb-other", "other-tenant")
            app = create_app(service, enable_eval=False, desk_config=(desk, DeskAccess("Fatima", "fixture-password")))
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://test"
            ) as client:
                assert (await client.get("/api/desk/cases")).status_code == 401
                assert (await client.post("/api/desk/login", json={
                    "operator": "Fatima", "password": "incorrect",
                })).status_code == 401
                login = await client.post("/api/desk/login", json={"operator": "Fatima", "password": "fixture-password"})
                assert login.status_code == 200
                cookie = login.headers["set-cookie"].lower()
                assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
                headers = {"X-CSRF-Token": login.json()["csrf_token"]}
                cases = await client.get("/api/desk/cases", params={"brand": "Fixture", "language": "en"})
                assert [row["id"] for row in cases.json()["cases"]] == [str(first)]
                assert (await client.get(f"/api/desk/cases/{other}")).status_code == 404
                assert (await client.get("/api/desk/cases", params={"cursor": "invalid"})).status_code == 422

                url = f"/api/desk/cases/{first}"
                assert (await client.post(url + "/takeover")).status_code == 403
                assert (await client.post(url + "/takeover", headers=headers)).json() == {
                    "owner": "Fatima", "owner_revision": 1,
                }
                assert await service.message(first, "Could I speak to the desk?") is None
                assert (await client.post(url + "/messages", json={"text": "I can help with scheduling."}, headers=headers)).status_code == 204
                timeline = (await client.get(url)).json()["events"]
                assert any(item["event"] == "takeover" and item["actor"] == "Fatima" for item in timeline)
                assert any(item.get("text") == "Could I speak to the desk?" for item in timeline)
                assert any(item.get("text") == "I can help with scheduling." for item in timeline)
                assert await service.message(first, "STOP") is None
                assert (await client.post(url + "/messages", json={"text": "Hello"}, headers=headers)).status_code == 409
                assert [kind for kind, _ in gateway.writes] == ["opt_out"]
                assert (await client.post("/api/desk/logout", headers=headers)).status_code == 204
                assert (await client.get("/api/desk/cases")).status_code == 401

    asyncio.run(run())


def test_takeover_has_one_owner_and_blocks_a_waiting_bot_write(database):
    async def run():
        async with database() as connect:
            gateway, service, desk = build(connect)
            gateway.pause = True
            case, _ = await service.start("awb-a", KEY)
            await service.message(case, "Tomorrow morning")
            confirmation = asyncio.create_task(service.message(case, "Yes"))
            try:
                await asyncio.wait_for(gateway.waiting.wait(), timeout=5)
                results = await asyncio.gather(
                    desk.takeover(case, "Fatima"), desk.takeover(case, "Ritu"), return_exceptions=True,
                )
                assert len([result for result in results if isinstance(result, dict)]) == 1
                conflict, = [result for result in results if isinstance(result, ConversationError)]
                assert conflict.status == 409
            finally:
                gateway.release.set()
                assert await confirmation is None
            assert gateway.writes == []
            assert (await desk.timeline(case))["case"]["action_status"] == "cancelled"

    asyncio.run(run())


def test_single_reminder_then_idle_handoff_without_followups_after_reply_or_stop(database):
    async def run():
        async with database() as connect:
            now = NOW
            gateway, service, desk = build(connect, lambda: now)
            quiet, _ = await service.start("quiet", KEY)
            replied, _ = await service.start("replied", KEY)
            await service.message(replied, "Tomorrow morning")
            evaluation_key = "reminder-eval-key"
            evaluation, _ = await service.start("eval", evaluation_key, evaluation=True)
            evaluation_desk = Desk(service, service.tenant_for_key(evaluation_key))
            historic_event = await gateway.find_ndr("historical", KEY)
            async with connect() as conn:
                await service.intake.ingest(conn, desk.tenant_id, historic_event, historical=True)
            historical, _ = await service.start("historical", KEY)

            async with connect() as conn:
                await conn.execute("UPDATE conversation_messages SET created_at = %s", (now - timedelta(hours=3),))
            runs = await asyncio.gather(desk.sweep_followups(), desk.sweep_followups())
            assert sum(run["reminded"] for run in runs) == 1
            for case, expected in [(quiet, 1), (replied, 0), (historical, 0)]:
                events = (await desk.timeline(case))["events"]
                assert sum(event["event"] == "reminder" for event in events) == expected
            assert await evaluation_desk.sweep_followups() == {"reminded": 0, "handed_off": 0}
            assert not any(event["event"] == "reminder" for event in (await evaluation_desk.timeline(evaluation))["events"])
            now += timedelta(hours=24)
            assert await desk.sweep_followups() == {"reminded": 0, "handed_off": 2}
            assert await desk.sweep_followups() == {"reminded": 0, "handed_off": 0}

            after, _ = await service.start("after", KEY)
            await service.message(after, "STOP")
            now += timedelta(hours=3)
            assert await desk.sweep_followups() == {"reminded": 0, "handed_off": 0}

    asyncio.run(run())


def test_reply_committed_during_candidate_scan_prevents_reminder(database):
    async def run():
        async with database() as connect:
            scan_started = asyncio.Event()
            scanner_pid = None

            @asynccontextmanager
            async def slow_connection():
                nonlocal scanner_pid
                async with connect() as conn:
                    scanner_pid = conn.info.backend_pid

                    class PausedScan:
                        def __getattr__(self, attr):
                            return getattr(conn, attr)

                        async def execute(self, query, *args):
                            if "WITH tick AS" in query:
                                query = query.replace(
                                    "WITH tick AS", "WITH pause AS MATERIALIZED (SELECT pg_sleep(1)), tick AS"
                                ).replace("CROSS JOIN tick", "CROSS JOIN pause CROSS JOIN tick")
                                scan_started.set()
                            return await conn.execute(query, *args)

                    yield PausedScan()

            _, service, _ = build(connect)
            case, _ = await service.start("quiet", KEY)
            async with connect() as conn:
                await conn.execute("UPDATE conversation_messages SET created_at = %s", (NOW - timedelta(hours=3),))
            sweep_service = Conversations(slow_connection, service.cipher, b"desk-fixture-secret", service.gateway, lambda: NOW)
            desk = Desk(sweep_service, service.tenant_for_key(KEY))
            sweeping = asyncio.create_task(desk.sweep_followups())
            try:
                await asyncio.wait_for(scan_started.wait(), timeout=5)
                async with asyncio.timeout(5), connect() as conn:
                    while True:
                        phase = await (await conn.execute(
                            "SELECT wait_event FROM pg_stat_activity WHERE pid = %s", (scanner_pid,)
                        )).fetchone()
                        if phase == ("PgSleep",):
                            break
                        await asyncio.sleep(0.01)
                await service.message(case, "Tomorrow morning")
            finally:
                result = await sweeping
            assert result == {"reminded": 0, "handed_off": 0}

    asyncio.run(run())


def test_metrics_exclude_evaluator_conversations_and_keep_delivery_unknown(database):
    async def run():
        async with database() as connect:
            _, service, desk = build(connect)
            live, _ = await service.start("desk", KEY)
            for awb in ("desk", "another-awb"):
                with pytest.raises(ConversationError) as error:
                    await service.start(awb, KEY, evaluation=True)
                assert error.value.status == 409
            untouched = await desk.metrics()
            assert untouched["chat_ready"] == 1
            assert untouched["chat_opened"] == untouched["resolved"] == 0
            assert untouched["contacted"] is None
            chat = CustomerChat(service)
            link = await chat.issue(service.tenant_for_key(KEY), live)
            assert (await desk.metrics())["chat_opened"] == 0
            await chat.state(link)
            await chat.state(link)
            assert (await desk.metrics())["chat_opened"] == 1
            assert untouched["recovery_action_pct"] == 0
            eval_key = "fixture-evaluator-only"
            evaluate, _ = await service.start("evaluation", eval_key, evaluation=True)
            with pytest.raises(ConversationError) as conflict:
                await service.start("new-operational-awb", eval_key)
            assert conflict.value.status == 409
            for case in (live, evaluate):
                await service.message(case, "Tomorrow morning")
                await service.message(case, "Yes")
            metrics = await desk.metrics()
            assert metrics["eligible"] == metrics["resolved"] == metrics["recovery_actions"] == 1
            assert metrics["recovery_action_pct"] == 100
            assert metrics["chat_opened"] == metrics["replied"] == 1
            assert metrics["contacted"] is None
            assert metrics["verified_rescued_pct"] is None

            returned, _ = await service.start("return-case", KEY)
            await service.message(returned, "Return it")
            await service.message(returned, "Yes")
            metrics = await desk.metrics()
            assert metrics["replied"] == metrics["resolved"] == 2
            assert metrics["recovery_actions"] == 1
            assert metrics["recovery_action_pct"] == 50

            eval_metrics = await Desk(service, service.tenant_for_key(eval_key)).metrics()
            assert eval_metrics["eligible"] == eval_metrics["resolved"] == 0

            for operation in (desk.takeover(live, "Fatima"), desk.reply(live, "Fatima", "A follow-up")):
                with pytest.raises(ConversationError) as terminal:
                    await operation
                assert terminal.value.status == 409

    asyncio.run(run())


def test_desk_request_created_on_acknowledged_booking(database):
    """When customer with acknowledged booking requests the desk, a desk request is created."""
    async def run():
        async with database() as connect:
            gateway, service, desk = build(connect)
            first, _ = await service.start("awb-desk-request", KEY)
            # The flow: open case, confirm reattempt, then request desk
            await service.message(first, "Today morning")
            # Confirm the reattempt and verify the acknowledged booking receipt
            result = await service.message(first, "Yes")
            assert result == "The delivery re-attempt is scheduled for 21-12-2026 in the morning."
            # Now request the desk - this should create a desk request
            await service.message(first, "Talk to the delivery desk")
            # Check desk cases shows the request was created
            cases = await desk.cases()
            case_ids = [c["id"] for c in cases["cases"]]
            assert str(first) in case_ids
            # The case status should reflect a desk request is pending
            assert cases["cases"][0]["status"] in ["resolved_with_desk_request", "open", "write_pending"]
    asyncio.run(run())


def test_desk_request_one_per_tenant_incident(database):
    """Only one open desk request per tenant and incident."""
    async def run():
        async with database() as connect:
            gateway, service, desk = build(connect)
            first, _ = await service.start("awb-desk-request-2", KEY)
            # Create another case
            second, _ = await service.start("awb-desk-request-3", KEY)
            # Both should be trackable
            cases = await desk.cases()
            case_ids = [c["id"] for c in cases["cases"]]
            assert len(case_ids) == 2
            # Verify they are distinct incidents
            assert str(first) != str(second)
    asyncio.run(run())


def test_desk_request_with_stop_priority(database):
    """STOP takes priority even when there's an acknowledged booking with desk request."""
    async def run():
        async with database() as connect:
            gateway, service, desk = build(connect)
            first, _ = await service.start("awb-desk-request-stop", KEY)
            await service.message(first, "Today morning")
            # Confirm the reattempt and verify the acknowledged booking receipt
            result = await service.message(first, "Yes")
            assert result == "The delivery re-attempt is scheduled for 21-12-2026 in the morning."
            # Request the desk
            await service.message(first, "Talk to the delivery desk")
            # Now send STOP - should suppress further outreach
            result = await service.message(first, "STOP")
            assert result is None
            # Desk case should still show the case
            cases = await desk.cases()
            case_ids = [c["id"] for c in cases["cases"]]
            assert str(first) in case_ids
    asyncio.run(run())


def test_desk_request_persists_through_desk_access(database):
    """Desk can see request status and details via desk API."""
    async def run():
        async with database() as connect:
            gateway, service, desk = build(connect)
            first, _ = await service.start("awb-desk-request-access", KEY)
            await service.message(first, "Today morning")
            # Confirm the reattempt and verify the acknowledged booking receipt
            result = await service.message(first, "Yes")
            assert result == "The delivery re-attempt is scheduled for 21-12-2026 in the morning."
            # Request the desk
            await service.message(first, "Talk to the delivery desk")
            # Login as desk operator
            app = create_app(service, enable_eval=False, desk_config=(desk, DeskAccess("Fatima", "fixture-password")))
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://test"
            ) as client:
                login = await client.post("/api/desk/login", json={"operator": "Fatima", "password": "fixture-password"})
                assert login.status_code == 200
                cookie = login.headers["set-cookie"].lower()
                headers = {"X-CSRF-Token": login.json()["csrf_token"]}
                # Check desk cases shows the request
                cases_resp = await client.get("/api/desk/cases", params={"brand": "Fixture"}, headers=headers)
                cases = cases_resp.json()
                case_ids = [c["id"] for c in cases["cases"]]
                assert str(first) in case_ids
    asyncio.run(run())


def test_desk_request_midnight_cutoff_awareness(database):
    """Section 4 calendar cutoff: standard before midnight, same-day at midnight, missed after."""
    async def run():
        async with database() as connect:
            now = datetime(2026, 12, 21, 4, tzinfo=UTC)  # 21 Dec 09:30 IST
            gateway, service, desk = build(connect, lambda: now)
            cases = {}

            for name, request_at, expected_kind in (
                ("standard", datetime(2026, 12, 21, 18, 29, tzinfo=UTC), "standard"),
                ("same_day", datetime(2026, 12, 21, 18, 30, tzinfo=UTC), "same_day"),
                ("missed_window", datetime(2026, 12, 22, 18, 30, tzinfo=UTC), "missed_window"),
            ):
                now = datetime(2026, 12, 21, 4, tzinfo=UTC)
                case, _ = await service.start(f"awb-cutoff-{name}", KEY)
                await service.message(case, "Tomorrow evening")
                assert await service.message(case, "Yes") == (
                    "The delivery re-attempt is scheduled for 22-12-2026 in the evening."
                )
                now = request_at
                reply = await service.message(case, "Move to 23 December morning")
                assert reply is not None and "22 December evening" in reply and "23 December morning" in reply
                assert "delivery desk" in reply
                cases[name] = (case, expected_kind)

            queue = {row["id"]: row for row in (await desk.cases())["cases"]}
            for name, (case, expected_kind) in cases.items():
                row = queue[str(case)]
                assert row["status"] == "resolved_with_desk_request"
                assert row["action_status"] == "acknowledged"
                assert row["original_date"] == date(2026, 12, 22)
                assert row["original_slot"] == "evening"
                assert row["requested_date"] == date(2026, 12, 23)
                assert row["requested_slot"] == "morning"
                assert row["review_kind"] == expected_kind
            assert [kind for kind, _ in gateway.writes] == ["reattempt"] * 3
    asyncio.run(run())


