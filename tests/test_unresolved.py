import json
import warnings

import httpx
import pytest
import respx

from emailval import AsyncEmailValidator, EmailResult, EmailValidator, ValidationResponse
from emailval.exceptions import EmailvalWarning
from emailval import client as client_module

BASE = "https://api.emailval.net"

# ── Fixtures ──────────────────────────────────────────────────────────────────

def _result(email: str, score: int = 100, smtp: str = "accepted", **extra) -> dict:
    return {
        "email": email, "score": score, "valid_syntax": True, "has_mx": True,
        "is_disposable": False, "is_catch_all": False, "smtp_result": smtp,
        "mx_tls_valid": None, "status": "deliverable", "error": None, **extra,
    }

def _unresolved(email: str) -> dict:
    return _result(email, score=60, smtp="inconclusive_timeout", status="unknown")

def _validate_response(results: list[dict], unresolved: int = 0) -> dict:
    return {"results": results, "meta": {
        "processed": len(results), "valid_count": len(results), "invalid_count": 0,
        "duration_ms": 30_000, "unresolved": unresolved}}

def _job_routes(final_results: list[dict], job_id: str = "job_1"):
    """Mock the whole job lifecycle: create -> status(running) -> status(completed) -> results -> delete."""
    created = respx.post(f"{BASE}/v1/jobs").mock(return_value=httpx.Response(202, json={
        "job_id": job_id, "status": "queued", "total": len(final_results),
        "status_url": f"/v1/jobs/{job_id}", "results_url": f"/v1/jobs/{job_id}/results"}))
    respx.get(f"{BASE}/v1/jobs/{job_id}").mock(side_effect=[
        httpx.Response(200, json={"status": "running", "processed": 0, "total": len(final_results), "unresolved": 0}),
        httpx.Response(200, json={"status": "completed", "processed": len(final_results),
                                  "total": len(final_results), "unresolved": 0, "billed": len(final_results)}),
    ])
    respx.get(f"{BASE}/v1/jobs/{job_id}/results").mock(
        return_value=httpx.Response(200, json={"results": final_results, "next_offset": None}))
    deleted = respx.delete(f"{BASE}/v1/jobs/{job_id}").mock(return_value=httpx.Response(200, json={}))
    return created, deleted


# ── Models: new fields, tolerance ─────────────────────────────────────────────

@respx.mock
def test_validate_batch_exposes_meta_unresolved():
    respx.post(f"{BASE}/v1/validate").mock(return_value=httpx.Response(
        200, json=_validate_response([_result("a@e.com"), _unresolved("b@qq.com")], unresolved=1)))
    resp = EmailValidator(api_key="k").validate_batch(["a@e.com", "b@qq.com"])

    assert resp.unresolved == 1
    assert resp.results[1].is_unresolved is True
    assert resp.results[0].is_unresolved is False


@respx.mock
def test_unknown_fields_are_ignored():
    """The API only adds fields — the client must not break on ones it does not know."""
    body = _validate_response([_result("a@e.com", brand_new_field={"x": 1})])
    body["meta"]["another_new_meta"] = 7
    body["top_level_new"] = "?"
    respx.post(f"{BASE}/v1/validate").mock(return_value=httpx.Response(200, json=body))
    resp = EmailValidator(api_key="k").validate_batch(["a@e.com"])

    assert resp.results[0].email == "a@e.com"
    assert resp.results[0].status == "deliverable"
    assert resp.processed == 1


def test_old_server_response_without_new_fields():
    """No meta.unresolved / status / mx_tls_valid (older API) still parses."""
    resp = ValidationResponse._from_dict({
        "results": [{"email": "a@e.com", "score": 100, "valid_syntax": True}],
        "meta": {"processed": 1, "valid_count": 1, "invalid_count": 0, "duration_ms": 5}})
    assert resp.unresolved == 0
    assert resp.results[0].status is None
    assert resp.results[0].is_unresolved is False


@pytest.mark.parametrize("smtp, error, syntax, expected", [
    ("inconclusive_timeout",           None,       True,  True),
    ("inconclusive_error",             None,       True,  True),
    ("accepted",                       "dns temp", True,  True),    # temporary DNS / internal error
    ("inconclusive_provider_blocked",  None,       True,  False),   # billed: other layers answered
    ("accepted",                       None,       True,  False),
    ("skipped",                        None,       True,  False),
    (None,                             "bad",      False, False),   # malformed address IS an answer
])
def test_is_unresolved(smtp, error, syntax, expected):
    r = EmailResult("a@e.com", 0, syntax, None, None, None, smtp, error)
    assert r.is_unresolved is expected


def test_default_timeout_is_above_server_deadline():
    ev = EmailValidator(api_key="k")
    assert ev._client.timeout.read > 30
    assert EmailValidator(api_key="k", timeout=5.0)._client.timeout.read == 5.0


@pytest.mark.asyncio
async def test_async_default_timeout_is_above_server_deadline():
    async with AsyncEmailValidator(api_key="k") as ev:
        assert ev._client.timeout.read > 30


# ── validate(finish_unresolved=True) ──────────────────────────────────────────

@respx.mock
def test_default_validate_never_touches_jobs():
    jobs = respx.post(f"{BASE}/v1/jobs").mock(return_value=httpx.Response(500))
    respx.post(f"{BASE}/v1/validate").mock(return_value=httpx.Response(
        200, json=_validate_response([_unresolved("a@qq.com")], unresolved=1)))
    results = EmailValidator(api_key="k").validate(["a@qq.com"])

    assert results[0].is_unresolved is True
    assert not jobs.called


@respx.mock
def test_finish_unresolved_merges_in_original_order():
    sent = ["a@e.com", "b@qq.com", "c@e.com", "d@qq.com"]
    respx.post(f"{BASE}/v1/validate").mock(return_value=httpx.Response(200, json=_validate_response([
        _result("a@e.com"), _unresolved("b@qq.com"), _result("c@e.com", 20, "skipped"), _unresolved("d@qq.com"),
    ], unresolved=2)))
    created, deleted = _job_routes([_result("b@qq.com", 100), _result("d@qq.com", 0, "rejected", status="undeliverable")])

    results = EmailValidator(api_key="k").validate(sent, finish_unresolved=True, poll_interval=0)

    assert [r.email for r in results] == sent
    assert [r.score for r in results] == [100, 100, 20, 0]          # b and d replaced, a and c untouched
    assert not any(r.is_unresolved for r in results)
    # only the unresolved addresses went into the job
    assert json.loads(created.calls[0].request.content)["emails"] == ["b@qq.com", "d@qq.com"]
    assert deleted.called                                             # addresses erased after download


@respx.mock
def test_finish_unresolved_passes_skip_smtp_to_job():
    respx.post(f"{BASE}/v1/validate").mock(return_value=httpx.Response(
        200, json=_validate_response([_unresolved("a@qq.com")], unresolved=1)))
    created, _ = _job_routes([_result("a@qq.com", 60, "skipped")])
    EmailValidator(api_key="k", skip_smtp=True).validate(["a@qq.com"], finish_unresolved=True, poll_interval=0)

    assert json.loads(created.calls[0].request.content)["options"] == {"skip_smtp": True}


@respx.mock
def test_finish_unresolved_client_level_default_and_per_call_override():
    respx.post(f"{BASE}/v1/validate").mock(return_value=httpx.Response(
        200, json=_validate_response([_unresolved("a@qq.com")], unresolved=1)))
    created, _ = _job_routes([_result("a@qq.com")])
    ev = EmailValidator(api_key="k", finish_unresolved=True)

    ev.validate(["a@qq.com"], finish_unresolved=False)
    assert not created.called
    ev.validate(["a@qq.com"], poll_interval=0)
    assert created.called


@respx.mock
def test_finish_unresolved_nothing_to_do_creates_no_job():
    respx.post(f"{BASE}/v1/validate").mock(return_value=httpx.Response(
        200, json=_validate_response([_result("a@e.com")])))
    jobs = respx.post(f"{BASE}/v1/jobs").mock(return_value=httpx.Response(500))
    EmailValidator(api_key="k").validate(["a@e.com"], finish_unresolved=True)
    assert not jobs.called


@respx.mock
def test_finish_unresolved_job_refused_warns_and_keeps_results():
    respx.post(f"{BASE}/v1/validate").mock(return_value=httpx.Response(
        200, json=_validate_response([_result("a@e.com"), _unresolved("b@qq.com")], unresolved=1)))
    respx.post(f"{BASE}/v1/jobs").mock(return_value=httpx.Response(429, json={"detail": "max 3 unfinished jobs"}))

    with pytest.warns(EmailvalWarning, match="unresolved"):
        results = EmailValidator(api_key="k").validate(["a@e.com", "b@qq.com"], finish_unresolved=True)

    assert [r.email for r in results] == ["a@e.com", "b@qq.com"]
    assert results[1].is_unresolved is True          # still flagged, nothing lost


@respx.mock
def test_finish_unresolved_timeout_warns_and_does_not_delete_job():
    respx.post(f"{BASE}/v1/validate").mock(return_value=httpx.Response(
        200, json=_validate_response([_unresolved("b@qq.com")], unresolved=1)))
    respx.post(f"{BASE}/v1/jobs").mock(return_value=httpx.Response(202, json={
        "job_id": "job_9", "status": "queued", "total": 1}))
    respx.get(f"{BASE}/v1/jobs/job_9").mock(return_value=httpx.Response(
        200, json={"status": "running", "processed": 0, "total": 1, "unresolved": 0}))
    deleted = respx.delete(f"{BASE}/v1/jobs/job_9").mock(return_value=httpx.Response(200))

    with pytest.warns(EmailvalWarning, match="job_9"):
        results = EmailValidator(api_key="k").validate(
            ["b@qq.com"], finish_unresolved=True, job_timeout=0, poll_interval=0)

    assert results[0].is_unresolved is True
    assert not deleted.called                         # still running on the server: do not touch it


@respx.mock
def test_finish_unresolved_splits_into_several_jobs(monkeypatch):
    monkeypatch.setattr(client_module, "_JOB_MAX_EMAILS", 2)
    emails = [f"u{i}@qq.com" for i in range(3)]
    respx.post(f"{BASE}/v1/validate").mock(return_value=httpx.Response(
        200, json=_validate_response([_unresolved(e) for e in emails], unresolved=3)))

    bodies = []
    def create(request):
        bodies.append(json.loads(request.content)["emails"])
        return httpx.Response(202, json={"job_id": f"job_{len(bodies)}", "status": "queued", "total": len(bodies[-1])})
    respx.post(f"{BASE}/v1/jobs").mock(side_effect=create)
    for n, size in ((1, 2), (2, 1)):
        respx.get(f"{BASE}/v1/jobs/job_{n}").mock(return_value=httpx.Response(
            200, json={"status": "completed", "processed": size, "total": size}))
        respx.get(f"{BASE}/v1/jobs/job_{n}/results").mock(side_effect=lambda r, n=n: httpx.Response(
            200, json={"results": [_result(e) for e in bodies[n - 1]], "next_offset": None}))
        respx.delete(f"{BASE}/v1/jobs/job_{n}").mock(return_value=httpx.Response(200))

    results = EmailValidator(api_key="k").validate(emails, finish_unresolved=True, poll_interval=0)

    assert bodies == [emails[:2], emails[2:]]
    assert [r.email for r in results] == emails
    assert not any(r.is_unresolved for r in results)


@pytest.mark.asyncio
@respx.mock
async def test_async_finish_unresolved_merges_in_original_order():
    respx.post(f"{BASE}/v1/validate").mock(return_value=httpx.Response(200, json=_validate_response([
        _unresolved("a@qq.com"), _result("b@e.com", 20, "skipped")], unresolved=1)))
    _job_routes([_result("a@qq.com", 100)])

    async with AsyncEmailValidator(api_key="k") as ev:
        results = await ev.validate(["a@qq.com", "b@e.com"], finish_unresolved=True, poll_interval=0)

    assert [(r.email, r.score) for r in results] == [("a@qq.com", 100), ("b@e.com", 20)]


@pytest.mark.asyncio
@respx.mock
async def test_async_finish_unresolved_failure_warns():
    respx.post(f"{BASE}/v1/validate").mock(return_value=httpx.Response(
        200, json=_validate_response([_unresolved("a@qq.com")], unresolved=1)))
    respx.post(f"{BASE}/v1/jobs").mock(return_value=httpx.Response(402, json={"detail": "not enough credits"}))

    async with AsyncEmailValidator(api_key="k") as ev:
        with pytest.warns(EmailvalWarning):
            results = await ev.validate(["a@qq.com"], finish_unresolved=True)
    assert results[0].is_unresolved is True
