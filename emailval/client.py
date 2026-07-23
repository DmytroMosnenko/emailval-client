from __future__ import annotations

import math
from typing import Iterator

import httpx

from .exceptions import APIError, AuthenticationError, BatchTooLargeError, RateLimitError
from .models import EmailResult, ValidationResponse

_DEFAULT_BASE_URL = "https://api.emailval.net"
_MAX_BATCH_SIZE   = 500


def _chunk(lst: list, size: int) -> Iterator[list]:
    """Split a list into chunks of at most `size` items."""
    for i in range(0, len(lst), size):
        yield lst[i : i + size]


def _raise_for_status(response: httpx.Response) -> None:
    if response.status_code == 401:
        raise AuthenticationError("Invalid or missing API key.")
    if response.status_code == 429:
        raise RateLimitError("Rate limit exceeded. Slow down and retry.")
    if response.status_code == 422:
        detail = response.json().get("detail", "Validation error")
        raise BatchTooLargeError(str(detail))
    if response.status_code >= 400:
        try:
            msg = response.json().get("detail", response.text)
        except Exception:
            msg = response.text
        raise APIError(response.status_code, msg)


class EmailValidator:
    """
    Synchronous emailval client.

    Usage::

        from emailval import EmailValidator

        ev = EmailValidator(api_key="your_key")
        results = ev.validate(["user@example.com", "test@mailinator.com"])

        for r in results:
            print(r.email, r.score, r.is_valid)

    Batches larger than 500 are split automatically.
    """

    def __init__(
        self,
        api_key:  str,
        base_url: str  = _DEFAULT_BASE_URL,
        timeout:  float = 60.0,
        skip_smtp: bool = False,
    ) -> None:
        self._base_url  = base_url.rstrip("/")
        self._skip_smtp = skip_smtp
        self._client    = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
        )

    # ── Public API ────────────────────────────────────────────────────────────

    def validate(
        self,
        emails: list[str],
        *,
        skip_smtp: bool | None = None,
    ) -> list[EmailResult]:
        """
        Validate a list of email addresses.

        Args:
            emails:    List of email addresses to validate. Any size — large
                       lists are split into batches of 500 automatically.
            skip_smtp: Override the client-level skip_smtp setting for this
                       call. Skipping SMTP (layers 4-5) is faster but less
                       accurate.

        Returns:
            List of :class:`EmailResult` objects, one per input email,
            in the same order as the input list.
        """
        results: list[EmailResult] = []
        for chunk in _chunk(emails, _MAX_BATCH_SIZE):
            resp = self._validate_batch(chunk, skip_smtp=skip_smtp)
            results.extend(resp.results)
        return results

    def validate_batch(
        self,
        emails: list[str],
        *,
        skip_smtp: bool | None = None,
    ) -> ValidationResponse:
        """
        Validate up to 500 emails and return the full response with metadata.

        Use :meth:`validate` for lists larger than 500 — it splits
        automatically. Use this method when you need the meta fields
        (duration_ms, valid_count, invalid_count).

        Raises:
            BatchTooLargeError: If the list exceeds 500 emails.
        """
        if len(emails) > _MAX_BATCH_SIZE:
            raise BatchTooLargeError(
                f"Batch size {len(emails)} exceeds maximum {_MAX_BATCH_SIZE}. "
                f"Use validate() to split automatically."
            )
        return self._validate_batch(emails, skip_smtp=skip_smtp)

    def close(self) -> None:
        """Close the underlying HTTP connection pool."""
        self._client.close()

    def __enter__(self) -> "EmailValidator":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    # ── Internal ──────────────────────────────────────────────────────────────

    def _validate_batch(
        self,
        emails: list[str],
        *,
        skip_smtp: bool | None = None,
    ) -> ValidationResponse:
        use_skip = skip_smtp if skip_smtp is not None else self._skip_smtp
        payload: dict = {"emails": emails}
        if use_skip:
            payload["options"] = {"skip_smtp": True}

        response = self._client.post(
            f"{self._base_url}/v1/validate",
            json=payload,
        )
        _raise_for_status(response)
        return ValidationResponse._from_dict(response.json())


class AsyncEmailValidator:
    """
    Async emailval client for use with asyncio / FastAPI / aiohttp apps.

    Usage::

        from emailval import AsyncEmailValidator

        async with AsyncEmailValidator(api_key="your_key") as ev:
            results = await ev.validate(["user@example.com"])
            for r in results:
                print(r.email, r.score)
    """

    def __init__(
        self,
        api_key:   str,
        base_url:  str   = _DEFAULT_BASE_URL,
        timeout:   float = 60.0,
        skip_smtp: bool  = False,
    ) -> None:
        self._base_url  = base_url.rstrip("/")
        self._skip_smtp = skip_smtp
        self._client    = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
        )

    async def validate(
        self,
        emails: list[str],
        *,
        skip_smtp: bool | None = None,
    ) -> list[EmailResult]:
        """Validate a list of email addresses (splits into batches automatically)."""
        results: list[EmailResult] = []
        for chunk in _chunk(emails, _MAX_BATCH_SIZE):
            resp = await self._validate_batch(chunk, skip_smtp=skip_smtp)
            results.extend(resp.results)
        return results

    async def validate_batch(
        self,
        emails: list[str],
        *,
        skip_smtp: bool | None = None,
    ) -> ValidationResponse:
        """Validate up to 500 emails and return the full response with metadata."""
        if len(emails) > _MAX_BATCH_SIZE:
            raise BatchTooLargeError(
                f"Batch size {len(emails)} exceeds maximum {_MAX_BATCH_SIZE}."
            )
        return await self._validate_batch(emails, skip_smtp=skip_smtp)

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "AsyncEmailValidator":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    async def _validate_batch(
        self,
        emails: list[str],
        *,
        skip_smtp: bool | None = None,
    ) -> ValidationResponse:
        use_skip = skip_smtp if skip_smtp is not None else self._skip_smtp
        payload: dict = {"emails": emails}
        if use_skip:
            payload["options"] = {"skip_smtp": True}

        response = await self._client.post(
            f"{self._base_url}/v1/validate",
            json=payload,
        )
        _raise_for_status(response)
        return ValidationResponse._from_dict(response.json())
