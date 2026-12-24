"""Section 4 confirmed-booking change policy verification."""

import asyncio
from datetime import UTC, date, datetime

import httpx
import pytest
from psycopg.rows import dict_row

from dellivery.api import create_app
from dellivery.conversations import ConversationError
from dellivery.desk_api import DeskAccess
from test_desk import KEY, NOW, build


async def _booked(service, awb: str, text: str = "Tomorrow evening"):
    case, _ = await service.start(awb, KEY)
    await service.message(case, text)
    receipt = await service.message(case, "Yes")
    return case, receipt


def test_identical_retry_and_concurrent_submissions_create_one_request(database):
    async def run():
        async with database() as connect:
            gateway, service, desk = build(connect)
            case, receipt = await _booked(service, "awb-retry")
            assert receipt == "The delivery re-attempt is scheduled for 22-12-2026 in the evening."

            first_reply = await service.message(case, "Move to 23 December morning")
            assert "22 December evening" in first_reply and "23 December morning" in first_reply
            # A repeated chat turn after handoff creates no duplicate request or reply.
            assert await service.message(case, "Move to 23 December morning") is None

            async with connect() as conn, conn.cursor(row_factory=dict_row) as cur:
                await cur.execute("SELECT * FROM desk_requests")
                rows = await cur.fetchall()
                assert len(rows) == 1
                original = rows[0]
            assert original["original_date"] == date(2026, 12, 22)
            assert original["original_slot"] == "evening"
            assert original["requested_date"] == date(2026, 12, 23)
            assert original["requested_slot"] == "morning"
            assert original["request_revision"] == 1

            tenant = service.tenant_for_key(KEY)
            async with connect() as conn:
                incident, shipment = await (await conn.execute(
                    "SELECT incident_id, shipment_id FROM conversations WHERE id = %s", (case,)
                )).fetchone()

            async def submit(day, slot):
                async with connect() as conn, conn.transaction():
                    return await service.requests.create_or_revise(
                        conn, tenant=tenant, incident=incident, shipment=shipment,
                        original_date=original["original_date"], original_slot=original["original_slot"],
                        requested_date=day, requested_slot=slot,
                    )

            results = await asyncio.gather(
                submit(date(2026, 12, 23), "afternoon"),
                submit(date(2026, 12, 24), "morning"),
            )
            assert results[0].id == results[1].id == original["id"]
            assert results[0].request_revision != results[1].request_revision
            async with connect() as conn:
                remaining = await (await conn.execute(
                    "SELECT id, request_revision, requested_date, requested_slot FROM desk_requests"
                )).fetchall()
            assert len(remaining) == 1
            assert remaining[0][0] == original["id"]
            assert [kind for kind, _ in gateway.writes] == ["reattempt"]
            row = (await desk.cases())["cases"][0]
            assert row["status"] == "resolved_with_desk_request"
            assert row["original_slot"] == "evening" and row["original_date"] == date(2026, 12, 22)

    asyncio.run(run())


def test_stale_revision_reloads_latest_before_another_edit(database):
    async def run():
        async with database() as connect:
            _, service, desk = build(connect)
            case, _ = await _booked(service, "awb-revision")
            await service.message(case, "Move to 23 December morning")
            async with connect() as conn:
                incident, shipment = await (await conn.execute(
                    "SELECT incident_id, shipment_id FROM conversations WHERE id = %s", (case,)
                )).fetchone()
            tenant = service.tenant_for_key(KEY)

            async with connect() as conn, conn.transaction():
                current = await service.requests.get_open(conn, tenant, incident)
                assert current.request_revision == 1
                revised = await service.requests.revise(
                    conn, current, requested_date=date(2026, 12, 23), requested_slot="afternoon",
                    expected_revision=0,
                )
                assert revised.request_revision == 2
                assert revised.requested_slot == "afternoon"

            # A stale expected revision through the desk API also reloads before editing.
            with pytest.raises(ConversationError) as conflict:
                await desk.revise_request(
                    case, "Fatima", requested_date=date(2026, 12, 24), requested_slot="morning",
                    expected_revision=1,
                )
            assert conflict.value.status == 409
            assert (await desk.takeover(case, "Fatima"))["owner"] == "Fatima"
            stale = await desk.revise_request(
                case, "Fatima", requested_date=date(2026, 12, 24), requested_slot="morning",
                expected_revision=1,
            )
            assert stale["desk_request"].request_revision == 3
            assert stale["desk_request"].requested_date == date(2026, 12, 24)

    asyncio.run(run())


def test_desk_progress_under_ownership_and_stop_guards(database):
    async def run():
        async with database() as connect:
            gateway, service, desk = build(connect)
            case, receipt = await _booked(service, "awb-progress")
            assert "22-12-2026" in receipt
            reply = await service.message(case, "Talk to the delivery desk")
            assert reply is not None and "22 December evening" in reply and "delivery desk" in reply
            queue = {str(row["id"]): row for row in (await desk.cases())["cases"]}
            assert queue[str(case)]["status"] == "resolved_with_desk_request"
            assert queue[str(case)]["original_date"] == date(2026, 12, 22)
            assert queue[str(case)]["original_slot"] == "evening"

            # No write permissions without ownership; takeover has one winner.
            with pytest.raises(ConversationError) as unowned:
                await desk.reply(case, "Fatima", "Reviewing this change.")
            assert unowned.value.status == 409
            takeover = await asyncio.gather(
                desk.takeover(case, "Fatima"), desk.takeover(case, "Ritu"), return_exceptions=True,
            )
            winners = [item for item in takeover if isinstance(item, dict)]
            assert len(winners) == 1
            owner = winners[0]["owner"]
            await desk.reply(case, owner, "Checking dispatch options.")
            revised = await desk.revise_request(
                case, owner, requested_date=date(2026, 12, 22), requested_slot="evening",
                expected_revision=1,
            )
            assert revised["desk_request"].request_revision == 2
            with pytest.raises(ConversationError) as invalid:
                await desk.progress_request(
                    case, owner, status="approved", updated_date=date(2026, 12, 22),
                    updated_slot="evening",
                )
            assert invalid.value.status == 422
            closed = await desk.progress_request(
                case, owner, status="approved", outcome="moved",
                evidence="dispatch confirmation 77", updated_date=date(2026, 12, 22),
                updated_slot="evening", expected_revision=2,
            )
            assert closed["desk_request"].status == "approved"
            assert closed["desk_request"].updated_slot == "evening"
            assert (await desk.cases())["cases"][0]["status"] == "resolved"
            timeline = await desk.timeline(case)
            assert any(item["event"] == "desk_request_created" for item in timeline["events"])
            assert any(item["event"] == "desk_request_approved" for item in timeline["events"])
            assert [kind for kind, _ in gateway.writes] == ["reattempt"]

            # STOP suppresses an open request and blocks all desk progress.
            stopped, _ = await _booked(service, "awb-stopped")
            await service.message(stopped, "Move to 23 December morning")
            assert await service.message(stopped, "STOP") is None
            assert {str(row["id"]): row for row in (await desk.cases())["cases"]}[str(stopped)]["status"] == "suppressed"
            for operation in (
                desk.takeover(stopped, "Fatima"),
                desk.reply(stopped, "Fatima", "Still there?"),
                desk.revise_request(stopped, "Fatima", requested_date=date(2026, 12, 24), requested_slot="morning"),
                desk.progress_request(stopped, "Fatima", status="cancelled", outcome="opted out"),
            ):
                with pytest.raises(ConversationError) as blocked:
                    await operation
                assert blocked.value.status == 409
            assert [kind for kind, _ in gateway.writes].count("opt_out") == 1

    asyncio.run(run())


def test_api_request_review_requires_auth_csrf_and_owner(database):
    async def run():
        async with database() as connect:
            _, service, desk = build(connect)
            case, _ = await _booked(service, "awb-api")
            await service.message(case, "Move to 23 December morning")
            app = create_app(service, enable_eval=False, desk_config=(desk, DeskAccess("Fatima", "fixture-password")))
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="https://test"
            ) as client:
                url = f"/api/desk/cases/{case}/request/decision"
                body = {"status": "rejected", "outcome": "slot unavailable"}
                assert (await client.post(url, json=body)).status_code == 401
                login = await client.post("/api/desk/login", json={"operator": "Fatima", "password": "fixture-password"})
                assert login.status_code == 200
                headers = {"X-CSRF-Token": login.json()["csrf_token"]}
                assert (await client.post(url, json=body, headers={"X-CSRF-Token": "wrong"})).status_code == 403
                csrf_headers = headers
                assert (await client.post(f"/api/desk/cases/{case}/request", json={
                    "requested_date": "2026-12-24", "requested_slot": "morning", "expected_revision": 1,
                }, headers=csrf_headers)).status_code == 409
                assert (await client.post(f"/api/desk/cases/{case}/takeover", headers=csrf_headers)).status_code == 200
                revised = await client.post(f"/api/desk/cases/{case}/request", json={
                    "requested_date": "2026-12-24", "requested_slot": "morning", "expected_revision": 1,
                }, headers=csrf_headers)
                assert revised.status_code == 200
                assert revised.json()["desk_request"]["request_revision"] == 2
                rejected = await client.post(url, json=body, headers=csrf_headers)
                assert rejected.status_code == 200
                assert rejected.json()["desk_request"]["status"] == "rejected"
                assert (await client.get(f"/api/desk/cases/{case}")).status_code == 200
                assert (await client.post("/api/desk/logout", headers=csrf_headers)).status_code == 204
                assert (await client.get(f"/api/desk/cases/{case}")).status_code == 401

    asyncio.run(run())


def test_uncertain_original_write_blocks_competing_change(database):
    async def run():
        async with database() as connect:
            gateway, service, desk = build(connect)
            case, _ = await _booked(service, "awb-uncertain")
            async with connect() as conn:
                await conn.execute("UPDATE tms_actions SET status = 'reconcile' WHERE id = (SELECT action_id FROM conversations WHERE id = %s)", (case,))
            reply = await service.message(case, "Move to 23 December morning")
            assert reply is not None and "still being checked with Dellivery" in reply
            async with connect() as conn:
                assert (await (await conn.execute("SELECT count(*) FROM desk_requests")).fetchone())[0] == 0
                assert (await (await conn.execute("SELECT count(*) FROM tms_actions")).fetchone())[0] == 1
            assert (await desk.cases())["cases"][0]["status"] == "write_pending"
            assert [kind for kind, _ in gateway.writes] == ["reattempt"]

    asyncio.run(run())


def test_desk_requests_are_tenant_isolated(database):
    async def run():
        async with database() as connect:
            gateway, service, desk = build(connect)
            first, _ = await _booked(service, "awb-tenant-a")
            await service.message(first, "Move to 23 December morning")
            other, _ = await service.start("awb-tenant-b", "other-tenant-key")
            other_service = type(service)(connect, service.cipher, service.secret, gateway, lambda: NOW)
            await other_service.message(other, "Tomorrow evening")
            assert await other_service.message(other, "Yes") == (
                "The delivery re-attempt is scheduled for 22-12-2026 in the evening."
            )
            await other_service.message(other, "Move to 23 December morning")
            async with connect() as conn:
                counts = await (await conn.execute(
                    "SELECT tenant_id, count(*) FROM desk_requests GROUP BY tenant_id"
                )).fetchall()
            assert len(counts) == 2 and all(count == 1 for _, count in counts)
            assert service.tenant_for_key(KEY) in {tenant for tenant, _ in counts}
            assert service.tenant_for_key("other-tenant-key") in {tenant for tenant, _ in counts}
            assert [row["id"] for row in (await desk.cases())["cases"]] == [str(first)]

    asyncio.run(run())
