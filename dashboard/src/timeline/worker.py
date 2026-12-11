"""Background thread that transcribes timeline recordings.

It lives inside the backend process, with the database as the queue, so
there is nothing extra to deploy. POST /timeline/clips wakes it when a clip is
stored; it also checks every minute, which picks up scheduled retries and
clips stored by another process. SKIP LOCKED keeps several workers from taking
the same clip.

The transcript only goes into timeline_segments. It is never logged, never
sent to the home agent, a tool or the printer, which is why this module may
not import dashboard.src.ai or dashboard.src.prints (a test enforces it). For
the same reason it builds its own transcription client instead of using
get_ai_client().
"""

import io
import logging
import threading
from datetime import datetime, timezone

from dashboard.src.speech.openai_transcription_client import (
    OpenAITranscriptionClient,
    TranscriptionFailed,
)
from dashboard.src.storage import TIMELINE_BUCKET, get_storage_client

from .timeline_manager import TimelineManager

logger = logging.getLogger(__name__)

EXTENSION_KEY = "timeline_worker"
POLL_SECONDS = 60.0

# Short, readable reasons shown in the app. Never exception text, which can
# carry OpenAI's response.
READ_ERROR = "The recording could not be read"
REJECTED_ERROR = (
    "The transcription service could not use this recording "
    "(it may be too long or in an unsupported format)"
)
TRANSCRIBE_ERROR = "Transcription failed"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def transcriber_from_config(config) -> OpenAITranscriptionClient:
    return OpenAITranscriptionClient(
        api_key=config.get("OPENAI_API_KEY"), model=config["TIMELINE_STT_MODEL"]
    )


class TimelineWorker:
    def __init__(
        self,
        app,
        session_factory,
        transcriber,
        poll_seconds: float = POLL_SECONDS,
        storage_factory=lambda: get_storage_client("minio"),
        now=_now,
    ):
        """
        Args:
            transcriber: Exposes transcribe(audio, filename=...) -> str.
        """
        self.app = app
        self.session_factory = session_factory
        self.transcriber = transcriber
        self.poll_seconds = poll_seconds
        self.storage_factory = storage_factory
        self.now = now
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._thread = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name="timeline-worker", daemon=True
        )
        self._thread.start()

    def wake(self) -> None:
        """Transcribe queued clips now instead of at the next check."""
        self._wake.set()

    def stop(self, timeout: float = None) -> None:
        self._stopping.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self) -> None:
        logger.info("Timeline worker started")
        while not self._stopping.is_set():
            try:
                while not self._stopping.is_set() and self.run_once():
                    pass
            except Exception:
                # Keep the thread alive: the database may be back next time.
                logger.exception("Timeline worker check failed")
            self._wake.wait(self.poll_seconds)
            self._wake.clear()

    def run_once(self) -> bool:
        """Recover cut-off clips, then transcribe the oldest one that is due.

        Returns:
            Whether a clip was handled, so the caller knows to look again.
        """
        with self.app.app_context():
            db = self.session_factory()
            try:
                manager = TimelineManager(db)
                recovered = manager.recover_stale(self.now())
                if recovered:
                    logger.warning(f"Recovered {recovered} interrupted clip(s)")
                clip = manager.claim_next(self.now())
                if clip is None:
                    return False
                self._process(db, manager, clip)
                return True
            finally:
                db.close()

    def _process(self, db, manager: TimelineManager, clip) -> None:
        clip_id = clip.clip_id
        logger.info(f"Transcribing clip {clip_id} (attempt {clip.attempts})")

        try:
            audio = self.storage_factory().read_file(clip.filename, TIMELINE_BUCKET)
        except Exception as e:
            logger.error(f"Failed to read clip {clip_id}: {e}")
            db.rollback()
            manager.fail_attempt(clip, READ_ERROR, self.now())
            return

        try:
            text = self.transcriber.transcribe(
                io.BytesIO(audio), filename=clip.filename
            )
        except TranscriptionFailed as e:
            # The message can hold OpenAI's reply but never the transcript.
            logger.error(f"Failed to transcribe clip {clip_id}: {e}")
            db.rollback()
            if e.file_rejected:
                manager.fail_attempt(clip, REJECTED_ERROR, self.now(), final=True)
            else:
                manager.fail_attempt(clip, TRANSCRIBE_ERROR, self.now())
            return
        except Exception as e:
            logger.error(f"Failed to transcribe clip {clip_id}: {e}")
            db.rollback()
            manager.fail_attempt(clip, TRANSCRIBE_ERROR, self.now())
            return

        manager.finish_clip(clip, text, self.now())
        # The length only: the text itself must never reach the logs.
        logger.info(f"Transcribed clip {clip_id} ({len(text)} characters)")


def start_timeline_worker(app):
    """Start the worker unless TIMELINE_WORKER_ENABLED is off.

    Called from create_app(), so it runs once per Gunicorn worker process.
    Tests and `make migrate` never call create_app().
    """
    if not app.config.get("TIMELINE_WORKER_ENABLED"):
        logger.info("Timeline worker disabled")
        return None

    from dashboard.src.db import create_session_factory

    worker = TimelineWorker(
        app, create_session_factory(app), transcriber_from_config(app.config)
    )
    app.extensions[EXTENSION_KEY] = worker
    worker.start()
    return worker


def wake_timeline_worker(app) -> None:
    worker = app.extensions.get(EXTENSION_KEY)
    if worker is not None:
        worker.wake()
