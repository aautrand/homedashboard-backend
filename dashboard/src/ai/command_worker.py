"""Background thread that runs voice commands queued by POST /ai/commands.

It lives inside the backend process, with the database as the queue, so
there is nothing extra to deploy. POST /ai/commands wakes it as soon as a
command is stored; it also checks every few seconds, in case another process
stored one. Each Gunicorn worker runs one of these threads; SKIP LOCKED keeps
them from taking the same command.

A failed command is not retried: the agent may already have acted (added a
todo, printed) before the failure.
"""

import io
import logging
import threading
from datetime import datetime, timezone

from dashboard.src.message_broker.clients.base import (
    MessageBrokerClient,
    get_message_broker_client,
)
from dashboard.src.prints.printer import ReceiptPrinter
from dashboard.src.storage import AUDIO_BUCKET, get_storage_client

from .agents.home_agent import get_home_agent, get_local_timezone
from .agents.voice_agent import process_voice_query
from .clients import get_ai_client
from .voice_command_manager import VoiceCommandManager
from .voice_query_manager import VoiceQueryManager

logger = logging.getLogger(__name__)

EXTENSION_KEY = "command_worker"
POLL_SECONDS = 5.0

READ_ERROR = "The recording could not be read"
RUN_ERROR = "The command could not be completed"


class ThreadBroker(MessageBrokerClient):
    """A RabbitMQ connection owned by one thread for one command.

    The app's shared connection belongs to the request thread (pika is not
    thread-safe). This one connects on the first publish, so an unreachable
    RabbitMQ only fails the print, never the command.
    """

    def __init__(self, connect=get_message_broker_client):
        self._connect = connect
        self._client = None

    def publish(self, exchange: str, routing_key: str, body: str) -> None:
        if self._client is None:
            self._client = self._connect()
        self._client.publish(exchange, routing_key, body)

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                logger.warning("Failed to close the command worker's broker")
            self._client = None


def run_voice_command(db, audio, filename: str, printer: ReceiptPrinter) -> dict:
    """The voice pipeline with production dependencies. Requires an app context."""
    return process_voice_query(
        audio,
        filename,
        transcriber=get_ai_client("openai"),
        agent=get_home_agent(db, printer=printer),
        voice_queries=VoiceQueryManager(db),
        printer=printer,
        tz=get_local_timezone(),
        print_reply=False,
    )


def _now() -> datetime:
    return datetime.now(timezone.utc)


class CommandWorker:
    def __init__(
        self,
        app,
        session_factory,
        poll_seconds: float = POLL_SECONDS,
        pipeline=run_voice_command,
        storage_factory=lambda: get_storage_client("minio"),
        broker_factory=ThreadBroker,
        now=_now,
    ):
        self.app = app
        self.session_factory = session_factory
        self.poll_seconds = poll_seconds
        self.pipeline = pipeline
        self.storage_factory = storage_factory
        self.broker_factory = broker_factory
        self.now = now
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self._thread = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._run, name="command-worker", daemon=True
        )
        self._thread.start()

    def wake(self) -> None:
        """Run queued commands now instead of at the next check."""
        self._wake.set()

    def stop(self, timeout: float = None) -> None:
        self._stopping.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self) -> None:
        logger.info("Command worker started")
        while not self._stopping.is_set():
            try:
                while not self._stopping.is_set() and self.run_once():
                    pass
            except Exception:
                # Keep the thread alive: the database may be back next time.
                logger.exception("Command worker check failed")
            self._wake.wait(self.poll_seconds)
            self._wake.clear()

    def run_once(self) -> bool:
        """Expire stale commands, then run the oldest pending one.

        Returns:
            Whether a command was run, so the caller knows to look again.
        """
        with self.app.app_context():
            db = self.session_factory()
            try:
                manager = VoiceCommandManager(db)
                expired = manager.expire_stale(self.now())
                if expired:
                    logger.warning(f"Failed {expired} stale voice command(s)")
                command = manager.claim_next(self.now())
                if command is None:
                    return False
                self._process(db, manager, command)
                return True
            finally:
                db.close()

    def _process(self, db, manager: VoiceCommandManager, command) -> None:
        command_id, filename = command.command_id, command.filename
        logger.info(f"Running voice command {command_id}")

        try:
            audio = io.BytesIO(self.storage_factory().read_file(filename, AUDIO_BUCKET))
        except Exception as e:
            logger.error(f"Failed to read voice command {command_id}: {e}")
            db.rollback()
            manager.fail(command, READ_ERROR, self.now())
            return

        broker = self.broker_factory()
        try:
            result = self.pipeline(db, audio, filename, ReceiptPrinter(broker))
        except Exception as e:
            logger.error(f"Voice command {command_id} failed: {e}")
            # Undo whatever the agent half-did in this session, then record
            # the failure on a clean one.
            db.rollback()
            manager.fail(command, RUN_ERROR, self.now())
            return
        finally:
            broker.close()

        # Also commits the voice_queries row and the agent's changes.
        manager.finish(
            command, result["transcription"], result["llm_response"], self.now()
        )
        logger.info(f"Finished voice command {command_id}")


def start_command_worker(app):
    """Start the worker unless COMMAND_WORKER_ENABLED is off.

    Called from create_app(), so it runs once per Gunicorn worker process.
    Tests and `make migrate` never call create_app().
    """
    if not app.config.get("COMMAND_WORKER_ENABLED"):
        logger.info("Command worker disabled")
        return None

    from dashboard.src.db import create_session_factory

    worker = CommandWorker(app, create_session_factory(app))
    app.extensions[EXTENSION_KEY] = worker
    worker.start()
    return worker


def wake_command_worker(app) -> None:
    worker = app.extensions.get(EXTENSION_KEY)
    if worker is not None:
        worker.wake()
