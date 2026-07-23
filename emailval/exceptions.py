class EmailvalError(Exception):
    """Base exception for all emailval errors."""


class AuthenticationError(EmailvalError):
    """Invalid or missing API key."""


class RateLimitError(EmailvalError):
    """Too many requests."""


class BatchTooLargeError(EmailvalError):
    """Batch exceeds the 500-email maximum."""


class APIError(EmailvalError):
    """Unexpected error from the emailval API."""

    def __init__(self, status_code: int, message: str) -> None:
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}: {message}")
