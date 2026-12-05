import json

import httpx
import pytest
import respx

from emailval import AsyncEmailValidator, EmailValidator, Job, JobStatus
from emailval.exceptions import (
    APIError, AuthenticationError, InsufficientCreditsError, InvalidRequestError, JobFailedError,
    JobNotFinishedError, JobNotFoundError, JobTimeoutError, RateLimitError, TooManyJobsError,
)

BASE = "https://api.emailval.net"

# ── Fixtures ──────────────────────────────────────────────────────────────────

def _result(email: str, score: int = 100) -> dict:
    return {"email": email, "score": score, "valid_syntax": True, "has_mx": True, "is_disposable": False,
            "is_catch_all": False, "smtp_result": "accepted", "status": "deliverable", "error": None}

def _created(job_id="job_1", total=2, **extra) -> dict:
    return {"job_id": job_id, "status": "queued", "total": total,
            "status_url": f"/v1/jobs/{job_id}", "results_url": f"/v1/jobs/{job_id}/results", **extra}

def _status(status="running", processed=0, total=2, **extra) -> dict:
    return {"status": status, "processed": processed, "total": total, "unresolved": 0, **extra}


# ── create_job ────────────────────────────────────────────────────────────────

@respx.mock
def test_create_job_returns_job():
    route = respx.post(f"{BASE}/v1/jobs").mock(return_value=httpx.Response(202, json=_created()))
    job = EmailValidator(api_key="k").create_job(["a@qq.com", "b@gmail.com"])

    assert isinstance(job, Job)
    assert (job.job_id, job.status, job.total) == ("job_1", "queued", 2)
    assert job.results_url == "/v1/jobs/job_1/results"
    assert job.webhook_signing_secret is None
    assert json.loads(route.calls[0].request.content) == {"emails": ["a@qq.com", "b@gmail.com"]}
    assert route.calls[0].request.headers["Authorization"] == "Bearer k"


@respx.mock
def test_create_job_with_webhook_and_skip_smtp():
    route = respx.post(f"{BASE}/v1/jobs").mock(return_value=httpx.Response(
        202, json=_created(webhook_signing_secret="whsec_abc123")))
    job = EmailValidator(api_key="k").create_job(
        ["a@e.com"], skip_smtp=True, webhook_url="https://example.com/hooks/emailval")

    assert json.loads(route.calls[0].request.content) == {
        "emails": ["a@e.com"], "options": {"skip_smtp": True}, "webhook_url": "https://example.com/hooks/emailval"}
    assert job.webhook_signing_secret == "whsec_abc123"
    assert "whsec_abc123" not in repr(job)            # must not leak into logs / tracebacks


@respx.mock
def test_create_job_uses_client_level_skip_smtp():
    route = respx.post(f"{BASE}/v1/jobs").mock(return_value=httpx.Response(202, json=_created()))
    EmailValidator(api_key="k", skip_smtp=True).create_job(["a@e.com"])
    assert json.loads(route.calls[0].request.content)["options"] == {"skip_smtp": True}


@respx.mock
@pytest.mark.parametrize("status, body, exc", [
    (401, {"detail": "Invalid or inactive API key"}, AuthenticationError),
    (429, {"detail": "3 unfinished jobs"},           TooManyJobsError),
    (402, {"detail": "not enough free credits"},     InsufficientCreditsError),
    (422, {"detail": [{"msg": "emails list must not be empty"}]}, InvalidRequestError),
])
def test_create_job_errors(status, body, exc):
    respx.post(f"{BASE}/v1/jobs").mock(return_value=httpx.Response(status, json=body))
    with pytest.raises(exc):
        EmailValidator(api_key="k").create_job(["a@e.com"])


def test_error_classes_stay_backward_compatible():
    assert issubclass(TooManyJobsError, RateLimitError)       # old `except RateLimitError` still works
    assert issubclass(InsufficientCreditsError, APIError)
    assert issubclass(JobNotFoundError, APIError)


@respx.mock
def test_422_message_is_readable():
    respx.post(f"{BASE}/v1/jobs").mock(return_value=httpx.Response(
        422, json={"detail": [{"msg": "Value error, webhook_url must be https"}]}))
    with pytest.raises(InvalidRequestError, match="webhook_url must be https"):
        EmailValidator(api_key="k").create_job(["a@e.com"], webhook_url="http://x.test")


# ── get_job / wait_for_job ────────────────────────────────────────────────────

@respx.mock
def test_get_job_accepts_id_or_job_and_ignores_unknown_fields():
    respx.get(f"{BASE}/v1/jobs/job_1").mock(return_value=httpx.Response(200, json=_status(
        "completed", 2, billed=2, valid_count=2, results_expire_after_seconds=86400,
        webhook={"status": "delivered"}, shiny_new_field=1)))
    ev = EmailValidator(api_key="k")

    for ref in ("job_1", Job(job_id="job_1", status="queued", total=2)):
        st = ev.get_job(ref)
        assert isinstance(st, JobStatus)
        assert (st.job_id, st.status, st.processed, st.total, st.billed) == ("job_1", "completed", 2, 2, 2)
        assert st.webhook_status == "delivered"
        assert st.is_finished is True
        assert st.raw["shiny_new_field"] == 1


@respx.mock
def test_get_job_unknown_is_not_found():
    respx.get(f"{BASE}/v1/jobs/nope").mock(return_value=httpx.Response(404, json={"detail": "job not found"}))
    with pytest.raises(JobNotFoundError):
        EmailValidator(api_key="k").get_job("nope")


@respx.mock
def test_wait_for_job_polls_until_completed_and_reports_progress():
    respx.get(f"{BASE}/v1/jobs/job_1").mock(side_effect=[
        httpx.Response(200, json=_status("queued", 0)),
        httpx.Response(200, json=_status("running", 1)),
        httpx.Response(200, json=_status("completed", 2, billed=2)),
    ])
    seen = []
    st = EmailValidator(api_key="k").wait_for_job("job_1", poll_interval=0, on_progress=seen.append)

    assert st.status == "completed" and st.billed == 2
    assert [s.status for s in seen] == ["queued", "running", "completed"]


@respx.mock
def test_wait_for_job_failed_raises():
    respx.get(f"{BASE}/v1/jobs/job_1").mock(return_value=httpx.Response(
        200, json=_status("failed", 1, error="gave up")))
    with pytest.raises(JobFailedError) as ei:
        EmailValidator(api_key="k").wait_for_job("job_1", poll_interval=0)
    assert ei.value.job_id == "job_1"
    assert ei.value.status.status == "failed"


@respx.mock
def test_wait_for_job_timeout_raises_and_job_keeps_running():
    respx.get(f"{BASE}/v1/jobs/job_1").mock(return_value=httpx.Response(200, json=_status("running", 1)))
    with pytest.raises(JobTimeoutError, match="job_1"):
        EmailValidator(api_key="k").wait_for_job("job_1", timeout=0, poll_interval=0)


@respx.mock
def test_wait_for_job_tolerates_unlisted_intermediate_status():
    """The Operations doc mentions 'finalizing'; only completed/failed end the wait."""
    respx.get(f"{BASE}/v1/jobs/job_1").mock(side_effect=[
        httpx.Response(200, json=_status("finalizing", 2)),
        httpx.Response(200, json=_status("completed", 2, billed=2)),
    ])
    assert EmailValidator(api_key="k").wait_for_job("job_1", poll_interval=0).status == "completed"


# ── results ───────────────────────────────────────────────────────────────────

@respx.mock
def test_iter_job_results_pages_through_next_offset():
    emails = [f"u{i}@e.com" for i in range(5)]
    seen_params = []

    def handler(request: httpx.Request) -> httpx.Response:
        offset = int(request.url.params["offset"]); limit = int(request.url.params["limit"])
        seen_params.append((offset, limit))
        chunk = emails[offset:offset + limit]
        nxt = offset + limit if offset + limit < len(emails) else None
        return httpx.Response(200, json={"results": [_result(e) for e in chunk], "next_offset": nxt})

    respx.get(f"{BASE}/v1/jobs/job_1/results").mock(side_effect=handler)
    got = [r.email for r in EmailValidator(api_key="k").iter_job_results("job_1", page_size=2)]

    assert got == emails
    assert seen_params == [(0, 2), (2, 2), (4, 2)]


@respx.mock
def test_iter_job_results_default_page_size_is_max():
    route = respx.get(f"{BASE}/v1/jobs/job_1/results").mock(
        return_value=httpx.Response(200, json={"results": [], "next_offset": None}))
    EmailValidator(api_key="k").job_results("job_1")
    assert route.calls[0].request.url.params["limit"] == "1000"


@respx.mock
def test_iter_job_results_stops_on_non_advancing_offset():
    respx.get(f"{BASE}/v1/jobs/job_1/results").mock(return_value=httpx.Response(
        200, json={"results": [_result("a@e.com")], "next_offset": 0}))
    with pytest.raises(APIError, match="did not advance"):
        EmailValidator(api_key="k").job_results("job_1")


@respx.mock
def test_job_results_expired_is_not_found():
    respx.get(f"{BASE}/v1/jobs/job_1/results").mock(return_value=httpx.Response(404, json={"detail": "gone"}))
    with pytest.raises(JobNotFoundError):
        EmailValidator(api_key="k").job_results("job_1")


# ── delete ────────────────────────────────────────────────────────────────────

@respx.mock
def test_delete_job():
    route = respx.delete(f"{BASE}/v1/jobs/job_1").mock(return_value=httpx.Response(200, json={"deleted": True}))
    assert EmailValidator(api_key="k").delete_job("job_1") is None
    assert route.called


@respx.mock
def test_delete_running_job_conflict():
    respx.delete(f"{BASE}/v1/jobs/job_1").mock(return_value=httpx.Response(409, json={"detail": "still running"}))
    with pytest.raises(JobNotFinishedError):
        EmailValidator(api_key="k").delete_job("job_1")


# ── validate_job (create + wait + results + delete) ──────────────────────────

@respx.mock
def test_validate_job_end_to_end():
    emails = ["a@qq.com", "b@gmail.com"]
    respx.post(f"{BASE}/v1/jobs").mock(return_value=httpx.Response(202, json=_created()))
    respx.get(f"{BASE}/v1/jobs/job_1").mock(side_effect=[
        httpx.Response(200, json=_status("running", 1)),
        httpx.Response(200, json=_status("completed", 2, billed=2)),
    ])
    respx.get(f"{BASE}/v1/jobs/job_1/results").mock(return_value=httpx.Response(
        200, json={"results": [_result(e) for e in emails], "next_offset": None}))
    deleted = respx.delete(f"{BASE}/v1/jobs/job_1").mock(return_value=httpx.Response(200))

    results = EmailValidator(api_key="k").validate_job(emails, poll_interval=0)

    assert [r.email for r in results] == emails
    assert deleted.called


@respx.mock
def test_validate_job_keep_on_server_and_ignore_delete_failure():
    respx.post(f"{BASE}/v1/jobs").mock(return_value=httpx.Response(202, json=_created(total=1)))
    respx.get(f"{BASE}/v1/jobs/job_1").mock(return_value=httpx.Response(200, json=_status("completed", 1, total=1)))
    respx.get(f"{BASE}/v1/jobs/job_1/results").mock(return_value=httpx.Response(
        200, json={"results": [_result("a@e.com")], "next_offset": None}))
    deleted = respx.delete(f"{BASE}/v1/jobs/job_1").mock(return_value=httpx.Response(500, text="boom"))
    ev = EmailValidator(api_key="k")

    assert len(ev.validate_job(["a@e.com"], poll_interval=0, delete_after=False)) == 1
    assert not deleted.called
    assert len(ev.validate_job(["a@e.com"], poll_interval=0)) == 1       # delete fails (500) -> results still returned
    assert deleted.called


# ── Async client ──────────────────────────────────────────────────────────────

@pytest.mark.asyncio
@respx.mock
async def test_async_job_lifecycle():
    respx.post(f"{BASE}/v1/jobs").mock(return_value=httpx.Response(202, json=_created(webhook_signing_secret="whsec_x")))
    respx.get(f"{BASE}/v1/jobs/job_1").mock(side_effect=[
        httpx.Response(200, json=_status("running", 1)),
        httpx.Response(200, json=_status("completed", 2, billed=2)),
    ])
    respx.get(f"{BASE}/v1/jobs/job_1/results").mock(return_value=httpx.Response(
        200, json={"results": [_result("a@e.com"), _result("b@e.com")], "next_offset": None}))
    deleted = respx.delete(f"{BASE}/v1/jobs/job_1").mock(return_value=httpx.Response(200))

    async with AsyncEmailValidator(api_key="k") as ev:
        job = await ev.create_job(["a@e.com", "b@e.com"], webhook_url="https://example.com/h")
        assert job.webhook_signing_secret == "whsec_x"
        st = await ev.wait_for_job(job, poll_interval=0)
        assert st.billed == 2
        streamed = [r.email async for r in ev.iter_job_results(job, page_size=500)]
        assert streamed == ["a@e.com", "b@e.com"]
        await ev.delete_job(job)
    assert deleted.called


@pytest.mark.asyncio
@respx.mock
async def test_async_validate_job_and_errors():
    respx.post(f"{BASE}/v1/jobs").mock(side_effect=[
        httpx.Response(429, json={"detail": "max 3"}),
        httpx.Response(202, json=_created(total=1)),
    ])
    respx.get(f"{BASE}/v1/jobs/job_1").mock(return_value=httpx.Response(200, json=_status("completed", 1, total=1)))
    respx.get(f"{BASE}/v1/jobs/job_1/results").mock(return_value=httpx.Response(
        200, json={"results": [_result("a@e.com")], "next_offset": None}))
    respx.delete(f"{BASE}/v1/jobs/job_1").mock(return_value=httpx.Response(200))

    async with AsyncEmailValidator(api_key="k") as ev:
        with pytest.raises(TooManyJobsError):
            await ev.validate_job(["a@e.com"])
        results = await ev.validate_job(["a@e.com"], poll_interval=0)
    assert results[0].email == "a@e.com"


@pytest.mark.asyncio
@respx.mock
async def test_async_wait_timeout_and_failed():
    respx.get(f"{BASE}/v1/jobs/slow").mock(return_value=httpx.Response(200, json=_status("running", 0)))
    respx.get(f"{BASE}/v1/jobs/bad").mock(return_value=httpx.Response(200, json=_status("failed", 0, error="x")))
    async with AsyncEmailValidator(api_key="k") as ev:
        with pytest.raises(JobTimeoutError):
            await ev.wait_for_job("slow", timeout=0, poll_interval=0)
        with pytest.raises(JobFailedError):
            await ev.wait_for_job("bad", poll_interval=0)
