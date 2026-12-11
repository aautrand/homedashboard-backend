import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from dashboard.src.timeline.models.audio_clip import AudioClip
from dashboard.src.timeline.models.timeline_segment import TimelineSegment

MAX_ATTEMPTS = 3
# Wait before attempt 2 and attempt 3.
RETRY_DELAYS = (timedelta(minutes=1), timedelta(minutes=10))
# Longer than one transcription can take (120 s timeout), so a clip still
# "processing" after this was cut off by a restart.
PROCESSING_TIMEOUT = timedelta(minutes=10)
INTERRUPTED_ERROR = "Transcription kept being interrupted"
# The widest UTC offsets in use. A local day covers these UTC hours at most.
EARLIEST_OFFSET = timedelta(hours=-12)
LATEST_OFFSET = timedelta(hours=14)


def local_date(clip: AudioClip) -> date:
    """The date the clip was recorded on, in the offset it was sent with."""
    offset = timedelta(minutes=clip.captured_offset_minutes or 0)
    return (clip.captured_at.astimezone(timezone.utc) + offset).date()


class TimelineManager:
    """Ambient recordings and, later, their transcribed timeline.

    Nothing here calls the home agent, its tools or the printer.
    """

    def __init__(self, db: Session):
        self.db = db

    def get_clip(self, clip_id: uuid.UUID) -> Optional[AudioClip]:
        stmt = select(AudioClip).where(AudioClip.clip_id == clip_id)
        return self.db.execute(stmt).scalar_one_or_none()

    def add_clip(
        self,
        clip_id: uuid.UUID,
        filename: str,
        captured_at: datetime,
        duration_ms: int,
        time_approximate: bool,
        captured_offset_minutes: int,
    ) -> tuple[AudioClip, bool]:
        """Save a clip unless one with this clip_id already exists, and commit.

        Phones retry, sometimes with two copies in flight at once, so the
        insert skips a clip_id that is already there instead of failing. The
        commit happens here rather than at the end of the request, so the
        caller only reports success once the row is really stored.

        Returns:
            The stored clip, and whether this call created it.
        """
        stmt = (
            insert(AudioClip)
            .values(
                clip_id=clip_id,
                filename=filename,
                captured_at=captured_at,
                duration_ms=duration_ms,
                time_approximate=time_approximate,
                captured_offset_minutes=captured_offset_minutes,
            )
            .on_conflict_do_nothing(index_elements=[AudioClip.clip_id])
            .returning(AudioClip.id)
        )
        created = self.db.execute(stmt).scalar_one_or_none() is not None
        self.db.commit()
        return self.get_clip(clip_id), created

    def clips_for_day(self, day: date) -> list[tuple[AudioClip, list[TimelineSegment]]]:
        """The clips recorded on a local date, each with its segments.

        A clip belongs to the day it was recorded on in its own offset, not the
        server's, so a trip across time zones still files each clip under the
        date the phone showed. Ordered by recorded time, never upload time.
        """
        midnight = datetime.combine(day, time(), tzinfo=timezone.utc)
        # Every UTC moment that is on this date in some offset; the exact
        # match is done per clip below.
        window_start = midnight - LATEST_OFFSET
        window_end = midnight + timedelta(days=1) - EARLIEST_OFFSET
        stmt = (
            select(AudioClip)
            .where(
                AudioClip.captured_at >= window_start,
                AudioClip.captured_at < window_end,
            )
            .order_by(AudioClip.captured_at, AudioClip.id)
        )
        clips = [
            clip
            for clip in self.db.execute(stmt).scalars().all()
            if local_date(clip) == day
        ]
        if not clips:
            return []

        segments = {clip.id: [] for clip in clips}
        stmt = (
            select(TimelineSegment)
            .where(TimelineSegment.audio_clip_id.in_(list(segments)))
            .order_by(TimelineSegment.start_ms, TimelineSegment.id)
        )
        for segment in self.db.execute(stmt).scalars().all():
            segments[segment.audio_clip_id].append(segment)
        return [(clip, segments[clip.id]) for clip in clips]

    # --- Transcription worker -------------------------------------------
    # Each step commits, so the app sees every state as it happens and no
    # lock is held while audio is transcribed.

    def claim_next(self, now: datetime) -> Optional[AudioClip]:
        """Mark the oldest clip that is due as processing, commit and return it.

        Due means pending with no retry_after, or one that has passed. SKIP
        LOCKED lets several workers claim at once without taking the same clip.
        """
        stmt = (
            select(AudioClip)
            .where(
                AudioClip.status == "pending",
                or_(AudioClip.retry_after.is_(None), AudioClip.retry_after <= now),
            )
            .order_by(AudioClip.created_at, AudioClip.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        clip = self.db.execute(stmt).scalar_one_or_none()
        if clip is None:
            self.db.rollback()
            return None
        clip.status = "processing"
        clip.processing_started_at = now
        clip.attempts = (clip.attempts or 0) + 1
        self.db.commit()
        return clip

    def finish_clip(self, clip: AudioClip, text: str, now: datetime) -> None:
        """Store the clip's one segment and mark it done.

        Any earlier segment is replaced, so running a clip twice never leaves
        two copies of its text.
        """
        self.db.execute(
            delete(TimelineSegment).where(TimelineSegment.audio_clip_id == clip.id)
        )
        self.db.add(
            TimelineSegment(
                audio_clip_id=clip.id, start_ms=0, end_ms=clip.duration_ms, text=text
            )
        )
        clip.status = "done"
        clip.last_error = None
        clip.retry_after = None
        clip.processing_started_at = None
        self.db.commit()

    def fail_attempt(
        self, clip: AudioClip, error: str, now: datetime, final: bool = False
    ) -> None:
        """Record a failed attempt: retry later, or fail for good.

        Args:
            error: Short, readable reason shown in the app.
            final: Fail now, whatever attempts are left (retrying cannot help).
        """
        attempts = clip.attempts or 0
        clip.last_error = error
        clip.processing_started_at = None
        if final or attempts >= MAX_ATTEMPTS:
            clip.status = "failed"
            clip.retry_after = None
        else:
            clip.status = "pending"
            clip.retry_after = now + RETRY_DELAYS[min(attempts, len(RETRY_DELAYS)) - 1]
        self.db.commit()

    def recover_stale(self, now: datetime) -> int:
        """Return clips a restart cut off to pending, or fail them if out of tries.

        Returns:
            How many clips were changed.
        """
        cut_off = and_(
            AudioClip.status == "processing",
            or_(
                AudioClip.processing_started_at.is_(None),
                AudioClip.processing_started_at < now - PROCESSING_TIMEOUT,
            ),
        )
        failed = self.db.execute(
            update(AudioClip)
            .where(cut_off, AudioClip.attempts >= MAX_ATTEMPTS)
            .values(
                status="failed",
                last_error=INTERRUPTED_ERROR,
                processing_started_at=None,
                retry_after=None,
            )
        ).rowcount
        retried = self.db.execute(
            update(AudioClip)
            .where(cut_off, AudioClip.attempts < MAX_ATTEMPTS)
            .values(status="pending", processing_started_at=None, retry_after=None)
        ).rowcount
        self.db.commit()
        return (failed or 0) + (retried or 0)
