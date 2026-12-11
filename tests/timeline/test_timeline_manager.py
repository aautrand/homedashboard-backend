import uuid
from datetime import date, datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest
from sqlalchemy.dialects import postgresql

from dashboard.src.timeline.models.audio_clip import AudioClip
from dashboard.src.timeline.models.timeline_segment import TimelineSegment
from dashboard.src.timeline.timeline_manager import (
    INTERRUPTED_ERROR,
    MAX_ATTEMPTS,
    PROCESSING_TIMEOUT,
    RETRY_DELAYS,
    TimelineManager,
    local_date,
)

CLIP_ID = uuid.UUID("6f1c2a7e-1111-4c1e-9d2b-000000000001")


def add(manager):
    return manager.add_clip(
        clip_id=CLIP_ID,
        filename=f"{CLIP_ID}.m4a",
        captured_at=datetime(2026, 12, 5, 6, 58, tzinfo=timezone.utc),
        duration_ms=182400,
        time_approximate=False,
        captured_offset_minutes=-420,
    )


class TestAddClip:
    def test_new_clip_is_created_and_committed(self):
        db = MagicMock()
        stored = MagicMock()
        db.execute.return_value.scalar_one_or_none.side_effect = [1, stored]

        clip, created = add(TimelineManager(db))

        assert created is True
        assert clip is stored
        db.commit.assert_called_once()

    def test_existing_clip_id_is_not_created_again(self):
        db = MagicMock()
        stored = MagicMock()
        db.execute.return_value.scalar_one_or_none.side_effect = [None, stored]

        clip, created = add(TimelineManager(db))

        assert created is False
        assert clip is stored

    def test_insert_skips_a_duplicate_clip_id_instead_of_failing(self):
        db = MagicMock()
        db.execute.return_value.scalar_one_or_none.side_effect = [1, MagicMock()]

        add(TimelineManager(db))

        insert_stmt = db.execute.call_args_list[0].args[0]
        sql = str(insert_stmt.compile(dialect=postgresql.dialect()))
        assert "ON CONFLICT (clip_id) DO NOTHING" in sql


class TestGetClip:
    def test_returns_none_when_missing(self):
        db = MagicMock()
        db.execute.return_value.scalar_one_or_none.return_value = None

        assert TimelineManager(db).get_clip(CLIP_ID) is None


# --- Transcription worker -------------------------------------------------

NOW = datetime(2026, 12, 11, 17, 0, tzinfo=timezone.utc)


def sql(stmt) -> str:
    return str(
        stmt.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )


def a_clip(**fields):
    values = dict(
        id=7,
        clip_id=CLIP_ID,
        filename=f"{CLIP_ID}.m4a",
        duration_ms=182400,
        status="processing",
        attempts=1,
    )
    values.update(fields)
    return AudioClip(**values)


class TestClaimNext:
    def test_locks_the_oldest_due_clip_and_counts_the_attempt(self):
        db = MagicMock()
        clip = a_clip(status="pending", attempts=0)
        db.execute.return_value.scalar_one_or_none.return_value = clip

        claimed = TimelineManager(db).claim_next(NOW)

        text = sql(db.execute.call_args[0][0])
        assert "audio_clips.status = 'pending'" in text
        assert "audio_clips.retry_after IS NULL" in text
        assert "audio_clips.retry_after <=" in text
        assert "ORDER BY audio_clips.created_at" in text
        assert "FOR UPDATE SKIP LOCKED" in text
        assert claimed is clip
        assert clip.status == "processing"
        assert clip.processing_started_at == NOW
        assert clip.attempts == 1
        db.commit.assert_called_once()

    def test_nothing_due_returns_none(self):
        db = MagicMock()
        db.execute.return_value.scalar_one_or_none.return_value = None

        assert TimelineManager(db).claim_next(NOW) is None
        db.rollback.assert_called_once()
        db.commit.assert_not_called()


class TestFinishClip:
    def test_replaces_the_segment_and_marks_done(self):
        db = MagicMock()
        clip = a_clip(last_error="Transcription failed", retry_after=NOW)

        TimelineManager(db).finish_clip(clip, "picked up groceries", NOW)

        deleted = sql(db.execute.call_args[0][0])
        assert "DELETE FROM timeline_segments" in deleted
        assert "timeline_segments.audio_clip_id = 7" in deleted
        segment = db.add.call_args[0][0]
        assert isinstance(segment, TimelineSegment)
        assert (segment.audio_clip_id, segment.start_ms, segment.end_ms) == (
            7,
            0,
            182400,
        )
        assert segment.text == "picked up groceries"
        assert clip.status == "done"
        assert clip.last_error is None
        assert clip.retry_after is None
        db.commit.assert_called_once()

    def test_silence_still_gets_one_empty_segment(self):
        db = MagicMock()

        TimelineManager(db).finish_clip(a_clip(), "", NOW)

        assert db.add.call_args[0][0].text == ""


class TestFailAttempt:
    @pytest.mark.parametrize(
        "attempts, delay", [(1, RETRY_DELAYS[0]), (2, RETRY_DELAYS[1])]
    )
    def test_retries_later_while_attempts_remain(self, attempts, delay):
        db = MagicMock()
        clip = a_clip(attempts=attempts)

        TimelineManager(db).fail_attempt(clip, "Transcription failed", NOW)

        assert clip.status == "pending"
        assert clip.retry_after == NOW + delay
        assert clip.last_error == "Transcription failed"
        db.commit.assert_called_once()

    def test_fails_after_the_last_attempt(self):
        clip = a_clip(attempts=MAX_ATTEMPTS)

        TimelineManager(MagicMock()).fail_attempt(clip, "Transcription failed", NOW)

        assert clip.status == "failed"
        assert clip.retry_after is None

    def test_final_fails_at_once(self):
        clip = a_clip(attempts=1)

        TimelineManager(MagicMock()).fail_attempt(clip, "rejected", NOW, final=True)

        assert clip.status == "failed"
        assert clip.last_error == "rejected"

    def test_backoff_grows(self):
        assert RETRY_DELAYS[0] < RETRY_DELAYS[1]
        assert len(RETRY_DELAYS) == MAX_ATTEMPTS - 1


class TestRecoverStale:
    def test_fails_clips_out_of_attempts_and_requeues_the_rest(self):
        db = MagicMock()
        db.execute.side_effect = [MagicMock(rowcount=1), MagicMock(rowcount=2)]

        assert TimelineManager(db).recover_stale(NOW) == 3

        failed, requeued = (sql(c[0][0]) for c in db.execute.call_args_list)
        cutoff = str((NOW - PROCESSING_TIMEOUT).replace(tzinfo=None))
        assert "status='failed'" in failed
        assert f"attempts >= {MAX_ATTEMPTS}" in failed
        assert INTERRUPTED_ERROR in failed
        assert cutoff in failed
        assert "status='pending'" in requeued
        assert f"attempts < {MAX_ATTEMPTS}" in requeued
        assert cutoff in requeued
        db.commit.assert_called_once()

    def test_timeout_outlasts_one_transcription(self):
        assert PROCESSING_TIMEOUT > timedelta(seconds=120)


# --- Day view ---------------------------------------------------------------


def day_clip(id, captured_at, offset_minutes):
    return AudioClip(
        id=id,
        clip_id=uuid.uuid4(),
        filename="x.m4a",
        captured_at=captured_at,
        captured_offset_minutes=offset_minutes,
        duration_ms=1000,
    )


class TestLocalDate:
    def test_uses_the_offset_the_clip_was_sent_with(self):
        # 06:58 UTC on the 5th is 23:58 on the 4th at -07:00.
        clip = day_clip(1, datetime(2026, 12, 5, 6, 58, tzinfo=timezone.utc), -420)
        assert local_date(clip) == date(2026, 12, 4)

    def test_positive_offset_moves_to_the_next_day(self):
        clip = day_clip(1, datetime(2026, 12, 4, 23, 30, tzinfo=timezone.utc), 60)
        assert local_date(clip) == date(2026, 12, 5)

    def test_utc_clip(self):
        clip = day_clip(1, datetime(2026, 12, 4, 0, 0, tzinfo=timezone.utc), 0)
        assert local_date(clip) == date(2026, 12, 4)


class TestClipsForDay:
    def _db(self, clips, segments=()):
        db = MagicMock()
        db.execute.return_value.scalars.return_value.all.side_effect = [
            clips,
            list(segments),
        ]
        return db

    def test_keeps_only_clips_on_that_local_date(self):
        on_day = day_clip(1, datetime(2026, 12, 5, 6, 58, tzinfo=timezone.utc), -420)
        # In the UTC window but the 5th locally.
        next_day = day_clip(2, datetime(2026, 12, 5, 7, 1, tzinfo=timezone.utc), -420)
        db = self._db([on_day, next_day])

        result = TimelineManager(db).clips_for_day(date(2026, 12, 4))

        assert [clip for clip, _ in result] == [on_day]

    def test_attaches_each_clips_segments(self):
        first = day_clip(1, datetime(2026, 12, 4, 15, 0, tzinfo=timezone.utc), -420)
        second = day_clip(2, datetime(2026, 12, 4, 16, 0, tzinfo=timezone.utc), -420)
        segment = TimelineSegment(id=9, audio_clip_id=2, start_ms=0, end_ms=1000)
        db = self._db([first, second], [segment])

        result = TimelineManager(db).clips_for_day(date(2026, 12, 4))

        assert result == [(first, []), (second, [segment])]

    def test_no_clips_skips_the_segment_query(self):
        db = self._db([])

        assert TimelineManager(db).clips_for_day(date(2026, 12, 4)) == []
        assert db.execute.call_count == 1

    def test_window_covers_every_offset_and_orders_by_recorded_time(self):
        db = self._db([])

        TimelineManager(db).clips_for_day(date(2026, 12, 4))

        sql = str(
            db.execute.call_args.args[0].compile(
                dialect=postgresql.dialect(),
                compile_kwargs={"literal_binds": True},
            )
        )
        assert "audio_clips.captured_at >= '2026-12-03 10:00:00+00:00'" in sql
        assert "audio_clips.captured_at < '2026-12-05 12:00:00+00:00'" in sql
        assert "ORDER BY audio_clips.captured_at" in sql
