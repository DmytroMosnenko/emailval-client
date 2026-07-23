"""
emailval-client — Python client for the emailval.net email validation API.

Quickstart::

    from emailval import EmailValidator

    ev = EmailValidator(api_key="your_key")
    results = ev.validate(["user@example.com", "test@mailinator.com"])

    for r in results:
        print(r.email, r.score, r.is_valid)

Docs: https://emailval.net
API:  https://api.emailval.net
"""

from .client import AsyncEmailValidator, EmailValidator
from .exceptions import (
    APIError,
    AuthenticationError,
    BatchTooLargeError,
    EmailvalError,
    RateLimitError,
)
from .models import EmailResult, ValidationResponse

__version__ = "1.0.0"
__all__ = [
    "EmailValidator",
    "AsyncEmailValidator",
    "EmailResult",
    "ValidationResponse",
    "EmailvalError",
    "AuthenticationError",
    "RateLimitError",
    "BatchTooLargeError",
    "APIError",
]
