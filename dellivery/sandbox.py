"""Dellivery sandbox wire contract and mappings into the recovery workflow."""

import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from urllib.parse import quote, urlencode

import httpx

from dellivery.actions import ActionKind, ActionNoLongerEligible
from dellivery.intake import IntakeError, NdrEvent
from dellivery.tms import Page, TmsRejected, TmsTransport, TmsUnavailable, TmsWriteUncertain, Write, pages

SANDBOX_URL = "https://d2fx6o52qv8n2b.cloudfront.net"
WRITE_PATHS = {
    "reattempt": "reattempt", "address_update": "address", "prepaid": "payment-mode",
    "rto": "rto", "opt_out": "opt-out",
}


class SandboxGateway:
    def __init__(self, client: httpx.AsyncClient, quota_secret: bytes, acquire, replay_window_seconds: int):
        self.client = client
        self.quota_secret = quota_secret
        self.acquire = acquire
        self.replay_window_seconds = replay_window_seconds

    def transport(self, api_key: str) -> TmsTransport:
        return TmsTransport(
            self.client, api_key=api_key, quota_secret=self.quota_secret, acquire=self.acquire,
            headers={"Authorization": f"Bearer {api_key}"},
        )

    async def fetch_page(
        self, api_key: str, cursor: str | None, *, awb: str | None = None,
    ) -> Page[NdrEvent]:
        page = int(cursor) if cursor is not None else 1
        query = {"status": "open", "page": page, "per_page": 50}
        if awb is not None:
            query["awb"] = awb
        response = await self.transport(api_key).read(
            "/v1/ndr?" + urlencode(query), background=awb is None, timeout=75 if awb is None else 30,
        )
        try:
            body = response.json()
            rows, following = body["data"], body["next_page"]
            if not isinstance(rows, list) or (
                following is not None and (type(following) is not int or following <= page)
            ):
                raise ValueError
            return Page(tuple(NdrEvent.from_pilot(row) for row in rows), str(following) if following else None)
        except (KeyError, TypeError, ValueError):
            raise TmsUnavailable("Invalid NDR response from the sandbox") from None

    async def find_ndr(self, awb: str, api_key: str) -> NdrEvent | None:
        matches = {}
        async for page in pages(lambda cursor: self.fetch_page(api_key, cursor, awb=awb)):
            for event in page.items:
                if event.awb == awb:
                    if event.external_id in matches and event != matches[event.external_id]:
                        raise IntakeError("Conflicting sandbox NDR records")
                    matches[event.external_id] = event
        ordered = sorted(matches.values(), key=lambda event: (event.attempt_no, event.attempted_at), reverse=True)
        if len(ordered) > 1 and (ordered[0].attempt_no, ordered[0].attempted_at) == (
            ordered[1].attempt_no, ordered[1].attempted_at,
        ):
            raise IntakeError("Ambiguous current sandbox incident")
        return ordered[0] if ordered else None

    async def pin_serviceable(self, api_key: str, pincode: str) -> bool:
        try:
            response = await self.transport(api_key).read("/v1/pincodes/" + quote(pincode, safe=""))
        except TmsRejected as exc:
            if exc.status == 404:
                return False
            raise
        try:
            serviceable = response.json()["serviceable"]
            if type(serviceable) is not bool:
                raise ValueError
            return serviceable
        except (KeyError, TypeError, ValueError):
            raise TmsUnavailable("Invalid serviceability response from the sandbox") from None

    async def send(
        self, api_key: str, kind: ActionKind, write: Write, *, previously_dispatched: bool,
        authorize: Callable[[], Awaitable[bool]],
    ) -> None:
        payload = json.loads(write.body)
        awb = payload.pop("awb")
        target = f"/v1/shipments/{quote(awb, safe='')}"
        transport = self.transport(api_key)
        if kind != "opt_out" and not previously_dispatched:
            await self._check_current(api_key, transport, target, awb, write.incident_ref)
        if kind == "reattempt":
            payload["note"] = "Delivery window confirmed in chat"
        elif kind == "prepaid":
            payload = {"mode": "prepaid"}
        elif kind == "rto":
            payload = {"reason": "Return confirmed in customer chat"}
        elif kind == "opt_out":
            payload = {}
        wire = replace(write, body=json.dumps(payload, ensure_ascii=False, sort_keys=True).encode())
        response = await transport.write(
            "POST", f"{target}/{WRITE_PATHS[kind]}", wire,
            previously_dispatched=previously_dispatched, authorize=authorize,
        )
        try:
            shipment = response.json()
            if shipment["awb"] == awb and self._acknowledged(kind, shipment, payload):
                return
        except (KeyError, TypeError, ValueError):
            pass
        raise TmsWriteUncertain("The sandbox response did not confirm the requested shipment outcome")

    async def _check_current(
        self, api_key: str, transport: TmsTransport, target: str, awb: str, incident_ref: str | None,
    ) -> None:
        try:
            event = await self.find_ndr(awb, api_key)
        except IntakeError:
            raise ActionNoLongerEligible("The sandbox incident is ambiguous") from None
        if event is None or event.external_id != incident_ref:
            raise ActionNoLongerEligible("The sandbox incident is no longer current")
        response = await transport.read(target)
        try:
            shipment = response.json()
            if shipment["awb"] != awb or type(shipment["opted_out"]) is not bool:
                raise ValueError
            if shipment["status"] != "NDR" or shipment["opted_out"]:
                raise ActionNoLongerEligible("The shipment no longer accepts an NDR action")
        except (KeyError, TypeError, ValueError):
            raise TmsUnavailable("Invalid shipment response from the sandbox") from None

    @staticmethod
    def _acknowledged(kind: ActionKind, shipment: dict, payload: dict) -> bool:
        if kind == "reattempt":
            return shipment["next_attempt"] == {"date": payload["date"], "slot": payload["slot"]}
        if kind == "address_update":
            return all(shipment["address"][key] == value for key, value in payload.items())
        if kind == "prepaid":
            return shipment["payment_mode"] == "PREPAID_PENDING"
        if kind == "rto":
            return shipment["status"] == "RTO_CONFIRMED"
        return shipment["opted_out"] is True
