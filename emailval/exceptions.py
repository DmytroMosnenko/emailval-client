from __future__ import annotations

from typing import Any


class EmailvalError(Exception):
    """Base exception for all emailval errors."""


class AuthenticationError(EmailvalError):
    """Invalid or missing API key."""


class RateLimitError(EmailvalError):
    """Too many requests."""


class TooManyJobsError(RateLimitError):
    """
    You already have the maximum number of unfinished async jobs (3).

    A subclass of :class:`RateLimitError`, so existing ``except RateLimitError``
    handlers keep working. Wait for a running job to finish and retry.
    """


class InvalidRequestError(EmailvalError):
    """The API rejected the request as invalid (HTTP 422)."""


class BatchTooLargeError(InvalidRequestError):
    """Batch exceeds the maximum size (500 emails for /v1/validate)."""


class APIError(EmailvalError):
    """Unexpected error from the emailval API."""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}: {message}")


class InsufficientCreditsError(APIError):
    """HTTP 402 — a free-trial key does not have enough credits for the whole job."""


class JobNotFoundError(APIError):
    """HTTP 404 — unknown job id, or the job was deleted / its results expired (24 h)."""


class JobNotFinishedError(APIError):
    """HTTP 409 — a job can only be deleted once it has finished."""


class JobFailedError(EmailvalError):
    """
    The job ended with status ``failed`` (the service gave up).

    ``status`` is the last :class:`~emailval.JobStatus`. Results of the
    addresses that were already processed can still be fetched.
    """

    def __init__(self, job_id: str, status: Any = None) -> None:
        self.job_id = job_id
        self.status = status
        detail = getattr(status, "error", None)
        super().__init__(f"Job {job_id} failed" + (f": {detail}" if detail else ""))


class JobTimeoutError(EmailvalError):
    """
    Gave up waiting for a job. The job itself is NOT cancelled — it keeps running on
    the server; fetch it later with ``get_job`` / ``job_results`` (results are kept 24 h).
    """

    def __init__(self, job_id: str, timeout: float | None) -> None:
        self.job_id = job_id
        self.timeout = timeout
        super().__init__(f"Job {job_id} did not finish within {timeout} s (it is still running on the server)")


class EmailvalWarning(UserWarning):
    """Non-fatal problem, e.g. unresolved emails could not be finished via a job."""
