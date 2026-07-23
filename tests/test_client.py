import pytest
import respx
import httpx

from emailval import EmailValidator, AsyncEmailValidator, EmailResult, ValidationResponse
from emailval.exceptions import AuthenticationError, BatchTooLargeError, APIError

BASE = "https://api.emailval.net"

# ── Fixtures ──────────────────────────────────────────────────────────────────

def _make_result(email: str, score: int = 100) -> dict:
    return {
        "email":         email,
        "score":         score,
        "valid_syntax":  score > 0,
        "has_mx":        score >= 5 or None,
        "is_disposable": score <= 20,
        "is_catch_all":  None,
        "smtp_result":   "accepted" if score == 100 else "skipped",
        "error":         None,
    }

def _make_response(*emails_and_scores) -> dict:
    results = [_make_result(e, s) for e, s in emails_and_scores]
    valid   = sum(1 for _, s in emails_and_scores if s >= 60)
    return {
        "results": results,
        "meta": {
            "processed":     len(results),
            "valid_count":   valid,
            "invalid_count": len(results) - valid,
            "duration_ms":   42,
        },
    }


# ── Sync client ───────────────────────────────────────────────────────────────

@respx.mock
def test_validate_returns_results():
    respx.post(f"{BASE}/v1/validate").mock(
        return_value=httpx.Response(200, json=_make_response(
            ("user@example.com", 100),
            ("test@mailinator.com", 20),
        ))
    )
    ev = EmailValidator(api_key="test_key")
    results = ev.validate(["user@example.com", "test@mailinator.com"])

    assert len(results) == 2
    assert results[0].email == "user@example.com"
    assert results[0].score == 100
    assert results[0].is_valid is True
    assert results[1].score == 20
    assert results[1].is_valid is False


@respx.mock
def test_validate_splits_large_batches():
    """Lists > 500 should be split into multiple requests."""
    call_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_count
        call_count += 1
        import json
        body = json.loads(request.content)
        return httpx.Response(200, json=_make_response(
            *[(e, 100) for e in body["emails"]]
        ))

    respx.post(f"{BASE}/v1/validate").mock(side_effect=handler)

    ev = EmailValidator(api_key="test_key")
    emails = [f"user{i}@example.com" for i in range(1100)]
    results = ev.validate(emails)

    assert call_count == 3   # 500 + 500 + 100
    assert len(results) == 1100


@respx.mock
def test_authentication_error():
    respx.post(f"{BASE}/v1/validate").mock(
        return_value=httpx.Response(401, json={"detail": "Invalid or inactive API key"})
    )
    ev = EmailValidator(api_key="bad_key")
    with pytest.raises(AuthenticationError):
        ev.validate(["user@example.com"])


def test_batch_too_large_raises():
    ev = EmailValidator(api_key="test_key")
    with pytest.raises(BatchTooLargeError):
        ev.validate_batch([f"u{i}@example.com" for i in range(501)])


@respx.mock
def test_is_valid_threshold():
    """Scores >= 60 are valid (covers Gmail/Outlook inconclusive)."""
    respx.post(f"{BASE}/v1/validate").mock(
        return_value=httpx.Response(200, json=_make_response(
            ("gmail@gmail.com",    60),
            ("disp@mailinator.com", 20),
            ("bad@nowhere.com",     0),
        ))
    )
    ev = EmailValidator(api_key="test_key")
    results = ev.validate(["gmail@gmail.com", "disp@mailinator.com", "bad@nowhere.com"])

    assert results[0].is_valid is True   # 60 = valid (Gmail cap)
    assert results[1].is_valid is False  # 20 = disposable
    assert results[2].is_valid is False  # 0  = invalid


@respx.mock
def test_validate_batch_returns_metadata():
    respx.post(f"{BASE}/v1/validate").mock(
        return_value=httpx.Response(200, json=_make_response(
            ("a@example.com", 100),
            ("b@mailinator.com", 20),
        ))
    )
    ev = EmailValidator(api_key="test_key")
    resp = ev.validate_batch(["a@example.com", "b@mailinator.com"])

    assert isinstance(resp, ValidationResponse)
    assert resp.processed == 2
    assert resp.valid_count == 1
    assert resp.invalid_count == 1
    assert len(resp.valid()) == 1
    assert len(resp.invalid()) == 1


@respx.mock
def test_context_manager():
    respx.post(f"{BASE}/v1/validate").mock(
        return_value=httpx.Response(200, json=_make_response(("u@e.com", 100)))
    )
    with EmailValidator(api_key="test_key") as ev:
        results = ev.validate(["u@e.com"])
    assert len(results) == 1


# ── Async client ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@respx.mock
async def test_async_validate():
    respx.post(f"{BASE}/v1/validate").mock(
        return_value=httpx.Response(200, json=_make_response(
            ("user@example.com", 100),
        ))
    )
    async with AsyncEmailValidator(api_key="test_key") as ev:
        results = await ev.validate(["user@example.com"])

    assert len(results) == 1
    assert results[0].score == 100
    assert results[0].is_valid is True


@pytest.mark.asyncio
@respx.mock
async def test_async_authentication_error():
    respx.post(f"{BASE}/v1/validate").mock(
        return_value=httpx.Response(401, json={"detail": "Invalid API key"})
    )
    async with AsyncEmailValidator(api_key="bad") as ev:
        with pytest.raises(AuthenticationError):
            await ev.validate(["u@e.com"])


# ── Models ────────────────────────────────────────────────────────────────────

def test_email_result_repr():
    r = EmailResult(
        email="u@e.com", score=100, valid_syntax=True,
        has_mx=True, is_disposable=False, is_catch_all=False,
        smtp_result="accepted", error=None,
    )
    assert "u@e.com" in repr(r)
    assert "100" in repr(r)


def test_validation_response_filter_methods():
    results = [
        EmailResult("a@e.com", 100, True, True, False, False, "accepted", None),
        EmailResult("b@e.com",  20, True, True, True,  None,  "skipped",  None),
        EmailResult("c@e.com",   0, False, None, None,  None,  None,      None),
    ]
    resp = ValidationResponse(results=results, processed=3, valid_count=1,
                              invalid_count=2, duration_ms=10)
    assert len(resp.valid())   == 1
    assert len(resp.invalid()) == 2
