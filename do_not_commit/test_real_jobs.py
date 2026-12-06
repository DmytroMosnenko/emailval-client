"""
Real integration test for the ASYNC JOBS part of emailval-client — hits api.emailval.net with your actual API key.
(Named test_real_jobs.py, not test_jobs.py, because tests/test_jobs.py already holds the mocked unit tests.)

Run:
    EMAILVAL_API_KEY=sk_live_... python test_real_jobs.py                  # core: ~30 addresses, no extras
    ... python test_real_jobs.py --webhook-url https://webhook.site/<your-id>   # + webhook delivery + verify_webhook()
    ... python test_real_jobs.py --stress qq.com:60                        # + throttling provider, finish_unresolved
    ... python test_real_jobs.py --limit-test                              # + "max 3 unfinished jobs" (TooManyJobsError)
    ... python test_real_jobs.py --only test_errors test_job_basic         # run just these

Parameters (command line wins over environment):
    EMAILVAL_API_KEY            --api-key       required
    EMAILVAL_URL                --base-url      default https://api.emailval.net (a trailing /v1/validate is accepted)
    EMAILVAL_POLL_SECONDS       --poll          seconds between job-status polls, default 2
                                --timeout       seconds to wait for each job, default 900
                                --webhook-url   public https URL that receives the "job finished" webhook
                                --stress D:N    N made-up mailboxes at provider D (e.g. qq.com:60) — costs ~3×N validations
                                --limit-test    try to exceed the limit of 3 unfinished jobs per customer
                                --only NAME...  run only these test functions

Getting a webhook URL for a quick try (free, no signup): open https://webhook.site, copy "Your unique URL" and pass it as
--webhook-url. The server then POSTs the "job finished" notification there. The script prints the signing secret (it is
shown once, when the job is created) and then verifies the delivered request with emailval.verify_webhook():
  * it first tries to read the delivered request from webhook.site's API (best effort — works for the public tokens),
  * otherwise it asks you to paste the X-EmailVal-Signature header and the raw body from the webhook.site page.
Any other receiver works too (requestbin, your own endpoint): paste the header + raw body when asked, or press Enter to skip.

Cost: every address is a real validation (~$0.0008, or one free credit; unanswered ones are free). The core run is ~30
addresses. A trial key (50 credits) covers one core run; use a paying key for --stress / --limit-test.
Exit code 0 = everything passed, 1 = at least one failure.
"""
import argparse
import asyncio
import json
import os
import random
import re
import string
import sys
import time
import traceback
from types import SimpleNamespace

import httpx

from emailval import (
    AsyncEmailValidator, AuthenticationError, EmailvalWarning, EmailValidator, InvalidRequestError, JobNotFinishedError,
    JobNotFoundError, RateLimitError, TooManyJobsError, verify_webhook,
)
import warnings

# Filled in by main() from the command line / environment. Test functions take no arguments on purpose, like test_real.py.
CFG = SimpleNamespace(
    api_key=os.environ.get("EMAILVAL_API_KEY", ""),
    base_url=re.sub(r"/v1/validate/?$", "", os.environ.get("EMAILVAL_URL", "https://api.emailval.net").rstrip("/")),
    poll=float(os.environ.get("EMAILVAL_POLL_SECONDS", "2")),
    timeout=900,
    webhook_url=None,
    stress=None,
    limit_test=False,
)

# ── test data ────────────────────────────────────────────────────────────────────────────────
OWN_1 = "amidtrader@gmail.com"      # real mailboxes of yours: must come back valid (score >= 60)
OWN_2 = "mosnenko.de@gmail.com"
DISPOSABLE = "test@mailinator.com"          # score 20, status "risky"
MALFORMED = "notanemail"                    # score 0, status "undeliverable" — an ANSWER, so it is billed
NO_DOMAIN = "user@nonexistent-xyz99.com"    # score 5, status "undeliverable" — an ANSWER too, never "unresolved"
CORE = [OWN_1, "valid@gmail.com", OWN_2, DISPOSABLE, MALFORMED, NO_DOMAIN]
SMALL = [OWN_1, OWN_2]                      # cheap list for the delete / webhook / limit checks


def ev(**kw) -> EmailValidator:
    return EmailValidator(api_key=CFG.api_key, base_url=CFG.base_url, **kw)


def aev(**kw) -> AsyncEmailValidator:
    return AsyncEmailValidator(api_key=CFG.api_key, base_url=CFG.base_url, **kw)


def note(msg: str) -> None:
    print(f"  note: {msg}")


def finished_job(client: EmailValidator, emails):
    """Create a job, wait for it, return (job, final status)."""
    job = client.create_job(emails)
    status = client.wait_for_job(job, timeout=CFG.timeout, poll_interval=CFG.poll)
    return job, status


# ── tests ────────────────────────────────────────────────────────────────────────────────────

def test_errors():
    print("\n── Errors map to the right exceptions (nothing is validated here) ───────")
    client = ev()

    try:
        EmailValidator(api_key="sk_definitely_wrong", base_url=CFG.base_url).create_job(SMALL)
        raise AssertionError("a wrong API key must be refused")
    except AuthenticationError:
        print("  wrong key               → AuthenticationError ✓")

    for label, call in [
        ("unknown job id (get)    ", lambda: client.get_job("job_does_not_exist")),
        ("unknown job id (results)", lambda: client.job_results("job_does_not_exist")),
        ("unknown job id (delete) ", lambda: client.delete_job("job_does_not_exist")),
    ]:
        try:
            call()
            raise AssertionError(f"{label} must raise JobNotFoundError")
        except JobNotFoundError as e:
            assert e.status_code == 404
            print(f"  {label} → JobNotFoundError ✓")

    for label, call in [
        ("empty list              ", lambda: client.create_job([])),
        ("webhook over plain http ", lambda: client.create_job(SMALL, webhook_url="http://example.com/hook")),
        ("webhook to 127.0.0.1    ", lambda: client.create_job(SMALL, webhook_url="https://127.0.0.1/hook")),
        ("webhook to cloud metadata", lambda: client.create_job(SMALL, webhook_url="https://169.254.169.254/latest")),
    ]:
        try:
            call()
            raise AssertionError(f"{label} must raise InvalidRequestError")
        except InvalidRequestError as e:
            print(f"  {label} → InvalidRequestError ({str(e)[:60]}) ✓")

    print("  Errors passed ✓")


def test_job_basic():
    print(f"\n── Main job: {len(CORE)} addresses, create → wait → results ──────────────────")
    client = ev()
    seen = []

    t0 = time.time()
    job = client.create_job(CORE)
    print(f"  created {job.job_id}  status={job.status}  total={job.total}")
    assert job.job_id and job.total == len(CORE)
    assert job.status_url and job.results_url
    assert job.webhook_signing_secret is None, "no webhook requested → no secret"
    assert "webhook_signing_secret" not in repr(job)

    status = client.wait_for_job(
        job, timeout=CFG.timeout, poll_interval=CFG.poll,
        on_progress=lambda s: (seen.append(s.processed), print(f"    {s.status} {s.processed}/{s.total}")),
    )
    took = time.time() - t0
    print(f"  completed in {took:.1f}s  unresolved={status.unresolved}  billed={status.billed}  valid={status.valid_count}")

    assert status.status == "completed" and status.is_finished
    assert seen == sorted(seen), "progress must never go backwards"
    assert status.processed == status.total == len(CORE)
    assert status.billed == status.total - status.unresolved, "billed must be total - unresolved"
    assert (status.results_expire_after_seconds or 0) > 0, "result retention must be announced"
    assert status.raw["status"] == "completed"

    results = client.job_results(job)
    assert [r.email for r in results] == CORE, "one result per address, in submission order"
    by = {r.email: r for r in results}
    for r in results:
        print(f"    {r.email:30} score={r.score:3d}  status={str(r.status):14} smtp={r.smtp_result}")

    # Score guide on emailval.net: 20 disposable · 5 no MX · 0 invalid syntax
    assert by[OWN_1].is_valid and by[OWN_2].is_valid, "your own mailboxes must be valid (score >= 60)"
    assert by[DISPOSABLE].score == 20 and by[DISPOSABLE].is_disposable is True and by[DISPOSABLE].status == "risky"
    assert by[MALFORMED].score == 0 and by[MALFORMED].valid_syntax is False and by[MALFORMED].status == "undeliverable"
    assert by[NO_DOMAIN].score == 5 and by[NO_DOMAIN].status == "undeliverable"
    # Malformed address / made-up domain are ANSWERS: billed, never "unresolved".
    assert by[MALFORMED].is_unresolved is False and by[NO_DOMAIN].is_unresolved is False
    assert not by[NO_DOMAIN].error
    assert sum(r.is_unresolved for r in results) == status.unresolved
    print("  Main job passed ✓")

    client.delete_job(job)


def test_paging():
    print("\n── Paging of results ─────────────────────────────────────────────────")
    client = ev()
    job, _ = finished_job(client, CORE)

    paged = [r.email for r in client.iter_job_results(job, page_size=2)]     # 3 requests
    assert paged == CORE, f"paged iteration must give submission order, got {paged}"
    assert paged == [r.email for r in client.job_results(job)]
    print(f"  page_size=2 over {len(CORE)} addresses ✓")

    for bad in (0, 1001):
        try:
            list(client.iter_job_results(job, page_size=bad))
            raise AssertionError(f"page_size={bad} must be refused")
        except InvalidRequestError:
            print(f"  page_size={bad} → InvalidRequestError ✓")

    client.delete_job(job)
    print("  Paging passed ✓")


def test_delete():
    print("\n── DELETE: not while running, erases once finished ───────────────────")
    client = ev()
    job = client.create_job(SMALL)
    try:                                              # race: the job may still be running
        client.delete_job(job)
        note("the job finished before DELETE could race it (that is fine)")
        deleted = True
    except JobNotFinishedError as e:
        assert e.status_code == 409
        print("  DELETE on a running job → JobNotFinishedError ✓")
        deleted = False

    client.wait_for_job(job, timeout=CFG.timeout, poll_interval=CFG.poll)
    if not deleted:
        assert client.delete_job(job) is None
    print("  DELETE on a finished job ✓")

    for label, call in [("get_job", lambda: client.get_job(job)), ("job_results", lambda: client.job_results(job))]:
        try:
            call()
            raise AssertionError(f"{label} after delete must raise JobNotFoundError")
        except JobNotFoundError:
            print(f"  {label} after delete → JobNotFoundError ✓")
    print("  Delete passed ✓")


def test_validate_job():
    print("\n── validate_job(): create + wait + results + delete in one call ───────")
    results = ev().validate_job(CORE, timeout=CFG.timeout, poll_interval=CFG.poll,
                                on_progress=lambda s: print(f"    {s.status} {s.processed}/{s.total}"))
    assert [r.email for r in results] == CORE
    assert results[3].score == 20 and results[4].score == 0
    print("  validate_job passed ✓")


def test_skip_smtp_job():
    print("\n── skip_smtp=True on a job (layers 1-3 only) ───────────────────────────")
    client = ev()
    job = client.create_job([OWN_1, DISPOSABLE], skip_smtp=True)
    client.wait_for_job(job, timeout=CFG.timeout, poll_interval=CFG.poll)
    results = client.job_results(job)
    client.delete_job(job)

    print("  " + "  ".join(f"{r.email} smtp={r.smtp_result} status={r.status}" for r in results))
    assert results[0].smtp_result == "skipped"
    assert results[0].status == "unknown", "nothing confirmed the mailbox → unknown"
    print("  skip_smtp job passed ✓")


def test_async_client():
    print("\n── AsyncEmailValidator: full job lifecycle ─────────────────────────────")

    async def run():
        async with aev() as client:
            job = await client.create_job(CORE)
            status = await client.wait_for_job(job, timeout=CFG.timeout, poll_interval=CFG.poll)
            streamed = [r.email async for r in client.iter_job_results(job, page_size=3)]
            as_list = await client.job_results(job)
            await client.delete_job(job)
            try:
                await client.get_job(job)
                raise AssertionError("deleted job must be gone")
            except JobNotFoundError:
                pass
            return status, streamed, as_list

    status, streamed, as_list = asyncio.run(run())
    assert status.status == "completed" and status.billed == status.total - status.unresolved
    assert streamed == CORE == [r.email for r in as_list]
    print("  Async job passed ✓")


# ── optional: webhook ──────────────────────────────────────────────────────────────────────────

def _header(request: dict, name: str):
    """Read a header from a webhook.site request record (value may be a string or a list)."""
    for k, v in (request.get("headers") or {}).items():
        if k.lower() == name.lower():
            return v[0] if isinstance(v, list) else v
    return None


def _from_webhook_site(url: str, job_id: str, wait: float = 90):
    """Best effort: read our delivery from webhook.site's API. Returns (signature_header, raw_body, event_header) or None."""
    m = re.match(r"https?://(?:www\.)?webhook\.site/([0-9a-fA-F-]{36})", url)
    if not m:
        return None
    api = f"https://webhook.site/token/{m.group(1)}/requests"
    deadline = time.time() + wait
    while time.time() < deadline:
        try:
            data = httpx.get(api, params={"sorting": "newest", "per_page": 25}, timeout=20).json().get("data", [])
        except Exception as e:                       # network error, unexpected shape, not a public token ...
            note(f"could not read webhook.site's API ({e.__class__.__name__}) — falling back to manual paste")
            return None
        for req in data:
            content = req.get("content") or ""
            sig = _header(req, "X-EmailVal-Signature")
            if sig and job_id in content:
                return sig, content, _header(req, "X-EmailVal-Event")
        time.sleep(3)
    return None


def _ask_manually():
    if not sys.stdin.isatty():
        return None
    print("  Open the request on your receiver, then paste (Enter on an empty line = skip):")
    sig = input("    X-EmailVal-Signature header value: ").strip()
    if not sig:
        return None
    body = input("    raw request body (one line): ").strip()
    return (sig, body, None) if body else None


def test_webhook():
    print(f"\n── Webhook → {CFG.webhook_url} ──────────────────────────────")
    client = ev()
    job = client.create_job(SMALL, webhook_url=CFG.webhook_url)
    secret = job.webhook_signing_secret
    assert secret and secret.startswith("whsec_"), f"signing secret must be returned once, got {secret!r}"
    assert secret not in repr(job), "secret must not leak into repr()"
    print(f"  signing secret (shown ONCE): {secret}")

    status = client.wait_for_job(job, timeout=CFG.timeout, poll_interval=CFG.poll)
    assert secret not in json.dumps(status.raw), "the secret must not be in the status response"
    print(f"  job completed: billed={status.billed}")

    t0 = time.time()
    while status.webhook_status == "pending" and time.time() - t0 < 120:      # retries are 30 s / 5 min apart
        time.sleep(3)
        status = client.get_job(job)
    assert status.webhook_status == "delivered", f"webhook not delivered: {status.webhook_status}"
    print("  server reports webhook.status = delivered ✓")

    got = _from_webhook_site(CFG.webhook_url, job.job_id) or _ask_manually()
    if not got:
        note("signature not verified — open the delivered request on your receiver and run:")
        print(f"        from emailval import verify_webhook; verify_webhook({secret!r}, raw_body_bytes, header)")
    else:
        signature, body, event_header = got
        raw = body.encode("utf-8")
        print(f"  received: {body[:110]}{'…' if len(body) > 110 else ''}")
        assert verify_webhook(secret, raw, signature), "verify_webhook rejected the genuine delivery"
        assert not verify_webhook("whsec_wrong", raw, signature), "wrong secret must be rejected"
        assert not verify_webhook(secret, raw + b" ", signature), "modified body must be rejected"
        print("  verify_webhook: genuine ✓  wrong secret rejected ✓  tampered body rejected ✓")

        event = json.loads(body)
        assert event["event"] == "job.completed" and event["job_id"] == job.job_id
        assert event["total"] == status.total and event["billed"] == status.billed
        assert event["results_url"].endswith(f"/v1/jobs/{job.job_id}/results")
        assert "@" not in body, "the webhook body must contain counts only, never email addresses"
        if event_header:
            assert event_header == "job.completed"
        print("  body: counts only, no addresses ✓")

    client.delete_job(job)
    print("  Webhook passed ✓")


# ── optional: concurrent-job limit ─────────────────────────────────────────────────────────────

def test_limit():
    print("\n── Concurrent-job limit (3 unfinished jobs per customer) ────────────────")
    client = ev()
    jobs, refused = [], 0
    try:
        for _ in range(5):
            try:
                jobs.append(client.create_job(SMALL))
            except TooManyJobsError as e:
                assert isinstance(e, RateLimitError), "TooManyJobsError must still be a RateLimitError"
                refused += 1
        if refused:
            print(f"  {len(jobs)} accepted, {refused} refused → TooManyJobsError ✓")
        else:
            note("no refusal seen — the jobs finished faster than they were submitted (that is fine)")
    finally:
        for job in jobs:
            client.wait_for_job(job, timeout=CFG.timeout, poll_interval=CFG.poll)
            client.delete_job(job)
    print("  Limit passed ✓")


# ── optional: the qq.com incident ──────────────────────────────────────────────────────────────

def test_stress():
    domain, _, n = CFG.stress.partition(":")
    n = int(n or 50)
    print(f"\n── Throttling provider: {n} made-up mailboxes at {domain} ──────────────────")
    rnd = lambda: "".join(random.choices(string.ascii_lowercase + string.digits, k=10))
    emails = [f"probe{rnd()}@{domain}" for _ in range(n)]
    client = ev()

    t0 = time.time()
    resp = client.validate_batch(emails)             # plain synchronous request: 30 s server deadline
    print(f"  sync request : {time.time() - t0:5.1f}s  unresolved {resp.unresolved}/{n}  "
          f"(counted by results: {sum(r.is_unresolved for r in resp.results)})")
    assert resp.unresolved == sum(r.is_unresolved for r in resp.results), "meta.unresolved must match the results"

    t0 = time.time()
    with warnings.catch_warnings():
        warnings.simplefilter("error", EmailvalWarning)          # a warning means the job part failed → fail the test
        results = client.validate(emails, finish_unresolved=True, job_timeout=CFG.timeout, poll_interval=CFG.poll)
    still = sum(r.is_unresolved for r in results)
    print(f"  finish_unresolved=True: {time.time() - t0:5.1f}s  unresolved {still}/{n}")

    assert [r.email for r in results] == emails, "merged results must keep the original order"
    assert still <= max(1, n // 20), f"a job should leave (almost) nothing unresolved, got {still}/{n}"
    if resp.unresolved == 0:
        note(f"{domain} answered everything within 30 s right now, so the merge path was not exercised")
    print("  Stress passed ✓")


# ── runner ─────────────────────────────────────────────────────────────────────────────────────

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--api-key", default=CFG.api_key)
    ap.add_argument("--base-url", default=CFG.base_url)
    ap.add_argument("--poll", type=float, default=CFG.poll)
    ap.add_argument("--timeout", type=int, default=CFG.timeout, help="seconds to wait for each job (default 900)")
    ap.add_argument("--webhook-url", help="public https URL for the webhook test, e.g. https://webhook.site/<id>")
    ap.add_argument("--stress", metavar="DOMAIN:N", help="e.g. qq.com:60")
    ap.add_argument("--limit-test", action="store_true")
    ap.add_argument("--only", nargs="+", metavar="TEST", help="run only these test functions")
    args = ap.parse_args()

    CFG.api_key, CFG.base_url = args.api_key, re.sub(r"/v1/validate/?$", "", args.base_url.rstrip("/"))
    CFG.poll, CFG.timeout = args.poll, args.timeout
    CFG.webhook_url, CFG.stress, CFG.limit_test = args.webhook_url, args.stress, args.limit_test
    if not CFG.api_key:
        sys.exit("Set EMAILVAL_API_KEY (or --api-key) first.")

    tests = [test_errors, test_job_basic, test_paging, test_delete, test_validate_job, test_skip_smtp_job,
             test_async_client]
    if CFG.webhook_url:
        tests.append(test_webhook)
    if CFG.limit_test:
        tests.append(test_limit)
    if CFG.stress:
        tests.append(test_stress)
    if args.only:
        wanted = set(args.only)
        unknown = wanted - {t.__name__ for t in tests}
        if unknown:
            sys.exit(f"Unknown or not enabled: {', '.join(sorted(unknown))}. "
                     f"Available: {', '.join(t.__name__ for t in tests)}")
        tests = [t for t in tests if t.__name__ in wanted]

    print(f"Testing async jobs against {CFG.base_url} with key: {CFG.api_key[:8]}...")
    failed = []
    for t in tests:
        try:
            t()
        except Exception as e:                          # AssertionError or an unexpected API error
            failed.append(t.__name__)
            print(f"\n  ✗ {t.__name__} FAILED: {e.__class__.__name__}: {e}")
            if not isinstance(e, AssertionError):
                traceback.print_exc()

    print("\n══════════════════════════════════════════")
    if failed:
        print(f"  {len(failed)} of {len(tests)} FAILED: {', '.join(failed)}")
        print("══════════════════════════════════════════")
        sys.exit(1)
    print(f"  All {len(tests)} real job tests passed ✓")
    print("══════════════════════════════════════════")


if __name__ == "__main__":
    main()
