import logging
import threading
import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from dashboard.src.speech.openai_transcription_client import TranscriptionFailed
from dashboard.src.timeline.models.audio_clip import AudioClip
from dashboard.src.timeline.worker import (
    EXTENSION_KEY,
    READ_ERROR,
    REJECTED_ERROR,
    TRANSCRIBE_ERROR,
    TimelineWorker,
    start_timeline_worker,
    transcriber_from_config,
    wake_timeline_worker,
)

NOW = datetime(2026, 12, 11, 17, 0, tzinfo=timezone.utc)
MANAGER = "dashboard.src.timeline.worker.TimelineManager"
SECRET_WORDS = "the private thing I said"


@pytest.fixture
def app():
    app = Flask(__name__)
    app.config["TESTING"] = True
    return app


def make_worker(app, **kwargs):
    db = MagicMock()
    storage = MagicMock()
    storage.read_file.return_value = b"audio bytes"
    transcriber = MagicMock()
    transcriber.transcribe.return_value = SECRET_WORDS
    defaults = dict(
        session_factory=lambda: db,
        transcriber=transcriber,
        storage_factory=lambda: storage,
        now=lambda: NOW,
        poll_seconds=0.01,
    )
    defaults.update(kwargs)
    return TimelineWorker(app, **defaults), db, storage, transcriber


def a_clip():
    return AudioClip(
        id=7,
        clip_id=uuid.uuid4(),
        filename="clip.m4a",
        duration_ms=5000,
        status="processing",
        attempts=1,
    )


@pytest.fixture
def manager():
    with patch(MANAGER) as manager_cls:
        instance = manager_cls.return_value
        instance.recover_stale.return_value = 0
        instance.claim_next.return_value = a_clip()
        yield instance


class TestRunOnce:
    def test_transcribes_the_claimed_clip_into_one_segment(self, app, manager):
        worker, db, storage, transcriber = make_worker(app)
        clip = manager.claim_next.return_value

        assert worker.run_once() is True

        storage.read_file.assert_called_once_with("clip.m4a", "timeline")
        audio = transcriber.transcribe.call_args[0][0]
        assert audio.read() == b"audio bytes"
        assert transcriber.transcribe.call_args.kwargs["filename"] == "clip.m4a"
        manager.finish_clip.assert_called_once_with(clip, SECRET_WORDS, NOW)
        manager.fail_attempt.assert_not_called()
        db.close.assert_called_once()

    def test_nothing_due_returns_false(self, app, manager):
        manager.claim_next.return_value = None
        worker, db, _, transcriber = make_worker(app)

        assert worker.run_once() is False
        transcriber.transcribe.assert_not_called()
        db.close.assert_called_once()

    def test_recovers_interrupted_clips_first(self, app, manager):
        manager.claim_next.return_value = None
        worker, _, _, _ = make_worker(app)

        worker.run_once()

        manager.recover_stale.assert_called_once_with(NOW)

    def test_temporary_failure_is_retried_later(self, app, manager):
        worker, db, _, transcriber = make_worker(app)
        transcriber.transcribe.side_effect = TranscriptionFailed(
            "OpenAI transcription failed (503): busy", status_code=503
        )
        clip = manager.claim_next.return_value

        worker.run_once()

        db.rollback.assert_called_once()
        manager.fail_attempt.assert_called_once_with(clip, TRANSCRIBE_ERROR, NOW)
        manager.finish_clip.assert_not_called()

    def test_rejected_file_fails_at_once(self, app, manager):
        worker, _, _, transcriber = make_worker(app)
        transcriber.transcribe.side_effect = TranscriptionFailed(
            "OpenAI transcription failed (400): too long", status_code=400
        )
        clip = manager.claim_next.return_value

        worker.run_once()

        manager.fail_attempt.assert_called_once_with(
            clip, REJECTED_ERROR, NOW, final=True
        )

    def test_unexpected_error_is_retried_later(self, app, manager):
        worker, _, _, transcriber = make_worker(app)
        transcriber.transcribe.side_effect = ValueError("odd")

        worker.run_once()

        manager.fail_attempt.assert_called_once_with(
            manager.claim_next.return_value, TRANSCRIBE_ERROR, NOW
        )

    def test_unreadable_audio_is_retried_later(self, app, manager):
        storage = MagicMock()
        storage.read_file.side_effect = Exception("no such object")
        worker, _, _, transcriber = make_worker(app, storage_factory=lambda: storage)

        worker.run_once()

        manager.fail_attempt.assert_called_once_with(
            manager.claim_next.return_value, READ_ERROR, NOW
        )
        transcriber.transcribe.assert_not_called()

    def test_stored_error_never_carries_exception_text(self, app, manager):
        worker, _, _, transcriber = make_worker(app)
        transcriber.transcribe.side_effect = TranscriptionFailed(
            "OpenAI transcription failed (401): sk-proj-secret", status_code=401
        )

        worker.run_once()

        assert "sk-proj" not in manager.fail_attempt.call_args[0][1]

    def test_transcript_never_reaches_the_logs(self, app, manager, caplog):
        worker, _, _, _ = make_worker(app)

        with caplog.at_level(logging.DEBUG):
            worker.run_once()

        assert SECRET_WORDS not in caplog.text
        assert "characters" in caplog.text


class TestThread:
    def test_wake_transcribes_promptly(self, app, manager):
        done = threading.Event()
        clip = manager.claim_next.return_value
        manager.claim_next.side_effect = lambda now: None if done.is_set() else clip
        manager.finish_clip.side_effect = lambda *a: done.set()
        worker, _, _, _ = make_worker(app, poll_seconds=60)

        worker.start()
        try:
            worker.wake()
            assert done.wait(2)
        finally:
            worker.stop(timeout=2)

        assert not worker._thread.is_alive()

    def test_survives_a_failing_check(self, app, manager):
        calls = []
        done = threading.Event()

        def flaky(now):
            calls.append(now)
            if len(calls) == 1:
                raise Exception("database restarting")
            done.set()
            return 0

        manager.recover_stale.side_effect = flaky
        manager.claim_next.return_value = None
        worker, _, _, _ = make_worker(app)

        worker.start()
        try:
            assert done.wait(2)
        finally:
            worker.stop(timeout=2)


class TestStart:
    def test_transcriber_uses_the_timeline_model(self):
        client = transcriber_from_config(
            {"OPENAI_API_KEY": "k", "TIMELINE_STT_MODEL": "gpt-4o-mini-transcribe"}
        )

        assert client.model == "gpt-4o-mini-transcribe"
        assert client.api_key == "k"

    def test_disabled_starts_nothing(self, app):
        app.config["TIMELINE_WORKER_ENABLED"] = False

        assert start_timeline_worker(app) is None
        assert EXTENSION_KEY not in app.extensions

    @patch("dashboard.src.db.create_session_factory")
    @patch("dashboard.src.timeline.worker.TimelineWorker")
    def test_enabled_starts_and_registers_the_worker(self, worker_cls, factory, app):
        app.config.update(
            TIMELINE_WORKER_ENABLED=True,
            OPENAI_API_KEY="k",
            TIMELINE_STT_MODEL="gpt-4o-transcribe",
        )

        worker = start_timeline_worker(app)

        assert worker is worker_cls.return_value
        assert app.extensions[EXTENSION_KEY] is worker
        worker.start.assert_called_once()

    def test_wake_without_a_worker_is_harmless(self, app):
        wake_timeline_worker(app)

    def test_wake_wakes_the_registered_worker(self, app):
        worker = MagicMock()
        app.extensions[EXTENSION_KEY] = worker

        wake_timeline_worker(app)

        worker.wake.assert_called_once()
