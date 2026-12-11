import threading
import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from dashboard.src.ai.command_worker import (
    EXTENSION_KEY,
    READ_ERROR,
    RUN_ERROR,
    CommandWorker,
    ThreadBroker,
    start_command_worker,
    wake_command_worker,
)
from dashboard.src.ai.models.voice_command import VoiceCommand
from dashboard.src.prints.printer import ReceiptPrinter

NOW = datetime(2026, 12, 11, 17, 0, tzinfo=timezone.utc)
MANAGER = "dashboard.src.ai.command_worker.VoiceCommandManager"


@pytest.fixture
def app():
    app = Flask(__name__)
    app.config["TESTING"] = True
    return app


def make_worker(app, **kwargs):
    db = MagicMock()
    storage = MagicMock()
    storage.read_file.return_value = b"audio bytes"
    broker = MagicMock()
    defaults = dict(
        session_factory=lambda: db,
        pipeline=MagicMock(
            return_value={"transcription": "add milk", "llm_response": "Added."}
        ),
        storage_factory=lambda: storage,
        broker_factory=lambda: broker,
        now=lambda: NOW,
        poll_seconds=0.01,
    )
    defaults.update(kwargs)
    worker = CommandWorker(app, **defaults)
    return worker, db, storage, broker


def a_command():
    return VoiceCommand(
        command_id=uuid.uuid4(), filename="cmd.m4a", status="processing"
    )


class TestRunOnce:
    @patch(MANAGER)
    def test_runs_the_claimed_command_and_stores_the_result(self, manager_cls, app):
        worker, db, storage, broker = make_worker(app)
        manager = manager_cls.return_value
        manager.expire_stale.return_value = 0
        command = a_command()
        manager.claim_next.return_value = command

        assert worker.run_once() is True

        storage.read_file.assert_called_once_with("cmd.m4a", "audio")
        session, audio, filename, printer = worker.pipeline.call_args[0]
        assert session is db
        assert audio.read() == b"audio bytes"
        assert filename == "cmd.m4a"
        assert isinstance(printer, ReceiptPrinter)
        manager.finish.assert_called_once_with(command, "add milk", "Added.", NOW)
        manager.fail.assert_not_called()
        broker.close.assert_called_once()
        db.close.assert_called_once()

    @patch(MANAGER)
    def test_returns_false_when_nothing_waits(self, manager_cls, app):
        worker, db, _, _ = make_worker(app)
        manager_cls.return_value.expire_stale.return_value = 0
        manager_cls.return_value.claim_next.return_value = None

        assert worker.run_once() is False
        worker.pipeline.assert_not_called()
        db.close.assert_called_once()

    @patch(MANAGER)
    def test_expires_stale_commands_before_claiming(self, manager_cls, app):
        worker, _, _, _ = make_worker(app)
        manager = manager_cls.return_value
        manager.expire_stale.return_value = 2
        manager.claim_next.return_value = None

        worker.run_once()

        manager.expire_stale.assert_called_once_with(NOW)

    @patch(MANAGER)
    def test_pipeline_failure_rolls_back_and_fails_without_retry(
        self, manager_cls, app
    ):
        worker, db, _, broker = make_worker(app)
        worker.pipeline.side_effect = Exception("Anthropic said no")
        manager = manager_cls.return_value
        manager.expire_stale.return_value = 0
        command = a_command()
        manager.claim_next.return_value = command

        assert worker.run_once() is True

        db.rollback.assert_called_once()
        manager.fail.assert_called_once_with(command, RUN_ERROR, NOW)
        manager.finish.assert_not_called()
        broker.close.assert_called_once()

    @patch(MANAGER)
    def test_unreadable_audio_fails_the_command(self, manager_cls, app):
        storage = MagicMock()
        storage.read_file.side_effect = Exception("no such object")
        worker, _, _, _ = make_worker(app, storage_factory=lambda: storage)
        manager = manager_cls.return_value
        manager.expire_stale.return_value = 0
        command = a_command()
        manager.claim_next.return_value = command

        worker.run_once()

        manager.fail.assert_called_once_with(command, READ_ERROR, NOW)
        worker.pipeline.assert_not_called()

    @patch(MANAGER)
    def test_error_message_never_carries_exception_text(self, manager_cls, app):
        worker, _, _, _ = make_worker(app)
        worker.pipeline.side_effect = Exception("sk-ant-secret in a message")
        manager = manager_cls.return_value
        manager.expire_stale.return_value = 0
        manager.claim_next.return_value = a_command()

        worker.run_once()

        error = manager.fail.call_args[0][1]
        assert "sk-ant" not in error


class TestThread:
    @patch(MANAGER)
    def test_wake_runs_a_queued_command_promptly(self, manager_cls, app):
        ran = threading.Event()
        command = a_command()
        manager = manager_cls.return_value
        manager.expire_stale.return_value = 0
        manager.claim_next.side_effect = lambda now: (None if ran.is_set() else command)
        worker, _, _, _ = make_worker(app, poll_seconds=60)
        manager.finish.side_effect = lambda *a: ran.set()

        worker.start()
        try:
            worker.wake()
            assert ran.wait(2)
        finally:
            worker.stop(timeout=2)

        assert not worker._thread.is_alive()

    @patch(MANAGER)
    def test_survives_a_failing_check(self, manager_cls, app):
        calls = []
        done = threading.Event()

        def flaky(now):
            calls.append(now)
            if len(calls) == 1:
                raise Exception("database restarting")
            done.set()
            return 0

        manager = manager_cls.return_value
        manager.expire_stale.side_effect = flaky
        manager.claim_next.return_value = None
        worker, _, _, _ = make_worker(app)

        worker.start()
        try:
            assert done.wait(2)
        finally:
            worker.stop(timeout=2)


class TestThreadBroker:
    def test_connects_on_first_publish_and_reuses_it(self):
        client = MagicMock()
        connect = MagicMock(return_value=client)
        broker = ThreadBroker(connect=connect)

        connect.assert_not_called()
        broker.publish("", "text_print", "a")
        broker.publish("", "text_print", "b")

        connect.assert_called_once()
        assert client.publish.call_count == 2
        broker.close()
        client.close.assert_called_once()

    def test_close_without_publishing_does_nothing(self):
        connect = MagicMock()
        ThreadBroker(connect=connect).close()
        connect.assert_not_called()

    def test_unreachable_broker_raises_on_publish_only(self):
        broker = ThreadBroker(connect=MagicMock(side_effect=Exception("down")))
        with pytest.raises(Exception):
            broker.publish("", "text_print", "a")


class TestStart:
    def test_disabled_starts_nothing(self, app):
        app.config["COMMAND_WORKER_ENABLED"] = False

        assert start_command_worker(app) is None
        assert EXTENSION_KEY not in app.extensions

    @patch("dashboard.src.db.create_session_factory")
    @patch("dashboard.src.ai.command_worker.CommandWorker")
    def test_enabled_starts_and_registers_the_worker(self, worker_cls, factory, app):
        app.config["COMMAND_WORKER_ENABLED"] = True

        worker = start_command_worker(app)

        assert worker is worker_cls.return_value
        assert app.extensions[EXTENSION_KEY] is worker
        worker.start.assert_called_once()

    def test_wake_without_a_worker_is_harmless(self, app):
        wake_command_worker(app)

    def test_wake_wakes_the_registered_worker(self, app):
        worker = MagicMock()
        app.extensions[EXTENSION_KEY] = worker

        wake_command_worker(app)

        worker.wake.assert_called_once()
