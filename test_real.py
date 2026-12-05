"""
Real integration test — hits api.emailval.net with your actual API key.
Run with: python test_real.py
"""
import os
from emailval import EmailValidator, AsyncEmailValidator
import asyncio

API_KEY = os.environ.get("EMAILVAL_API_KEY", "PASTE_YOUR_KEY_HERE")


def test_sync():
    print("\n── Sync client ─────────────────────────────────────────────")
    ev = EmailValidator(api_key=API_KEY)

    results = ev.validate([
        "valid@gmail.com",          # should score 60 (Gmail blocks SMTP)
        "test@mailinator.com",      # should score 20 (disposable)
        "notanemail",               # should score 0  (invalid syntax)
        "user@nonexistent-xyz99.com",  # should score 5 (no MX)
    ])

    for r in results:
        status = "✅ valid" if r.is_valid else "❌ invalid"
        print(f"  {status}  score={r.score:3d}  {r.email}")
        print(f"          syntax={r.valid_syntax}  mx={r.has_mx}  "
              f"disposable={r.is_disposable}  smtp={r.smtp_result}")

    assert results[0].score == 60,  f"Gmail should be 60, got {results[0].score}"
    assert results[1].score == 20,  f"Mailinator should be 20, got {results[1].score}"
    assert results[2].score == 0,   f"Bad syntax should be 0, got {results[2].score}"
    assert results[3].score == 5,   f"No MX should be 5, got {results[3].score}"
    print("\n  All sync assertions passed ✓")


def test_batch_metadata():
    print("\n── Batch metadata ──────────────────────────────────────────")
    ev = EmailValidator(api_key=API_KEY)

    resp = ev.validate_batch([
        "user@gmail.com",
        "bad@mailinator.com",
    ])

    print(f"  processed={resp.processed}  valid={resp.valid_count}  "
          f"invalid={resp.invalid_count}  duration={resp.duration_ms}ms")
    print(f"  valid()  → {[r.email for r in resp.valid()]}")
    print(f"  invalid() → {[r.email for r in resp.invalid()]}")

    assert resp.processed == 2
    assert resp.valid_count == 1
    assert resp.invalid_count == 1
    print("  All metadata assertions passed ✓")


def test_large_batch():
    print("\n── Auto-batching (502 emails → 3 API calls) ──────────────")
    ev = EmailValidator(api_key=API_KEY)

    # 502 emails — library should split into 500 + 2 automatically
    emails = [f"user{i}@gmail.com" for i in range(502)]
    results = ev.validate(emails)

    print(f"  Sent 502 emails, got {len(results)} results back")
    assert len(results) == 502
    print("  Auto-batching passed ✓")


def test_skip_smtp():
    print("\n── skip_smtp=True (faster, layers 1-3 only) ───────────────")
    ev = EmailValidator(api_key=API_KEY, skip_smtp=True)

    results = ev.validate(["user@gmail.com"])
    print(f"  smtp_result={results[0].smtp_result}  score={results[0].score}")

    assert results[0].smtp_result == "skipped"
    print("  skip_smtp passed ✓")


def test_job():
    print("\n── Async job (POST /v1/jobs) ───────────────────────────────")
    ev = EmailValidator(api_key=API_KEY)
    emails = ["valid@gmail.com", "test@mailinator.com", "notanemail", "user@nonexistent-xyz99.com"]

    job = ev.create_job(emails)
    print(f"  created {job.job_id}  total={job.total}")
    status = ev.wait_for_job(job, timeout=300, poll_interval=1,
                             on_progress=lambda s: print(f"    {s.status} {s.processed}/{s.total}"))
    results = ev.job_results(job)
    print(f"  completed: billed={status.billed} unresolved={status.unresolved}")

    assert [r.email for r in results] == emails            # submission order
    assert results[2].score == 0 and results[2].is_unresolved is False
    ev.delete_job(job)
    print("  Async job passed ✓")


def test_finish_unresolved():
    print("\n── validate(finish_unresolved=True) ────────────────────────")
    ev = EmailValidator(api_key=API_KEY)
    emails = ["valid@gmail.com", "test@mailinator.com", "notanemail"]
    results = ev.validate(emails, finish_unresolved=True)
    assert [r.email for r in results] == emails
    print("  finish_unresolved passed ✓")


async def test_async():
    print("\n── Async client ────────────────────────────────────────────")
    async with AsyncEmailValidator(api_key=API_KEY) as ev:
        results = await ev.validate([
            "user@gmail.com",
            "test@mailinator.com",
        ])

    for r in results:
        print(f"  score={r.score}  {r.email}")

    assert results[0].is_valid is True
    assert results[1].is_valid is False
    print("  Async client passed ✓")


def test_context_manager():
    print("\n── Context manager (auto-close) ────────────────────────────")
    with EmailValidator(api_key=API_KEY) as ev:
        results = ev.validate(["user@gmail.com"])
    print(f"  Got {len(results)} result, connection closed automatically ✓")


if __name__ == "__main__":
    print(f"Testing against api.emailval.net with key: {API_KEY[:8]}...")

    test_sync()
    test_batch_metadata()
    test_skip_smtp()
    test_context_manager()
    test_job()
    test_finish_unresolved()
    asyncio.run(test_async())
    test_large_batch()

    print("\n══════════════════════════════════════════")
    print("  All real integration tests passed ✓")
    print("══════════════════════════════════════════")