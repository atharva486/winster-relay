import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet

from dellivery.actions import ActionStore, ConfirmedAction
from dellivery.intake import IntakeError, NdrEvent, NdrIntake
from dellivery.tms import Page, TmsUnavailable


def event(external_id, *, awb="fixture-awb", attempt=1):
    return NdrEvent(
        awb, external_id, attempt, datetime(2026, 12, 21, tzinfo=UTC) + timedelta(hours=attempt),
        b'{"customer":{"phone":"fixture-private-value"}}',
    )


def test_scan_resumes_a_committed_page_and_rescans_without_duplicates(database):
    async def run():
        async with database() as connect:
            intake = NdrIntake(connect, Fernet(Fernet.generate_key()), b"fixture-secret")
            tenant = uuid4()
            first, second = event("first"), event("second", awb="second-awb")
            visited = []

            async def interrupted(cursor):
                visited.append(cursor)
                if cursor is not None:
                    raise TmsUnavailable("fixture interrupted")
                # A second scan cannot run for this tenant, even in a different mode.
                assert await intake.scan(
                    tenant, interrupted, historical=False, resumable_cursors=True
                ) is None
                return Page((first,), "private-cursor")

            with pytest.raises(TmsUnavailable):
                await intake.scan(tenant, interrupted, historical=True, resumable_cursors=True)

            async def available(cursor):
                visited.append(cursor)
                return Page((first,), "private-cursor") if cursor is None else Page((first, second), None)

            assert await intake.scan(tenant, available, historical=True, resumable_cursors=True) == 1
            assert await intake.scan(tenant, available, historical=True, resumable_cursors=True) == 0
            assert visited == [None, "private-cursor", "private-cursor", None, "private-cursor"]
            async with connect() as conn:
                rows = await (await conn.execute(
                    "SELECT historical, sealed_context FROM ndr_incidents WHERE tenant_id = %s", (tenant,)
                )).fetchall()
                assert len(rows) == 2
                assert all(flag and b"fixture-private-value" not in sealed for flag, sealed in rows)

    asyncio.run(run())


def test_inconsistent_identity_rolls_back_entire_page(database):
    async def run():
        async with database() as connect:
            intake = NdrIntake(connect, Fernet(Fernet.generate_key()), b"fixture-secret")
            tenant = uuid4()

            async def fetch(cursor):
                return Page((event("collision"), event("collision", awb="different-awb")), None)

            with pytest.raises(IntakeError, match="multiple shipments"):
                await intake.scan(tenant, fetch, historical=False, resumable_cursors=False)
            async with connect() as conn:
                assert await (await conn.execute("SELECT count(*) FROM ndr_shipments")).fetchone() == (0,)
                assert await (await conn.execute("SELECT count(*) FROM ndr_incidents")).fetchone() == (0,)

    asyncio.run(run())


def test_tied_latest_attempt_cannot_be_made_current_by_an_older_event(database):
    async def run():
        async with database() as connect, connect() as conn:
            intake = NdrIntake(connect, Fernet(Fernet.generate_key()), b"fixture-secret")
            tenant = uuid4()
            await intake.ingest(conn, tenant, event("one", attempt=2), historical=False)
            await intake.ingest(conn, tenant, event("two", attempt=2), historical=False)
            await intake.ingest(conn, tenant, event("older", attempt=1), historical=False)
            assert await (await conn.execute(
                "SELECT active_incident_id FROM ndr_shipments WHERE tenant_id = %s", (tenant,)
            )).fetchone() == (None,)

    asyncio.run(run())


@pytest.mark.parametrize("claimed_before_supersession", [False, True])
def test_superseding_incident_blocks_stale_action(database, claimed_before_supersession):
    async def run():
        async with database() as connect:
            cipher = Fernet(Fernet.generate_key())
            intake = NdrIntake(connect, cipher, b"fixture-secret")
            actions = ActionStore(connect, cipher)
            tenant = uuid4()
            async with connect() as conn, conn.transaction():
                first = event("first", attempt=1)
                await intake.ingest(conn, tenant, first, historical=False)
                ship, incident = await (await conn.execute(
                    "SELECT id, active_incident_id FROM ndr_shipments WHERE tenant_id = %s", (tenant,)
                )).fetchone()
                proposal = ConfirmedAction(tenant, ship, incident, 1, 1, "reattempt", b"{}", 120)
                action_id = await actions.enqueue(conn, proposal)

            if claimed_before_supersession:
                assert (await actions.claim()).id == action_id

            async with connect() as conn, conn.transaction():
                latest = event("third", attempt=3)
                await intake.ingest(conn, tenant, latest, historical=False)
                await intake.ingest(conn, tenant, event("second", attempt=2), historical=False)
                await intake.ingest(conn, uuid4(), first, historical=False)
                active_attempt, = await (await conn.execute(
                    """
                    SELECT i.attempt_no FROM ndr_shipments s
                    JOIN ndr_incidents i ON s.active_incident_id = i.id WHERE s.id = %s
                    """,
                    (ship,),
                )).fetchone()
                assert active_attempt == 3
                if claimed_before_supersession:
                    await conn.execute(
                        "UPDATE tms_actions SET lease_until = clock_timestamp() - INTERVAL '1 second' "
                        "WHERE id = %s", (action_id,),
                    )

            assert await actions.claim() is None
            async with connect() as conn, conn.transaction():
                status, = await (await conn.execute(
                    "SELECT status FROM tms_actions WHERE id = %s", (action_id,),
                )).fetchone()
                assert status == ("reconcile" if claimed_before_supersession else "cancelled")
                # The consent write remains eligible even when the shipment has a newer NDR.
                opt_out_id = await actions.enqueue(conn, replace(proposal, kind="opt_out"))
            assert (await actions.claim()).id == opt_out_id

    asyncio.run(run())
