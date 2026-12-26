import asyncio
from dataclasses import replace
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet

from dellivery.actions import ActionConflict, ActionStore, ConfirmedAction, dispatch_one
from dellivery.tms import TmsTransport, TmsUnavailable

def action(*, replay_window_seconds=None):
    return ConfirmedAction(
        tenant_id=uuid4(), shipment_id=uuid4(), incident_id=uuid4(),
        proposal_revision=1, owner_revision=1, kind="reattempt",
        body=b'{"slot":"afternoon"}', replay_window_seconds=replay_window_seconds,
    )


async def seed(conn, proposal):
    await conn.execute(
        "INSERT INTO ndr_shipments (id, tenant_id, awb_digest) VALUES (%s, %s, %s) "
        "ON CONFLICT (id) DO NOTHING",
        (proposal.shipment_id, proposal.tenant_id, proposal.shipment_id.bytes),
    )
    await conn.execute(
        """
        INSERT INTO ndr_incidents (id, tenant_id, shipment_id, ndr_digest, attempt_no,
                                   attempted_at, historical, sealed_context)
        VALUES (%s, %s, %s, %s, 1, clock_timestamp(), false, %s)
        ON CONFLICT (id) DO NOTHING
        """,
        (proposal.incident_id, proposal.tenant_id, proposal.shipment_id,
         proposal.incident_id.bytes, b"fixture"),
    )
    await conn.execute(
        "UPDATE ndr_shipments SET active_incident_id = %s WHERE id = %s",
        (proposal.incident_id, proposal.shipment_id),
    )


async def enqueue(connect, store, proposal):
    async with connect() as conn, conn.transaction():
        await seed(conn, proposal)
        return await store.enqueue(conn, proposal)


async def events(conn, action_id):
    rows = await (await conn.execute(
        "SELECT event FROM tms_action_events WHERE action_id = %s ORDER BY id", (action_id,)
    )).fetchall()
    return [event for (event,) in rows]


def test_concurrent_confirmations_share_one_encrypted_action(database):
    async def run():
        async with database() as connect:
            store = ActionStore(connect, Fernet(Fernet.generate_key()))
            proposal = action()
            async with connect() as conn, conn.transaction():
                await seed(conn, proposal)

            async def confirm():
                async with connect() as conn, conn.transaction():
                    return await store.enqueue(conn, proposal)

            first, second = await asyncio.gather(confirm(), confirm())
            assert first == second
            with pytest.raises(ActionConflict, match="different action details"):
                await enqueue(connect, store, replace(proposal, body=b'{"slot":"morning"}'))
            competing = replace(proposal, incident_id=uuid4())
            with pytest.raises(ActionConflict, match="active TMS action"):
                await enqueue(connect, store, competing)
            await enqueue(connect, store, replace(proposal, tenant_id=uuid4(), shipment_id=uuid4(), incident_id=uuid4()))

            async with connect() as conn:
                stored, = await (await conn.execute(
                    "SELECT encrypted_body FROM tms_actions WHERE id = %s", (first,)
                )).fetchone()
                assert proposal.body not in stored
                assert await events(conn, first) == ["queued"]

    asyncio.run(run())


def test_action_and_timeline_roll_back_with_confirmation(database):
    async def run():
        async with database() as connect:
            store = ActionStore(connect, Fernet(Fernet.generate_key()))
            async with connect() as conn:
                with pytest.raises(ValueError, match="confirmation transaction"):
                    await store.enqueue(conn, action())
            with pytest.raises(RuntimeError, match="confirmation failed"):
                async with connect() as conn, conn.transaction():
                    proposal = action()
                    await seed(conn, proposal)
                    await store.enqueue(conn, proposal)
                    raise RuntimeError("confirmation failed")

            assert await store.claim() is None
            async with connect() as conn:
                assert await (await conn.execute("SELECT count(*) FROM tms_action_events")).fetchone() == (0,)

    asyncio.run(run())


@pytest.mark.parametrize("window, elapsed", [(None, 0), (120, 121), (120, 0)])
def test_worker_restart_preserves_key_and_respects_replay_window(database, window, elapsed):
    async def run():
        async with database() as connect:
            encryption_key = Fernet.generate_key()
            store = ActionStore(connect, Fernet(encryption_key))
            proposal = action(replay_window_seconds=window)
            action_id = await enqueue(connect, store, proposal)
            bookings = {}
            requests = []

            def handle(request):
                key = request.headers["Idempotency-Key"]
                requests.append(key)
                bookings.setdefault(key, request.content)
                return httpx.Response(200)

            async def reserve(key_digest, *, background):
                pass

            async with httpx.AsyncClient(
                base_url="https://tms.invalid", transport=httpx.MockTransport(handle)
            ) as client:
                transport = TmsTransport(
                    client, api_key="fixture-key", quota_secret=b"fixture-secret", acquire=reserve
                )

                async def send(claim, write):
                    await transport.write(
                        "POST", "/fixture/reattempt", write,
                        previously_dispatched=claim.previously_dispatched,
                    )

                first, second = await asyncio.gather(store.claim(), store.claim())
                assert (first is None) != (second is None)
                original = first or second
                await send(original, store.open_write(original))
                # Remote commit succeeded. The first worker dies before calling finish.
                restarted = ActionStore(connect, Fernet(encryption_key))
                assert not await dispatch_one(restarted, send)
                async with connect() as conn:
                    await conn.execute(
                        """
                        UPDATE tms_actions
                        SET lease_until = clock_timestamp() - INTERVAL '1 second',
                            first_dispatched_at = first_dispatched_at - %s * INTERVAL '1 second'
                        """,
                        (elapsed,),
                    )

                safe_replay = window is not None and elapsed < window

                async def recover(claim, write):
                    assert safe_replay
                    assert claim.previously_dispatched
                    assert write.replay_until == original.replay_until
                    assert not await store.finish(original, "acknowledged")
                    await send(claim, write)

                assert await dispatch_one(restarted, recover)
                assert not await dispatch_one(restarted, send)
                assert bookings == {str(action_id): proposal.body}
                assert requests == [str(action_id)] * (2 if safe_replay else 1)
                async with connect() as conn:
                    assert await events(conn, action_id) == [
                        "queued", "dispatching", "dispatching",
                        "acknowledged" if safe_replay else "reconcile",
                    ]
                if not safe_replay:
                    with pytest.raises(ActionConflict):
                        await enqueue(connect, store, replace(proposal, proposal_revision=2))

    asyncio.run(run())


def test_unsent_action_can_retry_without_consuming_replay_window(database):
    async def run():
        async with database() as connect:
            store = ActionStore(connect, Fernet(Fernet.generate_key()))
            action_id = await enqueue(connect, store, action())

            async def no_quota(claim, write):
                assert not claim.previously_dispatched
                raise TmsUnavailable("deadline while acquiring quota")

            assert await dispatch_one(store, no_quota)
            assert await store.claim() is None
            async with connect() as conn:
                await conn.execute(
                    "UPDATE tms_actions SET available_at = clock_timestamp() - INTERVAL '1 second'"
                )

            async def success(claim, write):
                assert not claim.previously_dispatched
                assert write.key == str(action_id)

            assert await dispatch_one(store, success)
            async with connect() as conn:
                assert await events(conn, action_id) == [
                    "queued", "dispatching", "queued", "dispatching", "acknowledged",
                ]

    asyncio.run(run())
