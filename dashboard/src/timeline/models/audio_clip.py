import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    Text,
    Uuid,
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from dashboard.src.db import Base


class AudioClip(Base):
    """One ambient recording. The audio itself is in the timeline bucket."""

    __tablename__ = "audio_clips"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'processing', 'done', 'failed')",
            name="ck_audio_clips_status",
        ),
        Index("ix_audio_clips_captured_at", "captured_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # Made by the phone and reused on every retry of the same recording.
    clip_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, unique=True)
    filename: Mapped[str] = mapped_column(Text, nullable=False)
    # When the recording started, not when it was uploaded: clips can arrive
    # hours late and out of order.
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    # The UTC offset captured_at was sent with. PostgreSQL keeps only the
    # moment, and the timeline needs the local day it was recorded on.
    captured_offset_minutes: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    time_approximate: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="pending", server_default="pending"
    )
    # Transcription bookkeeping, used by the worker.
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    # Short, readable reason shown in the app; never a key or transcript text.
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # When the current attempt started, to find attempts a restart cut off.
    processing_started_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Earliest time the next attempt may start, after a failure.
    retry_after: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        return (
            f"AudioClip("
            f"id={self.id!r}, clip_id={self.clip_id!r}, "
            f"captured_at={self.captured_at!r}, status={self.status!r}"
            f")"
        )
