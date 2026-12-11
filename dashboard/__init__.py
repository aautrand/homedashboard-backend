import os
from logging import getLogger

from flask import Flask, request

from dashboard.src.ai.clients import ollama_client
from dashboard.src.db import create_session
from dashboard.src.e2e.envelope import parse_keys
from dashboard.src.message_broker.clients.base import get_message_broker_client
from dashboard.src.recipes.clients import tandoor_client
from dashboard.src.speech import openai_transcription_client
from dashboard.src.utils.helpers import get_version
from dashboard.src.utils.logging import setup_logging


def setup_config(app):
    app.config["APPLE_USER"] = os.getenv("APPLE_USER")
    app.config["APPLE_DASHBOARD_SECRET"] = os.getenv("APPLE_DASHBOARD_SECRET")
    app.config["CALDAV_ICLOUD_URL"] = os.getenv("CALDAV_ICLOUD_URL")
    app.config["MAIN_CALENDAR"] = os.getenv("MAIN_CALENDAR")
    app.config["RABBITMQ_HOST"] = os.getenv("RABBITMQ_HOST")
    app.config["RABBITMQ_USER"] = os.getenv("RABBITMQ_USER")
    app.config["RABBITMQ_PASSWORD"] = os.getenv("RABBITMQ_PASSWORD")
    app.config["LAT_LONG"] = os.getenv("LAT_LONG")
    app.config["ANTHROPIC_API_KEY"] = os.getenv("ANTHROPIC_API_KEY") or os.getenv(
        "ANTHROPIC_KEY"
    )
    app.config["ANTHROPIC_WORKSPACE_ID"] = os.getenv("ANTHROPIC_WORKSPACE_ID")
    app.config["OPENAI_API_KEY"] = os.getenv("OPENAI_API_KEY")
    app.config["OPENAI_STT_MODEL"] = os.getenv(
        "OPENAI_STT_MODEL", openai_transcription_client.DEFAULT_MODEL
    )
    app.config["OLLAMA_HOST"] = os.getenv("OLLAMA_HOST", ollama_client.DEFAULT_HOST)
    app.config["MINIO_EVENT_TOKEN"] = os.getenv("MINIO_EVENT_TOKEN")
    app.config["TANDOOR_URL"] = os.getenv("TANDOOR_URL", tandoor_client.DEFAULT_URL)
    app.config["TANDOOR_API_TOKEN"] = os.getenv("TANDOOR_API_TOKEN")
    # IANA name, e.g. "America/Denver"; unset falls back to server time (UTC).
    app.config["TIMEZONE"] = os.getenv("TIMEZONE")
    app.config["DB_HOST"] = os.getenv("DB_HOST")
    app.config["DB_PORT"] = os.getenv("DB_PORT")
    app.config["DB_USER"] = os.getenv("DB_USER")
    app.config["DB_PASSWORD"] = os.getenv("DB_PASSWORD")
    app.config["DB_NAME"] = os.getenv("DB_NAME")
    app.config["OPEN_WEATHER_API_KEY"] = os.getenv("OPEN_WEATHER_API_KEY")
    app.config["E2E_KEYS"] = _read_e2e_keys(os.getenv("E2E_KEYS", ""))
    # Background thread for POST /ai/commands; on unless set to false/0/off/no.
    app.config["COMMAND_WORKER_ENABLED"] = _env_flag("COMMAND_WORKER_ENABLED", True)
    # Background thread that transcribes timeline clips, and its model.
    app.config["TIMELINE_WORKER_ENABLED"] = _env_flag("TIMELINE_WORKER_ENABLED", True)
    # The flashcard pop quiz at the bottom of the daily receipt. Off unless set.
    app.config["DAILY_PRINT_POP_QUIZ"] = _env_flag("DAILY_PRINT_POP_QUIZ", False)
    app.config["TIMELINE_STT_MODEL"] = os.getenv(
        "TIMELINE_STT_MODEL", openai_transcription_client.DEFAULT_MODEL
    )


def _env_flag(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off")


def _read_e2e_keys(raw: str) -> dict:
    """Keys for /e2e. A bad setting refuses every envelope rather than stopping
    the whole app; the error names the key id, never the key."""
    try:
        return parse_keys(raw)
    except ValueError as e:
        getLogger(__name__).error(f"E2E_KEYS ignored, /e2e refuses everything: {e}")
        return {}


def register_blueprints(app):
    from dashboard.src.ai import ai
    from dashboard.src.audio import audio
    from dashboard.src.calendars import calendar
    from dashboard.src.data import data
    from dashboard.src.e2e import e2e, guard_tunnel
    from dashboard.src.learning import learning
    from dashboard.src.prints import prints
    from dashboard.src.quotes import quotes
    from dashboard.src.recipes import recipes
    from dashboard.src.tasks import tasks
    from dashboard.src.timeline import timeline
    from dashboard.src.weather import weather

    app.register_blueprint(weather)
    app.register_blueprint(calendar)
    app.register_blueprint(tasks)
    app.register_blueprint(ai)
    app.register_blueprint(audio)
    app.register_blueprint(learning)
    app.register_blueprint(prints)
    app.register_blueprint(data)
    app.register_blueprint(quotes)
    app.register_blueprint(recipes)
    app.register_blueprint(timeline)
    app.register_blueprint(e2e)
    guard_tunnel(app)

    from dashboard.src.audio import sock

    sock.init_app(app)


def setup_message_broker(app):
    with app.app_context():
        message_broker_client = get_message_broker_client()
        app.config["message_broker_client"] = message_broker_client


def configure_db(app):

    @app.before_request
    def start_session():
        session = create_session(app)
        request.db = session

    @app.teardown_request
    def remove_session(exception):
        db = getattr(request, "db", None)
        if exception:
            db.rollback()
        else:
            db.commit()

        db.close()


def create_app():

    app = Flask(__name__)

    @app.route("/info")
    def info():
        app_info = {"version": get_version()}

        return app_info

    # Configuration
    setup_config(app)
    setup_logging()
    setup_message_broker(app)
    configure_db(app)
    # Register blueprints
    register_blueprints(app)

    from dashboard.src.ai.command_worker import start_command_worker

    start_command_worker(app)

    from dashboard.src.timeline.worker import start_timeline_worker

    start_timeline_worker(app)

    return app
