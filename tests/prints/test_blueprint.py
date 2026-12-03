import base64
import json
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from dashboard.src.prints import prints


@pytest.fixture
def app():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["message_broker_client"] = MagicMock()
    return app


@pytest.fixture
def client(app):
    app.register_blueprint(prints)
    return app.test_client()


class TestPrintText:

    def test_success(self, client, app):
        resp = client.post(
            "/prints/",
            data=json.dumps({"text": ["Hello", "World"]}),
            content_type="application/json",
        )
        assert resp.status_code == 200
        assert resp.get_json()["status"] == "complete"
        app.config["message_broker_client"].send_message.assert_called_once()

    def test_empty_text(self, client, app):
        resp = client.post(
            "/prints/",
            data=json.dumps({}),
            content_type="application/json",
        )
        assert resp.status_code == 200


class TestStreamPrint:

    @patch("dashboard.src.prints.time.sleep")
    def test_single_text_message(self, mock_sleep, client, app):
        resp = client.post(
            "/prints/stream",
            data=json.dumps({"text": "Hello"}),
            content_type="application/json",
        )
        assert resp.status_code == 200
        assert resp.get_json()["status"] == "sent"
        app.config["message_broker_client"].send_message.assert_called_once()

    @patch("dashboard.src.prints.time.sleep")
    def test_single_cut_message(self, mock_sleep, client, app):
        resp = client.post(
            "/prints/stream",
            data=json.dumps({"cut": True}),
            content_type="application/json",
        )
        assert resp.status_code == 200
        call_args = app.config["message_broker_client"].send_message.call_args
        body = json.loads(call_args.kwargs["body"])
        assert body["type"] == "cut"

    @patch("dashboard.src.prints.time.sleep")
    def test_batch_messages(self, mock_sleep, client, app):
        resp = client.post(
            "/prints/stream",
            data=json.dumps(
                {
                    "messages": [
                        {"text": "Line 1"},
                        {"text": "Line 2"},
                        {"cut": True},
                    ],
                    "delay": 0,
                }
            ),
            content_type="application/json",
        )
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["status"] == "sent"
        assert data["count"] == 3
        assert app.config["message_broker_client"].send_message.call_count == 3

    @patch("dashboard.src.prints.time.sleep")
    def test_batch_with_delay(self, mock_sleep, client, app):
        resp = client.post(
            "/prints/stream",
            data=json.dumps(
                {
                    "messages": [
                        {"text": "Line 1"},
                        {"text": "Line 2"},
                    ],
                    "delay": 2,
                }
            ),
            content_type="application/json",
        )
        assert resp.status_code == 200
        # sleep(10) initial + sleep(2) between messages (not after last)
        assert mock_sleep.call_count == 2


class TestPrintDocument:

    DOCUMENT = {
        "schema_version": 1,
        "tool": "cam-designer",
        "design_name": "Untitled",
        "receipt": {
            "title": "CAM DESIGNER",
            "subtitle": "Untitled",
            "sections": [{"heading": "Design", "rows": []}],
        },
        "image": None,
    }

    def test_success(self, client, app):
        resp = client.post(
            "/prints/document",
            data=json.dumps(self.DOCUMENT),
            content_type="application/json; charset=utf-8",
        )
        assert resp.status_code == 200
        assert resp.get_json() == {"message": "Sent to printer"}
        call = app.config["message_broker_client"].send_message.call_args
        assert call.kwargs["routing_key"] == "image_print"
        assert json.loads(call.kwargs["body"])["instructions"]

    def test_bad_schema_version_is_400(self, client, app):
        resp = client.post(
            "/prints/document",
            data=json.dumps({**self.DOCUMENT, "schema_version": 2}),
            content_type="application/json",
        )
        assert resp.status_code == 400
        assert "schema_version" in resp.get_json()["message"]
        app.config["message_broker_client"].send_message.assert_not_called()

    def test_invalid_json_is_400(self, client):
        resp = client.post(
            "/prints/document", data="{not json", content_type="application/json"
        )
        assert resp.status_code == 400

    @patch("dashboard.src.prints.receipts.formatter.get_storage_client")
    def test_image_upload_failure_is_502(self, mock_storage, client, app):
        mock_storage.return_value.upload_file.side_effect = OSError("down")
        image = {
            "format": "png",
            "data_base64": base64.b64encode(b"\x89PNG\r\n\x1a\nrest").decode(),
        }
        resp = client.post(
            "/prints/document",
            data=json.dumps({**self.DOCUMENT, "image": image}),
            content_type="application/json",
        )
        assert resp.status_code == 502
        app.config["message_broker_client"].send_message.assert_not_called()

    def test_broker_failure_is_502(self, client, app):
        app.config["message_broker_client"].send_message.side_effect = OSError()
        resp = client.post(
            "/prints/document",
            data=json.dumps(self.DOCUMENT),
            content_type="application/json",
        )
        assert resp.status_code == 502
