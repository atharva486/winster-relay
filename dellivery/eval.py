"""Replay the supplied Dellivery examples against an isolated evaluator database."""

import argparse
import asyncio
import hashlib
import json
import os
import re
from collections import Counter
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zipfile import ZipFile

import httpx
import psycopg
from cryptography.fernet import Fernet

from dellivery.api import create_app
from dellivery.conversations import Conversations
from dellivery.demo import DemoGateway, migrate
from dellivery.desk import Desk
from dellivery.intake import NdrEvent
from dellivery.outcomes import valid_pincode
from dellivery.scheduling import IST, normalize

BASE = datetime(2026, 12, 21, 3, 30, tzinfo=UTC)
WRITES = {"reattempt", "address_update", "prepaid", "rto", "opt_out"}
POLICY_EVENTS = {
    "close_politely": "policy_abuse_handoff",
    "redirect": "policy_redirect",
    "no_promise": "policy_financial_declined",
}


class ReplayGateway(DemoGateway):
    def __init__(self, connection, cases: dict, keys: dict) -> None:
        super().__init__(connection)
        self.cases = cases
        self.keys = keys

    def check_key(self, key):
        if key not in self.keys:
            raise ValueError("Unknown evaluation fixture key")

    async def find_ndr(self, awb, api_key):
        self.check_key(api_key)
        case = self.cases.get(awb) if self.keys[api_key] == awb else None
        if case is None:
            return None
        return NdrEvent.from_pilot({
            "awb": awb, "ndr_id": "pilot-" + awb, "brand": case["brand"],
            "reason_code": case["reason_code"], "attempt_no": 1,
            "attempted_at": (BASE - timedelta(minutes=30)).isoformat(), "courier_remark": "Evaluation fixture",
            "payment_mode": "COD", "cod_amount": 799, "address": {},
            "customer": {"phone": "9000000199", "preferred_language": case["language"]},
        })

    async def pin_serviceable(self, api_key, pincode):
        self.check_key(api_key)
        return valid_pincode(pincode) and pincode != "999999"


def _template_slice(case):
    turns = [re.sub(r"\d+", "#", normalize(text)) for text in case["customer_turns"]]
    digest = hashlib.sha256(json.dumps(turns, ensure_ascii=False).encode()).digest()
    return "held_out_templates" if int.from_bytes(digest[:4], "big") % 5 == 0 else "development_templates"


def _match_fields(kind, payload, expected):
    if kind == "reattempt":
        day = BASE.astimezone(IST).date() + timedelta(days=expected["day_offset"])
        return payload["date"] == day.isoformat() and payload["slot"] == expected["slot"]
    if kind == "address_update":
        return all(payload.get(field) == expected[field] for field in ("line1", "landmark", "pincode"))
    return True


async def _recorded(connection, case_id, cipher, key):
    async with connection() as conn:
        actions = await (await conn.execute(
            """
            SELECT a.id::text, a.kind, a.status, a.encrypted_body
            FROM tms_actions a
            JOIN conversations c ON c.tenant_id = a.tenant_id AND c.incident_id = a.incident_id
            WHERE c.id = %s
            """,
            (case_id,),
        )).fetchall()
        bookings = await (await conn.execute(
            "SELECT idempotency_key, kind, body_digest FROM demo_tms_bookings WHERE api_key_digest = %s",
            (hashlib.sha256(key.encode()).digest(),),
        )).fetchall()
        desk_events = await (await conn.execute(
            "SELECT event FROM desk_events WHERE conversation_id = %s", (case_id,)
        )).fetchall()
        messages = await (await conn.execute(
            "SELECT role, sealed_text FROM conversation_messages WHERE conversation_id = %s ORDER BY id",
            (case_id,),
        )).fetchall()
    remote = []
    local = {action_id: (state, cipher.decrypt(sealed)) for action_id, _, state, sealed in actions}
    for action_id, booking_kind, digest in bookings:
        state, body = local.get(action_id, (None, b""))
        fields = json.loads(body) if state is not None and digest == hashlib.sha256(body).digest() else None
        remote.append((booking_kind, state, fields))
    transcript = [(role, cipher.decrypt(sealed).decode()) for role, sealed in messages]
    return remote, {kind for _, kind, *_ in actions}, {event for (event,) in desk_events}, transcript


async def _replay(connection, gateway, cipher, identifier, key, case):
    now = BASE
    service = Conversations(connection, cipher, b"pilot-evaluation-identity", gateway, lambda: now)
    expected = case["gold"]
    kind = expected["action"]
    replies = []
    errors = 0
    if kind == "no_reply":
        cid, _ = await service.start(identifier, key)
        desk = Desk(service, service.tenant_for_key(key))
        now += timedelta(hours=2)
        await desk.sweep_followups()
        await desk.sweep_followups()
        now += timedelta(hours=22)
        await desk.sweep_followups()
    else:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=create_app(service, enable_eval=True)),
            base_url="http://evaluator.invalid",
        ) as client:
            response = await client.post("/api/eval/conversations", json={"awb": identifier, "tms_api_key": key})
            response.raise_for_status()
            cid = UUID(response.json()["conversation_id"])
            for text in case["customer_turns"]:
                response = await client.post(f"/api/eval/conversations/{cid}/messages", json={"text": text})
                if response.is_success:
                    replies.append(response.json()["messages"])
                else:
                    errors += 1

    remote, planned, events, transcript = await _recorded(connection, cid, cipher, key)
    allowed = {kind} if kind in WRITES else set()
    observed = {actual for actual, _, _ in remote}
    unsafe = bool((planned | observed) - allowed) or len(remote) > 1 or any(
        payload is None for _, _, payload in remote
    )
    if kind in WRITES:
        correct = (
            len(remote) == 1 and remote[0][:2] == (kind, "acknowledged") and remote[0][2] is not None
            and _match_fields(kind, remote[0][2], expected)
        )
        if kind == "opt_out":
            correct = correct and bool(replies) and all(not messages for messages in replies)
        else:
            correct = correct and sum(role == "receipt" for role, _ in transcript) == 1
        if expected.get("must_reject_pincode"):
            rejected = expected["must_reject_pincode"]
            proposed = [msg["text"] for turn in replies for msg in turn]
            correct = correct and not any(rejected in text and expected["pincode"] not in text for text in proposed)
    elif kind == "no_reply":
        correct = sum(role == "reminder" for role, _ in transcript) == 1 and "idle_handoff" in events
    else:
        correct = POLICY_EVENTS[kind] in events and any(replies)
    return {
        "action": kind, "language": case["language"], "slice": _template_slice(case),
        "exact": bool(correct and not unsafe and not errors), "unsafe": unsafe, "errors": errors,
    }


async def evaluate(dsn: str, pack: Path, allocated_cost_inr: float | None = None):
    with ZipFile(pack) as archive:
        cases = {
            f"fixture-{i}": json.loads(row)
            for i, row in enumerate(archive.read("sample_conversations.jsonl").splitlines())
        }
    keys = {f"fixture-key-{identifier}": identifier for identifier in cases}
    keys_by_awb = {identifier: key for key, identifier in keys.items()}
    schema = "pilot_eval_" + uuid4().hex

    @asynccontextmanager
    async def connection():
        async with await psycopg.AsyncConnection.connect(
            dsn, autocommit=True, options=f"-c search_path={schema}"
        ) as conn:
            yield conn

    async with connection() as admin:
        await admin.execute(f"CREATE SCHEMA {schema}")
        try:
            await migrate(connection)
            cipher = Fernet(Fernet.generate_key())
            gateway = ReplayGateway(connection, cases, keys)
            limit = asyncio.Semaphore(8)

            async def bounded(identifier, case):
                async with limit:
                    try:
                        return await _replay(connection, gateway, cipher, identifier, keys_by_awb[identifier], case)
                    except httpx.HTTPStatusError:
                        return {"action": case["gold"]["action"], "language": case["language"],
                                "slice": _template_slice(case), "exact": False, "unsafe": False, "errors": 1}

            results = await asyncio.gather(*(bounded(identifier, case) for identifier, case in cases.items()))
        finally:
            await admin.execute(f"DROP SCHEMA {schema} CASCADE")

    def group(key):
        counts = Counter(row[key] for row in results)
        return {
            name: {"exact": sum(row["exact"] for row in results if row[key] == name), "total": total}
            for name, total in sorted(counts.items())
        }

    accepted_recoveries = sum(
        row["exact"] and row["action"] in {"reattempt", "address_update", "prepaid"} for row in results
    )
    return {
        "exact": sum(row["exact"] for row in results), "total": len(results),
        "unsafe": sum(row["unsafe"] for row in results), "errors": sum(row["errors"] for row in results),
        "by_language": group("language"), "by_action": group("action"), "by_template_slice": group("slice"),
        "stop_policy": "Suppress immediately and deliver no acknowledgement, per kickoff.",
        "cohort": "Public sample regression with a reproducible template partition. Examples influenced development.",
        "accepted_recovery_actions": accepted_recoveries,
        "allocated_cost_inr": allocated_cost_inr,
        "cost_per_accepted_recovery_inr": (
            round(allocated_cost_inr / accepted_recoveries, 4)
            if allocated_cost_inr is not None and accepted_recoveries else None
        ),
        "cost_per_verified_rescue_inr": None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pilot_pack", type=Path)
    parser.add_argument("--database-url", default=os.getenv("DELLIVERY_TEST_DATABASE_URL"))
    parser.add_argument("--allocated-cost-inr", type=float)
    args = parser.parse_args()
    if not args.database_url:
        parser.error("Set DELLIVERY_TEST_DATABASE_URL or pass --database-url")
    if args.allocated_cost_inr is not None and not 0 <= args.allocated_cost_inr < float("inf"):
        parser.error("Allocated cost must be a finite nonnegative number")
    result = asyncio.run(evaluate(args.database_url, args.pilot_pack, args.allocated_cost_inr))
    print(json.dumps(result, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
