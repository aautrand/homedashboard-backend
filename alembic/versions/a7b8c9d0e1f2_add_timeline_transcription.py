"""add_timeline_transcription

Adds what the transcription worker needs: the offset each clip was recorded
in, retry bookkeeping on audio_clips, and the timeline_segments table.

Revision ID: a7b8c9d0e1f2
Revises: f6a7b8c9d0e1
Create Date: 2026-12-10 22:00:00.000000

"""

import os
from typing import Sequence, Union
from zoneinfo import ZoneInfo

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a7b8c9d0e1f2"
down_revision: Union[str, Sequence[str], None] = "f6a7b8c9d0e1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _backfill_offsets() -> None:
    """Give clips stored before this column the offset of TIMEZONE at their
    own moment (daylight saving included), or UTC when TIMEZONE is unset."""
    name = os.getenv("TIMEZONE")
    if not name:
        return
    zone = ZoneInfo(name)
    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, captured_at FROM audio_clips")).all()
    for clip_id, captured_at in rows:
        offset = captured_at.astimezone(zone).utcoffset()
        bind.execute(
            sa.text(
                "UPDATE audio_clips SET captured_offset_minutes = :m WHERE id = :id"
            ),
            {"m": int(offset.total_seconds() // 60), "id": clip_id},
        )


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "audio_clips",
        sa.Column(
            "captured_offset_minutes",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "audio_clips",
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("audio_clips", sa.Column("last_error", sa.Text(), nullable=True))
    op.add_column(
        "audio_clips",
        sa.Column("processing_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "audio_clips",
        sa.Column("retry_after", sa.DateTime(timezone=True), nullable=True),
    )
    _backfill_offsets()

    op.create_table(
        "timeline_segments",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("audio_clip_id", sa.Integer(), nullable=False),
        sa.Column("start_ms", sa.Integer(), nullable=False),
        sa.Column("end_ms", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "start_ms >= 0 AND end_ms >= start_ms", name="ck_timeline_segments_range"
        ),
        sa.ForeignKeyConstraint(
            ["audio_clip_id"], ["audio_clips.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_timeline_segments_audio_clip_id", "timeline_segments", ["audio_clip_id"]
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index("ix_timeline_segments_audio_clip_id", table_name="timeline_segments")
    op.drop_table("timeline_segments")
    op.drop_column("audio_clips", "retry_after")
    op.drop_column("audio_clips", "processing_started_at")
    op.drop_column("audio_clips", "last_error")
    op.drop_column("audio_clips", "attempts")
    op.drop_column("audio_clips", "captured_offset_minutes")
