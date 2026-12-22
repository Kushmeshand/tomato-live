from __future__ import annotations

import hashlib
import hmac
import time

from app.core.config import settings
from app.core.errors import AuthenticationError


def compute_webhook_signature(*, secret: str, timestamp: int, raw_body: bytes) -> str:
    """Compute hex HMAC-SHA256 signature over '<timestamp>.<raw_body>'."""
    signed_payload = f"{timestamp}.".encode("utf-8") + raw_body
    return hmac.new(
        secret.encode("utf-8"),
        signed_payload,
        hashlib.sha256,
    ).hexdigest()


def build_signature_header(*, secret: str, timestamp: int, raw_body: bytes) -> str:
    """Build X-Signature header in format: t=<unix seconds>,v1=<hex HMAC-SHA256>."""
    sig = compute_webhook_signature(secret=secret, timestamp=timestamp, raw_body=raw_body)
    return f"t={timestamp},v1={sig}"


def parse_signature_header(header_value: str) -> tuple[int, str]:
    """Parse 't=<unix>,v1=<hex>' header into (timestamp, signature_hex)."""
    parts: dict[str, str] = {}
    for item in header_value.split(","):
        if "=" not in item:
            raise AuthenticationError(
                code="INVALID_SIGNATURE",
                message="Malformed X-Signature header format.",
            )
        key, val = item.split("=", 1)
        parts[key.strip()] = val.strip()

    raw_ts = parts.get("t")
    sig_v1 = parts.get("v1")
    if not raw_ts or not sig_v1:
        raise AuthenticationError(
            code="INVALID_SIGNATURE",
            message="X-Signature header must include both 't' and 'v1' fields.",
        )

    try:
        timestamp = int(raw_ts)
    except ValueError as exc:
        raise AuthenticationError(
            code="INVALID_SIGNATURE",
            message="Webhook timestamp 't' must be a valid integer Unix timestamp.",
        ) from exc

    return timestamp, sig_v1


def verify_webhook_signature(
    *,
    raw_body: bytes,
    signature_header: str | None,
    secret: str | None = None,
    tolerance_seconds: int | None = None,
    now_unix: int | None = None,
) -> int:
    """Verify webhook HMAC-SHA256 signature and timestamp freshness (constant-time).

    Raises AuthenticationError (HTTP 401) on missing, malformed, stale, or invalid signature.
    Returns the verified Unix timestamp.
    """
    if not signature_header:
        raise AuthenticationError(
            code="MISSING_SIGNATURE",
            message="X-Signature header is required.",
        )

    timestamp, provided_sig = parse_signature_header(signature_header)
    effective_secret = secret if secret is not None else settings.PAYMENT_WEBHOOK_SECRET
    effective_tolerance = (
        tolerance_seconds
        if tolerance_seconds is not None
        else settings.PAYMENT_WEBHOOK_TOLERANCE_SECONDS
    )
    current_ts = now_unix if now_unix is not None else int(time.time())

    if abs(current_ts - timestamp) > effective_tolerance:
        raise AuthenticationError(
            code="STALE_WEBHOOK_TIMESTAMP",
            message="Webhook timestamp is outside the allowed tolerance window.",
        )

    expected_sig = compute_webhook_signature(
        secret=effective_secret,
        timestamp=timestamp,
        raw_body=raw_body,
    )
    if not hmac.compare_digest(expected_sig.lower(), provided_sig.lower()):
        raise AuthenticationError(
            code="INVALID_SIGNATURE",
            message="Webhook HMAC-SHA256 signature verification failed.",
        )

    return timestamp
