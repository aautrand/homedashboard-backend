import io
import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask, request

from dashboard.src.ai.command_worker import EXTENSION_KEY
from dashboard.src.ai.models.voice_command import VoiceCommand

MANAGER = "dashboard.src.ai.VoiceCommandManager"
STORAGE = "dashboard.src.ai.get_storage_client"
COMMAND_ID = uuid.UUID("6f1c2b4e-8a77-4d0f-9e2a-0c3b5d7e9f11")
CREATED = datetime(2026, 12, 11, 17, 0, tzinfo=timezone.utc)


@pytest.fixture
def app():
    from dashboard.src.ai import ai

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = MagicMock()
    app.register_blueprint(ai)
    app.extensions[EXTENSION_KEY] = MagicMock()

    @app.before_request
    def inject_db():
        request.db = app.db

    return app


@pytest.fixture
def worker(app):
    return app.extensions[EXTENSION_KEY]


def a_command(**kwargs):
    fields = dict(
        command_id=COMMAND_ID,
        filename=f"{COMMAND_ID}.m4a",
        status="pending",
        created_at=CREATED,
    )
    fields.update(kwargs)
    return VoiceCommand(**fields)


def post(app, data=None, filename="voice.m4a", body=b"audio"):
    form = {"command_id": str(COMMAND_ID)} if data is None else data
    if filename is not None:
        form["file"] = (io.BytesIO(body), filename)
    with app.test_client() as client:
        return client.post(
            "/ai/commands", data=form, content_type="multipart/form-data"
        )


class TestCreateCommand:
    @patch(STORAGE)
    @patch(MANAGER)
    def test_queues_the_command_and_wakes_the_worker(
        self, manager_cls, get_storage, app, worker
    ):
        manager = manager_cls.return_value
        manager.get.return_value = None
        manager.add.return_value = (a_command(), True)

        response = post(app)

        assert response.status_code == 202
        assert response.get_json() == {
            "command_id": str(COMMAND_ID),
            "status": "pending",
            "transcription": None,
            "reply": None,
            "error": None,
            "created_at": "2026-12-11T17:00:00+00:00",
            "finished_at": None,
        }
        upload = get_storage.return_value.upload_file
        assert upload.call_args[0][1] == f"{COMMAND_ID}.m4a"
        assert upload.call_args.kwargs["bucket"] == "audio"
        manager.add.assert_called_once_with(COMMAND_ID, f"{COMMAND_ID}.m4a")
        worker.wake.assert_called_once()

    @patch(STORAGE)
    @patch(MANAGER)
    def test_extension_is_lowercased(self, manager_cls, get_storage, app):
        manager_cls.return_value.get.return_value = None
        manager_cls.return_value.add.return_value = (a_command(), True)

        post(app, filename="Voice.M4A")

        manager_cls.return_value.add.assert_called_once_with(
            COMMAND_ID, f"{COMMAND_ID}.m4a"
        )

    @patch(STORAGE)
    @patch(MANAGER)
    def test_repeat_returns_current_state_without_storing_again(
        self, manager_cls, get_storage, app, worker
    ):
        manager_cls.return_value.get.return_value = a_command(
            status="done", transcription="add milk", reply="Added."
        )

        response = post(app)

        assert response.status_code == 200
        assert response.get_json()["status"] == "done"
        assert response.get_json()["reply"] == "Added."
        get_storage.return_value.upload_file.assert_not_called()
        manager_cls.return_value.add.assert_not_called()
        worker.wake.assert_not_called()

    @patch(STORAGE)
    @patch(MANAGER)
    def test_simultaneous_copy_returns_200(self, manager_cls, get_storage, app, worker):
        manager_cls.return_value.get.return_value = None
        manager_cls.return_value.add.return_value = (a_command(), False)

        response = post(app)

        assert response.status_code == 200
        worker.wake.assert_not_called()

    @pytest.mark.parametrize(
        "data, filename, body, error",
        [
            ({"command_id": str(COMMAND_ID)}, None, b"x", "file is required"),
            ({"command_id": str(COMMAND_ID)}, "v.txt", b"x", "not supported"),
            ({}, "v.m4a", b"x", "command_id must be a UUID"),
            ({"command_id": "nope"}, "v.m4a", b"x", "command_id must be a UUID"),
        ],
    )
    @patch(STORAGE)
    @patch(MANAGER)
    def test_rejects_bad_input(
        self, manager_cls, get_storage, data, filename, body, error, app
    ):
        response = post(app, data=dict(data), filename=filename, body=body)

        assert response.status_code == 400
        assert error in response.get_json()["error"]
        get_storage.return_value.upload_file.assert_not_called()

    @patch(STORAGE)
    @patch(MANAGER)
    def test_rejects_empty_file(self, manager_cls, get_storage, app):
        manager_cls.return_value.get.return_value = None

        response = post(app, body=b"")

        assert response.status_code == 400
        assert response.get_json() == {"error": "file is empty"}
        get_storage.return_value.upload_file.assert_not_called()

    @patch("dashboard.src.ai.MAX_COMMAND_BYTES", 10)
    @patch(STORAGE)
    @patch(MANAGER)
    def test_rejects_too_large(self, manager_cls, get_storage, app):
        response = post(app, body=b"x" * 100)

        assert response.status_code == 413

    @patch(STORAGE)
    @patch(MANAGER)
    def test_storage_failure_is_500_and_queues_nothing(
        self, manager_cls, get_storage, app, worker
    ):
        manager_cls.return_value.get.return_value = None
        get_storage.return_value.upload_file.side_effect = Exception("minio down")

        response = post(app)

        assert response.status_code == 500
        manager_cls.return_value.add.assert_not_called()
        worker.wake.assert_not_called()

    @patch(STORAGE)
    @patch(MANAGER)
    def test_db_failure_is_500(self, manager_cls, get_storage, app, worker):
        manager_cls.return_value.get.return_value = None
        manager_cls.return_value.add.side_effect = Exception("db down")

        response = post(app)

        assert response.status_code == 500
        app.db.rollback.assert_called_once()
        worker.wake.assert_not_called()

    @patch(STORAGE)
    @patch(MANAGER)
    def test_works_without_a_running_worker(self, manager_cls, get_storage, app):
        del app.extensions[EXTENSION_KEY]
        manager_cls.return_value.get.return_value = None
        manager_cls.return_value.add.return_value = (a_command(), True)

        assert post(app).status_code == 202


class TestGetCommand:
    @patch(MANAGER)
    def test_returns_the_result(self, manager_cls, app):
        finished = datetime(2026, 12, 11, 17, 0, 9, tzinfo=timezone.utc)
        manager_cls.return_value.get.return_value = a_command(
            status="done",
            transcription="add milk",
            reply="Added.",
            finished_at=finished,
        )

        with app.test_client() as client:
            response = client.get(f"/ai/commands/{COMMAND_ID}")

        assert response.status_code == 200
        body = response.get_json()
        assert body["status"] == "done"
        assert body["transcription"] == "add milk"
        assert body["reply"] == "Added."
        assert body["finished_at"] == "2026-12-11T17:00:09+00:00"
        manager_cls.return_value.get.assert_called_once_with(COMMAND_ID)

    @patch(MANAGER)
    def test_failed_command_has_an_error(self, manager_cls, app):
        manager_cls.return_value.get.return_value = a_command(
            status="failed", error="The command could not be completed"
        )

        with app.test_client() as client:
            body = client.get(f"/ai/commands/{COMMAND_ID}").get_json()

        assert body["status"] == "failed"
        assert body["error"] == "The command could not be completed"

    @patch(MANAGER)
    def test_unknown_command_is_404(self, manager_cls, app):
        manager_cls.return_value.get.return_value = None

        with app.test_client() as client:
            response = client.get(f"/ai/commands/{uuid.uuid4()}")

        assert response.status_code == 404
        assert response.get_json() == {"error": "Command not found"}

    def test_malformed_id_is_404(self, app):
        with app.test_client() as client:
            response = client.get("/ai/commands/not-a-uuid")

        assert response.status_code == 404
