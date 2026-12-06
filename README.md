# emailval-client

Python client for [emailval.net](https://emailval.net) — email validation API.

**$0.0008 per email. 10× cheaper than ZeroBounce.**

[![PyPI version](https://img.shields.io/pypi/v/emailval-client)](https://pypi.org/project/emailval-client/)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://pypi.org/project/emailval-client/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

---

## Installation

```bash
pip install emailval-client
```

Requires Python 3.10+. The only dependency is `httpx`.

---

## Quickstart

```python
from emailval import EmailValidator

ev = EmailValidator(api_key="your_api_key")
results = ev.validate(["user@company.com", "test@mailinator.com", "bad-address"])

for r in results:
    print(r.email, r.score, r.is_valid)
```

Output:
```
user@company.com  100  True
test@mailinator.com  20  False
bad-address  0  False
```

Get your API key at [emailval.net](https://emailval.net) — self-serve, no sales call.

---

## Instant vs Async

There are two ways to validate. Pick by list size:

| | **Instant** — `validate()` | **Async job** — `validate_job()` / `create_job()` |
|---|---|---|
| Best for | Sign-up forms and small batches, **about 30 emails or fewer** | **Lists — async jobs are recommended** |
| Answer | In the same request, even if every address is at a slow provider | Poll, wait, or get a signed webhook when the job finishes |
| Size | up to 500 per request (`validate()` splits bigger lists for you) | up to 10,000 emails per job |
| Slow providers (qq.com, 163.com, …) | Emails not answered within the 30 s server deadline come back unresolved | No request timeout: throttled addresses are retried with back-off |
| Endpoint | `POST /v1/validate` | `POST /v1/jobs` |

Instant:

```python
from emailval import EmailValidator

ev = EmailValidator(api_key="your_api_key")
results = ev.validate(["user@company.com", "test@mailinator.com"])
```

Async job (a list of any size up to 10,000 — blocks until done):

```python
results = ev.validate_job(your_list)          # same EmailResult objects, same order as the input
```

**Billing:** only emails that got an answer are billed. An address that is malformed, or whose domain
does not exist / has no mail servers, *is* an answer ("undeliverable") and is billed. Emails the mail
server did not answer (`smtp_result` `inconclusive_timeout` / `inconclusive_error`, or an `error`)
are free and counted in `unresolved`. `inconclusive_provider_blocked` (Outlook, Yahoo, …) is billed —
the other layers still answered.

---

## Five-layer validation pipeline

Every email passes through five layers:

| Layer | Check | Speed |
|-------|-------|-------|
| 1 | RFC 5321/5322 syntax | <1ms |
| 2 | MX record lookup | ~50ms |
| 3 | Disposable domain (350k+ blocked domains) | <1ms |
| 4 | Catch-all detection | ~200ms |
| 5 | SMTP mailbox verification | ~300ms |

Returns a **deliverability score from 0 to 100**, a plain-language `status`, and the raw `smtp_result`.

### Score guide

| Score | Meaning |
|-------|---------|
| `100` | Valid, mailbox confirmed |
| `75`  | Inconclusive: timeout, server error or temporary refusal |
| `60`  | Provider doesn't allow reliable mailbox checks (Outlook / Yahoo / iCloud) |
| `40`  | Catch-all domain (mailbox can't be confirmed) |
| `20`  | Disposable domain |
| `10`  | Mailbox rejected by the mail server |
| `5`   | No MX records |
| `0`   | Invalid syntax |

### `smtp_result`

| Value | Meaning |
|-------|---------|
| `accepted` | Mailbox confirmed |
| `rejected` | Server says the mailbox doesn't exist |
| `inconclusive_provider_blocked` | Provider doesn't allow reliable checks |
| `inconclusive_timeout` | Server didn't answer in time |
| `inconclusive_error` | Connection error, temporary refusal or a refusal about our server's reputation |
| `skipped` | `skip_smtp` was set |

### `status`

| Value | Meaning |
|-------|---------|
| `deliverable` | Mailbox confirmed |
| `undeliverable` | Invalid syntax, no MX records or mailbox rejected |
| `risky` | Catch-all or disposable domain |
| `unknown` | Couldn't be checked (timeout, provider doesn't allow checks, `skip_smtp`) |

`result.is_valid` is `True` for a score of **60 or more** — that is, confirmed (100), inconclusive (75) and
"provider doesn't allow reliable checks" (60). Catch-all (40), disposable (20), rejected (10), no MX (5) and bad
syntax (0) are not valid. If you need more than a threshold, use `result.status`.

Some large providers (Microsoft Outlook/Hotmail, Yahoo, Apple iCloud, Proton, AOL) don't give a reliable
per-mailbox answer to SMTP-level checks, so they return `inconclusive_provider_blocked` and the score is capped at 60
(lower if the domain is also catch-all). Gmail addresses are checked directly against Google's servers like any other domain.

---

## Pricing comparison

| Service | Price per email | Relative cost |
|---------|----------------|---------------|
| ZeroBounce | $0.0080 | 10× more expensive |
| NeverBounce | $0.0070 | 8.7× more expensive |
| MillionVerifier | $0.0030 | 3.7× more expensive |
| **emailval** | **$0.0008** | ✓ baseline |

No monthly fee. No minimum. Stripe charges your card at the end of each
billing period for exactly what you used.

---

## Usage

### Filter valid emails from a list

```python
from emailval import EmailValidator

ev = EmailValidator(api_key="your_api_key")
results = ev.validate(your_list)

valid_emails = [r.email for r in results if r.is_valid]
print(f"{len(valid_emails)} / {len(your_list)} are valid")
```

### Get full metadata per email

```python
for r in results:
    print(r.email)
    print(f"  score:         {r.score}")
    print(f"  valid_syntax:  {r.valid_syntax}")
    print(f"  has_mx:        {r.has_mx}")
    print(f"  is_disposable: {r.is_disposable}")
    print(f"  is_catch_all:  {r.is_catch_all}")
    print(f"  smtp_result:   {r.smtp_result}")
```

### Lists: use an async job

`validate()` still accepts a list of any size (it is split into batches of 500), but for lists an
async job is the better tool — it has no request timeout and keeps retrying providers that throttle:

```python
ev = EmailValidator(api_key="your_api_key")
results = ev.validate_job(your_list)            # up to 10,000 emails per job

# show progress while waiting
results = ev.validate_job(your_list, on_progress=lambda s: print(f"{s.processed}/{s.total}"))
```

Lists longer than 10,000: split them yourself, e.g. `for chunk in chunks(big, 10_000): ev.validate_job(chunk)`
(at most 3 unfinished jobs per customer at a time).

### Finish unresolved emails automatically

If you use the instant endpoint, some emails may come back *unresolved* — the mail server did not
answer in time. They are free, and `result.is_unresolved` is `True` for them (note: they can still
have `is_valid == True`, because an inconclusive answer scores 75). Let the client finish them:

```python
results = ev.validate(emails, finish_unresolved=True)
# or for every call:  EmailValidator(api_key=..., finish_unresolved=True)
```

The unresolved emails are re-submitted as **one async job** (only those — you are not charged twice)
and the answers are merged back **in the original order**. This blocks until the job is done (default
limit `job_timeout=1800` seconds). If the job can't be created or finished (3 unfinished jobs already,
trial credits too low, timeout), an `EmailvalWarning` is issued and the inconclusive results are returned
as they are. It is off by default so that `validate()` keeps returning quickly.

### Async jobs step by step

```python
job = ev.create_job(emails, webhook_url="https://example.com/hooks/emailval")   # webhook_url optional
print(job.job_id, job.webhook_signing_secret)   # secret is shown ONCE — store it

status = ev.get_job(job)                         # queued | running | completed | failed
print(status.processed, status.total, status.unresolved, status.billed)

ev.wait_for_job(job, timeout=3600)               # polls every 2 s; raises JobTimeoutError / JobFailedError

for r in ev.iter_job_results(job):               # pages of 1000, in submission order
    ...
results = ev.job_results(job)                    # or everything as a list

ev.delete_job(job)                               # erase addresses + results now (else deleted 24 h after finish)
```

Results are kept for 24 hours after the job finishes and are available while the job is still running.
Each job accepts up to 10,000 emails; at most 3 unfinished jobs per customer (`TooManyJobsError`);
a free-trial key needs enough credits for the whole job (`InsufficientCreditsError`).
`skip_smtp=True` works for jobs too. Every method above also exists on `AsyncEmailValidator` as a coroutine
(`async for r in ev.iter_job_results(job)`).

### Webhooks

Give `create_job(..., webhook_url=...)` an `https` URL (port 443 or 1024–65535, public address) and the
service POSTs to it when the job finishes (`job.completed` or `job.failed`). The body has **no email
addresses**, only counts and where to fetch the results. Verify the signature against the **raw** body:

```python
from emailval import verify_webhook

@app.post("/hooks/emailval")                                   # FastAPI example
async def hook(request: Request):
    raw = await request.body()                                 # raw bytes, not re-serialised JSON
    if not verify_webhook(SIGNING_SECRET, raw, request.headers.get("X-EmailVal-Signature")):
        raise HTTPException(status_code=400)
    event = json.loads(raw)       # {"event": "job.completed", "job_id": "job_…", "billed": 1998, "unresolved": 2, …}
    results = ev.job_results(event["job_id"])
    return {"ok": True}
```

`verify_webhook(secret, raw_body, header, tolerance=300)` returns `True` / `False` (never raises) and rejects
timestamps older than 5 minutes. Any `2xx` response counts as delivered; failures are retried 3 more times
(after 30 s, 5 min and 30 min). Polling always works, whatever happens to the webhook.

### Batch response with metadata

```python
resp = ev.validate_batch(emails[:500])   # max 500 per call
print(resp.processed)     # 500
print(resp.valid_count)   # e.g. 412
print(resp.invalid_count) # e.g. 88
print(resp.duration_ms)   # e.g. 1243
print(resp.unresolved)    # emails the mail server did not answer in time (not billed)

# Filter helpers
valid   = resp.valid()    # list[EmailResult] with score >= 60
invalid = resp.invalid()  # list[EmailResult] with score < 60
```

### Skip SMTP for faster results (layers 1–3 only)

```python
# Global — all calls skip SMTP
ev = EmailValidator(api_key="your_api_key", skip_smtp=True)

# Per-call override
results = ev.validate(emails, skip_smtp=True)
```

Useful when you need instant syntax + MX + disposable checks and
don't need SMTP confirmation.

### Async client (FastAPI, asyncio)

```python
import asyncio
from emailval import AsyncEmailValidator

async def main():
    async with AsyncEmailValidator(api_key="your_api_key") as ev:
        results = await ev.validate(["user@example.com"])
        for r in results:
            print(r.email, r.score)

asyncio.run(main())
```

### FastAPI middleware example

```python
from fastapi import FastAPI
from emailval import AsyncEmailValidator

app = FastAPI()
ev  = AsyncEmailValidator(api_key="your_api_key")

@app.post("/signup")
async def signup(email: str):
    results = await ev.validate([email])
    if not results[0].is_valid:
        return {"error": "Invalid email address"}
    # ... continue signup
```

### Error handling

```python
from emailval import EmailValidator
from emailval.exceptions import AuthenticationError, RateLimitError, APIError

ev = EmailValidator(api_key="your_api_key")

try:
    results = ev.validate(["user@example.com"])
except AuthenticationError:
    print("Invalid API key — check emailval.net for your key")
except RateLimitError:
    print("Slow down — too many requests")
except APIError as e:
    print(f"API error {e.status_code}: {e}")
```

Job-related exceptions (all subclasses of `EmailvalError`):

| Exception | When |
|-----------|------|
| `TooManyJobsError` (also a `RateLimitError`) | 3 unfinished jobs already (HTTP 429) |
| `InsufficientCreditsError` (an `APIError`) | free-trial credits don't cover the whole job (402) |
| `InvalidRequestError` | empty / oversized list, bad `webhook_url` (422) |
| `JobNotFoundError` (an `APIError`) | unknown job id, deleted, or results expired (404) |
| `JobNotFinishedError` (an `APIError`) | `delete_job` on a job that is still running (409) |
| `JobFailedError` | the job ended as `failed` (`.status` has the details) |
| `JobTimeoutError` | `wait_for_job(timeout=...)` expired — the job keeps running on the server |

---

## How long does it take?

Layers 1–3 (syntax, MX, disposable) are near-instant. SMTP verification depends on the receiving mail
server, and some providers throttle it deliberately — checking 300 made-up qq.com mailboxes takes about
3 minutes because the provider paces its refusals. That is why lists belong in an async job: a job has
no request timeout and retries throttled addresses (up to 30 minutes per 200-address chunk) instead of
returning them as unknown. Mixed lists are affected less than single-provider lists because providers are
probed in parallel.

`skip_smtp=True` (layers 1–3 only) is instant either way.

---

## API reference

### `EmailValidator(api_key, base_url, timeout, skip_smtp, finish_unresolved)`

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `api_key` | `str` | required | Your emailval API key |
| `base_url` | `str` | `https://api.emailval.net` | Override for testing |
| `timeout` | `float` | `90.0` | HTTP request timeout in seconds (the server gives up on a slow mail server after 30 s) |
| `skip_smtp` | `bool` | `False` | Skip layers 4–5 globally |
| `finish_unresolved` | `bool` | `False` | Default for `validate(finish_unresolved=...)` |

`AsyncEmailValidator` takes the same parameters; all its methods are coroutines
(`iter_job_results` is an async generator).

### Instant

| Method | Returns | Notes |
|--------|---------|-------|
| `validate(emails, *, skip_smtp=None, finish_unresolved=None, job_timeout=1800, poll_interval=2)` | `list[EmailResult]` | Sign-up forms and small batches (about 30 emails or fewer). Any size accepted (split into 500s). |
| `validate_batch(emails, *, skip_smtp=None)` | `ValidationResponse` | Up to 500; includes metadata. Raises `BatchTooLargeError` above 500. |

### Async jobs

| Method | Returns | Notes |
|--------|---------|-------|
| `create_job(emails, *, skip_smtp=None, webhook_url=None)` | `Job` | Up to 10,000 emails. `job.webhook_signing_secret` is shown once. |
| `get_job(job)` | `JobStatus` | `job` is a `Job` or a job id string. |
| `wait_for_job(job, *, timeout=None, poll_interval=2, on_progress=None)` | `JobStatus` | Raises `JobFailedError` / `JobTimeoutError`. |
| `iter_job_results(job, *, page_size=1000)` | iterator of `EmailResult` | Submission order. |
| `job_results(job)` | `list[EmailResult]` | |
| `delete_job(job)` | `None` | Only for finished jobs. |
| `validate_job(emails, *, skip_smtp=None, timeout=None, poll_interval=2, on_progress=None, delete_after=True)` | `list[EmailResult]` | create + wait + results + delete. |
| `verify_webhook(secret, raw_body, header, *, tolerance=300)` | `bool` | Module-level function: `from emailval import verify_webhook`. |

### `EmailResult` fields

| Field | Type | Description |
|-------|------|-------------|
| `email` | `str` | The input email address |
| `score` | `int` | Deliverability score 0–100 |
| `is_valid` | `bool` | `score >= 60` (see the score guide above) |
| `valid_syntax` | `bool` | Passes RFC syntax check |
| `has_mx` | `bool \| None` | Domain has MX records |
| `is_disposable` | `bool \| None` | Known disposable provider |
| `is_catch_all` | `bool \| None` | Domain accepts all addresses |
| `smtp_result` | `str \| None` | `accepted`, `rejected`, `inconclusive_provider_blocked`, `inconclusive_timeout`, `inconclusive_error`, `skipped` |
| `error` | `str \| None` | Processing error if any |
| `status` | `str \| None` | `deliverable`, `undeliverable`, `risky` or `unknown` (see above) |
| `mx_tls_valid` | `bool \| None` | `False` if the MX has a self-signed / invalid TLS certificate |
| `is_unresolved` | `bool` | The mail server did not answer (timeout / error). Not billed; re-check via a job. |

Fields the client doesn't know yet are ignored, so new API fields never break old client versions.

---

## License

MIT. See [LICENSE](LICENSE).

## Links

- Website: [emailval.net](https://emailval.net)
- API docs: [emailval.net/#api](https://emailval.net/#api)
- Issues: [github.com/DmytroMosnenko/emailval-client/issues](https://github.com/DmytroMosnenko/emailval-client/issues)
