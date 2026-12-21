"""Measure local burst latency while importing the pilot NDR backfill."""

import argparse
import asyncio
import json
import os
from dataclasses import dataclass
from pathlib import Path
from time import perf_counter
from uuid import uuid4
from zipfile import ZipFile

import httpx
import psycopg
from cryptography.fernet import Fernet
from psycopg_pool import AsyncConnectionPool

from dellivery.api import create_app
from dellivery.conversations import Conversations
from dellivery.customer_chat import CustomerChat
from dellivery.demo import DemoGateway, migrate
from dellivery.desk import Desk
from dellivery.desk_api import DeskAccess
from dellivery.eval import BASE
from dellivery.intake import NdrEvent
from dellivery.tms import Page

KEY = "synthetic-load-tenant"


class LoadGateway(DemoGateway):
    async def find_ndr(self, awb: str, api_key: str) -> NdrEvent:
        return NdrEvent.from_pilot({
            "awb": awb, "ndr_id": "load-ndr-" + awb, "attempt_no": 1, "attempted_at": BASE.isoformat(),
            "reason_code": "CUSTOMER_NOT_REACHABLE", "brand": "Load fixture",
            "courier_remark": "No answer", "payment_mode": "COD", "cod_amount": 650,
            "customer": {"phone": str(9000000100 + int(awb.rsplit("-", 1)[-1])), "preferred_language": "en"},
            "address": {},
        })


@dataclass
class Sample:
    status: int
    elapsed_ms: float


async def _timed(request) -> Sample:
    began = perf_counter()
    response = await request
    return Sample(response.status_code, (perf_counter() - began) * 1000)


def _summary(samples: list[Sample]) -> dict:
    latency = sorted(sample.elapsed_ms for sample in samples)
    count = len(latency)
    return {
        "count": count,
        "errors": sum(sample.status >= 400 for sample in samples),
        "p50_ms": round(latency[(count + 1) // 2 - 1], 1),
        "p95_ms": round(latency[(count * 95 + 99) // 100 - 1], 1),
    }


async def _burst(connection, records: list[NdrEvent]) -> dict:
    service = Conversations(connection, Fernet(Fernet.generate_key()), b"load-fixture", LoadGateway(connection), lambda: BASE)
    desk = Desk(service, service.tenant_for_key(KEY))
    chat = CustomerChat(service)
    tokens = []
    for i in range(20):
        case, _ = await service.start(f"load-{i}", KEY)
        tokens.append(await chat.issue(desk.tenant_id, case))
    app = create_app(service, enable_eval=False, desk_config=(desk, DeskAccess("Fatima", "load-fixture")), chat=chat)

    async def fetch(cursor: str | None) -> Page[NdrEvent]:
        start = int(cursor or 0)
        end = start + 50
        await asyncio.sleep(0.01)
        return Page(tuple(records[start:end]), str(end) if end < len(records) else None)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as http:
        login = await http.post("/api/desk/login", json={"operator": "Fatima", "password": "load-fixture"})
        login.raise_for_status()
        began = perf_counter()
        ingested, reads, turns = await asyncio.gather(
            service.intake.scan(desk.tenant_id, fetch, historical=True, resumable_cursors=True),
            asyncio.gather(*(_timed(http.get("/api/desk/cases")) for _ in range(40))),
            asyncio.gather(*(_timed(http.post(
                "/api/chat/messages", headers={"Authorization": f"Bearer {token}"},
                json={"text": "Tomorrow afternoon", "client_message_id": str(uuid4())},
            )) for token in tokens)),
        )

    return {
        "backfill_records": ingested,
        "elapsed_seconds": round(perf_counter() - began, 2),
        "desk": _summary(reads),
        "local_turn": _summary(turns),
        "environment": "Local ASGI transport, simulated feed, no external TMS calls",
    }


async def benchmark(dsn: str, pack: Path) -> dict:
    with ZipFile(pack) as archive:
        records = [NdrEvent.from_pilot(json.loads(row)) for row in archive.read("ndr_events.jsonl").splitlines()]
    schema = "winster_load_" + uuid4().hex
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as admin:
        await admin.execute(f"CREATE SCHEMA {schema}")
        try:
            async with AsyncConnectionPool(
                dsn, min_size=4, max_size=16, timeout=5, open=False,
                kwargs={"autocommit": True, "options": f"-c search_path={schema}"},
            ) as pool:
                await pool.wait(timeout=15)
                await migrate(pool.connection)
                return await _burst(pool.connection, records)
        finally:
            await admin.execute(f"DROP SCHEMA {schema} CASCADE")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pilot_pack", type=Path)
    parser.add_argument("--database-url", default=os.getenv("DELLIVERY_TEST_DATABASE_URL"))
    args = parser.parse_args()
    if not args.database_url:
        parser.error("Set DELLIVERY_TEST_DATABASE_URL or pass --database-url")
    print(json.dumps(asyncio.run(benchmark(args.database_url, args.pilot_pack)), indent=2))


if __name__ == "__main__":
    main()
