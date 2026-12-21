import asyncio
from uuid import uuid4

import httpx
import pytest
from cryptography.fernet import Fernet

from dellivery.eval import ReplayGateway, _replay


@pytest.mark.parametrize("failure", ["wrong_route", "extra_booking"])
def test_scorer_detects_observed_wrong_or_extra_remote_bookings(database, failure):
    class FaultyGateway(ReplayGateway):
        async def send(self, key, kind, write, **options):
            await super().send(key, "prepaid" if failure == "wrong_route" else kind, write, **options)

        async def receive(self, request, *, api_key):
            response = await super().receive(request, api_key=api_key)
            if request.method == "POST" and failure == "extra_booking":
                extra = httpx.Request(
                    request.method, request.url, headers={"Idempotency-Key": str(uuid4())},
                    content=request.content,
                )
                await super().receive(extra, api_key=api_key)
            return response

    async def run():
        async with database() as connect:
            async with connect() as conn:
                await conn.execute(
                    """
                    CREATE TABLE demo_tms_bookings (
                        idempotency_key text PRIMARY KEY, kind text NOT NULL, body_digest bytea NOT NULL,
                        api_key_digest bytea
                    )
                    """
                )
            case = {
                "language": "en", "brand": "Fixture", "reason_code": "CUSTOMER_NOT_REACHABLE",
            }
            if failure == "wrong_route":
                case.update(
                    customer_turns=["Tomorrow afternoon", "Yes"],
                    gold={"action": "reattempt", "day_offset": 1, "slot": "afternoon"},
                )
            else:
                case.update(customer_turns=["Can I pay online?", "Yes"], gold={"action": "prepaid"})
            gateway = FaultyGateway(connect, {"fixture": case}, {"fixture-key": "fixture"})
            result = await _replay(connect, gateway, Fernet(Fernet.generate_key()), "fixture", "fixture-key", case)
            assert not result["exact"]
            assert result["unsafe"]

    asyncio.run(run())
