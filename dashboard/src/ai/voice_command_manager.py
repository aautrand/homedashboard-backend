import uuid
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from dashboard.src.ai.models.voice_command import VoiceCommand

# A command still waiting after this long is dropped rather than run late:
# "turn the lights off" should not happen an hour after it was said.
PENDING_TIMEOUT = timedelta(minutes=15)
# Longer than transcription (120 s) plus the agent (180 s) can take, so a
# command still "processing" after this was cut off by a restart.
PROCESSING_TIMEOUT = timedelta(minutes=10)

EXPIRED_ERROR = "Expired before it could run; please say it again"
INTERRUPTED_ERROR = "Interrupted by a server restart; please say it again"


class VoiceCommandManager:
    """Voice commands queued by POST /ai/commands and run by the command worker.

    Every method that changes a command commits, so the phone sees each state
    as soon as it happens and the worker never holds a lock while it works.
    """

    def __init__(self, db: Session):
        self.db = db

    def get(self, command_id: uuid.UUID) -> Optional[VoiceCommand]:
        stmt = select(VoiceCommand).where(VoiceCommand.command_id == command_id)
        return self.db.execute(stmt).scalar_one_or_none()

    def add(self, command_id: uuid.UUID, filename: str) -> tuple[VoiceCommand, bool]:
        """Queue a command unless this command_id is already stored, and commit.

        Returns:
            The stored command, and whether this call created it.
        """
        stmt = (
            insert(VoiceCommand)
            .values(command_id=command_id, filename=filename)
            .on_conflict_do_nothing(index_elements=[VoiceCommand.command_id])
            .returning(VoiceCommand.id)
        )
        created = self.db.execute(stmt).scalar_one_or_none() is not None
        self.db.commit()
        return self.get(command_id), created

    def is_command_file(self, filename: str) -> bool:
        """Whether a stored recording belongs to a queued command.

        The MinIO webhook uses this to leave those recordings to the worker.
        """
        stmt = select(VoiceCommand.id).where(VoiceCommand.filename == filename).limit(1)
        return self.db.execute(stmt).first() is not None

    def claim_next(self, now: datetime) -> Optional[VoiceCommand]:
        """Mark the oldest pending command as processing, commit and return it.

        SKIP LOCKED lets several workers claim at once without taking the same
        command.
        """
        stmt = (
            select(VoiceCommand)
            .where(VoiceCommand.status == "pending")
            .order_by(VoiceCommand.created_at, VoiceCommand.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        command = self.db.execute(stmt).scalar_one_or_none()
        if command is None:
            self.db.rollback()
            return None
        command.status = "processing"
        command.started_at = now
        self.db.commit()
        return command

    def finish(
        self, command: VoiceCommand, transcription: str, reply: str, now: datetime
    ) -> None:
        command.status = "done"
        command.transcription = transcription
        command.reply = reply
        command.finished_at = now
        self.db.commit()

    def fail(self, command: VoiceCommand, error: str, now: datetime) -> None:
        command.status = "failed"
        command.error = error
        command.finished_at = now
        self.db.commit()

    def expire_stale(self, now: datetime) -> int:
        """Fail commands that waited too long or that a restart cut off.

        Neither is run again: a late command surprises, and a cut-off one may
        already have done part of its work.

        Returns:
            How many commands were failed.
        """
        expired = self._fail_where(
            and_(
                VoiceCommand.status == "pending",
                VoiceCommand.created_at < now - PENDING_TIMEOUT,
            ),
            EXPIRED_ERROR,
            now,
        )
        interrupted = self._fail_where(
            and_(
                VoiceCommand.status == "processing",
                or_(
                    VoiceCommand.started_at.is_(None),
                    VoiceCommand.started_at < now - PROCESSING_TIMEOUT,
                ),
            ),
            INTERRUPTED_ERROR,
            now,
        )
        self.db.commit()
        return expired + interrupted

    def _fail_where(self, condition, error: str, now: datetime) -> int:
        stmt = (
            update(VoiceCommand)
            .where(condition)
            .values(status="failed", error=error, finished_at=now)
        )
        return self.db.execute(stmt).rowcount or 0
