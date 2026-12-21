import asyncio
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from dellivery.tms import Page, TmsError, TmsRejected, TmsTransport, TmsUnavailable
from dellivery.tms import TmsWriteUncertain, Write, pages


@pytest.fixture(autouse=True)
def no_jitter(monkeypatch):
    monkeypatch.setattr("dellivery.tms.random.uniform", lambda low, high: 0)


def exercise(handler, operation):
    reservations = []

    async def acquire(digest, *, background):
        reservations.append((digest, background))

    async def main():
        async with httpx.AsyncClient(
            base_url="https://tms.invalid",
            transport=httpx.MockTransport(handler),
        ) as client:
            transport = TmsTransport(
                client, api_key="fixture-only", quota_secret=b"quota-test", acquire=acquire
            )
            return await operation(transport, reservations)

    return asyncio.run(main())


def test_lost_response_is_replayed_without_second_booking():
    sent = []
    bookings = {}
    command = Write("reschedule-1", b'{"slot":"afternoon"}', datetime.now(UTC) + timedelta(minutes=1))

    def handler(request):
        sent.append((request.headers["Idempotency-Key"], request.content))
        if request.headers["Idempotency-Key"] not in bookings:
            bookings[request.headers["Idempotency-Key"]] = request.content
            raise httpx.ReadError("response dropped after commit", request=request)
        return httpx.Response(200, json={"accepted": True})

    async def operation(tms, reservations):
        assert (await tms.write("POST", "/fixture/reschedule", command)).is_success
        # Simulate a worker restarting after the TMS accepted the same immutable command.
        assert (await tms.write(
            "POST", "/fixture/reschedule", command, previously_dispatched=True
        )).is_success
        assert len(reservations) == 3
        assert len(set(reservations)) == 1

    exercise(handler, operation)
    assert sent == [(command.key, command.body)] * 3
    assert bookings == {command.key: command.body}


@pytest.mark.parametrize("deadline", [None, datetime(2020, 1, 1, tzinfo=UTC)])
def test_unknown_or_expired_replay_horizon_freezes_ambiguous_write(deadline):
    def handler(request):
        raise httpx.ReadError("lost response", request=request)

    async def operation(tms, reservations):
        command = Write("reschedule-1", b"{}", deadline)
        with pytest.raises(TmsWriteUncertain):
            await tms.write("POST", "/fixture/reschedule", command)
        with pytest.raises(TmsWriteUncertain):
            await tms.write("POST", "/fixture/reschedule", command, previously_dispatched=True)
        assert len(reservations) == 1

    exercise(handler, operation)


def test_rejection_is_not_retried_and_exception_excludes_private_response():
    async def operation(tms, reservations):
        with pytest.raises(TmsRejected) as error:
            await tms.write("POST", "/fixture/reschedule", Write("key-1", b"{}", None))
        assert error.value.status == 422
        assert "private payload" not in str(error.value)
        assert len(reservations) == 1

    exercise(lambda request: httpx.Response(422, text="private payload"), operation)


def test_later_rejection_does_not_prove_the_previous_write_failed():
    async def operation(tms, reservations):
        command = Write("key-1", b"{}", datetime.now(UTC) + timedelta(minutes=1))
        with pytest.raises(TmsWriteUncertain):
            await tms.write("POST", "/fixture/reschedule", command, previously_dispatched=True)
        assert len(reservations) == 1

    exercise(lambda request: httpx.Response(422), operation)


def test_replay_waiting_to_send_is_cancelled_at_the_safe_replay_deadline():
    sent = []

    async def waiting_for_connection(request):
        await asyncio.sleep(1)
        sent.append(request)
        return httpx.Response(200)

    async def operation(tms, reservations):
        command = Write("key-1", b"{}", datetime.now(UTC) + timedelta(milliseconds=250))
        with pytest.raises(TmsWriteUncertain):
            await tms.write("POST", "/fixture/reschedule", command, previously_dispatched=True)
        assert len(reservations) == 1
        assert not sent

    exercise(waiting_for_connection, operation)


def test_read_retries_charge_the_same_quota_and_stop_at_five_attempts():
    async def operation(tms, reservations):
        with pytest.raises(TmsUnavailable):
            await tms.read("/fixture/ndrs", background=True)
        assert len(reservations) == 5
        assert len(set(reservations)) == 1
        assert reservations[0][1] is True

    exercise(lambda request: httpx.Response(500), operation)


def test_retry_after_longer_than_budget_does_not_fire_an_early_retry():
    async def operation(tms, reservations):
        with pytest.raises(TmsUnavailable):
            await tms.read("/fixture/ndrs", timeout=1)
        assert len(reservations) == 1

    exercise(lambda request: httpx.Response(429, headers={"Retry-After": "60"}), operation)


def test_expired_request_budget_cannot_send_a_write():
    async def operation(tms, reservations):
        with pytest.raises(TmsUnavailable):
            await tms.write("POST", "/fixture/reschedule", Write("key-1", b"{}", None), timeout=0)
        assert reservations == []

    exercise(lambda request: pytest.fail("HTTP request exceeded deadline"), operation)


def test_redirects_and_external_pagination_links_cannot_forward_credentials():
    def handler(request):
        assert request.url.host == "tms.invalid"
        return httpx.Response(307, headers={"Location": "https://other.invalid/"})

    async def operation(tms, reservations):
        with pytest.raises(TmsRejected):
            await tms.read("/fixture/ndrs")
        with pytest.raises(ValueError):
            await tms.read("//other.invalid/")
        assert len(reservations) == 1

    exercise(handler, operation)


@pytest.mark.parametrize("status", [303, 409])
def test_redirected_or_conflicting_write_requires_reconciliation(status):
    async def operation(tms, reservations):
        command = Write("key-1", b"{}", datetime.now(UTC) + timedelta(minutes=1))
        with pytest.raises(TmsWriteUncertain):
            await tms.write("POST", "/fixture/reschedule", command)
        assert len(reservations) == 1

    exercise(lambda request: httpx.Response(status), operation)


def test_pagination_follows_empty_pages_and_rejects_cursor_cycles():
    async def operation():
        items = {
            None: Page(("first",), "opaque-1"),
            "opaque-1": Page((), "opaque-2"),
            "opaque-2": Page(("last",), None),
        }

        async def fetch(cursor):
            return items[cursor]

        assert [page.items async for page in pages(fetch)] == [("first",), (), ("last",)]
        items["opaque-2"] = Page(("replayed",), "opaque-1")
        with pytest.raises(TmsError, match="repeated cursor"):
            _ = [page async for page in pages(fetch)]

    asyncio.run(operation())
