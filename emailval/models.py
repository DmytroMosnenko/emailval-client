from dataclasses import dataclass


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

    @property
    def is_valid(self) -> bool:
        """
        True if the email is likely deliverable (score >= 60).

        Score 60 is the threshold because Gmail, Outlook, and Yahoo
        block SMTP verification — their addresses return 60 by design,
        not because the address is invalid.
        """
        return self.score >= 60

    @classmethod
    def _from_dict(cls, data: dict) -> "EmailResult":
        return cls(
            email=        data["email"],
            score=        data["score"],
            valid_syntax= data["valid_syntax"],
            has_mx=       data.get("has_mx"),
            is_disposable=data.get("is_disposable"),
            is_catch_all= data.get("is_catch_all"),
            smtp_result=  data.get("smtp_result"),
            error=        data.get("error"),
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

    @classmethod
    def _from_dict(cls, data: dict) -> "ValidationResponse":
        meta = data["meta"]
        return cls(
            results=      [EmailResult._from_dict(r) for r in data["results"]],
            processed=    meta["processed"],
            valid_count=  meta["valid_count"],
            invalid_count=meta["invalid_count"],
            duration_ms=  meta["duration_ms"],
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
            f"valid={self.valid_count}, invalid={self.invalid_count})"
        )
