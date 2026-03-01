import hashlib
import hmac
import os
import time

from fastapi import HTTPException, Request

SLACK_SIGNATURE_HEADER = "x-slack-signature"
SLACK_TIMESTAMP_HEADER = "x-slack-request-timestamp"
SLACK_VERSION_PREFIX = "v0"
MAX_REQUEST_AGE_SECONDS = 60 * 5


def verify_slack_signature(request: Request, raw_body: bytes) -> None:
    signing_secret = os.getenv("SLACK_SIGNING_SECRET", "").strip()
    if not signing_secret:
        return

    signature = request.headers.get(SLACK_SIGNATURE_HEADER, "").strip()
    timestamp = request.headers.get(SLACK_TIMESTAMP_HEADER, "").strip()

    if not signature or not timestamp:
        raise HTTPException(status_code=401, detail="Missing Slack signature headers")

    try:
        request_ts = int(timestamp)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail="Invalid Slack timestamp header") from exc

    now = int(time.time())
    if abs(now - request_ts) > MAX_REQUEST_AGE_SECONDS:
        raise HTTPException(status_code=401, detail="Stale Slack request timestamp")

    base = f"{SLACK_VERSION_PREFIX}:{timestamp}:{raw_body.decode('utf-8')}".encode()
    digest = hmac.new(signing_secret.encode("utf-8"), base, hashlib.sha256).hexdigest()
    expected = f"{SLACK_VERSION_PREFIX}={digest}"
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=401, detail="Invalid Slack signature")
