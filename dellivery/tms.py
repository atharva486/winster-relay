"""Retry policy for the TMS. Wire routes and auth belong in the sandbox adapter."""

import asyncio
import hmac
import random
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

import httpx


class TmsError(Exception):
    """Safe to surface without request headers, target URL or response body."""


class TmsRejected(TmsError):
    def __init__(self, status: int) -> None:
        self.status = status
        super().__init__(f"TMS rejected the request (HTTP {status})")


class TmsUnavailable(TmsError):
    """The request did not complete and no mutation is known to be ambiguous."""


class TmsWriteUncertain(TmsError):
    """A write may have committed. Preserve its key and reconcile."""


class TmsDispatchBlocked(TmsError):
    """Local authorization rejected the write before any transmission."""


class TmsPaginationError(TmsError):
    """The adapter returned an unsafe continuation."""


@dataclass(frozen=True)
class Write:
    """Persist key and exact body before dispatch, along with the replay deadline."""

    key: str
    body: bytes = field(repr=False)
    replay_until: datetime | None
    incident_ref: str | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if not self.key.strip():
            raise ValueError("A TMS write requires a nonempty idempotency key")
        if self.replay_until is not None and self.replay_until.utcoffset() is None:
            raise ValueError("The TMS replay deadline must include a timezone")


class TmsTransport:
    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        api_key: str,
        quota_secret: bytes,
        acquire: Callable[..., Awaitable[None]],
        headers: dict[str, str] | None = None,
    ) -> None:
        if not api_key or not quota_secret:
            raise ValueError("TMS API key and quota secret are required")
        if client.base_url.scheme not in {"http", "https"} or not client.base_url.host:
            raise ValueError("An absolute TMS base URL is required")
        self._client = client
        self._key_digest = hmac.digest(quota_secret, api_key.encode(), "sha256")
        self._acquire = acquire
        self._headers = dict(headers or {})

    async def read(
        self, path: str, *, background: bool = False, timeout: float = 30
    ) -> httpx.Response:
        return await self._request("GET", path, background=background, timeout=timeout)

    async def write(
        self,
        method: str,
        path: str,
        write: Write,
        *,
        previously_dispatched: bool = False,
        timeout: float = 30,
        authorize: Callable[[], Awaitable[bool]] | None = None,
    ) -> httpx.Response:
        if method not in {"POST", "PUT", "PATCH", "DELETE"}:
            raise ValueError("Unsupported TMS write method")
        return await self._request(
            method,
            path,
            timeout=timeout,
            write=write,
            previously_dispatched=previously_dispatched,
            authorize=authorize,
        )

    async def _request(
        self,
        method: str,
        path: str,
        *,
        timeout: float,
        background: bool = False,
        write: Write | None = None,
        previously_dispatched: bool = False,
        authorize: Callable[[], Awaitable[bool]] | None = None,
    ) -> httpx.Response:
        target = urlsplit(path)
        if not path.startswith("/") or path.startswith("//") or target.netloc or target.scheme:
            raise ValueError("TMS requests require a relative endpoint on the configured host")

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        uncertain = previously_dispatched
        for attempt in range(5):
            if loop.time() >= deadline or (uncertain and not _can_replay(write)):
                break

            attempt_deadline = deadline
            if uncertain and write is not None and write.replay_until is not None:
                replay_seconds = (write.replay_until - datetime.now(UTC)).total_seconds()
                attempt_deadline = min(deadline, loop.time() + replay_seconds)
            response = None
            prior_uncertainty = uncertain
            try:
                async with asyncio.timeout_at(attempt_deadline):
                    await self._acquire(self._key_digest, background=background)
                    if authorize is not None and not await authorize():
                        if uncertain:
                            break
                        raise TmsDispatchBlocked("Write is no longer eligible for dispatch")
                    if loop.time() >= attempt_deadline or (uncertain and not _can_replay(write)):
                        break
                    # Once a mutation leaves the process, a missing result is ambiguous.
                    uncertain = write is not None
                    response = await self._client.request(
                        method,
                        path,
                        content=write.body if write else None,
                        headers=self._headers | ({
                            "Content-Type": "application/json",
                            "Idempotency-Key": write.key,
                        } if write else {}),
                        follow_redirects=False,
                    )
            except TimeoutError:
                break
            except httpx.TransportError:
                pass

            if response is not None:
                status = response.status_code
                if response.is_success:
                    return response
                if write is not None and (300 <= status < 400 or status == 409):
                    # A redirect or conflict cannot prove the mutation did not commit.
                    break
                if status not in {408, 425, 429} and not 500 <= status < 600:
                    if prior_uncertainty:
                        break
                    raise TmsRejected(status)

            if attempt == 4 or (uncertain and not _can_replay(write)):
                break
            delay = max(
                random.uniform(0, min(30, 2**attempt)),
                _retry_after(response),
            )
            if loop.time() + delay >= deadline:
                break
            if uncertain and write.replay_until is not None:
                remaining_replay = (write.replay_until - datetime.now(UTC)).total_seconds()
                if delay >= remaining_replay:
                    break
            await asyncio.sleep(delay)

        if uncertain:
            raise TmsWriteUncertain("TMS write outcome requires reconciliation")
        raise TmsUnavailable("TMS request could not complete within its retry budget")


def _can_replay(write: Write | None) -> bool:
    return (
        write is not None
        and write.replay_until is not None
        and datetime.now(UTC) < write.replay_until
    )


def _retry_after(response: httpx.Response | None) -> float:
    header = response.headers.get("Retry-After") if response is not None else None
    if not header:
        return 0
    if header.isascii() and header.isdecimal() and len(header) <= 12:
        return float(header)
    try:
        return max(0.0, (parsedate_to_datetime(header) - datetime.now(UTC)).total_seconds())
    except (TypeError, ValueError, OverflowError):
        return 0


@dataclass(frozen=True)
class Page[T]:
    items: tuple[T, ...]
    next_cursor: str | None


async def pages[T](
    fetch: Callable[[str | None], Awaitable[Page[T]]], *, start_cursor: str | None = None
) -> AsyncIterator[Page[T]]:
    """Follow opaque cursors, including through empty pages, and reject cycles."""
    cursor = start_cursor
    seen = {cursor} if cursor is not None else set()
    while True:
        page = await fetch(cursor)
        if page.next_cursor in seen:
            raise TmsPaginationError("TMS pagination returned a repeated cursor")
        yield page
        cursor = page.next_cursor
        if cursor is None:
            return
        seen.add(cursor)
