"""Turn an opened /e2e envelope into a normal request, and its reply back.

The inner request runs through the whole app (app.wsgi_app), so every route
gets its usual request context, request.db session and error handling, as if
it had arrived directly.
"""

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from flask import Flask, jsonify, request
from werkzeug.http import HTTP_STATUS_CODES
from werkzeug.test import EnvironBuilder, run_wsgi_app

# Set in the environ of every request /e2e runs, so the tunnel guard can tell
# an opened envelope from a plain request that came through Cloudflare.
OPENED_ENVIRON_KEY = "dashboard.e2e.opened"

ALLOWED_METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}

# Recomputed or meaningless once the request is unwrapped.
SKIPPED_HEADERS = {
    "content-length",
    "connection",
    "keep-alive",
    "transfer-encoding",
    "upgrade",
}


class InvalidMetadata(ValueError):
    """The envelope opened but its metadata cannot be used."""


@dataclass(frozen=True)
class InnerRequest:
    method: str
    path: str
    query: str
    headers: dict
    request_id: str
    sent_at: datetime


def parse_metadata(metadata: dict) -> InnerRequest:
    method = metadata.get("method")
    if not isinstance(method, str) or method.upper() not in ALLOWED_METHODS:
        raise InvalidMetadata("method is missing or not supported")

    path = metadata.get("path")
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//"):
        raise InvalidMetadata("path must start with a single /")
    if "?" in path or "#" in path:
        raise InvalidMetadata("path must not contain a query; use query")
    if path.rstrip("/") == "/e2e":
        raise InvalidMetadata("an envelope cannot contain another /e2e request")

    query = metadata.get("query", "")
    if not isinstance(query, str):
        raise InvalidMetadata("query must be a string")

    headers = metadata.get("headers", {})
    if not isinstance(headers, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in headers.items()
    ):
        raise InvalidMetadata("headers must be an object of strings")

    request_id = metadata.get("request_id")
    try:
        uuid.UUID(request_id)
    except (TypeError, ValueError, AttributeError):
        raise InvalidMetadata("request_id must be a UUID") from None

    raw_sent_at = metadata.get("sent_at")
    try:
        sent_at = datetime.fromisoformat(raw_sent_at)
    except (TypeError, ValueError):
        raise InvalidMetadata("sent_at must be an ISO 8601 time") from None
    if sent_at.utcoffset() is None:
        raise InvalidMetadata("sent_at must include a timezone")

    return InnerRequest(
        method=method.upper(),
        path=path,
        query=query.lstrip("?"),
        headers={k: v for k, v in headers.items() if k.lower() not in SKIPPED_HEADERS},
        request_id=request_id,
        sent_at=sent_at,
    )


def clock_is_off(sent_at: datetime, now: datetime, window: timedelta) -> bool:
    return abs(now - sent_at) > window


def dispatch(app: Flask, inner: InnerRequest, body: bytes, remote_addr):
    """Run the inner request through the app. Returns (status, headers, body)."""
    builder = EnvironBuilder(
        path=inner.path,
        method=inner.method,
        query_string=inner.query,
        headers=inner.headers,
        data=body,
        environ_base={"REMOTE_ADDR": remote_addr or "", OPENED_ENVIRON_KEY: True},
    )
    try:
        environ = builder.get_environ()
    finally:
        builder.close()

    app_iter, status, headers = run_wsgi_app(app.wsgi_app, environ, buffered=True)
    try:
        content = b"".join(app_iter)
    finally:
        if hasattr(app_iter, "close"):
            app_iter.close()

    code = int(status.split(" ", 1)[0])
    kept = {k: v for k, v in headers.items() if k.lower() not in SKIPPED_HEADERS}
    return as_json_error(code, kept, content)


def as_json_error(code: int, headers: dict, content: bytes):
    """Replace a non-JSON error page (Flask's HTML 404, 405...) with JSON.

    The app expects {"error": "..."} for every non-2xx reply.
    """
    if code < 400:
        return code, headers, content
    content_type = next(
        (v for k, v in headers.items() if k.lower() == "content-type"), ""
    )
    if content_type.split(";")[0].strip() == "application/json":
        return code, headers, content
    headers = {k: v for k, v in headers.items() if k.lower() != "content-type"}
    headers["Content-Type"] = "application/json"
    error = HTTP_STATUS_CODES.get(code, "Error")
    return code, headers, json.dumps({"error": error}).encode()


def guard_tunnel(app: Flask) -> None:
    """Refuse plain requests that came through Cloudflare to anything but /e2e.

    The tunnel already routes only /e2e; this holds if that rule is ever
    changed by mistake. Cloudflare adds Cf-Ray to everything it forwards. The
    header can be faked on the home network, so this is a backstop, not
    authentication.
    """

    @app.before_request
    def refuse_plain_tunnel_requests():
        if request.environ.get(OPENED_ENVIRON_KEY):
            return None
        if "Cf-Ray" in request.headers and request.path != "/e2e":
            return (
                jsonify({"error": "only /e2e is reachable through Cloudflare"}),
                403,
            )
        return None
