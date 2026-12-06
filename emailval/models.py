from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# smtp_result values meaning "the mail server did not answer": such emails are NOT billed.
UNRESOLVED_SMTP_RESULTS = frozenset({"inconclusive_timeout", "inconclusive_error"})


@dataclass
class EmailResult:
    """Validation result for a single email address."""

    email:        str
    score:        int           # 0-100 deliverability score
    valid_syntax: bool
    has_mx:       bool | None
    is_disposable:bool | None
    is_catch_all: bool | None
    smtp_result:  str | None    # accepted | rejected | inconclusive_* | skipped
    error:        str | None
    # Added in 1.1.0 (older servers do not send them):
    mx_tls_valid: bool | None = None   # False -> the MX has a self-signed / invalid TLS certificate
    status:       str | None = None    # deliverable | undeliverable | risky | unknown

    @property
    def is_valid(self) -> bool:
        """
        True if the score is >= 60: the mailbox is confirmed (100), the check was inconclusive (75),
        or the provider does not allow reliable mailbox checks (60 — Outlook / Yahoo / iCloud, ...).
        Catch-all (40), disposable (20), rejected (10), no MX (5) and bad syntax (0) are not valid.

        Note: an *unresolved* email (see :attr:`is_unresolved`) scores 75, so it is ``is_valid`` too.
        Check ``is_unresolved`` — or use :attr:`status` — if you need to tell "the mail server did not
        answer" from "confirmed". For a finer verdict than a threshold, use ``status``.
        """
        return self.score >= 60

    @property
    def is_unresolved(self) -> bool:
        """
        True if the mail server did not answer (timeout, throttling, temporary DNS or
        internal error). Such emails are free (not billed) and worth re-checking, ideally
        through an async job. A malformed address is an answer, not unresolved.
        """
        if self.valid_syntax is False:
            return False
        return self.smtp_result in UNRESOLVED_SMTP_RESULTS or bool(self.error)

    @classmethod
    def _from_dict(cls, data: dict) -> "EmailResult":
        # Unknown keys are ignored on purpose: the API only ever adds fields.
        return cls(
            email=        data["email"],
            score=        data["score"],
            valid_syntax= data["valid_syntax"],
            has_mx=       data.get("has_mx"),
            is_disposable=data.get("is_disposable"),
            is_catch_all= data.get("is_catch_all"),
            smtp_result=  data.get("smtp_result"),
            error=        data.get("error"),
            mx_tls_valid= data.get("mx_tls_valid"),
            status=       data.get("status"),
        )

    def __repr__(self) -> str:
        return f"EmailResult(email={self.email!r}, score={self.score}, valid={self.is_valid})"


@dataclass
class ValidationResponse:
    """Full response from a /v1/validate call."""

    results:      list[EmailResult]
    processed:    int
    valid_count:  int
    invalid_count:int
    duration_ms:  int
    # Emails the mail server did not answer within the 30 s server deadline (not billed).
    unresolved:   int = 0

    @classmethod
    def _from_dict(cls, data: dict) -> "ValidationResponse":
        meta = data["meta"]
        return cls(
            results=      [EmailResult._from_dict(r) for r in data["results"]],
            processed=    meta["processed"],
            valid_count=  meta["valid_count"],
            invalid_count=meta["invalid_count"],
            duration_ms=  meta["duration_ms"],
            unresolved=   meta.get("unresolved", 0),
        )

    def valid(self) -> list[EmailResult]:
        """Return only results with score >= 60."""
        return [r for r in self.results if r.is_valid]

    def invalid(self) -> list[EmailResult]:
        """Return only results with score < 60."""
        return [r for r in self.results if not r.is_valid]

    def __repr__(self) -> str:
        return (
            f"ValidationResponse(processed={self.processed}, "
            f"valid={self.valid_count}, invalid={self.invalid_count}, "
            f"unresolved={self.unresolved})"
        )


# ── Async jobs ────────────────────────────────────────────────────────────────

@dataclass
class Job:
    """A newly created async job (response of ``POST /v1/jobs``)."""

    job_id:      str
    status:      str                  # queued
    total:       int
    status_url:  str | None = None
    results_url: str | None = None
    # Only present if a webhook_url was given. Returned ONCE — store it now.
    webhook_signing_secret: str | None = field(default=None, repr=False)

    @classmethod
    def _from_dict(cls, data: dict) -> "Job":
        return cls(
            job_id=      data["job_id"],
            status=      data.get("status", "queued"),
            total=       data.get("total", 0),
            status_url=  data.get("status_url"),
            results_url= data.get("results_url"),
            webhook_signing_secret=data.get("webhook_signing_secret"),
        )


@dataclass
class JobStatus:
    """Progress of a job (response of ``GET /v1/jobs/{id}``)."""

    job_id:     str
    status:     str                   # queued | running | completed | failed
    total:      int
    processed:  int
    unresolved: int = 0
    billed:     int | None = None     # set when finished
    valid_count:                  int | None = None
    results_expire_after_seconds: int | None = None
    webhook_status:               str | None = None   # pending | delivered | failed
    error:      str | None = None
    raw:        dict[str, Any] = field(default_factory=dict, repr=False)   # the full response, for new fields

    @property
    def is_finished(self) -> bool:
        return self.status in ("completed", "failed")

    @classmethod
    def _from_dict(cls, data: dict, job_id: str | None = None) -> "JobStatus":
        webhook = data.get("webhook") or {}
        return cls(
            job_id=     data.get("job_id", job_id or ""),
            status=     data["status"],
            total=      data.get("total", 0),
            processed=  data.get("processed", 0),
            unresolved= data.get("unresolved", 0),
            billed=     data.get("billed"),
            valid_count=data.get("valid_count"),
            results_expire_after_seconds=data.get("results_expire_after_seconds"),
            webhook_status=webhook.get("status") if isinstance(webhook, dict) else None,
            error=      data.get("error"),
            raw=        data,
        )
