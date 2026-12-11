import ast
import io
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask, request

import dashboard.src.speech as speech_module
import dashboard.src.timeline as timeline_module
from dashboard.src.timeline import timeline

CLIP_ID = "6f1c2a7e-1111-4c1e-9d2b-000000000001"


@pytest.fixture
def mock_db():
    return MagicMock()


@pytest.fixture
def client(mock_db):
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(timeline)

    @app.before_request
    def inject_db():
        request.db = mock_db

    return app.test_client()


@pytest.fixture
def manager():
    with patch("dashboard.src.timeline.TimelineManager") as manager_cls:
        instance = manager_cls.return_value
        instance.get_clip.return_value = None
        instance.add_clip.side_effect = lambda **kwargs: (
            SimpleNamespace(clip_id=kwargs["clip_id"], status="pending"),
            True,
        )
        yield instance


@pytest.fixture
def storage():
    with patch("dashboard.src.timeline.get_storage_client") as get_client:
        yield get_client.return_value


def stored_clip(status="pending", **fields):
    """A stored clip matching what upload() sends by default.

    captured_at is kept in UTC, as PostgreSQL returns it.
    """
    values = {
        "clip_id": uuid.UUID(CLIP_ID),
        "filename": f"{CLIP_ID}.m4a",
        "captured_at": datetime(2026, 12, 5, 6, 58, tzinfo=timezone.utc),
        "duration_ms": 182400,
        "time_approximate": False,
        "status": status,
        **fields,
    }
    return SimpleNamespace(**values)


def upload(client, file=(b"audio bytes", "clip.m4a"), **fields):
    data = {
        "clip_id": CLIP_ID,
        "duration": "182.4",
        "captured_at": "2026-12-04T23:58:00-07:00",
        **fields,
    }
    data = {k: v for k, v in data.items() if v is not None}
    if file is not None:
        content, name = file
        data["file"] = (io.BytesIO(content), name)
    return client.post("/timeline/clips", data=data, content_type="multipart/form-data")


class TestUploadClip:
    def test_stores_audio_then_row_and_returns_201(self, client, manager, storage):
        response = upload(client)

        assert response.status_code == 201
        assert response.get_json() == {"clip_id": CLIP_ID, "status": "pending"}

        local_path, remote_name = storage.upload_file.call_args.args
        assert remote_name == f"{CLIP_ID}.m4a"
        assert storage.upload_file.call_args.kwargs["bucket"] == "timeline"

        saved = manager.add_clip.call_args.kwargs
        assert saved["clip_id"] == uuid.UUID(CLIP_ID)
        assert saved["filename"] == f"{CLIP_ID}.m4a"
        assert saved["duration_ms"] == 182400
        assert saved["time_approximate"] is False
        assert saved["captured_at"] == datetime(
            2026, 12, 4, 23, 58, tzinfo=timezone(timedelta(hours=-7))
        )

    def test_wav_and_upper_case_extension(self, client, manager, storage):
        response = upload(client, file=(b"audio", "CLIP.WAV"))

        assert response.status_code == 201
        assert storage.upload_file.call_args.args[1] == f"{CLIP_ID}.wav"

    def test_repeated_clip_returns_200_and_stores_nothing(
        self, client, manager, storage
    ):
        manager.get_clip.return_value = stored_clip(status="done")

        response = upload(client)

        assert response.status_code == 200
        assert response.get_json() == {"clip_id": CLIP_ID, "status": "done"}
        storage.upload_file.assert_not_called()
        manager.add_clip.assert_not_called()

    def test_simultaneous_copy_that_loses_the_race_returns_200(
        self, client, manager, storage
    ):
        manager.add_clip.side_effect = None
        manager.add_clip.return_value = (stored_clip(), False)

        response = upload(client)

        assert response.status_code == 200
        assert response.get_json() == {"clip_id": CLIP_ID, "status": "pending"}

    @pytest.mark.parametrize(
        "fields, file, named",
        [
            ({"duration": "182.5"}, (b"audio", "clip.m4a"), "duration"),
            (
                {"captured_at": "2026-12-04T23:59:00-07:00"},
                (b"audio", "clip.m4a"),
                "captured_at",
            ),
            ({"time_approximate": "true"}, (b"audio", "clip.m4a"), "time_approximate"),
            ({}, (b"audio", "clip.wav"), "file"),
        ],
    )
    def test_repeated_clip_with_other_details_returns_409(
        self, client, manager, storage, fields, file, named
    ):
        manager.get_clip.return_value = stored_clip()

        response = upload(client, file=file, **fields)

        assert response.status_code == 409
        assert named in response.get_json()["error"]
        storage.upload_file.assert_not_called()
        manager.add_clip.assert_not_called()

    def test_same_instant_in_another_offset_is_a_retry(self, client, manager, storage):
        manager.get_clip.return_value = stored_clip()

        response = upload(client, captured_at="2026-12-05T06:58:00.000Z")

        assert response.status_code == 200

    def test_retry_without_captured_at_compares_only_file_and_duration(
        self, client, manager, storage
    ):
        manager.get_clip.return_value = stored_clip(time_approximate=True)

        response = upload(client, captured_at=None)

        assert response.status_code == 200

    def test_race_loser_with_other_details_returns_409(self, client, manager, storage):
        manager.add_clip.side_effect = None
        manager.add_clip.return_value = (stored_clip(duration_ms=1000), False)

        response = upload(client)

        assert response.status_code == 409
        assert "duration" in response.get_json()["error"]

    def test_missing_captured_at_is_estimated_and_marked_approximate(
        self, client, manager, storage
    ):
        before = datetime.now(timezone.utc)

        response = upload(client, captured_at=None, duration="60")

        assert response.status_code == 201
        saved = manager.add_clip.call_args.kwargs
        assert saved["time_approximate"] is True
        expected = before - timedelta(seconds=60)
        assert abs(saved["captured_at"] - expected) < timedelta(seconds=5)

    def test_offset_sent_with_captured_at_is_stored(self, client, manager, storage):
        upload(client, captured_at="2026-12-04T23:58:00.120-07:00")

        assert manager.add_clip.call_args.kwargs["captured_offset_minutes"] == -420

    def test_utc_captured_at_stores_offset_zero(self, client, manager, storage):
        upload(client, captured_at="2026-12-05T06:58:00Z")

        assert manager.add_clip.call_args.kwargs["captured_offset_minutes"] == 0

    def test_estimated_time_uses_the_home_timezone_offset(
        self, client, manager, storage
    ):
        client.application.config["TIMEZONE"] = "America/Phoenix"

        upload(client, captured_at=None, duration="60")

        saved = manager.add_clip.call_args.kwargs
        assert saved["captured_offset_minutes"] == -420
        assert saved["captured_at"].utcoffset() == timedelta(hours=-7)

    def test_estimated_time_without_timezone_setting_is_utc(
        self, client, manager, storage
    ):
        upload(client, captured_at=None, duration="60")

        assert manager.add_clip.call_args.kwargs["captured_offset_minutes"] == 0

    def test_time_approximate_can_be_sent(self, client, manager, storage):
        upload(client, time_approximate="TRUE")

        assert manager.add_clip.call_args.kwargs["time_approximate"] is True

    def test_utc_z_suffix_is_accepted(self, client, manager, storage):
        response = upload(client, captured_at="2026-12-05T06:58:00Z")

        assert response.status_code == 201
        assert manager.add_clip.call_args.kwargs["captured_at"] == datetime(
            2026, 12, 5, 6, 58, tzinfo=timezone.utc
        )

    @pytest.mark.parametrize(
        "kwargs, message",
        [
            ({"file": None}, "file is required"),
            ({"file": (b"audio", "clip.mp3")}, "file must be .wav or .m4a"),
            ({"clip_id": "not-a-uuid"}, "clip_id must be a UUID"),
            ({"clip_id": None}, "clip_id must be a UUID"),
            ({"duration": "abc"}, "duration must be a number of seconds"),
            ({"duration": None}, "duration must be a number of seconds"),
            ({"duration": "0"}, "more than 0"),
            ({"duration": "-5"}, "more than 0"),
            ({"duration": "nan"}, "more than 0"),
            ({"duration": "90000"}, "at most 24 hours"),
            ({"captured_at": "yesterday"}, "ISO 8601"),
            ({"captured_at": "2026-12-04T23:58:00"}, "must include a timezone"),
            ({"time_approximate": "maybe"}, "true or false"),
            ({"file": (b"", "clip.m4a")}, "file is empty"),
        ],
    )
    def test_invalid_input_returns_400_and_saves_nothing(
        self, client, manager, storage, kwargs, message
    ):
        response = upload(client, **kwargs)

        assert response.status_code == 400
        assert message in response.get_json()["error"]
        manager.add_clip.assert_not_called()
        storage.upload_file.assert_not_called()

    def test_file_over_the_limit_returns_413(self, client, manager, storage):
        with patch("dashboard.src.timeline.MAX_UPLOAD_BYTES", 1024):
            response = upload(client, file=(b"x" * 4096, "clip.m4a"))

        assert response.status_code == 413
        assert "error" in response.get_json()
        storage.upload_file.assert_not_called()

    def test_storage_failure_returns_500_and_saves_no_row(
        self, client, manager, storage
    ):
        storage.upload_file.side_effect = Exception("MinIO down")

        response = upload(client)

        assert response.status_code == 500
        assert response.get_json() == {"error": "Failed to store clip"}
        manager.add_clip.assert_not_called()

    def test_database_failure_returns_500_and_rolls_back(
        self, client, manager, storage, mock_db
    ):
        manager.add_clip.side_effect = Exception("database down")

        response = upload(client)

        assert response.status_code == 500
        assert response.get_json() == {"error": "Failed to save clip"}
        mock_db.rollback.assert_called_once()

    def test_get_is_not_allowed(self, client):
        assert client.get("/timeline/clips").status_code == 405


class TestAmbientAudioStaysAway:
    @pytest.mark.parametrize(
        "package",
        [
            Path(timeline_module.__file__).parent,
            # The timeline transcribes through speech/, so it is held to the
            # same rule.
            Path(speech_module.__file__).parent,
        ],
        ids=["timeline", "speech"],
    )
    def test_code_never_imports_the_agent_or_printer(self, package):
        """Timeline recordings must never reach the home agent or the printer."""
        forbidden = ("dashboard.src.ai", "dashboard.src.prints")

        for path in package.rglob("*.py"):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                elif isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                else:
                    continue
                for name in names:
                    assert not name.startswith(forbidden), f"{path} imports {name}"


class TestWakesTheWorker:
    @pytest.fixture
    def wake(self):
        with patch("dashboard.src.timeline.wake_timeline_worker") as wake:
            yield wake

    def test_new_clip_wakes_the_worker(self, client, manager, storage, wake):
        assert upload(client).status_code == 201
        wake.assert_called_once()

    def test_repeated_clip_does_not(self, client, manager, storage, wake):
        manager.get_clip.return_value = stored_clip(status="done")

        assert upload(client).status_code == 200
        wake.assert_not_called()


class TestGetDay:
    def _clip(self, status="done", last_error=None, **fields):
        return stored_clip(
            status=status,
            id=1,
            captured_offset_minutes=-420,
            last_error=last_error,
            **fields,
        )

    def _segment(self, text="hello", start_ms=0, end_ms=182400):
        return SimpleNamespace(start_ms=start_ms, end_ms=end_ms, text=text)

    def test_returns_the_days_clips_in_their_own_offset(self, client, manager):
        manager.clips_for_day.return_value = [(self._clip(), [self._segment()])]

        response = client.get("/timeline?day=2026-12-04")

        assert response.status_code == 200
        assert response.get_json() == {
            "day": "2026-12-04",
            "clips": [
                {
                    "clip_id": CLIP_ID,
                    "status": "done",
                    "captured_at": "2026-12-04T23:58:00-07:00",
                    "duration": 182.4,
                    "time_approximate": False,
                    "error": None,
                    "segments": [
                        {
                            "start": 0.0,
                            "end": 182.4,
                            "started_at": "2026-12-04T23:58:00-07:00",
                            "text": "hello",
                        }
                    ],
                }
            ],
        }
        manager.clips_for_day.assert_called_once_with(datetime(2026, 12, 4).date())

    def test_segment_start_is_added_to_the_clip_start(self, client, manager):
        segment = self._segment(start_ms=61500, end_ms=90000)
        manager.clips_for_day.return_value = [(self._clip(), [segment])]

        clip = client.get("/timeline?day=2026-12-04").get_json()["clips"][0]

        assert clip["segments"][0]["start"] == 61.5
        assert clip["segments"][0]["started_at"] == "2026-12-04T23:59:01.500000-07:00"

    def test_failed_clip_reports_its_error(self, client, manager):
        clip = self._clip(status="failed", last_error="Recording was rejected")
        manager.clips_for_day.return_value = [(clip, [])]

        clip = client.get("/timeline?day=2026-12-04").get_json()["clips"][0]

        assert clip["error"] == "Recording was rejected"
        assert clip["segments"] == []

    def test_pending_retry_hides_the_last_error(self, client, manager):
        clip = self._clip(status="pending", last_error="Transcription failed")
        manager.clips_for_day.return_value = [(clip, [])]

        clip = client.get("/timeline?day=2026-12-04").get_json()["clips"][0]

        assert clip["error"] is None

    def test_empty_day(self, client, manager):
        manager.clips_for_day.return_value = []

        response = client.get("/timeline?day=2026-12-04")

        assert response.get_json() == {"day": "2026-12-04", "clips": []}

    @pytest.mark.parametrize(
        "query", ["", "?day=", "?day=2026-13-01", "?day=20261204", "?day=12/04/2026"]
    )
    def test_missing_or_bad_day_is_400(self, client, manager, query):
        response = client.get(f"/timeline{query}")

        assert response.status_code == 400
        assert "YYYY-MM-DD" in response.get_json()["error"]
        manager.clips_for_day.assert_not_called()


class TestGetClipAudio:
    AUDIO = b"0123456789" * 10
    URL = f"/timeline/clips/{CLIP_ID}/audio"

    @pytest.fixture
    def stored(self, manager, storage):
        manager.get_clip.return_value = stored_clip()
        storage.read_file.return_value = self.AUDIO
        return manager

    def test_returns_the_audio(self, client, stored, storage):
        response = client.get(self.URL)

        assert response.status_code == 200
        assert response.data == self.AUDIO
        assert response.mimetype == "audio/mp4"
        assert response.headers["Accept-Ranges"] == "bytes"
        assert response.headers["ETag"] == f'"{CLIP_ID}"'
        assert "private" in response.headers["Cache-Control"]
        storage.read_file.assert_called_once_with(f"{CLIP_ID}.m4a", "timeline")

    def test_wav_type(self, client, stored):
        stored.get_clip.return_value = stored_clip(filename=f"{CLIP_ID}.wav")

        assert client.get(self.URL).mimetype == "audio/wav"

    def test_range_request_returns_part(self, client, stored):
        response = client.get(self.URL, headers={"Range": "bytes=10-19"})

        assert response.status_code == 206
        assert response.data == self.AUDIO[10:20]
        assert response.headers["Content-Range"] == f"bytes 10-19/{len(self.AUDIO)}"

    def test_matching_etag_is_304(self, client, stored):
        response = client.get(self.URL, headers={"If-None-Match": f'"{CLIP_ID}"'})

        assert response.status_code == 304

    def test_unknown_clip_is_404(self, client, manager, storage):
        response = client.get(self.URL)

        assert response.status_code == 404
        assert response.get_json() == {"error": "Clip not found"}
        storage.read_file.assert_not_called()

    def test_invalid_id_is_404(self, client, manager):
        response = client.get("/timeline/clips/not-a-uuid/audio")

        assert response.status_code == 404
        manager.get_clip.assert_not_called()

    def test_missing_object_is_404(self, client, stored, storage):
        error = Exception("gone")
        error.code = "NoSuchKey"
        storage.read_file.side_effect = error

        response = client.get(self.URL)

        assert response.status_code == 404
        assert response.get_json() == {"error": "Audio not found"}

    def test_storage_failure_is_500_without_details(self, client, stored, storage):
        storage.read_file.side_effect = Exception("connection refused to minio")

        response = client.get(self.URL)

        assert response.status_code == 500
        assert response.get_json() == {"error": "Failed to read audio"}
