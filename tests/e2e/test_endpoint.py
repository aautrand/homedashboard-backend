import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest
from flask import Blueprint, Flask, jsonify, request

import dashboard.src.e2e as e2e_module
from dashboard.src.e2e import e2e, guard_tunnel
from dashboard.src.e2e.envelope import (
    DecryptionFailed,
    open_response,
    seal_request,
)

KEY = bytes(range(32))
OTHER_KEY = bytes(range(1, 33))
KEY_ID = 7

inner = Blueprint("inner", __name__)


@inner.route("/echo", methods=["GET", "POST", "PUT"])
def echo():
    return jsonify(
        {
            "method": request.method,
            "path": request.path,
            "args": request.args.to_dict(),
            "content_type": request.content_type,
            "body": request.get_data(as_text=True),
            "has_db": hasattr(request, "db"),
        }
    )


@inner.route("/created", methods=["POST"])
def created():
    return jsonify({"clip_id": "abc"}), 201


@inner.route("/json-error")
def json_error():
    return jsonify({"error": "clip not found"}), 404


@pytest.fixture
def log():
    with patch.object(e2e_module, "RequestLog") as log_cls:
        log_cls.return_value.record.return_value = True
        yield log_cls.return_value


@pytest.fixture
def app():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["E2E_KEYS"] = {KEY_ID: KEY}

    @app.before_request
    def inject_db():
        request.db = MagicMock()

    app.register_blueprint(inner)
    app.register_blueprint(e2e)
    guard_tunnel(app)
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def metadata(**fields):
    values = {
        "method": "GET",
        "path": "/echo",
        "query": "",
        "headers": {},
        "request_id": str(uuid.uuid4()),
        "sent_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        **fields,
    }
    return {k: v for k, v in values.items() if v is not None}


def send(client, meta=None, body=b"", key=KEY, key_id=KEY_ID):
    """Seal like the app does, post it, and return (outer response, nonce)."""
    nonce = os.urandom(12)
    envelope = seal_request(key, key_id, meta or metadata(), body, nonce=nonce)
    response = client.post(
        "/e2e", data=envelope, content_type="application/octet-stream"
    )
    return response, nonce


def reply(response, nonce):
    opened = open_response(KEY, nonce, response.data)
    return opened.metadata, opened.body


class TestRoundTrip:
    def test_runs_the_inner_request_and_seals_the_reply(self, client, log):
        meta = metadata()
        response, nonce = send(client, meta)

        assert response.status_code == 200
        assert response.mimetype == "application/octet-stream"
        assert response.headers["Cache-Control"] == "no-store"
        info, body = reply(response, nonce)
        assert info["status"] == 200
        assert info["request_id"] == meta["request_id"]
        assert info["headers"]["Content-Type"] == "application/json"
        assert "Content-Length" not in info["headers"]
        assert json.loads(body)["path"] == "/echo"

    def test_method_query_headers_and_body_reach_the_route(self, client, log):
        meta = metadata(
            method="POST",
            query="day=2026-12-05&x=1",
            headers={"Content-Type": "text/plain", "Content-Length": "999"},
        )
        response, nonce = send(client, meta, body=b"hello")

        info, body = reply(response, nonce)
        echoed = json.loads(body)
        assert echoed["method"] == "POST"
        assert echoed["args"] == {"day": "2026-12-05", "x": "1"}
        assert echoed["content_type"] == "text/plain"
        assert echoed["body"] == "hello"

    def test_inner_route_gets_its_own_db_session(self, client, log):
        response, nonce = send(client)

        assert json.loads(reply(response, nonce)[1])["has_db"] is True

    def test_inner_status_is_carried_inside(self, client, log):
        response, nonce = send(client, metadata(method="POST", path="/created"))

        assert response.status_code == 200
        assert reply(response, nonce)[0]["status"] == 201

    def test_reply_only_opens_for_the_request_it_answers(self, client, log):
        response, _ = send(client)

        with pytest.raises(DecryptionFailed):
            open_response(KEY, os.urandom(12), response.data)

    def test_request_id_is_recorded_before_running(self, client, log):
        meta = metadata()
        send(client, meta)

        log.record.assert_called_once()
        assert log.record.call_args.args[0] == uuid.UUID(meta["request_id"])


class TestInnerErrorsAreJson:
    def test_unknown_path_html_404_becomes_json(self, client, log):
        response, nonce = send(client, metadata(path="/nope"))

        info, body = reply(response, nonce)
        assert info["status"] == 404
        assert info["headers"]["Content-Type"] == "application/json"
        assert json.loads(body) == {"error": "Not Found"}

    def test_wrong_method_html_405_becomes_json(self, client, log):
        response, nonce = send(client, metadata(method="DELETE"))

        info, body = reply(response, nonce)
        assert info["status"] == 405
        assert json.loads(body) == {"error": "Method Not Allowed"}

    def test_route_json_error_is_kept(self, client, log):
        response, nonce = send(client, metadata(path="/json-error"))

        assert json.loads(reply(response, nonce)[1]) == {"error": "clip not found"}


class TestOuterErrors:
    def outer_error(self, response, status):
        assert response.status_code == status
        assert "error" in response.get_json()

    def test_get_is_405(self, client, log):
        self.outer_error(client.get("/e2e"), 405)

    def test_wrong_content_type_is_400(self, client, log):
        response = client.post("/e2e", data=b"x", content_type="text/plain")
        self.outer_error(response, 400)

    def test_garbage_is_400(self, client, log):
        response = client.post(
            "/e2e", data=b"\x01\x07short", content_type="application/octet-stream"
        )
        self.outer_error(response, 400)

    def test_unknown_key_id_is_401(self, client, log):
        self.outer_error(send(client, key_id=9)[0], 401)

    def test_wrong_key_is_401(self, client, log):
        self.outer_error(send(client, key=OTHER_KEY)[0], 401)

    def test_no_keys_configured_is_401(self, app, client, log):
        app.config["E2E_KEYS"] = {}
        self.outer_error(send(client)[0], 401)

    @pytest.mark.parametrize("minutes", [-6, 6])
    def test_clock_off_by_more_than_five_minutes_is_401(self, client, log, minutes):
        sent = datetime.now(timezone.utc) + timedelta(minutes=minutes)
        meta = metadata(sent_at=sent.isoformat())

        self.outer_error(send(client, meta)[0], 401)
        log.record.assert_not_called()

    def test_clock_off_by_four_minutes_is_accepted(self, client, log):
        sent = datetime.now(timezone.utc) - timedelta(minutes=4)

        assert send(client, metadata(sent_at=sent.isoformat()))[0].status_code == 200

    def test_reused_request_id_is_409_and_not_run(self, client, log):
        log.record.return_value = False

        with patch.object(e2e_module, "dispatch") as run:
            self.outer_error(send(client)[0], 409)
            run.assert_not_called()

    @pytest.mark.parametrize(
        "fields",
        [
            {"method": "TRACE"},
            {"method": None},
            {"path": "echo"},
            {"path": "//evil.example/echo"},
            {"path": "/echo?x=1"},
            {"path": "/e2e"},
            {"query": 5},
            {"headers": {"X": 1}},
            {"request_id": "not-a-uuid"},
            {"request_id": None},
            {"sent_at": "yesterday"},
            {"sent_at": "2026-12-05T04:10:00"},
            {"sent_at": None},
        ],
    )
    def test_bad_metadata_is_400(self, client, log, fields):
        self.outer_error(send(client, metadata(**fields))[0], 400)
        log.record.assert_not_called()

    def test_too_large_is_413(self, client, log):
        with patch.object(e2e_module, "MAX_ENVELOPE_BYTES", 100):
            response, _ = send(client, body=b"x" * 200)

        self.outer_error(response, 413)


class TestTunnelGuard:
    def test_plain_request_through_cloudflare_is_403(self, client):
        response = client.get("/echo", headers={"Cf-Ray": "abc-PHX"})

        assert response.status_code == 403
        assert "error" in response.get_json()

    def test_plain_request_on_home_network_is_allowed(self, client):
        assert client.get("/echo").status_code == 200

    def test_envelope_through_cloudflare_reaches_inner_route(self, client, log):
        meta = metadata()
        nonce = os.urandom(12)
        envelope = seal_request(KEY, KEY_ID, meta, b"", nonce=nonce)

        response = client.post(
            "/e2e",
            data=envelope,
            content_type="application/octet-stream",
            headers={"Cf-Ray": "abc-PHX"},
        )

        assert response.status_code == 200
        assert reply(response, nonce)[0]["status"] == 200
