import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import CheckConstraint, DateTime, Index, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from dashboard.src.db import Base


class VoiceCommand(Base):
    """One voice command sent by the phone, run later by the command worker.

    The audio is in the audio bucket as `<command_id><ext>`. The finished
    exchange is also saved to voice_queries, like every other voice request;
    this table tracks the job so the phone can ask for its result.
    """

    __tablename__ = "voice_commands"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'processing', 'done', 'failed')",
            name="ck_voice_commands_status",
        ),
        Index("ix_voice_commands_status_created_at", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # Made by the phone and reused on every retry, so a retry never runs the
    # command twice.
    command_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False, unique=True)
    filename: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, default="pending", server_default="pending"
    )
    transcription: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    reply: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    # Short, readable reason shown in the app; never a key or exception text.
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    def __repr__(self) -> str:
        # No transcription or reply: they are what the user said.
        return (
            f"VoiceCommand(id={self.id!r}, command_id={self.command_id!r}, "
            f"status={self.status!r})"
        )
