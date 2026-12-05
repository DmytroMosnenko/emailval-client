import hashlib
import hmac
import json
import time

from emailval import verify_webhook

SECRET = "whsec_test_secret"
BODY = json.dumps({"billed": 1998, "event": "job.completed", "job_id": "job_1",
                   "results_url": "/v1/jobs/job_1/results", "status": "completed",
                   "total": 2000, "unresolved": 2}, sort_keys=True, separators=(",", ":")).encode()


def _sign(secret: str, body: bytes, t: int) -> str:
    """Reference implementation, straight from docs/async-jobs.md: HMAC_SHA256(secret, "<t>." + raw_body)."""
    mac = hmac.new(secret.encode(), str(t).encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"t={t},v1={mac}"


def test_valid_signature():
    now = int(time.time())
    assert verify_webhook(SECRET, BODY, _sign(SECRET, BODY, now)) is True


def test_wrong_secret_or_tampered_body_rejected():
    now = int(time.time())
    header = _sign(SECRET, BODY, now)
    assert verify_webhook("whsec_other", BODY, header) is False
    assert verify_webhook(SECRET, BODY.replace(b"1998", b"1"), header) is False
    assert verify_webhook(SECRET, BODY + b" ", header) is False       # re-serialised / padded body


def test_timestamp_is_part_of_the_signature():
    now = int(time.time())
    header = _sign(SECRET, BODY, now)
    forged = header.replace(f"t={now}", f"t={now + 1}")
    assert verify_webhook(SECRET, BODY, forged) is False


def test_old_and_future_timestamps_rejected():
    now = 1_800_000_000
    assert verify_webhook(SECRET, BODY, _sign(SECRET, BODY, now - 299), now=now) is True
    assert verify_webhook(SECRET, BODY, _sign(SECRET, BODY, now - 301), now=now) is False
    assert verify_webhook(SECRET, BODY, _sign(SECRET, BODY, now + 301), now=now) is False


def test_custom_and_disabled_tolerance():
    now = 1_800_000_000
    old = _sign(SECRET, BODY, now - 3600)
    assert verify_webhook(SECRET, BODY, old, now=now) is False
    assert verify_webhook(SECRET, BODY, old, now=now, tolerance=7200) is True
    assert verify_webhook(SECRET, BODY, old, now=now, tolerance=None) is True


def test_malformed_headers_return_false_never_raise():
    for header in (None, "", "garbage", "t=abc,v1=00", "t=123", "v1=00", "t=,v1=", ",,,", "t=1=2,v1"):
        assert verify_webhook(SECRET, BODY, header) is False
    assert verify_webhook("", BODY, _sign(SECRET, BODY, int(time.time()))) is False
    assert verify_webhook(SECRET, BODY, "t=1,v1=ünïcode") is False


def test_str_and_bytes_inputs():
    now = int(time.time())
    header = _sign(SECRET, BODY, now)
    assert verify_webhook(SECRET.encode(), BODY.decode(), header.encode()) is True


def test_any_of_several_v1_signatures_may_match():
    """Allows secret rotation: the header may carry several v1= values."""
    now = int(time.time())
    good = _sign(SECRET, BODY, now)
    header = f"{good},v1={'0' * 64}"
    assert verify_webhook(SECRET, BODY, header) is True
    assert verify_webhook(SECRET, BODY, f"t={now},v1={'0' * 64},v1={'1' * 64}") is False


def test_whitespace_and_uppercase_hex_tolerated():
    now = int(time.time())
    t, v1 = _sign(SECRET, BODY, now).split(",")
    assert verify_webhook(SECRET, BODY, f"{t}, {v1.upper().replace('V1=', 'v1=')}") is True
