from __future__ import annotations

import asyncio
import time
import warnings
from typing import AsyncIterator, Callable, Iterator
from urllib.parse import quote

import httpx

from ._version import __version__
from .exceptions import (
    APIError,
    AuthenticationError,
    BatchTooLargeError,
    EmailvalError,
    EmailvalWarning,
    InsufficientCreditsError,
    InvalidRequestError,
    JobFailedError,
    JobNotFinishedError,
    JobNotFoundError,
    JobTimeoutError,
    RateLimitError,
    TooManyJobsError,
)
from .models import EmailResult, Job, JobStatus, ValidationResponse

_DEFAULT_BASE_URL = "https://api.emailval.net"
# Identifies this library (and its version) in the server's logs instead of the generic "python-httpx/x.y".
_USER_AGENT       = f"emailval-client/{__version__} python-httpx/{httpx.__version__}"
_MAX_BATCH_SIZE   = 500           # /v1/validate
_JOB_MAX_EMAILS   = 10_000        # POST /v1/jobs
_RESULTS_PAGE     = 1000          # GET /v1/jobs/{id}/results (limit 1-1000)

# The server gives up on a slow mail server after 30 s, so a synchronous request can legitimately
# take a bit over that. 90 s leaves a wide margin (queueing, slow networks) and is still finite.
_DEFAULT_TIMEOUT  = 90.0
_POLL_INTERVAL    = 2.0
# How long validate(finish_unresolved=True) waits for the follow-up job before giving up.
_FINISH_TIMEOUT   = 1800.0


def _chunk(lst: list, size: int) -> Iterator[list]:
    """Split a list into chunks of at most `size` items."""
    for i in range(0, len(lst), size):
        yield lst[i : i + size]


def _job_id(job: "str | Job") -> str:
    return job if isinstance(job, str) else job.job_id


def _detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except Exception:
        return response.text
    detail = body.get("detail", response.text) if isinstance(body, dict) else response.text
    if isinstance(detail, list):    # FastAPI/pydantic validation errors
        detail = "; ".join(str(d.get("msg", d)) if isinstance(d, dict) else str(d) for d in detail)
    return str(detail)


def _raise_for_status(response: httpx.Response, *, jobs: bool = False) -> None:
    code = response.status_code
    if code < 400:
        return
    if code == 401:
        raise AuthenticationError("Invalid or missing API key.")
    if code == 429:
        if jobs:
            raise TooManyJobsError(_detail(response) or "Too many unfinished jobs (max 3). Wait for one to finish.")
        raise RateLimitError("Rate limit exceeded. Slow down and retry.")
    if code == 422:
        if jobs:
            raise InvalidRequestError(_detail(response))
        raise BatchTooLargeError(_detail(response) or "Validation error")
    if code == 402:
        raise InsufficientCreditsError(code, _detail(response))
    if jobs and code == 404:
        raise JobNotFoundError(code, _detail(response))
    if jobs and code == 409:
        raise JobNotFinishedError(code, _detail(response))
    raise APIError(code, _detail(response))


def _validate_payload(emails: list[str], skip_smtp: bool) -> dict:
    payload: dict = {"emails": emails}
    if skip_smtp:
        payload["options"] = {"skip_smtp": True}
    return payload


def _job_payload(emails: list[str], skip_smtp: bool, webhook_url: str | None) -> dict:
    payload = _validate_payload(emails, skip_smtp)
    if webhook_url:
        payload["webhook_url"] = webhook_url
    return payload


def _unresolved_indexes(results: list[EmailResult]) -> list[int]:
    return [i for i, r in enumerate(results) if r.is_unresolved]


def _next_offset(page: dict, offset: int, job_id: str) -> int | None:
    nxt = page.get("next_offset")
    if nxt is not None and nxt <= offset:     # defensive: never loop forever on a misbehaving server
        raise APIError(200, f"job {job_id}: results paging did not advance (next_offset={nxt})")
    return nxt


def _sleep_time(poll_interval: float, deadline: float | None) -> float:
    if deadline is None:
        return poll_interval
    return max(0.0, min(poll_interval, deadline - time.monotonic()))


def _warn_unfinished(count: int, exc: Exception) -> None:
    warnings.warn(
        f"{count} unresolved email(s) could not be finished via an async job ({exc}); "
        f"they keep their inconclusive result (check EmailResult.is_unresolved).",
        EmailvalWarning,
        stacklevel=4,
    )


class EmailValidator:
    """
    Synchronous emailval client.

    Usage::

        from emailval import EmailValidator

        ev = EmailValidator(api_key="your_key")
        results = ev.validate(["user@example.com", "test@mailinator.com"])

        for r in results:
            print(r.email, r.score, r.is_valid)

    Two ways to validate (same wording as the website):

    * **Instant** — :meth:`validate` / :meth:`validate_batch` call ``/v1/validate``: for sign-up
      forms and small batches, about 30 emails or fewer. The answer comes in the same request.
    * **Async jobs** — :meth:`create_job` / :meth:`validate_job`: recommended for lists. Up to 10,000
      emails per job, no request timeout, slow providers (qq.com, 163.com, ...) are retried
      with back-off instead of coming back "unknown".

    :meth:`validate` still accepts any size (it splits into batches of 500) for backward compatibility.
    """

    def __init__(
        self,
        api_key:  str,
        base_url: str  = _DEFAULT_BASE_URL,
        timeout:  float = _DEFAULT_TIMEOUT,
        skip_smtp: bool = False,
        finish_unresolved: bool = False,
    ) -> None:
        self._base_url  = base_url.rstrip("/")
        self._skip_smtp = skip_smtp
        self._finish_unresolved = finish_unresolved
        self._client    = httpx.Client(
            headers={"Authorization": f"Bearer {api_key}", "User-Agent": _USER_AGENT},
            timeout=timeout,
        )

    # ── Instant API (/v1/validate) ────────────────────────────────────────────

    def validate(
        self,
        emails: list[str],
        *,
        skip_smtp: bool | None = None,
        finish_unresolved: bool | None = None,
        job_timeout: float | None = _FINISH_TIMEOUT,
        poll_interval: float = _POLL_INTERVAL,
    ) -> list[EmailResult]:
        """
        Validate a list of email addresses synchronously.

        Best for sign-up forms and small batches (about 30 emails or fewer). For longer
        lists use :meth:`validate_job` / :meth:`create_job` — or pass ``finish_unresolved=True``.

        Args:
            emails:    List of email addresses to validate. Any size — large
                       lists are split into batches of 500 automatically.
            skip_smtp: Override the client-level skip_smtp setting for this
                       call. Skipping SMTP (layers 4-5) is faster but less
                       accurate.
            finish_unresolved:
                       If True, emails the mail server did not answer in time
                       (``result.is_unresolved``, free of charge) are re-submitted as ONE async
                       job and the answers are merged back in the original order. The call then
                       blocks until the job finishes (up to ``job_timeout``). If the job cannot
                       be created or finished, an :class:`EmailvalWarning` is issued and the
                       inconclusive results are returned as they are. Default: the client-level
                       setting (False).
            job_timeout:   Max seconds to wait for that job (None = no limit). Default 1800.
            poll_interval: Seconds between status polls of that job.

        Returns:
            List of :class:`EmailResult` objects, one per input email,
            in the same order as the input list.
        """
        results: list[EmailResult] = []
        for chunk in _chunk(emails, _MAX_BATCH_SIZE):
            resp = self._validate_batch(chunk, skip_smtp=skip_smtp)
            results.extend(resp.results)

        if finish_unresolved if finish_unresolved is not None else self._finish_unresolved:
            self._finish_with_jobs(results, skip_smtp, job_timeout, poll_interval)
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
        (duration_ms, valid_count, invalid_count, unresolved).

        Raises:
            BatchTooLargeError: If the list exceeds 500 emails.
        """
        if len(emails) > _MAX_BATCH_SIZE:
            raise BatchTooLargeError(
                f"Batch size {len(emails)} exceeds maximum {_MAX_BATCH_SIZE}. "
                f"Use validate() to split automatically."
            )
        return self._validate_batch(emails, skip_smtp=skip_smtp)

    # ── Async jobs (/v1/jobs) ─────────────────────────────────────────────────

    def create_job(
        self,
        emails: list[str],
        *,
        skip_smtp: bool | None = None,
        webhook_url: str | None = None,
    ) -> Job:
        """
        Start an async job (up to 10,000 emails) and return immediately.

        Args:
            webhook_url: Optional ``https`` URL that receives a signed POST when the job
                         finishes. The signing secret is in ``job.webhook_signing_secret`` —
                         shown ONCE, store it. Verify with :func:`emailval.verify_webhook`.

        Raises:
            TooManyJobsError:         3 unfinished jobs already (HTTP 429).
            InsufficientCreditsError: free-trial credits do not cover the whole job (HTTP 402).
            InvalidRequestError:      empty or oversized list, bad webhook_url (HTTP 422).
        """
        use_skip = skip_smtp if skip_smtp is not None else self._skip_smtp
        response = self._client.post(
            f"{self._base_url}/v1/jobs", json=_job_payload(emails, use_skip, webhook_url)
        )
        _raise_for_status(response, jobs=True)
        return Job._from_dict(response.json())

    def get_job(self, job: "str | Job") -> JobStatus:
        """Current status / progress of a job. Raises :class:`JobNotFoundError` if unknown."""
        job_id = _job_id(job)
        response = self._client.get(f"{self._base_url}/v1/jobs/{quote(job_id, safe='')}")
        _raise_for_status(response, jobs=True)
        return JobStatus._from_dict(response.json(), job_id)

    def wait_for_job(
        self,
        job: "str | Job",
        *,
        timeout: float | None = None,
        poll_interval: float = _POLL_INTERVAL,
        on_progress: Callable[[JobStatus], None] | None = None,
    ) -> JobStatus:
        """
        Block until the job is ``completed`` and return its final :class:`JobStatus`.

        Args:
            timeout:     Max seconds to wait (None = no limit). On expiry :class:`JobTimeoutError`
                         is raised; the job keeps running on the server.
            on_progress: Called with every polled status (e.g. to drive a progress bar).

        Raises:
            JobFailedError:  the job ended with status ``failed``.
            JobTimeoutError: not finished within ``timeout``.
        """
        job_id = _job_id(job)
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            status = self.get_job(job_id)
            if on_progress is not None:
                on_progress(status)
            if status.status == "completed":
                return status
            if status.status == "failed":
                raise JobFailedError(job_id, status)
            if deadline is not None and time.monotonic() >= deadline:
                raise JobTimeoutError(job_id, timeout)
            time.sleep(_sleep_time(poll_interval, deadline))

    def iter_job_results(
        self, job: "str | Job", *, page_size: int = _RESULTS_PAGE
    ) -> Iterator[EmailResult]:
        """
        Iterate over a job's results in submission order, fetching ``page_size`` (1-1000) at a time.

        Results are available while the job is still running (you then get a partial list).
        """
        job_id = _job_id(job)
        offset: int | None = 0
        while offset is not None:
            response = self._client.get(
                f"{self._base_url}/v1/jobs/{quote(job_id, safe='')}/results",
                params={"offset": offset, "limit": page_size},
            )
            _raise_for_status(response, jobs=True)
            page = response.json()
            for item in page.get("results", []):
                yield EmailResult._from_dict(item)
            offset = _next_offset(page, offset, job_id)

    def job_results(self, job: "str | Job") -> list[EmailResult]:
        """All results of a job as a list, in submission order."""
        return list(self.iter_job_results(job))

    def delete_job(self, job: "str | Job") -> None:
        """
        Erase a finished job's addresses and results immediately (otherwise deleted 24 h after
        it finishes). Raises :class:`JobNotFinishedError` while it is still running.
        """
        response = self._client.delete(f"{self._base_url}/v1/jobs/{quote(_job_id(job), safe='')}")
        _raise_for_status(response, jobs=True)

    def validate_job(
        self,
        emails: list[str],
        *,
        skip_smtp: bool | None = None,
        timeout: float | None = None,
        poll_interval: float = _POLL_INTERVAL,
        on_progress: Callable[[JobStatus], None] | None = None,
        delete_after: bool = True,
    ) -> list[EmailResult]:
        """
        Create a job, wait for it and return the results in input order — the async-job
        equivalent of :meth:`validate`, recommended for lists.

        Args:
            delete_after: Erase the job (addresses + results) from the server once the results
                          are downloaded. Default True.
        """
        job = self.create_job(emails, skip_smtp=skip_smtp)
        self.wait_for_job(job, timeout=timeout, poll_interval=poll_interval, on_progress=on_progress)
        results = self.job_results(job)
        if delete_after:
            try:
                self.delete_job(job)
            except EmailvalError:
                pass
        return results

    # ── Lifecycle ─────────────────────────────────────────────────────────────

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
        response = self._client.post(
            f"{self._base_url}/v1/validate",
            json=_validate_payload(emails, use_skip),
        )
        _raise_for_status(response)
        return ValidationResponse._from_dict(response.json())

    def _finish_with_jobs(
        self,
        results: list[EmailResult],
        skip_smtp: bool | None,
        job_timeout: float | None,
        poll_interval: float,
    ) -> None:
        """Re-run unresolved emails as jobs and merge the answers into `results` in place."""
        pending = _unresolved_indexes(results)
        for idxs in _chunk(pending, _JOB_MAX_EMAILS):
            try:
                fresh = self.validate_job(
                    [results[i].email for i in idxs],
                    skip_smtp=skip_smtp,
                    timeout=job_timeout,
                    poll_interval=poll_interval,
                )
            except EmailvalError as exc:
                _warn_unfinished(len(pending), exc)
                return
            if len(fresh) != len(idxs):
                _warn_unfinished(len(pending), APIError(200, "job returned an unexpected number of results"))
                return
            for i, r in zip(idxs, fresh):
                results[i] = r


class AsyncEmailValidator:
    """
    Async emailval client for use with asyncio / FastAPI / aiohttp apps.

    Same API as :class:`EmailValidator` (instant ``validate`` + async jobs), all awaitable.

    Usage::

        from emailval import AsyncEmailValidator

        async with AsyncEmailValidator(api_key="your_key") as ev:
            results = await ev.validate(["user@example.com"])
            for r in results:
                print(r.email, r.score)

            # lists: async job
            results = await ev.validate_job(big_list)
    """

    def __init__(
        self,
        api_key:   str,
        base_url:  str   = _DEFAULT_BASE_URL,
        timeout:   float = _DEFAULT_TIMEOUT,
        skip_smtp: bool  = False,
        finish_unresolved: bool = False,
    ) -> None:
        self._base_url  = base_url.rstrip("/")
        self._skip_smtp = skip_smtp
        self._finish_unresolved = finish_unresolved
        self._client    = httpx.AsyncClient(
            headers={"Authorization": f"Bearer {api_key}", "User-Agent": _USER_AGENT},
            timeout=timeout,
        )

    # ── Instant API ───────────────────────────────────────────────────────────

    async def validate(
        self,
        emails: list[str],
        *,
        skip_smtp: bool | None = None,
        finish_unresolved: bool | None = None,
        job_timeout: float | None = _FINISH_TIMEOUT,
        poll_interval: float = _POLL_INTERVAL,
    ) -> list[EmailResult]:
        """
        Validate a list of email addresses (splits into batches automatically).

        See :meth:`EmailValidator.validate` for ``finish_unresolved``, ``job_timeout`` and
        ``poll_interval``.
        """
        results: list[EmailResult] = []
        for chunk in _chunk(emails, _MAX_BATCH_SIZE):
            resp = await self._validate_batch(chunk, skip_smtp=skip_smtp)
            results.extend(resp.results)

        if finish_unresolved if finish_unresolved is not None else self._finish_unresolved:
            await self._finish_with_jobs(results, skip_smtp, job_timeout, poll_interval)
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

    # ── Async jobs ────────────────────────────────────────────────────────────

    async def create_job(
        self,
        emails: list[str],
        *,
        skip_smtp: bool | None = None,
        webhook_url: str | None = None,
    ) -> Job:
        """Start an async job (up to 10,000 emails). See :meth:`EmailValidator.create_job`."""
        use_skip = skip_smtp if skip_smtp is not None else self._skip_smtp
        response = await self._client.post(
            f"{self._base_url}/v1/jobs", json=_job_payload(emails, use_skip, webhook_url)
        )
        _raise_for_status(response, jobs=True)
        return Job._from_dict(response.json())

    async def get_job(self, job: "str | Job") -> JobStatus:
        """Current status / progress of a job."""
        job_id = _job_id(job)
        response = await self._client.get(f"{self._base_url}/v1/jobs/{quote(job_id, safe='')}")
        _raise_for_status(response, jobs=True)
        return JobStatus._from_dict(response.json(), job_id)

    async def wait_for_job(
        self,
        job: "str | Job",
        *,
        timeout: float | None = None,
        poll_interval: float = _POLL_INTERVAL,
        on_progress: Callable[[JobStatus], None] | None = None,
    ) -> JobStatus:
        """Wait (without blocking the event loop) until the job is completed. See the sync version."""
        job_id = _job_id(job)
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            status = await self.get_job(job_id)
            if on_progress is not None:
                on_progress(status)
            if status.status == "completed":
                return status
            if status.status == "failed":
                raise JobFailedError(job_id, status)
            if deadline is not None and time.monotonic() >= deadline:
                raise JobTimeoutError(job_id, timeout)
            await asyncio.sleep(_sleep_time(poll_interval, deadline))

    async def iter_job_results(
        self, job: "str | Job", *, page_size: int = _RESULTS_PAGE
    ) -> AsyncIterator[EmailResult]:
        """``async for r in ev.iter_job_results(job)`` — results in submission order."""
        job_id = _job_id(job)
        offset: int | None = 0
        while offset is not None:
            response = await self._client.get(
                f"{self._base_url}/v1/jobs/{quote(job_id, safe='')}/results",
                params={"offset": offset, "limit": page_size},
            )
            _raise_for_status(response, jobs=True)
            page = response.json()
            for item in page.get("results", []):
                yield EmailResult._from_dict(item)
            offset = _next_offset(page, offset, job_id)

    async def job_results(self, job: "str | Job") -> list[EmailResult]:
        """All results of a job as a list, in submission order."""
        return [r async for r in self.iter_job_results(job)]

    async def delete_job(self, job: "str | Job") -> None:
        """Erase a finished job's addresses and results immediately."""
        response = await self._client.delete(f"{self._base_url}/v1/jobs/{quote(_job_id(job), safe='')}")
        _raise_for_status(response, jobs=True)

    async def validate_job(
        self,
        emails: list[str],
        *,
        skip_smtp: bool | None = None,
        timeout: float | None = None,
        poll_interval: float = _POLL_INTERVAL,
        on_progress: Callable[[JobStatus], None] | None = None,
        delete_after: bool = True,
    ) -> list[EmailResult]:
        """Create a job, wait for it and return the results in input order."""
        job = await self.create_job(emails, skip_smtp=skip_smtp)
        await self.wait_for_job(job, timeout=timeout, poll_interval=poll_interval, on_progress=on_progress)
        results = await self.job_results(job)
        if delete_after:
            try:
                await self.delete_job(job)
            except EmailvalError:
                pass
        return results

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    async def close(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "AsyncEmailValidator":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self.close()

    # ── Internal ──────────────────────────────────────────────────────────────

    async def _validate_batch(
        self,
        emails: list[str],
        *,
        skip_smtp: bool | None = None,
    ) -> ValidationResponse:
        use_skip = skip_smtp if skip_smtp is not None else self._skip_smtp
        response = await self._client.post(
            f"{self._base_url}/v1/validate",
            json=_validate_payload(emails, use_skip),
        )
        _raise_for_status(response)
        return ValidationResponse._from_dict(response.json())

    async def _finish_with_jobs(
        self,
        results: list[EmailResult],
        skip_smtp: bool | None,
        job_timeout: float | None,
        poll_interval: float,
    ) -> None:
        pending = _unresolved_indexes(results)
        for idxs in _chunk(pending, _JOB_MAX_EMAILS):
            try:
                fresh = await self.validate_job(
                    [results[i].email for i in idxs],
                    skip_smtp=skip_smtp,
                    timeout=job_timeout,
                    poll_interval=poll_interval,
                )
            except EmailvalError as exc:
                _warn_unfinished(len(pending), exc)
                return
            if len(fresh) != len(idxs):
                _warn_unfinished(len(pending), APIError(200, "job returned an unexpected number of results"))
                return
            for i, r in zip(idxs, fresh):
                results[i] = r
