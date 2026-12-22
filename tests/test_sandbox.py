import asyncio
import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest

from dellivery.actions import ActionNoLongerEligible
from dellivery.sandbox import SandboxGateway
from dellivery.tms import TmsWriteUncertain, Write


@pytest.mark.parametrize("shipment_status", ["NDR", "RTO_CONFIRMED"])
def test_sandbox_checks_remote_status_and_replays_the_same_authenticated_booking(
    monkeypatch, shipment_status,
):
    monkeypatch.setattr("dellivery.tms.random.uniform", lambda *_: 0)
    requests = []
    payload = {"date": "2026-12-23", "slot": "evening"}

    def respond(request):
        if request.url.path == "/v1/ndr":
            return httpx.Response(200, json={"data": [{
                "awb": "demo-awb", "ndr_id": "ndr-1", "brand": "Fixture",
                "reason_code": "CUSTOMER_NOT_REACHABLE", "courier_remark": "",
                "attempt_no": 1, "attempted_at": "2026-12-21T00:00:00Z", "payment_mode": "COD",
                "cod_amount": 500, "customer": {}, "address": {},
            }], "next_page": None})
        if request.method == "GET":
            return httpx.Response(200, json={"awb": "demo-awb", "status": shipment_status, "opted_out": False})
        requests.append(request)
        if len(requests) == 1:
            raise httpx.ReadError("response lost", request=request)
        return httpx.Response(200, json={"awb": "demo-awb", "next_attempt": payload})

    async def run():
        async with httpx.AsyncClient(base_url="https://tms.invalid", transport=httpx.MockTransport(respond)) as client:
            quota = AsyncMock()
            gateway = SandboxGateway(client, b"quota-secret", quota, 30)
            write = Write("same-key", json.dumps({"awb": "demo-awb", **payload}).encode(),
                          datetime.now(UTC) + timedelta(seconds=30), incident_ref="ndr-1")
            authorize = AsyncMock(return_value=True)
            if shipment_status != "NDR":
                with pytest.raises(ActionNoLongerEligible):
                    await gateway.send("fixture-key", "reattempt", write, previously_dispatched=False,
                                       authorize=authorize)
                authorize.assert_not_called()
                return
            await gateway.send("fixture-key", "reattempt", write, previously_dispatched=False, authorize=authorize)
            assert quota.await_count == 4

    asyncio.run(run())
    if shipment_status != "NDR":
        assert requests == []
        return
    assert len(requests) == 2
    for request in requests:
        assert request.url.path == "/v1/shipments/demo-awb/reattempt"
        assert request.headers["Authorization"] == "Bearer fixture-key"
        assert request.headers["Idempotency-Key"] == "same-key"
        assert json.loads(request.content) == {**payload, "note": "Delivery window confirmed in chat"}
    assert requests[0].content == requests[1].content


@pytest.mark.parametrize("accepted", [True, False])
def test_sandbox_opt_out_omits_the_local_contact_and_validates_acknowledgement(accepted):
    def respond(request):
        assert json.loads(request.content) == {}
        return httpx.Response(200, json={"awb": "demo-awb", "opted_out": accepted})

    async def run():
        mock = httpx.MockTransport(respond)
        async with httpx.AsyncClient(base_url="https://tms.invalid", transport=mock) as client:
            gateway = SandboxGateway(client, b"quota-secret", AsyncMock(), 30)
            write = Write("opt", b'{"awb":"demo-awb","contact":"local-only"}', None)
            result = gateway.send("fixture-key", "opt_out", write, previously_dispatched=False,
                                  authorize=AsyncMock(return_value=True))
            if accepted:
                await result
            else:
                with pytest.raises(TmsWriteUncertain):
                    await result

    asyncio.run(run())
