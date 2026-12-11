import uuid
from datetime import datetime, timezone
from unittest.mock import MagicMock

from sqlalchemy.dialects import postgresql

from dashboard.src.timeline.timeline_manager import TimelineManager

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
