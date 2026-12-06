"""
emailval-client — Python client for the emailval.net email validation API.

Quickstart::

    from emailval import EmailValidator

    ev = EmailValidator(api_key="your_key")
    results = ev.validate(["user@example.com", "test@mailinator.com"])   # instant: small batches

    for r in results:
        print(r.email, r.score, r.is_valid)

    results = ev.validate_job(long_list)                                  # async job: lists

Docs: https://emailval.net
API:  https://api.emailval.net
"""

from .client import AsyncEmailValidator, EmailValidator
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
from ._version import __version__
from .models import EmailResult, Job, JobStatus, ValidationResponse
from .webhooks import verify_webhook

__all__ = [
    "EmailValidator",
    "AsyncEmailValidator",
    "EmailResult",
    "ValidationResponse",
    "Job",
    "JobStatus",
    "verify_webhook",
    "EmailvalError",
    "AuthenticationError",
    "RateLimitError",
    "TooManyJobsError",
    "InvalidRequestError",
    "BatchTooLargeError",
    "APIError",
    "InsufficientCreditsError",
    "JobNotFoundError",
    "JobNotFinishedError",
    "JobFailedError",
    "JobTimeoutError",
    "EmailvalWarning",
]
