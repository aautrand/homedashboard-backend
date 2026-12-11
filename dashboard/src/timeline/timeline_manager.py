import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from dashboard.src.timeline.models.audio_clip import AudioClip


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
