from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from dashboard.src.db import Base


class TimelineSegment(Base):
    """Transcribed text for part of a recording.

    For now each recording has exactly one segment covering all of it
    (start_ms 0, end_ms its duration). Offsets are relative to the clip's
    captured_at, so finer segments can be added later without changing the
    format the app reads.
    """

    __tablename__ = "timeline_segments"
    __table_args__ = (
        CheckConstraint(
            "start_ms >= 0 AND end_ms >= start_ms", name="ck_timeline_segments_range"
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # Deleting a clip deletes its text with it.
    audio_clip_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("audio_clips.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    start_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    end_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        # No text here: transcripts must not end up in logs.
        return (
            f"TimelineSegment(id={self.id!r}, audio_clip_id={self.audio_clip_id!r}, "
            f"start_ms={self.start_ms!r}, end_ms={self.end_ms!r})"
        )
