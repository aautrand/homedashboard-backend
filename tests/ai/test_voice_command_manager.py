import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from sqlalchemy.dialects import postgresql

from dashboard.src.ai.models.voice_command import VoiceCommand
from dashboard.src.ai.voice_command_manager import (
    EXPIRED_ERROR,
    INTERRUPTED_ERROR,
    PENDING_TIMEOUT,
    PROCESSING_TIMEOUT,
    VoiceCommandManager,
)

NOW = datetime(2026, 12, 11, 17, 0, tzinfo=timezone.utc)


def sql(stmt) -> str:
    return str(
        stmt.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )


def executed(db, index=0):
    return db.execute.call_args_list[index][0][0]


class TestAdd:
    def test_inserts_skipping_a_repeated_command_id_and_commits(self):
        db = MagicMock()
        db.execute.return_value.scalar_one_or_none.return_value = 1
        command_id = uuid.uuid4()

        command, created = VoiceCommandManager(db).add(command_id, "c.m4a")

        assert created is True
        text = sql(executed(db))
        assert "INSERT INTO voice_commands" in text
        assert "ON CONFLICT (command_id) DO NOTHING" in text
        db.commit.assert_called_once()

    def test_reports_not_created_when_the_insert_skipped(self):
        db = MagicMock()
        db.execute.return_value.scalar_one_or_none.side_effect = [None, MagicMock()]

        _, created = VoiceCommandManager(db).add(uuid.uuid4(), "c.m4a")

        assert created is False


class TestClaimNext:
    def test_locks_the_oldest_pending_command_skipping_locked_rows(self):
        db = MagicMock()
        command = VoiceCommand(command_id=uuid.uuid4(), filename="c.m4a")
        db.execute.return_value.scalar_one_or_none.return_value = command

        claimed = VoiceCommandManager(db).claim_next(NOW)

        text = sql(executed(db))
        assert "status = 'pending'" in text
        assert "ORDER BY voice_commands.created_at" in text
        assert "FOR UPDATE SKIP LOCKED" in text
        assert claimed is command
        assert command.status == "processing"
        assert command.started_at == NOW
        db.commit.assert_called_once()

    def test_returns_none_and_releases_the_transaction_when_nothing_waits(self):
        db = MagicMock()
        db.execute.return_value.scalar_one_or_none.return_value = None

        assert VoiceCommandManager(db).claim_next(NOW) is None
        db.rollback.assert_called_once()
        db.commit.assert_not_called()


class TestFinishAndFail:
    def test_finish_stores_the_result(self):
        db = MagicMock()
        command = VoiceCommand(status="processing")

        VoiceCommandManager(db).finish(command, "add milk", "Added.", NOW)

        assert command.status == "done"
        assert command.transcription == "add milk"
        assert command.reply == "Added."
        assert command.error is None
        assert command.finished_at == NOW
        db.commit.assert_called_once()

    def test_fail_stores_the_reason(self):
        db = MagicMock()
        command = VoiceCommand(status="processing")

        VoiceCommandManager(db).fail(command, "nope", NOW)

        assert command.status == "failed"
        assert command.error == "nope"
        assert command.finished_at == NOW
        db.commit.assert_called_once()


class TestExpireStale:
    def test_fails_old_pending_and_cut_off_processing_commands(self):
        db = MagicMock()
        db.execute.side_effect = [MagicMock(rowcount=2), MagicMock(rowcount=1)]

        assert VoiceCommandManager(db).expire_stale(NOW) == 3

        pending, processing = sql(executed(db, 0)), sql(executed(db, 1))
        assert "status = 'pending'" in pending
        assert str((NOW - PENDING_TIMEOUT).replace(tzinfo=None)) in pending
        assert EXPIRED_ERROR.replace("'", "''") in pending
        assert "status = 'processing'" in processing
        assert str((NOW - PROCESSING_TIMEOUT).replace(tzinfo=None)) in processing
        assert INTERRUPTED_ERROR.replace("'", "''") in processing
        db.commit.assert_called_once()

    def test_timeouts_outlast_a_normal_command(self):
        # Transcription (120 s) + agent (180 s) must fit inside the window.
        assert PROCESSING_TIMEOUT > timedelta(seconds=300)


class TestLookups:
    def test_is_command_file(self):
        db = MagicMock()
        db.execute.return_value.first.return_value = None

        assert VoiceCommandManager(db).is_command_file("x.m4a") is False
        assert "voice_commands.filename = 'x.m4a'" in sql(executed(db))


class TestModel:
    def test_repr_leaves_out_what_was_said(self):
        command = VoiceCommand(
            command_id=uuid.uuid4(),
            status="done",
            transcription="secret words",
            reply="secret reply",
        )

        assert "secret" not in repr(command)
