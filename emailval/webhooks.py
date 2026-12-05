from __future__ import annotations

import hashlib
import hmac
import time

DEFAULT_TOLERANCE_SECONDS = 300


def verify_webhook(
    secret: str | bytes,
    raw_body: bytes | str,
    signature_header: str | bytes | None,
    *,
    tolerance: float | None = DEFAULT_TOLERANCE_SECONDS,
    now: float | None = None,
) -> bool:
    """
    Verify the ``X-EmailVal-Signature`` header of a job webhook.

    The header looks like ``t=<unix>,v1=<hex>`` where
    ``v1 = HMAC_SHA256(secret, "<t>." + raw_body)``.

    Args:
        secret:           The ``webhook_signing_secret`` returned (once) when the job was created.
        raw_body:         The request body exactly as received — the raw bytes, NOT re-serialised JSON.
        signature_header: Value of the ``X-EmailVal-Signature`` request header.
        tolerance:        Reject signatures whose timestamp differs from now by more than this many
                          seconds (replay protection). ``None`` disables the check — not recommended.
        now:              Current unix time; only for tests.

    Returns:
        ``True`` if the signature is valid and fresh, ``False`` otherwise. Never raises
        on a malformed header.

    Example (FastAPI)::

        @app.post("/hooks/emailval")
        async def hook(request: Request):
            raw = await request.body()
            if not verify_webhook(SECRET, raw, request.headers.get("X-EmailVal-Signature")):
                raise HTTPException(400)
            event = json.loads(raw)   # {"event": "job.completed", "job_id": ..., "results_url": ...}
    """
    if not secret or not signature_header:
        return False
    if isinstance(secret, str):
        secret = secret.encode()
    if isinstance(raw_body, str):
        raw_body = raw_body.encode()
    if isinstance(signature_header, bytes):
        signature_header = signature_header.decode("utf-8", errors="replace")

    timestamp: str | None = None
    signatures: list[str] = []
    for part in signature_header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            timestamp = value
        elif key == "v1":
            signatures.append(value.lower())
    if not timestamp or not signatures:
        return False
    try:
        t = int(timestamp)
    except ValueError:
        return False

    current = time.time() if now is None else now
    if tolerance is not None and abs(current - t) > tolerance:
        return False

    expected = hmac.new(secret, timestamp.encode() + b"." + raw_body, hashlib.sha256).hexdigest().encode()
    return any(hmac.compare_digest(expected, s.encode()) for s in signatures)
