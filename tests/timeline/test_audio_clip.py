from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from dashboard.src.timeline.models.audio_clip import AudioClip

TABLE = AudioClip.__table__


class TestAudioClipTable:
    def test_clip_id_is_unique_so_retries_cannot_duplicate(self):
        assert TABLE.c.clip_id.unique is True

    def test_times_keep_their_timezone(self):
        assert TABLE.c.captured_at.type.timezone is True
        assert TABLE.c.created_at.type.timezone is True

    def test_new_clips_start_pending_with_an_exact_time(self):
        assert TABLE.c.status.default.arg == "pending"
        assert TABLE.c.time_approximate.default.arg is False

    def test_database_only_accepts_known_statuses(self):
        ddl = str(CreateTable(TABLE).compile(dialect=postgresql.dialect()))

        assert "status IN ('pending', 'processing', 'done', 'failed')" in ddl
