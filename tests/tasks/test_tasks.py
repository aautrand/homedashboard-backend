import json
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from dashboard.src.tasks import convert_latex_to_images, normalize, tasks


class TestNormalize:

    def test_strip_leading_numbering(self):
        assert normalize("2. x + 3 = 5") == "x + 3 = 5"

    def test_strip_dollar_signs(self):
        assert normalize("$x^2$") == "x^2"

    def test_strip_paren_delimiters(self):
        assert normalize(r"\(x + 1\)") == "x + 1"

    def test_strip_bracket_delimiters(self):
        assert normalize(r"\[x + 1\]") == "x + 1"

    def test_combined(self):
        assert normalize(r"3. $\(x^2\)$") == "x^2"

    def test_plain_text(self):
        assert normalize("hello world") == "hello world"

    def test_strips_whitespace(self):
        assert normalize("  x + 1  ") == "x + 1"

    def test_numbering_with_spaces(self):
        assert normalize("  10. expression") == "expression"


class TestConvertLatexToImages:

    @patch("dashboard.src.tasks.get_storage_client")
    @patch("dashboard.src.tasks.latex_to_png")
    @patch("os.path.exists")
    @patch("os.remove")
    def test_converts_latex_to_image(
        self, mock_remove, mock_exists, mock_latex, mock_storage
    ):
        mock_exists.return_value = True
        mock_storage_client = MagicMock()
        mock_storage_client.upload_file.return_value = "http://minio/problems/abc.png"
        mock_storage.return_value = mock_storage_client

        problems = [{"elements": [{"kind": "latex", "content": "$x^2$"}]}]
        result = convert_latex_to_images(problems)
        assert result[0]["elements"][0]["kind"] == "image"
        assert "problems/" in result[0]["elements"][0]["content"]

    @patch("dashboard.src.tasks.get_storage_client")
    @patch("dashboard.src.tasks.latex_to_png")
    @patch("os.path.exists")
    @patch("os.remove")
    def test_skips_non_latex(self, mock_remove, mock_exists, mock_latex, mock_storage):
        problems = [{"elements": [{"kind": "text", "content": "hello"}]}]
        result = convert_latex_to_images(problems)
        assert result[0]["elements"][0]["kind"] == "text"
        mock_latex.assert_not_called()

    @patch("dashboard.src.tasks.get_storage_client")
    @patch("dashboard.src.tasks.latex_to_png")
    @patch("os.path.exists")
    @patch("os.remove")
    def test_keeps_original_on_failure(
        self, mock_remove, mock_exists, mock_latex, mock_storage
    ):
        mock_exists.return_value = True
        mock_storage_client = MagicMock()
        mock_storage_client.upload_file.side_effect = Exception("upload failed")
        mock_storage.return_value = mock_storage_client

        problems = [{"elements": [{"kind": "latex", "content": "x^2"}]}]
        result = convert_latex_to_images(problems)
        # Should keep original since conversion failed
        assert result[0]["elements"][0]["kind"] == "latex"

    @patch("dashboard.src.tasks.get_storage_client")
    @patch("dashboard.src.tasks.latex_to_png")
    @patch("os.path.exists")
    @patch("os.remove")
    def test_skips_when_png_not_created(
        self, mock_remove, mock_exists, mock_latex, mock_storage
    ):
        mock_exists.return_value = False
        mock_storage.return_value = MagicMock()

        problems = [{"elements": [{"kind": "latex", "content": "x^2"}]}]
        result = convert_latex_to_images(problems)
        assert result[0]["elements"][0]["kind"] == "latex"


@pytest.fixture
def app():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["message_broker_client"] = MagicMock()
    return app


@pytest.fixture
def mock_db():
    return MagicMock()


@pytest.fixture
def client(app, mock_db):
    app.register_blueprint(tasks, url_prefix="/tasks")

    @app.before_request
    def inject_db():
        from flask import request

        request.db = mock_db

    return app.test_client()


class TestPrintTasksEndpoint:

    @patch("dashboard.src.tasks.print_tasks")
    def test_success(self, mock_pt, client, app):
        mock_pt.return_value = {"title": "Tasks", "items": ["Do stuff"]}
        resp = client.get("/tasks/print")
        assert resp.status_code == 200
        assert resp.get_json()["status"] == "ok"
        app.config["message_broker_client"].send_message.assert_called_once()


class TestPrintDemoEndpoint:

    def _sent_receipt(self, app):
        send = app.config["message_broker_client"].send_message
        send.assert_called_once()
        assert send.call_args.kwargs["routing_key"] == "text_print"
        return json.loads(send.call_args.kwargs["body"])

    def test_prints_sample_data_without_a_body(self, client, app, mock_db):
        resp = client.post("/tasks/print/demo")
        assert resp.status_code == 200
        assert resp.get_json() == {"status": "ok"}
        receipt = self._sent_receipt(app)
        assert receipt[" To Do "] == [
            "[ ] 1 Buy milk",
            "[ ] 2 Fix the bike light",
            "[ ] 3 Reply to Jordan",
        ]
        # Reads and changes nothing.
        assert mock_db.method_calls == []

    def test_body_overrides_a_section(self, client, app):
        resp = client.post("/tasks/print/demo", json={"todos": ["Film the intro"]})
        assert resp.status_code == 200
        assert self._sent_receipt(app)[" To Do "] == ["[ ] 1 Film the intro"]

    def test_preview_returns_the_receipt_without_printing(self, client, app):
        resp = client.post("/tasks/print/demo?preview=true", json={"todos": []})
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["status"] == "ok"
        assert " To Do " not in body["receipt"]
        app.config["message_broker_client"].send_message.assert_not_called()

    def test_pop_quiz_follows_the_config_flag(self, client, app):
        app.config["DAILY_PRINT_POP_QUIZ"] = True
        client.post("/tasks/print/demo")
        assert " Pop Quiz " in self._sent_receipt(app)

    def test_invalid_json(self, client, app):
        resp = client.post(
            "/tasks/print/demo", data="{not json", content_type="application/json"
        )
        assert resp.status_code == 400
        assert resp.get_json() == {"error": "Body must be valid JSON"}
        app.config["message_broker_client"].send_message.assert_not_called()

    def test_invalid_override(self, client, app):
        resp = client.post("/tasks/print/demo", json={"todos": "Buy milk"})
        assert resp.status_code == 400
        assert resp.get_json() == {"error": "todos must be a list of strings"}
        app.config["message_broker_client"].send_message.assert_not_called()
