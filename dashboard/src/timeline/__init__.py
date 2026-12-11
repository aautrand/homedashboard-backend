"""Timeline recordings: stored, later transcribed into a timeline.

Started and stopped with the pendant's single tap. These recordings are not
voice commands (those are a double tap, sent to /ai). Nothing in this module
may call the home agent, its tools or the printer.
"""

import io
import math
import os
import tempfile
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from logging import getLogger
from zoneinfo import ZoneInfo

from flask import Blueprint, current_app, jsonify, request, send_file
from werkzeug.exceptions import RequestEntityTooLarge

from dashboard.src.storage import TIMELINE_BUCKET, get_storage_client

from .timeline_manager import TimelineManager
from .worker import wake_timeline_worker

logger = getLogger(__name__)
timeline = Blueprint("timeline", __name__, url_prefix="/timeline")

ALLOWED_EXTENSIONS = {".wav", ".m4a"}
AUDIO_TYPES = {".m4a": "audio/mp4", ".wav": "audio/wav"}
# Matches the transcription service's per-file limit.
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
MAX_DURATION_SECONDS = 24 * 60 * 60


class InvalidClip(ValueError):
    """The upload's fields cannot be used; the message says why."""


@dataclass
class ClipUpload:
    clip_id: uuid.UUID
    ext: str
    captured_at: datetime
    duration_ms: int
    time_approximate: bool
    # False when captured_at was estimated from the time received, which
    # differs on every retry and so cannot be compared with a stored clip.
    captured_at_sent: bool = True

    @property
    def filename(self) -> str:
        return f"{self.clip_id}{self.ext}"

    @property
    def offset_minutes(self) -> int:
        """The UTC offset captured_at was given in, which PostgreSQL drops."""
        return int(self.captured_at.utcoffset().total_seconds() // 60)


def local_zone(name):
    """The TIMEZONE setting as a tzinfo, or UTC when unset."""
    return ZoneInfo(name) if name else timezone.utc


def _parse_bool(raw: str, field: str) -> bool:
    value = raw.strip().lower()
    if value not in ("true", "false"):
        raise InvalidClip(f"{field} must be true or false")
    return value == "true"


def parse_clip_upload(form, file, now: datetime) -> ClipUpload:
    """Validate the multipart fields of POST /timeline/clips.

    Without captured_at the start is estimated as the time received minus the
    duration and marked approximate. That estimate is wrong for clips uploaded
    late, which is why the phone should send captured_at when it can.
    """
    if file is None or not file.filename:
        raise InvalidClip("file is required")
    ext = os.path.splitext(file.filename)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise InvalidClip("file must be .wav or .m4a")

    try:
        clip_id = uuid.UUID(form.get("clip_id", ""))
    except ValueError:
        raise InvalidClip("clip_id must be a UUID") from None

    try:
        duration = float(form.get("duration", ""))
    except ValueError:
        raise InvalidClip("duration must be a number of seconds") from None
    if not math.isfinite(duration) or not 0 < duration <= MAX_DURATION_SECONDS:
        raise InvalidClip("duration must be more than 0 and at most 24 hours")

    time_approximate = _parse_bool(
        form.get("time_approximate", "false"), "time_approximate"
    )

    raw_captured_at = form.get("captured_at", "").strip()
    captured_at_sent = bool(raw_captured_at)
    if captured_at_sent:
        try:
            captured_at = datetime.fromisoformat(raw_captured_at)
        except ValueError:
            raise InvalidClip("captured_at must be an ISO 8601 time") from None
        if captured_at.utcoffset() is None:
            raise InvalidClip("captured_at must include a timezone")
    else:
        captured_at = now - timedelta(seconds=duration)
        time_approximate = True

    return ClipUpload(
        clip_id=clip_id,
        ext=ext,
        captured_at=captured_at,
        duration_ms=round(duration * 1000),
        time_approximate=time_approximate,
        captured_at_sent=captured_at_sent,
    )


def mismatched_fields(clip, upload: ClipUpload) -> list[str]:
    """Fields where a repeated upload disagrees with the clip already stored.

    A true retry sends the same details, so any difference means the phone
    reused a clip_id for another recording.
    """
    fields = []
    if clip.filename != upload.filename:
        fields.append("file")
    if clip.duration_ms != upload.duration_ms:
        fields.append("duration")
    if upload.captured_at_sent:
        if clip.captured_at != upload.captured_at:
            fields.append("captured_at")
        if clip.time_approximate != upload.time_approximate:
            fields.append("time_approximate")
    return fields


def parse_day(raw) -> date:
    """The ?day= query parameter, strictly YYYY-MM-DD."""
    try:
        return datetime.strptime(raw or "", "%Y-%m-%d").date()
    except ValueError:
        raise InvalidClip("day must be a date as YYYY-MM-DD") from None


def _seconds(ms: int) -> float:
    return round(ms / 1000, 3)


def _clip_view(clip, segments) -> dict:
    """One clip as the day view returns it.

    Times are given in the offset the clip was sent with, so the app shows
    the time the phone showed when recording.
    """
    zone = timezone(timedelta(minutes=clip.captured_offset_minutes or 0))
    captured_at = clip.captured_at.astimezone(zone)
    return {
        "clip_id": str(clip.clip_id),
        "status": clip.status,
        "captured_at": captured_at.isoformat(),
        "duration": _seconds(clip.duration_ms),
        "time_approximate": clip.time_approximate,
        # A pending clip may carry the reason for its last retry; only a
        # failed one is reported as an error.
        "error": clip.last_error if clip.status == "failed" else None,
        "segments": [
            {
                "start": _seconds(segment.start_ms),
                "end": _seconds(segment.end_ms),
                "started_at": (
                    captured_at + timedelta(milliseconds=segment.start_ms)
                ).isoformat(),
                "text": segment.text,
            }
            for segment in segments
        ],
    }


@timeline.route("", methods=["GET"])
def get_day():
    """The recordings made on one local date, oldest first, with their text."""
    try:
        day = parse_day(request.args.get("day"))
    except InvalidClip as e:
        return jsonify({"error": str(e)}), 400

    clips = TimelineManager(request.db).clips_for_day(day)
    return jsonify(
        {
            "day": day.isoformat(),
            "clips": [_clip_view(clip, segments) for clip, segments in clips],
        }
    )


@timeline.route("/clips/<clip_id>/audio", methods=["GET"])
def get_clip_audio(clip_id):
    """The recording's audio, for playback.

    Supports Range requests (Safari's audio player needs them). The file never
    changes for a clip_id, so the clip_id is its ETag.
    """
    try:
        clip_uuid = uuid.UUID(clip_id)
    except ValueError:
        return jsonify({"error": "Clip not found"}), 404

    clip = TimelineManager(request.db).get_clip(clip_uuid)
    if clip is None:
        return jsonify({"error": "Clip not found"}), 404

    try:
        audio = get_storage_client("minio").read_file(clip.filename, TIMELINE_BUCKET)
    except Exception as e:
        if getattr(e, "code", None) == "NoSuchKey":
            logger.error(f"Audio missing for clip {clip.clip_id}")
            return jsonify({"error": "Audio not found"}), 404
        logger.error(f"Failed to read audio for clip {clip.clip_id}: {e}")
        return jsonify({"error": "Failed to read audio"}), 500

    ext = os.path.splitext(clip.filename)[1].lower()
    response = send_file(
        io.BytesIO(audio),
        mimetype=AUDIO_TYPES.get(ext, "application/octet-stream"),
        download_name=clip.filename,
        conditional=True,
        etag=str(clip.clip_id),
    )
    # Private recordings: browsers may keep them, shared caches may not.
    response.cache_control.private = True
    # Werkzeug only adds this to range responses; say it on every one.
    response.headers.setdefault("Accept-Ranges", "bytes")
    return response


def _clip_status(clip) -> dict:
    return {"clip_id": str(clip.clip_id), "status": clip.status}


def _repeat_response(clip, upload: ClipUpload):
    """200 for a retry of the stored clip, 409 if the details differ."""
    fields = mismatched_fields(clip, upload)
    if fields:
        return (
            jsonify(
                {"error": "clip_id already stored with different " + ", ".join(fields)}
            ),
            409,
        )
    return jsonify(_clip_status(clip)), 200


@timeline.route("/clips", methods=["POST"])
def upload_clip():
    """Store an ambient recording. Transcription happens later, not here.

    201 when stored, 200 with the current status when this clip_id is already
    stored. Either way the phone may delete its copy. 409 when the clip_id is
    stored with different details: the phone reused it for another recording.
    """
    request.max_content_length = MAX_UPLOAD_BYTES
    try:
        form, file = request.form, request.files.get("file")
    except RequestEntityTooLarge:
        return jsonify({"error": "file is larger than 25 MB"}), 413

    try:
        # Local time, so an estimated captured_at carries the home offset.
        now = datetime.now(local_zone(current_app.config.get("TIMEZONE")))
        upload = parse_clip_upload(form, file, now)
    except InvalidClip as e:
        return jsonify({"error": str(e)}), 400

    manager = TimelineManager(request.db)
    existing = manager.get_clip(upload.clip_id)
    if existing is not None:
        return _repeat_response(existing, upload)

    filename = upload.filename
    temp_file = None
    try:
        temp_file = tempfile.NamedTemporaryFile(delete=False, suffix=upload.ext)
        file.save(temp_file.name)
        temp_file.close()
        if os.path.getsize(temp_file.name) == 0:
            return jsonify({"error": "file is empty"}), 400

        # The object name comes from clip_id, so a retry overwrites the same
        # object instead of leaving a second copy behind.
        get_storage_client("minio").upload_file(
            temp_file.name, filename, bucket=TIMELINE_BUCKET
        )
    except Exception as e:
        logger.error(f"Failed to store clip {upload.clip_id}: {e}")
        return jsonify({"error": "Failed to store clip"}), 500
    finally:
        if temp_file and os.path.exists(temp_file.name):
            os.unlink(temp_file.name)

    try:
        clip, created = manager.add_clip(
            clip_id=upload.clip_id,
            filename=filename,
            captured_at=upload.captured_at,
            captured_offset_minutes=upload.offset_minutes,
            duration_ms=upload.duration_ms,
            time_approximate=upload.time_approximate,
        )
    except Exception as e:
        request.db.rollback()
        logger.error(f"Failed to save clip {upload.clip_id}: {e}")
        return jsonify({"error": "Failed to save clip"}), 500

    if not created:
        # A simultaneous copy stored it first.
        return _repeat_response(clip, upload)

    wake_timeline_worker(current_app)
    logger.info(f"Stored ambient clip {upload.clip_id}")
    return jsonify(_clip_status(clip)), 201
