import asyncio
from urllib.parse import urlencode
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet

from dellivery.actions import ActionStore, ConfirmedAction, dispatch_one
from dellivery.intake import NdrEvent, NdrIntake
from dellivery.quota import PostgresQuota
from dellivery.tms import Page, TmsTransport


def test_backend_ingests_a_feed_and_durably_acknowledges_a_confirmed_action(database, monkeypatch):
    monkeypatch.setattr("dellivery.tms.random.uniform", lambda low, high: 0)

    async def run():
        async with database() as connect:
            tenant = uuid4()
            cipher = Fernet(Fernet.generate_key())
            intake = NdrIntake(connect, cipher, b"fixture-identity-secret")
            store = ActionStore(connect, cipher)
            ndr = {
                "awb": "fixture-awb",
                "ndr_id": "fixture-ndr",
                "attempt_no": 1,
                "attempted_at": "2026-12-21T05:00:00Z",
                "brand": "Fixture",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "courier_remark": "No answer",
                "payment_mode": "COD",
                "cod_amount": 700,
                "customer": {"preferred_language": "hi"},
                "address": {},
            }
            bookings = {}
            write_attempts = []

            def remote(request):
                if request.method == "GET" and request.url.path == "/fixture/ndrs":
                    cursor = request.url.params.get("cursor")
                    assert cursor in {None, "page-2"}
                    # The feed overlaps the last NDR onto the next page.
                    return httpx.Response(
                        200, json={"events": [ndr], "next_cursor": "page-2" if cursor is None else None}
                    )

                assert (request.method, request.url.path) == ("POST", "/fixture/reattempt")
                key = request.headers["Idempotency-Key"]
                write_attempts.append((key, request.content))
                if key not in bookings:
                    bookings[key] = request.content
                    raise httpx.ReadError("fixture dropped the response after commit", request=request)
                return httpx.Response(200, json={"accepted": True})

            async with httpx.AsyncClient(
                base_url="https://tms.invalid", transport=httpx.MockTransport(remote)
            ) as client:
                transport = TmsTransport(
                    client, api_key="fixture-key", quota_secret=b"fixture-quota-secret",
                    acquire=PostgresQuota(connect).acquire,
                )

                async def fetch(cursor):
                    query = "?" + urlencode({"cursor": cursor}) if cursor is not None else ""
                    data = (await transport.read("/fixture/ndrs" + query, background=True)).json()
                    return Page(tuple(map(NdrEvent.from_pilot, data["events"])), data["next_cursor"])

                assert await intake.scan(tenant, fetch, historical=False, resumable_cursors=True) == 1
                payload = b'{"date":"2026-12-22","slot":"afternoon"}'
                async with connect() as conn, conn.transaction():
                    ship, incident = await (await conn.execute(
                        "SELECT id, active_incident_id FROM ndr_shipments WHERE tenant_id = %s",
                        (tenant,),
                    )).fetchone()
                    action_id = await store.enqueue(
                        conn, ConfirmedAction(tenant, ship, incident, 1, 1, "reattempt", payload, 120)
                    )

                async def send(claim, write):
                    response = await transport.write(
                        "POST", "/fixture/reattempt", write,
                        previously_dispatched=claim.previously_dispatched,
                    )
                    assert response.json() == {"accepted": True}

                assert await dispatch_one(store, send)
                assert not await dispatch_one(store, send)

            assert bookings == {str(action_id): payload}
            assert write_attempts == [(str(action_id), payload)] * 2
            async with connect() as conn:
                states = await (await conn.execute(
                    "SELECT event FROM tms_action_events WHERE action_id = %s ORDER BY id", (action_id,),
                )).fetchall()
                assert states == [("queued",), ("dispatching",), ("acknowledged",)]
                quota = await (await conn.execute(
                    "SELECT background, count(*) FROM tms_quota_requests GROUP BY background"
                )).fetchall()
                assert dict(quota) == {True: 2, False: 2}

    asyncio.run(run())
