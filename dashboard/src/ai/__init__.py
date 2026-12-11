import hmac
import io
import logging
import os
import tempfile
import uuid
from datetime import datetime
from urllib.parse import unquote_plus

from flask import Blueprint, current_app, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge

from dashboard.src.prints.printer import get_receipt_printer
from dashboard.src.storage import AUDIO_BUCKET, TIMELINE_BUCKET, get_storage_client

from .agents.home_agent import get_home_agent, get_local_timezone
from .agents.voice_agent import process_voice_query
from .clients import get_ai_client
from .command_worker import wake_command_worker
from .voice_command_manager import VoiceCommandManager
from .voice_query_manager import VoiceQueryManager

logger = logging.getLogger(__name__)

ai = Blueprint("ai", __name__, url_prefix="/ai")


@ai.route("/message", methods=["POST"])
def message():
    data = request.get_json()

    if not data or "message" not in data:
        return jsonify({"error": "Message is required"}), 400

    user_message = data["message"]

    try:
        llm_response = get_ai_client("ollama").generate_response(user_message)
    except Exception as e:
        logger.error(f"Error processing message: {e}")
        return jsonify({"error": "Failed to process message"}), 500

    return jsonify(
        {
            "status": "Message received and processed",
            "user_message": user_message,
            "llm_response": llm_response,
        }
    )


def _run_voice_query(audio, filename: str) -> dict:
    """Run the voice pipeline with production dependencies for this request."""
    return process_voice_query(
        audio,
        filename,
        transcriber=get_ai_client("openai"),
        agent=get_home_agent(request.db),
        voice_queries=VoiceQueryManager(request.db),
        printer=get_receipt_printer(),
        tz=get_local_timezone(),
    )


@ai.route("/agent", methods=["POST"])
def agent_message():
    """Send a text request to the home agent. Useful for testing without audio."""
    data = request.get_json(silent=True)
    if not data or not data.get("message"):
        return jsonify({"error": "Message is required"}), 400

    try:
        response = get_home_agent(request.db).respond(data["message"])
    except Exception as e:
        logger.error(f"Agent failed: {e}")
        return jsonify({"error": "Failed to process message"}), 500

    return jsonify({"message": data["message"], "response": response})


@ai.route("/audio/upload", methods=["POST"])
def upload_audio():
    if "file" not in request.files:
        return jsonify({"error": "No file provided"}), 400

    file = request.files["file"]

    if file.filename == "":
        return jsonify({"error": "No file selected"}), 400

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    unique_id = uuid.uuid4().hex[:8]
    ext = os.path.splitext(file.filename)[1] if file.filename else ".m4a"
    remote_filename = f"{timestamp}_{unique_id}{ext}"

    temp_file = None
    try:
        temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=ext)
        file.save(temp_file.name)
        temp_file.close()

        url = get_storage_client("minio").upload_file(
            temp_file.name, remote_filename, bucket=AUDIO_BUCKET
        )

        with open(temp_file.name, "rb") as audio:
            result = _run_voice_query(audio, remote_filename)

        return (
            jsonify(
                {"status": "success", "filename": remote_filename, "url": url, **result}
            ),
            201,
        )
    except Exception as e:
        logger.error(f"Failed to process audio upload: {e}")
        return jsonify({"error": "Failed to process audio"}), 500
    finally:
        if temp_file and os.path.exists(temp_file.name):
            os.unlink(temp_file.name)


def _is_authorized_event() -> bool:
    """Check the bearer token MinIO sends with each notification."""
    token = current_app.config.get("MINIO_EVENT_TOKEN")
    if not token:
        return False
    return hmac.compare_digest(
        request.headers.get("Authorization", ""), f"Bearer {token}"
    )


@ai.route("/audio/events", methods=["POST"])
def audio_events():
    """MinIO bucket notification webhook: answer each newly stored recording.

    Configure MinIO's notify_webhook with auth_token set to MINIO_EVENT_TOKEN.
    Recordings already in voice_queries are skipped, since MinIO may deliver
    the same event more than once. Ambient recordings (TIMELINE_BUCKET) are
    ignored even if MinIO is configured to send them here: they are not
    commands and must never reach the agent.
    """
    if not _is_authorized_event():
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}
    voice_queries = VoiceQueryManager(request.db)
    storage = get_storage_client("minio")
    processed = []

    for record in data.get("Records", []):
        bucket = record["s3"]["bucket"]["name"]
        # Object keys arrive URL-encoded ("audio%2Fclip.wav").
        filename = unquote_plus(record["s3"]["object"]["key"])

        if bucket == TIMELINE_BUCKET:
            logger.warning(f"Ignoring event for ambient recording {filename}")
            continue

        if voice_queries.is_processed(filename):
            logger.info(f"Skipping already processed recording {filename}")
            continue

        if VoiceCommandManager(request.db).is_command_file(filename):
            # The command worker runs it; running it here too would act twice.
            logger.info(f"Skipping queued voice command {filename}")
            continue

        try:
            audio = io.BytesIO(storage.read_file(filename, bucket))
            result = _run_voice_query(audio, filename)
        except Exception as e:
            logger.error(f"Failed to process recording {filename}: {e}")
            return jsonify({"error": "Failed to process audio"}), 500

        processed.append({"filename": filename, **result})

    return jsonify({"status": "ok", "processed": processed})


# Formats OpenAI's transcription endpoint accepts.
COMMAND_EXTENSIONS = {
    ".flac",
    ".m4a",
    ".mp3",
    ".mp4",
    ".mpeg",
    ".mpga",
    ".oga",
    ".ogg",
    ".wav",
    ".webm",
}
# OpenAI's per-file transcription limit.
MAX_COMMAND_BYTES = 25 * 1024 * 1024


def _iso(value):
    return value.isoformat() if value is not None else None


def _command_json(command) -> dict:
    return {
        "command_id": str(command.command_id),
        "status": command.status,
        "transcription": command.transcription,
        "reply": command.reply,
        "error": command.error,
        "created_at": _iso(command.created_at),
        "finished_at": _iso(command.finished_at),
    }


@ai.route("/commands", methods=["POST"])
def create_command():
    """Queue a voice command and answer at once; the command worker runs it.

    202 when queued. 200 with the current state when this command_id is
    already stored, so a retry never runs a command twice. Poll
    GET /ai/commands/<command_id> for the transcription and reply.
    """
    request.max_content_length = MAX_COMMAND_BYTES
    try:
        form, file = request.form, request.files.get("file")
    except RequestEntityTooLarge:
        return jsonify({"error": "file is larger than 25 MB"}), 413

    if file is None or not file.filename:
        return jsonify({"error": "file is required"}), 400
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in COMMAND_EXTENSIONS:
        return jsonify({"error": "file type is not supported"}), 400
    try:
        command_id = uuid.UUID(form.get("command_id", ""))
    except ValueError:
        return jsonify({"error": "command_id must be a UUID"}), 400

    manager = VoiceCommandManager(request.db)
    existing = manager.get(command_id)
    if existing is not None:
        return jsonify(_command_json(existing)), 200

    # Named after command_id, so a retry overwrites the same object.
    filename = f"{command_id}{ext}"
    temp_file = None
    try:
        temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=ext)
        file.save(temp_file.name)
        temp_file.close()
        if os.path.getsize(temp_file.name) == 0:
            return jsonify({"error": "file is empty"}), 400
        get_storage_client("minio").upload_file(
            temp_file.name, filename, bucket=AUDIO_BUCKET
        )
    except Exception as e:
        logger.error(f"Failed to store voice command {command_id}: {e}")
        return jsonify({"error": "Failed to store command"}), 500
    finally:
        if temp_file and os.path.exists(temp_file.name):
            os.unlink(temp_file.name)

    try:
        command, created = manager.add(command_id, filename)
    except Exception as e:
        request.db.rollback()
        logger.error(f"Failed to save voice command {command_id}: {e}")
        return jsonify({"error": "Failed to save command"}), 500

    if not created:
        # A simultaneous copy stored it first.
        return jsonify(_command_json(command)), 200

    wake_command_worker(current_app)
    logger.info(f"Queued voice command {command_id}")
    return jsonify(_command_json(command)), 202


@ai.route("/commands/<command_id>", methods=["GET"])
def get_command(command_id):
    try:
        command_uuid = uuid.UUID(command_id)
    except ValueError:
        return jsonify({"error": "Command not found"}), 404

    command = VoiceCommandManager(request.db).get(command_uuid)
    if command is None:
        return jsonify({"error": "Command not found"}), 404
    return jsonify(_command_json(command)), 200
