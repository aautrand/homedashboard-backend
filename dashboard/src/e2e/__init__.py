"""End-to-end encryption between the iPhone app and the backend.

The app sends every request through Cloudflare, which decrypts HTTPS. To keep
Cloudflare from reading anything, the app seals the whole request (method,
path, headers and body) with AES-256-GCM under a key only the app and the
backend share. See docs/e2e.md for the format and the error codes.

Never log keys, opened envelopes, bodies or queries.
"""

import uuid
from datetime import datetime, timedelta, timezone
from logging import getLogger

from flask import Blueprint, Response, current_app, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge

from .envelope import (
    DecryptionFailed,
    MalformedEnvelope,
    UnknownKey,
    open_request,
    seal_response,
)
from .gateway import (
    InvalidMetadata,
    clock_is_off,
    dispatch,
    guard_tunnel,
    parse_metadata,
)
from .request_log import RequestLog

logger = getLogger(__name__)
e2e = Blueprint("e2e", __name__)

# How far sent_at may be from the server's clock, either way.
CLOCK_WINDOW = timedelta(minutes=5)
# Room for a 25 MiB clip upload plus multipart, metadata and envelope overhead.
MAX_ENVELOPE_BYTES = 26 * 1024 * 1024

__all__ = ["e2e", "guard_tunnel"]


def _error(message: str, status: int):
    response = jsonify({"error": message})
    response.headers["Cache-Control"] = "no-store"
    return response, status


@e2e.route("/e2e", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
def handle_envelope():
    """Open a sealed request, run it, and seal the reply.

    Outer status codes: 200 (the real status is inside), 400 malformed, 401
    wrong key or clock, 405 not POST, 409 request_id reused, 413 too large.
    """
    if request.method != "POST":
        return _error("use POST", 405)
    if request.mimetype != "application/octet-stream":
        return _error("Content-Type must be application/octet-stream", 400)

    request.max_content_length = MAX_ENVELOPE_BYTES
    try:
        envelope = request.get_data(cache=False)
    except RequestEntityTooLarge:
        return _error(f"envelope is larger than {MAX_ENVELOPE_BYTES} bytes", 413)

    keys = current_app.config.get("E2E_KEYS") or {}
    try:
        opened = open_request(keys, envelope)
    except MalformedEnvelope as e:
        return _error(str(e), 400)
    except (UnknownKey, DecryptionFailed) as e:
        return _error(str(e), 401)

    try:
        inner = parse_metadata(opened.metadata)
    except InvalidMetadata as e:
        return _error(str(e), 400)

    now = datetime.now(timezone.utc)
    if clock_is_off(inner.sent_at, now, CLOCK_WINDOW):
        return _error("sent_at is too far from the server's clock", 401)

    log = RequestLog(request.db, keep_for=2 * CLOCK_WINDOW)
    if not log.record(uuid.UUID(inner.request_id), now):
        return _error("request_id was already used", 409)

    status, headers, body = dispatch(
        current_app._get_current_object(), inner, opened.body, request.remote_addr
    )
    logger.info(f"e2e {inner.request_id}: {inner.method} {inner.path} -> {status}")

    metadata = {"status": status, "headers": headers, "request_id": inner.request_id}
    sealed = seal_response(
        keys[opened.key_id], opened.key_id, opened.nonce, metadata, body
    )
    return Response(
        sealed,
        status=200,
        mimetype="application/octet-stream",
        headers={"Cache-Control": "no-store"},
    )
